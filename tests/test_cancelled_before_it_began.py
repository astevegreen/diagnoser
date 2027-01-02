"""A planned medicine cancelled before its first planned day, looked at after that day has passed. Synthetic entries only.

A stop dated "2026-11" can mean a day up to the 30th, and one with no date any day, but neither came later than the day after
it was saved: the page takes no stop dated ahead, and a stop is the first day without the medicine. So one saved on the 20th
surely came before a plan that began on the 25th, whatever day it is looked at."""

import json
import sqlite3
from datetime import timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from diagnoser import brief, dates, events, medications, rebuild, regimen, safety_rules, versioning
from diagnoser.errors import UserError
from diagnoser.rebuild import build, run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8797
ORIGIN = f"http://127.0.0.1:{PORT}"
ITEM = "it-00000000000000f1"
CANCELLED = "2026-11-20"
PLAN = ("2026-11-25", "2026-12-20")
LATER = "2026-12-10"  # the planned dates have begun
COARSE = ["2026-11", "2026", None]


@pytest.fixture(autouse=True)
def _zone(monkeypatch):
    monkeypatch.setattr(dates, "LOCAL_ZONE", timezone.utc)


def _of(value):
    return {"date": value, "precision": "unknown" if value is None else {4: "year", 7: "month", 10: "day"}[len(value)]}


def _mg(amount):
    return {"dose_amount": amount, "dose_unit": "mg", "frequency": {"per_day": 1}}


def _ranges(*pairs):
    return [{"from": a, "to": b} for a, b in pairs]


def _put(fx, kind, saved, **fields):
    """One entry, saved at noon of a day, or at the time given."""
    ev = events.new(kind, saved if "T" in saved else f"{saved}T12:00:00Z", item_id=ITEM, **fields)
    events.append(fx.data_root, "pa", "desktop", ev)
    return ev["id"]


def _planned(fx, *pairs, start="2026-11-10", dose=5, saved="2026-11-10"):
    _put(fx, regimen.ADDED, f"{saved}T09:00:00Z", name="Examplecillin", item_kind="rx", ingredients=["Examplecillin"])
    _put(fx, regimen.STARTED, f"{saved}T09:00:01Z", **_of(start), **_mg(dose))
    _put(fx, regimen.PLANNED, f"{saved}T09:00:02Z", ranges=_ranges(*(pairs or [PLAN])))


def _stop(fx, value, saved=CANCELLED, **more):
    return _put(fx, regimen.STOPPED, saved, **_of(value), **{"stop_reason": "not needed", **more})


def _amount(row):
    """"5 mg": the brief and Medications say how often in their own ways."""
    return " ".join(row["dose"].replace(",", "").split()[:2])


def _on_brief(fx, day=LATER):
    run_rebuild(fx.ctx, fx.cfg)
    section = brief.current(fx.data_root, fx.ctx.cache_db, "pa", day)["sections"]["medications"]
    return {k: [_amount(r) for r in s["rows"]] for k, s in (("now", section), ("planned", section["planned"]), ("stopped", section["stopped"]))}


def _history(fx, day=LATER):
    return [(_amount(h), h["never_taken"], h["stop"], h["stop_reason"]) for h in medications.page_model(fx.data_root, "pa", day)["history"]]


def _rows(fx):
    """The cancelled medicine's periods as `rebuild` makes them."""
    conn = sqlite3.connect(":memory:")
    try:
        build(conn, fx.data_root)
        return conn.execute("SELECT * FROM regimen_periods WHERE item_id = ? ORDER BY period_id", (ITEM,)).fetchall()
    finally:
        conn.close()


def _is_never_taken(fx, day=LATER):
    model = medications.page_model(fx.data_root, "pa", day)
    assert _on_brief(fx, day) == {"now": [], "planned": [], "stopped": []}
    assert [h["never_taken"] for h in model["history"]] == [True] and model["never_taken"] == {ITEM}
    assert not model["current"] and not model["planned"] and _rows(fx) == []
    return True


def _is_taken_and_stopped(fx, day=LATER):
    assert len(_on_brief(fx, day)["stopped"]) == 1 and [h[1] for h in _history(fx, day)] == [False] and len(_rows(fx)) == 1
    return True


# ---- cancelled before the first planned day ------------------------------------------------------------------------


@pytest.mark.parametrize(("start", "value"), [("2026-11-10", v) for v in (CANCELLED, *COARSE)] + [(PLAN[0], v) for v in COARSE])
def test_one_cancelled_before_its_first_planned_day_was_never_taken(fx, start, value):
    """Its start typed as the day it was prescribed, or as the add form saves it with planned dates alone: their first day."""
    _planned(fx, start=start)
    _stop(fx, value)
    assert _is_never_taken(fx)
    said = medications._when(value, _of(value)["precision"]) if value else "before the first planned day"  # not "date unknown"
    assert _history(fx) == [("5 mg", True, said, "not needed")]


@pytest.mark.parametrize("value", [CANCELLED, *COARSE])
def test_it_reads_the_same_whatever_day_it_is_looked_at(fx, value):
    _planned(fx)
    _stop(fx, value)
    for day in (CANCELLED, "2026-11-24", PLAN[0], "2026-11-26", LATER, "2027-02-01"):
        assert _is_never_taken(fx, day), day


@pytest.mark.parametrize("value", COARSE)
def test_one_cancelled_on_the_day_before_its_first_planned_day_was_never_taken(fx, value):
    _planned(fx)
    _stop(fx, value, saved="2026-11-24")
    assert _is_never_taken(fx)


# ---- a dose that never had a day -----------------------------------------------------------------------------------


@pytest.mark.parametrize("value", COARSE)
def test_a_dose_typed_and_stopped_between_two_planned_ranges_is_not_the_last_one_taken(fx, value):
    """10 mg until 31 October; in the gap it is changed to 50 mg and then stopped, before the second range."""
    _planned(fx, ("2026-08-01", "2026-10-31"), PLAN, start="2026-08-01", dose=10, saved="2026-08-01")
    _put(fx, regimen.CHANGED, f"{CANCELLED}T10:00:00Z", **_of("2026-11"), **_mg(50))
    _stop(fx, value)
    assert _on_brief(fx) == {"now": [], "planned": [], "stopped": ["10 mg"]}
    assert [h[0] for h in _history(fx)] == ["10 mg"]


@pytest.mark.parametrize("value", COARSE)
def test_a_dose_changed_before_the_first_planned_day_was_never_taken(fx, value):
    _planned(fx, dose=50)
    _put(fx, regimen.CHANGED, CANCELLED, **_of(value), **_mg(5))
    assert _on_brief(fx)["now"] == ["5 mg"]
    assert [h[0] for h in _history(fx)] == ["5 mg"] and len(_rows(fx)) == 1
    [row] = brief.current(fx.data_root, fx.ctx.cache_db, "pa", LATER)["sections"]["medications"]["rows"]
    assert (row["since"], row["taking_since"], row["dose_before"]) == (value or brief.NO_START, None, None)  # as typed, and no dose before it


# ---- one that was, or may have been, taken stays so ------------------------------------------------------------------


@pytest.mark.parametrize("value", COARSE)
@pytest.mark.parametrize("saved", ["2026-12-03", "2026-11-26", PLAN[0]])
def test_a_stop_saved_once_the_plan_had_begun_never_makes_it_untaken(fx, value, saved):
    """Saved on the first planned day itself, there may have been a dose that morning: its first day without is the next."""
    _planned(fx)
    _stop(fx, value, saved=saved)
    assert _is_taken_and_stopped(fx)


@pytest.mark.parametrize("value", COARSE)
def test_a_range_that_had_begun_stays_and_the_one_after_the_stop_goes(fx, value):
    _planned(fx, ("2026-11-01", "2026-11-10"), PLAN, start="2026-11-01", saved="2026-11-01")
    _stop(fx, value)
    assert _is_taken_and_stopped(fx)


def test_a_side_effect_says_that_it_was_taken(fx):
    """Whatever the dates say, a side effect came from a dose: it stays on the brief."""
    _planned(fx)
    _stop(fx, "2026-11", stop_reason="a rash", side_effect=True)
    assert _is_taken_and_stopped(fx)


@pytest.mark.parametrize("value", COARSE)
def test_no_red_flag_goes_quiet(fx, value):
    """A red flag reads a date known no closer as the day that keeps it on, and goes on doing so."""
    _planned(fx)
    _stop(fx, value)
    assert safety_rules.taken_near(medications.load(fx.data_root, "pa"), "pa", ["Examplecillin"], "2026-11-26", None)


# ---- the day it was saved ---------------------------------------------------------------------------------------------


def _replayed(**stop):
    base = [events.new(regimen.ADDED, "2026-11-10T09:00:00Z", item_id=ITEM, name="Examplecillin", item_kind="rx"),
            events.new(regimen.STARTED, "2026-11-10T09:00:01Z", item_id=ITEM, **_of(PLAN[0])),
            events.new(regimen.PLANNED, "2026-11-10T09:00:02Z", item_id=ITEM, ranges=_ranges(PLAN))]
    last = {"id": "ev-1", "kind": regimen.STOPPED, "item_id": ITEM, **_of("2026-11"), **stop}
    log = regimen.replay([("pa", ev) for ev in [*base, last]])
    assert not log.skipped
    return log


@pytest.mark.parametrize("stop", [{}, {"ts": None}, {"ts": ""}, {"ts": "not a time"}, {"ts": 7}, {"ts": "9999-12-31T12:00:00Z"}])
def test_an_entry_that_does_not_say_when_it_was_saved_reads_as_it_did(stop):
    log = _replayed(**stop)
    assert len(log.effective()) == len(log.effective(LATER)) == 1 and not log.never_taken(LATER)


@pytest.mark.parametrize("value", COARSE)
def test_a_course_with_a_change_dated_after_it_was_saved_reads_by_its_dates_alone(fx, value):
    """Its days of saving can't be right: a clock was wrong, or it was logged before the page refused such a date."""
    _planned(fx)
    _put(fx, regimen.CHANGED, "2026-11-19", **_of("2026-11-28"), **_mg(50))
    _stop(fx, value)
    assert _on_brief(fx)["stopped"] == ["50 mg"] and len(_rows(fx)) == 2


@pytest.mark.parametrize(("hours", "saved", "never"), [
    (-5, "2026-11-25T03:00:00Z", True),  # 22:00 on the 24th where it was saved
    (-5, "2026-11-25T06:00:00Z", False),  # 01:00 on the 25th
    (10, "2026-11-24T13:00:00Z", True),  # 23:00 on the 24th
    (10, "2026-11-24T22:00:00Z", False)])  # 08:00 on the 25th: a dose that morning is possible
def test_the_day_is_the_one_it_was_for_the_person(fx, monkeypatch, hours, saved, never):
    monkeypatch.setattr(dates, "LOCAL_ZONE", timezone(timedelta(hours=hours)))
    _planned(fx)
    _stop(fx, "2026-11", saved=saved)
    assert _is_never_taken(fx) if never else _is_taken_and_stopped(fx)


def test_the_page_keeps_the_day_it_was_saved_on_with_a_stop_and_a_dose_change(fx):
    _planned(fx, ("2099-01-01", "2099-02-01"), start="2026-11-10")
    c = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    for form in ({"action": "change", "dose_amount": "5"}, {"action": "stop", "date": "2026"}):
        assert c.post("/medications/pa", data={"item_id": ITEM, **form}, headers={"Origin": ORIGIN}).status_code == 303
    saved = [ev for _p, ev in events.read(fx.data_root, (regimen.CHANGED, regimen.STOPPED), "pa") if ev["item_id"] == ITEM]
    assert [ev.get("local_date") for ev in saved] == [dates.local_day(ev["ts"]) for ev in saved] and len(saved) == 2


def test_every_rebuild_gives_the_same_periods(fx, monkeypatch):
    """The day comes from the log: not from the clock, nor from the zone of the computer that rebuilds."""
    class NoClock(regimen.Date):
        @classmethod
        def today(cls):
            raise AssertionError("the rebuild read the clock")

    _planned(fx)
    _put(fx, regimen.STOPPED, "2026-11-25T03:00:00Z", **_of("2026-11"), local_date="2026-11-24")
    monkeypatch.setattr(regimen, "Date", NoClock)
    for hours in (-12, 0, 14):
        monkeypatch.setattr(dates, "LOCAL_ZONE", timezone(timedelta(hours=hours)))
        assert _rows(fx) == [], hours


def test_the_kept_day_wins_where_the_plan_had_begun(fx, monkeypatch):
    """Saved in the morning of the 25th, east of here, where the clock still says the 24th."""
    _planned(fx)
    _put(fx, regimen.STOPPED, "2026-11-24T22:00:00Z", **_of("2026-11"), local_date=PLAN[0])
    for hours in (-12, 0, 14):
        monkeypatch.setattr(dates, "LOCAL_ZONE", timezone(timedelta(hours=hours)))
        assert len(_rows(fx)) == 1, hours


# ---- a stop that was taken back -------------------------------------------------------------------------------------------


def test_a_stop_taken_back_leaves_nothing_of_its_day(fx):
    _planned(fx)
    before = medications.load(fx.data_root, "pa")
    stop = _stop(fx, "2026-11")
    _put(fx, regimen.STOP_UNDONE, "2026-11-21", stop_id=stop)
    after = medications.load(fx.data_root, "pa")
    assert json.dumps(after.periods) == json.dumps(before.periods) and not after.skipped
    assert _on_brief(fx)["now"] == ["5 mg"]


@pytest.mark.parametrize("value", COARSE)
@pytest.mark.parametrize(("again", "never"), [("2026-11-22", True), ("2026-12-03", False)])
def test_a_stop_taken_back_and_entered_again_counts_from_its_new_day(fx, value, again, never):
    _planned(fx)
    _put(fx, regimen.STOP_UNDONE, "2026-11-21", stop_id=_stop(fx, value))
    _stop(fx, value, saved=again)
    assert not medications.load(fx.data_root, "pa").skipped
    assert _is_never_taken(fx) if never else _is_taken_and_stopped(fx)


@pytest.mark.parametrize("value", COARSE)
def test_a_dose_change_taken_back_gives_the_dose_before_its_days_again(fx, value):
    _planned(fx)
    before = medications.load(fx.data_root, "pa")
    change = _put(fx, regimen.CHANGED, CANCELLED, **_of(value), **_mg(50))
    assert [h[0] for h in _history(fx)] == ["50 mg"]
    _put(fx, regimen.ENTRY_UNDONE, "2026-11-21", entry_id=change)
    after = medications.load(fx.data_root, "pa")
    assert json.dumps(after.periods) == json.dumps(before.periods) and not after.skipped
    assert _on_brief(fx)["now"] == ["5 mg"] and [h[0] for h in _history(fx)] == ["5 mg"]
    _stop(fx, value, saved="2026-12-03")
    assert _is_taken_and_stopped(fx) and _on_brief(fx)["stopped"] == ["5 mg"]


# ---- a database from before ---------------------------------------------------------------------------------------------------


def test_a_database_that_lists_it_as_taken_isnt_used(fx, monkeypatch):
    _planned(fx)
    _stop(fx, "2026-11")
    with monkeypatch.context() as m:
        m.setattr(regimen, "no_later", lambda ev: None)
        m.setattr(rebuild, "SCHEMA_VERSION", "m1.17-taken-back")
        run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM regimen_periods WHERE item_id = ?", (ITEM,)).fetchone() == (1,)
    finally:
        conn.close()
    assert versioning.cache_skew(fx.ctx.cache_db, rebuild.SCHEMA_VERSION) == "older"  # what the page's notice goes by
    with pytest.raises(UserError, match="rebuild"):
        brief.current(fx.data_root, fx.ctx.cache_db, "pa", LATER)
    assert _is_never_taken(fx)
