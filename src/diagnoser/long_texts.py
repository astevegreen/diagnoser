"""Texts too long for one document, read as parts (PLAN §6.6).

A text over 3,000 lines or 300 KB, such as a full chat export, is no document of its own. The scan cuts it
(text_parts.py) and keeps the file under `Inventory.long_texts`; each part is a document like any other, with its own
`doc_id`, author, preview, approval, reply cache and review. `Entry.part` says which lines of which file it is, so a
part's lines count from 1 and the page can say where they stand.

**The same text gives the same parts.** A part is named by a hash of its lines, and a file seen before keeps its cuts.
A later copy of a file, longer or changed, under the same name or another, keeps every known part it still holds, with
what the owner said about it, and only the rest is new. A part that it no longer holds stays as a missing document when
it was read, and the part in its place says what it replaces (`new_copy_of`); one never read is dropped.

**Nothing is decided for a new part** beyond what the owner said of the file: whose it is, and that they or an AI chat
wrote it. It still waits for its own look and approval.

`by_file` and `one_a_file` let the pages ask once for a file instead of once a part.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path

from diagnoser import doclines, text_parts, textdoc
from diagnoser.errors import UserError
from diagnoser.inventory import KEEP_NOTE, LEAVE_OUT, PERSONAL, Entry, Inventory, Part, doc_id_for, is_read, sha256_file
from diagnoser.pages import TEXT, TOO_LARGE

SHOWN_TOGETHER = 10  # parts on one page to look through and approve: about 3 MB of text at most


# ---- the scan -----------------------------------------------------------------------


def _too_long(e: Entry) -> bool:
    if e.kind != TEXT or e.missing or e.problem or e.part or e.parts:
        return False
    if e.format in doclines.VERSIONS:
        return e.lines is None  # its converter stopped at the limit, or found nothing to read
    return (e.lines or 0) > textdoc.MAX_LINES or (e.size or 0) > textdoc.MAX_BYTES


def _read(path: Path, e: Entry) -> doclines.Converted | None:
    """The lines of a file too long for one document; None when it isn't, or can't be read now. Marks one that is too
    long to be split."""
    try:
        textdoc.read_document(path, e.format)
        return None
    except doclines.TooLong:
        pass
    except (UserError, OSError):
        return None
    try:
        text = textdoc.read_document(path, e.format, whole=True)
        return text if sha256_file(path) == e.sha256 else None  # it was changed while the scan ran
    except doclines.TooLong:
        e.problem = TOO_LARGE
    except (UserError, OSError):
        pass
    return None


def _cut(text: doclines.Converted, e: Entry, known: Iterable[Entry]) -> dict[str, Entry]:
    """Set `e.parts`; returns the parts as new entries."""
    lines = text.lines
    spans = text_parts.split(lines, textdoc.MAX_LINES, textdoc.MAX_BYTES, [
        text_parts.Known(k.sha256, k.part.head, k.lines or 0, k.part.line) for k in known
    ], text.headings)
    if spans is None:
        e.problem = TOO_LARGE
        return {}
    out: dict[str, Entry] = {}
    for first, end in spans:
        own = lines[first:end]
        if not any(line.strip() for line in own):
            continue
        sha = text_parts.digest(own)
        doc_id = doc_id_for(sha)
        e.parts.append((doc_id, first + 1, end))
        out.setdefault(doc_id, Entry(
            doc_id, e.root, e.path, sha, size=sum(len(line.encode("utf-8")) + 1 for line in own), kind=TEXT, format=e.format,
            lines=end - first, classifier=e.classifier, part=Part("", 0, 0, first + 1, end, text_parts.head_of(own)),
        ))
    return out


def _place(p: Entry, e: Entry) -> None:
    """Say that `p` is a part of the file `e`."""
    n, (_, first, end) = next((n, at) for n, at in enumerate(e.parts, 1) if at[0] == p.doc_id)
    p.root, p.path, p.missing = e.root, e.path, False
    p.part = Part(e.sha256, n, len(e.parts), first, end, p.part.head)


def _only(values: Iterable) -> object | None:
    """The one value they all have, or None."""
    found = set(values)
    return found.pop() if len(found) == 1 else None


def _replaces(gone: list[str], old: Entry, new: Entry, fresh: set[str]) -> dict[str, str]:
    """New part -> the old one in whose place it stands: between the same kept neighbours, in order."""
    def runs(e: Entry, wanted: set[str], kept: set[str]) -> dict[str | None, list[str]]:
        out: dict[str | None, list[str]] = {}
        left = None
        for doc_id, _, _ in e.parts:
            if doc_id in kept:
                left = doc_id
            elif doc_id in wanted:
                out.setdefault(left, []).append(doc_id)
        return out

    kept = {d for d, _, _ in old.parts} & {d for d, _, _ in new.parts}
    before, now = runs(old, set(gone), kept), runs(new, fresh, kept)
    return {n: o for left, olds in before.items() for n, o in zip(now.get(left, []), olds, strict=False)}


def settle(cfg, rep, entries: dict[str, Entry], old: Inventory, new_ids: set[str], excluded: Callable[[tuple[str, str]], bool],
           *, split: bool = True) -> dict[str, Entry]:
    """After the scan found every file: take the long texts out of `entries`, put their parts in, and return the long
    texts. `new_ids` gains the new parts and loses the files that are no documents."""
    from diagnoser.extract import locate

    parts = {k: e for k, e in old.entries.items() if e.part}
    was = {k: (e.root, e.path) for k, e in parts.items()}
    long: dict[str, Entry] = {}
    for e in sorted(entries.values(), key=lambda e: (e.root, e.path)):
        if e.parts and not all(d in parts for d, _, _ in e.parts):
            e.parts = []  # its parts left the inventory: cut it again
        if split and e.root in rep.scanned and _too_long(e) and not is_read(cfg.data_root, e.doc_id):
            path = locate(cfg.raw_roots[e.root], e.path)
            text = _read(path, e) if path is not None else None
            theirs = rep.owners.get(e.root)  # another person's part is never taken for this one's
            known = [p for p in parts.values() if p.root == e.root or rep.owners.get(p.root) == theirs]
            fresh = _cut(text, e, known) if text is not None else {}
            if fresh:
                _take_in(rep, e, fresh, parts, known, was, old, entries, new_ids)
        if e.parts:
            long[e.doc_id] = e
    for doc_id in long:
        del entries[doc_id]
        new_ids.discard(doc_id)
    for e in entries.values():  # a long text that shrank to one document: a copy of its parts, not of the file
        if e.new_copy_of in old.long_texts:
            ids = [d for d, _, _ in old.long_texts[e.new_copy_of].parts]
            if e.doc_id in new_ids and any(parts[d].kept_as_note for d in ids if d in parts):
                e.sending = KEEP_NOTE
            e.new_copy_of = next((d for d in ids if is_read(cfg.data_root, d)), None)
    here = [e for e in long.values() if not e.missing]
    placed: set[str] = set()
    for e in here:
        for doc_id in dict.fromkeys(d for d, _, _ in e.parts):
            p = parts[doc_id]
            if doc_id not in placed and (p.part.sha256 == e.sha256 or not any(
                    o.sha256 == p.part.sha256 and any(d == doc_id for d, _, _ in o.parts) for o in here)):
                _place(p, e)
                placed.add(doc_id)
    taken = {loc for e in [*here, *entries.values()] if not e.missing for loc in e.locations}
    for doc_id, p in parts.items():
        if doc_id not in placed:
            if excluded((p.root, p.path)):
                continue
            p.missing = True
            if (p.root, p.path) in taken and not _touched(cfg.data_root, doc_id):
                continue  # a longer copy stands there now, and this one was never read
        entries[doc_id] = p
    return {k: e for k, e in sorted(long.items()) if not e.missing}  # a missing one is found again by its parts


def _take_in(rep, e: Entry, fresh: dict[str, Entry], parts: dict[str, Entry], known: list[Entry], was: dict, old: Inventory,
             entries: dict[str, Entry], new_ids: set[str]) -> None:
    """Add the parts of a text just cut that weren't known, with what the owner said of the file."""
    before = [p for p in known if p.doc_id in fresh or was.get(p.doc_id) == (e.root, e.path)]
    author = e.author or _only(p.author for p in before)
    if e.author is None and author not in PERSONAL:
        author = None  # only a file whose parts still wait for the owner's look takes its author from its older copy
    profile = e.profile or _only(p.profile for p in before)
    added = {k: p for k, p in fresh.items() if k not in parts}
    for p in added.values():
        p.author, p.profile = author, profile
        if e.sending == KEEP_NOTE or e.sending == LEAVE_OUT and p.author in PERSONAL:
            p.sending = e.sending
    earlier = old.long_texts.get(e.new_copy_of or "")
    # A text whose parts the owner keeps here stays here as it grows. A personal one with parts of either kind asks for the new ones.
    held = {p.kept_as_note for p in [*before, *(parts[d] for d, _, _ in (earlier.parts if earlier else ()) if d in parts)]}
    if held == {True} or True in held and author not in PERSONAL:
        for p in added.values():
            p.sending = KEEP_NOTE
    if earlier is not None:
        still = {d for x in entries.values() if not x.missing for d, _, _ in x.parts}
        gone = [d for d, _, _ in earlier.parts if d not in still]
        for new, replaced in _replaces(gone, earlier, e, set(added)).items():
            added[new].new_copy_of = replaced
    elif e.new_copy_of:  # it was one document until it grew
        first = e.parts[0][0]
        if first in added:
            added[first].new_copy_of = e.new_copy_of
    for p in added.values():  # an old export's last part went on in this one, whatever the file is called
        if p.new_copy_of is None and p.lines >= text_parts.SHORTEST_KNOWN:
            p.new_copy_of = next((k.doc_id for k in known if k.part.head == p.part.head and k.doc_id not in fresh), None)
    parts |= added
    new_ids |= set(added)
    rep.long_texts += 1
    rep.new_parts += len(added)
    rep.kept_parts += len(fresh) - len(added)


def _touched(root: Path, doc_id: str) -> bool:
    """Whether a verified or staging file is there for it, a reply that was paid for included."""
    return any(any((root / folder).glob(f"*/{doc_id}.json")) for folder in ("verified", "staging"))


# ---- the page: one file, not one row a part -------------------------------------------


def where(entry: Entry | None, whole: Entry | None = None) -> dict | None:
    """Where a part stands, for the pages that show its lines; None for any other document. With `whole`, where it stands
    in that text: a part that two exports share is placed in one of them only."""
    if entry is None or entry.part is None:
        return None
    for n, (doc_id, line, line_end) in enumerate(whole.parts if whole else [], 1):
        if doc_id == entry.doc_id:
            return {"filename": Path(whole.path).name, "n": n, "total": len(whole.parts), "line": line, "line_end": line_end}
    return {"filename": Path(entry.path).name, "n": entry.part.n, "total": entry.part.total,
            "line": entry.part.line, "line_end": entry.part.line_end}


def one_a_file(rows: list[dict]) -> list[dict]:
    """The Inventory page's rows (`e` is the entry) with one for each long text, saying how many parts it has."""
    first: dict[str, dict] = {}
    for row in rows:
        e = row["e"]
        if e.file_sha256 not in first:
            first[e.file_sha256] = row | ({"kinds": f"{e.format}, a long text in {e.part.total} part(s)"} if e.part else {})
    return list(first.values())


_TO_CHECK = ("check", "changed")


def by_file(authors: dict, inv: Inventory) -> dict:
    """`setup_waiting.authors_model` with one row for each long text whose parts have one author, instead of a row a part.
    Such a row carries `parts`, how many it stands for; a personal one also `to_check`, how many wait."""
    def part(row: dict) -> Part | None:
        e = inv.entries.get(row["doc_id"])
        return e.part if e else None

    def fold(rows: list[dict]) -> list[dict]:
        groups: dict[object, list[dict]] = {}
        for row in rows:
            p = part(row)
            groups.setdefault((p.sha256, row["author"]) if p else row["doc_id"], []).append(row)
        out = []
        for group in groups.values():
            if part(group[0]) is None:
                out.append(group[0])
                continue
            group.sort(key=lambda r: part(r).n)
            row = group[0] | {"name": Path(inv.entries[group[0]["doc_id"]].path).name, "parts": len(group),
                              "file": part(group[0]).sha256}
            if "state" in row:
                waiting = [r for r in group if r["state"] in _TO_CHECK]
                states = {r["state"] for r in group}
                row |= {"to_check": len(waiting), "state": waiting[0]["state"] if waiting else states.pop() if len(states) == 1 else "mixed"}
            out.append(row)
        return out

    folders = [g | {"files": fold(g["files"])} for g in authors["folders"]]
    personal = fold(authors["personal"])
    return authors | {
        "folders": folders, "decided": fold(authors["decided"]), "personal": personal, "staged": fold(authors["staged"]), "kept": fold(authors["kept"]),
        "undecided": sum(len(g["files"]) for g in folders), "to_check": sum(r["state"] in _TO_CHECK for r in personal),
    }
