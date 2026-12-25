"""정답 라벨 파일(samples/labels.yaml 등) 로드. 회귀 테스트와 벤치마크가 함께 씁니다."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass
class FrameLabel:
    image: Path
    crop: tuple[int, int, int, int] | None
    expected: dict[str, object]  # FrameResult.flat() 의 키 → 정답
    teams: Path | None = None  # 참가팀 목록(백엔드 요청 형식). 없으면 config/teams.yaml


def load_labels(path: str | Path) -> list[FrameLabel]:
    path = Path(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [
        FrameLabel(
            image=path.parent / f["image"],
            crop=tuple(f["crop"]) if f.get("crop") else None,
            expected=f.get("expected") or {},
            teams=path.parent / data["teams"] if data.get("teams") else None,
        )
        for f in data.get("frames") or []
    ]
