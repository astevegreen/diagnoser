"""The flare check of an accepted rule: two separate readings of one issue's severity scores (owner, 22 Dec 2026).

1. **Unusual for this person:** the score against the spread of the issue's own earlier scores.
2. **An important change:** the rise from the person's usual score against a published worsening figure.

They are worked out from the check-ins each time the Issues page is read, and never joined into one answer. Nothing is
stored, no agent or CLI command sees them, and nothing here runs without a rule the owner accepted (`safety_rules`,
kind `flare`). The figures come from the accepted rule, whose draft (`safety_drafts`, `sr-flare`) cites each one.
What the sources don't settle is a technical choice, and the draft says so on the page:

- one point a day, the day's highest score; a check-in without a score is no point, and never a zero;
- the baseline is the earlier days of the same issue only, never the day being tested, in day order with the gaps ignored;
- a day whose score was above its own limit stays out of later baselines, so a long rise doesn't become the usual.
  A bad spell that the baseline starts with can't be seen from the scores, so the page says that it hides a rise;
- both limits stand at least `floor` points up (the first) or the published rise (the second) from the middle of the
  baseline, so equal scores don't make a single point unusual.

**Too little to say is never "no":** too few days, a limit that no score of 0 to 10 can pass, and entries that couldn't be
read are each an answer of their own.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from statistics import fmean, median
from typing import Any

from diagnoser.dates import local_day

CHART, MEDIAN = "chart", "median"  # mean and moving range (XmR), or median and median absolute deviation
UNUSUAL, CHANGE = "unusual", "change"
MET, NOT_MET, FEW, CANT = "met", "not_met", "few", "cant"
TOP = 10  # the highest severity a check-in takes (`issues.SEVERITY`)
_MR_TO_SD, _MAD_TO_SD = 1.128, 0.6745  # NIST's constants for the two methods
_EPS = 1e-9
NUMBER_KEYS = ("cut", "minimum", "reach_days", "floor", "points", "now", "else_points", "percent")
SPEC_KEYS = ("method", *NUMBER_KEYS, UNUSUAL, CHANGE)


def _number(x: Any, most: float) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and 0 < x <= most


def fits(spec: Any) -> bool:
    """Whether an accepted rule's numbers can be run. The texts of the two checks are `safety_rules`' to look at."""
    if not isinstance(spec, dict) or set(spec) != set(SPEC_KEYS) or spec["method"] not in (CHART, MEDIAN):
        return False
    whole = all(isinstance(spec[k], int) for k in ("minimum",)) and (spec["reach_days"] is None or isinstance(spec["reach_days"], int))
    return (whole and _number(spec["cut"], 10) and _number(spec["minimum"], 1000) and spec["minimum"] >= 2
            and (spec["reach_days"] is None or _number(spec["reach_days"], 100_000))
            and _number(spec["floor"], TOP) and _number(spec["points"], TOP)
            and (spec["now"] is None) == (spec["else_points"] is None)
            and (spec["now"] is None or (_number(spec["now"], TOP) and _number(spec["else_points"], TOP)))
            and (spec["percent"] is None or _number(spec["percent"], 1000)))


# ---- the arithmetic ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Point:
    day: str
    score: float
    ratings: int = 1  # how many scores the day had; `score` is the highest


@dataclass(frozen=True)
class Reading:
    """One day against the days before it. `state` maps each check to MET, NOT_MET, FEW or CANT."""

    point: Point
    base: tuple[Point, ...]
    left_out: int  # earlier days in reach that stay out of the baseline
    limit: float | None  # check 1: a score above it is unusual
    usual: float | None  # check 2: the middle of the baseline
    needed: float | None  # check 2: a score at or above it is an important change
    state: Mapping[str, str]


def points(rows: Iterable[tuple[str, float | None]]) -> list[Point]:
    """One point per day, in day order, from (day, score) pairs in any order; a missing score is left out."""
    days: dict[str, list[float]] = {}
    for day, score in rows:
        if score is not None:
            days.setdefault(day, []).append(score)
    return [Point(d, max(s), len(s)) for d, s in sorted(days.items())]


def middle(spec: Mapping[str, Any], scores: list[float]) -> float:
    return fmean(scores) if spec["method"] == CHART else median(scores)


def limit(spec: Mapping[str, Any], scores: list[float]) -> float:
    """Check 1's limit over a baseline of at least two scores, in day order."""
    mid = middle(spec, scores)
    if spec["method"] == CHART:
        spread = fmean(abs(b - a) for a, b in zip(scores, scores[1:], strict=False)) / _MR_TO_SD
    else:
        spread = median(abs(s - mid) for s in scores) / _MAD_TO_SD
    return mid + max(spec["cut"] * spread, spec["floor"])


def needed(spec: Mapping[str, Any], usual: float) -> float:
    """Check 2's lowest score that is an important change from `usual`."""
    if spec["percent"] is not None:
        return usual + max(usual * spec["percent"] / 100, spec["points"])
    if spec["now"] is not None:
        return min(max(usual + spec["points"], spec["now"]), usual + spec["else_points"])
    return usual + spec["points"]


def readings(spec: Mapping[str, Any], pts: list[Point]) -> list[Reading]:
    """Every day in order, each against the earlier days alone."""
    out: list[Reading] = []
    for p in pts:
        first = date.fromordinal(max(1, date.fromisoformat(p.day).toordinal() - spec["reach_days"])).isoformat() if spec["reach_days"] else ""
        reach = [r for r in out if r.point.day >= first]
        base = tuple(r.point for r in reach if r.state[UNUSUAL] != MET)
        left_out = len(reach) - len(base)
        if len(base) < spec["minimum"]:
            out.append(Reading(p, base, left_out, None, None, None, {UNUSUAL: FEW, CHANGE: FEW}))
            continue
        scores = [b.score for b in base]
        top, usual = limit(spec, scores), median(scores)
        need = needed(spec, usual)
        state = {UNUSUAL: MET if p.score > top + _EPS else CANT if top > TOP - _EPS else NOT_MET,
                 CHANGE: MET if p.score >= need - _EPS else CANT if need > TOP + _EPS else NOT_MET}
        out.append(Reading(p, base, left_out, top, usual, need, state))
    return out


# ---- what the Issues page shows ------------------------------------------------------------------------------------

TITLES = {UNUSUAL: "Is it unusual for this person?", CHANGE: "Is it an important change?"}
_OUTCOME = {
    (UNUSUAL, MET): "Above the usual range of the earlier scores",
    (UNUSUAL, NOT_MET): "Not above the usual range of the earlier scores",
    (CHANGE, MET): "The rise reaches the figure you picked",
    (CHANGE, NOT_MET): "The rise doesn't reach the figure you picked",
}
_LEVEL = {MET: "warn", NOT_MET: "calm", FEW: "info", CANT: "info"}
HIDDEN = "If the earlier days hold a bad spell, the usual level is set too high and this can miss a rise."
UNSURE = "Can't say: some saved entries couldn't be read"


def _n(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


def _days(n: int) -> str:
    return f"{n} earlier day{'' if n == 1 else 's'} with a score"


def _numbers(which: str, r: Reading, spec: Mapping[str, Any]) -> list[str]:
    """The numbers behind one check, in sentences."""
    if r.state[which] == FEW:
        reach = f" within {spec['reach_days']} days" if spec["reach_days"] else ""
        out = [f"It has {_days(len(r.base))}{reach} to compare with and needs {spec['minimum']}. Until then it says nothing about this score, "
               "either way."]
    else:
        scores = [b.score for b in r.base]
        ran = f"all {_n(scores[0])}" if min(scores) == max(scores) else f"from {_n(min(scores))} to {_n(max(scores))}"
        out = [f"Baseline: {_days(len(r.base))}, {r.base[0].day} to {r.base[-1].day}, {ran}."]
        if which == UNUSUAL:
            mid = middle(spec, scores)
            out.append(f"Their {'average' if spec['method'] == CHART else 'middle score'} is {_n(mid)} and the limit is {_n(r.limit)}; a score above "
                       "the limit is unusual.")
            if r.limit <= mid + spec["floor"] + _EPS:
                out.append(f"The earlier scores vary little or not at all, so the limit is the least rise this check takes: {_n(spec['floor'])} points.")
            if r.state[which] == CANT:
                out.append(f"The earlier scores vary so much, or are so high, that no score up to {TOP} is above the limit. This check can't show a "
                           "rise here.")
        else:
            out.append(f"The usual score is {_n(r.usual)}, the middle one; from {_n(r.needed)} up the rise counts.")
            if r.state[which] == CANT:
                out.append(f"The usual score is already so high that no score up to {TOP} can rise that far. This check can't show a rise here.")
        if r.state[which] == NOT_MET:
            out.append(HIDDEN)
    if r.left_out:
        out.append(f"{r.left_out} earlier day{' is' if r.left_out == 1 else 's are'} left out of the baseline: the score was above the limit then.")
    return out


def _course(which: str, all_: list[Reading]) -> str:
    """Since when the check is met, or when it last was. It never calls a flare over."""
    now = all_[-1]
    if now.state[which] == MET:
        start = now
        for r in reversed(all_):
            if r.state[which] != MET:
                break
            start = r
        return f"Every day with a score since {start.point.day} says the same." if start is not now else ""
    last = next((r for r in reversed(all_) if r.state[which] == MET), None)
    if last is None:
        return ""
    text = f"This check was last met on {last.point.day}, with a score of {_n(last.point.score)}."
    if now.point.score >= last.point.score:
        text += " The score hasn't fallen since; what it is compared with has changed."
    return text + " That doesn't mean a flare is over: no source read for this rule says when one is."


def view(rule: Mapping[str, Any], checkins: Iterable[Mapping[str, Any]], day_of: Callable[[dict], str], unsure: bool, waiting: int = 0) -> dict:
    """Both checks of one issue's latest day with a score. `unsure`: some of the person's entries couldn't be read, so
    a calm answer isn't given. `waiting`: scored check-ins that name no issue and may be about this one."""
    spec = rule["flare"]
    rows, undated, latest = [], 0, ""
    for c in checkins:
        day = day_of(c)
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
        except (TypeError, ValueError):
            undated += 1
            continue
        latest = max(latest, day)
        rows.append((day, c["severity_0_10"]))
    all_ = readings(spec, points(rows))
    unsure = unsure or undated > 0
    now = all_[-1] if all_ else None
    checks = []
    for which in (UNUSUAL, CHANGE):
        state = now.state[which] if now else FEW
        if unsure and state != MET:
            level, outcome = "warn", UNSURE
        elif state in (FEW, CANT):
            level, outcome = _LEVEL[state], "Not enough check-ins yet" if state == FEW else "Can't tell from these scores"
        else:
            level, outcome = _LEVEL[state], _OUTCOME[(which, state)]
        numbers = _numbers(which, now, spec) if now else [f"No check-in has a score yet. It needs {spec['minimum']} earlier days with one, then a day to test."]
        if unsure and now:
            numbers = ["These numbers use only the entries that could be read.", *numbers]
        checks.append({"title": TITLES[which], "state": state, "level": level, "outcome": outcome, "numbers": numbers,
                       "course": _course(which, all_) if now else "", "basis": spec[which]})
    notes = []
    if now and latest > now.point.day:
        notes.append(f"The newest check-in, {latest}, has no score, so this is about {now.point.day}.")
    if waiting:
        notes.append(f"{waiting} check-in{' with a score names' if waiting == 1 else 's with a score name'} no issue yet and "
                     f"{'is' if waiting == 1 else 'are'} not counted here.")
    tested = None
    if now:
        tested = f"Score {_n(now.point.score)} on {now.point.day}" + (f", the highest of {now.point.ratings} that day" if now.point.ratings > 1 else "")
    return {"tested": tested, "checks": checks, "notes": notes, "met": any(c["state"] == MET for c in checks), "accepted": local_day(rule["accepted_at"])}
