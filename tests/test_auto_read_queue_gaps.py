"""Held rows of automatically read documents: reachable without a staging file, counted for the owner alone, and
pictured from one read of the PDF."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from conftest import confirm_settings
from test_auto_read_lifecycle import _lab, _qualify, _reviewed_seed
from test_trust_consumers import _client

from diagnoser import (
    brief, events, evidence, extract, inventory, issues, query, rebuild, review_files, review_form, review_pages,
    review_queue, review_save, review_screen, review_words, trends, trust,
)
from diagnoser.errors import UserError
from diagnoser.pdflib import pymupdf
from diagnoser.scrub import Scrubber

DOC = "00000000aaaabbbb"
HELD = {"table": "lab_results", "index": 1, "page": 1, "kind": "value_not_on_row"}
FORM = {"doc_type": "lab_report", "doc_date": "2026-03-14", "authored_by": "provider"}


def _verified_only(root: Path, doc_id: str = DOC, *, unread: list[int] | None = None, checks: list[dict] | None = None, **tables) -> dict:
    """A document read automatically, with no staging file."""
    rec = {
        "doc_id": doc_id, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2026-03-14", "facility": "SynthLab", "pages": 2,
        "authored_by": "provider", "revision": 1, "machine": "desktop",
        "lab_results": [_lab("Glucose", 92.0), _lab("Sodium", 140.0, low=136.0, high=145.0)],
        "reading": {
            "reader": "gemini", "model": "test-model-1", "prompt_version": extract.PROMPT_VERSION, "checks_version": trust.CHECKS_VERSION,
            "checks": [HELD] if checks is None else checks, "unread_pages": unread or [], "candidate_dates_count": 1, "lab_key": "synthlab",
        },
    } | tables
    path = review_files.verified_path(root, "pa", doc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec), encoding="utf-8")
    return rec


@pytest.fixture
def gone(fx):
    _reviewed_seed(fx.data_root)
    _qualify(fx.data_root)
    _verified_only(fx.data_root)
    return fx


# ---- a document whose staging file is gone ----------------------------------------------------------------------


@pytest.mark.parametrize("left", [None, {"transcripts": {"first": "kept"}}])
def test_held_rows_are_reachable_without_a_staging_record(gone, left):
    root, path = gone.data_root, review_files.staging_path(gone.data_root, "pa", DOC)
    if left is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(left), encoding="utf-8")
    assert review_queue.queue(root, auto_read=True) == [("pa", DOC)]
    [item] = review_queue.queue_items(root, auto_read=True)
    assert (item["auto_read_held"], item["auto_read_promoted"], item["flagged"]) == (1, 1, 1)
    progress = review_queue.progress_counts(root, auto_read=True)
    assert progress["waiting"] == 1 and progress["total"] == progress["verified"] + 1  # never counted twice

    _state, c = _client(gone)
    assert f'href="/review/pa/{DOC}"' in c.get("/review").text
    page = c.get(f"/review/pa/{DOC}")
    assert page.status_code == 200 and review_words.CHECK_LABELS["value_not_on_row"].replace("'", "&#39;") in page.text
    assert path.exists() == (left is not None)  # looking writes nothing

    ev = review_save.verify(root, "pa", DOC, FORM | {"lab-1-value_raw": "141"}, "desktop")
    assert (ev["kind"], ev["revision"], ev["edits"]) == ("document_revised", 2, 1)
    rec = json.loads(review_files.verified_path(root, "pa", DOC).read_text(encoding="utf-8"))
    assert rec["verified_at"] and "reading" not in rec and [r["value_num"] for r in rec["lab_results"]] == [92.0, 141.0]
    assert review_queue.queue(root, auto_read=True) == []
    staging = json.loads(path.read_text(encoding="utf-8"))
    assert staging["status"] == "verified" and staging.get("transcripts") == (left or {}).get("transcripts")


def test_only_a_document_with_held_rows_is_added_to_the_queue(gone):
    root = gone.data_root
    _verified_only(root, checks=[])
    assert review_queue.queue(root, auto_read=True) == []
    assert review_queue.queue(root, auto_read=False) == [("pa", DOC)]  # switched off, every row waits
    with pytest.raises(UserError, match="isn't staged"):  # a document a person verified isn't opened this way
        review_files.load(root, "pa", "0000111122223333")


def test_a_staging_file_that_cannot_be_read_is_listed_and_left_alone(gone):
    root, path = gone.data_root, review_files.staging_path(gone.data_root, "pa", DOC)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{cut", encoding="utf-8")
    assert review_queue.queue(root, auto_read=True) == [("pa", DOC)]
    [item] = review_queue.queue_items(root, auto_read=True)
    assert item["unreadable"]
    with pytest.raises(UserError, match="can't be opened"):
        review_files.load(root, "pa", DOC)
    assert path.read_text(encoding="utf-8") == "{cut"


def test_a_draft_a_dismissal_and_a_restore_work_without_a_staging_file(gone, monkeypatch):
    root, path, target = gone.data_root, review_files.staging_path(gone.data_root, "pa", DOC), review_files.verified_path(gone.data_root, "pa", DOC)

    def full(*_a, **_kw):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(review_save, "append_event", full)
        with pytest.raises(OSError):
            review_save.dismiss(root, "pa", DOC, "desktop")
    assert target.exists() and not path.exists()  # as it was

    review_form.save_draft(root, "pa", DOC, FORM | {"lab-1-value_raw": "141"})
    assert review_screen.screen(root, "pa", DOC)["labs"][1]["values"]["value_raw"] == "141"
    assert review_queue.queue_items(root, auto_read=True)[0]["has_draft"]
    path.unlink()

    review_save.dismiss(root, "pa", DOC, "desktop")
    assert not target.exists() and review_queue.queue(root, auto_read=True) == []
    review_save.restore(root, "pa", DOC, "desktop")
    assert review_queue.queue(root, auto_read=True) == [("pa", DOC)]


def test_the_warnings_the_verified_file_keeps_are_shown(gone):
    _verified_only(gone.data_root, unread=[2], checks=[HELD, {"kind": "wrong_person"}])
    _state, c = _client(gone)
    page = c.get(f"/review/pa/{DOC}").text
    assert "weren't read on: page 2." in page
    assert review_words.DOC_CHECK_LABELS["wrong_person"].replace("'", "&#39;") in page


# ---- a pregnancy's held rows ------------------------------------------------------------------------------------


def _fetal(**extra) -> dict:
    return {"page": 1, "kind": "imaging", "name": "Biparietal diameter", "site": "Fetus", "method": "Ultrasound", "value_raw": "47", "value_num": 47.0,
            "unit_raw": "mm", "ref_low": 40.0, "ref_high": 55.0, "measured_at": "2026-03-14"} | extra


def test_a_pregnancys_held_rows_are_counted_for_the_owner_and_never_for_agents(gone, run):
    root = gone.data_root
    score = {"page": 1, "instrument": "Edinburgh Postnatal Depression Scale", "score_raw": "7", "score_num": 7.0, "answered_at": "2026-03-14"}
    _verified_only(root, measurements=[_fetal(), _fetal(name="Femur length", value_raw="33", value_num=33.0)], questionnaires=[score])
    counts, _ = rebuild.run_rebuild(gone.ctx, gone.ctx.load())
    assert counts["held_rows"] == 2 and not any("withheld" in k for k in counts)  # auto-read is off: both labs, and nothing said of the others

    conn = trends.open_cache(gone.ctx.cache_db)
    try:
        assert trends.held_rows(conn, "pa") == 5  # the two lab results, two measurements and the score
        assert trends.held_rows(conn, "pb") == 0
        assert conn.execute("SELECT held_rows, auto_read_rows FROM documents WHERE doc_id = ?", (DOC,)).fetchone()[:] == (2, 0)
    finally:
        conn.close()
    _state, c = _client(gone)
    assert "5 row(s) read from your documents" in c.get("/trends?profile=pa").text

    # Every way an agent reads the cache.
    confirm_settings(gone)
    issues.act(root, "pa", {"action": "create", "title": "Synthetic cough"}, "desktop")
    rebuild.run_rebuild(gone.ctx, gone.ctx.load())
    with sqlite3.connect(gone.ctx.cache_db) as conn:
        [issue_id] = conn.execute("SELECT issue_id FROM issues WHERE title = 'Synthetic cough'").fetchone()
        [pid] = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pa'").fetchone()
        bundle = evidence.build(conn, root, pid, "pa", issue_id, "2026-03-20")
    conn.close()
    assert bundle["reading_trust"]["held_rows"] == 2 and "held_withheld" not in evidence.dump(bundle)
    assert brief.current(root, gone.ctx.cache_db, "pa", "2026-03-20", stale_ok=True)["held_rows"] == 2  # `brief show` prints it to agents
    assert "held_withheld" not in query.READABLE
    code, out, err = run(gone.ctx, "query", "SELECT * FROM held_withheld")
    assert code != 0 and out == "" and "only SELECT on the cache's tables" in err
    code, out, err = run(gone.ctx, "query", "SELECT sum(held_rows) FROM documents")
    assert code == 0 and out.split()[:2] == ["sum(held_rows)", "2"]
    scrub = Scrubber.from_identities(root / "private" / "identities.json")
    shown = query.document(gone.ctx.cache_db, DOC, scrub)
    assert "held_withheld" not in json.dumps(shown) and "'held_rows': 2" in str(shown)


def test_a_dropped_or_checked_private_row_leaves_the_owners_count(gone):
    root = gone.data_root
    rec = _verified_only(root, measurements=[_fetal(), _fetal(name="Femur length", value_raw="33", value_num=33.0)])
    from diagnoser import rowdrop, rowkey

    events.append(root, "pa", "desktop", events.new(rowdrop.KIND, "2026-03-15T12:00:00Z", doc_id=DOC, table="measurements", row=0,
                                                    row_key=rowkey.keys(rec, "measurements")[0], status="dropped"))
    rebuild.run_rebuild(gone.ctx, gone.ctx.load())
    with sqlite3.connect(gone.ctx.cache_db) as conn:
        assert conn.execute("SELECT * FROM held_withheld").fetchall() == [(DOC, 1)]
        conn.execute("DROP TABLE held_withheld")
        assert trends.held_rows(conn, "pa") == 2  # an older cache still answers
    conn.close()


# ---- a row's picture --------------------------------------------------------------------------------------------


@pytest.fixture
def pictured(gone):
    cfg = gone.ctx.load()
    token, folder = next(iter(cfg.raw_roots.items()))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "synthetic_panel.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 120), "Glucose  92.0  mg/dL  70-99")
        page.insert_text((50, 400), "Sodium  140.0  mmol/L  136-145")
        doc.save(path)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    inventory.write(cfg, inventory.Inventory(entries={
        DOC: inventory.Entry(doc_id=DOC, root=token, path=path.name, sha256=sha, kind="pdf", format="pdf", pages=1, page_kinds=["digital"])}))
    return gone, cfg, path


def test_a_row_picture_reads_its_pdf_once_and_still_refuses_a_changed_file(pictured, monkeypatch):
    fx, cfg, path = pictured
    reads: list[str] = []
    real_bytes, real_open = Path.read_bytes, pymupdf.open

    def read_bytes(self):
        reads.append(self.name)
        return real_bytes(self)

    def opened(*args, **kwargs):
        assert not args, "opened from the disk again"
        return real_open(*args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(inventory, "sha256_file", lambda p: pytest.fail("hashed from the disk again"))
    monkeypatch.setattr(pymupdf, "open", opened)
    png = review_pages.row_crop_png(cfg, fx.data_root, "pa", DOC, "lab_results", 0)
    assert png.startswith(b"\x89PNG") and reads.count(path.name) == 1
    assert png != review_pages.row_crop_png(cfg, fx.data_root, "pa", DOC, "lab_results", 1)
    monkeypatch.undo()

    path.write_bytes(path.read_bytes() + b"\n% changed")
    with pytest.raises(UserError, match="isn't a PDF where the inventory saw it"):
        review_pages.row_crop_png(cfg, fx.data_root, "pa", DOC, "lab_results", 0)
    assert review_pages.row_crop_boxes(cfg, DOC, [("lab_results", 0, 1, _lab("Glucose", 92.0))]) == {}
