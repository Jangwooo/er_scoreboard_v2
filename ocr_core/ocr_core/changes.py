"""여러 프레임을 모아 값을 확정하고, 확정값이 바뀐 필드만 골라냅니다.

- 최근 window 번 읽은 값 중 votes 번 이상 같은 값만 확정합니다. 한 프레임의 오인식은 나가지 않습니다.
- 라운드 마지막 점수는 1초도 안 보이고 화면이 넘어가기도 합니다. 그래서 인게임이 끝날 때, 마지막 프레임에서 모든 팀의
  TS/KS 를 읽었고 순위 점수표와도 맞으면(review 없음) 한 번만 읽은 값이라도 확정합니다.
- 다음 라운드로 넘어가는 것은 round_votes 번 연속으로 같아야 확정합니다. 넘어가면 이전 라운드 값을 지우기 때문입니다.
  그동안 읽은 새 라운드 값은 모아 두었다가 라운드가 확정될 때 함께 반영합니다.
- 경기 규칙상 나올 수 없는 변화(라운드 감소, 라운드 안에서 TS/KS 감소나 슬롯의 팀 변경, 탈락 취소)는
  확정하지 않고 held 로 알립니다.
- review 에 든 필드와 읽지 못한 필드(None)는 무시하고 마지막 확정값을 유지합니다.
  아이콘에 잠깐 가리는 일이 흔해서, review_after 프레임 동안 계속 못 읽을 때만 new_review 로 알립니다.
"""

from __future__ import annotations

import re
from collections import Counter, deque
from dataclasses import dataclass, field

from .models import FrameResult

READ_SCREENS = ("ingame", "results")
PER_ROUND = re.compile(r"slot\d+\.(team|ts|ks|eliminated)")  # 라운드가 바뀌면 처음부터 다시 시작하는 필드


@dataclass(frozen=True)
class Change:
    key: str
    old: object
    new: object


@dataclass
class FrameChanges:
    index: int  # 스트림 시작부터 몇 번째로 읽은 프레임인지
    position: float  # 스트림 안의 위치(초)
    result: FrameResult
    changes: list[Change] = field(default_factory=list)
    held: list[Change] = field(default_factory=list)  # 규칙에 어긋나 반영하지 않은 값
    new_review: list[str] = field(default_factory=list)  # 이번 프레임에 새로 검토 대상이 된 필드

    def __bool__(self) -> bool:
        return bool(self.changes or self.held or self.new_review)


class ChangeTracker:
    def __init__(self, votes: int = 2, window: int = 3, round_votes: int = 10, review_after: int = 10) -> None:
        self.votes, self.window, self.round_votes, self.review_after = votes, window, round_votes, review_after
        self.values: dict[str, object] = {}  # 필드 키 → 확정값
        self.screen: str | None = None
        self._round: int | None = None  # 지금 화면에 보이는 라운드 (확정 전일 수 있음)
        self._recent: dict[str, deque] = {}  # 필드 키 → 최근에 읽은 값
        self._unread: Counter[str] = Counter()  # 필드 키 → 연속으로 읽지 못한 프레임 수
        self._held: dict[str, object] = {}  # 이미 알린 규칙 위반 값
        self._last: dict[str, object] = {}  # 직전 프레임이 검산을 통과한 인게임이면 그 슬롯 값

    def update(self, result: FrameResult, index: int = 0, position: float = 0.0) -> FrameChanges:
        out = FrameChanges(index=index, position=position, result=result)
        if result.screen != self.screen:
            out.changes.append(Change("screen", self.screen, result.screen))
            self.screen = result.screen
            for key, value in self._last.items():
                self._confirm(key, value, out)
            self._recent.clear()  # 화면 전환 중에 읽은 값이 섞이지 않게 함
            self._unread.clear()
        self._last = {}
        if result.screen not in READ_SCREENS:
            return out  # 대기·현장 카메라 화면: 마지막 값을 그대로 유지

        flat, review = result.flat(), set(result.review)
        flat.pop("screen")
        settled = True
        if "round" in flat:
            if result.round is None:
                self._vote("round", None, True, out)
                return out  # 어느 라운드의 점수인지 알 수 없음
            if result.round != self._round:
                self._round = result.round
                self._recent.clear()
            before = self.values.get("round")
            self._vote("round", flat.pop("round"), "round" in review, out)
            settled = self.values.get("round") == result.round
            if settled and before != result.round:
                for key, recent in list(self._recent.items()):  # 확정을 기다리며 모아 둔 값
                    value, count = Counter(recent).most_common(1)[0]
                    if count >= self.votes:
                        self._confirm(key, value, out)
        for key, value in flat.items():
            self._vote(key, value, key in review, out, settled)
        if not settled:
            return out
        slots = {k: v for k, v in flat.items() if PER_ROUND.fullmatch(k)}
        if None not in slots.values() and not review & slots.keys():
            self._last = slots
        return out

    def _vote(self, key: str, value: object, doubtful: bool, out: FrameChanges, settled: bool = True) -> None:
        """settled 가 False 면 읽은 값을 모으기만 하고 확정하지 않습니다."""
        if value is None and not doubtful:
            return  # 화면에 없는 값 (광고에 가린 패널 등)
        if doubtful:
            self._unread[key] += settled
            if settled and self._unread[key] == self.review_after:
                out.new_review.append(key)
            return
        self._unread[key] = 0
        old = self.values.get(key)
        next_round = key == "round" and old is not None  # 처음 붙었을 때의 라운드는 바로 확정
        votes, window = (self.round_votes, self.round_votes) if next_round else (self.votes, self.window)
        recent = deque(self._recent.get(key, ()), maxlen=window)
        recent.append(value)
        self._recent[key] = recent
        if settled and recent.count(value) >= votes:
            self._confirm(key, value, out)

    def _confirm(self, key: str, value: object, out: FrameChanges) -> None:
        old = self.values.get(key)
        if value == old:
            return
        change = Change(key, old, value)
        if self._impossible(key, old, value):
            if self._held.get(key) != value:
                self._held[key] = value
                out.held.append(change)
            return
        self._held.pop(key, None)
        self.values[key] = value
        out.changes.append(change)
        if key == "round":
            for k in [k for k in self.values if PER_ROUND.fullmatch(k)]:
                del self.values[k]

    @staticmethod
    def _impossible(key: str, old: object, new: object) -> bool:
        if old is None:
            return False
        if key == "round" or key.endswith((".ts", ".ks")):
            return new < old
        if key.startswith("slot") and key.endswith(".team"):
            return True
        return key.endswith(".eliminated") and old is True


def _fmt(value: object) -> str:
    return "-" if value is None else str(value)


def format_changes(fc: FrameChanges) -> str:
    """콘솔 출력용. 프레임 머리줄 + 바뀐 필드마다 한 줄."""
    r = fc.result
    m, s = divmod(int(fc.position), 60)
    h, m = divmod(m, 60)
    head = f"[{h:02d}:{m:02d}:{s:02d}] #{fc.index} {r.screen}"
    if r.screen == "ingame" and r.round is not None:
        head += f" R{r.round}"
    head += f" ({r.elapsed_ms:.0f} ms)"
    width = max((len(c.key) for c in [*fc.changes, *fc.held]), default=0)
    lines = [head]
    lines += [f"  {c.key:<{width}}  {_fmt(c.old)} → {_fmt(c.new)}" for c in fc.changes]
    lines += [f"  {c.key:<{width}}  {_fmt(c.old)} → {_fmt(c.new)}  (규칙 위반, 반영 안 함)" for c in fc.held]
    if any(c.key == "screen" for c in fc.changes):
        lines += [f"  경고: {w}" for w in r.warnings]
    if fc.new_review:
        lines.append(f"  review: {', '.join(fc.new_review)}")
    return "\n".join(lines)
