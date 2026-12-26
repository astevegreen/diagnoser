"""What a paper that wasn't read yet prints about whose it is, for the pages that ask: before it is sent anywhere.

Only a paper with text of its own has an answer (a digital PDF, a text, Word file or web page): its first pages are read
on this computer, and nothing is sent or written. A scan is looked at after it was read, on Review.

The printed name is an offer beside the question, never the answer: whose a paper is stays the person's word. It is shown
on the local page alone and kept in memory only, by the file's hash and what is known of the household, so that a page
opened again doesn't open the files again.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from diagnoser import inventory, pages, whose_paper
from diagnoser.checks import printed_lines

PAGES = 2  # a name stands on the first page, or behind a cover sheet
LINES = 400
SECONDS = 3.0  # for one look at a page of papers; the page says how many are left for the next time (`Looks.left`)
KEEP = 2000
_seen: OrderedDict[tuple[str, str], tuple] = OrderedDict()


@dataclass(frozen=True)
class Peek:
    printed: str = ""  # the patient's name as the paper prints it, or ""
    like: tuple[str, ...] = ()  # the profile tokens that name fits
    doubt: dict[str, dict] | None = None  # profile -> why the paper may not be theirs (`whose_paper.Found.staged`)


class Looks(dict):
    """doc_id -> its Peek. `left`: the papers there was no time for, so that a page can say so."""

    left: tuple[str, ...] = ()


def _own_text(e: inventory.Entry) -> bool:
    if e.missing or e.problem or not e.is_document:
        return False
    return e.source_kind == pages.TEXT or (e.kind == "pdf" and pages.DIGITAL in e.page_kinds[:PAGES])


def _lines(path: Path, e: inventory.Entry) -> list[str]:
    from diagnoser import textdoc
    from diagnoser.extract import page_words
    from diagnoser.pdflib import pymupdf

    if e.source_kind == pages.TEXT:
        return textdoc.read_entry(path, e).lines[:LINES]
    out: list[str] = []
    with pymupdf.open(path) as doc:
        for n in range(min(PAGES, len(doc))):
            if n < len(e.page_kinds) and e.page_kinds[n] == pages.DIGITAL:
                out += [" ".join(words) for words in printed_lines({n: page_words(doc[n])})]
    return out[:LINES]


def _look(lines: list[str], known: dict[str, whose_paper.Person]) -> Peek:
    doubt = {t: block for t in known if (block := whose_paper.look(lines, t, known).staged())}
    printed, like = whose_paper.printed(lines, known)
    return Peek(printed, like, doubt)


def look(cfg, entries: list[inventory.Entry], known: dict[str, whose_paper.Person] | None = None, *, seconds: float | None = SECONDS) -> Looks:
    """doc_id -> what each paper prints, for those with text of their own. A file that can't be opened is left out.
    With `seconds` None it goes on until every paper was looked at."""
    from diagnoser.extract import locate

    known = whose_paper.people(cfg.data_root) if known is None else known
    if not known:
        return Looks()
    who = hashlib.sha256(repr(sorted(known.items())).encode()).hexdigest() + json.dumps(sorted(known))
    out, left = Looks(), []
    until = time.monotonic() + seconds if seconds is not None else None
    for e in entries:
        if not _own_text(e):
            continue
        key = (e.sha256, who)
        if key in _seen:
            _seen.move_to_end(key)
            out[e.doc_id] = _seen[key][0]
            continue
        if until is not None and time.monotonic() > until:
            left.append(e.doc_id)
            continue
        base = cfg.raw_roots.get(e.root)
        path = locate(base, e.path) if base else None
        if path is None:
            continue
        try:
            found = _look(_lines(path, e), known)
        except Exception:  # noqa: BLE001 - a file no reader can open: the page that lists it says so, and this only helps
            found = Peek()
        _seen[key] = (found,)
        while len(_seen) > KEEP:
            _seen.popitem(last=False)
        out[e.doc_id] = found
    out.left = tuple(left)
    return out
