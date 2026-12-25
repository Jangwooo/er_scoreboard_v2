"""글자 견본 비교로 숫자를 읽습니다.

중계 오버레이는 글꼴·크기·위치가 고정이라, 글자를 하나씩 잘라 견본과 비교하는 편이 tesseract 보다 정확하고 빠릅니다.
견본은 scripts/build_glyphs.py 가 정답을 아는 프레임에서 평균을 내 만듭니다 (config/templates/glyphs/<글꼴>/).

아이콘 등에 가려 조금이라도 모양이 다르면 읽지 않습니다(None). 추측하지 않는 것이 원칙입니다.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .frame import to_gray

FILE_NAMES = {".": "dot"}  # 파일 이름으로 쓸 수 없는 글자
Run = tuple[int, int]  # 글자가 있는 열 구간 [x0, x1)


@dataclass(frozen=True)
class Glyph:
    text: str
    image: np.ndarray  # 좌우 1px 여백을 포함한 견본

    @property
    def ink(self) -> int:
        return self.image.shape[1] - 2


@dataclass(frozen=True)
class GlyphText:
    text: str
    score: float  # 가장 안 맞는 글자의 상관계수. 읽지 못하면 0


UNREADABLE = GlyphText("", 0.0)


def stretch(gray: np.ndarray) -> np.ndarray:
    """가장 밝은 점을 255 로 맞춤. 1위 줄처럼 색이 달라 어두운 칸도 같은 ink_min 으로 글자를 찾기 위해 씁니다."""
    return cv2.convertScaleAbs(gray, alpha=255 / max(1, int(gray.max()))) if gray.size else gray


class GlyphFont:
    """글꼴 하나의 견본 모음."""

    def __init__(self, path: Path, ink_min: int, min_score: float, min_margin: float, invert: bool = False, label_min_score: float | None = None,
                 stretch: bool = False, always_decimal: bool = False, dot_min_score: float | None = None):
        self.dot_min_score = min_score if dot_min_score is None else dot_min_score
        self.stretch, self.always_decimal = stretch, always_decimal
        self.label_min_score = min_score if label_min_score is None else label_min_score
        self.ink_min, self.min_score, self.min_margin, self.invert = ink_min, min_score, min_margin, invert
        self.glyphs: list[Glyph] = []
        self.labels: dict[str, np.ndarray] = {}  # 숫자 앞의 회색 라벨 (TS, KS)
        names = {v: k for k, v in FILE_NAMES.items()}
        for f in sorted(path.glob("*.png")):
            img = cv2.imread(str(f), cv2.IMREAD_GRAYSCALE)
            if f.stem.startswith("label_"):
                self.labels[f.stem.removeprefix("label_")] = img
            else:  # 한 글자에 견본이 여러 개면 5_1, 5_2, 5_small_1 처럼 밑줄 뒤에 구분을 붙임
                stem = f.stem.split("_")[0]
                self.glyphs.append(Glyph(names.get(stem, stem), img))
        if not self.glyphs:
            raise FileNotFoundError(f"글자 견본이 없습니다: {path}")
        self.max_ink = max(g.ink for g in self.glyphs)

    def prepare(self, img: np.ndarray) -> np.ndarray:
        gray = to_gray(img)
        gray = cv2.bitwise_not(gray) if self.invert else gray
        return stretch(gray) if self.stretch else gray

    def runs(self, gray: np.ndarray, ink_min: int | None = None) -> list[Run]:
        """글자가 있는 열 구간. 글자 사이에는 어두운 열이 1px 이상 있습니다."""
        on = np.concatenate([[False], (gray >= (ink_min or self.ink_min)).any(axis=0), [False]]).astype(np.int8)
        edges = np.flatnonzero(np.diff(on))
        return [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2])]

    def _score(self, gray: np.ndarray, x: int, glyph: Glyph) -> float:
        """x 에서 시작하는 글자와 견본의 상관계수. 좌우 1px, 상하는 크롭 안에서 움직여 봅니다."""
        h, w = glyph.image.shape
        x0, x1 = x - 2, x - 2 + w + 2
        left, right = max(0, -x0), max(0, x1 - gray.shape[1])
        patch = gray[:, max(0, x0):min(gray.shape[1], x1)]
        if left or right:
            patch = cv2.copyMakeBorder(patch, 0, 0, left, right, cv2.BORDER_REPLICATE)
        if patch.shape[0] < h or patch.shape[1] < w or patch.max() == patch.min():
            return 0.0
        return float(cv2.matchTemplate(patch, glyph.image, cv2.TM_CCOEFF_NORMED).max())

    def _limit(self, text: str) -> float:
        return self.dot_min_score if text == "." else self.min_score

    def _match(self, gray: np.ndarray, run: Run) -> GlyphText:
        """글자 한 개. 2등과 차이가 작으면 읽지 않습니다."""
        x0, x1 = run
        best: dict[str, float] = {}
        for g in self.glyphs:
            if abs(g.ink - (x1 - x0)) <= 2:
                best[g.text] = max(best.get(g.text, 0.0), self._score(gray, x0, g))
        ranked = sorted(best.items(), key=lambda kv: -kv[1])
        if not ranked or ranked[0][1] < self._limit(ranked[0][0]):
            return UNREADABLE
        if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < self.min_margin:
            return UNREADABLE
        return GlyphText(*ranked[0])

    def _read_run(self, gray: np.ndarray, run: Run, done: dict[int, GlyphText] | None = None) -> GlyphText:
        """덩어리 하나. done 은 덩어리 안의 시작 위치 → 거기부터 끝까지 읽은 결과입니다.

        같은 위치를 다시 계산하면 폭 1px 인 소수점이 어디에나 맞는 가로줄에서 경우의 수가 폭발해 끝나지 않습니다.
        """
        done = {} if done is None else done
        if run[0] not in done:
            done[run[0]] = self._split_run(gray, run, done)
        return done[run[0]]

    def _split_run(self, gray: np.ndarray, run: Run, done: dict[int, GlyphText]) -> GlyphText:
        single = self._match(gray, run)
        if single.score or run[1] - run[0] <= self.max_ink:
            return single
        # 압축 때문에 붙은 글자: 왼쪽부터 견본 폭만큼 떼어 보고 가장 잘 맞는 조합을 고름
        best = UNREADABLE
        for g in self.glyphs:
            cut = run[0] + g.ink
            if cut >= run[1] or self._score(gray, run[0], g) < self._limit(g.text):
                continue
            head = self._match(gray, (run[0], cut))
            for start in (cut, cut + 1):
                tail = self._read_run(gray, (start, run[1]), done) if head.score and start < run[1] else UNREADABLE
                if tail.score and min(head.score, tail.score) > best.score:
                    best = GlyphText(head.text + tail.text, min(head.score, tail.score))
        return best

    def read_runs(self, gray: np.ndarray, runs: list[Run]) -> GlyphText:
        text, score = "", 1.0
        for run in runs:
            r = self._read_run(gray, run)
            if not r.score:
                return UNREADABLE
            text, score = text + r.text, min(score, r.score)
        return GlyphText(text, score) if text else UNREADABLE

    def read(self, img: np.ndarray) -> GlyphText:
        """칸 전체. 밝은 덩어리가 하나라도 숫자가 아니면 읽지 않습니다."""
        gray = self.prepare(img)
        text = self.read_runs(gray, self.runs(gray)) if gray.size else UNREADABLE
        if self.always_decimal and "." not in text.text:  # 20.0 으로 쓰는 글꼴에서 흐린 소수점을 놓치면 200 이 됨
            return UNREADABLE
        return text

    def label_score(self, img: np.ndarray, name: str) -> float:
        """라벨이 이 줄에 보이는 정도. 패널의 세로 위치를 찾을 때 씁니다."""
        gray, label = self.prepare(img), self.labels[name]
        if gray.shape[0] < label.shape[0] or gray.shape[1] < label.shape[1] or gray.max() == gray.min():
            return 0.0
        return float(cv2.matchTemplate(gray, label, cv2.TM_CCOEFF_NORMED).max())

    def read_labeled(self, img: np.ndarray, names: list[str], digit_gap: int, label_gap: int) -> dict[str, GlyphText]:
        """ "TS 5.0 KS 4.0" 처럼 오른쪽 정렬된 [회색 라벨][흰 값] 줄을 오른쪽부터 읽습니다.

        값 바로 왼쪽에 라벨이 보일 때만 값을 믿습니다. 앞자리가 가려져 10.5 가 0.5 로 읽히는 것을 막습니다.
        """
        gray = self.prepare(img)
        out = {n: UNREADABLE for n in names}
        runs = self.runs(gray) if gray.size else []
        for i, name in enumerate(reversed(names)):
            number: list[Run] = []
            while runs and (not number or number[0][0] - runs[-1][1] <= digit_gap):
                number.insert(0, runs.pop())
            if not number:
                break
            label = self.labels[name]
            lx1 = number[0][0]
            lx0 = max(0, lx1 - label.shape[1] - label_gap)
            area = gray[:, lx0:lx1]
            if area.shape[1] < label.shape[1] or area.max() == area.min():
                break
            res = cv2.matchTemplate(area, label, cv2.TM_CCOEFF_NORMED)
            if res.max() < self.label_min_score:
                break  # 라벨이 안 보이면 그 왼쪽 값의 위치도 알 수 없음
            out[name] = self.read_runs(gray, number)
            label_x = lx0 + int(res.max(axis=0).argmax())
            runs = [r for r in runs if r[1] <= label_x + 1]
            if i + 1 < len(names) and (not runs or label_x - runs[-1][1] > label_gap):
                break  # 다음 값이 라벨 바로 옆에 없음
        return out
