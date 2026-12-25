"""팀 별칭 매칭. 한글 정식명, 잘린 영문 패널명, 3글자 코드를 같은 팀 id 로 모읍니다."""

from __future__ import annotations

import difflib
import re

_TRAILING_ELLIPSIS = re.compile(r"(\.{2,}|…)\s*$")


def normalize_name(text: str) -> str:
    text = _TRAILING_ELLIPSIS.sub("", text.strip())
    return "".join(ch for ch in text.upper() if ch.isalnum())


def teams_from_request(items: object) -> list[dict]:
    """백엔드가 보낸 참가팀 목록을 TeamMatcher 형식으로 바꿉니다.

    입력: [{"code": "GBA", "names": ["경북 어센더스", "Gyeongbuk Ascension"]}, ...]
    code 가 팀 id 가 되고, names 의 모든 표기(한글명, 영문명 등)가 별칭이 됩니다.
    """
    if not isinstance(items, list) or not items:
        raise ValueError("teams 는 비어 있지 않은 배열이어야 합니다")
    teams, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("code"), str) or not item["code"].strip():
            raise ValueError(f"팀마다 문자열 code 가 필요합니다: {item!r}")
        code = item["code"].strip()
        names = item.get("names") or []
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError(f"names 는 문자열 배열이어야 합니다: {code}")
        if code in seen:
            raise ValueError(f"code 가 중복됩니다: {code}")
        seen.add(code)
        teams.append({"id": code, "code": code, "aliases": [n for n in names if n.strip()]})
    return teams


class TeamMatcher:
    def __init__(self, teams: list[dict], min_score: float = 0.6, min_margin: float = 0.1):
        self.min_score, self.min_margin = min_score, min_margin
        self._keys: dict[str, str] = {}  # 정규화된 표기 → 팀 id
        for team in teams:
            names = [team.get("id"), team.get("code"), team.get("name_en"), team.get("name_ko"), *(team.get("aliases") or [])]
            for name in names:
                key = normalize_name(str(name or ""))
                if key:
                    self._keys[key] = team["id"]

    def match_all(self, raws: list[str]) -> list[str | None]:
        """한 화면의 팀 목록. 참가팀은 한 화면에 한 번씩만 나오므로 확실한 줄부터 정하고 남은 팀으로 나머지를 맞춥니다.

        예: DIN 은 DJN 과 GIN 에 똑같이 비슷하지만, GIN 이 다른 줄에 있으면 DJN 입니다.
        """
        out: list[str | None] = [None] * len(raws)
        left, taken = set(range(len(raws))), set()
        while True:
            found = [(self.match(raws[i], taken), i) for i in sorted(left)]
            found = [(score, tid, i) for (tid, score), i in found if tid]
            if not found:
                return out
            best = max(score for score, _, _ in found)
            tid = next(t for score, t, _ in found if score == best)
            rows = [i for score, t, i in found if score == best and t == tid]
            if len(rows) == 1:  # 둘 이상이면 어느 줄이 그 팀인지 알 수 없으므로 모두 비워 둠
                out[rows[0]] = tid
            taken.add(tid)
            left -= set(rows)

    def match(self, raw: str, taken: set[str] = frozenset()) -> tuple[str | None, float]:
        """(팀 id, 유사도). 맞는 팀이 없거나 두 팀이 비슷하게 맞으면 (None, 최고 유사도). taken 은 이미 정해진 팀.

        3글자 코드는 한 글자만 잘못 읽어도 두 팀과 똑같이 비슷해질 수 있습니다 (DIN → DJN? GIN?).
        """
        key = normalize_name(raw)
        if not key:
            return None, 0.0
        if self._keys.get(key, None) not in {None, *taken}:
            return self._keys[key], 1.0

        # 잘린 패널명: "Gyeongbuk Ascen..." → 앞부분이 같은 팀이 하나뿐이면 그 팀
        if len(key) >= 4:
            prefixed = {tid for k, tid in self._keys.items() if k.startswith(key)} - taken
            if len(prefixed) == 1:
                return prefixed.pop(), 0.95

        scores: dict[str, float] = {}
        for k, tid in self._keys.items():
            if tid in taken:
                continue
            scores[tid] = max(scores.get(tid, 0.0), difflib.SequenceMatcher(None, key, k).ratio())
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        best_id, best = ranked[0] if ranked else (None, 0.0)
        second = ranked[1][1] if len(ranked) > 1 else 0.0
        clear = best >= self.min_score and best - second >= self.min_margin
        return (best_id if clear else None), best
