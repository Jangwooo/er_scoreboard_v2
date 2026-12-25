"""LEADERBOARD 글자를 기준으로 순위표를 찾습니다 (인게임 우하단 누적 점수판, 집계 화면).

글꼴, 색, 위치는 대회마다 바뀌지만 두 화면에는 항상 LEADERBOARD 라는 글자와 같은 간격의 8줄이 있습니다.
그래서 좌표를 적어 두지 않고 tesseract 가 찾은 단어들의 위치에서 줄 간격과 칸을 알아냅니다.
여기서는 위치만 정합니다. 단어의 글자는 자주 틀리므로 값은 칸을 다시 잘라 읽습니다.
"""

from __future__ import annotations

import re
from concurrent.futures import Executor
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from statistics import median

import cv2
import numpy as np

from .digits import Reader
from .frame import crop_box, template_score, to_gray
from .layout import Box
from .models import LeaderboardRow, NumberReading, ResultsRow
from .teams import TeamMatcher
from .tessapi import Word

ROWS = 8
RESULT_COLUMNS = ("total_fk", "total_points")  # 집계 화면의 마지막 두 숫자 칸 = 킬 점수, 총점
NAME_WHITELIST = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 "
_NUMBER = re.compile(r"[\d.,;:]*\d[\d.,;:]*")


@dataclass(frozen=True)
class Column:
    left: int
    right: int
    height: int  # 글자 높이


@dataclass(frozen=True)
class Board:
    title: Box
    centers: tuple[int, ...]  # 줄마다 글자의 세로 중심
    names: tuple[Column, ...]  # 이름 칸 후보. 순위 배지나 로고가 이름에 붙어 보이기도 해서 읽어 보고 고름
    numbers: tuple[Column, ...]  # 이름 오른쪽의 숫자 칸. 왼쪽부터

    def cell(self, row: int, col: Column, left: int, right: int) -> Box:
        half = round(col.height * 0.8)
        return left, self.centers[row] - half, right - left, 2 * half

    def number_box(self, row: int, col: Column) -> Box:
        """숫자 칸. 자릿수가 늘 수 있어 왼쪽을 넉넉히 잡되 옆 칸은 침범하지 않습니다."""
        others = [c.right for c in (*self.names, *self.numbers) if c.right < col.left]
        left = max(col.left - round(col.height * 0.8), max(others, default=0) + 2)
        return self.cell(row, col, left, col.right + round(col.height * 0.4))

    def name_box(self, row: int, name: Column) -> Box:
        end = min(name.right + name.height // 2, self.numbers[0].left - 2)
        return self.cell(row, name, name.left - min(4, name.height // 3), end)


def _similar(text: str, want: str) -> bool:
    text = "".join(ch for ch in text.upper() if ch.isalnum())
    return SequenceMatcher(None, text, want).ratio() >= 0.8


def find_title(words: list[Word]) -> Box | None:
    """LEADERBOARD 글자의 박스. KEL 집계 화면처럼 LEADER / BOARD 두 줄로 나뉘기도 합니다."""
    for w in words:
        if _similar(w.text, "LEADERBOARD"):
            return w.x, w.y, w.w, w.h
    for a in words:
        if not _similar(a.text, "LEADER"):
            continue
        for b in words:
            if _similar(b.text, "BOARD") and 0 < b.y - a.y < 3 * a.h and b.x < a.x + a.w and a.x < b.x + b.w:
                x, right = min(a.x, b.x), max(a.x + a.w, b.x + b.w)
                return x, a.y, right - x, b.y + b.h - a.y
    return None


def _aligned(words: list[Word]) -> list[list[Word]]:
    """왼쪽, 가운데, 오른쪽 중 하나가 세로로 맞는 단어 묶음들."""
    groups: dict[frozenset, list[Word]] = {}
    for edge in (lambda w: w.x, lambda w: w.x + w.w / 2, lambda w: w.x + w.w):
        for a in words:
            g = [w for w in words if abs(edge(w) - edge(a)) <= max(3, a.h * 0.2)]
            if len(g) >= ROWS // 2:
                groups[frozenset(id(w) for w in g)] = g
    return list(groups.values())


def _mostly_numbers(words: list[Word]) -> bool:
    return sum(bool(_NUMBER.fullmatch(w.text)) for w in words) * 2 >= len(words)


def _fit_grid(group: list[Word]) -> tuple[int, float, float] | None:
    """묶음에 가장 잘 맞는 같은 간격의 줄: (맞는 줄 수, 첫 단어의 중심, 간격)."""
    ys = sorted(w.y + w.h / 2 for w in group)
    height, best = median(w.h for w in group), None
    for a, b in zip(ys, ys[1:]):
        for step in (1, 2):
            pitch = (b - a) / step
            if pitch < 1.15 * height:
                continue
            index = np.round((np.array(ys) - a) / pitch)
            ok = np.abs(np.array(ys) - a - index * pitch) <= max(2.0, 0.08 * pitch)
            rows = len(set(index[ok]))
            if rows < ROWS // 2 or index[ok].max() - index[ok].min() >= ROWS:
                continue
            slope, start = np.polyfit(index[ok], np.array(ys)[ok], 1)
            if best is None or rows > best[0]:
                best = (rows, float(start), float(slope))
    return best


def _name_columns(words: list[Word], limit: int) -> list[Column]:
    """두 줄 이상에서 왼쪽이 맞는 글자의 시작 위치들. 많이 맞는 순서."""
    out: list[Column] = []
    words = [w for w in words if w.x + w.w < limit]
    left = sorted(words, key=lambda w: w.x)
    while left:
        near = {w: [q for q in left if 0 <= q.x - w.x <= max(3, w.h * 0.2)] for w in left}
        group = max(near.values(), key=len)
        if len(group) < 2:
            break
        left = [w for w in left if w not in group]
        height = round(median(w.h for w in group))
        right = max(w.x + w.w for w in group)
        for w in sorted(words, key=lambda w: w.x):  # 두 단어 이상인 이름은 띄어쓰기만큼 떨어져 이어짐
            if group[0].x < w.x and w.x - right <= height:
                right = max(right, w.x + w.w)
        out.append(Column(min(w.x for w in group), right, height))
    return out[:4]


def find_boards(words: list[Word]) -> list[Board]:
    """제목과 같은 간격의 8줄. tesseract 가 맨 위나 아래 줄을 놓쳤으면 가능한 위치를 모두 돌려줍니다."""
    title = find_title(words)
    if title is None:
        return []
    tx, ty, tw, th = title
    # 제목 자신과, 제목이 표 위에 있을 때 제목보다 위에 있는 글자는 뺌
    words = [w for w in words if not (tx - 5 <= w.x < tx + tw and w.y < ty + th)]
    groups = _aligned(words)
    grids = [(grid, _mostly_numbers(g)) for g in groups if (grid := _fit_grid(g))]
    if not grids:
        return []
    # 맞는 줄이 가장 많은 묶음. 같으면 숫자 열 (이름은 글꼴이나 크기가 달라 세로로 조금 어긋남)
    (_, start, pitch), _ = max(grids, key=lambda g: (g[0][0], g[1]))

    def row_of(w: Word) -> int | None:
        d = (w.y + w.h / 2 - start) / pitch
        return round(d) if abs(d - round(d)) <= 0.12 else None

    columns: list[tuple[list[Word], bool]] = []
    for group in groups:
        rows = {row_of(w): w for w in group if row_of(w) is not None}
        if len(rows) >= ROWS // 2:
            columns.append((list(rows.values()), _mostly_numbers(list(rows.values()))))
    support: dict[int, set[int]] = {}
    for ws, _ in columns:
        for w in ws:
            support.setdefault(row_of(w), set()).add(w.x // max(1, w.h))
    rows = sorted(r for r, s in support.items() if len(s) >= 2)
    if len(rows) < ROWS // 2 or rows[-1] - rows[0] >= ROWS:
        return []

    def merge(cols: list[list[Word]]) -> list[Column]:
        out: list[list[Word]] = []
        for ws in sorted(cols, key=lambda ws: min(w.x for w in ws)):
            if out and min(w.x for w in ws) < max(w.x + w.w for w in out[-1]):
                out[-1] = out[-1] + ws
            else:
                out.append(list(ws))
        return [Column(min(w.x for w in ws), max(w.x + w.w for w in ws), round(median(w.h for w in ws))) for ws in out]

    numbers = [c for c in merge([[w for w in ws if _NUMBER.fullmatch(w.text)] for ws, number in columns if number])]
    texts = [w for w in words if row_of(w) in range(rows[0], rows[-1] + 1) and not _NUMBER.fullmatch(w.text) and w.w >= w.h]
    names = _name_columns(texts, max(c.right for c in numbers) if numbers else 0)
    if not names:
        return []
    numbers = [c for c in numbers if c.left > names[0].left + names[0].height]
    if not numbers:
        return []
    return [
        Board(title, tuple(round(start + (first + r) * pitch) for r in range(ROWS)), tuple(names), tuple(numbers))
        for first in range(rows[-1] - ROWS + 1, rows[0] + 1)
    ]


class BoardReader:
    """표를 찾아 값을 읽습니다. 인게임 점수판의 위치는 제목이 그대로인 동안 다시 찾지 않습니다."""

    def __init__(self, cfg: dict, reader: Reader, matcher: TeamMatcher, pool: Executor):
        self.cfg, self.reader, self.matcher, self.pool = cfg, reader, matcher, pool
        self._ingame: tuple[np.ndarray, Board] | None = None  # 마지막으로 찾은 (제목 크롭, 위치)
        self._misses = 0  # 그 위치에서 못 읽은 칸이 있는 프레임이 이어진 횟수
        self.title_seen = False  # 마지막 locate 에서 제목을 찾았는지

    def read_ingame(self, frame: np.ndarray) -> tuple[list[LeaderboardRow], bool]:
        """(직전 라운드까지의 누적 점수판, 제목이 보이는지). 1라운드 로고나 광고가 있으면 제목이 없습니다."""
        cfg = self.cfg["ingame"]
        board = self._ingame[1] if self._ingame and self._same_title(frame) else self.locate(frame, "ingame")
        if board is None:
            return [], self.title_seen
        scores = self._column(frame, board, board.numbers[-1], cfg["kind"])
        board, names, guesses, sure = self._teams(frame, board)
        teams = guesses if sure else self._strict(names, guesses)
        if sure and all(s.value is not None for s in scores):
            self._ingame, self._misses = (crop_box(frame, board.title), board), 0
        else:  # 잠깐 가려진 것일 수 있으므로 여러 번 이어질 때만 위치부터 다시 찾음
            self._misses += 1
            if self._misses >= self.cfg["relocate_after"]:
                self._ingame = None
        return [LeaderboardRow(r + 1, teams[r], names[r], scores[r], guesses[r]) for r in range(ROWS)], True

    def read_results(self, frame: np.ndarray) -> list[ResultsRow]:
        """라운드가 끝난 뒤의 집계 화면. 집계 화면이 아니면 빈 목록."""
        cfg = self.cfg["results"]
        board = self.locate(frame, "results")
        if board is None:
            return []
        kills, totals = (self._column(frame, board, c, cfg["kind"]) for c in board.numbers[-2:])
        _, names, guesses, sure = self._teams(frame, board)
        teams = guesses if sure else self._strict(names, guesses)
        return [ResultsRow(r + 1, teams[r], names[r], dict(zip(RESULT_COLUMNS, (kills[r], totals[r]))), guesses[r]) for r in range(ROWS)]

    def _same_title(self, frame: np.ndarray) -> bool:
        old, board = self._ingame
        now = crop_box(frame, board.title)
        return template_score(now, to_gray(old)) >= self.cfg["same_title"]

    def locate(self, frame: np.ndarray, screen: str) -> Board | None:
        """screen: ingame | results. 가능한 위치가 여럿이면 점수 칸 8개가 모두 읽히는 곳이 하나뿐일 때만 정합니다."""
        cfg = self.cfg[screen]
        x, y, _, _ = cfg["area"]
        if "title_area" in cfg:  # 큰 화면은 제목부터 작게 줄여 확인
            tx, ty, *_ = cfg["title_area"]
            if find_title(self._words(crop_box(frame, cfg["title_area"]), tx, ty, cfg["title_scale"])) is None:
                return None
        words = self._words(crop_box(frame, cfg["area"]), x, y, cfg["scale"])
        self.title_seen = find_title(words) is not None
        boards = find_boards(words)
        boards = [b for b in boards if b.title[3] >= cfg["min_title_height"] and len(b.numbers) >= cfg["min_numbers"]]
        if len(boards) <= 1:
            return boards[0] if boards else None
        full = [b for b in boards if all(s.value is not None for s in self._column(frame, b, b.numbers[-1], cfg["kind"]))]
        return full[0] if len(full) == 1 else None

    def _words(self, img: np.ndarray, x: int, y: int, scale: float) -> list[Word]:
        gray = to_gray(img)
        if scale != 1:
            gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA)
        return [Word(w.text, x + round(w.x / scale), y + round(w.y / scale), round(w.w / scale), round(w.h / scale)) for w in self.reader.words(gray)]

    def _column(self, frame: np.ndarray, board: Board, col: Column, kind: str) -> list[NumberReading]:
        return self.reader.read_column([crop_box(frame, board.number_box(r, col)) for r in range(ROWS)], kind)

    def _teams(self, frame: np.ndarray, board: Board) -> tuple[Board, list[str], list[str | None], bool]:
        """(이름 칸을 정한 표, 읽은 글자, 팀 id, 확실한지). 참가팀 이름과 가장 비슷하게 읽히는 칸과 방법을 고릅니다."""
        best = (-1.0, board, [""] * ROWS, [None] * ROWS)
        for whitelist in (NAME_WHITELIST, None):  # 대개 대문자라 대문자로 먼저 읽음
            for col in board.names:
                crops = [crop_box(frame, board.name_box(r, col)) for r in range(ROWS)]
                names = list(self.pool.map(lambda c: self.reader.read_text(c, 7, whitelist), crops))
                teams = self.matcher.match_all(names)
                score = sum(self.matcher.match(n)[1] for n, t in zip(names, teams) if t) / ROWS
                if None not in teams and score >= self.cfg["same_names"]:
                    return replace(board, names=(col,)), names, teams, True
                if score > best[0]:
                    best = score, replace(board, names=(col,)), names, teams
        return *best[1:], False

    def _strict(self, names: list[str], teams: list[str | None]) -> list[str | None]:
        """이름 칸을 잘못 잡았을 수 있을 때는 거의 똑같이 읽힌 이름만 믿습니다."""
        return [t if t and self.matcher.match(n)[1] >= self.cfg["same_names"] else None for n, t in zip(names, teams)]
