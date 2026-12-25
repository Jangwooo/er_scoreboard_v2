"""KEL 챔피언십 결승 스캔 결과(scan_frames.py)를 정답과 비교합니다.

    python scripts/eval_finals.py scan.jsonl            # 정확도 표
    python scripts/eval_finals.py scan.jsonl --errors   # 틀린 칸 목록

칸마다 셋 중 하나로 셉니다.
  맞음: 정답과 같고 review 에 없음
  보류: 읽지 못했거나(null) review 에 들어감. 화면에는 마지막 확정값이 남으므로 안전함
  틀림: 정답과 다른데 review 에도 없음. 시청자에게 그대로 나가므로 0 이어야 함

라벨이 없는 프레임도 순위 점수 규칙(TS - KS)과 직전 집계로 자동 검산합니다.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ocr_core.changes import ChangeTracker  # noqa: E402
from ocr_core.config import Config  # noqa: E402
from ocr_core.models import DeathReading  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / "samples" / "kel_championship_finals"
PLACEMENT = [10, 7, 5, 4, 3, 2, 1, 0]
SLOTS = range(1, 9)


def load_truth(data: Path = DATA) -> tuple[dict[int, dict], dict[int, set[str]], dict, dict]:
    """(번호 → 칸별 정답, 번호 → 가려진 칸, results.yaml 의 rounds, frames.yaml)."""
    spec = yaml.safe_load((data / "frames.yaml").read_text(encoding="utf-8"))
    rounds = yaml.safe_load((data / "results.yaml").read_text(encoding="utf-8"))["rounds"]
    truth: dict[int, dict] = {}
    hidden: dict[int, set[str]] = {}
    for t, (rnd, alive, cells) in spec["ingame"].items():
        out: dict[str, object] = {"screen": "ingame", "round": rnd}
        pairs = [tuple(float(x) for x in (c.split("/") * 2)[:2]) for c in cells.split()]
        for i, (ts, ks) in zip(SLOTS, pairs):
            out[f"slot{i}.team"] = spec["slots"][i - 1]
            out[f"slot{i}.ts"], out[f"slot{i}.ks"] = ts, ks
            out[f"slot{i}.eliminated"] = ts - ks < PLACEMENT[alive - 1]
        if rnd > 1:
            for r, (code, _, points) in enumerate(rounds[rnd - 1]["teams"], 1):
                out[f"leaderboard{r}.team"], out[f"leaderboard{r}.score"] = code, points
        truth[t] = out
        names = spec["hidden"].get(t, [])
        hidden[t] = {k for k in out for n in names if k == n or (n in ("slots", "leaderboard") and k.startswith(n.rstrip("s")))}
    for t, rnd in spec["results"].items():
        truth[t] = results_truth(rounds[rnd])
    for t in spec["other"]:
        truth[t] = {"screen": "other"}
    return truth, hidden, rounds, spec


def results_truth(rnd: dict) -> dict:
    out: dict[str, object] = {"screen": "results"}
    for r, (code, fk, points) in enumerate(rnd["teams"], 1):
        out |= {f"results{r}.team": code, f"results{r}.total_fk": fk, f"results{r}.total_points": points}
    return out


def group(key: str) -> str:
    head, _, tail = key.partition(".")
    return f"{head.rstrip('12345678')}.{tail}" if tail else head


def judge(row: dict, truth: dict, hidden: set[str]) -> list[tuple[str, str, object, object]]:
    """(칸, 판정, 정답, 읽은 값)."""
    got, review = row["values"], set(row["review"])
    screen = got["screen"] if got["screen"] in ("ingame", "results") else "other"
    out = [("screen", "맞음" if screen == truth["screen"] else ("보류" if screen == "other" else "틀림"), truth["screen"], got["screen"])]
    for key, want in truth.items():
        if key == "screen":
            continue
        value = got.get(key) if screen == truth["screen"] else None
        if value is None or key in review:
            verdict = "가림" if key in hidden else "보류"
        else:
            verdict = "맞음" if value == want else "틀림"
        out.append((key, verdict, want, value))
    return out


def self_check(rows: dict[int, dict], rounds: dict) -> Counter:
    """라벨 없이 전체 인게임 프레임을 검산합니다."""
    c: Counter = Counter()
    for row in rows.values():
        v, review = row["values"], set(row["review"])
        if v["screen"] != "ingame":
            continue
        c["인게임 프레임"] += 1
        cells = [f"slot{i}.{k}" for i in SLOTS for k in ("ts", "ks")]
        if any(v.get(k) is None or k in review for k in cells):
            c["TS/KS 일부 보류"] += 1
        else:
            diff = sorted((v[f"slot{i}.ts"] - v[f"slot{i}.ks"] for i in SLOTS), reverse=True)
            ok = any(diff == [PLACEMENT[n - 1]] * n + PLACEMENT[n:] for n in SLOTS)
            c["TS/KS 검산 통과" if ok else "TS/KS 검산 실패"] += 1
        prev = rounds.get((v.get("round") or 0) - 1)
        if prev and v.get("leaderboard1.score") is not None:
            want = [(code, p) for code, _, p in prev["teams"]]
            got = [(v[f"leaderboard{r}.team"], v[f"leaderboard{r}.score"]) for r in SLOTS]
            c["누적 점수판 일치" if got == want else "누적 점수판 불일치"] += 1
    return c


class Replay:
    """스캔 결과 한 줄을 ChangeTracker 에 다시 넣기 위한 FrameResult 대용."""

    elapsed_ms = 0.0

    def __init__(self, row: dict):
        self.values, self.review = row["values"], row["review"]
        self.death_notice = row.get("death_notice", False)
        self.deaths = [DeathReading(**d) for d in row.get("deaths", [])]
        self.screen, self.round = self.values["screen"], self.values.get("round")

    def flat(self) -> dict:
        return dict(self.values)


def check_confirmed(rows: dict[int, dict], truth: dict[int, dict], rounds: dict, delay: int = 2) -> None:
    """여러 프레임으로 확정한 값(시청자에게 나가는 값)을 채점합니다. 정답 프레임의 delay 초 뒤 값을 봅니다."""
    tracker = ChangeTracker(**Config.load().layout["confirm"])
    snapshots: dict[int, dict] = {}
    finals: dict[int, dict] = {}
    held, changes, review, deaths = [], Counter(), Counter(), []
    for t in sorted(rows):
        fc = tracker.update(Replay(rows[t]), t, t)
        snapshots[t] = dict(tracker.values)
        held += [(t, c) for c in fc.held]
        deaths += [(t, tracker.values.get("round"), d) for d in fc.deaths]
        changes.update(group(c.key) for c in fc.changes)
        review.update(group(k) for k in fc.new_review)
        if "round" in tracker.values:
            finals[tracker.values["round"]] = dict(tracker.values)

    c: Counter = Counter()
    for t, want in truth.items():
        if want["screen"] != "ingame":
            continue
        for key, w in want.items():
            if key == "screen":
                continue
            got = snapshots[min(t + delay, max(snapshots))].get(key)
            later = rows[min(t + delay, max(rows))]["values"].get(key)
            verdict = "맞음" if got == w else "없음" if got is None else f"그 {delay}초 사이 화면이 바뀜" if got == later else "틀림"
            c[verdict] += 1
            if verdict != "맞음":
                print(f"  확정값 {t} {key}: 정답 {w} 확정 {got}")
    print(f"확정값({delay}초 뒤): " + ", ".join(f"{k} {v}" for k, v in c.items()))
    print(f"확정된 변경 {sum(changes.values())}건 {dict(changes)}")
    print(f"규칙 위반으로 막은 값 {len(held)}건: " + ", ".join(f"{t} {c.key} {c.old}→{c.new}" for t, c in held[:12]))
    print(f"관리자 확인 요청 {sum(review.values())}건 {dict(review)}")

    print(f"처치자 없는 사망 {len(deaths)}건: " + ", ".join(f"{t} R{rnd} {d.team} ({d.player})" for t, rnd, d in deaths))
    lost = Counter((rnd, d.team) for _, rnd, d in deaths)
    print("라운드 끝의 인게임 TS - 처치자 없는 사망 수 와 집계 화면 총점 증가분:")
    before = {code: 0.0 for code, _, _ in rounds[1]["teams"]}
    for rnd, spec in rounds.items():
        now = {code: points for code, _, points in spec["teams"]}
        last = finals.get(rnd, {})
        ts = {last.get(f"slot{i}.team"): last.get(f"slot{i}.ts") for i in SLOTS}
        got = {code: ts[code] - lost[rnd, code] for code in now if ts.get(code) is not None}
        off = {code: (got.get(code), now[code] - before[code]) for code in now if got.get(code) != now[code] - before[code]}
        print(f"  R{rnd}: 일치 {8 - len(off)}/8" + "".join(f", {k} 계산 {a} 집계 +{b}" for k, (a, b) in off.items()))
        before = now


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("scan", type=Path)
    p.add_argument("--errors", action="store_true", help="틀림·보류 칸을 모두 출력")
    a = p.parse_args()
    rows = {int(r["frame"]): r for r in map(json.loads, a.scan.open(encoding="utf-8"))}
    truth, hidden, rounds, _ = load_truth()

    table: dict[str, Counter] = {}
    for t, want in truth.items():
        for key, verdict, w, g in judge(rows[t], want, hidden.get(t, set())):
            table.setdefault(group(key), Counter())[verdict] += 1
            if a.errors and verdict in ("틀림", "보류"):
                print(f"  {t} {key}: {verdict} 정답 {w} 읽음 {g} 원문 {rows[t]['raw'].get(key)!r}")
    print(f"라벨 {len(truth)}장\n{'칸':<24}{'맞음':>6}{'보류':>6}{'틀림':>6}{'가림':>6}   정답률")
    total: Counter = Counter()
    for name, c in table.items():
        total += c
        n = c["맞음"] + c["보류"] + c["틀림"]
        print(f"{name:<24}{c['맞음']:>8}{c['보류']:>8}{c['틀림']:>8}{c['가림']:>8}   {c['맞음'] / n:7.1%}")
    n = total["맞음"] + total["보류"] + total["틀림"]
    print(f"{'합계':<24}{total['맞음']:>8}{total['보류']:>8}{total['틀림']:>8}{total['가림']:>8}   {total['맞음'] / n:7.1%}")

    for rnd, spec in rounds.items():  # 집계 화면은 나오는 구간 전체를 채점
        lo, hi = spec["frames"]
        c = Counter(v for t in range(lo, hi + 1) if t in rows for _, v, _, _ in judge(rows[t], results_truth(spec), set()))
        print(f"집계 R{rnd} {hi - lo + 1}장: " + ", ".join(f"{k} {c[k]}" for k in ("맞음", "보류", "틀림")))
    print("전체 프레임 검산: " + ", ".join(f"{k} {n}" for k, n in self_check(rows, rounds).items()))
    print()
    check_confirmed(rows, truth, rounds)


if __name__ == "__main__":
    main()
