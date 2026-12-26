"""What the person says of their own allergies on the Briefs page, and when the brief may print NKA.

Each answer is an event, written by the page and never by the CLI. The brief and the page replay the files themselves
(`standing`), so an answer counts at once. `rebuild` copies the added allergies into the `allergies` table (`apply`,
`basis` `self`, no document) for search, `query` and `context`. The kinds, each under `events/<profile>/`:

- `allergies_none`: `date` (the local day), "No known allergies". `allergies_none_undone`: `answer` (its event id). It
  ends every answer before it, so an older one on another machine doesn't come back;
- `allergy_added`: `substance`, optionally `reaction`, `date`. `allergy_removed` and `allergy_restored`: `allergy`
  (the added one's event id);
- `allergy_text_not_mine`: `sentence`, "This isn't an allergy of mine"; `allergy_text_not_mine_undone`: `sentence`. It is a
  hash (`allergy_words.key`) of one exact place and its whole text: the document or event, the section or row, the
  medicine where there is one. A change to any of them asks again. The same answer about a paper that can't be read at
  all ("It names no allergy of mine") is a hash of the paper and why it can't.

**Nothing prints NKA now** (`NKA_PRINTS`): the owner is deciding how it is worded (docs/follow-ups.md). While it is off no
brief prints NKA and the page asks nothing. The search below is still made, but only for one word of it: whether anything
may name an allergy (`Standing.maybe`), which the brief then says isn't confirmed (owner, 25 Dec 2026). Answers given before stay in the files, unused; adding an
allergy and taking one off work as ever.

**When the brief prints NKA**, once it is on: the person's answer stands, everything that could name an allergy
was read, and nothing in it does (`Standing.nka`).

- **What could name one:** the verified documents, the ones that wait in Review with their saved drafts and what a second
  model read, everything the person logged (`_said`), and the questions they wrote for the doctor. A word of an allergy or
  a reaction is enough, whatever the text says of it (`allergy_words.named_in`): nothing here interprets a denial.
- **What was read:** a file that can't be opened, a document whose record isn't on this computer, one whose reading was
  refused, and an older FHIR import whose original is gone all count as not read. Each says what to do (`Standing.unread`).
  The person can answer for a paper that this computer may never read; not for a damaged file, whose paper nobody can name.
- **Whether the answer stands:** an allergy added since ends it, and so does a paper that named one since, even when that
  row was then dropped or corrected, or the paper dismissed (`_Papers.ended`). Once ended, the person is asked again.

A free text alone (a note, a stop reason) holds NKA back without ending the answer, until the person says that it isn't an
allergy of theirs. A recorded allergy and an allergy condition are settled where they live.

A paper that was found and never sent to be read doesn't hold NKA back: the answer is the person's own statement. The page
and the preview say how many there are (`not_read`).

A document that says "no known drug allergies" speaks of drugs alone, so nothing here reads one as the person's answer.
A possible allergy that only an AI suggested, or that was ruled out, is never on a brief, and is asked about like a text.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from diagnoser import allergy_words, docname, events, rowkey, set_ranges
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, iter_files
from diagnoser.records import RECORD_COLUMNS

NKA_PRINTS = False  # whether a brief may ever print NKA, and the page asks for and looks after that answer
NONE, NONE_UNDONE, ADDED, REMOVED, RESTORED, NOT_MINE, NOT_MINE_UNDONE = KINDS = (
    "allergies_none", "allergies_none_undone", "allergy_added", "allergy_removed", "allergy_restored",
    "allergy_text_not_mine", "allergy_text_not_mine_undone")
_ROW_DROPPED = "row_dropped"  # `rowdrop.KIND`; that module imports the review screen
_VERIFIED, _REOPENED, _DISMISSED, _DOC_RESTORED = "document_verified", "document_reopened", "document_dismissed", "document_restored"
_DOCUMENT = (_VERIFIED, rowkey.REVISED, _REOPENED, _DISMISSED, _DOC_RESTORED, _ROW_DROPPED)
SUBSTANCE_MAX, REACTION_MAX = 120, 200
QUESTIONS = "questions"  # the source of a question for the doctor, where a paper's is its doc_id and an entry's its event id
# Events that hold no words of the person's own: an AI's, a rule's or a table's. Any other kind is read, a new one too.
_NOT_THEIRS = frozenset({
    *KINDS, *_DOCUMENT, "clarify_proposed", "literature_search", "owner_paper", "map_proposed", "map_rejected", "safety_rule_accepted",
    "safety_rule_declined", set_ranges.ACCEPTED, "source_mapping_proposed", "source_mapping_answered", "panel_accepted", "panel_declined",
    "regimen_proposed", "missing_record_marked", "red_flag_acknowledged"})
_NOT_WORDS = frozenset({"id", "ts", "kind", "key", "row_key", "table", "scope", "status", "action", "via", "by", "machine"})  # names and codes
_NO_TEXT = frozenset({"date", "precision", "source", "item_kind"})  # beside "NKDA" in one entry, these add nothing to it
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
    unread: list[dict] = field(default_factory=list)  # what may hold one and couldn't be read: {"text", "links", "key", "name"}
    papers: list[dict] = field(default_factory=list)  # the documents behind `recorded` and `waiting`: {"doc_id", "label", "waiting"}
    mentions: list[dict] = field(default_factory=list)  # each free text that may name one (`_mention`)
    not_mine: list[dict] = field(default_factory=list)  # those the person said aren't an allergy of theirs
    found: bool = False  # while NKA is off, all that is kept of the search: whether `recorded`, `waiting` or `mentions` would hold any

    @property
    def maybe(self) -> bool:
        """Whether a paper or the person's own words may name an allergy."""
        return self.found or self.recorded or self.waiting or bool(self.mentions)

    @property
    def on(self) -> bool:
        return NKA_PRINTS

    @property
    def nka(self) -> bool:
        return NKA_PRINTS and bool(self.none) and not self.held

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
            return "something that may name an allergy couldn't be read: " + " ".join(dict.fromkeys(u["text"] for u in self.unread))
        if self.mentions:
            n = len(self.mentions)
            return ("a text in your records may name an allergy; read it below, and if it doesn't, press This isn't an allergy of mine" if n == 1 else
                    f"{n} texts in your records may name an allergy; read them below, and for each that doesn't, press This isn't an allergy of mine")
        return ""

    @property
    def asks(self) -> bool:
        """Whether to ask "Any allergies?": nothing is recorded and the person hasn't said."""
        return NKA_PRINTS and not (self.none or self.added or self.recorded or self.waiting)

    @property
    def papers_with(self) -> list[dict]:
        """`mentions` by paper, and the person's own entries by where they are: {"label", "doc_id", "waiting", "mentions"}."""
        out: dict[tuple, dict] = {}
        for m in self.mentions:
            out.setdefault((m["doc_id"], m["paper"]), {"label": m["paper"], "doc_id": m["doc_id"], "waiting": m["waiting"], "mentions": []})["mentions"].append(m)
        return list(out.values())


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


def _as_reviewed(staging: dict, record_too: bool = True) -> Iterator[dict]:
    """What a document that waits in Review may say: its record, the rows a second model read otherwise, the lines no
    row was read from, and the draft the person saved on the screen, as records."""
    from diagnoser import review

    record = staging["record"]
    if not isinstance(record, dict):
        raise ValueError("record")
    if record_too:
        yield record
    # A line that looks like a result, by its words as a test's name, so that an IgE counts. Its value may not be the right one.
    lines = [{"page": line.get("page"), "analyte_raw": line["line"]} for line in staging.get("unread_lines") or [] if isinstance(line, dict) and isinstance(line.get("line"), str)]
    if lines:
        yield {"lab_results": lines}

    def row(table: str, n) -> dict:
        rows = record.get(table)
        return rows[n] if isinstance(rows, list) and isinstance(n, int) and 0 <= n < len(rows) and isinstance(rows[n], dict) else {}

    for check in staging.get("checks") or []:
        if isinstance(check, dict) and isinstance(check.get("second"), dict) and check.get("table") in RECORD_COLUMNS:
            yield {check["table"]: [row(check["table"], check.get("index")) | check["second"]]}
    draft = (staging.get("review") or {}).get("draft") if isinstance(staging.get("review"), dict) else None
    if isinstance(draft, dict):
        for table, (prefix, _fields) in review._tables().items():
            for one in filter(None, (prefix, review.ADDED.get(table))):
                typed: dict[str, dict] = {}
                for name, value in draft.items():
                    if isinstance(value, str) and (m := re.fullmatch(rf"{one}-(\d+)-(\w+)", str(name))):
                        typed.setdefault(m[1], {})[m[2]] = value.strip()
                changed = []
                for n, fields in typed.items():
                    was = row(table, int(n)) if one == prefix else {}
                    if any(v != str(was.get(k) if was.get(k) is not None else "").strip() for k, v in fields.items()):
                        changed.append({k: v for k, v in (was | fields).items() if v not in ("", None)})
                if changed:
                    yield {table: changed}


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
        self.refused: list[str] = []
        self.elsewhere: list[str] = []
        self.imports: list[str] = []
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
        """An answer given before `at` doesn't stand when what the document said then holds an allergy it no longer says, in
        the same place and with the same whole text."""
        still = {(f.hard, f.key(doc_id)) for f in now}
        if any((f.hard, f.key(doc_id)) not in still and (f.hard or f.key(doc_id) not in self.not_mine) for f in was):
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
            if status != "skipped" and not verified:  # its reading was refused, or never finished
                self.refused.append(doc_id)
            return
        if status == "verified" and verified:
            return  # a person checked it, so its verified copy speaks for it; one read automatically may still be doubted
        own = not (status == "auto_read" and verified)  # its verified copy says the same, less the rows dropped since
        try:
            found = [f for rec in _as_reviewed(staging, own) for f in allergy_words.named_in(rec)]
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
            self.elsewhere.append(doc_id)

    def _import(self, root: Path, profile: str, doc_id: str, rec: dict) -> None:
        from diagnoser import fhir

        left_out = fhir.left_out_allergies(root, profile, doc_id, rec)
        if left_out is None:
            self.imports.append(doc_id)
        else:  # it has no row to drop, so it is asked about here
            self.named += [(doc_id, rec, False, allergy_words.Found(text, "allergies", -1, section="left out when it was imported", nth=n))
                           for n, text in enumerate(left_out)]

    def unread(self, root: Path) -> list[dict]:
        """What couldn't be read, each with what to do about it. A paper that this computer may never be able to read can
        be answered for by the person, who can (`key`)."""
        out = [{"text": "A saved document can't be opened. If Google Drive is still copying it, wait for that; if not, restore a backup.",
                "links": [("/setup/restore/review", "Restore a backup")]}] * self.bad
        out += [{"text": "A paper you checked isn't on this computer. If Google Drive is still copying it, wait for that. If it never comes, have the paper read "
                         "again, or restore a backup. If you can do neither, read the paper yourself: if it names an allergy, add that below.",
                 "doc_id": d, "links": [("/setup/run/extract", "Read new papers"), ("/setup/restore/review", "Restore a backup")],
                 "key": allergy_words.key(d, "elsewhere", str(self.events[d][-1].get("id")))} for d in self.elsewhere]  # checked again: asked again
        out += [{"text": "A paper wasn't read, because the AI's answer for it couldn't be used. Read it yourself: if it names an allergy, add that below.",
                 "doc_id": d, "links": [("/setup/run/extract#waiting", "See why it waits")], "key": allergy_words.key(d, "refused")} for d in self.refused]
        out += [{"text": "A health-record export was imported by an older version that could leave an allergy out, and its original is gone. Put the same file "
                         "in the inbox and import it again. If you don't have it, look at your record where it came from: if that names an allergy, add it below.",
                 "doc_id": d, "links": [("/setup#step-import_rebuild", "Import inbox & Garmin")], "key": allergy_words.key(d, "import")} for d in self.imports]
        if any(u.get("doc_id") for u in out):
            from diagnoser.inventory import Inventory

            try:
                entries = Inventory.load_or_empty(root / "private" / "inventory.json").entries
            except UserError:
                entries = {}
            out = [u | {"name": entries[d].name if (d := u.get("doc_id")) in entries and entries[d].path else f"document {d}" if d else ""} for u in out]
        return out


# ---- what the person says ----------------------------------------------------------------------------------------


def _said(ev: dict) -> Iterator[tuple[str, str]]:
    """(where in the entry, the text) for each text of one event that is the person's own words. An answer is one text with
    its question."""
    def strings(value, name: str, at: str) -> Iterator[tuple[str, str]]:
        if isinstance(value, str):
            if value.strip() and name not in _NOT_WORDS and not name.endswith("_id"):
                yield at, value
        elif isinstance(value, dict):
            if isinstance(value.get("question"), str):
                yield at, " \u00b7 ".join(str(value[k]) for k in dict.fromkeys(("question", "answer", "detail", *value)) if k not in ("id", "key") and value.get(k))
                return
            for k, v in value.items():
                yield from strings(v, str(k), f"{at}.{k}")
        elif isinstance(value, list):
            for n, v in enumerate(value):
                yield from strings(v, name, f"{at}.{n}")

    if ev.get("kind") in _NOT_THEIRS or ev.get("by") == "agent":
        return
    if _rules_out_allergen(ev):  # what it isn't names no allergy, but why not may ("it was the penicillin")
        if reason := str(ev.get("reason") or "").strip():
            yield ".reason", f"Ruled out: {ev.get('label') or 'an allergen'} \u00b7 {reason}"
        return
    yield from strings(ev, "", "")


def _rules_out_allergen(ev: dict) -> bool:
    return ev.get("kind") == "exclusion_added" and ev.get("scope") == "allergen"


def _mention(key: str, text: str, paper: str, detail: str = "", doc_id: str | None = None, waiting: bool = False) -> dict:
    """One text for the page: the words around each allergy word (`shown`), and all of it when that isn't all."""
    shown, whole = allergy_words.parts(text)
    return {"key": key, "text": text, "shown": shown, "whole": whole, "paper": paper, "detail": detail, "doc_id": doc_id, "waiting": waiting}


def _logged(evs: list[dict]) -> Iterator[dict]:
    medicines: dict[str, str] = {}
    issues: dict[str, str] = {}
    for ev in evs:  # the names as they are now
        if isinstance(ev.get("item_id"), str) and isinstance(ev.get("name"), str):
            medicines[ev["item_id"]] = ev["name"]
        if isinstance(ev.get("issue_id"), str) and isinstance(ev.get("issue"), str):
            issues[ev["issue_id"]] = ev["issue"]
    for ev in evs:
        said = list(_said(ev))
        for at, text in said:
            if not allergy_words.names(text) and not _rules_out_allergen(ev):
                continue
            if allergy_words.only_none(text) and not any(a != at and a.rsplit(".", 1)[-1] not in _NO_TEXT for a, _t in said):
                continue
            medicine = medicines.get(str(ev.get("item_id")), "")
            where = next((w for start, w in _WHERE if str(ev.get("kind")).startswith(start)), "your entries")
            about = medicine or issues.get(str(ev.get("issue_id")), "")
            yield _mention(allergy_words.key(str(ev.get("id") or ev.get("ts")), str(ev.get("kind")), at, medicine, text), text,
                           f"What you logged: {where}", ", ".join(filter(None, (about if about != text else "", str(ev.get("ts"))[:10]))))


def _asked(root: Path, profile: str) -> Iterator[dict]:
    """The person's own questions for the doctor, which print on the brief."""
    from diagnoser import brief_agent

    page = brief_agent.for_page(root, profile, date.today().isoformat())
    if page["unread"]:
        raise UserError(page["unread"])
    for q in dict.fromkeys((*page["own"], *(w["text"] for w in page["waiting"] if not w["ai"]))):
        if allergy_words.names(q):
            yield _mention(allergy_words.key(QUESTIONS, q), q, "Your questions for the doctor")


def standing(root: Path, profile: str, recorded: bool = False) -> Standing:
    """Where the profile's allergies stand. `recorded`: the cache already holds one from a document, so the files
    aren't searched for another."""
    evs = [ev for _who, ev in events.read(root, None, profile)]
    log = replay(evs)
    out = Standing(list(log.added.values()), list(log.removed.values()), log.none if NKA_PRINTS and not recorded else None, recorded)
    if recorded or log.added:
        return out
    if NKA_PRINTS:
        return _searched(root, profile, evs, log, out)
    out.found = _searched(root, profile, evs, log, Standing([], [], None)).maybe
    return out


def _searched(root: Path, profile: str, evs: list[dict], log: Log, out: Standing) -> Standing:
    """`out` with all that could name an allergy, and without the answer that it ends."""
    papers = _Papers(root, profile, evs, log.not_mine)
    found: dict[str, dict] = {}
    for doc_id, rec, waiting, f in papers.named:
        label = docname.label(rec.get("doc_type"), rec.get("doc_date"))
        if not f.hard:
            page = f"page {f.at[0]}" if f.at and f.at[0] else ""
            k = f.key(doc_id)
            if k not in found:
                found[k] = _mention(k, f.text, label, ", ".join(filter(None, (f.section, page))), doc_id, waiting)
            continue
        if waiting:
            out.waiting = True
        else:
            out.recorded = True
        if (paper := {"doc_id": doc_id, "label": label, "waiting": waiting}) not in out.papers:
            out.papers.append(paper)
    unread = papers.unread(root)
    if problem := events.problem(root, profile):
        unread.append({"text": f"Of what you logged, {problem}. If Google Drive is still copying, wait for that; if not, restore a backup.",
                       "links": [("/setup/restore/review", "Restore a backup")]})
    said = list(_logged(evs))
    try:
        said += _asked(root, profile)
    except UserError as exc:
        unread.append({"text": f"Your questions for the doctor: {exc}.", "links": [(f"/briefs?profile={profile}#questions", "Questions for the doctor")]})
    for s in said:
        found.setdefault(s["key"], s)
    out.mentions = [s for s in found.values() if s["key"] not in log.not_mine]
    out.not_mine = [s for s in found.values() if s["key"] in log.not_mine]
    for u in unread:
        if u.get("key") in log.not_mine:
            out.not_mine.append(_mention(u["key"], u["text"], u["name"] or "a paper that wasn't read"))
        else:
            out.unread.append(u)
    if out.recorded or (log.none and papers.ended >= log.none["ts"]):
        out.none = None
    return out


def not_read(root: Path, profile: str) -> int | None:
    """How many papers the last scan found in this person's folders, or in one that nobody was picked for, with no reading
    kept. None when the scan's list can't be read. A picture that isn't a paper, or isn't said to be, doesn't count."""
    from diagnoser import inventory, pages

    try:
        inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
        owners = inventory.root_owners(root)
    except (UserError, OSError):
        return None
    read = {p.stem for p in (root / "verified").glob("*/*.json")}
    found = set()
    for doc_id, e in inv.entries.items():
        if e.missing or doc_id in read or not (e.is_document or (e.problem and e.kind != pages.IMAGE)) or inventory.profile_of(e, owners) not in (profile, None):
            continue
        staged, bad = {}, False
        for path in (root / "staging").glob(f"*/{doc_id}.json"):
            try:
                staged = json.loads(path.read_bytes())
            except (OSError, ValueError):
                bad = True
        if bad or not (isinstance(staged, dict) and staged.get("record") is not None):
            found.add(e.file_sha256 or doc_id)
    return len(found)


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
    if not NKA_PRINTS and action not in ("add", "remove", "restore"):
        raise UserError("the brief doesn't print that there are no allergies, so there is nothing to answer; reload the page")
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
            raise UserError("to say that there are none, press No known allergies" if NKA_PRINTS else "to say that there are none, leave the list empty. Type only what the allergy is to")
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
        if key not in {s.get("key") for s in ((*now.mentions, *now.unread) if action == "not_mine" else now.not_mine)}:
            raise UserError("that text changed since the page was loaded; read it again below")
        ev = events.new(NOT_MINE if action == "not_mine" else NOT_MINE_UNDONE, sentence=key)
        done = "allergy_not_mine" if action == "not_mine" else "allergy_not_mine_undone"
    else:
        raise UserError("unknown action")
    ev["ts"] = _stamps(root, profile, 1, (*KINDS, *_DOCUMENT))[0]
    events.append(root, profile, machine, ev)
    return done
