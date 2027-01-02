"""Closing a follow-up on the trends page (PLAN §5.1 `follow_ups`; an owner action, §4.5)."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from diagnoser import followups, trends
from diagnoser.fixtures import OWNER, write_demo_history
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import dump_hash, run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8773
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
LIPID = "d000000000000003"  # its follow-up: repeat the lipid panel


@pytest.fixture
def tfx(fx):
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _vendor(fx):
    return sha256_file(fx.files["digital"])[:16]


def _row(fx, doc_id):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return conn.execute("SELECT status, closed_by_doc, reason FROM follow_ups WHERE doc_id = ?", (doc_id,)).fetchone()
    finally:
        conn.close()


def _events(fx):
    return [json.loads(line) for p in sorted((fx.data_root / "events" / "pa").rglob("*.jsonl")) for line in p.read_text(encoding="utf-8").splitlines() if json.loads(line).get("kind") == "follow_up_closed"]


def test_the_answering_choices_are_the_profiles_later_documents(tfx):
    conn = trends.open_cache(tfx.ctx.cache_db)
    try:
        later = followups.later_documents(conn, "pa", LIPID)
    finally:
        conn.close()
    assert [d["doc_id"] for d in later] == [_vendor(tfx)]


def test_closing_with_an_answer_drops_it_at_once_and_rebuild_records_it(tfx):
    form = {"doc_id": LIPID, "row": "0", "row_key": _rk(tfx, LIPID), "status": "closed", "closed_by_doc": _vendor(tfx), "reason": "repeated in March"}
    r = _client(tfx).post("/trends/pa/follow-up", data=form, headers=POST)
    assert r.status_code == 303 and "msg=fu_closed" in r.headers["location"]
    (ev,) = _events(tfx)
    assert (ev["kind"], ev["doc_id"], ev["row"], ev["status"], ev["closed_by_doc"]) == ("follow_up_closed", LIPID, 0, "closed", _vendor(tfx))
    page = _client(tfx).get("/trends").text
    assert "Repeat the lipid panel" not in page  # gone before any rebuild
    assert _row(tfx, LIPID)[0] == "open"
    counts, _ = run_rebuild(tfx.ctx, tfx.cfg)
    assert counts["follow_ups_closed"] == 1
    assert _row(tfx, LIPID) == ("closed", _vendor(tfx), "repeated in March")
    assert "Repeat the lipid panel" not in _client(tfx).get("/trends").text


def _rk(tfx, doc_id: str, row: int = 0) -> str:
    conn = trends.open_cache(tfx.ctx.cache_db)
    try:
        return followups.rowkey.by_position(conn, "follow_ups").get((doc_id, row), "")
    finally:
        conn.close()


def test_dismissing_needs_no_document(tfx):
    r = _client(tfx).post("/trends/pa/follow-up", data={"doc_id": _vendor(tfx), "row": "0", "row_key": _rk(tfx, _vendor(tfx)), "status": "dismissed"}, headers=POST)
    assert r.status_code == 303
    run_rebuild(tfx.ctx, tfx.cfg)
    assert _row(tfx, _vendor(tfx)) == ("dismissed", None, None)


def test_two_rebuilds_with_a_closure_give_the_same_cache(tfx):
    _client(tfx).post("/trends/pa/follow-up", data={"doc_id": LIPID, "row": "0", "row_key": _rk(tfx, LIPID), "status": "closed"}, headers=POST)
    run_rebuild(tfx.ctx, tfx.cfg)
    first = dump_hash(tfx.ctx.cache_db)
    run_rebuild(tfx.ctx, tfx.cfg)
    assert dump_hash(tfx.ctx.cache_db) == first


@pytest.mark.parametrize("change", [
    {"row": "5"}, {"row": "x"}, {"doc_id": "zz"}, {"status": "open"}, {"status": ""},
    {"closed_by_doc": "d000000000000001"},  # earlier, not later
    {"reason": "x" * 201},
])
def test_the_page_refuses_what_it_didnt_offer(tfx, change):
    form = {"doc_id": LIPID, "row": "0", "row_key": _rk(tfx, LIPID), "status": "closed"} | change
    r = _client(tfx).post("/trends/pa/follow-up", data=form, headers=POST)
    assert r.status_code == 422 and "Not saved" in r.text
    assert _events(tfx) == []


def test_another_profiles_follow_up_is_refused(tfx):
    r = _client(tfx).post("/trends/pb/follow-up", data={"doc_id": LIPID, "row": "0", "row_key": _rk(tfx, LIPID), "status": "closed"}, headers=POST)
    assert r.status_code == 422 and _events(tfx) == []


def test_a_typed_identifier_in_the_reason_is_refused_by_kind(tfx):
    r = _client(tfx).post("/trends/pa/follow-up", data={"doc_id": LIPID, "row": "0", "row_key": _rk(tfx, LIPID), "status": "closed", "reason": f"asked {OWNER}"}, headers=POST)
    assert r.status_code == 422 and "known" in r.text and OWNER not in r.text.split("Not saved", 1)[1].split("</p>", 1)[0]
    assert _events(tfx) == []


def test_the_shape_of_an_identifier_in_the_reason_is_refused(tfx):
    r = _client(tfx).post("/trends/pa/follow-up", data={"doc_id": LIPID, "row": "0", "row_key": _rk(tfx, LIPID), "status": "closed", "reason": "call 212-555-0177"}, headers=POST)
    assert r.status_code == 422 and "(phone)" in r.text and _events(tfx) == []


def test_closing_needs_the_right_origin(tfx):
    r = _client(tfx).post("/trends/pa/follow-up", data={"doc_id": LIPID, "row": "0", "row_key": _rk(tfx, LIPID), "status": "closed"}, headers={"Origin": "http://evil"})
    assert r.status_code == 403 and _events(tfx) == []


def test_the_last_event_wins(tfx):
    c = _client(tfx)
    c.post("/trends/pa/follow-up", data={"doc_id": LIPID, "row": "0", "row_key": _rk(tfx, LIPID), "status": "dismissed"}, headers=POST)
    folder = next((tfx.data_root / "events" / "pa").rglob("*.jsonl"))
    later = followups.events.new("follow_up_closed", "2999-01-01T00:00:00Z", doc_id=LIPID, row=0, status="closed")
    with folder.open("a", encoding="utf-8") as f:
        f.write(json.dumps(later) + "\n")
    run_rebuild(tfx.ctx, tfx.cfg)
    assert _row(tfx, LIPID)[0] == "closed"


def _write(fx, profile, machine, ev):
    folder = fx.data_root / "events" / profile / "2026-11"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{machine}-2026-11-30.jsonl").write_text(json.dumps(ev) + "\n", encoding="utf-8")


@pytest.mark.parametrize("keyed", [True, False])
def test_an_event_under_another_profile_changes_nothing(tfx, keyed):
    conn = trends.open_cache(tfx.ctx.cache_db)
    key = followups.rowkey.by_position(conn, "follow_ups")[LIPID, 0]
    conn.close()
    ev = followups.events.new("follow_up_closed", "2026-11-30T12:00:00Z", doc_id=LIPID, row=0, status="closed", **({"row_key": key} if keyed else {}))
    _write(tfx, "pb", "desktop", ev)
    counts, _ = run_rebuild(tfx.ctx, tfx.cfg)
    assert counts["follow_ups_closed"] == 0 and _row(tfx, LIPID)[0] == "open"
    _write(tfx, "pa", "desktop", ev)
    run_rebuild(tfx.ctx, tfx.cfg)
    assert _row(tfx, LIPID)[0] == "closed"  # the same event in its own profile's folder counts


def test_a_follow_up_already_closed_cannot_be_closed_again(tfx):
    c = _client(tfx)
    rk = _rk(tfx, LIPID)
    assert c.post("/trends/pa/follow-up", data={"doc_id": LIPID, "row": "0", "row_key": rk, "status": "closed"}, headers=POST).status_code == 303
    assert c.post("/trends/pa/follow-up", data={"doc_id": LIPID, "row": "0", "row_key": rk, "status": "dismissed"}, headers=POST).status_code == 422
    assert len(_events(tfx)) == 1


def test_an_unwritable_event_file_shows_a_fixed_reason(tfx, monkeypatch):
    def fail(*a, **k):
        raise OSError("C:/somewhere/private")

    rk = _rk(tfx, LIPID)
    monkeypatch.setattr(followups.events, "append", fail)
    r = _client(tfx).post("/trends/pa/follow-up", data={"doc_id": LIPID, "row": "0", "row_key": rk, "status": "closed"}, headers=POST)
    assert r.status_code == 422 and "be written" in r.text and "somewhere" not in r.text


def test_pet_modality_matches_uppercase_only():
    assert followups._names_modality("Repeat PET scan", followups._words("Repeat PET scan"), "PET")
    assert not followups._names_modality("Avoid pet dander", followups._words("Avoid pet dander"), "PET")


def test_the_set_view_is_kept_across_closing_a_follow_up_and_switching_profile(tfx):
    client = _client(tfx)
    page = client.get("/trends?profile=pa&view=set").text
    assert 'action="/trends/pa/follow-up?view=set"' in page
    assert 'name="next" value="/trends?profile=pa&amp;view=set"' in page
    r = client.post("/profile/switch", data={"profile": "pb", "next": "/trends?profile=pa&view=set"}, headers=POST)
    assert r.headers["location"] == "/trends?profile=pb&view=set"

    form = {"doc_id": LIPID, "row": "0", "row_key": _rk(tfx, LIPID), "status": "closed"}
    r = client.post("/trends/pa/follow-up?view=set", data=form | {"reason": "call 212-555-0177"}, headers=POST)
    assert r.status_code == 422 and 'action="/trends/pa/follow-up?view=set"' in r.text
    r = client.post("/trends/pa/follow-up?view=set", data=form, headers=POST)
    assert r.headers["location"] == "/trends?profile=pa&msg=fu_closed&view=set#follow-ups"

    # The printed view carries nothing.
    page = client.get("/trends?profile=pa").text
    assert "view=set" not in page.split('name="next"', 1)[1].split(">", 1)[0]
    r = client.post("/profile/switch", data={"profile": "pb", "next": "/trends?profile=pa&view=bad"}, headers=POST)
    assert r.headers["location"] == "/trends?profile=pb"
