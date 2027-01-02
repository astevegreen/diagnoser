"""Tests for PR B3: tiered-trust consumers, brief/sample confirmation UI, and Setup toggle."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser import brief, evidence, followups, possibilities, rebuild, rowkey, trends, trust
from diagnoser.contract import PROMPT_VERSION
from diagnoser.errors import UserError
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 54344
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _lab(name: str = "Glucose", val: float = 120.0, *, loinc: str | None = "2345-7", low: float = 70.0, high: float = 99.0,
         collected: str = "2026-03-14", flag: str = "H", unit: str = "mg/dL") -> dict:
    row = {
        "page": 1,
        "collected_at": collected,
        "vendor": "SynthLab",
        "analyte_raw": name,
        "value_raw": str(val),
        "value_num": val,
        "unit_raw": unit,
        "ref_low": low,
        "ref_high": high,
        "flag": flag,
    }
    if loinc is not None:
        row["loinc"] = loinc
    return row


def _reviewed_seed(root: Path, doc_id: str = "0000111122223333", labs: list[dict] | None = None) -> None:
    _write_json(
        root / "verified" / "pa" / f"{doc_id}.json",
        {
            "doc_id": doc_id,
            "source_kind": "digital",
            "doc_type": "lab_report",
            "doc_date": "2026-01-10",
            "facility": "SynthLab",
            "pages": 1,
            "authored_by": "provider",
            "revision": 1,
            "machine": "desktop",
            "verified_at": "2026-01-11T10:00:00Z",
            "lab_results": labs if labs is not None else [_lab("Sodium", 140.0, loinc="2951-2", low=136.0, high=145.0, collected="2026-01-10", flag="", unit="mmol/L")],
        },
    )


def _auto_doc(root: Path, doc_id: str, labs: list[dict], *, checks: list[dict] | None = None, doc_date: str = "2026-03-14") -> dict:
    vrec = {
        "doc_id": doc_id,
        "source_kind": "digital",
        "doc_type": "lab_report",
        "doc_date": doc_date,
        "facility": "SynthLab",
        "pages": 1,
        "authored_by": "provider",
        "revision": 1,
        "machine": "desktop",
        "lab_results": labs,
        "reading": {
            "reader": "gemini",
            "model": "test-model-1",
            "prompt_version": PROMPT_VERSION,
            "checks_version": trust.CHECKS_VERSION,
            "checks": checks or [],
            "unread_pages": [],
            "candidate_dates_count": 1,
            "lab_key": "synthlab",
        },
    }
    _write_json(root / "verified" / "pa" / f"{doc_id}.json", vrec)
    _write_json(
        root / "staging" / "pa" / f"{doc_id}.json",
        {
            "doc_id": doc_id,
            "profile": "pa",
            "sha256": "a" * 64,
            "status": "auto_read",
            "checks": checks or [],
            "record": {k: v for k, v in vrec.items() if k not in ("revision", "machine", "reading")},
        },
    )
    return vrec


def _qualify(root: Path) -> None:
    trust.record_qualification(
        root,
        reader="gemini",
        model="test-model-1",
        prompt_version=PROMPT_VERSION,
        checks_version=trust.CHECKS_VERSION,
        passed=True,
    )


def _client(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert c.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return state, c


def test_dedup_priority_confirmed_beats_imported_beats_auto_read(fx):
    root = fx.data_root
    _qualify(root)
    # Confirmed row
    _reviewed_seed(root, "0000111122223333", labs=[_lab("Glucose", 95.0, collected="2026-03-14", flag="")])
    # Imported FHIR row (same value)
    _write_json(
        root / "verified" / "pa" / "1111222233334444.json",
        {
            "doc_id": "1111222233334444",
            "source_kind": "fhir",
            "doc_type": "lab_report",
            "doc_date": "2026-03-14",
            "pages": 1,
            "revision": 1,
            "machine": "desktop",
            "lab_results": [_lab("Glucose", 95.0, collected="2026-03-14", flag="")],
        },
    )
    # Auto-read row (same value) + disagreeing auto-read row (112.0)
    _auto_doc(
        root,
        "2222333344445555",
        [
            _lab("Glucose", 95.0, collected="2026-03-14", flag=""),
            _lab("LDL", 112.0, loinc="2089-1", low=0.0, high=99.0, collected="2026-03-14", flag="H"),
        ],
    )
    _write_json(
        root / "verified" / "pa" / "3333444455556666.json",
        {
            "doc_id": "3333444455556666",
            "source_kind": "fhir",
            "doc_type": "lab_report",
            "doc_date": "2026-03-14",
            "pages": 1,
            "revision": 1,
            "machine": "desktop",
            "lab_results": [_lab("LDL", 145.0, loinc="2089-1", low=0.0, high=99.0, collected="2026-03-14", flag="H")],
        },
    )

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        rebuild.build(conn, root, auto_read=True)
        gluc = conn.execute(
            "SELECT doc_id, trust, duplicate_of FROM lab_results WHERE loinc = '2345-7' ORDER BY doc_id"
        ).fetchall()
        canon = [r for r in gluc if r["duplicate_of"] is None]
        assert len(canon) == 1
        assert canon[0]["doc_id"] == "0000111122223333"
        assert canon[0]["trust"] == trust.CONFIRMED

        # Disagreement stays separate (duplicate_of IS NULL)
        ldl = conn.execute("SELECT duplicate_of FROM lab_results WHERE loinc = '2089-1'").fetchall()
        assert all(r["duplicate_of"] is None for r in ldl)
    finally:
        conn.close()


def test_followups_and_ruling_out_ignore_auto_read(fx):
    from diagnoser import issues

    root = fx.data_root
    _qualify(root)
    _reviewed_seed(root, "0000111122223333")
    auto_id = "2222333344445555"
    _auto_doc(root, auto_id, [_lab("TSH", 2.1, loinc="3016-3", low=0.4, high=4.0, collected="2026-03-14", flag="", unit="mIU/L")])

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        rebuild.build(conn, root, auto_read=True)
        labs, _img, _proc, _other = followups._profile_records(conn, "pa")
        assert all(r[0] != auto_id for r in labs)
        later = followups.later_documents(conn, "pa", "0000111122223333")
        assert all(d["doc_id"] != auto_id for d in later)
    finally:
        conn.close()

    issues.act(root, "pa", {"action": "create", "title": "Fatigue"}, "desktop")
    with pytest.raises(UserError, match="auto-read document"):
        possibilities.act(
            root,
            "pa",
            {
                "action": "rule_out",
                "scope": "condition",
                "label": "Hypothyroidism",
                "basis": "labs",
                "reason": "TSH normal",
                "doc_id": auto_id,
                "page": "1",
            },
            "desktop",
        )


def test_trends_evidence_brief_confirm_and_setup_toggle(fx):
    root = fx.data_root
    _qualify(root)
    _reviewed_seed(root, "0000111122223333")
    auto_id = "00000000aaaabbbb"
    vrec = _auto_doc(
        root,
        auto_id,
        [
            _lab("Glucose", 142.0, loinc="2345-7", low=70.0, high=99.0, collected="2026-03-14", flag="H"),
            _lab("Calcium", 9.3, loinc="17861-6", low=8.6, high=10.3, collected="2026-03-14", flag=""),
        ],
        checks=[{"kind": "out_of_range", "table": "lab_results", "index": 0}],
    )
    # Add one blocked row on a second auto-read doc so held_rows > 0 too
    _auto_doc(
        root,
        "4444555566667777",
        [_lab("Potassium", 4.1, loinc="2823-3", low=3.5, high=5.1, collected="2026-03-15", flag="")],
        checks=[{"kind": "value_is_ref_bound", "table": "lab_results", "index": 0}],
    )

    cfg = fx.ctx.load()
    cfg.auto_read_digital_labs = True
    fx.ctx.save(cfg)
    rebuild.run_rebuild(fx.ctx, cfg)

    _, client = _client(fx)

    # 1. Trends shows held_rows banner + Auto-read badge
    r_trends = client.get("/trends?profile=pa")
    assert r_trends.status_code == 200
    assert 'id="trends-held-rows"' in r_trends.text
    assert "Auto-read" in r_trends.text

    # 2. evidence.build includes trust on rows and reading_trust counts
    from diagnoser import issues

    issues.act(root, "pa", {"action": "create", "title": "Thirst"}, "desktop")
    rebuild.run_rebuild(fx.ctx, cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        conn.row_factory = None
        issue_id = conn.execute("SELECT issue_id FROM issues WHERE title = 'Thirst'").fetchone()[0]
        pid = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pa'").fetchone()[0]
        bundle = evidence.build(conn, root, pid, "pa", issue_id, date.today().isoformat())
        assert bundle["reading_trust"]["held_rows"] == 1
        assert bundle["reading_trust"]["auto_read_rows"] >= 1
        assert any(
            r["trust"] == trust.AUTO_READ
            for g in bundle["labs"]
            for r in g["newest"]
        )
    finally:
        conn.close()

    # 3. Brief holds abnormal auto-read Glucose out of printed brief and offers confirm on /briefs
    brief_data = brief.current(root, fx.ctx.cache_db, "pa", date.today().isoformat(), stale_ok=True)
    assert brief_data["held_rows"] == 1
    assert all(r["name"] != "Glucose" for r in brief_data["sections"]["labs"]["rows"])
    assert any(r["name"] == "Glucose" for r in brief_data["sections"]["labs"]["needs_confirmation"])
    assert "held for review" in brief.render_html(brief_data)

    r_briefs = client.get("/briefs?profile=pa")
    assert r_briefs.status_code == 200
    assert 'id="confirm-brief-rows"' in r_briefs.text
    assert "Confirm value" in r_briefs.text

    # Confirm Glucose via POST /trust/pa/confirm-row -> now appears on printed brief
    rk_gluc = rowkey.keys(vrec, "lab_results")[0]
    r_conf = client.post(
        "/trust/pa/confirm-row",
        data={
            "doc_id": auto_id,
            "table": "lab_results",
            "row_key": rk_gluc,
            "source": "brief",
            "return_to": "briefs",
        },
        headers=POST,
    )
    assert r_conf.status_code == 303
    assert "msg=row_confirmed" in r_conf.headers["location"]
    brief_after = brief.current(root, fx.ctx.cache_db, "pa", date.today().isoformat(), stale_ok=True)
    assert any(r["name"] == "Glucose" for r in brief_after["sections"]["labs"]["rows"])

    # 4. Setup off-by-default switch toggles OFF and rebuilds without moving files
    r_on = client.post("/setup/auto-read", data={"auto_read_digital_labs": "on"}, headers=POST)
    assert r_on.headers["location"] == "/setup?msg=auto_read_on#auto-read"
    r_off = client.post("/setup/auto-read", data={}, headers=POST)
    assert r_off.status_code == 303
    assert "msg=auto_read_off" in r_off.headers["location"]
    assert fx.ctx.load().auto_read_digital_labs is False
    assert (root / "verified" / "pa" / f"{auto_id}.json").is_file()
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        assert trends.held_rows(conn, "pa") == 2  # Calcium + Potassium returned to review; Glucose stays confirmed
    finally:
        conn.close()


def test_brief_auto_read_never_masks_confirmed_abnormal_and_hidden_empties_pending(fx):
    root = fx.data_root
    _qualify(root)
    # Confirmed abnormal Glucose (2026-01-10) and confirmed abnormal ALT (2026-01-10)
    _reviewed_seed(
        root,
        "0000111122223333",
        labs=[
            _lab("Glucose", 145.0, loinc="2345-7", low=70.0, high=99.0, collected="2026-01-10", flag="H"),
            _lab("ALT", 88.0, loinc="1742-6", low=7.0, high=45.0, collected="2026-01-10", flag="H", unit="U/L"),
        ],
    )
    # Newer auto-read doc: normal Glucose (must NOT give all-clear), abnormal ALT (must NOT hide confirmed ALT),
    # and abnormal Calcium (only row, no held_rows on any doc -> the brief must still warn).
    _auto_doc(
        root,
        "00000000ccccdddd",
        [
            _lab("Glucose", 90.0, loinc="2345-7", low=70.0, high=99.0, collected="2026-03-14", flag=""),
            _lab("ALT", 95.0, loinc="1742-6", low=7.0, high=45.0, collected="2026-03-14", flag="H", unit="U/L"),
            _lab("Calcium", 11.2, loinc="17861-6", low=8.6, high=10.3, collected="2026-03-14", flag="H"),
        ],
        checks=[
            {"kind": "out_of_range", "table": "lab_results", "index": 1},
            {"kind": "out_of_range", "table": "lab_results", "index": 2},
        ],
    )
    cfg = fx.ctx.load()
    cfg.auto_read_digital_labs = True
    fx.ctx.save(cfg)
    rebuild.run_rebuild(fx.ctx, cfg)

    made = brief.current(root, fx.ctx.cache_db, "pa", date.today().isoformat(), stale_ok=True)
    assert made["held_rows"] == 0
    printed_names = {r["name"] for r in made["sections"]["labs"]["rows"]}
    pending_names = {r["name"] for r in made["sections"]["labs"]["needs_confirmation"]}
    assert "Glucose" in printed_names
    assert "ALT" in printed_names
    assert pending_names == {"ALT", "Calcium"}
    html = brief.render_html(made)
    assert "2 abnormal lab result(s) that nobody has checked against the report await confirmation" in html.split('<section id="labs">')[1].split("<table>")[0]  # above the results, not in a footer

    # When labs is hidden, needs_confirmation must be emptied too
    hidden = brief.current(root, fx.ctx.cache_db, "pa", date.today().isoformat(), hidden=("labs",), stale_ok=True)
    assert hidden["sections"]["labs"]["needs_confirmation"] == []
    assert "await confirmation" not in brief.render_html(hidden)


def test_reject_row_validation_sample_search_hover_setup_and_measurements_followup(fx, monkeypatch):
    from diagnoser import review, review_pages, setup_page
    from diagnoser.serve import search

    root = fx.data_root
    _qualify(root)
    _reviewed_seed(root, "0000111122223333")
    auto_id = "00000000eeeeffff"
    vrec = _auto_doc(
        root,
        auto_id,
        [
            _lab("Glucose", 92.0, loinc="2345-7", low=70.0, high=99.0, collected="2026-03-14", flag=""),
            _lab("Calcium", 9.4, loinc="17861-6", low=8.6, high=10.3, collected="2026-03-14", flag=""),
        ],
    )
    vrec["measurements"] = [
        {
            "page": 1,
            "kind": "heart_test",
            "name": "QRS duration",
            "value_raw": "92",
            "value_num": 92.0,
            "unit_raw": "ms",
            "ref_low": 60.0,
            "ref_high": 110.0,
            "measured_at": "2026-03-14",
        }
    ]
    _write_json(root / "verified" / "pa" / f"{auto_id}.json", vrec)
    # Add a silent-error counter event to verify setup_page.silent_error_summary and /setup rendering
    review.append_event(
        root,
        "pa",
        "desktop",
        {
            "id": "ev-counter-1",
            "ts": "2026-03-01T10:00:00Z",
            "kind": "document_verified",
            "doc_id": "0000111122223333",
            "unchecked_rows": 5,
            "unchecked_edits": 1,
            "rows_added": 2,
            "skipped_rows": 3,
        },
    )

    cfg = fx.ctx.load()
    cfg.auto_read_digital_labs = True
    fx.ctx.save(cfg)
    rebuild.run_rebuild(fx.ctx, cfg)

    state, client = _client(fx)

    # 1. followups._profile_records excludes auto_read measurements as well as labs
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        lab_recs, study_recs, _procs, _other = followups._profile_records(conn, "pa")
        assert all(doc_id != auto_id for doc_id, *_ in lab_recs)
        assert all(doc_id != auto_id for doc_id, *_ in study_recs)

        # 2. trends.figure() hover text includes Auto-read
        rows = trends.series(conn, "pa", "2345-7")
        fig = trends.figure("2345-7", rows)
        assert "Auto-read" in fig.to_json()
    finally:
        conn.close()

    # 3. serve/search.py tags auto-read labs and measurements
    import re

    ans_lab = search.run(state, root, "pa", [re.compile("Glucose", re.IGNORECASE)], date.today().isoformat())
    lab_details = [h.detail for g in ans_lab.groups for h in g.hits]
    assert any("Auto-read" in d for d in lab_details)
    ans_meas = search.run(state, root, "pa", [re.compile("QRS", re.IGNORECASE)], date.today().isoformat())
    meas_details = [h.detail for g in ans_meas.groups for h in g.hits]
    assert any("Auto-read" in d for d in meas_details)

    # 4. setup_page.silent_error_summary + GET /setup #auto-read
    summary = setup_page.silent_error_summary(root)
    assert summary == {"unchecked_rows": 5, "unchecked_edits": 1, "rows_added": 2, "skipped_rows": 3}
    r_setup = client.get("/setup")
    assert r_setup.status_code == 200
    assert 'id="auto-read"' in r_setup.text
    assert "5" in r_setup.text

    # 5. review.sample_items renders on /review when a doc is sampled
    rk0 = rowkey.keys(vrec, "lab_results")[0]
    monkeypatch.setattr(trust, "sample_rows", lambda did, rec, tiers: [("lab_results", 0, rk0)] if did == auto_id else [])
    r_rev = client.get("/review")
    assert r_rev.status_code == 200
    assert 'id="auto-read-sample"' in r_rev.text
    assert "No picture of this row could be made" in r_rev.text and "/crop/" not in r_rev.text  # there is no file behind it
    with monkeypatch.context() as m:
        m.setattr(review_pages, "row_crop_boxes", lambda _cfg, _did, rows: {(t, i): (0.0, 0.0, 9.0, 9.0) for t, i, _page, _row in rows})
        assert f'src="/review/pa/{auto_id}/crop/lab_results/0.png"' in client.get("/review").text

    # 6. Validation guards on /trust/{profile}/confirm-row and /reject-row
    r_trav = client.post(
        "/trust/pa/confirm-row",
        data={"doc_id": "../pb/00000000eeeeffff", "table": "lab_results", "row_key": rk0, "source": "sample"},
        headers=POST,
    )
    assert r_trav.status_code == 422
    r_bad_src = client.post(
        "/trust/pa/confirm-row",
        data={"doc_id": auto_id, "table": "lab_results", "row_key": rk0, "source": "bogus"},
        headers=POST,
    )
    assert r_bad_src.status_code == 422
    r_bad_tbl = client.post(
        "/trust/pa/reject-row",
        data={"doc_id": auto_id, "table": "conditions", "row_key": rk0},
        headers=POST,
    )
    assert r_bad_tbl.status_code == 422

    # 7. POST /setup/auto-read respects run_lock busy state and handles GateRefused
    assert state.run_lock.acquire(blocking=False)
    try:
        r_busy = client.post("/setup/auto-read", data={"auto_read_digital_labs": "on"}, headers=POST)
        assert r_busy.status_code == 303
        assert state.pop_setup_notice() is not None
    finally:
        state.run_lock.release()

    from diagnoser import gates
    from diagnoser.errors import GateRefused

    def _refuse(_ctx, _cfg, *, what=""):
        raise GateRefused("encryption is off")

    with monkeypatch.context() as m:
        m.setattr(gates, "check_encryption", _refuse)
        r_gate = client.post("/setup/auto-read", data={"auto_read_digital_labs": "on"}, headers=POST)
        assert r_gate.status_code == 303
        notice = state.pop_setup_notice()
        assert notice is not None and "encryption is off" in notice[1]

    # 8. POST /trust/pa/reject-row suspends (lab_key, model) and returns unconfirmed rows to Review
    r_rej = client.post(
        "/trust/pa/reject-row",
        data={"doc_id": auto_id, "table": "lab_results", "row_key": rk0, "reason": "wrong number"},
        headers=POST,
    )
    assert r_rej.status_code == 303
    assert "msg=row_rejected" in r_rej.headers["location"]
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        assert trends.held_rows(conn, "pa") == 3  # 2 labs + 1 measurement returned to review
    finally:
        conn.close()


def test_row_crop_png_reads_auto_read_verified_doc(fx):
    import pymupdf
    from diagnoser import inventory, review
    from diagnoser.inventory import Entry, Inventory, sha256_file

    root = fx.data_root
    raw_dir = fx.tmp_path / "raw_a" if hasattr(fx, "tmp_path") else root.parent / "raw_a"
    raw_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = raw_dir / "synth_lab.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Glucose 92 mg/dL 70-99")
    doc.save(pdf_path)
    doc.close()

    auto_id = "0000000099998888"
    _auto_doc(root, auto_id, [_lab("Glucose", 92.0, loinc="2345-7", low=70.0, high=99.0, collected="2026-03-14", flag="")])
    # Mark staging as already verified so row_crop_png MUST read verified/<profile>/<doc_id>.json
    sp = root / "staging" / "pa" / f"{auto_id}.json"
    staging = json.loads(sp.read_text(encoding="utf-8"))
    staging["status"] = "verified"
    _write_json(sp, staging)

    inv = Inventory(entries={
        auto_id: Entry(
            doc_id=auto_id,
            root="r1",
            path="synth_lab.pdf",
            sha256=sha256_file(pdf_path),
            size=pdf_path.stat().st_size,
            kind="pdf",
            format="pdf",
            pages=1,
            profile="pa",
        )
    })
    cfg = fx.ctx.load()
    cfg.raw_roots = {"r1": raw_dir}
    fx.ctx.save(cfg)
    inventory.write(cfg, inv)

    png = review.row_crop_png(cfg, root, "pa", auto_id, "lab_results", 0)
    assert png.startswith(b"\x89PNG")

    # Even with staging removed, GET /review/{profile}/{doc_id}/crop/... serves the auto-read verified crop
    sp.unlink()
    _, client = _client(fx)
    r_crop = client.get(f"/review/pa/{auto_id}/crop/lab_results/0.png")
    assert r_crop.status_code == 200
    assert r_crop.content.startswith(b"\x89PNG")


def test_setup_says_that_nothing_is_read_automatically_until_a_model_passes(fx):
    root = fx.data_root
    _state, client = _client(fx)
    assert 'id="auto-read-no-model"' in client.get("/setup").text
    r = client.post("/setup/auto-read", data={"auto_read_digital_labs": "on"}, headers=POST)
    assert r.headers["location"] == "/setup?msg=auto_read_no_model#auto-read"
    assert "no reading model has passed the test set yet" in client.get("/setup?msg=auto_read_no_model").text
    # A failed run, or a pass with an older prompt, is no pass.
    for prompt, passed in ((PROMPT_VERSION, False), ("an-older-prompt", True)):
        trust.record_qualification(root, reader="gemini", model="test-model-1", prompt_version=prompt, checks_version=trust.CHECKS_VERSION, passed=passed)
    assert 'id="auto-read-no-model"' in client.get("/setup").text
    _qualify(root)
    page = client.get("/setup").text
    assert 'id="auto-read-no-model"' not in page and "Reading models that passed the test set: <strong>1</strong>" in page
