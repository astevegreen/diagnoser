"""Dropping one row of a verified document on the page (an owner decision, PLAN §4.5).

A row that is wrong (a stray line the OCR picked up, a row that isn't a result)
can be dropped from a verified document without a correction. The page appends
a `row_dropped` event naming the row by its document, table and row key
(`rowkey.py`), so a correction that moves the row keeps it dropped. `row`, its
position in the verified file, names it only in events from before row keys.
`rebuild` leaves each dropped row out
of the cache. The verified file keeps the row, so the owner can restore it: a
`row_dropped` event with `status: restored`; the last event per row wins.

The event holds no free text: a doc_id, a table name, a position, a row key
(a hash) and a status. The page, and when a drop is refused: rowdrop_page.py.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from diagnoser import events, review_files, rowkey
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, PROFILE
from diagnoser.records import RECORD_COLUMNS

KIND = "row_dropped"
STATUSES = ("dropped", "restored")
TABLES = tuple(RECORD_COLUMNS)


def _target(ev: dict) -> tuple[str, str, int] | None:
    """(doc_id, table, row) for a well-formed event, else None."""
    doc_id, table, row = ev.get("doc_id"), ev.get("table"), ev.get("row")  # `row` counts only without a `row_key`
    if not (isinstance(doc_id, str) and re.fullmatch(DOC_ID, doc_id)) or table not in TABLES:
        return None
    if isinstance(row, bool) or not isinstance(row, int) or row < 0 or ev.get("status") not in STATUSES:
        return None
    return doc_id, table, row


def _fold(evs: list[dict], records: dict[str, dict]) -> dict[str, dict[str, set[int]]]:
    """doc_id -> table -> the file rows dropped, from one profile's drops and corrections in order (the last per row
    wins). A row key finds its row in `records`, the verified documents as they are now."""
    history = rowkey.lineage(evs)
    places: dict[tuple[str, str], dict[str, int]] = {}
    stamps = {doc_id: rowkey.stamp(rec) for doc_id, rec in records.items()}
    last: dict[tuple[str, str, int], str] = {}
    for ev in evs:
        target = _target(ev) if ev.get("kind") == KIND else None
        if target and "row_key" in ev and target[0] not in records:
            target = None
        if target and "row_key" in ev:
            doc_id, table, _ = target
            if (doc_id, table) not in places:
                places[doc_id, table] = {p: i for i, p in enumerate(rowkey.prints(records[doc_id].get(table)))}
            row = places[doc_id, table].get(rowkey.trace(ev["row_key"], table, history.get(doc_id, {}), stamps[doc_id]))
            target = None if row is None else (doc_id, table, row)
        if target:
            last[target] = ev["status"]
    out: dict[str, dict[str, set[int]]] = {}
    for (doc_id, table, row), status in last.items():
        if status == "dropped":
            out.setdefault(doc_id, {}).setdefault(table, set()).add(row)
    return out


def dropped(root: Path, profile: str, doc_id: str) -> dict[str, set[int]]:
    """table -> the rows of this document the profile's event files drop, including any since the last rebuild."""
    try:
        records = {doc_id: review_files._read_verified(review_files.verified_path(root, profile, doc_id), doc_id)}
    except UserError:
        records = {}
    return _fold([ev for _who, ev in events.read(root, (KIND, rowkey.REVISED), profile)], records).get(doc_id, {})


def dropped_in(root: Path, profile: str, records: dict[str, dict]) -> dict[str, dict[str, set[int]]]:
    """doc_id -> table -> the rows the profile's event files drop, for its verified `records` read already."""
    return _fold([ev for _who, ev in events.read(root, (KIND, rowkey.REVISED), profile)], records)


def dropped_by_position(root: Path, profile: str, doc_id: str) -> dict[str, set[int]]:
    """table -> the rows the events from before row keys drop: a correction must leave these where they are. One
    restored since by row key still counts, because the restore would follow its row and leave the drop behind."""
    return _fold([ev for _who, ev in events.read(root, (KIND,), profile) if "row_key" not in ev], {}).get(doc_id, {})


def from_cache(conn: sqlite3.Connection, records: dict[str, dict]) -> dict[tuple[int, str], dict[str, set[int]]]:
    """(profile_id, doc_id) -> table -> dropped rows, from the events already in the cache, in rebuild's order, and
    the verified `records` about to be loaded.

    An event counts only for its own profile's documents; one in a folder no profile owns counts for none."""
    by_profile: dict[int, list[dict]] = {}
    rows = conn.execute("SELECT profile_id, payload FROM events WHERE kind IN (?, ?) ORDER BY ts, day, machine, seq, id",
                        (KIND, rowkey.REVISED))
    for profile_id, payload in rows:
        if profile_id is not None:
            by_profile.setdefault(profile_id, []).append(json.loads(payload))
    return {(pid, doc_id): tables for pid, evs in by_profile.items() for doc_id, tables in _fold(evs, records).items()}


def without(record: dict, drops: dict[str, set[int]]) -> dict:
    """The verified record with the dropped rows left out (a copy; the file is untouched)."""
    if not drops:
        return record
    out = dict(record)
    for table, rows in drops.items():
        if isinstance(out.get(table), list):
            out[table] = [item for i, item in enumerate(out[table]) if i not in rows]
    return out


def cache_row(row: int, gone: set[int]) -> int:
    """A kept row's position as the cache numbers it: its place in the file less the dropped rows before it."""
    return row - sum(1 for d in gone if d < row)


def file_row(position: int, gone: set[int]) -> int:
    """The file position of the row the cache numbers `position`: the inverse of `cache_row`."""
    row = position
    for d in sorted(gone):
        if d <= row:
            row += 1
        else:
            break
    return row


def _verified(root: Path, profile: str, doc_id: str) -> dict:
    if not (re.fullmatch(PROFILE, profile or "") and re.fullmatch(DOC_ID, doc_id or "")):
        raise UserError(f"document {doc_id} isn't verified")
    rec = review_files._read_verified(review_files.verified_path(root, profile, doc_id), doc_id)
    for table in TABLES:
        if not isinstance(rec.get(table, []), list):
            raise UserError(f"document {doc_id}'s `{table}` isn't a list")
    return rec
