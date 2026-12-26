"""A dose change isn't a new medicine: the brief gives the day of this dose, since when it has been taken and, for some months,
the dose before. Where there may be a gap it says only what is known."""

import pytest
from test_brief import _ev
from test_brief_allergies import DAY, afx  # noqa: F401
from test_brief_whole_list import _add, _change, _lists, _mg, _plan

from diagnoser import brief, regimen
from diagnoser.rebuild import run_rebuild


def _again(fx, n, item, stop, stop_precision, start, precision):
    _ev(fx, regimen.STOPPED, f"2026-01-06T{n:02}:10:00Z", item_id=item, date=stop, precision=stop_precision)
    _ev(fx, regimen.STARTED, f"2026-01-06T{n:02}:11:00Z", item_id=item, date=start, precision=precision, **_mg(1000))


def _rows(fx):
    run_rebuild(fx.ctx, fx.cfg)
    return brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY)["sections"]["medications"]["rows"]


@pytest.mark.parametrize("agents", [False, True])
def test_a_dose_change_keeps_the_first_start_and_the_dose_before(afx, agents):  # noqa: F811
    one = _add(afx, 1, "Metozin", "2024-04", "month", **_mg(500))
    _change(afx, 1, one, "2025-02", "month", 850)
    _change(afx, 1, one, "2026-11-28", "day", 1000, minute=2)
    _change(afx, 2, _add(afx, 2, "Nostart", None, "unknown", **_mg(5)), "2026-02-28", "day", 10)
    _add(afx, 3, "Plainmed", "2026-03-01", **_mg(5))
    run_rebuild(afx.ctx, afx.cfg)
    (now, _planned), html = _lists(afx, agents=agents)
    assert [r[1:] for r in now] == [
        ["1000mgonceaday(before:850mgonceaday)", "2026-11-28;takingitsince2024-04"],
        ["10mgonceaday", "2026-02-28;takenbeforethentoo,startdatenotgiven"],  # changed more than six months ago
        ["5mgonceaday", "2026-03-01"]]
    assert "2026-11-28; taking it since 2024-04<" in html and "1000 mg once a day (before: 850 mg once a day)<" in html


def test_a_gap_or_a_possible_one_prints_the_later_start_alone(afx):  # noqa: F811
    gap = _add(afx, 1, "Gapmed", "2024-04-01", **_mg(500))
    _again(afx, 1, gap, "2025-01-10", "day", "2026-11-01", "day")
    month = _add(afx, 2, "Monthmed", "2024-04-01", **_mg(500))
    _again(afx, 2, month, "2026-11", "month", "2026-11", "month")  # stopped and started again some time that month
    same = _add(afx, 3, "Samemed", "2024-04-01", **_mg(500))
    _again(afx, 3, same, "2026-11-01", "day", "2026-11-01", "day")
    ranges = _add(afx, 4, "Twocourses", "2026-10-01", **_mg(5))
    _plan(afx, 4, ranges, ("2026-10-01", "2026-10-20"), ("2026-11-25", "2027-02-01"))
    after = _add(afx, 5, "Zapmed", "2024-04-01", **_mg(500))  # a change after the gap reaches back to the restart only
    _again(afx, 5, after, "2025-01-10", "day", "2026-02-01", "day")
    _change(afx, 5, after, "2026-11-05", "day", 2000, minute=20)
    assert [(r["name"], r["since"], r["taking_since"], r["dose_before"]) for r in _rows(afx)] == [
        ("Gapmed", "2026-11-01", None, None), ("Monthmed", "2026-11", None, None),
        ("Samemed", "2026-11-01", "2024-04-01", "500 mg once a day"),
        ("Twocourses", "2026-11-25", None, None), ("Zapmed", "2026-11-05", "2026-02-01", "1000 mg once a day")]


def test_the_dose_before_needs_a_known_day_and_a_known_dose(afx):  # noqa: F811
    _change(afx, 1, _add(afx, 1, "Nodate", "2024-04-01", **_mg(5)), None, "unknown", 10)
    _change(afx, 2, _add(afx, 2, "Nodose", "2024-04-01"), "2026-11-05", "day", 10)
    assert [(r["name"], r["dose_before"], r["taking_since"]) for r in _rows(afx)] == [("Nodate", None, "2024-04-01"), ("Nodose", None, "2024-04-01")]
