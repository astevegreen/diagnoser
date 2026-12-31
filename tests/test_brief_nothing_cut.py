"""On the brief a doctor reads, nothing is cut off: every cell of every table, and the name at the top, prints to its last word.
Synthetic words and numbers only."""

import copy
import re

import pymupdf
import pytest
from test_brief_set_view import GOLDEN_BRIEF

from diagnoser import brief

NEEDS_EDGE = pytest.mark.skipif(brief.find_edge() is None, reason="needs Microsoft Edge")
WHO = {"name": "Quillon Testperson", "birth_date": "1979-04-17"}


def _pdf(tmp_path, b, who=WHO, size=8):
    page = tmp_path / "brief.html"
    page.write_text(brief.render_html(b, who, size), encoding="utf-8")
    with pymupdf.open("pdf", brief._printed(page)) as doc:
        # Words of one cell are together when read by block, and a word broken over two lines is joined again.
        return doc.page_count, "".join("".join(p.get_text() for p in doc).split())


def _long(b, allergies):
    """Make every cell of the golden brief too long for its column; returns what each now says."""
    said = []

    def long(word):
        said.append(f"{word} of the synthetic kind that goes on and on over the edge zindle{100 + len(said)}")
        return said[-1]

    s = b["sections"]
    s["issues"]["rows"][0] |= {k: long(k) for k in ("title", "body_site", "onset", "status")}
    s["issues"]["rows"][0]["severities"] = [long("severity")]
    for row in s["labs"]["rows"]:
        row |= {k: long(k) for k in ("name", "day", "value", "unit", "range", "flag", "cite")}
        row["specimen"], row["prior"] = None, [long("earlier"), long("before that")]
    s["medications"]["rows"][0] |= {k: long(k) for k in ("name", "kind", "dose", "since")}
    if allergies:
        s["allergies"]["rows"][0] |= {k: long(k) for k in ("substance", "reaction", "severity", "basis", "cite")}
    else:
        s["allergies"]["rows"] = []
    s["allergies"]["negatives"]["rows"][0] |= {k: long(k) for k in ("match_label", "cite")}
    s["possibilities"] = {"rows": [{"label": long("possibility"), "for": {"refs": [long("for")], "more": 0},
                                    "against": {"refs": [long("against")], "more": 0}}], "more": 0, "placeholder": False}
    s["questions"]["rows"] = [{"text": long("question")}]
    s["open_loops"]["rows"][0] |= {k: long(k) for k in ("text", "due_by", "cite")}
    return said


@NEEDS_EDGE
@pytest.mark.slow
@pytest.mark.parametrize("allergies", [True, False])  # with none, the conditions ruled out are a table of their own
def test_every_long_cell_is_printed_to_its_last_word(tmp_path, allergies):
    b = copy.deepcopy(GOLDEN_BRIEF)
    name = "Quillon Augustin Bartholomew Testperson-Zindlebury of the Longer Name"
    said = [*_long(b, allergies), name, "17 Apr 1979"]
    _pages, flat = _pdf(tmp_path, b, {"name": name, "birth_date": "1979-04-17"})
    assert [t for t in said if "".join(t.split()) not in flat] == [] and "\u2026" not in flat


def _ordinary():
    """A full page of everyday rows: as many as the brief shows of each, with the units, ranges and earlier values that labs print."""
    b = copy.deepcopy(GOLDEN_BRIEF)
    s = b["sections"]
    issue, lab = s["issues"]["rows"][0], s["labs"]["rows"][0]
    s["issues"]["rows"] = [issue | {"title": f"Synthetic issue {n}"} for n in range(4)]
    units = [("112", "mL/min/1.73 m2", ">59"), ("7.3", "x10E3/uL", "3.4-10.8"), ("1.30", "mg/dL", "0.76-1.27"), ("148", "mmol/L", "134-144")] * 2
    s["labs"]["rows"] = [lab | {"name": f"Synthetic test {n}, serum", "value": v, "unit": u, "range": r, "prior": [f"{v} {u} (2024-03-15)", f"{v} {u} (2023-09-02)"]}
                         for n, (v, u, r) in enumerate(units)]
    med = s["medications"]["rows"][0]
    s["medications"]["rows"] = [med | {"name": f"Synthetic medicine {n}", "kind": "prescription", "dose": "20 mg twice a day", "since": "2024-02-11"} for n in range(8)]
    s["allergies"]["negatives"]["rows"] = [{"match_label": f"Synthetic negative {n}", "stated_at": "2025-02-01", "cite": "A1"} for n in range(5)]
    s["open_loops"]["rows"] = [{"text": f"Repeat synthetic panel {n} in three months.", "due_by": "2025-06-14", "cite": "A1"} for n in range(5)]
    return b


@NEEDS_EDGE
@pytest.mark.slow
@pytest.mark.parametrize("allergies", [True, False])
def test_a_brief_of_everyday_rows_still_fits_one_sheet(tmp_path, allergies):
    b = _ordinary()
    if not allergies:
        b["sections"]["allergies"]["rows"] = []
    whole = [size for size, caps in brief.FITS if not caps]  # what `render` tries before it leaves a row out
    pages, flat = _pdf(tmp_path, b, size=whole[2])
    assert pages == 1  # with as many rows as the brief ever shows of each
    assert "mL/min/1.73m2" in flat and "2Sep2023" in flat and "Syntheticnegative4" in flat
    b["sections"]["labs"]["rows"] = b["sections"]["labs"]["rows"][:5]
    assert _pdf(tmp_path, b, size=whole[0])[0] == 1  # and with five abnormal results, in the largest type


def test_the_copied_lines_of_a_lab_table_are_whole():
    """The pages after the brief: a value or range too wide for its column goes on below, never cut to another value."""
    row = {"line": 12, "analyte_raw": "Synthetic enzyme antibody, second method", "value_raw": "123456789.012345", "unit_raw": "mL/min/1.73 m2",
           "ref_text": "between 1234567.5 and 2345678.5", "flag": "Critical-High", "collected_at": "2025-05-01"}
    short = {"line": 13, "analyte_raw": "Zindle", "value_raw": "7", "unit_raw": "U/L", "ref_text": "<9", "flag": "", "collected_at": "2025-05-01"}
    [page] = brief.tabular_pages("A1", "d" * 16, [row, short], [[12, 13]])
    lines = page.splitlines()
    assert all(len(x) <= brief._TEXT_WIDTH for x in lines)
    starts = [lines[2].index(h) for h in ("Test", "Value", "Unit", "Range", "Flag", "Collected")] + [None]
    first, last = 4, next(i for i, x in enumerate(lines) if x.startswith("  13"))
    cells = ["".join(x[a:b] for x in lines[first:last]) for a, b in zip(starts, starts[1:], strict=False)]
    assert ["".join(x.split()) for x in cells] == ["".join(str(row[k]).split()) for k in ("analyte_raw", "value_raw", "unit_raw", "ref_text", "flag", "collected_at")]
    assert lines[last].split() == ["13", "Zindle", "7", "U/L", "<9", "2025-05-01"]


def test_no_cell_has_a_style_that_cuts_it():
    style = re.search(r"<style>(.*?)</style>", brief.render_html(GOLDEN_BRIEF, WHO), re.S).group(1)
    assert "ellipsis" not in style and "overflow: hidden" not in style
