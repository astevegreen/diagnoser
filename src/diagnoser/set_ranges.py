"""My set range: a lab reading judged against a range the owner set (PLAN §6.5; owner, 8 Dec 2026).

Today every result is judged against the range printed with it (`brief._outside`, `checks.outside`). This is
the second view the owner asked for (docs/follow-ups.md, "A second range view"): every result of a test, past
ones included, judged against one range the owner accepted from current guidance.

The pure model:

- **The person on the collection day** (`birth_of`, `age_candidates`, `variables_on`): the age then, read from
  `birth_date` to the month or else from `birth_year`; the sex; the pregnancy and menopause periods that surely
  cover the day; and the fasting mark of the draw.
- **The range that applies** (`select`), among the accepted ranges of one test.
- **The verdict** (`judge`, `outside_set`): within, above, below, not provably outside, can't judge, or the
  lab's printed range with the reason it stands.

The owner's decisions, and the cache:

- **Per-profile events, written by the page only** (no CLI command writes one): a range accepted or changed
  (`accept`, which copies every value), withdrawn (`withdraw`), a test kept on the lab's printed range
  (`keep_printed`), a pregnancy or menopause period (`set_condition`, `remove_condition`) and a draw's fasting
  mark (`set_fasting`). The latest event per range, test or draw wins.
- **Replayed by `rebuild`** (`apply`, after the unit table's values and the de-dup) into `SCHEMA`'s tables, with
  one verdict per canonical lab row. The fasting marks fill `lab_results.fasting`. The birth year and month are
  read from the profiles as `rebuild` parsed them and never stored: only the verdicts are.
- **`stale`** says the cache lacks a decision, as `context` refuses then (`evidence.WATCHED`), or that a birth date or
  sex changed since: it judges the readings again and compares, so nothing about the birth date is stored for it.

What agents see (`for_agents`, read by `context`): each reading's stored verdict, as the owner's own views have
it (the owner's choice, 10 Dec 2026, knowing a run of verdicts near an age band's edge can place the birth month).
A test with a range conditioned on pregnancy or menopause is the exception: its readings are judged again from the
cache's `birth_year` and `sex` with no period, so no verdict an agent reads can date a period.

**Two clocks.** Today's accepted range is applied to the person as they were on the collection day, so a
reading never changes verdict because the person is older now; replacing a range re-judges past readings.

**Never a guess.** A variable not known for the day, or an age that could fall either side of a band edge,
gives `cant_judge` with `missing` naming what would settle it.

**Nothing here is medical.** The ranges, their numbers and conditions, the pregnancy and menopause vocabularies
and the words a verdict is shown with are the owner's: the vocabularies are the owner's of 26 Dec 2026
(`PERIOD_LABELS`), and a drafted range (`range_drafts.DRAFTS`) counts only once the owner accepts it.

Inputs are row-shaped mappings (a dict, or a `sqlite3.Row`), keyed as the cache tables are: a lab row has
`loinc`, `value_num`, `value_std`, `unit_std` and `comparator`; an accepted range has `range_id`, `loinc`,
`unit_std`, `low`, `high`, `low_inclusive`, `high_inclusive`, `kind`, `age_min`, `age_max`, `sex`, `pregnancy`,
`menopause` and `fasting`; a condition period has `variable`, `value`, `start_first`, `start_last`, `end_first`
and `end_last` (ISO days, from `regimen.bounds`; an end of None is open, running to now).
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import secrets
import sqlite3
import tomllib
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from diagnoser import agent_scrub, events, normalize, regimen
from diagnoser.dates import is_iso_day
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, PROFILE

# What a range is, as its source states it. The last two carry no numbers: the lab's own range stands.
KINDS = ("reference", "decision_limit", "risk_target", "method_dependent", "lab_established")
NUMBERLESS_KINDS = ("method_dependent", "lab_established")

SEXES = ("female", "male")  # the managed values of profiles.toml `sex`; anything else is not known
# The owner's vocabularies (medical), approved on 26 Dec 2026: the labels are the owner's words, the values are
# the code's. Each is a period with its own dates: none has a built-in length, "Recently gave birth" included, and
# menopause caused by surgery or treatment has no value of its own. "Not sure" is entered like any period but never
# settles a day: it reads "can't judge (missing: ...)", and is never "not pregnant" (`UNSURE`).
PERIOD_LABELS: dict[str, dict[str, str]] = {
    "pregnancy": {
        "not_pregnant": "Not pregnant",
        "pregnant_trimester_1": "Pregnant, first trimester",
        "pregnant_trimester_2": "Pregnant, second trimester",
        "pregnant_trimester_3": "Pregnant, third trimester",
        "postpartum": "Recently gave birth (postpartum)",
        "pregnancy_unsure": "Not sure",
    },
    "menopause": {
        "premenopause": "Before menopause (pre-menopause)",
        "perimenopause": "Around menopause (perimenopause)",
        "postmenopause": "After menopause (post-menopause)",
        "menopause_unsure": "Not sure",
    },
}
PREGNANCY_VALUES: tuple[str, ...] = tuple(PERIOD_LABELS["pregnancy"])
MENOPAUSE_VALUES: tuple[str, ...] = tuple(PERIOD_LABELS["menopause"])
UNSURE = frozenset({"pregnancy_unsure", "menopause_unsure"})  # a period that settles no day, and no range's condition
PREGNANT = ("pregnant_trimester_1", "pregnant_trimester_2", "pregnant_trimester_3")  # the states that are a pregnancy
CONDITION_VARIABLES = ("pregnancy", "menopause")  # the variables kept as dated periods
FEMALE_ONLY = ("pregnancy", "menopause")  # never asked of a male profile: a range conditioned on one is ruled out

# LOINC codes whose name says the specimen was taken fasting, among the codes `normalize.UNITS` knows: only
# those can be judged: a fasting code added to the unit table goes here too. The owner's mark on a draw wins over
# the code. 1558-6 is "Fasting glucose [Mass/volume] in Serum or Plasma" (NLM Clinical Tables LOINC search, Dec 2026).
FASTING_LOINCS: frozenset[str] = frozenset({"1558-6"})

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


def draw_day(collected_at: Any, doc_date: Any) -> str | None:
    """A reading's day, as the verdicts and the fasting marks name its draw: its collection day, else its document's
    date (YYYY-MM-DD), else None."""
    return _day(collected_at) or _day(doc_date)


def _sex(sex: str | None) -> str | None:
    value = str(sex or "").strip().casefold()
    return value if value in SEXES else None


def sex_of(entry: Mapping[str, Any]) -> str | None:
    """A profiles.toml entry's `sex`, as the verdicts read it: one of `SEXES`, else None (not known)."""
    return _sex(entry.get("sex"))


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
    value = next(iter(sure)) if len(sure) == 1 and possible == sure else None
    return None if value in UNSURE else value  # "Not sure" settles nothing: the day is not known


def period_label(variable: str, value: str) -> str:
    """The owner's words for a period's value; the value itself if it isn't in the vocabulary (an old event)."""
    return PERIOD_LABELS.get(variable, {}).get(value, value)


def may_be_pregnant(periods: Iterable[Mapping[str, Any]], day: str | date | None) -> bool:
    """Whether a pregnancy period of one of the `PREGNANT` states may cover `day`, from the periods as the owner
    entered them (`Decisions.periods`). For words that judge nothing, such as the sentence after a blood pressure, so a
    start given to the month or year counts from its first day. A period that ended on a date not known covers no day
    after its start's last one, since nobody knows it still ran. A verdict reads `_covering` instead, which needs a
    period that surely covers the day."""
    d = _day(day)
    if d is None:
        return False
    for p in periods:
        if p.get("variable") != "pregnancy" or p.get("value") not in PREGNANT:
            continue
        try:
            start_first, start_last, _, end_last = period_bounds(p)
        except (KeyError, TypeError, ValueError):  # a malformed period settles nothing
            continue
        if p.get("end_precision") == "unknown":
            end_last = start_last
        if start_first <= d and (end_last is None or d <= end_last):
            return True
    return False
    for p in periods:
        if p["variable"] != "pregnancy" or p["value"] not in PREGNANT:
            continue
        start_first, _, _, end_last = (p["start_first"], p["start_last"], p["end_first"], p["end_last"]) \
            if "start_first" in p else period_bounds(p)
        if start_first <= d and (end_last is None or d <= end_last):
            return True
    return False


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


# ---- the owner's decisions: per-profile events, written by the page only -------------------------------------

ACCEPTED = "set_range_accepted"  # a range accepted or changed for a profile; the latest per range_id wins
EVENT_RANGE_KIND = "range_kind"  # the range's `kind` as the accepted event holds it: the event's own `kind` names the event
WITHDRAWN = "set_range_withdrawn"  # the test falls back to the printed range
PRINTED_KEPT = "set_range_printed_kept"  # {loinc, unit, on}: "use the lab's printed range for this test"
CONDITION_SET = "range_condition_set"  # a pregnancy or menopause period, named by its event's id
CONDITION_REMOVED = "range_condition_removed"  # {target}: the id of the period's event
FASTING_SET = "draw_fasting_set"  # {doc_id, day, fasting}: true, false, or null to clear the mark
EVENT_KINDS = (ACCEPTED, WITHDRAWN, PRINTED_KEPT, CONDITION_SET, CONDITION_REMOVED, FASTING_SET)
COUNTS = ("set_ranges", "set_range_verdicts", "set_range_fasting_marked", "set_range_events_skipped")

CONDITION_KEYS = ("age_min", "age_max", "sex", "pregnancy", "menopause", "fasting")
RANGE_KEYS = (
    "range_id", "based_on", "draft_hash", "loinc", "unit", "low", "high", "low_inclusive", "high_inclusive", "kind",
    "conditions", "body", "document", "source_year", "source_url", "changed",
)
_RANGE_DEFAULTS = {"based_on": None, "draft_hash": None, "low_inclusive": True, "high_inclusive": True, "conditions": None,
                   "source_url": "", "changed": False}
START_PRECISIONS = ("day", "month", "year")  # a period's end may also be `unknown`: it ended, nobody knows when
TEXT_MAX = 200  # a citation's body or document
VALUE_MAX = 64  # a pregnancy or menopause value
URL_MAX = 500
_DRAFT_ID = re.compile(r"rd-(\d{1,7}-\d)-[a-z0-9]+(?:-[a-z0-9]+)*")  # range_drafts.Draft's id
_OWN_ID = re.compile(r"rg-[0-9a-f]{8,32}")  # a range the owner made (`new_range_id`)
_RANGE_ID_MAX = 96
_HASH = re.compile(r"[0-9a-f]{16,64}")
_EVENT_ID = re.compile(r"ev-[0-9a-f]{4,32}")
_URL = re.compile(r"https?://\S+")


def new_range_id() -> str:
    """An id for a range the owner makes, not taken from a draft."""
    return f"rg-{secrets.token_hex(8)}"


def check_range_id(range_id: Any) -> str:
    if not (isinstance(range_id, str) and len(range_id) <= _RANGE_ID_MAX
            and (_DRAFT_ID.fullmatch(range_id) or _OWN_ID.fullmatch(range_id))):
        raise UserError("a range's id is rd-<loinc>-<slug> (a draft's) or rg-<hex> (one the owner made)")
    return range_id


def check_range(rng: Mapping[str, Any], *, write: bool = True) -> dict:
    """The `set_range_accepted` payload for `rng` with every key in `RANGE_KEYS`, or UserError naming what is wrong
    (never a value). Writing also needs what holds as the owner accepts a range: no unknown key, the test's code in
    the unit table and the range in its standard unit, and the conditions in the owner's vocabularies. Replay
    checks only the shape, so an accepted range stays when the unit table or a vocabulary changes later: `judge`
    then marks the changed unit, and nothing is converted."""
    if not isinstance(rng, Mapping):
        raise UserError("a range is a set of named values")
    if write and (extra := set(rng) - set(RANGE_KEYS)):
        raise UserError(f"a range has no {', '.join(sorted(map(str, extra)))}")
    r = {k: rng.get(k, _RANGE_DEFAULTS.get(k)) for k in RANGE_KEYS}
    rid, loinc, unit, based, digest = check_range_id(r["range_id"]), r["loinc"], r["unit"], r["based_on"], r["draft_hash"]
    if not normalize.loinc_ok(loinc):
        raise UserError("a range needs a well-formed LOINC code")
    if not (isinstance(unit, str) and unit.strip() and len(unit) <= 32):
        raise UserError("a range needs its unit")
    if write and (loinc not in normalize.UNITS or unit != normalize.UNITS[loinc][0]):
        raise UserError("a range is in its test's standard unit, as the unit table gives it")
    own = _DRAFT_ID.fullmatch(rid)
    if own and own.group(1) != loinc:
        raise UserError("a draft's range id names its own LOINC code")
    if based is not None and not (isinstance(based, str) and (m := _DRAFT_ID.fullmatch(based)) and m.group(1) == loinc):
        raise UserError("a range is based on a draft of the same test, or on none")
    if own and based != rid:
        raise UserError("a draft's range is based on that draft")
    if (digest is None) != (based is None) or (digest is not None and not (isinstance(digest, str) and _HASH.fullmatch(digest))):
        raise UserError("a range based on a draft carries the draft's hash, and only then")
    if r["kind"] not in KINDS:
        raise UserError(f"a range's kind is one of {', '.join(KINDS)}")
    low, high = r["low"], r["high"]
    if any(b is not None and not _number(b) for b in (low, high)):
        raise UserError("a range's bounds are numbers")
    if not (isinstance(r["low_inclusive"], bool) and isinstance(r["high_inclusive"], bool)):
        raise UserError("a range's bound rules are true or false")
    numbers = low is not None or high is not None
    if r["kind"] in NUMBERLESS_KINDS and numbers:
        raise UserError(f"a {r['kind']} range carries no numbers")
    if r["kind"] not in NUMBERLESS_KINDS and not numbers:
        raise UserError(f"a {r['kind']} range needs a low or a high")
    if low is not None and high is not None and (low > high or (low == high and not (r["low_inclusive"] and r["high_inclusive"]))):
        raise UserError("a range's low must be below its high")
    year = r["source_year"]
    if not (_count(year) and 0 < year <= 9999):
        raise UserError("a range needs its source's year")
    url = r["source_url"] or ""
    if not isinstance(url, str) or (url and not (len(url) <= URL_MAX and _URL.fullmatch(url))):
        raise UserError("a range's source URL is an http or https address")
    if not isinstance(r["changed"], bool):
        raise UserError("a range's `changed` is true or false")
    return r | {"conditions": _conditions(r["conditions"], write), "body": _line(r["body"], "body"),
                "document": _line(r["document"], "document"), "source_url": url}


def _conditions(c: Any, write: bool) -> dict:
    c = {} if c is None else c
    if not isinstance(c, Mapping) or (write and set(c) - set(CONDITION_KEYS)):
        raise UserError(f"a range's conditions are {', '.join(CONDITION_KEYS)}")
    out = {k: c.get(k) for k in CONDITION_KEYS}
    lo, hi = out["age_min"], out["age_max"]
    if any(a is not None and not (_count(a) and 0 <= a <= 200) for a in (lo, hi)):
        raise UserError("a range's ages are whole years")
    if lo is not None and hi is not None and lo >= hi:
        raise UserError("a range's age band must end after it starts")
    if out["sex"] is not None and out["sex"] not in SEXES:
        raise UserError(f"a range's sex is one of {', '.join(SEXES)}, or none for any")
    for name, vocabulary in (("pregnancy", PREGNANCY_VALUES), ("menopause", MENOPAUSE_VALUES)):
        value = out[name]
        if value is not None and (not _value(value) or (write and value not in vocabulary)):
            raise UserError(f"a range's {name} value must come from the owner's vocabulary")
        if value in UNSURE:
            raise UserError(f"a range can't be conditioned on not being sure of {name}")
    if out["sex"] == "male" and any(out[name] is not None for name in FEMALE_ONLY):
        raise UserError(f"a male range can't be conditioned on {' or '.join(FEMALE_ONLY)}")
    if out["fasting"] is not None and not isinstance(out["fasting"], bool):
        raise UserError("a range's fasting condition is true, false or none")
    return out


def overlaps(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """Whether two accepted ranges (payloads, as `check_range` gives them) could both apply to one reading, so
    `select` would find a conflict: the same test, age bands that meet, and each other condition the same or open
    in one of them. A male range never meets one conditioned on pregnancy or menopause."""
    if a["loinc"] != b["loinc"]:
        return False
    ca, cb = a["conditions"], b["conditions"]
    lo = max(ca["age_min"] or 0, cb["age_min"] or 0)
    hi = min(math.inf if x is None else x for x in (ca["age_max"], cb["age_max"]))
    if lo >= hi:
        return False
    if any(ca[k] is not None and cb[k] is not None and ca[k] != cb[k] for k in ("sex", *CONDITION_VARIABLES, "fasting")):
        return False
    return not ((ca["sex"] or cb["sex"]) == "male" and any(c[k] is not None for c in (ca, cb) for k in FEMALE_ONLY))


def check_period(p: Mapping[str, Any], *, write: bool = True) -> dict:
    """A pregnancy or menopause period's payload (`variable`, `value`, `start`, `start_precision`, `end`,
    `end_precision`; an end of None with no precision is open, running to now), or UserError. The dates are
    `regimen.check_date`'s: a start to the day, month or year; an end also `unknown` (it ended, nobody knows
    when). Writing also needs the value in the owner's vocabulary."""
    variable, value = p.get("variable"), p.get("value")
    if variable not in CONDITION_VARIABLES:
        raise UserError(f"a period is of {' or '.join(CONDITION_VARIABLES)}")
    vocabulary = PREGNANCY_VALUES if variable == "pregnancy" else MENOPAUSE_VALUES
    if not _value(value) or (write and value not in vocabulary):
        raise UserError(f"a period's {variable} value must come from the owner's vocabulary")
    start, sp, end, ep = p.get("start"), p.get("start_precision"), p.get("end"), p.get("end_precision")
    if sp not in START_PRECISIONS:
        raise UserError("a period starts on a day, in a month or in a year")
    if ep is None and end is not None:
        raise UserError("a period's end needs its precision")
    try:
        start = regimen.check_date(start, sp)
        end = None if ep is None else regimen.check_date(end, ep)
    except regimen.Skip as e:
        raise UserError(f"a period's date doesn't fit: {e}") from None
    out = {"variable": variable, "value": value, "start": start, "start_precision": sp, "end": end, "end_precision": ep}
    start_first, _, _, end_last = period_bounds(out)
    if end_last is not None and end_last < start_first:
        raise UserError("a period can't end before it starts")
    return out


def period_bounds(p: Mapping[str, Any]) -> tuple[str, str, str | None, str | None]:
    """(start_first, start_last, end_first, end_last): the earliest and latest day each end can mean. An open end
    is (None, None); an end of unknown date never surely covers a day."""
    start_first, start_last = regimen.bounds(p["start"], p["start_precision"])
    if p["end_precision"] is None:
        return start_first, start_last, None, None
    end_first, end_last = regimen.bounds(p["end"], p["end_precision"])
    return start_first, start_last, end_first, end_last


def _fasting_mark(ev: Mapping[str, Any]) -> tuple[str, str, bool | None]:
    doc_id, day = ev.get("doc_id"), ev.get("day")
    if not (isinstance(doc_id, str) and re.fullmatch(DOC_ID, doc_id)):
        raise UserError("a fasting mark names its document by its doc_id")
    if not is_iso_day(day):
        raise UserError("a fasting mark names the draw's day, YYYY-MM-DD")
    mark = ev.get("fasting", "missing")
    if not (mark is None or isinstance(mark, bool)):
        raise UserError("a fasting mark is true, false, or null to clear it")
    return doc_id, day, mark


def _test(loinc: Any, unit: Any, write: bool) -> tuple[str, str]:
    if not normalize.loinc_ok(loinc) or not (isinstance(unit, str) and unit.strip() and len(unit) <= 32):
        raise UserError("a test is named by its LOINC code and its unit")
    if write and (loinc not in normalize.UNITS or unit != normalize.UNITS[loinc][0]):
        raise UserError("a test is named in its standard unit, as the unit table gives it")
    return loinc, unit


def _line(x: Any, what: str) -> str:
    if not (isinstance(x, str) and x.strip() and len(x) <= TEXT_MAX and x.isprintable()):
        raise UserError(f"a range needs its source's {what}, one line of at most {TEXT_MAX} characters")
    return " ".join(x.split())


def _value(x: Any) -> bool:
    return isinstance(x, str) and bool(x.strip()) and len(x) <= VALUE_MAX and x.isprintable()


def _count(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _profile(profile: Any) -> str:
    if not (isinstance(profile, str) and re.fullmatch(PROFILE, profile)):
        raise UserError("invalid profile token")
    return profile


def _write(root: Path, profile: str, machine: str, ev: dict) -> dict:
    events.append(root, profile, machine, ev)
    return ev


# The writers. The `/ranges` page calls them; no CLI command does, and no agent writes a range. Each refuses what
# doesn't fit before anything is written, and returns the event. A decision counts from the next rebuild.


def check_accept(root: Path, profile: str, rng: Mapping[str, Any]) -> dict:
    """The payload `accept` would record for one profile, or UserError: `check_range`, and no overlap with another
    range the profile holds for the test. The page checks every profile it was asked for before writing any."""
    _profile(profile)
    payload = check_range(rng)
    held = decisions_now(root, profile).ranges
    clash = sorted(rid for rid, r in held.items() if rid != payload["range_id"] and overlaps(payload, r))
    if clash:
        raise UserError(f"that range could apply to the same reading as {', '.join(clash)}, already accepted for the "
                        "same test: withdraw that one first")
    return payload


def accept(root: Path, profile: str, machine: str, rng: Mapping[str, Any], ts: str | None = None) -> dict:
    """Accept, change or re-accept a range for one profile (`check_range`; `range_drafts.accepted` makes one from
    a draft). The event copies every value, so a later edit of the draft never changes the range. Re-accepting a
    range_id replaces it; a range that could apply to the same reading as another the profile holds for the test
    (`overlaps`) is refused, naming the other (`check_accept`)."""
    payload = check_accept(root, profile, rng)
    return _write(root, profile, machine, events.new(ACCEPTED, ts) | _event_fields(payload))


def withdraw(root: Path, profile: str, machine: str, range_id: str, ts: str | None = None) -> dict:
    """Withdraw a range: its test falls back to the printed range, marked as such."""
    _profile(profile)
    check_range_id(range_id)
    return _write(root, profile, machine, events.new(WITHDRAWN, ts, range_id=range_id))


def keep_printed(root: Path, profile: str, machine: str, loinc: str, unit: str, on: bool = True,
                 ts: str | None = None) -> dict:
    """Use the lab's printed range for one test, named in its standard unit (`on=False` undoes it)."""
    _profile(profile)
    _test(loinc, unit, write=True)
    if not isinstance(on, bool):
        raise UserError("keeping the printed range is on or off")
    return _write(root, profile, machine, events.new(PRINTED_KEPT, ts, loinc=loinc, unit=unit, on=on))


def set_condition(root: Path, profile: str, machine: str, variable: str, value: str, start: str, start_precision: str,
                  end: str | None = None, end_precision: str | None = None, ts: str | None = None) -> dict:
    """Record a pregnancy or menopause period (`check_period`); its event's id names it for `remove_condition`.
    A change is a removal and a new period."""
    _profile(profile)
    p = check_period({"variable": variable, "value": value, "start": start, "start_precision": start_precision,
                      "end": end, "end_precision": end_precision})
    return _write(root, profile, machine, events.new(CONDITION_SET, ts, **p))


def remove_condition(root: Path, profile: str, machine: str, target: str, ts: str | None = None) -> dict:
    """Remove the period that the event `target` set, whichever of the two events replays first."""
    _profile(profile)
    if not (isinstance(target, str) and _EVENT_ID.fullmatch(target)):
        raise UserError("a removal names the period by its event's id")
    return _write(root, profile, machine, events.new(CONDITION_REMOVED, ts, target=target))


def set_fasting(root: Path, profile: str, machine: str, doc_id: str, day: str, fasting: bool | None,
                ts: str | None = None) -> dict:
    """Mark one draw (a document's results of one day) fasting or not; None clears the mark."""
    _profile(profile)
    _fasting_mark({"doc_id": doc_id, "day": day, "fasting": fasting})
    return _write(root, profile, machine, events.new(FASTING_SET, ts, doc_id=doc_id, day=day) | {"fasting": fasting})


# ---- the replay -----------------------------------------------------------------------------------------------


@dataclass
class Decisions:
    """One profile's decisions, replayed in event order. A malformed event is left out and counted."""

    ranges: dict[str, dict] = field(default_factory=dict)  # range_id -> its payload, with event_id and accepted_at
    printed: set[tuple[str, str]] = field(default_factory=set)  # (loinc, unit) kept on the printed range
    periods: dict[str, dict] = field(default_factory=dict)  # the id of the event that set it -> the period
    fasting: dict[tuple[str, str], bool] = field(default_factory=dict)  # (doc_id, day) -> the owner's mark
    skipped: int = 0


def replay(evs: Iterable[Mapping[str, Any]]) -> Decisions:
    """The decisions in one profile's events, in replay order: the latest per range, test or draw wins. A removed
    period goes whichever of the two events replays first, since the removal names it."""
    d, removed = Decisions(), set()
    for ev in evs:
        kind, eid, ts = ev.get("kind"), ev.get("id"), ev.get("ts")
        try:
            if kind == ACCEPTED:
                if not (isinstance(eid, str) and eid and isinstance(ts, str) and ts):
                    raise UserError("an accepted range needs its event's id and time")
                r = check_range(_range_fields(ev), write=False)
                d.ranges[r["range_id"]] = r | {"event_id": eid, "accepted_at": ts}
            elif kind == WITHDRAWN:
                d.ranges.pop(check_range_id(ev.get("range_id")), None)
            elif kind == PRINTED_KEPT:
                test, on = _test(ev.get("loinc"), ev.get("unit"), write=False), ev.get("on")
                if not isinstance(on, bool):
                    raise UserError("keeping the printed range is on or off")
                if on:
                    d.printed.add(test)
                else:
                    d.printed.discard(test)
            elif kind == CONDITION_SET:
                if not (isinstance(eid, str) and eid) or eid in d.periods:
                    raise UserError("a period needs its own event id")
                d.periods[eid] = check_period(ev, write=False)
            elif kind == CONDITION_REMOVED:
                target = ev.get("target")
                if not (isinstance(target, str) and target):
                    raise UserError("a removal names the period by its event's id")
                removed.add(target)
            elif kind == FASTING_SET:
                doc_id, day, mark = _fasting_mark(ev)
                if mark is None:
                    d.fasting.pop((doc_id, day), None)
                else:
                    d.fasting[(doc_id, day)] = mark
        except UserError:
            d.skipped += 1
    for target in removed:
        d.periods.pop(target, None)
    return d


def _event_fields(rng: Mapping[str, Any]) -> dict:
    return {(EVENT_RANGE_KIND if k == "kind" else k): v for k, v in rng.items()}


def _range_fields(ev: Mapping[str, Any]) -> dict:
    return {k: v for k, v in ev.items() if k not in ("kind", EVENT_RANGE_KIND)} | {"kind": ev.get(EVENT_RANGE_KIND)}


def decisions_now(root: Path, profile: str) -> Decisions:
    """`replay` of a profile's event files, so a decision shows before the next rebuild."""
    return replay(ev for _, ev in events.read(root, EVENT_KINDS, _profile(profile)))


def _sql_list(values: Iterable[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)


SCHEMA = f"""
CREATE TABLE set_ranges (
    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),
    range_id TEXT NOT NULL,
    loinc TEXT NOT NULL,
    unit_std TEXT NOT NULL,
    low REAL,
    high REAL,
    low_inclusive INTEGER NOT NULL,
    high_inclusive INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ({_sql_list(KINDS)})),
    age_min INTEGER,
    age_max INTEGER,
    sex TEXT,
    pregnancy TEXT,
    menopause TEXT,
    fasting INTEGER,
    body TEXT NOT NULL,
    document TEXT NOT NULL,
    source_year INTEGER NOT NULL,
    source_url TEXT,
    based_on TEXT,
    draft_hash TEXT,
    changed INTEGER NOT NULL,
    accepted_at TEXT NOT NULL,
    event_id TEXT NOT NULL,
    PRIMARY KEY (profile_id, range_id)
);
CREATE TABLE set_range_printed (
    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),
    loinc TEXT NOT NULL,
    unit_std TEXT NOT NULL,
    PRIMARY KEY (profile_id, loinc, unit_std)
);
CREATE TABLE range_conditions (
    event_id TEXT PRIMARY KEY,
    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),
    variable TEXT NOT NULL CHECK (variable IN ({_sql_list(CONDITION_VARIABLES)})),
    value TEXT NOT NULL,
    start_first TEXT,
    start_last TEXT,
    end_first TEXT,
    end_last TEXT
);
CREATE TABLE set_range_verdicts (
    lab_result_id INTEGER PRIMARY KEY REFERENCES lab_results(id),
    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),
    day TEXT,
    status TEXT NOT NULL CHECK (status IN ({_sql_list(STATUSES)})),
    range_id TEXT,
    missing TEXT,
    printed_reason TEXT CHECK (printed_reason IS NULL OR printed_reason IN ({_sql_list(PRINTED_REASONS)}))
);
"""


def apply(conn: sqlite3.Connection, births: Mapping[int, tuple[int, int | None] | None]) -> dict[str, int]:
    """Replay the decisions into `SCHEMA`'s tables, fill `lab_results.fasting` from the owner's marks, and write one
    verdict per canonical lab row (`duplicate_of IS NULL`). Runs after `normalize.apply`, whose standard values and
    de-dup it reads.

    `births` is each profile_id's `birth_of`, from the profiles `rebuild` parsed. Only the verdicts are stored:
    never a birth month, an age or an age band of the person. A mark fills its draw's rows (the document's rows of
    that day), copies included; a row without a mark keeps what its record says (1 or 0, else not known). A
    reading's day is its collection day, else its document's date. `missing` is a JSON list."""
    kinds = ", ".join("?" * len(EVENT_KINDS))
    logs: dict[int, list[dict]] = {}
    for pid, payload in conn.execute(
        f"SELECT profile_id, payload FROM events WHERE kind IN ({kinds}) ORDER BY ts, day, machine, seq, id", EVENT_KINDS
    ):
        logs.setdefault(pid, []).append(json.loads(payload))
    decided = {pid: replay(evs) for pid, evs in sorted(logs.items())}
    skipped = sum(d.skipped for d in decided.values())

    range_rows, printed_rows, period_rows, seen = [], [], [], set()
    for pid, d in decided.items():
        for rid, r in sorted(d.ranges.items()):
            c = r["conditions"]
            range_rows.append((
                pid, rid, r["loinc"], r["unit"], r["low"], r["high"], int(r["low_inclusive"]), int(r["high_inclusive"]),
                r["kind"], c["age_min"], c["age_max"], c["sex"], c["pregnancy"], c["menopause"], _flag(c["fasting"]),
                r["body"], r["document"], r["source_year"], r["source_url"] or None, r["based_on"], r["draft_hash"],
                int(r["changed"]), r["accepted_at"], r["event_id"],
            ))
        printed_rows += [(pid, loinc, unit) for loinc, unit in sorted(d.printed)]
        for eid, p in sorted(d.periods.items()):
            if eid in seen:  # one event id in two profiles' files: a copied file, not a decision
                skipped += 1
                continue
            seen.add(eid)
            period_rows.append((eid, pid, p["variable"], p["value"], *period_bounds(p)))
    conn.executemany(f"INSERT INTO set_ranges VALUES ({', '.join('?' * 24)})", range_rows)
    conn.executemany("INSERT INTO set_range_printed VALUES (?, ?, ?)", printed_rows)
    conn.executemany("INSERT INTO range_conditions VALUES (?, ?, ?, ?, ?, ?, ?, ?)", period_rows)

    filled = []
    for lab, pid, doc_id, collected_at, doc_date in conn.execute(
        """SELECT l.id, d.profile_id, l.doc_id, l.collected_at, d.doc_date
           FROM lab_results l JOIN documents d USING (doc_id) WHERE d.profile_id IS NOT NULL ORDER BY l.id"""
    ).fetchall():
        day = draw_day(collected_at, doc_date)
        mark = decided[pid].fasting.get((doc_id, day)) if pid in decided and day else None
        if mark is not None:
            filled.append((int(mark), lab))
    conn.executemany("UPDATE lab_results SET fasting = ? WHERE id = ?", filled)
    sexes = dict(conn.execute("SELECT profile_id, sex FROM profiles").fetchall())
    verdicts = [v for pid, sex in sorted(sexes.items()) for v in _verdicts(conn, pid, births.get(pid), sex)]
    conn.executemany("INSERT INTO set_range_verdicts VALUES (?, ?, ?, ?, ?, ?, ?)", sorted(verdicts))
    return {"set_ranges": len(range_rows), "set_range_verdicts": len(verdicts), "set_range_fasting_marked": len(filled),
            "set_range_events_skipped": skipped}


def _verdicts(conn: sqlite3.Connection, pid: int, birth: tuple[int, int | None] | None, sex: str | None) -> list[tuple]:
    """One profile's `set_range_verdicts` rows, by the reading's id, judged from the cache's decisions and lab rows (the
    fasting marks already in `lab_results.fasting`) and the person's birth and sex as given."""
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row  # the rows `judge` takes, as the cache gives them
    ranges: dict[str, list[sqlite3.Row]] = {}
    for r in cur.execute("SELECT * FROM set_ranges WHERE profile_id = ? ORDER BY range_id", (pid,)).fetchall():
        ranges.setdefault(r["loinc"], []).append(r)
    periods = cur.execute("SELECT * FROM range_conditions WHERE profile_id = ? ORDER BY event_id", (pid,)).fetchall()
    kept = {(r["loinc"], r["unit_std"]) for r in cur.execute("SELECT loinc, unit_std FROM set_range_printed WHERE profile_id = ?", (pid,))}
    out = []
    for row in cur.execute(
        """SELECT l.id, l.collected_at, d.doc_date, l.loinc, l.value_num, l.value_std, l.unit_std, l.comparator, l.fasting
           FROM lab_results l JOIN documents d USING (doc_id) WHERE d.profile_id = ? AND l.duplicate_of IS NULL ORDER BY l.id""",
        (pid,),
    ).fetchall():
        variables = variables_on(draw_day(row["collected_at"], row["doc_date"]), birth, sex, periods, _record_fasting(row["fasting"]))
        v = judge(row, ranges.get(row["loinc"], ()), kept, variables)
        out.append((row["id"], pid, variables.day, v.status, v.range_id,
                    json.dumps(list(v.missing)) if v.missing else None, v.printed_reason))
    return out


def _flag(x: bool | None) -> int | None:
    return None if x is None else int(x)


def _record_fasting(x: Any) -> bool | None:
    """A record's own fasting value: 1 or 0 counts, anything else is not known."""
    return bool(x) if isinstance(x, int) and x in (0, 1) else None


# ---- what agents see -----------------------------------------------------------------------------------------

_TABLES = ("set_ranges", "set_range_printed", "set_range_verdicts")  # what `for_agents` reads beside the lab rows; a cache from before M2 has none


def for_agents(conn: sqlite3.Connection, profile_id: int) -> dict[int, dict]:
    """Each of the profile's canonical lab rows' verdict as agents see it, by the row's id (`context`'s `set_range`).

    The owner's stored verdict (`set_range_verdicts`), judged with the exact age on the collection day: the
    owner chose this on 10 Dec 2026, knowing that a reading in the birth month near a band's edge reads `cant_judge`
    for the `exact age` and so places the month. The one exception is a test with a range conditioned on pregnancy
    or menopause, where a period is where the range starts to apply, so a run of stored verdicts would date it. Its
    readings are judged as `apply` judges but from what the bundle already shows of the person: the cache's
    `birth_year` alone and `sex`, with no period. A reading in the year the person crossed an age band's edge is then
    `cant_judge` for the `birth month`, one with no birth year in the cache for the `birth year`, and the conditioned
    range is never settled (`missing` names the variable on every reading of the test, never its value or when).
    Fasting is as the cache has it (`lab_results.fasting`, which agents read).

    Each verdict is `status`, then `missing` or `printed_reason`; a verdict that names a range adds its `kind`,
    `body`, `source_year` and `changed` (true when the owner changed the numbers), and its bounds (`low`, `high`,
    `low_inclusive`, `high_inclusive`, in the reading's `unit_std`), which a test judged again shows only for a range
    with no age condition. Never the range's id, age band, sex or other conditions. A cache from before the set
    ranges judges with none accepted."""
    present = {n for (n,) in conn.execute(
        f"SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ({', '.join('?' * len(_TABLES))})", _TABLES)}
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    held = cur.execute("SELECT * FROM set_ranges WHERE profile_id = ? ORDER BY range_id", (profile_id,)).fetchall() \
        if "set_ranges" in present else []
    ranges: dict[str, list[sqlite3.Row]] = {}
    for r in held:
        ranges.setdefault(r["loinc"], []).append(r)
    kept = {(loinc, unit) for loinc, unit in conn.execute(
        "SELECT loinc, unit_std FROM set_range_printed WHERE profile_id = ?", (profile_id,))} if "set_range_printed" in present else set()
    person = conn.execute("SELECT birth_year, sex FROM profiles WHERE profile_id = ?", (profile_id,)).fetchone()
    birth = birth_of({"birth_year": person[0]}) if person else None  # the year alone, as `context`'s `person` shows it
    sex = person[1] if person else None
    by_id = {r["range_id"]: r for r in held}
    stored = {lab: Verdict(status, range_id, tuple(json.loads(missing)) if missing else (), reason)
              for lab, status, range_id, missing, reason in conn.execute(
                  "SELECT lab_result_id, status, range_id, missing, printed_reason FROM set_range_verdicts WHERE profile_id = ?",
                  (profile_id,))} if "set_range_verdicts" in present else {}
    periods = {r["loinc"] for r in held if r["pregnancy"] is not None or r["menopause"] is not None}
    out = {}
    for row in cur.execute(
        """SELECT l.id, l.loinc, l.value_num, l.value_std, l.unit_std, l.comparator, l.fasting, l.collected_at, d.doc_date
           FROM lab_results l JOIN documents d USING (doc_id) WHERE d.profile_id = ? AND l.duplicate_of IS NULL ORDER BY l.id""",
        (profile_id,),
    ).fetchall():
        if row["loinc"] not in periods and row["id"] in stored:  # the owner's own verdict
            out[row["id"]] = _as_agents_see(stored[row["id"]], by_id, banded_bounds=True)
            continue
        variables = variables_on(draw_day(row["collected_at"], row["doc_date"]), birth, sex, (), _record_fasting(row["fasting"]))
        out[row["id"]] = _as_agents_see(judge(row, ranges.get(row["loinc"], ()), kept, variables), by_id)
    return out


def _as_agents_see(v: Verdict, ranges: Mapping[str, Mapping[str, Any]], banded_bounds: bool = False) -> dict:
    shown: dict[str, Any] = {"status": v.status}
    if v.missing:
        shown["missing"] = list(v.missing)
    if v.printed_reason:
        shown["printed_reason"] = v.printed_reason
    r = ranges.get(v.range_id) if v.range_id else None
    if r is None:
        return shown
    shown |= {"kind": r["kind"], "body": r["body"], "source_year": r["source_year"], "changed": bool(r["changed"])}
    if banded_bounds or (r["age_min"] is None and r["age_max"] is None):  # judged again, a band's bounds would say which band the age fell in
        for end in ("low", "high"):
            if r[end] is not None:
                shown |= {end: r[end], f"{end}_inclusive": bool(r[f"{end}_inclusive"])}
    return shown


def stale(conn: sqlite3.Connection, root: Path, profiles: Iterable[str]) -> bool:
    """Whether the cache's verdicts may be out of date for these profiles (tokens): a cache of another layout, a
    profile it doesn't hold, a set-range decision in the event files that it lacks or no longer matches (compared
    without the order, as `evidence.check_current` does), or a birth date or sex changed in profiles.toml.

    For that last one the cache holds nothing to compare a birth date with, on purpose: a person has few possible birth
    dates, so any hash of one, salted or not, could be tried out until it matches. Instead the readings are judged again
    from profiles.toml as it is now and compared with the stored verdicts, along with the birth year and sex the cache
    does hold. A change that alters none of them (another day of the same month, say) leaves nothing out of date."""
    from diagnoser import rebuild  # rebuild imports this module

    tokens = [_profile(t) for t in profiles]
    kinds = ", ".join("?" * len(EVENT_KINDS))
    try:
        people = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8")).get("profiles", {})
    except (OSError, ValueError):  # Setup says what is wrong with the file
        return True
    try:
        layout = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if not layout or layout[0] != rebuild.SCHEMA_VERSION:
            return True
        for token in tokens:
            row = conn.execute("SELECT profile_id, birth_year, sex FROM profiles WHERE token = ?", (token,)).fetchone()
            entry = people.get(token) if isinstance(people, dict) else None
            if row is None or not isinstance(entry, dict):
                return True
            cached = sorted(json.dumps(json.loads(p), sort_keys=True) for (p,) in conn.execute(
                f"SELECT payload FROM events WHERE profile_id = ? AND kind IN ({kinds})", (row[0], *EVENT_KINDS)).fetchall())
            written = sorted(json.dumps(ev, sort_keys=True) for _, ev in events.read(root, EVENT_KINDS, token))
            if cached != written:
                return True
            birth, sex = birth_of(entry), sex_of(entry)
            if row[1] != (birth[0] if birth else None) or _sex(row[2]) != sex:
                return True
            held = conn.execute("SELECT lab_result_id, profile_id, day, status, range_id, missing, printed_reason "
                                "FROM set_range_verdicts WHERE profile_id = ? ORDER BY lab_result_id", (row[0],)).fetchall()
            if [tuple(v) for v in held] != _verdicts(conn, row[0], birth, sex):
                return True
    except sqlite3.Error:
        return True
    return False
