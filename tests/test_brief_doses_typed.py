"""The brief never prints a dose, a date or a "before" that the person didn't enter. Synthetic entries only.

The random test builds, from what was typed alone, histories that fit it (`Typed.histories`), and holds the brief to them: what it
gives as the dose before must be true in every one, and a date in at least one.
`DOSE_SEEDS=300 uv run pytest tests/test_brief_doses_typed.py` runs more of it."""

import calendar
import copy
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


def _page(fx):
    return medications.page_model(fx.data_root, "pa", DAY)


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
    twice = _changed(afx, 2, "Todaymed", (5, "2024-01-01", "day"), (50, DAY, "day"), (20, None, "unknown"))  # the 20 no earlier than today
    _ev(afx, regimen.STOPPED, "2026-01-06T02:10:00Z", item_id=twice, date="2026", precision="year")
    assert {r["name"]: r["dose"] for r in _section(afx)["stopped"]["rows"]} == {"Endmed": _dose(5), "Todaymed": _dose(5)}


def test_a_new_dose_with_no_date_never_gets_the_plan_s_first_day(afx):  # noqa: F811
    one = _add(afx, 1, "Planmed", "2026-11-01", **_mg(5))
    _change(afx, 1, one, None, "unknown", 20, saved=DAY)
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


def _changed(fx, n, name, first, *changes):
    """A medicine as typed: its first (dose, date, precision), then each change's."""
    item = _add(fx, n, name, first[1], first[2], **_mg(first[0]))
    for k, (dose, day, precision) in enumerate(changes, 1):
        _change(fx, n, item, day, precision, dose, minute=k)
    return item


SLIP = "2026-11-28"
OLD = (5, "2024-01-01", "day")


@pytest.mark.parametrize(("first", "changes", "before"), [
    (OLD, [(50, None, "unknown"), (5, SLIP, "day")], None), (OLD, [(50, None, "unknown"), (10, SLIP, "day")], None),
    (OLD, [(50, SLIP, "day"), (10, "2026-11", "month")], None), (OLD, [(50, SLIP, "day"), (10, "2026", "year")], None),
    (OLD, [(50, "2026-11", "month"), (10, SLIP, "day")], None), (OLD, [(50, "2026", "year"), (10, SLIP, "day")], None),
    ((50, "2026-11", "month"), [(5, SLIP, "day")], None), ((50, "2026", "year"), [(5, SLIP, "day")], None),
    ((50, "2026-10", "month"), [(5, SLIP, "day")], 50), ((50, "2025", "year"), [(5, "2026-11", "month")], 50),
    ((50, None, "unknown"), [(5, SLIP, "day")], 50),  # saved long before the change, so taken by then
    ((50, None, "unknown"), [(5, "2026", "year")], None),  # the change may have come before the entry was saved
    ((50, "2026-11-27", "day"), [(5, SLIP, "day")], 50), (OLD, [(10, "2026-10", "month"), (20, "2026-11", "month")], 10),
    (OLD, [(5, None, "unknown"), (10, SLIP, "day")], 5),  # the same dose typed again: taken since 2024 either way
    (OLD, [(50, "2026-11", "month"), (10, "2026-11-01", "day")], 5)])  # the 50 can't have had a day
def test_the_dose_before_was_surely_taken_for_a_day(afx, first, changes, before):  # noqa: F811
    _changed(afx, 1, "Slipmed", first, *changes)
    assert _said(afx)["Slipmed"][3] == (before and _dose(before))


@pytest.mark.parametrize(("saved", "before"), [("2026-11-27", 50), ("2026-11-28", None), ("2026-11-30", None)])
@pytest.mark.parametrize("planned", [False, True])
def test_a_first_dose_with_no_start_was_taken_only_if_saved_before_the_change(afx, saved, before, planned):  # noqa: F811
    item = "it-0000000000007001"
    _ev(afx, regimen.ADDED, f"{saved}T12:00:00Z", item_id=item, name="Blankmed", item_kind="rx")
    _ev(afx, regimen.STARTED, f"{saved}T12:00:05Z", item_id=item, precision="unknown", **_mg(50))
    _ev(afx, regimen.CHANGED, "2026-11-30T12:01:00Z", item_id=item, date="2026-11-28", precision="day", **_mg(5))
    if planned:
        _ev(afx, regimen.PLANNED, "2026-11-30T12:02:00Z", item_id=item, ranges=[{"from": "2026-11-01", "to": "2026-12-25"}])
    # "Taken before then too" only for an entry saved before the change (owner, 26 Dec 2026): else it may be a slip put right.
    assert _said(afx)["Blankmed"] == (_dose(5), "2026-11-28", "2026-11-01" if planned else NOT_GIVEN if before else None, before and _dose(before))
    assert [(c["dose"], c["since"]) for c in _page(afx)["current"]] == [(_dose(5), "2026-11-28")]


@pytest.mark.parametrize(("first", "before"), [("2026-05-20", 5), ("2026-06-12", None)])
def test_a_first_dose_with_no_start_was_taken_only_if_its_plan_began_before_the_change(afx, first, before):  # noqa: F811
    _plan(afx, 1, _changed(afx, 1, "Junemed", (5, None, "unknown"), (10, "2026-06", "month")), (first, "2027-01-31"))
    assert _said(afx)["Junemed"][3] == (before and _dose(before))  # planned from the 12th, the 10 mg may have come before any 5 mg


@pytest.mark.parametrize(("start", "precision", "first"), [("2026", "year", "2026-12-05"), ("2026-11", "month", "2026-12-05"), ("2026", "year", "2026-12-01")])
def test_a_range_still_ahead_is_planned_and_never_taken_now(afx, start, precision, first):  # noqa: F811
    _plan(afx, 1, _add(afx, 1, "Aheadmed", start, precision, **_mg(20)), (first, "2026-12-25"))
    section, page = _section(afx), _page(afx)
    assert not section["rows"] and not page["current"]
    assert [(r["dose"], r["next"]) for r in section["planned"]["rows"]] == [(c["dose"], c["next"]) for c in page["planned"]] == [(_dose(20), first)]


def test_a_range_later_in_the_month_typed_is_ahead_until_its_first_day(afx):  # noqa: F811
    _plan(afx, 1, _add(afx, 1, "Monthmed", "2026-11", "month", **_mg(20)), ("2026-11-20", "2026-12-25"))
    run_rebuild(afx.ctx, afx.cfg)
    for day, state in (("2026-11-10", "planned"), (DAY, "current")):
        section = brief.current(afx.data_root, afx.ctx.cache_db, "pa", day)["sections"]["medications"]
        page = medications.page_model(afx.data_root, "pa", day)
        assert (len(section["rows"]), len(section["planned"]["rows"])) == (len(page["current"]), len(page["planned"])) == ((1, 0) if state == "current" else (0, 1))
        if state == "current":
            assert section["rows"][0]["since"] == page["current"][0]["since"] == "2026-11"  # as typed


@pytest.mark.parametrize("change", [(20, None, "unknown"), (20, "2026", "year"), (20, "2026-10", "month"), None])
@pytest.mark.parametrize("stop", [("2026-10-07", "day"), ("2026", "year")])
def test_one_stopped_before_its_planned_range_was_never_taken(afx, change, stop):  # noqa: F811
    first = "2026-10-15" if stop[1] == "day" else "2026-12-05"  # no stop is dated ahead, so "2026" came before December
    item = _changed(afx, 1, "Nevermed", (5, "2026-10-05", "day"), *([change] if change else []))
    _plan(afx, 1, item, (first, "2026-12-30"))
    _ev(afx, regimen.STOPPED, "2026-01-06T01:40:00Z", item_id=item, date=stop[0], precision=stop[1], stop_reason="not needed")
    section, page = _section(afx), _page(afx)
    assert not section["rows"] and not section["planned"]["rows"] and not section["stopped"]["rows"]
    assert not page["current"] and not page["planned"] and [(h["never_taken"], h["stop_reason"]) for h in page["history"]] == [(True, "not needed")]


def test_a_planned_medicine_that_was_stopped_gives_the_dose_that_was_taken(afx):  # noqa: F811
    item = _changed(afx, 1, "Slipplan", (10, "2026-11-01", "day"), (20, "2026-11-20", "day"), (50, "2026-11", "month"))
    _plan(afx, 1, item, ("2026-11-01", "2026-12-25"))
    _ev(afx, regimen.STOPPED, "2026-01-06T01:40:00Z", item_id=item, date="2026-11-20", precision="day", stop_reason="a rash")
    assert [(r["dose"], r["stopped"], r["reason"]) for r in _section(afx)["stopped"]["rows"]] == [(_dose(10), "2026-11-20", "a rash")]
    page = _page(afx)
    assert not page["current"] and not page["planned"] and not any(h["never_taken"] for h in page["history"])


def test_a_later_course_that_was_never_taken_leaves_the_dose_that_was(afx):  # noqa: F811
    item = _changed(afx, 1, "Twicemed", (5, "2026-08-14", "day"), (20, "2026-08-21", "day"))
    _ev(afx, regimen.STOPPED, "2026-01-06T01:40:00Z", item_id=item, date="2026-08-21", precision="day", stop_reason="a rash")
    _ev(afx, regimen.STARTED, "2026-01-06T01:41:00Z", item_id=item, date="2026-10-20", precision="day", **_mg(50))
    _ev(afx, regimen.PLANNED, "2026-01-06T01:42:00Z", item_id=item, ranges=[{"from": "2026-11-05", "to": "2026-12-06"}])
    _ev(afx, regimen.STOPPED, "2026-01-06T01:43:00Z", item_id=item, date="2026-10-27", precision="day", stop_reason="not needed")
    assert [(r["dose"], r["stopped"], r["reason"]) for r in _section(afx)["stopped"]["rows"]] == [(_dose(5), "2026-08-21", "a rash")]


@pytest.mark.parametrize("change", [(20, None, "unknown"), (20, "2026", "year"), (20, "2026-11", "month"), (20, "2026-11-10", "day")])
def test_between_two_planned_ranges_the_next_dose_is_the_newest(afx, change):  # noqa: F811
    _plan(afx, 1, _changed(afx, 1, "Gapmed", (5, "2026-11-01", "day"), change), ("2026-11-01", "2026-11-20"), ("2026-12-05", "2026-12-25"))
    assert [(r["dose"], r["next"]) for r in _section(afx)["planned"]["rows"]] == [(_dose(20), "2026-12-05")]
    assert [(c["dose"], c["next"]) for c in medications.page_model(afx.data_root, "pa", DAY)["planned"]] == [(_dose(20), "2026-12-05")]


@pytest.mark.parametrize(("typed", "precision", "since"), [
    ("2026-11", "month", "2026-11"), ("2026", "year", "2026"), ("2026-10", "month", "2026-11-20"), ("2026-11-05", "day", "2026-11-20")])
def test_a_change_known_to_its_month_keeps_the_month_in_a_later_planned_range(afx, typed, precision, since):  # noqa: F811
    _plan(afx, 1, _changed(afx, 1, "Rangemed", (5, "2026-10-01", "day"), (20, typed, precision)), ("2026-10-01", "2026-11-10"), ("2026-11-20", "2026-12-25"))
    _plan(afx, 2, _changed(afx, 2, "Startmed", (20, typed, precision)), ("2026-10-01", "2026-11-10"), ("2026-11-20", "2026-12-25"))
    assert _said(afx) == dict.fromkeys(("Rangemed", "Startmed"), (_dose(20), since, None, None))
    assert [r["since"] for r in medications.page_model(afx.data_root, "pa", DAY)["current"]] == [since, since]


def test_a_change_known_to_its_year_never_dates_the_medicine_from_a_range_ahead(afx):  # noqa: F811
    _plan(afx, 1, _changed(afx, 1, "Yearmed", (5, "2026-11-10", "day"), (20, "2026", "year")), ("2026-11-10", "2026-12-05"), ("2026-12-20", "2026-12-25"))
    assert _said(afx)["Yearmed"] == (_dose(20), "2026", None, None)


# ---- the random test ---------------------------------------------------------------------------------------------


TODAY, LONG_AGO, FAR = date.fromisoformat(DAY), date(2000, 1, 1), date(2100, 1, 1)
ONE = timedelta(days=1)


def _span(text):
    """The first and last day that a typed date can mean, none after today; one with no date may be any day."""
    if text is None:
        return LONG_AGO, TODAY
    y, *rest = (int(x) for x in text.split("-"))
    if len(rest) == 2:
        return date(y, *rest), date(y, *rest)
    m, last = (rest[0], rest[0]) if rest else (1, 12)
    return date(y, m, 1), min(TODAY, date(y, last, calendar.monthrange(y, last)[1]))


class Typed:
    """What a person typed of one medicine: its entries [date as typed, dose], a stop's dose None, course by course."""

    def __init__(self, fx, n, rnd):
        self.fx, self.n, self.rnd, self.minute, self.first_saved = fx, n, rnd, 0, None
        self.item, self.name = f"it-{n + 0x7000:016x}", f"Med {n if n % 5 else n - 1}"  # some share a name
        self.course: list[list[list]] = []
        self.real: list[list[date]] = []  # the days they had in mind, only so that the dates typed fit together
        self.plans: list[list[tuple[date, date]]] = []
        self.late = rnd.random() < 0.4  # everything typed in one go today, not each on its day
        self.on = date(2025, 10, 1) + timedelta(days=rnd.randrange(300))

    def put(self, kind, **fields):
        self.minute += 1
        saved = "2025-01-01" if kind == regimen.ADDED else DAY if self.late or kind == regimen.START_CORRECTED else self.on.isoformat()
        self.saved = date.fromisoformat(saved)
        ev = events.new(kind, f"{saved}T12:{self.minute:02}:{self.n:02}Z", item_id=self.item, **fields)
        events.append(self.fx.data_root, "pa", "desktop", ev)
        return ev["id"]

    def typed(self, day, precisions):
        precision = self.rnd.choice(precisions)
        text = {"day": day.isoformat(), "month": day.isoformat()[:7], "year": day.isoformat()[:4], "unknown": None}[precision]
        return text, {"date": text, "precision": precision}

    def entry(self, kind, dose, precisions, **fields):
        """The next entry: often on the same day as the one before, as when a slip is put right."""
        self.on = min(self.on + timedelta(days=self.rnd.choice([0, 0, 1, 7, 20, 60, 120])), TODAY)
        text, at = self.typed(self.on, precisions)
        made = self.put(kind, **at, **fields, **(_mg(dose) if dose else {}))
        if kind == regimen.STARTED:
            self.first_saved = self.first_saved or self.saved
            self.plans.append([])
            self.course.append([])
            self.real.append([])
        self.course[-1].append([text, dose])
        self.real[-1].append(self.on)
        return made

    def write(self):
        rnd, some = self.rnd, ["day"] * 4 + ["month", "year"]
        self.any = ["day"] if rnd.random() < 0.3 else [*some, "unknown"]
        self.put(regimen.ADDED, name=self.name, item_kind="rx")
        for course in range(rnd.choice([1, 1, 2])):
            self.entry(regimen.STARTED, rnd.choice([5, 10, 20]), self.any if not course else ["day"] if self.any == ["day"] else some)
            self.changes()
            if rnd.random() < 0.4 + 0.3 * course:
                break
            if rnd.random() < 0.5:
                self.plan_a_stop()
            stop = self.entry(regimen.STOPPED, None, self.any, stop_reason="as told")
            if not self.plans[-1] and rnd.random() < 0.3:
                self.put(regimen.STOP_UNDONE, stop_id=stop)
                self.course[-1].pop()
                self.real[-1].pop()
                self.changes()
                break
        self.open = self.course[-1][-1][1] is not None
        if self.open and not self.plans[-1] and rnd.random() < 0.5:
            self.plan_it()
        if rnd.random() < 0.25:
            self.correct()

    def changes(self):
        for _ in range(self.rnd.choice([0, 1, 1, 2, 3])):
            self.entry(regimen.CHANGED, self.rnd.choice([5, 10, 20, 50]), self.any)

    def plan_it(self):
        first = max(self.on - timedelta(days=self.rnd.choice([0, 5, 30, 90])), date(2025, 10, 1))
        edges = self.rnd.choice([(), (date(2026, 11, 10), date(2026, 11, 20)), (date(2026, 11, 20), date(2026, 12, 5)), (date(2026, 12, 5), date(2026, 12, 20))])
        last = date(2027, 1, 31)
        plan = [(first, edges[0]), (edges[1], last)] if edges and first <= edges[0] else [(first, last)]
        if self.rnd.random() < 0.25:
            plan = self.rnd.choice([[(TODAY + ONE, last)], [(date(2026, 12, 5), date(2026, 12, 25))], [(first, max(self.on, date(2026, 11, 20)))]])
        self.put_plan(plan)

    def plan_a_stop(self):
        """Planned dates before a stop: the stop comes before, inside or after them, or in the gap between two."""
        def day(n):
            return self.on + timedelta(days=n)

        self.put_plan(self.rnd.choice([[(day(3), day(40))], [(day(-5), day(60))], [(day(-20), day(2))], [(day(0), day(3)), (day(9), day(40))], [(day(-9), day(0)), (day(30), day(90))]]))

    def put_plan(self, plan):
        self.plans[-1] = plan
        self.put(regimen.PLANNED, ranges=[{"from": a.isoformat(), "to": b.isoformat()} for a, b in plan])

    @property
    def plan(self):
        return self.plans[-1]

    def correct(self):
        """The first start of the last course typed anew: a day from the stop before it to its next entry."""
        lo = self.real[-2][-1] if len(self.real) > 1 else self.real[-1][0] - timedelta(days=40)
        hi = self.real[-1][1] if len(self.real[-1]) > 1 else self.real[-1][0]
        if self.plan:
            hi = max(lo, min(hi, self.plan[-1][1]))
        day = lo + timedelta(days=self.rnd.randrange((hi - lo).days + 1))
        text, at = self.typed(day, ["day"] if self.any == ["day"] else ["day", "day", "month", "year"])
        self.put(regimen.START_CORRECTED, **at, **({} if self.open else {"past": True}))
        self.course[-1][0][0] = text

    def before_the_last(self):
        out = copy.copy(self)
        out.course, out.plans, out.open = self.course[:-1], self.plans[:-1], False
        return out

    def breaks(self):
        """The entries before which there may have been a break, by the two dates alone, so that the brief may count from there: a start
        that doesn't name the day of the stop before it, and with a gap in the plan a date that isn't a day."""
        entries, out, first = [e for c in self.course for e in c], [], 0
        for n, c in enumerate(self.course):
            if n and (len(c[0][0] or "") < 10 or c[0][0] != entries[first - 1][0]):
                out.append(first)
            if len(self.plans[n]) > 1:
                out += [first + k for k, (text, _dose_) in enumerate(c) if len(text or "") < 10]
            first += len(c)
        return out

    def histories(self, kept=0):
        """Ways the days may have been, each one's stretches [(first day, day after the last, dose)]: the earliest, the latest, one
        for each entry where all up to it came as late as they can and the rest as early, so that no dose is surely
        taken only by luck, and some at random. Entries never come before the one typed before them."""
        entries = [(n, e) for n, c in enumerate(self.course) for e in c]
        spans = [_span(text) for _n, (text, _dose_) in entries]
        if entries[0][1][0] is None:  # begun by the day it was saved
            spans[0] = LONG_AGO, self.first_saved
        early, late = [a for a, _b in spans], [b for _a, b in spans]
        for k in range(1, len(spans)):
            early[k] = max(early[k], early[k - 1])
        for k in reversed(range(len(spans) - 1)):
            late[k] = min(late[k], late[k + 1])
        assert all(a <= b for a, b in zip(early, late, strict=False)), (self.course, "the entries don't fit together")
        ways = [early, late]
        for cut in range(len(spans)):
            ways.append([late[k] if k <= cut else max(early[k], late[cut]) for k in range(len(spans))])
            ways.append([early[k] if k <= cut else late[k] for k in range(len(spans))])
        for _ in range(10):
            days = []
            for a, b in zip(early, late, strict=False):
                a = max(a, days[-1]) if days else a
                days.append(a + timedelta(days=self.rnd.randrange((b - a).days + 1)))
            ways.append(days)
        return [self.stretches(entries, days, kept) for days in ways]

    def stretches(self, entries, days, kept):
        out = []
        for k, ((n, (_text, dose)), a, b) in enumerate(zip(entries, days, [*days[1:], FAR], strict=False)):
            planned = [(p, q + ONE) for p, q in self.plans[n]] or [(LONG_AGO, FAR)]
            for p, q in planned if dose and k >= kept else ():
                a_, b_ = max(a, p), min(b, q)
                if a_ >= b_:
                    continue
                if out and out[-1][1:] == (a_, dose):
                    a_ = out.pop()[0]
                out.append((a_, b_, dose))
        return out


def _truth(stretches):
    """(dose, since, taking since, the dose before or None) on `DAY`, or None when nothing is taken then."""
    at = next((n for n, (a, b, _dose_) in enumerate(stretches) if a <= TODAY < b), None)
    if at is None:
        return None
    first = at
    while first and stretches[first - 1][1] == stretches[first][0]:
        first -= 1
    return stretches[at][2], stretches[at][0], stretches[first][0], stretches[at - 1][2] if first < at else None


def _label(day):
    return NOT_GIVEN if day == LONG_AGO else day.isoformat()


def _date_holds(said, typed, truths, first_unsaid):
    """Whether a date on the brief was typed and may be right, or is a planned first day and right whatever happened. For a first dose
    with no start of its own the planned day is what the person gave, so there it only has to be possible."""
    if said == NOT_GIVEN:
        return None in typed
    if said in typed:
        a, b = _span(said)
        return any(a <= t <= b for t in truths)
    return (any if first_unsaid else all)(_label(t) == said for t in truths)


def _check_now(m, row):
    """Hold a row to the histories; whether there was just one, so that every word was checked."""
    entries, why = [e for c in m.course for e in c], (m.name, m.course, m.plan, row)
    ways = [_truth(w) for w in m.histories()]
    assert all(ways), why
    dose, since, taking, before = row
    assert dose == _dose(entries[-1][1]) and {w[0] for w in ways} == {entries[-1][1]}, why
    if all(len(text or "") == 10 or k == 0 and text is None for k, (text, _d) in enumerate(entries)):  # one history alone: every word must match
        way, recent = ways[0], ways[0][1] >= date(2026, 5, 30)  # the earliest: a first day that isn't known is long ago there
        sure = way[3] and recent and {w[3] for w in ways} == {way[3]}
        assert row == (dose, _label(way[1]), _label(way[2]) if way[2] != way[1] else None, _dose(way[3]) if sure else None), why
        return True
    assert any(_holds(entries, some, since, taking, before) for some in (ways, *([_truth(w) for w in m.histories(k)] for k in m.breaks()))), why
    return False


def _holds(entries, ways, since, taking, before):
    return all(ways) and (_date_holds(since, {t for t, d in entries if d == entries[-1][1]}, [w[1] for w in ways], entries[0][0] is None and entries[0][1] == entries[-1][1])
            and (taking is None or _date_holds(taking, {t for t, d in entries if d}, [w[2] for w in ways], entries[0][0] is None))
            and (before is None or (since != NOT_GIVEN and {_dose(w[3]) if w[3] else None for w in ways} == {before})))


@pytest.mark.parametrize("seed", range(SEEDS))
def test_the_brief_says_what_was_typed_and_nothing_else(afx, seed):  # noqa: F811
    rnd = random.Random(seed)
    meds = [Typed(afx, n, rnd) for n in range(1, 24)]
    for m in meds:
        m.write()
    section = _section(afx)
    assert not medications.load(afx.data_root, "pa").skipped  # every entry made counts
    rows: dict[str, list] = {}
    for r in section["rows"]:
        rows.setdefault(r["name"], []).append((r["dose"], r["since"], r["taking_since"], r["dose_before"]))
    planned: dict[str, list] = {}
    for r in section["planned"]["rows"]:
        planned.setdefault(r["name"], []).append((r["dose"], r["next"]))
    model = _page(afx)
    page = {c["item"]["item_id"]: (c["dose"], c["next"]) for c in model["planned"]}
    now = {c["item"]["item_id"]: c["dose"] for c in model["current"]}
    exact, ended = 0, {}
    for m in meds:
        if m.open and (not m.plan or any(a <= TODAY <= b for a, b in m.plan)):
            assert m.item in now and rows.get(m.name), (m.name, m.course, m.plans)
            assert now.pop(m.item) == rows[m.name][0][0], (m.name, m.course, m.plan)
            exact += _check_now(m, rows[m.name].pop(0))  # two of one name stand in the order they were added
        elif m.open and m.plan[-1][1] > TODAY:
            want = (_dose(m.course[-1][-1][1]), min(a for a, _b in m.plan if a > TODAY).isoformat())
            assert planned.get(m.name) and planned[m.name].pop(0) == page.pop(m.item) == want, (m.name, m.course, m.plan)
        else:
            ended.setdefault(m.name, []).append(m)
    assert (exact or seed) and not page and not now and not any(rows.values()) and not any(planned.values())  # and no row for anything else
    listed = brief.current(afx.data_root, afx.ctx.cache_db, "pa", DAY, limits={**brief.LIMITS, "stopped": 99})["sections"]["medications"]["stopped"]["rows"]
    for r in listed:
        assert any(_ended_so(m, r) for m in ended.get(r["name"], ())), (r, [(m.course, m.plans) for m in ended.get(r["name"], ())])
    here = {m.name for m in meds if m not in [e for es in ended.values() for e in es]}
    for name, (m, *more) in ended.items():
        ways = m.histories(kept=len([e for c in m.course[:-1] for e in c]))  # its last course alone
        if not more and name not in here and m.plan and len(m.course) == 1:
            assert any(ways) or _span(m.course[-1][-1][0])[1] > m.plan[0][0] or (name not in {r["name"] for r in listed} and all(h["never_taken"] for h in model["history"] if h["name"] == name)), (m.course, m.plan)
        if not more and name not in here and all(w and w[-1][1] > date(2026, 9, 1) for w in ways) and (m.open or len(m.course[-1][-1][0] or "") == 10):
            assert name in {r["name"] for r in listed}, (m.course, m.plan)


def _ended_so(m, row):
    """Whether a stopped medicine's row fits one of its histories: the dose of the last day taken, and the stop as typed or the day
    after a planned range."""
    stop, asked = m.course[-1][-1] if not m.open else [None, None], [e for c in m.course for e in c if e[1]][-1][1]
    ends = {(b + ONE).isoformat() for _a, b in m.plan}
    typed = not m.open and row["stopped"] == stop[0] and row["reason"] == "as told"
    alone = m.histories(kept=len([e for c in m.course[:-1] for e in c]))
    if len(m.course) > 1 and m.plan and not any(alone) and _ended_so(m.before_the_last(), row):
        return True  # its last course was never taken, so the one before it is the last
    for w in m.histories() + alone:
        if not w:
            # No day at all, though not for the plan's sake: put in and stopped on one day, as typed.
            if typed and (not m.plan or _span(stop[0])[1] > m.plan[0][0]) and row["dose"] == _dose(asked):
                return True
        elif row["dose"] == _dose(w[-1][2]) and (typed or row["stopped"] in ends and w[-1][1].isoformat() == row["stopped"]):
            return True
    return False
