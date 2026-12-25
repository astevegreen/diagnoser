"""Tests for per-row trust tiers, reading blocks, qualifications, and rebuild derivation (v2 plan §3)."""

from __future__ import annotations

import json
import sqlite3
import types
from pathlib import Path

import pytest

from diagnoser import events, reading_testset, rebuild, records, rowkey, trust
from diagnoser.config import ConfigError, MachineConfig
from diagnoser.errors import UserError


def _write_doc(root: Path, profile: str, doc_id: str, rec: dict) -> None:
    d = root / "verified" / profile
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{doc_id}.json").write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")


def _lab(name: str = "Glucose", val: float = 95.0, *, low: float | None = 70.0, high: float | None = 99.0,
         ref_text: str | None = None, collected: str = "2026-03-01", page: int = 1, vendor: str = "SynthLab") -> dict:
    row: dict = {
        "page": page,
        "collected_at": collected,
        "vendor": vendor,
        "analyte_raw": name,
        "value_raw": str(val),
        "value_num": val,
        "unit_raw": "mg/dL",
    }
    if low is not None:
        row["ref_low"] = low
    if high is not None:
        row["ref_high"] = high
    if ref_text is not None:
        row["ref_text"] = ref_text
    return row


def _auto_doc(doc_id: str, labs: list[dict], *, checks: list[dict] | None = None, unread_pages: list[int] | None = None,
              candidate_dates_count: int = 1, source_kind: str = "digital", authored_by: str = "provider",
              facility: str = "SynthLab", second_reader: str | None = None, second_model: str | None = None,
              second_agreed: list[list] | None = None, **extra) -> dict:
    reading: dict = {
        "reader": "gemini",
        "model": "test-model-1",
        "prompt_version": "p1",
        "checks_version": trust.CHECKS_VERSION,
        "checks": checks or [],
        "unread_pages": unread_pages or [],
        "candidate_dates_count": candidate_dates_count,
        "lab_key": "synthlab",
    }
    if second_reader is not None:
        reading["second_reader"] = second_reader
    if second_model is not None:
        reading["second_model"] = second_model
    if second_agreed is not None:
        reading["second_reader_agreed"] = second_agreed
    rec = {
        "doc_id": doc_id,
        "source_kind": source_kind,
        "doc_type": "lab_report",
        "doc_date": "2026-03-01",
        "facility": facility,
        "pages": 1,
        "authored_by": authored_by,
        "revision": 1,
        "machine": "desktop",
        "lab_results": labs,
        "reading": reading,
    }
    rec.update(extra)
    return rec


def _reviewed_doc(doc_id: str, facility: str = "SynthLab") -> dict:
    return {
        "doc_id": doc_id,
        "source_kind": "digital",
        "doc_type": "lab_report",
        "doc_date": "2026-01-10",
        "facility": facility,
        "pages": 1,
        "authored_by": "provider",
        "revision": 1,
        "machine": "desktop",
        "verified_at": "2026-01-11T10:00:00Z",
        "lab_results": [_lab("Sodium", 140.0, low=136.0, high=145.0, collected="2026-01-10", vendor=facility)],
    }


def _qualify(root: Path, *, second_reader: str | None = None, second_model: str | None = None, passed: bool = True) -> None:
    trust.record_qualification(
        root,
        reader="gemini",
        model="test-model-1",
        prompt_version="p1",
        checks_version=trust.CHECKS_VERSION,
        passed=passed,
        second_reader=second_reader,
        second_model=second_model,
    )


def _rebuild(root: Path, *, auto_read: bool) -> tuple[sqlite3.Connection, dict[str, int]]:
    conn = sqlite3.connect(":memory:")
    counts = rebuild.build(conn, root, auto_read=auto_read)
    return conn, counts


def test_config_auto_read_digital_labs_default_off_and_roundtrip():
    cfg = MachineConfig()
    assert cfg.auto_read_digital_labs is False
    parsed = MachineConfig.from_toml(cfg.to_toml())
    assert parsed.auto_read_digital_labs is False
    cfg.auto_read_digital_labs = True
    assert MachineConfig.from_toml(cfg.to_toml()).auto_read_digital_labs is True
    with pytest.raises(ConfigError, match="true or false"):
        MachineConfig.from_toml('[extract]\nauto_read_digital_labs = "yes"\n')


def test_reading_block_validation_and_rowkey_stamp_stability():
    base = _auto_doc("aaaa1111bbbb2222", [_lab()])
    records.check_document("aaaa1111bbbb2222", base)

    without_reading = {k: v for k, v in base.items() if k != "reading"}
    assert rowkey.stamp(base) == rowkey.stamp(without_reading)

    bad = dict(base)
    bad["reading"] = dict(base["reading"], extra_field="nope")
    with pytest.raises(UserError, match="unknown key"):
        records.check_document("aaaa1111bbbb2222", bad)

    bad2 = dict(base)
    bad2["reading"] = dict(base["reading"], unread_pages=[0])
    with pytest.raises(UserError, match="unread_pages"):
        records.check_document("aaaa1111bbbb2222", bad2)


def test_all_section_3_2_rules_and_out_of_range_allowed(fx):
    root = fx.data_root
    _write_doc(root, "pa", "0000111122223333", _reviewed_doc("0000111122223333"))
    _qualify(root)

    # out_of_range alone MUST NOT hold a row; blocking check holds only its row
    auto = _auto_doc(
        "aaaa1111bbbb2222",
        [
            _lab("Glucose", 140.0),  # out_of_range only -> auto_read
            _lab("Sodium", 140.0, low=136.0, high=145.0),  # blocking check -> needs_review
            _lab("ANA", 1.0, low=None, high=None, ref_text=None),  # no ref range -> needs_review
        ],
        checks=[
            {"kind": "out_of_range", "table": "lab_results", "index": 0},
            {"kind": "value_is_ref_bound", "table": "lab_results", "index": 1},
        ],
    )
    _write_doc(root, "pa", "aaaa1111bbbb2222", auto)

    # Scan is never auto-read
    _write_doc(root, "pa", "bbbb1111cccc2222", _auto_doc("bbbb1111cccc2222", [_lab("Potassium", 4.1, low=3.5, high=5.1)], source_kind="scan"))
    # Self-authored is never auto-read
    _write_doc(root, "pa", "cccc1111dddd2222", _auto_doc("cccc1111dddd2222", [_lab("Calcium", 9.4, low=8.6, high=10.3)], authored_by="self"))
    # Wrong person holds every row
    _write_doc(
        root,
        "pa",
        "dddd1111eeee2222",
        _auto_doc("dddd1111eeee2222", [_lab("Albumin", 4.2, low=3.5, high=5.0)], checks=[{"kind": "wrong_person"}]),
    )
    # Unread page holds rows on that page
    _write_doc(
        root,
        "pa",
        "eeee1111ffff2222",
        _auto_doc("eeee1111ffff2222", [_lab("Chloride", 101.0, low=98.0, high=107.0, page=1)], unread_pages=[1]),
    )

    # OFF by default -> all auto-read doc rows are held back
    conn_off, counts_off = _rebuild(root, auto_read=False)
    try:
        assert counts_off["auto_read_rows"] == 0
        assert counts_off["held_rows"] == 7
        assert conn_off.execute("SELECT COUNT(*) FROM lab_results WHERE doc_id = 'aaaa1111bbbb2222'").fetchone()[0] == 0
    finally:
        conn_off.close()

    # ON -> only Glucose (out_of_range) from aaaa1111bbbb2222 is auto_read
    conn_on, counts_on = _rebuild(root, auto_read=True)
    try:
        assert counts_on["auto_read_rows"] == 1
        assert counts_on["held_rows"] == 6
        rows = conn_on.execute("SELECT analyte_raw, trust FROM lab_results WHERE doc_id = 'aaaa1111bbbb2222'").fetchall()
        assert rows == [("Glucose", trust.AUTO_READ)]
        doc_stats = conn_on.execute("SELECT auto_read_rows, held_rows FROM documents WHERE doc_id = 'aaaa1111bbbb2222'").fetchone()
        assert doc_stats == (1, 2)
        # row_keys matches SQLite row ids 1-to-1
        rk_rows = conn_on.execute("SELECT row_id FROM row_keys WHERE tbl = 'lab_results' AND doc_id = 'aaaa1111bbbb2222'").fetchall()
        lab_ids = conn_on.execute("SELECT id FROM lab_results WHERE doc_id = 'aaaa1111bbbb2222'").fetchall()
        assert rk_rows == lab_ids
    finally:
        conn_on.close()


def test_second_reader_promotes_known_gaps_only_when_pair_qualified(fx):
    root = fx.data_root
    _write_doc(root, "pa", "0000111122223333", _reviewed_doc("0000111122223333"))
    _qualify(root)
    doc = _auto_doc(
        "aaaa1111bbbb2222",
        [_lab("Ferritin", 45.0, low=None, high=None)],
        candidate_dates_count=2,
        second_reader="local",
        second_model="second-model-1",
        second_agreed=[["lab_results", 0]],
    )
    _write_doc(root, "pa", "aaaa1111bbbb2222", doc)

    # Without pair qualification -> held
    conn1, _ = _rebuild(root, auto_read=True)
    try:
        assert conn1.execute("SELECT held_rows, auto_read_rows FROM documents WHERE doc_id = 'aaaa1111bbbb2222'").fetchone() == (1, 0)
    finally:
        conn1.close()

    # With pair qualification -> promoted
    _qualify(root, second_reader="local", second_model="second-model-1", passed=True)
    conn2, _ = _rebuild(root, auto_read=True)
    try:
        assert conn2.execute("SELECT held_rows, auto_read_rows FROM documents WHERE doc_id = 'aaaa1111bbbb2222'").fetchone() == (0, 1)
    finally:
        conn2.close()


def test_row_confirmed_survives_switch_off_and_row_rejected_suspends_lab_model(fx):
    root = fx.data_root
    _write_doc(root, "pa", "0000111122223333", _reviewed_doc("0000111122223333"))
    _qualify(root)
    doc = _auto_doc(
        "aaaa1111bbbb2222",
        [_lab("Glucose", 90.0), _lab("Calcium", 9.2, low=8.6, high=10.3)],
    )
    _write_doc(root, "pa", "aaaa1111bbbb2222", doc)
    keys = rowkey.keys(doc, "lab_results")

    # Confirm row 0 -> survives auto_read=False
    events.append(root, "pa", "desktop", events.new(trust.ROW_CONFIRMED, doc_id="aaaa1111bbbb2222", table="lab_results", row_key=keys[0]))
    conn_off, _ = _rebuild(root, auto_read=False)
    try:
        rows = conn_off.execute("SELECT analyte_raw, trust FROM lab_results WHERE doc_id = 'aaaa1111bbbb2222'").fetchall()
        assert rows == [("Glucose", trust.CONFIRMED)]
    finally:
        conn_off.close()

    # Reject row 1 -> suspends (synthlab, test-model-1), returning unconfirmed row to needs_review even when auto_read=True
    events.append(
        root,
        "pa",
        "desktop",
        events.new(trust.ROW_REJECTED, doc_id="aaaa1111bbbb2222", table="lab_results", row_key=keys[1], lab_key="synthlab", model="test-model-1"),
    )
    conn_on, _ = _rebuild(root, auto_read=True)
    try:
        rows = conn_on.execute("SELECT analyte_raw, trust FROM lab_results WHERE doc_id = 'aaaa1111bbbb2222'").fetchall()
        assert rows == [("Glucose", trust.CONFIRMED)]
        assert conn_on.execute("SELECT held_rows FROM documents WHERE doc_id = 'aaaa1111bbbb2222'").fetchone()[0] == 1
    finally:
        conn_on.close()


def test_qualify_transcriber_passes_clean_and_fails_silent_error():
    case_by_text = {}
    for case in reading_testset.CASES:
        _pdf, words, _digest = reading_testset._render_pdf(case)
        text = "\n".join(" ".join(line) for line in reading_testset.printed_lines(words))
        case_by_text[text] = case

    class CleanTranscriber:
        def transcribe(self, req):
            c = case_by_text[req.pages[0].text_layer]
            return types.SimpleNamespace(labs=list(c.truth))

    res_ok = reading_testset.qualify_transcriber(CleanTranscriber(), model="m-clean", prompt_version="p1")
    assert res_ok.passed is True
    assert res_ok.silent_errors == ()
    assert res_ok.false_alarms == ()

    class SilentBugTranscriber:
        def transcribe(self, req):
            c = case_by_text[req.pages[0].text_layer]
            rows = [dict(r) for r in c.truth]
            if c.id == "no_reference_ranges":
                rows = rows[:-1]  # missing row with no ref range -> known silent gap
            return types.SimpleNamespace(labs=rows)

    res_bad = reading_testset.qualify_transcriber(SilentBugTranscriber(), model="m-bad", prompt_version="p1")
    assert res_bad.passed is False
    assert any("no_reference_ranges" in e for e in res_bad.silent_errors)

    # Wrong unit alone must be caught as a silent error (even if not in value/date)
    class BadUnitTranscriber:
        def transcribe(self, req):
            c = case_by_text[req.pages[0].text_layer]
            rows = [dict(r) for r in c.truth]
            if c.id == "single_date_panel":
                rows[0]["unit"] = "mmol/L"
            return types.SimpleNamespace(labs=rows)

    res_unit = reading_testset.qualify_transcriber(BadUnitTranscriber(), model="m-unit", prompt_version="p1")
    assert res_unit.passed is False
    assert any("single_date_panel" in e for e in res_unit.silent_errors)

    # Pair mode: if both readers silently drop one row while second catches another, still fails
    class DropOneTranscriber:
        def transcribe(self, req):
            c = case_by_text[req.pages[0].text_layer]
            rows = [dict(r) for r in c.truth]
            if c.id == "no_reference_ranges":
                rows = rows[:1]
            return types.SimpleNamespace(labs=rows)

    class DropSameLastTranscriber:
        def transcribe(self, req):
            c = case_by_text[req.pages[0].text_layer]
            rows = [dict(r) for r in c.truth]
            if c.id == "no_reference_ranges":
                rows = rows[:-1]
            return types.SimpleNamespace(labs=rows)

    res_pair_miss = reading_testset.qualify_transcriber(
        DropOneTranscriber(),
        model="m1",
        prompt_version="p1",
        second_transcriber=DropSameLastTranscriber(),
        second_model="m2",
    )
    assert res_pair_miss.passed is False
    assert any("no_reference_ranges" in e for e in res_pair_miss.silent_errors)


def test_layout_allows_qualifications_and_fail_closed_checks_and_query_columns(fx):
    from diagnoser import layout, query

    root = fx.data_root
    _write_doc(root, "pa", "0000111122223333", _reviewed_doc("0000111122223333"))
    _qualify(root)
    rep = layout.check_layout(root)
    assert rep.ok, rep.details()

    # Document-level and page-level checks (missing table/index) fail closed
    _write_doc(
        root,
        "pa",
        "aaaa1111bbbb2222",
        _auto_doc(
            "aaaa1111bbbb2222",
            [_lab("Glucose", 91.0, page=1), _lab("Sodium", 140.0, low=136.0, high=145.0, page=2)],
            checks=[{"kind": "page_has_no_words", "page": 1}],
        ),
    )
    counts, _ = rebuild.run_rebuild(fx.ctx, fx.ctx.load())
    assert counts["profiles"] >= 1

    cfg = fx.ctx.load()
    cfg.auto_read_digital_labs = True
    fx.ctx.save(cfg)
    counts2, _ = rebuild.run_rebuild(fx.ctx, cfg)
    assert counts2["auto_read_rows"] == 1
    assert counts2["held_rows"] == 1

    # query.py exposes trust/held_rows/auto_read_rows and never reading
    assert "reading" not in query.READABLE["documents"]
    assert "held_rows" in query.READABLE["documents"]
    assert "auto_read_rows" in query.READABLE["documents"]
    assert "trust" in query.READABLE["lab_results"]
    assert "trust" in query.READABLE["measurements"]


def test_sample_rows_and_revision_lineage_in_from_events():
    # Doc id starting with 00000000 has int % 10 == 0 -> sampled
    doc_id = "00000000aaaabbbb"
    doc = _auto_doc(doc_id, [_lab("Glucose", 91.0), _lab("Sodium", 140.0, low=136.0, high=145.0)])
    tiers = {"lab_results": [trust.AUTO_READ, trust.AUTO_READ]}
    picked = trust.sample_rows(doc_id, doc, tiers, rate=10, max_rows=5)
    assert len(picked) == 2
    assert picked[0][0] == "lab_results" and picked[0][1] == 0

    # row_confirmed follows a value fix across document_revised
    old_key = rowkey.keys(doc, "lab_results")[0]
    rev2 = dict(doc, revision=2, lab_results=[_lab("Glucose", 92.0), _lab("Sodium", 140.0, low=136.0, high=145.0)])
    rev_ev = {
        "kind": rowkey.REVISED,
        "doc_id": doc_id,
        "from": rowkey.stamp(doc),
        "to": rowkey.stamp(rev2),
        "rows": rowkey.renames(doc, rev2, {}),
    }
    conf_ev = {"kind": trust.ROW_CONFIRMED, "doc_id": doc_id, "table": "lab_results", "row_key": old_key}
    confirmed, suspended = trust.from_events([(1, conf_ev), (1, rev_ev)], {doc_id: rev2})
    assert confirmed == {(1, doc_id, "lab_results"): {0}}
    assert suspended == set()
