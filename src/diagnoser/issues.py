"""Chronic issues and their check-ins (PLAN §5.1 `issues`, `issue_checkins`; §6 M2b).

An issue and every check-in against it are events, typed by the owner on the
Issues page or sent from the phone Form (`phone.py` writes `issue_reported` and
`checkin_logged`), never through the CLI. `rebuild` replays them, in time
order, into these tables; the page replays the event files itself, so an entry
shows at once, before the next `rebuild`.

- **`issues`** `(issue_id, profile_id, title, body_site, onset, status, notes, source)`.
  The id is chosen when the issue is reported (`is-<hex>`), so it is the same on
  every rebuild and on both machines. A phone report carries no id; its id is
  its event's (`ev-<hex>` becomes `is-<hex>`). `status` is `active` or `closed`.
  `onset` is `YYYY-MM-DD`, `YYYY-MM` or `YYYY`, so its shape is its precision;
  a phone answer of another shape leaves it unknown (the event keeps the text).
- **`issue_checkins`** `(id, profile_id, issue_id, ts, severity_0_10, character, stiffness_min,
  triggers, relief, function_note, treatment, notes, source, event_id)`, ordered
  by time. `stiffness_min` holds the stiffness only when it is a number of
  minutes; any other phone answer leaves it empty (the event keeps the text).
- **`issue_history`** `(id, profile_id, issue_id, ts, change, reason, source)`: the issue's
  own timeline: reported, updated, closed, reopened.

An issue is known by `(profile_id, issue_id)`: an event under one profile never
reaches, renames, closes or acknowledges anything of the other profile's, even
when it carries the same id or key.
- **`red_flag_hits`**: what `redflags.RULES` found, with the acknowledgement
  (see `redflags.py`; the rule list is the owner's and empty until supplied).

The event kinds, each under `events/<profile>/`:

- `issue_reported`: `issue_id`, `issue` (the title), `body_site`, `onset`, `notes`;
- `issue_updated`: `issue_id`, and any of `issue`, `body_site`, `onset`, `notes`;
  a key that is present sets that field, an empty value clears it (a title can't be cleared);
- `issue_closed`, `issue_reopened`: `issue_id`, `reason`;
- `checkin_logged`: `issue_id`, or `issue` (a title, as the phone names it), then
  `severity` (0-10), `character`, `stiffness`, `triggers`, `helped`, `function_note`,
  `treatment`, `notes`;
- `checkin_retracted`: `checkin_id` (the check-in's event id): the owner's Undo. The
  check-in leaves the tables and its red-flag hits go with it; the event file keeps both;
- `checkin_restored`: `checkin_id`: undoes a `checkin_retracted`, putting the check-in and its hits back;
- `red_flag_acknowledged`: `key`.

A phone event carries `via: "phone"`; the rest come from the page. A title is
unique within a profile, counting every title an issue has had, so a check-in
that names an issue by an old title still finds it. A check-in naming no issue
waits: when an issue with that title is reported (or renamed to it) later, the
check-in attaches to it then; until then the page lists it as unmatched. A phone
check-in with no issue given is listed too, with what it says, and no title ever
claims it: which issue it belongs to is the owner's to say. The red-flag rules
run on a check-in that waits too (see `redflags.py`).

An event that doesn't fit the replay (an unknown issue, closing a closed issue,
a title already used, a severity outside 0-10) is skipped and counted, never
guessed at; the page refuses such an entry before it is written.

Nothing here words or interprets a check-in: severity is the number given,
and the other fields are the owner's own text. Which words describe a symptom
is the owner's (medical), so `character` and the rest are free text, not lists.
"""

from __future__ import annotations

import copy
import json
import re
import secrets
import sqlite3
from datetime import date
from pathlib import Path

from diagnoser import checkin_form, events, redflags, regimen
from diagnoser.dates import normalize_compact_date, resolve_date_form
from diagnoser.errors import UserError
from diagnoser.scrub import Scrubber

STATUSES = ("active", "closed")
SOURCES = ("page", "phone")
CHANGES = ("reported", "updated", "closed", "reopened")
REPORTED, UPDATED, CLOSED, REOPENED, CHECKIN, CHECKIN_ATTACHED, CHECKIN_RETRACTED = (
    "issue_reported", "issue_updated", "issue_closed", "issue_reopened", "checkin_logged", "checkin_attached", "checkin_retracted",
)
CHECKIN_RESTORED = "checkin_restored"
ISSUE_KINDS = (REPORTED, UPDATED, CLOSED, REOPENED, CHECKIN, CHECKIN_ATTACHED, CHECKIN_RETRACTED, CHECKIN_RESTORED)
# Everything the replay reads: the issues, the medication log (the red flags' context and triggers), the acknowledgements.
REPLAY_KINDS = (*ISSUE_KINDS, *regimen.EVENT_KINDS, redflags.ACK)
REGIMEN_TRIGGERS = (regimen.STARTED, regimen.CHANGED, regimen.STOPPED)
COUNTS = ("issues", "issue_checkins", "issue_checkins_unmatched", "issue_events_skipped", "red_flag_hits")

_ISSUE_ID = re.compile(r"is-[0-9a-f]{8,32}")
_EVENT_ID = re.compile(r"ev-([0-9a-f]{8,32})")
_SHAPES = (("day", re.compile(r"\d{4}-\d{2}-\d{2}")), ("month", re.compile(r"\d{4}-\d{2}")), ("year", re.compile(r"\d{4}")))
TEXT_MAX = 200
NOTE_MAX = 1000
SEVERITY = (0, 10)
TIMELINE_SHOWN = 20
BACKDATE_DAYS = 31  # how far back the page lets a check-in be dated

SCHEMA = f"""
CREATE TABLE issues (
    issue_id TEXT NOT NULL,
    profile_id INTEGER REFERENCES profiles(profile_id),
    title TEXT NOT NULL,
    body_site TEXT,
    onset TEXT,
    status TEXT NOT NULL CHECK (status IN ({", ".join(f"'{s}'" for s in STATUSES)})),
    notes TEXT,
    source TEXT NOT NULL CHECK (source IN ({", ".join(f"'{s}'" for s in SOURCES)})),
    PRIMARY KEY (profile_id, issue_id)
);
CREATE TABLE issue_checkins (
    id INTEGER PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    issue_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    severity_0_10 INTEGER,
    character TEXT,
    stiffness_min INTEGER,
    triggers TEXT,
    relief TEXT,
    function_note TEXT,
    treatment TEXT,
    notes TEXT,
    source TEXT NOT NULL CHECK (source IN ({", ".join(f"'{s}'" for s in SOURCES)})),
    event_id TEXT,
    local_date TEXT
);
CREATE TABLE issue_history (
    id INTEGER PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    issue_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    change TEXT NOT NULL CHECK (change IN ({", ".join(f"'{c}'" for c in CHANGES)})),
    reason TEXT,
    source TEXT NOT NULL CHECK (source IN ({", ".join(f"'{s}'" for s in SOURCES)}))
);
CREATE TABLE red_flag_hits (
    id INTEGER PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    issue_id TEXT,
    rule_id TEXT NOT NULL,
    trigger TEXT NOT NULL CHECK (trigger IN ({", ".join(f"'{t}'" for t in redflags.TRIGGERS)})),
    event_id TEXT,
    ts TEXT,
    key TEXT NOT NULL,
    acknowledged_at TEXT
);
"""


class Skip(ValueError):
    """An event that doesn't fit the replay; its message never holds a value."""


def _text(ev: dict, key: str, cap: int = TEXT_MAX) -> str | None:
    v = ev.get(key)
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        v = str(v)
    if not isinstance(v, str):
        raise Skip(f"`{key}` isn't text")
    return " ".join(v.split())[:cap] or None


def onset_shape(value: str | None) -> str | None:
    """The precision of a typed onset (`day`, `month`, `year`), or None when it has none of those shapes or isn't a real date."""
    v = (value or "").strip()
    for precision, shape in _SHAPES:
        if shape.fullmatch(v):
            try:
                regimen.check_date(v, precision)
            except regimen.Skip:
                return None
            return precision
    return None


def _onset(ev: dict) -> str | None:
    v = _text(ev, "onset")
    return v if v and onset_shape(v) else None


def _local_date(ev: dict) -> str | None:
    v = _text(ev, "local_date")
    return v if v and onset_shape(v) == "day" else None


def day_of(row: dict) -> str:
    """The day a check-in is about (its `local_date`, which may be back-dated), else the UTC day it was logged.

    Check-ins and the timeline sort by this day first and by `ts` second, so a back-dated check-in takes its
    place in the history instead of reading as the newest (owner, 8 Dec 2026)."""
    return row.get("local_date") or str(row.get("ts") or "")[:10]


def _number(ev: dict, key: str, bounds: tuple[float, float] | None = None, lenient: bool = False):
    """A non-negative number from the event, or None. Not a number, or out of range, is a Skip; None when `lenient`."""
    v = ev.get(key)
    if v is None or v == "":
        return None
    try:
        if isinstance(v, bool):
            raise ValueError
        n = float(v)
        if n != n or n in (float("inf"), float("-inf")) or n < 0 or (bounds and not bounds[0] <= n <= bounds[1]):
            raise ValueError
    except (TypeError, ValueError):
        if lenient:
            return None
        raise Skip(f"`{key}` isn't a number in range") from None
    return int(n) if n.is_integer() else n


def _source(ev: dict) -> str:
    return "phone" if ev.get("via") == "phone" else "page"


def _fold(title: str) -> str:
    return title.casefold()


# ---- the replay -----------------------------------------------------------------------


class Book:
    """The issues so far, replayed from events in time order. The page uses it to check an entry before writing it."""

    def __init__(self, rules: tuple[redflags.Rule, ...] | None = None) -> None:
        # Keyed by (profile, id): an event under one profile never reaches, or takes the id of, another profile's issue.
        self.issues: dict[tuple[object, str], dict] = {}
        self.titles: dict[tuple[object, str], str] = {}  # (profile, casefolded title, current or earlier) -> issue_id
        self.checkins: list[dict] = []
        self.history: list[dict] = []
        self.pending: dict[tuple[object, str], list[dict]] = {}  # check-ins naming no issue yet, by (profile, title)
        self.regimen = regimen.Log()
        self.hits: list[dict] = []
        self.acks: dict[tuple[object, str], str | None] = {}  # (profile, hit key) -> when acknowledged
        self.skipped = 0
        # (profile, check-in id) -> (the check-in, its pending key or None when attached, its hits): what Undo took out
        self.retracted: dict[tuple[object, str], tuple[dict, tuple[object, str] | None, list[dict]]] = {}
        self.rules = rules
        self._pos = 0

    # -- applying events

    def apply(self, profile, ev: dict) -> None:
        """Apply one event, or count it skipped (the medication log counts its own)."""
        self._pos += 1
        kind = ev.get("kind")
        if kind in regimen.EVENT_KINDS:
            before = self.regimen.skipped
            self.regimen.apply(profile, ev)
            if kind in REGIMEN_TRIGGERS and self.regimen.skipped == before:
                self._regimen_flags(profile, ev)
            return
        if kind == redflags.ACK:
            k = ev.get("key")
            if isinstance(k, str) and k:
                self.acks.setdefault((profile, k), ev.get("ts"))
            else:
                self.skipped += 1
            return
        try:
            self._apply(profile, ev)
        except Skip:
            self.skipped += 1

    def check(self, profile, ev: dict) -> None:
        """Raise Skip if an issue event wouldn't apply; changes nothing. (`act` checks an acknowledgement's key itself.)"""
        if ev.get("kind") in ISSUE_KINDS:
            copy.deepcopy(self)._apply(profile, ev)
        elif ev.get("kind") != redflags.ACK:
            raise Skip("not an issue event")

    def _issue(self, profile, ev: dict) -> dict:
        issue = self.issues.get((profile, str(ev.get("issue_id", ""))))
        if issue is None:
            raise Skip("the issue isn't on this profile's list")
        return issue

    def _title_free(self, profile, title: str, issue_id: str | None = None) -> None:
        owner = self.titles.get((profile, _fold(title)))
        if owner is not None and owner != issue_id:
            raise Skip("an issue with that title is already on this profile's list")

    def _note(self, issue: dict, ev: dict, change: str, reason: str | None = None) -> None:
        self.history.append({"profile": issue["profile"], "issue_id": issue["issue_id"], "ts": str(ev.get("ts") or ""), "change": change,
                             "reason": reason, "source": _source(ev), "pos": self._pos})

    def _apply(self, profile, ev: dict) -> None:
        kind = ev.get("kind")
        if kind == REPORTED:
            issue_id = ev.get("issue_id")
            if issue_id is None and ev.get("via") == "phone":  # the phone's report has no id of its own: it takes its event's
                m = _EVENT_ID.fullmatch(str(ev.get("id", "")))
                issue_id = f"is-{m.group(1)}" if m else None
            issue_id = str(issue_id or "")
            if not _ISSUE_ID.fullmatch(issue_id) or (profile, issue_id) in self.issues:
                raise Skip("the issue id is malformed or already used")
            title = _text(ev, "issue")
            if not title:
                raise Skip("the issue has no title")
            self._title_free(profile, title)
            issue = {"issue_id": issue_id, "profile": profile, "title": title, "body_site": _text(ev, "body_site"),
                     "onset": _onset(ev), "status": "active", "notes": _text(ev, "notes", NOTE_MAX), "source": _source(ev)}
            self.issues[(profile, issue_id)] = issue
            self.titles[(profile, _fold(title))] = issue_id
            self._note(issue, ev, "reported")
            self._claim(profile, title, issue)
        elif kind == UPDATED:
            issue = self._issue(profile, ev)
            new = dict(issue)
            if "issue" in ev:
                title = _text(ev, "issue")
                if not title:
                    raise Skip("an issue's title can't be cleared")
                self._title_free(profile, title, issue["issue_id"])
                new["title"] = title
            for k in ("body_site",):
                if k in ev:
                    new[k] = _text(ev, k)
            if "notes" in ev:
                new["notes"] = _text(ev, "notes", NOTE_MAX)
            if "onset" in ev:
                if _text(ev, "onset") and not _onset(ev):
                    raise Skip("the onset isn't YYYY-MM-DD, YYYY-MM or YYYY")
                new["onset"] = _onset(ev)
            issue.update(new)
            self.titles[(profile, _fold(issue["title"]))] = issue["issue_id"]
            self._note(issue, ev, "updated")
            self._claim(profile, issue["title"], issue)
        elif kind in (CLOSED, REOPENED):
            issue = self._issue(profile, ev)
            want = "active" if kind == CLOSED else "closed"
            if issue["status"] != want:
                raise Skip("the issue is already closed" if kind == CLOSED else "the issue isn't closed")
            issue["status"] = "closed" if kind == CLOSED else "active"
            self._note(issue, ev, "closed" if kind == CLOSED else "reopened", _text(ev, "reason"))
        elif kind == CHECKIN:
            if ev.get("issue_id") is not None:
                issue, name = self._issue(profile, ev), None
            else:
                name = _text(ev, "issue")
                if not name and _source(ev) != "phone":
                    raise Skip("the check-in names no issue")
                found = self.titles.get((profile, _fold(name))) if name else None
                issue = self.issues[(profile, found)] if found else None
            c = {
                "issue_id": None, "name": name, "ts": str(ev.get("ts") or ""),
                "local_date": _local_date(ev),
                "severity_0_10": _number(ev, "severity", SEVERITY), "character": _text(ev, "character"),
                "stiffness_min": _number(ev, "stiffness", lenient=True), "triggers": _text(ev, "triggers"),
                "relief": _text(ev, "helped"), "function_note": _text(ev, "function_note"), "treatment": _text(ev, "treatment"),
                "notes": _text(ev, "notes", NOTE_MAX), "source": _source(ev), "event_id": ev.get("id"), "pos": self._pos,
            }
            if issue is not None:
                self._attach(profile, c, issue)
            else:
                self.pending.setdefault((profile, _fold(name or "")), []).append(c)  # no title folds to ""
                self._checkin_flags(profile, c, None)
        elif kind == CHECKIN_ATTACHED:
            issue = self._issue(profile, ev)
            checkin_id = str(ev.get("checkin_id") or "").strip()
            found: tuple[tuple[object, str], dict] | None = None
            if checkin_id:
                for k, cs in self.pending.items():
                    if k[0] != profile:
                        continue
                    for c in cs:
                        if c.get("event_id") == checkin_id:
                            found = (k, c)
                            break
                    if found:
                        break
            if found is None:
                raise Skip("that check-in isn't waiting for an issue")
            key_bucket, c = found
            self.pending[key_bucket].remove(c)
            if not self.pending[key_bucket]:
                del self.pending[key_bucket]
            before = len(self.hits)
            self._attach(profile, c, issue)
            self._dedup_claimed_hits(profile, c, {h["rule_id"] for h in self.hits[before:]})
        elif kind == CHECKIN_RETRACTED:
            checkin_id = str(ev.get("checkin_id") or "").strip()
            c = self.find_checkin(profile, checkin_id) if checkin_id else None
            if c is None:
                raise Skip("that check-in isn't on this profile's list")
            where = None
            if c in self.checkins:
                self.checkins.remove(c)
            for k, cs in list(self.pending.items()):
                if c in cs:
                    where = k
                    cs.remove(c)
                    if not cs:
                        del self.pending[k]
            mine = [h for h in self.hits if h["profile"] == profile and h["trigger"] == "checkin" and h["event_id"] == checkin_id]
            self.hits = [h for h in self.hits if h not in mine]
            self.retracted[(profile, checkin_id)] = (c, where, mine)
        elif kind == CHECKIN_RESTORED:
            checkin_id = str(ev.get("checkin_id") or "").strip()
            taken = self.retracted.pop((profile, checkin_id), None)
            if taken is None:
                raise Skip("that check-in wasn't removed")
            c, where, hits = taken
            self.hits.extend(hits)
            # A waiting check-in whose title an issue took while it was removed joins that issue now.
            found = self.titles.get(where) if where is not None and where[1] else None
            if where is None:
                self.checkins.append(c)
            elif found and (profile, found) in self.issues:
                before = len(self.hits)
                self._attach(profile, c, self.issues[(profile, found)])
                self._dedup_claimed_hits(profile, c, {h["rule_id"] for h in self.hits[before:]})
            else:
                self.pending.setdefault(where, []).append(c)
        else:
            raise Skip("not an issue event")

    def find_checkin(self, profile, checkin_id: str) -> dict | None:
        """A check-in of this profile, attached or waiting, by its event id."""
        for c in self.checkins:
            if c.get("profile") == profile and c.get("event_id") == checkin_id:
                return c
        for (p, _title), cs in self.pending.items():
            if p == profile:
                for c in cs:
                    if c.get("event_id") == checkin_id:
                        return c
        return None

    def _dedup_claimed_hits(self, profile, c: dict, moved: set[str]) -> None:
        """Drop open no-issue red-flag hits that were just re-raised on the claiming issue."""
        if not moved:
            return
        cid = c.get("event_id") or ""
        self.hits = [
            h for h in self.hits
            if not (
                h["issue_id"] is None and h["profile"] == profile and h["trigger"] == "checkin"
                and h["rule_id"] in moved
                and (h["event_id"] or "") == cid
                and (cid or h["ts"] == c["ts"])
            )
        ]

    def _claim(self, profile, title: str, issue: dict) -> None:
        """Attach the check-ins that named this title before an issue had it."""
        for c in self.pending.pop((profile, _fold(title)), []):
            before = len(self.hits)
            self._attach(profile, c, issue)
            self._dedup_claimed_hits(profile, c, {h["rule_id"] for h in self.hits[before:]})

    def _attach(self, profile, c: dict, issue: dict) -> None:
        """Attach a check-in and run the rules on it, against the log as it stands now; a hit carries the check-in's own ts."""
        c["issue_id"], c["profile"] = issue["issue_id"], profile
        self.checkins.append(c)
        self._checkin_flags(profile, c, issue)

    def _checkin_flags(self, profile, c: dict, issue: dict | None) -> None:
        ctx = {"profile": profile, "issue": dict(issue) if issue else None, "checkin": dict(c), "regimen": self.regimen}
        for rule in redflags.evaluate("checkin", ctx, self.rules):
            self._hit(profile, rule, "checkin", c["event_id"], c["ts"], issue["issue_id"] if issue else None)

    def _regimen_flags(self, profile, ev: dict) -> None:
        for issue_id in sorted(i for p, i in self.issues if p == profile):
            issue = self.issues[(profile, issue_id)]
            if issue["status"] != "active":
                continue
            ctx = {"profile": profile, "issue": dict(issue), "event": dict(ev), "regimen": self.regimen}
            for rule in redflags.evaluate("regimen", ctx, self.rules):
                self._hit(profile, rule, "regimen", ev.get("id"), str(ev.get("ts") or ""), issue_id)

    def _hit(self, profile, rule: redflags.Rule, trigger: str, event_id, ts: str, issue_id: str | None) -> None:
        self.hits.append({"profile": profile, "issue_id": issue_id, "rule_id": rule.rule_id, "trigger": trigger,
                          "event_id": event_id, "ts": ts, "key": redflags.key(rule.rule_id, str(event_id or ""), issue_id)})

    # -- reading

    @property
    def unmatched(self) -> list[dict]:
        return [c for _k, cs in sorted(self.pending.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])) for c in cs]

    def ordered_checkins(self) -> list[dict]:
        return sorted(self.checkins, key=lambda c: (day_of(c), c["ts"], c["pos"]))

    def open_hits(self, profile=None) -> list[dict]:
        return [h for h in self.hits if (h["profile"], h["key"]) not in self.acks and (profile is None or h["profile"] == profile)]

    def acknowledged(self, hit: dict) -> str | None:
        """When this hit was acknowledged, by an acknowledgement under its own profile; None if it wasn't."""
        return self.acks.get((hit["profile"], hit["key"]))


def replay(evs: list[tuple[object, dict]], rules: tuple[redflags.Rule, ...] | None = None) -> Book:
    """Replay (profile, event) pairs, already in time order."""
    book = Book(rules)
    for profile, ev in evs:
        if ev.get("kind") in REPLAY_KINDS:
            book.apply(profile, ev)
    return book


# ---- rebuild --------------------------------------------------------------------------


_CHECKIN_COLS = (
    "profile", "issue_id", "ts", "severity_0_10", "character", "stiffness_min", "triggers", "relief", "function_note", "treatment",
    "notes", "source", "event_id", "local_date",
)


def apply(conn: sqlite3.Connection) -> dict[str, int]:
    """Fill the issue tables from the events in the cache."""
    rows = conn.execute(
        f"SELECT profile_id, payload FROM events WHERE kind IN ({', '.join('?' * len(REPLAY_KINDS))}) ORDER BY ts, day, machine, seq, id",
        REPLAY_KINDS,
    ).fetchall()
    book = replay([(pid, json.loads(payload)) for pid, payload in rows])
    for (profile, issue_id), i in sorted(book.issues.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])):
        conn.execute("INSERT INTO issues VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (issue_id, profile, i["title"], i["body_site"], i["onset"], i["status"], i["notes"], i["source"]))
    checkins = book.ordered_checkins()
    cols = ", ".join("profile_id" if k == "profile" else k for k in _CHECKIN_COLS)
    for n, c in enumerate(checkins, 1):
        conn.execute(
            f"INSERT INTO issue_checkins (id, {cols}) VALUES ({', '.join('?' * (len(_CHECKIN_COLS) + 1))})",
            (n, *(c[k] for k in _CHECKIN_COLS)),
        )
    for n, h in enumerate(book.history, 1):
        conn.execute("INSERT INTO issue_history VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (n, h["profile"], h["issue_id"], h["ts"], h["change"], h["reason"], h["source"]))
    for n, h in enumerate(book.hits, 1):
        conn.execute(
            "INSERT INTO red_flag_hits VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (n, h["profile"], h["issue_id"], h["rule_id"], h["trigger"], h["event_id"], h["ts"], h["key"], book.acknowledged(h)),
        )
    return {"issues": len(book.issues), "issue_checkins": len(checkins), "issue_checkins_unmatched": len(book.unmatched),
            "issue_events_skipped": book.skipped, "red_flag_hits": len(book.hits)}


# ---- the page (owner-only, PLAN §4.5) ------------------------------------------------


def load(root: Path, profile: str) -> Book:
    return replay(events.read(root, REPLAY_KINDS, profile))


def _form_text(form: dict, key: str, cap: int = TEXT_MAX, required: str | None = None) -> str | None:
    v = " ".join(str(form.get(key) or "").split())
    if len(v) > cap:
        raise UserError(f"the {key.replace('_', ' ')} is longer than {cap} characters")
    if not v and required:
        raise UserError(required)
    return v or None


def _clean(root: Path, fields: dict[str, str | None]) -> None:
    """Refuse free text that holds a known identifier, or the shape of one (PLAN §4.2: owner-typed text)."""
    scrub = Scrubber.from_identities(root / "private" / "identities.json")
    for name, value in fields.items():
        if value:
            left = scrub.survivors(value, free_text=True)
            if left:
                raise UserError(f"an identifier is in the {name.replace('_', ' ')} ({', '.join(left)}); remove it, then save")


def _form_onset(form: dict) -> str | None:
    raw = resolve_date_form(form, "onset")
    if not raw:
        return None
    v = normalize_compact_date(raw) or ""
    if not onset_shape(v):
        raise UserError("type the onset as YYYY-MM-DD, YYYY-MM or YYYY")
    return v


def _form_int(form: dict, key: str, label: str, bounds: tuple[int, int] | None = None) -> int | None:
    v = (form.get(key) or "").strip()
    if not v:
        return None
    if not re.fullmatch(r"\d{1,5}", v) or (bounds and not bounds[0] <= int(v) <= bounds[1]):
        raise UserError(f"the {label} isn't a whole number" + (f" from {bounds[0]} to {bounds[1]}" if bounds else ""))
    return int(v)


def _checkin_day(form: dict, today: date | None = None) -> str:
    """The day a check-in is about: today, or a day the owner picked within the last `BACKDATE_DAYS`."""
    today = today or date.today()
    raw = normalize_compact_date(str(form.get("checkin_date") or "").strip()) or ""
    if not raw:
        return today.isoformat()
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        raise UserError("the check-in date isn't a real date; pick one, or leave it for today") from None
    if day > today:
        raise UserError("the check-in date is in the future")
    if (today - day).days > BACKDATE_DAYS:
        raise UserError(f"a check-in can be dated at most {BACKDATE_DAYS} days back")
    return day.isoformat()


def _write(root: Path, book: Book, profile: str, machine: str, out: list[dict], ev: dict) -> None:
    from diagnoser.medications import _stamps

    try:
        book.check(profile, ev)
    except Skip as exc:
        raise UserError(str(exc)) from None
    ev["ts"] = _stamps(root, profile, 1, REPLAY_KINDS)[0]
    events.append(root, profile, machine, ev)
    out.append(ev)


def act(root: Path, profile: str, form: dict, machine: str, written: list[dict] | None = None) -> str:
    """Apply one form post; returns the message key, and puts the event written in `written`. Raises UserError with a reason the page shows."""
    out: list[dict] = written if written is not None else []
    book = load(root, profile)
    action = form.get("action")
    if action == "create":
        fields = {"title": _form_text(form, "title", required="give the issue a title"), "body_site": _form_text(form, "body_site"),
                  "notes": _form_text(form, "notes", NOTE_MAX)}
        onset = _form_onset(form)
        _clean(root, fields)
        ev = events.new(REPORTED, issue_id=f"is-{secrets.token_hex(8)}", issue=fields["title"], body_site=fields["body_site"],
                        onset=onset, notes=fields["notes"])
        _write(root, book, profile, machine, out, ev)
        return "issue_created"
    if action == "remove_checkin":
        checkin_id = str(form.get("checkin_id") or "").strip()
        if not checkin_id or book.find_checkin(profile, checkin_id) is None:
            raise UserError("that check-in isn't on this profile's list; reload the page")
        _write(root, book, profile, machine, out, events.new(CHECKIN_RETRACTED, checkin_id=checkin_id))
        return "checkin_removed"
    if action == "restore_checkin":
        checkin_id = str(form.get("checkin_id") or "").strip()
        if (profile, checkin_id) not in book.retracted:
            raise UserError("that check-in wasn't removed; reload the page")
        _write(root, book, profile, machine, out, events.new(CHECKIN_RESTORED, checkin_id=checkin_id))
        return "checkin_restored"
    if action == "ack":
        k = str(form.get("key") or "")
        if k not in {h["key"] for h in book.open_hits(profile)}:
            raise UserError("that red flag isn't open on this profile; reload the page")
        _write(root, book, profile, machine, out, events.new(redflags.ACK, key=k))
        return "flag_acknowledged"
    issue_id = str(form.get("issue_id") or "")
    issue = book.issues.get((profile, issue_id))
    if issue is None:
        raise UserError("that issue isn't on this profile's list"
                        if action in ("update", "close", "reopen", "checkin", "attach_checkin", "add_papers", "remove_paper") else "unknown action")
    if action == "add_papers":  # the PubMed IDs of papers the owner gave for a differential (literature.py)
        from diagnoser import literature

        return "papers_added" if literature.add_papers(root, profile, issue_id, form.get("pmids"), machine) else "unchanged"
    if action == "remove_paper":
        from diagnoser import literature

        literature.remove_paper(root, profile, issue_id, str(form.get("pmid") or "").strip(), machine)
        return "paper_removed"
    if action == "update":
        fields = {"title": _form_text(form, "title", required="an issue needs a title"), "body_site": _form_text(form, "body_site"),
                  "notes": _form_text(form, "notes", NOTE_MAX)}
        onset = _form_onset(form)
        _clean(root, fields)
        new = {"issue": fields["title"], "body_site": fields["body_site"], "onset": onset, "notes": fields["notes"]}
        old = {"issue": issue["title"], "body_site": issue["body_site"], "onset": issue["onset"], "notes": issue["notes"]}
        changed = {k: (v or "") for k, v in new.items() if v != old[k]}
        if not changed:
            return "unchanged"
        _write(root, book, profile, machine, out, events.new(UPDATED, issue_id=issue_id, **changed))
        return "issue_updated"
    if action in ("close", "reopen"):
        reason = _form_text(form, "reason")
        _clean(root, {"reason": reason})
        _write(root, book, profile, machine, out, events.new(CLOSED if action == "close" else REOPENED, issue_id=issue_id, reason=reason))
        return "issue_closed" if action == "close" else "issue_reopened"
    if action == "checkin":
        fields = {k: _form_text(form, k, NOTE_MAX if k == "notes" else TEXT_MAX)
                  for k in ("character", "triggers", "helped", "function_note", "treatment", "notes")}
        severity = None if form.get("severity_omit") == "1" else _form_int(form, "severity", "severity", SEVERITY)
        stiffness = _form_int(form, "stiffness", "stiffness (minutes)")
        if severity is None and stiffness is None and not any(fields.values()):
            raise UserError("fill in at least one field of the check-in")
        _clean(root, fields)
        ev = events.new(CHECKIN, issue_id=issue_id, local_date=_checkin_day(form),
                        severity=severity, stiffness=stiffness, **fields)
        _write(root, book, profile, machine, out, ev)
        return "checkin_logged"
    if action == "attach_checkin":
        checkin_id = str(form.get("checkin_id") or "").strip()
        if not checkin_id or not any(c.get("event_id") == checkin_id for c in book.unmatched):
            raise UserError("that check-in isn't waiting for an issue; reload the page")
        _write(root, book, profile, machine, out, events.new(CHECKIN_ATTACHED, issue_id=issue_id, checkin_id=checkin_id))
        return "checkin_attached"
    raise UserError("unknown action")


def _timeline(book: Book, issue_id: str) -> list[dict]:
    """The issue's history and check-ins, newest first, at most `TIMELINE_SHOWN`."""
    rows = [{"kind": "change", **h} for h in book.history if h["issue_id"] == issue_id]
    rows += [{"kind": "checkin", **c} for c in book.checkins if c["issue_id"] == issue_id]
    rows.sort(key=lambda r: (day_of(r), r["ts"], r["pos"]), reverse=True)
    return rows[:TIMELINE_SHOWN]


def page_model(root: Path, profile: str) -> dict:
    from diagnoser import literature

    book = load(root, profile)
    papers = literature.owner_papers(root, profile)
    mine = [i for i in book.issues.values() if i["profile"] == profile]
    mine.sort(key=lambda i: (i["title"].casefold(), i["issue_id"]))
    titles = {i["issue_id"]: i["title"] for i in mine}
    out_active, out_closed = [], []
    for i in mine:
        cs = [c for c in book.ordered_checkins() if c["issue_id"] == i["issue_id"]]
        row = {"issue": i, "checkins": len(cs), "last": cs[-1] if cs else None, "last_day": day_of(cs[-1]) if cs else None,
               "timeline": _timeline(book, i["issue_id"]), "papers": papers.get(i["issue_id"], [])}
        (out_active if i["status"] == "active" else out_closed).append(row)
    unmatched: dict[str, dict] = {}
    for c in book.unmatched:
        if c["name"]:
            u = unmatched.setdefault(c["name"].casefold(), {"name": c["name"], "count": 0, "last": ""})
            u["count"] += 1
            u["last"] = max(u["last"], c["ts"])
    flags = [h | {"banner": redflags.banner(h["rule_id"], book.rules), "title": titles.get(h["issue_id"] or "", "")}
             for h in book.open_hits(profile)]
    return {"active": out_active, "closed": out_closed,
            "issues": [{"issue_id": i["issue_id"], "title": i["title"], "status": i["status"]} for i in mine],
            "unmatched": sorted(unmatched.values(), key=lambda u: u["name"].casefold()),
            "unnamed": [c for c in book.unmatched if not c["name"]],
            "flags": flags, "skipped": book.skipped, "severity": SEVERITY,
            "today": date.today().isoformat(), "backdate_min": date.fromordinal(date.today().toordinal() - BACKDATE_DAYS).isoformat(),
            "q": checkin_form.BY_KEY}  # the check-in's labels and choices, shared with the phone Form


def active_titles(root: Path) -> dict[str, list[str]]:
    """Each profile's active issue titles, for the phone Form's Issue dropdown."""
    book = replay(events.read(root, ISSUE_KINDS))
    out: dict[str, list[str]] = {}
    for i in book.issues.values():
        if i["status"] == "active":
            out.setdefault(str(i["profile"]), []).append(i["title"])
    return {p: sorted(v, key=str.casefold) for p, v in sorted(out.items())}
