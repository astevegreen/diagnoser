"""Month first or day first (date_order.py): the signals, what is held, what Review shows and what a lab's order is learned from."""

from __future__ import annotations

import html
import re
import json
import time
from datetime import date

import pytest
from starlette.testclient import TestClient

from diagnoser import (
    date_order, extract, inventory, records, review_files, review_form, review_mask, review_save, review_screen,
    review_words, rowkey, setup_people, trust,
)
from diagnoser.contract import PROMPT_VERSION
from diagnoser.date_order import DAY_FIRST, MONTH_FIRST, Decision, decide, evidence
from diagnoser.dates import read_event_date, read_printed_date
from diagnoser.errors import UserError
from diagnoser.inventory import sha256_file
from diagnoser.missing_records import _dates
from diagnoser.pdflib import pymupdf
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from diagnoser.transcribe import FakeTranscriber

ON = date(2026, 1, 20)
PORT = 8777
ORIGIN = f"http://127.0.0.1:{PORT}"


def _found(lines=(), *stored, birth=None, table="lab_results", on=ON):
    return evidence(lines, [(table, d) for d in stored], on=on, birth=birth)


# ---- one date ---------------------------------------------------------------------------


@pytest.mark.parametrize(("printed", "month", "day"), [
    ("05/03/2025", "2025-05-03", "2025-03-05"),
    ("5.3.2025 08:15", "2025-05-03T08:15", "2025-03-05T08:15"),
    ("14/03/2025", "14/03/2025", "2025-03-14"),
    ("03/14/2025", "2025-03-14", "03/14/2025"),
    ("05/03/25", "2025-05-03", "2025-03-05"),
    ("2025-03-05", "2025-03-05", "2025-03-05"),
    ("20250305", "2025-03-05", "2025-03-05"),
    ("31/02/2025", "31/02/2025", "31/02/2025"),
])
def test_a_printed_date_in_each_order(printed, month, day):
    assert read_printed_date(printed, past=True, today=ON)[0] == month
    assert read_printed_date(printed, past=True, day_first=True, today=ON)[0] == day


def test_a_two_digit_year_goes_by_the_day_the_document_was_read():
    assert read_printed_date("05/03/27", past=True, day_first=True, today=ON)[0] == "05/03/27"  # neither 2027 nor 1927
    assert read_printed_date("05/03/98", past=True, day_first=True, today=ON)[0] == "1998-03-05"
    assert read_event_date("03/2025", day_first=True) == ("2025-03", None)


# ---- the signals ------------------------------------------------------------------------


@pytest.mark.parametrize(("lines", "stored", "order"), [
    (["Printed 14/03/2025"], ["05/03/2025"], DAY_FIRST),
    (["Printed 03/14/2025"], ["05/03/2025"], MONTH_FIRST),
    ([], ["05/03/2025", "14/03/2025"], DAY_FIRST),
    (["Collected 05/03/2025 (5 March 2025)"], ["05/03/2025"], DAY_FIRST),
    (["Collected 05/03/2025", "Seen May 3, 2025"], ["05/03/2025"], MONTH_FIRST),
    (["Collected 05/03/2025", "Drawn 2025-03-05T08:15"], ["05/03/2025"], DAY_FIRST),
    (["Collected 05/03/2025", "05-Mar-2025"], ["05/03/2025"], DAY_FIRST),
    (["Collected 05/03/25", "5 March 2025"], ["05/03/25"], DAY_FIRST),
    (["Reported 14/03/25"], ["05/03/25"], DAY_FIRST),
])
def test_the_document_proves_its_own_order(lines, stored, order):
    assert decide(_found(lines, *stored)) == Decision(order, "proof")


def test_the_persons_own_birth_date_proves_the_order():
    found = _found(["DOB: 04/07/1980", "Collected: 05/03/2025"], "05/03/2025", birth=date(1980, 7, 4))
    assert decide(found) == Decision(DAY_FIRST, "proof")


@pytest.mark.parametrize("line", ["Ratio 1/14/03/2025/7", "Lot 14-03/2025", "Ref 14.03.25", "Phone 555-13-10-2020", "Printed 24-10-2999", "Copied 2025/03/14"])
def test_numbers_that_are_no_such_date_prove_nothing(line):
    assert _found([line], "05/03/2025")["proof"] == []


@pytest.mark.parametrize("line", [
    "Accession 24/10/2011", "Lot no. 24-10-2011", "Ref: 24/10/2011", "ABC 24/10/2011", "24/10/2011",
])
def test_one_id_shaped_like_a_date_never_decides_a_document(line):
    lines = ["Collected: 05/03/2025", "Glucose 91 70-99", line]
    found = _found(lines, "05/03/2025")
    assert found["proof"] == [] and decide(found) == Decision(MONTH_FIRST, "unset", hold=True)
    assert decide(found, MONTH_FIRST) == Decision(MONTH_FIRST, "lab")
    # Beside real proof of the other order it is no conflict.
    assert decide(_found([*lines, "Reported: 03/14/2025"], "05/03/2025")) == Decision(MONTH_FIRST, "proof")


@pytest.mark.parametrize("line", [
    "Collected: 05/03/2025 24/10/2011", "Collected: 05/03/2025 | 24/10/2011", "Collected: 05/03/2025 08:15 24-10-2011",
    "Lab Report 24-10-2011", "Result 24-10-2011", "Sample: 24/10/2011", "Accession 11/10/2011 24/10/2011",
])
def test_a_number_beside_a_date_or_a_bare_noun_only_makes_a_setting_unsure(line):
    found = _found([line], "05/03/2025")
    assert found["proof"] == []
    assert decide(found, None, MONTH_FIRST) == Decision(MONTH_FIRST, "conflict", hold=True)


@pytest.mark.parametrize("line", ["Collected: 05/03/2025 - 24/10/2011", "Collected: 05/03/2025 / 24/10/2011", "Collected: 05/03/2025 to 24-10-2011"])
def test_a_number_before_the_date_it_follows_is_no_end_of_a_range(line):
    found = _found([line], "05/03/2025")
    assert found["proof"] == []
    assert decide(found, None, MONTH_FIRST) == Decision(MONTH_FIRST, "conflict", hold=True)


@pytest.mark.parametrize("line", ["Period: 05/03/2025 - 24/10/2025", "Period: 05/03/2025 / 14/03/2025", "Period: 14/03/2025 - 14/03/2025"])
def test_a_range_that_runs_forward_proves_the_order(line):
    assert _found([line], "05/03/2025")["proof"] == [DAY_FIRST]


def test_a_long_line_of_dates_is_read_in_good_time():
    line = "the patient was seen on 05/03/2025 and again later, " * 3000
    start = time.perf_counter()
    _found([line], "05/03/2025")
    assert time.perf_counter() - start < 10  # it took 18 s before only the words nearby were read


def test_a_lone_number_that_isnt_called_an_id_makes_a_setting_unsure():
    lines = ["Collected: 05/03/2025", "ABC 24/10/2011"]
    assert decide(_found(lines, "05/03/2025"), None, MONTH_FIRST) == Decision(MONTH_FIRST, "conflict", hold=True)
    assert decide(_found(lines, "05/03/2025"), None, DAY_FIRST) == Decision(DAY_FIRST, "setting")
    assert decide(_found([lines[0], "Accession 24/10/2011"], "05/03/2025"), None, MONTH_FIRST) == Decision(MONTH_FIRST, "setting")


@pytest.mark.parametrize("lines", [
    ("DOB: 25/12/1980",),
    ("Printed: 14.03.2025",),
    ("Printed: 14/03/2025T09:30",),
    ("Printed: 14 / 03 / 2025",),
    ("Period 05/03/2025 / 14/03/2025",),
    ("Period 05/03/2025-14/03/2025",),
    ("Period 05/03/2025 08:15 to 14/03/2025 09:00",),
    ("Date Result", "14/03/2025 91", "15/04/2025 93"),  # a column of dates
])
def test_a_date_in_a_dates_place_proves_day_first(lines):
    assert decide(_found(["Collected: 05/03/2025", *lines], "05/03/2025")) == Decision(DAY_FIRST, "proof")


@pytest.mark.parametrize(("lines", "stored", "birth", "order"), [
    ([], "02/06/2026", None, None),  # 6 February and 2 June 2026: both ahead of the day it was read
    ([], "02/01/2026", None, DAY_FIRST),  # 1 February is ahead, 2 January isn't
    ([], "01/02/2026", None, MONTH_FIRST),
    ([], "03/05/1980", date(1980, 4, 1), DAY_FIRST),  # 5 March is before the birth
    (["Collected: 05/03/2025", "Reported: 06/03/2025"], "05/03/2025", None, None),
    (["Collected: 05/03/2025", "Reported: 04/04/2025"], "05/03/2025", None, DAY_FIRST),  # 3 May is after the report of it
    (["Collected: 05/03/2025", "Reported: 8 April 2025"], "05/03/2025", None, DAY_FIRST),
])
def test_an_order_that_gives_an_impossible_date_is_ruled_out(lines, stored, birth, order):
    got = decide(_found(lines, stored, birth=birth))
    assert (got.order, got.basis) == ((order, "ruled_out") if order else (MONTH_FIRST, "unset"))


def test_a_due_date_may_lie_ahead_so_it_rules_nothing_out():
    found = _found([], "02/01/2026", table="follow_ups")
    assert found["ruled_out"] == [] and decide(found) == Decision(MONTH_FIRST, "unset", hold=True)


def test_the_day_it_was_first_read_decides_what_is_ahead_not_the_clock():
    assert _found([], "02/01/2026", on=date(2026, 6, 1))["ruled_out"] == []


@pytest.mark.parametrize(("lab", "setting", "expected"), [
    (None, None, Decision(MONTH_FIRST, "unset", hold=True)),
    (None, MONTH_FIRST, Decision(MONTH_FIRST, "setting")),
    (None, DAY_FIRST, Decision(DAY_FIRST, "setting")),
    (DAY_FIRST, None, Decision(DAY_FIRST, "lab")),
    (DAY_FIRST, MONTH_FIRST, Decision(DAY_FIRST, "lab")),  # what the lab does beats the habit
    (MONTH_FIRST, DAY_FIRST, Decision(MONTH_FIRST, "lab")),
])
def test_without_a_signal_of_its_own_the_lab_then_the_setting_decides(lab, setting, expected):
    assert decide(_found([], "05/03/2025"), lab, setting) == expected


@pytest.mark.parametrize(("lines", "stored", "lab", "order"), [
    (["Printed 14/03/2025", "Sent 03/14/2025"], "05/03/2025", None, MONTH_FIRST),  # proof of both
    (["Printed 14/03/2025"], "05/03/2025", MONTH_FIRST, DAY_FIRST),  # proof against the lab's order
    (["Printed 14/03/2025"], "01/02/2026", None, DAY_FIRST),  # proof of an order that is ahead
    ([], "02/01/2026", MONTH_FIRST, DAY_FIRST),
])
def test_signals_that_disagree_hold_the_document(lines, stored, lab, order):
    assert decide(_found(lines, stored), lab) == Decision(order, "conflict", hold=True)


@pytest.mark.parametrize(("lab", "setting", "expected"), [
    (DAY_FIRST, None, Decision(DAY_FIRST, "conflict", hold=True)),
    (None, DAY_FIRST, Decision(DAY_FIRST, "conflict", hold=True)),
    (None, MONTH_FIRST, Decision(MONTH_FIRST, "setting")),
    (None, None, Decision(MONTH_FIRST, "unset", hold=True)),
])
def test_an_order_the_lab_has_printed_otherwise_is_doubted(lab, setting, expected):
    assert decide(_found([], "05/03/2025"), lab, setting, {MONTH_FIRST}) == expected
    assert decide(_found(["Printed 14/03/2025"], "05/03/2025"), None, setting, {MONTH_FIRST}) == Decision(DAY_FIRST, "proof")


def test_a_setting_that_the_document_disproves_holds_nothing():
    assert decide(_found(["Printed 14/03/2025"], "05/03/2025"), None, MONTH_FIRST) == Decision(DAY_FIRST, "proof")


@pytest.mark.parametrize("stored", ["04/04/2025", "2025-03-05", "20250305", None, "spring 2025"])
def test_a_date_with_one_reading_needs_no_decision(stored):
    assert _found(["Collected 04/04/2025"], stored) is None


# ---- what a lab's order is learned from ---------------------------------------------------


def _verified(root, doc_id, order, basis, lab="Synth Lab", profile="pa"):
    path = root / "verified" / profile / f"{doc_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"doc_id": doc_id, "source_kind": "digital", "doc_type": "lab_report", "facility": lab, "verified_at": "2026-01-02T00:00:00Z",
           "date_order": order, "date_order_basis": basis}
    path.write_text(json.dumps(rec), encoding="utf-8")


def test_a_lab_teaches_only_what_was_proved_or_said(tmp_path):
    key = trust.lab_key({"facility": "Synth Lab"})
    for n, basis in enumerate(("ruled_out", "lab", "setting", "unset", "conflict")):
        _verified(tmp_path, f"{n:016x}", DAY_FIRST, basis)
        assert date_order.lab_order(tmp_path, "pa", key).order is None, basis
    for basis in ("proof", "person"):
        _verified(tmp_path, "a" * 16, DAY_FIRST, basis)
        assert date_order.lab_order(tmp_path, "pa", key).order == DAY_FIRST
        assert date_order.lab_order(tmp_path, "pa", key, but="a" * 16).order is None  # never from itself
    assert date_order.lab_order(tmp_path, "pb", key).order is None and date_order.lab_order(tmp_path, "pa", "").order is None
    _verified(tmp_path, "b" * 16, MONTH_FIRST, "proof")
    assert date_order.lab_order(tmp_path, "pa", key).order is None  # it printed both


def test_two_labs_of_one_person_keep_their_own_order(tmp_path):
    _verified(tmp_path, "a" * 16, DAY_FIRST, "person", lab="Lab One")
    _verified(tmp_path, "b" * 16, MONTH_FIRST, "proof", lab="Lab Two")
    keys = [trust.lab_key({"facility": f}) for f in ("Lab One", "Lab Two", "Lab Three")]
    assert [date_order.lab_order(tmp_path, "pa", k).order for k in keys] == [DAY_FIRST, MONTH_FIRST, None]


def test_a_verified_file_holds_only_known_words():
    rec = {"source_kind": "digital", "doc_type": "lab_report", "pages": 1, "authored_by": "provider"}
    records.check_document("a" * 16, rec | {"date_order": DAY_FIRST, "date_order_basis": "person"})
    for bad in ({"date_order": "sideways"}, {"date_order_basis": "a hunch"}):
        with pytest.raises(UserError):
            records.check_document("a" * 16, rec | bad)
    assert rowkey.stamp(rec) == rowkey.stamp(rec | {"date_order": DAY_FIRST, "date_order_basis": "person"})


# ---- a report, from extraction to the verified file ---------------------------------------


class Reports:
    """Synthetic lab reports put in a person's folder, read by a fake reader that copies the dates as they are printed."""

    def __init__(self, fx):
        self.fx, self.root, self.n = fx, fx.data_root, 0
        for path in (self.root / "verified" / "pa").glob("*.json"):
            path.unlink()
        fx.cfg.auto_read_digital_labs = True
        trust.record_qualification(self.root, reader="gemini", model="fake", prompt_version=PROMPT_VERSION, checks_version=trust.CHECKS_VERSION, passed=True)

    def setting(self, order):
        path = self.root / "private" / "profiles.toml"
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if not ln.startswith("date_order")]
        at = lines.index("[profiles.pa]") + 1
        path.write_text("\n".join([*lines[:at], *([f'date_order = "{order}"'] if order else []), *lines[at:]]) + "\n", encoding="utf-8")

    def add(self, printed="05/03/2025", lab="Synth Lab", also=()) -> str:
        self.n += 1
        path = self.fx.files["letterhead"].parent / f"report {self.n}.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page(width=612, height=792)
            rows = [((40, lab),), ((40, f"Report number {self.n}"),), ((40, f"Collected: {printed}"),), *(((40, line),) for line in also),
                    ((40, "Glucose"), (200, "91"), (280, "mg/dL"), (380, "70-99")), ((40, "Sodium"), (200, "140"), (280, "mmol/L"), (380, "136-145"))]
            for i, row in enumerate(rows):
                for x, text in row:
                    page.insert_text((x, 60 + 22 * i), text, fontsize=10)
            doc.save(path)
        inventory.write(self.fx.cfg, inventory.scan(self.fx.cfg).inventory)
        sha = sha256_file(path)
        labs = [{"page": 1, "analyte": a, "value": v, "unit": u, "ref_range": r, "collected_at": printed}
                for a, v, u, r in (("Glucose", "91", "mg/dL", "70-99"), ("Sodium", "140", "mmol/L", "136-145"))]
        reply = {"doc_type": "lab_report", "doc_date": printed, "facility": lab, "lab_results": labs}
        rep = extract.run_extract(self.fx.cfg, FakeTranscriber({sha: reply}), [sha[:16]])
        assert rep.staged == 1, rep.problems
        return sha[:16]

    def staged(self, doc):
        return json.loads(review_files.staging_path(self.root, "pa", doc).read_text(encoding="utf-8"))

    def verified(self, doc):
        path = review_files.verified_path(self.root, "pa", doc)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def screen(self, doc):
        return review_screen.screen(self.root, "pa", doc, cfg=self.fx.cfg)

    def form(self, doc, **typed):
        """What the page posts: the fields as shown, and the order it says they are in."""
        m = self.screen(doc)
        form = {"drawn_from": m["drawn_from"]} | {f: m["doc"][f] for f in review_words.DOC_FIELDS} | {"authored_by": "provider"}
        form |= {f"lab-{lab['i']}-{f}": v for lab in m["labs"] for f, v in lab["values"].items()}
        form |= {f"folded-{t}": f["rows"] for t, f in m["folded"].items()}
        if m["date_order"]:
            form |= {"date_order": m["date_order"]["order"]} | ({"date_order_said": "on"} if m["date_order"]["said"] else {})
        return form | typed

    def verify(self, doc, **typed):
        review_save.verify(self.root, "pa", doc, self.form(doc, **typed), "desktop")
        return self.verified(doc)

    def switch(self, doc, order, **typed):
        review_form.apply_date_order(self.root, "pa", doc, self.form(doc, **typed), order)


@pytest.fixture
def reports(fx):
    return Reports(fx)


def _day(rec):
    return rec["doc_date"], {lab["collected_at"] for lab in rec["lab_results"]}


MARCH, MAY = ("2025-03-05", {"2025-03-05"}), ("2025-05-03", {"2025-05-03"})


def test_unset_and_ambiguous_reads_as_before_and_waits_for_a_person(reports):
    first = reports.add()
    assert _day(reports.staged(first)["record"]) == MAY and reports.verified(first) is None
    fact = reports.staged(first)["date_order"]
    assert (fact["order"], fact["basis"], fact["hold"]) == (MONTH_FIRST, "unset", True)
    m = reports.screen(first)["date_order"]
    assert m["unsure"] and m["examples"] == [{"printed": "05/03/2025", "now": "2025-05-03", "other": "2025-03-05"}]


@pytest.mark.parametrize(("date", "after"), [
    ("2025-05-03", "2025-03-05"),  # the date the rows were read with
    ("2025-06-03", "2025-03-06"),  # the page's other date, picked for all rows
    ("2025-04-02", "2025-04-02"),  # one the person typed
    ("", ""),
])
@pytest.mark.parametrize("table", ["labadd", "measadd"])
def test_an_added_rows_date_turns_like_the_dates_of_the_rows_that_were_read(reports, table, date, after):
    doc = reports.add(also=["Reported: 06/03/2025"])
    assert {"2025-05-03", "2025-06-03"} <= set(reports.staged(doc)["candidate_dates"])
    row = {"labadd-0-at": "1", "labadd-0-analyte_raw": "Ferritin", "labadd-0-value_raw": "48", "labadd-0-collected_at": date}
    if table == "measadd":
        row = {"measadd-0-at": "1", "measadd-0-kind": "vital_sign", "measadd-0-name": "Pulse", "measadd-0-value_raw": "64", "measadd-0-measured_at": date}
    reports.switch(doc, DAY_FIRST, **row, **{f"lab-{i}-collected_at": date or "2025-05-03" for i in (0, 1)})
    m = reports.screen(doc)
    (added,) = [r for r in m["lab_adds" if table == "labadd" else "adds"]["rows"] if r]
    assert added.get("collected_at" if table == "labadd" else "measured_at", "") == after
    assert {lab["values"]["collected_at"] for lab in m["labs"]} == {after or "2025-03-05"}


def test_a_us_user_who_never_sets_anything_is_asked_once_for_a_lab(reports):
    rec = reports.verify(reports.add())
    assert (rec["date_order"], rec["date_order_basis"]) == (MONTH_FIRST, "person") and _day(rec) == MAY
    second = reports.verified(reports.add("06/04/2025"))
    assert second["reading"] and not second.get("verified_at")
    assert (second["date_order"], second["date_order_basis"], second["doc_date"]) == (MONTH_FIRST, "lab", "2025-06-04")
    # Another lab is asked about on its own.
    assert reports.verified(reports.add("06/04/2025", lab="Other Lab")) is None


def test_a_switch_turns_the_whole_document_and_teaches_the_lab(reports):
    first = reports.add()
    waiting = reports.add("07/03/2025")
    reports.switch(first, DAY_FIRST)
    m = reports.screen(first)
    assert m["doc"]["doc_date"] == "2025-03-05" and {lab["values"]["collected_at"] for lab in m["labs"]} == {"2025-03-05"}
    assert m["doc_date_how"] == ", day first, as you said on this page" and m["labs"][0]["date_read"] == "05/03/2025"
    assert reports.staged(first)["record"]["doc_date"] == "2025-05-03"  # a draft: the reading itself stays
    rec = reports.verify(first)
    assert (rec["date_order"], rec["date_order_basis"]) == (DAY_FIRST, "person") and _day(rec) == MARCH
    # The one that was waiting is worked out again, and the next one is read without asking.
    assert reports.staged(waiting)["record"]["doc_date"] == "2025-03-07" and reports.staged(waiting)["date_order"]["basis"] == "lab"
    assert reports.screen(waiting)["doc_date_how"] == ", day first, as on this lab's earlier reports"
    third = reports.verified(reports.add("08/04/2025"))
    assert (third["doc_date"], third["date_order_basis"]) == ("2025-04-08", "lab")


def test_a_switch_and_back_changes_nothing_and_a_typed_date_stays(reports):
    doc = reports.add()
    before = reports.form(doc)
    reports.switch(doc, DAY_FIRST, **{"lab-1-collected_at": "2025-02-01"})
    assert [lab["values"]["collected_at"] for lab in reports.screen(doc)["labs"]] == ["2025-03-05", "2025-02-01"]
    reports.switch(doc, MONTH_FIRST, **{"lab-1-collected_at": "2025-03-05"})
    assert reports.form(doc) == before | {"date_order_said": "on"}


def test_dates_retyped_one_by_one_teach_the_order_too(reports):
    typed = {"doc_date": "2025-03-05", "lab-0-collected_at": "2025-03-05", "lab-1-collected_at": "2025-03-05"}
    rec = reports.verify(reports.add(), **typed)
    assert (rec["date_order"], rec["date_order_basis"]) == (DAY_FIRST, "person")
    rec = reports.verify(reports.add(lab="Other Lab"), **typed | {"lab-1-collected_at": "2025-05-03"})
    assert "date_order" not in rec  # some of each: nothing is known


def test_verifying_beside_rows_nobody_checked_teaches_nothing(reports):
    doc = reports.add()
    spath = review_files.staging_path(reports.root, "pa", doc)
    staging = reports.staged(doc)
    staging["checks"] = [{"table": "lab_results", "index": 0, "page": 1, "kind": "value_not_on_row"}]
    spath.write_text(json.dumps(staging), encoding="utf-8")
    assert not [k for k in reports.form(doc) if k.startswith("folded")]  # while its order is unsure, no row is folded away
    stale = {"folded-lab_results": "1"}  # as a page from before that posts it
    page = TestClient(create_app(ServeState(ctx=reports.fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    sent = page.post(f"/review/pa/{doc}", data=reports.form(doc, **stale, **{"lab-0-value_raw": "92"}, action="verify"), headers={"origin": ORIGIN})
    assert sent.status_code == 422 and "nothing was verified" in sent.text and "reload the page" in sent.text
    assert reports.verified(doc) is None and reports.screen(doc)["labs"][0]["values"]["value_raw"] == "92"  # what was typed is kept
    assert reports.verified(reports.add("06/04/2025")) is None  # and it taught nothing


def test_a_page_from_before_its_dates_came_into_doubt_verifies_nothing(reports):
    reports.setting(DAY_FIRST)
    doc = reports.add()
    staging = reports.staged(doc)
    staging["checks"] = [{"table": "lab_results", "index": 0, "page": 1, "kind": "value_not_on_row"}]
    review_files.staging_path(reports.root, "pa", doc).write_text(json.dumps(staging), encoding="utf-8")
    review_form.save_draft(reports.root, "pa", doc, reports.form(doc))
    form = reports.form(doc)
    assert form["folded-lab_results"] == "1"  # nothing is in doubt yet, so the row that raised no warning is folded
    reports.verify(reports.add("03/14/2025"))  # the lab prints the month first after all
    with pytest.raises(UserError, match="nothing was verified"):
        review_save.verify(reports.root, "pa", doc, form, "desktop", cfg=reports.fx.cfg)
    assert reports.verified(doc) is None
    # Ticked as checked, or with the order answered, the same post goes through.
    review_save.verify(reports.root, "pa", doc, form | {"checked-lab_results": "on"}, "desktop", cfg=reports.fx.cfg)
    assert not reports.verified(doc).get("not_checked")


def test_rows_nobody_checked_go_through_once_a_person_gave_the_order(reports):
    doc = reports.add()
    review_save.verify(reports.root, "pa", doc, reports.form(doc, date_order_said="on", **{"folded-lab_results": "1"}), "desktop")
    assert reports.verified(doc)["not_checked"] == {"lab_results": [1]}


def test_a_page_that_said_nothing_of_the_order_confirms_nothing(reports):
    doc = reports.add()
    form = {k: v for k, v in reports.form(doc).items() if not k.startswith("date_order")}
    review_save.verify(reports.root, "pa", doc, form, "desktop")
    assert reports.verified(doc)["date_order_basis"] == "unset"


def test_a_guess_that_was_read_automatically_teaches_nothing(reports):
    reports.verify(reports.add("2025-03-01"))  # the lab's first report, checked by a person, with nothing to learn from
    reports.setting(DAY_FIRST)
    second = reports.verified(reports.add())
    assert (second["doc_date"], second["date_order_basis"]) == ("2025-03-05", "setting")
    reports.setting(None)
    assert reports.verified(reports.add("06/04/2025")) is None


def test_proof_in_the_document_is_enough_and_a_conflict_is_held(reports):
    reports.verify(reports.add("2025-03-01"))
    second = reports.verified(reports.add("05/03/2025", also=["Drawn on 5 March 2025"]))
    assert (second["doc_date"], second["date_order_basis"]) == ("2025-03-05", "proof")
    third = reports.add("06/04/2025", also=["Drawn on June 4, 2025"])  # against what the lab's last report proved
    assert reports.verified(third) is None
    assert reports.staged(third)["date_order"]["basis"] == "conflict" and reports.screen(third)["date_order"]["unsure"]


@pytest.mark.parametrize("folded", [False, True])
def test_a_checked_report_that_disproves_the_labs_order_ends_what_the_lab_taught(reports, folded):
    first = reports.add()
    reports.switch(first, DAY_FIRST)
    assert reports.verify(first)["date_order_basis"] == "person"
    second = reports.add("03/14/2025")  # one reading only, and against the lab's order
    assert reports.staged(second)["date_order"]["basis"] == "conflict" and reports.verified(second) is None
    if folded:  # a row nobody checked takes nothing from what the page itself proves
        path = review_files.staging_path(reports.root, "pa", second)
        checks = [{"table": "lab_results", "index": 0, "page": 1, "kind": "value_not_on_row"}]
        path.write_text(json.dumps(reports.staged(second) | {"checks": checks}), encoding="utf-8")
    rec = reports.verify(second)  # and no button pressed
    assert (rec["date_order"], rec["date_order_basis"]) == (MONTH_FIRST, "proof")
    third = reports.add("06/04/2025")
    assert reports.verified(third) is None and reports.staged(third)["date_order"]["hold"]


def test_a_waiting_report_that_disproves_the_labs_order_holds_the_ones_after_it(reports):
    first = reports.add()
    reports.switch(first, DAY_FIRST)
    reports.verify(first)
    assert reports.verified(reports.add("06/04/2025"))["date_order_basis"] == "lab"
    proving = reports.add("03/14/2025")
    assert reports.verified(proving) is None  # it waits, for it is against what the lab taught
    held, other = reports.add("07/04/2025"), reports.add("04/14/2025")
    assert reports.verified(held) is None and reports.verified(other) is None
    fact = reports.staged(held)["date_order"]
    assert (fact["order"], fact["basis"], fact["hold"]) == (DAY_FIRST, "conflict", True)
    for doc in (proving, other):
        assert reports.verified(held) is None
        review_save.dismiss(reports.root, "pa", doc, "desktop")
    fact = reports.staged(held)["date_order"]  # nothing doubts it any more, but a dismissal can be undone, so it waits
    assert (fact["basis"], fact["hold"]) == ("lab", False) and reports.verified(held) is None
    assert reports.verified(reports.add("08/04/2025"))["date_order_basis"] == "lab"  # a dismissed one says nothing


@pytest.fixture
def doubted(reports):
    """A lab that was taught day first, and the staging file of a waiting report that proves the other order."""
    first = reports.add()
    reports.switch(first, DAY_FIRST)
    reports.verify(first)
    return review_files.staging_path(reports.root, "pa", reports.add("03/14/2025"))


def test_a_dismissal_that_is_undone_has_read_nothing(reports, doubted):
    held = reports.add("07/04/2025")
    page = TestClient(create_app(ServeState(ctx=reports.fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    for action in ("dismiss", "restore"):
        assert page.post(f"/review/pa/{doubted.stem}/{action}", headers={"origin": ORIGIN}).status_code == 303
        assert reports.verified(held) is None
    fact = reports.staged(held)["date_order"]
    assert (fact["basis"], fact["hold"]) == ("conflict", True)  # its page says again that its dates are unsure
    assert reports.staged(doubted.stem)["status"] == "staged" and reports.verified(reports.add("08/04/2025")) is None


def test_a_proving_report_verified_with_no_known_order_no_longer_holds_the_others(reports):
    first = reports.add()
    reports.switch(first, DAY_FIRST)
    reports.verify(first)
    proving = reports.add("03/04/2025", also=["Sent: 03/14/2025"])
    held = reports.add("07/04/2025")
    assert reports.staged(held)["date_order"]["basis"] == "conflict"
    rec = reports.verify(proving, **{"lab-1-collected_at": "2025-04-03"})  # one date kept, one retyped the other way round
    assert "date_order_basis" not in rec
    assert reports.staged(held)["date_order"]["basis"] == "lab"


def test_a_new_reason_for_the_same_order_is_no_change(tmp_path):
    fact = {"proof": [], "ruled_out": [], "numeric": True, "either": True, "order": DAY_FIRST, "basis": "setting", "hold": False}
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "profiles.toml").write_text('[profiles.pa]\ndate_order = "day_first"\n', encoding="utf-8")
    staging = {"doc_id": "b" * 16, "status": "staged", "record": {"facility": "Synth Lab"}, "date_order": fact}
    assert date_order.stands(tmp_path, "pa", staging)
    _verified(tmp_path, "a" * 16, DAY_FIRST, "proof")
    assert date_order.stands(tmp_path, "pa", staging)
    _verified(tmp_path, "a" * 16, MONTH_FIRST, "proof")
    assert not date_order.stands(tmp_path, "pa", staging)


def test_a_waiting_file_cut_short_lets_nothing_through(reports, doubted):
    doubted.write_text(doubted.read_text(encoding="utf-8")[:-40], encoding="utf-8")
    assert reports.verified(reports.add("07/04/2025")) is None


def test_a_waiting_file_held_only_while_the_order_is_decided_lets_nothing_through(reports, doubted, monkeypatch):
    kind, held = type(doubted), [True]
    read, stage = kind.read_text, extract.stage

    def busy(self, *a, **k):
        if held and self == doubted:
            raise PermissionError(13, "held")
        return read(self, *a, **k)

    def free(*a, **k):
        held.clear()
        return stage(*a, **k)

    monkeypatch.setattr(kind, "read_text", busy)
    monkeypatch.setattr(extract, "stage", free)
    doc = reports.add("07/04/2025")
    assert not held and reports.staged(doc)["date_order"]["basis"] == "lab" and reports.verified(doc) is None


def test_a_waiting_report_against_the_setting_holds_too_and_teaches_nothing(reports):
    reports.setting(DAY_FIRST)
    proving = reports.add("03/14/2025")  # the lab's first report, so it waits for a person
    assert reports.staged(proving)["date_order"]["basis"] == "proof" and reports.verified(proving) is None
    held, elsewhere = reports.add("06/04/2025"), reports.add("06/04/2025", lab="Lab B")
    assert reports.staged(held)["date_order"]["basis"] == "conflict" and reports.staged(elsewhere)["date_order"]["basis"] == "setting"
    review_save.verify(reports.root, "pa", proving, reports.form(proving), "desktop", cfg=reports.fx.cfg)
    rec = reports.verified(held)  # now a person has checked it, and the lab's order is known
    assert (rec["doc_date"], rec["date_order_basis"]) == ("2025-06-04", "lab")


def test_a_report_that_proves_both_orders_teaches_neither(reports):
    first = reports.add("14/03/2025", also=["Sent: 03/14/2025"])
    assert reports.staged(first)["date_order"]["basis"] == "conflict"
    typed = {"doc_date": "2025-03-14", "lab-0-collected_at": "2025-03-14", "lab-1-collected_at": "2025-03-14"}
    assert reports.verify(first, **typed)["date_order_basis"] == "conflict"  # typed by hand, day first, and no button pressed
    second = reports.add("06/04/2025")
    assert reports.verified(second) is None and reports.staged(second)["date_order"]["hold"]


def test_a_conflict_whose_dates_were_typed_over_confirms_nothing(reports):
    reports.verify(reports.add("2025-03-01"))
    reports.verified(reports.add("05/03/2025", also=["Drawn on 5 March 2025"]))
    third = reports.add("06/04/2025", also=["Drawn on June 4, 2025", "Printed 14/03/2025"])  # it proves both orders
    typed = {"doc_date": "2025-07-01", "lab-0-collected_at": "2025-07-01", "lab-1-collected_at": "2025-07-01"}
    assert reports.verify(third, **typed)["date_order_basis"] == "conflict"


def test_a_changed_setting_works_out_only_the_waiting_documents_again(reports):
    done = reports.verify(reports.add())
    drafted, waiting = reports.add(lab="Lab B"), reports.add(lab="Lab C")
    review_form.save_draft(reports.root, "pa", drafted, reports.form(drafted))
    kept = reports.staged(drafted)
    form = {"display_name": "Person", "date_order": DAY_FIRST}
    setup_people.save_profile(reports.root, "pa", form)
    assert _day(reports.staged(waiting)["record"]) == MARCH and reports.staged(waiting)["date_order"]["hold"] is False
    assert reports.staged(drafted) == kept and reports.verified(done["doc_id"]) == done
    text = (reports.root / "private" / "profiles.toml").read_text(encoding="utf-8")
    assert 'date_order = "day_first"' in text
    setup_people.save_profile(reports.root, "pa", {"display_name": "Person"})  # a form without the field leaves it
    assert 'date_order = "day_first"' in (reports.root / "private" / "profiles.toml").read_text(encoding="utf-8")
    setup_people.save_profile(reports.root, "pa", form | {"date_order": ""})
    assert "date_order" not in (reports.root / "private" / "profiles.toml").read_text(encoding="utf-8")
    assert _day(reports.staged(waiting)["record"]) == MAY
    with pytest.raises(UserError):
        setup_people.save_profile(reports.root, "pa", form | {"date_order": "sideways"})


def test_a_correction_can_switch_the_order_and_keeps_every_row(reports):
    doc = reports.add()
    before = reports.verify(doc)
    review_save.reopen(reports.root, "pa", doc, "desktop")
    reports.switch(doc, DAY_FIRST)
    after = reports.verify(doc)
    assert _day(before) == MAY and _day(after) == MARCH
    assert (after["revision"], after["date_order"], after["date_order_basis"]) == (2, DAY_FIRST, "person")
    revised = [json.loads(line) for path in (reports.root / "events").rglob("*.jsonl") for line in path.read_text(encoding="utf-8").splitlines()
               if '"document_revised"' in line]
    assert revised[-1]["from"] == rowkey.stamp(before) and revised[-1]["to"] == rowkey.stamp(after)


def test_a_correction_of_something_else_leaves_the_order_alone(reports):
    doc = reports.add()
    review_form.apply_date_order(reports.root, "pa", doc, reports.form(doc), DAY_FIRST)
    reports.verify(doc)
    review_save.reopen(reports.root, "pa", doc, "desktop")
    after = reports.verify(doc, **{"lab-0-value_raw": "92"})
    assert _day(after) == MARCH and (after["date_order"], after["date_order_basis"]) == (DAY_FIRST, "person")


def test_a_correction_shows_how_a_switched_document_was_read_and_can_take_it_back(reports):
    doc = reports.add()
    reports.switch(doc, DAY_FIRST)
    reports.verify(doc)
    key = trust.lab_key({"facility": "Synth Lab"})
    review_save.reopen(reports.root, "pa", doc, "desktop")
    m = reports.screen(doc)
    assert m["date_order"]["examples"] == [{"printed": "05/03/2025", "now": "2025-03-05", "other": "2025-05-03"}] and not m["date_order"]["apart"]
    assert (m["doc_date_read"], m["doc_date_how"]) == ("05/03/2025", ", day first, as a person said for this document")
    # Typed back by hand, the order is taken back too, and the lab goes by the new one.
    may = "2025-05-03"
    rec = reports.verify(doc, doc_date=may, **{"lab-0-collected_at": may, "lab-1-collected_at": may})
    assert (rec["date_order"], rec["date_order_basis"]) == (MONTH_FIRST, "person")
    assert date_order.lab_order(reports.root, "pa", key).order == MONTH_FIRST


def _two_dates(reports):
    """A report whose two rows have dates of their own, as staged: 05/03/2025 and 06/03/2025."""
    doc = reports.add()
    staging = reports.staged(doc)
    staging["record"]["lab_results"][1]["collected_at"] = "2025-06-03"
    for r in staging["date_reads"]:
        if r["i"] == 1:
            r |= {"printed": "06/03/2025", "iso": "2025-06-03"}
    review_files.staging_path(reports.root, "pa", doc).write_text(json.dumps(staging), encoding="utf-8")
    return doc


def test_a_correction_turns_every_row_after_one_was_dropped(reports):
    doc = _two_dates(reports)
    reports.verify(doc, **{"lab-0-drop": "on"})
    review_save.reopen(reports.root, "pa", doc, "desktop")
    assert reports.screen(doc)["labs"][0]["date_read"] == "06/03/2025"
    reports.switch(doc, DAY_FIRST)
    assert _day(reports.verify(doc)) == ("2025-03-05", {"2025-03-06"})


def test_a_row_that_masking_takes_out_leaves_the_other_dates_in_step(reports):
    doc = _two_dates(reports)
    reports.verify(doc, **{"lab-0-unit_raw": "Zorblatt Quimby"})
    review_mask.mask_and_rescrub(reports.root, "pa", "Zorblatt Quimby", "names", "desktop")
    assert len(reports.verified(doc)["lab_results"]) == 1
    review_save.reopen(reports.root, "pa", doc, "desktop")
    assert reports.screen(doc)["date_order"]["apart"] == 0
    reports.switch(doc, DAY_FIRST)
    assert _day(reports.verify(doc)) == ("2025-03-05", {"2025-03-06"})


def test_a_correction_of_an_older_file_says_which_dates_the_button_may_leave(reports):
    doc = _two_dates(reports)
    old = reports.staged(doc)["date_reads"]
    reports.verify(doc, **{"lab-0-drop": "on"})
    path = review_files.staging_path(reports.root, "pa", doc)
    path.write_text(json.dumps(reports.staged(doc) | {"date_reads": old}), encoding="utf-8")  # as saved before rows were followed
    review_save.reopen(reports.root, "pa", doc, "desktop")
    assert reports.screen(doc)["date_order"]["apart"] == 2


def test_a_held_order_isnt_counted_as_a_silent_error(reports):
    def errors(doc):
        lines = [ln for path in (reports.root / "events").rglob("*.jsonl") for ln in path.read_text(encoding="utf-8").splitlines()]
        return next(e for e in map(json.loads, lines) if e.get("doc_id") == doc and e["kind"] in ("document_verified", "document_revised"))

    held = reports.add()
    reports.switch(held, DAY_FIRST)
    reports.verify(held)
    assert not errors(held).get("silent_errors"), errors(held)


def test_reading_a_document_again_keeps_its_day_and_the_other_order_can_be_read_back(reports):
    doc = reports.add("05/03/2025", also=["Printed: 06/03/2025"])
    staging = reports.staged(doc)
    turned = date_order.reread(staging, DAY_FIRST)
    assert _day(turned["record"]) == MARCH and _day(staging["record"]) == MAY
    assert turned["candidate_dates"] == ["2025-03-05", "2025-03-06"] and staging["candidate_dates"] == ["2025-05-03", "2025-06-03"]
    back = date_order.reread(turned, MONTH_FIRST)
    assert back["record"] == staging["record"] and back["date_reads"] == staging["date_reads"]


def test_a_note_a_person_gave_an_order_keeps_it_when_its_results_are_read(tmp_path):
    _verified(tmp_path, "a" * 16, DAY_FIRST, "person")
    got = date_order.work_out(tmp_path, "pa", "a" * 16, ["Seen 05/03/2025"])
    assert (got["order"], got["basis"], got["hold"]) == (DAY_FIRST, "person", False)
    assert date_order.work_out(tmp_path, "pa", "b" * 16, ["Seen 05/03/2025"])["order"] == MONTH_FIRST


def test_the_review_page_switches_the_order_in_one_press(reports):
    doc = reports.add()
    client = TestClient(create_app(ServeState(ctx=reports.fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    page = html.unescape(client.get(f"/review/pa/{doc}").text)
    assert "Read as 3 May 2025 from 05/03/2025, month first, because nothing on the document says which it is." in page
    assert "So 05/03/2025 is 3 May 2025; day first it would be 5 Mar 2025." in page
    body = page[page.index(f'action="/review/pa/{doc}"'):]
    assert body.index('value="draft"') < body.index('value="read_day_first"')  # Enter in a box saves a draft
    row = re.search(r'<div class="setup-btn-row">(.*?)</div>', body[body.index('id="date-order"'):], re.DOTALL).group(1)
    assert row.count('name="action" value="read_') == 2  # spaced like every other row of buttons
    got = client.post(f"/review/pa/{doc}", data=reports.form(doc) | {"action": "read_day_first"}, headers={"origin": ORIGIN})
    assert got.status_code == 303 and got.headers["location"].endswith("msg=order_applied")
    page = html.unescape(client.get(f"/review/pa/{doc}").text)
    assert "Read as 5 Mar 2025 from 05/03/2025, day first, as you said on this page." in page
    assert 'name="date_order" value="day_first"' in page and 'name="date_order_said" value="on"' in page
    # A verify that is refused shows the page again with the choice kept.
    got = client.post(f"/review/pa/{doc}", data=reports.form(doc) | {"action": "verify", "doc_date": "soon"}, headers={"origin": ORIGIN})
    assert got.status_code == 422 and 'name="date_order_said" value="on"' in got.text
    assert client.post(f"/review/pa/{doc}", data=reports.form(doc, doc_date="2025-03-05") | {"action": "verify"}, headers={"origin": ORIGIN}).status_code == 303
    assert reports.verified(doc)["date_order"] == DAY_FIRST


def test_the_page_says_what_an_answer_does_only_where_it_does_it(reports):
    page = TestClient(create_app(ServeState(ctx=reports.fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN)

    def said(doc):
        text = html.unescape(page.get(f"/review/pa/{doc}").text)
        assert 'id="date-order"' in text
        assert "are then read the same way, unless the lab's reports, with any still in Review, show both orders" in text  # true of every basis
        return "counts as a yes" in text

    first = reports.add()
    assert said(first)
    typed = {f: "2025-07-01" for f in ("doc_date", "lab-0-collected_at", "lab-1-collected_at")}
    reports.verify(first, **typed)
    review_save.reopen(reports.root, "pa", first, "desktop")
    assert not said(first)  # no date still stands as it was read, so verifying confirms nothing
    proved = reports.add("14/03/2025", also=["Sent: 03/14/2025"])
    assert not said(proved)
    reports.verify(reports.add("14/04/2025"))
    reports.verify(reports.add("04/15/2025"))
    mixed = reports.add("06/04/2025")  # its lab has used both orders
    assert reports.staged(mixed)["date_order"]["basis"] == "unset" and said(mixed)


def test_setup_asks_how_dates_are_written(reports):
    client = TestClient(create_app(ServeState(ctx=reports.fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    assert "How are dates usually written on your papers?" in client.get("/setup").text
    client.post("/setup/profiles", data={"profile": "pa", "display_name": "Person", "date_order": "day_first"}, headers={"origin": ORIGIN})
    assert '<option value="day_first" selected>' in client.get("/setup").text


# ---- the other callers --------------------------------------------------------------------


@pytest.mark.parametrize(("text", "day_first"), [("seen 05/03/2025", False), ("seen 05/03/2025", True)])
def test_a_note_is_searched_in_its_documents_order(text, day_first):
    (when,) = _dates(text, "2025-06-01", day_first)
    assert "2025-03-05" in str(when) if day_first else "2025-05-03" in str(when)
