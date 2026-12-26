"""A phone response that both machines import before Drive syncs counts once, in rebuild and on the page (SAF-8)."""

import json
import shutil
import socket
import sqlite3
from contextlib import closing

import pytest

from diagnoser import events, issues, phone, phone_queue, regimen
from diagnoser.fixtures import EMAIL
from diagnoser.rebuild import run_rebuild

TS = "2026-11-20T14:30:00Z"
ITEM = "it-0a1b2c3d"
START = {"change": "start", "item": "Vitamin D3", "dose_amount": "2000", "dose_unit": "IU", "frequency": "Once a day", "date": "2026-11-18"}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("phone import tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def _drop(root, rid, section, answers, ts=TS):
    resp = {"version": 1, "response_id": rid, "submitted_at": ts, "email": EMAIL, "section": section, "profile": "pa", "answers": answers}
    (root / "inbox" / "phone" / f"{rid}.json").write_text(json.dumps(resp), encoding="utf-8")


def _added(root, machine="desktop", item=ITEM, name="Vitamin D3", ts="2026-01-05T09:00:00Z"):
    events.append(root, "pa", machine, events.new(regimen.ADDED, ts, item_id=item, name=name, item_kind="vitamin", ingredients=[name]))


def _started(root, machine="desktop"):
    events.append(root, "pa", machine, events.new(regimen.STARTED, "2026-01-05T09:00:01Z", item_id=ITEM, date="2026-01-05", precision="day"))


def _laptop(fx, tmp_path):
    """The other machine's copy of the data root, as Drive last synced it."""
    other = tmp_path / "laptop-root"
    shutil.copytree(fx.data_root, other)
    return other


def _sync(fx, other):
    """Drive brings the laptop's own event files across. Each machine writes only `<machine>-<day>.jsonl`, so nothing clashes."""
    for path in (other / "events").rglob("laptop-*.jsonl"):
        dest = fx.data_root / path.relative_to(other)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)


def _both_import(fx, tmp_path, rid, section, answers, before_laptop=None):
    """Each machine imports the same response from its own inbox before Drive syncs; then the laptop's events reach the desktop."""
    other = _laptop(fx, tmp_path)
    if before_laptop:
        before_laptop(other)
    for root, machine in ((fx.data_root, "desktop"), (other, "laptop")):
        _drop(root, rid, section, answers)
        assert phone.run_import(root, machine).imported == 1
    _sync(fx, other)
    copies = [ev for path in (fx.data_root / "events").rglob("*.jsonl") for _s, _st, ev in events.scan(path.read_bytes())
              if isinstance(ev, dict) and ev.get("response_id") == rid]
    assert len(copies) == 2 and len({ev["id"] for ev in copies}) == 2  # the files hold it twice, as the sync leaves them
    return other


def _cache_events(fx, rid):
    with closing(sqlite3.connect(fx.ctx.cache_db)) as conn:
        return [(eid, kind) for eid, kind, payload in conn.execute("SELECT event_id, kind, payload FROM events ORDER BY id")
                if json.loads(payload).get("response_id") == rid]


def _page_events(fx, rid):
    return [(ev["id"], ev["kind"]) for _p, ev in events.read(fx.data_root, phone.PHONE_KINDS) if ev.get("response_id") == rid]


@pytest.mark.parametrize("section, answers, kind, setup", [
    ("checkin", {"issue": "left knee", "severity": "4"}, "checkin_logged", None),
    ("new_issue", {"issue": "rash", "onset": "last week"}, "issue_reported", None),
    ("med_change", START, regimen.STARTED, "added"),
    ("med_change", {"change": "dose", "item": "Vitamin D3", "dose_amount": "1000", "dose_unit": "IU", "date": "2026-11-18"},
     regimen.CHANGED, "started"),
    ("med_change", {"change": "stop", "item": "Vitamin D3", "reason": "done", "date": "2026-11-18"}, regimen.STOPPED, "started"),
    ("confirm_list", {"confirmed_items": ["Vitamin D3"]}, regimen.CONFIRMED, "started"),
    ("med_change", {"change": "start", "item": "Other (type it)", "other": "Mag glycinate"}, phone_queue.UNMATCHED, None),
    ("Bowel diary", {"Bowel: Stool type": "Not sure"}, "diary_logged", None),
    ("Headache diary", {"Headache: Ended on": "2026-11-18"}, "diary_held", None),
], ids=["checkin", "new_issue", "start", "dose", "stop", "confirm_list", "queued", "diary", "diary_held"])
def test_every_kind_the_phone_writes_counts_once(fx, tmp_path, section, answers, kind, setup):
    if setup:
        _added(fx.data_root)
    if setup == "started":
        _started(fx.data_root)
    _both_import(fx, tmp_path, "r-002", section, answers)
    counts, _removed = run_rebuild(fx.ctx, fx.cfg)
    cached, shown = _cache_events(fx, "r-002"), _page_events(fx, "r-002")
    assert [k for _i, k in cached] == [kind] and cached == shown  # once, and the cache and the page keep the same copy
    assert counts["phone_answers_twice"] == 1
    assert counts["regimen_events_skipped"] == 0 and counts["issue_events_skipped"] == 0


def test_a_checkin_on_both_machines_is_one_checkin_in_the_cache_and_on_the_page(fx, tmp_path):
    _drop(fx.data_root, "r-001", "new_issue", {"issue": "left knee"}, ts="2026-11-19T10:00:00Z")
    phone.run_import(fx.data_root, "desktop")  # synced to both machines before r-002
    _both_import(fx, tmp_path, "r-002", "checkin", {"issue": "left knee", "severity": "4"})
    counts, _removed = run_rebuild(fx.ctx, fx.cfg)
    assert (counts["issue_checkins"], counts["issue_checkins_unmatched"]) == (1, 0)
    with closing(sqlite3.connect(fx.ctx.cache_db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM issue_checkins").fetchone() == (1,)
    assert len(issues.load(fx.data_root, "pa").checkins) == 1


def test_a_start_on_both_machines_is_one_period_on_the_page(fx, tmp_path):
    _added(fx.data_root)
    _both_import(fx, tmp_path, "r-002", "med_change", START)
    log = regimen.replay(events.read(fx.data_root, regimen.EVENT_KINDS))
    assert (len(log.periods), log.skipped) == (1, 0)
    counts, _removed = run_rebuild(fx.ctx, fx.cfg)
    assert (counts["regimen_periods"], counts["regimen_events_skipped"]) == (1, 0)


def test_the_first_copy_in_rebuilds_order_stands_whichever_machine_reads(fx, tmp_path):
    """Same time, same day: the machine name breaks the tie, so both machines keep the desktop's copy."""
    other = _both_import(fx, tmp_path, "r-002", "checkin", {"issue": "left knee", "severity": "4"})
    [desktop_id] = [ev["id"] for p in (fx.data_root / "events").rglob("desktop-*.jsonl")
                          for _s, _st, ev in events.scan(p.read_bytes()) if isinstance(ev, dict) and ev.get("response_id") == "r-002"]
    for path in (fx.data_root / "events").rglob("desktop-*.jsonl"):  # and the desktop's files reach the laptop
        dest = other / path.relative_to(fx.data_root)
        shutil.copyfile(path, dest)
    assert [i for i, _k in _page_events(fx, "r-002")] == [desktop_id]
    assert [ev["id"] for _p, ev in events.read(other, phone.PHONE_KINDS) if ev.get("response_id") == "r-002"] == [desktop_id]
    run_rebuild(fx.ctx, fx.cfg)
    assert [i for i, _k in _cache_events(fx, "r-002")] == [desktop_id]


def test_an_earlier_copy_stands_over_a_later_one(fx, tmp_path):
    """A change for an item that went on one machine's log after the phone sent it is timed just after the item there;
    the copy timed at the response itself comes first in rebuild's order and stands."""
    _added(fx.data_root)
    _both_import(fx, tmp_path, "r-002", "med_change", START,
                 before_laptop=lambda other: (shutil.rmtree(other / "events"), _added(other, machine="laptop", ts="2026-11-21T08:00:00Z")))
    [(_p, kept)] = [(p, ev) for p, ev in events.read(fx.data_root, (regimen.STARTED,)) if ev.get("response_id") == "r-002"]
    assert kept["ts"] == TS


def test_a_response_matched_on_one_machine_and_queued_on_the_other_isnt_left_waiting(fx, tmp_path):
    _added(fx.data_root)
    # the laptop hasn't the item yet, so it queues the name
    _both_import(fx, tmp_path, "r-002", "med_change", START, before_laptop=lambda other: shutil.rmtree(other / "events"))
    assert phone_queue.queue(fx.data_root, "pa") == []
    counts, _removed = run_rebuild(fx.ctx, fx.cfg)
    assert (counts["regimen_periods"], counts["regimen_events_skipped"]) == (1, 0)


def test_a_twin_entry_stays_closed_when_the_replay_skips_the_other_copy(fx, tmp_path):
    """The desktop's copy is on the log but the replay skips it (a stop of an item never started): the laptop's queued
    twin is still closed, since one answer can't be applied twice."""
    _added(fx.data_root)
    other = _laptop(fx, tmp_path)
    events.append(fx.data_root, "pa", "desktop",
                  events.new(regimen.STOPPED, TS, via="phone", response_id="r-002", item_id=ITEM, date="2026-11-18", precision="day"))
    _drop(other, "r-002", "med_change", {"change": "stop", "item": "Other (type it)", "other": "Mag glycinate"})
    assert phone.run_import(other, "laptop").queued == 1
    _sync(fx, other)
    assert phone_queue.queue(fx.data_root, "pa") == []
    assert regimen.replay(events.read(fx.data_root, regimen.EVENT_KINDS)).skipped == 1


def test_a_twin_entry_mapped_on_the_other_machine_is_settled(fx, tmp_path):
    """Both machines queue the response; the owner maps the laptop's entry before Drive syncs."""
    _added(fx.data_root)
    answers = {"change": "start", "item": "Other (type it)", "other": "Mag glycinate", "date": "2026-11-18"}
    other = _laptop(fx, tmp_path)
    for root, machine in ((fx.data_root, "desktop"), (other, "laptop")):
        _drop(root, "r-002", "med_change", answers)
        assert phone.run_import(root, machine).queued == 1
    phone_queue.map_name(other, "pa", "mag glycinate", ITEM, "laptop")
    _sync(fx, other)
    assert phone_queue.queue(fx.data_root, "pa") == []
    [(_p, started)] = events.read(fx.data_root, (regimen.STARTED,))
    assert started["response_id"] == "r-002"
    counts, _removed = run_rebuild(fx.ctx, fx.cfg)
    assert (counts["regimen_periods"], counts["regimen_events_skipped"]) == (1, 0)


def test_events_not_from_the_phone_are_never_merged(fx):
    for machine in ("desktop", "laptop"):
        _added(fx.data_root, machine=machine, item=f"it-{machine[:1] * 8}", name=f"Item {machine}")
        events.append(fx.data_root, "pa", machine, events.new("checkin_logged", TS, issue="left knee", response_id="r-002"))  # no via
    assert len(events.read(fx.data_root, ("checkin_logged",))) == 2
    counts, _removed = run_rebuild(fx.ctx, fx.cfg)
    assert counts["phone_answers_twice"] == 0


def test_rebuild_says_how_many_it_counted_once_and_not_as_records(fx, tmp_path, run):
    code, out, _err = run(fx.ctx, "rebuild")
    records = out.split(" record(s)")[0].rsplit(" ", 1)[1]
    _both_import(fx, tmp_path, "r-002", "checkin", {"issue": "left knee", "severity": "4"})
    code, out, _err = run(fx.ctx, "rebuild")
    assert code == 0 and "Counted 1 phone answer(s) once that both machines had imported." in out
    assert f" {records} record(s)" in out  # the copies left out aren't records
    assert "r-002" not in out


def test_every_field_that_names_a_dropped_copy_names_the_kept_one():
    """`resolves`, a dismissal's `note` and `entries`, and the parts of an acknowledged red flag's key."""
    copy = {"kind": "phone_note", "via": "phone", "response_id": "resp-note"}
    named = [{"kind": "checkin_logged", "resolves": "ev-bb"}, {"kind": "phone_note_dismissed", "note": "ev-bb"},
             {"kind": "phone_entry_dismissed", "entries": ["ev-bb", "ev-cc"]},
             {"kind": "red_flag_acknowledged", "key": "zindle-rule:ev-bb:is-ff"}]
    keyed = [((n,), "pa", ev) for n, ev in enumerate([copy | {"id": "ev-aa"}, copy | {"id": "ev-bb"}, *named])]
    kept, dropped = events.once_per_answer(keyed)
    assert dropped == 1
    assert [{k: v for k, v in ev.items() if k != "kind"} for _s, _p, ev in kept[1:]] == [
        {"resolves": "ev-aa"}, {"note": "ev-aa"}, {"entries": ["ev-aa", "ev-cc"]}, {"key": "zindle-rule:ev-aa:is-ff"}]
    assert named[2]["entries"] == ["ev-bb", "ev-cc"]  # the events read are left as they were


def _laptop_copy(other, rid):
    """The laptop's own copy of a phone answer, before the sync."""
    return next(ev for _p, ev in events.read(other, phone.PHONE_KINDS) if ev.get("response_id") == rid)


def test_an_edit_that_names_the_dropped_copy_reaches_the_kept_one(fx, tmp_path):
    other = _laptop(fx, tmp_path)
    for root, machine in ((fx.data_root, "desktop"), (other, "laptop")):
        _drop(root, "resp-issue", "new_issue", {"issue": "Synthetic rash"})
        _drop(root, "resp-check", "checkin", {"issue": "Synthetic rash", "severity": "4"}, ts="2026-11-21T14:30:00Z")
        assert phone.run_import(root, machine).imported == 2
    reported, checkin = _laptop_copy(other, "resp-issue"), _laptop_copy(other, "resp-check")
    issue_id = "is-" + reported["id"].removeprefix("ev-")
    events.append(other, "pa", "laptop", events.new(issues.UPDATED, "2026-11-22T10:00:00Z", issue_id=issue_id, body_site="left arm"))
    events.append(other, "pa", "laptop", events.new(issues.CLOSED, "2026-11-22T11:00:00Z", issue_id=issue_id, reason="gone"))
    events.append(other, "pa", "laptop", events.new(issues.CHECKIN_RETRACTED, "2026-11-22T12:00:00Z", checkin_id=checkin["id"]))
    _sync(fx, other)

    book = issues.load(fx.data_root, "pa")
    issue = next(i for i in book.issues.values() if i["title"] == "Synthetic rash")
    assert (issue["status"], issue["body_site"]) == ("closed", "left arm")
    assert [c for c in book.checkins if c.get("event_id") != checkin["id"]] == []  # removed, whichever copy was kept
    assert book.skipped == 0  # every edit found what it names
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    with closing(sqlite3.connect(fx.ctx.cache_db)) as conn:
        assert conn.execute("SELECT status FROM issues WHERE title = 'Synthetic rash'").fetchall() == [("closed",)]
