"""합성 프레임으로 파이프라인 전체를 실제 tesseract 와 함께 돌립니다."""

import cv2
import numpy as np
import pytest
import synth
from conftest import TEST_TEAMS, requires_tesseract

from ocr_core.frame import normalize
from ocr_core.ingame import find_eliminated, locate_panels, placement_consistent, split_values
from ocr_core.layout import slot_field_box
from ocr_core.pipeline import OcrCore

SLOTS = [
    {"name": t["name_en"], "ts": ts, "ks": ks, "dead": ts - ks < 2}  # 6팀 생존 → 보장된 순위 점수 2점
    for t, (ts, ks) in zip(TEST_TEAMS, [(5.0, 3.0), (3.0, 1.0), (0.0, 0.0), (12.5, 10.5), (1.0, 0.0), (7.0, 5.0), (2.0, 0.0), (9.5, 7.5)])
]
LEADERBOARD = [("NRG", 93), ("GIN", 75), ("JSD", 66), ("GBA", 48.5), ("BSX", 40), ("ICH", 31), ("DJN", 20), ("GWJ", 12)]


def test_split_values_takes_rightmost_groups():
    line = np.full((16, 140), 30, np.uint8)
    line[3:13, 0:4] = 200     # 왼쪽 잡음 (버려야 함)
    line[3:13, 30:40] = 130   # 회색 "TS" 라벨
    line[3:13, 50:70] = 240   # TS 값
    line[3:13, 80:95] = 130   # 회색 "KS" 라벨
    line[3:13, 100:112] = 240  # KS 값 (점 사이 틈 포함)
    line[3:13, 114:125] = 240
    ts, ks = split_values(line, 170, 5)
    assert ts.shape[1] == 20 + 6 and ks.shape[1] == 25 + 6  # 값 폭 + 좌우 여유 3px
    assert all(v.size == 0 for v in split_values(line[:, 90:], 170, 5, count=3))


def test_locate_panels_finds_raised_slot(config):
    img = synth.ingame_frame(config, 3, SLOTS, LEADERBOARD, raised={2})
    ys = locate_panels(img, config.layout["ingame"]["slots"])
    normal, raised = config.layout["ingame"]["slots"]["y_candidates"]
    assert ys == [raised if i == 2 else normal for i in range(8)]


@requires_tesseract
def test_ingame_frame(config):
    img = synth.ingame_frame(config, 3, SLOTS, LEADERBOARD, raised={2})
    with OcrCore(config) as core:
        r = core.process(img)
    flat = r.flat()
    assert r.screen == "ingame"
    assert r.round == 3
    for i, s in enumerate(SLOTS, start=1):
        assert flat[f"slot{i}.ts"] == s["ts"], (i, r.slots[i - 1].ts)
        assert flat[f"slot{i}.ks"] == s["ks"], (i, r.slots[i - 1].ks)
        assert flat[f"slot{i}.team"] == TEST_TEAMS[i - 1]["id"], r.slots[i - 1].team_raw
        assert flat[f"slot{i}.eliminated"] == s["dead"], i
    for rank, (code, score) in enumerate(LEADERBOARD, start=1):
        assert flat[f"leaderboard{rank}.team"] == code, r.leaderboard[rank - 1].team_raw
        assert flat[f"leaderboard{rank}.score"] == score
    assert r.review == []


@requires_tesseract
def test_results_frame_after_resize(config):
    rows = [(t["name_en"], {"total_fk": 10.0 - i, "total_points": 90.5 - 10 * i}) for i, t in enumerate(TEST_TEAMS)]
    img = synth.results_frame(config, rows)
    small = cv2.resize(img, (1600, 900), interpolation=cv2.INTER_AREA)  # 다른 해상도 입력
    with OcrCore(config) as core:
        r = core.process(small)
    assert r.screen == "results"
    for rank, (name, values) in enumerate(rows, start=1):
        row = r.results[rank - 1]
        assert row.team_id == TEST_TEAMS[rank - 1]["id"], row.team_raw
        assert {k: v.value for k, v in row.values.items()} == values


@requires_tesseract
def test_covered_number_is_not_guessed(config):
    img = synth.ingame_frame(config, 3, SLOTS, LEADERBOARD)
    slots = config.layout["ingame"]["slots"]
    x, y, w, h = slot_field_box(slots, 3, slots["y_candidates"][0], "tsks")
    img[y:y + h, x + w - 38:x + w - 28] = 200  # KS "10.5" 의 앞자리 "1" 을 아이콘이 가림
    with OcrCore(config) as core:
        r = core.process(img)
    assert r.slots[3].ks.value is None and "slot4.ks" in r.review
    assert r.slots[0].ks.value == 3.0  # 다른 칸은 그대로 읽음


@requires_tesseract
def test_ad_over_panels_keeps_round_only(config):
    img = synth.ingame_frame(config, 4, SLOTS, LEADERBOARD, raised={1})
    img[840:, :1650] = 255  # 하단 광고. 관전 중인 팀의 TS/KS 줄만 위로 나옴
    with OcrCore(config) as core:
        r = core.process(img)
    assert (r.screen, r.round, r.leaderboard, r.review) == ("ingame", 4, [], [])
    assert all(s.panel_y is None and s.team_id is None and s.ts.value is None for s in r.slots)


@requires_tesseract
def test_other_match_footage_is_ignored(config):
    others = [("GBA", 93), ("QQX", 75), ("ZKV", 66), ("NRG", 48.5), ("WWP", 40), ("ICH", 31), ("DJN", 20), ("GWJ", 12)]
    with OcrCore(config) as core:
        r = core.process(synth.ingame_frame(config, 8 - 1, SLOTS, others))
    assert r.screen == "unknown" and r.flat() == {"screen": "unknown"}
    assert any("다른 경기" in w for w in r.warnings)


def test_find_eliminated_uses_guaranteed_placement():
    assert find_eliminated([(5.0, 3.0), (2.0, 0.0), (1.0, 0.0), (4.0, 4.0)]) == [False, False, True, True]
    assert find_eliminated([(3.0, 3.0), (0.0, 0.0)]) == [False, False]  # 아직 아무도 탈락하지 않음
    # 못 읽은 팀이 있으면, 혼자 가장 높은 팀은 확정하지 않음 (못 읽은 팀이 더 높을 수 있음)
    assert find_eliminated([(None, None), (5.0, 3.0), (1.0, 0.0)]) == [None, None, True]


@pytest.mark.parametrize(("diffs", "ok"), [
    ([0] * 8, True),
    ([1] * 7 + [0], True),
    ([7, 7, 5, 4, 3, 2, 1, 0], True),
    ([10, 7, 5, 4, 3, 2, 1, 0], True),
    ([1] * 6 + [2, 0], False),
    ([10, 7, 5, 4, 3, 2, 1, 1], False),
])
def test_placement_consistent(diffs, ok):
    assert placement_consistent([(4.0 + d, 4.0) for d in diffs], [10, 7, 5, 4, 3, 2, 1, 0]) is ok


def test_normalize_crop_removes_margins(config):
    img = synth.blank(config.layout)
    padded = cv2.copyMakeBorder(img, 0, 0, 100, 100, cv2.BORDER_CONSTANT, value=(0, 0, 0))
    out = normalize(padded, config.frame_size, crop=(100, 0, 1920, 1080))
    assert out.shape == (1080, 1920, 3)
    assert (out == img).all()


@requires_tesseract
@pytest.mark.parametrize("bar, ink", [((160, 47, 48), (255, 255, 255)), ((248, 255, 158), (60, 50, 10)), ((30, 30, 200), (90, 230, 250))])
def test_ingame_is_found_whatever_the_bar_color(config, bar, ink):
    """대회나 시즌이 바뀌어 상단 바의 색이 달라져도 인게임과 라운드 번호를 읽습니다."""
    img = synth.ingame_frame(config, 5, SLOTS, LEADERBOARD, bar=bar, ink=ink)
    with OcrCore(config) as core:
        r = core.process(img)
    assert (r.screen, r.round) == ("ingame", 5)
    assert [(s.ts.value, s.ks.value) for s in r.slots] == [(s["ts"], s["ks"]) for s in SLOTS]


@requires_tesseract
def test_highlight_replay_is_not_ingame(config):
    """HIGHLIGHTS 재방송에는 하단 패널이 그대로 있지만 "ROUND n" 이 없습니다."""
    img = synth.ingame_frame(config, 5, SLOTS, LEADERBOARD)
    synth.fill(img, config.layout["ingame"]["round_digit"]["box"], synth.BG)
    with OcrCore(config) as core:
        assert core.process(img).screen != "ingame"
