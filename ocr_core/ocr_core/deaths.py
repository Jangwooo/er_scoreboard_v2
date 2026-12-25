"""처치자 없는 사망(금지구역, 야생 동물 등) 감지. 죽은 선수의 팀이 감점을 받습니다 (docs/rule.md).

- 킬 로그(우상단): 처치자의 번호 칸이 없는 줄이 그 사망입니다. 약 7초 남아 있습니다.

      금지구역 (해골) [5] DG_Curry            ← 처치자 없음. 왼쪽 글자가 원인
      [7] GNS_Luminal (해골) [1] BS_Hare     ← 일반 킬
      전멸 (해골) [5] Daegu Guardians        ← 팀 전멸 안내. 왼쪽 글자가 빨간색

- 알림 상자: 화면 왼쪽 가운데에 "플레이어 사망 / 원인: 금지구역" 이 약 3초 나옵니다. 일반 킬에는 나오지 않습니다.
  위치가 고정이고 원인이 달라도 제목은 같으므로 제목만 견본과 비교합니다. 상자에는 팀이 나오지 않습니다.

상자는 화면 분할에 가려져 놓칠 수 있어서 킬 로그를 항상 읽고, 상자는 킬 로그가 맞는지 확인하는 데 씁니다.
라이브 화질에서는 처치자의 번호 칸이 뭉개져 안 보이기도 하므로, 일반 킬 줄도 함께 돌려주어
뒤에서(pipeline, changes) 처치자 이름과 다른 프레임의 결과로 걸러 냅니다.
팀은 번호 칸으로 슬롯을 찾아 정합니다. 점수를 얼마나 뺄지는 백엔드가 정합니다.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .frame import crop_box, to_gray


@dataclass(frozen=True)
class FeedLine:
    slot: int  # 죽은 선수의 팀 번호 (패널 슬롯)
    name: np.ndarray  # 선수 이름 크롭
    left: np.ndarray  # 해골 왼쪽 글자(원인 또는 처치자 이름) 크롭
    has_killer: bool  # 처치자의 번호 칸이 보임


def ink_mask(img: np.ndarray, ink_min: int) -> np.ndarray:
    return cv2.inRange(to_gray(img), ink_min, 255)


class DeathNotice:
    def __init__(self, cfg: dict, base_dir: Path):
        self.box, self.feed = cfg["box"], cfg["feed"]
        folder = base_dir / cfg["templates"]
        self.title = self._load(folder / "title.png", cv2.IMREAD_GRAYSCALE)
        self.skull = self._load(folder / "skull.png", cv2.IMREAD_COLOR)
        self.tags = {n: self._load(folder / f"tag_{n}.png", cv2.IMREAD_COLOR) for n in range(1, 9)}

    @staticmethod
    def _load(path: Path, flag: int) -> np.ndarray:
        img = cv2.imread(str(path), flag)
        if img is None:
            raise FileNotFoundError(f"사망 알림 견본이 없습니다: {path}")
        return img

    def visible(self, frame: np.ndarray) -> bool:
        area = ink_mask(crop_box(frame, self.box["title"]), self.box["ink_min"])
        if area.max() == area.min():
            return False
        return float(cv2.matchTemplate(area, self.title, cv2.TM_CCOEFF_NORMED).max()) >= self.box["threshold"]

    def lines(self, frame: np.ndarray) -> list[FeedLine]:
        """선수가 죽은 줄. 위에서 아래 순서. 팀 전멸 안내는 뺍니다."""
        area = crop_box(frame, self.feed["area"])
        h = self.skull.shape[0]
        out = []
        for x, y in find_skulls(area, self.skull, self.feed["skull_threshold"]):
            row = area[max(0, y - 2):y + h + 2]
            tag_x = x + self.feed["skull_to_tag"]
            slot = self._tag(row[:, max(0, tag_x - 3):tag_x + h + 3], self.feed["tag_threshold"])
            killer = self._tag(row[:, :max(0, x - 2)], self.feed["killer_threshold"])
            if slot and self._has_cause(area[y:y + h, :max(0, x - 2)]):
                text = area[max(0, y - 1):y + h + 1]
                left = text[:, max(0, x - 2 - self.feed["left_width"]):max(0, x - 2)]
                out.append(FeedLine(slot, text[:, tag_x + h + 2:], left, killer is not None))
        return out

    def _tag(self, img: np.ndarray, threshold: float) -> int | None:
        """번호 칸이 있으면 그 번호. 칸의 색이 맞는 위치에서만 숫자 모양을 비교합니다."""
        score, slot = max((self._tag_score(img, tag), slot) for slot, tag in self.tags.items())
        return slot if score >= threshold else None

    def _tag_score(self, img: np.ndarray, tag: np.ndarray) -> float:
        h, w = tag.shape[:2]
        if img.shape[0] < h or img.shape[1] < w:
            return 0.0
        res = cv2.matchTemplate(img, tag, cv2.TM_CCOEFF_NORMED)
        mean = cv2.boxFilter(img.astype(np.float32), -1, (w, h), anchor=(0, 0), borderType=cv2.BORDER_REPLICATE)
        off = np.abs(mean[:res.shape[0], :res.shape[1]] - tag.mean(axis=(0, 1))).max(axis=2)
        return float(np.where(off <= self.feed["color_tolerance"], res, 0).max())

    def _has_cause(self, left: np.ndarray) -> bool:
        """해골 바로 왼쪽에 흰 글자가 있는지. '전멸' 은 빨간 글자라서 걸러집니다."""
        text = left[:, -self.feed["cause_width"]:]
        return bool(text.size) and float((text.min(axis=2) >= self.feed["cause_ink_min"]).mean()) >= self.feed["cause_fill"]


def find_skulls(area: np.ndarray, skull: np.ndarray, threshold: float) -> list[tuple[int, int]]:
    """킬 로그의 해골 위치 (x, y). 위에서 아래 순서."""
    res = cv2.matchTemplate(area, skull, cv2.TM_CCOEFF_NORMED)
    h, w = skull.shape[:2]
    found = []
    while res.max() >= threshold:
        y, x = np.unravel_index(int(res.argmax()), res.shape)
        found.append((int(x), int(y)))
        res[max(0, y - h // 2):y + h // 2, max(0, x - w):x + w] = -1
    return sorted(found, key=lambda p: p[1])
