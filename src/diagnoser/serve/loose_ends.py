"""Home's "Nothing waiting to be done today": the active person's open tasks, health first, then upkeep.

It speaks about tasks, never about health. It says nothing is left only when the database is there and current and
every source counted was read; anything else is listed as "couldn't check". The counts use the functions the pages
themselves use (never Home's cards, which turn a failed read into zero), and the upkeep part is the Records & setup
reading (`upkeep.py`).
"""

from __future__ import annotations

import json
import re
import sqlite3
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from diagnoser import (
    events, followups, inventory, issues, medications, paper_diagnoses, setup_checklist, setup_waiting, trends,
)
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, PROFILE, iter_files
from diagnoser.serve import dashboard, upkeep
from diagnoser.serve.banner_links import linked

FEW_RESULTS = 10  # below this many lab results read in for a person, the block says so


@dataclass
class Block:
    health: list[dict] = field(default_factory=list)  # {"text", "href"}
    upkeep: list[dict] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    later: list[dict] = field(default_factory=list)  # {"text", "href"}: something to do when they like, never due
    checked: list[str] = field(default_factory=list)
    checked_at: str = ""
    database: bool = True  # False: it is missing or behind, and the block links to Update database
    blocked: bool = False  # Home lists a blocking setup item above this block

    @property
    def tasks(self) -> bool:
        return bool(self.health or self.upkeep)

    @property
    def clear(self) -> bool:
        return not (self.tasks or self.unchecked or self.blocked)


def _refuse(exc: OSError) -> None:
    raise exc


def _attempt(state, block: Block, what: str, check, reason: str = "it couldn't be read"):
    """`check()`, or None with `what` listed as not checked."""
    try:
        return check()
    except Exception as exc:  # a failed source must show as unchecked, never take Home down
        if not isinstance(exc, (UserError, OSError, sqlite3.Error)):
            state.log(exc)
        block.unchecked.append(f"{what}: {reason}")
        return None


def _verified(root: Path) -> set[tuple]:
    """(profile, doc_id, revision, verified_at) of each verified document file."""
    base = root / "verified"
    out: set[tuple] = set()
    if not base.exists():
        return out
    for rel, path in iter_files(base, onerror=_refuse):
        parts = rel.split("/")
        if len(parts) == 2 and parts[1].endswith(".json") and re.fullmatch(PROFILE, parts[0]) and re.fullmatch(DOC_ID, parts[1][:-5]):
            record = json.loads(path.read_bytes().decode("utf-8"))
            out.add((parts[0], parts[1][:-5], record.get("revision"), record.get("verified_at")))
    return out


def _database(state, root: Path, profile: str) -> str:
    """"" when the database is there and holds what the files do, else why not. The event files are compared as the
    Setup checklist compares them, and the verified documents here: a record verified since the last update may hold a
    follow-up the database doesn't have yet."""
    conn = trends.open_cache(state.ctx.cache_db)
    if conn is None:
        return "there is no database yet"
    try:
        if profile and profile not in trends.profiles(conn):
            return "the database is behind your files"
        held = {tuple(r) for r in conn.execute(
            "SELECT p.token, d.doc_id, d.revision, d.verified_at FROM documents d JOIN profiles p USING (profile_id) "
            "WHERE d.status = 'verified'")}
        # `rebuild` gives a folder that profiles.toml doesn't list no person, so it is no sign of a database behind
        listed = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8")).get("profiles", {})
    finally:
        conn.close()
    current = setup_checklist._cache_current(state.ctx.cache_db, root)
    if current == "unchecked":
        return "the database couldn't be checked"
    if current == "behind" or {r for r in held if r[0] in listed} != {r for r in _verified(root) if r[0] in listed}:
        return "the database is behind your files"
    return ""


def _overdue(state, root: Path, profile: str) -> tuple[int, int]:
    """(overdue follow-ups, lab results read in) for the person."""
    conn = trends.open_cache(state.ctx.cache_db)
    try:
        closed = followups.closed_in_files(root, profile, conn)
        overdue = sum(1 for f in trends.open_follow_ups(conn, profile, closed) if f.get("due") == "overdue")
        results = conn.execute(
            "SELECT COUNT(*) FROM lab_results r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id) "
            "WHERE p.token = ? AND r.duplicate_of IS NULL", (profile,)).fetchone()[0]
    finally:
        conn.close()
    return overdue, results


def build(state, cfg, profile: str, statuses: dict[str, upkeep.Status], blocked: bool = False) -> Block:
    """`statuses` is a fresh upkeep reading."""
    block = Block(checked_at=datetime.now().strftime("%Y-%m-%d %H:%M"), blocked=blocked)
    root = cfg.data_root
    if root is None or not root.is_dir():
        block.unchecked.append("Everything: the records folder isn't open")
        return block

    problem = _attempt(state, block, "Saved entries", lambda: events.problem(root))
    if problem:
        block.unchecked.append(f"Saved entries: {problem}")
    events_ok = problem == ""

    why = _attempt(state, block, "Database", lambda: _database(state, root, profile), "it couldn't be checked")
    if why:
        block.unchecked.append(f"Database: {why}")
    block.database = why == ""

    if not profile:
        block.unchecked.append("Red flags, follow-ups and medication list: no profile could be read")
    else:
        _health(state, block, root, profile, events_ok)

    papers = _attempt(state, block, "New papers", lambda: setup_waiting.new_papers(
            cfg, inventory.Inventory.load_or_empty(root / "private" / "inventory.json"), inventory.root_owners(root)))
    if papers and papers.unread:
        block.upkeep.append({"text": linked(papers.words), "href": "/setup/run/extract"})
    if waiting := upkeep.summary(statuses)["waiting"]:  # one row: the list itself says what each needs
        pages = "1 page needs you" if waiting == 1 else f"{waiting} pages need you"
        block.upkeep.append({"text": f"{upkeep.LABEL}: {pages}", "href": upkeep.PATH})
    for group in upkeep.groups(statuses, profile):
        for row in group["rows"]:
            status = row["status"]
            if status.level == upkeep.UNKNOWN:
                reason = status.text.removeprefix("Couldn't check").lstrip(":; ")
                block.unchecked.append(f"{row['label']}: {reason}")
            elif status.level == upkeep.CLEAR:
                block.checked.append(row["label"])
    if not statuses:
        block.unchecked.append("Records & setup: nothing could be read")
    _backup(state, cfg, block)
    return block


def _backup(state, cfg, block: Block) -> None:
    got = _attempt(state, block, "Backup", lambda: dashboard._backup_summary(state.ctx, cfg))
    if got is None:
        return
    if not dashboard.backup_due(got["last_backup"], got["days_ago"]):
        if n := got["last_backup"]["not_imported"]:
            what = "a file that" if n == 1 else f"{n} files that"
            block.upkeep.append({"text": f"The last backup holds {what} couldn't be imported", "href": "/setup#backup"})
            return
        block.checked.append("backup")
        return
    text = f"Backup is overdue: the last one was {got['days_ago']} days ago" if got["last_backup"] else "No backup is recorded yet"
    block.upkeep.append({"text": text, "href": "/setup#backup"})


def _health(state, block: Block, root: Path, profile: str, events_ok: bool) -> None:
    book = _attempt(state, block, "Red flags", lambda: issues.load(root, profile))
    if book is not None:
        flags = len(book.open_hits(profile))
        if flags:
            block.health.append({"text": f"{flags} open red flag{'' if flags == 1 else 's'} waiting to be acknowledged",
                                 "href": f"/issues?profile={profile}"})
        in_force = issues.safety_model(book, profile)["in_force"]
        if not in_force:
            block.notes.append("No red-flag rules are in force for this person, so red flags aren't checked.")
        if book.files_skipped:
            block.unchecked.append(f"Red flags: {events.files_said(book.files_skipped)}, so one may be missing")
        elif book.skipped:  # it may have been an acceptance or a check-in
            block.unchecked.append("Red flags: some saved entries were skipped")
        elif in_force and events_ok:
            block.checked.append("open red flags")

    if state.ctx.cache_db.exists():
        got = _attempt(state, block, "Follow-ups", lambda: _overdue(state, root, profile))
        if got is not None:
            overdue, results = got
            if overdue:
                block.health.append({"text": f"{overdue} overdue follow-up{'' if overdue == 1 else 's'}",
                                     "href": f"/trends?profile={profile}#follow-ups"})
            elif events_ok and block.database:
                block.checked.append("overdue follow-ups")
            if block.database and results < FEW_RESULTS:
                many = f"Only {results} lab result{' is' if results == 1 else 's are'}" if results else "No lab results are"
                block.notes.append(f"{many} read in for this person.")
    if not block.database:
        block.unchecked.append("Follow-ups: they need a current database")

    cache = state.ctx.cache_db if block.database else None  # the entries to reconcile come from the database
    med = _attempt(state, block, "Medication list", lambda: medications.page_model(root, profile, cache_db=cache))
    if med is not None:
        if med["files_skipped"]:  # it can't be confirmed until they open, so it isn't listed as due either
            block.unchecked.append(f"Medication list: {med['files_said']}, so it may lack something and can't be confirmed yet")
        elif med["stale"]:
            block.health.append({"text": "Medication list is due for confirmation",
                                 "href": f"/medications?profile={profile}#confirm"})
        elif med["skipped"]:
            block.unchecked.append("Medication list: some saved entries were skipped")
        elif events_ok:
            block.checked.append("medication list confirmation")
            if block.database and med["compared"] and not med["reconcile"]:
                block.checked.append("medication differences to sort out")
        if n := len(med["papers"]):
            block.later.append({"text": f"{'A paper names' if n == 1 else f'{n} papers name'} medicines you can compare with your list, when you like.",
                                "href": f"/medications?profile={profile}#paper-medicines"})
        if n := len(med["reconcile"]):
            block.health.append({"text": f"{n} medication difference{'' if n == 1 else 's'} to sort out",
                                 "href": f"/medications?profile={profile}#reconcile"})
    if n := len(_attempt(state, block, "Diagnoses your papers name", lambda: paper_diagnoses.papers(root, profile)) or ()):
        block.later.append({"text": f"{'A paper names' if n == 1 else f'{n} papers name'} diagnoses you can compare with your issues, when you like.",
                            "href": f"/issues?profile={profile}#paper-diagnoses"})
