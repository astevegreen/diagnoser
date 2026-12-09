"""The medication log in the cache (PLAN §5.2, §6 M2a): events replayed into regimen_items and regimen_periods."""

import json
import sqlite3

import pytest
from conftest import confirm_settings

from diagnoser import events, regimen
from diagnoser.rebuild import dump_hash, run_rebuild

STATIN, VITD, INJ = "it-00000000000000a1", "it-00000000000000b2", "it-00000000000000c3"


def _ev(fx, kind, ts, profile="pa", **fields):
    events.append(fx.data_root, profile, "desktop", events.new(kind, ts, **fields))


def _log(fx):
    """A statin with a dose change then a stop for a side effect, vitamin D since some time in 2019, an injection once."""
    _ev(fx, regimen.ADDED, "2026-01-01T09:00:00Z", item_id=STATIN, name="Atorvastatin", item_kind="rx", ingredients=["atorvastatin"],
        form_route="tablet, oral")
    _ev(fx, regimen.STARTED, "2026-01-01T09:01:00Z", item_id=STATIN, date="2024-01-10", precision="day", dose_amount=10, dose_unit="mg",
        frequency={"per_day": 1}, reason="cholesterol", source="self")
    _ev(fx, regimen.CHANGED, "2026-01-01T09:02:00Z", item_id=STATIN, date="2024-06-01", precision="day", dose_amount=20, dose_unit="mg",
        frequency={"per_day": 1})
    _ev(fx, regimen.STOPPED, "2026-01-01T09:03:00Z", item_id=STATIN, date="2024-09", precision="month", stop_reason="muscle aches",
        side_effect=True)
    _ev(fx, regimen.ADDED, "2026-01-01T09:04:00Z", item_id=VITD, name="Vitamin D3 + K2", item_kind="supplement",
        ingredients=["cholecalciferol", "menaquinone"])
    _ev(fx, regimen.STARTED, "2026-01-01T09:05:00Z", item_id=VITD, date="2019", precision="year", dose_amount=1000, dose_unit="IU",
        frequency={"per_day": 1, "text": "with breakfast"})
    _ev(fx, regimen.ADDED, "2026-01-01T09:06:00Z", item_id=INJ, name="Corticosteroid injection", item_kind="rx")
    _ev(fx, regimen.STARTED, "2026-01-01T09:07:00Z", item_id=INJ, date="2025-02-03", precision="day", frequency={"once": True},
        body_site="left zindle", stop_reason=None)
    _ev(fx, regimen.STOPPED, "2026-01-01T09:08:00Z", item_id=INJ, date="2025-02-04", precision="day")


@pytest.fixture
def mfx(fx):
    _log(fx)
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    fx.counts = counts
    return fx


@pytest.fixture
def conn(mfx):
    c = sqlite3.connect(mfx.ctx.cache_db)
    yield c
    c.close()


def _names(periods):
    return sorted((p["name_entered"], p["dose_amount"]) for p in periods)


def test_rebuild_fills_the_items_and_periods(mfx, conn):
    assert (mfx.counts["regimen_items"], mfx.counts["regimen_periods"], mfx.counts["regimen_events_skipped"]) == (3, 4, 0)
    items = conn.execute("SELECT item_id, name_entered, kind, rxcui_ingredients FROM regimen_items ORDER BY item_id").fetchall()
    assert [i[:3] for i in items] == [(STATIN, "Atorvastatin", "rx"), (VITD, "Vitamin D3 + K2", "supplement"),
                                      (INJ, "Corticosteroid injection", "rx")]
    assert [x["name"] for x in json.loads(items[1][3])] == ["cholecalciferol", "menaquinone"]  # every ingredient


def test_a_dose_change_closes_one_period_and_opens_the_next(conn):
    rows = conn.execute(
        "SELECT dose_amount, start_date, start_precision, stop_date, stop_precision, stop_reason, stopped_for_side_effect, reason "
        "FROM regimen_periods WHERE item_id = ? ORDER BY period_id", (STATIN,)
    ).fetchall()
    assert rows == [
        (10.0, "2024-01-10", "day", "2024-06-01", "day", None, 0, "cholesterol"),
        (20.0, "2024-06-01", "day", "2024-09", "month", "muscle aches", 1, "cholesterol"),  # the reason carries over
    ]


def test_two_rebuilds_give_the_same_dump(mfx):
    first = dump_hash(mfx.ctx.cache_db)
    run_rebuild(mfx.ctx, mfx.cfg)
    assert dump_hash(mfx.ctx.cache_db) == first


def test_regimen_on_a_day_follows_the_history(mfx, conn):
    assert _names(regimen.regimen_on(conn, "pa", "2024-03-01")) == [("Atorvastatin", 10.0), ("Vitamin D3 + K2", 1000.0)]
    assert _names(regimen.regimen_on(conn, "pa", "2024-06-01")) == [("Atorvastatin", 20.0), ("Vitamin D3 + K2", 1000.0)]
    assert _names(regimen.regimen_on(conn, "pa", "2025-02-03")) == [("Corticosteroid injection", None), ("Vitamin D3 + K2", 1000.0)]
    assert regimen.regimen_on(conn, "pb", "2024-03-01") == []


def test_date_precision_is_respected(mfx, conn):
    """A stop "in September 2024" may or may not cover 2024-09-15; a start "in 2019" may or may not cover 2019-06-01."""
    sept = {p["name_entered"]: p["certain"] for p in regimen.regimen_on(conn, "pa", "2024-09-15")}
    assert sept == {"Atorvastatin": False, "Vitamin D3 + K2": True}
    assert [p["certain"] for p in regimen.regimen_on(conn, "pa", "2019-06-01")] == [False]
    assert regimen.regimen_on(conn, "pa", "2018-12-31") == []
    assert all(p["name_entered"] != "Atorvastatin" for p in regimen.regimen_on(conn, "pa", "2024-10-01"))


def test_regimen_near_takes_the_year_before_onset_and_each_flare(mfx, conn):
    near = regimen.regimen_near(conn, "pa", "2025-03-01")
    assert _names(near) == [("Atorvastatin", 10.0), ("Atorvastatin", 20.0), ("Corticosteroid injection", None), ("Vitamin D3 + K2", 1000.0)]
    assert _names(regimen.regimen_near(conn, "pa", "2026-06-01")) == [("Vitamin D3 + K2", 1000.0)]
    flare = regimen.regimen_near(conn, "pa", "2026-06-01", flares=("2024-02-01",))
    assert ("Atorvastatin", 10.0) in _names(flare) and ("Atorvastatin", 20.0) not in _names(flare)


@pytest.mark.parametrize("day, sure", [
    ("2024-01-09", {}),
    ("2024-01-10", {10.0: True}),  # the first day
    ("2024-05-31", {10.0: True}),
    ("2024-06-01", {20.0: True}),  # the day of the dose change belongs to the new dose
    ("2024-08-31", {20.0: True}),  # the last day before "September" can mean a stop
    ("2024-09-01", {20.0: False}),
    ("2024-09-29", {20.0: False}),
    ("2024-09-30", {}),
])
def test_certain_on_the_first_and_last_day(mfx, conn, day, sure):
    got = {p["dose_amount"]: p["certain"] for p in regimen.regimen_on(conn, "pa", day) if p["item_id"] == STATIN}
    assert got == sure


def test_certain_from_the_last_day_a_year_can_mean(mfx, conn):
    assert [p["certain"] for p in regimen.regimen_on(conn, "pa", "2019-01-01")] == [False]
    assert [p["certain"] for p in regimen.regimen_on(conn, "pa", "2019-12-30")] == [False]
    assert [p["certain"] for p in regimen.regimen_on(conn, "pa", "2019-12-31")] == [True]


@pytest.mark.parametrize("flare, near", [("2023-12-11", True), ("2023-12-10", False)])
def test_a_start_within_a_month_after_a_flare_is_near_it(mfx, conn, flare, near):
    """Started 2024-01-10, 30 or 31 days after the flare; the onset's own year ended long before."""
    got = _names(regimen.regimen_near(conn, "pa", "2021-06-01", flares=(flare,)))
    assert (("Atorvastatin", 10.0) in got) is near and ("Vitamin D3 + K2", 1000.0) in got


@pytest.mark.parametrize("month, last", [("2023-02", 28), ("2024-02", 29), ("2024-04", 30), ("2024-12", 31)])
def test_month_bounds(month, last):
    assert regimen.bounds(month, "month") == (f"{month}-01", f"{month}-{last}")


@pytest.mark.parametrize("kind, fields", [
    (regimen.STARTED, {"item_id": "it-00000000000000ff", "date": "2024-01-01", "precision": "day"}),  # no such item
    (regimen.STARTED, {"item_id": VITD, "date": "2024-01-01", "precision": "day"}),  # already open
    (regimen.CHANGED, {"item_id": STATIN, "date": "2025-01-01", "precision": "day"}),  # stopped, nothing open
    (regimen.STOPPED, {"item_id": VITD, "date": "2018", "precision": "year"}),  # before the start
    (regimen.STOPPED, {"item_id": VITD, "date": "2024-13", "precision": "month"}),
    (regimen.STOPPED, {"item_id": VITD, "date": "2024-02-30", "precision": "day"}),
    (regimen.STOPPED, {"item_id": VITD, "date": "2024-02", "precision": "day"}),  # date and precision disagree
    (regimen.ADDED, {"item_id": STATIN, "name": "again", "item_kind": "rx"}),  # id used
    (regimen.ADDED, {"item_id": "it-00000000000000d4", "name": "x", "item_kind": "herb"}),
    (regimen.ADDED, {"item_id": "bad", "name": "x", "item_kind": "rx"}),
    (regimen.CHANGED, {"item_id": VITD, "date": "2025-01-01", "precision": "day", "frequency": {"per_day": 1, "prn": True}}),
    (regimen.CHANGED, {"item_id": VITD, "date": "2025-01-01", "precision": "day", "dose_amount": "a lot"}),
    (regimen.STARTED, {"item_id": STATIN, "date": "2020", "precision": "year"}),  # overlaps the stopped course
    (regimen.STOPPED, {"item_id": VITD, "date": "2023-02-29", "precision": "day"}),  # not a leap year
    (regimen.STOPPED, {"item_id": VITD, "date": "２０２４", "precision": "year"}),  # digits must be ASCII
    (regimen.CHANGED, {"item_id": VITD, "date": "2025-01-01", "precision": "day", "source": "agent"}),
])
def test_an_event_that_doesnt_fit_is_skipped_and_counted(fx, kind, fields):
    _log(fx)
    _ev(fx, kind, "2026-02-01T00:00:00Z", **fields)
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["regimen_events_skipped"] == 1 and counts["regimen_periods"] == 4


def test_a_restart_after_the_last_stop_opens_a_new_period(fx):
    _log(fx)
    _ev(fx, regimen.STARTED, "2026-02-01T00:00:00Z", item_id=STATIN, date="2024-09", precision="month", dose_amount=5, dose_unit="mg")
    _ev(fx, regimen.STOPPED, "2026-02-01T00:01:00Z", item_id=VITD, date="2024-02-29", precision="day")  # a real leap day
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert (counts["regimen_periods"], counts["regimen_events_skipped"]) == (5, 0)


def test_regimen_near_an_onset_on_a_leap_day(mfx, conn):
    leap = regimen.regimen_near(conn, "pa", "2024-02-29")  # the window starts 2023-02-28
    assert _names(leap) == [("Atorvastatin", 10.0), ("Vitamin D3 + K2", 1000.0)]


@pytest.mark.parametrize("onset, names", [
    ("2025", {"Atorvastatin", "Vitamin D3 + K2", "Corticosteroid injection"}),
    ("2026-12", {"Vitamin D3 + K2"}),
])
def test_regimen_near_an_onset_known_to_a_month_or_year(mfx, conn, onset, names):
    assert {n for n, _ in _names(regimen.regimen_near(conn, "pa", onset))} == names


def test_regimen_near_a_year_takes_the_whole_year(mfx, conn):
    """From 12 months before its first day through its last."""
    whole = regimen.regimen_near(conn, "pa", "2025")
    for day in ("2025-01-01", "2025-12-31"):
        assert all(p in whole for p in regimen.regimen_near(conn, "pa", day))


def test_another_profiles_item_cannot_be_changed(fx):
    _log(fx)
    _ev(fx, regimen.STOPPED, "2026-02-01T00:00:00Z", profile="pb", item_id=VITD, date="2025-01-01", precision="day")
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["regimen_events_skipped"] == 1
    c = sqlite3.connect(fx.ctx.cache_db)
    try:
        assert c.execute("SELECT stop_date FROM regimen_periods WHERE item_id = ?", (VITD,)).fetchone() == (None,)
    finally:
        c.close()


def test_events_replay_in_time_order_not_file_order(fx):
    """The laptop's file sorts after the desktop's, but its start happened first."""
    _ev(fx, regimen.ADDED, "2026-01-01T09:00:00Z", item_id=VITD, name="Vitamin D3", item_kind="vitamin")
    events.append(fx.data_root, "pa", "zlaptop", events.new(regimen.STARTED, "2026-01-01T10:00:00Z", item_id=VITD, date="2020",
                                                            precision="year"))
    _ev(fx, regimen.STOPPED, "2026-01-01T11:00:00Z", item_id=VITD, date="2021", precision="year")
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert (counts["regimen_periods"], counts["regimen_events_skipped"]) == (1, 0)


def test_the_log_checks_an_entry_before_it_is_written():
    log = regimen.replay([("pa", {"kind": regimen.ADDED, "item_id": VITD, "name": "D3", "item_kind": "vitamin"})])
    log.check("pa", {"kind": regimen.STARTED, "item_id": VITD, "date": "2020", "precision": "year"})
    with pytest.raises(regimen.Skip):
        log.check("pa", {"kind": regimen.STOPPED, "item_id": VITD, "date": "2021", "precision": "year"})  # nothing open
    with pytest.raises(regimen.Skip):
        log.check("pb", {"kind": regimen.STARTED, "item_id": VITD, "date": "2020", "precision": "year"})
    assert not log.open and not log.periods  # checking changed nothing


def test_list_confirmed_is_kept_per_profile():
    log = regimen.replay([
        ("pa", {"kind": regimen.ADDED, "item_id": VITD, "name": "D3", "item_kind": "vitamin"}),
        ("pa", {"kind": regimen.CONFIRMED, "date": "2026-01-02", "items": [VITD], "ts": "t"}),
        ("pb", {"kind": regimen.CONFIRMED, "date": "2026-01-02", "items": [VITD]}),  # not pb's item
        (None, {"kind": regimen.CONFIRMED, "date": "2026-01-02", "items": ["it-00000000000000ff"]}),  # unknown item, unknown profile
    ])
    assert log.confirmed == {"pa": {"date": "2026-01-02", "items": [VITD], "ts": "t"}} and log.skipped == 2


def test_the_fixture_prescriptions_without_records_are_queued(conn):
    assert conn.execute("SELECT COUNT(*) FROM record_med_mentions").fetchone() == (0,)
    kinds = {k for (k,) in conn.execute("SELECT DISTINCT kind FROM reconciliation_items")}
    assert kinds == {"rx_without_record"}  # no record names them yet (reconcile.py)


def test_the_cli_reports_the_counts_only(mfx, run):
    confirm_settings(mfx)
    code, out, err = run(mfx.ctx, "rebuild")
    assert code == 0, err
    assert "Medications: 3 item(s), 4 period(s)." in out and "Atorvastatin" not in out
