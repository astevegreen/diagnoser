"""A paper's medicine lines beside the person's list (owner, 26 Dec 2026): the step after Verify.

The app never works out what a line means for the list. It shows every medicine line of a paper as it was read, stops
and directions included, and says of one only that it is **word for word the same as the list**, where it is. The
person says what each of the others is, and names the medicine on the list; the app only puts the entries with the
same name first, and never picks one.

**As read isn't as printed.** The reader can get a number wrong, or a stop as a start, with no mark. So a line is never
called the paper's own words: it stands beside its picture (the row's crop, or the page), or a note's own lines, and the person is asked to
compare the two before each button. A mark Review had on the same words is shown again (`marks`), and leaves the boxes empty.

The answers:

- `now`: "I take this now": a new entry, or one taken before, started again;
- `change`: "My dose changed": the whole new dose of an entry they pick. Its first start stays;
- `stop`: "I stopped this": the stop of an entry they pick;
- `listed`: "It's already on my list": nothing changes;
- `leave`: "Leave my list as it is": nothing changes.

**Lines** are the rows of `record_med_mentions`, so a clinic paper, a note and a health-record (FHIR) import go the same
way. Lines of one paper with the same words, dose, directions and place are one line, counted. A line is known by a hash of those
words, so one corrected on Review is asked again.

**Answers** are the events the Medications page writes (`regimen.py`), then a `reconciliation_answered` event with the
key `paper_line:<doc_id>:<hash>`, the item, one of the actions an older version knows, and `choice` (above). An older version
resolves nothing by that key and opens the records as before. For its queue, and for the counts made from
the queue, the answer to the open question about the same line is written with it (`reconcile.py`), marked `paper_line`.

A line needs no answer (`status`) when:

- `same`: its name, dose and directions are, but for capitals and spaces, those of an entry being taken now, or of what the
  entry said on the paper's date (so an old paper doesn't come back after each dose change);
- `answered`: it was answered here, on this paper;
- `carried`: the same words were answered on another paper with an entry, and nothing was logged on that entry since. "Leave my
  list as it is" isn't carried: it is about one paper;
- `before`: an older version's question about it was answered.

A form is shown twice. The first press checks it and shows a page with what will change, on one button; nothing is
saved until that is pressed (`plan`, `save`). A save is refused when the entry, or the answer, isn't what that page showed;
the same form sent twice saves once. Each answer is saved by itself, so a person can stop after any of them; the page then
lists what they changed (`Line.did`), read from the events that name the line.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from diagnoser import events, medications, reconcile, regimen, rowkey
from diagnoser.allergy_log import day_words
from diagnoser.dates import date_precision, is_iso_day, resolve_date_form
from diagnoser.errors import UserError
from diagnoser.pages import LINE_KINDS
from diagnoser.rxnorm import fold

KEY = "paper_line"
# choice -> the reconciliation action an older version reads (reconcile.ACTIONS)
CHOICES = {"now": "add", "change": "link", "stop": "link", "listed": "link", "leave": "dismiss"}
NOT_SURE = "not sure"  # the answer to "How often?" that leaves it out
_NO_DOSE = medications._dose_text({})
_REASON = "answered with the paper's medicine lines"
_WAITING = "waiting"
_CHANGES = (regimen.STARTED, regimen.CHANGED, regimen.STOPPED, regimen.PLANNED)
MESSAGES = {
    "paper_verified": ("ok", "Checked and saved. Next, the medicines on it."),
    "paper_added": ("ok", "Added to your list."),
    "paper_changed": ("ok", "Saved. Your list has the new dose, and keeps the old one in its history."),
    "paper_stopped": ("ok", "Saved. It is off your list of what you take now, and kept under Past medications."),
    "paper_listed": ("ok", "Saved. Your list stays as it is."),
    "paper_left": ("ok", "Saved. Your list stays as it is."),
    "papers_left": ("ok", "Saved. Your list stays as it is, and those papers are settled."),
    "papers_none": ("warn", "Nothing was saved: those lines were settled already."),
}


class Moved(UserError):
    """The line isn't on the paper any more, or was answered since the page was shown: the paper's page says so."""


# ---- the lines ----------------------------------------------------------------------------------


@dataclass
class Line:
    doc_id: str
    id: str
    name: str
    dose: str | None
    sig: str | None
    context: str | None
    day: str | None  # the paper's date
    pages: list[int] = field(default_factory=list)
    count: int = 1
    positions: set[int] = field(default_factory=set)
    mentions: set[int] = field(default_factory=set)
    status: str = _WAITING
    item_id: str | None = None  # the entry it is the same as, or was answered with
    choice: str | None = None  # what was answered (`answered`, `carried`)
    then: bool = False  # `same` as the list had it on the paper's date, not now
    seen: str = ""  # the id of the latest answer
    places: list[tuple[int, int]] = field(default_factory=list)  # a text's (first, last) lines
    marks: list[str] = field(default_factory=list)  # what Review doubted about these words
    did: str = ""  # what its answer changed on the list

    @property
    def key(self) -> str:
        return f"{KEY}:{self.doc_id}:{self.id}"

    @property
    def waiting(self) -> bool:
        return self.status == _WAITING

    @property
    def again(self) -> bool:
        """Whether it can be answered (again): an answer that changed the list is put right on Medications."""
        return self.status != "answered" or self.choice in ("listed", "leave")


@dataclass
class Paper:
    doc_id: str
    doc_type: str | None
    day: str | None
    kind: str  # the document's `source_kind`
    lines: list[Line] = field(default_factory=list)

    @property
    def waiting(self) -> list[Line]:
        return [x for x in self.lines if x.waiting]

    @property
    def images(self) -> bool:
        """Whether it has pages to show."""
        return self.kind != "fhir" and self.kind not in LINE_KINDS

    @property
    def changed(self) -> list[Line]:
        return [x for x in self.lines if x.did]

    @property
    def settled(self) -> list[Line]:
        return [x for x in self.lines if not x.waiting and x.status != "same"]

    @property
    def same(self) -> list[Line]:
        return [x for x in self.lines if x.status == "same"]


def _squash(text) -> str:
    return " ".join(str(text or "").casefold().split())


def line_id(name, dose, sig, context) -> str:
    text = json.dumps([_squash(v) for v in (name, dose, sig, context)], ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _holds(text: str, part: str) -> bool:
    """Whether `part` stands in `text` as whole words."""
    return bool(part) and re.search(rf"(?<!\S){re.escape(part)}(?!\S)", text) is not None


def _said(name, dose, *rest) -> set[str]:
    """The words of a name, a dose and what follows, each as one text; a dose the name holds already may stand once."""
    name, dose = _squash(name), _squash(dose)
    tail = [_squash(r) for r in rest]
    out = {" ".join(x for x in (name, dose, *tail) if x)}
    if _holds(name, dose):
        out.add(" ".join(x for x in (name, *tail) if x))
    return out


def _list_words(item: dict, piece: dict) -> set[str]:
    """An entry as the list words it, with its form where it has one, before or after the dose."""
    amount = medications._dose_text(piece | {"frequency": None}) if piece.get("dose_amount") is not None or piece.get("dose_unit") else ""
    often = medications._dose_text(piece | {"dose_amount": None, "dose_unit": None}) if piece.get("frequency") else ""
    form = item.get("form_route")
    if not form:
        return _said(item["name_entered"], amount, often)
    return _said(item["name_entered"], amount, form, often) | _said(f"{item['name_entered']} {form}", amount, often)


class _List:
    """The person's list, for comparing lines with it."""

    def __init__(self, log: regimen.Log, profile: str, today: str):
        self.log, self.today = log, today
        self.items = {k: v for k, v in log.items.items() if v["profile"] == profile}
        self.now = {k: log.state(k, today) for k in self.items}
        self.pieces = [p for p in log.effective() if p["item_id"] in self.items]

    def same(self, line: Line) -> tuple[str, bool] | None:
        """(the entry a line is word for word the same as, whether only on the paper's date), or None."""
        if line.context == "stopped":
            return None
        words = _said(line.name, line.dose, line.sig)
        for item_id, (state, piece) in self.now.items():
            if state == "current" and words & _list_words(self.items[item_id], piece):
                return item_id, False
        if is_iso_day(line.day):
            for p in self.pieces:
                began = p["start_precision"] != "unknown" and regimen.bounds(p["start_date"], p["start_precision"])[1] <= line.day
                over = p["stop_precision"] is not None and regimen.bounds(p["stop_date"], p["stop_precision"])[0] <= line.day
                if began and not over and words & _list_words(self.items[p["item_id"]], p):
                    return p["item_id"], True
        return None


def _rows(conn: sqlite3.Connection, profile: str) -> list[tuple]:
    try:
        return [tuple(r) for r in conn.execute(
            """SELECT m.id, m.doc_id, m.page, COALESCE(m.doc_date, d.doc_date), m.name_raw, m.dose_raw, m.sig_raw, m.context,
                      d.doc_type, d.doc_date, d.source_kind, d.verified_at, m.line, m.line_end,
                      ROW_NUMBER() OVER (PARTITION BY m.doc_id ORDER BY m.id) - 1
               FROM record_med_mentions m JOIN documents d USING (doc_id) JOIN profiles p ON p.profile_id = d.profile_id
               WHERE p.token = ? ORDER BY m.id""", (profile,))]
    except sqlite3.OperationalError:
        return []  # a cache from before these tables: the next Update database makes them


def read(conn: sqlite3.Connection, root: Path, profile: str, log: regimen.Log | None = None, today: str | None = None) -> list[Paper]:
    """The profile's papers that name a medicine, newest first, each with its lines and how each stands. The lines are the
    cache's; the list and the answers are read from the event files."""
    papers: dict[str, Paper] = {}
    lines: dict[tuple[str, str], Line] = {}
    verified: dict[str, str] = {}
    for mid, doc_id, page, day, name, dose, sig, context, doc_type, doc_date, source_kind, verified_at, first, last, n in _rows(conn, profile):
        if context == "allergy":
            continue
        verified[doc_id] = str(verified_at or "")
        paper = papers.setdefault(doc_id, Paper(doc_id, doc_type, doc_date, source_kind or ""))
        lid = line_id(name, dose, sig, context)
        line = lines.get((doc_id, lid))
        if line is None:
            line = lines[doc_id, lid] = Line(doc_id, lid, name, dose, sig, context, day, count=0)
            paper.lines.append(line)
        line.count += 1
        line.positions.add(n)
        line.mentions.add(mid)
        if page and page not in line.pages:
            line.pages.append(page)
        if first and (first, last or first) not in line.places:
            line.places.append((first, last or first))
    if not papers:
        return []
    today = today or date.today().isoformat()
    log = log if log is not None else medications.load(root, profile)
    _settle(conn, root, profile, _List(log, profile, today), lines, verified)
    return sorted(papers.values(), key=lambda p: (p.day or "", p.doc_id), reverse=True)


def _settle(conn: sqlite3.Connection, root: Path, profile: str, mine: _List, lines: dict[tuple[str, str], Line], verified: dict[str, str]) -> None:
    """Set how each line stands (module docstring)."""
    answers = [ev for _, ev in events.read(root, (reconcile.ANSWERED,), profile) if isinstance(ev.get("key"), str) and ev.get("action") in reconcile.ACTIONS]
    own: dict[tuple[str, str], dict] = {}
    words: dict[str, dict] = {}  # line id -> the latest answer to those words, on any paper
    for ev in answers:
        parts = ev["key"].split(":")
        if len(parts) == 3 and parts[0] == KEY and ev.get("choice") in CHOICES:
            own[parts[1], parts[2]] = words[parts[2]] = ev
    touched: dict[str, str] = {}
    for _, ev in events.read(root, _CHANGES, profile):
        touched[str(ev.get("item_id"))] = max(touched.get(str(ev.get("item_id")), ""), str(ev.get("ts", "")))
    before = _answered_before(conn, profile, answers)
    for (doc_id, lid), line in lines.items():
        ev = own.get((doc_id, lid))
        if ev is not None:
            line.status, line.choice, line.item_id, line.seen = "answered", ev["choice"], ev.get("item_id"), str(ev.get("id") or "")
        elif (hit := mine.same(line)) is not None:
            line.status, (line.item_id, line.then) = "same", hit
        elif _still_holds(words.get(lid), mine, touched):
            line.status, line.choice, line.item_id = "carried", words[lid]["choice"], words[lid]["item_id"]
        elif before(line, verified[doc_id]):
            line.status = "before"


def _still_holds(ev: dict | None, mine: _List, touched: dict[str, str]) -> bool:
    """Whether an answer to the same words on another paper still says how the list stands: it named an entry, nothing was logged
    on that entry since, and the entry is still taken (or, for a stop, isn't)."""
    if ev is None or ev["choice"] == "leave" or ev.get("item_id") not in mine.items:
        return False
    if touched.get(ev["item_id"], "") > str(ev.get("ts", "")):
        return False
    taken = mine.now[ev["item_id"]][0] in ("current", "planned")
    return taken != (ev["choice"] == "stop")


def _answered_before(conn: sqlite3.Connection, profile: str, answers: list[dict]) -> Callable[[Line, str], bool]:
    """Whether a question an older version asked about a line was answered: about that very row, or about its name (which
    settled the papers in by then, less a row it still had a question about)."""
    old = [ev for ev in answers if KEY not in ev and not ev["key"].startswith(f"{KEY}:")]
    names: dict[str, str] = {}
    rows: set[tuple[str, int]] = set()
    try:
        resolver = rowkey.Resolver(conn, "med_mentions") if any("row_key" in ev for ev in old) else None
        pid = conn.execute("SELECT profile_id FROM profiles WHERE token = ?", (profile,)).fetchone()[0]
        asked = {r[0] for r in conn.execute("SELECT mention_id FROM reconciliation_items WHERE status = 'open' AND kind IN (?, ?)", regimen.POSITIONAL_KEYS)}
    except sqlite3.OperationalError:
        return lambda line, verified_at: False
    for ev in old:
        parts = ev["key"].split(":", 2)
        if parts[0] == "unlogged_mention" and len(parts) == 3 and parts[1] == profile:
            names[parts[2]] = max(names.get(parts[2], ""), str(ev.get("ts", "")))
        elif at := reconcile._mention(ev["key"]):
            n = resolver.position({"doc_id": at[1], "row_key": ev["row_key"]}, pid) if resolver and "row_key" in ev else at[2] if "row_key" not in ev else None
            if n is not None:
                rows.add((at[1], n))

    def answered(line: Line, verified_at: str) -> bool:
        if any((line.doc_id, n) in rows for n in line.positions):
            return True
        return bool(verified_at) and verified_at <= names.get(fold(line.name), "") and not line.mentions & asked

    return answered


def papers(cache_db: Path | None, root: Path, profile: str, log: regimen.Log | None = None, today: str | None = None) -> list[Paper]:
    from diagnoser.trends import open_cache

    conn = open_cache(cache_db) if cache_db else None
    if conn is None:
        return []
    try:
        return read(conn, root, profile, log, today)
    finally:
        conn.close()


def waiting_mentions(conn: sqlite3.Connection, root: Path, profile: str) -> set[int]:
    """The cache ids of the mentions whose line waits for an answer, for the reconciliation queue."""
    return {m for p in read(conn, root, profile) for x in p.waiting for m in x.mentions}


# ---- the names ----------------------------------------------------------------------------------


# What a name may say beside the medicine: how it is made up, its salt, a unit.
_ASIDE = reconcile.SALT_FORM_WORDS | {
    "tablet", "tablets", "tab", "tabs", "capsule", "capsules", "cap", "caps", "oral", "by", "mouth", "solution", "suspension", "injection",
    "patch", "patches", "cream", "ointment", "gel", "spray", "drops", "inhaler", "xl", "la", "cr", "cd", "dr", "ec", "ir", "extended", "delayed",
    "release", "mg", "mcg", "g", "ml", "iu", "unit", "units", "and", "with", "of", "the",
}


def _core(name: str) -> set[str]:
    words = set(reconcile._words(name).split())
    return {w for w in words if w not in _ASIDE and not w[0].isdigit()} or words


def _namesakes(line: Line, items: dict[str, dict], known: dict[str, set[str]]) -> set[str]:
    """The entries whose name is like the line's: every word that names the one is in the other, by the entry's name, an earlier
    name or an ingredient, or the person answered the same name with it before. Only for putting them first."""
    words, core = set(reconcile._words(line.name).split()), _core(line.name)
    out = set(known.get(fold(line.name), ()))
    for item_id, it in items.items():
        names = [it["name_entered"], *it.get("former_names", ()), *(i["name"] for i in it["rxcui_ingredients"] if len(it["rxcui_ingredients"]) == 1)]
        if any(_core(n) <= words or core <= set(reconcile._words(n).split()) for n in names if n and reconcile._words(n).strip()):
            out.add(item_id)
    return out & set(items)


def _known_names(found: list[Paper]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for p in found:
        for x in p.lines:
            if x.item_id and x.status == "answered":
                out.setdefault(fold(x.name), set()).add(x.item_id)
    return out


# ---- what the pages show ------------------------------------------------------------------------


def marks(root: Path, profile: str, doc_id: str) -> dict[str, list[str]]:
    """line id -> what Review doubts, or doubted, about those very words. Verify keeps the checks beside the rows as they were read
    (review.py), so words the person put right there carry no mark."""
    from diagnoser import review

    out: dict[str, list[str]] = {}
    for path in (review.staging_path(root, profile, doc_id), review.verified_path(root, profile, doc_id)):
        try:
            kept = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(kept, dict):
            continue
        rows, checks = (kept.get("record") or {}).get("med_mentions"), kept.get("checks")
        if checks is None:  # a document read automatically keeps both in its own record
            rows, checks = kept.get("med_mentions"), (kept.get("reading") or {}).get("checks")
        for c in checks or []:
            i = c.get("index") if isinstance(c, dict) and c.get("table") == "med_mentions" else None
            if isinstance(i, int) and isinstance(rows, list) and 0 <= i < len(rows) and isinstance(rows[i], dict):
                said = review.CHECK_LABELS.get(c.get("kind"), str(c.get("kind")).replace("_", " "))
                mine = out.setdefault(line_id(*(rows[i].get(k) for k in ("name_raw", "dose_raw", "sig_raw", "context"))), [])
                if said not in mine:
                    mine.append(said)
    return out


def _changes(root: Path, profile: str, log: regimen.Log) -> dict[str, str]:
    """line key -> what its answer changed on the list, as it was saved."""
    out: dict[str, str] = {}
    dose: dict[str, str] = {}
    new: set[str] = set()
    for _, ev in events.read(root, regimen.EVENT_KINDS, profile):
        item_id, key, kind = str(ev.get("item_id")), str(ev.get("reconciles") or ""), ev["kind"]
        was = dose.get(item_id, "")
        if kind in (regimen.STARTED, regimen.CHANGED):
            dose[item_id] = medications._dose_text(ev)
        if not key.startswith(f"{KEY}:") or item_id not in log.items:
            continue
        name, on = log.items[item_id]["name_entered"], plain_day(ev.get("date"))
        if kind == regimen.ADDED:
            new.add(key)
        elif kind == regimen.STARTED:
            out[key] = f"{name}, {dose[item_id]}: {'added to' if key in new else 'put back on'} your list, {f'since {on}' if on else 'start date not known'}"
        elif kind == regimen.CHANGED:
            out[key] = f"{name}: {dose[item_id]} from {on}{f'. Before that, {was}' if was and was != _NO_DOSE else ''}"
        elif kind == regimen.STOPPED:
            out[key] = f"{name}: off your list, stopped {on}"
    return out


def plain_day(value: str | None) -> str:
    """"28 Feb 2027", "Feb 2027" or "2027"."""
    if date_precision(value) == "month":
        return day_words(f"{value}-01").split(" ", 1)[1]
    return day_words(value) if is_iso_day(value) else str(value or "")


def _entry(mine: _List, item_id: str) -> dict:
    """An entry as the step shows it: its name, form, dose, and since when it is taken, or that it isn't."""
    item = mine.items[item_id]
    state, piece = mine.now[item_id]
    shown = piece or mine.log.open.get(item_id) or next((p for p in reversed(mine.pieces) if p["item_id"] == item_id), None)
    dose = medications._dose_text(shown) if shown else ""
    course = mine.log.course(item_id)
    since = plain_day(course[0]["start_date"]) if course else ""
    plan = mine.log.plan(item_id)
    if state == "current":
        when = f"since {since}" if since else "start date not known"
    elif state == "planned":
        when = "planned, not taken today"
    elif shown and shown["stop_precision"]:
        when = f"stopped {plain_day(shown['stop_date'])}" if shown["stop_date"] else "stopped"
    else:
        when = "not taken now"
    return {
        "item_id": item_id, "name": item["name_entered"], "form": item["form_route"] or "", "dose": dose, "when": when, "state": state,
        "open": state in ("current", "planned") and item_id in mine.log.open, "waits": mine.log.waits(item_id, mine.today),
        "plan": [(plain_day(a), plain_day(b)) for a, b in plan], "piece": shown,
        "shown": f"{item_id}|{state}|{item['name_entered']}|{item['form_route']}|{dose}|{since}|{when}|{plan}",
    }


def entry_text(e: dict) -> str:
    return ", ".join(x for x in (e["name"], e["form"], e["dose"]) if x)


@dataclass
class Step:
    """One paper beside the list."""

    paper: Paper
    entries: dict[str, dict]
    like: dict[str, list[str]]  # line id -> the entries with its name
    log: regimen.Log
    today: str
    papers: list[Paper]

    @property
    def current(self) -> list[dict]:
        return self._sorted(e for e in self.entries.values() if e["state"] in ("current", "planned"))

    @staticmethod
    def _sorted(entries) -> list[dict]:
        return sorted(entries, key=lambda e: (e["name"].casefold(), e["item_id"]))

    def line(self, lid: str) -> Line:
        found = next((x for x in self.paper.lines if x.id == lid), None)
        if found is None:
            raise Moved("that line isn't on this paper any more; here are the lines it has now")
        return found

    @staticmethod
    def token(e: dict) -> str:
        """What a page showed of an entry, so an answer about one that changed since is refused."""
        return _hash(e["shown"])

    def alike(self, line: Line) -> list[dict]:
        return self._sorted(self.entries[i] for i in self.like[line.id])

    def pick(self, line: Line, do: str) -> list[tuple[str, list[dict]]]:
        """The entries a form offers, those with the line's name first: [(heading, entries)]."""
        if do == "now":  # one taken before, under this name
            groups = [("", [e for e in self.alike(line) if not e["open"] and not (e["waits"] and e["waits"][0] == "stop")])]
        else:
            first = self.alike(line)
            offered = [e for e in self._sorted(self.entries.values()) if e["open"] or do == "listed"]
            rest = [e for e in offered if e not in first]
            groups = [("With a name like this one", [e for e in first if e in offered]),
                      ("The others you take now", [e for e in rest if e["open"]]), ("Not taken now", [e for e in rest if not e["open"]])]
        return [(h, es) for h, es in groups if es]


def step(cache_db: Path | None, root: Path, profile: str, doc_id: str, today: str | None = None) -> Step | None:
    """The paper's step, or None when the database has no medicine line of it."""
    today = today or date.today().isoformat()
    log = medications.load(root, profile)
    found = papers(cache_db, root, profile, log, today)
    paper = next((p for p in found if p.doc_id == doc_id), None)
    if paper is None:
        return None
    mine = _List(log, profile, today)
    known = _known_names(found)
    doubts, changed = marks(root, profile, doc_id), _changes(root, profile, log)
    for x in paper.lines:
        x.marks = doubts.get(x.id, [])
        x.did = changed.get(x.key, "") if x.status == "answered" and x.choice in ("now", "change", "stop") else ""
    return Step(paper, {i: _entry(mine, i) for i in mine.items}, {x.id: sorted(_namesakes(x, mine.items, known)) for x in paper.lines},
                log, today, found)


_CONTEXTS = {"med_list": "from a list of medicines", "started": "as a medicine started", "stopped": "as a medicine stopped",
             "prescribed": "as a medicine prescribed"}


def where(line: Line) -> str:
    """What the line was read as standing under; "" when that isn't known."""
    return _CONTEXTS.get(line.context or "", "")


_ONE_DOSE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*([^\W\d_]+(?:/[^\W\d_]+)?)")


def first_fill(line: Line, do: str) -> dict:
    """What a form holds when it opens: what was read, where the record has each in a field of its own. A line with a mark
    leaves the dose to the person."""
    m = None if line.marks else _ONE_DOSE.fullmatch((line.dose or "").strip())
    often = "" if line.marks else _squash(line.sig)
    return {
        "name": line.name if do == "now" else "",
        "dose_amount": m.group(1) if m else "", "dose_unit": m.group(2) if m else "",
        "frequency": often if often in regimen.FREQUENCIES else "",
    }


def paper_day(line: Line, today: str) -> str | None:
    """The paper's date, when it can be the day of a change: known, and not after today."""
    precision = date_precision(line.day)
    return line.day if precision and not regimen.after_today(line.day, precision, today) else None


# ---- the changes --------------------------------------------------------------------------------


@dataclass
class Plan:
    """What a checked form will save, and how the page says it."""

    do: str
    msg: str
    says: str  # the button
    evs: list[dict] = field(default_factory=list)
    item_id: str | None = None
    rows: list[tuple[str, str]] = field(default_factory=list)  # what the check page lists
    notes: list[str] = field(default_factory=list)
    shown: str = ""


def _day(form: dict, line: Line, today: str, unknown_ok: bool, ask: str) -> tuple[str | None, str]:
    pick = form.get("day")
    typed = resolve_date_form(form, "date")
    if typed and pick in (None, "", "other"):
        return medications._date(form, "date", "today")
    if typed:
        raise UserError("you typed a date and also picked another answer for the day; keep one of the two")
    if pick == "paper" and (day := paper_day(line, today)):
        return day, date_precision(day)
    if pick == "today":
        return today, "day"
    if pick == "unknown" and unknown_ok:
        return None, "unknown"
    if pick == "other":
        raise UserError("type the date; a month or a year is enough")
    raise UserError(ask)


def _dose(form: dict) -> dict:
    often = " ".join(str(form.get("frequency") or "").split())
    if not often:
        raise UserError(f"say how often you take it, or pick “{NOT_SURE.capitalize()}”")
    dose = medications._dose(form | {"frequency": "" if often == NOT_SURE else often})
    if dose["dose_unit"] and dose["dose_amount"] is None:
        raise UserError("you gave a unit but no amount; type the amount, or empty the unit")
    if dose["dose_amount"] is not None and not dose["dose_unit"]:
        raise UserError("say what the amount is in, such as mg or tablets")
    return dose


def _chosen(step: Step, form: dict, do: str) -> dict:
    e = step.entries.get(str(form.get("item_id") or ""))
    if e is None:
        raise UserError("pick which medicine on your list it is")
    if do == "listed":
        return e
    if e["waits"]:
        what = "stop" if e["waits"][0] == "stop" else "dose change"
        raise UserError(f"{e['name']} has a {what} saved for {plain_day(e['waits'][1])}; nothing more can be saved for it until then")
    if not e["open"]:
        raise UserError(f"{e['name']} isn't on your list of what you take now; pick another one")
    return e


def _not_too_early(step: Step, e: dict, day: str | None, precision: str) -> None:
    began = step.log.open[e["item_id"]]
    if regimen.bounds(day, precision)[1] < regimen.bounds(began["start_date"], began["start_precision"])[0]:
        raise UserError(f"{plain_day(day)} is before {plain_day(began['start_date'])}, when your list says {e['name']} was started or last "
                        "changed; pick a later day, or leave your list as it is")


def _hash(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def _lost(old: dict, new: dict, line: Line) -> list[str]:
    """What the list held, or the paper says, that the new dose doesn't."""
    out = []
    if old.get("dose_amount") is not None and new["dose_amount"] is None:
        out.append("You left the amount out, so your list won't have one.")
    if old.get("frequency") and not new["frequency"]:
        out.append("You left out how often you take it, so your list won't say.")
    if line.sig and _squash(line.sig) not in _squash(medications._dose_text(new)):
        out.append(f"The paper was also read as saying “{line.sig}”. Your list won't have those words.")
    return out


def plan(root: Path, profile: str, step: Step, line: Line, form: dict) -> Plan:
    """Check a form and say what it would save; writes nothing. Raises UserError with a reason the page shows."""
    do = form.get("do")
    if do == "leave":
        return Plan("leave", "paper_left", "Leave my list as it is")
    if do == "listed":
        e = _chosen(step, form, do)
        return Plan(do, "paper_listed", f"It is {entry_text(e)}", item_id=e["item_id"], shown=step.token(e))
    if do == "now":
        made = _plan_now(root, profile, step, line, form)
    elif do == "change":
        made = _plan_change(root, step, line, form)
    elif do == "stop":
        made = _plan_stop(root, step, line, form)
    else:
        raise UserError("pick one of the answers")
    trial = step.log.copy()
    for ev in made.evs:
        try:
            trial.check(profile, ev)
        except regimen.Skip as exc:
            raise UserError(str(exc)) from None
        trial.apply(profile, ev)
    return made


def _plan_now(root: Path, profile: str, step: Step, line: Line, form: dict) -> Plan:
    before = [e for _, es in step.pick(line, "now") for e in es]
    which = form.get("item_id")
    dose = _dose(form)
    reason = medications._text(form, "reason")
    if before and not which:
        raise UserError("say whether it is new on your list, or one you took before")
    again = step.entries.get(str(which)) if which and which != "new" else None
    if which and which != "new" and again not in before:
        raise UserError("pick one of the medicines shown, or say that it is new on your list")
    evs, typed = [], [reason, *medications._dose_typed(dose)]
    if again is None:
        if not form.get("item_kind"):
            raise UserError("pick what kind of medicine it is")
        added, words = medications.new_item(root, profile, form)
        evs.append(added)
        typed += words
        item_id, name, form_route = added["item_id"], added["name"], added.get("form_route")
    else:
        item_id, name, form_route = again["item_id"], again["name"], again["form"]
    day, precision = _day(form, line, step.today, True, "say when you started, or pick “I don't know”")
    medications._refuse_identifiers(root, typed)
    evs.append(events.new(regimen.STARTED, item_id=item_id, date=day, precision=precision, reason=reason, source="reconciled", **dose))
    said = medications._dose_text(dose)
    since = f"since {plain_day(day)}" if day else "start date not known"
    what = ", ".join(x for x in (name, form_route, said, since) if x)
    notes = _lost({}, dose, line)
    if again is None:
        twins = [e for e in step.entries.values() if e["open"] and fold(e["name"]) == fold(name)]
        like = twins or [e for e in step.alike(line) if e["open"]]
        for e in like:
            notes.insert(0, f"Your list already has {entry_text(e)}. This adds a second entry beside it. If it is the same medicine, go back and pick "
                            "“My dose changed” or “It's already on my list”.")
    return Plan("now", "paper_added", f"{'Put back on my list' if again else 'Add to my list'}: {what}", evs, item_id if again else None, 
                [("Now", "Not on your list of what you take"), ("After", what)], notes, _hash("now", *(e["shown"] for e in ([again] if again else step.alike(line)))))


def _plan_change(root: Path, step: Step, line: Line, form: dict) -> Plan:
    e = _chosen(step, form, "change")
    dose = _dose(form)
    if all(v is None for v in dose.values()):
        raise UserError("give the new dose: how much, how often, or both")
    day, precision = _day(form, line, step.today, False, "say from which day the dose changed")
    _not_too_early(step, e, day, precision)
    medications._refuse_identifiers(root, medications._dose_typed(dose))
    new = medications._dose_text(dose)
    if new == e["dose"]:
        raise UserError(f"your list already says {e['dose']} for {e['name']}; give another dose, or pick “It's already on my list”")
    old = step.log.open[e["item_id"]]
    notes = _lost(old, dose, line)
    if e["plan"]:
        notes.append("Its planned dates stay as they are.")
    ev = events.new(regimen.CHANGED, item_id=e["item_id"], date=day, precision=precision, **dose)
    was = f"from {e['dose']} " if e["dose"] != _NO_DOSE else ""
    return Plan("change", "paper_changed", f"Change {e['name']} {was}to {new} from {plain_day(day)}", [ev], e["item_id"],
                [("Now", f"{entry_text(e)}, {e['when']}"), ("After", f"{', '.join(x for x in (e['name'], e['form'], new) if x)}, from {plain_day(day)}. When you first started stays the same.")],
                notes, step.token(e))


def _plan_stop(root: Path, step: Step, line: Line, form: dict) -> Plan:
    e = _chosen(step, form, "stop")
    day, precision = _day(form, line, step.today, False, "say which was the first day without it")
    _not_too_early(step, e, day, precision)
    reason = medications._text(form, "stop_reason")
    medications._refuse_identifiers(root, [reason])
    side = form.get("side_effect") == "yes"
    ev = events.new(regimen.STOPPED, item_id=e["item_id"], date=day, precision=precision, stop_reason=reason, side_effect=side)
    after = f"Off your list of what you take. Under Past medications: stopped {plain_day(day)}"
    after += "".join([", because of a side effect" if side else "", f" ({reason})" if reason else ""])
    return Plan("stop", "paper_stopped", f"Take {entry_text(e)} off my list, stopped {plain_day(day)}", [ev], e["item_id"],
                [("Now", f"{entry_text(e)}, {e['when']}"), ("After", after)], [], step.token(e))


def save(cache_db: Path | None, root: Path, profile: str, machine: str, step: Step, line: Line, form: dict) -> str:
    """Save a checked form's change and the line's answer; returns the message key. The same form sent twice saves once."""
    if step.log.files_skipped:
        raise UserError(f"{events.files_said(step.log.files_skipped)} just now, so your list may lack something; reload the page in a moment, then try again")
    do = str(form.get("do") or "")
    if (form.get("seen") or "") != line.seen or not line.again:
        same = line.choice == do and (do in ("now", "leave") or line.item_id == form.get("item_id"))
        if same:
            return {"now": "paper_added", "change": "paper_changed", "stop": "paper_stopped", "listed": "paper_listed"}.get(do, "paper_left")
        raise Moved("that line was answered since the page was shown; here is how the paper stands now")
    made = plan(root, profile, step, line, form)
    if do != "leave" and form.get("shown") != made.shown:
        raise UserError("your list has changed since this page was shown; look at it again, then press the button")
    if not made.evs:
        _answer(cache_db, root, profile, machine, [(line, made.item_id)], do)
        return made.msg
    also = _old_questions(cache_db, root, profile, line, do)
    medications._write_answer(root, step.log, profile, machine, line.key, CHOICES[do], made.evs, extra={"choice": do}, also=also,
                              stuck="an earlier try at this line was cut short after it changed {name}; look at your list, then pick “It's already on my list” "
                                    "and {name}")
    return made.msg


def leave_all(cache_db: Path | None, root: Path, profile: str, machine: str, shown: set[tuple[str, str]]) -> int:
    """Answer "Leave my list as it is" for each of these waiting lines, (doc_id, line id) as a page showed them."""
    log = medications.load(root, profile)
    if log.files_skipped:
        raise UserError(f"{events.files_said(log.files_skipped)} just now; reload the page in a moment, then try again")
    found = [(x, None) for p in papers(cache_db, root, profile, log) for x in p.waiting if (x.doc_id, x.id) in shown]
    _answer(cache_db, root, profile, machine, found, "leave")
    return len(found)


def _answer(cache_db: Path | None, root: Path, profile: str, machine: str, found: list[tuple[Line, str | None]], do: str) -> None:
    """Write answers that change nothing on the list, all at one time: no two are about the same line."""
    if not found:
        return
    (ts,) = medications._stamps(root, profile, 1, (reconcile.ANSWERED, *regimen.EVENT_KINDS))
    asked = _open_questions(cache_db, root, profile)
    for line, item_id in found:
        for ev in _old_questions(cache_db, root, profile, line, do, asked)(item_id):
            events.append(root, profile, machine, ev | {"ts": ts})
        events.append(root, profile, machine, events.new(reconcile.ANSWERED, ts, key=line.key, action=CHOICES[do], choice=do, item_id=item_id))


def _open_questions(cache_db: Path | None, root: Path, profile: str) -> list[dict]:
    from diagnoser.trends import open_cache

    conn = open_cache(cache_db) if cache_db else None
    if conn is None:
        return []
    try:
        return [r for r in reconcile.queue_rows(conn, root, profile) if r["kind"] in reconcile.MENTION_KINDS]
    finally:
        conn.close()


def _old_questions(cache_db: Path | None, root: Path, profile: str, line: Line, do: str, asked: list[dict] | None = None) -> Callable[[str | None], list[dict]]:
    """The answers, for the entry the line went to, to the questions the reconciliation queue has open about it, as an older version
    writes them: a name it doesn't know is linked to the entry (or dismissed, when the question was about this line),
    and a question about this very row is dismissed."""
    asked = _open_questions(cache_db, root, profile) if asked is None else asked
    mine = []
    for r in asked:
        at = reconcile._mention(r["key"])
        if at and at[1] == line.doc_id and at[2] in line.positions and r["row_key"]:
            mine.append((r, False))
        elif r["key"] == f"unlogged_mention:{profile}:{fold(line.name)}" and (do != "leave" or r["mention_id"] in line.mentions):
            mine.append((r, True))

    def made(item_id: str | None) -> list[dict]:
        out = []
        for r, by_name in mine:
            action = ("add" if do == "now" else "link") if by_name and item_id else "dismiss"
            out.append(events.new(reconcile.ANSWERED, key=r["key"], action=action, item_id=item_id if action != "dismiss" else None,
                                  reason=_REASON if action == "dismiss" else None, row_key=r["row_key"], **{KEY: line.key}))
        return out

    return made
