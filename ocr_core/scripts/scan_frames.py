"""1초 간격으로 뽑아 둔 프레임 폴더 전체를 OCR 로 읽어 JSONL 로 저장합니다.

    ffmpeg -i vod.mp4 -vf fps=1 -q:v 2 -start_number 0 frames/%05d.jpg
    python scripts/scan_frames.py frames --teams teams.json --out scan.jsonl

프레임마다 한 줄이고 순서는 파일 이름순입니다. 프로세스마다 OcrCore 를 하나씩 띄웁니다.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import asdict
from multiprocessing import Pool
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ocr_core import OcrCore  # noqa: E402
from ocr_core.teams import teams_from_request  # noqa: E402

_core: OcrCore | None = None


def _init(teams: list[dict] | None) -> None:
    global _core
    cv2.setNumThreads(1)
    os.environ["OMP_THREAD_LIMIT"] = "1"
    os.dup2(os.open(os.devnull, os.O_WRONLY), 2)  # 빈 크롭에서 나오는 tesseract 통계 출력을 숨김
    _core = OcrCore(teams=teams, workers=1)


def _scan(path: Path) -> str:
    r = _core.process(cv2.imread(str(path)))
    row = {"frame": path.stem, "ms": round(r.elapsed_ms, 1), "values": r.flat(), "review": r.review}
    row["death_notice"], row["deaths"] = r.death_notice, [asdict(d) for d in r.deaths]
    row["raw"] = {k: n.text for k, n in r.numbers().items()}
    return json.dumps(row, ensure_ascii=False)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("frames", type=Path)
    p.add_argument("--teams", type=Path, help="참가팀 JSON (백엔드 요청의 teams 와 같은 형식)")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--stop", type=int)
    p.add_argument("--procs", type=int, default=os.cpu_count())
    a = p.parse_args()

    teams = teams_from_request(json.loads(a.teams.read_text(encoding="utf-8"))["teams"]) if a.teams else None
    paths = sorted(a.frames.glob("*.jpg"))[a.start:a.stop]
    started = time.perf_counter()
    with Pool(a.procs, _init, (teams,)) as pool, a.out.open("w", encoding="utf-8") as f:
        for line in pool.imap(_scan, paths, chunksize=16):
            f.write(line + "\n")
    print(f"{len(paths)}장, {time.perf_counter() - started:.0f}초 → {a.out}")


if __name__ == "__main__":
    main()
