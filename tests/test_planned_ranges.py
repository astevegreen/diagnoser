"""Planned dates on a medication (owner, 10 Dec 2026): when adding an item, or later on the page, the owner gives the
date ranges they expect to take it, and it counts as current only inside them (PLAN §5.2, `regimen` docstring)."""

import json
import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from steady_clock import date

from diagnoser import brief, events, medications, phone, regimen, trends
from diagnoser.dates import day_words
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

pytestmark = pytest.mark.usefixtures("steady_day")

P = "pa"
SHOT, PILL, OTHER = "it-00000000000000e1", "it-00000000000000e2", "it-00000000000000e3"
PORT = 8779
ORIGIN = f"http://127.0.0.1:{PORT}"


def day(n: int) -> str:
    """`n` days from today (negative: in the past)."""
    return (date.today() + timedelta(days=n)).isoformat()


def said(n: int) -> str:
    """That day as the page shows it, "6 Mar 2027"."""
    return day_words(day(n))


def ev(kind, n=0, **fields):
    return events.new(kind, f"2026-01-01T09:{n // 60:02d}:{n % 60:02d}Z", **fields)


def plan(*pairs):
    return [{"from": a, "to": b} for a, b in pairs]


def shown(fx):
    return [c["shown"] for c in medications.page_model(fx.data_root, P)["current"]]


def replay(*evs):
    log = regimen.Log()
    for e in evs:
        log.apply(P, e)
    return log


def spans(log):
    return [(p["start_date"], p["stop_date"], p["dose_amount"]) for p in log.effective()]


def added(item=SHOT, name="Exampleject"):
    return ev(regimen.ADDED, 0, item_id=item, name=name, item_kind="rx")


def started(start, item=SHOT, n=1, precision="day", **dose):
    return ev(regimen.STARTED, n, item_id=item, date=start, precision=precision, **({"dose_amount": 5} | dose))


def planned(ranges, item=SHOT, n=2):
    return ev(regimen.PLANNED, n, item_id=item, ranges=ranges)


# ---- the replay ------------------------------------------------------------------------------------------


def test_without_a_plan_nothing_changes():
    log = replay(added(), started("2027-01-10"), ev(regimen.STOPPED, 3, item_id=SHOT, date="2027-02", precision="month"))
    assert log.effective() == [p | {"planned_ranges": None} for p in log.periods]
    assert log.state(SHOT, "2027-02-10") == (None, None) and log.plan_end(SHOT) is None  # a month's stop counts from its first day
    assert log.state(SHOT, "2027-01-20")[0] == "current"  # before the stop's month: still taken (CLN-5)
    log = replay(added(), started("2027-01-10"))
    assert log.state(SHOT, "2026-01-01") == ("current", log.open[SHOT])  # an open period counts as now, as before


def test_a_plan_cuts_the_course_to_its_ranges_and_a_gap_is_not_taken():
    log = replay(added(), started("2027-01-10"), planned(plan(("2027-01-10", "2027-01-31"), ("2027-03-01", "2027-03-15"))),
                 ev(regimen.CHANGED, 3, item_id=SHOT, date="2027-02-10", precision="day", dose_amount=10))
    assert log.skipped == 0
    # A stop is the first day not taken: each piece ends the day after its range's last day; the change in the gap
    # takes effect from the next range.
    assert spans(log) == [("2027-01-10", "2027-02-01", 5.0), ("2027-03-01", "2027-03-16", 10.0)]
    assert all(json.loads(p["planned_ranges"]) == plan(("2027-01-10", "2027-01-31"), ("2027-03-01", "2027-03-15")) for p in log.effective())
    states = {d: log.state(SHOT, d)[0] for d in ("2027-01-05", "2027-01-10", "2027-01-31", "2027-02-01", "2027-03-15", "2027-03-16")}
    assert states == {"2027-01-05": "planned", "2027-01-10": "current", "2027-01-31": "current", "2027-02-01": "planned",
                      "2027-03-15": "current", "2027-03-16": "ended"}
    assert log.state(SHOT, "2027-02-01")[1]["start_date"] == "2027-03-01"  # the next planned piece
    assert log.state(SHOT, "2027-03-05")[1]["dose_amount"] == 10.0
    assert log.plan_end(SHOT) == "2027-03-16"


def test_a_stop_logged_before_the_plan_ends_stands_with_its_reason():
    log = replay(added(), started("2027-01-10"), planned(plan(("2027-01-10", "2027-01-31"), ("2027-03-01", "2027-03-15"))),
                 ev(regimen.STOPPED, 3, item_id=SHOT, date="2027-01-20", precision="day", stop_reason="rash", side_effect=True))
    [piece] = log.effective()
    assert (piece["stop_date"], piece["stop_reason"], piece["stopped_for_side_effect"]) == ("2027-01-20", "rash", 1)
    assert regimen.planned_last_day(piece) is None  # a logged stop, not the plan's end
    assert log.state(SHOT, "2027-01-25") == (None, None)


def test_a_stop_logged_after_the_plan_ended_changes_nothing_but_keeps_its_reason():
    log = replay(added(), started("2027-01-10"), planned(plan(("2027-01-10", "2027-01-31"))),
                 ev(regimen.STOPPED, 3, item_id=SHOT, date="2027-02-20", precision="day", stop_reason="finished"))
    [piece] = log.effective()
    assert (piece["stop_date"], piece["stop_reason"]) == ("2027-02-01", "finished")
    assert regimen.planned_last_day(piece) == "2027-01-31"
    # Before the logged stop's day (CLN-5): the plan's end came first, so it is stopped, not "ended" with an open course.
    assert log.state(SHOT, "2027-02-10") == (None, None) and log.state(SHOT, "2027-01-20")[0] == "current"


def test_a_once_item_counts_as_current_for_its_range():
    log = replay(added(), started("2027-05-02", frequency={"once": True}), planned(plan(("2027-05-02", "2027-05-29"))))
    assert spans(log) == [("2027-05-02", "2027-05-30", 5.0)]
    assert [log.state(SHOT, d)[0] for d in ("2027-05-02", "2027-05-29", "2027-05-30")] == ["current", "current", "ended"]


def test_a_later_plan_replaces_the_whole_plan_and_an_empty_one_takes_it_away():
    first = plan(("2027-01-10", "2027-01-31"))
    log = replay(added(), started("2027-01-10"), planned(first), planned(plan(("2027-01-10", "2027-02-28")), n=3))
    assert spans(log) == [("2027-01-10", "2027-03-01", 5.0)] and log.state(SHOT, "2027-02-15")[0] == "current"
    log = replay(added(), started("2027-01-10"), planned(first), planned([], n=3))
    assert spans(log) == [("2027-01-10", None, 5.0)] and log.plan(SHOT) == ()
    assert log.state(SHOT, "2027-06-01")[0] == "current"


def test_a_start_after_the_plan_ended_begins_a_new_course_without_the_plan():
    log = replay(added(), started("2027-01-10"), planned(plan(("2027-01-10", "2027-01-31"))), started("2027-04-01", n=3, dose_amount=7))
    assert log.skipped == 0
    assert [(p["start_date"], p["stop_date"], p["planned_ranges"] is not None) for p in log.effective()] == [
        ("2027-01-10", "2027-02-01", True), ("2027-04-01", None, False)]
    assert log.periods[0]["stop_date"] == "2027-02-01" and log.plan(SHOT) == ()
    assert log.state(SHOT, "2027-04-02") == ("current", log.open[SHOT])
    early = replay(added(), started("2027-01-10"), planned(plan(("2027-01-10", "2027-01-31"))), started("2027-01-20", n=3))
    assert early.skipped == 1 and spans(early) == [("2027-01-10", "2027-02-01", 5.0)]


@pytest.mark.parametrize("ranges", [
    "2027-01-10/2027-01-31",
    [{"from": "2027-01-10"}],
    [{"from": "2027-01-10", "to": "2027-01-31", "note": "x"}],
    [{"from": "2027-01", "to": "2027-02"}],
    [{"from": "2027-01-31", "to": "2027-01-10"}],
    [{"from": "2027-02-30", "to": "2027-03-01"}],
    plan(("2027-01-10", "2027-01-31"), ("2027-01-31", "2027-02-10")),  # overlapping on a day
    plan(("2027-03-01", "2027-03-10"), ("2027-01-10", "2027-01-31")),  # not in date order
    plan(("2027-01-10", "9999-12-31")),
    plan(("2026-12-01", "2027-01-09")),  # ends before the course started
    plan(*[((date(2027, 1, 10) + timedelta(days=2 * i)).isoformat(),) * 2 for i in range(regimen.MAX_RANGES + 1)]),  # one too many
])
def test_a_plan_that_doesnt_fit_is_skipped(ranges):
    log = replay(added(), started("2027-01-10"), planned(ranges))
    assert log.skipped == 1 and log.plan(SHOT) == ()


def test_a_plan_needs_an_open_course_and_a_change_after_its_end_is_skipped():
    assert replay(added(), planned(plan(("2027-01-10", "2027-01-31")))).skipped == 1  # never started
    stopped = replay(added(), started("2027-01-10"), ev(regimen.STOPPED, 3, item_id=SHOT, date="2027-01-12", precision="day"),
                     planned(plan(("2027-01-10", "2027-01-31")), n=4))
    assert stopped.skipped == 1
    late = replay(added(), started("2027-01-10"), planned(plan(("2027-01-10", "2027-01-31"))),
                  ev(regimen.CHANGED, 3, item_id=SHOT, date="2027-02-01", precision="day", dose_amount=9))
    assert late.skipped == 1 and spans(late) == [("2027-01-10", "2027-02-01", 5.0)]


@pytest.mark.parametrize("start, precision, first", [
    ("2027-01", "month", "2027-01-10"),    # some time that month: from the range's first day, and `said_start` keeps the month
    ("2027", "year", "2027-01-10"),
    ("2026-12", "month", "2027-01-10"),    # surely before the range: the range's first day
    (None, "unknown", "2027-01-10"),       # an unknown start says nothing
])
def test_a_start_before_the_range_counts_from_its_first_day(start, precision, first):
    log = replay(added(), started(start, precision=precision), planned(plan(("2027-01-10", "2027-01-31"))))
    (piece,) = log.effective()
    assert piece["start_date"] == first
    assert regimen.said_start(piece) == ((start, precision) if start and start.startswith("2027") else (first, "day"))


def test_check_tries_a_plan_without_changing_the_log():
    log = replay(added(), started("2027-01-10"))
    log.check(P, planned(plan(("2027-01-10", "2027-01-31"))))
    with pytest.raises(regimen.Skip):
        log.check(P, planned(plan(("2027-01-31", "2027-01-10"))))
    assert log.plan(SHOT) == () and log.skipped == 0


def test_a_copy_keeps_the_open_period_the_one_in_the_history():
    log = replay(added(), started("2027-01-10"), planned(plan(("2027-01-10", "2027-01-31"))))
    trial = log.copy()
    trial.apply(P, ev(regimen.STOPPED, 3, item_id=SHOT, date="2027-01-20", precision="day"))
    assert trial.periods[0]["stop_date"] == "2027-01-20" and log.periods[0]["stop_date"] is None and SHOT in log.open


# ---- the cache and its readers --------------------------------------------------------------------------


def put(fx, e):
    events.append(fx.data_root, P, "desktop", e)


@pytest.fixture
def pfx(fx):
    """SHOT: planned around today with a gap that holds today; PILL: planned through yesterday (ended); OTHER: open, no
    plan. Dates count from today, since what is current depends on it."""
    put(fx, added())
    put(fx, started(day(-20), dose_amount=5))
    put(fx, planned(plan((day(-20), day(-10)), (day(5), day(15)))))
    put(fx, added(PILL, "Examplecillin"))
    put(fx, started(day(-30), item=PILL, n=3))
    put(fx, planned(plan((day(-30), day(-1))), item=PILL, n=4))
    put(fx, added(OTHER, "Examplestatin"))
    put(fx, started(day(-400), item=OTHER, n=5))
    run_rebuild(fx.ctx, fx.cfg)
    return fx


@pytest.fixture
def conn(pfx):
    c = trends.open_cache(pfx.ctx.cache_db)
    yield c
    c.close()


def test_rebuild_stores_the_pieces_with_their_plan(pfx):
    db = sqlite3.connect(pfx.ctx.cache_db)
    rows = db.execute("SELECT item_id, start_date, stop_date, stop_precision, planned_ranges FROM regimen_periods "
                      "ORDER BY period_id % 1000000, period_id").fetchall()
    db.close()
    assert [r[:4] for r in rows] == [(SHOT, day(-20), day(-9), "day"), (SHOT, day(5), day(16), "day"),
                                     (PILL, day(-30), day(0), "day"), (OTHER, day(-400), None, None)]
    assert json.loads(rows[0][4]) == plan((day(-20), day(-10)), (day(5), day(15))) and rows[3][4] is None


def test_what_was_taken_on_a_day_follows_the_plan(conn):
    def names(d):
        return sorted(p["name_entered"] for p in regimen.regimen_on(conn, P, d))

    assert names(day(-15)) == ["Examplecillin", "Exampleject", "Examplestatin"]
    assert names(day(0)) == ["Examplestatin"]  # in the shot's gap, after the pill's plan
    assert names(day(10)) == ["Exampleject", "Examplestatin"]
    assert {p["item_id"] for p in regimen.regimen_near(conn, P, day(-3), [])} == {SHOT, PILL, OTHER}


def test_the_brief_lists_only_what_is_current_today(conn):
    meds = brief._medications(conn, P, brief.LIMITS, 0, day(0))
    assert [r["name"] for r in meds["rows"]] == ["Examplestatin"]
    meds = brief._medications(conn, P, brief.LIMITS, 0, day(7))
    assert [(r["name"], r["since"]) for r in meds["rows"]] == [("Exampleject", day(5)), ("Examplestatin", day(-400))]


def test_a_cache_from_before_planned_ranges_still_makes_a_brief(pfx):
    c = sqlite3.connect(pfx.ctx.cache_db)
    c.execute("ALTER TABLE regimen_periods DROP COLUMN planned_ranges")
    c.commit()
    c.close()
    c = trends.open_cache(pfx.ctx.cache_db)
    try:
        assert "Examplestatin" in [r["name"] for r in brief._medications(c, P, brief.LIMITS, 0, day(0))["rows"]]
        assert all(p["planned_ranges"] is None for p in regimen._periods(c, P))
    finally:
        c.close()


def test_the_chart_strip_draws_each_planned_piece(conn):
    periods = trends.med_periods(conn, P, day(-25), day(-5))
    assert sorted((p["name_entered"], p["start_date"], p["stop_date"]) for p in periods) == [
        ("Examplecillin", day(-30), day(0)), ("Exampleject", day(-20), day(-9)), ("Examplestatin", day(-400), None)]
    assert [p["start_date"] for p in trends.med_periods(conn, P, day(1), day(30)) if p["item_id"] == SHOT] == [day(5)]


def test_the_phone_lists_a_course_planned_for_later_but_not_one_whose_plan_ended(pfx):
    assert [i["id"] for i in phone.current_items(pfx.data_root)[P]] == [SHOT, OTHER]


# ---- the page ---------------------------------------------------------------------------------------------


def client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def post(c, data):
    return c.post(f"/medications/{P}", data=data, headers={"Origin": ORIGIN})


def test_adding_with_planned_dates_starts_on_the_first_day_and_shows_them(fx):
    c = client(fx)
    r = post(c, {"action": "add", "name": "Exampleject", "item_kind": "rx", "dose_amount": "5", "dose_unit": "mg", "frequency": "once",
                 "plan_from_2": day(10), "plan_to_2": day(20), "plan_from_1": day(-3), "plan_to_1": day(3)})
    assert r.status_code == 303 and "msg=med_added" in r.headers["location"]
    log = medications.load(fx.data_root, P)
    [item_id] = log.items
    assert (log.open[item_id]["start_date"], log.open[item_id]["start_precision"]) == (day(-3), "day")
    assert log.plan(item_id) == ((day(-3), day(3)), (day(10), day(20)))  # sorted by date
    page = c.get(r.headers["location"]).text
    assert f"since {said(-3)}, until {said(3)}" in page
    assert f"Planned dates: {said(-3)} to {said(3)}; {said(10)} to {said(20)}" in page
    assert 'name="plan_from_4"' in page  # the plan form offers blank rows after the saved ones


def test_adding_without_planned_dates_writes_no_plan(fx):
    post(client(fx), {"action": "add", "name": "Examplestatin", "item_kind": "rx", "date": day(-3)})
    assert events.read(fx.data_root, (regimen.PLANNED,), P) == []


@pytest.mark.parametrize("rows, reason", [
    ({"plan_from_1": "2027-01-10"}, "its first and its last day"),
    ({"plan_from_1": "2027-01", "plan_to_1": "2027-02"}, "YYYY-MM-DD"),
    ({"plan_from_1": "2027-01-31", "plan_to_1": "2027-01-10"}, "ends before it starts"),
    ({"plan_from_1": "2027-01-10", "plan_to_1": "2027-01-31", "plan_from_2": "2027-01-20", "plan_to_2": "2027-02-10"}, "overlap"),
    ({"plan_from_1": "2026-01-10", "plan_to_1": "2026-01-31", "date": "2026-03-01"}, "end before the item"),
    ({"plan_from_1": "2027-01-10", "plan_to_1": "2027-01-31", "date": "2027-03-01"}, "hasn&#39;t come yet"),
])
def test_planned_dates_that_dont_fit_are_refused_and_nothing_is_written(fx, rows, reason):
    r = post(client(fx), {"action": "add", "name": "Exampleject", "item_kind": "rx"} | rows)
    assert r.status_code == 422 and reason in r.text
    assert events.read(fx.data_root, regimen.EVENT_KINDS, P) == []


def test_the_plan_form_changes_extends_and_takes_away_the_dates(pfx):
    c = client(pfx)
    r = post(c, {"action": "plan", "item_id": SHOT, "plan_from_1": day(-20), "plan_to_1": day(30)})
    assert "msg=med_planned" in r.headers["location"]
    assert medications.load(pfx.data_root, P).state(SHOT, day(0))[0] == "current"
    r = post(c, {"action": "plan", "item_id": PILL, "plan_from_1": day(-30), "plan_to_1": day(2)})  # extends an ended plan
    assert medications.load(pfx.data_root, P).state(PILL, day(0))[0] == "current"
    r = post(c, {"action": "plan", "item_id": SHOT, "plan_from_1": "", "plan_to_1": ""})
    assert "msg=med_plan_cleared" in r.headers["location"] and medications.load(pfx.data_root, P).plan(SHOT) == ()
    assert c.get(r.headers["location"]).status_code == 200


def test_the_plan_form_needs_a_course_being_taken(fx):
    c = client(fx)
    post(c, {"action": "add", "name": "Examplestatin", "item_kind": "rx"})  # added, never started
    [item_id] = medications.load(fx.data_root, P).items
    r = post(c, {"action": "plan", "item_id": item_id, "plan_from_1": day(0), "plan_to_1": day(5)})
    assert r.status_code == 422 and "start it, with its planned dates, first" in r.text
    assert events.read(fx.data_root, (regimen.PLANNED,), P) == []


def test_the_page_splits_current_planned_for_later_and_ended(pfx):
    c = client(pfx)
    model = medications.page_model(pfx.data_root, P)
    assert [x["item"]["item_id"] for x in model["current"]] == [OTHER]
    assert [(x["item"]["item_id"], x["next"]) for x in model["planned"]] == [(SHOT, day(5))]
    assert set(model["ended"]) == {PILL} and model["ended"][PILL]["last"] == day(-1)
    assert PILL in {i["item_id"] for i in model["startable"]}
    page = c.get("/medications").text
    current = page.split('id="confirm"', 1)[1].split("</form>", 1)[0]
    assert "Examplestatin" in current and "Exampleject" not in current and "Examplecillin" not in current
    assert "Planned, not taken today" in page and f"next from {said(5)}" in page
    assert f"(planned dates ended {said(-1)})" in page and "Or extend its planned dates" in page
    assert "planned dates</td>" in page  # the history says why a planned piece ended


def test_confirming_lists_only_what_is_current(pfx):
    r = post(client(pfx), {"action": "confirm", "items": [SHOT, PILL, OTHER], "shown": shown(pfx)})
    assert "msg=med_confirmed" in r.headers["location"]
    assert medications.load(pfx.data_root, P).confirmed[P]["items"] == [OTHER]


def test_an_ended_course_starts_again_from_the_page(pfx):
    r = post(client(pfx), {"action": "start", "item_id": PILL, "date": day(0), "dose_amount": "2"})
    assert "msg=med_started" in r.headers["location"]
    log = medications.load(pfx.data_root, P)
    assert log.skipped == 0 and log.state(PILL, day(0)) == ("current", log.open[PILL]) and log.plan(PILL) == ()
    assert [(p["start_date"], p["stop_date"]) for p in log.effective() if p["item_id"] == PILL] == [(day(-30), day(0)), (day(0), None)]


def test_a_chart_hover_says_a_planned_end(fx):
    from diagnoser.fixtures import write_demo_history

    write_demo_history(fx)  # results from 2023-03 to 2025-03
    run_rebuild(fx.ctx, fx.cfg)
    c = trends.open_cache(fx.ctx.cache_db)
    try:
        rows = trends.series(c, P, "4548-4")
    finally:
        c.close()
    period = {"name_entered": "Exampleject", "dose_amount": 5.0, "dose_unit": "mg", "rxcui_ingredients": "[]",
              "start_date": "2024-01-10", "start_precision": "day", "stop_date": "2024-02-01", "stop_precision": "day",
              "start_bounds": ("2024-01-10", "2024-01-10"), "stop_bounds": ("2024-02-01", "2024-02-01"),
              "planned_ranges": json.dumps(plan(("2024-01-10", "2024-01-31")))}
    assert "(as planned)" in trends.chart_html("4548-4", rows, [period])
    assert "(as planned)" not in trends.chart_html("4548-4", rows, [period | {"planned_ranges": None}])


# ---- a date after today (CLN-5): refused on entry, pointing to planned dates -----------------------------


def _year_ahead() -> str:
    return str(date.today().year + 1)


@pytest.mark.parametrize("form", [
    {"action": "start", "item_id": PILL, "date": day(1)},
    {"action": "start", "item_id": PILL, "date_partial": _year_ahead()},
    {"action": "change", "item_id": OTHER, "date": day(1), "dose_amount": "7"},
    {"action": "stop", "item_id": OTHER, "date": day(8)},
    {"action": "add", "name": "Examplezole", "item_kind": "otc", "date": day(3)},
])
def test_a_start_change_or_stop_after_today_is_refused_and_nothing_is_written(pfx, form):
    before = events.read(pfx.data_root, regimen.EVENT_KINDS, P)
    r = post(client(pfx), form)
    assert r.status_code == 422 and regimen.AHEAD in r.text and "Planned dates" in regimen.AHEAD
    assert events.read(pfx.data_root, regimen.EVENT_KINDS, P) == before


def test_today_and_this_month_are_not_after_today(pfx):
    c = client(pfx)
    assert "msg=med_changed" in post(c, {"action": "change", "item_id": OTHER, "date": day(0), "dose_amount": "7"}).headers["location"]
    this_month = date.today().isoformat()[:7]
    assert "msg=med_stopped" in post(c, {"action": "stop", "item_id": OTHER, "date_partial": this_month}).headers["location"]
    assert medications.load(pfx.data_root, P).state(OTHER, day(0)) == (None, None)


def test_a_later_start_with_planned_dates_is_the_plan_and_counts_from_its_first_day(fx):
    r = post(client(fx), {"action": "add", "name": "Exampleject", "item_kind": "rx", "date": day(4),
                          "plan_from_1": day(4), "plan_to_1": day(9)})
    assert "msg=med_added" in r.headers["location"]
    log = medications.load(fx.data_root, P)
    [item_id] = log.items
    state, piece = log.state(item_id, day(0))
    assert (state, piece["start_date"]) == ("planned", day(4)) and log.state(item_id, day(4))[0] == "current"


def test_the_phone_queues_a_change_dated_after_today(pfx):
    from diagnoser import phone_queue
    from diagnoser.errors import UserError

    stop = events.new(regimen.STOPPED, "2026-01-01T10:00:00Z", via="phone", item_id=OTHER, date=day(2), precision="day")
    with pytest.raises(UserError, match="dated after today"):
        phone_queue._fits(pfx.data_root, P, [stop], "desktop")
    assert not phone._fits(pfx.data_root, P, [stop], "desktop")  # import queues it, for the owner
    assert phone._fits(pfx.data_root, P, [stop | {"date": day(0)}], "desktop")


def test_a_stop_logged_for_a_later_day_before_the_refusal_counts_from_its_day(pfx):
    """An entry written before the page refused it: the item is taken until the stop's day, as `context` says."""
    put(pfx, ev(regimen.STOPPED, 9, item_id=OTHER, date=day(6), precision="day"))
    log = medications.load(pfx.data_root, P)
    assert log.skipped == 0 and OTHER not in log.open
    assert log.state(OTHER, day(0))[0] == "current" and log.state(OTHER, day(6)) == (None, None)
    model = medications.page_model(pfx.data_root, P)
    assert [x["item"]["item_id"] for x in model["current"]] == [OTHER]
    assert OTHER not in {i["item_id"] for i in model["stopped"]}
    run_rebuild(pfx.ctx, pfx.cfg)
    c = trends.open_cache(pfx.ctx.cache_db)
    try:
        assert [r["name"] for r in brief._medications(c, P, brief.LIMITS, 0, day(0))["rows"]] == ["Examplestatin"]
        assert "Examplestatin" not in [r["name"] for r in brief._medications(c, P, brief.LIMITS, 0, day(6))["rows"]]
        from diagnoser import evidence

        [item] = [i for i in evidence._medications(c, 1, P, None, day(0)) if i["item_id"] == OTHER]
        assert item["active"]
    finally:
        c.close()
    r = post(client(pfx), {"action": "confirm", "items": [OTHER], "shown": shown(pfx)})
    assert "msg=med_confirmed" in r.headers["location"] and medications.load(pfx.data_root, P).confirmed[P]["items"] == [OTHER]


def test_a_later_start_with_planned_dates_may_not_come_after_their_first_day(fx):
    r = post(client(fx), {"action": "add", "name": "Exampleject", "item_kind": "rx", "date": day(6),
                          "plan_from_1": day(4), "plan_to_1": day(9)})
    assert r.status_code == 422 and regimen.AHEAD in r.text
    assert events.read(fx.data_root, regimen.EVENT_KINDS, P) == []


@pytest.mark.parametrize("dates", [{"date": day(2)}, {"date": day(-30), "stop_date": day(3)}])
def test_confirming_a_proposal_dated_after_today_is_refused(fx, run, dates):
    from conftest import confirm_settings

    doc = "e" * 16
    (fx.data_root / "verified" / P / f"{doc}.json").write_text(json.dumps(
        {"doc_id": doc, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1, "lab_results": []}),
        encoding="utf-8")
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    code, _, err = run(fx.ctx, "regimen", "propose", P, "Examplezole", "--kind", "otc", "--start", "2025", "--doc", doc)
    assert code == 0, err
    run_rebuild(fx.ctx, fx.cfg)
    db = sqlite3.connect(fx.ctx.cache_db)
    [(key,)] = db.execute("SELECT key FROM reconciliation_items WHERE kind = 'proposed'").fetchall()
    db.close()
    r = post(client(fx), {"action": "reconcile_confirm", "key": key, "mode": "add", "name": "Examplezole", "item_kind": "otc"} | dates)
    assert r.status_code == 422 and regimen.AHEAD in r.text
    assert events.read(fx.data_root, regimen.EVENT_KINDS, P) == []
    assert events.read(fx.data_root, ("reconciliation_answered",), P) == []


def test_planning_a_course_renumbers_no_other_period(pfx):
    def ids():
        db = sqlite3.connect(pfx.ctx.cache_db)
        try:
            return {n: (item, start) for n, item, start in db.execute("SELECT period_id, item_id, start_date FROM regimen_periods")}
        finally:
            db.close()

    step = regimen.PIECE_STEP
    before = ids()
    assert before == {1: (SHOT, day(-20)), 1 + step: (SHOT, day(5)), 2: (PILL, day(-30)), 3: (OTHER, day(-400))}
    put(pfx, planned(plan((day(-20), day(-10)), (day(5), day(7)), (day(9), day(15))), n=6))
    put(pfx, ev(regimen.CHANGED, 7, item_id=OTHER, date=day(-1), precision="day", dose_amount=9))
    run_rebuild(pfx.ctx, pfx.cfg)
    after = ids()
    assert after == before | {1 + 2 * step: (SHOT, day(9)), 4: (OTHER, day(-1))}
    # Readers get the logged order, each period's pieces together, whatever their ids.
    c = trends.open_cache(pfx.ctx.cache_db)
    try:
        assert [p["period_id"] for p in regimen._periods(c, P)] == [1, 1 + step, 1 + 2 * step, 2, 3, 4]
    finally:
        c.close()


@pytest.mark.parametrize("one_save", [True, False])
def test_a_stop_before_the_first_planned_day_shows_as_never_taken(fx, one_save):
    from diagnoser import evidence, issues, safety_rules

    c = client(fx)
    stop = {"stop_reason": "changed my mind"}
    add = {"action": "add", "name": "Exampleject", "item_kind": "rx", "date": day(-20), "dose_amount": "5", "plan_from_1": day(-5), "plan_to_1": day(9)}
    assert post(c, add | ({"stop_date": day(-10)} | stop if one_save else {})).status_code == 303
    item_id = next(iter(medications.load(fx.data_root, P).items))
    if not one_save:
        assert post(c, {"action": "stop", "item_id": item_id, "date": day(-10)} | stop).status_code == 303
    model = medications.page_model(fx.data_root, P)
    [row] = model["history"]
    assert row["never_taken"] and (row["stop"], row["stop_reason"]) == (day(-10), "changed my mind")
    assert model["current"] == model["planned"] == [] and model["never_taken"] == {item_id}
    past = c.get("/medications").text.split('id="past"', 1)[1]
    assert "never taken</strong>" in past and f"stopped {said(-10)}" in past and "changed my mind" in past

    # Nowhere does it count as taken.
    log = issues.load(fx.data_root, P).regimen
    for n in (-20, -15, -10, 0):
        assert not safety_rules.taken_near(log, P, ["Exampleject"], day(n), None)
    run_rebuild(fx.ctx, fx.cfg)
    db = trends.open_cache(fx.ctx.cache_db)
    try:
        assert regimen._periods(db, P) == [] and brief._medications(db, P, brief.LIMITS, 0, day(0))["rows"] == []
        [item] = evidence._medications(db, 1, P, None, day(0))
        assert item["not_started"] and not item["active"] and item["periods"] == []
    finally:
        db.close()

    # Started again and taken: the earlier plan keeps its row, and the item is no longer one never taken.
    assert post(c, {"action": "start", "item_id": item_id, "date": day(-3)}).status_code == 303
    model = medications.page_model(fx.data_root, P)
    assert [h["never_taken"] for h in model["history"]] == [False, True] and model["never_taken"] == set()
    assert safety_rules.taken_near(issues.load(fx.data_root, P).regimen, P, ["Exampleject"], day(0), None)
