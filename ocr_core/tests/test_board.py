"""LEADERBOARD 글자로 순위표를 찾고 읽는 부분. 좌표 설정이 없으므로 위치와 디자인을 바꿔 가며 확인합니다."""

import cv2
import numpy as np
import pytest
import synth
from conftest import TEST_TEAMS, requires_tesseract

from ocr_core.board import find_boards, find_title
from ocr_core.digits import Reader, split_decimal
from ocr_core.pipeline import OcrCore, out_of_order
from ocr_core.tessapi import Word, parse_tsv

SCORES = [90.5, 80.5, 63.0, 52.0, 41.5, 40.0, 7.5, 3.0]


def table(rows=range(8), title=Word("LEADERBOARD", 64, 22, 105, 18), y0=66, pitch=24):
    """순위, 두 단어 이름, 오른쪽이 맞는 점수로 된 표의 단어들. rows 는 tesseract 가 찾은 줄."""
    out = [title]
    for r in rows:
        y = y0 + r * pitch - 7
        text = f"{SCORES[r]:.1f}"
        out += [Word(str(r + 1), 24, y, 7, 15), Word("TEAM", 42, y, 40, 15), Word("NAME", 88, y, 20 + r, 15), Word(text, 210 - 6 * len(text), y, 6 * len(text), 15)]
    return out


def test_title_in_one_or_two_lines():
    assert find_title([Word("KOREAN", 0, 0, 50, 10), Word("LEADERBOARD", 10, 20, 100, 18)]) == (10, 20, 100, 18)
    assert find_title([Word("LEADERBOAAD", 10, 20, 100, 18)]) == (10, 20, 100, 18)  # 한 글자 오독
    assert find_title([Word("BOARD", 113, 534, 226, 48), Word("LEADER", 99, 469, 255, 48)]) == (99, 469, 255, 113)
    assert find_title([Word("LEADER", 99, 469, 255, 48), Word("BOARD", 700, 534, 226, 48)]) is None  # 떨어진 글자
    assert find_title([Word("SCOREBOARD", 10, 20, 100, 18)]) is None


def test_finds_rows_and_columns():
    (board,) = find_boards(table())
    assert board.centers == tuple(66 + 24 * r for r in range(8))
    assert (board.names[0].left, board.names[0].right) == (42, 115)
    assert [(c.left, c.right) for c in board.numbers] == [(186, 210)]


def test_missing_edge_row_gives_both_positions():
    """맨 윗줄을 놓치면 위아래 어느 쪽이 빠졌는지 단어만으로는 알 수 없습니다. 읽어 보고 정합니다."""
    assert [b.centers[0] for b in find_boards(table(rows=range(1, 8)))] == [66, 90]


def test_no_board_without_title_or_with_extra_rows():
    assert find_boards(table()[1:]) == []
    assert find_boards([*table(), Word("9", 24, 66 + 8 * 24 - 7, 7, 15), Word("TEAM", 42, 66 + 8 * 24 - 7, 40, 15)]) == []


def test_parse_tsv_keeps_words_only():
    tsv = "level\tpage_num\n1\t1\t0\t0\t0\t0\t0\t0\t10\t10\t-1\t\n5\t1\t1\t1\t1\t1\t3\t4\t50\t12\t96.1\tLEADERBOARD\n5\t1\t1\t1\t1\t2\t9\t9\t5\t5\t95\t \n"
    assert parse_tsv(tsv) == [Word("LEADERBOARD", 3, 4, 50, 12)]


def number(whole: str, part: str, small: float) -> np.ndarray:
    img = np.full((60, 160, 3), 240, np.uint8)
    cv2.putText(img, whole, (20, 45), cv2.FONT_HERSHEY_DUPLEX, 1.2, (20, 20, 20), 2, cv2.LINE_AA)
    x = 20 + cv2.getTextSize(whole, cv2.FONT_HERSHEY_DUPLEX, 1.2, 2)[0][0]
    if part:
        cv2.rectangle(img, (x + 2, 41), (x + 5, 44), (20, 20, 20), -1)
        cv2.putText(img, part, (x + 9, 45), cv2.FONT_HERSHEY_DUPLEX, small, (20, 20, 20), 2, cv2.LINE_AA)
    return img


def test_split_decimal_finds_the_point_by_shape():
    whole, length, part = split_decimal(number("16", "5", 0.7))
    assert length == 2 and part is not None and whole.shape[0] > part.shape[0]
    assert split_decimal(number("16", "5", 1.2))[1] == 2
    assert split_decimal(number("165", "", 0))[1:] == (3, None)


def test_split_decimal_refuses_small_digit_without_point():
    """소수점이 뭉개져 안 보이면 16.5 를 165 로 읽지 않습니다."""
    img = number("16", "5", 0.7)
    x = 20 + cv2.getTextSize("16", cv2.FONT_HERSHEY_DUPLEX, 1.2, 2)[0][0]
    img[:, x + 1:x + 8] = 240
    assert split_decimal(img) is None


@requires_tesseract
@pytest.mark.parametrize("layout", [
    {},  # KEL: 왼쪽에 LEADER / BOARD 두 줄, 오른쪽에 표
    {"title": ([60, 110, 700, 130],), "at": (200, 330), "pitch": 86},  # 슈퍼 마스터즈: 표 위에 한 줄
])
def test_results_screen_anywhere(config, layout):
    rows = [(t["name_en"], {"total_fk": 10.0 - i, "total_points": 90.5 - 10 * i}) for i, t in enumerate(TEST_TEAMS)]
    with OcrCore(config) as core:
        r = core.process(synth.results_frame(config, rows, **layout))
    assert r.screen == "results"
    assert [(row.team_id, row.values["total_fk"].value, row.values["total_points"].value) for row in r.results] == [
        (t["id"], v["total_fk"], v["total_points"]) for t, (_, v) in zip(TEST_TEAMS, rows)
    ]


@requires_tesseract
def test_results_of_another_group_are_dropped(config):
    """같은 방송에서 이어지는 다른 조의 집계 화면을 이번 경기의 점수로 읽으면 안 됨"""
    names = ["Busan Lions", "Ulsan Hawks", "Jeju Orcas", "Sejong Foxes", "Suwon Titans", "Pohang Steel", "Mokpo Waves", "Gimhae Storm"]
    rows = [(n, {"total_fk": 10.0 - i, "total_points": 90.5 - 10 * i}) for i, n in enumerate(names)]
    with OcrCore(config) as core:
        r = core.process(synth.results_frame(config, rows))
    assert (r.screen, r.results) == ("unknown", [])


def cell(font, text, small, skip="", light=1.0):
    """견본을 이어 붙여 만든 숫자 칸. small 이면 소수부를 작은 글자로, skip 의 글자는 빼고 그립니다."""
    out = [np.full((font.glyphs[0].image.shape[0], 4), 20, np.uint8)]
    for i, c in enumerate(text):
        same = [g.image for g in font.glyphs if g.text == c]
        img = min(same, key=lambda g: g.shape[1]) if small and i == len(text) - 1 else max(same, key=lambda g: g.shape[1])
        out.append(np.full_like(img, 20) if c in skip else img)
    gray = cv2.copyMakeBorder(np.hstack([*out, out[0]]), 4, 4, 0, 0, cv2.BORDER_REPLICATE)
    return cv2.cvtColor((gray * light).astype(np.uint8), cv2.COLOR_GRAY2BGR)


def test_font_with_fixed_decimals_needs_the_point(config):
    """2026-12-25 라이브: 1위 줄은 노란색이라 어두워 소수점이 안 보였고, 20.0 이 200.0 이 될 뻔함"""
    font = config.glyph_font("s13_board")
    assert font.read(cell(font, "20.0", True)).text == "20.0"
    assert font.read(cell(font, "20.0", True, light=0.7)).text == "20.0"
    assert font.read(cell(font, "20.0", True, skip=".")).text == ""


@pytest.mark.parametrize("name", ["tsks", "leaderboard", "results", "s13_kills", "s13_total", "s13_board"])
def test_line_across_the_cell_does_not_blow_up(config, monkeypatch, name):
    """2026-12-25 라이브: 화면 전환 때 숫자 칸에 가로줄이 걸려, 폭 1px 소수점으로 나누는 경우의 수가 폭발해 판독이 멈춤"""
    font = config.glyph_font(name)
    calls = 0
    score = type(font)._score

    def counted(self, *args):
        nonlocal calls
        calls += 1
        assert calls < 20_000
        return score(self, *args)

    monkeypatch.setattr(type(font), "_score", counted)
    h = font.glyphs[0].image.shape[0]
    for bottom in range(1, 6):
        gray = np.full((h + 12, 72), 20, np.uint8)
        gray[h + 6 - bottom - 2:h + 6 - bottom, 6:66] = 255
        font.read(255 - gray if font.invert else gray)
        calls = 0


def test_known_font_does_not_fall_back(config):
    """화면이 어둡게 전환되는 동안 견본으로 못 읽는 표를 처음 보는 글꼴로 보면 42.5 가 425 로 읽힘"""
    calls = []

    def ocr(img, psm, whitelist):
        calls.append(psm)
        return "7"

    font = config.glyph_font("leaderboard")
    clear = [cell(font, t, False) for t in ("48", "42.5", "42", "37.5")]
    dark = [(c * 0.4).astype(np.uint8) for c in clear]
    reader = Reader(ocr, config.number_kinds())
    reader.read_column(dark, "score")
    assert calls  # 아직 글꼴을 모르므로 나눠 읽음
    calls.clear()
    assert [r.value for r in reader.read_column(clear, "score")] == [48.0, 42.5, 42.0, 37.5]
    assert [r.value for r in reader.read_column(dark, "score")] == [None] * 4
    assert not calls


@pytest.mark.parametrize(("scores", "suspects"), [
    ([34.5, 34.5, 25.0, 23.0], []),
    ([34.5, None, 25.0, 23.0], []),
    ([34.5, 34.5, 25.0, 23.0, 71.5, None, 12.0, 10.0], [4]),  # 2026-12-25 라이브에서 21.5 를 잘못 읽은 경우
    ([52.0, 40.0, 50.0, 30.0], [1, 2]),
    ([10.0, 20.0, 30.0], [0, 1, 2]),
])
def test_out_of_order(scores, suspects):
    assert out_of_order(scores) == suspects


@requires_tesseract
def test_impossible_results_go_to_review(config):
    """순위가 총점순이 아니거나 킬 점수가 총점보다 크면 잘못 읽은 것입니다."""
    rows = [(t["name_en"], {"total_fk": 10.0 - i, "total_points": 90.5 - 10 * i}) for i, t in enumerate(TEST_TEAMS)]
    rows[0][1]["total_fk"] = 95.5
    rows[4][1]["total_points"], rows[5][1]["total_points"] = 40.0, 50.0
    with OcrCore(config) as core:
        r = core.process(synth.results_frame(config, rows))
    assert {"results1.total_fk", "results5.total_points", "results6.total_points"} <= set(r.review)
