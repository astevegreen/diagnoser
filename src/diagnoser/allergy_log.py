"""What the person says of their own allergies on the Briefs page: one they add, or that they have none.

Each is an event, written by the page and never by the CLI. The brief and the page replay the files themselves
(`standing`), so an answer counts at once. `rebuild` copies the added ones into the `allergies` table (`apply`,
`basis` `self`, no document) for search, `query` and `context`. The kinds, each under `events/<profile>/`:

- `allergies_none`: `date` (the local day), "No known allergies". `allergies_none_undone`: `answer` (its event id);
- `allergy_added`: `substance`, optionally `reaction`, `date`. `allergy_removed` and `allergy_restored`: `allergy`
  (the added one's event id).

**When the brief prints NKA** (owner, 25 Dec 2026). Only on the person's own answer, and never beside a recorded
allergy, so `Standing.nka` holds only when

- the answer stands. An allergy added since ends it, and so does one on a paper verified since. When that one is
  taken off, dropped or corrected away, the person is asked again: the old answer doesn't come back by itself;
- no paper holds an allergy, however sure: a row of a verified document (one held back from the records too) or of
  one that waits in Review, or a medicine a document names as an allergy;
- every file that may hold one was read: the event files, the verified documents and the staged ones.

A document that says "no known drug allergies" speaks of drugs alone, so nothing here reads one as the person's answer.
A possible allergy that only an AI suggested is an idea (`ideas.py`), never on a brief, and doesn't count here.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from diagnoser import events, rowkey
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, iter_files

NONE, NONE_UNDONE, ADDED, REMOVED, RESTORED = KINDS = (
    "allergies_none", "allergies_none_undone", "allergy_added", "allergy_removed", "allergy_restored")
_ROW_DROPPED = "row_dropped"  # `rowdrop.KIND`; that module imports the review screen
SUBSTANCE_MAX, REACTION_MAX = 120, 200
# Typed as the name of an allergy, these say there is none.
_SAYS_NONE = re.compile(r"(?:none|no|nil|n/?a|nkd?a|(?:no|none)\s+(?:known\s+)?(?:drug\s+|food\s+|medicine\s+|medication\s+)?(?:allerg(?:y|ies)|known))\W*", re.IGNORECASE)


@dataclass
class Log:
    added: dict[str, dict] = field(default_factory=dict)  # event id -> {"id", "substance", "reaction", "date"}
    removed: dict[str, dict] = field(default_factory=dict)
    none: dict | None = None  # the standing "No known allergies": {"id", "date"}


@dataclass
class Standing:
    """Where one person's allergies stand now, for the brief and its page."""

    added: list[dict]
    removed: list[dict]
    none: dict | None
    recorded: bool = False  # a verified document holds one
    waiting: bool = False  # one that waits in Review does
    unread: str = ""  # why some files that may hold one couldn't be read

    @property
    def nka(self) -> bool:
        return bool(self.none) and not (self.added or self.recorded or self.waiting or self.unread)

    @property
    def asks(self) -> bool:
        """Whether to ask "Any allergies?": nothing is recorded and the person hasn't said."""
        return not (self.none or self.added or self.recorded or self.waiting)


def _names_allergy(ev: dict) -> bool:
    """Whether a row drop or a correction shows that a document held an allergy row."""
    if ev.get("kind") == _ROW_DROPPED:
        return ev.get("table") == "allergies"
    rows = ev.get("rows")
    return isinstance(rows, dict) and bool(rows.get("allergies"))


def replay(evs: Iterable[dict]) -> Log:
    """What one profile's events leave, in the order given. An entry this version can't use is left out."""
    log = Log()
    for ev in evs:
        kind, ident = ev.get("kind"), ev.get("id")
        if kind == NONE:
            log.none = {"id": str(ident), "date": str(ev.get("date") or str(ev.get("ts"))[:10])}
        elif kind == NONE_UNDONE:
            if log.none and ev.get("answer") == log.none["id"]:
                log.none = None
        elif kind == ADDED:
            log.none = None
            if isinstance(ident, str) and isinstance(ev.get("substance"), str) and ident not in log.removed:
                log.added.setdefault(ident, {"id": ident, "substance": ev["substance"], "reaction": ev.get("reaction"), "date": ev.get("date")})
        elif kind in (REMOVED, RESTORED):
            log.none = None
            source, target = (log.added, log.removed) if kind == REMOVED else (log.removed, log.added)
            if (entry := source.pop(str(ev.get("allergy")), None)) is not None:
                target[entry["id"]] = entry
        elif kind in (_ROW_DROPPED, rowkey.REVISED) and _names_allergy(ev):
            log.none = None
    return log


def load(root: Path, profile: str) -> tuple[Log, str]:
    """(the profile's log, why some of its entries couldn't be read or "")."""
    evs = events.read(root, (*KINDS, _ROW_DROPPED, rowkey.REVISED), profile)
    return replay(ev for _who, ev in evs), events.problem(root, profile)


def _holds(rec: dict, gone: dict[str, set[int]]) -> bool:
    """Whether a record names an allergy on a row that wasn't dropped. Raises on a list this version can't read."""
    for table in ("allergies", "med_mentions"):
        rows = rec.get(table) or []
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValueError(table)
        if any(i not in gone.get(table, set()) and (table == "allergies" or r.get("context") == "allergy") for i, r in enumerate(rows)):
            return True
    return False


def _records(folder: Path) -> tuple[dict[str, dict], int]:
    """({doc_id: its JSON}, how many couldn't be read) for the documents in one folder."""
    out: dict[str, dict] = {}
    bad = 0

    def unlisted(exc: OSError) -> None:
        nonlocal bad
        if not (isinstance(exc, FileNotFoundError) and exc.filename is not None and Path(exc.filename) == folder):
            bad += 1  # no document yet when the folder itself isn't there

    for rel, path in iter_files(folder, onerror=unlisted):
        if not re.fullmatch(rf"{DOC_ID}\.json", rel):
            continue
        try:
            data = json.loads(path.read_bytes())
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            out[rel[:-5]] = data
        else:
            bad += 1
    return out, bad


def _papers(root: Path, profile: str) -> tuple[bool, bool, int]:
    """(a verified document names an allergy, one that waits in Review does, how many files couldn't be read)."""
    from diagnoser import rowdrop

    verified, bad = _records(root / "verified" / profile)
    staged, bad_staged = _records(root / "staging" / profile)
    bad += bad_staged
    gone = rowdrop.dropped_in(root, profile, verified)
    found = [False, False]
    for doc_id, rec in verified.items():
        try:
            found[0] |= _holds(rec, gone.get(doc_id, {}))
        except ValueError:
            bad += 1
    for doc_id, staging in staged.items():
        status, rec = staging.get("status"), staging.get("record")
        # Its verified copy speaks for a document that is done; a dismissed one isn't this person's record.
        if rec is None or status == "skipped" or (status in ("verified", "auto_read") and doc_id in verified):
            continue
        try:
            found[1] |= _holds(rec if isinstance(rec, dict) else {"allergies": rec}, {})
        except ValueError:
            bad += 1
    return found[0], found[1], bad


def standing(root: Path, profile: str, recorded: bool = False) -> Standing:
    """Where the profile's allergies stand. `recorded`: the cache already holds one from a document, so the files
    aren't searched for another."""
    log, unread = load(root, profile)
    waiting = False
    if not recorded and not log.added:
        recorded, waiting, bad = _papers(root, profile)
        if bad:
            unread = unread or f"{bad} saved document{'' if bad == 1 else 's'} couldn't be opened"
    return Standing(list(log.added.values()), list(log.removed.values()), None if recorded else log.none, recorded, waiting, unread)


def apply(conn: sqlite3.Connection) -> None:
    """Copy the added allergies into `allergies`, from the events in the cache."""
    for (pid,) in conn.execute("SELECT profile_id FROM profiles ORDER BY profile_id").fetchall():
        log = replay(json.loads(p) for (p,) in conn.execute(
            f"SELECT payload FROM events WHERE profile_id = ? AND kind IN ({', '.join('?' * len(KINDS))}) ORDER BY ts, day, machine, seq, id",
            (pid, *KINDS)).fetchall())
        conn.executemany("INSERT INTO allergies (profile_id, substance, reaction, basis) VALUES (?, ?, ?, 'self')",
                         [(pid, a["substance"], a["reaction"]) for a in log.added.values()])


# ---- the form ----------------------------------------------------------------------------------------------------


def act(root: Path, profile: str, form: dict, machine: str, today: str | None = None) -> str:
    """Apply one form post; returns the message key. Raises a UserError with a reason the page shows."""
    from diagnoser import issues
    from diagnoser.medications import _stamps

    today = today or date.today().isoformat()
    log, _unread = load(root, profile)
    action = form.get("action")
    if action == "none":
        now = standing(root, profile)
        if now.added:
            raise UserError("an allergy is on the list; if it's wrong, take it off the list first")
        if now.recorded:
            raise UserError("one of your papers names an allergy; if it's wrong, open that document's rows and drop it there first")
        if now.none:
            return "allergies_none"  # pressed twice
        if now.waiting:
            raise UserError("a paper that waits in Review names an allergy; check that paper first, then answer this")
        ev, done = events.new(NONE, date=today), "allergies_none"
    elif action == "undo_none":
        if not log.none or form.get("answer") != log.none["id"]:
            raise UserError("that answer was already changed; reload the page")
        ev, done = events.new(NONE_UNDONE, answer=log.none["id"]), "allergies_none_undone"
    elif action == "add":
        substance = issues._form_text(form, "substance", SUBSTANCE_MAX, "type what the allergy is to")
        reaction = issues._form_text(form, "reaction", REACTION_MAX)
        if _SAYS_NONE.fullmatch(substance):
            raise UserError("to say that there are none, press No known allergies")
        issues._clean(root, {"allergy": substance, "reaction": reaction})
        if substance.casefold() in (a["substance"].casefold() for a in log.added.values()):
            raise UserError("that allergy is already on the list; to change it, take it off and add it again")
        ev, done = events.new(ADDED, substance=substance, reaction=reaction, date=today), "allergy_added"
    elif action in ("remove", "restore"):
        ident = str(form.get("allergy") or "")
        if ident not in (log.added if action == "remove" else log.removed):
            raise UserError("that allergy's place on the list changed; reload the page")
        ev = events.new(REMOVED if action == "remove" else RESTORED, allergy=ident)
        done = "allergy_removed" if action == "remove" else "allergy_restored"
    else:
        raise UserError("unknown action")
    ev["ts"] = _stamps(root, profile, 1, (*KINDS, _ROW_DROPPED, rowkey.REVISED))[0]
    events.append(root, profile, machine, ev)
    return done
