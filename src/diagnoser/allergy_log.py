"""What the person says of their own allergies on the Briefs page, and when the brief may print NKA.

Each answer is an event, written by the page and never by the CLI. The brief and the page replay the files themselves
(`standing`), so an answer counts at once. `rebuild` copies the added allergies into the `allergies` table (`apply`,
`basis` `self`, no document) for search, `query` and `context`. The kinds, each under `events/<profile>/`:

- `allergies_none`: `date` (the local day), "No known allergies". `allergies_none_undone`: `answer` (its event id). It
  ends every answer before it, so an older one on another machine doesn't come back;
- `allergy_added`: `substance`, optionally `reaction`, `date`. `allergy_removed` and `allergy_restored`: `allergy`
  (the added one's event id);
- `allergy_text_not_mine`: `sentence` (`allergy_words.key`, a hash), "This isn't an allergy of mine";
  `allergy_text_not_mine_undone`: `sentence`.

**When the brief prints NKA** (owner, 25 Dec 2026): the person's answer stands, everything that could name an allergy
was read, and nothing in it does (`Standing.nka`).

- **What could name one:** the verified documents, the ones that wait in Review with their saved drafts and what a second
  model read, everything the person logged (`_LOG`), and the questions they wrote for the doctor.
  `allergy_words.named_in` answers for a whole record, `allergy_words.sentences` for a text.
- **What was read:** a file that can't be opened, a document whose record isn't on this computer, one whose reading was
  refused, and an older FHIR import whose original is gone (`_import_unread`) all count as not read.
- **Whether the answer stands:** an allergy added since ends it, and so does a paper that named one since, even when that
  row was then dropped or corrected, or the paper dismissed (`_Papers.ended`). Once ended, the person is asked again.

A sentence alone (a note, a stop reason) holds NKA back without ending the answer, until the person says that it isn't an
allergy of theirs. A recorded allergy, an allergy condition and an unread paper are settled where they live.

A document that says "no known drug allergies" speaks of drugs alone, so nothing here reads one as the person's answer.
A possible allergy that only an AI suggested is an idea (`ideas.py`), never on a brief, and doesn't count here.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from diagnoser import allergy_words, docname, events, rowkey
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, iter_files
from diagnoser.records import RECORD_COLUMNS

NONE, NONE_UNDONE, ADDED, REMOVED, RESTORED, NOT_MINE, NOT_MINE_UNDONE = KINDS = (
    "allergies_none", "allergies_none_undone", "allergy_added", "allergy_removed", "allergy_restored",
    "allergy_text_not_mine", "allergy_text_not_mine_undone")
_ROW_DROPPED = "row_dropped"  # `rowdrop.KIND`; that module imports the review screen
_VERIFIED, _REOPENED, _DISMISSED, _DOC_RESTORED = "document_verified", "document_reopened", "document_dismissed", "document_restored"
_DOCUMENT = (_VERIFIED, rowkey.REVISED, _REOPENED, _DISMISSED, _DOC_RESTORED, _ROW_DROPPED)
SUBSTANCE_MAX, REACTION_MAX = 120, 200
LOG = "log"  # the source of a sentence the person logged, where a paper's is its doc_id
# Events that hold no words of the person's own: an AI's, a rule's or a table's. Any other kind is read, a new one too.
_NOT_THEIRS = frozenset({
    *KINDS, *_DOCUMENT, "clarify_proposed", "literature_search", "owner_paper", "map_proposed", "map_rejected", "safety_rule_accepted",
    "safety_rule_declined", "set_range_accepted", "source_mapping_proposed", "source_mapping_answered", "panel_accepted", "panel_declined",
    "regimen_proposed", "missing_record_marked", "red_flag_acknowledged"})
_NOT_WORDS = frozenset({"id", "ts", "kind", "key", "row_key", "table", "scope", "status", "action", "via", "by", "machine"})  # names and codes
_WHERE = (("regimen", "your medicines"), ("issue", "your issues"), ("checkin", "a check-in"), ("phone", "a phone note"), ("exclusion", "what you ruled out"))
# The lists whose row can name an allergy: a correction that changed one, with its old version gone, may have taken it out.
_NAMING = frozenset(RECORD_COLUMNS) - {"family_history", "lab_results", "measurements", "immunizations", "cultures", "susceptibilities", "questionnaires"}


@dataclass
class Log:
    added: dict[str, dict] = field(default_factory=dict)  # event id -> {"id", "substance", "reaction", "date"}
    removed: dict[str, dict] = field(default_factory=dict)
    none: dict | None = None  # the standing "No known allergies": {"id", "date", "ts"}
    not_mine: set[str] = field(default_factory=set)  # sentence keys


@dataclass
class Standing:
    """Where one person's allergies stand now, for the brief and its page."""

    added: list[dict]
    removed: list[dict]
    none: dict | None
    recorded: bool = False  # a verified document holds one
    waiting: bool = False  # one that waits in Review does
    unread: str = ""  # why some of what may hold one couldn't be read
    papers: list[dict] = field(default_factory=list)  # the documents behind `recorded` and `waiting`: {"doc_id", "label", "waiting"}
    sentences: list[dict] = field(default_factory=list)  # each free text that may name one: {"key", "text", "where", "doc_id", "waiting"}
    not_mine: list[dict] = field(default_factory=list)  # those the person said aren't an allergy of theirs

    @property
    def nka(self) -> bool:
        return bool(self.none) and not self.held

    @property
    def held(self) -> str:
        """Why "No known allergies" can't be said now, or ""."""
        if self.added:
            return "an allergy is on the list; if it's wrong, take it off the list first"
        if self.recorded:
            return "one of your papers names an allergy; if it's wrong, open that document's rows and drop it there first"
        if self.waiting:
            return "a paper that waits in Review names an allergy; check that paper first, then answer this"
        if self.unread:
            return f"something that may name an allergy couldn't be read: {self.unread}"
        if self.sentences:
            n = len(self.sentences)
            return ("a sentence in your records may name an allergy; read it below, and if it doesn't, press This isn't an allergy of mine" if n == 1 else
                    f"{n} sentences in your records may name an allergy; read them below, and for each that doesn't, press This isn't an allergy of mine")
        return ""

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
            log.none = {"id": str(ident), "date": str(ev.get("date") or str(ev.get("ts"))[:10]), "ts": str(ev.get("ts") or "")}
        elif kind == NONE_UNDONE:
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
        elif kind == NOT_MINE:
            log.not_mine.add(str(ev.get("sentence")))
        elif kind == NOT_MINE_UNDONE:
            log.not_mine.discard(str(ev.get("sentence")))
        elif kind in (_ROW_DROPPED, rowkey.REVISED) and _names_allergy(ev):
            log.none = None
    return log


# ---- what the documents say --------------------------------------------------------------------------------------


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


def _as_reviewed(staging: dict) -> Iterator[dict]:
    """What a document that waits in Review may say: its record, the rows a second model read otherwise, the lines no
    row was read from, and the draft the person saved on the screen, as records."""
    from diagnoser import review

    record = staging["record"]
    if not isinstance(record, dict):
        raise ValueError("record")
    yield record
    for check in staging.get("checks") or []:
        if isinstance(check, dict) and isinstance(check.get("second"), dict) and check.get("table") in RECORD_COLUMNS:
            yield {check["table"]: [check["second"]]}
    for line in staging.get("unread_lines") or []:
        if isinstance(line, dict):
            yield {"notes": [{k: v for k, v in line.items() if isinstance(v, str)}]}
    draft = (staging.get("review") or {}).get("draft") if isinstance(staging.get("review"), dict) else None
    if isinstance(draft, dict):
        for table, (prefix, _fields) in review._tables().items():
            for one in filter(None, (prefix, review.ADDED.get(table))):
                rows: dict[str, dict] = {}
                for name, value in draft.items():
                    if isinstance(value, str) and value.strip() and (m := re.fullmatch(rf"{one}-(\d+)-(\w+)", str(name))):
                        rows.setdefault(m[1], {})[m[2]] = value
                if rows:
                    yield {table: list(rows.values())}


class _Papers:
    """What one person's documents say of allergies now (`named`), and when each that named one last did (`ended`)."""

    def __init__(self, root: Path, profile: str, evs: list[dict], not_mine: set[str]):
        from diagnoser import rowdrop

        self.named: list[tuple[str, dict, bool, allergy_words.Found]] = []  # (doc_id, its record, waits in Review, what)
        self.ended = ""  # the latest moment a paper stopped naming one: an answer from before it doesn't stand
        self.not_mine = not_mine
        self.verified, bad = _records(root / "verified" / profile)
        self.staged, bad_staged = _records(root / "staging" / profile)
        self.bad = bad + bad_staged
        self.refused = self.elsewhere = self.imports = 0
        self.events: dict[str, list[dict]] = {}
        for ev in evs:
            if ev.get("kind") in _DOCUMENT and isinstance(ev.get("doc_id"), str):
                self.events.setdefault(ev["doc_id"], []).append(ev)
        gone = rowdrop.dropped_in(root, profile, self.verified)
        for doc_id, rec in self.verified.items():
            self._verified(doc_id, rec, gone.get(doc_id, {}))
            if rec.get("source_kind") == "fhir":
                self._import(root, profile, doc_id, rec)
        for doc_id, staging in self.staged.items():
            self._staged(doc_id, staging)
        for doc_id in self.events.keys() - self.verified.keys():
            self._missing(doc_id)

    def _read(self, rec: dict) -> list[allergy_words.Found]:
        try:
            return allergy_words.named_in(rec)
        except ValueError:
            self.bad += 1
            return []

    def _end(self, doc_id: str, at: str, was: Iterable[allergy_words.Found], now: Iterable[allergy_words.Found] = ()) -> None:
        """An answer given before `at` doesn't stand when what the document said then holds an allergy it no longer says."""
        still = {(f.hard, f.text) for f in now}
        if any((f.hard, f.text) not in still and (f.hard or allergy_words.key(doc_id, f.text) not in self.not_mine) for f in was):
            self.ended = max(self.ended, at)

    def _at(self, doc_id: str, *kinds: str, **fields) -> str:
        return max((str(ev.get("ts") or "") for ev in self.events.get(doc_id, ())
                    if ev.get("kind") in kinds and all(ev.get(k) == v for k, v in fields.items())), default="")

    def _verified(self, doc_id: str, rec: dict, gone: dict[str, set[int]]) -> None:
        found = self._read(rec)
        now = [f for f in found if f.row not in gone.get(f.table, ())]
        self.named += [(doc_id, rec, False, f) for f in now]
        for f in found:
            if f not in now:
                self._end(doc_id, self._at(doc_id, _ROW_DROPPED, table=f.table), [f])
        staging = self.staged.get(doc_id, {})
        earlier = {r.get("revision", 1): r for r in staging.get("revisions") or [] if isinstance(r, dict)}
        for ev in self.events.get(doc_id, ()):  # each correction, against what the document said before it
            rows, n = ev.get("rows"), ev.get("revision")
            if ev.get("kind") != rowkey.REVISED or not isinstance(n, int):
                continue
            if (before := earlier.get(n - 1)) is not None:
                self._end(doc_id, str(ev.get("ts") or ""), self._read(before), now)
            elif isinstance(rows, dict) and _NAMING & {t for t, changed in rows.items() if changed}:
                self.ended = max(self.ended, str(ev.get("ts") or ""))
        if staging.get("status") in ("verified", "auto_read") and isinstance(staging.get("record"), dict):  # as it was read, before the person's edits
            self._end(doc_id, self._at(doc_id, _VERIFIED, rowkey.REVISED) or str(staging.get("verified_at") or ""), self._read(staging["record"]), now)

    def _staged(self, doc_id: str, staging: dict) -> None:
        status, verified = staging.get("status"), doc_id in self.verified
        if staging.get("record") is None:
            self.refused += status != "skipped" and not verified  # its reading was refused, or never finished
            return
        if status in ("verified", "auto_read") and verified:
            return  # its verified copy speaks for it
        try:
            found = [f for rec in _as_reviewed(staging) for f in allergy_words.named_in(rec)]
        except ValueError:
            self.bad += 1
            return
        if status == "skipped":  # not this person's record, but it may have ended an answer while it waited
            self._end(doc_id, max(self._at(doc_id, _DISMISSED), str(staging.get("dismissed_at") or "")), found)
        else:
            self.named += [(doc_id, staging["record"], True, f) for f in found]

    def _missing(self, doc_id: str) -> None:
        """A document the log says was checked, with no record on this computer."""
        kinds = [ev["kind"] for ev in self.events[doc_id] if ev["kind"] != _ROW_DROPPED]
        if not kinds:
            return
        if kinds[-1] == _DISMISSED:
            if doc_id not in self.staged:  # nobody can say what it said
                self.ended = max(self.ended, self._at(doc_id, _DISMISSED))
        elif kinds[-1] != _DOC_RESTORED or doc_id not in self.staged:
            self.elsewhere += 1

    def _import(self, root: Path, profile: str, doc_id: str, rec: dict) -> None:
        from diagnoser import fhir

        left_out = fhir.left_out_allergies(root, profile, doc_id, rec)
        if left_out is None:
            self.imports += 1
        else:
            self.named += [(doc_id, rec, False, allergy_words.Found(name, "allergies", -1, hard=True)) for name in left_out]

    @property
    def unread(self) -> str:
        def count(n: int, one: str, many: str) -> str:
            return f"{n} {one if n == 1 else many}" if n else ""

        return "; ".join(filter(None, (
            count(self.bad, "saved document couldn't be opened", "saved documents couldn't be opened"),
            count(self.elsewhere, "paper you checked isn't on this computer yet", "papers you checked aren't on this computer yet"),
            count(self.refused, "paper wasn't read, because the AI's answer for it was refused; read it again",
                  "papers weren't read, because the AI's answers for them were refused; read them again"),
            count(self.imports, "health-record export was imported by an older version that could leave an allergy out, and its original is gone; put the same file in the inbox and import it again",
                  "health-record exports were imported by an older version that could leave an allergy out, and their originals are gone; put the same files in the inbox and import them again"))))


# ---- what the person says ----------------------------------------------------------------------------------------


def _said(ev: dict) -> Iterator[str]:
    """The texts of one event that are the person's own words. An answer is read with its question."""
    def strings(value, name: str = "") -> Iterator[str]:
        if isinstance(value, str):
            if name not in _NOT_WORDS and not name.endswith("_id"):
                yield value
        elif isinstance(value, dict):
            if isinstance(q := value.get("question"), str):
                answer = " ".join(str(value[k]) for k in ("answer", "detail") if value.get(k))
                yield f"{q.rstrip(' ?.')}? {answer}" if answer else ""
                return
            for k, v in value.items():
                yield from strings(v, str(k))
        elif isinstance(value, list):
            for v in value:
                yield from strings(v, name)

    if ev.get("kind") in _NOT_THEIRS or ev.get("by") == "agent" or (ev.get("kind") == "exclusion_added" and ev.get("scope") == "allergen"):
        return
    yield from strings(ev)


def _logged(evs: list[dict]) -> Iterator[dict]:
    for ev in evs:
        for text in _said(ev):
            for sentence in allergy_words.sentences(text):
                where = next((w for start, w in _WHERE if str(ev.get("kind")).startswith(start)), "your entries")
                yield {"key": allergy_words.key(LOG, sentence), "text": sentence, "where": f"{where}, {str(ev.get('ts'))[:10]}", "doc_id": None, "waiting": False}


def _asked(root: Path, profile: str) -> Iterator[dict]:
    """The person's own questions for the doctor, which print on the brief."""
    from diagnoser import brief_agent

    page = brief_agent.for_page(root, profile, date.today().isoformat())
    if page["unread"]:
        raise UserError(page["unread"])
    for q in (*page["own"], *(w["text"] for w in page["waiting"] if not w["ai"])):
        for sentence in allergy_words.sentences(q):
            yield {"key": allergy_words.key(LOG, sentence), "text": sentence, "where": "your questions for the doctor", "doc_id": None, "waiting": False}


def standing(root: Path, profile: str, recorded: bool = False) -> Standing:
    """Where the profile's allergies stand. `recorded`: the cache already holds one from a document, so the files
    aren't searched for another."""
    evs = [ev for _who, ev in events.read(root, None, profile)]
    log = replay(evs)
    out = Standing(list(log.added.values()), list(log.removed.values()), None if recorded else log.none, recorded, unread=events.problem(root, profile))
    if recorded or log.added:
        return out
    papers = _Papers(root, profile, evs, log.not_mine)
    found: dict[str, dict] = {}
    for doc_id, rec, waiting, f in papers.named:
        label = docname.label(rec.get("doc_type"), rec.get("doc_date"))
        if not f.hard:
            k = allergy_words.key(doc_id, f.text)
            found.setdefault(k, {"key": k, "text": f.text, "where": label, "doc_id": doc_id, "waiting": waiting})
            continue
        if waiting:
            out.waiting = True
        else:
            out.recorded = True
        if (paper := {"doc_id": doc_id, "label": label, "waiting": waiting}) not in out.papers:
            out.papers.append(paper)
    unread = [out.unread, papers.unread]
    try:
        said = [*_logged(evs), *_asked(root, profile)]
    except UserError as exc:
        said = list(_logged(evs))
        unread.append(str(exc))
    for s in said:
        found.setdefault(s["key"], s)
    out.sentences = [s for s in found.values() if s["key"] not in log.not_mine]
    out.not_mine = [s for s in found.values() if s["key"] in log.not_mine]
    out.unread = "; ".join(filter(None, unread))
    if out.recorded or (log.none and papers.ended >= log.none["ts"]):
        out.none = None
    return out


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
    evs = [ev for _who, ev in events.read(root, (*KINDS, *_DOCUMENT), profile)]
    log = replay(evs)
    action = form.get("action")
    if action == "none":
        now = standing(root, profile)
        if now.held:  # said at once, and nothing is saved: an answer is only taken when the brief can print it
            raise UserError(now.held)
        if now.none:
            return "allergies_none"  # pressed twice
        ev, done = events.new(NONE, date=today), "allergies_none"
    elif action == "undo_none":
        if not log.none or form.get("answer") != log.none["id"]:
            raise UserError("that answer was already changed; reload the page")
        ev, done = events.new(NONE_UNDONE, answer=log.none["id"]), "allergies_none_undone"
    elif action == "add":
        substance = issues._form_text(form, "substance", SUBSTANCE_MAX, "type what the allergy is to")
        reaction = issues._form_text(form, "reaction", REACTION_MAX)
        if allergy_words.says_none(substance):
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
    elif action in ("not_mine", "undo_not_mine"):
        now, key = standing(root, profile), str(form.get("sentence") or "")
        if key not in {s["key"] for s in (now.sentences if action == "not_mine" else now.not_mine)}:
            raise UserError("that sentence changed since the page was loaded; read it again below")
        ev = events.new(NOT_MINE if action == "not_mine" else NOT_MINE_UNDONE, sentence=key)
        done = "allergy_not_mine" if action == "not_mine" else "allergy_not_mine_undone"
    else:
        raise UserError("unknown action")
    ev["ts"] = _stamps(root, profile, 1, (*KINDS, *_DOCUMENT))[0]
    events.append(root, profile, machine, ev)
    return done
