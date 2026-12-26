"""The allergies of a health-record (FHIR) file that an older version imported, checked against that file.

An import is never read again, so what an older importer recorded stays in `verified/`: one severity for several reactions,
no notes, an allergy left out (`fhir.py`). `load` reads the original that the import kept (`fhir.original`) as today's
importer does and sets each allergy beside the line recorded from it. Nothing here interprets a text: two lines are the
same or they aren't, but for case and spaces. The person picks, on Briefs.

**Which line comes from which allergy** (`_pair`): by the rows an older importer can have made of it (`fhir.read_again`),
traced through the corrections made since (`rowkey`); then by the same substance, in the file's order. So a line the person
corrected or dropped is still known as that allergy's.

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
When a line they corrected or dropped can't be traced to an allergy in the file, one that seems left out may be that line
(`Item.withheld`): it is asked about, and the brief says only that the allergies aren't confirmed. A spot check of an import
looks at a sample and settles nothing here.

**What prints** (`Import.lines`, on the brief, and by `apply` in the database that search and agents read): while one
waits, the file's words, marked suspected ("not confirmed"); with no file to read, the recorded line, marked the same and
without its severity. Once settled, what they picked.

**The event** is `allergy_import_settled`, one kind for every answer: `doc_id`, `entry` (the allergy's place in the file,
which never changes, since a document is named by its file's hash; none for a line alone or a whole file), `row_key` (the
recorded line, when there is one), `action` (`file`, `recorded`, `leave_out` or `undo`), and with `file` the words picked (`read`),
so that they print whatever becomes of the file. Adding and dropping couldn't say "keep this line" or "leave this out",
and an added allergy has no severity and is cut at 200 characters. The last answer for a place wins. A version that doesn't
know the kind passes it over, and prints what was recorded.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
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
    withheld: bool = False  # nothing is recorded, but it may be a line they corrected or dropped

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
    gone: bool = False  # its original isn't here, or can't be read
    checked: bool = False  # they checked its lines while it was gone
    by_none: bool = False  # by their "No known allergies", given when they were shown that it is gone
    theirs: set[int] = field(default_factory=set)  # the lines they corrected
    doubted: set[int] = field(default_factory=set)  # those of them that may still have a part that the older importer read wrongly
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
        """Whether nobody can tell what the file holds, and the person hasn't said that they checked."""
        return self.gone and not self.checked

    @property
    def may_lack(self) -> bool:
        """Whether the file may hold an allergy that `lines` doesn't have."""
        return self.unchecked or any(i.withheld for i in self.waiting)

    @property
    def unsure_rows(self) -> list[dict]:
        """The recorded lines of a file that is gone, but for those settled one by one or corrected with no severity left."""
        done = {i.row for i in self.settled} | (self.theirs - self.doubted)
        return [self.rows[n] for n in self.kept if n not in done and _said(self.rows[n])]

    @property
    def key(self) -> str:
        return allergy_words.key(self.doc_id, "gone", self.unsure_rows)

    def replaced(self) -> tuple[dict[int, dict], list[dict]]:
        """(recorded line's place -> what stands for it, the allergies with no line of their own)."""
        out = {n: self.rows[n] for n in self.kept}
        if self.unchecked:
            out |= {n: self._waits(n) for n, row in out.items() if _said(row)}
        more = []
        for i in self.items:
            if i.choice == LEAVE_OUT or (i.withheld and not i.choice):
                continue
            if i.choice == RECORDED:
                line = i.recorded
            elif i.choice == FILE:
                line = {"basis": "clinician", **i.picked}
            elif i.recorded is not None and self.checked and not i.again:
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


def _corrections(history: rowkey.History, stamp: str) -> list[dict[str, str | None]]:
    """What each correction made of the allergy lines, the first correction first."""
    out, seen = [], set()
    while stamp in history and stamp not in seen:
        seen.add(stamp)
        stamp, tables = history[stamp]
        out.append(tables.get("allergies", {}))
    return out[::-1]


def _pair(entries: list[tuple[int, dict, list[dict]]], rows: list[dict], steps: list[dict[str, str | None]]) -> tuple[dict[int, int], dict[int, dict], set[int], set[int], bool]:
    """(entry -> its recorded line, entry -> the line a correction dropped, the lines the person corrected, those of them
    with a part that may still be the older importer's and isn't the file's, whether a correction of some line can't be traced)."""
    now = {p: n for n, p in enumerate(rowkey.prints(rows))}
    theirs = {now[p] for step in steps for p in step.values() if p in now}
    paired: dict[int, int] = {}
    dropped: dict[int, dict] = {}
    count: Counter[str] = Counter()
    known: set[tuple[int, str]] = set()  # (correction, the line's print before it) of each line that is traced
    for entry, _file, was in entries:
        for row in was:
            print_ = rowkey.prints([row])[0].split(".")[0]
            way, at = _follow(steps, f"{print_}.{count[print_]}")
            if at is None:
                dropped[entry] = row
            elif at in now and now[at] not in paired.values():
                paired[entry] = now[at]
                if _said(rows[now[at]]) == _said(row):
                    theirs.discard(now[at])  # the correction changed nothing that is read
            else:
                continue
            count[print_] += 1
            known |= way
            break
    for entry, _file, was in entries:  # a version this one can't retrace, or a privacy list that changed
        if entry in paired or entry in dropped:
            continue
        names = {_name(r) for r in was}
        at = next((n for n, r in enumerate(rows) if n not in paired.values() and _name(r) in names), None)
        if at is not None:
            paired[entry] = at
    doubted = {n for n in theirs if rows[n].get("severity") and n not in paired.values()}
    for entry, file, was in entries:
        if (n := paired.get(entry)) in theirs and any(_part(rows[n], k) != _part(file, k) and _part(rows[n], k) in {_part(r, k) for r in was[1:]} for k in SHOWN):
            doubted.add(n)
    lost = any((i, p) not in known and ((at := _follow(steps[i:], p)[1]) is None or now.get(at) not in paired.values()) for i, step in enumerate(steps) for p in step)
    return paired, dropped, theirs, doubted, lost


def _follow(steps: list[dict[str, str | None]], print_: str) -> tuple[set[tuple[int, str]], str | None]:
    """(the corrections that changed a line, each with the line's print before it, and its print after them all or None)."""
    way, at = set(), print_
    for i, step in enumerate(steps):
        if at is not None and at in step:
            way.add((i, at))
            at = step[at]
    return way, at


def _answers(evs: list[dict]) -> tuple[dict[int, dict], dict[str, dict], dict | None]:
    """The last answer for each place in the file, for each line alone (by its key), and for the whole file."""
    places: dict[object, dict] = {}
    for ev in evs:
        entry, row_key = ev.get("entry"), ev.get("row_key")
        at = entry if isinstance(entry, int) and not isinstance(entry, bool) else str(row_key) if row_key is not None else None
        if ev.get("action") == FILE:
            read = ev["read"] if isinstance(ev.get("read"), dict) else {}
            read = {k: v for k in _WORDS if isinstance(v := read.get(k), str) and v and (k != "certainty" or v == ideas.SUSPECTED)}
            if "substance" in read:
                places[at] = ev | {"read": read}
        elif ev.get("action") in (RECORDED, LEAVE_OUT):
            places[at] = ev
        elif ev.get("action") == UNDO:
            places.pop(at, None)
    return {k: v for k, v in places.items() if isinstance(k, int)}, {k: v for k, v in places.items() if isinstance(k, str)}, places.get(None)


def _compare(imp: Import, rec: dict, evs: list[dict], history: rowkey.History, entries: list[tuple[int, dict, list[dict]]] | None) -> None:
    """Fill in the import's items."""
    steps, stamp, keys = _corrections(history, rowkey.stamp(rec)), rowkey.stamp(rec), rowkey.keys(rec, "allergies")
    paired, dropped, imp.theirs, imp.doubted, lost = _pair(entries or [], imp.rows, steps)
    by_entry, by_row, whole = _answers(evs)
    imp.checked = whole is not None
    prints = {k.split(".", 1)[1]: n for n, k in enumerate(keys)}

    def line(ev: dict) -> int | None:
        """The place now of the line an answer named."""
        return prints.get(rowkey.trace(ev.get("row_key"), "allergies", history, stamp))

    def since(ev: dict) -> bool:
        """Whether that line was corrected after the answer."""
        n = line(ev)
        return n is not None and keys[n].split(".", 1)[1] != str(ev["row_key"]).split(".", 1)[1]

    def settled(item: Item, ev: dict | None) -> Item:
        if ev is None:
            return item
        if ev["action"] == FILE and item.row is not None and "row_key" in ev and since(ev):  # the line says something else since
            item.again = entries is None or item.row not in imp.theirs or item.row in imp.doubted
            item.choice = "" if item.again else RECORDED
        else:
            item.choice, item.picked = ev["action"], ev.get("read")
        return item

    used = set(paired.values())
    lost = lost or any(n not in imp.kept and n not in used for n in range(len(imp.rows)))
    for entry, file, _was in entries or []:
        ev, n = by_entry.get(entry), paired.get(entry)
        old = dropped.get(entry) or (imp.rows[n] if n is not None and n not in imp.kept else None)
        if old is not None:  # they dropped its line
            if ev is not None and "row_key" in ev or ev is None and (_name(old) == _name(file) or _said(file) is None):
                continue
            n = None
        if n is None:
            if _said(file) is not None:
                imp.items.append(settled(Item(imp.doc_id, file, entry, withheld=lost), ev if ev is None or ev["action"] != RECORDED else None))
        else:
            ev = ev if ev is not None and ev["action"] != LEAVE_OUT else None
            item = settled(Item(imp.doc_id, file, entry, imp.rows[n], n, keys[n], n in imp.theirs), ev)
            if item.choice or _said(file) != _said(imp.rows[n]):
                imp.items.append(item)
    if entries is None:  # what they settled before the file went
        for entry, ev in sorted(by_entry.items()):
            n = line(ev) if "row_key" in ev else None
            if n in imp.kept or "row_key" not in ev and ev["action"] == FILE:
                imp.items.append(settled(Item(imp.doc_id, ev.get("read"), entry, imp.rows[n] if n is not None else None, n, keys[n] if n is not None else None, n in imp.theirs), ev))
        for row_key, ev in by_row.items():
            if (n := line(ev)) in imp.kept:
                imp.items.append(settled(Item(imp.doc_id, None, None, imp.rows[n], n, row_key), ev))
        return
    alone = {line(ev): ev for ev in by_row.values()}
    for n in imp.kept:
        if n not in used and (n not in imp.theirs or n in imp.doubted) and _said(imp.rows[n]) is not None:
            imp.items.append(settled(Item(imp.doc_id, None, None, imp.rows[n], n, keys[n], n in imp.theirs), alone.get(n)))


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
                entries = [(n, *got) for n, res in found if (got := fhir.read_again(res, scrub)) is not None]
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


def saved_before(root: Path, profile: str, listed) -> bool:
    """Whether a saved brief's allergies (`listed`) are from before these were compared, and may be wrong or incomplete. What
    the person did with a line since doesn't mend what that brief says."""
    return isinstance(listed, dict) and "unchecked" not in listed and any(i.items or i.gone or i.changed for i in load(root, profile))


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
    if form.get("seen") == imp.key and imp.gone and not imp.by_none and choice == (UNDO if imp.checked else RECORDED):
        return events.new(KIND, doc_id=imp.doc_id, action=choice)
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
            for row_id, n in zip(ids, sorted(now)):
                conn.execute("UPDATE allergies SET substance = ?, reaction = ?, severity = ?, certainty = ?, rxcui = ? WHERE id = ?",
                             (*(now[n].get(k) for k in _WORDS), row_id))
            conn.executemany("INSERT INTO allergies (profile_id, doc_id, substance, reaction, severity, certainty, rxcui, basis) VALUES (?, ?, ?, ?, ?, ?, ?, 'clinician')",
                             [(pid, imp.doc_id, *(row.get(k) for k in _WORDS)) for row in more])
