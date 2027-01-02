"""Printed lines no row was read from, and ranges read otherwise than printed (left_out.py): what is listed, how rarely
wrongly, and what Review and auto-read do with it. Invented data."""

from __future__ import annotations

import html
import itertools
import json
import random
import re
import time

import pytest
from starlette.testclient import TestClient

from diagnoser import (
    extract, inventory, left_out, medicine_lines, reading_testset, review_files, review_form, review_mask,
    review_save, review_screen, review_words, trust,
)
from diagnoser.contract import PROMPT_VERSION
from diagnoser.errors import UserError
from diagnoser.inventory import sha256_file
from diagnoser.ocr import Word
from diagnoser.pdflib import pymupdf
from diagnoser.scrub import Scrubber
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from diagnoser.transcribe import FakeTranscriber

PORT = 8777
ORIGIN = f"http://127.0.0.1:{PORT}"
COLUMNS = (40, 220, 290, 380, 480)


def _page(*lines) -> dict[int, list[Word]]:
    """One page: a line is its text, or the texts of its columns."""
    out = []
    for y, line in enumerate(lines):
        for x, cell in zip(COLUMNS, [line] if isinstance(line, str) else line, strict=False):
            for w in cell.split():
                out.append(Word(w, 1.0, (x, y * 20, x + 5 * len(w), y * 20 + 12)))
                x += 5 * len(w) + 3
    return {1: out}


def _lab(analyte, value, unit="", ref_range=""):
    return {"page": 1, "analyte": analyte, "value": value, "unit": unit, "ref_range": ref_range}


def _found(words, labs=(), measured=(), texts=()):
    return left_out.left_out_lines(list(labs), list(measured), words, texts)


# ---- what looks like a result -------------------------------------------------------------


@pytest.mark.parametrize(("line", "name", "value", "unit", "printed_range"), [
    ("Non-HDL cholesterol 134 mg/dL", "Non-HDL cholesterol", "134", "mg/dL", ""),
    ("Hemoglobin A1c 7.1 % (4.0-5.6) H", "Hemoglobin A1c", "7.1", "%", "4.0-5.6"),
    ("WBC 5.6 K/uL 4.0 - 11.0", "WBC", "5.6", "K/uL", "4.0 - 11.0"),
    ("CRP < 0.5 mg/L <5.0", "CRP", "< 0.5", "mg/L", "<5.0"),
    ("INR 1.1 0.9-1.2", "INR", "1.1", "", "0.9-1.2"),
    ("CA 125 35 U/mL", "CA 125", "35", "U/mL", ""),
    ("CA 19-9 12 U/mL <37", "CA 19-9", "12", "U/mL", "<37"),
    ("Vitamin D 25 Hydroxy 32 ng/mL", "Vitamin D 25 Hydroxy", "32", "ng/mL", ""),
    ("High Sensitivity CRP 1.2 mg/L", "High Sensitivity CRP", "1.2", "mg/L", ""),
    ("Cholesterol 188H mg/dL (ref <200)", "Cholesterol", "188H", "mg/dL", "<200"),
    ("Blood pressure 118/76 mm Hg", "Blood pressure", "118/76", "mm Hg", ""),
])
def test_a_printed_result_that_was_not_read_is_listed(line, name, value, unit, printed_range):
    (found,) = _found(_page(line))
    assert (found["page"], found["line"]) == (1, line)
    assert (found["name"], found["value"], found["unit"], found["range"]) == (name, value, unit, printed_range)


NOT_RESULTS = """Example Valley Laboratory
1428 Larkspur Lane, Suite 400
Springfield, IL 62704
Phone: 555-0142 Fax: (555) 555-0143
CLIA 12D3456789
Page 1 of 2
Accession 123456789
Age: 45 years Sex: F
Patient ID: 0417
Collected: 03/14/2025 08:30
Reported: Mar 16, 2025
Fasting: 12 hours
Glucose tolerance 75 g given
Desirable <200 mg/dL
Borderline high 200-239 mg/dL
High >=240 mg/dL
Normal 70-99 Prediabetes 100-125 Diabetes >=126
Prediabetes: 5.7-6.4 %
Diabetes: >6.4 %
Deficient <20 ng/mL
Average risk 1.0-3.0 mg/L
Stage 3a 45-59 mL/min
Goal: LDL <70 mg/dL
LDL goal 70 mg/dL
Previous result: 102 mg/dL (01/10/2025)
Repeat if LDL is above 190 mg/dL.
Comment: eGFR 92 mL/min/1.73m2 calculated using CKD-EPI 2021
Risk of heart disease doubles above 160 mg/dL.
An LDL of 100 mg/dL or less lowers risk.
* Suggest repeating the liver panel within 30 days.
Limit of detection 0.5 mg/L
Sensitivity 98 % Specificity 99 %
Follicular phase 3.5 mIU/mL
Lisinopril 5 mg once daily
Reviewed by Dr. Fakemore 03/16/2025
Test Result Unit Reference
Women 12.0-15.5 g/dL Men 13.5-17.5 g/dL
Desirable: <200 mg/dL; Borderline: 200-239 mg/dL; High: >239 mg/dL
Reference range: 70-99 mg/dL
CKD stage 5 <15 mL/min/1.73m2
1st trimester 0.1-2.5 mIU/L
AM 6.2-19.4 ug/dL PM 2.3-11.9 ug/dL
Glucose Previous 102 mg/dL
01/10/2025 102 mg/dL
Specimen volume 5 mL
For patients with diabetes, 7.0 % is a common goal
Version 4.2""".splitlines()


@pytest.mark.parametrize("line", NOT_RESULTS)
def test_a_heading_a_legend_or_a_note_is_not_listed(line):
    assert _found(_page(line)) == []


TABLE = [("Glucose", "91", "mg/dL", "70-99", "102"), ("Sodium", "140", "mmol/L", "136-145", "139"), ("Potassium", "4.2", "mmol/L", "3.5-5.1", "4.4"),
         ("eGFR", "92", "mL/min/1.73 m2", ">59", "88"), ("Blood, urine", "Negative", "", "Negative", "Negative"), ("Urine pH", "6.0", "", "5.0-8.0", "5.5")]


def test_a_full_report_read_right_lists_nothing():
    """A results table with a previous-result column, among everything else a report prints."""
    words = _page(*NOT_RESULTS[:12], ("Test", "Result", "Unit", "Range", "Previous 01/10/2025"), *TABLE, *NOT_RESULTS[12:])
    labs = [_lab(*row[:4]) for row in TABLE]
    assert _found(words, labs) == [] and left_out.check_ranges("lab_results", labs, words) == []
    for i, row in enumerate(TABLE):  # and each of them left out is listed, alone
        assert [f["name"] for f in _found(words, labs[:i] + labs[i + 1:])] == [row[0]]


def test_a_result_in_words_or_without_a_unit_counts_only_in_the_columns_of_the_table():
    read = [_lab("Blood", "Negative"), _lab("Protein", "Trace")]
    table = [("Blood", "Negative"), ("Protein", "Trace"), ("Nitrite", "Positive"), ("Urobilinogen", "0.2")]
    assert [f["name"] for f in _found(_page(*table), read)] == ["Nitrite", "Urobilinogen"]
    assert _found(_page(*table[:2], "", "Nitrite Positive", "Urobilinogen 0.2"), read) == []


def test_two_tests_on_one_line_are_two():
    words = _page(("AST", "24", "U/L", "Sodium", "139 mmol/L 136-145"))
    assert [f["name"] for f in _found(words, [_lab("AST", "24")])] == ["Sodium"]


def test_what_a_row_covers():
    words = _page("Total cholesterol 188 mg/dL <200", "LDL cholesterol 109 mg/dL <100")
    assert [f["name"] for f in _found(words, [_lab("Cholesterol", "188")])] == ["LDL cholesterol"]
    # A misread value is another check's to mark: the line isn't also called unread.
    assert [f["name"] for f in _found(words, [_lab("LDL cholesterol", "190")])] == ["Total cholesterol"]
    # A name that isn't printed that way is known by its value.
    assert [f["name"] for f in _found(words, [_lab("Cholesterol, total", "188")])] == ["LDL cholesterol"]
    # What went into another table isn't unread.
    assert _found(_page("Vitamin D 32 ng/mL"), texts=[(1, "Vitamin D 32 ng/mL last spring")]) == []


@pytest.mark.parametrize(("printed", "read", "warned"), [
    ("0.50-1.10", "0.50-1.30", True), ("0.50 - 1.10", "0.5-1.1", False), ("(0.50-1.10)", "0.50-1.10", False), ("<1.10", "<1.30", True),
    ("<100", "0-100", False), ("0-100", "<100", False), ("0.0 - 100", "< 100", False), ("0-99", "<100", True), ("<100", "0-99", True), (">0", "0-100", True),
    ("", "0.50-1.30", False), ("0.50-1.10", "", False), ("0.50-1.10", "see note", False), ("0.5 to 1.1", "0.50-1.10", False),
])
def test_a_range_read_otherwise_than_its_line_prints_it(printed, read, warned):
    words = _page(f"Creatinine 0.88 mg/dL {printed}", "Sodium 140 mmol/L 136-145")
    checks = left_out.check_ranges("lab_results", [_lab("Creatinine", "0.88", "mg/dL", read)], words)
    assert [(c.index, c.kind) for c in checks] == ([(0, left_out.RANGE_DIFFERS)] if warned else [])
    assert left_out.RANGE_DIFFERS in review_words.CHECK_LABELS


@pytest.mark.parametrize("line", ["Vitamin B 12 450 pg/mL", "Factor 8 120 %", "Apolipoprotein B 100 90 mg/dL", "Vitamin B 12 >2000 pg/mL",
                                  "Vitamin B 12 : 450 pg/mL", "Vitamin B 12 H 450 pg/mL", "Factor 8 * 120 %", "Factor 8 <5 %", "Vitamin B 12, 450 pg/mL",
                                  "Interleukin 6 pg/mL 3.2 <7.0"])
def test_two_numbers_side_by_side_leave_the_value_open(line):
    """The first may belong to the name, or the second may be the last result: only the paper says."""
    (found,) = _found(_page(line))
    assert found["line"] == line and found["value"] == ""
    assert not found["range"].startswith(("<5", ">2000"))
    name, value = line.rsplit(" ", 2)[0], line.split()[-2]
    assert _found(_page(line), [_lab(name, value)]) == []  # read right, it is covered as ever


@pytest.mark.parametrize(("line", "value"), [
    ("Glucose 91 mg/dL 102", "91"), ("Glucose 91 mg/dL <100", "91"), ("Cholesterol 188 (ref <200) mg/dL", "188"), ("INR 1.1 0.9-1.2 1.0", "1.1"),
    ("Hemoglobin A1c 7.1% 6.9", "7.1%"),
])
def test_a_value_known_by_its_unit_or_its_range_is_filled_in(line, value):
    (found,) = _found(_page(line))
    assert found["value"] == value


def test_a_page_of_300_results_is_quick():
    """It once took a page apart again for every row on it: over 7 seconds."""
    names = [f"Analyte {chr(65 + i % 26)}{chr(97 + i // 26)}x" for i in range(300)]
    built = []

    class Counted(left_out._Page):
        def __init__(self, words):
            built.append(1)
            super().__init__(words)

    words, labs = _page(*((n, str(100 + i), "mg/dL", "70-99") for i, n in enumerate(names))), [_lab(n, str(100 + i), "mg/dL", "70-99") for i, n in enumerate(names)]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(left_out, "_Page", Counted)
        start = time.perf_counter()
        assert _found(words, labs[1:])[0]["name"] == names[0] and left_out.check_ranges("lab_results", labs, words) == []
        took = time.perf_counter() - start
    assert len(built) == 2 and took < 3  # about 0.15 s; the rest is for a busy machine


def test_the_test_set_read_right_raises_nothing():
    for case in reading_testset.CASES:
        words = reading_testset.render_words(case)
        assert _found(words, case.truth, case.measured) == [], case.id
        assert left_out.check_ranges("lab_results", list(case.truth), words) == [], case.id


def test_the_fixture_reports_read_right_raise_nothing(fx):
    from test_extract import RECORDINGS, _unverify

    _unverify(fx)
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    fake = FakeTranscriber({sha256_file(fx.files[k]): v for k, v in RECORDINGS.items()})
    rep = extract.run_extract(fx.cfg, fake, [sha256_file(fx.files[k])[:16] for k in RECORDINGS])
    assert rep.staged == len(RECORDINGS) and rep.unread_lines == 0 and left_out.RANGE_DIFFERS not in rep.checks


# ---- from the PDF to the page -------------------------------------------------------------

ROWS = [("Glucose", "91", "mg/dL", "70-99"), ("Sodium", "140", "mmol/L", "136-145"), ("Non-HDL cholesterol", "134", "mg/dL", "")]


class Report:
    def __init__(self, fx):
        self.fx, self.root = fx, fx.data_root
        self.path = fx.files["letterhead"].parent / "left out.pdf"

    def read(self, read=ROWS[:2], printed=ROWS, extra=()):
        with pymupdf.open() as doc:
            page = doc.new_page(width=612, height=792)
            rows = [("Synth Lab",), ("Collected: 2025-03-14",), *printed, *((line,) for line in extra)]
            for y, row in enumerate(rows):
                for x, text in zip(COLUMNS, row, strict=False):
                    page.insert_text((x, 60 + 22 * y), text, fontsize=10)
            doc.save(self.path)
        inventory.write(self.fx.cfg, inventory.scan(self.fx.cfg).inventory)
        sha = sha256_file(self.path)
        self.doc = sha[:16]
        reply = {"doc_type": "lab_report", "doc_date": "2025-03-14", "facility": "Synth Lab",
                 "lab_results": [_lab(*r) | {"collected_at": "2025-03-14"} for r in read]}
        self.rep = extract.run_extract(self.fx.cfg, FakeTranscriber({sha: reply}), [self.doc])
        assert self.rep.staged == 1, self.rep.problems
        return self.staged()

    def staged(self):
        return json.loads(review_files.staging_path(self.root, "pa", self.doc).read_text(encoding="utf-8"))

    def verified(self):
        path = review_files.verified_path(self.root, "pa", self.doc)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def screen(self):
        return review_screen.screen(self.root, "pa", self.doc, cfg=self.fx.cfg)

    def form(self, **typed):
        m = self.screen()
        form = {"drawn_from": m["drawn_from"], "authored_by": "provider"} | {f: m["doc"][f] for f in review_words.DOC_FIELDS}
        form |= {f"lab-{lab['i']}-{f}": v for lab in m["labs"] for f, v in lab["values"].items()}
        form |= {f"labadd-{n}-{f}": v for n, row in enumerate(m["lab_adds"]["rows"]) for f, v in row.items()}
        return form | typed

    def client(self):
        return TestClient(create_app(ServeState(ctx=self.fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)

    def post(self, **form):
        return self.client().post(f"/review/pa/{self.doc}", data=form, headers={"origin": ORIGIN})


@pytest.fixture
def report(fx):
    return Report(fx)


def test_review_quotes_the_line_and_its_button_fills_a_row_in(report):
    staged = report.read()
    assert [u["line"] for u in staged["unread_lines"]] == ["Non-HDL cholesterol 134 mg/dL"]
    assert report.rep.unread_lines == 1 and "Non-HDL" not in "\n".join(extract.summary(report.rep))
    page = html.unescape(report.client().get(f"/review/pa/{report.doc}").text)
    assert "These lines on the paper weren't read. Check whether any is a result." in page
    assert "<q>Non-HDL cholesterol 134 mg/dL</q>" in page and 'id="unread-rows"' not in page
    action = re.search(r'value="(add_line-[0-9a-f]+)"', page).group(1)

    sent = report.post(**report.form(action=action, **{"lab-0-value_raw": "92"}))
    assert sent.status_code == 303 and sent.headers["location"].endswith("?msg=line_added#add-lab_results")
    m = report.screen()
    (row,) = [r for r in m["lab_adds"]["rows"] if r]
    assert {k: v for k, v in row.items() if v} == {"at": "1", "analyte_raw": "Non-HDL cholesterol", "value_raw": "134", "unit_raw": "mg/dL", "collected_at": "2025-03-14", "from_line": m["unread_lines"][0]["key"]}
    assert m["labs"][0]["values"]["value_raw"] == "92"  # what was typed before is kept
    assert m["unread_lines"][0]["added"] and "Added below" in report.client().get(f"/review/pa/{report.doc}").text
    report.post(**report.form(action=action))  # pressed again on an old page
    assert report.screen()["lab_adds"]["typed"] == 1

    assert report.post(**report.form(action="verify", **{"over-lab-0": "typed:92"})).status_code == 303  # 91 is what the page prints
    rec = report.verified()
    assert [r["analyte_raw"] for r in rec["lab_results"]] == [r[0] for r in ROWS] and "unread_lines" not in rec
    review_save.reopen(report.root, "pa", report.doc, "desktop")
    assert report.screen()["unread_lines"] == []  # the person who verified it had seen them


def test_a_line_left_alone_doesnt_block_verify(report):
    report.read()
    assert report.post(**report.form(action="verify")).status_code == 303
    assert len(report.verified()["lab_results"]) == 2


def test_a_button_from_an_older_list_adds_nothing_and_keeps_what_was_typed(report):
    report.read()
    sent = report.post(**report.form(action="add_line-000000000000", **{"lab-0-value_raw": "92"}))
    assert sent.status_code == 422 and "the list of lines changed" in sent.text
    m = report.screen()
    assert m["lab_adds"]["typed"] == 0 and m["labs"][0]["values"]["value_raw"] == "92"


def test_a_vital_sign_is_added_as_a_measurement(report):
    report.read(printed=[*ROWS[:2], ("Pulse", "64", "bpm", "")])
    key = report.screen()["unread_lines"][0]["key"]
    assert review_form.add_line(report.root, "pa", report.doc, report.form(), key) == "measurements"
    row = report.screen()["adds"]["rows"][0]
    assert (row["kind"], row["name"], row["value_raw"], row["unit_raw"]) == ("vital_sign", "Pulse", "64", "bpm")


def test_reading_it_again_in_full_clears_the_list(report):
    report.read()
    assert "unread_lines" in report.staged()
    assert "unread_lines" not in report.read(read=ROWS)
    assert report.screen()["unread_lines"] == []


LISTED = ["1428 Larkspur Lane", "AB12 345 678", "Quillon Testperson", "Zorblatt-Quimby"]


def _hidden(*lines):
    return left_out.left_out_lines([], [], _page(*lines), (), Scrubber(LISTED))


@pytest.mark.parametrize("lines", [
    [("1428 Larkspur Lane", "Weight 70 kg")],
    [("Weight 70 kg", "1428 Larkspur Lane")],
    [("Pulse 64 bpm", "1428 Larkspur Lane", "Height 170 cm")],
    [("AB12 345 678", "mg/dL", "10-20")],
    [("Ferritin Quillon Testperson", "48", "ng/mL")],
    [("Pulse 64 bpm", "555-010-0142", "Height 170 cm")],  # known by its shape, not listed
    ["Pulse 64 bpm 1428 Larkspur", "Lane Weight 70 kg"],  # on into the next row
    ["Pulse 64 bpm Zorblatt-", "Quimby Weight 70 kg"],
    ["Pulse 64 bpm Quillon Test-", "person Weight 70 kg"],
    # Wrapped inside a cell, with the other cells between its pieces: the words come row by row.
    [("1428 Larkspur", "Ferritin 48 ng/mL"), ("Lane", "Albumin 4.1 g/dL")],
    [("Ferritin 48 ng/mL", "1428 Larkspur"), ("Albumin 4.1 g/dL", "Lane")],
    [("Quillon", "Ferritin 48 ng/mL"), ("Testperson", "Albumin 4.1 g/dL")],
    [("AB12 345", "Ferritin 48 ng/mL"), ("678", "Sodium 140 mmol/L")],
    [("AB12", "Ferritin 48 ng/mL"), ("345", "Sodium 140 mmol/L"), ("678", "Albumin 4.1 g/dL")],
    [("AB123", "Ferritin 48 ng/mL"), ("45678", "Sodium 140 mmol/L")],  # cut elsewhere than the list has it
    [("Zorblatt-", "Ferritin 48 ng/mL"), ("Quimby", "Sodium 140 mmol/L")],
    [("Quillon Test-", "Ferritin 48 ng/mL"), ("person", "Sodium 140 mmol/L")],
    [("Lane", "Ferritin 48 ng/mL"), ("1428 Larkspur", "Albumin 4.1 g/dL")],  # its rows the other way round
    [("1428", "Weight 70 kg", "Larkspur Lane")],
    # Other spellings of an address.
    [("1428 LARKSPUR LN", "Weight 70 kg")],
    [("1428 larkspur ln.", "Weight 70 kg")],
    [("1428 LARKSPUR", "Ferritin 48 ng/mL"), ("LN", "Albumin 4.1 g/dL")],
])
def test_a_line_whose_printed_row_the_mask_touches_is_only_its_page(lines):
    """The row is masked before it is cut: "Larkspur Lane Weight" alone is no listed text."""
    found = _hidden(*lines)
    assert found and all(f == {"page": 1} for f in found)


def test_an_identifier_hides_its_own_rows_only():
    found = _hidden("Ferritin 48 ng/mL", ("1428 Larkspur Lane", "Weight 70 kg"), "Albumin 4.1 g/dL")
    assert [f.get("name") for f in found] == ["Ferritin", None, "Albumin"]


def test_a_word_shared_with_a_listed_text_hides_no_result():
    """Only a row with a part of it whose other parts are all near is hidden, and not one beside the whole address."""
    listed = Scrubber(["30 High Street", "Rose White", "AB12 345 678"])
    results = [("Ferritin", "480", "ng/mL", "30-400", "High"), ("White", "5.6", "K/uL"), ("Sodium", "345", "mmol/L")]

    def shown(*lines):
        return [f.get("name") for f in left_out.left_out_lines([], [], _page(*lines), (), listed)]

    assert shown(*results) == ["Ferritin", "White", "Sodium"]
    assert shown("30 High Street", *results) == ["Ferritin", "White", "Sodium"]
    assert shown(*results, "a", "b", "c", "d", "Main Street") == ["Ferritin", "White", "Sodium"]
    assert shown(results[0], "Street", *results[1:]) == [None, "White", "Sodium"]


def test_an_address_wrapped_in_a_cell_reaches_no_file(report):
    ids = report.root / "private" / "identities.json"
    data = json.loads(ids.read_text(encoding="utf-8"))
    data["profiles"]["pa"].setdefault("addresses", []).append("1428 Larkspur Lane")
    ids.write_text(json.dumps(data), encoding="utf-8")
    staged = report.read(printed=[*ROWS[:2], ("1428 Larkspur", "Ferritin 48 ng/mL"), ("Lane", "Albumin 4.1 g/dL")])
    assert staged["unread_lines"] == [{"page": 1}, {"page": 1}] and "Larkspur" not in json.dumps(staged)


@pytest.mark.parametrize(("term", "lines", "shown"), [
    ("1428 Larkspur Lane", [("1428 Larkspur", "Ferritin 48 ng/mL"), ("Lane", "Sodium 140 mmol/L", "1428 Larkspur Lane")], []),
    ("1428 Larkspur Lane", ["1428 Larkspur Lane", ("Lane", "Sodium 140 mmol/L")], ["Lane Sodium 140 mmol/L"]),  # a shared word alone
    ("(312) 555-0142", [("312.555", "Ferritin 48 ng/mL"), ("0142", "Sodium 140 mmol/L")], []),
    ("(312) 555-0142", ["Creatinine 3.12 mg/dL", "Ferritin 555 ng/mL", "Sodium 142 mmol/L"], ["Creatinine 3.12 mg/dL", "Ferritin 555 ng/mL", "Sodium 142 mmol/L"]),
])
def test_a_wrapped_text_is_known_beside_a_whole_one_and_with_points(term, lines, shown):
    found = left_out.left_out_lines([], [], _page(*lines), (), Scrubber([term]))
    assert [f["line"] for f in found if f.get("line")] == shown


def test_a_range_over_a_number_is_no_phone_number():
    """Down a column, "150-400" and "4500" look like one: a shape is looked for in one row only."""
    words = _page(("Platelets", "250", "K/uL", "150-400"), ("4500", "WBC 5.6 K/uL"))
    assert [f["name"] for f in left_out.left_out_lines([], [], words, (), Scrubber(LISTED))] == ["Platelets", "WBC"]


def test_a_split_address_reaches_neither_the_staging_file_nor_the_page(report):
    ids = report.root / "private" / "identities.json"
    data = json.loads(ids.read_text(encoding="utf-8"))
    data["profiles"]["pa"].setdefault("addresses", []).append("1428 Larkspur Lane")
    ids.write_text(json.dumps(data), encoding="utf-8")
    staged = report.read(printed=[*ROWS[:2], ("1428 Larkspur Lane", "Weight 70 kg")])
    assert staged["unread_lines"] == [{"page": 1}]
    page = report.client().get(f"/review/pa/{report.doc}").text
    assert "Larkspur" not in page and "add_line-" not in page and "A line with a name or an ID in it" in page


@pytest.mark.parametrize(("printed", "term", "field", "piece"), [
    (("5512 Thistlebury Mews", "Weight 70 kg"), "5512 Thistlebury Mews", "addresses", "Thistlebury"),  # no street word its shape is known by
    (("Pulse 64 bpm", "5512 Thistlebury Mews", "Height 170 cm"), "5512 Thistlebury Mews", "addresses", "Thistlebury"),  # cut in two
    (("AB12 345 678 mg/dL", "10-20"), "AB12 345 678", "identifiers", "AB12"),
])
def test_a_text_listed_later_hides_the_pieces_of_it(report, printed, term, field, piece):
    """In the lines kept and in the row the button filled in, which keeps its page so that Verify asks for it."""
    report.read(printed=[*ROWS[:2], printed, ("Ferritin", "48", "ng/mL")])
    while key := next((u["key"] for u in report.screen()["unread_lines"] if not u["added"]), None):
        review_form.add_line(report.root, "pa", report.doc, report.form(**_adds(report)), key)
    before = json.dumps(report.staged())
    assert piece in before
    review_mask.mask_and_rescrub(report.root, "pa", term, field, "desktop")
    staged = report.staged()
    assert piece not in json.dumps(staged) and {"page": 1} in staged["unread_lines"]
    assert [u["line"] for u in staged["unread_lines"] if u.get("line")] == ["Ferritin 48 ng/mL"]
    added = [k for k, v in staged["review"]["draft"].items() if v == "Ferritin"]
    assert added and piece not in report.client().get(f"/review/pa/{report.doc}").text
    with pytest.raises(UserError, match="has no (value|measure|test name|test)"):
        review_save.verify(report.root, "pa", report.doc, report.form(**_adds(report)), "desktop")


@pytest.mark.parametrize(("line", "term", "hidden"), [
    ("Pulse 64 bpm 5512", "5512 Thistlebury Mews", True), ("Mews Height 170 cm", "5512 Thistlebury Mews", True), ("345 678 Weight 70 kg", "AB12 345 678", True), ("B7 512", "QB75 129", True),
    ("Quimby Weight 70 kg", "Zorblatt-Quimby", True), ("Thistle- Weight 70 kg", "5512 Thistlebury Mews", True), ("Non- HDL 134 mg/dL", "5512 Thistlebury Mews", False), ("Ferritin 48 ng/mL 30-400", "5512 Thistlebury Mews", False),
    ("Ferritin 48 ng/mL 30-400", "AB12 345 678", False), ("Hemoglobin A1c 7.1 % 4.0-5.6", "Zorblatt-Quimby", False),
])
def test_a_line_that_may_hold_an_end_of_a_text_listed_later_is_only_its_page(line, term, hidden):
    kept = {"page": 1, "line": line, "name": "", "value": "", "unit": "", "range": "", "vital": False}
    assert left_out.masked_again([kept], Scrubber([term])) == [{"page": 1} if hidden else kept]


def test_a_street_listed_later_is_known_by_its_short_form():
    kept = {"page": 1, "line": "Pulse 64 bpm LN", "name": "", "value": "", "unit": "", "range": "", "vital": False}
    assert left_out.masked_again([kept], Scrubber(["5512 Thistlebury Lane"])) == [{"page": 1}]


HAND = {"labadd-0-at": "1", "labadd-0-analyte_raw": "Ferritin", "labadd-0-value_raw": "30", "labadd-0-unit_raw": "ng/mL", "labadd-0-ref_text": "30-400",
        "labadd-0-flag": "High", "measadd-0-at": "1", "measadd-0-kind": "vital_sign", "measadd-0-name": "Pulse", "measadd-0-value_raw": "70", "measadd-0-unit_raw": "bpm"}


@pytest.mark.parametrize(("term", "hidden"), [("30 High Street", "Ferritin"), ("5512 Thistlebury Mews", "Thistlebury")])
def test_masking_a_text_leaves_a_row_typed_by_hand_alone(report, term, hidden):
    """Even one with the name or the value of a line that is hidden now, or with a number that the text holds too."""
    report.read(printed=[*ROWS[:2], ("5512 Thistlebury Mews", "Weight 70 kg"), ("Ferritin", "480", "ng/mL", "30-400", "High")])
    review_form.save_draft(report.root, "pa", report.doc, report.form(**HAND))
    res = review_mask.mask_and_rescrub(report.root, "pa", term, "addresses", "desktop")
    staged = report.staged()
    assert hidden not in json.dumps(staged["unread_lines"]) and res["emptied"] == []
    assert {k: v for k, v in staged["review"]["draft"].items() if k in HAND} == HAND


@pytest.mark.parametrize("edit", [{}, {"measadd-0-at": "2"}, {"measadd-0-value_raw": "71"}, {"measadd-0-value_raw": "71", "measadd-0-name": "Thistlebury Weight"}])
def test_a_filled_in_row_loses_only_the_boxes_that_may_hold_the_text_and_the_person_is_told(report, edit):
    """Whatever was changed in the row since the button filled it in."""
    report.read(printed=[*ROWS[:2], ("5512 Thistlebury Mews", "Weight 70 kg")])
    review_form.add_line(report.root, "pa", report.doc, report.form(), report.screen()["unread_lines"][0]["key"])
    page = report.client().get(f"/review/pa/{report.doc}").text
    (key,) = [u["key"] for u in report.screen()["unread_lines"]]
    assert f'name="measadd-0-from_line" value="{key}"' in page and "Boxes in this row were emptied" not in page
    report.post(**report.form(action="draft", **{**_adds(report), **edit}))  # as the page posts it
    sent = report.client().post(f"/review/pa/{report.doc}/mask", headers={"origin": ORIGIN}, data={
        "term": "5512 Thistlebury Mews", "field": "addresses", "drawn_from": report.screen()["drawn_from"]})
    assert sent.status_code == 303 and "Thistlebury" not in json.dumps(report.staged())
    (row,) = [r for r in report.screen()["adds"]["rows"] if r]
    at = edit.get("measadd-0-at", "1")
    assert {k: v for k, v in row.items() if v} == {"at": at, "kind": "vital_sign", "value_raw": edit.get("measadd-0-value_raw", "70"), "unit_raw": "kg", "from_line": key, "emptied": "name"}


def test_the_page_names_the_paper_whose_boxes_were_emptied(report):
    """Masked from another paper's page: the notice there names this one, and this one's row says it too."""
    report.read()
    other = report.doc
    report.path = report.path.with_name("second.pdf")
    report.read(printed=[*ROWS[:2], ("5512 Thistlebury Mews", "Weight 70 kg")])
    review_form.add_line(report.root, "pa", report.doc, report.form(), report.screen()["unread_lines"][0]["key"])
    client = report.client()
    sent = client.post(f"/review/pa/{other}/mask", headers={"origin": ORIGIN}, data={
        "term": "5512 Thistlebury Mews", "field": "addresses", "drawn_from": review_screen.screen(report.root, "pa", other, cfg=report.fx.cfg)["drawn_from"]})
    page = html.unescape(client.get(sent.headers["location"]).text)
    assert re.search(r"Some boxes you had added were emptied.*Fill them in again from the paper: second\.pdf \(Lab report, 2025-03-14\), page 1\.", page)
    assert "Boxes in this row were emptied" in html.unescape(client.get(f"/review/pa/{report.doc}").text)
    with pytest.raises(UserError, match="has no measure"):
        review_save.verify(report.root, "pa", report.doc, report.form(**_adds(report)), "desktop")
    review_save.verify(report.root, "pa", report.doc, report.form(**{**_adds(report), "measadd-0-name": "Weight"}), "desktop")
    assert "from_line" not in json.dumps(report.verified())


@pytest.mark.parametrize(("text", "term", "held"), [
    ("Larkspur Ferritin", "1428 Larkspur Lane", True), ("345", "AB12 345 678", True), ("30", "30 High Street", True), ("LN", "1428 Larkspur Lane", True),
    ("480", "30 High Street", False), ("30-400", "30 High Street", False), ("5", "AB12 345 678", False), ("%", "AB12 345 678", False),
    ("mg/dL", "AB12 345 678", False), ("g/L", "Quillon L Testperson", False), ("140", "AB12 345 678", False),
])
def test_what_may_be_a_piece_of_a_listed_text(text, term, held):
    assert left_out.holds_piece(text, Scrubber([term])) == held


def _adds(report):
    return {f"measadd-{n}-{f}": v for n, row in enumerate(report.screen()["adds"]["rows"]) for f, v in row.items()}


def test_a_verified_report_keeps_no_quoted_lines(report):
    """Masking a text listed later passes over the staging file of a verified report."""
    report.read()
    review_save.verify(report.root, "pa", report.doc, report.form(), "desktop")
    assert "unread_lines" not in report.staged()


def test_a_line_with_no_value_filled_in_asks_for_it(report):
    report.read(printed=[*ROWS[:2], ("Vitamin B 12 450 pg/mL",)])
    (line,) = report.screen()["unread_lines"]
    review_form.add_line(report.root, "pa", report.doc, report.form(), line["key"])
    assert report.screen()["unread_lines"][0]["added"]
    with pytest.raises(UserError, match="has no value"):
        review_save.verify(report.root, "pa", report.doc, report.form(), "desktop")
    review_form.add_line(report.root, "pa", report.doc, report.form(**{"labadd-0-value_raw": "450"}), line["key"])  # pressed again
    m = report.screen()
    assert m["lab_adds"]["typed"] == 1 and m["unread_lines"][0]["added"]


ALIKE = [("Vitamin B 12 450 pg/mL", "Vitamin B 6 20 ng/mL"), ("Factor 8 : 120 %", "Factor 9 : 95 %", "Factor 7 : 80 %"),
         ("Interleukin 6 pg/mL 3.2 <7.0", "Interleukin 8 pg/mL 4.1 <7.0"), ("Heart rate 1 64 72 bpm", "Heart rate 2 66 74 bpm", "Heart rate 3 68 76 bpm")]


@pytest.mark.parametrize(("lines", "order"), [(lines, order) for lines in ALIKE for order in itertools.permutations(range(len(lines)))])
def test_one_row_stands_for_one_line(report, lines, order):
    """Lines of one page whose names read alike and whose values are left open, pressed in any order."""
    report.read(printed=[*ROWS[:2], *((line,) for line in lines)])
    keys = [u["key"] for u in report.screen()["unread_lines"]]
    assert len(set(keys)) == len(lines) and all(u["value"] == "" for u in report.staged()["unread_lines"])

    def added():
        return {n for n, u in enumerate(report.screen()["unread_lines"]) if u["added"]}

    def rows():
        return sum(report.screen()[adds]["typed"] for adds in ("lab_adds", "adds"))

    for count, n in enumerate(order, 1):
        report.post(**{**report.form(action=f"add_line-{keys[n]}"), **_adds(report)})
        assert added() == set(order[:count]) and rows() == count
        assert report.client().get(f"/review/pa/{report.doc}").text.count('value="add_line-') == len(lines) - count
    first = next(k.removesuffix("from_line") for k, v in {**report.form(), **_adds(report)}.items() if k.endswith("from_line") and v == keys[order[0]])
    name = "name" if first.startswith("meas") else "analyte_raw"
    report.post(**{**report.form(action="draft"), **_adds(report), f"{first}value_raw": "7", f"{first}{name}": "Typed anew"})  # typed over
    assert added() == set(order[1:]) and rows() == len(lines)
    page = report.client().get(f"/review/pa/{report.doc}").text
    assert page.count("The row below was changed") == 1 and page.count('value="add_line-') == 1 and f'value="add_line-{keys[order[0]]}"' in page
    report.post(**{**report.form(action="draft"), **{k: "" if k.startswith(first) and not k.endswith("from_line") else v for k, v in {**report.form(), **_adds(report)}.items()}, "action": "draft"})
    assert added() == set(order[1:]) and rows() == len(lines) - 1  # its row was cleared
    report.post(**{**report.form(action=f"add_line-{keys[order[0]]}"), **_adds(report)})
    assert added() == set(order) and rows() == len(lines)


def test_a_row_typed_by_hand_counts_for_a_line_by_name_and_value(report):
    report.read(printed=[*ROWS[:2], ("Vitamin B 12 450 pg/mL",), ("Ferritin", "48", "ng/mL")])
    typed = {"labadd-0-at": "1", "labadd-0-analyte_raw": "Vitamin B", "labadd-0-value_raw": "450", "labadd-1-at": "1", "labadd-1-analyte_raw": "Ferritin", "labadd-1-value_raw": "49"}
    review_form.save_draft(report.root, "pa", report.doc, report.form(**typed))
    assert [u["added"] for u in report.screen()["unread_lines"]] == [False, False]
    review_form.save_draft(report.root, "pa", report.doc, report.form(**typed | {"labadd-1-value_raw": "48"}))
    assert [u["added"] for u in report.screen()["unread_lines"]] == [False, True]


def _own_rows(added, lines, rows):
    """Whether each line shown as added can be given a row of its own that could stand for it."""
    def fits(key, row):
        n = lines[key]
        same = (row["at"], row["analyte_raw"], row["value_raw"]) == (str(n["page"]), n["name"], n["value"]) and row["unit_raw"] in ("", n["unit"])
        return row.get("from_line") == key or bool(n["value"]) and same

    taken = {}

    def give(key, seen):
        for i, row in enumerate(rows):
            if i not in seen and fits(key, row):
                seen.add(i)
                if i not in taken or give(taken[i], seen):
                    taken[i] = key
                    return True
        return False

    return all(give(key, set()) for key in added)


def test_no_row_ever_stands_for_two_lines():
    """For any set of alike lines and rows, whatever number a row holds: one of this reading, of another, or none."""
    rng, some = random.Random(7), 0
    for _ in range(4000):
        lines = {}
        for n in range(rng.randint(1, 5)):
            name, value, unit = rng.choice(["Neutrophils", "Factor"]), rng.choice(["5", "5", "6", ""]), rng.choice(["%", "K/uL", ""])
            lines[str(n)] = {"page": rng.choice([1, 1, 2]), "line": f"{name} {value or '5 6'} {unit}", "name": name, "value": value, "unit": unit}
        rows = [{"at": rng.choice(["1", "1", "2"]), "analyte_raw": rng.choice(["Neutrophils", "Factor"]), "value_raw": rng.choice(["5", "5", "6", ""]),
                 "unit_raw": rng.choice(["%", "K/uL", ""]), "from_line": rng.choice(["", "", "0", "1", "2", "999999"])} for _ in range(rng.randint(0, 5))]
        added, changed = review_form._lines_added(lines, {f"labadd-{i}-{f}": v for i, row in enumerate(rows) for f, v in row.items()})
        assert len(added) <= len(rows) and not added & changed and _own_rows(added, lines, rows), (lines, rows, added)
        some += len(added) > 1
    assert some > 400


@pytest.mark.parametrize(("units", "added"), [
    (["%"], [True, False]), (["K/uL"], [False, True]), ([""], [True, False]), (["", "%"], [True, True]), (["%", "%"], [True, False]), (["g/L", "g/L"], [False, False]),
])
def test_a_row_typed_by_hand_takes_one_line_the_one_with_its_unit_first(report, units, added):
    report.read(printed=[*ROWS[:2], ("Neutrophils", "5", "%"), ("Neutrophils", "5", "K/uL")])
    typed = {f"labadd-{n}-{f}": v for n, unit in enumerate(units) for f, v in (("at", "1"), ("analyte_raw", "Neutrophils"), ("value_raw", "5"), ("unit_raw", unit))}
    review_form.save_draft(report.root, "pa", report.doc, report.form(**typed))
    assert [u["added"] for u in report.screen()["unread_lines"]] == added
    assert report.client().get(f"/review/pa/{report.doc}").text.count('value="add_line-') == added.count(False)


def test_a_filled_in_row_stands_for_one_line_after_the_paper_is_read_again(report):
    """With the draft kept, whose row holds a number of the reading before."""
    report.read(printed=[*ROWS[:2], ("Neutrophils", "5", "%"), ("Neutrophils", "5", "K/uL")])
    review_form.add_line(report.root, "pa", report.doc, report.form(), report.screen()["unread_lines"][1]["key"])
    path = review_files.staging_path(report.root, "pa", report.doc)
    again = report.staged()
    for u in again["unread_lines"]:
        u["id"] += 5000
    path.write_text(json.dumps(again), encoding="utf-8")
    assert [u["added"] for u in report.screen()["unread_lines"]] == [False, True]


@pytest.mark.parametrize(("typed", "still"), [
    ({"value_raw": "450"}, True), ({"analyte_raw": "Vitamin B 12", "value_raw": "450"}, True), ({"analyte_raw": "vitamin B12", "value_raw": "450", "unit_raw": "ng/L"}, True),
    ({"value_raw": "45"}, False), ({"analyte_raw": "Vitamin B 6", "value_raw": "20"}, False), ({"analyte_raw": "Ferritin"}, False),
])
def test_a_row_typed_over_gives_its_line_the_button_back(report, typed, still):
    """Not one completed with what the line prints, where the line left open which number is the value."""
    report.read(printed=[*ROWS[:2], ("Vitamin B 12 450 pg/mL",)])
    key = report.screen()["unread_lines"][0]["key"]
    review_form.add_line(report.root, "pa", report.doc, report.form(), key)
    review_form.save_draft(report.root, "pa", report.doc, report.form(**{f"labadd-0-{f}": v for f, v in typed.items()}))
    page = report.client().get(f"/review/pa/{report.doc}").text
    assert ("Added below" in page, "The row below was changed" in page, f'value="add_line-{key}"' in page) == (still, not still, not still)
    review_form.add_line(report.root, "pa", report.doc, report.form(), key)
    m = report.screen()
    assert m["lab_adds"]["typed"] == (1 if still else 2) and m["unread_lines"][0]["added"]
    assert all(m["lab_adds"]["rows"][0][f] == v for f, v in typed.items())  # what was typed over it stays


def test_a_changed_value_the_line_prints_plainly_gives_the_button_back(report):
    report.read(printed=[*ROWS[:2], ("Ferritin", "48", "ng/mL", "30-400")])
    review_form.add_line(report.root, "pa", report.doc, report.form(), report.screen()["unread_lines"][0]["key"])
    review_form.save_draft(report.root, "pa", report.doc, report.form(**{"labadd-0-value_raw": "30"}))
    (line,) = report.screen()["unread_lines"]
    assert (line["added"], line["changed"]) == (False, True)


def test_a_paper_read_before_the_lines_had_numbers(report):
    """Each button is its own, and a row that was marked as emptied keeps its warning and what Verify asks."""
    report.read(printed=[*ROWS[:2], ("Ferritin", "48", "ng/mL"), ("Chloride", "101", "mmol/L", "70-99")])
    path = review_files.staging_path(report.root, "pa", report.doc)
    path.write_text(json.dumps(report.staged() | {"unread_lines": [{k: v for k, v in u.items() if k != "id"} for u in report.staged()["unread_lines"]]}), encoding="utf-8")
    assert re.findall(r'value="add_line-([^"]*)"', report.client().get(f"/review/pa/{report.doc}").text) == ["0", "1"]
    assert report.post(**report.form(action="add_line-1")).status_code == 303
    assert [u["added"] for u in report.screen()["unread_lines"]] == [False, True]
    report.post(**report.form(action="draft", **{"labadd-0-from_line": "emptied", "labadd-0-ref_text": ""}))
    sent = report.post(**report.form(action="verify"))
    text = html.unescape(sent.text)
    assert sent.status_code == 422 and BANNER in text and "the range may have held part of a text you asked to hide" in text
    assert report.post(**report.form(action="verify", **{"labadd-0-ref_text": "70-99"})).status_code == 303


@pytest.mark.parametrize("listed", ["500000", "500-000", "50/00/00"])
def test_a_lines_number_is_never_a_listed_text(report, listed, monkeypatch):
    monkeypatch.setattr(extract.secrets, "randbelow", lambda _n: 400_000)
    ids = report.root / "private" / "identities.json"
    data = json.loads(ids.read_text(encoding="utf-8"))
    data["profiles"]["pa"].setdefault("identifiers", []).append(listed)
    ids.write_text(json.dumps(data), encoding="utf-8")
    assert [u["id"] for u in report.read()["unread_lines"]] == [500_001]


def test_a_lines_key_says_nothing_of_the_line(report):
    """It is drawn anew at each reading, so a row filled in from the reading before stands for no line by it."""
    def keys():
        report.read(printed=[*ROWS[:2], ("Vitamin B 12 450 pg/mL",), ("Ferritin", "48", "ng/mL")])
        return {u["key"] for u in report.screen()["unread_lines"]}

    first = keys()
    assert len(first) == 2 and all(re.fullmatch("[0-9]{6}", k) and Scrubber(LISTED)(k) == k for k in first)
    path = review_files.staging_path(report.root, "pa", report.doc)
    path.unlink()
    assert not first & keys()


def _listed_after(report, term, printed):
    """A row filled in from a line, then a text listed: the page's fields from before."""
    report.read(printed=[*ROWS[:2], printed])
    review_form.add_line(report.root, "pa", report.doc, report.form(), report.screen()["unread_lines"][0]["key"])
    before = {**report.form(), **_adds(report)}
    review_mask.mask_and_rescrub(report.root, "pa", term, "addresses", "desktop")
    return before


@pytest.mark.parametrize("action", ["verify", "draft"])
@pytest.mark.parametrize("cleared", [False, True])
def test_a_page_from_before_the_masking_cant_put_the_piece_back(report, action, cleared):
    """Nor when the row had been cleared on another page, so that masking found only the line to hide."""
    report.read(printed=[*ROWS[:2], ("5512 Thistlebury Mews", "Weight 70 kg")])
    review_form.add_line(report.root, "pa", report.doc, report.form(), report.screen()["unread_lines"][0]["key"])
    old = {**report.form(), **_adds(report)}
    if cleared:
        review_form.save_draft(report.root, "pa", report.doc, report.form())
    review_mask.mask_and_rescrub(report.root, "pa", "5512 Thistlebury Mews", "addresses", "desktop")
    kept = report.staged()
    sent = report.post(**old | {"action": action, "measadd-0-value_raw": "71", "lab-0-value_raw": "92"})
    assert sent.status_code == 409 and "Thistlebury" not in sent.text and "nothing was written" in sent.text
    assert re.search(r'name="measadd-0-value_raw" value="71"', sent.text) and re.search(r'name="lab-0-value_raw"[^>]*value="92"', sent.text)
    assert report.staged() == kept and report.verified() is None
    assert report.post(**{**report.form(action="draft"), **_adds(report)}).status_code == 303  # the page as it is now


def test_a_refused_page_gives_back_what_was_typed_when_the_list_of_texts_is_damaged(report):
    """Without the list no piece can be told, so every box the button filled in goes, and nothing else."""
    old = _listed_after(report, "5512 Thistlebury Mews", ("5512 Thistlebury Mews", "Weight 70 kg"))
    (report.root / "private" / "identities.json").write_text("{bad", encoding="utf-8")
    hand = {"labadd-0-at": "1", "labadd-0-analyte_raw": "Ferritin", "labadd-0-value_raw": "48"}
    sent = report.post(**old | hand | {"action": "draft", "lab-0-value_raw": "92"})
    assert sent.status_code == 409 and "Thistlebury" not in sent.text and 'name="labadd-0-analyte_raw" value="Ferritin"' in sent.text
    assert re.search(r'name="lab-0-value_raw"[^>]*value="92"', sent.text) and 'name="measadd-0-value_raw" value=""' in sent.text


def test_a_text_that_touches_nothing_here_refuses_no_page(report):
    """Though it masks a text typed by hand, as the page would when it saves."""
    _listed_after(report, "88 Elm Road", ("5512 Thistlebury Mews", "Weight 70 kg"))
    typed = report.form(**_adds(report)) | {"labadd-0-at": "1", "labadd-0-analyte_raw": "77 Quimby Road", "labadd-0-value_raw": "1"}
    review_form.save_draft(report.root, "pa", report.doc, typed)
    before = {**report.form(), **_adds(report)}
    review_mask.mask_and_rescrub(report.root, "pa", "77 Quimby Road", "addresses", "desktop")
    assert "Quimby" not in json.dumps(report.staged())
    assert report.post(**before | {"action": "draft"}).status_code == 303


BANNER, NONE = "Boxes in this row were emptied", 'name="labadd-0-none_printed"'


@pytest.mark.parametrize(("fill", "ref_text"), [({"labadd-0-ref_text": "70-99"}, "70-99"), ({"labadd-0-none_printed": "on"}, None)])
def test_an_emptied_range_is_filled_in_or_said_not_to_be_printed(report, fill, ref_text):
    _listed_after(report, "99 Elm Road", ("Chloride", "101", "mmol/L", "70-99"))

    def page():
        return html.unescape(report.client().get(f"/review/pa/{report.doc}").text)

    assert BANNER in page() and NONE in page() and "The paper prints no range for this row" in page()
    sent = report.post(**report.form(action="verify"))
    assert sent.status_code == 422 and "the range may have held part of a text you asked to hide" in html.unescape(sent.text) and report.verified() is None
    report.post(**report.form(action="draft", **fill))
    assert BANNER not in page() and (f"{NONE} checked" in page()) == (ref_text is None)  # a tick can be taken back
    assert report.post(**report.form(action="verify")).status_code == 303
    row = report.verified()["lab_results"][-1]
    assert (row["analyte_raw"], row.get("ref_text")) == ("Chloride", ref_text) and "none_printed" not in json.dumps(report.verified())


def test_a_tick_that_nothing_is_printed_holds_for_the_boxes_it_was_given_for(report):
    """A second text empties another box of the row: the person is asked about that one too."""
    _listed_after(report, "99 Elm Road", ("Chloride", "101", "mmol/L", "70-99"))
    review_form.save_draft(report.root, "pa", report.doc, report.form(**{"labadd-0-none_printed": "on"}))
    review_mask.mask_and_rescrub(report.root, "pa", "Mmol 12", "identifiers", "desktop")
    assert report.screen()["lab_adds"]["emptied"] == [{"open": True, "may_be_none": ["range", "unit"]}]
    with pytest.raises(UserError, match="the range and the unit may have held"):
        review_save.verify(report.root, "pa", report.doc, report.form(), "desktop")


def test_a_name_listed_later_is_masked_in_the_lines_kept(report):
    report.read(printed=[*ROWS[:2], ("Zorblatt Quimby index", "134", "mg/dL", "")])
    assert "Zorblatt" in json.dumps(report.staged()["unread_lines"])
    review_mask.mask_and_rescrub(report.root, "pa", "Zorblatt Quimby", "names", "desktop")
    assert "Zorblatt" not in json.dumps(report.staged()["unread_lines"])
    assert report.client().get(f"/review/pa/{report.doc}").status_code == 200


def test_a_line_that_cant_be_shown_is_named_by_its_page(report):
    report.read()
    path = review_files.staging_path(report.root, "pa", report.doc)
    path.write_text(json.dumps(report.staged() | {"unread_lines": [{"page": 1}]}), encoding="utf-8")
    page = report.client().get(f"/review/pa/{report.doc}").text
    assert "A line with a name or an ID in it" in page and "add_line-" not in page
    with pytest.raises(UserError, match="the list of lines changed"):
        review_form.add_line(report.root, "pa", report.doc, report.form(), report.screen()["unread_lines"][0]["key"])


# ---- auto-read ----------------------------------------------------------------------------


@pytest.mark.parametrize(("read", "extra", "held"), [(ROWS, [], None), (ROWS[:2], [], "unread_lines"), (ROWS, ["Allergies: latex"], "unread_medicines")])
def test_a_report_with_a_line_left_out_is_never_read_automatically(report, read, extra, held):
    """Every row that came back passes: only the missing one, or an allergy nobody read (medicine_lines.py), holds the report."""
    trust.record_qualification(report.root, reader="gemini", model="fake", prompt_version=PROMPT_VERSION, checks_version=trust.CHECKS_VERSION, passed=True)
    report.fx.cfg.auto_read_digital_labs = True
    report.read(read=ROWS, extra=["First report"])  # the lab's first one is checked by a person
    review_save.verify(report.root, "pa", report.doc, report.form(), "desktop")
    report.path = report.path.with_name("second.pdf")
    staged = report.read(read=read, extra=extra)
    assert (report.verified() is not None) == (held is None) and [k for k in ("unread_lines", "unread_medicines") if k in staged] == ([held] if held else [])


@pytest.mark.parametrize("printed", [
    [("Allergens",), ("Peanut IgE", "0.10", "kU/L", "0-0.34"), ("Egg white IgE", "0.12", "kU/L", "0-0.34")],
    [("Allergen", "Result", "Units", "Range"), ("Peanut IgE", "0.10", "kU/L", "0-0.34")],
    [("DRUGS",), ("Digoxin", "1.2", "ng/mL", "0.8-2.0")],
    [("Medications: none",), *ROWS],
])
def test_a_report_of_allergens_or_drug_levels_is_still_read_automatically(report, printed, monkeypatch):
    """Its rows stand under "Allergens" or "DRUGS", and aren't an allergy or a medicine nobody read (medicine_lines.py). A fault in
    that check holds it."""
    trust.record_qualification(report.root, reader="gemini", model="fake", prompt_version=PROMPT_VERSION, checks_version=trust.CHECKS_VERSION, passed=True)
    report.fx.cfg.auto_read_digital_labs = True
    report.read(read=ROWS, extra=["First report"])  # the lab's first one is checked by a person
    review_save.verify(report.root, "pa", report.doc, report.form(), "desktop")
    rows = [r for r in printed if len(r) == 4 and r[1] != "Result"]
    report.path = report.path.with_name("second.pdf")
    staged = report.read(read=rows, printed=printed)
    assert "unread_medicines" not in staged and "unchecked_medicine_pages" not in staged and report.verified() is not None

    def fails(*_a, **_k):
        raise IndexError

    monkeypatch.setattr(medicine_lines, "check_rows", fails)
    report.path = report.path.with_name("third.pdf")
    staged = report.read(read=rows, printed=printed, extra=["Third report"])
    assert staged["unchecked_medicine_pages"] == [1] and report.verified() is None


def test_a_range_read_wrong_holds_its_own_row(report):
    staged = report.read(read=[("Glucose", "91", "mg/dL", "70-109"), *ROWS[1:]])
    assert [(c["index"], c["kind"]) for c in staged["checks"]] == [(0, left_out.RANGE_DIFFERS)]
    assert trust._row_has_blocking_check(staged["checks"], "lab_results", 0, 1) and not trust._row_has_blocking_check(staged["checks"], "lab_results", 1, 1)
    assert "the range printed on this test's line isn't the one read here" in html.unescape(report.client().get(f"/review/pa/{report.doc}").text)


# ---- its date -----------------------------------------------------------------------------


def test_an_added_rows_date_follows_the_date_chosen_for_all_rows(report):
    report.read()
    path = review_files.staging_path(report.root, "pa", report.doc)
    path.write_text(json.dumps(report.staged() | {"candidate_dates": ["2025-03-14", "2025-03-16"]}), encoding="utf-8")
    review_form.add_line(report.root, "pa", report.doc, report.form(), report.screen()["unread_lines"][0]["key"])
    review_form.apply_candidate_date(report.root, "pa", report.doc, report.form(), "2025-03-16")
    assert report.screen()["lab_adds"]["rows"][0]["collected_at"] == "2025-03-16"
