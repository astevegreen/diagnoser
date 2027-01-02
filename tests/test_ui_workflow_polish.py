"""Tests for PR 5 UI & workflow fixes."""

import json
import sqlite3

import pytest
from starlette.testclient import TestClient

from diagnoser import (
    brief, followups, genome, rebuild, reconcile, review_files, review_queue, review_save, rowdrop_page,
)
from diagnoser.errors import UserError
from diagnoser.serve import home_page
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

ORIGIN = "http://127.0.0.1:8765"
POST = {"Origin": ORIGIN}


def _client(fx, mode="fixtures"):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=8765, mode=mode)), base_url=ORIGIN, follow_redirects=False)


def test_profile_genome_sample_can_be_set_and_cleared_on_page(fx):
    client = _client(fx)
    r = client.post("/settings/profile", data={"profile": "pa", "genome_sample": "sample01"}, headers=POST)
    assert r.status_code == 303
    assert genome.samples(fx.data_root)["pa"] == "sample01"
    assert 'value="sample01"' in client.get("/").text

    # Clearing removes the key
    r2 = client.post("/settings/profile", data={"profile": "pa", "genome_sample": ""}, headers=POST)
    assert r2.status_code == 303
    assert "pa" not in genome.samples(fx.data_root)

    # Path traversal is refused
    r3 = client.post("/settings/profile", data={"profile": "pa", "genome_sample": "../bad"}, headers=POST)
    assert r3.status_code == 422


def test_stale_reopen_mark_is_not_queued_or_blocking_rows(fx):
    vdir = fx.data_root / "verified" / "pa"
    vpath = next(p for p in sorted(vdir.glob("*.json")) if not p.name.startswith("._"))
    doc_id = vpath.stem
    rec = json.loads(vpath.read_text(encoding="utf-8"))
    rec["revision"] = 2
    vpath.write_text(json.dumps(rec), encoding="utf-8")

    spath = review_files.staging_path(fx.data_root, "pa", doc_id)
    spath.parent.mkdir(parents=True, exist_ok=True)
    spath.write_text(json.dumps({"doc_id": doc_id, "record": rec, "status": "reopened", "reopened": {"from_revision": 1}}), encoding="utf-8")

    assert not review_files.is_reopened_current(fx.data_root, "pa", doc_id)
    assert ("pa", doc_id) not in review_queue.queue(fx.data_root)
    assert not rowdrop_page._reopened(fx.data_root, "pa", doc_id)
    ev = review_save.reopen(fx.data_root, "pa", doc_id, "desktop")
    assert ev["revision"] == 2


def test_review_save_preserves_typed_values_when_staging_unreadable(fx):
    doc_id = "0123456789abcdef"
    spath = review_files.staging_path(fx.data_root, "pa", doc_id)
    spath.parent.mkdir(parents=True, exist_ok=True)
    spath.write_text("{corrupt json", encoding="utf-8")

    client = _client(fx)
    r = client.post(
        f"/review/pa/{doc_id}",
        data={"action": "verify", "doc_type": "lab_report", "lab-0-analyte_raw": "TypedTest", "lab-0-value_raw": "99.9"},
        headers=POST,
    )
    assert r.status_code == 422
    assert "TypedTest" in r.text and "99.9" in r.text


def test_fixtures_500_page_names_demo_log_folder(fx, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(home_page, "page_model", boom)
    r = _client(fx, mode="fixtures").get("/")
    assert r.status_code == 500
    assert str(fx.ctx.logs_dir) in r.text
    assert ("." + "local/logs") not in r.text


def test_brief_current_reflects_answered_reconciliation_without_rebuild(fx):
    doc_id = "aa" * 8
    vp = fx.data_root / "verified" / "pa" / f"{doc_id}.json"
    vp.write_text(json.dumps({
        "doc_id": doc_id, "source_kind": "digital", "doc_type": "visit_note", "doc_date": "2026-01-05", "pages": 1,
        "revision": 1, "machine": "desktop", "verified_at": "2026-01-05T00:00:00Z",
        "med_mentions": [{"page": 1, "name_raw": "SynthMed", "dose_raw": "10 mg", "context": "med_list"}],
    }), encoding="utf-8")
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    before = reconcile.open_rows(fx.ctx.cache_db, fx.data_root, "pa")
    assert len(before) >= 1
    row = before[0]
    b1 = brief.current(fx.data_root, fx.ctx.cache_db, "pa", "2026-01-10")
    assert b1["sections"]["medications"]["open_reconciliation"] == len(before)

    reconcile.answer(fx.data_root, "pa", "desktop", row["key"], "dismiss", reason="not needed", row_key=row["row_key"])
    b2 = brief.current(fx.data_root, fx.ctx.cache_db, "pa", "2026-01-10")
    assert b2["sections"]["medications"]["open_reconciliation"] == len(before) - 1


def test_followup_form_missing_row_key_is_rejected(fx):
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        row = conn.execute(
            "SELECT f.doc_id FROM follow_ups f JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id) "
            "WHERE p.token = 'pa' AND f.status = 'open' LIMIT 1"
        ).fetchone()
        assert row is not None
        with pytest.raises(UserError, match="follow-up"):
            followups.close(fx.data_root, conn, "pa", {"doc_id": row[0], "row": "0", "status": "dismissed"}, "desktop")
    finally:
        conn.close()
