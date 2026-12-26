"""The brief never prints a dose, a date or a "before" that the person didn't enter. Synthetic entries only.

The random test works out what was taken on each day from what was typed, by itself, and compares the brief with it.
`DOSE_SEEDS=300 uv run pytest tests/test_brief_doses_typed.py` runs more of it."""

import os
import random
from datetime import date, timedelta

import pytest
from test_brief import _ev
from test_brief_allergies import DAY, afx  # noqa: F401
from test_brief_whole_list import _add, _change, _mg, _plan

from diagnoser import brief, events, medications, regimen
from diagnoser.rebuild import run_rebuild

SEEDS = int(os.environ.get("DOSE_SEEDS", "6"))
NOT_GIVEN = "start date not given"


def _section(fx):
    run_rebuild(fx.ctx, fx.cfg)
    return brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY)["sections"]["medications"]


def _said(fx):
    return {r["name"]: (r["dose"], r["since"], r["taking_since"], r["dose_before"]) for r in _section(fx)["rows"]}


def _dose(amount):
    return f"{amount} mg once a day"


def test_a_dose_put_right_the_same_day_was_never_taken(afx):  # noqa: F811
    for n, (name, last) in enumerate([("Tozin", 10), ("Backmed", 5)], 1):
        item = _add(afx, n, name, "2024-01-01", **_mg(5))
        _change(afx, n, item, "2026-11-28", "day", 50)
        _change(afx, n, item, "2026-11-28", "day", last, minute=2)
    first = _add(afx, 3, "Firstmed", "2026-11-28", **_mg(50))
    _change(afx, 3, first, "2026-11-28", "day", 5)
    month = _add(afx, 4, "Monthmed", "2024-01-01", **_mg(5))  # it can't be known whether the 50 was taken for some days
    _change(afx, 4, month, "2026-11", "month", 50)
    _change(afx, 4, month, "2026-11", "month", 10, minute=2)
    assert _said(afx) == {
        "Tozin": (_dose(10), "2026-11-28", "2024-01-01", _dose(5)), "Backmed": (_dose(5), "2024-01-01", None, None),
        "Firstmed": (_dose(5), "2026-11-28", None, None), "Monthmed": (_dose(10), "2026-11", "2024-01-01", None)}


def test_a_stopped_medicine_gives_the_dose_that_was_taken(afx):  # noqa: F811
    item = _add(afx, 1, "Endmed", "2024-01-01", **_mg(5))
    _change(afx, 1, item, "2026-11-28", "day", 50)
    _ev(afx, regimen.STOPPED, "2026-01-06T01:10:00Z", item_id=item, date="2026-11-28", precision="day")
    assert [r["dose"] for r in _section(afx)["stopped"]["rows"]] == [_dose(5)]


def test_a_new_dose_with_no_date_never_gets_the_plan_s_first_day(afx):  # noqa: F811
    one = _add(afx, 1, "Planmed", "2026-11-01", **_mg(5))
    _change(afx, 1, one, None, "unknown", 20)
    _plan(afx, 1, one, ("2026-11-01", "2026-12-25"))
    two = _add(afx, 2, "Tworanges", "2026-10-01", **_mg(5))
    _change(afx, 2, two, None, "unknown", 20)
    _plan(afx, 2, two, ("2026-10-01", "2026-10-20"), ("2026-11-10", "2026-12-25"))
    _plan(afx, 3, _add(afx, 3, "Firstnotknown", None, "unknown", **_mg(5)), ("2026-11-01", "2026-12-25"))
    _plan(afx, 4, _add(afx, 4, "Earlystart", "2026-10-01", **_mg(5)), ("2026-11-01", "2026-12-25"))
    ahead = _add(afx, 5, "Aheadmed", "2026-10-01", **_mg(5))  # today is in the first range, and the dose before may reach the second
    _change(afx, 5, ahead, None, "unknown", 20)
    _plan(afx, 5, ahead, ("2026-11-20", "2026-12-05"), ("2026-12-20", "2026-12-25"))
    assert _said(afx) == {
        "Planmed": (_dose(20), NOT_GIVEN, "2026-11-01", None), "Tworanges": (_dose(20), NOT_GIVEN, None, None),
        "Firstnotknown": (_dose(5), "2026-11-01", None, None), "Earlystart": (_dose(5), "2026-11-01", None, None),
        "Aheadmed": (_dose(20), NOT_GIVEN, None, None)}
    page = {c["item"]["name_entered"]: c["since"] for c in medications.page_model(afx.data_root, "pa", DAY)["current"]}
    assert page["Planmed"] == page["Tworanges"] == "date unknown" and page["Firstnotknown"] == "2026-11-01"
    log = medications.load(afx.data_root, "pa")  # what counts as taken on a day stays as it was
    assert [(p["start_date"], p["dose_amount"]) for p in log.effective() if p["item_id"] == one] == [("2026-11-01", 5), ("2026-11-01", 20)]


# ---- the random test ---------------------------------------------------------------------------------------------


class Typed:
    """What a person typed of one medicine, and what was taken each day by it: an entry counts from its day until the next."""

    def __init__(self, fx, n, rnd):
        self.fx, self.n, self.rnd, self.minute = fx, n, rnd, 0
        self.item = f"it-{n + 0x7000:016x}"
        self.course: list[list[tuple]] = []  # each course's (day or None, dose), then a stop's (day, None)
        self.plan: list[tuple[str, str]] = []
        self.on = date(2025, 10, 1) + timedelta(days=rnd.randrange(200))

    def put(self, kind, **fields):
        self.minute += 1
        ev = events.new(kind, f"2026-01-06T{self.n:02}:{self.minute:02}:00Z", item_id=self.item, **fields)
        events.append(self.fx.data_root, "pa", "desktop", ev)
        return ev["id"]

    def later(self):
        """The next entry's day: often the same one, as when a slip is put right."""
        self.on = min(self.on + timedelta(days=self.rnd.choice([0, 0, 7, 20, 60, 120])), date.fromisoformat(DAY))
        return self.on.isoformat()

    def when(self, unknown=0.2):
        if self.rnd.random() < unknown:
            return None, {"date": None, "precision": "unknown"}
        day = self.later()
        return day, {"date": day, "precision": "day"}

    def write(self):
        rnd = self.rnd
        self.put(regimen.ADDED, name=f"Med {self.n}", item_kind="rx")
        for course in range(rnd.choice([1, 1, 2])):
            day, at = self.when(0.15 if not course else 0)
            dose = rnd.choice([5, 10, 20])
            self.put(regimen.STARTED, **at, **_mg(dose))
            self.course.append([(day, dose)])
            self.changes()
            if course == 0 and rnd.random() < 0.6:
                day = self.later()
                stop = self.put(regimen.STOPPED, date=day, precision="day")
                if rnd.random() < 0.4:
                    self.put(regimen.STOP_UNDONE, stop_id=stop)
                    self.changes()
                    break
                self.course[-1].append((day, None))
            else:
                break
        if self.course[-1][-1][1] is not None and rnd.random() < 0.4:
            first = max(self.on - timedelta(days=rnd.choice([0, 5, 30])), date(2025, 10, 1))
            gap = rnd.random() < 0.5
            ranges = [(first, date(2026, 11, 10) if gap and first < date(2026, 11, 10) else date(2027, 1, 31))]
            if ranges[0][1] < date(2026, 11, 30):
                ranges.append((date(2026, 11, 20), date(2027, 1, 31)))
            self.plan = [(a.isoformat(), b.isoformat()) for a, b in ranges]
            self.put(regimen.PLANNED, ranges=[{"from": a, "to": b} for a, b in self.plan])

    def changes(self):
        for _ in range(self.rnd.choice([0, 1, 1, 2, 3])):
            day, at = self.when()
            dose = self.rnd.choice([5, 10, 20, 50])
            self.put(regimen.CHANGED, **at, **_mg(dose))
            self.course[-1].append((day, dose))

    def unbroken(self) -> list[tuple]:
        """The entries since the last stop that wasn't followed by a start on the same day."""
        out: list[tuple] = []
        for course in self.course:
            if out and out[-1][1] is None:
                out = out[:-1] if out[-1][0] == course[0][0] else []
            out += course
        return out

    def taken(self) -> dict[str, tuple]:
        """Each day up to today -> its dose, for entries that all have a day."""
        out: dict[str, int] = {}
        for n, course in enumerate(self.course):
            for day, dose in course:
                d = date.fromisoformat(day)
                while d.isoformat() <= DAY:
                    out[d.isoformat()] = dose
                    d += timedelta(days=1)
            if n == len(self.course) - 1 and self.plan:
                for d in [d for d in out if d >= course[0][0] and not any(a <= d <= b for a, b in self.plan)]:
                    out[d] = None
        return {d: dose for d, dose in out.items() if dose is not None}


def _day_before(day):
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()


def _truth(taken):
    """(dose, since, taking since or None, dose before or None) from the days, or None when nothing is taken today."""
    if DAY not in taken:
        return None
    since = DAY
    while taken.get(_day_before(since)) == taken[DAY]:
        since = _day_before(since)
    first = since
    while _day_before(first) in taken:
        first = _day_before(first)
    before = taken.get(_day_before(since))
    return (_dose(taken[DAY]), since, first if first != since else None, _dose(before) if before and since >= "2026-05-30" else None)


@pytest.mark.parametrize("seed", range(SEEDS))
def test_the_brief_says_what_was_typed_and_nothing_else(afx, seed):  # noqa: F811
    rnd = random.Random(seed)
    meds = [Typed(afx, n, rnd) for n in range(1, 21)]
    for m in meds:
        m.write()
    said = _said(afx)
    assert not medications.load(afx.data_root, "pa").skipped  # every entry made counts
    dated = 0
    for m in meds:
        name, entries = f"Med {m.n}", [e for c in m.course for e in c]
        if all(day for day, _dose_ in entries):
            dated += 1
            assert said.get(name) == _truth(m.taken()), (name, m.course, m.plan)
            continue
        if name not in said:
            assert entries[-1][1] is None or m.plan, (name, m.course)
            continue
        got, since, taking, before = said[name]
        doses = {d for _day, d in entries if d}
        last = m.unbroken()
        run = len(last) - 1  # the first entry of the run of the last dose, over doses put right the same day
        while run and (last[run - 1][1] == last[-1][1] or (last[run - 1][0] and last[run - 1][0] == last[run][0])):
            run -= 1
        same = {day for day, dose in last[run:] if dose == last[-1][1]}
        firsts = {a for a, _b in m.plan}
        # Not for a new dose with no date; a course's own start may take it, and a dose with a day that was typed again without one.
        may_plan = firsts if last[-1][0] or last[run][0] or run == 0 else set()
        assert got == _dose(last[-1][1]), (name, m.course)
        assert since in {d or NOT_GIVEN for d in same} | may_plan, (name, m.course, m.plan, since)
        assert taking is None or taking in {d or NOT_GIVEN for d, _ in entries} | firsts, (name, m.course, m.plan, taking)
        assert taking in (None, NOT_GIVEN) or since == NOT_GIVEN or taking < since
        if since == NOT_GIVEN:
            assert before is None, (name, m.course, before)
        assert before is None or before in {_dose(d) for d in doses - {last[-1][1]}}, (name, m.course, before)
        kept = [e for e, after in zip(last, last[1:]) if not (e[0] and e[0] == after[0])]
        assert before is None or before in {_dose(d) for _day, d in kept} or len(m.course) > 1, (name, m.course, before)
    assert dated
