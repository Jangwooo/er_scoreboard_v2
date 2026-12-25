"""정답을 아는 프레임에서 숫자 견본(config/templates/glyphs/)과 사망 알림 견본(death/)을 만듭니다.

    python scripts/build_glyphs.py samples/videos/frames/eng
    python scripts/build_glyphs.py <프레임 폴더> --tables samples/super_masters_s13/results.yaml --font s13

둘째 형식은 순위표의 숫자 글꼴만 다른 대회용입니다. 집계 화면의 킬 점수와 총점, 누적 점수판은 글자 크기가 달라
<font>_kills, <font>_total, <font>_board 로 나눠 만듭니다.
정답 라벨을 번갈아 나눠 개발용(짝수 번째)만 씁니다. 나머지 절반은 정확도 채점용으로 남깁니다.
사망 알림도 1~3라운드 장면만 쓰고 나머지는 채점용으로 남깁니다.
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_finals import load_truth, results_truth  # noqa: E402

from ocr_core.board import RESULT_COLUMNS, ROWS, Board, Column  # noqa: E402
from ocr_core.config import Config  # noqa: E402
from ocr_core.deaths import find_skulls, ink_mask  # noqa: E402
from ocr_core.frame import crop_box, load_image, to_gray  # noqa: E402
from ocr_core.glyphs import FILE_NAMES, stretch  # noqa: E402
from ocr_core.ingame import isolate_round_digit, locate_panels  # noqa: E402
from ocr_core.layout import slot_field_box  # noqa: E402
from ocr_core.pipeline import OcrCore  # noqa: E402

Samples = dict[str, list[np.ndarray]]
MAX_VARIANTS = 5
TAG = 18  # 킬 로그의 해골과 번호 칸 크기
# 팀 번호 1~8 의 색 (BGR, 패널 강조선에서 잼). 번호 칸 표본을 나눌 때만 씀
TAG_COLORS = [(66, 14, 187), (38, 105, 190), (72, 136, 149), (81, 190, 80), (231, 101, 74), (227, 249, 181), (190, 165, 170), (171, 18, 132)]
TOP = 2  # 모은 표본에서 글자 윗변의 위치


def runs(gray: np.ndarray, ink_min: int) -> list[tuple[int, int]]:
    on = np.concatenate([[False], (gray >= ink_min).any(axis=0), [False]]).astype(np.int8)
    e = np.flatnonzero(np.diff(on))
    return list(zip(e[::2].tolist(), e[1::2].tolist()))


def collect(samples: Samples, gray: np.ndarray, rs: list[tuple[int, int]], names: list[str], ink_min: int = 150) -> None:
    if len(rs) != len(names):
        return  # 붙었거나 가려진 숫자는 견본으로 쓰지 않음
    rows = np.flatnonzero((gray[:, rs[0][0]:rs[-1][1]] >= ink_min).any(axis=1))
    gray = np.roll(gray, TOP - int(rows[0]), axis=0)  # 행마다 1px 안팎으로 어긋나 글자 윗변을 맞춤
    padded = cv2.copyMakeBorder(gray, 0, 0, 1, 1, cv2.BORDER_REPLICATE)
    for (a, b), name in zip(rs, names):
        samples[name].append(padded[:, a:b + 2])


def similarity(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.corrcoef(a.ravel(), b.ravel())[0, 1])


def save(samples: Samples, out: Path, ink_min: int) -> None:
    """글자마다 모양이 비슷한 표본끼리 묶어 평균 (글자 위치가 1px 미만으로 어긋나 모양이 여러 가지로 나옴).

    세로는 모든 숫자가 들어가는 범위 + 위아래 1px.
    """
    out.mkdir(parents=True, exist_ok=True)
    for f in out.glob("*.png"):
        f.unlink()
    means = {}
    for name, patches in samples.items():
        groups: list[list[np.ndarray]] = []
        for p in patches:
            for g in groups:
                if g[0].shape == p.shape and similarity(np.mean(g, axis=0), p) >= 0.97:
                    g.append(p)
                    break
            else:
                groups.append([p])
        groups.sort(key=len, reverse=True)
        kept = [g for i, g in enumerate(groups) if i == 0 or len(g) >= max(2, 0.05 * len(patches))][:MAX_VARIANTS]
        for i, g in enumerate(kept):
            means[name if name.startswith("label_") else f"{name}_{i + 1}"] = np.mean(g, axis=0)
            if name.startswith("label_"):
                break
        print(f"  {out.name}/{name}: 표본 {len(patches)}개 → 견본 {[len(g) for g in kept]}")
    digits = np.max([m.max(axis=1) for n, m in means.items() if not n.startswith("label_")], axis=0)
    rows = np.flatnonzero(digits >= ink_min)
    y0, y1 = max(0, rows[0] - 1), min(len(digits), rows[-1] + 2)
    for name, m in means.items():
        cv2.imwrite(str(out / f"{name}.png"), np.round(m[y0:y1]).astype(np.uint8))


def char(c: str) -> str:
    return FILE_NAMES.get(c, c)


def cell(frame: np.ndarray, board: Board, row: int, col: Column, half: int) -> np.ndarray:
    """표의 숫자 칸. 표본끼리 높이가 같도록 글자 높이 대신 정해진 높이(2 * half)로 자릅니다."""
    x, _, w, _ = board.number_box(row, col)
    return to_gray(crop_box(frame, [x, board.centers[row] - half, w, 2 * half]))


def build_notice(frames: Path, cfg: Config, death: dict, tag_frames: range) -> None:
    """처치자 없는 사망 한 건으로 상자 제목과 해골 견본을, 킬 로그가 나오는 tag_frames 로 팀 번호 칸 견본을 만듭니다."""
    notice = cfg.layout["ingame"]["death_notice"]
    box, feed, out = notice["box"], notice["feed"], cfg.base_dir / notice["templates"]
    out.mkdir(parents=True, exist_ok=True)
    x, y, w, h = box["title"]
    first, last = death["box"]
    masks = [
        ink_mask(crop_box(load_image(frames / f"{t:05d}.jpg"), [x + 6, y + 6, w - 12, h - 12]), box["ink_min"])
        for t in range(first, last + 1)
    ]
    cv2.imwrite(str(out / "title.png"), np.where(np.mean(masks, axis=0) >= 128, 255, 0).astype(np.uint8))

    t, sx, sy = death["skull"]
    seed = crop_box(load_image(frames / f"{t:05d}.jpg"), [sx, sy, TAG, TAG])
    skulls, tags = [], defaultdict(list)
    colors = np.array(TAG_COLORS)
    for t in tag_frames:
        area = crop_box(load_image(frames / f"{t:05d}.jpg"), feed["area"])
        for x, y in find_skulls(area, seed, feed["skull_threshold"]):
            x_tag = x + feed["skull_to_tag"]
            if (y - 6) % feed["row_height"] or y + TAG > area.shape[0] or x_tag + TAG > area.shape[1]:
                continue  # 밀려 올라가는 중인 줄은 쓰지 않음
            tag = area[y:y + TAG, x_tag:x_tag + TAG]
            inner = tag[1:-1, 1:-1]  # 맨 바깥은 압축 때문에 배경과 섞임
            edge = np.concatenate([e.reshape(-1, 3) for e in (inner[:2], inner[-2:], inner[:, :2], inner[:, -2:])])
            dist = np.abs(edge[None].astype(int) - colors[:, None]).max(axis=2)
            near = ((dist <= 45) & (dist == dist.min(axis=0))).mean(axis=1)
            order = np.argsort(near)
            if near[order[-1]] >= 0.7 and near[order[-1]] - near[order[-2]] >= 0.3:
                tags[int(order[-1]) + 1].append(tag)
                skulls.append(area[y:y + TAG, x:x + TAG])
    for name, patches in (("skull", skulls), *((f"tag_{n}", tags[n]) for n in range(1, 9))):
        if not patches:
            raise SystemExit(f"표본이 없어 견본을 만들 수 없습니다: {name}")
        cv2.imwrite(str(out / f"{name}.png"), np.round(np.mean(patches, axis=0)).astype(np.uint8))
    print(f"  death: 제목 {len(masks)}장, 해골 {len(skulls)}개, 번호 칸 { {n: len(tags[n]) for n in range(1, 9)} }")


def build_tables(core: OcrCore, frames: Path, rounds: dict, font: str) -> None:
    fonts = core.config.layout["glyphs"]["fonts"]
    samples: dict[str, Samples] = {name: defaultdict(list) for name in ("kills", "total", "board")}

    def add(name: str, frame: np.ndarray, board: Board, row: int, col: Column, value: float) -> None:
        spec, text = fonts[f"{font}_{name}"], f"{value:.1f}"
        gray = cell(frame, board, row, col, round(col.height * 0.8))
        gray = 255 - gray if spec.get("invert") else gray
        gray = stretch(gray) if spec.get("stretch") else gray
        collect(samples[name], gray, runs(gray, spec["ink_min"]), [char(c) for c in text[:-1]] + [text[-1] + "_small"], spec["ink_min"])

    for rnd in rounds.values():
        for screen, span, step in (("results", rnd["frames"], 2), ("ingame", rnd.get("board", (0, -1)), 12)):
            for t in range(span[0], span[1] + 1, step):
                frame = load_image(frames / f"{t:05d}.jpg")
                board = core.board.locate(frame, screen)
                for r, (_, kills, total) in enumerate(rnd["teams"] if board else []):
                    if screen == "ingame":
                        add("board", frame, board, r, board.numbers[-1], total)
                    else:
                        add("kills", frame, board, r, board.numbers[-2], kills)
                        add("total", frame, board, r, board.numbers[-1], total)
    for name, s in samples.items():
        spec = fonts[f"{font}_{name}"]
        save(s, core.config.path(spec["dir"]), spec["ink_min"])


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("frames", type=Path)
    p.add_argument("--tables", type=Path, help="집계 화면 정답 (rounds.<R>.frames, board, teams)")
    p.add_argument("--font", help="--tables 로 만들 글꼴 이름의 앞부분 (layout.yaml 의 glyphs.fonts)")
    a = p.parse_args()
    cfg = Config.load()
    if a.tables:
        build_tables(OcrCore(cfg), a.frames, yaml.safe_load(a.tables.read_text(encoding="utf-8"))["rounds"], a.font)
        return
    ig = cfg.layout["ingame"]
    core = OcrCore(cfg)  # 표의 위치를 찾는 데 씀
    fonts = cfg.layout["glyphs"]["fonts"]
    truth, hidden, rounds, spec = load_truth()
    tsks, board, table, rnds = (defaultdict(list) for _ in range(4))

    for t in sorted(spec["ingame"])[::2]:
        want, skip = truth[t], hidden[t]
        frame = load_image(a.frames / f"{t:05d}.jpg")
        if box := isolate_round_digit(frame, ig["round_digit"]):
            x, y, w, _ = box
            gray = to_gray(crop_box(frame, [x - 4, y - 7, w + 8, 28]))
            collect(rnds, gray, runs(gray, fonts["round"]["ink_min"]), [str(want["round"])])
        ink = fonts["tsks"]["ink_min"]
        for i, y in enumerate(locate_panels(frame, ig["slots"])):
            keys = [f"slot{i + 1}.ts", f"slot{i + 1}.ks"]
            if skip & set(keys):
                continue
            gray = to_gray(crop_box(frame, slot_field_box(ig["slots"], i, y, "tsks")))
            texts = ["0" if want[k] == 0 else f"{want[k]:.1f}" for k in keys]
            rs = runs(gray, ink)[-sum(map(len, texts)):]
            collect(tsks, gray, rs, [char(c) for c in "".join(texts)])
            if len(rs) != sum(map(len, texts)):
                continue
            for name, first, left in (("TS", 0, None), ("KS", len(texts[0]), len(texts[0]) - 1)):
                x1 = rs[first][0] - 2  # 흰 글자의 번짐을 피해 라벨만
                x0 = rs[left][1] + 2 if left is not None else x1 - 24
                part = gray[:, max(0, x0):x1]
                cols = np.flatnonzero((part >= 105).any(axis=0))
                if cols.size and 12 <= cols[-1] - cols[0] <= 18:
                    top = np.flatnonzero((gray[:, rs[first][0]:rs[first][1]] >= 150).any(axis=1))[0]
                    tsks[f"label_{name}"].append(np.roll(part, TOP - int(top), axis=0)[:, cols[0]:cols[-1] + 1])
        if want["round"] > 1 and not skip and (found := core.board.locate(frame, "ingame")):
            for r in range(ROWS):
                gray = cell(frame, found, r, found.numbers[-1], 11)
                v = want[f"leaderboard{r + 1}.score"]
                collect(board, gray, runs(gray, fonts["leaderboard"]["ink_min"]), [char(c) for c in (f"{v:.1f}" if v % 1 else f"{v:.0f}")])

    for rnd in (1, 3, 5, 7):
        want = results_truth(rounds[rnd])
        lo, hi = rounds[rnd]["frames"]
        for t in range(lo + 10, hi - 5, 4):
            frame = load_image(a.frames / f"{t:05d}.jpg")
            found = core.board.locate(frame, "results")
            for r in range(ROWS if found else 0):
                for name, col in zip(RESULT_COLUMNS, found.numbers[-2:]):
                    gray = 255 - cell(frame, found, r, col, 23)
                    text = f"{want[f'results{r + 1}.{name}']:.1f}"
                    names = [char(c) for c in text[:-1]] + [text[-1] + "_small"]  # 소수 자리는 작은 글자
                    collect(table, gray, runs(gray, fonts["results"]["ink_min"]), names)

    for name, samples in (("tsks", tsks), ("leaderboard", board), ("results", table), ("round", rnds)):
        save(samples, cfg.path(fonts[name]["dir"]), fonts[name]["ink_min"])
    labeled = [t for t, (rnd, *_) in spec["ingame"].items() if rnd <= 3]
    build_notice(a.frames, cfg, spec["deaths"][0], range(min(labeled), max(labeled), 2))


if __name__ == "__main__":
    main()
