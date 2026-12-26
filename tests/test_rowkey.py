"""Row keys (rowkey.py): an owner decision names a row by its content and follows it through drops and corrections."""

import json
import re
import sqlite3

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import dedup, events, followups, medications, reconcile, regimen, review, rowdrop, rowkey, trends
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
        key = rowkey.by_position(conn, "follow_ups").get((DOC, row))
        base = {"doc_id": DOC, "row": str(row), "status": "dismissed"} | ({"row_key": key} if key else {})
        return followups.close(fx.data_root, conn, "pa", base | form, "desktop")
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


# ---- de-dup decisions ----------------------------------------------------------------------------------------

OTHER = "cd" * 8
A1C, LDL = ("Hemoglobin A1c", "4548-4", "%"), ("LDL cholesterol", "13457-7", "mg/dL")


@pytest.fixture
def lfx(kfx):
    """Two documents of one day with the same A1c and LDL, so `rebuild` counts each once; a stray row comes first in DOC."""
    def lab(name, code, unit, value):
        return {"page": 1, "collected_at": "2025-01-10", "analyte_raw": name, "loinc": code, "value_raw": value, "value_num": float(value), "unit_raw": unit}

    for doc, stray in ((DOC, [{"page": 1, "analyte_raw": "Stray line", "value_raw": "9"}]), (OTHER, [])):
        rec = {"doc_id": doc, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-01-10", "pages": 1, "revision": 1,
               "lab_results": [*stray, lab(*A1C, "5.4"), lab(*LDL, "112")]}
        (kfx.data_root / "verified" / "pa" / f"{doc}.json").write_text(json.dumps(rec), encoding="utf-8")
    run_rebuild(kfx.ctx, kfx.cfg)
    return kfx


def _joined(fx):
    """The tests `rebuild` counts once for the two documents."""
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return [r[0] for r in conn.execute(
            "SELECT analyte_raw FROM lab_results WHERE duplicate_of IS NOT NULL AND doc_id IN (?, ?) ORDER BY analyte_raw", (DOC, OTHER))]
    finally:
        conn.close()


def _separate(fx, test):
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        g = next(g for g in dedup.groups(conn, "pa") if g["canonical"]["analyte_raw"] == test and g["canonical"]["doc_id"] in (DOC, OTHER))
        return dedup.override(fx.data_root, conn, "pa", "separate", g["canonical"]["ref"], [g["copies"][0]["ref"]], "desktop")
    finally:
        conn.close()


def test_a_dedup_decision_follows_its_row_through_a_drop_and_a_correction(lfx):
    assert _joined(lfx) == [A1C[0], LDL[0]]
    _separate(lfx, A1C[0])
    _drop(lfx, "lab_results", 0)
    run_rebuild(lfx.ctx, lfx.cfg)
    assert _joined(lfx) == [LDL[0]]
    _correct(lfx, **{"lab-0-drop": "on", "lab-1-ref_text": "4.0-5.6"})
    run_rebuild(lfx.ctx, lfx.cfg)
    assert _joined(lfx) == [LDL[0]]
    first = dump_hash(lfx.ctx.cache_db)
    run_rebuild(lfx.ctx, lfx.cfg)
    assert dump_hash(lfx.ctx.cache_db) == first


def test_a_dedup_decision_made_on_a_cache_older_than_a_correction_finds_its_row(lfx):
    _correct(lfx, **{"lab-0-drop": "on"})
    _separate(lfx, A1C[0])
    run_rebuild(lfx.ctx, lfx.cfg)
    assert _joined(lfx) == [LDL[0]]


def test_a_dedup_decision_by_position_and_one_by_key_on_the_same_pair_the_last_wins(lfx):
    a, b = {"doc_id": DOC, "row": 1}, {"doc_id": OTHER, "row": 0}
    events.append(lfx.data_root, "pa", "desktop", events.new("dedup_override", "2025-02-01T12:00:00Z", decision="separate", a=a, b=b))
    run_rebuild(lfx.ctx, lfx.cfg)
    assert _joined(lfx) == [LDL[0]]
    conn = trends.open_cache(lfx.ctx.cache_db)
    pair = next(p for p in dedup.near_misses(conn, "pa") if {r["doc_id"] for r in p} == {DOC, OTHER})
    dedup.override(lfx.data_root, conn, "pa", "same", pair[0]["ref"], [pair[1]["ref"]], "desktop")
    conn.close()
    run_rebuild(lfx.ctx, lfx.cfg)
    assert _joined(lfx) == [A1C[0], LDL[0]]
    with pytest.raises(UserError, match="1 de-dup decision"):  # the one by position still holds its row in place
        _drop(lfx, "lab_results", 0)


def test_a_dedup_form_from_before_a_rebuild_that_moved_the_rows_is_refused(lfx):
    conn = trends.open_cache(lfx.ctx.cache_db)
    g = dedup.groups(conn, "pa")[0]
    conn.close()
    _drop(lfx, "lab_results", 0)
    run_rebuild(lfx.ctx, lfx.cfg)
    conn = trends.open_cache(lfx.ctx.cache_db)
    try:
        refs = {r["ref"] for r in dedup._rows(conn, "pa")}
        with pytest.raises(UserError, match="isn't one the page listed"):
            dedup.override(lfx.data_root, conn, "pa", "separate", g["canonical"]["ref"], [g["copies"][0]["ref"]], "desktop")
    finally:
        conn.close()
    assert not {g["canonical"]["ref"], g["copies"][0]["ref"]} <= refs


def test_a_cache_from_before_row_keys_refuses_a_dedup_decision(lfx):
    conn = sqlite3.connect(lfx.ctx.cache_db)
    conn.execute("DROP TABLE row_keys")
    conn.commit()
    conn.close()
    with pytest.raises(UserError, match="run `uv run diagnoser rebuild`"):
        _separate(lfx, A1C[0])
    assert events.read(lfx.data_root, ("dedup_override",)) == []
    conn = trends.open_cache(lfx.ctx.cache_db)
    try:
        assert dedup.page_model(conn, "pa")["groups"]  # the page still lists
    finally:
        conn.close()


# ---- medication answers --------------------------------------------------------------------------------------

ITEM = "it-00000000000000a1"


@pytest.fixture
def mfx(kfx):
    """A log item at 20 mg, and a document that names another medication, then this one at 40 mg and at 60 mg."""
    for k, sec, f in ((regimen.ADDED, 0, {"name": "Examplestatin", "item_kind": "rx", "ingredients": ["Examplestatin"]}),
                      (regimen.STARTED, 1, {"date": "2025-01-01", "precision": "day", "dose_amount": 20, "dose_unit": "mg"})):
        events.append(kfx.data_root, "pa", "desktop", events.new(k, f"2025-01-01T09:00:0{sec}Z", item_id=ITEM, **f))
    rec = {"doc_id": DOC, "source_kind": "digital", "doc_type": "visit_note", "doc_date": "2025-02-01", "pages": 1, "revision": 1,
           "med_mentions": [{"page": 1, "name_raw": "Omeprazole", "context": "med_list"},
                            *({"page": 1, "name_raw": "Examplestatin", "dose_raw": d, "context": "med_list"} for d in ("40 mg", "60 mg"))]}
    (kfx.data_root / "verified" / "pa" / f"{DOC}.json").write_text(json.dumps(rec), encoding="utf-8")
    run_rebuild(kfx.ctx, kfx.cfg)
    return kfx


@pytest.fixture
def two(mfx):
    """The same document, its 60 mg being of a second medicine on the log: a question of its own."""
    for k, sec, f in ((regimen.ADDED, 0, {"name": "Samplestatin", "item_kind": "rx", "ingredients": ["Samplestatin"]}),
                      (regimen.STARTED, 1, {"date": "2025-01-01", "precision": "day", "dose_amount": 20, "dose_unit": "mg"})):
        events.append(mfx.data_root, "pa", "desktop", events.new(k, f"2025-01-01T09:01:0{sec}Z", item_id="it-00000000000000a2", **f))
    path = mfx.data_root / "verified" / "pa" / f"{DOC}.json"
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec["med_mentions"][2]["name_raw"] = "Samplestatin"
    path.write_text(json.dumps(rec), encoding="utf-8")
    run_rebuild(mfx.ctx, mfx.cfg)
    return mfx


def _doses(fx, status):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return [r[0] for r in conn.execute(
            "SELECT m.dose_raw FROM reconciliation_items r JOIN record_med_mentions m ON m.id = r.mention_id "
            "WHERE r.kind = 'dose_mismatch' AND r.status = ? ORDER BY m.id", (status,))]
    finally:
        conn.close()


def _page_doses(fx):
    return [r["dose_raw"] for r in reconcile.open_rows(fx.ctx.cache_db, fx.data_root, "pa") if r["kind"] == "dose_mismatch"]


def _dismiss(fx, dose, **form):
    row = next(r for r in reconcile.open_rows(fx.ctx.cache_db, fx.data_root, "pa") if r["dose_raw"] == dose)
    return medications.act(fx.data_root, "pa", {"action": "reconcile_dismiss", "key": row["key"], "row_key": row["row_key"] or "",
                                                "reason": "the letter is wrong"} | form, "desktop", cache_db=fx.ctx.cache_db)


def test_a_medication_answer_follows_its_row_through_a_drop_and_a_correction(two):
    assert _page_doses(two) == ["40 mg", "60 mg"]
    _dismiss(two, "40 mg")
    assert _page_doses(two) == ["60 mg"]
    _drop(two, "med_mentions", 0)
    run_rebuild(two.ctx, two.cfg)
    assert (_doses(two, "resolved"), _doses(two, "open"), _page_doses(two)) == (["40 mg"], ["60 mg"], ["60 mg"])
    _correct(two, **{"med-0-drop": "on", "med-1-dose_raw": "45 mg"})
    run_rebuild(two.ctx, two.cfg)
    assert (_doses(two, "resolved"), _doses(two, "open"), _page_doses(two)) == (["45 mg"], ["60 mg"], ["60 mg"])
    first = dump_hash(two.ctx.cache_db)
    run_rebuild(two.ctx, two.cfg)
    assert dump_hash(two.ctx.cache_db) == first


def test_a_medication_answer_made_on_a_cache_older_than_a_correction_finds_its_row(two):
    _correct(two, **{"med-0-drop": "on"})
    _dismiss(two, "40 mg")  # at position 1 in this cache, where the corrected document has 60 mg
    run_rebuild(two.ctx, two.cfg)
    assert (_doses(two, "resolved"), _page_doses(two)) == (["40 mg"], ["60 mg"])


def test_a_medication_answer_by_position_applies_as_before_and_holds_rows_in_place(two):
    events.append(two.data_root, "pa", "desktop", events.new(reconcile.ANSWERED, "2025-03-01T12:00:00Z", key=f"dose_mismatch:{DOC}:1:{ITEM}",
                                                               action="dismiss", reason="x"))
    run_rebuild(two.ctx, two.cfg)
    assert (_doses(two, "resolved"), _page_doses(two)) == (["40 mg"], ["60 mg"])
    with pytest.raises(UserError, match="1 medication answer"):
        _drop(two, "med_mentions", 0)


def test_two_doses_of_one_medicine_in_a_document_are_one_question_and_one_answer(mfx):
    (row,) = [r for r in reconcile.open_rows(mfx.ctx.cache_db, mfx.data_root, "pa") if r["kind"] == "dose_mismatch"]
    assert row["unclear"] and len(row["lines"]) == 2
    _dismiss(mfx, row["dose_raw"])
    assert _page_doses(mfx) == []
    run_rebuild(mfx.ctx, mfx.cfg)
    assert _doses(mfx, "open") == [] and _page_doses(mfx) == []


def test_the_medications_page_sends_the_key_and_a_form_from_before_the_rows_moved_is_refused(mfx):
    """The 40 mg form was shown at position 1; after a drop and a rebuild that position holds 60 mg."""
    client = TestClient(create_app(ServeState(ctx=mfx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    page = client.get("/medications").text
    key = f"dose_mismatch:{DOC}:1:{ITEM}"
    (row_key,) = set(re.findall(rf'name="key" value="{key}"><input type="hidden" name="row_key" value="([^"]+)"', page))
    _drop(mfx, "med_mentions", 0)
    run_rebuild(mfx.ctx, mfx.cfg)
    form = {"action": "reconcile_dismiss", "key": key, "reason": "x"}
    for sent in ({"row_key": row_key}, {}):  # {}: a form from before row keys
        r = client.post("/medications/pa", data=form | sent, headers=POST)
        assert r.status_code == 422 and "no longer open" in r.text
    assert events.read(mfx.data_root, (reconcile.ANSWERED,)) == []


def test_a_medication_form_from_another_row_or_an_old_cache_is_refused(mfx):
    with pytest.raises(UserError, match="no longer open"):
        _dismiss(mfx, "40 mg", row_key=f"1.{'0' * 16}.0")
    conn = sqlite3.connect(mfx.ctx.cache_db)
    conn.execute("DROP TABLE row_keys")
    conn.commit()
    conn.close()
    with pytest.raises(UserError, match="run `uv run diagnoser rebuild`"):
        _dismiss(mfx, "40 mg")
    assert events.read(mfx.data_root, (reconcile.ANSWERED,)) == []


# ---- decisions whose row key can't be traced -----------------------------------------------------------------


def _break_the_chain(fx, **changes):
    """Correct the document, then lose the correction's event, as when it isn't synced yet or came from older code."""
    _correct(fx, **changes)
    for path in (fx.data_root / "events" / "pa").rglob("*.jsonl"):
        kept = [line for line in path.read_text(encoding="utf-8").splitlines() if json.loads(line)["kind"] != rowkey.REVISED]
        path.write_text("".join(line + "\n" for line in kept), encoding="utf-8")


def _untraced(fx):
    return run_rebuild(fx.ctx, fx.cfg)[0]["decisions_untraced"]


def test_the_rebuild_summary_counts_a_drop_that_cannot_be_traced(kfx, run):
    _drop(kfx, "lab_results", 2)
    assert _untraced(kfx) == 0
    _break_the_chain(kfx, **{"lab-0-value_raw": "1.5"})
    assert _untraced(kfx) == 1 and _labs(kfx) == ["Alpha", "Beta", "Gamma"]  # the dropped row is back
    confirm_settings(kfx)
    code, out, _ = run(kfx.ctx, "rebuild")
    assert code == 0 and "1 decision(s) on a row that can't be found" in out
    _drop(kfx, "lab_results", 2)  # the owner drops it again: nothing is left to say
    assert _untraced(kfx) == 0 and _labs(kfx) == ["Alpha", "Beta"]
    code, out, _ = run(kfx.ctx, "rebuild")
    assert code == 0 and "can't be found" not in out


def test_a_decision_on_a_row_a_correction_or_a_page_drop_took_away_is_not_counted(kfx):
    _close(kfx, 0)
    _close(kfx, 3)
    _correct(kfx, **{"fu-0-drop": "on"})
    for row in (0, 1, 2):
        _drop(kfx, "follow_ups", row)  # every row of the table is gone from the cache
    assert _untraced(kfx) == 0


def test_a_restore_that_cannot_be_traced_counts_only_while_a_drop_still_applies(kfx):
    _drop(kfx, "lab_results", 2)
    _drop(kfx, "lab_results", 2, "restore")
    _break_the_chain(kfx, **{"lab-0-value_raw": "1.5"})
    assert _untraced(kfx) == 0  # neither applies, so the row is there as the owner left it
    _drop(kfx, "lab_results", 0)
    _drop(kfx, "lab_results", 2)
    _drop(kfx, "lab_results", 2, "restore")
    _break_the_chain(kfx, **{"lab-1-value_raw": "2.5"})
    assert _untraced(kfx) == 1 and _labs(kfx) == ["Alpha", "Beta", "Gamma"]  # only the drop of the first row is missed


def test_a_lost_restore_of_a_drop_by_position_is_counted(kfx):
    _by_position(kfx, rowdrop.KIND, table="lab_results", row=2, status="dropped")
    _drop(kfx, "lab_results", 2, "restore")
    assert _untraced(kfx) == 0 and _labs(kfx) == ["Alpha", "Beta", "Gamma"]
    _break_the_chain(kfx, **{"lab-0-value_raw": "1.5"})
    assert _untraced(kfx) == 1 and _labs(kfx) == ["Alpha", "Beta"]


def test_a_lost_restore_made_after_an_edit_of_the_dropped_row_is_counted(kfx):
    path = review.verified_path(kfx.data_root, "pa", DOC)
    first = path.read_bytes()
    _drop(kfx, "lab_results", 0)
    rec = json.loads(first)
    rec["revision"] = 2
    rec["lab_results"][0]["value_raw"] = "1.5"
    path.write_text(json.dumps(rec), encoding="utf-8")
    key = rowkey.keys(rec, "lab_results")[0]
    path.write_bytes(first)  # the event is synced before the corrected file
    events.append(kfx.data_root, "pa", "laptop", events.new(
        rowdrop.KIND, "2099-01-01T00:00:00Z", doc_id=DOC, table="lab_results", row=0, row_key=key, status="restored"))
    assert _untraced(kfx) == 1 and _labs(kfx) == ["Beta", "Gamma"]


def test_events_rebuild_ignores_are_not_counted_and_never_stop_it(kfx):
    rec = json.loads(review.verified_path(kfx.data_root, "pa", DOC).read_text(encoding="utf-8"))
    gone = f"9-{'0' * 8}.{rowkey.prints(rec['lab_results'])[0]}"
    for kind, f in ((rowdrop.KIND, {"table": "lab_results", "status": "bogus"}), (rowdrop.KIND, {"table": "nope", "status": "dropped"}),
                    (followups.KIND, {"status": "bogus"}), (reconcile.ANSWERED, {"key": f"dose_mismatch:{DOC}:0:x", "action": "bogus"}),
                    (reconcile.ANSWERED, {"key": 3, "action": "dismiss"}),
                    ("dedup_override", {"decision": "separate", "a": {"doc_id": DOC, "row": 0, "row_key": gone}, "b": None}),
                    ("dedup_override", {"decision": "separate", "a": {"doc_id": DOC, "row": 0, "row_key": gone},
                                        "b": {"doc_id": "ef" * 8, "row": 0, "row_key": gone}})):
        _by_position(kfx, kind, row=0, row_key=gone, **f)
    assert _untraced(kfx) == 0


def test_every_kind_of_decision_is_counted_once_and_only_in_its_own_profile(lfx):
    _separate(lfx, A1C[0])
    rec = json.loads(review.verified_path(lfx.data_root, "pa", DOC).read_text(encoding="utf-8"))
    rec["follow_ups"] = [{"page": 1, "text": CALL}]
    rec["med_mentions"] = [{"page": 1, "name_raw": "Examplestatin", "context": "med_list"}]
    gone = {t: rowkey.keys(rec, t)[0] for t in ("follow_ups", "med_mentions")}  # keys of a version the file never was
    for profile in ("pa", "pb"):
        for kind, f in ((followups.KIND, {"doc_id": DOC, "row": 0, "row_key": gone["follow_ups"], "status": "closed"}),
                        (reconcile.ANSWERED, {"key": f"dose_mismatch:{DOC}:0:it-00000000000000a1", "action": "dismiss", "row_key": gone["med_mentions"]}),
                        (reconcile.ANSWERED, {"key": "unlogged_mention:pa:omeprazole", "action": "dismiss"}),
                        (followups.KIND, {"doc_id": DOC, "row": 0, "status": "closed"}),
                        (followups.KIND, {"doc_id": "ef" * 8, "row": 0, "row_key": gone["follow_ups"], "status": "closed"})):
            events.append(lfx.data_root, profile, "desktop", events.new(kind, "2025-03-01T12:00:00Z", **f))
    assert _untraced(lfx) == 2
    _break_the_chain(lfx, **{"lab-1-ref_text": "4.0-5.6"})
    assert _untraced(lfx) == 3  # and the de-dup decision, whose other side still traces


def test_a_decision_made_again_stays_cleared_when_a_known_correction_then_edits_or_drops_its_row(kfx):
    _drop(kfx, "lab_results", 2)
    _close(kfx, 0)
    _break_the_chain(kfx, **{"lab-0-value_raw": "1.5"})
    assert _untraced(kfx) == 2
    _drop(kfx, "lab_results", 2)
    _close(kfx, 0)
    assert _untraced(kfx) == 0
    _correct(kfx, **{"lab-2-value_raw": "3.5", "fu-0-drop": "on"})
    assert _untraced(kfx) == 0 and _labs(kfx) == ["Alpha", "Beta"]


def test_a_dedup_pair_that_lost_its_other_row_is_not_counted(lfx):
    _separate(lfx, A1C[0])
    _break_the_chain(lfx, **{"lab-0-value_raw": "8"})
    assert _untraced(lfx) == 1
    _separate(lfx, A1C[0])
    assert _untraced(lfx) == 0
    ev = [e for _, e in events.read(lfx.data_root, ("dedup_override",), "pa")][0]
    other = next(s for s in (ev["a"], ev["b"]) if s["doc_id"] != DOC)
    rowdrop.act(lfx.data_root, "pa", other["doc_id"], {"action": "drop", "table": "lab_results", "row": str(other["row"])}, "desktop")
    assert _untraced(lfx) == 0


def test_a_lost_dedup_decision_is_cleared_by_a_positional_decision_on_the_same_row(lfx):
    _separate(lfx, A1C[0])
    _break_the_chain(lfx, **{"lab-0-value_raw": "8"})
    assert _untraced(lfx) == 1
    ev = [e for _, e in events.read(lfx.data_root, ("dedup_override",), "pa")][0]
    events.append(lfx.data_root, "pa", "desktop", events.new(
        "dedup_override", "2099-01-01T00:00:00Z", decision="separate",
        a={"doc_id": ev["a"]["doc_id"], "row": ev["a"]["row"]},
        b={"doc_id": ev["b"]["doc_id"], "row": ev["b"]["row"]},
    ))
    assert _untraced(lfx) == 0
