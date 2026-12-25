"""숫자·텍스트 읽기.

글자 견본이 있는 칸은 glyphs.py 로 읽고, 견본이 없는 칸만 아래처럼 tesseract 로 읽습니다.
순위표는 대회마다 글꼴이 달라서 read_column 이 맞는 견본을 고르고, 없으면 정수부와 소수부를 나눠 읽습니다.

빠른 경로: 타이트 크롭 → 4배 확대 → Otsu 이진화 → tesseract psm 7.
빠른 경로의 결과가 형식 검증에 실패하면 psm 13 을 포함한 변형들로 다수결합니다.
같은 바이트의 크롭은 캐시에서 바로 돌려줍니다.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import threading
from collections import Counter, OrderedDict
from dataclasses import dataclass
from typing import Callable

import cv2
import numpy as np

from .frame import to_gray
from .glyphs import GlyphFont, GlyphText
from .models import NumberReading
from .tessapi import Word, parse_tsv

DIGIT_WHITELIST = "0123456789."

# (전처리된 이미지, psm, whitelist) → 인식 문자열
OcrFn = Callable[[np.ndarray, int, str | None], str]


@dataclass(frozen=True)
class Variant:
    name: str
    psm: int = 7
    scale: int = 4
    otsu: bool = True
    tight: bool = True


FAST = Variant("otsu_psm7_tight")
FALLBACK = (
    Variant("otsu_psm13_tight", psm=13),  # 굵은 글자는 psm 13 에서만 읽히는 경우가 있음
    Variant("otsu_psm7_x8", scale=8),
    Variant("otsu_psm13_x8", psm=13, scale=8),
    Variant("otsu_psm7_loose", tight=False),
)
# 벤치마크에서 비교하는 변형 전체. 비-Otsu 는 가장 불안정해 비교용으로만 둠
BENCHMARK_VARIANTS = (Variant("fixed_psm7_loose", otsu=False, tight=False), FAST, *FALLBACK)


@dataclass(frozen=True)
class NumberKind:
    pattern: re.Pattern
    max: float
    fonts: tuple[GlyphFont, ...] = ()  # 글자 견본. 없으면 tesseract 로 읽음

    @property
    def font(self) -> GlyphFont | None:
        return self.fonts[0] if self.fonts else None

    def parse(self, text: str) -> float | None:
        """형식(소수점 유무 등)과 범위를 검증합니다. 48.5 → 485 같은 오인식을 여기서 거릅니다."""
        t = text.replace(" ", "").replace(",", ".").strip()
        if not self.pattern.fullmatch(t):
            return None
        value = float(t)
        return value if value <= self.max else None


class Tesseract:
    """tesseract CLI 호출. 이미지는 stdin 으로 넘겨 임시 파일을 만들지 않습니다."""

    def __init__(self, cmd: str = "tesseract", lang: str = "eng", timeout: float = 10.0):
        self.cmd = cmd
        self.lang = lang
        self.timeout = timeout
        # 필드를 스레드로 병렬 처리하므로 tesseract 내부 멀티스레드는 끔
        self._env = {**os.environ, "OMP_THREAD_LIMIT": "1"}

    @staticmethod
    def available(cmd: str = "tesseract") -> bool:
        return shutil.which(cmd) is not None

    def __call__(self, img: np.ndarray, psm: int, whitelist: str | None = None) -> str:
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            return ""
        args = [self.cmd, "stdin", "stdout", "-l", self.lang, "--psm", str(psm)]
        if whitelist:
            args += ["-c", f"tessedit_char_whitelist={whitelist}"]
        r = subprocess.run(args, input=buf.tobytes(), capture_output=True, timeout=self.timeout, env=self._env)
        return r.stdout.decode("utf-8", "replace").strip()

    def words(self, img: np.ndarray, psm: int = 11) -> list[Word]:
        ok, buf = cv2.imencode(".png", img)
        args = [self.cmd, "stdin", "stdout", "-l", self.lang, "--psm", str(psm), "tsv"]
        r = subprocess.run(args, input=buf.tobytes(), capture_output=True, timeout=self.timeout, env=self._env)
        return parse_tsv(r.stdout.decode("utf-8", "replace"))


_NOTHING = NumberReading(None, "", 0.0, None)


def make_tesseract(settings: dict) -> tuple[OcrFn, str | None]:
    """layout.yaml 의 tesseract 설정으로 OCR 함수를 만듭니다. (OCR 함수, 경고 또는 None).

    backend: lib → libtesseract 를 프로세스 안에 띄워 두고 재사용 (기본, 빠름)
    backend: cli → 호출마다 tesseract 프로세스 실행 (느림, 비교·디버깅용)
    """
    from .tessapi import TesseractLib

    settings = dict(settings)
    backend = settings.pop("backend", "lib")
    if backend == "lib":
        if TesseractLib.available():
            return TesseractLib(lang=settings.get("lang", "eng")), None
        return Tesseract(**settings), "libtesseract 를 찾지 못해 tesseract CLI 로 읽습니다 (느림)"
    if backend == "cli":
        return Tesseract(**settings), None
    raise ValueError(f"알 수 없는 tesseract backend: {backend}")


def _foreground_mask(gray: np.ndarray) -> np.ndarray:
    _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if np.count_nonzero(mask) > mask.size / 2:  # 글자를 소수 클래스로 봄
        mask = cv2.bitwise_not(mask)
    return mask


def tight_crop(gray: np.ndarray, pad: int = 3) -> np.ndarray:
    """글자에만 맞춰 자릅니다. 박스 가장자리에 닿은 성분(테두리, 이웃 칸)은 버립니다.

    주변 여백과 테두리가 임계값과 인식을 흔들어 5.5 가 9.5 로 읽히던 문제를 막습니다.
    """
    if gray.size == 0:
        return gray
    mask = _foreground_mask(gray)
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    h, w = mask.shape
    x0, y0, x1, y1 = w, h, 0, 0
    for i in range(1, n):
        x, y, cw, ch, area = stats[i]
        if x == 0 or y == 0 or x + cw >= w or y + ch >= h or area < 2:
            continue
        x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x + cw), max(y1, y + ch)
    if x1 <= x0 or y1 <= y0:
        return gray
    return gray[max(0, y0 - pad):min(h, y1 + pad), max(0, x0 - pad):min(w, x1 + pad)]


def preprocess(img: np.ndarray, variant: Variant) -> np.ndarray:
    """흰 배경에 검은 글자인 이진 이미지로 만듭니다."""
    gray = to_gray(img)
    if variant.tight:
        gray = tight_crop(gray)
    gray = cv2.resize(gray, None, fx=variant.scale, fy=variant.scale, interpolation=cv2.INTER_CUBIC)
    flag = cv2.THRESH_BINARY + (cv2.THRESH_OTSU if variant.otsu else 0)
    _, binary = cv2.threshold(gray, 127, 255, flag)
    if np.count_nonzero(binary) < binary.size / 2:  # 밝은 글자 → 반전
        binary = cv2.bitwise_not(binary)
    return cv2.copyMakeBorder(binary, 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=255)


def split_decimal(img: np.ndarray, scale: int = 4) -> tuple[np.ndarray, int, np.ndarray | None] | None:
    """처음 보는 글꼴의 "16.5" 를 (정수부, 정수부 글자 수, 소수부 또는 None) 으로 나눕니다. 검은 글자, 흰 바탕.

    tesseract 는 작은 소수점을 자주 빠뜨려 1.5 를 15 로 읽습니다. 그래서 소수점은 모양으로 찾습니다.
    소수점이 안 보이는데 글자 높이가 서로 다르면(작은 소수부) 읽지 않습니다.
    """
    gray = tight_crop(to_gray(img))
    if min(gray.shape[:2]) < 4:
        return None
    gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    mask = _foreground_mask(gray)
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    parts = sorted((tuple(int(v) for v in s[:4]) for s in stats[1:] if s[4] >= 4), key=lambda p: p[0])
    if not parts:
        return None
    tallest = max(p[3] for p in parts)
    digits = [p for p in parts if p[3] >= 0.45 * tallest]
    base = max(p[1] + p[3] for p in digits)
    dots = [p for p in parts if p[3] <= 0.3 * tallest and p[2] <= 0.35 * tallest and p[1] + p[3] >= base - 0.2 * tallest]
    dots = [d for d in dots if d[2] * d[3] >= 0.004 * tallest * tallest and digits[0][0] < d[0] < digits[-1][0]]

    def crop(ps: list[tuple[int, int, int, int]]) -> np.ndarray:
        x0, y0 = min(p[0] for p in ps), min(p[1] for p in ps)
        x1, y1 = max(p[0] + p[2] for p in ps), max(p[1] + p[3] for p in ps)
        return cv2.copyMakeBorder(cv2.bitwise_not(mask[y0:y1, x0:x1]), 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)

    if not dots:
        return (crop(digits), len(digits), None) if min(p[3] for p in digits) >= 0.88 * tallest else None
    dot = max(dots, key=lambda p: p[0])
    whole, part = [p for p in digits if p[0] < dot[0]], [p for p in digits if p[0] > dot[0]]
    return (crop(whole), len(whole), crop(part)) if whole and len(part) == 1 else None


class _LRU:
    def __init__(self, size: int):
        self.size = size
        self.data: OrderedDict = OrderedDict()
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            if key not in self.data:
                return None
            self.data.move_to_end(key)
            return self.data[key]

    def put(self, key, value) -> None:
        with self.lock:
            self.data[key] = value
            self.data.move_to_end(key)
            if len(self.data) > self.size:
                self.data.popitem(last=False)


def _key(img: np.ndarray, tag: str) -> str:
    h = hashlib.sha1(np.ascontiguousarray(img).tobytes())
    h.update(f"{img.shape}|{tag}".encode())
    return h.hexdigest()


class Reader:
    def __init__(self, ocr: OcrFn, kinds: dict[str, NumberKind], cache_size: int = 4096):
        self.ocr = ocr
        self.kinds = kinds
        self._cache = _LRU(cache_size)
        self._known: set[str] = set()  # 견본으로 읽힌 적이 있는 순위표 종류. 한 방송에서 글꼴은 바뀌지 않음

    def read_variant(self, img: np.ndarray, kind: str, variant: Variant) -> tuple[float | None, str]:
        text = self.ocr(preprocess(img, variant), variant.psm, DIGIT_WHITELIST)
        return self.kinds[kind].parse(text), text

    def read_number(self, img: np.ndarray, kind: str) -> NumberReading:
        key = _key(img, f"num:{kind}")
        cached = self._cache.get(key)
        if cached is None:
            cached = self._read_number(img, kind)
            self._cache.put(key, cached)
        return cached

    def words(self, img: np.ndarray) -> list[Word]:
        """이미지에 흩어진 단어와 위치. 단어를 못 찾는 OCR 함수(테스트용)면 빈 목록."""
        find = getattr(self.ocr, "words", None)
        return find(img) if find and img.size else []

    def read_column(self, imgs: list[np.ndarray], kind: str) -> list[NumberReading]:
        """순위표의 숫자 한 열. 한 표는 글꼴이 하나이므로 가장 많이 읽히는 견본 하나로 모두 읽습니다.

        절반도 읽히는 견본이 없으면 처음 보는 글꼴로 보고 정수부와 소수부를 나눠 읽습니다.
        견본으로 읽힌 적이 있는 표라면 화면이 전환되거나 가려진 것이므로 그렇게 하지 않습니다.
        """
        k = self.kinds[kind]
        tries = [[self._from_glyphs(font.read(img), kind) if img.size else _NOTHING for img in imgs] for font in k.fonts]
        best = max(tries, key=lambda t: sum(r.value is not None for r in t), default=[])
        if sum(r.value is not None for r in best) * 2 >= len(imgs):
            self._known.add(kind)
            return best
        if kind in self._known:
            return best
        out = [self._read_split(img, kind) for img in imgs]
        if any(r.text.endswith(".0") for r in out):  # 정수도 20.0 으로 쓰는 표에서 소수점이 없으면 못 본 것
            out = [r if "." in r.text else NumberReading(None, r.text, 0.0, None) for r in out]
        return out

    def _read_split(self, img: np.ndarray, kind: str) -> NumberReading:
        parts = split_decimal(img) if img.size else None
        if parts is None:
            return _NOTHING
        whole, length, part = parts
        text = self._vote(whole, "0123456789", length)
        if text and part is not None:
            tail = self._vote(part, "05", 1)  # 모든 점수는 0.5 단위
            text = f"{text}.{tail}" if tail else ""
        value = self.kinds[kind].parse(text)
        return NumberReading(value, text, 1.0 if value is not None else 0.0, "split")

    def _vote(self, img: np.ndarray, whitelist: str, length: int) -> str:
        """글자 수가 맞는 결과가 2번 이상 나오고 다른 결과보다 많을 때만 읽습니다."""
        votes: Counter[str] = Counter()
        for psm in ((7, 13, 8) if length > 1 else (10, 13, 8, 7)):
            text = "".join(self.ocr(img, psm, whitelist).split())
            if len(text) == length:
                votes[text] += 1
        ranked = votes.most_common(2)
        if not ranked or ranked[0][1] < 2 or (len(ranked) == 2 and ranked[0][1] == ranked[1][1]):
            return ""
        return ranked[0][0]

    def read_labeled(self, img: np.ndarray, kind: str, names: list[str], digit_gap: int, label_gap: int) -> dict[str, NumberReading] | None:
        """ "TS 5.0 KS 4.0" 줄을 견본으로 읽습니다. 견본이 없는 종류면 None."""
        font = self.kinds[kind].font
        if font is None:
            return None
        found = font.read_labeled(img, names, digit_gap, label_gap)
        return {n: self._from_glyphs(g, kind) for n, g in found.items()}

    def _from_glyphs(self, g: GlyphText, kind: str) -> NumberReading:
        value = self.kinds[kind].parse(g.text)
        return NumberReading(value, g.text, round(g.score, 3) if value is not None else 0.0, "glyphs")

    def _read_number(self, img: np.ndarray, kind: str) -> NumberReading:
        if img.size == 0:
            return NumberReading(None, "", 0.0, None)
        font = self.kinds[kind].font
        if font is not None:
            return self._from_glyphs(font.read(img), kind)
        value, text = self.read_variant(img, kind, FAST)
        if value is not None:
            return NumberReading(value, text, 1.0, FAST.name)

        texts = [text]
        votes: Counter[float] = Counter()
        for variant in FALLBACK:
            v, t = self.read_variant(img, kind, variant)
            texts.append(t)
            if v is not None:
                votes[v] += 1
        joined = "|".join(texts)
        ranked = votes.most_common(2)
        if not ranked or (len(ranked) == 2 and ranked[0][1] == ranked[1][1]):
            return NumberReading(None, joined, 0.0, None)  # 읽지 못했거나 동률이면 확정하지 않음
        value, count = ranked[0]
        return NumberReading(value, joined, count / len(FALLBACK), "majority")

    def read_text(self, img: np.ndarray, psm: int = 7, whitelist: str | None = None, scale: int = 3) -> str:
        if img.size == 0:
            return ""
        key = _key(img, f"text:{psm}:{whitelist}:{scale}")
        cached = self._cache.get(key)
        if cached is None:
            variant = Variant("text", psm=psm, scale=scale, tight=False)
            cached = self.ocr(preprocess(img, variant), psm, whitelist)
            self._cache.put(key, cached)
        return cached
