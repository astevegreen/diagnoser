"""The review screen (PLAN §6 M1 review): staged documents are verified one per screen, on the page."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from diagnoser import inventory, review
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
    assert kept["status"] == "verified" and "med_mentions" in kept and "review" not in kept  # kept for M2a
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


def test_a_verified_document_cannot_be_reopened_or_verified_again(rfx):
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
