"""layout.yaml 의 박스를 실제 프레임 위에 그려 좌표 보정을 돕습니다.

    python scripts/draw_layout.py samples/ingame_01.png --out /tmp/overlay.png [--crop x,y,w,h]

색: 노랑=화면 분류 probe, 하늘=슬롯 강조선 후보, 초록=슬롯 필드(선택된 위치),
    분홍=인게임 리더보드, 주황=집계표 (둘 다 LEADERBOARD 글자로 찾은 위치), 흰색=라운드 박스
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ocr_core.board import ROWS  # noqa: E402
from ocr_core.cli import parse_box  # noqa: E402
from ocr_core.config import Config  # noqa: E402
from ocr_core.frame import load_image, normalize  # noqa: E402
from ocr_core.ingame import locate_panels  # noqa: E402
from ocr_core.layout import slot_box, slot_field_box  # noqa: E402
from ocr_core.pipeline import OcrCore  # noqa: E402

YELLOW, CYAN, GREEN, PINK, ORANGE, WHITE = (0, 255, 255), (255, 255, 0), (0, 255, 0), (255, 0, 255), (0, 140, 255), (255, 255, 255)


def rect(img, box, color, label=""):
    x, y, w, h = box
    cv2.rectangle(img, (x, y), (x + w, y + h), color, 1)
    if label:
        cv2.putText(img, label, (x, max(10, y - 3)), cv2.FONT_HERSHEY_SIMPLEX, 0.35, color, 1, cv2.LINE_AA)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("image")
    parser.add_argument("--out", required=True)
    parser.add_argument("--config")
    parser.add_argument("--crop", type=parse_box)
    args = parser.parse_args()

    cfg = Config.load(args.config)
    L = cfg.layout
    frame = normalize(load_image(args.image), cfg.frame_size, args.crop)
    canvas = frame.copy()

    for screen, s in L["classifier"]["screens"].items():
        for p in s["probes"]:
            rect(canvas, p["box"], YELLOW, f"{screen}.{p['name']}")

    ig = L["ingame"]
    rect(canvas, ig["round_box"], WHITE, "round")
    rect(canvas, ig["round_digit"]["box"], WHITE)
    slots = ig["slots"]
    for i in range(slots["count"]):
        for y in slots["y_candidates"]:
            rect(canvas, slot_box(slots, i, y, slots["anchor"]["strip"]), CYAN)
    for i, y in enumerate(locate_panels(frame, slots)):
        for field in slots["fields"]:
            rect(canvas, slot_field_box(slots, i, y, field), GREEN, f"{i + 1}.{field}")
    with OcrCore(cfg) as core:  # 순위표는 좌표 설정이 없으므로 찾은 위치를 그림
        for screen, color in (("ingame", PINK), ("results", ORANGE)):
            board = core.board.locate(frame, screen)
            if board is None:
                continue
            rect(canvas, board.title, color, f"{screen} board")
            for r in range(ROWS):
                rect(canvas, board.name_box(r, board.names[0]), color, f"{r + 1}")
                for col in board.numbers:
                    rect(canvas, board.number_box(r, col), color)

    cv2.imwrite(args.out, canvas)
    print(f"저장: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
