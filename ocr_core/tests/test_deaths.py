"""처치자 없는 사망(감점 알림) 감지 테스트: 킬 로그 줄, 알림 상자, 한 번만 알리기."""

import synth
from conftest import TEST_TEAMS, requires_tesseract

from ocr_core.changes import ChangeTracker, Death, format_changes
from ocr_core.deaths import DeathNotice
from ocr_core.models import DeathReading, FrameResult, NumberReading, SlotReading
from ocr_core.pipeline import OcrCore


def notice(config):
    return DeathNotice(config.layout["ingame"]["death_notice"], config.base_dir)


def test_tells_killer_and_skips_team_wipe(config):
    img = synth.blank(config.layout)
    assert notice(config).lines(img) == [] and not notice(config).visible(img)
    synth.draw_kill_feed(img, config, [(7, 1, "BS_Hare"), ("RESTRICTED", 5, "DG_Curry"), ("전멸", 5, "Daegu Guardians"), (3, 7, "GNS_DINA")])
    assert [(line.slot, line.has_killer) for line in notice(config).lines(img)] == [(1, True), (5, False), (7, True)]


def test_reads_every_team_number(config):
    for first in (1, 5):  # 원인이 달라도 처치자의 번호 칸이 없으면 같은 줄로 봄
        img = synth.blank(config.layout)
        synth.draw_kill_feed(img, config, [("WILD ANIMAL", n, "AA_Player") for n in range(first, first + 4)])
        assert [line.slot for line in notice(config).lines(img)] == list(range(first, first + 4))


def test_death_box(config):
    img = synth.blank(config.layout)
    synth.draw_death_box(img, config)
    assert notice(config).visible(img)


@requires_tesseract
def test_pipeline_names_the_team(config):
    slots = [{"name": t["name_en"], "ts": 1.0, "ks": 0.0} for t in TEST_TEAMS]
    img = synth.ingame_frame(config, 1, slots, [])
    # 셋째 줄은 처치자의 번호 칸만 안 보이는 일반 킬, 둘째 줄은 "전멸" 이 가려져 처치자 없는 사망처럼 보이는 팀 전멸 안내. 이름 자리에 팀 이름이 나옴
    synth.draw_kill_feed(img, config, [("RESTRICTED", 5, "Player"), ("HIDDEN", 3, TEST_TEAMS[2]["id"]), (TEST_TEAMS[1]["id"] + "_Killer", 7, "Other")])
    synth.draw_death_box(img, config)
    with OcrCore(config) as core:
        r = core.process(img)
    assert r.death_notice
    assert [(d.slot, d.team_id, d.has_killer) for d in r.deaths] == [(5, TEST_TEAMS[4]["id"], False), (7, TEST_TEAMS[6]["id"], True)]
    assert not any("death" in key for key in r.flat())  # 상태가 아니라 사건이라 flat() 에는 넣지 않음


def frame(*deaths, box=False, slot_team="DG"):
    """deaths: (슬롯, 팀, 선수). 슬롯 5 의 패널에서는 slot_team 을 읽음."""
    score = NumberReading(1.0, "1.0", 1.0, "glyph")
    slot = SlotReading(slot=5, panel_y=0, team_id=slot_team, team_raw="", ts=score, ks=score, eliminated=False)
    return FrameResult(
        screen="ingame", screen_scores={}, round=3, slots=[slot] if slot_team else [],
        death_notice=box, deaths=[DeathReading(*d) for d in deaths],
    )


CURRY = (5, "DG", "DG_Curry")


def feed(tracker, *frames):
    return [d for f in frames for d in tracker.update(f).deaths]


def test_reported_once_after_two_readings():
    t = ChangeTracker()
    assert feed(t, frame(CURRY, box=True)) == []
    out = t.update(frame(CURRY, box=True))
    assert out.deaths == [Death("DG", "DG_Curry")] and "DG (DG_Curry)" in format_changes(out)
    similar = (5, "DG", "DG_Cumy")  # 이름을 조금 다르게 읽어도 같은 사망
    assert feed(t, frame(CURRY, box=True), frame(similar), frame(), frame(CURRY), *[frame()] * 30) == []


def test_unreadable_name_is_not_a_second_death():
    t = ChangeTracker()
    names = ["", "DG_Curry", "DG_Curry", "", "DG_C", "DG_Cuny", "DG_Curry"]
    assert feed(t, *[frame((5, "DG", n), box=True) for n in names], *[frame()] * 30) == [Death("DG", "DG_Curry")]


def test_single_reading_is_ignored():
    assert feed(ChangeTracker(), frame(CURRY), *[frame()] * 30) == []


def test_reported_without_the_box():
    """화면 분할에 상자가 가려져도 킬 로그만으로 알립니다. 대신 더 여러 번 읽어야 합니다."""
    t = ChangeTracker()
    assert feed(t, *[frame(CURRY)] * 3) == []
    assert feed(t, frame(CURRY), *[frame()] * 30) == [Death("DG", "DG_Curry")]
    assert feed(ChangeTracker(), *[frame(CURRY)] * 2, *[frame()] * 30) == [Death(None, "DG_Curry")]  # 애매하면 관리자에게


def test_kill_with_blurred_killer_is_not_a_deduction():
    """라이브에서 처치자의 번호 칸이 뭉개진 프레임이 있어도, 한 번이라도 보였으면 일반 킬입니다."""
    kill = (5, "DG", "DG_Curry", True)
    assert feed(ChangeTracker(), frame(CURRY), *[frame(kill)] * 5, *[frame(CURRY)] * 5, *[frame()] * 30) == []
    # 반대로 사망 상자가 함께 나왔으면 한 번 잘못 본 처치자에 속지 않음
    assert feed(ChangeTracker(), frame(kill, box=True), frame(CURRY, box=True), frame(CURRY), *[frame()] * 30) == [Death("DG", "DG_Curry")]
    assert feed(ChangeTracker(), frame(CURRY), frame(kill), frame((5, "DG", "DG_Peng"), box=True), frame((5, "DG", "DG_Peng"))) == [Death("DG", "DG_Peng")]


def test_each_player_and_each_death_counts():
    t = ChangeTracker()
    other = (5, "DG", "DG_Peng")
    assert feed(t, frame(CURRY, other, box=True), frame(CURRY, other)) == [Death("DG", "DG_Curry"), Death("DG", "DG_Peng")]
    assert feed(t, *[frame()] * 15, frame(CURRY, box=True), frame(CURRY)) == [Death("DG", "DG_Curry")]  # 부활한 뒤 다시 사망


def test_unknown_team_goes_to_admin():
    box_only = feed(ChangeTracker(), *[frame(box=True)] * 3, *[frame()] * 30)
    assert box_only == [Death(None, "")]  # 상자는 떴는데 킬 로그에서 못 찾음
    mixed = (5, "DTS", "DTS_Fable")  # 선수 이름의 팀과 슬롯의 팀이 다름
    t = ChangeTracker()
    feed(t, frame(), frame())
    assert feed(t, *[frame(mixed, box=True)] * 3, *[frame()] * 30) == [Death(None, "DTS_Fable")]
