"""Diaries the person keeps on the page: one base for every kind (owner, 26 Dec 2026).

A diary is a definition in `DIARIES`, never code of its own: a few questions (`Field`), whether an entry covers a moment,
a stretch of time or a whole day (`span`), and which question its chart draws. The form, the list, undo, the chart
(diary_chart.py), the summary on the page and the brief, and the link to an issue all read the definition, so a new diary is one more entry
there and its words. The kinds of event, each under `events/<profile>/`:

- `diary_logged`: `diary` (the definition's key), `at` (`YYYY-MM-DDTHH:MM`, the person's local time, or `YYYY-MM-DD` when the
  time wasn't noted), `until` (the same shapes, for a stretch that has ended), and `answers`, in the order
  asked: each question's key (`k`) and words (`q`), the answer (`a`: an option's key, a list of them, or the typed text) and
  the answer's words (`w`). Or `none`:
  true, with a day alone: the person says there was nothing that day;
- `diary_corrected`: `entry_id` and the whole entry again. It takes the entry's place; the files keep both;
- `diary_removed`, `diary_restored`: `entry_id`;
- `diary_linked`: `diary` and `issue_id`, or no `issue_id` to take the link off;
- `diary_held`: an entry sent from the phone that can't be saved as it is (diary_form.py): `diary`, the `form` as sent, the
  `reason` and its `response_id`. It waits on the Diaries page. A `diary_logged` saved there says so (`settles`: that
  ID), and `diary_dismissed` (`response_id`) sets it aside. Either stands over an entry the other computer imported from the same response. An entry from the phone may also hold `unread`, answers that aren't one of the choices.

**An entry keeps its meaning.** It holds the words it was asked and answered in, and those are what a list shows, whatever the
definition says since. The chart and the counts go by the keys, so a key is never reused for something else.

**A blank day isn't a zero.** A day with no entry was not recorded, and is counted so. Only `none` says that nothing happened,
and a box that isn't ticked says nothing either: a count of ticks is "ticked on 3 of 40", never "absent on 37".

A diary records and counts. Nothing here says what an entry means, and nothing warns.

**Agents see nothing of a diary** (owner, 26 Dec 2026): no table is filled from it, `query` leaves its events out (`KINDS`),
`context` holds none, and the lines the brief prints go into its page and PDF only, never into `brief.json`, which
`brief show` reads. Vital signs, medicines, watch data and check-ins keep their own places.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from diagnoser import dates, events, issues
from diagnoser.dates import is_iso_day, normalize_compact_date
from diagnoser.errors import UserError

LOGGED, CORRECTED, REMOVED, RESTORED, LINKED, HELD, DISMISSED = KINDS = (
    "diary_logged", "diary_corrected", "diary_removed", "diary_restored", "diary_linked", "diary_held", "diary_dismissed")
MOMENT, STRETCH, DAY = SPANS = ("moment", "stretch", "day")
CHOICE, TICKS, NUMBER, SCALE, TEXT = FIELD_KINDS = ("choice", "ticks", "number", "scale", "text")
TEXT_MAX = 300
MIN_YEAR = 1900
BRIEF_DAYS = 90


@dataclass(frozen=True)
class Field:
    """One question. `options` are (key, words) for a choice or ticks; a choice's are in the order of the chart's axis, bottom to top."""

    key: str
    label: str
    kind: str
    options: tuple[tuple[str, str], ...] = ()
    unit: str = ""  # a number's
    low: float = 0  # a number's and a scale's
    high: float = 10
    hint: str = ""
    short: str = ""  # what a summary calls it, when the question itself reads badly there
    axis: str = ""  # what its chart is titled
    off_axis: tuple[str, ...] = ()  # options with no place on the chart, such as "not sure"
    picture: str = ""  # the template macro that draws an option (`_diary_pictures.html`)

    @property
    def words(self) -> dict[str, str]:
        return dict(self.options)


@dataclass(frozen=True)
class Diary:
    key: str
    label: str
    one: str  # one entry, in the middle of a sentence
    many: str
    nothing: str  # what the person says of a day with none
    span: str
    intro: str
    fields: tuple[Field, ...]
    chart: str = ""  # the key of the choice, number or scale drawn under the count
    source: str = ""  # where a published scale comes from

    @property
    def by_key(self) -> dict[str, Field]:
        return {f.key: f for f in self.fields}


BOWEL = Diary(
    "bowel", "Bowel", "bowel movement", "bowel movements", "No bowel movement that day", MOMENT,
    "One entry for each bowel movement. Every question can be left empty.",
    (
        Field("type", "Stool type", CHOICE, (
            ("1", "Type 1: separate hard lumps, like nuts"),
            ("2", "Type 2: lumpy, in one piece"),
            ("3", "Type 3: like a sausage, with cracks on it"),
            ("4", "Type 4: like a sausage, smooth and soft"),
            ("5", "Type 5: soft pieces with clear edges"),
            ("6", "Type 6: mushy pieces with ragged edges"),
            ("7", "Type 7: all liquid, no solid pieces"),
            ("unsure", "Not sure"),
        ), axis="stool type, 1 (hard) to 7 (liquid)", off_axis=("unsure",), picture="stool"),
        Field("signs", "What applied", TICKS, short="Ticked", options=(("blood", "Blood seen"), ("urgent", "Urgent"), ("pain", "Pain"), ("straining", "Straining"))),
        Field("notes", "Notes", TEXT),
    ),
    chart="type", source="Stool types follow the Bristol stool form scale (Lewis and Heaton, 1997).",
)
HEADACHE = Diary(
    "headache", "Headache", "headache", "headaches", "No headache that day", STRETCH,
    "One entry for each headache. If it isn't over yet, save it without an end and add the end later with Correct.",
    (
        Field("worst", "How bad was it at its worst?", SCALE, short="Worst pain", hint="0 is no pain, 10 is the worst you can imagine", axis="worst pain, 0 to 10"),
        Field("where", "Where was it?", TICKS, short="Where", options=(("left", "Left side"), ("right", "Right side"), ("front", "Forehead"), ("eyes", "Around the eyes"),
                                               ("back", "Back of the head"), ("all", "All over"))),
        Field("signs", "What came with it", TICKS, short="Came with it", options=(("nausea", "Nausea or vomiting"), ("light", "Light bothered me"), ("sound", "Sound bothered me"),
                                                         ("sight", "Changes in sight"), ("throbbing", "Throbbing"))),
        Field("taken", "What you took for it", TEXT, short="box for what you took"),
        Field("helped", "Did it help?", CHOICE, (("yes", "Yes"), ("some", "A little"), ("no", "No"), ("unsure", "Not sure"))),
        Field("before", "What came before it", TEXT, short="box for what came before", hint="such as poor sleep, a missed meal or your period"),
        Field("notes", "Notes", TEXT),
    ),
    chart="worst",
)
DIARIES: tuple[Diary, ...] = (BOWEL, HEADACHE)


def by_key(key: str | None) -> Diary | None:
    return next((d for d in DIARIES if d.key == key), None)


class AlreadySaved(UserError):
    """The same entry is on the list `copies` times: saved again only when the person says it is another one."""

    def __init__(self, text: str, copies: int):
        super().__init__(text)
        self.copies = copies


# ---- entries -----------------------------------------------------------------------------------------------------

_WHEN = re.compile(r"(\d{4}-\d{2}-\d{2})(?:T(?:[01]\d|2[0-3]):[0-5]\d)?", re.ASCII)
_TIME = re.compile(r"([01]?[0-9]|2[0-3]):([0-5][0-9])(?::[0-5][0-9])?")
_NUMBER = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,3})?")


@dataclass(frozen=True)
class Answer:
    question: str
    value: str | list[str]
    words: str


@dataclass(frozen=True)
class Entry:
    id: str
    diary: Diary
    at: str
    until: str | None = None
    answers: dict[str, Answer] = field(default_factory=dict)
    none: bool = False
    corrected: bool = False
    unread: tuple[str, ...] = ()  # answers from the phone that aren't one of the choices, in their own words
    phone: bool = False  # sent from the phone and never changed on the page

    @property
    def day(self) -> str:
        return self.at[:10]

    @property
    def last_day(self) -> str:
        """The last day it touches. One that ended at midnight ended with the day before."""
        if not self.until:
            return self.day
        last = self.until[:10]
        if self.until.endswith("T00:00") and last > self.day:
            return (date.fromisoformat(last) - timedelta(days=1)).isoformat()
        return last

    def days(self, first: str, last: str) -> list[str]:
        """The days from `first` to `last` that it touches."""
        a, b = date.fromisoformat(max(self.day, first)), date.fromisoformat(min(self.last_day, last))
        return [(a + timedelta(days=n)).isoformat() for n in range((b - a).days + 1)]

    @property
    def minutes(self) -> int | None:
        """How long it lasted by the clock, when both times were noted."""
        if not self.until or len(self.at) == 10 or len(self.until) == 10:
            return None
        return int((datetime.fromisoformat(self.until) - datetime.fromisoformat(self.at)).total_seconds() // 60)

    @property
    def when(self) -> str:
        if self.none or self.diary.span == DAY:
            return dates.day_words(self.day)
        start = _at_words(self.at)
        if self.diary.span != STRETCH:
            return start
        if not self.until:
            return f"{start}, end not noted"
        same_day = self.until[:10] == self.day and len(self.until) > 10
        return f"{start} to {self.until[11:] if same_day else _at_words(self.until)}"

    @property
    def said(self) -> str:
        """The answers in one line, in the words they were given in."""
        return self.diary.nothing if self.none else "; ".join(f"{a.question}: {a.words}" for a in self.answers.values())

    def value(self, key: str) -> str | list[str] | None:
        """The answer's key, or keys, when the definition still knows them: what a chart or a count may use."""
        f, a = self.diary.by_key.get(key), self.answers.get(key)
        return a.value if f is not None and a is not None and _known(f, a.value) else None

    @property
    def same(self) -> tuple:
        return self.diary.key, self.at, self.until, self.none, tuple(sorted((k, str(a.value)) for k, a in self.answers.items()))


def _at_words(at: str) -> str:
    return f"{dates.day_words(at[:10])}, {at[11:] or 'time not noted'}"


def _known(f: Field, value: str | list[str]) -> bool:
    if f.kind == TICKS:
        return isinstance(value, list) and all(v in f.words for v in value)
    if not isinstance(value, str):
        return False
    if f.kind == CHOICE:
        return value in f.words
    if f.kind in (NUMBER, SCALE):
        return _NUMBER.fullmatch(value) is not None and f.low <= float(value) <= f.high
    return True


def _real(when: object) -> bool:
    m = _WHEN.fullmatch(when) if isinstance(when, str) else None
    return m is not None and is_iso_day(m.group(1))


def _order(at: str, until: str) -> bool:
    """Whether `until` isn't before `at`. A time is compared only when both have one."""
    return until >= at if len(at) == len(until) else until[:10] >= at[:10]


def _read(ev: dict, diaries: tuple[Diary, ...]) -> Entry:
    """The entry an event holds; a ValueError when this version can't read it."""
    diary = next((d for d in diaries if d.key == ev.get("diary")), None)
    at, until, answers, none = ev.get("at"), ev.get("until"), ev.get("answers") or [], ev.get("none") is True
    if (diary is None or not isinstance(ev.get("id"), str) or not _real(at) or (until is not None and (not _real(until) or not _order(at, until)))
            or not isinstance(answers, list) or (none and (answers or until or len(at) != 10))):
        raise ValueError("not an entry this version knows")
    read = {}
    for a in answers:
        if not isinstance(a, dict) or not all(isinstance(a.get(x), str) for x in ("k", "q", "w")):
            raise ValueError("not an answer this version knows")
        value = a.get("a")
        if not isinstance(value, str) and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            raise ValueError("not an answer this version knows")
        read[a["k"]] = Answer(a["q"], value, a["w"])
    return Entry(ev["id"], diary, at, until, read, none, unread=_texts(ev.get("unread")), phone=ev.get("via") == "phone")


def _texts(value: object) -> tuple[str, ...]:
    return tuple(v for v in value if isinstance(v, str)) if isinstance(value, list) else ()


@dataclass(frozen=True)
class Held:
    """An entry from the phone that waits: `form` as the page's form holds it."""

    response_id: str
    diary: Diary
    form: dict[str, list[str]]
    reason: str
    unread: tuple[str, ...] = ()

    @property
    def none(self) -> bool:
        return _one(self.form, "none") == "1"

    @property
    def said(self) -> str:
        """What was sent, in one line."""
        when = " ".join(filter(None, (_one(self.form, "at_date"), _one(self.form, "at_time"))))
        until = " ".join(filter(None, (_one(self.form, "until_date"), _one(self.form, "until_time"))))
        parts = [dates.day_words(when + (f" to {until}" if until else ""))] + ([self.diary.nothing] if self.none else [])
        for f in self.diary.fields:
            if given := self.form.get(f"f:{f.key}"):
                parts.append(f"{f.label}: {', '.join(f.words.get(v, v) for v in given)}")
        return "; ".join(filter(None, parts))


def _held(ev: dict, diaries: tuple[Diary, ...]) -> Held:
    """The waiting entry an event holds; a ValueError when this version can't read it."""
    diary, form = next((d for d in diaries if d.key == ev.get("diary")), None), ev.get("form")
    if (diary is None or not isinstance(ev.get("response_id"), str) or not isinstance(form, dict)
            or not all(isinstance(v, list) and all(isinstance(x, str) for x in v) for v in form.values())):
        raise ValueError("not a waiting entry this version knows")
    return Held(ev["response_id"], diary, form, str(ev.get("reason") or "it can't be saved as it was sent"), _texts(ev.get("unread")))


@dataclass
class Book:
    """One person's diaries."""

    entries: dict[str, Entry] = field(default_factory=dict)
    removed: dict[str, Entry] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)  # diary key -> issue id
    held: dict[str, Held] = field(default_factory=dict)  # by the phone's response ID
    unread: int = 0  # entries this version can't read

    def of(self, diary: Diary, removed: bool = False) -> list[Entry]:
        """A diary's entries, newest first; of one day, the ones with a time first, latest first."""
        return sorted((e for e in (self.removed if removed else self.entries).values() if e.diary.key == diary.key), key=lambda e: (e.day, e.at, e.id), reverse=True)


def replay(evs: Iterable[dict], diaries: tuple[Diary, ...] | None = None) -> Book:
    """What one profile's events leave, in the order given."""
    diaries, book = DIARIES if diaries is None else diaries, Book()
    evs = list(evs)
    # What the person settled on the page stands, even where the other computer, which hadn't seen the clash, saved the response as sent.
    settled = {str(ev[k]) for ev in evs for kind, k in ((LOGGED, "settles"), (DISMISSED, "response_id")) if ev["kind"] == kind and ev.get(k)}
    saved: set[str] = set()  # responses settled on both computers count once
    for ev in evs:
        kind, target = ev["kind"], str(ev.get("entry_id"))
        if kind in (LOGGED, CORRECTED):
            try:
                entry = _read(ev, diaries)
            except ValueError:
                book.unread += 1
                continue
            if kind == LOGGED:
                rid, own = str(ev.get("response_id") or ""), str(ev.get("settles") or "")
                if rid in settled or own in saved:
                    continue
                saved |= {own} - {""}
                if entry.id not in book.removed:
                    book.entries.setdefault(entry.id, entry)
                settled |= {rid} - {""}
                continue
            for shelf in (book.entries, book.removed):
                if target in shelf and shelf[target].diary.key == entry.diary.key:
                    shelf[target] = replace(entry, id=target, corrected=True)
        elif kind == HELD:
            try:
                held = _held(ev, diaries)
            except ValueError:
                book.unread += 1
                continue
            book.held[held.response_id] = held
        elif kind == DISMISSED:
            continue
        elif kind == LINKED:
            issue_id = ev.get("issue_id")
            if isinstance(issue_id, str) and issue_id:
                book.links[str(ev.get("diary"))] = issue_id
            else:
                book.links.pop(str(ev.get("diary")), None)
        else:
            source, to = (book.entries, book.removed) if kind == REMOVED else (book.removed, book.entries)
            if (entry := source.pop(target, None)) is not None:  # else removed on both computers, or an entry not read above
                to[target] = entry
    book.held = {rid: h for rid, h in book.held.items() if rid not in settled}
    return book


def load(root: Path, profile: str) -> Book:
    """The person's diaries, from the event files."""
    return replay(ev for _who, ev in events.read(root, KINDS, profile))


# ---- counting ----------------------------------------------------------------------------------------------------


@dataclass
class Count:
    """One question's answers over a period. `given` is how many entries answered it."""

    field: Field
    given: int
    options: list[tuple[str, int]] = field(default_factory=list)
    low: float | None = None
    middle: float | None = None
    high: float | None = None


@dataclass
class Summary:
    diary: Diary
    first: str
    last: str
    entries: list[Entry]  # oldest first, the days with nothing among them
    count: int  # entries that say something happened
    days: int  # days in the period
    with_one: int
    with_none: int
    most: int  # the most on one day
    counts: list[Count]
    lengths: tuple[int, int, float, int] | None = None  # (how many have both times, shortest, middle, longest), in minutes

    @property
    def not_recorded(self) -> int:
        return self.days - self.with_one - self.with_none


def by_day(entries: Iterable[Entry], first: str, last: str) -> tuple[dict[str, list[Entry]], list[str]]:
    """(day -> the entries that touch it, the days said to have none). An entry on such a day, typed on another computer, wins."""
    held: dict[str, list[Entry]] = {}
    none = set()
    for e in entries:
        for day in e.days(first, last):
            if e.none:
                none.add(day)
            else:
                held.setdefault(day, []).append(e)
    return dict(sorted(held.items())), sorted(none - set(held))


def summary(book: Book, diary: Diary, first: str, last: str) -> Summary:
    """What was recorded from `first` to `last`, from the diary's own first day if that is later: before it, nothing could be."""
    mine = sorted(book.of(diary), key=lambda e: (e.at, e.id))
    if mine:
        first = min(max(first, mine[0].day), last)
    shown = [e for e in mine if e.day <= last and e.last_day >= first]
    real = [e for e in shown if not e.none]
    held, none = by_day(shown, first, last)
    counts = []
    for f in diary.fields:
        values = [v for e in real if (v := e.value(f.key)) is not None]
        if f.kind == CHOICE:
            counts.append(Count(f, len(values), [(words, values.count(key)) for key, words in f.options]))
        elif f.kind == TICKS:
            counts.append(Count(f, len(real), [(words, sum(key in v for v in values)) for key, words in f.options]))
        elif f.kind in (NUMBER, SCALE) and values:
            numbers = [float(v) for v in values]
            counts.append(Count(f, len(numbers), [], min(numbers), median(numbers), max(numbers)))
    minutes = [m for e in real if (m := e.minutes) is not None]
    return Summary(diary, first, last, shown, len(real), (date.fromisoformat(last) - date.fromisoformat(first)).days + 1, len(held), len(none),
                   max(map(len, held.values()), default=0), counts,
                   (len(minutes), min(minutes), median(minutes), max(minutes)) if minutes else None)


def length_words(minutes: float) -> str:
    """90 is "1 h 30 min"."""
    h, m = divmod(round(minutes), 60)
    return " ".join(x for x in (f"{h} h" if h else "", f"{m} min" if m or not h else "") if x)


def said(s: Summary) -> list[str]:
    """The summary in plain lines, for the page and the brief. It counts what was recorded: a box nobody ticked isn't in it, and
    neither is anything typed as text."""
    d = s.diary
    first = (f"{s.count} {d.one if s.count == 1 else d.many} on {s.with_one} of {s.days} day{'' if s.days == 1 else 's'}; "
             + (f"{s.with_none} day{'' if s.with_none == 1 else 's'} noted as having none; " if s.with_none else "")
             + f"{s.not_recorded} not recorded.")
    out = [first + (f" Most on one day: {s.most}." if s.most > 1 else "")]
    for c in s.counts:
        if c.low is not None:
            unit = f" {c.field.unit}" if c.field.unit else f" of {c.field.high:g}" if c.field.kind == SCALE else ""
            spread = f"{c.low:g}{unit}" if c.low == c.high else f"{c.low:g} to {c.high:g}{unit}, middle value {c.middle:g}"
            out.append(f"{_label(c.field)} ({c.given} answered): {spread}.")
        elif told := [f"{words} ({n})" for words, n in c.options if n]:
            out.append(f"{_label(c.field)}{f' ({c.given} answered)' if c.field.kind == CHOICE else ''}: {'; '.join(told)}.")
    if s.lengths:
        n, low, middle, high = s.lengths
        out.append(f"How long ({n} with both times): " + (length_words(low) if low == high else f"{length_words(low)} to {length_words(high)}, middle value {length_words(middle)}") + ".")
    return out


def _label(f: Field) -> str:
    return f.short or f.label.rstrip("?")


def for_brief(root: Path, profile: str, today: str) -> dict:
    """What the brief prints of the diaries: per diary with an entry in the last `BRIEF_DAYS` days its name, period and lines,
    and how many saved entries this version can't read."""
    book = load(root, profile)
    first = (date.fromisoformat(today) - timedelta(days=BRIEF_DAYS - 1)).isoformat()
    made = [summary(book, d, first, today) for d in DIARIES]
    return {"rows": [{"label": s.diary.label, "first": s.first, "last": s.last, "lines": said(s)} for s in made if s.entries], "unread": book.unread}


# ---- the form ----------------------------------------------------------------------------------------------------


def _one(form: dict, key: str) -> str:
    """A box's text. The form maps each name to the list of its values."""
    return " ".join(str((form.get(key) or [""])[0]).split())


def _when(form: dict, name: str, label: str, now: datetime, day: str = "", timed: bool = True) -> str | None:
    """`name`'s date and optional time as `at` holds them, or None with neither. A time alone is on `day`."""
    raw, clock = _one(form, f"{name}_date"), _one(form, f"{name}_time") if timed else ""
    if not raw and not clock:
        return None
    raw = normalize_compact_date(raw) if raw else day
    if not raw or not is_iso_day(raw):
        raise UserError(f"the {label} date isn't a real date; pick one from the calendar, or type it as YYYY-MM-DD" if raw else f"pick the {label} date")
    if date.fromisoformat(raw).year < MIN_YEAR:
        raise UserError(f"the {label} date is before {MIN_YEAR}; check the year")
    here = now.astimezone(dates.LOCAL_ZONE)
    if not clock:
        if raw > here.date().isoformat():
            raise UserError(f"{dates.day_words(raw)} hasn't come yet. Check the {label} date")
        return raw
    m = _TIME.fullmatch(clock)
    if m is None:
        raise UserError(f"the {label} time isn't a real time; type it as HH:MM, such as 07:30 or 19:30, or leave it empty")
    at = f"{raw}T{int(m.group(1)):02d}:{m.group(2)}"
    from diagnoser.home_readings import _in_future

    if _in_future(at, now):
        raise UserError(f"{dates.day_words(raw)} at {at[11:]} hasn't come yet. This computer's clock says {here:%H:%M} on "
                        f"{dates.day_words(here.date().isoformat())}. Check the {label} date and time; after noon, 7:30 is 19:30")
    return at


def takes(f: Field, value: str) -> bool:
    """Whether a number or a scale takes this text."""
    return _known(f, value) and not (f.kind == SCALE and "." in value)


def _answer(f: Field, form: dict) -> dict | None:
    """The question's answer as an event holds it, or None when it was left empty."""
    if f.kind == TICKS:
        picked = [str(v) for v in form.get(f"f:{f.key}") or []]
        if any(v not in f.words for v in picked):
            raise UserError(f"pick from the list under {f.label}")
        value: str | list[str] = [k for k in f.words if k in picked]  # in the list's order, once each
        words = ", ".join(f.words[k] for k in value)
    else:
        value = words = _one(form, f"f:{f.key}")
        if value and f.kind == CHOICE:
            if value not in f.words:
                raise UserError(f"pick from the list under {f.label}")
            words = f.words[value]
        elif value and f.kind in (NUMBER, SCALE):
            whole = f.kind == SCALE
            if not takes(f, value):
                raise UserError(f"{f.label}: type a {'whole ' if whole else ''}number from {f.low:g} to {f.high:g}")
            words = f"{value} of {f.high:g}" if whole else f"{value} {f.unit}".strip()
        elif len(value) > TEXT_MAX:
            raise UserError(f"{f.label}: that is longer than {TEXT_MAX} characters")
    return {"k": f.key, "q": f.label, "a": value, "w": words} if value else None


def entry_fields(root: Path, diary: Diary, form: dict, now: datetime | None = None) -> dict:
    """The fields of the event the form makes. Raises a UserError with a reason the page shows."""
    now = now or datetime.now(timezone.utc)
    none = _one(form, "none") == "1"
    if not _one(form, "at_date"):
        raise UserError("pick the date")
    at = _when(form, "at", "start" if diary.span == STRETCH and not none else "entry's", now, timed=not none and diary.span != DAY)
    if none:
        return {"diary": diary.key, "at": at, "none": True}
    until = _when(form, "until", "end", now, day=at[:10]) if diary.span == STRETCH else None
    if until is not None and not _order(at, until):
        raise UserError("the end is before the start. Check both dates and times")
    answers = [a for f in diary.fields if (a := _answer(f, form)) is not None]
    issues._clean(root, {f.short or f.label.lower(): a["a"] for a in answers if (f := diary.by_key[a["k"]]).kind == TEXT})
    return {"diary": diary.key, "at": at, "until": until, "answers": answers}


def as_form(entry: Entry) -> dict:
    """The form filled with the entry, for Correct. An answer this version's questions don't have isn't in it."""
    out = {"at_date": [entry.day], "at_time": [entry.at[11:]], "until_date": [(entry.until or "")[:10]], "until_time": [(entry.until or "")[11:]]}
    for f in entry.diary.fields:
        if (v := entry.value(f.key)) is not None:
            out[f"f:{f.key}"] = v if isinstance(v, list) else [v]
    return out


def _clash(book: Book, entry: Entry, own: str = "") -> None:
    """Refuse a day said to hold nothing and an entry on the same day, and a second entry on a day of a whole-day diary."""
    for e in book.of(entry.diary):
        if e.id == own or not (e.day <= entry.last_day and e.last_day >= entry.day):
            continue
        if entry.none and e.none:
            raise UserError(f"you already said \"{e.diary.nothing}\" for {dates.day_words(e.day)}")
        if entry.none:
            raise UserError(f"there is already an entry that covers {dates.day_words(entry.day)}: {e.when}. Remove it first if it is wrong")
        if e.none:
            raise UserError(f"you said \"{e.diary.nothing}\" for {dates.day_words(e.day)}. Remove that entry first")
        if e.diary.span == DAY:
            raise UserError(f"there is already an entry for {dates.day_words(e.day)}. Press Correct beside it to change it")


def _twice(book: Book, entry: Entry, form: dict, how: str) -> None:
    """Ask before the same entry is on the list twice. The tick carries how many copies were shown, so pressing twice adds one."""
    copies = sum(e.same == entry.same for e in book.entries.values())
    if copies and _one(form, "again") != str(copies):
        raise AlreadySaved(f"the same entry is already on your list: {entry.when}. If this is another one, {how}", copies)


def checked(root: Path, profile: str, diary: Diary, form: dict, ev: dict, now: datetime | None = None,
            how: str = 'press "Check and save", then tick "Save it again"') -> dict:
    """`ev` with the entry the form makes, once it fits what is saved. Raises a UserError with a reason the page shows.
    The caller holds `events.WRITE`."""
    ev = ev | entry_fields(root, diary, form, now)
    book, entry = load(root, profile), _read(ev, (diary,))
    _clash(book, entry)
    _twice(book, entry, form, how)
    return ev


def act(root: Path, profile: str, diary: Diary, form: dict, machine: str) -> tuple[str, str]:
    """Apply one form post, `form` mapping each name to its values. Returns the message's key and the entry's id. Raises a
    UserError with a reason the page shows."""
    from diagnoser.medications import _stamps

    with events.WRITE:
        book, action, entry_id = load(root, profile), _one(form, "action"), _one(form, "entry_id")
        kept = {e.id: e for e in book.of(diary)}
        gone = {e.id: e for e in book.of(diary, removed=True)}
        if action == "save":
            held = _one(form, "held")
            if held and (held not in book.held or book.held[held].diary.key != diary.key):
                raise UserError("that entry from the phone isn't waiting any more; reload the page")
            ev = checked(root, profile, diary, form, events.new(LOGGED, settles=held or None, unread=list(book.held[held].unread) or None if held else None), how='tick "Save it again" below')
            done, entry_id = "diary_saved", ev["id"]
        elif action == "dismiss":
            held = _one(form, "held")
            if held not in book.held or book.held[held].diary.key != diary.key:
                raise UserError("that entry from the phone isn't waiting any more; reload the page")
            ev, done = events.new(DISMISSED, response_id=held), "diary_dismissed"
        elif action == "correct":
            if entry_id not in kept or kept[entry_id].none:
                raise UserError("that entry isn't on this person's list; reload the page")
            ev = events.new(CORRECTED, entry_id=entry_id, **entry_fields(root, diary, form))
            entry = _read(ev, (diary,))
            _clash(book, entry, own=entry_id)
            done = "diary_corrected"
        elif action == "remove":
            if entry_id not in kept:
                raise UserError("that entry isn't on this person's list; reload the page")
            ev, done = events.new(REMOVED, entry_id=entry_id), "diary_removed"
        elif action == "restore":
            if entry_id not in gone:
                raise UserError("that entry wasn't removed; reload the page")
            _clash(book, gone[entry_id])
            _twice(book, gone[entry_id], form, 'press "Bring it back too" under Removed entries')
            ev, done = events.new(RESTORED, entry_id=entry_id), "diary_restored"
        elif action == "link":
            issue_id = _one(form, "issue_id")
            if issue_id and (profile, issue_id) not in issues.load(root, profile).issues:
                raise UserError("that issue isn't on this person's list; reload the page")
            ev, done = events.new(LINKED, diary=diary.key, issue_id=issue_id or None), "diary_linked" if issue_id else "diary_unlinked"
        else:
            raise UserError("unknown action")
        ev["ts"] = _stamps(root, profile, 1, KINDS)[0]
        events.append(root, profile, machine, ev)
    return done, entry_id


def linked(book: Book, issue_id: str) -> Iterator[Diary]:
    """The diaries the person keeps with this issue."""
    return (d for d in DIARIES if book.links.get(d.key) == issue_id)
