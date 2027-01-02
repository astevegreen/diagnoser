"""The review screen (PLAN §6 M1 review): staged documents are verified one per screen, on the page."""

import json
import re
import shutil
import sqlite3

import pytest
from fastapi.testclient import TestClient

from diagnoser import (
    events, fhir, inventory, paths, review_counts, review_files, review_form, review_pages, review_queue,
    review_save, review_screen, review_words,
)
from diagnoser.errors import UserError
from diagnoser.fixtures import DEMO_RECORDINGS, OWNER, stage_review_demo
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import build
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8766
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


@pytest.fixture
def rfx(fx):
    """The fixtures inventoried, with the demo's letterhead panel (AST and ALT swapped) and the spouse's report staged."""
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    return fx


def _id(fx, key):
    return sha256_file(fx.files[key])[:16]


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _form(model, **changes):
    form = {"drawn_from": model["drawn_from"]} | {f: model["doc"][f] for f in review_words.DOC_FIELDS}
    for lab in model["labs"]:
        form |= {f"lab-{lab['i']}-{f}": v for f, v in lab["values"].items()}
    return form | changes


def _events(fx, profile):
    return [json.loads(line) for p in sorted((fx.data_root / "events" / profile).rglob("*.jsonl")) for line in p.read_text(encoding="utf-8").splitlines()]


# ---- the logic ---------------------------------------------------------------------


def test_the_queue_holds_each_staged_record_not_yet_verified(rfx):
    assert review_queue.queue(rfx.data_root) == [("pa", _id(rfx, "letterhead")), ("pb", _id(rfx, "spouse"))]


def test_the_screen_marks_the_swapped_rows_and_puts_the_cursor_on_the_first(rfx):
    m = review_screen.screen(rfx.data_root, "pa", _id(rfx, "letterhead"))
    assert (m["position"], m["total"], m["next"]) == (1, 2, ("pb", _id(rfx, "spouse")))
    assert [lab["values"]["analyte_raw"] for lab in m["labs"]] == [r["analyte"] for r in DEMO_RECORDINGS["letterhead"]["lab_results"]]
    flagged = [lab["i"] for lab in m["labs"] if lab["checks"]]
    assert 0 in flagged and 1 in flagged and m["first_check"] == 0
    assert all(" " in c for lab in m["labs"] for c in lab["checks"])  # named in words, not as codes


def test_a_draft_is_kept_and_the_screen_opens_with_it(rfx):
    doc = _id(rfx, "letterhead")
    m = review_screen.screen(rfx.data_root, "pa", doc)
    review_form.save_draft(rfx.data_root, "pa", doc, _form(m, **{"lab-0-value_raw": "31", "lab-1-value_raw": "44", "lab-4-drop": "on"}))
    again = review_screen.screen(rfx.data_root, "pa", doc)
    assert again["has_draft"] and again["labs"][0]["values"]["value_raw"] == "31" and again["labs"][4]["drop"]
    assert review_queue.queue(rfx.data_root)[0] == ("pa", doc)  # a draft is still to verify


def test_verify_writes_the_verified_file_and_an_event_and_marks_staging_verified(rfx):
    doc = _id(rfx, "letterhead")
    m = review_screen.screen(rfx.data_root, "pa", doc)
    ev = review_save.verify(rfx.data_root, "pa", doc, _form(m, **{"lab-0-value_raw": "31", "lab-1-value_raw": "44", "lab-4-drop": "on"}), "desktop",
                       now="2026-11-30T10:00:00Z")
    kept = json.loads(review_files.staging_path(rfx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert kept["status"] == "verified" and "review" not in kept
    rec = json.loads(review_files.verified_path(rfx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert (rec["revision"], rec["machine"], rec["verified_at"]) == (1, "desktop", "2026-11-30T10:00:00Z")
    assert [(r["analyte_raw"], r["value_num"]) for r in rec["lab_results"]] == [("AST", 31), ("ALT", 44), ("Alkaline phosphatase", 82), ("Creatinine", 0.98)]
    assert ev["kind"] == "document_verified" and ev["edits"] == 3  # two values and one dropped row
    assert [e for e in _events(rfx, "pa") if e["kind"] == "document_verified"] == [ev]
    assert review_queue.queue(rfx.data_root) == [("pb", _id(rfx, "spouse"))]
    conn = sqlite3.connect(":memory:")
    build(conn, rfx.data_root)  # the verified file and the event load into the cache
    assert conn.execute("SELECT COUNT(*) FROM lab_results WHERE doc_id = ?", (doc,)).fetchone() == (4,)
    assert conn.execute("SELECT COUNT(*) FROM events WHERE kind = 'document_verified'").fetchone() == (1,)


def test_a_typed_identifier_refuses_the_verify_and_names_only_its_kind(rfx):
    doc = _id(rfx, "letterhead")
    m = review_screen.screen(rfx.data_root, "pa", doc)
    with pytest.raises(Exception) as exc:
        review_save.verify(rfx.data_root, "pa", doc, _form(m, **{"lab-2-analyte_raw": f"{OWNER} phosphatase"}), "desktop")
    assert "identifier" in str(exc.value) and OWNER not in str(exc.value)
    assert review_files.staging_path(rfx.data_root, "pa", doc).exists() and not review_files.verified_path(rfx.data_root, "pa", doc).exists()
    assert not [e for e in _events(rfx, "pa") if e["kind"] == "document_verified"]


def test_a_row_with_no_test_name_must_be_named_or_dropped(rfx):
    doc = _id(rfx, "letterhead")
    m = review_screen.screen(rfx.data_root, "pa", doc)
    with pytest.raises(Exception, match="row 3 has no test name"):
        review_save.verify(rfx.data_root, "pa", doc, _form(m, **{"lab-2-analyte_raw": " "}), "desktop")
    review_save.verify(rfx.data_root, "pa", doc, _form(m, **{"lab-2-analyte_raw": " ", "lab-2-drop": "on"}), "desktop")


def test_a_page_image_is_rendered_in_memory(rfx):
    png = review_pages.page_png(rfx.cfg, _id(rfx, "letterhead"), 1)
    assert png.startswith(b"\x89PNG")
    with pytest.raises(Exception, match="no page 2"):
        review_pages.page_png(rfx.cfg, _id(rfx, "letterhead"), 2)


# ---- the routes --------------------------------------------------------------------


def test_review_opens_the_first_document_and_shows_it(rfx):
    c, doc = _client(rfx), _id(rfx, "letterhead")
    q_page = c.get("/review")
    assert q_page.status_code == 200 and f'/review/pa/{doc}' in q_page.text and 'href="/review/next"' in q_page.text
    r = c.get("/review/next")
    assert r.status_code == 303 and r.headers["location"] == f"/review/pa/{doc}"
    page = c.get(f"/review/pa/{doc}").text
    assert f'src="/review/pa/{doc}/page/1.png"' in page
    assert page.count('class="lab flagged"') >= 2 and "autofocus" in page
    assert 'accesskey="v"' in page and 'accesskey="s"' in page and 'accesskey="n"' in page
    assert page.index('value="draft"') < page.index('value="verify"')  # Enter saves a draft, never verifies
    assert "<script" not in page
    img = c.get(f"/review/pa/{doc}/page/1.png")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"


def test_posting_saves_a_draft_or_verifies_and_moves_on(rfx):
    c, doc = _client(rfx), _id(rfx, "letterhead")
    form = _form(review_screen.screen(rfx.data_root, "pa", doc), **{"lab-0-value_raw": "31", "lab-1-value_raw": "44"})
    r = c.post(f"/review/pa/{doc}", data=form | {"action": "draft"}, headers=POST)
    assert r.headers["location"] == f"/review/pa/{doc}?msg=draft"
    assert "Draft saved" in c.get(r.headers["location"]).text
    r = c.post(f"/review/pa/{doc}", data=form | {"action": "verify"}, headers=POST)
    assert r.headers["location"] == f"/review/next?msg=verified&charts=pa/{doc}"
    assert c.get("/review/next?msg=verified").headers["location"] == f"/review/pb/{_id(rfx, 'spouse')}?msg=verified"
    assert review_files.verified_path(rfx.data_root, "pa", doc).exists()


def test_a_refused_verify_shows_the_reason_on_the_screen_and_keeps_the_typing(rfx):
    c, doc = _client(rfx), _id(rfx, "letterhead")
    form = _form(review_screen.screen(rfx.data_root, "pa", doc), **{"lab-2-analyte_raw": "", "lab-0-value_raw": "31"})
    r = c.post(f"/review/pa/{doc}", data=form | {"action": "verify"}, headers=POST)
    assert r.status_code == 422 and "row 3 has no test name" in r.text and 'value="31"' in r.text
    assert c.get(f"/review/pa/{doc}?error=Zqxv+Wombat").text.count("Wombat") == 0  # nothing from the URL is shown


def test_review_writes_need_the_right_origin(rfx):
    c, doc = _client(rfx), _id(rfx, "letterhead")
    r = c.post(f"/review/pa/{doc}", data={"action": "verify"}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403 and review_files.staging_path(rfx.data_root, "pa", doc).exists()


def test_odd_paths_go_back_to_the_queue(rfx):
    c = _client(rfx)
    assert c.get("/review/pa/not-a-doc").headers["location"] == "/review"
    assert c.get("/review/pa/" + "0" * 16).headers["location"] == "/review"
    assert c.get("/review/pa/" + "0" * 16 + "/page/1.png").status_code == 404


def test_with_nothing_staged_the_review_says_so(fx):
    r = _client(fx).get("/review")
    assert r.status_code == 200 and "Nothing is waiting" in r.text


def test_the_home_page_counts_the_documents_waiting(rfx):
    assert "2 document(s) wait" in _client(rfx).get("/").text


def test_a_re_extraction_sets_an_old_draft_aside(rfx):
    doc = _id(rfx, "letterhead")
    review_form.save_draft(rfx.data_root, "pa", doc, _form(review_screen.screen(rfx.data_root, "pa", doc), **{"lab-0-value_raw": "999"}))
    path = review_files.staging_path(rfx.data_root, "pa", doc)
    staging = json.loads(path.read_text(encoding="utf-8"))
    staging["record"]["lab_results"][0]["value_raw"] = "31"  # a new reading, as `extract` would stage it
    path.write_text(json.dumps(staging), encoding="utf-8")
    m = review_screen.screen(rfx.data_root, "pa", doc)
    assert not m["has_draft"] and m["labs"][0]["values"]["value_raw"] == "31"


def test_a_verified_document_cannot_be_opened_or_verified_again_without_reopening(rfx):
    doc = _id(rfx, "letterhead")
    form = _form(review_screen.screen(rfx.data_root, "pa", doc))
    review_save.verify(rfx.data_root, "pa", doc, form, "desktop")
    with pytest.raises(Exception, match="already verified"):
        review_screen.screen(rfx.data_root, "pa", doc)
    with pytest.raises(Exception, match="already verified"):
        review_save.verify(rfx.data_root, "pa", doc, form, "desktop")
    assert _client(rfx).get(f"/review/pa/{doc}").headers["location"] == "/review"


@pytest.mark.parametrize("change", [{"doc_date": "14/03/2025"}, {"lab-0-collected_at": "March 14"}])
def test_dates_must_be_year_month_day(rfx, change):
    doc = _id(rfx, "letterhead")
    with pytest.raises(Exception, match="YYYY-MM-DD"):
        review_save.verify(rfx.data_root, "pa", doc, _form(review_screen.screen(rfx.data_root, "pa", doc), **change), "desktop")


def test_the_page_marks_a_day_first_date_and_puts_the_cursor_on_it(rfx):
    doc = _id(rfx, "letterhead")
    path = rfx.data_root / "staging" / "pa" / f"{doc}.json"
    staged = json.loads(path.read_text(encoding="utf-8"))
    staged["checks"] = []
    staged["record"]["lab_results"][1]["collected_at"] = "14/03/2025"
    staged["record"]["doc_date"] = "14/03/2025"
    path.write_text(json.dumps(staged), encoding="utf-8")
    html = _client(rfx).get(f"/review/pa/{doc}").text
    assert html.count(review_words.CHECK_LABELS["date_unread"].replace("'", "&#39;")) == 2  # the row and the document's date
    assert 'class="lab flagged" id="lab-1"' in html and html.count("lab flagged") == 1
    assert 'name="lab-1-collected_at" value="14/03/2025" placeholder="YYYY-MM-DD" autofocus' in html


@pytest.mark.parametrize("when", ["March 14", "2025-03-14 09:30", "2025-03-14T9:30"])
def test_a_bad_collection_time_says_a_time_may_follow_the_date(rfx, when):
    doc = _id(rfx, "letterhead")
    form = _form(review_screen.screen(rfx.data_root, "pa", doc), **{"lab-0-collected_at": when})
    with pytest.raises(UserError, match=r"lab row 1: the collection date isn't YYYY-MM-DD, or YYYY-MM-DDTHH:MM with a time"):
        review_save.verify(rfx.data_root, "pa", doc, form, "desktop")


HUGE = "9" * 400


@pytest.mark.parametrize(("change", "words"), [
    ({"doc_date": "2025-99-99"}, "the document date isn't a real date"),
    ({"doc_date": "2025-02-30"}, "the document date isn't a real date"),
    ({"doc_date": "0000-01-01"}, "the document date isn't a real date"),
    ({"lab-0-collected_at": "2025-99-99"}, "lab row 1: the collection date isn't a real date"),
    ({"lab-0-collected_at": "2025-02-29T08:30"}, "lab row 1: the collection date isn't a real date"),
    ({"lab-0-collected_at": "2025-03-14T25:61"}, "lab row 1: the collection date isn't a real date"),
    ({"lab-1-value_raw": HUGE}, "lab row 2: a number is too large"),
    ({"lab-1-value_raw": f"<{HUGE}"}, "lab row 2: a number is too large"),
    ({"lab-1-ref_text": f"0-{HUGE}"}, "lab row 2: a number is too large"),
])
def test_an_impossible_date_or_number_is_refused(rfx, change, words):
    doc = _id(rfx, "letterhead")
    with pytest.raises(UserError, match=words) as exc:
        review_save.verify(rfx.data_root, "pa", doc, _form(review_screen.screen(rfx.data_root, "pa", doc), **change), "desktop")
    assert HUGE not in str(exc.value) and not review_files.verified_path(rfx.data_root, "pa", doc).exists()


def test_a_staged_number_that_isnt_one_is_refused(rfx):
    doc = _id(rfx, "letterhead")
    form = _form(review_screen.screen(rfx.data_root, "pa", doc))
    path = review_files.staging_path(rfx.data_root, "pa", doc)
    staging = json.loads(path.read_text(encoding="utf-8"))
    staging["record"]["lab_results"][0]["value_num"] = float("inf")  # kept as it is, since its text is unchanged
    path.write_text(json.dumps(staging), encoding="utf-8")
    form["drawn_from"] = review_files.record_hash(staging["record"])
    with pytest.raises(UserError, match="lab row 1: a number is too large"):
        review_save.verify(rfx.data_root, "pa", doc, form, "desktop")


def _set_record(fx, doc, *, collected=None, **changes):
    """Edit the staged letterhead record: document fields, and row 0's collection date (the other rows have none)."""
    path = review_files.staging_path(fx.data_root, "pa", doc)
    st = json.loads(path.read_text(encoding="utf-8"))
    st["record"] |= changes
    for lab in st["record"]["lab_results"]:
        lab.pop("collected_at", None)
    if collected:
        st["record"]["lab_results"][0]["collected_at"] = collected
    path.write_text(json.dumps(st), encoding="utf-8")


def test_a_row_without_a_collection_date_opens_with_the_documents(rfx):
    doc = _id(rfx, "letterhead")
    _set_record(rfx, doc, collected="2025-03-12", doc_date="2025-03-14")
    m = review_screen.screen(rfx.data_root, "pa", doc)
    assert [lab["values"]["collected_at"] for lab in m["labs"]] == ["2025-03-12"] + ["2025-03-14"] * 4
    assert [lab["date_from_doc"] for lab in m["labs"]] == [False] + [True] * 4
    page = _client(rfx).get(f"/review/pa/{doc}").text
    assert page.count("Collected holds the document's date") == 1
    assert page.count("Collected: document's date.") == 4
    ev = review_save.verify(rfx.data_root, "pa", doc, _form(m, **{"lab-1-collected_at": "", "lab-2-collected_at": "2025-03-13"}), "desktop")
    labs = json.loads(review_files.verified_path(rfx.data_root, "pa", doc).read_text(encoding="utf-8"))["lab_results"]
    assert [r.get("collected_at") for r in labs] == ["2025-03-12", None, "2025-03-13", "2025-03-14", "2025-03-14"]
    assert ev["edits"] == 2  # taking the offered date isn't an edit; clearing or changing it is


def test_the_document_date_note_is_absent_when_every_row_has_its_own_date(rfx):
    doc = _id(rfx, "letterhead")
    _set_record(rfx, doc, collected="2025-03-12", doc_date="2025-03-14")
    path = review_files.staging_path(rfx.data_root, "pa", doc)
    st = json.loads(path.read_text(encoding="utf-8"))
    for lab in st["record"]["lab_results"]:
        lab["collected_at"] = "2025-03-12"
    path.write_text(json.dumps(st), encoding="utf-8")
    m = review_screen.screen(rfx.data_root, "pa", doc)
    assert m["labs"] and not any(lab["date_from_doc"] for lab in m["labs"])
    page = _client(rfx).get(f"/review/pa/{doc}").text
    assert 'id="lab-0"' in page
    assert 'id="doc-date-note"' not in page


def test_a_cleared_collection_date_stays_cleared_in_a_draft_and_a_correction(rfx):
    doc = _id(rfx, "letterhead")
    _set_record(rfx, doc, doc_date="2025-03-14")
    form = _form(review_screen.screen(rfx.data_root, "pa", doc), **{"lab-0-collected_at": ""})
    review_form.save_draft(rfx.data_root, "pa", doc, form)
    lab = review_screen.screen(rfx.data_root, "pa", doc)["labs"][0]
    assert (lab["values"]["collected_at"], lab["date_from_doc"]) == ("", False)
    review_save.verify(rfx.data_root, "pa", doc, form, "desktop")
    review_save.reopen(rfx.data_root, "pa", doc, "desktop")
    lab = review_screen.screen(rfx.data_root, "pa", doc)["labs"][0]
    assert (lab["values"]["collected_at"], lab["date_from_doc"]) == ("", False)


def test_a_date_the_form_never_sent_is_not_saved(rfx):
    doc = _id(rfx, "letterhead")
    _set_record(rfx, doc, doc_date="2025-03-14")
    review_save.verify(rfx.data_root, "pa", doc, {}, "desktop")
    labs = json.loads(review_files.verified_path(rfx.data_root, "pa", doc).read_text(encoding="utf-8"))["lab_results"]
    assert not any("collected_at" in r for r in labs)


@pytest.mark.parametrize("day", [None, "March 2025", "2025-02-30"])
def test_a_document_without_a_real_date_prefills_nothing(rfx, day):
    doc = _id(rfx, "letterhead")
    _set_record(rfx, doc, doc_date=day)
    m = review_screen.screen(rfx.data_root, "pa", doc)
    assert {(lab["values"]["collected_at"], lab["date_from_doc"]) for lab in m["labs"]} == {("", False)}


@pytest.mark.parametrize("when", ["2024-02-29", "2025-03-14T09:30", "2025-03-14T09:30:15.1234567Z", "2025-03-14T09:30-05:00"])
def test_a_real_collection_time_is_kept(rfx, when):
    doc = _id(rfx, "letterhead")
    review_save.verify(rfx.data_root, "pa", doc, _form(review_screen.screen(rfx.data_root, "pa", doc), **{"lab-0-collected_at": when}), "desktop")
    assert json.loads(review_files.verified_path(rfx.data_root, "pa", doc).read_text(encoding="utf-8"))["lab_results"][0]["collected_at"] == when


def test_no_verified_file_is_left_without_its_event(rfx, monkeypatch):
    doc = _id(rfx, "letterhead")

    def full_disk(*args):
        raise OSError("disk full")

    monkeypatch.setattr(review_save, "append_event", full_disk)
    with pytest.raises(OSError):
        review_save.verify(rfx.data_root, "pa", doc, _form(review_screen.screen(rfx.data_root, "pa", doc)), "desktop")
    assert not review_files.verified_path(rfx.data_root, "pa", doc).exists() and review_queue.queue(rfx.data_root)[0] == ("pa", doc)


@pytest.mark.plants_files
def test_a_badly_named_staging_file_stays_out_of_the_queue(rfx):
    (rfx.data_root / "staging" / "pa" / "not-a-doc.json").write_text(json.dumps({"record": {}}), encoding="utf-8")
    assert all(d != "not-a-doc" for _, d in review_queue.queue(rfx.data_root))


def test_a_page_image_is_served_only_for_a_staged_document(rfx):
    c = _client(rfx)
    assert c.get(f"/review/pb/{_id(rfx, 'letterhead')}/page/1.png").status_code == 404  # another profile's folder


# ---- every table on the screen (PLAN §6 M1.3 "every field is confirmed") -------------

OTHERS = {
    "conditions": [{"label": "Hypothyroidism", "icd10": "E03.9", "status": "active", "page": 1}],
    "allergies": [{"substance": "Penicillin", "rxcui": "7980", "reaction": "rash", "basis": "clinician", "page": 1}],
    "imaging_studies": [{"page": 1, "modality": "Ultrasound", "region": "thyroid", "impression": "No nodules."}],
    "measurements": [{"page": 1, "kind": "imaging", "name": "Nodule", "value_raw": "4", "value_num": 4, "unit_raw": "mm", "site": "left lobe"}],
    "immunizations": [{"page": 1, "vaccine": "Tdap", "given_at": "2019", "status": "given"}],
    "procedures": [{"page": 1, "name": "Colonoscopy", "status": "planned"}],
    "family_history": [{"page": 1, "relation": "maternal aunt", "condition": "Type 2 diabetes", "status": "present", "onset_age": "52"}],
    "questionnaires": [{"page": 1, "instrument": "PHQ-9", "score_raw": "9", "score_num": 9, "score_max": 27}],
    "cultures": [{"page": 1, "specimen": "Urine", "organism": "Escherichia coli"}],
    "susceptibilities": [{"page": 1, "organism": "Escherichia coli", "antibiotic": "Ampicillin", "value_raw": ">=32", "result": "R"}],
    "notes": [{"page": 1, "section": "Comment", "text": "Fasting sample."}, {"page": 1, "text": "Lab copy."}],
    "follow_ups": [{"page": 1, "text": "Repeat TSH in six weeks.", "due_by": "2025-04-25", "status": "open"}],
    "med_mentions": [{"page": 1, "name_raw": "Levothyroxine 50 mcg", "dose_raw": "50 mcg", "sig_raw": "once daily", "context": "med_list"}],
    "symptoms": [{"page": 1, "title": "Tiredness", "onset": "March 2024", "course": "worse in the morning", "status": "active"}],
    "ideas": [{"page": 1, "kind": "cause", "label": "Low iron", "raised_by": "clinician", "ruled_out_by": "clinician", "detail": "ferritin was normal"}],
}


@pytest.fixture
def ofx(rfx):
    """The letterhead panel staged with one or two rows in every other table."""
    path = review_files.staging_path(rfx.data_root, "pa", _id(rfx, "letterhead"))
    staging = json.loads(path.read_text(encoding="utf-8"))
    staging["record"] |= OTHERS
    staging.setdefault("checks", []).append({"table": "follow_ups", "index": 0, "page": 1, "kind": "test_name_not_on_page"})
    path.write_text(json.dumps(staging), encoding="utf-8")
    return rfx


def _full_form(model, **changes):
    form = _form(model)
    for group in model["others"]:
        for row in group["rows"]:
            form |= {f"{group['prefix']}-{row['i']}-{f}": v for f, v in row["values"].items()}
    return form | changes


def test_every_table_gets_editable_rows_with_its_checks(ofx):
    m = review_screen.screen(ofx.data_root, "pa", _id(ofx, "letterhead"))
    groups = {g["table"]: g for g in m["others"]}
    assert list(groups) == list(review_words.OTHER_TABLES)
    assert groups["conditions"]["rows"][0]["values"] == {"label": "Hypothyroidism", "icd10": "E03.9", "status": "active", "onset": ""}
    assert len(groups["notes"]["rows"]) == 2 and groups["follow_ups"]["rows"][0]["checks"] == ["the test name isn't on the page"]
    r = _client(ofx).get(f"/review/pa/{_id(ofx, 'letterhead')}")
    assert r.status_code == 200 and "<script" not in r.text and "Also read" not in r.text
    for name in ("cond-0-label", "allergy-0-basis", "img-0-impression", "meas-0-value_raw", "meas-0-kind", "note-1-text", "fu-0-due_by", "fu-0-drop", "quest-0-score_raw", "cult-0-organism", "susc-0-antibiotic", "med-0-name_raw", "med-0-context", "symp-0-status", "symp-0-ended", "idea-0-raised_by", "allergy-0-certainty"):
        assert f'name="{name}"' in r.text
    assert "<textarea" in r.text and "Repeat TSH in six weeks." in r.text


def test_verify_keeps_the_edits_and_drops_in_every_table(ofx):
    doc = _id(ofx, "letterhead")
    m = review_screen.screen(ofx.data_root, "pa", doc)
    form = _full_form(m, **{"cond-0-status": "resolved", "allergy-0-reaction": "hives", "note-1-drop": "on", "fu-0-due_by": "2025-05-02"})
    ev = review_save.verify(ofx.data_root, "pa", doc, form, "desktop", now="2026-11-30T10:00:00Z")
    rec = json.loads(review_files.verified_path(ofx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert rec["conditions"] == [{"label": "Hypothyroidism", "icd10": "E03.9", "status": "resolved", "page": 1}]
    assert rec["allergies"][0]["reaction"] == "hives" and rec["allergies"][0]["page"] == 1
    assert [n["text"] for n in rec["notes"]] == ["Fasting sample."]
    assert rec["follow_ups"] == [{"page": 1, "text": "Repeat TSH in six weeks.", "due_by": "2025-05-02", "status": "open"}]
    assert rec["allergies"][0]["rxcui"] == "7980"  # columns the owner does not type are kept
    assert rec["imaging_studies"] == OTHERS["imaging_studies"]
    assert ev["edits"] == 4  # three fields and one dropped row, counted, never quoted


def test_dropping_every_row_of_a_table_leaves_it_out(ofx):
    doc = _id(ofx, "letterhead")
    m = review_screen.screen(ofx.data_root, "pa", doc)
    review_save.verify(ofx.data_root, "pa", doc, _full_form(m, **{"img-0-drop": "on"}), "desktop")
    assert "imaging_studies" not in json.loads(review_files.verified_path(ofx.data_root, "pa", doc).read_text(encoding="utf-8"))


@pytest.mark.parametrize("change, words", [
    ({"cond-0-label": " "}, "conditions row 1 has no condition"),
    ({"allergy-0-substance": ""}, "allergies row 1 has no substance"),
    ({"note-0-text": ""}, "notes row 1 has no text"),
    ({"img-0-modality": "", "img-0-region": "", "img-0-impression": ""}, "imaging studies row 1 is empty"),
    ({"fu-0-due_by": "25/04/2025"}, "the due date isn't YYYY-MM-DD"),
    ({"fu-0-due_by": "2025-13-01"}, "the due date isn't a real date"),
    ({"allergy-0-basis": "doctor"}, "the basis is test, clinician or self"),
])
def test_a_row_that_breaks_its_table_rules_is_refused(ofx, change, words):
    doc = _id(ofx, "letterhead")
    m = review_screen.screen(ofx.data_root, "pa", doc)
    with pytest.raises(UserError, match=words):
        review_save.verify(ofx.data_root, "pa", doc, _full_form(m, **change), "desktop")
    assert not review_files.verified_path(ofx.data_root, "pa", doc).exists()


def test_a_draft_keeps_the_other_tables_too(ofx):
    doc = _id(ofx, "letterhead")
    m = review_screen.screen(ofx.data_root, "pa", doc)
    review_form.save_draft(ofx.data_root, "pa", doc, _full_form(m, **{"cond-0-onset": "2019", "note-0-drop": "on", "zz-0-text": "x"}))
    again = {g["table"]: g for g in review_screen.screen(ofx.data_root, "pa", doc)["others"]}
    assert again["conditions"]["rows"][0]["values"]["onset"] == "2019" and again["notes"]["rows"][0]["drop"]
    saved = json.loads(review_files.staging_path(ofx.data_root, "pa", doc).read_text(encoding="utf-8"))["review"]["draft"]
    assert "zz-0-text" not in saved


def test_an_odd_basis_from_the_reading_stays_visible_until_fixed(ofx):
    path = review_files.staging_path(ofx.data_root, "pa", _id(ofx, "letterhead"))
    staging = json.loads(path.read_text(encoding="utf-8"))
    staging["record"]["allergies"][0]["basis"] = "doctor"
    path.write_text(json.dumps(staging), encoding="utf-8")
    r = _client(ofx).get(f"/review/pa/{_id(ofx, 'letterhead')}")
    assert '<option value="doctor" selected>' in r.text


def test_a_check_on_another_table_is_counted_and_gets_the_cursor(ofx):
    path = review_files.staging_path(ofx.data_root, "pa", _id(ofx, "letterhead"))
    staging = json.loads(path.read_text(encoding="utf-8"))
    staging["checks"] = [c for c in staging["checks"] if c["table"] != "lab_results"]
    path.write_text(json.dumps(staging), encoding="utf-8")
    m = review_screen.screen(ofx.data_root, "pa", _id(ofx, "letterhead"))
    assert (m["flagged"], m["focus"], m["first_check"]) == (1, "fu-0-text", None)
    r = _client(ofx).get(f"/review/pa/{_id(ofx, 'letterhead')}")
    assert "1 row(s) need a look" in r.text and r.text.count("autofocus") == 1
    assert re.search(r'<textarea name="fu-0-text" rows="3" autofocus>', r.text)


# ---- reopening a verified document for a correction (PLAN §4.4: one verified file, revisions kept) ----


def _verified(fx, doc, profile="pa"):
    return json.loads(review_files.verified_path(fx.data_root, profile, doc).read_text(encoding="utf-8"))


def _staging(fx, doc, profile="pa"):
    return json.loads(review_files.staging_path(fx.data_root, profile, doc).read_text(encoding="utf-8"))


@pytest.fixture
def vfx(rfx):
    """The letterhead panel verified as revision 1, with the swapped values corrected."""
    doc = _id(rfx, "letterhead")
    m = review_screen.screen(rfx.data_root, "pa", doc)
    review_save.verify(rfx.data_root, "pa", doc, _form(m, **{"lab-0-value_raw": "31", "lab-1-value_raw": "44"}), "desktop",
                  now="2026-11-30T10:00:00Z")
    return rfx


def test_reopen_prefills_the_verified_values_and_keeps_revision_1(vfx):
    doc = _id(vfx, "letterhead")
    before = review_files.verified_path(vfx.data_root, "pa", doc).read_text(encoding="utf-8")
    ev = review_save.reopen(vfx.data_root, "pa", doc, "laptop", now="2026-12-01T09:00:00Z")
    assert (ev["kind"], ev["revision"]) == ("document_reopened", 1)
    st = _staging(vfx, doc)
    assert st["status"] == "reopened" and st["revisions"] == [json.loads(before)] and st["checks"] == []
    assert review_files.verified_path(vfx.data_root, "pa", doc).read_text(encoding="utf-8") == before  # the cache keeps revision 1
    assert ("pa", doc) in review_queue.queue(vfx.data_root)
    m = review_screen.screen(vfx.data_root, "pa", doc)
    assert [lab["values"]["value_raw"] for lab in m["labs"]][:2] == ["31", "44"] and m["reopened"]["from_revision"] == 1
    assert m["flagged"] == 0  # the first reading's highlights named its own rows
    assert "document_reopened" in [e["kind"] for e in _events(vfx, "pa")]


def test_verify_after_reopen_writes_revision_2_and_a_revised_event(vfx):
    doc = _id(vfx, "letterhead")
    r1 = _verified(vfx, doc)
    review_save.reopen(vfx.data_root, "pa", doc, "laptop")
    m = review_screen.screen(vfx.data_root, "pa", doc)
    ev = review_save.verify(vfx.data_root, "pa", doc, _form(m, **{"lab-2-value_raw": "83"}), "laptop", now="2026-12-01T10:00:00Z")
    assert (ev["kind"], ev["revision"], ev["edits"]) == ("document_revised", 2, 1)
    r2 = _verified(vfx, doc)
    assert (r2["revision"], r2["machine"], r2["verified_at"]) == (2, "laptop", "2026-12-01T10:00:00Z")
    assert r2["lab_results"][2]["value_raw"] == "83" and r2["lab_results"][0]["value_raw"] == "31"
    st = _staging(vfx, doc)
    assert st["status"] == "verified" and st["revisions"] == [r1] and "reopened" not in st
    assert ("pa", doc) not in review_queue.queue(vfx.data_root)


def test_a_second_correction_keeps_both_earlier_revisions(vfx):
    doc = _id(vfx, "letterhead")
    for value in ("83", "84"):
        review_save.reopen(vfx.data_root, "pa", doc, "desktop")
        review_save.verify(vfx.data_root, "pa", doc, _form(review_screen.screen(vfx.data_root, "pa", doc), **{"lab-2-value_raw": value}), "desktop")
    assert _verified(vfx, doc)["revision"] == 3
    assert [r["revision"] for r in _staging(vfx, doc)["revisions"]] == [1, 2]


def test_rebuild_reads_the_new_revision(vfx):
    doc = _id(vfx, "letterhead")
    review_save.reopen(vfx.data_root, "pa", doc, "desktop")
    review_save.verify(vfx.data_root, "pa", doc, _form(review_screen.screen(vfx.data_root, "pa", doc), **{"lab-2-value_raw": "83"}), "desktop")
    conn = sqlite3.connect(":memory:")
    try:
        build(conn, vfx.data_root)
        assert conn.execute("SELECT status, revision FROM documents WHERE doc_id = ?", (doc,)).fetchone() == ("verified", 2)
        assert ("83",) in conn.execute("SELECT value_raw FROM lab_results WHERE doc_id = ?", (doc,)).fetchall()
    finally:
        conn.close()


def test_a_document_verified_without_a_staging_file_can_be_reopened(rfx):
    doc = "d0000000000000aa"
    folder = rfx.data_root / "verified" / "pa"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{doc}.json").write_text(json.dumps({"doc_id": doc, "source_kind": "fhir", "doc_date": "2025-01-02", "revision": 1,
                                                    "lab_results": [{"analyte_raw": "TSH", "value_raw": "2.0"}]}), encoding="utf-8")
    review_save.reopen(rfx.data_root, "pa", doc, "desktop")
    m = review_screen.screen(rfx.data_root, "pa", doc)
    assert m["labs"][0]["values"]["analyte_raw"] == "TSH"
    review_save.verify(rfx.data_root, "pa", doc, _form(m), "desktop")
    assert _verified(rfx, doc)["revision"] == 2


def test_only_a_verified_document_can_be_reopened_and_only_once_at_a_time(vfx):
    with pytest.raises(UserError, match="isn't verified"):
        review_save.reopen(vfx.data_root, "pb", _id(vfx, "spouse"), "desktop")  # staged, not verified
    with pytest.raises(UserError, match="isn't verified"):
        review_save.reopen(vfx.data_root, "pb", _id(vfx, "letterhead"), "desktop")  # another profile's
    doc = _id(vfx, "letterhead")
    review_save.reopen(vfx.data_root, "pa", doc, "desktop")
    with pytest.raises(UserError, match="already open"):
        review_save.reopen(vfx.data_root, "pa", doc, "desktop")


def test_a_correction_refuses_when_another_machine_verified_meanwhile(vfx):
    doc = _id(vfx, "letterhead")
    review_save.reopen(vfx.data_root, "pa", doc, "desktop")
    other = _verified(vfx, doc) | {"revision": 2, "machine": "laptop"}
    review_files.verified_path(vfx.data_root, "pa", doc).write_text(json.dumps(other), encoding="utf-8")
    with pytest.raises(UserError, match="verified again elsewhere"):
        review_save.verify(vfx.data_root, "pa", doc, _form(review_screen.screen(vfx.data_root, "pa", doc)), "desktop")
    assert _verified(vfx, doc)["machine"] == "laptop"


def test_a_correction_verified_meanwhile_can_be_reopened(vfx):
    """What the refusal above tells the owner to do."""
    doc = _id(vfx, "letterhead")
    review_save.reopen(vfx.data_root, "pa", doc, "desktop")
    other = _verified(vfx, doc) | {"revision": 2, "machine": "laptop"}
    review_files.verified_path(vfx.data_root, "pa", doc).write_text(json.dumps(other), encoding="utf-8")
    review_save.reopen(vfx.data_root, "pa", doc, "desktop")
    assert [r["revision"] for r in _staging(vfx, doc)["revisions"]] == [1, 2]
    ev = review_save.verify(vfx.data_root, "pa", doc, _form(review_screen.screen(vfx.data_root, "pa", doc)), "desktop")
    assert ev["revision"] == 3 and _verified(vfx, doc)["revision"] == 3


def test_a_correction_opened_on_a_newer_revision_is_not_replaced(vfx):
    """Drive can bring the other machine's staging file before its verified file."""
    doc = _id(vfx, "letterhead")
    review_save.reopen(vfx.data_root, "pa", doc, "desktop")
    path = review_files.staging_path(vfx.data_root, "pa", doc)
    path.write_text(json.dumps(_staging(vfx, doc) | {"reopened": {"from_revision": 2, "machine": "laptop"}}), encoding="utf-8")
    with pytest.raises(UserError, match="already open"):
        review_save.reopen(vfx.data_root, "pa", doc, "desktop")
    assert _staging(vfx, doc)["reopened"]["from_revision"] == 2


def _lock_staging(monkeypatch):
    """Every write to staging/ fails; the rest work."""
    write = paths.atomic_write_text

    def locked(path, text):
        if "staging" in path.parts:
            raise PermissionError(13, "locked", str(path))
        write(path, text)

    monkeypatch.setattr(review_save, "atomic_write_text", locked)


def test_a_verify_that_cannot_mark_the_staging_file_still_counts(rfx, monkeypatch):
    doc = _id(rfx, "letterhead")
    form = _form(review_screen.screen(rfx.data_root, "pa", doc))
    _lock_staging(monkeypatch)
    r = _client(rfx).post(f"/review/pa/{doc}", data=form | {"action": "verify"}, headers=POST)
    assert r.headers["location"] == f"/review/next?msg=verified&charts=pa/{doc}"
    assert ("pa", doc) not in review_queue.queue(rfx.data_root) and _verified(rfx, doc)["revision"] == 1
    assert sum(e["kind"] == "document_verified" for e in _events(rfx, "pa")) == 1


def test_a_correction_that_cannot_mark_the_staging_file_counts_and_can_be_reopened(vfx, monkeypatch):
    doc = _id(vfx, "letterhead")
    review_save.reopen(vfx.data_root, "pa", doc, "desktop")
    form = _form(review_screen.screen(vfx.data_root, "pa", doc), **{"lab-2-value_raw": "83"})
    with monkeypatch.context() as m:
        _lock_staging(m)
        assert review_save.verify(vfx.data_root, "pa", doc, form, "desktop")["revision"] == 2
    assert _verified(vfx, doc)["lab_results"][2]["value_raw"] == "83"
    with pytest.raises(UserError, match="reopen it again"):  # a second submit of the same form writes no third revision
        review_save.verify(vfx.data_root, "pa", doc, form, "desktop")
    review_save.reopen(vfx.data_root, "pa", doc, "desktop")
    assert _staging(vfx, doc)["reopened"]["from_revision"] == 2


def test_a_failed_event_write_puts_the_earlier_revision_back(vfx, monkeypatch):
    doc = _id(vfx, "letterhead")
    before = review_files.verified_path(vfx.data_root, "pa", doc).read_text(encoding="utf-8")
    review_save.reopen(vfx.data_root, "pa", doc, "desktop")
    m = review_screen.screen(vfx.data_root, "pa", doc)

    def full_disk(*args):
        raise OSError("disk full")

    monkeypatch.setattr(review_save, "append_event", full_disk)
    with pytest.raises(OSError):
        review_save.verify(vfx.data_root, "pa", doc, _form(m, **{"lab-2-value_raw": "83"}), "desktop")
    assert review_files.verified_path(vfx.data_root, "pa", doc).read_text(encoding="utf-8") == before
    assert _staging(vfx, doc)["status"] == "reopened"


def test_the_page_reopens_from_the_timeline(vfx):
    from diagnoser.rebuild import run_rebuild

    doc = _id(vfx, "letterhead")
    run_rebuild(vfx.ctx, vfx.cfg)
    c = _client(vfx)
    assert f'action="/review/pa/{doc}/reopen"' in c.get("/trends").text
    assert c.post(f"/review/pa/{doc}/reopen", headers={"Origin": "http://evil"}).status_code == 403
    r = c.post(f"/review/pa/{doc}/reopen", headers=POST)
    assert r.status_code == 303 and r.headers["location"] == f"/review/pa/{doc}?msg=reopened"
    page = c.get(r.headers["location"]).text
    assert "Correcting revision 1" in page and "Reopened for a correction" in page
    again = c.post(f"/review/pa/{doc}/reopen", headers=POST)
    assert again.headers["location"] == f"/review/pa/{doc}"
    done = c.post(f"/review/pa/{doc}", data=_form(review_screen.screen(vfx.data_root, "pa", doc)) | {"action": "verify"}, headers=POST)
    assert done.headers["location"].startswith("/review/next?msg=revised")
    bad = c.post(f"/review/pb/{_id(vfx, 'spouse')}/reopen", headers=POST)
    assert bad.headers["location"] == "/trends?profile=pb&msg=noreopen"


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", "7"])
def test_an_unreadable_staging_file_refuses_a_reopen(vfx, text):
    doc = _id(vfx, "letterhead")
    review_files.staging_path(vfx.data_root, "pa", doc).write_text(text, encoding="utf-8")
    with pytest.raises(UserError, match="can't be read"):
        review_save.reopen(vfx.data_root, "pa", doc, "desktop")


def test_revisions_that_are_not_a_list_are_replaced(vfx):
    doc = _id(vfx, "letterhead")
    path = review_files.staging_path(vfx.data_root, "pa", doc)
    path.write_text(json.dumps(_staging(vfx, doc) | {"revisions": 5}), encoding="utf-8")
    review_save.reopen(vfx.data_root, "pa", doc, "desktop")
    assert [r["revision"] for r in _staging(vfx, doc)["revisions"]] == [1]


def test_a_failed_event_write_leaves_the_document_closed(vfx, monkeypatch):
    doc = _id(vfx, "letterhead")
    before = review_files.staging_path(vfx.data_root, "pa", doc).read_text(encoding="utf-8")

    def full_disk(*args):
        raise OSError("disk full")

    monkeypatch.setattr(review_save, "append_event", full_disk)
    with pytest.raises(OSError):
        review_save.reopen(vfx.data_root, "pa", doc, "desktop")
    assert review_files.staging_path(vfx.data_root, "pa", doc).read_text(encoding="utf-8") == before
    assert ("pa", doc) not in review_queue.queue(vfx.data_root)


@pytest.mark.parametrize("mark", [None, "x", {"from_revision": "1"}])
def test_a_broken_reopen_mark_refuses_the_verify(vfx, mark):
    doc = _id(vfx, "letterhead")
    review_save.reopen(vfx.data_root, "pa", doc, "desktop")
    path = review_files.staging_path(vfx.data_root, "pa", doc)
    path.write_text(json.dumps(_staging(vfx, doc) | {"reopened": mark}), encoding="utf-8")
    with pytest.raises(UserError, match="reopen it again"):
        review_save.verify(vfx.data_root, "pa", doc, _form(review_screen.screen(vfx.data_root, "pa", doc)), "desktop")
    assert _verified(vfx, doc)["revision"] == 1


def test_a_medication_row_is_edited_verified_and_reaches_the_cache(ofx):
    doc = _id(ofx, "letterhead")
    m = review_screen.screen(ofx.data_root, "pa", doc)
    form = _full_form(m, **{"med-0-sig_raw": "once daily before breakfast", "med-0-context": "started"})
    review_save.verify(ofx.data_root, "pa", doc, form, "desktop", now="2026-11-30T10:00:00Z")
    rec = json.loads(review_files.verified_path(ofx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert rec["med_mentions"] == [{"page": 1, "name_raw": "Levothyroxine 50 mcg", "dose_raw": "50 mcg",
                                    "sig_raw": "once daily before breakfast", "context": "started"}]
    conn = sqlite3.connect(":memory:")
    build(conn, ofx.data_root)
    assert conn.execute("SELECT name_raw, context, doc_id FROM record_med_mentions WHERE doc_id = ?", (doc,)).fetchall() == [
        ("Levothyroxine 50 mcg", "started", doc)]


@pytest.mark.parametrize("change, reason", [({"med-0-context": "rumour"}, "where named is"), ({"med-0-name_raw": ""}, "no medication")])
def test_a_bad_medication_row_is_refused(ofx, change, reason):
    doc = _id(ofx, "letterhead")
    form = _full_form(review_screen.screen(ofx.data_root, "pa", doc), **change)
    with pytest.raises(UserError, match=reason):
        review_save.verify(ofx.data_root, "pa", doc, form, "desktop", now="2026-11-30T10:00:00Z")


# ---- a correction keeps what the form didn't change (FHIR bounds) ---------------------------


@pytest.fixture
def ffx(rfx):
    """The FHIR bundle imported: a verified document whose lab rows carry structured bounds and no range text."""
    shutil.copy2(rfx.files["fhir_bundle"], rfx.data_root / "inbox" / "health-records.json")
    assert fhir.run_import(rfx.data_root, "desktop", today="2026-11-30").imported == 1
    return rfx


def _fhir_doc(fx):
    (path,) = [p for p in (fx.data_root / "verified" / "pa").glob("*.json")
               if not p.name.startswith("._") and json.loads(p.read_text(encoding="utf-8")).get("source_kind") == "fhir"]
    return path.stem


def _reopened_form(fx, doc, **changes):
    review_save.reopen(fx.data_root, "pa", doc, "desktop", now="2026-12-01T09:00:00Z")
    return _full_form(review_screen.screen(fx.data_root, "pa", doc), **changes)


def test_a_fhir_row_reopened_and_verified_unchanged_keeps_its_bounds_and_number(ffx):
    doc = _fhir_doc(ffx)
    before = _verified(ffx, doc)["lab_results"]
    assert before[0]["ref_low"] == 4.0 and "ref_text" not in before[0]  # the test means something
    review_save.verify(ffx.data_root, "pa", doc, _reopened_form(ffx, doc), "desktop", now="2026-12-01T10:00:00Z")
    after = _verified(ffx, doc)["lab_results"]
    assert after == before
    assert (after[2]["comparator"], after[2]["value_num"]) == ("<", 0.5)


def test_an_edited_range_or_value_is_still_recomputed(ffx):
    doc = _fhir_doc(ffx)
    form = _reopened_form(ffx, doc, **{"lab-0-ref_text": "4.0-6.0", "lab-2-value_raw": "0.7"})
    review_save.verify(ffx.data_root, "pa", doc, form, "desktop", now="2026-12-01T10:00:00Z")
    a1c, ldl, crp = _verified(ffx, doc)["lab_results"]
    assert (a1c["ref_low"], a1c["ref_high"], a1c["ref_text"]) == (4.0, 6.0, "4.0-6.0")
    assert (ldl.get("ref_low"), ldl["ref_high"]) == (None, 100)  # untouched
    assert (crp["value_num"], crp.get("comparator"), crp["ref_high"]) == (0.7, None, 5.0)


def test_a_fhir_document_shows_no_page_images(ffx):
    doc = _fhir_doc(ffx)
    review_save.reopen(ffx.data_root, "pa", doc, "desktop")
    assert review_screen.screen(ffx.data_root, "pa", doc)["page_images"] is False
    page = _client(ffx).get(f"/review/pa/{doc}").text
    assert "/page/1.png" not in page and 'class="review single"' in page and "health-record export (FHIR)" in page
    assert "The app can miss an allergy. Compare the allergies with the paper yourself." in page
    other = _client(ffx).get(f"/review/pa/{_id(ffx, 'letterhead')}").text
    assert "/page/1.png" in other and "health-record export (FHIR)" not in other


# ---- a correction may not move the owner's decisions that name rows by position --------------


def _vendor(fx):
    return _id(fx, "digital")


def _append(fx, event):
    events.append(fx.data_root, "pa", "desktop", {"id": "ev-0000000000000001", "ts": "2026-11-30T12:00:00Z"} | event)


def _canonical(fx, doc_ids):
    conn = sqlite3.connect(":memory:")
    try:
        build(conn, fx.data_root)
        q = ", ".join("?" * len(doc_ids))
        return conn.execute(
            f"SELECT doc_id, analyte_raw FROM lab_results WHERE doc_id IN ({q}) AND duplicate_of IS NULL ORDER BY doc_id, id", doc_ids
        ).fetchall()
    finally:
        conn.close()


@pytest.fixture
def pfx(ffx):
    """The vendor report and its FHIR copy, with the owner's "these are separate" on the two LDL rows (row 2 of each)."""
    _append(ffx, {"kind": "dedup_override", "decision": "separate",
                  "a": {"doc_id": _vendor(ffx), "row": 1}, "b": {"doc_id": _fhir_doc(ffx), "row": 1}})
    return ffx


def test_dropping_a_row_before_a_dedup_decision_is_refused(pfx):
    doc = _vendor(pfx)
    before = review_files.verified_path(pfx.data_root, "pa", doc).read_text(encoding="utf-8")
    with pytest.raises(UserError) as err:
        review_save.verify(pfx.data_root, "pa", doc, _reopened_form(pfx, doc, **{"lab-0-drop": "on"}), "desktop")
    msg = str(err.value)
    assert "lab row(s) 1" in msg and "1 de-dup decision(s)" in msg and "lab row(s) 2 by position" in msg
    assert review_files.verified_path(pfx.data_root, "pa", doc).read_text(encoding="utf-8") == before
    assert _staging(pfx, doc)["status"] == "reopened"  # still open, so the owner can untick Drop


def test_dropping_the_pinned_row_itself_is_refused_and_a_later_drop_passes(pfx):
    doc = _vendor(pfx)
    with pytest.raises(UserError, match="by position"):
        review_save.verify(pfx.data_root, "pa", doc, _reopened_form(pfx, doc, **{"lab-1-drop": "on"}), "desktop")
    form = _full_form(review_screen.screen(pfx.data_root, "pa", doc), **{"lab-2-drop": "on"})  # TSH, after the last pinned row
    review_save.verify(pfx.data_root, "pa", doc, form, "desktop")
    assert [lab["analyte_raw"] for lab in _verified(pfx, doc)["lab_results"]] == ["Hemoglobin A1c", "LDL cholesterol"]


def test_a_value_fix_passes_and_the_dedup_decision_still_applies(pfx):
    vendor, copy = _vendor(pfx), _fhir_doc(pfx)
    before = _canonical(pfx, [vendor, copy])
    assert (copy, "LDL cholesterol") in before and (copy, "Hemoglobin A1c") not in before  # LDL kept apart, A1c joined
    review_save.verify(pfx.data_root, "pa", vendor, _reopened_form(pfx, vendor, **{"lab-2-value_raw": "2.2"}), "desktop")
    assert _verified(pfx, vendor)["revision"] == 2
    assert _canonical(pfx, [vendor, copy]) == before


def test_dropping_a_closed_follow_up_is_refused(pfx):
    doc = _vendor(pfx)
    _append(pfx, {"kind": "follow_up_closed", "doc_id": doc, "row": 0, "status": "dismissed"})
    with pytest.raises(UserError) as err:
        review_save.verify(pfx.data_root, "pa", doc, _reopened_form(pfx, doc, **{"fu-0-drop": "on"}), "desktop")
    assert "follow-ups row(s) 1" in str(err.value) and "1 follow-up closure(s)" in str(err.value)
    form = _full_form(review_screen.screen(pfx.data_root, "pa", doc), **{"fu-0-text": "Repeat lipid panel in three months"})
    review_save.verify(pfx.data_root, "pa", doc, form, "desktop")  # a text fix keeps the row where it is


def test_dropping_a_medication_row_a_reconciliation_answer_names_is_refused(ofx):
    doc = _id(ofx, "letterhead")
    m = review_screen.screen(ofx.data_root, "pa", doc)
    review_save.verify(ofx.data_root, "pa", doc, _full_form(m), "desktop", now="2026-11-30T10:00:00Z")
    _append(ofx, {"kind": "reconciliation_answered", "key": f"dose_mismatch:{doc}:0:it-1", "action": "dismiss"})
    _append(ofx, {"kind": "reconciliation_answered", "key": "unlogged_mention:pa:levothyroxine", "action": "dismiss"})
    assert review_save.pinned_rows(ofx.data_root, "pa", doc) == {"med_mentions": {0: ["reconciliation_answered"]}}
    with pytest.raises(UserError, match="1 medication answer"):
        review_save.verify(ofx.data_root, "pa", doc, _reopened_form(ofx, doc, **{"med-0-drop": "on"}), "desktop")


def test_decisions_on_other_documents_or_odd_rows_pin_nothing(pfx):
    doc = _vendor(pfx)
    _append(pfx, {"kind": "follow_up_closed", "doc_id": "f" * 16, "row": 0, "status": "closed"})
    _append(pfx, {"kind": "follow_up_closed", "doc_id": doc, "row": "x", "status": "closed"})
    _append(pfx, {"kind": "dedup_override", "decision": "same", "a": "broken", "b": {"doc_id": doc, "row": -1}})
    assert review_save.pinned_rows(pfx.data_root, "pa", doc) == {"lab_results": {1: ["dedup_override"]}}


def test_verify_refuses_free_text_identifier_in_condition_onset_and_med_mention(fx):
    doc = "a" * 16
    staging = {
        "doc_id": doc, "status": "staged",
        "record": {
            "doc_id": doc, "source_kind": "pdf_text", "doc_type": "visit_note", "doc_date": "2026-01-15", "pages": 1,
            "conditions": [{"label": "Asthma", "onset": "see 555-0199"}],
            "med_mentions": [{"page": 1, "name_raw": "Albuterol", "dose_raw": "90 mcg", "sig_raw": "call 555-0199", "context": "med_list"}],
        },
    }
    p = fx.data_root / "staging" / "pa" / f"{doc}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(staging), encoding="utf-8")
    with pytest.raises(UserError, match="identifier"):
        review_save.verify(fx.data_root, "pa", doc, {"cond-0-label": "Asthma", "cond-0-onset": "see 555-555-0199"}, "desktop")
    with pytest.raises(UserError, match="identifier"):
        review_save.verify(fx.data_root, "pa", doc, {
            "cond-0-label": "Asthma", "cond-0-onset": "childhood",
            "med-0-name_raw": "Albuterol", "med-0-dose_raw": "90 mcg",
            "med-0-sig_raw": "email a@example.com", "med-0-context": "med_list",
        }, "desktop")


def test_the_review_page_says_where_a_printed_date_was_read_from(fx):
    from diagnoser import extract
    from diagnoser.transcribe import FakeTranscriber

    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    labs = [
        {"page": 1, "analyte": "AST", "value": "31", "unit": "U/L", "ref_range": "10-40", "collected_at": "03/14/2025"},
        {"page": 1, "analyte": "ALT", "value": "44", "unit": "U/L", "ref_range": "7-56", "collected_at": "3-14-2025 08:15"},
    ]
    reply = {
        "doc_type": "lab_panel", "doc_date": "03/14/2025", "lab_results": labs,
        "follow_ups": [{"page": 1, "text": "repeat", "due_by": "09/12/2025"}],
    }
    rep = extract.run_extract(fx.cfg, FakeTranscriber({sha256_file(fx.files["letterhead"]): reply}), [_id(fx, "letterhead")])
    assert rep.staged == 1, rep.problems
    page = _client(fx).get(f"/review/pa/{_id(fx, 'letterhead')}").text
    assert page.count("Read as 14 Mar 2025 from 03/14/2025, month first.") == 2  # the document date and the first lab row
    assert "Read as 14 Mar 2025 08:15 from 3-14-2025 08:15, month first." in page
    assert "Read as 12 Sep 2025 from 09/12/2025, month first, as the document's own dates show." in __import__("html").unescape(page)  # a follow-up's due date


def test_review_shows_unread_rows_banner_and_adds_lab_result(ofx):
    doc = _id(ofx, "letterhead")
    spath = review_files.staging_path(ofx.data_root, "pa", doc)
    st = json.loads(spath.read_text(encoding="utf-8"))
    st["unread_rows"] = [{"page": 1, "count": 2}]
    spath.write_text(json.dumps(st), encoding="utf-8")

    html = _client(ofx).get(f"/review/pa/{doc}").text
    assert 'id="unread-rows"' in html and "page 1 (2 row(s))" in html
    assert 'id="add-lab_results"' in html

    base = _full_form(review_screen.screen(ofx.data_root, "pa", doc))
    with pytest.raises(UserError, match="added lab result 1: type the page"):
        review_save.verify(ofx.data_root, "pa", doc, base | {"labadd-0-analyte_raw": "Sodium", "labadd-0-value_raw": "140"}, "desktop")
    with pytest.raises(UserError, match="added lab result 1 has no value"):
        review_save.verify(ofx.data_root, "pa", doc, base | {"labadd-0-at": "1", "labadd-0-analyte_raw": "Sodium"}, "desktop")

    added_form = base | {
        "labadd-0-at": "1",
        "labadd-0-analyte_raw": "Sodium",
        "labadd-0-value_raw": "140",
        "labadd-0-unit_raw": "mmol/L",
        "labadd-0-ref_text": "136-145",
        "labadd-0-collected_at": "2025-03-14",
    }
    review_form.save_draft(ofx.data_root, "pa", doc, added_form)
    assert 'name="labadd-0-analyte_raw" value="Sodium"' in _client(ofx).get(f"/review/pa/{doc}").text

    review_save.verify(ofx.data_root, "pa", doc, added_form, "desktop")
    labs = _verified(ofx, doc)["lab_results"]
    assert labs[-1]["analyte_raw"] == "Sodium"
    assert labs[-1]["value_num"] == 140.0
    assert labs[-1]["ref_low"] == 136.0 and labs[-1]["ref_high"] == 145.0
    assert labs[-1]["page"] == 1 and labs[-1]["collected_at"] == "2025-03-14"


def test_a_vaccine_card_is_offered_no_one_date_for_all_its_rows(rfx):
    doc = _id(rfx, "letterhead")
    spath = review_files.staging_path(rfx.data_root, "pa", doc)
    st = json.loads(spath.read_text(encoding="utf-8"))
    st["record"].pop("lab_results")
    st["record"]["immunizations"] = [{"page": 1, "vaccine": "Tdap", "status": "given", "given_at": "2019-05-02"},
                                     {"page": 1, "vaccine": "MMR", "status": "given", "given_at": "2025-03-14"}]
    st["candidate_dates"] = ["2019-05-02", "2025-03-14"]
    st["checks"] = [{"kind": "multiple_candidate_dates"}]
    spath.write_text(json.dumps(st), encoding="utf-8")

    html = _client(rfx).get(f"/review/pa/{doc}").text
    assert 'value="MMR"' in html
    assert 'id="candidate-dates"' not in html and "Use this date for all rows" not in html
    assert "has its collection date" not in html

    # A lab result typed in on the page has no date of its own, so once it is kept the question is back.
    draft = {"labadd-0-at": "1", "labadd-0-analyte_raw": "Tetanus antibody", "labadd-0-value_raw": "1.2"}
    review_form.save_draft(rfx.data_root, "pa", doc, _form(review_screen.screen(rfx.data_root, "pa", doc)) | draft)
    assert 'id="candidate-dates"' in _client(rfx).get(f"/review/pa/{doc}").text

    # A visit letter that names a vaccination has a day of its own to pick.
    st["record"]["notes"] = [{"page": 1, "section": "Plan", "text": "Come back in the spring."}]
    spath.write_text(json.dumps(st), encoding="utf-8")
    assert 'id="candidate-dates"' in _client(rfx).get(f"/review/pa/{doc}").text
    del st["record"]["notes"]

    # With a lab result on the same paper there is a row the one date can go on, so it is asked as before.
    st["record"]["lab_results"] = [{"page": 1, "analyte_raw": "Sodium", "value_raw": "140", "collected_at": None}]
    spath.write_text(json.dumps(st), encoding="utf-8")
    html = _client(rfx).get(f"/review/pa/{doc}").text
    assert 'id="candidate-dates"' in html and "has its collection date" in html


def test_review_wrong_person_banner_and_candidate_date_prompt(ofx):
    doc = _id(ofx, "letterhead")
    spath = review_files.staging_path(ofx.data_root, "pa", doc)
    st = json.loads(spath.read_text(encoding="utf-8"))
    st["wrong_person"] = ["pb"]
    st["candidate_dates"] = ["2025-03-14", "2025-03-16"]
    st["record"]["doc_date"] = "2025-03-16"
    for lab in st["record"]["lab_results"]:
        lab["collected_at"] = "2025-03-16"
    spath.write_text(json.dumps(st), encoding="utf-8")

    client = _client(ofx)
    html = client.get(f"/review/pa/{doc}").text
    assert 'id="whose-paper"' in html and "Whose paper is this?" in html and "It's someone else's" in html
    assert 'id="candidate-dates"' in html
    assert 'value="2025-03-14"' in html and 'value="2025-03-16"' in html
    assert "> 14 Mar 2025</label>" in html and "> 16 Mar 2025</label>" in html

    # Multi-date column table (distinct row dates > 1) hides the single-question prompt.
    st["record"]["lab_results"][0]["collected_at"] = "2025-03-14"
    spath.write_text(json.dumps(st), encoding="utf-8")
    assert 'id="candidate-dates"' not in client.get(f"/review/pa/{doc}").text

    # Restore single date and apply candidate date through POST route.
    st["record"]["lab_results"][0]["collected_at"] = "2025-03-16"
    spath.write_text(json.dumps(st), encoding="utf-8")
    base = _full_form(review_screen.screen(ofx.data_root, "pa", doc))
    resp = client.post(
        f"/review/pa/{doc}",
        data=base | {"action": "apply_date", "picked_doc_date": "2025-03-14"},
        headers=POST,
        follow_redirects=False,
    )
    assert resp.status_code == 303 and "msg=date_applied" in resp.headers["location"]
    after = review_screen.screen(ofx.data_root, "pa", doc)
    assert after["doc"]["doc_date"] == "2025-03-14"
    assert all(lab["values"]["collected_at"] == "2025-03-14" for lab in after["labs"])
    assert not review_files.verified_path(ofx.data_root, "pa", doc).exists()  # draft only, not auto-verified


# ---- silent-error counter (Step 1.5) ---------------------------------------------------


def test_silent_error_counts_matches_by_content_not_position():
    def lab(name, val, unit="mg/dL", ref="70-99", flag="", day="2025-03-14", page=1):
        return {
            "page": page, "analyte_raw": name, "value_raw": val, "unit_raw": unit,
            "ref_text": ref, "flag": flag, "collected_at": day,
        }

    four = [lab("A", "1"), lab("B", "2"), lab("C", "3"), lab("D", "4")]
    # Dropping the first stray row counts 1 edit (not 7 positional shifts).
    assert review_counts.silent_error_counts({"lab_results": four}, {"lab_results": four[1:]}, []) == {
        "unchecked_rows": 4, "unchecked_edits": 1, "rows_added": 0, "skipped_rows": 0,
    }
    # Dropping the last row counts 1 edit.
    assert review_counts.silent_error_counts({"lab_results": four}, {"lab_results": four[:-1]}, []) == {
        "unchecked_rows": 4, "unchecked_edits": 1, "rows_added": 0, "skipped_rows": 0,
    }
    # Adding one missed row on top or bottom counts 0 edits and 1 added (not 9).
    added = lab("Z", "9")
    assert review_counts.silent_error_counts({"lab_results": four}, {"lab_results": [added, *four]}, []) == {
        "unchecked_rows": 4, "unchecked_edits": 0, "rows_added": 1, "skipped_rows": 0,
    }
    assert review_counts.silent_error_counts({"lab_results": four}, {"lab_results": [*four, added]}, []) == {
        "unchecked_rows": 4, "unchecked_edits": 0, "rows_added": 1, "skipped_rows": 0,
    }
    # Editing value, unit, range, flag, or date on an unchecked row counts 1 edit and 0 added.
    for changed in (
        lab("B", "20"),
        lab("B", "2", unit="mmol/L"),
        lab("B", "2", ref="60-90"),
        lab("B", "2", flag="H"),
        lab("B", "2", day="2025-03-15"),
    ):
        assert review_counts.silent_error_counts({"lab_results": four}, {"lab_results": [four[0], changed, *four[2:]]}, []) == {
            "unchecked_rows": 4, "unchecked_edits": 1, "rows_added": 0, "skipped_rows": 0,
        }
    # Editing or dropping a flagged row does not increment unchecked_edits.
    checks = [{"table": "lab_results", "index": 0, "page": 1, "kind": "value_from_other_row"}]
    assert review_counts.silent_error_counts({"lab_results": four}, {"lab_results": four[1:]}, checks) == {
        "unchecked_rows": 3, "unchecked_edits": 0, "rows_added": 0, "skipped_rows": 0,
    }
    # `out_of_range` alone still counts as unchecked.
    oor = [{"table": "lab_results", "index": 1, "page": 1, "kind": "out_of_range"}]
    assert review_counts.silent_error_counts({"lab_results": four}, {"lab_results": [four[0], lab("B", "22"), *four[2:]]}, oor) == {
        "unchecked_rows": 4, "unchecked_edits": 1, "rows_added": 0, "skipped_rows": 0,
    }
    # Non-numeric rows are excluded from unchecked_rows and unchecked_edits.
    mixed = [lab("A", "1"), lab("Urine protein", "Negative")]
    assert review_counts.silent_error_counts({"lab_results": mixed}, {"lab_results": [lab("A", "1"), lab("Urine protein", "Positive")]}, []) == {
        "unchecked_rows": 1, "unchecked_edits": 0, "rows_added": 0, "skipped_rows": 0,
    }
    # Name typo fix on same page with same value matches in place (1 edit, 0 added).
    assert review_counts.silent_error_counts({"lab_results": four}, {"lab_results": [lab("A1", "1"), *four[1:]]}, []) == {
        "unchecked_rows": 4, "unchecked_edits": 1, "rows_added": 0, "skipped_rows": 0,
    }


def test_document_verified_records_silent_error_counts_and_revised_omits_them(ofx):
    doc = _id(ofx, "letterhead")
    m = review_screen.screen(ofx.data_root, "pa", doc)
    base = _full_form(m)
    # Accept prefilled doc_date untouched and add one lab row + one measurement by hand.
    form = base | {
        "labadd-0-at": "1", "labadd-0-analyte_raw": "Sodium", "labadd-0-value_raw": "140",
        "measadd-0-at": "1", "measadd-0-name": "Weight", "measadd-0-value_raw": "170", "measadd-0-unit_raw": "lb",
    }
    ev = review_save.verify(ofx.data_root, "pa", doc, form, "desktop", now="2026-11-30T10:00:00Z")
    assert ev["kind"] == "document_verified"
    assert isinstance(ev["unchecked_rows"], int) and ev["unchecked_rows"] > 0
    assert ev["unchecked_edits"] == 0
    assert ev["rows_added"] == 2
    assert set(k for k in ev if k.startswith("unchecked_") or k in ("rows_added", "skipped_rows")) == {
        "unchecked_rows", "unchecked_edits", "rows_added", "skipped_rows",
    }
    # Reopened correction omits the forward-only silent-error counters.
    review_save.reopen(ofx.data_root, "pa", doc, "desktop", now="2026-11-30T10:05:00Z")
    rev_ev = review_save.verify(
        ofx.data_root, "pa", doc,
        _full_form(review_screen.screen(ofx.data_root, "pa", doc)),
        "desktop", now="2026-11-30T10:10:00Z",
    )
    assert rev_ev["kind"] == "document_revised"
    assert "unchecked_rows" not in rev_ev and "unchecked_edits" not in rev_ev and "rows_added" not in rev_ev


def test_ask_once_per_fact_across_documents_and_profiles(ofx):
    root = ofx.data_root

    def _stage_note(profile: str, doc_id: str, table: str, row: dict, check_kind: str, author: str = "self"):
        path = review_files.staging_path(root, profile, doc_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "status": "staged",
            "sha256": doc_id * 4,
            "record": {
                "doc_type": "personal_note",
                "doc_date": "2026-10-01",
                "source_kind": "text",
                "lines": 3,
                "authored_by": author,
                table: [row],
            },
            "checks": [{"table": table, "index": 0, "page": 0, "kind": check_kind}] if check_kind else [],
        }
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    # 3 letters for pa naming the same condition (plus 1 for pb to verify profile isolation)
    ids = ["aa00000000000001", "aa00000000000002", "aa00000000000003"]
    for d in ids:
        _stage_note("pa", d, "conditions", {"line": 1, "label": "Hypothyroidism", "status": "active"}, "condition_may_be_unconfirmed")
    _stage_note("pb", "bb00000000000001", "conditions", {"line": 1, "label": "Hypothyroidism", "status": "active"}, "condition_may_be_unconfirmed")

    # Before first doc is verified, letter 1 flags the condition and blocks verify without an answer
    m1 = review_screen.screen(root, "pa", ids[0])
    assert m1["flagged"] == 1
    with pytest.raises(UserError, match="who diagnosed|a clinician diagnosed this"):
        review_save.verify(root, "pa", ids[0], {"doc_type": "personal_note", "doc_date": "2026-10-01", "authored_by": "self", "cond-0-label": "Hypothyroidism", "cond-0-status": "active"}, "desktop")

    # Verify letter 1 as diagnosed by a clinician
    review_save.verify(
        root, "pa", ids[0],
        {"doc_type": "personal_note", "doc_date": "2026-10-01", "authored_by": "self", "cond-0-label": "Hypothyroidism", "cond-0-status": "active", "cond-0-said": "clinician"},
        "desktop",
    )

    # Letters 2 and 3 are no longer flagged, remember the answer, and verify cleanly without re-asking
    for d in ids[1:]:
        m = review_screen.screen(root, "pa", d)
        assert m["flagged"] == 0
        row = m["others"][0]["rows"][0]
        assert row["said"] == {"value": "clinician", "waiting": False}
        assert row["remembered_fact"] == "A clinician diagnosed this"
    review_save.verify(
        root, "pa", ids[1],
        {"doc_type": "personal_note", "doc_date": "2026-10-01", "authored_by": "self", "cond-0-label": "Hypothyroidism", "cond-0-status": "active"},
        "desktop",
    )
    assert json.loads(review_files.verified_path(root, "pa", ids[1]).read_text(encoding="utf-8"))["conditions"][0]["label"] == "Hypothyroidism"

    # Profile pb must NOT inherit pa's answer
    mpb = review_screen.screen(root, "pb", "bb00000000000001")
    assert mpb["flagged"] == 1
    assert mpb["others"][0]["rows"][0]["remembered_fact"] is None

    # may_be_relatives is never suppressed by a matching patient condition
    rel_id = "aa00000000000004"
    _stage_note("pa", rel_id, "conditions", {"line": 1, "label": "Hypothyroidism", "status": "active"}, "may_be_relatives")
    assert review_screen.screen(root, "pa", rel_id)["flagged"] == 1

    # Allergy doubt answered once as suspected applies to next document
    a1, a2 = "aa00000000000005", "aa00000000000006"
    _stage_note("pa", a1, "allergies", {"line": 1, "substance": "Penicillin"}, "allergy_may_be_unconfirmed", author="provider")
    _stage_note("pa", a2, "allergies", {"line": 1, "substance": "Penicillin"}, "allergy_may_be_unconfirmed", author="provider")
    assert review_screen.screen(root, "pa", a1)["flagged"] == 1
    review_save.verify(
        root, "pa", a1,
        {"doc_type": "personal_note", "doc_date": "2026-10-01", "authored_by": "provider", "allergy-0-substance": "Penicillin", "allergy-0-certainty": "suspected"},
        "desktop",
    )
    ma2 = review_screen.screen(root, "pa", a2)
    assert ma2["flagged"] == 0
    assert ma2["others"][0]["rows"][0]["values"]["certainty"] == "suspected"
    assert ma2["others"][0]["rows"][0]["remembered_fact"] == "Not confirmed"


def test_flagged_rows_only_review_with_crops(fx):
    import hashlib
    from diagnoser.pdflib import pymupdf

    root = fx.data_root
    raw_token, raw_dir = next(iter(fx.cfg.raw_roots.items()))
    raw_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = raw_dir / "crop_test_panel.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=612, height=792)
        page.insert_text((50, 120), "Glucose          92     mg/dL   70-99", fontsize=11)
        page.insert_text((50, 200), "Ferritin         12     ng/mL   30-400", fontsize=11)
        page.insert_text((50, 280), "Sodium          140    mmol/L  136-145", fontsize=11)
        doc.save(pdf_path)

    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    doc_id = sha[:16]
    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    inv.entries[doc_id] = inventory.Entry(
        doc_id=doc_id, root=raw_token, path="crop_test_panel.pdf", sha256=sha,
        kind="pdf", format="pdf", pages=1, page_kinds=["digital"],
    )
    (root / "private" / "inventory.json").write_text(inv.to_json(), encoding="utf-8")

    staged = {
        "status": "staged",
        "sha256": sha,
        "record": {
            "doc_type": "lab_report",
            "doc_date": "2026-10-15",
            "source_kind": "digital",
            "pages": 1,
            "lab_results": [
                {"page": 1, "analyte_raw": "Glucose", "value_raw": "92", "value_num": 92, "unit_raw": "mg/dL", "ref_text": "70-99", "collected_at": "2026-10-15"},
                {"page": 1, "analyte_raw": "Ferritin", "value_raw": "12", "value_num": 12, "unit_raw": "ng/mL", "ref_text": "30-400", "collected_at": "2026-10-15"},
                {"page": 1, "analyte_raw": "Sodium", "value_raw": "140", "value_num": 140, "unit_raw": "mmol/L", "ref_text": "136-145", "collected_at": "2026-10-15"},
            ],
        },
        "checks": [{"table": "lab_results", "index": 1, "page": 1, "kind": "out_of_range"}],
    }
    sp = review_files.staging_path(root, "pa", doc_id)
    sp.parent.mkdir(parents=True, exist_ok=True)
    sp.write_text(json.dumps(staged, indent=2) + "\n", encoding="utf-8")

    c = _client(fx)
    r = c.get(f"/review/pa/{doc_id}")
    assert r.status_code == 200
    assert f'src="/review/pa/{doc_id}/crop/lab_results/1.png"' in r.text
    assert '<details class="unflagged-rows" id="other-lab_results">' in r.text
    assert "Open them all" in r.text and "saved marked <strong>Not checked</strong>" in r.text

    r_all = c.get(f"/review/pa/{doc_id}?view=all")
    assert r_all.status_code == 200
    assert '<details class="unflagged-rows" id="other-lab_results" open>' in r_all.text
    assert "Show doubtful rows only" in r_all.text

    # Crop PNG is valid and strictly shorter than the full page PNG
    full_png = c.get(f"/review/pa/{doc_id}/page/1.png")
    crop_png = c.get(f"/review/pa/{doc_id}/crop/lab_results/1.png")
    assert full_png.status_code == 200
    assert crop_png.status_code == 200 and crop_png.headers["content-type"] == "image/png"
    with pymupdf.open("png", full_png.content) as fd, pymupdf.open("png", crop_png.content) as cd:
        assert cd[0].rect.height < fd[0].rect.height

    # Each picture's room is kept before it loads, so no row or button moves under the mouse when it does.
    imgs = re.findall(r"<img [^>]*>", r.text)
    sizes = [re.search(r'width="(\d+)" height="(\d+)"', i) for i in imgs]
    assert len(imgs) == 2 and all(sizes), imgs
    by_src = {re.search(r'src="([^"]+)"', i)[1]: (int(s[1]), int(s[2])) for i, s in zip(imgs, sizes, strict=False)}
    for png, url in ((full_png, f"/review/pa/{doc_id}/page/1.png"), (crop_png, f"/review/pa/{doc_id}/crop/lab_results/1.png")):
        pix = pymupdf.Pixmap(png.content)
        assert all(abs(a - b) <= 2 for a, b in zip(by_src[url], (pix.width, pix.height), strict=False)), url

    # Invalid index returns 404
    assert c.get(f"/review/pa/{doc_id}/crop/lab_results/99.png").status_code == 404

    # Verify from focused screen preserves ALL 3 rows intact
    form = _full_form(review_screen.screen(root, "pa", doc_id, cfg=fx.cfg))
    form["action"] = "verify"
    vr = c.post(f"/review/pa/{doc_id}", data=form, headers=POST)
    assert vr.status_code == 303
    vrec = json.loads(review_files.verified_path(root, "pa", doc_id).read_text(encoding="utf-8"))
    assert len(vrec["lab_results"]) == 3

    # Unlocatable row returns 404 and emits no broken crop <img>
    doc2_id = "cc00000000000002"
    inv.entries[doc2_id] = inventory.Entry(
        doc_id=doc2_id, root=raw_token, path="crop_test_panel.pdf", sha256=sha,
        kind="pdf", format="pdf", pages=1, page_kinds=["digital"],
    )
    (root / "private" / "inventory.json").write_text(inv.to_json(), encoding="utf-8")
    sp2 = review_files.staging_path(root, "pa", doc2_id)
    sp2.write_text(json.dumps({
        "status": "staged",
        "sha256": sha,
        "record": {
            "doc_type": "lab_report", "doc_date": "2026-10-15", "source_kind": "digital", "pages": 1,
            "lab_results": [
                {"page": 1, "analyte_raw": "ZirconiumNotPrinted", "value_raw": "99", "value_num": 99, "collected_at": "2026-10-15"},
                {"page": 1, "analyte_raw": "Glucose", "value_raw": "92", "value_num": 92, "collected_at": "2026-10-15"},
            ],
        },
        "checks": [{"table": "lab_results", "index": 0, "page": 1, "kind": "test_name_not_on_page"}],
    }, indent=2) + "\n", encoding="utf-8")
    assert c.get(f"/review/pa/{doc2_id}/crop/lab_results/0.png").status_code == 404
    r2 = c.get(f"/review/pa/{doc2_id}")
    assert r2.status_code == 200
    assert "/crop/lab_results/0.png" not in r2.text

    # Document with 0 flagged rows does NOT collapse rows
    doc3_id = "cc00000000000003"
    sp3 = review_files.staging_path(root, "pa", doc3_id)
    sp3.write_text(json.dumps({
        "status": "staged",
        "sha256": sha,
        "record": {
            "doc_type": "lab_report", "doc_date": "2026-10-15", "source_kind": "digital", "pages": 1,
            "lab_results": [
                {"page": 1, "analyte_raw": "Glucose", "value_raw": "92", "value_num": 92, "collected_at": "2026-10-15"},
            ],
        },
        "checks": [],
    }, indent=2) + "\n", encoding="utf-8")
    r3 = c.get(f"/review/pa/{doc3_id}")
    assert r3.status_code == 200
    assert "unflagged-rows" not in r3.text





def test_a_row_placed_off_a_turned_page_gets_no_picture():
    """A page stored turned gives its words where they stood before the turn, so a row can fall below the page as shown."""
    from diagnoser.pdflib import pymupdf

    row = {"analyte_raw": "Ferritin", "value_raw": "12"}
    with pymupdf.open() as doc:
        doc.new_page(width=612, height=792).insert_text((72, 740), "Ferritin 12 ng/mL")
        assert review_pages._boxes_in(doc, [("lab_results", 0, 1, row)])
        doc[0].set_rotation(90)
        assert all(y1 > y0 for _, y0, _, y1 in review_pages._boxes_in(doc, [("lab_results", 0, 1, row)]).values())
        assert review_pages._boxes_in(doc, [("lab_results", 0, 1, row)]) == {}


def test_no_picture_size_is_given_for_a_file_that_is_gone_or_changed(rfx):
    doc = _id(rfx, "letterhead")
    assert review_pages.page_sizes(rfx.cfg, doc)
    rfx.files["letterhead"].write_bytes(rfx.files["letterhead"].read_bytes() + b" ")
    assert review_pages.page_sizes(rfx.cfg, doc) == {}
    rfx.files["letterhead"].unlink()
    assert review_pages.page_sizes(rfx.cfg, doc) == {}


def test_adding_a_kind_of_row_the_paper_has_none_of_is_folded_away_but_there(rfx):
    doc = _id(rfx, "letterhead")  # lab results only
    html = _client(rfx).get(f"/review/pa/{doc}").text
    fold = html.index('<details class="sub" id="add-more">')  # closed
    assert html.index('id="add-lab_results"') < fold
    every = ["add-measurements", "add-immunizations", "add-procedures", "add-family_history",
             "add-questionnaires", "add-cultures", "add-susceptibilities"]
    assert all(fold < html.index(f'id="{a}"') for a in every)

    # A kind the paper has rows of keeps its own line, and so does one with a row typed into its boxes.
    spath = review_files.staging_path(rfx.data_root, "pa", doc)
    st = json.loads(spath.read_text(encoding="utf-8"))
    st["record"]["cultures"] = [{"page": 1, "organism": "Synthetococcus", "test": "Urine culture"}]
    spath.write_text(json.dumps(st), encoding="utf-8")
    review_form.save_draft(rfx.data_root, "pa", doc, _form(review_screen.screen(rfx.data_root, "pa", doc)) | {"measadd-0-at": "1", "measadd-0-name": "Height"})
    html = _client(rfx).get(f"/review/pa/{doc}").text
    fold = html.index('<details class="sub" id="add-more">')
    assert html.index('id="add-cultures"') < fold and '<details class="sub" id="add-measurements" open>' in html[:fold]
    assert html.count('id="add-cultures"') == 1 and html.count('id="add-measurements"') == 1
    assert fold < html.index('id="add-susceptibilities"')
