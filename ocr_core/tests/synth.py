"""layout.yaml 좌표대로 합성 프레임을 그립니다.

실제 중계 화면이 아니므로 실제 정확도를 보여주지는 않습니다.
좌표 계산, 분류, 추출, 검증 로직이 서로 맞물리는지 확인하는 용도입니다.
숫자는 실제 글자 견본(config/templates/glyphs)을 붙여 그리고, 팀 이름만 TTF 로 그립니다.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from ocr_core.config import Config
from ocr_core.glyphs import GlyphFont
from ocr_core.layout import slot_box, slot_field_box

BG = (30, 30, 30)
TEXT = (245, 245, 245)
PAPER = 235  # 집계표의 밝은 바탕
STRIP = (60, 40, 220)  # 팀 색 강조선
# Hershey 글꼴은 3 이 5 처럼 생겨 tesseract 가 자주 틀리므로, 방송처럼 일반 산세리프 TTF 로 그립니다
TTF = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")


@lru_cache(maxsize=1)
def _freetype():
    if not (hasattr(cv2, "freetype") and TTF.exists()):
        return None
    ft = cv2.freetype.createFreeType2()
    ft.loadFontData(str(TTF), 0)
    return ft


def hsv_mid_bgr(low, high) -> tuple[int, int, int]:
    mid = np.uint8([[[(a + b) // 2 for a, b in zip(low, high)]]])
    return tuple(int(v) for v in cv2.cvtColor(mid, cv2.COLOR_HSV2BGR)[0, 0])


def fill(img, box, color) -> None:
    x, y, w, h = box
    cv2.rectangle(img, (x, y), (x + w - 1, y + h - 1), color, -1)


def _text_size(text: str, height: int) -> tuple[int, int]:
    ft = _freetype()
    if ft is not None:
        return ft.getTextSize(text, height, -1)[0]
    scale = height / 22
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_TRIPLEX, scale, 1)
    return tw, th


def _put(img, text: str, org: tuple[int, int], height: int, color) -> None:
    ft = _freetype()
    if ft is not None:
        ft.putText(img, text, org, height, color, -1, cv2.LINE_AA, True)
    else:
        cv2.putText(img, text, org, cv2.FONT_HERSHEY_TRIPLEX, height / 22, color, 1, cv2.LINE_AA)


def draw_runs(img, box, runs: list[tuple[str, tuple[int, int, int]]], align: str = "center") -> None:
    """(글자, 색) 조각들을 이어서 박스 안에 맞는 가장 큰 크기로 씁니다."""
    x, y, w, h = box
    text = "".join(t for t, _ in runs)
    height = max(8, int(h * 0.8))
    while height > 8 and _text_size(text, height)[0] > w - 6:
        height -= 1
    tw, th = _text_size(text, height)
    cx = {"center": x + (w - tw) // 2, "right": x + w - tw - 3, "left": x + 3}[align]
    base = y + (h + th) // 2
    for t, color in runs:
        _put(img, t, (cx, base), height, color)
        cx += _text_size(t, height)[0]


def draw_text(img, box, text: str) -> None:
    draw_runs(img, box, [(text, TEXT)])


def blank(layout: dict) -> np.ndarray:
    f = layout["frame"]
    return np.full((f["height"], f["width"], 3), BG, np.uint8)


def paint_probes(img, layout: dict, screen: str) -> None:
    for p in layout["classifier"]["screens"][screen]["probes"]:
        if p["check"] == "color":
            fill(img, p["box"], hsv_mid_bgr(p["hsv_low"], p["hsv_high"]))


def draw_glyphs(img, box, font: GlyphFont, parts: list[str], align: str = "center") -> None:
    """글자 견본을 1px 간격으로 붙입니다. parts 는 숫자("5.0") 또는 라벨 이름("TS")."""
    x, y, w, h = box
    first = {g.text: g.image for g in reversed(font.glyphs)}
    pieces: list[tuple[int, np.ndarray]] = []  # (왼쪽 x, 견본)
    cx = 0
    for part in parts:
        for image in [font.labels[part]] if part in font.labels else [first[c] for c in part]:
            pieces.append((cx, image))
            cx += image.shape[1] - 1
        cx += 4  # 라벨과 값 사이
    total = cx - 4 + 1
    left = x + (w - total) // 2 if align == "center" else x + w - total
    if font.invert:
        fill(img, box, (PAPER,) * 3)
    for dx, image in pieces:
        gh, gw = image.shape
        top = y + (h - gh) // 2
        area = img[top:top + gh, left + dx:left + dx + gw]
        glyph = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        area[:] = np.minimum(area, 255 - glyph) if font.invert else np.maximum(area, glyph)


def fmt(v: float) -> str:
    return f"{v:.1f}" if v else "0"  # 방송처럼 0 만 소수점 없이


def draw_round(img, config: Config, round_no: int, bar=(0, 0, 0), ink=TEXT) -> None:
    """우상단 바의 "ROUND n". 색을 바꿔 대회마다 다른 디자인을 흉내 냅니다. 숫자는 KEL 견본의 모양을 씁니다."""
    x, y, w, h = config.layout["ingame"]["round_digit"]["box"]
    fill(img, [x, y + 6, w, h - 12], bar)
    glyph = next(g.image for g in config.glyph_font("round").glyphs if g.text == str(round_no))
    gh, gw = glyph.shape
    top, left = y + (h - gh) // 2, x + 80
    for i in range(5):  # "ROUND" 자리의 글자 5개
        fill(img, [left - 14 * (5 - i), top + 1, 9, gh - 2], ink)
    alpha = cv2.normalize(glyph.astype(np.float32), None, 0, 1, cv2.NORM_MINMAX)[..., None]
    area = img[top:top + gh, left:left + gw]
    area[:] = (np.array(bar) * (1 - alpha) + np.array(ink) * alpha).astype(np.uint8)


def ingame_frame(
    config: Config,
    round_no: int,
    slots: list[dict],
    leaderboard: list[tuple[str, float]],
    raised: set[int] = frozenset(),
    bar=(0, 0, 0),
    ink=TEXT,
    board_at: tuple[int, int] = (1474, 870),
):
    """slots[i] = {"name", "ts", "ks"}; raised = 위로 올라온(관전 중) 슬롯 인덱스; board_at = 누적 점수판 첫 줄의 왼쪽 위."""
    layout, kinds = config.layout, config.number_kinds()
    img = blank(layout)
    ig = layout["ingame"]
    draw_round(img, config, round_no, bar, ink)
    sc = ig["slots"]
    normal_y, raised_y = sc["y_candidates"][0], sc["y_candidates"][1]
    for i, s in enumerate(slots):
        y = raised_y if i in raised else normal_y
        fill(img, slot_box(sc, i, y, sc["anchor"]["strip"]), STRIP)
        font = kinds[sc["fields"]["tsks"]["kind"]].font
        draw_glyphs(img, slot_field_box(sc, i, y, "tsks"), font, ["TS", fmt(s["ts"]), "KS", fmt(s["ks"])], align="right")
        draw_text(img, slot_field_box(sc, i, y, "name"), s["name"])
    if leaderboard:
        x, y = board_at
        draw_text(img, [x, y - 28, 150, 24], "LEADERBOARD")
        font = kinds[layout["board"]["ingame"]["kind"]].font
        for r, (code, score) in enumerate(leaderboard):
            draw_text(img, [x, y + 25 * r, 50, 22], code)
            draw_glyphs(img, [x + 120, y + 25 * r, 50, 22], font, [f"{score:g}"], align="right")
    return img


def results_frame(config: Config, rows: list[tuple[str, dict[str, float]]], title=((80, 460, 300, 70), (80, 530, 300, 70)), at=(690, 175), pitch=101, numbers_at=360):
    """집계 화면. title 이 박스 두 개면 KEL 처럼 LEADER / BOARD 두 줄로 씁니다. at = 첫 줄의 왼쪽 위."""
    layout, kinds = config.layout, config.number_kinds()
    img = blank(layout)
    for box, text in zip(title, ("LEADER", "BOARD") if len(title) == 2 else ("LEADERBOARD",)):
        draw_text(img, box, text)
    x, y = at
    font = kinds[layout["board"]["results"]["kind"]].font
    for r, (name, values) in enumerate(rows):
        top = y + r * pitch
        fill(img, [x - 20, top + 10, numbers_at + 255, pitch - 20], (PAPER,) * 3)
        draw_runs(img, [x, top + 30, numbers_at - 10, 34], [(name, (20, 20, 20))], align="left")  # 이름은 모두 같은 크기
        for k, col in enumerate(("total_fk", "total_points")):
            draw_glyphs(img, [x + numbers_at + 120 * k, top + 24, 105, 46], font, [f"{values[col]:.1f}"])
    return img


def draw_kill_feed(img, config: Config, lines: list[tuple[int | str, int, str]]) -> None:
    """lines[k] = (처치자의 번호 또는 원인 문구, 죽은 선수의 번호, 이름). 원인이 "전멸" 이면 방송처럼 빨간 글자로 씁니다."""
    cfg = config.layout["ingame"]["death_notice"]
    folder, feed = config.base_dir / cfg["templates"], cfg["feed"]
    skull = cv2.imread(str(folder / "skull.png"))
    tag = {n: cv2.imread(str(folder / f"tag_{n}.png")) for n in range(1, 9)}
    size, right = skull.shape[0], feed["area"][0] + feed["area"][2]
    for k, (cause, victim, name) in enumerate(lines):
        y = feed["area"][1] + 6 + k * feed["row_height"]
        x = right - 160 - size - feed["skull_to_tag"]  # 해골
        img[y:y + size, x:x + size] = skull
        x_tag = x + feed["skull_to_tag"]
        img[y:y + size, x_tag:x_tag + size] = tag[victim]
        draw_text(img, [x_tag + size + 4, y - 2, 140, size + 4], name)
        if isinstance(cause, int):
            img[y:y + size, x - 150:x - 150 + size] = tag[cause]
            cause = "Killer_Name"
        draw_runs(img, [x - 125, y - 2, 118, size + 4], [(cause, (60, 60, 220) if cause == "전멸" else TEXT)], align="right")


def draw_death_box(img, config: Config) -> None:
    cfg = config.layout["ingame"]["death_notice"]
    title = cv2.imread(str(config.base_dir / cfg["templates"] / "title.png"))
    x, y = cfg["box"]["title"][:2]
    img[y + 6:y + 6 + title.shape[0], x + 6:x + 6 + title.shape[1]] = title
