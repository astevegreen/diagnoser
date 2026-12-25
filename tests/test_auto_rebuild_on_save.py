"""Auto-rebuild SQLite cache after saves on Review, Medications, and Issues (R3)."""

from __future__ import annotations

import re
import sqlite3
from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import fixtures, inventory, issues, medications, rebuild, reconcile, review
from diagnoser.errors import UserError
from diagnoser.fixtures import stage_review_demo
from diagnoser.inventory import sha256_file
from diagnoser.serve.app import CSP, MESSAGES, SCRIPT_CSP, ServeState, create_app

PORT = 8779
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def _client(fx, mode: str = "fixtures"):
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    if mode == "real":
        r = client.get("/_auth", params={"t": state.new_token()})
        assert r.status_code == 302
    return state, client


def _review_fx(fx):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    return fx


def _doc_id(fx, key: str) -> str:
    return sha256_file(fx.files[key])[:16]


def _review_form(model, **changes):
    form = {"drawn_from": model["drawn_from"]} | {f: model["doc"][f] for f in review.DOC_FIELDS}
    for lab in model["labs"]:
        form |= {f"lab-{lab['i']}-{f}": v for f, v in lab["values"].items()}
    return form | changes


def _query_one(db_path, sql, params=()):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql, params).fetchone()
    finally:
        conn.close()


def test_review_verify_auto_rebuilds_and_draft_does_not(fx, monkeypatch):
    rfx = _review_fx(fx)
    if rfx.ctx.cache_db.exists():
        rfx.ctx.cache_db.unlink()
    _, c = _client(rfx)
    doc1 = _doc_id(rfx, "letterhead")
    doc2 = _doc_id(rfx, "spouse")
    form = _review_form(review.screen(rfx.data_root, "pa", doc1))

    # Draft save must NOT run rebuild
    calls = []
    real_rebuild = rebuild.run_rebuild

    def spy_rebuild(ctx, cfg):
        calls.append(True)
        return real_rebuild(ctx, cfg)

    monkeypatch.setattr(rebuild, "run_rebuild", spy_rebuild)

    r_draft = c.post(f"/review/pa/{doc1}", data=form | {"action": "draft"}, headers=POST)
    assert r_draft.status_code == 303
    assert r_draft.headers["location"] == f"/review/pa/{doc1}?msg=draft"
    assert calls == []
    assert not rfx.ctx.cache_db.exists()
    assert "Database refreshed." not in c.get(r_draft.headers["location"]).text

    # Verify save runs rebuild automatically and redirects -> /review/next?msg=verified -> /review/pb/{doc2}?msg=verified
    r_verify = c.post(f"/review/pa/{doc1}", data=form | {"action": "verify"}, headers=POST)
    assert r_verify.status_code == 303
    assert r_verify.headers["location"] == "/review/next?msg=verified"
    assert calls == [True]
    assert rfx.ctx.cache_db.exists()
    assert _query_one(rfx.ctx.cache_db, "SELECT status FROM documents WHERE doc_id = ?", (doc1,)) == ("verified",)

    # Intermediate redirect GET /review/next?msg=verified must NOT pop rebuild_notice
    r_next = c.get(r_verify.headers["location"])
    assert r_next.status_code == 303
    assert r_next.headers["location"] == f"/review/pb/{doc2}?msg=verified"

    # Rendered review.html receives the banner and pops it
    page = c.get(r_next.headers["location"])
    assert page.status_code == 200
    assert page.headers["content-security-policy"] == CSP
    assert "<script" not in page.text
    assert '<p class="banner ok" role="status">Database refreshed.</p>' in page.text

    # Subsequent GET has popped the notice
    page2 = c.get(f"/review/pb/{doc2}")
    assert "Database refreshed." not in page2.text


def test_review_last_doc_verify_shows_rebuild_notice_on_review_done(fx, monkeypatch):
    rfx = _review_fx(fx)
    _, c = _client(rfx)
    doc1 = _doc_id(rfx, "letterhead")
    doc2 = _doc_id(rfx, "spouse")

    review.verify(rfx.data_root, "pa", doc1, _review_form(review.screen(rfx.data_root, "pa", doc1)), "desktop")
    form2 = _review_form(review.screen(rfx.data_root, "pb", doc2))
    monkeypatch.setattr(reconcile, "open_rows", lambda *a: [])  # it names a medicine, which would be asked about first
    r = c.post(f"/review/pb/{doc2}", data=form2 | {"action": "verify"}, headers=POST)
    assert r.status_code == 303
    assert r.headers["location"] == "/review?msg=verified"

    done = c.get(r.headers["location"])
    assert done.status_code == 200
    assert "Nothing is waiting" in done.text
    assert '<p class="banner ok" role="status">Database refreshed.</p>' in done.text
    assert _query_one(rfx.ctx.cache_db, "SELECT status FROM documents WHERE doc_id = ?", (doc2,)) == ("verified",)

    # Popped on first render
    assert "Database refreshed." not in c.get("/review").text


def test_medications_save_auto_rebuilds_cache_and_pops_banner(fx):
    if fx.ctx.cache_db.exists():
        fx.ctx.cache_db.unlink()
    _, c = _client(fx)

    r = c.post(
        "/medications/pa",
        data={"action": "add", "name": "Examplestatin", "item_kind": "rx", "date": "2026-01-05", "dose_amount": "20", "dose_unit": "mg"},
        headers=POST,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/medications?profile=pa&msg=med_added"
    assert fx.ctx.cache_db.exists()
    assert _query_one(fx.ctx.cache_db, "SELECT name_entered FROM regimen_items") == ("Examplestatin",)
    assert _query_one(fx.ctx.cache_db, "SELECT dose_amount, dose_unit FROM regimen_periods") == (20.0, "mg")

    page = c.get(r.headers["location"])
    assert page.status_code == 200
    assert page.headers["content-security-policy"] == SCRIPT_CSP
    scripts = re.findall(r"<script\b[^>]*>.*?</script>", page.text, re.I | re.S)
    assert len(scripts) == 1 and 'src="/static/enhance.js"' in scripts[0]
    assert '<p class="banner ok" role="status">Database refreshed.</p>' in page.text
    assert "Database refreshed." not in c.get("/medications?profile=pa").text


def test_medications_page_opens_at_the_top(fx):
    """No autofocus: it scrolled every visit down past the current list to the add form (Alt+N still reaches it)."""
    _, c = _client(fx)
    page = c.get("/medications?profile=pa").text
    assert "autofocus" not in page and 'id="add-name"' in page and 'accesskey="n"' in page


def test_issues_save_auto_rebuilds_on_change_and_skips_on_unchanged(fx, monkeypatch):
    if fx.ctx.cache_db.exists():
        fx.ctx.cache_db.unlink()
    _, c = _client(fx)

    r = c.post(
        "/issues/pa",
        data={"action": "create", "title": "Left zindle pain", "body_site": "left zindle", "onset": "2026-01"},
        headers=POST,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/issues?profile=pa&msg=issue_created"
    iid = _query_one(fx.ctx.cache_db, "SELECT issue_id FROM issues WHERE title = 'Left zindle pain'")[0]
    assert '<p class="banner ok" role="status">Database refreshed.</p>' in c.get(r.headers["location"]).text

    r_chk = c.post(
        "/issues/pa",
        data={"action": "checkin", "issue_id": iid, "severity": "5", "character": "dull ache"},
        headers=POST,
    )
    assert r_chk.status_code == 303
    assert _query_one(fx.ctx.cache_db, "SELECT severity_0_10, character FROM issue_checkins WHERE issue_id = ?", (iid,)) == (5, "dull ache")
    assert '<p class="banner ok" role="status">Database refreshed.</p>' in c.get(r_chk.headers["location"]).text

    # Unchanged update must skip rebuild cleanly
    calls = []
    monkeypatch.setattr(rebuild, "run_rebuild", lambda ctx, cfg: calls.append(True))
    r_same = c.post(
        "/issues/pa",
        data={"action": "update", "issue_id": iid, "title": "Left zindle pain", "body_site": "left zindle", "onset": "2026-01"},
        headers=POST,
    )
    assert r_same.status_code == 303
    assert r_same.headers["location"] == "/issues?profile=pa&msg=unchanged"
    assert calls == []
    assert "Database refreshed." not in c.get(r_same.headers["location"]).text


def test_auto_rebuild_skips_cleanly_when_run_lock_is_busy(fx):
    if fx.ctx.cache_db.exists():
        fx.ctx.cache_db.unlink()
    state, c = _client(fx)

    assert state.run_lock.acquire(blocking=False)
    try:
        r = c.post(
            "/medications/pa",
            data={"action": "add", "name": "Examplestatin", "item_kind": "rx", "date": "2026-01-05", "dose_amount": "20"},
            headers=POST,
        )
    finally:
        state.run_lock.release()

    assert r.status_code == 303
    assert r.headers["location"] == "/medications?profile=pa&msg=med_added"
    # Save still succeeded on disk, while SQLite was untouched
    assert any(i["name_entered"] == "Examplestatin" for i in medications.load(fx.data_root, "pa").items.values())
    assert not fx.ctx.cache_db.exists()

    page = c.get(r.headers["location"]).text
    assert '<p class="banner warn" role="status">' in page
    assert "another setup task is running" in page
    assert "Update database on Setup" in page


def test_review_verify_with_busy_lock_preserves_warn_banner_across_redirect(fx):
    rfx = _review_fx(fx)
    if rfx.ctx.cache_db.exists():
        rfx.ctx.cache_db.unlink()
    state, c = _client(rfx)
    doc1 = _doc_id(rfx, "letterhead")
    doc2 = _doc_id(rfx, "spouse")
    form = _review_form(review.screen(rfx.data_root, "pa", doc1))

    assert state.run_lock.acquire(blocking=False)
    try:
        r = c.post(f"/review/pa/{doc1}", data=form | {"action": "verify"}, headers=POST)
    finally:
        state.run_lock.release()

    assert r.status_code == 303
    assert r.headers["location"] == "/review/next?msg=verified"
    assert review.verified_path(rfx.data_root, "pa", doc1).exists()
    assert not rfx.ctx.cache_db.exists()

    r_next = c.get(r.headers["location"])
    assert r_next.status_code == 303
    page = c.get(r_next.headers["location"]).text
    assert '<p class="banner warn" role="status">' in page
    assert "another setup task is running" in page


def test_auto_rebuild_handles_gate_refused_without_rolling_back_save(portable_fx, bitlocker):
    if portable_fx.ctx.cache_db.exists():
        portable_fx.ctx.cache_db.unlink()
    bitlocker(2)  # BitLocker off on portable machine -> GateRefused
    _, c = _client(portable_fx)

    r = c.post("/issues/pa", data={"action": "create", "title": "Right zindle pain"}, headers=POST)
    assert r.status_code == 303
    assert r.headers["location"] == "/issues?profile=pa&msg=issue_created"

    # Issue event was saved and never rolled back
    assert any(i["title"] == "Right zindle pain" for i in issues.load(portable_fx.data_root, "pa").issues.values())
    assert not portable_fx.ctx.cache_db.exists()

    page = c.get(r.headers["location"])
    assert page.status_code == 200
    assert '<p class="banner warn" role="status">' in page.text
    assert "BitLocker" in page.text


@pytest.mark.parametrize(
    "exc_factory, expected_fragment, should_log",
    [
        (lambda p: UserError(f"bad file {p} for {fixtures.OWNER}"), "database refresh failed", False),
        (lambda p: PermissionError(13, "locked", p), "couldn't be refreshed right now", True),
        (lambda p: sqlite3.DatabaseError(f"corrupt {p}"), "couldn't be refreshed right now", True),
        (lambda p: RuntimeError(f"boom {p} {fixtures.OWNER}"), "couldn't finish", True),
    ],
)
def test_auto_rebuild_handles_failures_safely_without_leaking_paths_or_failing_save(
    fx, monkeypatch, exc_factory, expected_fragment, should_log
):
    if fx.ctx.cache_db.exists():
        fx.ctx.cache_db.unlink()
    _, c = _client(fx)
    secret_path = str(fx.data_root / "private" / "secret_cache.sqlite")

    def boom(ctx, cfg):
        raise exc_factory(secret_path)

    monkeypatch.setattr(rebuild, "run_rebuild", boom)

    r = c.post(
        "/medications/pa",
        data={"action": "add", "name": "Examplestatin", "item_kind": "rx", "date": "2026-01-05", "dose_amount": "10"},
        headers=POST,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/medications?profile=pa&msg=med_added"
    assert any(i["name_entered"] == "Examplestatin" for i in medications.load(fx.data_root, "pa").items.values())

    page = c.get(r.headers["location"])
    assert page.status_code == 200
    body = unescape(page.text)
    main = body.split("<main", 1)[1]
    assert '<p class="banner warn" role="status">' in page.text
    assert expected_fragment in body
    assert secret_path not in body
    assert fixtures.OWNER not in main
    if should_log:
        assert "secret_cache.sqlite" not in body

    logs = list(fx.ctx.logs_dir.glob("error-*.log"))
    assert bool(logs) is should_log


def test_messages_revised_and_rec_linked_do_not_require_manual_rebuild():
    assert MESSAGES["revised"] == ("ok", "Saved as a new revision; the earlier one is kept.")
    assert MESSAGES["rec_linked"] == ("ok", "Linked: that name now counts as this item.")
