"""Tests for PR 4: review queue list, dismiss action, safe Markdown viewer, and progress indicator."""

from __future__ import annotations

import json
import sqlite3
from html import unescape
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from diagnoser import extract, inventory, keystore, rebuild, review, setup_page
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER, stage_review_demo
from diagnoser.inventory import sha256_file
from diagnoser.markdown_view import render_markdown
from diagnoser.scrub import Scrubber
from diagnoser.serve.app import CSP, ServeState, create_app
from diagnoser.transcribe import FakeTranscriber

PORT = 8781
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def _client(fx, mode: str = "fixtures"):
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    return state, TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)


def _stage_custom(fx, profile: str, doc_id: str, record: dict, *, status: str = "staged", checks=None, extra=None):
    path = review.staging_path(fx.data_root, profile, doc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "doc_id": doc_id,
        "profile": profile,
        "sha256": doc_id * 4,
        "status": status,
        "record": {"doc_id": doc_id, **record},
        "checks": checks or [],
        **(extra or {}),
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def _write_verified(fx, profile: str, doc_id: str, record: dict | None = None):
    path = review.verified_path(fx.data_root, profile, doc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "doc_id": doc_id,
        "source_kind": "digital",
        "doc_type": "lab_report",
        "doc_date": "2025-03-14",
        "pages": 1,
        "revision": 1,
        "machine": "desktop",
        "verified_at": "2026-01-01T00:00:00Z",
    } | (record or {})
    path.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return path


def _query_one(db_path, sql, params=()):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql, params).fetchone()
    finally:
        conn.close()


# ---- queue sorting, metadata, and duplicate detection -----------------------------------------


def test_queue_sorts_newest_iso_first_then_non_iso_then_empty_with_tiebreak(fx):
    _stage_custom(fx, "pb", "1111111111111111", {"source_kind": "digital", "doc_type": "lab_report", "doc_date": ""})
    _stage_custom(fx, "pa", "2222222222222222", {"source_kind": "digital", "doc_type": "lab_report", "doc_date": ""})
    _stage_custom(fx, "pa", "3333333333333333", {"source_kind": "digital", "doc_type": "lab_report", "doc_date": "March 2025"})
    _stage_custom(fx, "pa", "4444444444444444", {"source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-03-14"})
    _stage_custom(fx, "pb", "5555555555555555", {"source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-03-14"})
    _stage_custom(fx, "pa", "6666666666666666", {"source_kind": "digital", "doc_type": "lab_report", "doc_date": "2026-02-01"})
    _stage_custom(fx, "pa", "7777777777777777", {"source_kind": "digital", "doc_type": "lab_report", "doc_date": "2026-05-01"}, status="skipped")
    _stage_custom(fx, "pa", "8888888888888888", {"source_kind": "digital", "doc_type": "lab_report", "doc_date": "2026-06-01"}, status="verified")

    assert review.queue(fx.data_root) == [
        ("pa", "6666666666666666"),  # 2026-02-01
        ("pa", "4444444444444444"),  # 2025-03-14 (pa < pb)
        ("pb", "5555555555555555"),  # 2025-03-14
        ("pa", "3333333333333333"),  # non-ISO "March 2025"
        ("pa", "2222222222222222"),  # empty "" (pa < pb)
        ("pb", "1111111111111111"),  # empty ""
    ]


def test_queue_items_metadata_and_duplicate_rules(fx):
    p_pdf = fx.cfg.raw_roots["pa1"] / "labs_march.pdf"
    p_md = fx.cfg.raw_roots["pa1"] / "labs_march.md"
    p_other = fx.cfg.raw_roots["pa1"] / "visit_note.md"
    p_pdf.write_bytes(b"%PDF-1.4 synthetic\n")
    p_md.write_text("# Labs\n", encoding="utf-8")
    p_other.write_text("# Visit\n", encoding="utf-8")
    # Also create an undated pair and a no-inventory pair
    p_undated1 = fx.cfg.raw_roots["pa1"] / "undated.pdf"
    p_undated2 = fx.cfg.raw_roots["pa1"] / "undated.md"
    p_undated1.write_bytes(b"%PDF-1.4 undated\n")
    p_undated2.write_text("undated\n", encoding="utf-8")
    # Duplicate copy in another folder with identical bytes -> inventory copies
    copy_dir = fx.cfg.raw_roots["pa1"] / "dup"
    copy_dir.mkdir()
    p_copy = copy_dir / "copy_source.md"
    p_copy.write_text("# Unique content for copy test\n", encoding="utf-8")
    (copy_dir / "copy_source_2.md").write_text("# Unique content for copy test\n", encoding="utf-8")

    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    d_pdf = sha256_file(p_pdf)[:16]
    d_md = sha256_file(p_md)[:16]
    d_other = sha256_file(p_other)[:16]
    d_u1 = sha256_file(p_undated1)[:16]
    d_u2 = sha256_file(p_undated2)[:16]
    d_copy = sha256_file(p_copy)[:16]

    # Different doc_type, same stem + date -> duplicate via stem match
    _stage_custom(fx, "pa", d_pdf, {"source_kind": "digital", "doc_type": "lab_report", "doc_date": "2026-01-10", "pages": 2})
    _stage_custom(fx, "pa", d_md, {"source_kind": "text", "doc_type": "other", "doc_date": "2026-01-10", "lines": 12})
    # Distinct stem, date, type -> not duplicate
    _stage_custom(fx, "pa", d_other, {"source_kind": "text", "doc_type": "visit_note", "doc_date": "2026-02-05", "lines": 5})
    # Undated items sharing doc_type and stem -> NOT duplicate because doc_date is empty
    _stage_custom(fx, "pa", d_u1, {"source_kind": "digital", "doc_type": "other", "doc_date": ""})
    _stage_custom(fx, "pa", d_u2, {"source_kind": "text", "doc_type": "other", "doc_date": ""})
    # Inventory copies -> duplicate
    _stage_custom(fx, "pa", d_copy, {"source_kind": "text", "doc_type": "personal_note", "doc_date": "2026-03-01", "lines": 1})
    # Two items absent from inventory (fallback doc_id), sharing (profile, doc_date, doc_type) -> duplicate via type
    d_noinv_a = "aaaa000000000001"
    d_noinv_b = "aaaa000000000002"
    _stage_custom(fx, "pa", d_noinv_a, {"source_kind": "fhir", "doc_type": "lab_report", "doc_date": "2026-04-01"})
    _stage_custom(fx, "pa", d_noinv_b, {"source_kind": "tabular", "doc_type": "lab_report", "doc_date": "2026-04-01", "lines": 20})

    items = {it["doc_id"]: it for it in review.queue_items(fx.data_root)}
    assert items[d_pdf]["filename"] == "labs_march.pdf"
    assert items[d_pdf]["kind_badge"] == "PDF / image"
    assert items[d_pdf]["possible_duplicate"] is True
    assert items[d_md]["filename"] == "labs_march.md"
    assert items[d_md]["kind_badge"] == "Markdown / text"
    assert items[d_md]["possible_duplicate"] is True
    assert items[d_other]["possible_duplicate"] is False
    assert items[d_u1]["possible_duplicate"] is False
    assert items[d_u2]["possible_duplicate"] is False
    assert items[d_copy]["possible_duplicate"] is True
    assert items[d_noinv_a]["filename"] == d_noinv_a
    assert items[d_noinv_a]["kind_badge"] == "FHIR"
    assert items[d_noinv_a]["possible_duplicate"] is True
    assert items[d_noinv_b]["kind_badge"] == "Spreadsheet"
    assert items[d_noinv_b]["possible_duplicate"] is True


# ---- progress_counts & Setup Step 7 -----------------------------------------------------------


def test_progress_counts_avoids_double_counting_reopened_and_tracks_skipped(fx):
    # Fixture starts with 2 verified docs in verified/pa (digital + scan_with_text_layer or similar); clear first
    for p in (fx.data_root / "verified").rglob("*.json"):
        p.unlink()

    d_ver = "1000000000000001"
    d_reopen = "1000000000000002"
    d_wait = "1000000000000003"
    d_skip = "1000000000000004"

    _write_verified(fx, "pa", d_ver)
    _write_verified(fx, "pa", d_reopen)
    review.reopen(fx.data_root, "pa", d_reopen, "desktop")
    _stage_custom(fx, "pa", d_wait, {"source_kind": "digital", "doc_type": "lab_report", "doc_date": "2026-01-15"})
    _stage_custom(fx, "pa", d_skip, {"source_kind": "digital", "doc_type": "other", "doc_date": "2026-01-16"}, status="skipped")

    p = review.progress_counts(fx.data_root)
    assert p == {"verified": 1, "waiting": 2, "total": 3, "skipped": 1}


def test_setup_step_7_shows_calm_progress_without_double_counting(fx, monkeypatch):
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: False)
    for p in (fx.data_root / "verified").rglob("*.json"):
        p.unlink()

    d_ver = "2000000000000001"
    d_reopen = "2000000000000002"
    _write_verified(fx, "pa", d_ver)
    _write_verified(fx, "pa", d_reopen)
    review.reopen(fx.data_root, "pa", d_reopen, "desktop")

    state, c = _client(fx)
    checklist = setup_page.build_checklist(state, fx.ctx.load())
    step7 = next(s for s in checklist.steps if s.id == "extract_review")
    assert step7.done is False
    assert step7.status_text == "1 of 2 verified — you can stop anytime (1 waiting for review)."
    assert "1 of 2 verified — you can stop anytime (1 waiting for review)." in c.get("/setup").text


# ---- dismiss logic, atomicity, extract re-stage, and rebuild ----------------------------------


def test_dismiss_marks_skipped_appends_event_keeps_raw_and_blocks_load(fx):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    doc = sha256_file(fx.files["letterhead"])[:16]
    raw_bytes = fx.files["letterhead"].read_bytes()

    review.save_draft(fx.data_root, "pa", doc, {"doc_type": "other"})
    ev = review.dismiss(fx.data_root, "pa", doc, "desktop", reason="stray receipt   file", now="2026-12-06T12:00:00Z")
    assert ev["kind"] == "document_dismissed"
    assert ev["doc_id"] == doc
    assert ev["reason"] == "stray receipt file"

    st = json.loads(review.staging_path(fx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert st["status"] == "skipped"
    assert st["dismissed_at"] == "2026-12-06T12:00:00Z"
    assert st["dismissed_machine"] == "desktop"
    assert "review" not in st
    assert st["dismissed_review"]  # kept for Restore
    assert st["dismissed_from"] == "staged"
    assert "record" in st
    assert fx.files["letterhead"].read_bytes() == raw_bytes
    assert ("pa", doc) not in review.queue(fx.data_root)

    with pytest.raises(UserError, match="was dismissed"):
        review.load(fx.data_root, "pa", doc)

    # Rebuild records status="skipped", while verified/ still wins if verified exists
    counts, _ = rebuild.run_rebuild(fx.ctx, fx.cfg)
    assert counts["documents"] >= 1
    assert _query_one(fx.ctx.cache_db, "SELECT status FROM documents WHERE doc_id = ?", (doc,)) == ("skipped",)

    # Re-staging via extract.stage clears dismissed_at and dismissed_machine
    extract.stage(
        review.staging_path(fx.data_root, "pa", doc),
        doc_id=doc,
        profile="pa",
        sha256=sha256_file(fx.files["letterhead"]),
        source_kind="digital",
        pages=1,
        checks=[],
        scrub=Scrubber([]),
        record=st["record"],
    )
    restaged = json.loads(review.staging_path(fx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert restaged["status"] == "staged"
    assert "dismissed_at" not in restaged
    assert "dismissed_machine" not in restaged


def test_dismiss_refuses_reopened_doc_and_identifier_in_reason_and_rolls_back_on_oserror(fx, monkeypatch):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    doc = sha256_file(fx.files["letterhead"])[:16]
    spouse_doc = sha256_file(fx.files["spouse"])[:16]

    # Refuses identifier in reason
    with pytest.raises(UserError, match="identifier"):
        review.dismiss(fx.data_root, "pa", doc, "desktop", reason=f"belongs to {OWNER}")
    assert ("pa", doc) in review.queue(fx.data_root)

    # Restores staging on OSError from events.append
    before = review.staging_path(fx.data_root, "pb", spouse_doc).read_text(encoding="utf-8")

    def full_disk(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(review, "append_event", full_disk)
    with pytest.raises(OSError):
        review.dismiss(fx.data_root, "pb", spouse_doc, "desktop")
    assert review.staging_path(fx.data_root, "pb", spouse_doc).read_text(encoding="utf-8") == before
    assert ("pb", spouse_doc) in review.queue(fx.data_root)

    # Refuses reopened doc
    monkeypatch.undo()
    review.verify(fx.data_root, "pa", doc, {"doc_type": "lab_report", "doc_date": "2025-03-14"}, "desktop")
    review.reopen(fx.data_root, "pa", doc, "desktop")
    with pytest.raises(UserError, match="already verified"):
        review.dismiss(fx.data_root, "pa", doc, "desktop")


def test_rebuild_verified_wins_over_skipped_staging(fx):
    doc = "9999000000000001"
    _stage_custom(fx, "pa", doc, {"source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-03-14"}, status="skipped")
    _write_verified(fx, "pa", doc)
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    assert _query_one(fx.ctx.cache_db, "SELECT status FROM documents WHERE doc_id = ?", (doc,)) == ("verified",)


# ---- queue & dismiss HTTP routes --------------------------------------------------------------


def test_review_queue_dismiss_and_auto_rebuild_flow(fx):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    doc1 = sha256_file(fx.files["letterhead"])[:16]
    doc2 = sha256_file(fx.files["spouse"])[:16]
    _, c = _client(fx)

    # GET /review returns 200 queue view with progress & Start reviewing
    q_resp = c.get("/review")
    assert q_resp.status_code == 200
    assert q_resp.headers["content-security-policy"] == CSP
    assert "<script" not in q_resp.text
    assert 'href="/review/next"' in q_resp.text
    assert f'/review/pa/{doc1}/dismiss' in q_resp.text
    prog = review.progress_counts(fx.data_root)
    assert f"{prog['verified']} of {prog['total']} verified — you can stop anytime" in q_resp.text

    # Inline dismiss from queue triggers auto-rebuild and redirects to /review?msg=dismissed
    r_dis = c.post(f"/review/pa/{doc1}/dismiss", headers=POST)
    assert r_dis.status_code == 303
    assert r_dis.headers["location"] == f"/review?msg=dismissed&undo=pa/{doc1}"
    assert _query_one(fx.ctx.cache_db, "SELECT status FROM documents WHERE doc_id = ?", (doc1,)) == ("skipped",)

    after = c.get(r_dis.headers["location"])
    assert after.status_code == 200
    assert "Dismissed from the review queue" in after.text
    assert '<p class="banner ok" role="status">Database refreshed.</p>' in after.text
    assert "(1 dismissed)" in after.text

    # Dismissing the last doc from the review screen redirects to /review?msg=dismissed and shows review_done
    doc2_page = c.get(f"/review/pb/{doc2}").text
    assert 'value="dismiss"' in doc2_page
    assert "Dismiss / Not a health record" in doc2_page
    assert doc2_page.index('value="draft"') < doc2_page.index('value="verify"') < doc2_page.index('value="dismiss"')

    r_last = c.post(f"/review/pb/{doc2}", data={"action": "dismiss"}, headers=POST)
    assert r_last.status_code == 303
    assert r_last.headers["location"] == f"/review?msg=dismissed&undo=pb/{doc2}"
    done = c.get(r_last.headers["location"])
    assert done.status_code == 200
    assert "Nothing is waiting" in done.text
    assert "(2 dismissed)" in done.text
    assert '<p class="banner ok" role="status">Database refreshed.</p>' in done.text

    # Dismissed doc cannot be opened directly
    assert c.get(f"/review/pa/{doc1}").headers["location"] == "/review"


def test_review_page_dismiss_advances_to_next_when_queue_non_empty(fx):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    doc1 = sha256_file(fx.files["letterhead"])[:16]
    doc2 = sha256_file(fx.files["spouse"])[:16]
    _, c = _client(fx)

    r = c.post(f"/review/pa/{doc1}", data={"action": "dismiss"}, headers=POST)
    assert r.status_code == 303
    assert r.headers["location"] == f"/review/next?msg=dismissed&undo=pa/{doc1}"
    r_next = c.get(r.headers["location"])
    assert r_next.status_code == 303
    assert r_next.headers["location"] == f"/review/pb/{doc2}?msg=dismissed&undo=pa/{doc1}"

    # rebuild_notice preserved across /review/next and popped on /review/pb/{doc2}
    page = c.get(r_next.headers["location"])
    assert page.status_code == 200
    assert "Dismissed from the review queue" in page.text
    assert '<p class="banner ok" role="status">Database refreshed.</p>' in page.text


def test_dismiss_route_handles_errors_cleanly_with_422_and_no_path_leak(fx, monkeypatch):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    doc1 = sha256_file(fx.files["letterhead"])[:16]
    _, c = _client(fx)

    # Reopened doc hides Dismiss button and refuses POST /dismiss with 422
    review.verify(fx.data_root, "pa", doc1, {"doc_type": "lab_report", "doc_date": "2025-03-14"}, "desktop")
    review.reopen(fx.data_root, "pa", doc1, "desktop")
    reopened_page = c.get(f"/review/pa/{doc1}").text
    assert "Dismiss / Not a health record" not in reopened_page
    queue_page = c.get("/review").text
    assert f'/review/pa/{doc1}/dismiss' not in queue_page

    r_reopened = c.post(f"/review/pa/{doc1}/dismiss", headers=POST)
    assert r_reopened.status_code == 422
    assert "already verified" in r_reopened.text

    # OSError never leaks filesystem paths
    secret_path = str(fx.data_root / "private" / "secret_staging_leak.json")

    def boom(*_args, **_kwargs):
        raise PermissionError(13, "locked", secret_path)

    monkeypatch.setattr(review, "dismiss", boom)
    r_os = c.post(f"/review/pa/{doc1}/dismiss", headers=POST)
    assert r_os.status_code == 422
    assert secret_path not in r_os.text
    assert "secret_staging_leak" not in r_os.text
    assert "couldn't be updated" in unescape(r_os.text)


# ---- markdown_view & CSS-only tab toggle ------------------------------------------------------


def test_markdown_view_renders_blocks_tables_and_preserves_snake_case():
    md = [
        "# Heading One",
        "## Heading Two",
        "###### Heading Six",
        "",
        "Paragraph with **bold**, *italic*, _also italic_, and `total_cholesterol` + `<a>`.",
        "Second line with lab_results_2025 and my_custom_value_1.",
        "",
        "| Test | Value | Unit |",
        "| --- | --- | --- |",
        "| Hemoglobin A1c | 5.4 | % |",
        "| Pipe \\| test | *normal* | mg/dL |",
        "",
        "> Quoted note with _emphasis_.",
        "",
        "- First item",
        "- Second item",
        "",
        "1. Ordered one",
        "2. Ordered two",
        "",
        "---",
        "",
        "```python",
        "# Not a heading",
        "| Not | A | Table |",
        "<script>alert(1)</script>",
        "```",
    ]
    out = str(render_markdown(md))
    assert "<h1>Heading One</h1>" in out
    assert "<h2>Heading Two</h2>" in out
    assert "<h6>Heading Six</h6>" in out
    assert "<strong>bold</strong>" in out
    assert "<em>italic</em>" in out
    assert "<em>also italic</em>" in out
    assert "<code>total_cholesterol</code>" in out
    assert "<code>&lt;a&gt;</code>" in out
    # Snake_case untouched
    assert "lab_results_2025" in out and "<em>results</em>" not in out
    assert "my_custom_value_1" in out and "<em>custom</em>" not in out
    # Table
    assert "<table><thead><tr><th>Test</th><th>Value</th><th>Unit</th></tr></thead>" in out
    assert "<tbody><tr><td>Hemoglobin A1c</td><td>5.4</td><td>%</td></tr>" in out
    assert "<td>Pipe | test</td><td><em>normal</em></td>" in out
    # Blockquote, lists, hr
    assert "<blockquote><p>Quoted note with <em>emphasis</em>.</p></blockquote>" in out
    assert "<ul><li>First item</li><li>Second item</li></ul>" in out
    assert "<ol><li>Ordered one</li><li>Ordered two</li></ol>" in out
    assert "<hr>" in out
    # Fenced code block not parsed as heading or table, and HTML escaped
    assert "<pre><code># Not a heading\n| Not | A | Table |\n&lt;script&gt;alert(1)&lt;/script&gt;</code></pre>" in out


def test_markdown_view_escapes_raw_html_and_blocks_unsafe_links():
    md = [
        '<script>alert("xss")</script>',
        '<img src=x onerror=alert(1)>',
        '<iframe src="https://evil.example"></iframe>',
        "[Good HTTPS](https://example.org/labs?a=1&b=2)",
        "[Good HTTP](http://example.com/a_b_c)",
        "[Bad JS](javascript:alert(1))",
        "[Bad Data](data:text/html,<script>alert(1)</script>)",
        "[Bad VB](vbscript:msgbox(1))",
        "[Bad Relative](/local/path)",
        "`[Code link](https://example.com)`",
    ]
    out = str(render_markdown(md))
    assert "<script" not in out
    assert "<img" not in out
    assert "<iframe" not in out
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in out
    assert "&lt;img src=x onerror=alert(1)&gt;" in out
    assert '<a href="https://example.org/labs?a=1&amp;b=2" target="_blank" rel="noopener noreferrer">Good HTTPS</a>' in out
    assert '<a href="http://example.com/a_b_c" target="_blank" rel="noopener noreferrer">Good HTTP</a>' in out
    assert "javascript:" in out and 'href="javascript:' not in out
    assert "data:text/html" in out and 'href="data:' not in out
    assert "vbscript:" in out and 'href="vbscript:' not in out
    assert 'href="/local/path"' not in out
    assert "<code>[Code link](https://example.com)</code>" in out


def test_text_review_page_renders_css_tabs_formatted_markdown_and_zero_script(fx):
    md_path = fx.cfg.raw_roots["pa1"] / "notes" / "summary.md"
    md_path.parent.mkdir(exist_ok=True)
    md_path.write_text(
        "# Lab Summary\n\n"
        "| Analyte | Value |\n"
        "| --- | --- |\n"
        "| lab_a1c_pct | 5.4 |\n"
        "<script>alert(1)</script>\n",
        encoding="utf-8",
        newline="\n",
    )
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(md_path)
    doc_id = sha[:16]
    rep = extract.run_extract(
        fx.cfg,
        FakeTranscriber({sha: {"doc_type": "lab_report", "doc_date": "2026-01-15", "lab_results": []}}),
        [doc_id],
    )
    assert rep.staged == 1

    _, c = _client(fx)
    r = c.get(f"/review/pa/{doc_id}")
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == CSP
    assert "<script" not in r.text
    assert 'id="tab-formatted"' in r.text and 'id="tab-raw"' in r.text
    assert "Formatted view" in r.text and "Raw numbered lines" in r.text
    assert "<h1>Lab Summary</h1>" in r.text
    assert "<td>lab_a1c_pct</td><td>5.4</td>" in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text
    assert "   1  # Lab Summary" in r.text
