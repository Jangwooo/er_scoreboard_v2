"""프레임 한 장 → 화면 분류 → 화면별 추출 → 검토 필요 필드 표시."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .board import BoardReader
from .classifier import ScreenClassifier
from .config import Config
from .deaths import DeathNotice
from .digits import OcrFn, Reader, make_tesseract
from .frame import Box, normalize
from .ingame import is_ingame, placement_consistent, read_ingame
from .models import DeathReading, FrameResult
from .teams import TeamMatcher


def out_of_order(scores: list[float | None]) -> list[int]:
    """순위표는 점수순이어야 합니다. 어긋났으면 의심되는 줄의 번호. 못 읽은 줄은 건너뜁니다.

    한 줄만 빼면 순서가 맞을 때는 그 줄(여럿이면 모두), 아니면 읽은 줄 전부입니다.
    """
    known = [(i, s) for i, s in enumerate(scores) if s is not None]

    def ordered(rows: list[tuple[int, float]]) -> bool:
        return all(a[1] >= b[1] for a, b in zip(rows, rows[1:]))

    if ordered(known):
        return []
    return [i for i, _ in known if ordered([r for r in known if r[0] != i])] or [i for i, _ in known]


class OcrCore:
    def __init__(
        self,
        config: Config | None = None,
        ocr: OcrFn | None = None,
        workers: int | None = None,
        teams: list[dict] | None = None,
    ):
        """teams: 이번 경기 참가팀. 스트림은 백엔드 요청으로 받은 팀을 넘기고, 없으면 config/teams.yaml 을 씁니다.

        tesseract 엔진은 워커 스레드마다 하나씩 뜨고 close() 할 때까지 유지됩니다.
        """
        self.config = config or Config.load()
        layout = self.config.layout
        ocr_cfg = layout["ocr"]
        self.init_warnings: list[str] = []
        if ocr is None:
            ocr, warning = make_tesseract(layout.get("tesseract", {}))
            if warning:
                self.init_warnings.append(warning)
        self.ocr = ocr
        self.reader = Reader(ocr, self.config.number_kinds(), ocr_cfg["cache_size"])
        self.matcher = TeamMatcher(self.config.teams if teams is None else teams, layout["teams"]["min_score"], layout["teams"]["min_margin"])
        self.classifier = ScreenClassifier(layout["classifier"], self.config.base_dir)
        self.round_font = self.config.glyph_font("round" if "round" in layout.get("glyphs", {}).get("fonts", {}) else None)
        notice = layout["ingame"].get("death_notice")
        self.notice = DeathNotice(notice, self.config.base_dir) if notice else None
        self.min_confidence = ocr_cfg["min_confidence"]
        self.pool = ThreadPoolExecutor(workers or ocr_cfg["workers"])
        self.board = BoardReader(layout["board"], self.reader, self.matcher, self.pool)

    def close(self) -> None:
        self.pool.shutdown()
        close = getattr(self.ocr, "close", None)
        if close:
            close()  # 워커 스레드가 모두 끝난 뒤에 엔진 해제

    def __enter__(self) -> OcrCore:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def process(self, img: np.ndarray, crop: Box | None = None) -> FrameResult:
        started = time.perf_counter()
        frame = normalize(img, self.config.frame_size, crop)
        layout, table = self.config.layout, []
        if is_ingame(frame, layout["ingame"], self.reader, self.round_font):
            screen, scores = "ingame", {"ingame": 1.0}
        elif table := self.board.read_results(frame):
            screen, scores = "results", {"results": 1.0}
        else:
            screen, scores = self.classifier.classify(frame)
        result = FrameResult(screen=screen, screen_scores=scores, results=table, warnings=[*self.init_warnings, *self.classifier.warnings])
        if not self.config.calibrated:
            result.warnings.append("layout.yaml 좌표가 아직 보정되지 않았습니다 (calibrated: false)")

        if screen == "ingame":
            result.round, result.slots = read_ingame(frame, layout["ingame"], self.reader, self.matcher, self.round_font, self.pool)
            result.leaderboard, has_board = self.board.read_ingame(frame)
            self._drop_other_match(result, has_board)
            if result.screen == "ingame" and self.notice:
                result.death_notice = self.notice.visible(frame)
                result.deaths = self._read_deaths(frame, result)
        elif table:
            self._drop_other_match(result, True)

        result.review = self._review(result)
        result.elapsed_ms = (time.perf_counter() - started) * 1000
        return result

    def _read_deaths(self, frame: np.ndarray, result: FrameResult) -> list[DeathReading]:
        """번호 칸의 슬롯으로 팀을 정하고, 선수 이름 앞의 팀 코드(DG_Curry)와 어긋나면 팀을 비워 둡니다."""
        teams = {s.slot: s.team_id for s in result.slots}
        out = []
        for line in self.notice.lines(frame):
            player = self.reader.read_text(line.name)
            if self.matcher.match(player)[1] == 1.0:
                continue  # 선수가 아니라 팀 이름: "전멸" 글자가 가려진 팀 전멸 안내
            team, (prefix, score) = teams.get(line.slot), self.matcher.match(player.partition("_")[0])
            if score == 1.0:
                team = prefix if team in (None, prefix) else None
            out.append(DeathReading(line.slot, team, player, line.has_killer or self._is_player(line.left)))
        return out

    def _is_player(self, img: np.ndarray) -> bool:
        """해골 왼쪽 글자가 선수 이름(GSL_Nizika)인지. 원인 문구에는 팀 코드와 밑줄이 없습니다."""
        words = self.reader.read_text(img).split()
        prefix, underscore, _ = words[-1].partition("_") if words else ("", "", "")
        return bool(underscore) and self.matcher.match(prefix)[0] is not None

    def _drop_other_match(self, result: FrameResult, has_board: bool) -> None:
        """이번 경기가 아니면 unknown 으로 바꿉니다. 지난 대회 장면이나 같은 방송의 다른 조 순위표가 나오기도 합니다.

        순위표에는 참가팀 전부가 한 번씩 나오므로 이것으로 판단하고, 점수판이 없을 때만 패널의 팀 이름을 봅니다.
        점수판이 있는데 가려져 읽지 못했으면(has_board) 패널에도 점수판과 같은 기준을 씁니다.
        """
        cfg = self.config.layout["teams"]
        rows = result.results or result.leaderboard or [s for s in result.slots if s.panel_y is not None]
        need = (cfg["min_known_board"] if has_board else cfg["min_known_panels"]) * len(rows)
        if not rows and result.round is not None and not has_board:
            return  # 광고가 하단을 덮은 경기 화면
        if rows and len({getattr(r, "team_guess", None) or r.team_id for r in rows} - {None}) >= need:
            return
        if rows:
            result.warnings.append(f"참가팀 구성이 달라 다른 경기 화면으로 봅니다: {[r.team_raw for r in rows]}")
        result.screen, result.round, result.slots, result.leaderboard, result.results = "unknown", None, [], [], []

    def _review(self, result: FrameResult) -> list[str]:
        """자동 반영하면 안 되는 필드. 이 목록은 관리자 확인으로 넘깁니다.

        광고 등에 패널이 통째로 가려진 슬롯은 화면에 없는 값이라 넣지 않습니다(마지막 값을 유지).
        """
        hidden = tuple(f"slot{s.slot}." for s in result.slots if s.panel_y is None)
        keys = [k for k, r in result.numbers().items() if r.value is None or r.confidence < self.min_confidence]
        keys += [k for k, v in result.flat().items() if k.endswith(".team") and v is None]
        keys = [k for k in keys if not k.startswith(hidden)] if hidden else keys
        if result.screen == "ingame" and result.round is None:
            keys.append("round")
        return keys + [k for k in self._broken_rules(result) if k not in keys]

    def _broken_rules(self, result: FrameResult) -> list[str]:
        """형식은 맞지만 경기 규칙상 나올 수 없는 값. 어느 칸이 틀렸는지 모르므로 관련된 칸을 모두 넘깁니다."""
        keys: list[str] = []
        pairs = [(s.ts.value, s.ks.value) for s in result.slots]
        if pairs and all(v is not None for p in pairs for v in p):
            if not placement_consistent(pairs, self.config.layout["ingame"]["placement_points"]):
                keys += [f"slot{s.slot}.{f}" for s in result.slots for f in ("ts", "ks", "eliminated")]
        keys += [f"leaderboard{result.leaderboard[i].rank}.score" for i in out_of_order([r.score.value for r in result.leaderboard])]
        for row in result.results:  # 총점 - 킬 점수는 순위 점수와 감점의 합이라 항상 정수이고, 감점이 순위 점수보다 많기는 어려움
            total, kills = row.values["total_points"].value, row.values["total_fk"].value
            if None not in (total, kills) and ((total - kills) % 1 or total < kills):
                keys += [f"results{row.rank}.{c}" for c in row.values]
        keys += [f"results{result.results[i].rank}.total_points" for i in out_of_order([r.values["total_points"].value for r in result.results])]
        return keys
