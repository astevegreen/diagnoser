"""The other source beside the pick: robust limits of agreement on percentage differences (owner, 10 Dec 2026).

Every value is invented.
"""

import sqlite3
from datetime import date, timedelta

import pytest

from diagnoser import biometrics

FIRST = date(2026, 3, 2)


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE profiles (profile_id INTEGER PRIMARY KEY, token TEXT NOT NULL)")
    conn.executemany("INSERT INTO profiles VALUES (?, ?)", [(1, "pa"), (2, "pb")])
    conn.executescript(biometrics.SCHEMA)
    return conn


def _day(n: int) -> str:
    return (FIRST + timedelta(days=n)).isoformat()


def _put(conn, source: str, values: dict[int, float], metric: str = "resting_hr", profile_id: int = 1) -> None:
    conn.executemany("INSERT INTO biometrics_daily VALUES (?, ?, ?, ?, ?, 'bpm', 'x')",
                     [(profile_id, _day(n), source, metric, v) for n, v in values.items()])


def _pick(conn, source: str, metric: str = "resting_hr", profile_id: int = 1) -> None:
    conn.execute("INSERT INTO biometric_source_pick VALUES (?, ?, ?)", (profile_id, metric, source))


def _offset(days: int, factor: float = 1.03) -> tuple[dict[int, float], dict[int, float]]:
    """A band, and a ring that reads about 3 % higher every day, give or take a little."""
    band = {n: 50.0 + n % 7 for n in range(days)}
    ring = {n: v * (factor + 0.002 * (n % 3 - 1)) for n, v in band.items()}
    return band, ring


# ---- the difference and the limits -------------------------------------------------------------


def test_the_difference_is_a_percentage_of_the_two_values_mean():
    assert biometrics.pct_difference(100, 110) == pytest.approx(100 * 10 / 105, abs=1e-4)
    assert biometrics.pct_difference(110, 100) == pytest.approx(-100 * 10 / 105, abs=1e-4)  # the other reading lower is negative
    assert biometrics.pct_difference(70.0, 70.0 + 1e-9) == 0  # a unit conversion's float noise isn't a difference
    assert biometrics.pct_difference(0, 0) is None and biometrics.pct_difference(-3, 1) is None  # a mean of 0 or below is skipped


def test_the_limits_are_the_median_plus_or_minus_196_scaled_mads():
    diffs = [-40, -2, -1, -1, 0, 0, 0, 1, 1, 1, 2, 2, 3, 30]  # median 0.5; absolute deviations' median 1.5
    half = biometrics.LOA_Z * biometrics.MAD_SCALE * 1.5
    assert biometrics.agreement_limits(diffs) == pytest.approx((0.5 - half, 0.5 + half))
    assert (biometrics.LOA_Z, biometrics.MAD_SCALE, biometrics.MIN_PAIRED_DAYS) == (1.96, 1.4826, 14)


def test_two_odd_days_dont_widen_the_limits_and_hide_themselves():
    diffs = [0.1 * (n % 5) for n in range(20)] + [25, -30]
    low, high = biometrics.agreement_limits(diffs)
    assert -1 < low < 0 < high < 1


def test_under_fourteen_differences_there_are_no_limits():
    assert biometrics.agreement_limits([1.0] * 13) is None
    assert biometrics.agreement_limits([1.0] * 14) == (1.0, 1.0)


# ---- beside: which days and which sources --------------------------------------------------------


def test_a_steady_offset_is_not_shown_beside_the_pick_but_an_odd_day_is():
    conn = _db()
    band, ring = _offset(30)
    ring[11], ring[20] = band[11] * 1.4, band[20] * 0.7
    _put(conn, "band", band)
    _put(conn, "ring", ring)
    _pick(conn, "band")
    (a,) = biometrics.beside(conn, "pa")
    assert (a["metric"], a["label"], a["pick"], a["source"], a["paired"]) == ("resting_hr", "resting heart rate", "band", "ring", 30)
    low, high = a["limits"]
    assert 2 < low < high < 4  # about +3 %, the ring's usual offset
    assert sorted(a["days"]) == [_day(11), _day(20)]
    assert a["days"][_day(11)] == {"value": band[11], "other": ring[11], "pct": biometrics.pct_difference(band[11], ring[11])}


def test_when_one_source_copies_the_other_any_day_that_differs_is_shown():
    conn = _db()
    band = {n: 50.0 + n % 7 for n in range(20)}
    _put(conn, "band", band)
    _put(conn, "copy", band | {6: band[6] + 1})  # the same reading on every day but one
    _pick(conn, "band")
    (a,) = biometrics.beside(conn, "pa")
    assert a["limits"] == (0, 0) and list(a["days"]) == [_day(6)]


def test_the_pick_decides_which_value_is_beside_which():
    conn = _db()
    band, ring = _offset(30)
    ring[11] = band[11] * 1.4
    _put(conn, "band", band)
    _put(conn, "ring", ring)
    _pick(conn, "ring")
    (a,) = biometrics.beside(conn, "pa")
    assert (a["pick"], a["source"]) == ("ring", "band")
    assert a["days"][_day(11)]["value"] == ring[11] and a["days"][_day(11)]["other"] == band[11]
    assert a["limits"][1] < -2  # seen from the ring, the band reads lower


def test_under_fourteen_paired_days_nothing_is_shown_however_far_apart():
    conn = _db()
    band, ring = _offset(13)
    ring[5] = band[5] * 3
    _put(conn, "band", band | {n: 55.0 for n in range(13, 40)})  # days only the band has aren't paired
    _put(conn, "ring", ring)
    _pick(conn, "band")
    (a,) = biometrics.beside(conn, "pa")
    assert (a["paired"], a["limits"], a["days"]) == (13, None, {})


def test_a_day_whose_mean_is_zero_or_below_isnt_paired():
    conn = _db()
    band, ring = _offset(14)
    band[3], ring[3] = 0.0, 0.0
    _put(conn, "band", band, "steps")
    _put(conn, "ring", ring, "steps")
    _pick(conn, "band", "steps")
    (a,) = biometrics.beside(conn, "pa")
    assert (a["paired"], a["limits"]) == (13, None)


def test_without_a_pick_or_a_second_source_nothing_is_listed():
    conn = _db()
    band, ring = _offset(20)
    _put(conn, "band", band)
    _put(conn, "ring", ring)
    _put(conn, "band", band, "steps")
    assert biometrics.beside(conn, "pa") == []  # two sources, no pick: the metric isn't shown at all
    _pick(conn, "band", "steps")
    assert biometrics.beside(conn, "pa") == []  # a pick with no other source
    _pick(conn, "scale")  # a pick of a source that has no rows: the view shows nothing, so nothing is beside it
    assert biometrics.beside(conn, "pa") == []


def test_each_other_source_is_judged_on_its_own_and_per_profile():
    conn = _db()
    band, ring = _offset(20)
    _, watch = _offset(20, factor=0.9)
    watch[4] = band[4] * 1.2
    _put(conn, "band", band)
    _put(conn, "ring", ring)
    _put(conn, "watch", watch)
    _put(conn, "band", {n: 50.0 for n in range(20)}, profile_id=2)
    _put(conn, "ring", {n: 90.0 for n in range(20)}, profile_id=2)  # the other profile's sources don't count here
    _pick(conn, "band")
    got = {a["source"]: a for a in biometrics.beside(conn, "pa")}
    assert sorted(got) == ["ring", "watch"]
    assert got["ring"]["days"] == {} and list(got["watch"]["days"]) == [_day(4)]
    assert -12 < got["watch"]["limits"][0] < got["watch"]["limits"][1] < -9  # about −10 %, the watch's own offset
    assert biometrics.beside(conn, "pb") == []  # no pick for that profile


def test_an_older_cache_without_the_pick_table_gives_nothing():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE profiles (profile_id INTEGER PRIMARY KEY, token TEXT NOT NULL)")
    assert biometrics.beside(conn, "pa") == []
