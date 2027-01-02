"""What the person says of their own allergies on the Briefs page, and when the brief prints their "no known allergies".

Each answer is an event, written by the page and never by the CLI. The brief and the page replay the files themselves
(`standing`), so an answer counts at once. `rebuild` copies the added allergies into the `allergies` table (`apply`,
`basis` `self`, no document) for search, `query` and `context`. The kinds, each under `events/<profile>/`:

- `allergies_none`: `date` (the local day), `shown` (the key of each thing the page showed beside the question), "No known
  allergies". `allergies_none_undone`: `answer` (its event id). It ends every answer before it, so an older one on
  another machine doesn't come back;
- `allergy_added`: `substance`, optionally `reaction`, `date`. `allergy_removed` and `allergy_restored`: `allergy`
  (the added one's event id);
- `allergy_import_settled`: which line is right, for an allergy that an older version read otherwise from an imported
  health-record file (`older_imports.py`);
- `allergy_text_not_mine` and `allergy_text_not_mine_undone`: no longer written or used;
- `skin_test_answered`: `test` (a positive skin test's line, `skin_tests.key`), `answer` (`test`: keep it as a test result
  only; `unsure`: not sure yet), `date`. `skin_test_answer_undone`: `answer` (its event id). "Add it to my allergy list"
  is an `allergy_added` with `skin_test`, the line's key, and is undone by taking it off the list.

**Positive skin tests** (owner, 26 Dec 2026). Each line of `skin_tests.from_cache` is asked about on Briefs (`Standing.skin`).
Its rows are among the texts shown beside "No known allergies" like any skin test row that isn't negative, so one with no
answer, or "not sure yet", keeps asking and keeps "not confirmed" on the brief. "Keep it as a test result only" takes that
line's rows, in the papers that make it, out of those texts, so the question stops; the brief still prints the line,
beside "NKA" too, so the doctor always sees it. A later positive test of the same allergen is a new line, asked again.

**"NKA (patient's own answer, 25 Dec 2026)"** (`nka_words`; owner, 25 Dec 2026) is the person's statement, never the app's
finding, so nothing here proves that no paper mentions an allergy. It prints only while (`Standing.nka`):

- the person's answer stands. An allergy added since, or one taken out of a checked paper since, ends it. Not every
  allergy that is taken away does: the answer comes back when a paper that waited in Review and named one is dismissed,
  when its row is left out at the first check, or when it was dropped on a computer whose clock runs behind;
- no allergy is recorded: on their own list, in a paper, or in one that waits in Review (`Standing.held`);
- they were shown everything there is to show (`Standing.new`). The page lists it above the button: each text that uses
  a word of an allergy or a reaction, whatever it says of it (`allergy_words.named_in`), in the papers, in what they
  logged and in their questions for the doctor; each paper that couldn't be read; and each that isn't in the database
  yet. Something that turns up later asks again.

A `key` (`allergy_words.key`) is a hash of one exact place and its whole text, so a changed text is a new one and an event
quotes nothing. A damaged file, or a list of papers that can't be read, may hide a recorded allergy, and no answer covers
it: it has no key and holds the answer until it is settled.

With an answer that doesn't print, or with a mention and no answer, the brief says "not confirmed" (`Standing.maybe`).
A document that says "no known drug allergies" is never the person's answer.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from diagnoser import allergy_words, docname, events, rowkey, sent_papers, set_ranges
from diagnoser.dates import day_words, local_day
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, iter_files
from diagnoser.records import RECORD_COLUMNS

NONE, NONE_UNDONE, ADDED, REMOVED, RESTORED, NOT_MINE, NOT_MINE_UNDONE, IMPORT_SETTLED, SKIN_ANSWERED, SKIN_UNDONE = KINDS = (
    "allergies_none", "allergies_none_undone", "allergy_added", "allergy_removed", "allergy_restored",
    "allergy_text_not_mine", "allergy_text_not_mine_undone", "allergy_import_settled", "skin_test_answered", "skin_test_answer_undone")
# The answers to a positive skin test (`skin_tests.py`) that change nothing on the list. "Add it to my allergy list" is an
# `allergy_added` with the line's `skin_test` key.
SKIN_TEST_ONLY, SKIN_UNSURE = SKIN_ANSWERS = ("test", "unsure")
SKIN_KINDS = (SKIN_ANSWERED, SKIN_UNDONE)  # never copied for agents (`query.ROWS_LEFT_OUT`): when one was given would tell them of it
_ROW_DROPPED = "row_dropped"  # `rowdrop.KIND`; that module reads the files behind Review
_VERIFIED, _REOPENED, _DISMISSED, _DOC_RESTORED = "document_verified", "document_reopened", "document_dismissed", "document_restored"
_DOCUMENT = (_VERIFIED, rowkey.REVISED, _REOPENED, _DISMISSED, _DOC_RESTORED, _ROW_DROPPED)
SUBSTANCE_MAX, REACTION_MAX = 120, 200
QUESTIONS = "questions"  # the source of a question for the doctor, where a paper's is its doc_id and an entry's its event id
# Events that hold no words of the person's own: an AI's, a rule's or a table's. Any other kind is read, a new one too.
_NOT_THEIRS = frozenset({
    *KINDS, *_DOCUMENT, *sent_papers.KINDS, "clarify_proposed", "literature_search", "owner_paper", "map_proposed", "map_rejected", "safety_rule_accepted",
    "safety_rule_declined", set_ranges.ACCEPTED, "source_mapping_proposed", "source_mapping_answered", "panel_accepted", "panel_declined",
    "regimen_proposed", "regimen_stop_undone", "missing_record_marked", "red_flag_acknowledged",
    "regimen_name_kept"})  # `name_doubts.KEPT`: "The name is right" repeats a medicine's name the person already saw
_NOT_WORDS = frozenset({"id", "ts", "kind", "key", "row_key", "table", "scope", "status", "action", "via", "by", "machine"})  # names and codes
_NO_TEXT = frozenset({"date", "precision", "source", "item_kind"})  # beside "NKDA" in one entry, these add nothing to it
_WHERE = (("regimen", "your medicines"), ("issue", "your issues"), ("checkin", "a check-in"), ("phone", "a phone note"), ("exclusion", "what you ruled out"))


def nka_words(day: str) -> str:
    """What the brief prints after "Allergies: " for an answer given on `day`, in the owner's words (25 Dec 2026)."""
    return f"NKA (patient's own answer, {day_words(day)})"


@dataclass
class Log:
    added: dict[str, dict] = field(default_factory=dict)  # event id -> {"id", "substance", "reaction", "date"}
    removed: dict[str, dict] = field(default_factory=dict)
    none: dict | None = None  # the standing "No known allergies": {"id", "date", "shown"}
    skin: dict[str, dict] = field(default_factory=dict)  # a skin test line's key -> its answer {"id", "answer", "date"}


@dataclass
class Standing:
    """Where one person's allergies stand now, for the brief and its page."""

    added: list[dict]
    removed: list[dict]
    none: dict | None
    recorded: bool = False  # a verified document holds one
    waiting: bool = False  # one that waits in Review does
    papers: list[dict] = field(default_factory=list)  # the documents behind `recorded` and `waiting`: {"doc_id", "label", "waiting"}
    # What to show beside the question, each with its `key` and whether it is `new` since the answer:
    mentions: list[dict] = field(default_factory=list)  # each free text that may name one (`_mention`)
    unread: list[dict] = field(default_factory=list)  # what may hold one and couldn't be read: {"text", "links", "name"}; no key: see `held`
    pending: list[dict] = field(default_factory=list)  # each paper that isn't in the database yet: {"name", "doc_id", "waiting"}
    older: list = field(default_factory=list)  # what an older version imported, compared with its file (`older_imports.Import`)
    # Each positive skin test (`skin_tests.from_cache`) not on a paper's allergy list, with `answer` (or None) and `added`, the
    # entry of `added` with its name (or None). An entry typed under "Add an allergy" has no `skin_test`: no answer to undo here.
    skin: list[dict] = field(default_factory=list)

    @property
    def skin_open(self) -> list[dict]:
        """The positive skin tests still asked about: no answer, or "not sure yet"."""
        return [i for i in self.skin if not i["added"] and (not i["answer"] or i["answer"]["answer"] == SKIN_UNSURE)]

    @property
    def to_settle(self) -> int:
        """How many allergies of an older import wait for the person to say which line is right."""
        return sum(len(i.waiting) for i in self.older)

    @property
    def unchecked(self) -> bool:
        """Whether an older import's file may hold an allergy that isn't listed: the file is gone and the person hasn't said that
        they checked, or it may be one they dropped."""
        return any(i.may_lack for i in self.older)

    @property
    def shown(self) -> list[dict]:
        return [m for m in (*self.mentions, *self.unread, *self.pending) if m["key"]]

    @property
    def seen(self) -> str:
        """Names all of `shown`, for the form: an answer counts for exactly what its page showed."""
        return allergy_words.key(*sorted(m["key"] for m in self.shown))

    @property
    def new(self) -> list[dict]:
        """What the standing answer was given without."""
        return [m for m in self.shown if m["new"]]

    @property
    def nka(self) -> bool:
        return bool(self.none) and not self.held and not self.new

    @property
    def words(self) -> str:
        """What the brief prints for the standing answer."""
        return nka_words(self.none["date"]) if self.none else ""

    @property
    def said_on(self) -> str:
        return day_words(self.none["date"]) if self.none else ""

    @property
    def maybe(self) -> bool:
        """Whether an allergy isn't confirmed: something may name one, or the person's answer doesn't cover all there is."""
        return self.recorded or self.waiting or bool(self.mentions) or (bool(self.none) and not self.nka) or self.unchecked

    @property
    def held(self) -> str:
        """Why "No known allergies" can't be said now, or ""."""
        if self.added:
            return "an allergy is on the list; if it's wrong, take it off the list first"
        if self.to_settle:
            return "an allergy from an imported file waits for you; choose what is right under Check these against the imported file first"
        if self.recorded:
            return "one of your papers names an allergy; if it's wrong, open that document's rows and drop it there first"
        if self.waiting:
            return "a paper that waits in Review names an allergy; check that paper first, then answer this"
        return " ".join(dict.fromkeys(u["text"] for u in self.unread if not u["key"])).rstrip(".")

    @property
    def asks(self) -> bool:
        """Whether to ask "Any allergies?": nothing is recorded, and no answer covers all there is."""
        return not (self.added or self.recorded or self.waiting or self.nka)

    @property
    def papers_with(self) -> list[dict]:
        """`mentions` by paper, the ones with a new mention first: {"label", "doc_id", "waiting", "mentions"}. The person's own
        entries are grouped by where they are."""
        out: dict[tuple, dict] = {}
        for m in sorted(self.mentions, key=lambda m: not m["new"]):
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
            log.none = {"id": str(ident), "date": str(ev.get("date") or local_day(ev.get("ts"))), "shown": {str(k) for k in ev.get("shown") or ()}}
        elif kind == NONE_UNDONE:
            log.none = None
        elif kind == ADDED:
            log.none = None
            if isinstance(ident, str) and isinstance(ev.get("substance"), str) and ident not in log.removed:
                log.added.setdefault(ident, {"id": ident, "substance": ev["substance"], "reaction": ev.get("reaction"), "date": ev.get("date"),
                                             "skin_test": ev.get("skin_test") if isinstance(ev.get("skin_test"), str) else None})
        elif kind in (REMOVED, RESTORED):
            log.none = None
            source, target = (log.added, log.removed) if kind == REMOVED else (log.removed, log.added)
            if (entry := source.pop(str(ev.get("allergy")), None)) is not None:
                target[entry["id"]] = entry
        elif kind == SKIN_ANSWERED and isinstance(ident, str) and isinstance(ev.get("test"), str) and ev.get("answer") in SKIN_ANSWERS:
            log.skin[ev["test"]] = {"id": ident, "answer": ev["answer"], "date": ev.get("date")}
        elif kind == SKIN_UNDONE:
            log.skin = {k: v for k, v in log.skin.items() if v["id"] != ev.get("answer")}
        elif kind == IMPORT_SETTLED and ev.get("action") in ("file", "recorded"):  # one stands: ask again
            log.none = None
        elif kind in (_ROW_DROPPED, rowkey.REVISED) and _names_allergy(ev):  # a paper held one after the answer: ask again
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
    row was read from, the allergy lines quoted for no match, and the draft the person saved on the screen, as records."""
    from diagnoser import medicine_lines, review_words

    record = staging["record"]
    if not isinstance(record, dict):
        raise ValueError("record")
    if record_too:
        yield record
    # A line that looks like a result, by its words as a test's name, so that an IgE counts. Its value may not be the right one.
    lines = [{"page": line.get("page"), "analyte_raw": line["line"]} for line in staging.get("unread_lines") or [] if isinstance(line, dict) and isinstance(line.get("line"), str)]
    if lines:
        yield {"lab_results": lines}
    # A printed line quoted because no allergy that was read matches it (`medicine_lines`), as a note under an allergies heading, so a
    # bare name counts too. The medicine lines quoted beside it aren't mentions of an allergy.
    quoted = [{"page": u.get("page"), "line": u.get("at_line"), "section": "Allergies", "text": u["line"]} for u in staging.get("unread_medicines") or []
              if isinstance(u, dict) and u.get("about") == medicine_lines.ALLERGY and isinstance(u.get("line"), str) and u["line"].strip()]
    if quoted:
        yield {"notes": quoted}

    def row(table: str, n) -> dict:
        rows = record.get(table)
        return rows[n] if isinstance(rows, list) and isinstance(n, int) and 0 <= n < len(rows) and isinstance(rows[n], dict) else {}

    for check in staging.get("checks") or []:
        if isinstance(check, dict) and isinstance(check.get("second"), dict) and check.get("table") in RECORD_COLUMNS:
            yield {check["table"]: [row(check["table"], check.get("index")) | check["second"]]}
    draft = (staging.get("review") or {}).get("draft") if isinstance(staging.get("review"), dict) else None
    if isinstance(draft, dict):
        for table, (prefix, _fields) in review_words._tables().items():
            for one in filter(None, (prefix, review_words.ADDED.get(table))):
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


def left_out_mention(text: str, nth: int) -> allergy_words.Found:
    """What an older import left out, as the page shows it above "No known allergies". Its key is in the answers given since."""
    return allergy_words.Found(text, "allergies", -1, section="left out when it was imported", nth=nth)


def import_key(doc_id: str) -> str:
    """Names, in an answer, an older import whose file is gone."""
    return allergy_words.key(doc_id, "import")


class _Papers:
    """What one person's documents say of allergies now (`named`), and which of them couldn't be read. `older` is
    `older_imports.load`'s."""

    def __init__(self, root: Path, profile: str, evs: list[dict], older: list):
        from diagnoser import rowdrop

        self.named: list[tuple[str, dict, bool, allergy_words.Found]] = []  # (doc_id, its record, waits in Review, what)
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
        for imp in older:
            if imp.doc_id in self.verified:
                self._import(root, profile, imp, self.verified[imp.doc_id])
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

    def _verified(self, doc_id: str, rec: dict, gone: dict[str, set[int]]) -> None:
        self.named += [(doc_id, rec, False, f) for f in self._read(rec) if f.row not in gone.get(f.table, ())]

    def _staged(self, doc_id: str, staging: dict) -> None:
        status, verified = staging.get("status"), doc_id in self.verified
        if staging.get("record") is None:
            if status != "skipped" and not verified:  # its reading was refused, or never finished
                self.refused.append(doc_id)
            return
        if status == "skipped" or (status == "verified" and verified):
            return  # not this person's record; or a person checked it, so its verified copy speaks for it; one read automatically may still be doubted
        own = not (status == "auto_read" and verified)  # its verified copy says the same, less the rows dropped since
        try:
            found = [f for rec in _as_reviewed(staging, own) for f in allergy_words.named_in(rec)]
        except ValueError:
            self.bad += 1
            return
        self.named += [(doc_id, staging["record"], True, f) for f in found]

    def _missing(self, doc_id: str) -> None:
        """A document the log says was checked, with no record on this computer."""
        kinds = [ev["kind"] for ev in self.events[doc_id] if ev["kind"] != _ROW_DROPPED]
        if kinds and kinds[-1] != _DISMISSED and (kinds[-1] != _DOC_RESTORED or doc_id not in self.staged):
            self.elsewhere.append(doc_id)

    def _import(self, root: Path, profile: str, imp, rec: dict) -> None:
        from diagnoser import fhir

        if imp.gone:
            self.imports.append(imp.doc_id)
            return
        # Its allergies are settled one by one (older_imports.py). A condition with no words only may be one, so it is asked about here.
        self.named += [(imp.doc_id, rec, False, left_out_mention(text, n))
                       for n, text in enumerate(fhir.left_out_allergies(root, profile, imp.doc_id, rec) or []) if text not in imp.texts]

    def unread(self, root: Path) -> list[dict]:
        """What couldn't be read, each with what to do about it. A paper that this computer may never be able to read has a
        `key`: once it was shown, the person's answer covers it."""
        out = [{"text": "A saved document can't be opened. If Google Drive is still copying it, wait for that; if not, restore a backup.",
                "links": [("/setup/restore/review", "Restore a backup")], "key": None}] * self.bad
        out += [{"text": "A paper you checked isn't on this computer. If Google Drive is still copying it, wait for that. If it never comes, have the paper read "
                         "again, or restore a backup. If you can do neither, read the paper yourself: if it names an allergy, add that below.",
                 "doc_id": d, "links": [("/setup/run/extract", "Read new papers"), ("/setup/restore/review", "Restore a backup")],
                 "key": allergy_words.key(d, "elsewhere", str(self.events[d][-1].get("id")))} for d in self.elsewhere]  # checked again: asked again
        out += [{"text": "A paper wasn't read, because the AI's answer for it couldn't be used. Read it yourself: if it names an allergy, add that below.",
                 "doc_id": d, "links": [("/setup/run/extract#waiting", "See why it waits")], "key": allergy_words.key(d, "refused")} for d in self.refused]
        out += [{"text": "The allergies in a health-record file couldn't be checked: an older version that could leave one out imported it, and its original is gone. Put "
                         "the same file in the inbox and import it again. If you don't have it, look at your record where it came from: if that names an allergy, add it below.",
                 "doc_id": d, "links": [("/setup#step-import_rebuild", "Import inbox & Garmin")], "key": import_key(d)} for d in self.imports]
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
                           f"What you logged: {where}", ", ".join(filter(None, (about if about != text else "", local_day(ev.get("ts"))))))


def _asked(root: Path, profile: str) -> Iterator[dict]:
    """The person's own questions for the doctor, which print on the brief."""
    from diagnoser import brief_agent

    page = brief_agent.for_page(root, profile, date.today().isoformat())
    if page["unread"]:
        raise UserError(page["unread"])
    for q in dict.fromkeys((*page["own"], *(w["text"] for w in page["waiting"] if not w["ai"]))):
        if allergy_words.names(q):
            yield _mention(allergy_words.key(QUESTIONS, q), q, "Your questions for the doctor")


def _skin(log: Log, skin: Iterable[dict], listed: Iterable[str]) -> list[dict]:
    """The positive skin tests to ask about, each with its answer and the added allergy of its name."""
    from diagnoser import skin_tests

    added = {skin_tests.allergen(a["substance"]): a for a in log.added.values()}
    return [i | {"answer": log.skin.get(i["key"]), "added": added.get(skin_tests.allergen(i["name"]))} for i in skin_tests.not_listed(list(skin), listed)]


def _kept_as_tests(skin: list[dict]) -> set[tuple[str, str]]:
    """(allergen, doc_id) of each paper's rows of a line the person keeps as a test result only."""
    from diagnoser import skin_tests

    return {(skin_tests.allergen(i["name"]), d) for i in skin if i["answer"] and i["answer"]["answer"] == SKIN_TEST_ONLY and not i["added"] for d in i["doc_ids"]}


def _skin_row(rec: dict, f: allergy_words.Found) -> dict:
    rows = rec.get("measurements") if f.table == "measurements" else None
    row = rows[f.row] if isinstance(rows, list) and 0 <= f.row < len(rows) else None
    return row if isinstance(row, dict) and row.get("kind") == "allergy_skin_test" else {}


def standing(root: Path, profile: str, recorded: bool = False, older: list | None = None, skin: Iterable[dict] = (),
             listed: Iterable[str] = ()) -> Standing:
    """Where the profile's allergies stand. `recorded`: the cache already holds one from a document, so the files
    aren't searched for another. `older` is `older_imports.load`'s, when the caller has it. `skin` is the positive skin
    tests (`skin_tests.from_cache`), and `listed` the names on the allergy list the documents make, which aren't asked about."""
    from diagnoser import older_imports, skin_tests

    evs = [ev for _who, ev in events.read(root, None, profile)]
    log = replay(evs)
    older = older_imports.load(root, profile) if older is None else older
    recorded = recorded or any(older_imports.prints(line) for i in older for line in i.lines())
    out = Standing(list(log.added.values()), list(log.removed.values()), None, recorded, older=older, skin=_skin(log, skin, listed))
    if recorded or log.added:
        return out
    kept = _kept_as_tests(out.skin)
    papers = _Papers(root, profile, evs, older)
    found: dict[str, dict] = {}
    for doc_id, rec, waiting, f in papers.named:
        if kept and not waiting and (row := _skin_row(rec, f)) and (skin_tests.allergen(row.get("name")), doc_id) in kept:
            continue  # kept as a test result only: the brief prints it apart, so it asks no more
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
    out.unread = papers.unread(root)
    if problem := events.problem(root, profile):
        out.unread.append({"text": f"Of what you logged, {problem}. If Google Drive is still copying, wait for that; if not, restore a backup.",
                           "links": [("/setup/restore/review", "Restore a backup")], "key": None})
    said = list(_logged(evs))
    try:
        said += _asked(root, profile)
    except UserError as exc:
        out.unread.append({"text": f"Your questions for the doctor: {exc}.", "links": [(f"/briefs?profile={profile}#questions", "Questions for the doctor")], "key": None})
    for s in said:
        found.setdefault(s["key"], s)
    out.mentions = list(found.values())
    if (pending := _pending(root, profile, papers)) is None:
        out.unread.append({"text": "The list of your papers can't be read now, so nobody can tell which ones aren't in the database yet. Scan your record folders again.",
                           "links": [("/setup#step-inventory", "Scan record folders")], "key": None})
    out.pending = pending or []
    out.none = None if out.recorded else log.none
    for m in (*out.mentions, *out.unread, *out.pending):
        m["new"] = bool(out.none) and m["key"] not in out.none["shown"]
    return out


def _pending(root: Path, profile: str, papers: _Papers) -> list[dict] | None:
    """The papers that aren't in the database yet: the ones that wait in Review, and the ones the last scan found in this
    person's folders, or in one that nobody was picked for, with no reading kept. None when the scan's list can't be read.
    A picture that isn't a paper, or isn't said to be, isn't one of them."""
    from diagnoser import inventory, pages

    def paper(doc_id: str, waiting: bool, name: str) -> dict:
        return {"key": allergy_words.key(doc_id, "pending"), "name": name, "doc_id": doc_id, "waiting": waiting}  # one key: reading it alone asks nothing

    out = {}
    for doc_id, staging in papers.staged.items():
        rec = staging.get("record")
        if isinstance(rec, dict) and staging.get("status") != "skipped" and doc_id not in papers.verified and doc_id not in papers.elsewhere:
            out[doc_id] = paper(doc_id, True, docname.label(rec.get("doc_type"), rec.get("doc_date")))
    try:
        inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
        owners = inventory.root_owners(root)
    except (UserError, OSError):
        return None
    told = {*papers.refused, *papers.elsewhere, *papers.staged}
    read = {p.stem for folder in ("verified", "staging") for p in (root / folder).glob("*/*.json")}  # one read for somebody else isn't this person's
    copies = set()
    for doc_id, e in inv.entries.items():
        if (e.missing or doc_id in told or doc_id in read or not (e.is_document or (e.problem and e.kind != pages.IMAGE))
                or inventory.profile_of(e, owners) not in (profile, None) or (e.file_sha256 or doc_id) in copies):
            continue
        copies.add(e.file_sha256 or doc_id)
        out[doc_id] = paper(doc_id, False, e.name)
    return list(out.values())


def apply(conn: sqlite3.Connection) -> None:
    """Copy the added allergies into `allergies`, from the events in the cache."""
    for (pid,) in conn.execute("SELECT profile_id FROM profiles ORDER BY profile_id").fetchall():
        log = replay(json.loads(p) for (p,) in conn.execute(
            f"SELECT payload FROM events WHERE profile_id = ? AND kind IN ({', '.join('?' * len(KINDS))}) ORDER BY ts, day, machine, seq, id",
            (pid, *KINDS)).fetchall())
        conn.executemany("INSERT INTO allergies (profile_id, substance, reaction, basis) VALUES (?, ?, ?, 'self')",
                         [(pid, a["substance"], a["reaction"]) for a in log.added.values()])


# ---- the form ----------------------------------------------------------------------------------------------------


def act(root: Path, profile: str, form: dict, machine: str, today: str | None = None, skin: Iterable[dict] = (),
        listed: Iterable[str] = ()) -> str:
    """Apply one form post; returns the message key. Raises a UserError with a reason the page shows. `skin` and `listed`
    are `standing`'s, for an answer to a positive skin test."""
    from diagnoser import issues
    from diagnoser.medications import _stamps

    today = today or date.today().isoformat()
    evs = [ev for _who, ev in events.read(root, (*KINDS, *_DOCUMENT), profile)]
    log = replay(evs)
    action = form.get("action")
    if action == "none":
        now = standing(root, profile, skin=skin, listed=listed)  # as the page showed it, less what is kept as a test result only
        if now.held:  # said at once, and nothing is saved: an answer is only taken when the brief can print it
            raise UserError(now.held)
        if now.nka:
            return "allergies_none"  # pressed twice
        if form.get("seen") != now.seen:
            raise UserError("what may name an allergy changed since the page was loaded; read the list under Allergies, then answer again")
        ev, done = events.new(NONE, date=today, shown=sorted(m["key"] for m in now.shown)), "allergies_none"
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
    elif action == "skin_test":
        line = next((i for i in _skin(log, skin, listed) if i["key"] == form.get("test")), None)
        if line is None or line["added"]:
            raise UserError("that skin test changed since the page was loaded; reload the page")
        answer = form.get("answer")
        if answer == "add":
            if allergy_words.says_none(line["name"]):
                raise UserError("that skin test has no allergen's name; add the allergy in your own words under Add an allergy")
            ev, done = events.new(ADDED, substance=line["name"], reaction=None, date=today, skin_test=line["key"]), "skin_test_added"
        elif answer in SKIN_ANSWERS:
            ev = events.new(SKIN_ANSWERED, test=line["key"], answer=answer, date=today)
            done = "skin_test_kept" if answer == SKIN_TEST_ONLY else "skin_test_unsure"
        else:
            raise UserError("choose one of the three answers")
    elif action == "undo_skin_test":
        ident = str(form.get("answer") or form.get("allergy") or "")
        if form.get("allergy"):
            if ident not in log.added or not log.added[ident]["skin_test"]:
                raise UserError("that answer was already changed; reload the page")
            ev = events.new(REMOVED, allergy=ident)
        else:
            if ident not in {v["id"] for v in log.skin.values()}:
                raise UserError("that answer was already changed; reload the page")
            ev = events.new(SKIN_UNDONE, answer=ident)
        done = "skin_test_undone"
    elif action == "settle":
        from diagnoser import older_imports

        ev = older_imports.answer(root, profile, form)
        done = "allergy_import_undone" if ev["action"] == older_imports.UNDO else "allergy_import_settled"
    else:
        raise UserError("unknown action")
    ev["ts"] = _stamps(root, profile, 1, (*KINDS, *_DOCUMENT))[0]
    events.append(root, profile, machine, ev)
    return done
