"""실제 중계 프레임 회귀 테스트. samples/ 의 라벨 파일마다 그 대회의 참가팀으로 읽습니다.

방송 화면은 git 에 올리지 않으므로 이미지가 없는 환경에서는 건너뜁니다.
"""

import json
from functools import lru_cache
from pathlib import Path

import pytest
from conftest import requires_tesseract

from ocr_core.config import Config
from ocr_core.frame import load_image
from ocr_core.labels import load_labels
from ocr_core.pipeline import OcrCore
from ocr_core.teams import teams_from_request

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
FRAMES = [f for name in ("labels.yaml", "super_masters_s13/labels.yaml") if (SAMPLES / name).exists() for f in load_labels(SAMPLES / name)]


@pytest.fixture(scope="module")
def core_for():
    cores = []

    @lru_cache
    def make(teams: Path | None) -> OcrCore:
        cores.append(OcrCore(Config.load(), teams=teams_from_request(json.loads(teams.read_text(encoding="utf-8"))["teams"]) if teams else None))
        return cores[-1]

    yield make
    for core in cores:
        core.close()


@requires_tesseract
@pytest.mark.skipif(not FRAMES, reason="samples/ 에 라벨 없음")
@pytest.mark.parametrize("label", FRAMES, ids=[f.image.name for f in FRAMES])
def test_sample_frame(core_for, label):
    if not label.image.exists():
        pytest.skip(f"샘플 이미지 없음: {label.image.name}")
    flat = core_for(label.teams).process(load_image(label.image), label.crop).flat()
    wrong = {k: (exp, flat.get(k)) for k, exp in label.expected.items() if flat.get(k) != exp}
    assert not wrong, f"정답과 다른 필드 (정답, 읽음): {wrong}"
