"""Home readings typed on the page: a blood pressure, a pulse, a blood glucose and the like, taken by the owner.

Each is an event, written by the Trends page and never by the CLI. The page replays the files itself (`load`), so a
reading shows at once; the charts (vital_signs.py) take them beside the documents' home readings. `rebuild` fills the
`home_readings` table for agents only (`apply`). The kinds, each under `events/<profile>/`:

- `vital_logged`: `sign` (a key of `vital_signs.BY_KEY`), `values` (the numbers as typed, in the sign's order: systolic
  then diastolic for a blood pressure), `unit`, `taken_at` (`YYYY-MM-DDTHH:MM`, the owner's local time), and optionally
  `site` (the arm), `position`, `device` and, for a blood glucose, `context` (when it was taken: one of the sign's `contexts`);
- `vital_removed`: `reading_id` (the reading's event id): the owner's undo. The event file keeps both;
- `vital_restored`: `reading_id`: puts a removed reading back, asking first when the same one was typed again since.

An entry this version can't read (another version may have written it) is counted, never guessed at.

A value is refused only when it can't be a reading. Whether one is medically unusual is never looked at or mentioned. After a blood
pressure is saved for someone who is pregnant, the page says in the owner's words that nothing judges it (`IN_PREGNANCY`): after
every one, whatever the numbers. They are taken as pregnant when an active issue of theirs says so in its title (`_PREGNANT`).

What agents see (owner, 23 Dec 2026): the readings on the list, in `query` (the `home_readings` table) and `context`,
each marked `typed_by` `owner`, the device text through `agent_device`. The table holds no removed reading, and `query`
still leaves the events out, whole (`KINDS`): they would say when a reading was saved, and that one was removed.

A blood glucose is a home meter's. It never becomes a lab result: nothing here writes `lab_results`, so it can't join a lab's
glucose, be judged by a set range or count as a test done, and its `context` "Fasting" is no fasting mark (`set_ranges.py`).
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from diagnoser import dates, events, issues, set_ranges
from diagnoser.dates import is_iso_day, normalize_compact_date
from diagnoser.errors import UserError
from diagnoser.scrub import MASK, Scrubber
from diagnoser.vital_signs import BY_KEY, SIGNS, Sign

LOGGED, REMOVED, RESTORED = KINDS = ("vital_logged", "vital_removed", "vital_restored")
FORM_SIGNS = tuple(s for s in SIGNS if s.typed_units)
ARMS = ("Left arm", "Right arm")
POSITIONS = ("Seated", "Standing", "Lying down")
DEVICE_MAX = 80
MIN_YEAR = 1900

# One row per number, a blood pressure's two halves with ids next to each other, as in `measurements`. `name` says a blood
# glucose's context too, as it says a blood pressure's half: "Blood glucose, fasting".
SCHEMA = """
CREATE TABLE home_readings (
    id INTEGER PRIMARY KEY,
    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),
    name TEXT NOT NULL,
    measured_at TEXT NOT NULL,
    value_raw TEXT NOT NULL,
    value_num REAL NOT NULL,
    unit_raw TEXT NOT NULL,
    site TEXT,
    position TEXT,
    device TEXT,
    typed_by TEXT NOT NULL CHECK (typed_by = 'owner')
);
"""

_WHOLE = re.compile(r"[0-9]{1,3}")
_DECIMAL = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,3})?")
_TAKEN = re.compile(r"(\d{4}-\d{2}-\d{2})T(?:[01]\d|2[0-3]):[0-5]\d", re.ASCII)
_TIME = re.compile(r"([01]?[0-9]|2[0-3]):([0-5][0-9])(?::[0-5][0-9])?")


class AlreadySaved(UserError):
    """The same sign, numbers and time are on the list `copies` times: saved again only when the owner says it is another reading."""

    def __init__(self, text: str, copies: int):
        super().__init__(text)
        self.copies = copies


def _checked(sign: Sign, values: list[str]) -> list[str]:
    """The typed numbers, or a UserError for what can't be a reading of this sign."""
    pair = len(sign.parts) == 2
    whole = pair or sign.unit == "per minute"
    names = [label.lower() for label, _names in sign.parts] if pair else [sign.label.lower()]
    for name, v in zip(names, values, strict=True):
        if not v:
            raise UserError(f"type the {name} number" if pair else f"type the {name}")
        if not (_WHOLE if whole else _DECIMAL).fullmatch(v):
            raise UserError(f"the {name} {'number ' if pair else ''}isn't a plain {'whole ' if whole else ''}number" + ("" if whole else ", such as 98 or 98.6"))
        if float(v) == 0:
            raise UserError(f"the {name} {'number ' if pair else ''}can't be zero")
        if sign.unit == "%" and float(v) > 100:
            raise UserError(f"the {name} can't be over 100 %")
    if pair and int(values[0]) <= int(values[1]):
        raise UserError("the systolic number, the first one, must be above the diastolic one")
    return values


@dataclass
class Reading:
    id: str
    sign: Sign
    values: list[str]
    unit: str
    taken_at: str
    site: str | None = None
    position: str | None = None
    device: str | None = None
    context: str | None = None

    @property
    def value(self) -> str:
        return f"{'/'.join(self.values)} {self.unit}"

    @property
    def when(self) -> str:
        return self.taken_at.replace("T", " ")

    @property
    def details(self) -> str:
        return ", ".join(x for x in (self.site, self.position, self.context, self.device) if x)

    @property
    def same(self) -> tuple:
        """What makes two entries the same reading, typed twice."""
        return self.sign.key, self.unit, self.taken_at, tuple(float(v) for v in self.values)


def _read(ev: dict) -> Reading:
    """The reading a `vital_logged` event holds; a ValueError or a UserError when this version can't read it."""
    sign, values, taken = BY_KEY.get(str(ev.get("sign"))), ev.get("values"), _TAKEN.fullmatch(str(ev.get("taken_at")))
    texts = [ev.get(k) for k in ("site", "position", "device")]
    if (sign not in FORM_SIGNS or ev.get("unit") not in sign.typed_units or taken is None or not is_iso_day(taken.group(1)) or not isinstance(ev.get("id"), str)
            or not isinstance(values, list) or len(values) != len(sign.parts) or not all(isinstance(v, str) for v in values)
            or not all(t is None or isinstance(t, str) for t in texts)):
        raise ValueError("not a reading this version knows")
    context = ev.get("context") or None
    if context is not None and context not in sign.contexts:
        raise ValueError("not a context this version knows")
    return Reading(ev["id"], sign, _checked(sign, values), ev["unit"], taken.group(0), *(t or None for t in texts), context)


@dataclass
class Log:
    readings: dict[str, Reading] = field(default_factory=dict)
    removed: dict[str, Reading] = field(default_factory=dict)
    unread: int = 0  # entries this version can't read

    @property
    def newest_first(self) -> list[Reading]:
        return sorted(self.readings.values(), key=lambda r: r.taken_at, reverse=True)

    @property
    def removed_newest_first(self) -> list[Reading]:
        return sorted(self.removed.values(), key=lambda r: r.taken_at, reverse=True)


def load(root: Path, profile: str) -> Log:
    """The profile's typed readings, from the event files."""
    return replay(ev for _who, ev in events.read(root, KINDS, profile))


def cached(conn: sqlite3.Connection, profile_id: int) -> Log:
    """The profile's typed readings, from the cache's copy of the events."""
    return replay(json.loads(p) for (p,) in conn.execute(
        f"SELECT payload FROM events WHERE profile_id = ? AND kind IN ({', '.join('?' * len(KINDS))}) ORDER BY ts, day, machine, seq, id",
        (profile_id, *KINDS)).fetchall())


def replay(evs: Iterable[dict]) -> Log:
    """The readings that one profile's events leave, in the order given."""
    log = Log()
    for ev in evs:
        if ev["kind"] == LOGGED:
            try:
                reading = _read(ev)
            except (ValueError, UserError):
                log.unread += 1
                continue
            if reading.id not in log.removed:
                log.readings.setdefault(reading.id, reading)
            continue
        source, target = (log.readings, log.removed) if ev["kind"] == REMOVED else (log.removed, log.readings)
        if (reading := source.pop(str(ev.get("reading_id")), None)) is not None:  # else removed on both machines, or a reading not read above
            target[reading.id] = reading
    return log


def rows(log: Log) -> list[dict]:
    """The readings as `measurements` rows for `vital_signs`, a blood pressure as its two halves, as a document's is."""
    out = []
    for r in log.readings.values():
        for (label, _names), v in zip(r.sign.parts, r.values, strict=False):
            out.append({
                "id": None, "doc_id": "", "name": f"{r.sign.label}, {label.lower()}" if label else r.sign.label, "section": None, "site": r.site, "method": r.device,
                "measured_at": r.taken_at, "comparator": None, "value_raw": v, "value_num": float(v), "value_text": None, "unit_raw": r.unit, "ref_low": None,
                "ref_high": None, "setting": "home", "position": r.position, "source_kind": None, "doc_type": None, "doc_date": None, "typed": True,
                "context": r.context, "reading": r.id,
            })
    return out


# ---- what agents read --------------------------------------------------------------------------------------------


def apply(conn: sqlite3.Connection) -> dict[str, int]:
    """Fill `home_readings` from the events in the cache."""
    out = []
    for (pid,) in conn.execute("SELECT profile_id FROM profiles ORDER BY profile_id").fetchall():
        out += [(pid, r["name"] + (f", {r['context'].lower()}" if r["context"] else ""), r["measured_at"], r["value_raw"], r["value_num"], r["unit_raw"], r["site"], r["position"], r["method"], "owner")
                for r in rows(cached(conn, pid))]
    conn.executemany("INSERT INTO home_readings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [(n, *r) for n, r in enumerate(out, 1)])
    return {"home_readings": len(out)}


# What identifies one device rather than its model: a labelled serial number in its usual spellings ("SN12345", "S.N. 4417",
# "serial number is AB 1234", "#12345"), a Bluetooth or network address, or six digits or more in a row or in one word. A
# model name such as "HEM-7156T" has fewer and stays. After a label it errs on masking too much.
_DEVICE_ID = re.compile(
    r"(?<![a-z0-9])(?:(?:serial(?:no|number)?|sno|ser|udi|mac|(?<!model\s)id)(?![a-z])|s[/.]?n(?=[^a-z]|[a-z]{1,4}\d{2}))"  # the label
    r"[\s._:#=,;(-]*(?:(?:no|nr|num|number|code|is)(?![a-z])[\s._:#=,;(-]*){0,3}"  # what joins it to the number
    r"(?:[a-z]{1,4}[\s-])?(?=[^\s,;()]*\d)[^\s,;()]+(?:\s+(?=[^\s,;()]*\d)[^\s,;()]+)*"  # the number, in one group or more
    r"|(?<!model\s)(?<![a-z0-9])(?:no|nr|number)(?![a-z])[\s.:#]*\d{4}[^\s,;()]*"
    r"|#\s*(?=[^\s,;()]*\d)[^\s,;()]{3,}"
    r"|(?<![0-9a-z])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}(?![0-9a-z])"
    r"|(?<![0-9a-z])[0-9a-f]{4}(?:\.[0-9a-f]{4}){2}(?![0-9a-z])"
    r"|(?<![0-9a-z])(?=[a-f]*\d)[0-9a-f]{12}(?![0-9a-z])"
    r"|(?<![^\s,;()])(?=(?:[^\s,;()\d]*\d){6})[^\s,;()]+"
    r"|\d(?:[\s.-]?\d){5,}", re.IGNORECASE)


def agent_device(scrub: Scrubber, text: str) -> str:
    """The typed device text as an agent reads it: names and listed identifiers masked, then a device's own ID."""
    return _DEVICE_ID.sub(MASK, scrub(text))


# ---- the form ----------------------------------------------------------------------------------------------------


def form_sign(key: str | None) -> Sign:
    """The sign the form is open for: blood pressure unless the key names another it takes."""
    sign = BY_KEY.get(key or "")
    return sign if sign in FORM_SIGNS else FORM_SIGNS[0]


def _in_future(taken: str, now: datetime) -> bool:
    """Whether a local time lies after `now` (an aware time). In the hour the clocks go back, 01:50 comes twice and is taken
    as the earlier one, so a reading from just before the change isn't refused just after it."""
    at, here = datetime.fromisoformat(taken), now.astimezone(dates.LOCAL_ZONE)
    if at <= here.replace(tzinfo=None):
        return False
    if at - here.replace(tzinfo=None) > timedelta(days=1):  # no clock change is that long, and Windows can't place a far year
        return True
    return (at.replace(tzinfo=dates.LOCAL_ZONE) if dates.LOCAL_ZONE else at.astimezone()) > now


def _taken_at(form: dict, now: datetime) -> str:
    raw = normalize_compact_date(str(form.get("date") or "").strip())
    if not raw:
        raise UserError("pick the date of the reading")
    if not is_iso_day(raw):
        raise UserError("the date isn't a real date; pick one from the calendar, or type it as YYYY-MM-DD")
    if date.fromisoformat(raw).year < MIN_YEAR:
        raise UserError(f"the date is before {MIN_YEAR}; check the year")
    clock = str(form.get("time") or "").strip()
    if not clock:
        raise UserError("give the time of the reading")
    m = _TIME.fullmatch(clock)
    if m is None:
        raise UserError("the time isn't a real time; type it as HH:MM, such as 07:30 or 19:30")
    taken = f"{raw}T{int(m.group(1)):02d}:{m.group(2)}"
    if _in_future(taken, now):
        here = now.astimezone(dates.LOCAL_ZONE)
        raise UserError(f"{dates.day_words(raw)} at {taken[11:]} hasn't come yet. This computer's clock says {here:%H:%M} on "
                        f"{dates.day_words(here.date().isoformat())}. Check the date and the time; after noon, 7:30 is 19:30")
    return taken


def _choice(form: dict, key: str, choices: tuple[str, ...], label: str) -> str | None:
    v = str(form.get(key) or "").strip()
    if v and v not in choices:
        raise UserError(f"pick the {label} from the list")
    return v or None


IN_PREGNANCY = "Diagnoser doesn't judge blood pressure in pregnancy. Ask your doctor or midwife about this reading."  # the owner's words, 26 Dec 2026
_PREGNANT = re.compile(r"\bpregnan(?:t|cy)\b", re.IGNORECASE)
# The parts of a title that name a pregnancy hoped for, over, ruled out or somebody else's. They are taken out before the title is
# read, so "Pregnant after a lost pregnancy" still counts, and so does any title this doesn't know: the sentence judges nothing.
_AN = r"(?:(?:an?|the|my|another|first|second|third|ectopic)\s+)*"
_NOT_NOW = re.compile(
    r"\b(?:not|non|never|isn't|wasn't)[\s-]+(?:(?:yet|currently|been|an?)\s+)*pregnan\w*|\bno\s+longer\s+pregnant"
    r"|\bno\s+(?:current\s+)?pregnancy\b(?!\s+\w)"
    r"|\b(?:hop\w+|plan\w*|try|tries|trying|want\w*|wish\w*|unable|trouble|difficulty|problems?|can't)\s+(?:to\s+)?(?:get|getting|be|become|becoming|fall|falling)\s+pregnant"
    rf"|\b(?:hop\w+|try|trying|wish\w*)\s+for\s+{_AN}pregnancy|\bplanning\s+(?:for\s+)?{_AN}pregnancy\b(?!\s+\w)"
    rf"|\b(?:history\s+of|past|previous|prior|former|lost|terminated|failed|ectopic|miscarriage\s+of|termination\s+of|prevent\w*|avoid\w*)[\s-]+"
    rf"{_AN}pregnanc(?:y|ies)|\b(?:since|after)\s+(?:my\s+|the\s+)?last\s+pregnancy"
    r"|\bpregnancy\s+test\b(?=.*negative)(?!.*positive)|\bnegative\s+pregnancy\s+test"
    r"|\bpregnancy(?:\s+(?:loss(?!\s+of)|lost|terminated|prevention)|,?\s+ended(?!\s+up))|\bwas\s+pregnant"
    r"|\b(?:wife|partner|girlfriend|daughter|sister|mother|friend)(?:'s|\s+is|\s+was)?\s+pregnan\w*", re.IGNORECASE)


def in_pregnancy(root: Path, profile: str, reading: Reading) -> bool:
    """Whether the reading is a blood pressure of someone with an active issue that says they are pregnant, or taken on a day a
    pregnancy period on Set ranges may cover (one of the three pregnant states; "Recently gave birth" and "Not sure" don't count).
    An issue's onset isn't looked at: it can be the day a sickness in the pregnancy began."""
    if reading.sign.key != "blood-pressure":
        return False
    if any(i["status"] == "active" and _PREGNANT.search(_NOT_NOW.sub(" ", i["title"].replace("\u2019", "'")))
           for i in issues.load(root, profile).issues.values()):
        return True
    return set_ranges.may_be_pregnant(set_ranges.decisions_now(root, profile).periods.values(), reading.taken_at)


def reading_event(root: Path, form: dict, now: datetime | None = None) -> dict:
    """The `vital_logged` event the form makes; `now` is an aware time. Raises a UserError with a reason the page shows."""
    sign = BY_KEY.get(str(form.get("sign") or ""))
    if sign not in FORM_SIGNS:
        raise UserError("pick what you measured from the list")
    keys = ("systolic", "diastolic") if len(sign.parts) == 2 else ("value",)
    values = _checked(sign, [str(form.get(k) or "").strip() for k in keys])
    unit = _choice(form, "unit", sign.typed_units, "unit") or (sign.typed_units[0] if len(sign.typed_units) == 1 else None)
    if unit is None:
        raise UserError(f"pick the unit of the {sign.label.lower()}")
    taken = _taken_at(form, now or datetime.now(timezone.utc))
    site, position = (_choice(form, "site", ARMS, "arm"), _choice(form, "position", POSITIONS, "position")) if sign.on_arm else (None, None)
    context = _choice(form, "context", sign.contexts, "meal or bedtime") if sign.contexts else None
    device = issues._form_text(form, "device", DEVICE_MAX)
    issues._clean(root, {"device": device})
    return events.new(LOGGED, sign=sign.key, values=values, unit=unit, taken_at=taken, site=site, position=position, device=device, context=context)


def _ask_again(log: Log, reading: Reading, form: dict, how: str) -> None:
    """Raise AlreadySaved when the same reading is on the list, unless the owner ticked that it is another one.

    The tick carries how many copies the owner was shown, so pressing the button twice on it still adds one."""
    copies = sum(r.same == reading.same for r in log.readings.values())
    if copies and str(form.get("again") or "") != str(copies):
        raise AlreadySaved(f"this reading is already on your list: {reading.sign.label} {reading.value}, {dates.day_words(reading.when)}. If it is another reading, {how}", copies)


def act(root: Path, profile: str, form: dict, machine: str) -> tuple[str, str]:
    """Apply one form post; returns the message key and the reading's id. Raises a UserError with a reason the page shows."""
    from diagnoser.medications import _stamps

    log, action = load(root, profile), form.get("action")
    if action == "save":
        ev = reading_event(root, form)
        _ask_again(log, _read(ev), form, 'tick "Save it again" below')
        done, reading_id = "reading_saved", ev["id"]
    elif action in ("remove", "restore"):
        reading_id = str(form.get("reading_id") or "")
        if reading_id not in (log.readings if action == "remove" else log.removed):
            raise UserError("that reading isn't on this person's list; reload the page" if action == "remove" else "that reading wasn't removed; reload the page")
        if action == "restore":
            _ask_again(log, log.removed[reading_id], form, 'press "Bring it back too" under Removed readings')
        ev = events.new(REMOVED if action == "remove" else RESTORED, reading_id=reading_id)
        done = "reading_removed" if action == "remove" else "reading_restored"
    else:
        raise UserError("unknown action")
    ev["ts"] = _stamps(root, profile, 1, KINDS)[0]
    events.append(root, profile, machine, ev)
    return done, reading_id
