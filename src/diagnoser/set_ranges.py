"""My set range: a lab reading judged against a range the owner set (PLAN §6.5; owner, 8 Dec 2026).

Today every result is judged against the range printed with it (`brief._outside`, `checks.outside`). This is
the second view the owner asked for (docs/follow-ups.md, "A second range view"): every result of a test, past
ones included, judged against one range the owner accepted from current guidance.

This module is the pure model, with no cache, no events and no page:

- **The person on the collection day** (`birth_of`, `age_candidates`, `variables_on`): the age then, read from
  `birth_date` to the month or else from `birth_year`; the sex; the pregnancy and menopause periods that surely
  cover the day; and the fasting mark of the draw.
- **The range that applies** (`select`), among the accepted ranges of one test.
- **The verdict** (`judge`, `outside_set`): within, above, below, not provably outside, can't judge, or the
  lab's printed range with the reason it stands.

**Two clocks.** Today's accepted range is applied to the person as they were on the collection day, so a
reading never changes verdict because the person is older now; replacing a range re-judges past readings.

**Never a guess.** A variable not known for the day, or an age that could fall either side of a band edge,
gives `cant_judge` with `missing` naming what would settle it.

**Nothing here is medical.** The ranges, their numbers and conditions, the pregnancy and menopause vocabularies
and the words a verdict is shown with are the owner's: the vocabularies are empty until the owner supplies them,
and a drafted range (`range_drafts.DRAFTS`) counts only once the owner accepts it.

Inputs are row-shaped mappings (a dict, or a `sqlite3.Row`), keyed as the cache tables are: a lab row has
`loinc`, `value_num`, `value_std`, `unit_std` and `comparator`; an accepted range has `range_id`, `loinc`,
`unit_std`, `low`, `high`, `low_inclusive`, `high_inclusive`, `kind`, `age_min`, `age_max`, `sex`, `pregnancy`,
`menopause` and `fasting`; a condition period has `variable`, `value`, `start_first`, `start_last`, `end_first`
and `end_last` (ISO days, from `regimen.bounds`; an end of None is open, running to now).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from diagnoser import agent_scrub, normalize
from diagnoser.dates import is_iso_day

# What a range is, as its source states it. The last two carry no numbers: the lab's own range stands.
KINDS = ("reference", "decision_limit", "risk_target", "method_dependent", "lab_established")
NUMBERLESS_KINDS = ("method_dependent", "lab_established")

SEXES = ("female", "male")  # the managed values of profiles.toml `sex`; anything else is not known
PREGNANCY_VALUES: tuple[str, ...] = ()  # the owner's vocabulary (medical); empty until the owner supplies it
MENOPAUSE_VALUES: tuple[str, ...] = ()  # the owner's vocabulary (medical); empty until the owner supplies it
CONDITION_VARIABLES = ("pregnancy", "menopause")  # the variables kept as dated periods
FEMALE_ONLY = ("pregnancy", "menopause")  # never asked of a male profile: a range conditioned on one is ruled out

# LOINC codes whose name says the specimen was taken fasting, among the codes `normalize.UNITS` knows: only
# those can be judged. None of its 70 codes says so today (the 92 codes the NLM Clinical Tables LOINC search
# finds for "fasting", Dec 2026, are all outside it); a fasting code added to the unit table goes here too.
# The owner's mark on a draw wins over the code.
FASTING_LOINCS: frozenset[str] = frozenset()

STATUSES = ("within", "above", "below", "not_outside", "cant_judge", "printed")
PRINTED_REASONS = (
    "no_loinc", "no_std_unit", "not_numeric", "no_set_range", "kept_printed", "unit_changed", "conflict", "undated",
)

# What `missing` names. The age has three: no birth year at all; a birth year without its month, so the age could
# be either of two; or the day falls in the birth month itself, where only the day of birth would settle it.
BIRTH_YEAR, BIRTH_MONTH, EXACT_AGE = "birth year", "birth month", "exact age"
_MISSING_ORDER = (BIRTH_YEAR, BIRTH_MONTH, EXACT_AGE, "sex", "pregnancy", "menopause", "fasting")


@dataclass(frozen=True)
class Variables:
    """The person on one collection day, as far as the records say. None, or no ages, means not known."""

    day: str | None  # YYYY-MM-DD; None when the reading has no date
    ages: frozenset[int] = frozenset()  # every age in completed years the person could have been that day
    age_missing: str = BIRTH_YEAR  # what `missing` names when the ages don't settle an age band
    sex: str | None = None
    pregnancy: str | None = None
    menopause: str | None = None
    fasting: bool | None = None


@dataclass(frozen=True)
class Verdict:
    """One reading's verdict in the set-range view (`set_range_verdicts`). A `printed` verdict is judged as
    today, against the lab's printed range, and marked with `printed_reason`."""

    status: str
    range_id: str | None = None
    missing: tuple[str, ...] = ()
    printed_reason: str | None = None

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"a verdict's status is one of {', '.join(STATUSES)}")
        if (self.status == "printed") != (self.printed_reason is not None):
            raise ValueError("a printed verdict, and only one, carries its reason")
        if self.printed_reason is not None and self.printed_reason not in PRINTED_REASONS:
            raise ValueError(f"a printed verdict's reason is one of {', '.join(PRINTED_REASONS)}")
        if (self.status == "cant_judge") != bool(self.missing):
            raise ValueError("a can't-judge verdict, and only one, names what is missing")


# ---- the person on the collection day ------------------------------------------------------------------------


def birth_of(entry: Mapping[str, Any]) -> tuple[int, int | None] | None:
    """(year, month) from a profiles.toml entry's `birth_date`, read to the month; else (year, None) from
    `birth_year` (0, the template's placeholder, is no year); else None. The day of birth is never read."""
    born = agent_scrub.birth_date(entry)
    if born:
        return int(born[:4]), int(born[5:7])
    year = entry.get("birth_year")
    if isinstance(year, int) and not isinstance(year, bool) and year > 0:
        return year, None
    return None


def age_candidates(birth: tuple[int, int | None], day: str | date) -> frozenset[int]:
    """Every age in completed years the person could have had on `day`. With the birth month known, one age
    outside the birth month and two inside it; with the year only, always two. A reading is taken after birth,
    so a negative age is dropped: a day before the birth gives none."""
    d = day if isinstance(day, date) else date.fromisoformat(str(day)[:10])
    year, month = birth
    n = d.year - year
    if month is None or d.month == month:
        ages = {n - 1, n}
    else:
        ages = {n if d.month > month else n - 1}
    return frozenset(a for a in ages if a >= 0)


def variables_on(
    day: str | date | None,
    birth: tuple[int, int | None] | None,
    sex: str | None,
    conditions: Iterable[Mapping[str, Any]] = (),
    fasting: bool | int | None = None,
) -> Variables:
    """The person on `day` (a collection time is cut to its day; a missing or malformed one is no day).
    `conditions` are the profile's pregnancy and menopause periods; `fasting` is the owner's mark on the draw.
    A day before the birth can't be the reading's real day, so it counts as no day (`printed` / `undated`)."""
    d = _day(day)
    ages = age_candidates(birth, d) if birth and d else frozenset()
    if birth and d and not ages:
        d = None
    if birth is None or not ages:
        missing = BIRTH_YEAR
    else:
        missing = BIRTH_MONTH if birth[1] is None else EXACT_AGE
    periods = list(conditions)
    return Variables(
        day=d,
        ages=ages,
        age_missing=missing,
        sex=_sex(sex),
        pregnancy=_covering(periods, "pregnancy", d),
        menopause=_covering(periods, "menopause", d),
        fasting=None if fasting is None else bool(fasting),
    )


def _day(day: str | date | None) -> str | None:
    if isinstance(day, date):
        return day.isoformat()[:10]
    text = str(day or "").strip()[:10]
    return text if is_iso_day(text) else None


def _sex(sex: str | None) -> str | None:
    value = str(sex or "").strip().casefold()
    return value if value in SEXES else None


def _covering(periods: list[Mapping[str, Any]], variable: str, day: str | None) -> str | None:
    """The value of `variable` on `day`: known only when a period surely covers the day (it falls between the
    latest possible start and the earliest possible end) and no period that may cover it says otherwise."""
    if day is None:
        return None
    sure, possible = set(), set()
    for p in periods:
        if p["variable"] != variable:
            continue
        start_first, start_last, end_first, end_last = p["start_first"], p["start_last"], p["end_first"], p["end_last"]
        if start_last is not None and start_last <= day and (end_first is None or day <= end_first):
            sure.add(p["value"])
        if (start_first is None or start_first <= day) and (end_last is None or day <= end_last):
            possible.add(p["value"])
    return next(iter(sure)) if len(sure) == 1 and possible == sure else None


# ---- the range that applies ----------------------------------------------------------------------------------


def select(ranges: Iterable[Mapping[str, Any]], variables: Variables) -> Mapping[str, Any] | Verdict:
    """The one accepted range of a test (same `loinc` and `unit_std`) that applies on the day, or the verdict
    that says why none does. Each range's conditions are matched, excluded or undetermined:

    - two or more that match give `printed` / `conflict`, whatever the undetermined ones would turn out to be;
    - any undetermined range that no condition rules out gives `cant_judge`, naming the missing variables;
    - exactly one match gives that range;
    - none gives `printed` / `no_set_range`.
    """
    matched: list[Mapping[str, Any]] = []
    missing: set[str] = set()
    for r in ranges:
        fit, gaps = _fit(r, variables)
        if fit == "match":
            matched.append(r)
        elif fit == "undetermined":
            missing |= gaps
    if len(matched) > 1:
        return Verdict("printed", printed_reason="conflict")
    if missing:
        return Verdict("cant_judge", missing=tuple(m for m in _MISSING_ORDER if m in missing))
    if matched:
        return matched[0]
    return Verdict("printed", printed_reason="no_set_range")


def _fit(r: Mapping[str, Any], v: Variables) -> tuple[str, set[str]]:
    """("match" | "excluded" | "undetermined", the variables that would settle it). One condition that
    excludes rules the range out, whatever the others are."""
    gaps: set[str] = set()
    lo, hi = r["age_min"], r["age_max"]
    if lo is not None or hi is not None:
        inside = {(lo is None or a >= lo) and (hi is None or a < hi) for a in v.ages}
        if inside == {False}:
            return "excluded", set()
        if inside != {True}:  # no age known, or ages either side of a band edge
            gaps.add(v.age_missing)
    for name in ("sex", *CONDITION_VARIABLES, "fasting"):
        want = r[name]
        if want is None:
            continue
        if name in FEMALE_ONLY and v.sex == "male":
            return "excluded", set()
        have = getattr(v, name)
        if have is None:
            gaps.add(name)
        elif have != (bool(want) if name == "fasting" else want):
            return "excluded", set()
    return ("undetermined" if gaps else "match"), gaps


# ---- the verdict ---------------------------------------------------------------------------------------------


def outside_set(
    num: float, comp: str | None, low: float | None, low_inclusive: bool, high: float | None, high_inclusive: bool
) -> str:
    """`above`, `below`, `within` or `not_outside` for a reading of `num` with its comparator. As in
    `checks.outside`, a `>` or `>=` value is only ever provably above and a `<` or `<=` value only provably
    below; anything else they allow, and an unknown comparator, is `not_outside`. An exclusive bound (a range
    stated as "<20", say) puts the bound itself outside."""

    def above(x: float) -> bool:
        return high is not None and (x > high or (x == high and not high_inclusive))

    def below(x: float) -> bool:
        return low is not None and (x < low or (x == low and not low_inclusive))

    if comp == ">":  # every value above num
        return "above" if high is not None and num >= high else "not_outside"
    if comp == ">=":
        return "above" if above(num) else "not_outside"
    if comp == "<":  # every value below num
        return "below" if low is not None and num <= low else "not_outside"
    if comp == "<=":
        return "below" if below(num) else "not_outside"
    if comp:  # a comparator this code doesn't know
        return "not_outside"
    return "above" if above(num) else "below" if below(num) else "within"


def judge(
    row: Mapping[str, Any],
    ranges: Iterable[Mapping[str, Any]],
    printed_kept: Collection[tuple[str, str]],
    variables: Variables,
) -> Verdict:
    """One lab row's verdict, given the profile's accepted ranges, the (loinc, unit_std) tests the owner kept on
    the printed range, and the person on the row's collection day. In order:

    1. no LOINC code: `printed` / `no_loinc`;
    2. no number: `printed` / `not_numeric`;
    3. no standard value, or a code the unit table doesn't know: `printed` / `no_std_unit`;
    4. a standard unit that isn't the unit table's, or an accepted range of the test in another unit (the table
       changed since): `printed` / `unit_changed`, never converted;
    5. a test kept on the printed range: `printed` / `kept_printed`;
    6. no accepted range for the test: `printed` / `no_set_range`; a reading with no day: `printed` / `undated`;
    7. otherwise `select`, then `outside_set` on the standard value. A range with no numbers (method-dependent,
       lab-established) sets no bound: `printed` / `no_set_range`, naming the range.

    A fasting code (`FASTING_LOINCS`) counts as fasting when the owner hasn't marked the draw."""
    loinc = row["loinc"]
    if not loinc:
        return _printed("no_loinc")
    if row["value_num"] is None:
        return _printed("not_numeric")
    if row["value_std"] is None or not row["unit_std"] or loinc not in normalize.UNITS:
        return _printed("no_std_unit")
    unit = row["unit_std"]
    mine = [r for r in ranges if r["loinc"] == loinc]
    if unit != normalize.UNITS[loinc][0] or any(r["unit_std"] != unit for r in mine):
        return _printed("unit_changed")
    if (loinc, unit) in printed_kept:
        return _printed("kept_printed")
    if not mine:
        return _printed("no_set_range")
    if variables.day is None:
        return _printed("undated")
    if variables.fasting is None and loinc in FASTING_LOINCS:
        variables = dataclasses.replace(variables, fasting=True)
    picked = select(mine, variables)
    if isinstance(picked, Verdict):
        return picked
    if picked["low"] is None and picked["high"] is None:
        return Verdict("printed", range_id=picked["range_id"], printed_reason="no_set_range")
    status = outside_set(
        row["value_std"], row["comparator"],
        picked["low"], bool(picked["low_inclusive"]), picked["high"], bool(picked["high_inclusive"]),
    )
    return Verdict(status, range_id=picked["range_id"])


def _printed(reason: str) -> Verdict:
    return Verdict("printed", printed_reason=reason)
