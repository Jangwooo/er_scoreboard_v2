"""인게임 화면 추출: 라운드 번호, 슬롯별 TS/KS·팀명·탈락 여부, 우하단 누적 리더보드.

인게임 값은 임시값입니다. 리더보드는 직전 라운드까지의 누적이고 라운드 종료 때만 갱신됩니다.
"""

from __future__ import annotations

import re
from concurrent.futures import Executor
from functools import partial

import numpy as np

from .digits import Reader
from .frame import color_fraction, crop_box, to_gray
from .glyphs import GlyphFont
from .layout import row_box, slot_box, slot_field_box
from .models import LeaderboardRow, NumberReading, SlotReading
from .runner import run_all
from .teams import TeamMatcher

CODE_WHITELIST = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
_EMPTY = np.zeros((0, 0), np.uint8)
HIDDEN = NumberReading(None, "", 0.0, None)  # 패널이 가려져 읽지 않은 값


def locate_panels(frame: np.ndarray, slots: dict) -> list[int]:
    """슬롯마다 패널 세로 위치를 후보 중에서 고릅니다. 관전 중인 팀 패널만 위로 올라옵니다.

    강조선 색이 팀마다 달라서 "강조선 평균 밝기 - 바로 아래 패널 평균 밝기"가 가장 큰 후보를 고릅니다.
    """
    anchor = slots["anchor"]
    gray = to_gray(frame)

    def contrast(i: int, y: int) -> float:
        strip = crop_box(gray, slot_box(slots, i, y, anchor["strip"]))
        body = crop_box(gray, slot_box(slots, i, y, anchor["body"]))
        if strip.size == 0 or body.size == 0:
            return float("-inf")
        return float(strip.mean()) - float(body.mean())

    return [max(slots["y_candidates"], key=partial(contrast, i)) for i in range(slots["count"])]


def locate_panels_by_label(frame: np.ndarray, slots: dict, font: GlyphFont) -> list[int | None]:
    """TS 나 KS 라벨이 가장 잘 보이는 위치를 고릅니다. 밝은 배경에서도 강조선보다 안정적입니다.

    둘 다 보이지 않으면 패널이 가려진 것으로 보고 None 을 돌려줍니다. 절반 넘게 가려졌으면 광고가 하단을 덮은
    것이므로 전부 None 입니다. 관전 중인 팀의 TS/KS 줄만 광고 위로 나오는데, 이름 자리에는 광고 글자가 있습니다.
    """
    out: list[int | None] = []
    for i in range(slots["count"]):
        lines = {y: crop_box(frame, slot_field_box(slots, i, y, "tsks")) for y in slots["y_candidates"]}
        scores = {y: max(font.label_score(line, n) for n in ("TS", "KS")) for y, line in lines.items()}
        best = max(scores, key=scores.get)
        out.append(best if scores[best] >= font.min_score else None)
    return out if out.count(None) <= slots["count"] // 2 else [None] * slots["count"]


def split_values(img: np.ndarray, value_min: int, merge_gap: int, count: int = 2) -> list[np.ndarray]:
    """흰 값과 회색 라벨이 섞인 줄("TS 5.0 KS 4.0")에서 값 덩어리만 오른쪽부터 count 개 잘라냅니다.

    덩어리가 모자라면 어느 값인지 알 수 없으므로 모두 빈 크롭을 돌려줍니다.
    """
    cols = np.flatnonzero((to_gray(img) >= value_min).any(axis=0))
    groups: list[tuple[int, int]] = []
    for c in cols:
        if groups and c - groups[-1][1] <= merge_gap:
            groups[-1] = (groups[-1][0], c)
        else:
            groups.append((c, c))
    if len(groups) < count:
        return [_EMPTY] * count
    return [img[:, max(0, a - 3):b + 4] for a, b in groups[-count:]]


def number_fields(frame: np.ndarray, ig: dict, panel_ys: list[int | None]) -> dict[str, tuple[np.ndarray, str]]:
    """필드 키 → (크롭, 숫자 종류). 벤치마크도 이 함수로 같은 크롭을 얻습니다."""
    slots, lb = ig["slots"], ig["leaderboard"]
    tsks = slots["fields"]["tsks"]
    out: dict[str, tuple[np.ndarray, str]] = {}
    for i, y in enumerate(panel_ys):
        if y is None:
            continue
        line = crop_box(frame, slot_field_box(slots, i, y, "tsks"))
        ts, ks = split_values(line, tsks["value_min"], tsks["merge_gap"])
        out[f"slot{i + 1}.ts"] = (ts, tsks["kind"])
        out[f"slot{i + 1}.ks"] = (ks, tsks["kind"])
    for r in range(lb["rows"]):
        out[f"leaderboard{r + 1}.score"] = (crop_box(frame, row_box(lb, r, lb["score_box"])), lb["score_kind"])
    return out


def parse_round(text: str, pattern: str) -> int | None:
    m = re.search(pattern, text.upper())
    return int(m.group(1)) if m else None


def read_round(frame: np.ndarray, ig: dict, reader: Reader, font: GlyphFont | None) -> int | None:
    """라운드 숫자. 견본으로 확실히 읽히지 않을 때만 tesseract 로 "ROUND n" 을 읽습니다."""
    if font is not None:
        text = font.read(crop_box(frame, ig["round_digit_box"])).text
        if text.isdigit():
            return int(text)
    return parse_round(reader.read_text(crop_box(frame, ig["round_box"])), ig["round_pattern"])


def leaderboard_visible(frame: np.ndarray, lb: dict) -> bool:
    """1라운드에는 LEADERBOARD 대신 로고가 나오고, 광고가 덮을 때도 있습니다."""
    title = lb["title"]
    low, high = title["fraction"]
    return low <= color_fraction(crop_box(frame, row_box(lb, 0, title["box"])), title["hsv_low"], title["hsv_high"]) <= high


def find_eliminated(pairs: list[tuple[float | None, float | None]]) -> list[bool | None]:
    """탈락 여부를 TS - KS(지금 보장된 순위 점수)로 판정합니다.

    살아 있는 팀은 보장 점수가 모두 같고 가장 높습니다. 먼저 탈락한 팀일수록 낮습니다.
    해골 표시는 선수 한 명의 사망이나 부활 대기에도 나와서 쓰지 않습니다.
    """
    diffs = [None if ts is None or ks is None else ts - ks for ts, ks in pairs]
    known = [d for d in diffs if d is not None]
    out: list[bool | None] = []
    for d in diffs:
        if d is None:
            out.append(None)
        elif d < max(known):
            out.append(True)
        elif len(known) == len(diffs) or known.count(d) > 1:
            out.append(False)
        else:
            out.append(None)  # 읽지 못한 팀이 더 높을 수 있음
    return out


def placement_consistent(pairs: list[tuple[float, float]], points: list[int]) -> bool:
    """8팀의 TS - KS 가 순위 점수표와 맞는지. n팀이 남았으면 n명은 n위 점수, 나머지는 각자의 순위 점수입니다."""
    diffs = sorted((ts - ks for ts, ks in pairs), reverse=True)
    return any(diffs == [points[n - 1]] * n + points[n:] for n in range(1, len(points) + 1))


def read_ingame(
    frame: np.ndarray,
    ig: dict,
    reader: Reader,
    matcher: TeamMatcher,
    round_font: GlyphFont | None,
    pool: Executor,
) -> tuple[int | None, list[SlotReading], list[LeaderboardRow]]:
    slots, lb = ig["slots"], ig["leaderboard"]
    tsks = slots["fields"]["tsks"]
    font = reader.kinds[tsks["kind"]].font
    panel_ys = locate_panels_by_label(frame, slots, font) if font else locate_panels(frame, slots)
    show_board = leaderboard_visible(frame, lb)

    tasks = {"round": partial(read_round, frame, ig, reader, round_font)}
    for i, y in enumerate(panel_ys):
        if y is None:
            continue
        if font:
            line = crop_box(frame, slot_field_box(slots, i, y, "tsks"))
            tasks[f"slot{i + 1}.tsks"] = partial(
                reader.read_labeled, line, tsks["kind"], ["TS", "KS"], tsks["merge_gap"], tsks["label_gap"]
            )
        tasks[f"slot{i + 1}.name"] = partial(reader.read_text, crop_box(frame, slot_field_box(slots, i, y, "name")))
    for key, (img, kind) in number_fields(frame, ig, panel_ys).items():
        if (not font and key.startswith("slot")) or (show_board and key.startswith("leaderboard")):
            tasks[key] = partial(reader.read_number, img, kind)
    if show_board:
        for r in range(lb["rows"]):
            code_img = crop_box(frame, row_box(lb, r, lb["code_box"]))
            tasks[f"leaderboard{r + 1}.code"] = partial(reader.read_text, code_img, 7, CODE_WHITELIST)
    out = run_all(pool, tasks)

    pairs: list[tuple[NumberReading, NumberReading]] = []
    for i in range(slots["count"]):
        p = f"slot{i + 1}"
        if panel_ys[i] is None:
            pairs.append((HIDDEN, HIDDEN))
            continue
        pairs.append((out[f"{p}.tsks"]["TS"], out[f"{p}.tsks"]["KS"]) if font else (out[f"{p}.ts"], out[f"{p}.ks"]))
    eliminated = find_eliminated([(ts.value, ks.value) for ts, ks in pairs])
    names = [out.get(f"slot{i + 1}.name", "") for i in range(slots["count"])]
    slot_readings = []
    for i, (y, name, team) in enumerate(zip(panel_ys, names, matcher.match_all(names))):
        slot_readings.append(SlotReading(
            slot=i + 1, panel_y=y, team_id=team, team_raw=name,
            ts=pairs[i][0], ks=pairs[i][1], eliminated=eliminated[i],
        ))
    codes = [out[f"leaderboard{r + 1}.code"] for r in range(lb["rows"])] if show_board else []
    rows = [
        LeaderboardRow(rank=r, team_id=team, team_raw=code, score=out[f"leaderboard{r}.score"])
        for r, (code, team) in enumerate(zip(codes, matcher.match_all(codes)), start=1)
    ]
    if sum(row.score.value is None for row in rows) > len(rows) / 2:
        rows = []  # 광고 글자를 LEADERBOARD 제목으로 잘못 본 경우
    return out["round"], slot_readings, rows
