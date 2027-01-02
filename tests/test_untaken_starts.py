"""A medicine that was surely never taken raises no "started" red flag, and nothing else changes (`issues.Book._hold_untaken`).

A start, planned dates and a stop before the first planned day, saved together, leave a course with no day taken. The
rule that comes first: a flag for a medicine that was, or may have been, taken is never hidden. The last test proves it on
random invented logs, each read with and without the holding back."""

from __future__ import annotations

import random
from datetime import date, timedelta

import pytest

from diagnoser import events, issues, redflags, regimen, safety_drafts
from diagnoser import safety_rules as sf

ISSUE, CIPRO, OTHER = "is-00000000000000a1", "it-00000000000000d1", "it-00000000000000d2"
SAVE = {"save_id": "sv-1"}
FLAG = ["sr-fq-start.start"]


def rule(rule_id, earlier=False):
    d = next(d for d in safety_drafts.DRAFTS if d.draft_id == rule_id)
    return safety_drafts.resolve(d, {c.choice_id: c.options[0].option_id for c in d.choices}, {}, earlier)


def ev(kind, ts, **fields):
    return events.new(kind, ts if "T" in ts else f"{ts}T12:00:00Z", **fields)


def before():
    """An open issue with a tendon box ticked, and the accepted rule on starting the antibiotic."""
    return [ev(issues.REPORTED, "2025-12-01", issue_id=ISSUE, issue="Zindle"), ev(sf.ACCEPTED, "2026-01-01", **rule("sr-fq-start")),
            ev(issues.CHECKIN, "2026-01-05", issue_id=ISSUE, local_date="2026-01-05", signs=["tendon_new"]),
            ev(regimen.ADDED, "2026-01-06", item_id=CIPRO, name="Cipro", item_kind="rx", ingredients=[])]


def of(value):
    return {"date": value, "precision": "unknown" if value is None else {4: "year", 7: "month", 10: "day"}[len(value)]}


def course(start, stop, *ranges, save=SAVE, day="2026-03-01"):
    """A start, its planned dates and its stop, as one form saves them, a second apart."""
    out = [ev(regimen.STARTED, f"{day}T12:00:00Z", item_id=CIPRO, **of(start))]
    if ranges:
        out.append(ev(regimen.PLANNED, f"{day}T12:00:01Z", item_id=CIPRO, ranges=[{"from": a, "to": b} for a, b in ranges]))
    if stop:
        out.append(ev(regimen.STOPPED, f"{day}T12:00:02Z", item_id=CIPRO, **of(stop)))
    return [e | save for e in out]


def replay(*evs):
    return issues.replay([("pa", e) for e in evs])


def fired(*evs):
    return [h["rule_id"] for h in replay(*evs).open_hits("pa")]


PLAN = ("2026-02-10", "2026-02-20")


@pytest.mark.parametrize("start,stop,ranges,fires", [
    ("2026-02-01", "2026-02-05", [PLAN], False),
    ("2026-02-01", "2026-02-09", [PLAN], False),
    ("2026-02-01", "2026-02-10", [PLAN], True),  # stopped on the first planned day: a dose that morning is possible
    ("2026-02-10", "2026-02-10", [PLAN], True),
    ("2026-02-12", "2026-02-15", [("2026-02-01", "2026-02-10"), ("2026-02-20", "2026-02-25")], True),  # between two ranges
    ("2026-02-01", "2026-02-11", [PLAN], True),
    ("2026-02-01", "2026-01", [PLAN], True),  # refused by the log (before the start), so the course is still open
    ("2026-01", "2026-01", [PLAN], False),  # whatever days they mean, none is planned
    ("2026-02", "2026-02", [PLAN], True),  # the month's end is later than the first planned day
    ("2026-02-01", "2026", [PLAN], True),
    (None, "2026-02-05", [PLAN], True),  # no start date: it may have begun before any plan
    ("2026-02-01", "2026-02-05", [], True),
    ("2026-02-05", "2026-02-05", [], True),
    ("2026-02-01", None, [PLAN], True),
])
def test_a_start_raises_its_flag_unless_no_day_can_have_been_taken(start, stop, ranges, fires):
    assert fired(*before(), *course(start, stop, *ranges)) == (FLAG if fires else [])


@pytest.mark.parametrize("said", [{"side_effect": True}, {"stop_reason": "Zindle got worse"}])
def test_a_stop_that_hints_at_a_dose_leaves_the_flag(said):
    """A side effect says it was taken, whatever the dates say; a typed reason may."""
    start, plan, stop = course("2026-02-01", "2026-02-05", PLAN)
    assert fired(*before(), start, plan, stop) == []
    assert fired(*before(), start, plan, stop | said) == FLAG


def test_a_dose_change_leaves_the_flag():
    start, plan, stop = course("2026-02-01", "2026-02-05", PLAN)
    change = ev(regimen.CHANGED, "2026-03-01T12:00:01Z", item_id=CIPRO, dose_amount=5, **of("2026-02-03")) | SAVE
    assert fired(*before(), start, plan, change, stop) == FLAG


def test_a_stop_saved_later_never_takes_the_banner_away():
    start, plan, stop = course("2026-02-01", "2026-02-05", PLAN)
    assert fired(*before(), start, plan) == fired(*before(), start, plan, stop | {"save_id": "sv-2"}) == FLAG


@pytest.mark.parametrize("withdrawn", [False, True])
def test_a_date_corrected_later_brings_the_flag_out(withdrawn):
    """The start is corrected to unknown, so it may have begun before any plan. A rule withdrawn in between leaves the
    flag, as it leaves every banner raised while it was in force."""
    evs = [*before(), *course("2026-02-01", "2026-02-05", PLAN)]
    assert fired(*evs) == []
    evs += [ev(sf.WITHDRAWN, "2026-03-02", rule_id="sr-fq-start")] if withdrawn else []
    fix = ev(regimen.START_CORRECTED, "2026-03-03", item_id=CIPRO, past=True, **of(None))
    assert fired(*evs, fix) == FLAG
    assert fired(*evs, fix | of("2026-01-20")) == []


def test_starting_it_again_raises_its_own_flag():
    evs = [*before(), *course("2026-02-01", "2026-02-05", PLAN)]
    again = course("2026-03-01", None, save={"save_id": "sv-2"}, day="2026-03-02")
    assert [h["event_id"] for h in replay(*evs, *again).hits] == [again[0]["id"]]


def test_a_rule_accepted_later_for_earlier_entries_leaves_it_out_too():
    evs = [e for e in before() if e["kind"] != sf.ACCEPTED]
    late = ev(sf.ACCEPTED, "2026-03-10", **rule("sr-fq-start", earlier=True))
    assert fired(*evs, *course("2026-02-01", "2026-02-05", PLAN), late) == []
    assert fired(*evs, *course("2026-02-01", "2026-02-11", PLAN), late) == FLAG


# ---- the proof on random logs ------------------------------------------------------------------------------------------

DAYS = [(date(2026, 1, 1) + timedelta(days=n)).isoformat() for n in range(60)]
ALL_DAYS = [(date(2025, 1, 1) + timedelta(days=n)).isoformat() for n in range(365 * 3)]


def random_log(rnd: random.Random) -> list[dict]:
    """A made-up person's entries: saves of one form each (some from before saves were marked), check-ins, rules, undos."""
    clock, saves = 0, 0

    def when(gap):
        nonlocal clock
        clock += gap
        return f"2026-04-{1 + clock // 86400:02d}T{clock // 3600 % 24:02d}:{clock // 60 % 60:02d}:{clock % 60:02d}Z"

    def day(first=0):
        d = rnd.choice(DAYS[min(first, 55):])
        return of(rnd.choices([d, d[:7], d[:4], None], [12, 3, 1, 1])[0])

    def why():
        return rnd.choice([{}, {}, {}, {"side_effect": True}, {"side_effect": False}, {"stop_reason": "Zindle"}])

    def ranges():
        cuts = sorted(rnd.sample(DAYS, 2 * rnd.choice([1, 1, 2])))
        return [{"from": a, "to": b} for a, b in zip(cuts[::2], cuts[1::2], strict=False)]

    out = [ev(issues.REPORTED, when(0), issue_id=ISSUE, issue="Zindle")]
    out += [ev(regimen.ADDED, when(1), item_id=i, name=n, item_kind="rx", ingredients=[]) for i, n in ((CIPRO, "Cipro"), (OTHER, "Levofloxacin"))]
    for r in ("sr-fq-start", "sr-fq-tendon"):
        if rnd.random() < 0.9:
            out.append(ev(sf.ACCEPTED, when(1), **rule(r)))
    out.append(ev(issues.CHECKIN, when(60), issue_id=ISSUE, local_date=rnd.choice(DAYS), signs=["tendon_new"]))
    for _ in range(rnd.randint(3, 12)):
        item = rnd.choice([CIPRO, CIPRO, OTHER])
        what = rnd.choices(["course", "start", "stop", "change", "plan", "fix", "checkin", "undo", "restore", "accept", "withdraw", "ack", "issue"],
                           [10, 2, 3, 2, 2, 5, 3, 1, 1, 1, 1, 1, 1])[0]
        saves += 1
        save = {"save_id": f"sv-{saves}"} if rnd.random() < 0.85 else {}
        gap = rnd.choice([1, 60, 4000])
        ticks = [e["id"] for e in out if e["kind"] == issues.CHECKIN]
        if what in ("course", "start"):
            out.append(ev(regimen.STARTED, when(gap), item_id=item, **day(), **save))
            if what == "course" and rnd.random() < 0.8:
                out.append(ev(regimen.PLANNED, when(1), item_id=item, ranges=ranges(), **save))
            if what == "course" and rnd.random() < 0.15:
                out.append(ev(regimen.CHANGED, when(1), item_id=item, dose_amount=5, **day(), **save))
            if what == "course" and rnd.random() < 0.8:
                out.append(ev(regimen.STOPPED, when(1), item_id=item, **day(), **why(), **save))
        elif what == "stop":
            out.append(ev(regimen.STOPPED, when(gap), item_id=item, **day(), **why(), **save))
        elif what == "change":
            out.append(ev(regimen.CHANGED, when(gap), item_id=item, dose_amount=5, **day(), **save))
        elif what == "plan":
            out.append(ev(regimen.PLANNED, when(gap), item_id=item, ranges=rnd.choice([[], ranges()]), **save))
        elif what == "fix":
            out.append(ev(regimen.START_CORRECTED, when(gap), item_id=item, past=rnd.random() < 0.7, **day(), **save))
        elif what == "checkin":
            out.append(ev(issues.CHECKIN, when(gap), issue_id=ISSUE, local_date=rnd.choice(DAYS), signs=rnd.choice([["tendon_new"], ["fever"]])))
        elif what in ("undo", "restore"):
            out.append(ev(issues.CHECKIN_RETRACTED if what == "undo" else issues.CHECKIN_RESTORED, when(gap), checkin_id=rnd.choice(ticks)))
        elif what == "accept":
            out.append(ev(sf.ACCEPTED, when(gap), **rule(rnd.choice(["sr-fq-start", "sr-fq-tendon"]), earlier=rnd.random() < 0.5)))
        elif what == "withdraw":
            out.append(ev(sf.WITHDRAWN, when(gap), rule_id=rnd.choice(["sr-fq-start", "sr-fq-tendon"])))
        elif what == "ack" and (starts := [e["id"] for e in out if e["kind"] == regimen.STARTED]):
            out.append(ev(redflags.ACK, when(gap), key=redflags.key(FLAG[0], rnd.choice(starts), ISSUE)))
        elif what == "issue":
            out.append(ev(rnd.choice([issues.CLOSED, issues.REOPENED]), when(gap), issue_id=ISSUE))
    return out


def surely_untaken(log: regimen.Log, number: int) -> bool:
    """Day by day, and apart from the log's own arithmetic: every day the stop can mean is before every planned day,
    and nothing hints at a dose (a side effect, a reason, a dose change)."""
    mine = [p for p in log.periods if p["course"] == number]
    start, stop, plan = mine[0]["start_date"], mine[-1]["stop_date"], log.plans.get(number)
    if start is None or stop is None or not plan:  # vague to the point of saying nothing, still open, or no planned dates
        return False
    if len(mine) > 1 or any(p["stopped_for_side_effect"] or p["stop_reason"] for p in mine):
        return False
    stops, planned = {d for d in ALL_DAYS if d.startswith(stop)}, {d for a, b in plan for d in ALL_DAYS if a <= d <= b}
    return bool(stops and planned) and all(s < d for s in stops for d in planned)


def compare(evs: list[dict], old: issues.Book) -> tuple[int, int]:
    """Check one log against `old`, the same log read without the holding back: (flags held back, start flags shown)."""
    new = replay(*evs)
    was, now = [h["key"] for h in old.hits], [h["key"] for h in new.hits]
    gone = [h for h in old.hits if h["key"] not in now]
    assert now == [k for k in was if k in now], "nothing is added or moved"
    assert {h["key"] for h in old.open_hits()} - {h["key"] for h in new.open_hits()} <= {h["key"] for h in gone}
    courses = {s["event_id"]: s["course"] for s in new._starts}
    for h in gone:
        assert h["trigger"] == "regimen" and surely_untaken(new.regimen, courses[h["event_id"]])
    return len(gone), sum(h["trigger"] == "regimen" for h in new.hits)


def test_on_random_logs_only_the_flags_of_courses_surely_never_taken_disappear(monkeypatch):
    rnd = random.Random(20261225)
    logs = [random_log(rnd) for _ in range(400)]
    with monkeypatch.context() as m:
        m.setattr(issues.Book, "_hold_untaken", lambda self, first: None)
        old = [replay(*evs) for evs in logs]
    held, shown = map(sum, zip(*(compare(evs, book) for evs, book in zip(logs, old, strict=False)), strict=False))
    assert held > 10 and shown > 100, "the logs hold enough of both to say something"
