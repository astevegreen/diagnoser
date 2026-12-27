"""Chronic issues and their check-ins (PLAN §5.1 `issues`, `issue_checkins`; §6 M2b).

An issue and every check-in against it are events, typed by the owner on the
Issues page or sent from the phone Form (`phone.py` writes `issue_reported` and
`checkin_logged`), never through the CLI. `rebuild` replays them, in time
order, into these tables; the page replays the event files itself, so an entry
shows at once, before the next `rebuild`.

- **`issues`** `(issue_id, profile_id, title, body_site, onset, status, notes, source, body_system, ended)`.
  `body_system` is a key of `history_form.SYSTEMS`, or empty when nobody picked one.
  The id is chosen when the issue is reported (`is-<hex>`), so it is the same on
  every rebuild and on both machines. A phone report carries no id; its id is
  its event's (`ev-<hex>` becomes `is-<hex>`). `status` is `active` or `closed`.
  `onset` is `YYYY-MM-DD`, `YYYY-MM` or `YYYY`, so its shape is its precision;
  a phone answer of another shape leaves it unknown (the event keeps the text).
  `ended` has the same shapes: when the problem was over, which only a closed issue has
  and which is never before the onset. It isn't the day the issue was closed on the page.
- **`issue_symptoms`** `(profile_id, issue_id, symptom_id)`: the symptoms of verified documents
  (`symptoms`) that the owner made an issue of, or added to one (`symptom_links.py`). A link names its
  row by row key, so it follows the row through a correction; one whose row is dropped, or that the owner took out
  of the issue again, has no line here.
- **`issue_checkins`** `(id, profile_id, issue_id, ts, severity_0_10, character, stiffness_min,
  triggers, relief, function_note, treatment, notes, source, event_id)`, ordered
  by time. `stiffness_min` holds the stiffness only when it is a number of
  minutes; any other phone answer leaves it empty (the event keeps the text).
- **`issue_history`** `(id, profile_id, issue_id, ts, change, reason, source)`: the issue's
  own timeline: reported, updated, closed, reopened, labs chosen (what was chosen is on the page only).
- **`issue_answers`** `(id, profile_id, issue_id, key, question, answer, detail, answered_at,
  source, ask_id, term)`: the owner's answers to the issue's history questions
  (`source` `history`, `key` a `history_form` question's) and to an agent's clarifying
  questions (`source` `clarify`, `key` `<ask_id>/<n>`), the latest answer to each. A
  question nobody answered has no row: it is unknown, never a no.
- **`clarify_questions`** `(id, profile_id, issue_id, ask_id, n, question, choices, term,
  asked_at, status)`: each question an agent asked, `open`, `answered`, or `declined` (its
  ask was dismissed before it was answered).
- **`issue_labs`** `(profile_id, issue_id, scope, per_test, tests, chosen_at)`: which labs the
  issue's differential sees (owner, 10 Dec 2026), the latest choice. `scope` is `every` (every
  test) or `picked` (only `tests`, a JSON list of test keys as `evidence.lab_tests` names them,
  casefolded); `per_test` is how many of each test's newest results. An issue without a row
  sees every test, the newest `LABS_PER_TEST` of each.

An issue is known by `(profile_id, issue_id)`: an event under one profile never
reaches, renames, closes or acknowledges anything of the other profile's, even
when it carries the same id or key.
- **`red_flag_hits`**: what `redflags.RULES` and the person's accepted safety rules found, with the
  acknowledgement (see `redflags.py` and `safety_rules.py`; nothing runs until the owner accepts it).

The event kinds, each under `events/<profile>/`:

- `issue_reported`: `issue_id`, `issue` (the title), `body_site`, `onset`, `notes`, `body_system`, and
  `from_symptom` (`{"doc_id", "row_key"}`) when it was started from a document's symptom, or `from_condition`
  (`{"doc_id", "line"}`) when it was added from a diagnosis a checked letter names (`paper_diagnoses.py`). The second is only
  the issue's source for the page: the issue is the same as a typed one everywhere else;
- `symptom_attached`: `issue_id`, `doc_id`, `row_key`: a document's symptom belongs to this issue too;
- `symptom_detached`: the same three, the row key as the link has it: the owner took that symptom out of the issue, whichever
  of the two events above put it there. Only the link goes: an issue started from the symptom stays, with all it holds;
- `issue_updated`: `issue_id`, and any of `issue`, `body_site`, `onset`, `notes`, `body_system`;
  a key that is present sets that field, an empty value clears it (a title can't be cleared);
  a body system that isn't a known key counts as none;
- `issue_answered`: `issue_id`, `answers`: `{key: {"question", "answer", "detail"}}`, the
  question as it was shown, the answer picked, and an optional typed detail; an empty
  answer clears that question's answer. A clarifying question's key must be one its ask holds;
- `clarify_proposed`, an agent's (`diagnoser clarify`, `clarify.py`): `ask_id`
  (`ask-<hex>`), `issue_id`, `by` ("agent"), `context_hash`, and `questions`, each
  `{"n", "question", "choices", "why", "term"}` (`history_form.check_asked`). It changes
  nothing but what the page asks;
- `clarify_dismissed`: `ask_id`: the owner sets that ask's unanswered questions aside;
- `issue_labs_chosen`: `issue_id`, `scope` (`every` or `picked`), `per_test` (1 to `LABS_PER_TEST_MAX`), and for
  `picked` `tests`, the keys of the tests the owner ticked (at least one); it replaces the issue's earlier choice;
- `issue_closed`, `issue_reopened`: `issue_id`, `reason`; a closing may carry `ended`, which reopening clears;
- `checkin_logged`: `issue_id`, or `issue` (a title, as the phone names it), then
  `severity` (0-10), `character`, `stiffness`, `triggers`, `helped`, `function_note`,
  `treatment`, `notes`, and `signs`, the warning-sign boxes ticked (keys of `safety_rules.SIGNS`; a box not
  ticked says nothing, never a no), and `signs_unread`, what a phone check-in ticked that isn't one of the boxes, which
  no rule reads. The cache keeps both in the event only;
- `checkin_retracted`: `checkin_id` (the check-in's event id): the owner's Undo. The
  check-in leaves the tables and its red-flag hits go with it; the event file keeps both;
- `checkin_restored`: `checkin_id`: undoes a `checkin_retracted`, putting the check-in and its hits back;
- `red_flag_acknowledged`: `key`;
- `safety_rule_accepted`, `safety_rule_withdrawn` (`safety_rules.py`): a rule runs on the entries after it was accepted,
  and on the earlier ones too when the owner said so. Its message is copied into each hit, so a banner keeps its wording,
  and stays until it is acknowledged, when the rule is replaced or withdrawn later. What a medicine's start raises is held
  back while its course surely had no day taken, as its own save left it (planned dates, and a stop before the first of
  them); a date corrected later that leaves a day possible brings it out.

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
The history's questions and choices are in `history_form.py`, the owner's to
reword; an answer is stored with the question as it was shown.
"""

from __future__ import annotations

import copy
import json
import re
import secrets
import sqlite3
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

from diagnoser import checkin_form, events, flare, history_form, redflags, regimen, rowkey, safety_rules
from diagnoser.dates import is_ahead, local_day, normalize_compact_date, not_yet, resolve_date_form
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID
from diagnoser.scrub import Scrubber

STATUSES = ("active", "closed")
SOURCES = ("page", "phone")
CHANGES = ("reported", "updated", "closed", "reopened", "labs chosen")
REPORTED, UPDATED, CLOSED, REOPENED, CHECKIN, CHECKIN_ATTACHED, CHECKIN_RETRACTED = (
    "issue_reported", "issue_updated", "issue_closed", "issue_reopened", "checkin_logged", "checkin_attached", "checkin_retracted",
)
CHECKIN_RESTORED = "checkin_restored"
ANSWERED, ASKED, ASK_DISMISSED = "issue_answered", "clarify_proposed", "clarify_dismissed"
LABS_CHOSEN = "issue_labs_chosen"
SYMPTOM_ATTACHED, SYMPTOM_DETACHED = "symptom_attached", "symptom_detached"
ISSUE_KINDS = (REPORTED, UPDATED, CLOSED, REOPENED, CHECKIN, CHECKIN_ATTACHED, CHECKIN_RETRACTED, CHECKIN_RESTORED,
               ANSWERED, ASKED, ASK_DISMISSED, LABS_CHOSEN, SYMPTOM_ATTACHED, SYMPTOM_DETACHED)
ANSWER_SOURCES = ("history", "clarify")
QUESTION_STATUSES = ("open", "answered", "declined")
# Everything the replay reads: the issues, the medication log (the red flags' context and triggers), the acknowledgements,
# the safety rules accepted and withdrawn.
REPLAY_KINDS = (*ISSUE_KINDS, *regimen.EVENT_KINDS, redflags.ACK, *safety_rules.REPLAY_KINDS)
REGIMEN_TRIGGERS = (regimen.STARTED, regimen.CHANGED, regimen.STOPPED, regimen.START_CORRECTED)
# What can say a medicine was being taken on a day already past: the check-ins are read again (owner, 25 Dec 2026).
REREAD_TRIGGERS = (regimen.STARTED, regimen.START_CORRECTED, regimen.PLANNED, regimen.RENAMED, regimen.STOP_UNDONE)
COUNTS = ("issues", "issue_checkins", "issue_checkins_unmatched", "issue_events_skipped", "red_flag_hits", "issue_answers",
          "clarify_questions", "issue_lab_choices", "issue_symptoms")
LAB_SCOPES = ("every", "picked")
LABS_PER_TEST = 6  # how many of each test's newest results a differential sees when the owner hasn't chosen
LABS_PER_TEST_MAX = 100
LAB_TESTS_MAX = 500  # tests in one pick

_ISSUE_ID = re.compile(r"is-[0-9a-f]{8,32}")
_EVENT_ID = re.compile(r"ev-([0-9a-f]{8,32})")
ASK_ID = re.compile(r"ask-[0-9a-f]{16}")
_HISTORY_KEY = re.compile(r"[a-z][a-z0-9_]{0,40}")
_ASKED_KEY = re.compile(r"(ask-[0-9a-f]{16})/([1-9][0-9]?)")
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
    body_system TEXT CHECK (body_system IN ({", ".join(f"'{s.key}'" for s in history_form.SYSTEMS)})),
    ended TEXT CHECK (ended IS NULL OR status = 'closed'),
    PRIMARY KEY (profile_id, issue_id)
);
CREATE TABLE issue_symptoms (
    profile_id INTEGER REFERENCES profiles(profile_id),
    issue_id TEXT NOT NULL,
    symptom_id INTEGER NOT NULL REFERENCES symptoms(id),
    PRIMARY KEY (profile_id, issue_id, symptom_id)
);
CREATE TABLE issue_answers (
    id INTEGER PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    issue_id TEXT NOT NULL,
    key TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    detail TEXT,
    answered_at TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ({", ".join(f"'{s}'" for s in ANSWER_SOURCES)})),
    ask_id TEXT,
    term TEXT
);
CREATE TABLE clarify_questions (
    id INTEGER PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    issue_id TEXT NOT NULL,
    ask_id TEXT NOT NULL,
    n INTEGER NOT NULL,
    question TEXT NOT NULL,
    choices TEXT NOT NULL,
    term TEXT,
    asked_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ({", ".join(f"'{s}'" for s in QUESTION_STATUSES)}))
);
CREATE TABLE issue_labs (
    profile_id INTEGER REFERENCES profiles(profile_id),
    issue_id TEXT NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN ({", ".join(f"'{s}'" for s in LAB_SCOPES)})),
    per_test INTEGER NOT NULL CHECK (per_test BETWEEN 1 AND {LABS_PER_TEST_MAX}),
    tests TEXT,
    chosen_at TEXT NOT NULL,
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


def _in_order(onset: str | None, ended: str | None) -> None:
    """Skip an end that is surely before the onset: "2019" can end what began in "2019-06", "2018" can't."""
    if onset and ended and regimen.bounds(ended, onset_shape(ended))[1] < regimen.bounds(onset, onset_shape(onset))[0]:
        raise Skip("an issue can't end before it started")


def named_symptom(ev: dict) -> dict | None:
    """The document's symptom an event links to its issue, or takes out of it, as `{"doc_id", "row_key"}`; None when it names none, or not a row's name."""
    named = ev if ev.get("kind") in (SYMPTOM_ATTACHED, SYMPTOM_DETACHED) else ev.get("from_symptom") if ev.get("kind") == REPORTED else None
    if not isinstance(named, dict):
        return None
    doc_id, row_key = named.get("doc_id"), named.get("row_key")
    if not (isinstance(doc_id, str) and re.fullmatch(DOC_ID, doc_id) and rowkey.is_key(row_key)):
        return None
    return {"doc_id": doc_id, "row_key": row_key}


def _local_date(ev: dict) -> str | None:
    v = _text(ev, "local_date")
    return v if v and onset_shape(v) == "day" else None


def day_of(row: dict) -> str:
    """The day a check-in is about: its `local_date` (which may be back-dated), else the local day of its `ts`.

    The one answer for every reader: the page, the timeline, the brief, the evidence bundle and `record-differential`.
    The local day depends on the machine's zone, so it is worked out when read and never stored (`apply`).
    Check-ins and the timeline sort by this day first and by `ts` second, so a back-dated check-in takes its
    place in the history instead of reading as the newest (owner, 8 Dec 2026)."""
    return row.get("local_date") or local_day(row.get("ts"))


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


def _system(ev: dict) -> str | None:
    """The event's body system: a known key, else None (a value nobody can map is no body system)."""
    v = _text(ev, "body_system")
    return v if history_form.system(v) else None


def _fold(title: str) -> str:
    return title.casefold()


def lab_key(value: str) -> str:
    """A test's key as a pick stores it and `evidence` matches it: spaces collapsed, casefolded (`signals.fold`)."""
    return " ".join(value.split()).casefold()


def _lab_choice(ev: dict) -> dict:
    """The choice an `issue_labs_chosen` event holds: `scope`, `per_test`, and `tests` (a sorted list for `picked`, else None)."""
    scope = ev.get("scope")
    if scope not in LAB_SCOPES:
        raise Skip("the lab choice is neither every test nor picked tests")
    per_test = _number(ev, "per_test", (1, LABS_PER_TEST_MAX))
    if not isinstance(per_test, int):
        raise Skip("the number of results per test isn't a whole number in range")
    raw = ev.get("tests")
    if scope == "every":
        if raw not in (None, []):
            raise Skip("a choice of every test names no tests")
        return {"scope": scope, "per_test": per_test, "tests": None}
    if not isinstance(raw, list) or not 1 <= len(raw) <= LAB_TESTS_MAX:
        raise Skip(f"a pick names 1 to {LAB_TESTS_MAX} tests")
    tests = set()
    for t in raw:
        if not isinstance(t, str) or not lab_key(t) or len(t) > TEXT_MAX:
            raise Skip("a picked test isn't a test's name")
        tests.add(lab_key(t))
    return {"scope": scope, "per_test": per_test, "tests": sorted(tests)}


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
        self._hits: list[dict] = []  # every hit, also those held back (`hits`)
        self.acks: dict[tuple[object, str], str | None] = {}  # (profile, hit key) -> when acknowledged
        self.skipped = 0
        self.skipped_checkins: dict[object, int] = {}  # profile -> check-ins among them: scores that may be missing
        # (profile, check-in id) -> (the check-in, its pending key or None when attached, its hits): what Undo took out
        self.retracted: dict[tuple[object, str], tuple[dict, tuple[object, str] | None, list[dict]]] = {}
        self.answers: dict[tuple[object, str], dict[str, dict]] = {}  # (profile, issue_id) -> question key -> the latest answer
        self.asks: dict[tuple[object, str], dict] = {}  # (profile, ask_id) -> an agent's clarifying questions
        self.labs: dict[tuple[object, str], dict] = {}  # (profile, issue_id) -> the owner's latest choice of labs for a differential
        self.symptoms: list[dict] = []  # a document's symptom and its issue: profile, issue_id, doc_id, row_key
        self.rules = rules
        self.safety: dict[object, safety_rules.Decisions] = {}  # profile -> the safety rules in force
        self._since: dict[tuple[object, str], int] = {}  # (profile, rule id) -> the entry a rule reads from (0: every one)
        self._starts: list[dict] = []  # each medicine started, with the issues open at that moment
        self._pos = 0
        self.files_skipped = 0  # event files that couldn't be opened, so entries may be missing (`events.read_counted`)

    @property
    def hits(self) -> list[dict]:
        """The red flags raised, but not those of a medicine's start whose course surely had no day taken (`_hold_untaken`)."""
        return [h for h in self._hits if not ("start" in h and h["start"]["held"])]

    # -- applying events

    def apply(self, profile, *evs: dict) -> None:
        """Apply the entries of one save, in order (`_saves`; most saves are one entry). A medicine whose dates they changed
        has the check-ins read again once all of them are in, so a course saved with its stop or its planned dates is never
        read as one still being taken."""
        dated: dict[str, dict] = {}
        first = len(self._starts)
        for ev in evs:
            before = self.regimen.skipped
            self._apply_one(profile, ev)
            if ev.get("kind") in REREAD_TRIGGERS and self.regimen.skipped == before:
                item_id = str(ev.get("item_id"))
                dated[item_id] = self.regimen.items[item_id]
                if ev["kind"] == regimen.RENAMED:  # a rule may know the medicine by the corrected name only
                    if (before := self.regimen.wrong_fix(ev)) is not None:
                        self._drop_mistaken(profile, dated[item_id], before)
                    for start in self._starts:
                        if start["item"] is dated[item_id]:
                            self._safety_start(start)
        if dated:
            self._hold_untaken(first)
        for item in dated.values():
            self._reread_checkins(profile, item)

    def _drop_mistaken(self, profile, item: dict, before: dict) -> None:
        """The entry was the wrong medicine (`regimen_item_renamed` with `wrong_medicine`), or such a fix was taken back
        (`undoes`): what a rule raised only because of the names it had before goes, on its starts and on the check-ins. A rule that the new name, or another medicine on the
        list may have been taken near the check-in's day, still trips stays, and so does every other banner. Taking the fix back
        raises the earlier name's again, with the same keys, so an acknowledgement still counts."""
        was = {**item, **before}
        checkins = {c["event_id"]: c for c in self._all_checkins(profile)}

        def gone(h: dict) -> bool:
            drugs = (h.get("clause") or {}).get("drugs")
            if h["profile"] != profile or not drugs or not safety_rules.item_matches(was, drugs):
                return False
            if "start" in h:
                return h["start"]["item"] is item and not safety_rules.item_matches(item, drugs)
            c = checkins.get(h["event_id"]) if h["trigger"] == "checkin" else None
            return c is not None and not safety_rules.taken_near(self.regimen, profile, drugs, safety_rules.checkin_day(c), h["clause"].get("window"))

        self._hits = [h for h in self._hits if not gone(h)]

    def _hold_untaken(self, first: int) -> None:
        """A save is in: hold back what its starts (those from `first` on) raised when their course surely had no day taken,
        and let go of an earlier start whose course may have had one after all, now that a date was corrected.

        Only a start's own save can hold it back: a banner that was once shown stays until it is acknowledged, as every
        banner does. The hits are kept while they are held, so whatever happens to them in between (a check-in removed, a
        rule withdrawn) is as if they had been shown."""
        for n, start in enumerate(self._starts):
            if (n >= first or start["held"]) and self.regimen.stands(start["course"]):  # one taken back stays as it was
                start["held"] = self.regimen.surely_untaken(start["course"])

    def _apply_one(self, profile, ev: dict) -> None:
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
        if kind in safety_rules.REPLAY_KINDS:
            self._safety(profile, ev)
            return
        try:
            self._apply(profile, ev)
        except Skip:
            self.skipped += 1
            if kind == CHECKIN:  # not a removal made twice: that leaves no score out
                self.skipped_checkins[profile] = self.skipped_checkins.get(profile, 0) + 1

    def check(self, profile, *evs: dict) -> None:
        """Raise Skip if one of these issue events, applied in order, wouldn't apply; changes nothing. (`act` checks an
        acknowledgement's key itself.)"""
        trial = copy.deepcopy(self)
        for ev in evs:
            if ev.get("kind") in ISSUE_KINDS:
                trial._apply(profile, ev)
            elif ev.get("kind") != redflags.ACK:
                raise Skip("not an issue event")

    def _issue(self, profile, ev: dict) -> dict:
        issue = self.issues.get((profile, str(ev.get("issue_id", ""))))
        if issue is None:
            raise Skip("the issue isn't on this profile's list")
        return issue

    def _link(self, issue: dict, named: dict) -> None:
        link = {"profile": issue["profile"], "issue_id": issue["issue_id"], **named}
        if link in self.symptoms:
            raise Skip("that symptom is already in this issue")
        self.symptoms.append(link)

    def _title_free(self, profile, title: str, issue_id: str | None = None) -> None:
        owner = self.titles.get((profile, _fold(title)))
        if owner is not None and owner != issue_id:
            raise Skip("an issue with that title is already on this profile's list")

    def _note(self, issue: dict, ev: dict, change: str, reason: str | None = None, labs: dict | None = None) -> None:
        self.history.append({"profile": issue["profile"], "issue_id": issue["issue_id"], "ts": str(ev.get("ts") or ""), "change": change,
                             "reason": reason, "labs": labs, "source": _source(ev), "pos": self._pos})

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
                     "onset": _onset(ev), "ended": None, "status": "active", "notes": _text(ev, "notes", NOTE_MAX), "source": _source(ev),
                     "body_system": _system(ev)}
            self.issues[(profile, issue_id)] = issue
            if symptom := named_symptom(ev):  # one this version can't read leaves the issue without it
                self._link(issue, symptom)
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
            if "body_system" in ev:
                new["body_system"] = _system(ev)
            if "notes" in ev:
                new["notes"] = _text(ev, "notes", NOTE_MAX)
            if "onset" in ev:
                if _text(ev, "onset") and not _onset(ev):
                    raise Skip("the onset isn't YYYY-MM-DD, YYYY-MM or YYYY")
                new["onset"] = _onset(ev)
                _in_order(new["onset"], new["ended"])
            issue.update(new)
            self.titles[(profile, _fold(issue["title"]))] = issue["issue_id"]
            self._note(issue, ev, "updated")
            self._claim(profile, issue["title"], issue)
        elif kind in (CLOSED, REOPENED):
            issue = self._issue(profile, ev)
            want = "active" if kind == CLOSED else "closed"
            if issue["status"] != want:
                raise Skip("the issue is already closed" if kind == CLOSED else "the issue isn't closed")
            ended = _text(ev, "ended") if kind == CLOSED else None
            if ended and not onset_shape(ended):
                raise Skip("the end isn't YYYY-MM-DD, YYYY-MM or YYYY")
            _in_order(issue["onset"], ended)
            issue["status"], issue["ended"] = "closed" if kind == CLOSED else "active", ended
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
                "signs": safety_rules.event_signs(ev), "signs_unread": safety_rules.event_signs_unread(ev),
            }
            if c["signs"] is None:
                raise Skip("the ticked boxes aren't a list of keys")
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
            before = len(self._hits)
            self._attach(profile, c, issue)
            self._dedup_claimed_hits(profile, c, {h["rule_id"] for h in self._hits[before:]})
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
            mine = [h for h in self._hits if h["profile"] == profile and h["trigger"] == "checkin" and h["event_id"] == checkin_id]
            # A medicine start's banner goes too when no check-in still on the list has the box it was raised for.
            mine += [h for h in self._hits if h["profile"] == profile and "start" in h
                     and not safety_rules.boxes_fit(h["clause"], self._signs_before(h["start"], h["issue_id"]))]
            self._hits = [h for h in self._hits if h not in mine]
            self.retracted[(profile, checkin_id)] = (c, where, mine)
        elif kind == CHECKIN_RESTORED:
            checkin_id = str(ev.get("checkin_id") or "").strip()
            taken = self.retracted.pop((profile, checkin_id), None)
            if taken is None:
                raise Skip("that check-in wasn't removed")
            c, where, hits = taken
            there = {(h["profile"], h["key"]) for h in self._hits if "start" in h}  # another check-in may have brought it back
            self._hits.extend(h for h in hits if (h["profile"], h["key"]) not in there)
            # A waiting check-in whose title an issue took while it was removed joins that issue now.
            found = self.titles.get(where) if where is not None and where[1] else None
            if where is None:
                self.checkins.append(c)
            elif found and (profile, found) in self.issues:
                before = len(self._hits)
                self._attach(profile, c, self.issues[(profile, found)])
                self._dedup_claimed_hits(profile, c, {h["rule_id"] for h in self._hits[before:]})
            else:
                self.pending.setdefault(where, []).append(c)
            self._safety_checkin(profile, c)  # a rule accepted while it was removed reads it now
        elif kind == ANSWERED:
            self._answered(profile, ev)
        elif kind == ASKED:
            ask_id = str(ev.get("ask_id") or "")
            if not ASK_ID.fullmatch(ask_id) or (profile, ask_id) in self.asks:
                raise Skip("the ask id is malformed or already used")
            issue = self._issue(profile, ev)
            if ev.get("by") != "agent":
                raise Skip("clarifying questions come from an agent")
            try:
                questions = history_form.check_asked(ev.get("questions"))
            except ValueError:
                raise Skip("the clarifying questions don't fit") from None
            self.asks[(profile, ask_id)] = {"ask_id": ask_id, "issue_id": issue["issue_id"], "asked_at": str(ev.get("ts") or ""),
                                            "context_hash": _text(ev, "context_hash"), "questions": questions, "dismissed": None}
        elif kind == ASK_DISMISSED:
            ask = self.asks.get((profile, str(ev.get("ask_id") or "")))
            if ask is None or ask["dismissed"]:
                raise Skip("that ask isn't open on this profile")
            ask["dismissed"] = str(ev.get("ts") or "")
        elif kind == LABS_CHOSEN:
            issue = self._issue(profile, ev)
            choice = _lab_choice(ev)
            self.labs[(profile, issue["issue_id"])] = choice | {"chosen_at": str(ev.get("ts") or "")}
            self._note(issue, ev, "labs chosen", labs=choice)
        elif kind == SYMPTOM_ATTACHED:
            issue, symptom = self._issue(profile, ev), named_symptom(ev)
            if symptom is None:
                raise Skip("the symptom isn't named by its row")
            self._link(issue, symptom)
        elif kind == SYMPTOM_DETACHED:
            issue, symptom = self._issue(profile, ev), named_symptom(ev)
            link = {"profile": profile, "issue_id": issue["issue_id"], **(symptom or {})}
            if link not in self.symptoms:
                raise Skip("that symptom isn't in this issue")
            self.symptoms.remove(link)
        else:
            raise Skip("not an issue event")

    def _answered(self, profile, ev: dict) -> None:
        """The owner's answers to history or clarifying questions: each sets that question's answer, an empty one clears it.
        One answer that doesn't fit skips the whole event."""
        issue = self._issue(profile, ev)
        raw = ev.get("answers")
        if not isinstance(raw, dict) or not raw:
            raise Skip("the event holds no answers")
        ts = str(ev.get("ts") or "")
        sets: dict[str, dict | None] = {}
        for key, a in raw.items():
            if not isinstance(key, str) or not isinstance(a, dict):
                raise Skip("an answer isn't keyed by its question")
            asked = _ASKED_KEY.fullmatch(key)
            if asked:
                ask = self.asks.get((profile, asked.group(1)))
                q = next((q for q in ask["questions"] if q["n"] == int(asked.group(2))), None) if ask else None
                if q is None or ask["issue_id"] != issue["issue_id"]:
                    raise Skip("that clarifying question wasn't asked about this issue")
                base = {"source": "clarify", "ask_id": ask["ask_id"], "term": q.get("term"), "question": q["question"]}
            elif _HISTORY_KEY.fullmatch(key):
                known = history_form.QUESTIONS.get(key)
                base = {"source": "history", "ask_id": None, "term": known.term if known else None, "question": _text(a, "question")}
                if not base["question"]:
                    raise Skip("a history answer doesn't say what was asked")
            else:
                raise Skip("an answer's key isn't a question's")
            answer = _text(a, "answer", history_form.ANSWER_MAX)
            if asked and answer:
                if answer not in q["choices"]:
                    raise Skip("that answer isn't one of the clarifying question's choices")
                if ask["dismissed"] and key not in self.answers.get((profile, issue["issue_id"]), {}):
                    raise Skip("that clarifying question was set aside")
            sets[key] = {"key": key, **base, "answer": answer, "detail": _text(a, "detail"), "answered_at": ts} if answer else None
        mine = self.answers.setdefault((profile, issue["issue_id"]), {})
        for key, a in sets.items():
            if a is None:
                mine.pop(key, None)
            else:
                mine[key] = a

    def ask_rows(self, profile, issue_id: str | None = None) -> list[dict]:
        """Each clarifying question asked of this profile (about one issue, or all), with its status, in the order asked."""
        out = []
        for (p, _a), ask in sorted(self.asks.items(), key=lambda kv: (kv[1]["asked_at"], kv[0][1])):
            if p != profile or (issue_id is not None and ask["issue_id"] != issue_id):
                continue
            answered = self.answers.get((profile, ask["issue_id"]), {})
            for q in ask["questions"]:
                key = f"{ask['ask_id']}/{q['n']}"
                status = "answered" if key in answered else "declined" if ask["dismissed"] else "open"
                out.append({**q, "key": key, "ask_id": ask["ask_id"], "issue_id": ask["issue_id"], "asked_at": ask["asked_at"],
                            "status": status, "answer": answered.get(key)})
        return out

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
        self._hits = [
            h for h in self._hits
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
            before = len(self._hits)
            self._attach(profile, c, issue)
            self._dedup_claimed_hits(profile, c, {h["rule_id"] for h in self._hits[before:]})

    def _attach(self, profile, c: dict, issue: dict) -> None:
        """Attach a check-in and run the rules on it, against the log as it stands now; a hit carries the check-in's own ts."""
        c["issue_id"], c["profile"] = issue["issue_id"], profile
        self.checkins.append(c)
        self._checkin_flags(profile, c, issue)

    def _checkin_flags(self, profile, c: dict, issue: dict | None) -> None:
        ctx = {"profile": profile, "issue": dict(issue) if issue else None, "checkin": dict(c), "regimen": self.regimen}
        for rule in redflags.evaluate("checkin", ctx, self.rules):
            self._hit(profile, rule, "checkin", c["event_id"], c["ts"], issue["issue_id"] if issue else None)
        self._safety_checkin(profile, c)

    def _all_checkins(self, profile) -> list[dict]:
        """The profile's check-ins on the list, attached and waiting."""
        return [c for c in self.checkins if c["profile"] == profile] + [c for (p, _t), cs in self.pending.items() if p == profile for c in cs]

    def _reread_checkins(self, profile, item: dict) -> None:
        """A medicine was started, or its start date or planned dates changed (owner, 25 Dec 2026): run the rules that ask
        about it on the check-ins again, with its dates as they are now. It only adds: a banner raised with the old dates
        stays until it is acknowledged, as every banner does."""
        for c in self._all_checkins(profile):
            self._safety_checkin(profile, c, item=item)

    # -- the safety rules the owner accepted (safety_rules.py)

    def _safety(self, profile, ev: dict) -> None:
        """Put a rule in force, or take it out. One that reads earlier entries runs over them now."""
        mine = self.safety.setdefault(profile, safety_rules.Decisions())
        before = mine.skipped
        mine.apply(ev)
        if mine.skipped > before:
            self.skipped += 1
        elif ev["kind"] == safety_rules.ACCEPTED:
            rule = mine.rules[ev["rule_id"]]
            self._since[(profile, rule["rule_id"])] = 0 if rule["earlier"] else self._pos
            if rule["earlier"]:
                for c in self._all_checkins(profile):
                    self._safety_checkin(profile, c)
                for start in self._starts:
                    self._safety_start(start)

    def _safety_rules(self, profile, pos: int) -> list[dict]:
        """The red flags in force for the profile that read an entry logged at `pos`."""
        mine = self.safety.get(profile)
        return [r for r in mine.flags if pos >= self._since[(profile, r["rule_id"])]] if mine else []

    def _safety_checkin(self, profile, c: dict, item: dict | None = None) -> None:
        """Run the accepted rules on a check-in; with `item`, only the triggers that ask about that medicine."""
        for rule in self._safety_rules(profile, c["pos"]):
            for clause in safety_rules.checkin_clauses(rule, profile, c, self.regimen):
                if item is None or safety_rules.item_matches(item, clause["drugs"]):
                    self._safety_hit(profile, rule, clause, "checkin", c["event_id"], c["ts"], c["issue_id"])
        if item is not None:
            return
        for start in self._starts:  # restored or attached after a medicine started: its boxes count for that start too
            if start["profile"] == profile and c["issue_id"] in start["issues"] and c["pos"] < start["pos"]:
                self._safety_start(start)

    def _signs_before(self, start: dict, issue_id: str) -> set[str]:
        """The boxes ticked on the issue before the medicine was started, in check-ins that are still on the list."""
        return {k for c in self.checkins if c["profile"] == start["profile"] and c["issue_id"] == issue_id and c["pos"] < start["pos"]
                for k in c["signs"]}

    def _safety_start(self, start: dict) -> None:
        """Run the accepted rules on a medicine's start. One that was taken back raises nothing more: the medicine counts as
        not started then. What it raised before stays until it is acknowledged, as every banner does."""
        if not self.regimen.stands(start["course"]):
            return
        for rule in self._safety_rules(start["profile"], start["pos"]):
            for issue_id in start["issues"]:
                for clause in safety_rules.start_clauses(rule, start["item"], self._signs_before(start, issue_id)):
                    self._safety_hit(start["profile"], rule, clause, "regimen", start["event_id"], start["ts"], issue_id, start=start)

    def _safety_hit(self, profile, rule: dict, clause: dict, trigger: str, event_id, ts: str, issue_id: str | None, **more) -> None:
        """A hit with the rule's message as it reads now. The same trigger on the same entry is raised once, so an
        acknowledged banner doesn't come back when its rule is accepted again."""
        rule_id = f"{rule['rule_id']}.{clause['clause_id']}"
        k = redflags.key(rule_id, str(event_id or ""), issue_id)
        if not any(h["profile"] == profile and h["key"] == k for h in self._hits):
            self._hits.append({"profile": profile, "issue_id": issue_id, "rule_id": rule_id, "trigger": trigger, "event_id": event_id, "ts": ts,
                               "key": k, "banner": clause["message"], "sources": rule["sources"], "clause": clause, **more})

    def _regimen_flags(self, profile, ev: dict) -> None:
        if ev.get("kind") == regimen.STARTED:
            start = {"profile": profile, "pos": self._pos, "event_id": ev.get("id"), "ts": str(ev.get("ts") or ""),
                     "item": self.regimen.items[str(ev.get("item_id"))], "held": False,
                     "course": self.regimen.open[str(ev.get("item_id"))]["course"],
                     "issues": sorted(i for p, i in self.issues if p == profile and self.issues[(p, i)]["status"] == "active")}
            self._starts.append(start)
            self._safety_start(start)
        for issue_id in sorted(i for p, i in self.issues if p == profile):
            issue = self.issues[(profile, issue_id)]
            if issue["status"] != "active":
                continue
            ctx = {"profile": profile, "issue": dict(issue), "event": dict(ev), "regimen": self.regimen}
            for rule in redflags.evaluate("regimen", ctx, self.rules):
                self._hit(profile, rule, "regimen", ev.get("id"), str(ev.get("ts") or ""), issue_id)

    def _hit(self, profile, rule: redflags.Rule, trigger: str, event_id, ts: str, issue_id: str | None) -> None:
        self._hits.append({"profile": profile, "issue_id": issue_id, "rule_id": rule.rule_id, "trigger": trigger,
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


def _one_save(last: dict, ev: dict) -> bool:
    """Whether a medicine's next entry was saved by the same form as its last one: both carry the form's `save_id`. The
    forms gave none until 25 Dec 2026; of those, a stop or planned dates no more than a second after the start are the
    start's own, as `medications._stamps` times one form's entries."""
    if last.get("save_id") or ev.get("save_id"):
        return last.get("save_id") == ev.get("save_id")
    if last.get("kind") != regimen.STARTED or ev.get("kind") not in (regimen.STOPPED, regimen.PLANNED):
        return False
    try:
        gap = datetime.fromisoformat(str(ev.get("ts"))) - datetime.fromisoformat(str(last.get("ts")))
    except (TypeError, ValueError):  # a time that can't be read, or only one of the two with a zone
        return False
    return 0 <= gap.total_seconds() <= 1


def _saves(evs: list[tuple[object, dict]]) -> list[tuple[object, list[dict]]]:
    """The entries as they were saved. The entries of one medication form go together in the place of its last one, so
    whatever sorts between them (another person's entry, a check-in from another machine) never sees half a save."""
    out: list[tuple[object, list[dict]] | None] = []
    newest: dict[tuple[object, str], int] = {}  # (profile, item id) -> where the medicine's last save is in `out`
    for profile, ev in evs:
        save = [ev]
        if ev.get("kind") in regimen.EVENT_KINDS and ev.get("item_id"):
            k = (profile, str(ev["item_id"]))
            at = newest.get(k)
            if at is not None and _one_save(out[at][1][-1], ev):
                save = [*out[at][1], ev]
                out[at] = None
            newest[k] = len(out)
        out.append((profile, save))
    return [x for x in out if x is not None]


def replay(evs: list[tuple[object, dict]], rules: tuple[redflags.Rule, ...] | None = None) -> Book:
    """Replay (profile, event) pairs, already in time order."""
    book = Book(rules)
    for profile, save in _saves([(p, ev) for p, ev in evs if ev.get("kind") in REPLAY_KINDS]):
        book.apply(profile, *save)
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
        conn.execute("INSERT INTO issues VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (issue_id, profile, i["title"], i["body_site"], i["onset"], i["status"], i["notes"], i["source"], i["body_system"], i["ended"]))
    rows = rowkey.Resolver(conn, "symptoms")
    linked = {(s["profile"], s["issue_id"], rows.row_id(s, s["profile"])) for s in book.symptoms}
    linked = sorted((x for x in linked if x[2] is not None), key=lambda x: (str(x[0]), x[1], x[2]))
    conn.executemany("INSERT INTO issue_symptoms VALUES (?, ?, ?)", linked)
    answers = [(profile, issue_id, a) for (profile, issue_id), mine in sorted(book.answers.items(), key=lambda kv: (str(kv[0][0]), kv[0][1]))
               for a in sorted(mine.values(), key=lambda a: (a["answered_at"], a["key"]))]
    for n, (profile, issue_id, a) in enumerate(answers, 1):
        conn.execute("INSERT INTO issue_answers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (n, profile, issue_id, a["key"], a["question"], a["answer"], a["detail"], a["answered_at"], a["source"], a["ask_id"],
                      a["term"]))
    asked = [(profile, r) for profile in sorted({p for p, _a in book.asks}, key=str) for r in book.ask_rows(profile)]
    for n, (profile, r) in enumerate(asked, 1):
        conn.execute("INSERT INTO clarify_questions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (n, profile, r["issue_id"], r["ask_id"], r["n"], r["question"], json.dumps(r["choices"], ensure_ascii=False),
                      r.get("term"), r["asked_at"], r["status"]))
    for (profile, issue_id), c in sorted(book.labs.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])):
        conn.execute("INSERT INTO issue_labs VALUES (?, ?, ?, ?, ?, ?)",
                     (profile, issue_id, c["scope"], c["per_test"], None if c["tests"] is None else json.dumps(c["tests"], ensure_ascii=False),
                      c["chosen_at"]))
    # The ids are cited as `issue_checkins/<id>` and the same files must give the same cache in any zone, so the stored
    # order takes the UTC day where a check-in has no `local_date`; readers order by `day_of`.
    checkins = sorted(book.checkins, key=lambda c: (c["local_date"] or c["ts"][:10], c["ts"], c["pos"]))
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
            "issue_events_skipped": book.skipped, "red_flag_hits": len(book.hits), "issue_answers": len(answers),
            "clarify_questions": len(asked), "issue_lab_choices": len(book.labs), "issue_symptoms": len(linked)}


# ---- the page (owner-only, PLAN §4.5) ------------------------------------------------


def load(root: Path, profile: str) -> Book:
    evs, files_skipped = events.read_counted(root, REPLAY_KINDS, profile)
    book = replay(evs)
    book.files_skipped = files_skipped
    return book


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


def _form_day(form: dict, key: str, label: str) -> str | None:
    raw = resolve_date_form(form, key)
    if not raw:
        return None
    v = normalize_compact_date(raw) or ""
    if not onset_shape(v):
        raise UserError(f"type the {label} as YYYY-MM-DD, YYYY-MM or YYYY")
    return v


def _form_onset(form: dict, stored: str | None = None) -> str | None:
    """The start date typed. A day ahead is refused, unless it is the one `stored` before such a day was refused: the rest of
    that issue can still be corrected."""
    v = _form_day(form, "onset", "start date")
    if is_ahead(v) and v != stored:
        raise UserError(f"{not_yet(v)}. Give the day the problem started, or leave the date empty if you don't know it")
    return v


def _form_ended(form: dict) -> str | None:
    v = _form_day(form, "ended", "end")
    if is_ahead(v):
        raise UserError(f"{not_yet(v)}. Leave the end empty until the problem is over")
    return v


def _form_int(form: dict, key: str, label: str, bounds: tuple[int, int] | None = None) -> int | None:
    v = (form.get(key) or "").strip()
    if not v:
        return None
    if not re.fullmatch(r"\d{1,5}", v) or (bounds and not bounds[0] <= int(v) <= bounds[1]):
        raise UserError(f"the {label} isn't a whole number" + (f" from {bounds[0]} to {bounds[1]}" if bounds else ""))
    return int(v)


def _form_system(form: dict) -> str | None:
    v = str(form.get("body_system") or "").strip()
    if v and not history_form.system(v):
        raise UserError("pick a body system from the list")
    return v or None


def shown_questions(book: Book, profile, issue: dict) -> list[dict]:
    """The questions the page asks about an issue: its history (`COMMON` and its body system's), then the agent's clarifying
    questions not set aside; each with its `key`, `question`, `choices`, `detail` hint, `term`, and current `answer`."""
    mine = book.answers.get((profile, issue["issue_id"]), {})
    out = [{"key": q.key, "question": q.text, "choices": list(q.choices), "detail": q.detail, "term": q.term, "source": "history",
            "answer": mine.get(q.key)} for q in history_form.questions_for(issue["body_system"])]
    out += [{"key": r["key"], "question": r["question"], "choices": r["choices"], "detail": "anything to add?", "term": r.get("term"),
             "source": "clarify", "why": r["why"], "ask_id": r["ask_id"], "n": r["n"], "answer": r["answer"]}
            for r in book.ask_rows(profile, issue["issue_id"]) if r["status"] != "declined"]
    return out


def _answers(root: Path, book: Book, profile, issue: dict, form: dict) -> dict:
    """The answers this post changes, as an `issue_answered` event's `answers`; a question the form didn't send is left as it is."""
    changed: dict[str, dict] = {}
    details: dict[str, str] = {}  # what was typed beside an answer, named for _clean by its question
    for q in shown_questions(book, profile, issue):
        if f"a:{q['key']}" not in form:
            continue
        answer = " ".join(str(form.get(f"a:{q['key']}") or "").split())
        if answer and answer not in q["choices"]:
            raise UserError("an answer isn't one of its question's choices; reload the page")
        detail = _form_text(form, f"d:{q['key']}") if q["detail"] else None
        if detail and not answer:
            raise UserError(f"pick an answer to “{q['question']}” to keep what you typed beside it")
        now = q["answer"] or {}
        if (answer or None) == now.get("answer") and (detail if answer else None) == now.get("detail"):
            continue  # unchanged, or still unanswered
        entry = {"answer": answer, **({"detail": detail} if detail else {})}
        changed[q["key"]] = {"question": q["question"], **entry} if q["source"] == "history" else entry
        if detail:
            details[f"note beside “{q['question']}”"] = detail
    _clean(root, details)
    return changed


def _form_labs(form: dict, book: Book, profile, issue: dict, cache_db: Path | None) -> dict:
    """The lab choice a post makes. Ticks count only with `picked`; each must be one of the profile's tests in the cache
    (`evidence.lab_tests`) or one the issue's choice already holds."""
    from diagnoser import evidence

    scope = str(form.get("labs_scope") or "")
    if scope not in LAB_SCOPES:
        raise UserError("choose every test, or only the tests you tick")
    per_test = _form_int(form, "labs_per_test", "number of results per test", (1, LABS_PER_TEST_MAX))
    if per_test is None:
        raise UserError("give how many of each test's newest results the differential sees")
    if scope == "every":
        return {"scope": scope, "per_test": per_test, "tests": None}
    ticked = form.get("tests") or []
    keys = {lab_key(t) for t in ([ticked] if isinstance(ticked, str) else ticked) if isinstance(t, str) and t.strip()}
    if not keys:
        raise UserError("tick at least one test, or choose every test")
    known = {t["key"] for t in evidence.cached_lab_tests(cache_db, profile) or []}
    known |= set((book.labs.get((profile, issue["issue_id"])) or {}).get("tests") or ())
    if keys - known:
        raise UserError("a ticked test isn't one of this profile's tests; reload the page")
    return {"scope": scope, "per_test": per_test, "tests": sorted(keys)}


def labs_of(book: Book, profile, issue_id: str) -> dict:
    """The issue's choice of labs for a differential: `scope`, `per_test`, `tests`, and `set` (whether the owner chose)."""
    c = book.labs.get((profile, issue_id))
    if c is None:
        return {"scope": "every", "per_test": LABS_PER_TEST, "tests": None, "set": False}
    return {"scope": c["scope"], "per_test": c["per_test"], "tests": c["tests"], "set": True}


def labs_said(choice: dict) -> str:
    """A lab choice in words, for the issue's history and its timeline chart. A pick gives its number of tests, not their names."""
    n, per = len(choice["tests"] or ()), choice["per_test"]
    which = "every test" if choice["scope"] == "every" else f"{n} test{'' if n == 1 else 's'} you picked"
    return f"{which}, the newest {'result' if per == 1 else f'{per} results'} of each"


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
        raise UserError(f"{not_yet(day.isoformat(), today.isoformat())}. A check-in is about today or a day before it")
    if (today - day).days > BACKDATE_DAYS:
        raise UserError(f"a check-in can be dated at most {BACKDATE_DAYS} days back")
    return day.isoformat()


def checkin_event(root: Path, issue_id: str, form: dict, day: str | None = None, **extra) -> dict:
    """The `checkin_logged` event a check-in form makes, its text checked for identifiers. `day` is set by the caller when
    it isn't the form's to say; `extra` goes on the event (a quick note's `via`, `response_id` and `resolves`, or a Home
    quick note's `form_id`)."""
    fields = {k: _form_text(form, k, NOTE_MAX if k == "notes" else TEXT_MAX)
              for k in ("character", "triggers", "helped", "function_note", "treatment", "notes")}
    signs = safety_rules.form_signs(form)
    severity = None if form.get("severity_omit") == "1" else _form_int(form, "severity", "severity", SEVERITY)
    stiffness = _form_int(form, "stiffness", "stiffness (minutes)")
    if severity is None and stiffness is None and not any(fields.values()) and not signs:
        raise UserError("fill in at least one field of the check-in")
    _clean(root, fields)
    return events.new(CHECKIN, issue_id=issue_id, local_date=day or _checkin_day(form), severity=severity, stiffness=stiffness,
                      signs=signs or None, **fields, **extra)


PRESSED_TWICE = 30  # seconds within which the same check-in again is a second press: a press can wait for the first one's database update


def already_logged(root: Path, profile: str, book: Book, checkin: dict) -> str | None:
    """The id of the check-in this one repeats (a second press of the button), still on the log; None otherwise. It repeats
    one with every answer the same that the same form made, whenever that was, or that was saved within `PRESSED_TWICE`
    seconds. A form sent again with something changed, or after an Undo, is a new check-in."""
    def said(ev: dict) -> dict:
        return {k: v for k, v in ev.items() if k not in ("id", "ts", "form_id")}

    def same_press(ev: dict) -> bool:
        if checkin.get("form_id") and ev.get("form_id") == checkin["form_id"]:
            return True
        try:
            return abs((datetime.fromisoformat(events.now()) - datetime.fromisoformat(ev["ts"])).total_seconds()) <= PRESSED_TWICE
        except (KeyError, TypeError, ValueError):
            return False

    return next((ev["id"] for _, ev in events.read(root, (CHECKIN,), profile)
                 if said(ev) == said(checkin) and same_press(ev) and book.find_checkin(profile, ev.get("id"))), None)


def _write(root: Path, book: Book, profile: str, machine: str, out: list[dict], *evs: dict) -> None:
    """Append the events, in order, once all of them are known to fit."""
    from diagnoser.medications import _stamps

    try:
        book.check(profile, *evs)
    except Skip as exc:
        raise UserError(str(exc)) from None
    for ev, ts in zip(evs, _stamps(root, profile, len(evs), REPLAY_KINDS), strict=True):
        ev["ts"] = ts
        events.append(root, profile, machine, ev)
        out.append(ev)


def note_on_a_new_issue(root: Path, profile: str, form: dict, machine: str, form_id: str) -> str:
    """Home's quick note when no issue fits it: a new issue under the name the form gives, and the note as its first
    check-in, checked and written as one save. The issue's id comes from the form's, so a second press adds nothing.
    Returns the check-in's id."""
    title = _form_text(form, "title", required="give the new issue a short name")
    _clean(root, {"title": title})
    book, issue_id = load(root, profile), f"is-{form_id}"
    checkin = checkin_event(root, issue_id, form, None, form_id=form_id)
    if (had := already_logged(root, profile, book, checkin)) is not None:
        return had
    new = [] if (profile, issue_id) in book.issues else [events.new(REPORTED, issue_id=issue_id, issue=title)]
    _write(root, book, profile, machine, [], *new, checkin)
    return checkin["id"]


def act(root: Path, profile: str, form: dict, machine: str, written: list[dict] | None = None, cache_db: Path | None = None,
        from_condition: dict | None = None) -> str:
    """Apply one form post; returns the message key, and puts the event written in `written`. Raises UserError with a reason the page shows.
    `cache_db` is where a lab pick's ticks are checked against the profile's tests; `tests` in `form` is the list of ticks.
    `from_condition` is the paper's line a new issue was added from, which only `paper_diagnoses.answer` knows."""
    out: list[dict] = written if written is not None else []
    book = load(root, profile)
    action = form.get("action")
    if action == "create":
        fields = {"title": _form_text(form, "title", required="give the issue a title"), "body_site": _form_text(form, "body_site"),
                  "notes": _form_text(form, "notes", NOTE_MAX)}
        onset, system = _form_onset(form), _form_system(form)
        ended, over = _form_ended(form), form.get("over") == "1"
        if ended and not over:
            raise UserError("you gave the day it ended; pick “It's over” as well, or leave the end empty")
        _clean(root, fields)
        symptom = None
        if form.get("symptom_doc"):  # started from a document's symptom
            from diagnoser import symptom_links

            symptom = symptom_links.picked(root, profile, book, form)
        issue_id = f"is-{secrets.token_hex(8)}"
        evs = [events.new(REPORTED, issue_id=issue_id, issue=fields["title"], body_site=fields["body_site"],
                          onset=onset, notes=fields["notes"], body_system=system, from_symptom=symptom, from_condition=from_condition)]
        if over:
            evs.append(events.new(CLOSED, issue_id=issue_id, ended=ended))
        _write(root, book, profile, machine, out, *evs)
        return "issue_created_closed" if over else "issue_created"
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
                        if action in ("update", "close", "reopen", "checkin", "attach_checkin", "add_papers", "remove_paper", "answer",
                                      "dismiss_ask", "labs", "attach_symptom", "detach_symptom") else "unknown action")
    if action == "attach_symptom":
        from diagnoser import symptom_links

        _write(root, book, profile, machine, out,
               events.new(SYMPTOM_ATTACHED, issue_id=issue_id, **symptom_links.picked(root, profile, book, form)))
        return "symptom_attached"
    if action == "detach_symptom":
        from diagnoser import symptom_links

        _write(root, book, profile, machine, out,
               *(events.new(SYMPTOM_DETACHED, issue_id=issue_id, **named) for named in symptom_links.linked(root, profile, book, issue_id, form)))
        return "symptom_detached"
    if action == "labs":
        choice = _form_labs(form, book, profile, issue, cache_db)
        if choice == {k: v for k, v in labs_of(book, profile, issue_id).items() if k != "set"}:
            return "unchanged"
        _write(root, book, profile, machine, out, events.new(LABS_CHOSEN, issue_id=issue_id, **choice))
        return "labs_chosen"
    if action == "answer":
        changed = _answers(root, book, profile, issue, form)
        if not changed:
            return "unchanged"
        _write(root, book, profile, machine, out, events.new(ANSWERED, issue_id=issue_id, answers=changed))
        return "answers_saved"
    if action == "dismiss_ask":
        ask = book.asks.get((profile, str(form.get("ask_id") or "")))
        if ask is None or ask["issue_id"] != issue_id or ask["dismissed"]:
            raise UserError("those questions aren't open on this issue; reload the page")
        _write(root, book, profile, machine, out, events.new(ASK_DISMISSED, ask_id=ask["ask_id"]))
        return "ask_dismissed"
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
        onset = _form_onset(form, issue["onset"])
        _clean(root, fields)
        new = {"issue": fields["title"], "body_site": fields["body_site"], "onset": onset, "notes": fields["notes"]}
        old = {"issue": issue["title"], "body_site": issue["body_site"], "onset": issue["onset"], "notes": issue["notes"]}
        if "body_system" in form:  # an older page that doesn't send it leaves it as it is
            new["body_system"], old["body_system"] = _form_system(form), issue["body_system"]
        changed = {k: (v or "") for k, v in new.items() if v != old[k]}
        if not changed:
            return "unchanged"
        _write(root, book, profile, machine, out, events.new(UPDATED, issue_id=issue_id, **changed))
        return "issue_updated"
    if action in ("close", "reopen"):
        reason, ended = _form_text(form, "reason"), _form_ended(form) if action == "close" else None
        _clean(root, {"reason": reason})
        _write(root, book, profile, machine, out,
               events.new(CLOSED if action == "close" else REOPENED, issue_id=issue_id, reason=reason, ended=ended))
        return "issue_closed" if action == "close" else "issue_reopened"
    if action == "checkin":
        checkin = checkin_event(root, issue_id, form)
        if (had := already_logged(root, profile, book, checkin)) is None:
            _write(root, book, profile, machine, out, checkin)
        else:
            out.append({"id": had})  # the page's Undo is for the one that stands
        return "checkin_logged"
    if action == "attach_checkin":
        checkin_id = str(form.get("checkin_id") or "").strip()
        if not checkin_id or not any(c.get("event_id") == checkin_id for c in book.unmatched):
            raise UserError("that check-in isn't waiting for an issue; reload the page")
        _write(root, book, profile, machine, out, events.new(CHECKIN_ATTACHED, issue_id=issue_id, checkin_id=checkin_id))
        return "checkin_attached"
    raise UserError("unknown action")


def safety_model(book: Book, profile: str) -> dict:
    """The check-in's warning-sign boxes for the page, and how many red-flag rules are in force for the person."""
    rules = redflags.RULES if book.rules is None else book.rules
    mine = book.safety.get(profile)
    return {"groups": safety_rules.SIGN_GROUPS, "labels": safety_rules.SIGNS, "field": safety_rules.SIGN_FIELD,
            "title": safety_rules.SIGNS_TITLE, "hint": safety_rules.SIGNS_HINT,
            "in_force": len(rules) + (len(mine.flags) if mine else 0)}


def _timeline(book: Book, issue_id: str) -> list[dict]:
    """The issue's history and check-ins, newest first, at most `TIMELINE_SHOWN`."""
    rows = [{"kind": "change", **h, "labs": labs_said(h["labs"]) if h["labs"] else None} for h in book.history if h["issue_id"] == issue_id]
    rows += [{"kind": "checkin", **c} for c in book.checkins if c["issue_id"] == issue_id]
    rows.sort(key=lambda r: (day_of(r), r["ts"], r["pos"]), reverse=True)
    return rows[:TIMELINE_SHOWN]


def _labs_model(choice: dict, tests: list[dict] | None) -> dict:
    """The issue's lab choice for the page: the choice, the tick list (`rows`, each `ticked` when the pick names it), the
    picked keys no test in the cache answers to now (`missing`), and how many tests are picked."""
    picked = set(choice["tests"] or ())
    rows = [t | {"ticked": bool(picked & t["names"]), "code": t["test"] if t["key"] != lab_key(t["name"]) else None} for t in tests or []]
    found = set().union(*(t["names"] for t in tests)) if tests else set()
    missing = sorted(picked - found)
    return choice | {"rows": rows, "missing": missing, "picked": sum(1 for r in rows if r["ticked"]) + len(missing)}


def page_model(root: Path, profile: str, cache_db: Path | None = None) -> dict:
    from diagnoser import evidence, literature, paper_diagnoses, symptom_links

    book = load(root, profile)
    told, (letters, naming) = symptom_links.by_issue(root, profile, book), paper_diagnoses.for_issues(root, profile, book)
    tests = evidence.cached_lab_tests(cache_db, profile)  # the tick list for a lab pick: the profile's tests as the cache names them
    papers = literature.owner_papers(root, profile)
    mine = [i for i in book.issues.values() if i["profile"] == profile]
    mine.sort(key=lambda i: (i["title"].casefold(), i["issue_id"]))
    titles = {i["issue_id"]: i["title"] for i in mine}
    decided = book.safety.get(profile)
    flare_rule = safety_rules.flare_rule(decided)
    unread = bool(book.files_skipped or events.problem(root, profile))
    unsure = unread or bool(book.skipped_checkins.get(profile))
    waiting = sum(1 for c in book.unmatched if c["severity_0_10"] is not None)
    out_active, out_closed = [], []
    for i in mine:
        cs = [c for c in book.ordered_checkins() if c["issue_id"] == i["issue_id"]]
        shown = shown_questions(book, profile, i)
        history = [q for q in shown if q["source"] == "history"]
        asks: dict[str, list[dict]] = {}
        for q in shown:
            if q["source"] == "clarify":
                asks.setdefault(q["ask_id"], []).append(q)
        checkin = history_form.checkin_system(i["body_system"])
        own = {f: checkin_form.past_words(cs, f) for f in checkin_form.WORD_FIELDS}  # the words this issue's check-ins used
        row = {"issue": i, "checkins": len(cs), "last": cs[-1] if cs else None, "last_day": day_of(cs[-1]) if cs else None,
               "signs_unread": [t for c in cs for t in c["signs_unread"]],  # a closed issue's row shows no timeline to read them in
               "timeline": _timeline(book, i["issue_id"]), "papers": papers.get(i["issue_id"], []), "symptoms": told.get(i["issue_id"], []), "letters": letters.get(i["issue_id"], []),
               "system": history_form.system(i["body_system"]), "checkin": checkin, "own_words": own,
               "chips": {f: checkin_form.with_own_words(own[f], getattr(checkin, f)) for f in checkin_form.WORD_FIELDS},
               "history": history, "answered": sum(1 for q in history if q["answer"]),
               "crisis": history_form.crisis_for(i["body_system"], book.answers.get((profile, i["issue_id"]), {})),
               "asks": [{"ask_id": k, "questions": v, "open": sum(1 for q in v if not q["answer"])} for k, v in asks.items()],
               "labs": _labs_model(labs_of(book, profile, i["issue_id"]), tests),
               "flare": flare.view(flare_rule, cs, day_of, unsure, waiting) if flare_rule else None}
        (out_active if i["status"] == "active" else out_closed).append(row)
    unmatched: dict[str, dict] = {}
    for c in book.unmatched:
        if c["name"]:
            u = unmatched.setdefault(c["name"].casefold(), {"name": c["name"], "count": 0, "last": "", "signs_unread": []})
            u["count"] += 1
            u["signs_unread"] += c["signs_unread"]
            u["last"] = max(u["last"], day_of(c))
    flags = [h | {"banner": h.get("banner") or redflags.banner(h["rule_id"], book.rules), "title": titles.get(h["issue_id"] or "", "")}
             for h in book.open_hits(profile)]
    return {"active": out_active, "closed": out_closed,
            "issues": [{"issue_id": i["issue_id"], "title": i["title"], "status": i["status"]} for i in mine],
            "unmatched": sorted(unmatched.values(), key=lambda u: u["name"].casefold()),
            "unnamed": [c for c in book.unmatched if not c["name"]],
            "loose_symptoms": symptom_links.loose(root, profile, book, cache_db), "diagnosis_papers": naming,
            "rules_unread": unread or bool(decided and decided.skipped),  # a rule the owner accepted may be missing or out of date
            "files_skipped": book.files_skipped, "files_said": events.files_said(book.files_skipped),
            "flags": flags, "safety": safety_model(book, profile), "skipped": book.skipped, "severity": SEVERITY,
            "today": date.today().isoformat(), "backdate_min": date.fromordinal(date.today().toordinal() - BACKDATE_DAYS).isoformat(),
            "q": checkin_form.BY_KEY,  # the check-in's labels, shared with the phone Form; each issue's chips: its words, then its system's
            "systems": history_form.SYSTEMS, "not_sure": history_form.NOT_SURE,
            "lab_tests_read": tests is not None, "labs_default": LABS_PER_TEST, "labs_max": LABS_PER_TEST_MAX}


def active_titles(root: Path) -> dict[str, list[str]]:
    """Each profile's active issue titles, for the phone Form's Issue dropdown."""
    book = replay(events.read(root, ISSUE_KINDS))
    out: dict[str, list[str]] = {}
    for i in book.issues.values():
        if i["status"] == "active":
            out.setdefault(str(i["profile"]), []).append(i["title"])
    return {p: sorted(v, key=str.casefold) for p, v in sorted(out.items())}


def active_systems(root: Path) -> dict[str, list[str | None]]:
    """Each profile's active issues' body systems (None for an issue with none), for the phone Form's check-in choices."""
    book = replay(events.read(root, ISSUE_KINDS))
    out: dict[str, set] = {}
    for i in book.issues.values():
        if i["status"] == "active":
            out.setdefault(str(i["profile"]), set()).add(i["body_system"])
    return {p: sorted(v, key=lambda k: k or "") for p, v in sorted(out.items())}


def active_words(root: Path, keep: Callable[[str], bool] | None = None) -> dict[str, dict[str, list[str]]]:
    """Each profile's own check-in words across its active issues (`checkin_form.past_words`, `keep` screening each),
    for the phone Form's check-in choices: profile -> question -> words. A closed issue's words aren't offered."""
    book = replay(events.read(root, ISSUE_KINDS))
    active = {(str(i["profile"]), i["issue_id"]) for i in book.issues.values() if i["status"] == "active"}
    by: dict[str, list[dict]] = {}
    for c in book.ordered_checkins():
        if (str(c.get("profile")), c["issue_id"]) in active:
            by.setdefault(str(c["profile"]), []).append(c)
    return {p: {f: checkin_form.past_words(cs, f, keep=keep) for f in checkin_form.WORD_FIELDS} for p, cs in sorted(by.items())}
