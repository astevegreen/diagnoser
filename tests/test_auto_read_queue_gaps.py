"""Held rows of automatically read documents: reachable without a staging file, counted for the owner alone, pictured from
one read of the PDF, and doubted when the document prints its dates day first."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from conftest import confirm_settings
from test_auto_read_lifecycle import _lab, _qualify, _reviewed_seed
from test_trust_consumers import _client

from diagnoser import brief, evidence, events, extract, inventory, issues, query, rebuild, review, trends, trust
from diagnoser.checks import check_dates, prints_days_first
from diagnoser.errors import UserError
from diagnoser.ocr import Word
from diagnoser.pdflib import pymupdf
from diagnoser.scrub import Scrubber
from diagnoser.transcribe import FakeTranscriber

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
    path = review.verified_path(root, "pa", doc_id)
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
    root, path = gone.data_root, review.staging_path(gone.data_root, "pa", DOC)
    if left is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(left), encoding="utf-8")
    assert review.queue(root, auto_read=True) == [("pa", DOC)]
    [item] = review.queue_items(root, auto_read=True)
    assert (item["auto_read_held"], item["auto_read_promoted"], item["flagged"]) == (1, 1, 1)
    progress = review.progress_counts(root, auto_read=True)
    assert progress["waiting"] == 1 and progress["total"] == progress["verified"] + 1  # never counted twice

    _state, c = _client(gone)
    assert f'href="/review/pa/{DOC}"' in c.get("/review").text
    page = c.get(f"/review/pa/{DOC}")
    assert page.status_code == 200 and review.CHECK_LABELS["value_not_on_row"].replace("'", "&#39;") in page.text
    assert path.exists() == (left is not None)  # looking writes nothing

    ev = review.verify(root, "pa", DOC, FORM | {"lab-1-value_raw": "141"}, "desktop")
    assert (ev["kind"], ev["revision"], ev["edits"]) == ("document_revised", 2, 1)
    rec = json.loads(review.verified_path(root, "pa", DOC).read_text(encoding="utf-8"))
    assert rec["verified_at"] and "reading" not in rec and [r["value_num"] for r in rec["lab_results"]] == [92.0, 141.0]
    assert review.queue(root, auto_read=True) == []
    staging = json.loads(path.read_text(encoding="utf-8"))
    assert staging["status"] == "verified" and staging.get("transcripts") == (left or {}).get("transcripts")


def test_only_a_document_with_held_rows_is_added_to_the_queue(gone):
    root = gone.data_root
    _verified_only(root, checks=[])
    assert review.queue(root, auto_read=True) == []
    assert review.queue(root, auto_read=False) == [("pa", DOC)]  # switched off, every row waits
    with pytest.raises(UserError, match="isn't staged"):  # a document a person verified isn't opened this way
        review.load(root, "pa", "0000111122223333")


def test_a_staging_file_that_cannot_be_read_is_left_alone(gone):
    root, path = gone.data_root, review.staging_path(gone.data_root, "pa", DOC)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{cut", encoding="utf-8")
    assert review.queue(root, auto_read=True) == []
    with pytest.raises(UserError, match="isn't staged"):
        review.load(root, "pa", DOC)
    assert path.read_text(encoding="utf-8") == "{cut"


def test_a_draft_a_dismissal_and_a_restore_work_without_a_staging_file(gone, monkeypatch):
    root, path, target = gone.data_root, review.staging_path(gone.data_root, "pa", DOC), review.verified_path(gone.data_root, "pa", DOC)

    def full(*_a, **_kw):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(review, "append_event", full)
        with pytest.raises(OSError):
            review.dismiss(root, "pa", DOC, "desktop")
    assert target.exists() and not path.exists()  # as it was

    review.save_draft(root, "pa", DOC, FORM | {"lab-1-value_raw": "141"})
    assert review.screen(root, "pa", DOC)["labs"][1]["values"]["value_raw"] == "141"
    assert review.queue_items(root, auto_read=True)[0]["has_draft"]
    path.unlink()

    review.dismiss(root, "pa", DOC, "desktop")
    assert not target.exists() and review.queue(root, auto_read=True) == []
    review.restore(root, "pa", DOC, "desktop")
    assert review.queue(root, auto_read=True) == [("pa", DOC)]


def test_the_warnings_the_verified_file_keeps_are_shown(gone):
    _verified_only(gone.data_root, unread=[2], checks=[HELD, {"kind": "wrong_person"}])
    _state, c = _client(gone)
    page = c.get(f"/review/pa/{DOC}").text
    assert "weren't read on: page 2." in page
    assert review.DOC_CHECK_LABELS["wrong_person"].replace("'", "&#39;") in page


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
    png = review.row_crop_png(cfg, fx.data_root, "pa", DOC, "lab_results", 0)
    assert png.startswith(b"\x89PNG") and reads.count(path.name) == 1
    assert png != review.row_crop_png(cfg, fx.data_root, "pa", DOC, "lab_results", 1)
    monkeypatch.undo()

    path.write_bytes(path.read_bytes() + b"\n% changed")
    with pytest.raises(UserError, match="isn't a PDF where the inventory saw it"):
        review.row_crop_png(cfg, fx.data_root, "pa", DOC, "lab_results", 0)
    assert review.row_crop_boxes(cfg, DOC, [("lab_results", 0, 1, _lab("Glucose", 92.0))]) == {}


# ---- dates printed day first ------------------------------------------------------------------------------------


def _page(*lines: str) -> dict[int, list[Word]]:
    return {1: [Word(w, 1.0, (60.0 * x, 20.0 * y, 60.0 * x + 50, 20.0 * y + 10)) for y, line in enumerate(lines) for x, w in enumerate(line.split())]}


@pytest.mark.parametrize("lines", [
    ("Collected: 05/03/2025", "Reported: 14/03/2025"),
    ("Collected: 05/03/2025 08:10", "DOB: 25/12/1980"),
    ("Collected: 05.03.2025", "Printed: 14.03.2025"),
    ("Collected: 05/03/25", "Printed: 14/03/25"),
    ("Collected: 05-03-2025", "Printed: 14/03/2025"),
    ("Period 05/03/2025 / 14/03/2025",),
    ("Period 05/03/2025-14/03/2025",),
    ("Collected: 05/03/2025", "Reported: 05/14/2025", "Received: 24/10/2025"),  # both orders: unclear, so a person looks
    ("Collected: 05 / 03 / 2025", "Printed: 14/03/2025T09:30"),
    ("Collected: 05/03/2025", "DOB: 02/01/1990"),  # a known birth date, 2 January
])
def test_a_document_that_shows_days_first_has_its_dates_doubted(lines):
    assert prints_days_first(_page(*lines), birth_dates={"1990-01-02"})


@pytest.mark.parametrize("lines", [
    ("Collected: 05/03/2025", "Reported: 05/04/2025"),  # nothing shows the order
    ("Collected: 05/03/2025", "Reported: 05/14/2025", "DOB: 12/25/1980"),
    ("Collected: 05/03/2025", "Reported: 05/14/2025", "Accession 24-10-2011"),  # an ID shaped like a date
    ("Collected: 05/03/2025", "Reported: 05/04/2025", "Accession 24-10-2011"),
    ("Collected: 05/03/2025", "DOB: 01/02/1990"),  # 2 January, month first
    ("Collected: 05/03/2025", "DOB: 03/04/1971"),  # not a birth date we know
    ("Collected: 05/03/2025", "Phone 555-13-10-2020 lot 1.14.03.2025 ratio 14/03"),
    ("Collected: 05/03/2025", "Accession 24-10-2999", "Range 13-17 mmol/L"),
    ("Collected: 14/03/2025", "Reported: 15/03/2025"),  # no date can be misread: each stays as printed
    ("Collected: 05/05/2025", "Reported: 14/05/2025"),  # the same day either way
    ("Collected: 2025-03-05", "Reported: 14/03/2025"),
])
def test_an_ordinary_report_is_not_doubted(lines):
    assert not prints_days_first(_page(*lines), birth_dates={"1990-01-02"})


def test_every_row_of_such_a_document_is_flagged():
    words = _page("Collected: 05/03/2025", "Reported: 14/03/2025", "Glucose 91")
    lab, weight = {"page": 1, "analyte": "Glucose", "value": "91", "collected_at": "05/03/2025"}, {"page": 1, "name": "Weight", "value": "70", "measured_at": None}
    checks, _ = check_dates([lab], [weight], words)
    assert [(c.table, c.index) for c in checks if c.kind == "day_first_dates"] == [("lab_results", 0), ("measurements", 0)]


@pytest.mark.parametrize("reported, held", [("14/03/2025", True), ("03/14/2025", False)])
def test_extract_does_not_read_a_day_first_report_automatically(fx, reported, held):
    root = fx.data_root
    _reviewed_seed(root)
    _qualify(root, model="fake-1")
    path, collected = fx.base / "synthetic_report.pdf", "05/03/2025" if held else "03/14/2025"
    with pymupdf.open() as doc:
        page = doc.new_page(width=612, height=792)
        lines = ("SynthLab", f"Collected: {collected}", f"Reported: {reported}", "Glucose   91   mg/dL   70-99")
        for n, line in enumerate(lines):
            page.insert_text((40, 72 + 22 * n), line, fontsize=10)
        doc.save(path)
    sha = inventory.sha256_file(path)
    entry = inventory.Entry(doc_id=sha[:16], root="pa1", path=path.name, sha256=sha, kind="pdf", format="pdf", pages=1, page_kinds=["digital"],
                            author="provider")
    inventory.write(fx.ctx.load(), inventory.Inventory(entries={entry.doc_id: entry}))
    reply = {"doc_type": "lab_report", "facility": "SynthLab", "doc_date": collected, "lab_results": [
        {"page": 1, "analyte": "Glucose", "value": "91", "unit": "mg/dL", "ref_range": "70-99", "collected_at": collected}]}
    rep = extract.ExtractReport()
    scrub = Scrubber.from_identities(root / "private" / "identities.json")
    extract.extract_document(path, entry, "pa", root, FakeTranscriber({sha: reply}, model="fake-1"), scrub, None, rep, None, auto_read=True)
    assert rep.auto_read == (0 if held else 1)
    staging = json.loads(review.staging_path(root, "pa", entry.doc_id).read_text(encoding="utf-8"))
    kinds = {c["kind"] for c in staging["checks"]}
    assert ("day_first_dates" in kinds) == held
    if held:
        assert staging["record"]["lab_results"][0]["collected_at"] == "2025-05-03"  # stored month first, as decided (D-4)
        _state, c = _client(fx)
        text = c.get(f"/review/pa/{entry.doc_id}").text
        assert "A date on this document only makes sense day first" in text and review.CHECK_LABELS["day_first_dates"].replace("'", "&#39;") in text
