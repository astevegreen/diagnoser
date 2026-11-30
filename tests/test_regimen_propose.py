"""`diagnoser regimen propose` (run 2 item 12): an agent's proposal changes nothing until the owner confirms it on the page."""

import json
import sqlite3

import pytest
from conftest import confirm_settings

from diagnoser import events, regimen, regimen_propose
from diagnoser.cli import ALLOWLIST
from diagnoser.rebuild import build, run_rebuild

STATIN = "it-00000000000000a1"
DOC = "e" * 16


@pytest.fixture
def pfx(fx):
    """A logged statin for `pa`, one verified document, the settings confirmed and the cache built."""
    events.append(fx.data_root, "pa", "desktop", events.new(regimen.ADDED, "2026-01-01T09:00:00Z", item_id=STATIN, name="Atorvastatin",
                                                           item_kind="rx", ingredients=["atorvastatin"]))
    events.append(fx.data_root, "pa", "desktop", events.new(regimen.STARTED, "2026-01-01T09:01:00Z", item_id=STATIN, date="2024-01-10",
                                                           precision="day", dose_amount=10, dose_unit="mg"))
    doc = {"doc_id": DOC, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1, "lab_results": []}
    (fx.data_root / "verified" / "pa" / f"{DOC}.json").write_text(json.dumps(doc), encoding="utf-8")
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _rows(fx, sql, *args):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def _log_state(fx):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return (conn.execute("SELECT * FROM regimen_items").fetchall(), conn.execute("SELECT * FROM regimen_periods").fetchall(),
                [(p["name_entered"], p["dose_amount"]) for p in regimen.regimen_on(conn, "pa", "2025-06-01")])
    finally:
        conn.close()


def test_a_proposal_alone_leaves_the_log_and_regimen_on_unchanged(pfx, run):
    before = _log_state(pfx)
    code, out, err = run(pfx.ctx, "regimen", "propose", "pa", "Vitamin D3", "--kind", "supplement", "--ingredient", "cholecalciferol",
                         "--dose", "1000", "--unit", "IU", "--start", "2019", "--doc", DOC)
    assert code == 0, err
    assert "pa" in out and "Vitamin" not in out  # tokens and counts only
    counts, _ = run_rebuild(pfx.ctx, pfx.cfg)
    assert _log_state(pfx) == before == ([before[0][0]], before[1], [("Atorvastatin", 10.0)])
    assert (counts["regimen_proposals"], counts["regimen_proposals_skipped"]) == (1, 0)
    (kind, status, proposal), = _rows(pfx, "SELECT kind, status, proposal FROM reconciliation_items WHERE kind = 'proposed'")
    proposal = json.loads(proposal)
    assert (kind, status, proposal["by"]) == ("proposed", "open", "agent")
    assert proposal["proposal_id"].startswith("pr-") and proposal["entry"] == {
        "name": "Vitamin D3", "item_kind": "supplement", "ingredients": ["cholecalciferol"], "dose_amount": 1000.0, "dose_unit": "IU",
        "start": {"date": "2019", "precision": "year"}, "doc_id": DOC}


def test_the_proposal_id_is_the_same_on_every_rebuild(pfx, run):
    run(pfx.ctx, "regimen", "propose", "pa", "Ibuprofen", "--kind", "otc", "--start", "2025-03", "--stop", "2025-04")
    run_rebuild(pfx.ctx, pfx.cfg)
    first = _rows(pfx, "SELECT proposal FROM reconciliation_items WHERE kind = 'proposed'")
    run_rebuild(pfx.ctx, pfx.cfg)
    assert _rows(pfx, "SELECT proposal FROM reconciliation_items WHERE kind = 'proposed'") == first


@pytest.mark.parametrize("argv, words", [
    (["pz", "Ibuprofen"], "profile"),  # not in the cache
    (["pa", "Ibuprofen", "--start", "March 2025"], "YYYY"),
    (["pa", "Ibuprofen", "--start", "2025-02-30"], "real date"),
    (["pa", "Ibuprofen", "--start", "2025-04", "--stop", "2025-03"], "before the start"),
    (["pa", "Ibuprofen", "--dose", "-5"], "positive"),
    (["pa", " "], "name"),
    (["pa", "Ibuprofen", "--doc", "f" * 16], "doc_id"),  # no such document
    (["pa", "Ibuprofen", "--doc", "not-a-doc"], "doc_id"),
    (["pb", "Ibuprofen", "--doc", DOC], "doc_id"),  # another profile's document
])
def test_propose_refuses_what_wouldnt_fit_and_writes_nothing(pfx, run, argv, words):
    code, _, err = run(pfx.ctx, "regimen", "propose", *argv)
    assert code == 2 and words in err
    run_rebuild(pfx.ctx, pfx.cfg)
    assert _rows(pfx, "SELECT COUNT(*) FROM reconciliation_items WHERE kind = 'proposed'") == [(0,)]


def test_propose_needs_the_settings_gate(fx, run):
    run_rebuild(fx.ctx, fx.cfg)
    code, _, _ = run(fx.ctx, "regimen", "propose", "pa", "Ibuprofen")
    assert code == 3


def _event(fx, ts, **fields):
    events.append(fx.data_root, "pa", "desktop", events.new(regimen_propose.PROPOSED, ts, **fields))


def test_rebuild_skips_a_proposal_that_doesnt_fit(pfx):
    good = {"name": "Ibuprofen", "item_kind": "otc", "start": {"date": None, "precision": "unknown"}}
    _event(pfx, "2026-02-01T00:00:00Z", proposal_id="pr-00000000000000aa", by="agent", entry=good)
    _event(pfx, "2026-02-01T00:01:00Z", proposal_id="pr-00000000000000aa", by="agent", entry=good)  # id used twice
    _event(pfx, "2026-02-01T00:02:00Z", proposal_id="pr-1", by="agent", entry=good)
    _event(pfx, "2026-02-01T00:03:00Z", proposal_id="pr-00000000000000bb", by="agent", entry=good | {"item_kind": "drug"})
    _event(pfx, "2026-02-01T00:04:00Z", proposal_id="pr-00000000000000cc", by="agent", entry="Ibuprofen")
    _event(pfx, "2026-02-01T00:05:00Z", proposal_id="pr-00000000000000dd", by="agent", entry=good | {"dose_amount": True})
    _event(pfx, "2026-02-01T00:06:00Z", proposal_id="pr-00000000000000ee", by="agent", entry=good | {"doc_id": "f" * 16})  # no such doc
    _event(pfx, "2026-02-01T00:07:00Z", proposal_id="pr-00000000000000ff", by="agent", entry=good | {"doc_id": DOC})  # pa's own: kept
    conn = sqlite3.connect(":memory:")
    try:
        counts = build(conn, pfx.data_root)
        assert (counts["regimen_proposals"], counts["regimen_proposals_skipped"]) == (2, 6)
        assert counts["regimen_events_skipped"] == 0  # the log's replay never sees them
    finally:
        conn.close()


def test_the_rebuild_summary_counts_proposals(pfx, run):
    run(pfx.ctx, "regimen", "propose", "pa", "Ibuprofen")
    code, out, _ = run(pfx.ctx, "rebuild")
    assert code == 0 and "1 agent proposal(s) waiting on the page" in out


def test_the_help_says_the_owner_confirms_on_the_page():
    assert "confirms it on the page" in ALLOWLIST["regimen"][1]
