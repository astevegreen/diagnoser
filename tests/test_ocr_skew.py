"""Row grouping on a crooked scan (ING-14): the words are turned level by the page's skew before rows are formed.

The pages are synthetic: a small lab table laid out level at 300 dpi, then every word quad and line quad rotated
about the page's origin, as RapidOCR reports them for a scan fed in at an angle.
"""

import dataclasses
import math
from types import SimpleNamespace

import pytest

from diagnoser import ocr
from diagnoser.checks import MAX_SKEW, check_lab_rows, page_skew, rows
from diagnoser.ocr import Word

NAMES = ["Sodium", "Potassium", "Chloride", "Calcium", "Glucose", "Albumin"]
VALUES = ["139", "4.1", "101", "9.4", "91", "4.2"]
UNITS = ["mmol/L", "mmol/L", "mmol/L", "mg/dL", "mg/dL", "g/dL"]
RANGES = ["136-145", "3.5-5.1", "98-107", "8.6-10.2", "70-99", "3.5-5.2"]
TABLE = [[n, v, u, r, "LabA"] for n, v, u, r in zip(NAMES, VALUES, UNITS, RANGES, strict=False)]
FOOTER = "Reported by Example Laboratory"  # a line the engine gives no word boxes for

GAP, WORD_W, H, PITCH, TOP, LEFT = 420.0, 160.0, 35.0, 60.0, 300.0, 150.0


def _turn(points, deg):
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return [[x * c - y * s, x * s + y * c] for x, y in points]


def _rect(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def page(deg, line_deg=None, extra_lines=()):
    """A RapidOCR-shaped result for the table at `deg`; `line_deg(k)` tilts line k's own box differently (noise)."""
    boxes, txts, scores, per_line = [], [], [], []
    for k, tokens in enumerate(TABLE):
        y = TOP + PITCH * k
        quads = [_rect(LEFT + GAP * i, y, LEFT + GAP * i + WORD_W, y + H) for i in range(len(tokens))]
        line = _rect(LEFT - 4, y - 4, LEFT + GAP * (len(tokens) - 1) + WORD_W + 4, y + H + 4)
        tilt = deg if line_deg is None else line_deg(k)
        boxes.append(_turn(line, tilt))
        txts.append(" ".join(tokens))
        scores.append(0.95)
        per_line.append(tuple((t, 0.95, _turn(q, deg)) for t, q in zip(tokens, quads, strict=False)))
    y = TOP + PITCH * (len(TABLE) + 1)
    boxes.append(_turn(_rect(LEFT, y, LEFT + 1400, y + H), deg))
    txts.append(FOOTER)
    scores.append(0.9)
    per_line.append(((),))
    for quad, text in extra_lines:
        boxes.append(quad)
        txts.append(text)
        scores.append(0.9)
        per_line.append(((),))
    return SimpleNamespace(boxes=boxes, txts=txts, scores=scores, word_results=tuple(per_line))


def texts(grouped):
    return [[w.text for w in r] for r in grouped]


LEVEL = [*TABLE, [FOOTER]]


@pytest.mark.parametrize("deg", [0.0, 1.0, 2.0, 3.0, 5.0, -2.0, -5.0])
def test_a_crooked_page_groups_into_the_same_rows_and_cells(deg):
    words = ocr.rapid_words(page(deg))
    assert page_skew(words) == pytest.approx(deg, abs=1e-6)
    assert texts(rows(words)) == LEVEL


def test_at_two_degrees_the_words_without_their_angles_run_rows_together():
    """Today's grouping on its own merges the rows at 2°: the skew is what keeps them apart."""
    words = [dataclasses.replace(w, angle=None) for w in ocr.rapid_words(page(2.0))]
    assert page_skew(words) == 0.0
    assert texts(rows(words)) != LEVEL and len(rows(words)) < len(LEVEL)


def test_a_level_page_groups_exactly_as_without_angles():
    words = ocr.rapid_words(page(0.0))
    bare = [dataclasses.replace(w, angle=None) for w in words]
    assert page_skew(words) == 0.0
    assert [[(w.text, w.box) for w in r] for r in rows(words)] == [[(w.text, w.box) for w in r] for r in rows(bare)]
    assert texts(rows(words)) == LEVEL


def test_a_swap_between_rows_is_caught_at_two_degrees():
    words = {1: ocr.rapid_words(page(2.0))}
    right = [{"page": 1, "analyte": n, "value": v, "unit": u} for n, v, u in zip(NAMES, VALUES, UNITS, strict=False)]
    assert check_lab_rows(right, words) == []
    swapped = [dict(r) for r in right]
    swapped[1]["value"], swapped[5]["value"] = VALUES[5], VALUES[1]  # Potassium and Albumin, both in range
    assert [(c.index, c.kind) for c in check_lab_rows(swapped, words)] == [(1, "value_from_other_row"), (5, "value_from_other_row")]


def test_noisy_line_angles_still_level_the_page():
    noise = [0.4, -0.3, 0.2, -0.4, 0.1, 0.3]
    words = ocr.rapid_words(page(2.0, line_deg=lambda k: 2.0 + noise[k]))
    assert abs(page_skew(words) - 2.0) < 0.5
    assert texts(rows(words)) == LEVEL


def test_stamps_and_short_boxes_give_no_angle():
    stamp = _turn(_rect(2300, 300, 2700, 340), 90)  # a margin stamp standing on end
    tiny = _turn(_rect(2300, 800, 2340, 830), 30)  # a flag letter: too short to read a slope from
    words = ocr.rapid_words(page(3.0, extra_lines=[(stamp, "COPY"), (tiny, "H")]))
    assert ocr.line_angle(stamp) is None and ocr.line_angle(tiny) is None
    assert {w.text: w.angle for w in words}["COPY"] is None
    assert page_skew(words) == pytest.approx(3.0, abs=1e-6)
    assert texts(rows(words))[: len(TABLE)] == TABLE


def test_line_angle_reads_either_corner_order():
    quad = _turn(_rect(100, 100, 900, 140), 2.5)
    assert ocr.line_angle(quad) == pytest.approx(2.5)
    assert ocr.line_angle(quad[2:] + quad[:2]) == pytest.approx(2.5)  # starting at the bottom right
    assert ocr.line_angle(quad[1:] + quad[:1]) == pytest.approx(2.5)  # starting at the top right, sides first
    assert ocr.line_angle([[0, 0], [1, 1]]) is None and ocr.line_angle(None) is None


def test_angles_that_disagree_leave_the_page_as_it_is():
    """Half the lines at 0° and half at 4° (a folded page): no skew is trusted, and the rows are today's."""
    words = ocr.rapid_words(page(0.0, line_deg=lambda k: 0.0 if k % 2 else 4.0))
    assert page_skew(words) == 0.0
    bare = [dataclasses.replace(w, angle=None) for w in words]
    assert texts(rows(words)) == texts(rows(bare)) == LEVEL


def test_too_few_angles_give_no_skew():
    assert page_skew([Word("A", 1.0, (0, 0, 10, 10), 3.0), Word("B", 1.0, (20, 0, 30, 10), 3.0)]) == 0.0
    assert page_skew([Word("A", 1.0, (0, 0, 10, 10))] * 5) == 0.0  # a text layer's words carry none


def test_the_correction_is_clamped():
    def at(deg):
        return [Word(str(i), 1.0, (0, 0, 10, 10), deg) for i in range(5)]

    assert page_skew(at(20.0)) == MAX_SKEW and page_skew(at(-20.0)) == -MAX_SKEW
