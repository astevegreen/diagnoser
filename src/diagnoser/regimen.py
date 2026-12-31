"""The medication and supplement log (PLAN §5.2, §6 M2a; Decision 14).

The log is made of events, typed by the owner on the page (never in the CLI,
§4.5). `rebuild` replays them, in time order, into two tables:

- **`regimen_items`:** what is taken. The id is chosen when the item is added
  (`it-<hex>`), so it is the same on every rebuild and on both machines. A
  multi-ingredient supplement lists every ingredient; RxNorm codes are filled
  in later (M2a RxNav).
- **`regimen_periods`:** when, and how much. A period starts, then either a
  dose change closes it and opens the next (so the history is kept) or a stop
  closes it, with a reason and whether a side effect was the cause (itself
  evidence). A period's id is its place in the replay order, so ids are
  deterministic. Where planned dates cut it into pieces, the first keeps that
  id and the others are numbered past every logged period (`PIECE_STEP`); one
  cut away whole leaves its number unused. So planning a course renumbers no
  other period (`regimen_periods/N` references).

Dates carry a precision (`day`, `month`, `year` or `unknown`): "started in
2019" is stored as `2019` with precision `year`, never as a made-up day. A
stop date is the first day the item was no longer taken, so a dose change on D
closes the old period on D and opens the new one on D. The page and the
phone refuse a start, dose change or stop dated surely after today (`AHEAD`):
what is ahead goes in planned dates. Of one logged before they did, a stop
counts from its day, a dose change counts from its day, and an open course
otherwise counts as now whatever its start (`current`, `Log.state`).

A stop or dose change known only to its month, its year or not at all came no
later than the day after it was saved (`no_later`), as neither is dated ahead.
So a planned medicine cancelled before its first planned day was never taken,
whatever day it is looked at. A stop for a side effect is left out of this,
since there was a dose, and so are the red flags (`safety_rules.taken_near`),
which such a date never quiets. An entry that doesn't say when it was saved
reads by its date alone.

The event kinds, each under `events/<profile>/`:

- `regimen_item_added`: `item_id`, `name`, `item_kind`, `ingredients` (names), `form_route`;
- `regimen_period_started`: `item_id`, `date`, `precision`, the dose (`dose_amount`,
  `dose_unit`, `frequency`), `body_site`, `reason`, `prescriber`, `notes`, `source`;
- `regimen_dose_changed`: `item_id`, `date`, `precision`, the new dose, `notes`;
- `regimen_stopped`: `item_id`, `date`, `precision`, `stop_reason`, `side_effect`. The page saves a stop and a dose change with
  `local_date`, the day it was there; without it that day comes from `ts`;
- `regimen_stop_undone`: `item_id`, `stop_id` (the id of the stop to take back). It only counts while that stop is the last
  thing that happened to the item's course; the course then runs on as if it had never been stopped;
- `regimen_entry_undone`: `item_id`, `entry_id` (the id of the start or dose change to take back), on the same condition. A
  dose change goes and the dose before it runs on; a start goes with its course and the planned dates on it. An item whose
  every start was taken back stays on the log as one never taken (`withdrawn`). Nothing is removed from the events, and the
  ids of the other periods stay as they were;
- `regimen_list_confirmed`: `date`, `items` (the item ids on the list);
- `regimen_planned`: `item_id`, `ranges` (`[{"from": day, "to": day}, ...]`);
- `regimen_start_corrected`: `item_id`, `date`, `precision` (the open course's first start date; with
  `past: true`, that of the item's last course that has stopped);
- `regimen_item_renamed`: `item_id`, `name`, and `ingredients` when the item listed none but its own name, so the
  corrected name is the ingredient too. The medicine is the same one: its id, history and links stay, and its earlier
  names go on counting for the red flags (`former_names`, an ingredient's `aka`).
  With `wrong_medicine: true` (owner, 26 Dec 2026) the entry was the wrong medicine: its names and ingredients before go
  (kept in `mistaken_names`, for the history only), and it has the new name as its one ingredient, with no code until the
  name lookup gives it one. With `undoes` (the id of the item's last such fix) the fix is taken back, and the item has
  the names it had before it. An older version reads both as an ordinary correction, so the earlier names go on
  counting there: it can show a warning the fix took away, never lose one. `renames` keeps each correction in order.

The entries one form on the page saves share a `save_id`; the log ignores it, and the red flags read them as one
(`issues.replay`).

A dose change carries the whole new dose (amount, unit and frequency); what
it leaves out is unknown, not carried over. The period's reason, body site,
prescriber and source carry over unless the change names a new `source`.
Periods of one item never overlap: a start must come after the item's last
stop. Courses are entered in date order; an earlier course found later is
entered before the later ones are, or as its own item.

**Planned ranges** (owner, 10 Dec 2026). A course (a start, its dose changes,
up to its stop) may carry the date ranges the owner expects to take it in,
each a first and a last day (`YYYY-MM-DD`, in date order, not overlapping).
The course then counts only inside them: a gap between two ranges is a time
it isn't taken, and after the last planned day it counts as stopped, unless a
stop was logged earlier. For a `once` item, the range is how long it counts.
Without ranges nothing changes. `regimen_planned` sets the open course's
whole plan (an empty list takes it away), and its last day must come after
the course's latest start or dose change; a new start begins a course
without one. A start on an item whose open course's plan has ended closes
that course on the day after its last planned day, as a logged stop would;
a dose change dated after the plan's end is skipped (extend the plan first).

`Log.periods` are the periods as logged, which each entry is checked against;
`Log.effective()` cuts them to their course's plan, and `regimen_periods`
holds those pieces, each with its course's ranges as JSON
(`planned_ranges`, NULL without a plan), so a reader can tell a planned end
from a logged stop. A piece starts on its range's first day unless the logged
start comes later, and stops on the day after its range's last day unless
the logged stop comes earlier; the course's last piece keeps a logged stop's
reason and side effect. A start known to its month, its year or not at all
counts from the first day it can mean, no earlier than the entries before it
(`_spans`) and the range; `said_start` gives what was typed. A piece that
follows another of the same period starts on its range's first day, and one
that another follows stops after its range's last day: the gap between them
is surely not taken.

`frequency` is structured: `{"per_day": n}`, `{"every_days": n}`, `{"prn": true}`
or `{"once": true}`, each with an optional free-text `text`.

An event that doesn't fit the replay (an unknown item, a second start while a
period is open, a bad date) is skipped and counted, never guessed at; the page
refuses such an entry before it is written.

`record_med_mentions` is created here and filled by `records.load_records`
from each verified document's `med_mentions`. `reconciliation_items` is
filled by `reconcile.apply` (and `proposed` rows by the propose step); its
`key` keeps an answer attached to its row across rebuilds.

Query helpers, because SQLite views can't take parameters:

- `regimen_on(conn, profile, date)`: the periods that may have been active
  on a day, each marked `certain` or not by the dates' precision.
- `current(period, today)`: whether a period counts as current: an open one
  (or one whose stop is surely after today), or a planned piece that may be
  active today.
- `regimen_near(conn, profile, onset, flares)`: everything active, started,
  stopped or changed in the 12 months before an onset date and around each
  flare. M2b's `issues` table doesn't exist yet, so this takes the onset date
  itself; `regimen_near(issue_id)` will look the dates up and call it.
"""

from __future__ import annotations

import calendar
import json
import re
import sqlite3
from datetime import date as Date
from datetime import timedelta
from decimal import Decimal

from diagnoser.dates import is_iso_day, local_day, not_yet

KINDS = ("rx", "otc", "vitamin", "supplement", "other")
PRECISIONS = ("day", "month", "year", "unknown")
SOURCES = ("self", "record", "reconciled")
CONTEXTS = ("med_list", "started", "stopped", "prescribed", "allergy")
RECONCILE_KINDS = ("unlogged_mention", "rx_without_record", "dose_mismatch", "date_conflict", "proposed")
# The kinds whose key carries a mention's position in its document: `<kind>:<doc_id>:<row>:<item_id>`.
POSITIONAL_KEYS = ("dose_mismatch", "date_conflict")

ADDED, STARTED, CHANGED, STOPPED, CONFIRMED, PLANNED, START_CORRECTED, RENAMED, STOP_UNDONE, ENTRY_UNDONE = (
    "regimen_item_added", "regimen_period_started", "regimen_dose_changed", "regimen_stopped", "regimen_list_confirmed",
    "regimen_planned", "regimen_start_corrected", "regimen_item_renamed", "regimen_stop_undone",
    "regimen_entry_undone",
)
EVENT_KINDS = (ADDED, STARTED, CHANGED, STOPPED, CONFIRMED, PLANNED, START_CORRECTED, RENAMED, STOP_UNDONE, ENTRY_UNDONE)
PIECE_STEP = 1_000_000  # `period_id` of a period's nth piece past its first: n steps after the period's own id
MAX_RANGES = 50  # planned ranges per course
COUNTS = ("regimen_items", "regimen_periods", "regimen_events_skipped")
# The frequency choices of the phone Form and the Medications page, as the log stores them.
FREQUENCIES = {
    "once a day": {"per_day": 1},
    "twice a day": {"per_day": 2},
    "three times a day": {"per_day": 3},
    "four times a day": {"per_day": 4},
    "every other day": {"every_days": 2},
    "once a week": {"every_days": 7},
    "every two weeks": {"every_days": 14},
    "every four weeks": {"every_days": 28},
    "once a month": {"every_days": 30},  # a day count as the others are, so an older version replays it
    "as needed": {"prn": True},
    "once": {"once": True},
}
FLARE_DAYS = 30  # "around each flare": a month either side

_ITEM_ID = re.compile(r"it-[0-9a-f]{8,32}")
_FORMATS = {"day": re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}"), "month": re.compile(r"[0-9]{4}-[0-9]{2}"), "year": re.compile(r"[0-9]{4}")}
_MIN, _MAX = "0000-01-01", "9999-12-31"

SCHEMA = f"""
CREATE TABLE regimen_items (
    item_id TEXT PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    name_entered TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ({", ".join(f"'{k}'" for k in KINDS)})),
    rxcui_ingredients TEXT NOT NULL,
    form_route TEXT
);
CREATE TABLE regimen_periods (
    period_id INTEGER PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES regimen_items(item_id),
    dose_amount REAL,
    dose_unit TEXT,
    frequency TEXT,
    start_date TEXT,
    start_precision TEXT NOT NULL CHECK (start_precision IN ({", ".join(f"'{p}'" for p in PRECISIONS)})),
    stop_date TEXT,
    stop_precision TEXT CHECK (stop_precision IN ({", ".join(f"'{p}'" for p in PRECISIONS)})),
    body_site TEXT,
    reason TEXT,
    prescriber TEXT,
    stop_reason TEXT,
    stopped_for_side_effect INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    source TEXT NOT NULL CHECK (source IN ({", ".join(f"'{s}'" for s in SOURCES)})),
    planned_ranges TEXT
);
CREATE TABLE record_med_mentions (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    doc_date TEXT,
    name_raw TEXT NOT NULL,
    rxcui TEXT,
    dose_raw TEXT,
    sig_raw TEXT,
    context TEXT CHECK (context IN ({", ".join(f"'{c}'" for c in CONTEXTS)}))
);
CREATE TABLE reconciliation_items (
    id INTEGER PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    kind TEXT NOT NULL CHECK (kind IN ({", ".join(f"'{k}'" for k in RECONCILE_KINDS)})),
    mention_id INTEGER REFERENCES record_med_mentions(id),
    period_id INTEGER REFERENCES regimen_periods(period_id),
    proposal TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    resolution TEXT,
    resolved_at TEXT,
    key TEXT
);
"""


class Skip(ValueError):
    """An event that doesn't fit the replay; its message never holds a value."""


# ---- dates with a precision ---------------------------------------------------------


def check_date(value, precision) -> str | None:
    """The stored date for a (value, precision) pair, or Skip. `unknown` stores no date."""
    if precision not in PRECISIONS:
        raise Skip("the date precision isn't day, month, year or unknown")
    if precision == "unknown":
        return None
    text = str(value or "")
    if not _FORMATS[precision].fullmatch(text):
        raise Skip(f"the date doesn't match its precision ({precision})")
    parts = [int(x) for x in text.split("-")] + [1, 1]
    try:
        Date(parts[0], parts[1], parts[2])
    except ValueError:
        raise Skip("the date isn't a real date") from None
    return text


def bounds(value: str | None, precision: str) -> tuple[str, str]:
    """The earliest and latest day a date with this precision can mean."""
    if precision == "unknown" or not value:
        return _MIN, _MAX
    if precision == "year":
        return f"{value}-01-01", f"{value}-12-31"
    if precision == "month":
        y, m = int(value[:4]), int(value[5:7])
        return f"{value}-01", f"{value}-{calendar.monthrange(y, m)[1]:02d}"
    return value, value


def after_today(value: str | None, precision: str, today: str) -> bool:
    """Whether a logged date surely falls after `today`: its earliest day is later. The page and the phone import
    refuse such a start, dose change or stop (`AHEAD`); planned dates say what is ahead."""
    return bounds(value, precision)[0] > today


AHEAD = "Check the day and the month, or use Planned dates for the days ahead"


def ahead(value: str, today: str) -> str:
    """Why such a date is refused, with the date spelled out."""
    return f"{not_yet(value, today)}. {AHEAD}"


def next_day(day: str) -> str:
    """The day after a `YYYY-MM-DD` day."""
    return (Date.fromisoformat(day) + timedelta(days=1)).isoformat()


def no_later(ev: dict) -> str | None:
    """The latest day that a stop's or dose change's date can mean: the day after the one it was saved on (its `local_date`, or its
    time's local day). The page takes no date ahead, and the date is the first day without the dose before, so a dose taken on the
    morning it was saved ended the next day. None where the entry doesn't say when it was saved."""
    day = ev.get("local_date") or local_day(ev.get("ts"))
    return next_day(day) if is_iso_day(day) and day < _MAX else None


def check_ranges(ranges) -> tuple[tuple[str, str], ...]:
    """A plan's ranges as (first day, last day) pairs, or Skip: days, in date order, none overlapping another."""
    if not isinstance(ranges, list) or len(ranges) > MAX_RANGES:
        raise Skip(f"the planned ranges aren't a list of at most {MAX_RANGES}")
    out: list[tuple[str, str]] = []
    for r in ranges:
        if not isinstance(r, dict) or set(r) != {"from", "to"}:
            raise Skip("a planned range needs a first and a last day, and nothing else")
        first, last = check_date(r["from"], "day"), check_date(r["to"], "day")
        if last < first or last >= _MAX:
            raise Skip("a planned range ends before it starts, or never")
        if out and first <= out[-1][1]:
            raise Skip("the planned ranges overlap, or aren't in date order")
        out.append((first, last))
    return tuple(out)


def ranges_json(plan) -> str | None:
    """A plan as the cache stores it (`planned_ranges`), or None without one."""
    return json.dumps([{"from": a, "to": b} for a, b in plan], separators=(",", ":")) if plan else None


def planned_last_day(p: dict) -> str | None:
    """The last planned day, when a period's stop is its planned range's end (the day after it); else None."""
    if not p.get("planned_ranges") or p.get("stop_precision") != "day":
        return None
    try:
        lasts = {r["to"] for r in json.loads(p["planned_ranges"])}
    except (TypeError, ValueError, KeyError):
        return None
    last = (Date.fromisoformat(p["stop_date"]) - timedelta(days=1)).isoformat()
    return last if last in lasts else None


# ---- doses ----------------------------------------------------------------------------


def check_frequency(freq) -> str | None:
    """The canonical JSON for a structured frequency, or Skip."""
    if freq in (None, {}):
        return None
    if not isinstance(freq, dict):
        raise Skip("the frequency isn't structured")
    keys = set(freq) - {"text"}
    if len(keys) != 1:
        raise Skip("the frequency needs exactly one of per_day, every_days, prn, once")
    (key,) = keys
    val = freq[key]
    if key in ("per_day", "every_days"):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or val <= 0:
            raise Skip(f"the frequency's {key} isn't a positive number")
    elif key in ("prn", "once"):
        if val is not True:
            raise Skip(f"the frequency's {key} must be true")
    else:
        raise Skip("the frequency needs exactly one of per_day, every_days, prn, once")
    if "text" in freq and not isinstance(freq["text"], str):
        raise Skip("the frequency's text isn't text")
    return json.dumps(freq, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def number_text(n: float) -> str:
    """A dose's number in full: 1234567 and 0.05, never 1.23457e+06."""
    said = f"{Decimal(str(n)):f}"
    return said.rstrip("0").rstrip(".") if "." in said else said


def _amount(value):
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise Skip("the dose amount isn't a number")
    return float(value)


def _text(ev: dict, key: str) -> str | None:
    v = ev.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise Skip(f"`{key}` isn't text")
    return " ".join(v.split()) or None


# ---- the replay -----------------------------------------------------------------------


class Log:
    """The log so far, replayed from events in time order. The page uses it to check an entry before writing it."""

    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.periods: list[dict] = []  # as logged; each names its `course`
        self.open: dict[str, dict] = {}  # item_id -> its open period
        # item_id -> its starts, dose changes and stops that stand, oldest first: the last one can be taken back
        self.entries: dict[str, list[dict]] = {}
        self.withdrawn: set[str] = set()  # the items whose every start was taken back
        self.undone: set[str] = set()  # the ids of the starts, dose changes and stops that were taken back
        self.name_fixes: dict[str, dict] = {}  # a wrong-medicine fix's id -> the item's names just before it
        self.confirmed: dict[object, dict] = {}  # profile -> the last list-confirmed event
        self.plans: dict[int, tuple[tuple[str, str], ...]] = {}  # course -> its planned (first, last) days
        self.courses = 0
        self.logged = 0  # the periods opened so far, those taken back too: each period keeps its number as its id
        self.skipped = 0
        self.files_skipped = 0  # event files that couldn't be opened, so the log may lack entries (`events.read_counted`)

    @property
    def stops(self) -> dict[str, str]:
        """item_id -> the id of the stop that ended its last course, which can be undone."""
        return {k: mine[-1]["id"] for k, mine in self.entries.items() if mine and mine[-1]["kind"] == STOPPED and mine[-1]["id"]}

    def apply(self, profile, ev: dict) -> None:
        """Apply one event, or count it skipped."""
        try:
            self._apply(profile, ev)
        except Skip:
            self.skipped += 1

    def copy(self) -> Log:
        """A copy to try entries on; the original doesn't change."""
        trial = Log()
        trial.items = {k: dict(v, renames=[dict(r) for r in v.get("renames", ())]) for k, v in self.items.items()}
        trial.name_fixes = dict(self.name_fixes)
        trial.periods = [dict(p) for p in self.periods]
        same = {id(p): q for p, q in zip(self.periods, trial.periods, strict=False)}
        trial.open = {k: same.get(id(v)) or dict(v) for k, v in self.open.items()}
        trial.confirmed, trial.entries = dict(self.confirmed), {k: list(v) for k, v in self.entries.items()}
        trial.withdrawn, trial.undone, trial.logged = set(self.withdrawn), set(self.undone), self.logged
        trial.plans, trial.courses, trial.skipped = dict(self.plans), self.courses, self.skipped
        trial.files_skipped = self.files_skipped
        return trial

    def check(self, profile, ev: dict) -> None:
        """Raise Skip if the event wouldn't apply; changes nothing."""
        self.copy()._apply(profile, ev)

    def plan(self, item_id: str) -> tuple[tuple[str, str], ...]:
        """The open course's planned (first, last) days; empty without an open course or a plan."""
        current = self.open.get(item_id)
        return self.plans.get(current.get("course"), ()) if current else ()

    def plan_end(self, item_id: str) -> str | None:
        """The day after the open course's last planned day, when it has a plan; else None."""
        plan = self.plan(item_id)
        return next_day(plan[-1][1]) if plan else None

    def effective(self, today: str | None = None, *, by_saved: bool = True) -> list[dict]:
        """The periods cut to their course's planned ranges (module docstring), in the logged order, each period's
        pieces in date order. Each carries `planned_ranges`. `today` and `by_saved` as `pieces` takes them."""
        return [piece for _n, pieces in self.pieces(today, by_saved=by_saved) for piece in pieces]

    def pieces(self, today: str | None = None, *, by_saved: bool = True) -> list[tuple[int, list[dict]]]:
        """Each logged period's place (`n`, kept when another is taken back) and its pieces (`_cut`). With `today`, a stop or change that may be later is read
        as no later, since the page takes none dated ahead; `rebuild` leaves it out, so that its rows don't change by the day.
        `by_saved=False` leaves out what the day of saving says (`_spans`): for the red flags, which a date known no closer never quiets."""
        courses: dict[object, list[dict]] = {}
        for p in self.periods:
            courses.setdefault(p.get("course"), []).append(p)
        spans = {id(p): span for mine in courses.values() for p, span in zip(mine, _spans(mine, today, by_saved=by_saved), strict=False)}
        return [(p["n"], _cut(p, self.plans.get(p.get("course"), ()), spans[id(p)])) for p in self.periods]

    def last_taken(self, item_id: str, today: str, course: object) -> dict | None:
        """The period whose dose was the last of an item's that may have had a day: a dose put right, or typed by mistake, on the day
        of the stop had none. Read back from `course`, as a later one may never have been taken; one before it counts only when it
        stopped on the very day the next began. None when none had any."""
        mine = [p for p in self.periods if p["item_id"] == item_id]
        while mine and mine[-1]["course"] != course:
            mine.pop()
        for at, (p, (s_lo, _s_hi, _e_lo, e_hi)) in reversed(list(enumerate(zip(mine, _spans(mine, today), strict=False)))):
            ranges = [(a, next_day(b)) for a, b in self.plans.get(p["course"], ())] or [(_MIN, _MAX)]
            if any(max(s_lo, a) < min(e_hi, c, next_day(today)) for a, c in ranges):
                return p
            before = mine[at - 1] if at else None
            if before is None or (before["course"] != p["course"] and (
                    p["start_precision"] != "day" or (before["stop_date"], before["stop_precision"]) != (p["start_date"], "day"))):
                return None
        return None

    def course(self, item_id: str, past: bool = False) -> list[dict]:
        """The periods, as logged, of the item's open course; with `past`, of its last course that has stopped. Empty
        when it has none."""
        open_course = self.open[item_id]["course"] if item_id in self.open else None
        if past:
            wanted = next((p["course"] for p in reversed(self.periods) if p["item_id"] == item_id and p["course"] != open_course), None)
        else:
            wanted = open_course
        return [p for p in self.periods if p["course"] == wanted] if wanted is not None else []

    def stands(self, course: int) -> bool:
        """Whether a course is still on the log: its start wasn't taken back."""
        return any(p["course"] == course for p in self.periods)

    def surely_untaken(self, course: int) -> bool:
        """Whether a course surely had no day taken: every day its stop can mean is before its first planned day, and
        nothing else on it says otherwise. Stricter than `never_taken`, as a red flag hangs on it. Any doubt is a no: a course still
        open or without planned dates, an unknown start (it may have begun before any plan), a stop on the first planned
        day (one dose, that morning), a stop for a side effect or with any reason typed, a dose change."""
        mine = [p for p in self.periods if p["course"] == course]
        plan = self.plans.get(course)
        if len(mine) != 1 or not plan or mine[0]["stop_precision"] is None or mine[0]["start_precision"] == "unknown":
            return False
        if mine[0]["stopped_for_side_effect"] or mine[0]["stop_reason"]:
            return False
        return bounds(mine[0]["stop_date"], mine[0]["stop_precision"])[1] < plan[0][0]

    def never_taken(self, today: str | None = None) -> list[dict]:
        """The last period of each stopped course that surely ran on none of its planned days, in the logged order: it was
        never taken, so `effective` has nothing of it. For the page alone; nothing that counts what was taken reads it."""
        taken = {piece["course"] for piece in self.effective(today)}
        last = {p["course"]: p for p in self.periods if p["course"] not in taken and self.plans.get(p["course"])}
        return [p for p in last.values() if p["stop_precision"] is not None]

    def state(self, item_id: str, today: str) -> tuple[str | None, dict | None]:
        """How an item stands on `today` (`YYYY-MM-DD`), as `current` counts its course's periods or planned pieces:

        - ("current", the period or planned piece taken today): an open course without a plan, or a piece or
          period that `current` counts today;
        - ("planned", the next period or planned piece, or None): a course with nothing taken today but more later;
        - ("ended", None): an open course whose plan has ended, so it counts as stopped;
        - (None, None): no course (never started, or stopped).

        The course is the open one, or else the last one when its stop surely falls after today: the page and the
        phone refuse a date after today, but a stop logged before they did counts from its day, as `context` reads
        it. So does a start: an open course counts as now whatever its start (`context`: "an open period dated
        ahead is active"). A dose change dated later counts from its day: the dose before it is current until then."""
        period = self.open.get(item_id)
        if period is None:
            period = next((p for p in reversed(self.periods) if p["item_id"] == item_id), None)
            if period is None or not after_today(period["stop_date"], period["stop_precision"], today):
                return None, None
        plan = self.plans.get(period.get("course"), ())
        if plan and today >= next_day(plan[-1][1]):
            return ("ended", None) if period["stop_precision"] is None else (None, None)  # a stopped course's plan ended first
        course = _mark_later_changes([dict(p) for p in self.periods if p["item_id"] == item_id and p.get("course") == period.get("course")])
        pieces = [x for p, span in zip(course, _spans(course), strict=False) for x in _cut(p, plan, span)] if plan else course
        now = [x for x in pieces if current(x, today)]
        for x in pieces:
            x.pop("from_its_day", None)  # only `current` needs it: hand back the period as logged
        if now:
            return "current", now[-1]
        ahead = [x for x in pieces if bounds(x["start_date"], x["start_precision"])[0] > today]
        first = min((bounds(x["start_date"], x["start_precision"])[0] for x in ahead), default=None)
        # a dose changed on a day known no closer may leave the old dose a piece from that same day: the latest dose is the next one
        return "planned", next((x for x in reversed(ahead) if bounds(x["start_date"], x["start_precision"])[0] == first), None)

    def unbroken(self, item_id: str, piece: dict) -> list[dict]:
        """The pieces of an item's log that lead up to `piece` (as `state` gives it) without a break, oldest first: a dose
        change opens a new period, not a new course.

        Without a break: the dose before ran until the very change that opened the next, or, on another course or planned
        range, until the same known day. A stop and a start known only to one month may have a gap between them."""
        def ends(p: dict) -> tuple:
            return p.get("course"), p["start_date"], p["start_precision"], p["stop_date"], p["stop_precision"]

        mine = [p for p in self.effective() if p["item_id"] == item_id]
        at = next((n for n in reversed(range(len(mine))) if ends(mine[n]) == ends(piece)), 0)
        first = at
        while first > 0:
            before, after = mine[first - 1], mine[first]
            stop = (before["stop_date"], before["stop_precision"])
            same_day = stop == said_start(after) or (before["course"] == after["course"] and stop == typed_start(after))
            began, since = bounds(before["start_date"], before["start_precision"])[0], bounds(after["start_date"], after["start_precision"])[0]
            if after["planned_ranges"] and began > since and (after.get("start_unsaid") or began >= bounds(after["stop_date"], after["stop_precision"])[1]):
                break  # the dose before, in a later planned range: which came first in this one isn't known
            if not same_day or (before["course"] != after["course"] and after["start_precision"] != "day"):
                break
            first -= 1
        return mine[first:at]

    def waits(self, item_id: str, today: str) -> tuple[str, str] | None:
        """("stop" or "change", its date) when a stop or dose change stored for a later day hasn't taken effect, so
        nothing more can be logged for the item until then; else None."""
        period = self.open.get(item_id)
        if period is None:
            last = next((p for p in reversed(self.periods) if p["item_id"] == item_id), None)
            if last is not None and after_today(last["stop_date"], last["stop_precision"], today):
                return "stop", last["stop_date"]
            return None
        mine = _mark_later_changes([dict(p) for p in self.periods if p["item_id"] == item_id])
        began = mine[-1]["from_its_day"]
        if began is not None and began <= today and after_today(period["start_date"], period["start_precision"], today):
            return "change", period["start_date"]
        return None

    def _item(self, profile, ev: dict) -> dict:
        item = self.items.get(str(ev.get("item_id", "")))
        if item is None or item["profile"] != profile:
            raise Skip("the item isn't in this profile's log")
        return item

    def _apply(self, profile, ev: dict) -> None:
        kind = ev.get("kind")
        if kind == ADDED:
            item_id = str(ev.get("item_id", ""))
            if not _ITEM_ID.fullmatch(item_id) or item_id in self.items:
                raise Skip("the item id is malformed or already used")
            name = _text(ev, "name")
            if not name:
                raise Skip("the item has no name")
            if ev.get("item_kind") not in KINDS:
                raise Skip("the item kind isn't rx, otc, vitamin, supplement or other")
            ingredients = ev.get("ingredients") or []
            if not isinstance(ingredients, list) or not all(isinstance(i, str) and i.strip() for i in ingredients):
                raise Skip("the ingredients aren't a list of names")
            self.items[item_id] = {
                "item_id": item_id, "profile": profile, "name_entered": name,
                "kind": ev["item_kind"],
                "rxcui_ingredients": [{"name": " ".join(i.split()), "rxcui": None} for i in ingredients],
                "form_route": _text(ev, "form_route"), "former_names": [], "mistaken_names": [], "renames": [],
            }
        elif kind == STARTED:
            item = self._item(profile, ev)
            start = check_date(ev.get("date"), ev.get("precision"))
            if item["item_id"] in self.open:
                end = self.plan_end(item["item_id"])
                if end is None or bounds(start, ev["precision"])[1] < end:
                    raise Skip("the item already has an open period")
                self._close(self.open[item["item_id"]], end, "day", None, False)  # its plan ended it
                ended = True
            else:
                ended = False
            last = next((p for p in reversed(self.periods) if p["item_id"] == item["item_id"]), None)
            if last is not None and bounds(start, ev["precision"])[1] < bounds(last["stop_date"], last["stop_precision"])[0]:
                raise Skip("the start is before the item's last stop")
            source = ev.get("source") or "self"
            if source not in SOURCES:
                raise Skip("the source isn't self, record or reconciled")
            period = {
                "item_id": item["item_id"], "dose_amount": _amount(ev.get("dose_amount")), "dose_unit": _text(ev, "dose_unit"),
                "frequency": check_frequency(ev.get("frequency")), "start_date": start, "start_precision": ev["precision"],
                "stop_date": None, "stop_precision": None, "body_site": _text(ev, "body_site"), "reason": _text(ev, "reason"),
                "prescriber": _text(ev, "prescriber"), "stop_reason": None, "stopped_for_side_effect": 0,
                "notes": _text(ev, "notes"), "source": source,
                "stop_by": None,  # the latest day that the stop or dose change ending it can mean (`no_later`)
                "saved": local_day(ev.get("ts")),  # the day the entry was made: a start with no date had surely come by then
            }
            self.courses += 1
            self._open(period | {"course": self.courses})
            self.withdrawn.discard(item["item_id"])
            self._entered(item, ev, start, course=self.courses, ended=ended)
        elif kind == CHANGED:
            item = self._item(profile, ev)
            current = self.open.get(item["item_id"])
            if current is None:
                raise Skip("the item has no open period to change")
            day = check_date(ev.get("date"), ev.get("precision"))
            self._not_before(current, day, ev["precision"])
            end = self.plan_end(item["item_id"])
            if end is not None and bounds(day, ev["precision"])[0] >= end:
                raise Skip("the change is after the item's planned dates end")
            nxt = dict(current) | {
                "by_change": True,  # so a start that isn't known never becomes a planned day (`said_start`)
                "dose_amount": _amount(ev.get("dose_amount")), "dose_unit": _text(ev, "dose_unit"),
                "frequency": check_frequency(ev.get("frequency")), "start_date": day, "start_precision": ev["precision"],
                "notes": _text(ev, "notes"),
            }
            if ev.get("source") is not None:
                if ev["source"] not in SOURCES:
                    raise Skip("the source isn't self, record or reconciled")
                nxt["source"] = ev["source"]
            self._close(current, day, ev["precision"], None, False, no_later(ev))
            self._open(nxt)
            self._entered(item, ev, day, course=current["course"])
        elif kind == STOPPED:
            item = self._item(profile, ev)
            current = self.open.get(item["item_id"])
            if current is None:
                raise Skip("the item has no open period to stop")
            day = check_date(ev.get("date"), ev.get("precision"))
            self._not_before(current, day, ev["precision"])
            if not isinstance(ev.get("side_effect", False), bool):
                raise Skip("`side_effect` isn't true or false")
            self._close(current, day, ev["precision"], _text(ev, "stop_reason"), ev.get("side_effect", False),
                        None if ev.get("side_effect") else no_later(ev))  # a side effect came from a dose, whatever the dates say
            self._entered(item, ev, day, course=current["course"])
        elif kind == STOP_UNDONE:
            item = self._item(profile, ev)
            if not isinstance(ev.get("stop_id"), str) or self.stops.get(item["item_id"]) != ev["stop_id"]:
                raise Skip("that stop was undone already, or the item was started again since")
            self._reopen(item["item_id"])
            self.entries[item["item_id"]].pop()
            self.undone.add(ev["stop_id"])
        elif kind == ENTRY_UNDONE:
            item = self._item(profile, ev)
            mine = self.entries.get(item["item_id"]) or [{"id": None}]
            if not isinstance(ev.get("entry_id"), str) or mine[-1]["id"] != ev["entry_id"] or mine[-1]["kind"] == STOPPED:
                raise Skip("that entry was taken back already, or something was entered for the item since")
            entry = mine.pop()
            self.undone.add(ev["entry_id"])
            gone = self.open.pop(item["item_id"])
            self.periods = [p for p in self.periods if p is not gone]
            if entry["kind"] == CHANGED or entry["ended"]:
                self._reopen(item["item_id"])
            if entry["kind"] == STARTED:
                self.plans.pop(gone["course"], None)
                if not mine:
                    self.withdrawn.add(item["item_id"])
        elif kind == CONFIRMED:
            check_date(ev.get("date"), "day")
            items = ev.get("items") or []
            if not isinstance(items, list) or any(str(i) not in self.items or self.items[str(i)]["profile"] != profile for i in items):
                raise Skip("the confirmed list names an item outside this profile's log")
            self.confirmed[profile] = {"date": ev["date"], "items": sorted(str(i) for i in items), "ts": ev.get("ts")}
        elif kind == PLANNED:
            item = self._item(profile, ev)
            current = self.open.get(item["item_id"])
            if current is None:
                raise Skip("the item has no open period to plan")
            plan = check_ranges(ev.get("ranges"))
            if plan and next_day(plan[-1][1]) <= bounds(current["start_date"], current["start_precision"])[0]:
                raise Skip("the planned dates end before the item's latest start or dose change")
            if plan:
                self.plans[current["course"]] = plan
            else:
                self.plans.pop(current["course"], None)
        elif kind == START_CORRECTED:
            item = self._item(profile, ev)
            past = ev.get("past", False)
            if not isinstance(past, bool):
                raise Skip("`past` isn't true or false")
            course = self.course(item["item_id"], past)
            if not course:
                raise Skip("the item has no stopped course to correct" if past else "the item has no open period to correct")
            day = check_date(ev.get("date"), ev.get("precision"))
            first = course[0]
            earliest, latest = bounds(day, ev["precision"])
            prev = next((p for p in reversed(self.periods) if p["item_id"] == item["item_id"] and p["course"] < first["course"]), None)
            if prev is not None and latest < bounds(prev["stop_date"], prev["stop_precision"])[0]:
                raise Skip("the start is before the item's last stop")
            if len(course) > 1 and earliest > bounds(course[1]["start_date"], course[1]["start_precision"])[1]:
                raise Skip("the start is after the item's first dose change")
            if first["stop_precision"] is not None and earliest > bounds(first["stop_date"], first["stop_precision"])[1]:
                raise Skip("the start is after the item's stop")
            plan = self.plans.get(first["course"])
            if plan and earliest >= next_day(plan[-1][1]):
                raise Skip("the start is after the item's planned dates end")
            first["start_date"] = day
            first["start_precision"] = ev["precision"]
            mine = self.entries.get(item["item_id"], [])
            self.entries[item["item_id"]] = [
                e | {"date": day, "precision": ev["precision"]} if e["kind"] == STARTED and e["course"] == first["course"] else e for e in mine]
        elif kind == RENAMED:
            item = self._item(profile, ev)
            name = _text(ev, "name")
            if not name:
                raise Skip("the item has no name")
            ingredients = ev.get("ingredients") or []
            if not isinstance(ingredients, list) or not all(isinstance(i, str) and i.strip() for i in ingredients):
                raise Skip("the ingredients aren't a list of names")
            entered = item["name_entered"]
            said = {"id": ev.get("id"), "ts": str(ev.get("ts") or ""), "from": entered, "to": name}
            last = item["renames"][-1] if item["renames"] else None
            undoes = ev.get("undoes")
            # changed in place: a start already read holds this same item (`issues.Book`)
            if undoes and last and last["id"] == undoes and last.get("wrong") and not last.get("undone") and undoes in self.name_fixes:
                self.name_fixes[str(ev.get("id"))] = json.loads(json.dumps({k: item[k] for k in ("name_entered", "former_names", "mistaken_names", "rxcui_ingredients")}))
                item.update(json.loads(json.dumps(self.name_fixes[undoes])))
                last["undone"] = True
                item["renames"].append(said | {"to": item["name_entered"], "undo": True})
                return
            if ev.get("wrong_medicine") is True:
                self.name_fixes[str(ev.get("id"))] = json.loads(json.dumps(
                    {k: item[k] for k in ("name_entered", "former_names", "mistaken_names", "rxcui_ingredients")}))
                gone = [entered, *item["former_names"], *(n for i in item["rxcui_ingredients"] for n in (i["name"], *i.get("aka", ())))]
                item["mistaken_names"] = [n for n in dict.fromkeys([*item["mistaken_names"], *gone]) if fold_name(n) != fold_name(name)]
                item["former_names"] = []
                item["name_entered"] = name
                item["rxcui_ingredients"] = [{"name": " ".join(name.split()), "rxcui": None}]
                item["renames"].append(said | {"wrong": True})
                return
            item["renames"].append(said)
            item["former_names"] = [n for n in dict.fromkeys([*item["former_names"], entered]) if n != name]
            item["name_entered"] = name
            if ingredients:
                old = [n for i in item["rxcui_ingredients"] for n in (i["name"], *i.get("aka", ()))] or [entered]
                new = [" ".join(i.split()) for i in ingredients]
                aka = [n for n in dict.fromkeys(old) if n not in new]
                item["rxcui_ingredients"] = [{"name": n, "rxcui": None} | ({"aka": aka} if aka and len(new) == 1 else {}) for n in new]
        else:
            raise Skip("not a regimen event")

    def wrong_fix(self, ev: dict) -> dict | None:
        """The item's names just before `ev`, when `ev` was applied as a wrong-medicine fix or as the undo of one: those
        names stop counting, so `issues.Book` drops the warnings only they raised."""
        item = self.items.get(str(ev.get("item_id")))
        last = item["renames"][-1] if item and item["renames"] else None
        return self.name_fixes.get(str(ev.get("id"))) if last and last["id"] == ev.get("id") and (last.get("wrong") or last.get("undo")) else None

    @staticmethod
    def _not_before(current: dict, day: str | None, precision: str) -> None:
        if bounds(day, precision)[1] < bounds(current["start_date"], current["start_precision"])[0]:
            raise Skip("the date is before the period started")

    def _open(self, period: dict) -> None:
        self.logged += 1
        period["n"] = self.logged
        self.open[period["item_id"]] = period
        self.periods.append(period)

    def _entered(self, item: dict, ev: dict, day: str | None, *, course: int, ended: bool = False) -> None:
        """Remember an entry that can be taken back. `ended`: it closed the course before it, whose planned dates were over."""
        eid = ev.get("id") if isinstance(ev.get("id"), str) else None
        self.entries.setdefault(item["item_id"], []).append(
            {"id": eid, "kind": ev["kind"], "date": day, "precision": ev["precision"], "course": course, "ended": ended})

    def _reopen(self, item_id: str) -> None:
        """The item's last period runs on, as if it had never been closed."""
        last = next(p for p in reversed(self.periods) if p["item_id"] == item_id)
        last.update(stop_date=None, stop_precision=None, stop_reason=None, stopped_for_side_effect=0, stop_by=None)
        self.open[item_id] = last

    def _close(self, period: dict, day: str | None, precision: str, reason: str | None, side_effect: bool, by: str | None = None) -> None:
        period.update(stop_date=day, stop_precision=precision, stop_reason=reason, stopped_for_side_effect=int(side_effect), stop_by=by)
        del self.open[period["item_id"]]


def _mark_later_changes(periods: list[dict]) -> list[dict]:
    """Set `from_its_day` on each open period that a dose change opened (the one before it of the same item stops
    that day, with no reason): stored for a later day, it isn't current until then, as long as the doses before it
    had begun. It holds the earliest day the first of those doses can mean, or None for any other period.
    `periods` are in the logged order."""
    began: dict[tuple, str] = {}  # (item, the day a period stopped for a change) -> when its run of doses began
    for p in periods:
        first = began.get((p["item_id"], p["start_date"], p["start_precision"]))
        p["from_its_day"] = first if p["stop_precision"] is None else None
        if p["stop_precision"] and p["stop_reason"] is None and not p["stopped_for_side_effect"]:
            began[(p["item_id"], p["stop_date"], p["stop_precision"])] = first or bounds(p["start_date"], p["start_precision"])[0]
    return periods


def said_start(p: dict) -> tuple[str | None, str]:
    """A period's or piece's start as a page may say it: as typed ("2026-11"), or (None, "unknown") for a dose that a change
    with no date opened. Under a plan `_cut` counts such a dose from its range's first day, which nobody gave for it."""
    return p.get("start_unsaid") or (p["start_date"], p["start_precision"])


def typed_start(p: dict) -> tuple[str | None, str]:
    """A period's or piece's start as logged, also where `_cut` moved it to a planned range's first day."""
    return p.get("typed_start") or (p["start_date"], p["start_precision"])


def _spans(mine: list[dict], today: str | None = None, *, by_saved: bool = True) -> list[tuple[str, str, str, str]]:
    """The earliest and latest day that each period's start and stop can mean, given the entries around it: `mine` are periods in the
    logged order, and no entry comes before the one logged before it. Each by its own days alone where the entries contradict each other.
    A period ended no later than its `stop_by`, unless `by_saved` is off or an end is dated after its own: then a clock was wrong, or
    it is from before the page refused such a date. A dose's start says nothing of it, as the brief prints it as typed."""
    dates = [bounds(p[f"{end}_date"], p[f"{end}_precision"]) if p[f"{end}_precision"] else (_MAX, _MAX) for p in mine for end in ("start", "stop")]
    if by_saved:
        latest = [by for p in mine for by in (None, p.get("stop_by"))]
        if all(by is None or lo <= by for (lo, _hi), by in zip(dates, latest, strict=False)):
            dates = [(lo, min(hi, by or hi)) for (lo, hi), by in zip(dates, latest, strict=False)]
    if today is not None:
        dates = [(lo, min(hi, today) if lo <= today else hi) for lo, hi in dates]
    lows, highs = [lo for lo, _hi in dates], [hi for _lo, hi in dates]
    for n in range(1, len(dates)):
        lows[n] = max(lows[n], lows[n - 1])
    for n in reversed(range(len(dates) - 1)):
        highs[n] = min(highs[n], highs[n + 1])
    if any(lo > hi for lo, hi in zip(lows, highs, strict=False)):
        lows, highs = [lo for lo, _hi in dates], [hi for _lo, hi in dates]
    return [(lows[n], highs[n], lows[n + 1], highs[n + 1]) for n in range(0, len(dates), 2)]


def _cut(p: dict, plan: tuple[tuple[str, str], ...], span: tuple[str, str, str, str]) -> list[dict]:
    """One logged period as its course's plan cuts it (module docstring): itself without a plan, else a piece per
    range it may overlap, none when it overlaps none (a dose change in a gap that the next change replaces). `span` is its
    `_spans`."""
    if not plan:
        return [p | {"planned_ranges": None}]
    s_lo, s_hi, e_lo, e_hi = span
    spans = [(a, next_day(b)) for a, b in plan if s_lo < next_day(b) and e_hi > a]
    out = []
    for n, (a, c) in enumerate(spans):
        piece = p | {"planned_ranges": ranges_json(plan)}
        first = max(a, s_lo)
        if bounds(p["start_date"], p["start_precision"])[0] < first:
            piece.update(start_date=first, start_precision="day", typed_start=(p["start_date"], p["start_precision"]))
            if s_hi > first and (p.get("by_change") or p["start_precision"] != "unknown"):  # it may have begun later than this range's first day
                piece["start_unsaid"] = (p["start_date"], p["start_precision"])
        if n < len(spans) - 1:  # a gap follows: no stop, so none of its reason
            piece.update(stop_date=c, stop_precision="day", stop_reason=None, stopped_for_side_effect=0)
        elif p["stop_precision"] is None or e_lo >= c:  # the plan ends it, no later than a logged stop (whose reason stays)
            piece.update(stop_date=c, stop_precision="day")
        out.append(piece)
    return out


def replay(events: list[tuple[object, dict]]) -> Log:
    """Replay (profile, event) pairs, already in time order."""
    log = Log()
    for profile, ev in events:
        if ev.get("kind") in EVENT_KINDS:
            log.apply(profile, ev)
    return log


# ---- rebuild --------------------------------------------------------------------------


_PERIOD_COLS = (
    "item_id", "dose_amount", "dose_unit", "frequency", "start_date", "start_precision", "stop_date", "stop_precision",
    "body_site", "reason", "prescriber", "stop_reason", "stopped_for_side_effect", "notes", "source", "planned_ranges",
)


def _cached_log(conn: sqlite3.Connection) -> Log:
    """The log as the cache holds its events; its profiles are the cache's ids."""
    rows = conn.execute(
        f"SELECT profile_id, payload FROM events WHERE kind IN ({', '.join('?' * len(EVENT_KINDS))}) ORDER BY ts, day, machine, seq, id",
        EVENT_KINDS,
    ).fetchall()
    return replay([(r[0], json.loads(r[1])) for r in rows])


def standings(conn: sqlite3.Connection, profile: str, today: str) -> list[dict]:
    """How each of a profile's items stands on `today`, as `Log.state` says it, so that a list of what is taken now has one
    row for an item, the one the Medications page shows: [{"item_id", "name_entered", "kind", "state", "piece", "dose", "earlier"}].
    `dose` is the period to read the dose from: the piece, or the open period when a planned course has no next piece.
    `earlier` is `Log.unbroken` for an item taken now, else empty."""
    found = conn.execute("SELECT profile_id FROM profiles WHERE token = ?", (profile,)).fetchone()
    log = _cached_log(conn)
    out = []
    for item_id, it in log.items.items():
        if found is not None and it["profile"] == found[0]:
            state, piece = log.state(item_id, today)
            out.append({"item_id": item_id, "name_entered": it["name_entered"], "kind": it["kind"], "state": state, "piece": piece,
                        "dose": piece or log.open.get(item_id),
                        "earlier": log.unbroken(item_id, piece) if state == "current" and piece else []})
    return out


def fold_name(name: str) -> str:
    return " ".join(str(name).split()).casefold()


def apply(conn: sqlite3.Connection) -> dict[str, int]:
    """Fill the regimen tables from the events in the cache."""
    log = _cached_log(conn)
    for item_id in sorted(log.items):
        it = log.items[item_id]
        conn.execute(
            "INSERT INTO regimen_items VALUES (?, ?, ?, ?, ?, ?)",
            (item_id, it["profile"], it["name_entered"], it["kind"],
             json.dumps(it["rxcui_ingredients"], sort_keys=True, ensure_ascii=False, separators=(",", ":")), it["form_route"]),
        )
    # Each logged period's place is its id, whether or not planned dates leave a piece of it, or it was taken back (module docstring).
    periods = [(n + k * PIECE_STEP, piece) for n, pieces in log.pieces() for k, piece in enumerate(pieces)]
    for n, p in periods:
        conn.execute(
            f"INSERT INTO regimen_periods (period_id, {', '.join(_PERIOD_COLS)}) VALUES ({', '.join('?' * (len(_PERIOD_COLS) + 1))})",
            (n, *(p[c] for c in _PERIOD_COLS)),
        )
    return {"regimen_items": len(log.items), "regimen_periods": len(periods), "regimen_events_skipped": log.skipped}


# ---- queries --------------------------------------------------------------------------


_QUERY = f"""
SELECT p.period_id, i.item_id, i.name_entered, i.kind, i.rxcui_ingredients, i.form_route,
       p.dose_amount, p.dose_unit, p.frequency, p.start_date, p.start_precision, p.stop_date, p.stop_precision,
       p.body_site, p.reason, p.stop_reason, p.stopped_for_side_effect, p.source, p.planned_ranges
FROM regimen_periods p JOIN regimen_items i USING (item_id) JOIN profiles pr ON pr.profile_id = i.profile_id
WHERE pr.token = ?
ORDER BY p.period_id % {PIECE_STEP}, p.period_id
"""  # the logged order, each period's pieces together and in date order


def _periods(conn: sqlite3.Connection, profile: str) -> list[dict]:
    """A profile's periods. A cache built before planned ranges has no `planned_ranges` column: it reads as no plan,
    so the brief and the page work as before until the next rebuild."""
    query = _QUERY
    if not any(r[1] == "planned_ranges" for r in conn.execute("PRAGMA table_info(regimen_periods)")):
        query = query.replace("p.planned_ranges", "NULL AS planned_ranges")
    before = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        out = []
        for r in conn.execute(query, (profile,)):
            d = dict(r)
            d["start_bounds"] = bounds(d["start_date"], d["start_precision"])
            d["stop_bounds"] = _stop_bounds(d)
            out.append(d)
        return _mark_later_changes(out)
    finally:
        conn.row_factory = before


def _stop_bounds(p: dict) -> tuple[str, str] | None:
    """The first and last day a period's stop can mean, None while it is open. A planned piece is over by its range's end, also where
    the stop's own month or year reaches past it."""
    if not p["stop_precision"]:
        return None
    lo, hi = bounds(p["stop_date"], p["stop_precision"])
    began = bounds(p["start_date"], p["start_precision"])[0]
    ends = [next_day(r["to"]) for r in json.loads(p.get("planned_ranges") or "[]") if r["from"] <= began <= r["to"]]
    return lo, min([hi, *ends]) if lo < min([hi, *ends]) else hi


def _may_overlap(p: dict, first: str, last: str) -> bool:
    """Whether the period may have been active on some day in [first, last]."""
    return p["start_bounds"][0] <= last and (p["stop_bounds"] is None or p["stop_bounds"][1] > first)


def current(p: dict, today: str) -> bool:
    """Whether a period counts as current on `today`: an open one, or a piece of a planned course that may be active
    today (one the plan ended, or that starts later, isn't). A cache row or a `Log.effective()` piece. With a date
    known only to its month or year, two doses of one item can both count: a list of items takes `standings`.

    A logged stop counts from its earliest day, so one surely after today (logged before the page and the phone
    refused such a date) leaves the period current until then, as `context` reads it ("active"). A period that a
    later-dated dose change opened counts only from its day, once the doses before it have begun (`from_its_day`)."""
    start = bounds(p["start_date"], p["start_precision"])
    stop = _stop_bounds(p)
    if not p.get("planned_ranges"):
        began = p.get("from_its_day")
        if began is not None and began <= today:
            return start[0] <= today
        return stop is None or start[0] <= today < stop[0]
    return start[0] <= today and (stop is None or stop[1] > today)


def regimen_on(conn: sqlite3.Connection, profile: str, day: str) -> list[dict]:
    """The periods that may have been active on `day` (YYYY-MM-DD).

    `certain` is true only when the dates' precision settles it: a period
    started "in 2024" may or may not have been active on 2024-03-01.
    """
    out = []
    for p in _periods(conn, profile):
        if _may_overlap(p, day, day):
            p["certain"] = p["start_bounds"][1] <= day and (p["stop_bounds"] is None or p["stop_bounds"][0] > day)
            out.append(p)
    return out


def year_before(day: str) -> str:
    """The same day a year earlier; 28 February for a leap day. A day in year 1 has none before it, and stays."""
    d = Date.fromisoformat(day)
    if d.year == 1:
        return day
    return (d.replace(year=d.year - 1, day=28) if (d.month, d.day) == (2, 29) else d.replace(year=d.year - 1)).isoformat()


def regimen_near(conn: sqlite3.Connection, profile: str, onset: str, flares: tuple[str, ...] = ()) -> list[dict]:
    """Every period that may touch the 12 months before `onset` (through onset), or a month either side of a flare.

    A period that touches a window was active, started, stopped or changed
    (a change opens a new period) in it. An onset known to a month or a year
    (`2019-03`, `2019`) counts from its first day to its last.
    """
    first, last = bounds(onset, {4: "year", 7: "month"}.get(len(onset), "day"))
    windows = [(year_before(first), last)]
    for f in flares:
        fd = Date.fromisoformat(f)
        windows.append(((fd - timedelta(days=FLARE_DAYS)).isoformat(), (fd + timedelta(days=FLARE_DAYS)).isoformat()))
    return [p for p in _periods(conn, profile) if any(_may_overlap(p, a, b) for a, b in windows)]
