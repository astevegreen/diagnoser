"""Row keys (rowkey.py): an owner decision names a row by its content and follows it through drops and corrections."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from diagnoser import events, followups, review, rowdrop, rowkey, trends
from diagnoser.errors import UserError
from diagnoser.rebuild import dump_hash, run_rebuild
from diagnoser.serve.app import ServeState, create_app

PORT = 8793
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
DOC = "ab" * 8
CALL, PANEL, VISIT = "Call the clinic", "Repeat the panel", "Book a visit"


@pytest.fixture
def kfx(fx):
    """One verified document with four follow-ups, the middle two identical, and three lab rows."""
    rec = {"doc_id": DOC, "source_kind": "digital", "doc_type": "visit_note", "doc_date": "2025-01-10", "pages": 1, "revision": 1,
           "follow_ups": [{"page": 1, "text": t} for t in (CALL, PANEL, PANEL, VISIT)],
           "lab_results": [{"page": 1, "collected_at": "2025-01-10", "analyte_raw": n, "value_raw": v, "value_num": float(v), "unit_raw": "u"}
                           for n, v in (("Alpha", "1"), ("Beta", "2"), ("Gamma", "3"))]}
    (fx.data_root / "verified" / "pa" / f"{DOC}.json").write_text(json.dumps(rec), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _status(fx):
    """The cached follow-ups, in order: (text, status)."""
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return conn.execute("SELECT text, status FROM follow_ups WHERE doc_id = ? ORDER BY id", (DOC,)).fetchall()
    finally:
        conn.close()


def _labs(fx):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return [r[0] for r in conn.execute("SELECT analyte_raw FROM lab_results WHERE doc_id = ? ORDER BY id", (DOC,))]
    finally:
        conn.close()


def _close(fx, row, **form):
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        return followups.close(fx.data_root, conn, "pa", {"doc_id": DOC, "row": str(row), "status": "dismissed"} | form, "desktop")
    finally:
        conn.close()


def _open_on_page(fx):
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        closed = followups.closed_in_files(fx.data_root, "pa", conn)
        return [f["text"] for f in trends.open_follow_ups(conn, "pa", closed) if f["doc_id"] == DOC]
    finally:
        conn.close()


def _correct(fx, **changes):
    review.reopen(fx.data_root, "pa", DOC, "desktop")
    m = review.screen(fx.data_root, "pa", DOC)
    form = {f: m["doc"][f] for f in review.DOC_FIELDS}
    for lab in m["labs"]:
        form |= {f"lab-{lab['i']}-{f}": v for f, v in lab["values"].items()}
    for g in m["others"]:
        for r in g["rows"]:
            form |= {f"{g['prefix']}-{r['i']}-{f}": v for f, v in r["values"].items()}
    return review.verify(fx.data_root, "pa", DOC, form | changes, "desktop")


def _drop(fx, table, row, action="drop", **form):
    return rowdrop.act(fx.data_root, "pa", DOC, {"action": action, "table": table, "row": str(row)} | form, "desktop")


def _by_position(fx, kind, **fields):
    events.append(fx.data_root, "pa", "desktop", events.new(kind, "2025-02-01T12:00:00Z", doc_id=DOC, **fields))


# ---- the key itself ----------------------------------------------------------------------------------------


def test_a_print_is_the_content_and_the_place_among_identical_rows():
    a, b = {"text": "x", "page": 1}, {"page": 1, "due_by": None, "reason": "", "text": "x"}
    first, second, other = rowkey.prints([a, b, {"text": "y", "page": 1}])
    assert first.split(".")[0] == second.split(".")[0] != other.split(".")[0]
    assert [p.split(".")[1] for p in (first, second, other)] == ["0", "1", "0"]
    assert rowkey.prints([{"text": "y", "page": 1}, a])[1] == first  # its place among other rows doesn't matter


def _revised(old, new, rows):
    return {"kind": rowkey.REVISED, "doc_id": DOC, "from": old, "to": new, "rows": rows}


def test_a_trace_follows_every_correction_since_the_key():
    h = [f"{c * 16}.0" for c in "abcd"]
    s1, s2, s3 = "1-11111111", "2-22222222", "3-33333333"
    history = rowkey.lineage([_revised(s1, s2, {"notes": {h[0]: h[1]}}), _revised(s2, s3, {"notes": {h[1]: h[2], h[3]: None}})])[DOC]
    assert rowkey.trace(f"{s1}.{h[0]}", "notes", history, s3) == h[2]
    assert rowkey.trace(f"{s2}.{h[0]}", "notes", history, s3) == h[0]  # read after that correction, so it isn't that row
    assert rowkey.trace(f"{s1}.{h[3]}", "notes", history, s3) is None  # dropped
    assert rowkey.trace(f"{s1}.{h[0]}", "follow_ups", history, s3) == h[0]
    assert rowkey.trace(f"{s3}.{h[0]}", "notes", history, s2) is None  # a file older than the key
    for bad in (None, 3, "", h[0], f"0-11111111.{h[0]}", f"{s1}.{h[0]}.1", f"{s1}.zz.0", f"1.{h[0]}"):
        assert rowkey.trace(bad, "notes", history, s3) is None


def test_a_trace_names_nothing_when_the_corrections_do_not_lead_to_the_file():
    h = [f"{c * 16}.0" for c in "ab"]
    s1, mine, theirs, s3 = "1-11111111", "2-22222222", "2-33333333", "3-44444444"
    both = [_revised(s1, mine, {"notes": {h[0]: h[1]}}), _revised(s1, theirs, {"notes": {h[0]: None}})]
    # Two machines corrected revision 1: only the correction the file came from counts, whichever event is later.
    for evs in (both, both[::-1]):
        assert rowkey.trace(f"{s1}.{h[0]}", "notes", rowkey.lineage(evs)[DOC], mine) == h[1]
        assert rowkey.trace(f"{theirs}.{h[0]}", "notes", rowkey.lineage(evs)[DOC], mine) is None
    # A correction not synced yet, or one from code without row keys, leaves a gap: nothing, rather than a twin.
    older = {"kind": rowkey.REVISED, "doc_id": DOC, "revision": 3}
    assert rowkey.trace(f"{s1}.{h[0]}", "notes", rowkey.lineage([*both, older])[DOC], s3) is None


# ---- follow-ups --------------------------------------------------------------------------------------------


def test_a_closure_follows_its_row_through_a_correction_that_drops_and_edits_rows(kfx):
    _close(kfx, 2)  # the second of the two identical rows
    _close(kfx, 3)
    run_rebuild(kfx.ctx, kfx.cfg)
    _correct(kfx, **{"fu-0-drop": "on", "fu-1-drop": "on", "fu-3-text": "Book a visit in June"})
    run_rebuild(kfx.ctx, kfx.cfg)
    assert _status(kfx) == [(PANEL, "dismissed"), ("Book a visit in June", "dismissed")]
    first = dump_hash(kfx.ctx.cache_db)
    run_rebuild(kfx.ctx, kfx.cfg)
    assert dump_hash(kfx.ctx.cache_db) == first


def test_a_closure_follows_its_row_through_two_corrections_in_a_row(kfx):
    _close(kfx, 3)
    _correct(kfx, **{"fu-0-drop": "on", "fu-3-text": "Book a visit in June"})
    _correct(kfx, **{"fu-0-drop": "on", "fu-2-text": "Book a visit in July"})
    run_rebuild(kfx.ctx, kfx.cfg)
    assert _status(kfx) == [(PANEL, "open"), ("Book a visit in July", "dismissed")]


def test_closing_one_of_two_identical_rows_leaves_the_other_open(kfx):
    _close(kfx, 1)
    _correct(kfx, **{"fu-1-drop": "on"})  # the closed one goes; its twin isn't the one that was closed
    run_rebuild(kfx.ctx, kfx.cfg)
    assert _status(kfx) == [(CALL, "open"), (PANEL, "open"), (VISIT, "open")]


def test_a_closure_made_on_a_cache_older_than_a_correction_or_a_drop_finds_its_row(kfx):
    _correct(kfx, **{"fu-0-drop": "on"})
    _drop(kfx, "follow_ups", 0)
    _close(kfx, 3)  # the cache still numbers the rows the old way
    assert _open_on_page(kfx) == [CALL, PANEL, PANEL]
    run_rebuild(kfx.ctx, kfx.cfg)
    assert _status(kfx) == [(PANEL, "open"), (VISIT, "dismissed")]
    assert _open_on_page(kfx) == [PANEL]  # not the row now at the position the event carries


def test_a_drop_and_a_restore_move_no_closure(kfx):
    _close(kfx, 3)
    _drop(kfx, "follow_ups", 0)
    run_rebuild(kfx.ctx, kfx.cfg)
    assert _status(kfx) == [(PANEL, "open"), (PANEL, "open"), (VISIT, "dismissed")]
    _drop(kfx, "follow_ups", 3)  # the closed row itself: gone with its closure, and back with it
    run_rebuild(kfx.ctx, kfx.cfg)
    assert _status(kfx) == [(PANEL, "open"), (PANEL, "open")]
    _drop(kfx, "follow_ups", 3, "restore")
    _drop(kfx, "follow_ups", 0, "restore")
    run_rebuild(kfx.ctx, kfx.cfg)
    assert _status(kfx) == [(CALL, "open"), (PANEL, "open"), (PANEL, "open"), (VISIT, "dismissed")]


def test_a_closure_recorded_by_position_applies_as_before_and_still_holds_rows_in_place(kfx):
    _by_position(kfx, "follow_up_closed", row=1, status="closed")
    run_rebuild(kfx.ctx, kfx.cfg)
    assert _status(kfx) == [(CALL, "open"), (PANEL, "closed"), (PANEL, "open"), (VISIT, "open")]
    assert _open_on_page(kfx) == [CALL, PANEL, VISIT]
    with pytest.raises(UserError, match="1 follow-up closure"):
        _drop(kfx, "follow_ups", 0)
    with pytest.raises(UserError, match="1 follow-up closure"):
        _correct(kfx, **{"fu-0-drop": "on"})


def test_a_row_key_that_names_nothing_never_falls_back_to_the_position(kfx):
    for key in (f"1.{'0' * 16}.0", "junk", None, 7):
        line = {"id": "ev-1", "ts": "2025-02-01T12:00:00Z", "kind": "follow_up_closed", "doc_id": DOC, "row": 0, "row_key": key, "status": "closed"}
        events.append(kfx.data_root, "pa", "desktop", line)
    run_rebuild(kfx.ctx, kfx.cfg)
    assert {s for _t, s in _status(kfx)} == {"open"} and len(_open_on_page(kfx)) == 4


def test_the_page_sends_the_key_and_a_stale_page_is_refused(kfx):
    client = TestClient(create_app(ServeState(ctx=kfx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    rec = json.loads(review.verified_path(kfx.data_root, "pa", DOC).read_text(encoding="utf-8"))
    key = rowkey.keys(rec, "follow_ups")[3]
    assert f'name="row_key" value="{key}"' in client.get("/trends").text
    assert f'name="row_key" value="{key}"' in client.get(f"/review/pa/{DOC}/rows").text
    stale = rowkey.keys(rec, "follow_ups")[0]
    r = client.post("/trends/pa/follow-up", data={"doc_id": DOC, "row": "3", "row_key": stale, "status": "closed"}, headers=POST)
    assert r.status_code == 422 and "isn&#39;t one the page listed" in r.text
    with pytest.raises(UserError, match="isn't one the page listed"):
        _drop(kfx, "follow_ups", 3, row_key=stale)
    assert events.read(kfx.data_root, ("follow_up_closed", rowdrop.KIND)) == []


def test_a_cache_from_before_row_keys_refuses_a_closure_and_still_lists(kfx):
    conn = sqlite3.connect(kfx.ctx.cache_db)
    conn.execute("DROP TABLE row_keys")
    conn.commit()
    conn.close()
    assert len(_open_on_page(kfx)) == 4
    with pytest.raises(UserError, match="run `uv run diagnoser rebuild`"):
        _close(kfx, 0)


# ---- rows dropped on the page ------------------------------------------------------------------------------


def test_a_dropped_row_stays_dropped_through_a_correction_that_moves_or_edits_it(kfx):
    _drop(kfx, "lab_results", 2)
    _correct(kfx, **{"lab-0-drop": "on", "lab-2-value_raw": "3.5"})
    assert rowdrop.dropped(kfx.data_root, "pa", DOC) == {"lab_results": {1}}
    run_rebuild(kfx.ctx, kfx.cfg)
    assert _labs(kfx) == ["Beta"]
    _drop(kfx, "lab_results", 1, "restore")
    run_rebuild(kfx.ctx, kfx.cfg)
    assert _labs(kfx) == ["Beta", "Gamma"]


def test_a_drop_recorded_by_position_still_applies_and_holds_rows_in_place(kfx):
    _by_position(kfx, rowdrop.KIND, table="lab_results", row=1, status="dropped")
    run_rebuild(kfx.ctx, kfx.cfg)
    assert _labs(kfx) == ["Alpha", "Gamma"]
    with pytest.raises(UserError, match="1 dropped row"):
        _correct(kfx, **{"lab-0-drop": "on"})


def test_a_drop_by_position_restored_by_key_still_holds_rows_in_place(kfx):
    """The restore follows its row; the old drop would stay behind and take the row that moved into its place."""
    _by_position(kfx, rowdrop.KIND, table="lab_results", row=1, status="dropped")
    _drop(kfx, "lab_results", 1, "restore")
    run_rebuild(kfx.ctx, kfx.cfg)
    assert _labs(kfx) == ["Alpha", "Beta", "Gamma"]
    with pytest.raises(UserError, match="1 dropped row"):
        _correct(kfx, **{"lab-0-drop": "on"})


def test_a_correction_in_another_profiles_folder_moves_nothing(kfx):
    _close(kfx, 3)
    rec = json.loads(review.verified_path(kfx.data_root, "pa", DOC).read_text(encoding="utf-8"))
    old = rowkey.prints(rec["follow_ups"])
    events.append(kfx.data_root, "pb", "desktop", events.new(rowkey.REVISED, doc_id=DOC, revision=2, rows={"follow_ups": {old[3]: old[0]}}))
    run_rebuild(kfx.ctx, kfx.cfg)
    assert _status(kfx)[0] == (CALL, "open") and _status(kfx)[3] == (VISIT, "dismissed")


def test_agents_cannot_read_row_keys(kfx):
    from diagnoser import query
    from diagnoser.scrub import Scrubber

    with pytest.raises(UserError, match="only SELECT on the cache's tables"):
        query.run_query(kfx.ctx.cache_db, "SELECT key FROM row_keys", Scrubber([]))
