"""The allergies of a health-record (FHIR) file that an older version imported, checked against that file.

An import is never read again, so what an older importer recorded stays in `verified/`: one severity for several reactions,
no notes, an allergy left out (`fhir.py`). `load` reads the original that the import kept (`fhir.original`) as today's
importer does and sets each allergy beside the line recorded from it. Nothing here interprets a text: two lines are the
same or they aren't, but for case and spaces. The person picks, on Briefs.

**Which line comes from which allergy** (`_pair`): by the row an older importer made of it (`fhir.read_again`), traced
through the corrections made since (`rowkey`); then, when the privacy list changed since, by the same substance. So a line
the person corrected or dropped is still known as that allergy's. A match that isn't certain, such as two allergies of one
name with a line between them that can't be traced, is no match: the allergy and the line are each asked about.

**What waits** (`Import.waiting`), until the person presses:

- `file` and `recorded`: the line differs. They keep it, or take the file's words;
- `file` alone: the file holds it and nothing was recorded. They add it, or leave it out;
- `recorded` alone: no allergy in the file fits the line, as when the privacy list changed since. They keep it, or drop it
  on the document's rows;
- a file that is gone (`Import.gone`): nobody can compare it, so its lines wait together until they say that they checked them.

A line they dropped stays dropped, and isn't asked about. One exception: the file names another substance than the line
they dropped ("Drug allergy", where the file also names penicillin), so they never saw that one. A line they corrected
prints in their words, though it is asked about; while a part of it that the file has otherwise, such as the severity, is still
the older importer's, it is marked "not confirmed" too, also when they had picked the file's words before they corrected it.
A line they corrected that no allergy in the file matches, or whose file is gone, is marked and asked about whatever it says.
When a line they corrected or dropped can't be traced to an allergy in the file, one that no line matches may be that line
(`Item.withheld`): it is asked about, and the brief says only that the allergies aren't confirmed. A spot check of an import
looks at a sample and settles nothing here.

**What prints** (`Import.lines`, on the brief, and by `apply` in the database that search and agents read): while one
waits, the file's words, marked suspected ("not confirmed"); with no file to read, the recorded line, marked the same and
without its severity. Once settled, what they picked.

**The event** is `allergy_import_settled`, one kind for every answer: `doc_id`, `entry` (the allergy's place in the file,
which never changes, since a document is named by its file's hash; none for a line alone or a whole file), `row_key` (the
recorded line, when there is one), `action` (`file`, `recorded`, `leave_out` or `undo`), and with `file` the words picked (`read`),
so that they print whatever becomes of the file. The answer for a whole file names the lines it covers (`row_keys`), so one
restored later is asked about. An answer given beside a line counts only for that line. Adding and dropping couldn't say
"keep this line" or "leave this out", and an added allergy has no severity and is cut at 200 characters. The last answer for
a place wins. A version that doesn't know the kind passes it over, and prints what was recorded.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from diagnoser import allergy_log, allergy_words, events, fhir, ideas, rowdrop, rowkey
from diagnoser.errors import UserError
from diagnoser.records import check_document
from diagnoser.scrub import Scrubber

KIND = allergy_log.IMPORT_SETTLED
FILE, RECORDED, LEAVE_OUT, UNDO = "file", "recorded", "leave_out", "undo"
SHOWN = ("substance", "reaction", "severity", "certainty")  # what a line says; `rxcui` goes with it, unseen
_WORDS = (*SHOWN, "rxcui")


def _part(row: dict, key: str) -> str:
    return " ".join(str(row.get(key) or "").split()).casefold()


def _name(row: dict) -> str:
    return _part(row, "substance")


def _said(row: dict) -> tuple | None:
    """What a line says, to compare; None for a "No known allergies" with nothing beside it, which prints nowhere."""
    if allergy_words.says_none(row.get("substance") or "") and allergy_words.no_reaction(row.get("reaction")):
        return None
    return tuple(_part(row, k) for k in SHOWN)


def prints(row: dict) -> bool:
    """Whether a line is an allergy's."""
    return _said(row) is not None


def _unsure(row: dict) -> dict:
    return row | {"certainty": ideas.SUSPECTED}


@dataclass
class Item:
    """One allergy to compare."""

    doc_id: str
    file: dict | None = None  # as today's importer reads it
    entry: int | None = None  # its place in the file
    recorded: dict | None = None
    row: int | None = None  # the recorded line's place in the document
    row_key: str | None = None
    theirs: bool = False  # the person corrected the recorded line
    choice: str = ""
    picked: dict | None = None  # the words they picked, for `file`
    by_none: bool = False  # left out by their "No known allergies", given when they were shown it
    again: bool = False  # they corrected the line after they had picked the file's words
    loose: bool = False  # no line is certain to be it, but one that matches nothing in the file may be
    withheld: bool = False  # and that may be a line they corrected or dropped, so the brief doesn't name it

    @property
    def key(self) -> str:
        """Names what the page showed, so that a press counts for exactly that."""
        return allergy_words.key(self.doc_id, self.entry, self.file, self.recorded, self.row_key)

    @property
    def place(self) -> dict:
        """What an event names it by."""
        return {k: v for k, v in (("doc_id", self.doc_id), ("entry", self.entry), ("row_key", self.row_key)) if v is not None}


@dataclass
class Import:
    doc_id: str
    label: str
    authored_by: str | None
    rows: list[dict]
    kept: list[int]  # the recorded lines that aren't dropped
    keys: list[str] = field(default_factory=list)  # each line's row key
    gone: bool = False  # its original isn't here, or can't be read
    checked: bool = False  # they said that they checked it while it was gone
    covered: set[int] = field(default_factory=set)  # the lines that answer was about
    by_none: bool = False  # by their "No known allergies", given when they were shown that it is gone
    theirs: set[int] = field(default_factory=set)  # the lines they corrected
    doubted: set[int] = field(default_factory=set)  # those of them that may still be, or have a part, as the older importer read it wrongly
    changed: bool = False  # they corrected or dropped something in it
    items: list[Item] = field(default_factory=list)
    texts: set[str] = field(default_factory=set)  # what `fhir.left_out_allergies` calls its allergies

    @property
    def waiting(self) -> list[Item]:
        return [i for i in self.items if not i.choice]

    @property
    def settled(self) -> list[Item]:
        return [i for i in self.items if i.choice]

    @property
    def unchecked(self) -> bool:
        """Whether nobody can compare the file, and it or a line of it waits for the person to say that they checked."""
        return self.gone and (not self.checked or bool(self.unsure_rows))

    @property
    def may_lack(self) -> bool:
        """Whether the file may hold an allergy that `lines` doesn't have."""
        return self.gone and not self.checked or any(i.withheld for i in self.waiting)

    @property
    def together(self) -> list[int]:
        """The lines of a file that is gone that one answer covers: all but those asked about one by one."""
        done = {i.row for i in self.items}
        return [n for n in self.kept if n not in done and _said(self.rows[n])]

    @property
    def unsure_rows(self) -> list[dict]:
        """Those of them that no answer covers yet."""
        return [self.rows[n] for n in self.together if n not in self.covered]

    @property
    def key(self) -> str:
        return allergy_words.key(self.doc_id, "gone", [self.rows[n] for n in self.together])

    def replaced(self) -> tuple[dict[int, dict], list[dict]]:
        """(recorded line's place -> what stands for it, the allergies with no line of their own)."""
        out = {n: self.rows[n] for n in self.kept}
        if self.gone:
            out |= {n: self._waits(n) for n, row in out.items() if _said(row) and n not in self.covered}
        more = []
        for i in self.items:
            if i.choice == LEAVE_OUT or (i.withheld and not i.choice):
                continue
            if i.choice == RECORDED:
                line = i.recorded
            elif i.choice == FILE:
                line = {"basis": "clinician", **i.picked}
            elif i.row in self.covered and not i.again:
                continue
            elif i.theirs or i.file is None:
                line = self._waits(i.row)
            else:
                line = _unsure(i.file)
            if i.row is None:
                more.append(line)
            elif i.row in out:
                out[i.row] = line
        return out, more

    def _waits(self, n: int) -> dict:
        """A recorded line that can't be told from the file: theirs in their words, any other without its severity."""
        row = self.rows[n]
        if n in self.theirs:
            return _unsure(row) if n in self.doubted else row
        return _unsure({k: v for k, v in row.items() if k != "severity"})

    def lines(self) -> list[dict]:
        """The allergies as they print now."""
        out, more = self.replaced()
        return [{**row, "doc_id": self.doc_id, "authored_by": self.authored_by} for row in (*(out[n] for n in sorted(out)), *more)]


# ---- which line comes from which allergy ------------------------------------------------------------------------


def _corrections(history: rowkey.History, stamp: str) -> tuple[list[dict[str, str | None]], bool]:
    """(what each correction made of the allergy lines, the first correction first; whether that is every one: an entry may not
    be synced yet, or be from before row keys)."""
    out, seen = [], set()
    while stamp in history and stamp not in seen:
        seen.add(stamp)
        stamp, tables = history[stamp]
        out.append(tables.get("allergies", {}))
    return out[::-1], stamp.startswith("1-")


@dataclass
class _Pairs:
    rows: dict[int, int | None] = field(default_factory=dict)  # entry -> its recorded line, None for one a correction dropped
    origin: dict[int, dict] = field(default_factory=dict)  # entry -> that line as it was imported, when that is known
    theirs: set[int] = field(default_factory=set)  # the lines the person corrected
    doubted: set[int] = field(default_factory=set)  # those of them that match nothing, or have a part that may still be the older importer's and isn't the file's
    loose: set[int] = field(default_factory=set)  # entries that a line which matches nothing may come from
    withheld: set[int] = field(default_factory=set)  # those of them where the person changed or dropped such a line


def _pair(entries: list[tuple[int, dict, list[dict]]], rows: list[dict], kept: list[int], steps: list[dict[str, str | None]], every: bool) -> _Pairs:
    """Which recorded line comes from which allergy of the file, where that is certain."""
    out = _Pairs()
    now = rowkey.prints(rows)
    # Each line's print as it was imported -> its place now, None for one a correction dropped.
    start: dict[str, int | None] = {_back(steps[:i], p): None for i, step in enumerate(steps) for p, became in step.items() if not isinstance(became, str)}
    start |= {_back(steps, p): n for n, p in enumerate(now)}
    out.theirs = {n for p, n in start.items() if n is not None and _hash(p) != _hash(now[n])}

    def touched(print_: str) -> bool:
        return not every or start[print_] not in kept or start[print_] in out.theirs

    free = defaultdict(list)  # hash -> the lines imported so that no entry has yet, in the file's order
    for p in sorted(start, key=lambda p: int(p.split(".")[1])):
        free[_hash(p)].append(p)
    left = {entry: was for entry, _file, was in entries if was}
    for exact in (True, False):
        want = defaultdict(list)
        for entry, was in left.items():
            row = next((r for r in (was[:1] if exact else was[1:]) if free.get(_hash(rowkey.prints([r])[0]))), None)
            if row is not None:
                want[_hash(rowkey.prints([row])[0])].append((entry, row))
        for hash_, found in want.items():
            if len(found) != len(free[hash_]):
                continue  # nobody can say whose line it is
            for (entry, row), p in zip(found, free[hash_], strict=False):
                out.rows[entry], out.origin[entry] = start[p], row
                del left[entry]
            free[hash_] = []

    # Lines that no reading gives: the privacy list changed since, or a version this one can't retrace.
    over = {p for ps in free.values() for p in ps}
    if not every:
        out.theirs |= {n for p in over if (n := start[p]) is not None}  # any of them may be in the person's words
    names = {entry: {_name(r) for r in was} for entry, was in left.items()}
    if len(start) == sum(bool(was) for _entry, _file, was in entries) or not any(map(touched, over)):
        plain = defaultdict(list)
        for n in sorted(n for p in over if (n := start[p]) is not None and n not in out.theirs):
            plain[_name(rows[n])].append(n)
        same: dict[int, int] = {}
        for name, lines in plain.items():
            found = [entry for entry in left if name in names[entry]]
            if len(found) == len(lines) and not any(len(names[entry] & plain.keys()) > 1 for entry in found):
                same |= zip(found, lines, strict=False)
        order = [n for _entry, n in sorted((out.rows | same).items()) if n is not None]
        if order == sorted(order):  # an importer writes its lines in the file's order, and nothing moves them since
            out.rows |= same
            out.origin |= {entry: rows[n] for entry, n in same.items()}
        left = {entry: was for entry, was in left.items() if entry not in out.rows}
        over = {p for p in over if start[p] is None or start[p] not in out.rows.values()}
        if len(left) == len(over) == 1:
            (entry,), (n,) = left, (start[p] for p in over)
            if n in kept and _name(rows[n]) in names[entry]:
                out.rows[entry] = n
                left, over = {}, set()
    if over:
        out.loose = set(left)
        out.withheld = set(left) if any(map(touched, over)) else set()
    elif not every:
        out.loose = out.withheld = set(left)

    out.doubted = out.theirs - set(out.rows.values())  # nothing says what the importer made of these, or that the person changed more than a space
    for entry, file, _was in entries:
        if (n := out.rows.get(entry)) not in out.theirs:
            continue
        if (old := out.origin.get(entry)) is None:
            if _said(rows[n]) != _said(file):
                out.doubted.add(n)  # nobody can say which part they changed: saving a correction also tidies the spaces of every line
        elif _said(rows[n]) == _said(old):
            out.theirs.discard(n)  # the correction changed nothing that is read
        elif any(_part(file, k) != _part(rows[n], k) == _part(old, k) for k in SHOWN):
            out.doubted.add(n)
    return out


def _hash(print_: str) -> str:
    return print_.split(".")[0]


def _back(steps: list[dict[str, str | None]], print_: str) -> str:
    """The print a line had before these corrections."""
    for step in reversed(steps):
        print_ = next((old for old, became in step.items() if became == print_), print_)
    return print_


def _answers(evs: list[dict]) -> dict[int | str | None, dict]:
    """The last answer for each place in the file, for each line alone (by the key it was given for) and for the whole file
    (None), the latest one last."""
    out: dict[int | str | None, dict] = {}
    for ev in evs:
        entry, row_key, action = ev.get("entry"), ev.get("row_key"), ev.get("action")
        at = entry if isinstance(entry, int) and not isinstance(entry, bool) else str(row_key) if row_key is not None else None
        read = ev["read"] if isinstance(ev.get("read"), dict) else {}
        read = {k: v for k in _WORDS if isinstance(v := read.get(k), str) and v and (k != "certainty" or v == ideas.SUSPECTED)}
        whole = action == RECORDED or action == FILE and "substance" in read or action == LEAVE_OUT and isinstance(at, int) and row_key is None
        if whole or action == UNDO:
            out.pop(at, None)
        if whole:
            out[at] = ev | {"read": read}
    return out


def _compare(imp: Import, rec: dict, evs: list[dict], history: rowkey.History, entries: list[tuple[int, dict, list[dict]]] | None) -> None:
    """Fill in the import's items."""
    stamp, imp.keys = rowkey.stamp(rec), rowkey.keys(rec, "allergies")
    pairs = _pair(entries or [], imp.rows, imp.kept, *_corrections(history, stamp))
    imp.theirs, imp.doubted = pairs.theirs, pairs.doubted
    places = _answers(evs)
    prints = {k.split(".", 1)[1]: n for n, k in enumerate(imp.keys)}

    def line(row_key) -> int | None:
        """The place now of the line an answer named."""
        return prints.get(rowkey.trace(row_key, "allergies", history, stamp))

    def settled(item: Item, ev: dict | None) -> Item:
        if ev is None:
            return item
        if ev["action"] == FILE and item.row is not None and imp.keys[item.row].split(".")[1] != str(ev["row_key"]).split(".")[1]:
            item.again = entries is None or item.row not in imp.theirs or item.row in imp.doubted  # they corrected the line since
            item.choice = "" if item.again else RECORDED
            if item.again:
                item.row_key = imp.keys[item.row]  # the next answer is about the line as it is now
        else:
            item.choice, item.picked = ev["action"], ev["read"] or None
        return item

    if (whole := places.pop(None, None)) is not None:
        about = whole.get("row_keys")
        imp.checked, imp.covered = True, {n for k in (about if isinstance(about, list) else []) if (n := line(k)) is not None}
    if entries is None:  # what they settled before the file went: the latest answer about a line counts
        done = set()
        for at, ev in reversed(places.items()):
            entry, n = at if isinstance(at, int) else None, None
            if "row_key" in ev:
                if (n := line(ev["row_key"])) not in imp.kept or n in done:
                    continue
                done.add(n)
            elif ev["action"] != FILE:
                continue
            imp.items.append(settled(Item(imp.doc_id, ev["read"] or None, entry, imp.rows[n] if n is not None else None, n, ev.get("row_key"), n in imp.theirs), ev))
        imp.items.reverse()
        return
    for entry, file, _was in entries:
        n, ev = pairs.rows.get(entry), places.get(entry)
        if ev is not None and "row_key" in ev:
            at = line(ev["row_key"])
            if n not in imp.kept and at not in imp.kept and rowkey.leads(ev["row_key"], history, stamp):
                continue  # they dropped the line that they had answered beside this allergy
            if n is None or at != n:
                ev = None  # that answer was about another line
        elif n in imp.kept:
            ev = None  # given while no line was known to be this one
        if n in imp.kept:
            item = settled(Item(imp.doc_id, file, entry, imp.rows[n], n, imp.keys[n], n in imp.theirs), ev)
            if item.choice or _said(file) != _said(imp.rows[n]):
                imp.items.append(item)
            continue
        if entry in pairs.rows and ev is None:  # they dropped its line, and it named this allergy or they named it so themselves
            if _name(file) in {_name(pairs.origin[entry]), *([_name(imp.rows[n])] if n is not None else [])}:
                continue
        if _said(file) is not None:
            item = Item(imp.doc_id, file, entry, loose=entry in pairs.loose, withheld=entry in pairs.withheld)
            imp.items.append(settled(item, ev if ev is not None and ev["action"] != RECORDED else None))
    alone = {line(ev["row_key"]): ev for at, ev in places.items() if isinstance(at, str)}
    for n in imp.kept:
        if n not in pairs.rows.values() and _said(imp.rows[n]) is not None:
            ev = alone.get(n)
            imp.items.append(settled(Item(imp.doc_id, None, None, imp.rows[n], n, ev["row_key"] if ev else imp.keys[n], n in imp.theirs), ev))


# ---- the older imports of one person ----------------------------------------------------------------------------


@lru_cache(maxsize=4096)
def _record(path: Path, _changed: int, _size: int) -> dict | None:
    """The document when an older version imported it from a FHIR file, else None."""
    data = path.read_bytes()
    if b"fhir" not in data:
        return None
    rec = json.loads(data)
    if not isinstance(rec, dict) or rec.get("source_kind") != "fhir" or fhir.importer_version(rec) >= fhir.ALLERGIES_SINCE:
        return None
    check_document(path.stem, rec)
    return rec


def load(root: Path, profile: str) -> list[Import]:
    """Each older import of the person's, its allergies compared with its file's. An unreadable document is left to the
    pages that say so."""
    records: dict[str, dict] = {}
    for path in sorted((root / "verified" / profile).glob("*.json")):
        try:
            st = path.stat()
            if (rec := _record(path, st.st_mtime_ns, st.st_size)) is not None:
                records[path.stem] = rec
        except (OSError, ValueError, UserError):
            continue
    if not records:
        return []
    evs = [ev for _who, ev in events.read(root, None, profile)]
    gone, history = rowdrop.dropped_in(root, profile, records), rowkey.lineage(evs)
    none = allergy_log.replay(evs).none
    try:
        scrub = Scrubber.from_identities(root / "private" / "identities.json")
    except UserError:
        scrub = None  # nothing may be read from a file unmasked
    out = []
    for doc_id, rec in records.items():
        rows = [r for r in rec.get("allergies") or [] if isinstance(r, dict)]
        away = gone.get(doc_id, {}).get("allergies", set())
        imp = Import(doc_id, f"health-record file, {rec.get('doc_date') or 'no date'}", rec.get("authored_by"), rows, [n for n in range(len(rows)) if n not in away])
        entries = None
        found = fhir.original(root, profile, doc_id) if scrub is not None else None
        try:
            if found is not None:
                entries = [(n, *got) for n, res in found if (got := fhir.read_again(res, scrub, fhir.importer_version(rec))) is not None]
                held = {c.get("label") for c in rec.get("conditions") or []}
                kinds = dict(found)
                if fhir.importer_version(rec) >= 9:  # it kept a condition with no words as one, but for a blank name
                    held |= {e[1]["substance"] for e in entries if not fhir.label_as_given(kinds[e[0]].get("code"))}
                entries = [e for e in entries if kinds[e[0]]["resourceType"] != "Condition" or e[1]["substance"] not in held]
                imp.texts = {t for n, _file, _was in entries if (t := fhir.told_once(kinds[n]))}
        except (AttributeError, TypeError, KeyError, ValueError):  # not shaped as FHIR
            entries = None
        imp.gone = entries is None
        imp.changed = bool(history.get(doc_id) or gone.get(doc_id))
        _compare(imp, rec, [ev for ev in evs if ev.get("kind") == KIND and ev.get("doc_id") == doc_id], history.get(doc_id, {}), entries)
        if none:
            _covered(imp, none["shown"], root, profile, rec, dict(found or ()))
        out.append(imp)
    return out


def _covered(imp: Import, shown: set[str], root: Path, profile: str, rec: dict, resources: dict[int, dict]) -> None:
    """What the person's "No known allergies" settled: it was given while the page showed them these."""
    if imp.gone:
        imp.by_none = not imp.checked and allergy_log.import_key(imp.doc_id) in shown
        imp.checked = imp.checked or imp.by_none
        return
    seen = {text for n, text in enumerate(fhir.left_out_allergies(root, profile, imp.doc_id, rec) or [])
            if allergy_log.left_out_mention(text, n).key(imp.doc_id) in shown}
    for item in imp.items:
        if not item.choice and item.recorded is None and fhir.told_once(resources[item.entry]) in seen:
            item.choice, item.by_none = LEAVE_OUT, True


def saved_before(root: Path, profile: str, saved: dict) -> bool:
    """Whether a saved brief lists allergies from before these were compared, so that they may be wrong or incomplete. What
    the person did with a line since doesn't mend what that brief says."""
    listed = (saved.get("sections") or {}).get("allergies")
    if not isinstance(listed, dict) or "unchecked" in listed or "allergies" in (saved.get("hidden") or ()):
        return False
    return any(i.items or i.gone or i.changed for i in load(root, profile))


def to_check(root: Path, profile: str, doc_id: str) -> bool:
    """Whether an import has allergies that wait for the person."""
    return any(i.doc_id == doc_id and (i.waiting or i.unchecked) for i in load(root, profile))


# ---- the answers ------------------------------------------------------------------------------------------------


def answer(root: Path, profile: str, form: dict) -> dict:
    """The event for one press on Briefs. Raises a UserError with a reason the page shows."""
    stale = UserError("what the page showed changed since it was loaded; read it again under Allergies, then choose")
    imp = next((i for i in load(root, profile) if i.doc_id == form.get("doc_id")), None)
    choice = form.get("choice")
    if imp is None:
        raise stale
    if form.get("seen") == imp.key and (imp.unchecked and choice == RECORDED or imp.gone and imp.checked and not imp.by_none and choice == UNDO):
        return events.new(KIND, doc_id=imp.doc_id, action=choice, **({"row_keys": [imp.keys[n] for n in imp.together]} if choice == RECORDED else {}))
    item = next((i for i in imp.items if i.key == form.get("seen")), None)
    if item is None or item.by_none or bool(item.choice) != (choice == UNDO):
        raise stale
    offered = {FILE: item.file is not None, RECORDED: item.recorded is not None, LEAVE_OUT: item.recorded is None, UNDO: True}
    if not offered.get(choice):
        raise UserError("choose one of the two lines")
    return events.new(KIND, **item.place, action=choice, **({"read": {k: item.file[k] for k in _WORDS if item.file.get(k)}} if choice == FILE else {}))


# ---- the database -----------------------------------------------------------------------------------------------


def apply(conn: sqlite3.Connection, root: Path) -> None:
    """Put in `allergies` what stands now for each older import's lines, for search, `query` and `context`. A line keeps its
    id and row key; an allergy with no line of its own goes last."""
    for pid, token in conn.execute("SELECT profile_id, token FROM profiles ORDER BY profile_id").fetchall():
        here = {d for (d,) in conn.execute("SELECT doc_id FROM documents WHERE profile_id = ?", (pid,))}
        for imp in load(root, token):
            if imp.doc_id not in here:
                continue
            ids = [i for (i,) in conn.execute("SELECT id FROM allergies WHERE doc_id = ? ORDER BY id", (imp.doc_id,))]
            now, more = imp.replaced()
            if len(ids) != len(now):  # a document another computer changed a moment ago: the next rebuild has it
                continue
            for row_id, n in zip(ids, sorted(now), strict=False):
                conn.execute("UPDATE allergies SET substance = ?, reaction = ?, severity = ?, certainty = ?, rxcui = ? WHERE id = ?",
                             (*(now[n].get(k) for k in _WORDS), row_id))
            conn.executemany("INSERT INTO allergies (profile_id, doc_id, substance, reaction, severity, certainty, rxcui, basis) VALUES (?, ?, ?, ?, ?, ?, ?, 'clinician')",
                             [(pid, imp.doc_id, *(row.get(k) for k in _WORDS)) for row in more])
