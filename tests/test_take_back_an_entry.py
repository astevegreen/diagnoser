""" "That was a mistake" on a medicine's start, dose change or stop: the time before it runs on as if it had never been
entered, and nothing in the event files is changed or removed. Synthetic entries only."""

import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from diagnoser import brief, events, issues, medications, rebuild, regimen, versioning
from diagnoser.errors import UserError
from diagnoser.rebuild import build
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8799
ORIGIN = f"http://127.0.0.1:{PORT}"
ITEM = "it-00000000000000e1"
OTHER = "it-00000000000000e2"


@pytest.fixture
def client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


@pytest.fixture
def log(fx):
    """Taken since January 2024, the dose raised that June; and another medicine started later."""
    rows = [
        (regimen.ADDED, {"item_id": ITEM, "name": "Examplestatin", "item_kind": "rx", "ingredients": ["Examplestatin"]}),
        (regimen.STARTED, {"item_id": ITEM, "date": "2024-01-05", "precision": "day", "dose_amount": 20, "dose_unit": "mg"}),
        (regimen.CHANGED, {"item_id": ITEM, "date": "2024-06-01", "precision": "day", "dose_amount": 40, "dose_unit": "mg"}),
        (regimen.ADDED, {"item_id": OTHER, "name": "Samplezole", "item_kind": "otc", "ingredients": ["Samplezole"]}),
        (regimen.STARTED, {"item_id": OTHER, "date": "2025-01-05", "precision": "day", "dose_amount": 10, "dose_unit": "mg"}),
    ]
    for n, (kind, said) in enumerate(rows):
        events.append(fx.data_root, "pa", "desktop", events.new(kind, **said) | {"ts": f"2025-02-05T09:0{n}:00Z"})
    return fx.data_root


def _post(client, **data):
    return client.post("/medications/pa", data=data, headers={"Origin": ORIGIN})


def _back(client, root, kind, item_id=ITEM, which=-1):
    log = medications.load(root, "pa")
    entry = [e for e in log.entries[item_id] if e["kind"] == kind][which]
    return _post(client, action="take_back", item_id=item_id, entry_id=entry["id"], newest=log.entries[item_id][-1]["id"])


def _cache(fx):
    conn = sqlite3.connect(":memory:")
    try:
        build(conn, fx.data_root)
        return conn.execute("SELECT * FROM regimen_periods ORDER BY period_id").fetchall()
    finally:
        conn.close()


def test_a_stop_and_the_start_made_to_repair_it_go_together(fx, client, log):
    before, cache = medications.load(log, "pa"), _cache(fx)
    _post(client, action="stop", item_id=ITEM, date="2026-03-01")
    _post(client, action="start", item_id=ITEM, date="2026-03-02", dose_amount="40", dose_unit="mg")
    lines = [p.read_text(encoding="utf-8") for p in sorted((log / "events" / "pa").rglob("*.jsonl"))]
    page = client.get("/medications?profile=pa").text
    assert "Stop, 1 Mar 2026" in page and "Also takes back what was entered after it: start, 2 Mar 2026." in page
    r = _back(client, log, regimen.STOPPED)
    assert r.status_code == 303 and "msg=med_entry_undone" in r.headers["location"]
    after = medications.load(log, "pa")
    assert (after.periods, after.open, after.skipped) == (before.periods, before.open, 0)
    now = _cache(fx)
    assert now == cache  # the database, and so every brief and every AI helper, reads as before
    kept = "".join(p.read_text(encoding="utf-8") for p in sorted((log / "events" / "pa").rglob("*.jsonl")))
    assert any(lines) and all(line in kept for text in lines for line in text.splitlines()) and kept.count(regimen.STOP_UNDONE) == 1


def test_a_dose_change_goes_and_the_dose_before_it_runs_on(fx, client, log):
    ids = [r[0] for r in _cache(fx)]
    assert _back(client, log, regimen.CHANGED).status_code == 303
    mine = [p for p in medications.load(log, "pa").periods if p["item_id"] == ITEM]
    assert [(p["dose_amount"], p["start_date"], p["stop_date"], p["stop_precision"]) for p in mine] == [(20, "2024-01-05", None, None)]
    assert [r[0] for r in _cache(fx)] == [i for i in ids if i != ids[ids.index(max(ids)) - 1]]  # the other medicine keeps its number
    page = client.get("/medications?profile=pa").text
    assert "40 mg" not in page.split('id="mistakes"')[0].split('id="history"')[1]


def test_a_start_goes_with_its_planned_dates_and_the_item_reads_as_never_taken(fx, client, log):
    _post(client, action="plan", item_id=OTHER, plan_from_1="2025-01-05", plan_to_1="2099-01-05")
    assert _back(client, log, regimen.STARTED, OTHER).status_code == 303
    now = medications.load(log, "pa")
    assert OTHER not in now.open and not now.plans and OTHER in now.withdrawn and not now.skipped
    page = client.get("/medications?profile=pa").text
    assert "its start was taken back, so it counts as never taken" in page and "On your list, but not marked as taken" not in page
    assert all(OTHER not in r for r in _cache(fx))
    _post(client, action="start", item_id=OTHER, date="2025-02-01")  # and it can be started for real
    assert medications.load(log, "pa").open[OTHER]["start_date"] == "2025-02-01"
    assert OTHER not in medications.load(log, "pa").withdrawn


def test_a_corrected_start_date_stays_when_a_later_dose_change_goes(client, log):
    _post(client, action="fix_start", item_id=ITEM, date="2023-12-01")
    _back(client, log, regimen.CHANGED)
    assert medications.load(log, "pa").open[ITEM]["start_date"] == "2023-12-01"


def test_a_start_that_followed_planned_dates_gives_the_course_before_it_back(client, log):
    _post(client, action="plan", item_id=OTHER, plan_from_1="2025-01-05", plan_to_1="2025-02-05")
    before = medications.load(log, "pa")
    assert _post(client, action="start", item_id=OTHER, date="2025-06-01").status_code == 303
    _back(client, log, regimen.STARTED, OTHER)
    after = medications.load(log, "pa")
    assert (after.periods, after.open, after.plans) == (before.periods, before.open, before.plans)


def test_a_page_that_is_out_of_date_takes_nothing_back(client, log):
    seen = medications.load(log, "pa").entries[ITEM]
    _post(client, action="stop", item_id=ITEM, date="2026-03-01")
    r = _post(client, action="take_back", item_id=ITEM, entry_id=seen[-1]["id"], newest=seen[-1]["id"])
    assert r.status_code == 422 and "something was entered for the medicine since" in r.text
    r = _post(client, action="take_back", item_id=ITEM, entry_id="ev-0000000000000000", newest="ev-0000000000000000")
    assert r.status_code == 422
    assert _back(client, log, regimen.STARTED).status_code == 303 and _back(client, log, regimen.STARTED, OTHER).status_code == 303
    assert medications.load(log, "pa").periods == []
    assert not re.search(r'id="mistakes"', client.get("/medications?profile=pa").text)


def test_the_kinds_are_read_wherever_the_log_is():
    assert regimen.ENTRY_UNDONE in regimen.EVENT_KINDS and regimen.ENTRY_UNDONE in issues.REPLAY_KINDS


def test_an_undo_that_names_a_doubled_answer_follows_the_copy_that_is_kept():
    ev = events.new(regimen.ENTRY_UNDONE, item_id=ITEM, entry_id="ev-b")
    assert events._renamed(ev, "pa", {("pa", "ev-b"): "ev-a"})["entry_id"] == "ev-a"
    ev = events.new(regimen.STOP_UNDONE, item_id=ITEM, stop_id="ev-b")
    assert events._renamed(ev, "pa", {("pa", "ev-b"): "ev-a"})["stop_id"] == "ev-a"


def test_a_database_of_an_older_version_that_ignored_a_taken_back_dose_isnt_used(fx, monkeypatch):
    root, item = fx.data_root, "it-00000000000000e1"
    change = events.new(regimen.CHANGED, item_id=item, date="2024-06-01", precision="day", dose_amount=40, dose_unit="mg")
    for n, e in enumerate((
            events.new(regimen.ADDED, item_id=item, name="Examplestatin", item_kind="rx", ingredients=["Examplestatin"]),
            events.new(regimen.STARTED, item_id=item, date="2024-01-05", precision="day", dose_amount=20, dose_unit="mg"),
            change, events.new(regimen.ENTRY_UNDONE, item_id=item, entry_id=change["id"]))):
        events.append(root, "pa", "desktop", e | {"ts": f"2025-02-05T09:0{n}:00Z"})
    with monkeypatch.context() as m:
        real = regimen.Log.apply
        m.setattr(regimen.Log, "apply", lambda self, p, e: None if e.get("kind") == regimen.ENTRY_UNDONE else real(self, p, e))
        m.setattr(rebuild, "SCHEMA_VERSION", "m1.16-older-import-allergies")
        rebuild.run_rebuild(fx.ctx, fx.cfg)
    assert versioning.cache_skew(fx.ctx.cache_db, rebuild.SCHEMA_VERSION) == "older"  # what the page's notice goes by
    with pytest.raises(UserError, match="rebuild"):
        brief.current(root, fx.ctx.cache_db, "pa")
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    brief.current(root, fx.ctx.cache_db, "pa")
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        assert conn.execute("SELECT dose_amount FROM regimen_periods WHERE item_id = ?", (item,)).fetchall() == [(20,)]
    finally:
        conn.close()


def _mistakes(client):
    return client.get("/medications?profile=pa").text.split('id="mistakes"')[1]


def test_the_list_names_the_corrected_start_date_and_the_planned_dates_that_go(client, log):
    _post(client, action="fix_start", item_id=ITEM, date="2023-12-01")
    page = _mistakes(client)
    assert "Start, 1 Dec 2023" in page and "5 Jan 2024" not in page and "Planned dates that go" not in page
    _post(client, action="plan", item_id=ITEM, plan_from_1="2024-01-05", plan_to_1="2099-01-05")
    rows = _mistakes(client).split("<li>")
    [row] = [r for r in rows if "Planned dates that go with it" in r]  # the dose change alone leaves them
    assert "<strong>Start, 1 Dec 2023</strong>" in row and "5 Jan 2024 to 5 Jan 2099" in row


def test_only_an_undo_of_one_of_two_entries_from_one_phone_answer_settles_them(client, log):
    third = "it-00000000000000e3"
    events.append(log, "pa", "desktop", events.new(regimen.ADDED, item_id=third, name="Samplezole", item_kind="otc", ingredients=[]) | {"ts": "2025-03-01T09:00:00Z"})
    _back(client, log, regimen.STARTED, OTHER)
    for machine, item in (("desktop", OTHER), ("laptop", third)):
        events.append(log, "pa", machine, events.new(regimen.STARTED, item_id=item, date="2025-03-02", precision="day", via="phone", response_id="resp-twin-9"))
    note = "is logged for both"
    assert note in client.get("/medications?profile=pa").text
    _post(client, action="change", item_id=third, date="2025-04-01", dose_amount="30", dose_unit="mg")
    assert _back(client, log, regimen.CHANGED, third).status_code == 303
    assert note in client.get("/medications?profile=pa").text  # a dose change taken back says nothing about the start
    assert _back(client, log, regimen.STARTED, third).status_code == 303
    assert note not in client.get("/medications?profile=pa").text
