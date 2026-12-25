"""Printed lines no row was read from, and ranges read otherwise than printed (left_out.py): what is listed, how rarely
wrongly, and what Review and auto-read do with it. Invented data."""

from __future__ import annotations

import html
import json
import re

import pytest
from starlette.testclient import TestClient

from diagnoser import extract, inventory, left_out, reading_testset, review, trust
from diagnoser.contract import PROMPT_VERSION
from diagnoser.errors import UserError
from diagnoser.inventory import sha256_file
from diagnoser.ocr import Word
from diagnoser.pdflib import pymupdf
from diagnoser.scrub import Scrubber
from diagnoser.serve.app import ServeState, create_app
from diagnoser.transcribe import FakeTranscriber

PORT = 8777
ORIGIN = f"http://127.0.0.1:{PORT}"
COLUMNS = (40, 220, 290, 380, 480)


def _page(*lines) -> dict[int, list[Word]]:
    """One page: a line is its text, or the texts of its columns."""
    out = []
    for y, line in enumerate(lines):
        for x, cell in zip(COLUMNS, [line] if isinstance(line, str) else line):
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
    ("", "0.50-1.30", False), ("0.50-1.10", "", False), ("0.50-1.10", "see note", False), ("0.5 to 1.1", "0.50-1.10", False),
])
def test_a_range_read_otherwise_than_its_line_prints_it(printed, read, warned):
    words = _page(f"Creatinine 0.88 mg/dL {printed}", "Sodium 140 mmol/L 136-145")
    checks = left_out.check_ranges("lab_results", [_lab("Creatinine", "0.88", "mg/dL", read)], words)
    assert [(c.index, c.kind) for c in checks] == ([(0, left_out.RANGE_DIFFERS)] if warned else [])
    assert left_out.RANGE_DIFFERS in review.CHECK_LABELS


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
                for x, text in zip(COLUMNS, row):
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
        return json.loads(review.staging_path(self.root, "pa", self.doc).read_text(encoding="utf-8"))

    def verified(self):
        path = review.verified_path(self.root, "pa", self.doc)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def screen(self):
        return review.screen(self.root, "pa", self.doc, cfg=self.fx.cfg)

    def form(self, **typed):
        m = self.screen()
        form = {"drawn_from": m["drawn_from"], "authored_by": "provider"} | {f: m["doc"][f] for f in review.DOC_FIELDS}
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
    assert {k: v for k, v in row.items() if v} == {"at": "1", "analyte_raw": "Non-HDL cholesterol", "value_raw": "134", "unit_raw": "mg/dL", "collected_at": "2025-03-14"}
    assert m["labs"][0]["values"]["value_raw"] == "92"  # what was typed before is kept
    assert m["unread_lines"][0]["added"] and "Added below" in report.client().get(f"/review/pa/{report.doc}").text
    report.post(**report.form(action=action))  # pressed again on an old page
    assert report.screen()["lab_adds"]["typed"] == 1

    assert report.post(**report.form(action="verify")).status_code == 303
    rec = report.verified()
    assert [r["analyte_raw"] for r in rec["lab_results"]] == [r[0] for r in ROWS] and "unread_lines" not in rec
    review.reopen(report.root, "pa", report.doc, "desktop")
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
    assert review.add_line(report.root, "pa", report.doc, report.form(), key) == "measurements"
    row = report.screen()["adds"]["rows"][0]
    assert (row["kind"], row["name"], row["value_raw"], row["unit_raw"]) == ("vital_sign", "Pulse", "64", "bpm")


def test_reading_it_again_in_full_clears_the_list(report):
    report.read()
    assert "unread_lines" in report.staged()
    assert "unread_lines" not in report.read(read=ROWS)
    assert report.screen()["unread_lines"] == []


@pytest.mark.parametrize("line_kept", [True, False])
def test_a_line_is_masked_like_other_text_and_never_stops_the_reading(line_kept):
    line = {"page": 2, "line": "Ferritin Quillon Testperson 48 ng/mL", "name": "Ferritin Quillon Testperson", "value": "48", "unit": "ng/mL", "range": "", "vital": False}

    class Leaks(Scrubber):  # as if the mask had missed it
        def __call__(self, text):
            return text

    names = ["Quillon Testperson"]
    (got,) = left_out.masked([line], Scrubber(names) if line_kept else Leaks(names))
    assert "Quillon" not in json.dumps(got) and got["page"] == 2 and ("48 ng/mL" in got.get("line", "")) == line_kept


def test_a_name_listed_later_is_masked_in_the_lines_kept(report):
    report.read(printed=[*ROWS[:2], ("Zorblatt Quimby index", "134", "mg/dL", "")])
    assert "Zorblatt" in json.dumps(report.staged()["unread_lines"])
    review.mask_and_rescrub(report.root, "pa", "Zorblatt Quimby", "names", "desktop")
    assert "Zorblatt" not in json.dumps(report.staged()["unread_lines"])
    assert report.client().get(f"/review/pa/{report.doc}").status_code == 200


def test_a_line_that_cant_be_shown_is_named_by_its_page(report):
    report.read()
    path = review.staging_path(report.root, "pa", report.doc)
    path.write_text(json.dumps(report.staged() | {"unread_lines": [{"page": 1}]}), encoding="utf-8")
    page = report.client().get(f"/review/pa/{report.doc}").text
    assert "A line with a name or an ID in it" in page and "add_line-" not in page
    with pytest.raises(UserError, match="the list of lines changed"):
        review.add_line(report.root, "pa", report.doc, report.form(), report.screen()["unread_lines"][0]["key"])


# ---- auto-read ----------------------------------------------------------------------------


@pytest.mark.parametrize(("read", "auto"), [(ROWS, True), (ROWS[:2], False)])
def test_a_report_with_a_line_left_out_is_never_read_automatically(report, read, auto):
    """Every row that came back passes: only the missing one holds the report."""
    trust.record_qualification(report.root, reader="gemini", model="fake", prompt_version=PROMPT_VERSION, checks_version=trust.CHECKS_VERSION, passed=True)
    report.fx.cfg.auto_read_digital_labs = True
    report.read(read=ROWS, extra=["First report"])  # the lab's first one is checked by a person
    review.verify(report.root, "pa", report.doc, report.form(), "desktop")
    report.path = report.path.with_name("second.pdf")
    staged = report.read(read=read)
    assert (report.verified() is not None) == auto and ("unread_lines" in staged) != auto


def test_a_range_read_wrong_holds_its_own_row(report):
    staged = report.read(read=[("Glucose", "91", "mg/dL", "70-109"), *ROWS[1:]])
    assert [(c["index"], c["kind"]) for c in staged["checks"]] == [(0, left_out.RANGE_DIFFERS)]
    assert trust._row_has_blocking_check(staged["checks"], "lab_results", 0, 1) and not trust._row_has_blocking_check(staged["checks"], "lab_results", 1, 1)
    assert "the range printed on this test's line isn't the one read here" in html.unescape(report.client().get(f"/review/pa/{report.doc}").text)


# ---- its date -----------------------------------------------------------------------------


def test_an_added_rows_date_follows_the_date_chosen_for_all_rows(report):
    report.read()
    path = review.staging_path(report.root, "pa", report.doc)
    path.write_text(json.dumps(report.staged() | {"candidate_dates": ["2025-03-14", "2025-03-16"]}), encoding="utf-8")
    review.add_line(report.root, "pa", report.doc, report.form(), report.screen()["unread_lines"][0]["key"])
    review.apply_candidate_date(report.root, "pa", report.doc, report.form(), "2025-03-16")
    assert report.screen()["lab_adds"]["rows"][0]["collected_at"] == "2025-03-16"
