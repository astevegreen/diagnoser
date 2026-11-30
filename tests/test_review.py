"""The review screen (PLAN §6 M1 review): staged documents are verified one per screen, on the page."""

import json
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from diagnoser import inventory, review
from diagnoser.errors import UserError
from diagnoser.fixtures import DEMO_RECORDINGS, OWNER, stage_review_demo
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import build
from diagnoser.serve.app import ServeState, create_app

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
    form = {f: model["doc"][f] for f in review.DOC_FIELDS}
    for lab in model["labs"]:
        form |= {f"lab-{lab['i']}-{f}": v for f, v in lab["values"].items()}
    return form | changes


def _events(fx, profile):
    return [json.loads(line) for p in sorted((fx.data_root / "events" / profile).rglob("*.jsonl")) for line in p.read_text(encoding="utf-8").splitlines()]


# ---- the logic ---------------------------------------------------------------------


def test_the_queue_holds_each_staged_record_not_yet_verified(rfx):
    assert review.queue(rfx.data_root) == [("pa", _id(rfx, "letterhead")), ("pb", _id(rfx, "spouse"))]


def test_the_screen_marks_the_swapped_rows_and_puts_the_cursor_on_the_first(rfx):
    m = review.screen(rfx.data_root, "pa", _id(rfx, "letterhead"))
    assert (m["position"], m["total"], m["next"]) == (1, 2, ("pb", _id(rfx, "spouse")))
    assert [lab["values"]["analyte_raw"] for lab in m["labs"]] == [r["analyte"] for r in DEMO_RECORDINGS["letterhead"]["lab_results"]]
    flagged = [lab["i"] for lab in m["labs"] if lab["checks"]]
    assert 0 in flagged and 1 in flagged and m["first_check"] == 0
    assert all(" " in c for lab in m["labs"] for c in lab["checks"])  # named in words, not as codes


def test_a_draft_is_kept_and_the_screen_opens_with_it(rfx):
    doc = _id(rfx, "letterhead")
    m = review.screen(rfx.data_root, "pa", doc)
    review.save_draft(rfx.data_root, "pa", doc, _form(m, **{"lab-0-value_raw": "31", "lab-1-value_raw": "44", "lab-4-drop": "on"}))
    again = review.screen(rfx.data_root, "pa", doc)
    assert again["has_draft"] and again["labs"][0]["values"]["value_raw"] == "31" and again["labs"][4]["drop"]
    assert review.queue(rfx.data_root)[0] == ("pa", doc)  # a draft is still to verify


def test_verify_writes_the_verified_file_and_an_event_and_marks_staging_verified(rfx):
    doc = _id(rfx, "letterhead")
    m = review.screen(rfx.data_root, "pa", doc)
    ev = review.verify(rfx.data_root, "pa", doc, _form(m, **{"lab-0-value_raw": "31", "lab-1-value_raw": "44", "lab-4-drop": "on"}), "desktop",
                       now="2026-11-30T10:00:00Z")
    kept = json.loads(review.staging_path(rfx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert kept["status"] == "verified" and "review" not in kept
    rec = json.loads(review.verified_path(rfx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert (rec["revision"], rec["machine"], rec["verified_at"]) == (1, "desktop", "2026-11-30T10:00:00Z")
    assert [(r["analyte_raw"], r["value_num"]) for r in rec["lab_results"]] == [("AST", 31), ("ALT", 44), ("Alkaline phosphatase", 82), ("Creatinine", 0.98)]
    assert ev["kind"] == "document_verified" and ev["edits"] == 3  # two values and one dropped row
    assert [e for e in _events(rfx, "pa") if e["kind"] == "document_verified"] == [ev]
    assert review.queue(rfx.data_root) == [("pb", _id(rfx, "spouse"))]
    conn = sqlite3.connect(":memory:")
    build(conn, rfx.data_root)  # the verified file and the event load into the cache
    assert conn.execute("SELECT COUNT(*) FROM lab_results WHERE doc_id = ?", (doc,)).fetchone() == (4,)
    assert conn.execute("SELECT COUNT(*) FROM events WHERE kind = 'document_verified'").fetchone() == (1,)


def test_a_typed_identifier_refuses_the_verify_and_names_only_its_kind(rfx):
    doc = _id(rfx, "letterhead")
    m = review.screen(rfx.data_root, "pa", doc)
    with pytest.raises(Exception) as exc:
        review.verify(rfx.data_root, "pa", doc, _form(m, **{"lab-2-analyte_raw": f"{OWNER} phosphatase"}), "desktop")
    assert "identifier" in str(exc.value) and OWNER not in str(exc.value)
    assert review.staging_path(rfx.data_root, "pa", doc).exists() and not review.verified_path(rfx.data_root, "pa", doc).exists()
    assert not [e for e in _events(rfx, "pa") if e["kind"] == "document_verified"]


def test_a_row_with_no_test_name_must_be_named_or_dropped(rfx):
    doc = _id(rfx, "letterhead")
    m = review.screen(rfx.data_root, "pa", doc)
    with pytest.raises(Exception, match="row 3 has no test name"):
        review.verify(rfx.data_root, "pa", doc, _form(m, **{"lab-2-analyte_raw": " "}), "desktop")
    review.verify(rfx.data_root, "pa", doc, _form(m, **{"lab-2-analyte_raw": " ", "lab-2-drop": "on"}), "desktop")


def test_a_page_image_is_rendered_in_memory(rfx):
    png = review.page_png(rfx.cfg, _id(rfx, "letterhead"), 1)
    assert png.startswith(b"\x89PNG")
    with pytest.raises(Exception, match="no page 2"):
        review.page_png(rfx.cfg, _id(rfx, "letterhead"), 2)


# ---- the routes --------------------------------------------------------------------


def test_review_opens_the_first_document_and_shows_it(rfx):
    c, doc = _client(rfx), _id(rfx, "letterhead")
    r = c.get("/review")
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
    form = _form(review.screen(rfx.data_root, "pa", doc), **{"lab-0-value_raw": "31", "lab-1-value_raw": "44"})
    r = c.post(f"/review/pa/{doc}", data=form | {"action": "draft"}, headers=POST)
    assert r.headers["location"] == f"/review/pa/{doc}?msg=draft"
    assert "Draft saved" in c.get(r.headers["location"]).text
    r = c.post(f"/review/pa/{doc}", data=form | {"action": "verify"}, headers=POST)
    assert r.headers["location"] == "/review?msg=verified"
    assert c.get("/review?msg=verified").headers["location"] == f"/review/pb/{_id(rfx, 'spouse')}?msg=verified"
    assert review.verified_path(rfx.data_root, "pa", doc).exists()


def test_a_refused_verify_shows_the_reason_on_the_screen_and_keeps_the_typing(rfx):
    c, doc = _client(rfx), _id(rfx, "letterhead")
    form = _form(review.screen(rfx.data_root, "pa", doc), **{"lab-2-analyte_raw": "", "lab-0-value_raw": "31"})
    r = c.post(f"/review/pa/{doc}", data=form | {"action": "verify"}, headers=POST)
    assert r.status_code == 422 and "row 3 has no test name" in r.text and 'value="31"' in r.text
    assert c.get(f"/review/pa/{doc}?error=Zqxv+Wombat").text.count("Wombat") == 0  # nothing from the URL is shown


def test_review_writes_need_the_right_origin(rfx):
    c, doc = _client(rfx), _id(rfx, "letterhead")
    r = c.post(f"/review/pa/{doc}", data={"action": "verify"}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403 and review.staging_path(rfx.data_root, "pa", doc).exists()


def test_odd_paths_go_back_to_the_queue(rfx):
    c = _client(rfx)
    assert c.get("/review/pa/not-a-doc").headers["location"] == "/review"
    assert c.get("/review/pa/" + "0" * 16).headers["location"] == "/review"
    assert c.get("/review/pa/" + "0" * 16 + "/page/1.png").status_code == 404


def test_with_nothing_staged_the_review_says_so(fx):
    r = _client(fx).get("/review")
    assert r.status_code == 200 and "Nothing is waiting" in r.text


def test_the_home_page_counts_the_documents_waiting(rfx):
    assert "2 staged document(s) wait" in _client(rfx).get("/").text


def test_a_re_extraction_sets_an_old_draft_aside(rfx):
    doc = _id(rfx, "letterhead")
    review.save_draft(rfx.data_root, "pa", doc, _form(review.screen(rfx.data_root, "pa", doc), **{"lab-0-value_raw": "999"}))
    path = review.staging_path(rfx.data_root, "pa", doc)
    staging = json.loads(path.read_text(encoding="utf-8"))
    staging["record"]["lab_results"][0]["value_raw"] = "31"  # a new reading, as `extract` would stage it
    path.write_text(json.dumps(staging), encoding="utf-8")
    m = review.screen(rfx.data_root, "pa", doc)
    assert not m["has_draft"] and m["labs"][0]["values"]["value_raw"] == "31"


def test_a_verified_document_cannot_be_opened_or_verified_again_without_reopening(rfx):
    doc = _id(rfx, "letterhead")
    form = _form(review.screen(rfx.data_root, "pa", doc))
    review.verify(rfx.data_root, "pa", doc, form, "desktop")
    with pytest.raises(Exception, match="already verified"):
        review.screen(rfx.data_root, "pa", doc)
    with pytest.raises(Exception, match="already verified"):
        review.verify(rfx.data_root, "pa", doc, form, "desktop")
    assert _client(rfx).get(f"/review/pa/{doc}").headers["location"] == "/review"


@pytest.mark.parametrize("change", [{"doc_date": "14/03/2025"}, {"lab-0-collected_at": "March 14"}])
def test_dates_must_be_year_month_day(rfx, change):
    doc = _id(rfx, "letterhead")
    with pytest.raises(Exception, match="YYYY-MM-DD"):
        review.verify(rfx.data_root, "pa", doc, _form(review.screen(rfx.data_root, "pa", doc), **change), "desktop")


def test_no_verified_file_is_left_without_its_event(rfx, monkeypatch):
    doc = _id(rfx, "letterhead")

    def full_disk(*args):
        raise OSError("disk full")

    monkeypatch.setattr(review, "append_event", full_disk)
    with pytest.raises(OSError):
        review.verify(rfx.data_root, "pa", doc, _form(review.screen(rfx.data_root, "pa", doc)), "desktop")
    assert not review.verified_path(rfx.data_root, "pa", doc).exists() and review.queue(rfx.data_root)[0] == ("pa", doc)


def test_a_badly_named_staging_file_stays_out_of_the_queue(rfx):
    (rfx.data_root / "staging" / "pa" / "not-a-doc.json").write_text(json.dumps({"record": {}}), encoding="utf-8")
    assert all(d != "not-a-doc" for _, d in review.queue(rfx.data_root))


def test_a_page_image_is_served_only_for_a_staged_document(rfx):
    c = _client(rfx)
    assert c.get(f"/review/pb/{_id(rfx, 'letterhead')}/page/1.png").status_code == 404  # another profile's folder


# ---- every table on the screen (PLAN §6 M1.3 "every field is confirmed") -------------

OTHERS = {
    "conditions": [{"label": "Hypothyroidism", "icd10": "E03.9", "status": "active", "page": 1}],
    "allergies": [{"substance": "Penicillin", "rxcui": "7980", "reaction": "rash", "basis": "clinician", "page": 1}],
    "imaging_studies": [{"page": 1, "modality": "Ultrasound", "region": "thyroid", "impression": "No nodules."}],
    "notes": [{"page": 1, "section": "Comment", "text": "Fasting sample."}, {"page": 1, "text": "Lab copy."}],
    "follow_ups": [{"page": 1, "text": "Repeat TSH in six weeks.", "due_by": "2025-04-25", "status": "open"}],
    "med_mentions": [{"page": 1, "name_raw": "Levothyroxine 50 mcg", "dose_raw": "50 mcg", "sig_raw": "once daily", "context": "med_list"}],
}


@pytest.fixture
def ofx(rfx):
    """The letterhead panel staged with one or two rows in every other table."""
    path = review.staging_path(rfx.data_root, "pa", _id(rfx, "letterhead"))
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
    m = review.screen(ofx.data_root, "pa", _id(ofx, "letterhead"))
    groups = {g["table"]: g for g in m["others"]}
    assert list(groups) == list(review.OTHER_TABLES)
    assert groups["conditions"]["rows"][0]["values"] == {"label": "Hypothyroidism", "icd10": "E03.9", "status": "active", "onset": ""}
    assert len(groups["notes"]["rows"]) == 2 and groups["follow_ups"]["rows"][0]["checks"] == ["the test name isn't on the page"]
    r = _client(ofx).get(f"/review/pa/{_id(ofx, 'letterhead')}")
    assert r.status_code == 200 and "<script" not in r.text and "Also read" not in r.text
    for name in ("cond-0-label", "allergy-0-basis", "img-0-impression", "note-1-text", "fu-0-due_by", "fu-0-drop", "med-0-name_raw", "med-0-context"):
        assert f'name="{name}"' in r.text
    assert "<textarea" in r.text and "Repeat TSH in six weeks." in r.text


def test_verify_keeps_the_edits_and_drops_in_every_table(ofx):
    doc = _id(ofx, "letterhead")
    m = review.screen(ofx.data_root, "pa", doc)
    form = _full_form(m, **{"cond-0-status": "resolved", "allergy-0-reaction": "hives", "note-1-drop": "on", "fu-0-due_by": "2025-05-02"})
    ev = review.verify(ofx.data_root, "pa", doc, form, "desktop", now="2026-11-30T10:00:00Z")
    rec = json.loads(review.verified_path(ofx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert rec["conditions"] == [{"label": "Hypothyroidism", "icd10": "E03.9", "status": "resolved", "page": 1}]
    assert rec["allergies"][0]["reaction"] == "hives" and rec["allergies"][0]["page"] == 1
    assert [n["text"] for n in rec["notes"]] == ["Fasting sample."]
    assert rec["follow_ups"] == [{"page": 1, "text": "Repeat TSH in six weeks.", "due_by": "2025-05-02", "status": "open"}]
    assert rec["allergies"][0]["rxcui"] == "7980"  # columns the owner does not type are kept
    assert rec["imaging_studies"] == OTHERS["imaging_studies"]
    assert ev["edits"] == 4  # three fields and one dropped row, counted, never quoted


def test_dropping_every_row_of_a_table_leaves_it_out(ofx):
    doc = _id(ofx, "letterhead")
    m = review.screen(ofx.data_root, "pa", doc)
    review.verify(ofx.data_root, "pa", doc, _full_form(m, **{"img-0-drop": "on"}), "desktop")
    assert "imaging_studies" not in json.loads(review.verified_path(ofx.data_root, "pa", doc).read_text(encoding="utf-8"))


@pytest.mark.parametrize("change, words", [
    ({"cond-0-label": " "}, "conditions row 1 has no condition"),
    ({"allergy-0-substance": ""}, "allergies row 1 has no substance"),
    ({"note-0-text": ""}, "notes row 1 has no text"),
    ({"img-0-modality": "", "img-0-region": "", "img-0-impression": ""}, "imaging studies row 1 is empty"),
    ({"fu-0-due_by": "25/04/2025"}, "the due date isn't YYYY-MM-DD"),
    ({"allergy-0-basis": "doctor"}, "the basis is test, clinician or self"),
])
def test_a_row_that_breaks_its_table_rules_is_refused(ofx, change, words):
    doc = _id(ofx, "letterhead")
    m = review.screen(ofx.data_root, "pa", doc)
    with pytest.raises(UserError, match=words):
        review.verify(ofx.data_root, "pa", doc, _full_form(m, **change), "desktop")
    assert not review.verified_path(ofx.data_root, "pa", doc).exists()


def test_a_draft_keeps_the_other_tables_too(ofx):
    doc = _id(ofx, "letterhead")
    m = review.screen(ofx.data_root, "pa", doc)
    review.save_draft(ofx.data_root, "pa", doc, _full_form(m, **{"cond-0-onset": "2019", "note-0-drop": "on", "zz-0-text": "x"}))
    again = {g["table"]: g for g in review.screen(ofx.data_root, "pa", doc)["others"]}
    assert again["conditions"]["rows"][0]["values"]["onset"] == "2019" and again["notes"]["rows"][0]["drop"]
    saved = json.loads(review.staging_path(ofx.data_root, "pa", doc).read_text(encoding="utf-8"))["review"]["draft"]
    assert "zz-0-text" not in saved


def test_an_odd_basis_from_the_reading_stays_visible_until_fixed(ofx):
    path = review.staging_path(ofx.data_root, "pa", _id(ofx, "letterhead"))
    staging = json.loads(path.read_text(encoding="utf-8"))
    staging["record"]["allergies"][0]["basis"] = "doctor"
    path.write_text(json.dumps(staging), encoding="utf-8")
    r = _client(ofx).get(f"/review/pa/{_id(ofx, 'letterhead')}")
    assert '<option value="doctor" selected>' in r.text


def test_a_check_on_another_table_is_counted_and_gets_the_cursor(ofx):
    path = review.staging_path(ofx.data_root, "pa", _id(ofx, "letterhead"))
    staging = json.loads(path.read_text(encoding="utf-8"))
    staging["checks"] = [c for c in staging["checks"] if c["table"] != "lab_results"]
    path.write_text(json.dumps(staging), encoding="utf-8")
    m = review.screen(ofx.data_root, "pa", _id(ofx, "letterhead"))
    assert (m["flagged"], m["focus"], m["first_check"]) == (1, "fu-0-text", None)
    r = _client(ofx).get(f"/review/pa/{_id(ofx, 'letterhead')}")
    assert "1 row(s) need a look" in r.text and r.text.count("autofocus") == 1
    assert re.search(r'<textarea name="fu-0-text" rows="3" autofocus>', r.text)


# ---- reopening a verified document for a correction (PLAN §4.4: one verified file, revisions kept) ----


def _verified(fx, doc, profile="pa"):
    return json.loads(review.verified_path(fx.data_root, profile, doc).read_text(encoding="utf-8"))


def _staging(fx, doc, profile="pa"):
    return json.loads(review.staging_path(fx.data_root, profile, doc).read_text(encoding="utf-8"))


@pytest.fixture
def vfx(rfx):
    """The letterhead panel verified as revision 1, with the swapped values corrected."""
    doc = _id(rfx, "letterhead")
    m = review.screen(rfx.data_root, "pa", doc)
    review.verify(rfx.data_root, "pa", doc, _form(m, **{"lab-0-value_raw": "31", "lab-1-value_raw": "44"}), "desktop",
                  now="2026-11-30T10:00:00Z")
    return rfx


def test_reopen_prefills_the_verified_values_and_keeps_revision_1(vfx):
    doc = _id(vfx, "letterhead")
    before = review.verified_path(vfx.data_root, "pa", doc).read_text(encoding="utf-8")
    ev = review.reopen(vfx.data_root, "pa", doc, "laptop", now="2026-12-01T09:00:00Z")
    assert (ev["kind"], ev["revision"]) == ("document_reopened", 1)
    st = _staging(vfx, doc)
    assert st["status"] == "reopened" and st["revisions"] == [json.loads(before)] and st["checks"] == []
    assert review.verified_path(vfx.data_root, "pa", doc).read_text(encoding="utf-8") == before  # the cache keeps revision 1
    assert ("pa", doc) in review.queue(vfx.data_root)
    m = review.screen(vfx.data_root, "pa", doc)
    assert [lab["values"]["value_raw"] for lab in m["labs"]][:2] == ["31", "44"] and m["reopened"]["from_revision"] == 1
    assert m["flagged"] == 0  # the first reading's highlights named its own rows
    assert "document_reopened" in [e["kind"] for e in _events(vfx, "pa")]


def test_verify_after_reopen_writes_revision_2_and_a_revised_event(vfx):
    doc = _id(vfx, "letterhead")
    r1 = _verified(vfx, doc)
    review.reopen(vfx.data_root, "pa", doc, "laptop")
    m = review.screen(vfx.data_root, "pa", doc)
    ev = review.verify(vfx.data_root, "pa", doc, _form(m, **{"lab-2-value_raw": "83"}), "laptop", now="2026-12-01T10:00:00Z")
    assert (ev["kind"], ev["revision"], ev["edits"]) == ("document_revised", 2, 1)
    r2 = _verified(vfx, doc)
    assert (r2["revision"], r2["machine"], r2["verified_at"]) == (2, "laptop", "2026-12-01T10:00:00Z")
    assert r2["lab_results"][2]["value_raw"] == "83" and r2["lab_results"][0]["value_raw"] == "31"
    st = _staging(vfx, doc)
    assert st["status"] == "verified" and st["revisions"] == [r1] and "reopened" not in st
    assert ("pa", doc) not in review.queue(vfx.data_root)


def test_a_second_correction_keeps_both_earlier_revisions(vfx):
    doc = _id(vfx, "letterhead")
    for value in ("83", "84"):
        review.reopen(vfx.data_root, "pa", doc, "desktop")
        review.verify(vfx.data_root, "pa", doc, _form(review.screen(vfx.data_root, "pa", doc), **{"lab-2-value_raw": value}), "desktop")
    assert _verified(vfx, doc)["revision"] == 3
    assert [r["revision"] for r in _staging(vfx, doc)["revisions"]] == [1, 2]


def test_rebuild_reads_the_new_revision(vfx):
    doc = _id(vfx, "letterhead")
    review.reopen(vfx.data_root, "pa", doc, "desktop")
    review.verify(vfx.data_root, "pa", doc, _form(review.screen(vfx.data_root, "pa", doc), **{"lab-2-value_raw": "83"}), "desktop")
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
    review.reopen(rfx.data_root, "pa", doc, "desktop")
    m = review.screen(rfx.data_root, "pa", doc)
    assert m["labs"][0]["values"]["analyte_raw"] == "TSH"
    review.verify(rfx.data_root, "pa", doc, _form(m), "desktop")
    assert _verified(rfx, doc)["revision"] == 2


def test_only_a_verified_document_can_be_reopened_and_only_once_at_a_time(vfx):
    with pytest.raises(UserError, match="isn't verified"):
        review.reopen(vfx.data_root, "pb", _id(vfx, "spouse"), "desktop")  # staged, not verified
    with pytest.raises(UserError, match="isn't verified"):
        review.reopen(vfx.data_root, "pb", _id(vfx, "letterhead"), "desktop")  # another profile's
    doc = _id(vfx, "letterhead")
    review.reopen(vfx.data_root, "pa", doc, "desktop")
    with pytest.raises(UserError, match="already open"):
        review.reopen(vfx.data_root, "pa", doc, "desktop")


def test_a_correction_refuses_when_another_machine_verified_meanwhile(vfx):
    doc = _id(vfx, "letterhead")
    review.reopen(vfx.data_root, "pa", doc, "desktop")
    other = _verified(vfx, doc) | {"revision": 2, "machine": "laptop"}
    review.verified_path(vfx.data_root, "pa", doc).write_text(json.dumps(other), encoding="utf-8")
    with pytest.raises(UserError, match="verified again elsewhere"):
        review.verify(vfx.data_root, "pa", doc, _form(review.screen(vfx.data_root, "pa", doc)), "desktop")
    assert _verified(vfx, doc)["machine"] == "laptop"


def test_a_failed_event_write_puts_the_earlier_revision_back(vfx, monkeypatch):
    doc = _id(vfx, "letterhead")
    before = review.verified_path(vfx.data_root, "pa", doc).read_text(encoding="utf-8")
    review.reopen(vfx.data_root, "pa", doc, "desktop")
    m = review.screen(vfx.data_root, "pa", doc)

    def full_disk(*args):
        raise OSError("disk full")

    monkeypatch.setattr(review, "append_event", full_disk)
    with pytest.raises(OSError):
        review.verify(vfx.data_root, "pa", doc, _form(m, **{"lab-2-value_raw": "83"}), "desktop")
    assert review.verified_path(vfx.data_root, "pa", doc).read_text(encoding="utf-8") == before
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
    done = c.post(f"/review/pa/{doc}", data=_form(review.screen(vfx.data_root, "pa", doc)) | {"action": "verify"}, headers=POST)
    assert done.headers["location"].endswith("msg=revised")
    bad = c.post(f"/review/pb/{_id(vfx, 'spouse')}/reopen", headers=POST)
    assert bad.headers["location"] == "/trends?profile=pb&msg=noreopen"


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", "7"])
def test_an_unreadable_staging_file_refuses_a_reopen(vfx, text):
    doc = _id(vfx, "letterhead")
    review.staging_path(vfx.data_root, "pa", doc).write_text(text, encoding="utf-8")
    with pytest.raises(UserError, match="can't be read"):
        review.reopen(vfx.data_root, "pa", doc, "desktop")


def test_revisions_that_are_not_a_list_are_replaced(vfx):
    doc = _id(vfx, "letterhead")
    path = review.staging_path(vfx.data_root, "pa", doc)
    path.write_text(json.dumps(_staging(vfx, doc) | {"revisions": 5}), encoding="utf-8")
    review.reopen(vfx.data_root, "pa", doc, "desktop")
    assert [r["revision"] for r in _staging(vfx, doc)["revisions"]] == [1]


def test_a_failed_event_write_leaves_the_document_closed(vfx, monkeypatch):
    doc = _id(vfx, "letterhead")
    before = review.staging_path(vfx.data_root, "pa", doc).read_text(encoding="utf-8")

    def full_disk(*args):
        raise OSError("disk full")

    monkeypatch.setattr(review, "append_event", full_disk)
    with pytest.raises(OSError):
        review.reopen(vfx.data_root, "pa", doc, "desktop")
    assert review.staging_path(vfx.data_root, "pa", doc).read_text(encoding="utf-8") == before
    assert ("pa", doc) not in review.queue(vfx.data_root)


@pytest.mark.parametrize("mark", [None, "x", {"from_revision": "1"}])
def test_a_broken_reopen_mark_refuses_the_verify(vfx, mark):
    doc = _id(vfx, "letterhead")
    review.reopen(vfx.data_root, "pa", doc, "desktop")
    path = review.staging_path(vfx.data_root, "pa", doc)
    path.write_text(json.dumps(_staging(vfx, doc) | {"reopened": mark}), encoding="utf-8")
    with pytest.raises(UserError, match="reopen it again"):
        review.verify(vfx.data_root, "pa", doc, _form(review.screen(vfx.data_root, "pa", doc)), "desktop")
    assert _verified(vfx, doc)["revision"] == 1


def test_a_medication_row_is_edited_verified_and_reaches_the_cache(ofx):
    doc = _id(ofx, "letterhead")
    m = review.screen(ofx.data_root, "pa", doc)
    form = _full_form(m, **{"med-0-sig_raw": "once daily before breakfast", "med-0-context": "started"})
    review.verify(ofx.data_root, "pa", doc, form, "desktop", now="2026-11-30T10:00:00Z")
    rec = json.loads(review.verified_path(ofx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert rec["med_mentions"] == [{"page": 1, "name_raw": "Levothyroxine 50 mcg", "dose_raw": "50 mcg",
                                    "sig_raw": "once daily before breakfast", "context": "started"}]
    conn = sqlite3.connect(":memory:")
    build(conn, ofx.data_root)
    assert conn.execute("SELECT name_raw, context, doc_id FROM record_med_mentions WHERE doc_id = ?", (doc,)).fetchall() == [
        ("Levothyroxine 50 mcg", "started", doc)]


@pytest.mark.parametrize("change, reason", [({"med-0-context": "rumour"}, "where named is"), ({"med-0-name_raw": ""}, "no medication")])
def test_a_bad_medication_row_is_refused(ofx, change, reason):
    doc = _id(ofx, "letterhead")
    form = _full_form(review.screen(ofx.data_root, "pa", doc), **change)
    with pytest.raises(UserError, match=reason):
        review.verify(ofx.data_root, "pa", doc, form, "desktop", now="2026-11-30T10:00:00Z")
