"""M1.4 S3b: text review screen, "who wrote it", and markings in agents, trends, and the brief."""

import json
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from diagnoser import (
    brief, events, evidence, extract, inventory, query, rebuild, review_form, review_save, review_screen, trends,
)
from diagnoser.errors import UserError
from diagnoser.inventory import sha256_file
from diagnoser.pdflib import pymupdf
from diagnoser.scrub import Scrubber
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from diagnoser.transcribe import FakeTranscriber

NOTE = "\n".join([
    "# Home blood pressure and lab note",  # 1
    "Hemoglobin A1c 8.2 % (4.0-5.6) H",  # 2
    "Allergy: penicillin, causes hives.",  # 3
    "Weight 82 kg.",  # 4 (uncited)
]) + "\n"

ROWS = {
    "doc_type": "visit_note",
    "doc_date": "2025-03-14",
    "lab_results": [
        {"line": 2, "analyte": "Hemoglobin A1c", "value": "8.2", "unit": "%", "ref_range": "4.0-5.6", "flag": "H"},
    ],
    "allergies": [
        {"line": 3, "substance": "penicillin", "reaction": "hives"},
    ],
}


@pytest.fixture
def staged_text(fx):
    path = fx.cfg.raw_roots["pa1"] / "notes" / "note.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(NOTE, encoding="utf-8", newline="\n")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    doc_id = sha[:16]
    rep = extract.run_extract(fx.cfg, FakeTranscriber({sha: ROWS}), [doc_id])
    assert rep.staged == 1, rep.problems
    return SimpleNamespace(fx=fx, path=path, sha=sha, doc_id=doc_id)


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=8765, mode="fixtures")), base_url="http://127.0.0.1:8765")


def test_text_review_screen_shows_numbered_lines_and_banners(staged_text):
    client = _client(staged_text.fx)
    resp = client.get(f"/review/pa/{staged_text.doc_id}")
    assert resp.status_code == 200
    body = resp.text
    assert "1  # Home blood pressure and lab note" in body
    assert "2  Hemoglobin A1c 8.2 % (4.0-5.6) H" in body
    assert "Lines holding a number that no row cites: 4." in body
    assert 'name="authored_by" value="provider"' in body
    assert 'name="authored_by" value="self"' in body
    assert 'name="authored_by" value="ai"' in body
    asked = body.split("Who wrote this document?")[1].split("</fieldset>")[0]
    assert asked.count("checked") == 1 and 'value="provider" checked' in asked  # what the owner said before it was sent
    assert "can't be taken back" in asked


def test_text_review_screen_warns_when_file_missing_or_changed(staged_text):
    client = _client(staged_text.fx)
    staged_text.path.write_text("changed\n", encoding="utf-8")
    resp = client.get(f"/review/pa/{staged_text.doc_id}")
    assert resp.status_code == 200
    assert "changed since the inventory saw it" in resp.text
    assert "Home blood pressure and lab note" not in resp.text

    staged_text.path.unlink()
    resp = client.get(f"/review/pa/{staged_text.doc_id}")
    assert resp.status_code == 200
    assert "isn&#39;t where the inventory saw it" in resp.text


def test_text_review_draft_and_verify_require_authored_by(staged_text):
    root = staged_text.fx.data_root
    doc_id = staged_text.doc_id
    review_form.save_draft(root, "pa", doc_id, {"authored_by": "self"})
    screen = review_screen.screen(root, "pa", doc_id, cfg=staged_text.fx.cfg)
    assert screen["doc"]["authored_by"] == "self"

    with pytest.raises(UserError, match="who wrote"):
        review_save.verify(root, "pa", doc_id, {"authored_by": ""}, "desktop")

    review_save.verify(root, "pa", doc_id, {"authored_by": "self", "allergy-0-basis": "test"}, "desktop")
    verified = json.loads((root / "verified" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    assert verified["authored_by"] == "self"
    assert verified["allergies"][0]["basis"] == "self"


def test_provider_keeps_picked_self_basis_on_fresh_text_document(staged_text):
    root = staged_text.fx.data_root
    doc_id = staged_text.doc_id
    review_save.verify(root, "pa", doc_id, {"authored_by": "provider", "allergy-0-basis": "self"}, "desktop")
    verified = json.loads((root / "verified" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    assert verified["authored_by"] == "provider"
    assert verified["allergies"][0]["basis"] == "self"


def test_reopen_text_from_self_to_provider_resets_self_basis_to_clinician(staged_text):
    root = staged_text.fx.data_root
    doc_id = staged_text.doc_id
    review_save.verify(root, "pa", doc_id, {"authored_by": "self"}, "desktop")
    review_save.reopen(root, "pa", doc_id, "desktop")
    review_save.verify(root, "pa", doc_id, {"authored_by": "provider", "allergy-0-basis": "self"}, "desktop")
    verified = json.loads((root / "verified" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    assert verified["authored_by"] == "provider"
    assert verified["allergies"][0]["basis"] == "clinician"


def test_self_text_marked_in_doc_query_context_trends_and_brief(staged_text):
    fx = staged_text.fx
    root = fx.data_root
    doc_id = staged_text.doc_id
    review_save.verify(root, "pa", doc_id, {"authored_by": "self", "lab-0-collected_at": "2026-09-15"}, "desktop")
    events.append(root, "pa", "desktop", {
        "id": "ev-0000000000000001", "ts": "2026-01-01T00:00:00Z",
        "kind": "issue_reported", "issue_id": "is-00000001", "issue": "Left zindle pain",
    })
    rebuild.run_rebuild(fx.ctx, fx.cfg)

    doc_out = query.document(fx.ctx.cache_db, doc_id, Scrubber([]))
    assert doc_out["authored_by"] == "self"

    _cols, rows, _trunc = query.run_query(fx.ctx.cache_db, f"SELECT authored_by FROM documents WHERE doc_id = '{doc_id}'", Scrubber([]))
    assert rows == [["self"]]

    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        conn.row_factory = None
        pid = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pa'").fetchone()[0]
        issue_id = conn.execute("SELECT issue_id FROM issues WHERE profile_id = ? LIMIT 1", (pid,)).fetchone()[0]
        ctx = evidence.build(conn, root, pid, "pa", issue_id, "2026-01-10")
        lab_ctx = [r for r in ctx["labs"] if r["test"] == "4548-4"][0]["newest"]
        self_lab = [r for r in lab_ctx if r["doc_id"] == doc_id][0]
        assert self_lab["authored_by"] == "self"
        assert any(a.get("doc_id") == doc_id and a.get("authored_by") == "self" for a in ctx["allergies"])

        conn.row_factory = None
        conn2 = trends.open_cache(fx.ctx.cache_db)
        try:
            series = trends.series(conn2, "pa", "4548-4")
            html = trends.chart_html("4548-4", series)
            assert "your note" in html
            assert "circle-open" in html
        finally:
            conn2.close()

        assembled = brief.assemble(conn, "pa", "2026-01-10")
        a1c_row = [r for r in assembled["sections"]["labs"]["rows"] if r["doc_id"] == doc_id][0]
        assert "(your note)" in a1c_row["cite"]
        cited = [c for c in assembled["cited"] if c["doc_id"] == doc_id]
        assert cited[0]["authored_by"] == "self"

        # Verify appendix stamp includes (your note).
        doc = pymupdf.open()
        doc.new_page()
        blank_pdf = doc.tobytes()
        doc.close()
        appended_pdf, appended, missing = brief.append_pages(fx.cfg, blank_pdf, cited)
        assert appended == 1 and missing == 0
        out_doc = pymupdf.open("pdf", appended_pdf)
        try:
            assert "(your note)" in out_doc[1].get_text()
        finally:
            out_doc.close()
    finally:
        conn.close()
