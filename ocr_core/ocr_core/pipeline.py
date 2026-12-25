"""프레임 한 장 → 화면 분류 → 화면별 추출 → 검토 필요 필드 표시."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .classifier import ScreenClassifier
from .config import Config
from .deaths import DeathNotice
from .digits import OcrFn, Reader, make_tesseract
from .frame import Box, normalize
from .ingame import is_ingame, placement_consistent, read_ingame
from .models import DeathReading, FrameResult
from .results import read_results
from .teams import TeamMatcher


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
        layout = self.config.layout
        if is_ingame(frame, layout["ingame"], self.reader, self.round_font):
            screen, scores = "ingame", {"ingame": 1.0}
        else:
            screen, scores = self.classifier.classify(frame)
        result = FrameResult(screen=screen, screen_scores=scores, warnings=[*self.init_warnings, *self.classifier.warnings])
        if not self.config.calibrated:
            result.warnings.append("layout.yaml 좌표가 아직 보정되지 않았습니다 (calibrated: false)")

        if screen == "ingame":
            result.round, result.slots, result.leaderboard = read_ingame(
                frame, layout["ingame"], self.reader, self.matcher, self.round_font, self.pool
            )
            self._drop_other_match(result)
            if result.screen == "ingame" and self.notice:
                result.death_notice = self.notice.visible(frame)
                result.deaths = self._read_deaths(frame, result)
        elif screen == "results":
            result.results = read_results(frame, layout["results"], self.reader, self.matcher, self.pool)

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

    def _drop_other_match(self, result: FrameResult) -> None:
        """인게임처럼 보여도 이번 경기가 아니면 unknown 으로 바꿉니다. 인터뷰 중에 지난 대회 장면이 나오기도 합니다.

        누적 점수판은 참가팀 전부가 한 번씩 나오므로 이것으로 판단하고, 점수판이 없을 때만 패널의 팀 이름을 봅니다.
        """
        cfg = self.config.layout["teams"]
        rows = result.leaderboard or [s for s in result.slots if s.panel_y is not None]
        need = (cfg["min_known_board"] if result.leaderboard else cfg["min_known_panels"]) * len(rows)
        if not rows and result.round is not None:
            return  # 광고가 하단을 덮은 경기 화면
        if rows and len({r.team_id for r in rows} - {None}) >= need:
            return
        if rows:
            result.warnings.append(f"참가팀 구성이 달라 다른 경기 화면으로 봅니다: {[r.team_raw for r in rows]}")
        result.screen, result.round, result.slots, result.leaderboard = "unknown", None, [], []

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
        scores = [r.score.value for r in result.leaderboard]
        if None not in scores and scores != sorted(scores, reverse=True):
            keys += [f"leaderboard{r.rank}.score" for r in result.leaderboard]
        for row in result.results:  # 총점 - 킬 점수는 순위 점수와 감점의 합이라 항상 정수
            values = [row.values[c].value for c in ("total_points", "total_fk") if c in row.values]
            if len(values) == 2 and None not in values and (values[0] - values[1]) % 1:
                keys += [f"results{row.rank}.{c}" for c in row.values]
        return keys
