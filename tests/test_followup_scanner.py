"""The follow-up scanner (PLAN §6 M5): later documents suggested as answers, and the open-loops list."""

import json
import re
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from diagnoser import followups, panel_drafts
from diagnoser.fixtures import write_demo_history
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import SCHEMA, run_rebuild
from diagnoser.records import SCHEMA as RECORDS_SCHEMA
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

TSH, LDL = "3016-3", "13457-7"
TODAY = date(2025, 6, 1)


def _doc(conn, doc_id, profile_id, day, doc_type="lab_report"):
    conn.execute("INSERT INTO documents (doc_id, profile_id, doc_type, doc_date, status) VALUES (?, ?, ?, ?, 'verified')",
                 (doc_id, profile_id, doc_type, day))


def _lab(conn, doc_id, name, loinc):
    conn.execute("INSERT INTO lab_results (doc_id, analyte_raw, loinc, collected_at) VALUES (?, ?, ?, '')", (doc_id, name, loinc))


def _fu(conn, doc_id, text, due_by=None, status="open"):
    conn.execute("INSERT INTO follow_ups (doc_id, text, due_by, status) VALUES (?, ?, ?, ?)", (doc_id, text, due_by, status))


@pytest.fixture
def conn():
    """A small synthetic cache: profile pa with a history, profile pb with one document."""
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA + RECORDS_SCHEMA)
    c.executemany("INSERT INTO profiles (profile_id, token) VALUES (?, ?)", [(1, "pa"), (2, "pb")])
    _doc(c, "a000000000000001", 1, "2024-01-10")  # earlier than the follow-up, reports TSH
    _lab(c, "a000000000000001", "TSH", TSH)
    _doc(c, "a000000000000002", 1, "2024-02-01", "clinic_note")  # the follow-ups' document
    _fu(c, "a000000000000002", "Recheck TSH in three months.", "2024-05-01")
    _fu(c, "a000000000000002", "Repeat the knee MRI.", "2024-08-01")
    _fu(c, "a000000000000002", "Bring the old letters.")
    _fu(c, "a000000000000002", "Repeat thyroid TSH test.", "2024-04-01", status="closed")
    _doc(c, "a000000000000003", 1, "2024-04-20")  # TSH printed under another name, same code
    _lab(c, "a000000000000003", "Thyrotropin", TSH)
    _doc(c, "a000000000000004", 1, "2024-09-30")  # TSH again, further from the due date
    _lab(c, "a000000000000004", "TSH", TSH)
    _lab(c, "a000000000000004", "LDL cholesterol", LDL)
    _doc(c, "a000000000000005", 1, "2024-07-25", "imaging_report")
    c.execute("INSERT INTO imaging_studies (doc_id, modality, region) VALUES ('a000000000000005', 'MRI', 'knee')")
    _doc(c, "a000000000000006", 1, "2024-07-26", "imaging_report")
    c.execute("INSERT INTO imaging_studies (doc_id, modality, region) VALUES ('a000000000000006', 'X-ray', 'knee')")
    _doc(c, "b000000000000001", 2, "2024-04-21")  # the other profile, reports TSH
    _lab(c, "b000000000000001", "TSH", TSH)
    yield c
    c.close()


def _ids(suggestions):
    return [s["doc_id"] for s in suggestions]


def test_a_later_lab_of_the_same_test_is_suggested_nearest_the_due_date_first(conn):
    got = followups.suggest(conn, "pa", "a000000000000002", "Recheck TSH in three months.", "2024-05-01")
    assert _ids(got) == ["a000000000000003", "a000000000000004"]  # 11 days from due beats 152
    assert got[0]["loinc"] == [TSH] and got[0]["labs"] == 1 and got[0]["days_from_due"] == -11


@pytest.mark.parametrize(("modality", "text", "named"), [
    ("US", "Call us in two weeks.", False), ("US", "Contact Us for results", False), ("US", "CALL US IN TWO WEEKS", False),
    ("US", "Repeat US in 6 months", True), ("US", "Follow-up: US/Doppler, then call", True), ("US", "Bring the USB stick", False),
    ("us", "Repeat US in 6 months", True), ("US", None, False), ("MR", "Seen by Mr Example", False), ("MR", "Repeat MR of the knee", True),
    ("Ultrasound", "repeat ultrasound", True), ("MRI", "repeat mri", True), ("CT", "REPEAT CT", True), (None, "Call us", False),
])
def test_us_and_mr_match_only_as_codes(modality, text, named):
    assert followups._names_modality(text, followups._words(text), modality) is named


def test_call_us_suggests_no_ultrasound(conn):
    conn.execute("INSERT INTO imaging_studies (doc_id, modality, region) VALUES ('a000000000000005', 'US', 'abdomen')")
    assert followups.suggest(conn, "pa", "a000000000000001", "Call us if it returns.") == []
    assert _ids(followups.suggest(conn, "pa", "a000000000000001", "Repeat US if it returns.")) == ["a000000000000005"]


def test_later_imaging_of_the_named_modality_and_region_is_suggested(conn):
    got = followups.suggest(conn, "pa", "a000000000000002", "Repeat the knee MRI.", "2024-08-01")
    assert _ids(got) == ["a000000000000005", "a000000000000006"]  # modality and region beat region alone
    assert (got[0]["imaging"], got[0]["score"], got[1]["score"]) == (1, 2, 1)


def test_another_profiles_and_earlier_documents_are_never_suggested(conn):
    got = _ids(followups.suggest(conn, "pa", "a000000000000002", "Recheck TSH in three months.", "2024-05-01"))
    assert "b000000000000001" not in got and "a000000000000001" not in got


def test_a_follow_up_that_names_nothing_gets_no_suggestion(conn):
    assert followups.suggest(conn, "pa", "a000000000000002", "Bring the old letters.") == []


def test_a_written_loinc_code_matches(conn):
    assert _ids(followups.suggest(conn, "pa", "a000000000000002", f"Repeat {LDL} next year.")) == ["a000000000000004"]


def test_a_panels_name_matches_only_once_the_panel_is_accepted(conn):
    asks = ("pa", "a000000000000002", "Repeat the lipid panel.")
    assert followups.suggest(conn, *asks) == []
    lipid = panel_drafts.accepted(next(d for d in panel_drafts.DRAFTS if d.panel_id == "pd-lipid"))
    got = followups.suggest(conn, *asks, accepted=[lipid])
    assert [(s["doc_id"], s["holds"]) for s in got] == [("a000000000000004", "lipid panel: 1 of 4 tests")]


def test_without_a_due_date_the_earliest_answer_comes_first(conn):
    assert _ids(followups.suggest(conn, "pa", "a000000000000002", "Recheck TSH.")) == ["a000000000000003", "a000000000000004"]


def test_open_loops_leave_out_closed_follow_ups_and_carry_no_text(conn):
    loops = followups.open_loops(conn, "pa", TODAY)
    assert [(f["doc_id"], f["row"]) for f in loops] == [("a000000000000002", 0), ("a000000000000002", 1), ("a000000000000002", 2)]
    assert all("text" not in f for f in loops)
    assert "Recheck" not in json.dumps(loops) and "knee" not in json.dumps(loops)


def test_follow_ups_closed_in_the_event_files_leave_the_open_loops(conn):
    loops = followups.open_loops(conn, "pa", TODAY, closed={("a000000000000002", 1)})
    assert [f["row"] for f in loops] == [0, 2]


@pytest.mark.parametrize(("due_by", "today", "expected"), [
    ("2024-05-01", date(2024, 5, 2), ("overdue", -1)),
    ("2024-05-01", date(2024, 5, 1), ("due_soon", 0)),
    ("2024-05-01", date(2024, 4, 1), ("due_soon", 30)),
    ("2024-05-01", date(2024, 3, 31), ("upcoming", 31)),
    ("2024-05", "2024-05-02", ("overdue", -1)),
    (None, date(2024, 5, 1), ("no_date", None)),
    ("soon", date(2024, 5, 1), ("no_date", None)),
])
def test_due_status_from_an_injected_today(due_by, today, expected):
    assert followups.due_status(due_by, today) == expected


def test_open_loops_mark_overdue_due_soon_and_undated(conn):
    loops = followups.open_loops(conn, "pa", date(2024, 7, 15))
    assert [(f["due"], f["days"]) for f in loops] == [("overdue", -75), ("due_soon", 17), ("no_date", None)]
    assert _ids(loops[0]["suggested"]) == ["a000000000000003", "a000000000000004"]
    assert _ids(loops[1]["suggested"]) == ["a000000000000005", "a000000000000006"] and loops[2]["suggested"] == []


def test_open_loops_are_deterministic_whatever_the_insert_order(conn):
    first = followups.open_loops(conn, "pa", TODAY)
    other = sqlite3.connect(":memory:")
    other.executescript(SCHEMA + RECORDS_SCHEMA)
    for table in ("profiles", "documents", "lab_results", "imaging_studies", "follow_ups"):
        rows = conn.execute(f"SELECT * FROM {table}").fetchall()
        if table in ("profiles", "documents"):
            rows = rows[::-1]
        if table in ("lab_results", "imaging_studies"):
            rows = [(None, *r[1:]) for r in rows[::-1]]  # new ids, reversed
        other.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(rows[0]))})", rows)
    try:
        assert followups.open_loops(other, "pa", TODAY) == first
        assert followups.open_loops(conn, "pa", TODAY) == first
    finally:
        other.close()


def test_a_document_on_the_same_day_or_within_a_month_only_date_is_not_later(conn):
    _doc(conn, "a000000000000007", 1, "2024-02-01")  # the follow-ups' own day
    _doc(conn, "a000000000000008", 1, "2024-02")  # a month that holds that day
    _doc(conn, "a000000000000010", 1, "2024-03", "clinic_note")  # a follow-up's document dated to the month only
    _doc(conn, "a000000000000011", 1, "2024-03")
    _doc(conn, "a000000000000012", 1, "2024-03-20")
    _doc(conn, "a000000000000013", 1, "2024-04")
    _doc(conn, "a000000000000014", 1, "2024-02-01T09:30")  # the follow-ups' own day, with a time
    later = [d["doc_id"] for d in followups.later_documents(conn, "pa", "a000000000000002")]
    assert not {"a000000000000007", "a000000000000008", "a000000000000014"} & set(later) and "a000000000000003" in later
    later = [d["doc_id"] for d in followups.later_documents(conn, "pa", "a000000000000010")]
    assert "a000000000000011" not in later and "a000000000000012" not in later
    assert later[:2] == ["a000000000000013", "a000000000000003"]


def test_a_two_letter_test_name_matches_by_code_only(conn):
    _lab(conn, "a000000000000004", "PT", "5902-2")
    _lab(conn, "a000000000000004", "Na", None)
    assert followups.suggest(conn, "pa", "a000000000000002", "PT session and Na intake next visit.") == []
    assert _ids(followups.suggest(conn, "pa", "a000000000000002", "Repeat 5902-2.")) == ["a000000000000004"]


@pytest.mark.parametrize("code", [None, ""])
def test_a_result_with_no_code_matches_by_its_printed_name(conn, code):
    _lab(conn, "a000000000000004", "Synthetic analyte", code)
    _lab(conn, "a000000000000004", "Synthetic Analyte", code)
    got = followups.suggest(conn, "pa", "a000000000000002", "Repeat the synthetic analyte.")
    assert [(s["doc_id"], s["loinc"], s["labs"], s["score"]) for s in got] == [("a000000000000004", [], 2, 1)]


def test_the_other_profile_has_no_open_loops(conn):
    assert followups.open_loops(conn, "pb", TODAY) == []


# ---- the page ----------------------------------------------------------------------

PORT = 8781
ORIGIN = f"http://127.0.0.1:{PORT}"
ASKS = "d0000000000000a1"  # a synthetic note that asks for a TSH recheck


@pytest.fixture
def pfx(fx):
    write_demo_history(fx)
    doc = {"doc_id": ASKS, "source_kind": "digital", "doc_type": "clinic_note", "doc_date": "2024-06-01", "pages": 1,
           "revision": 1, "machine": "desktop", "verified_at": "2024-06-01T12:00:00Z",
           "follow_ups": [{"page": 1, "text": "Recheck TSH in nine months.", "due_by": "2025-03-01"}]}
    (fx.data_root / "verified" / "pa" / f"{ASKS}.json").write_text(json.dumps(doc) + "\n", encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def test_the_page_marks_the_suggestion_and_preselects_it(pfx):
    vendor = sha256_file(pfx.files["digital"])[:16]  # 2025-03-14, reports TSH
    client = TestClient(create_app(ServeState(ctx=pfx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    page = client.get("/trends").text
    form = page.split("Recheck TSH in nine months.", 1)[1].split("</form>", 1)[0]
    assert re.search(rf"Suggested: [a-z ]+, 14 Mar 2025 <span class=\"muted doc-id\"><code>{vendor}</code></span> \(1 result\)", form)
    assert f'<option value="{vendor}" selected>' in form and "· suggested</option>" in form
    assert "d000000000000001" not in form  # an earlier TSH result is no answer
    lipid = page.split("Repeat the lipid panel in six months.", 1)[1].split("</form>", 1)[0]
    assert "Suggested:" not in lipid and " selected" not in lipid  # no panel accepted, so nothing suggested


def test_dismissing_with_the_preselected_answer_records_no_answer(pfx):
    vendor = sha256_file(pfx.files["digital"])[:16]
    client = TestClient(create_app(ServeState(ctx=pfx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    from diagnoser import rowkey, trends

    conn = trends.open_cache(pfx.ctx.cache_db)
    try:
        rk = rowkey.by_position(conn, "follow_ups")[ASKS, 0]
    finally:
        conn.close()
    form = {"doc_id": ASKS, "row": "0", "row_key": rk, "status": "dismissed", "closed_by_doc": vendor}
    assert client.post("/trends/pa/follow-up", data=form, headers={"Origin": ORIGIN}).status_code == 303
    run_rebuild(pfx.ctx, pfx.cfg)
    db = sqlite3.connect(pfx.ctx.cache_db)
    try:
        assert db.execute("SELECT status, closed_by_doc, reason FROM follow_ups WHERE doc_id = ?", (ASKS,)).fetchone() == ("dismissed", None, None)
    finally:
        db.close()


def _microbiome(conn, doc_id, day=""):
    conn.execute("INSERT INTO measurements (doc_id, page, kind, name, measured_at, withheld) VALUES (?, 1, 'microbiome', 'Shannon Index', ?, 0)", (doc_id, day))


@pytest.mark.parametrize("by_type", [True, False])
def test_a_held_microbiome_report_is_suggested_with_a_word_of_its_own(conn, by_type):
    _doc(conn, "a000000000000008", 1, "2024-04-02", "microbiome_report" if by_type else "lab_report")
    if not by_type:
        _microbiome(conn, "a000000000000008")
    got, = followups.suggest(conn, "pa", "a000000000000002", "Repeat the stool microbiome test.")
    assert (got["doc_id"], got["holds"], got["microbiome"], got["labs"], got["imaging"], got["score"]) == ("a000000000000008", "1 gut microbiome report", 1, 0, 0, 1)
    assert followups.suggest(conn, "pa", "a000000000000002", "We talked about the gut microbiome.") == []


def test_a_microbiome_sample_taken_before_the_follow_up_is_not_suggested(conn):
    _doc(conn, "a000000000000008", 1, "2024-04-02", "microbiome_report")
    _microbiome(conn, "a000000000000008", "2024-01-10")
    assert followups.suggest(conn, "pa", "a000000000000002", "Repeat the stool microbiome test.") == []


def test_a_microbiome_sample_day_printed_with_a_time_counts(conn):
    _doc(conn, "a000000000000008", 1, "2024-04-02", "microbiome_report")
    _microbiome(conn, "a000000000000008", "2024-03-10T08:30")
    assert _ids(followups.suggest(conn, "pa", "a000000000000002", "Repeat the stool microbiome test.")) == ["a000000000000008"]
