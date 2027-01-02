"""Dropping one row of a verified document on the page, and restoring it (rowdrop.py; an owner action, PLAN §4.5)."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from diagnoser import (
    events, review_files, review_save, review_screen, review_words, rowdrop, rowdrop_page, rowkey, verifylock,
)
from diagnoser.errors import UserError
from diagnoser.fixtures import write_demo_history
from diagnoser.rebuild import dump_hash, run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8781
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
D1 = "d000000000000001"  # A1c, LDL, TSH
D3 = "d000000000000003"  # A1c, LDL, TSH and a follow-up


@pytest.fixture
def dfx(fx):
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _drops(fx, profile="pa"):
    folder = fx.data_root / "events" / profile
    lines = [json.loads(line) for p in sorted(folder.rglob("*.jsonl")) for line in p.read_text(encoding="utf-8").splitlines()] if folder.exists() else []
    return [ev for ev in lines if ev.get("kind") == rowdrop.KIND]


def _labs(fx, doc_id):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return [r[0] for r in conn.execute("SELECT analyte_raw FROM lab_results WHERE doc_id = ? ORDER BY id", (doc_id,))]
    finally:
        conn.close()


def _post(fx, doc_id, action, table="lab_results", row=0, profile="pa", headers=POST):
    try:  # the row's own name, as the page sends it
        key = rowkey.keys(json.loads(review_files.verified_path(fx.data_root, "pa", doc_id).read_text(encoding="utf-8")), table)[row]
    except IndexError:
        key = "none"
    return _client(fx).post(f"/review/{profile}/{doc_id}/rows", data={"action": action, "table": table, "row": str(row), "row_key": key}, headers=headers)


def _decide(fx, event):
    events.append(fx.data_root, "pa", "desktop", events.new(event.pop("kind"), "2026-11-30T12:00:00Z", **event))


def test_a_dropped_row_leaves_the_cache_on_rebuild_and_a_restore_brings_it_back(dfx):
    before = review_files.verified_path(dfx.data_root, "pa", D1).read_text(encoding="utf-8")
    r = _post(dfx, D1, "drop", row=1)
    assert r.status_code == 303 and r.headers["location"] == f"/review/pa/{D1}/rows?msg=row_dropped"
    (ev,) = _drops(dfx)
    assert {k: ev[k] for k in ("doc_id", "table", "row", "status")} == {"doc_id": D1, "table": "lab_results", "row": 1, "status": "dropped"}
    assert _labs(dfx, D1) == ["Hemoglobin A1c", "LDL cholesterol", "TSH"]  # the cache changes only on rebuild
    page = _client(dfx).get(f"/review/pa/{D1}/rows").text
    assert "dropped" in page and 'value="restore"' in page
    done = _client(dfx).get(r.headers["location"]).text
    assert "takes effect at the next" in done and "stay on their rows" in done
    run_rebuild(dfx.ctx, dfx.cfg)
    assert _labs(dfx, D1) == ["Hemoglobin A1c", "TSH"]
    assert review_files.verified_path(dfx.data_root, "pa", D1).read_text(encoding="utf-8") == before  # the file keeps the row
    first = dump_hash(dfx.ctx.cache_db)
    run_rebuild(dfx.ctx, dfx.cfg)
    assert dump_hash(dfx.ctx.cache_db) == first

    r = _post(dfx, D1, "restore", row=1)
    assert r.headers["location"].endswith("msg=row_restored")
    run_rebuild(dfx.ctx, dfx.cfg)
    assert _labs(dfx, D1) == ["Hemoglobin A1c", "LDL cholesterol", "TSH"]


def test_a_double_submit_appends_one_event(dfx):
    assert _post(dfx, D1, "drop", row=2).headers["location"].endswith("msg=row_dropped")
    assert _post(dfx, D1, "drop", row=2).headers["location"].endswith("msg=unchanged")
    assert len(_drops(dfx)) == 1
    assert _post(dfx, D1, "restore", row=0).headers["location"].endswith("msg=unchanged")  # never dropped
    assert len(_drops(dfx)) == 1


def test_another_profiles_row_is_refused(dfx):
    r = _post(dfx, D1, "drop", profile="pb")
    assert r.status_code == 303 and r.headers["location"] == "/trends"
    assert _drops(dfx, "pb") == [] and _drops(dfx) == []
    with pytest.raises(UserError, match="isn't verified"):
        rowdrop_page.act(dfx.data_root, "pb", D1, {"action": "drop", "table": "lab_results", "row": "0"}, "desktop")
    # An event in another profile's folder that names this document drops nothing.
    events.append(dfx.data_root, "pb", "desktop", events.new(rowdrop.KIND, doc_id=D1, table="lab_results", row=0, status="dropped"))
    run_rebuild(dfx.ctx, dfx.cfg)
    assert _labs(dfx, D1) == ["Hemoglobin A1c", "LDL cholesterol", "TSH"]


@pytest.mark.parametrize("headers", [{}, {"Origin": "http://evil"}, {"Origin": "http://127.0.0.1:1"}], ids=["missing", "foreign", "other-port"])
def test_a_drop_needs_the_right_origin(dfx, headers):
    r = _post(dfx, D1, "drop", headers=headers)
    assert r.status_code == 403
    assert _drops(dfx) == []


@pytest.mark.parametrize("form", [
    {"action": "drop", "table": "lab_results", "row": "3"},
    {"action": "drop", "table": "lab_results", "row": "-1"},
    {"action": "drop", "table": "lab_results", "row": "x"},
    {"action": "drop", "table": "documents", "row": "0"},
    {"action": "drop", "table": "follow_ups", "row": "0"},  # this document has none
    {"action": "delete", "table": "lab_results", "row": "0"},
    {},
])
def test_a_row_the_page_didnt_list_is_refused(dfx, form):
    with pytest.raises(UserError, match="isn't one the page listed"):
        rowdrop_page.act(dfx.data_root, "pa", D1, form, "desktop")
    assert _drops(dfx) == []


def test_a_refusal_is_shown_on_the_page(dfx):
    r = _post(dfx, D1, "drop", row=7)
    assert r.status_code == 422 and "isn&#39;t one the page listed" in r.text and _drops(dfx) == []


def test_a_failed_drop_leaves_no_lock(dfx):
    assert _post(dfx, D1, "drop", row=7).status_code == 422
    assert not verifylock.lock_path(dfx.data_root).exists()


def test_the_page_lists_every_row_and_the_timeline_links_to_it(dfx):
    page = _client(dfx).get(f"/review/pa/{D3}/rows").text
    assert "Lab results" in page and "Follow-ups" in page and "Repeat the lipid panel" in page
    assert page.count('value="drop"') == 4
    assert f'href="/review/pa/{D3}/rows"' in _client(dfx).get("/trends").text
    assert _client(dfx).get(f"/review/pb/{D3}/rows").headers["location"] == "/trends"  # not this profile's
    assert _client(dfx).get(f"/review/pa/{'0' * 16}/rows").headers["location"] == "/trends"


def test_a_drop_takes_the_verify_lock(dfx):
    assert not verifylock.lock_path(dfx.data_root).exists()
    _post(dfx, D1, "drop")
    assert json.loads(verifylock.lock_path(dfx.data_root).read_text(encoding="utf-8"))["machine"] == dfx.cfg.machine_id


# ---- positions: the owner's other decisions name rows as the cache numbers them --------------


def test_a_drop_at_or_before_a_decisions_row_is_refused(dfx):
    _decide(dfx, {"kind": "dedup_override", "decision": "separate", "a": {"doc_id": D1, "row": 1}, "b": {"doc_id": D3, "row": 1}})
    for row in (0, 1):
        with pytest.raises(UserError) as err:
            rowdrop_page.act(dfx.data_root, "pa", D1, {"action": "drop", "table": "lab_results", "row": str(row)}, "desktop")
        assert "1 de-dup decision(s)" in str(err.value) and "lab results row(s) 2 by position" in str(err.value)
    assert rowdrop_page.act(dfx.data_root, "pa", D1, {"action": "drop", "table": "lab_results", "row": "2"}, "desktop") == "row_dropped"
    assert rowdrop_page.act(dfx.data_root, "pa", D1, {"action": "restore", "table": "lab_results", "row": "2"}, "desktop") == "row_restored"


def test_a_closed_follow_up_cannot_be_dropped(dfx):
    _decide(dfx, {"kind": "follow_up_closed", "doc_id": D3, "row": 0, "status": "dismissed"})
    with pytest.raises(UserError, match="1 follow-up closure"):
        rowdrop_page.act(dfx.data_root, "pa", D3, {"action": "drop", "table": "follow_ups", "row": "0"}, "desktop")
    assert rowdrop_page.act(dfx.data_root, "pa", D3, {"action": "drop", "table": "lab_results", "row": "0"}, "desktop") == "row_dropped"


def test_a_decision_made_after_a_drop_keeps_its_row(dfx):
    """Decisions recorded by position (from before row keys). Drop A1c; a decision on TSH then names cache row 1, which is file row 2. Restoring A1c would move it, and a
    correction may not drop LDL (between the two) or the dropped row's place."""
    _decide(dfx, {"kind": rowdrop.KIND, "doc_id": D1, "table": "lab_results", "row": 0, "status": "dropped"})  # by position
    run_rebuild(dfx.ctx, dfx.cfg)
    _decide(dfx, {"kind": "dedup_override", "decision": "separate", "a": {"doc_id": D1, "row": 1}, "b": {"doc_id": D3, "row": 2}})
    assert review_save.pinned_rows(dfx.data_root, "pa", D1) == {"lab_results": {0: [rowdrop.KIND], 2: ["dedup_override"]}}
    with pytest.raises(UserError, match="restoring lab results row 1 would move .* row\\(s\\) 3 by position"):
        rowdrop_page.act(dfx.data_root, "pa", D1, {"action": "restore", "table": "lab_results", "row": "0"}, "desktop")
    review_save.reopen(dfx.data_root, "pa", D1, "desktop")
    m = review_screen.screen(dfx.data_root, "pa", D1)
    assert [lab["page_dropped"] for lab in m["labs"]] == [True, False, False]
    assert "Dropped on the Rows page" in _client(dfx).get(f"/review/pa/{D1}").text
    form = {f: m["doc"][f] for f in review_words.DOC_FIELDS}
    for lab in m["labs"]:
        form |= {f"lab-{lab['i']}-{f}": v for f, v in lab["values"].items()}
    with pytest.raises(UserError, match="1 dropped row"):
        review_save.verify(dfx.data_root, "pa", D1, form | {"lab-1-drop": "on"}, "desktop")
    review_save.verify(dfx.data_root, "pa", D1, form | {"lab-2-value_raw": "1.9"}, "desktop")  # a value fix keeps every row
    run_rebuild(dfx.ctx, dfx.cfg)
    assert _labs(dfx, D1) == ["LDL cholesterol", "TSH"]


def test_a_document_open_for_a_correction_refuses_a_drop(dfx):
    review_save.reopen(dfx.data_root, "pa", D1, "desktop")
    with pytest.raises(UserError, match="open for a correction"):
        rowdrop_page.act(dfx.data_root, "pa", D1, {"action": "drop", "table": "lab_results", "row": "2"}, "desktop")
    page = _client(dfx).get(f"/review/pa/{D1}/rows").text
    assert "open for a correction" in page and 'value="drop"' not in page


@pytest.mark.parametrize("gone", [set(), {0}, {1, 2}, {0, 3, 4}])
def test_cache_and_file_positions_map_both_ways(gone):
    kept = [f for f in range(6) if f not in gone]
    for position, f in enumerate(kept):
        assert rowdrop.cache_row(f, gone) == position and rowdrop.file_row(position, gone) == f


def test_malformed_drop_events_are_ignored(dfx):
    for bad in ({"table": "lab_results", "row": 0, "status": "dropped"}, {"doc_id": D1, "table": "x", "row": 0, "status": "dropped"},
                {"doc_id": D1, "table": "lab_results", "row": True, "status": "dropped"},
                {"doc_id": D1, "table": "lab_results", "row": 0, "status": "gone"}):
        events.append(dfx.data_root, "pa", "desktop", events.new(rowdrop.KIND, **bad))
    assert rowdrop.dropped(dfx.data_root, "pa", D1) == {}
    run_rebuild(dfx.ctx, dfx.cfg)
    assert len(_labs(dfx, D1)) == 3
