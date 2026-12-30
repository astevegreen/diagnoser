"""The page "What was sent" (sent_papers.py): every request to Gemini that held a paper, for everybody here, as New papers is.

It only reads: the log as it is on disk, and the papers as they are now. A paper is named by its file's name today, under the
person it is with today, so one that was moved to somebody else stands under them. An entry that can't be read is said, never
passed over: "nothing was sent" stands only when the whole log was read.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, Request

from diagnoser import events, not_mine, sent_papers
from diagnoser.dates import local_day
from diagnoser.errors import UserError
from diagnoser.inventory import Inventory, is_deleted, is_read, profile_of, root_owners

PATH = "/sent"
SHOWN = 50  # the rows open at first; older ones are folded in below them


@dataclass(frozen=True)
class Paper:
    """A paper as it is now."""

    name: str  # its file's name, or "" when it isn't among the papers any more
    whose: str  # the name of the person it is with, or ""
    href: str  # where it can be opened, or ""


@dataclass(frozen=True)
class Row:
    day: str
    paper: Paper
    pages: str
    how: str
    service: str
    model: str
    reading: str


def _paper(root: Path, inv: Inventory, owners: dict, people: dict[str, str], doc_id: str, then: str) -> Paper:
    """`then` is the person it was with when it was sent, for a paper nobody has now."""
    entry, held_by = inv.entries.get(doc_id), not_mine.holder(root, doc_id)
    if held_by:
        href = f"/review/{held_by}/{doc_id}"
    elif entry is None or entry.missing or is_deleted(root, doc_id):
        href = ""
    else:
        href = "/review" if is_read(root, doc_id) else "/setup/run/extract"  # set aside on Review, or never read
    whose = held_by or (entry is not None and profile_of(entry, owners)) or then
    return Paper(entry.name if entry is not None else "", people.get(whose, ""), href)


def listed(root: Path) -> tuple[list[Row], str]:
    """(every request, the newest first; why the list may not be whole, or "")."""
    if not root.is_dir():  # else Drive not running would pass for an empty log
        return [], "the records folder isn't open"
    found, held = events.read_counted(root, sent_papers.KINDS)
    trouble = events.files_said(held) if held else events.problem(root)
    try:
        inv, owners = Inventory.load_or_empty(root / "private" / "inventory.json"), root_owners(root)
    except (UserError, OSError):
        inv, owners, trouble = Inventory(), {}, trouble or "the list of your papers couldn't be opened, so their names are missing"
    people, papers = not_mine.household(root), {}
    rows = []
    for who, ev in reversed(found):
        key = (str(ev.get("doc_id") or ""), who)
        if key not in papers:
            papers[key] = _paper(root, inv, owners, people, *key)
        pages, how = sent_papers.went(ev)
        rows.append(Row(local_day(ev.get("ts")), papers[key], pages, how, sent_papers.SERVICES.get(str(ev.get("service")), "Not known"),
                        str(ev.get("model") or ""), sent_papers.READINGS.get(str(ev.get("reading")), "")))
    return rows, trouble


def router(state, render: Callable, load: Callable, nav: Callable) -> APIRouter:
    r = APIRouter()

    @r.get(PATH)
    def sent_page(request: Request):
        cfg = load(state)
        rows, trouble = [], "this computer isn't set up yet"
        if cfg is not None and cfg.data_root:
            try:
                rows, trouble = listed(cfg.data_root)
            except (UserError, OSError) as exc:
                state.log(exc)
                rows, trouble = [], "a file couldn't be opened"
        return render("sent.html", mode=state.mode, rows=rows, shown=SHOWN, trouble=trouble,
                      several=cfg is not None and bool(cfg.data_root) and len(not_mine.household(cfg.data_root)) > 1,
                      nav=nav(state, request, cfg))

    return r
