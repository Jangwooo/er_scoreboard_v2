from conftest import TEST_TEAMS

from ocr_core.teams import TeamMatcher, normalize_name


def matcher():
    return TeamMatcher(TEST_TEAMS)


def test_normalize_strips_ellipsis_and_case():
    assert normalize_name("Gyeongbuk Ascen...") == "GYEONGBUKASCEN"
    assert normalize_name(" nrg ") == "NRG"


def test_code_exact():
    assert matcher().match("GIN") == ("GIN", 1.0)


def test_truncated_panel_name():
    team, score = matcher().match("Gyeongbuk Ascen...")
    assert team == "GBA" and score >= 0.9


def test_fuzzy_ocr_noise():
    team, _ = matcher().match("Jeju Sundlal")
    assert team == "JSD"


def test_misread_code():
    assert matcher().match("DIN")[0] is None  # DJN 과 GIN 모두 한 글자 차이
    assert matcher().match("JSO")[0] == "JSD"  # 비슷한 팀이 하나뿐


def test_match_all_uses_each_team_once():
    codes = [t["code"] for t in TEST_TEAMS]
    read = ["DIN" if c == "DJN" else c for c in codes]
    assert matcher().match_all(read) == codes  # GIN 이 다른 줄에 있으므로 DIN 은 DJN
    assert matcher().match_all(["DIN", "NRG"]) == [None, "NRG"]  # GIN 이 안 보이면 알 수 없음
    assert matcher().match_all(["JSO", "JSQ", "NRG", ""]) == [None, None, "NRG", None]  # 둘 다 JSD 와 비슷
    assert matcher().match_all(["JSO", "JSD"]) == [None, "JSD"]  # JSD 는 이미 있으므로 JSO 는 모르는 팀


def test_ambiguous_name_is_not_guessed():
    m = TeamMatcher([{"id": "A", "aliases": ["Seoul Red"]}, {"id": "B", "aliases": ["Seoul Rex"]}])
    assert m.match("Seoul Rep")[0] is None
    assert m.match("Seoui Red")[0] == "A"


def test_unknown():
    team, _ = matcher().match("ZZZZZZZZ")
    assert team is None
    assert matcher().match("") == (None, 0.0)
