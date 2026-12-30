"""Dropping one row of a verified document on the page (an owner decision, PLAN §4.5).

A row that is wrong (a stray line the OCR picked up, a row that isn't a result)
can be dropped from a verified document without a correction. The page appends
a `row_dropped` event naming the row by its document, table and row key
(`rowkey.py`), so a correction that moves the row keeps it dropped. `row`, its
position in the verified file, names it only in events from before row keys.
`rebuild` leaves each dropped row out
of the cache. The verified file keeps the row, so the owner can restore it: a
`row_dropped` event with `status: restored`; the last event per row wins.

**Positions.** Decisions recorded by position (`review.decision_rows`: those
from before row keys) name rows as the cache numbers them, and the cache skips
dropped rows. So a drop or a restore that would renumber a row one of those
decisions names is refused, the same rule a correction follows
(`review._check_pins`), and a correction counts each row dropped by position as
a pinned row (`review.pinned_rows`), since dropping an earlier row there would
move the drop. Decisions made by row key never hold a drop back. While a document is open for a correction, its rows are dropped on the
review screen instead (the Drop box), so this refuses.

The event holds no free text: a doc_id, a table name, a position, a row key
(a hash) and a status.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from diagnoser import events, ideas, review, rowkey
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, PROFILE
from diagnoser.place import place
from diagnoser.records import RECORD_COLUMNS

KIND = "row_dropped"
STATUSES = ("dropped", "restored")
TABLES = tuple(RECORD_COLUMNS)
LAB_LABELS = {"analyte_raw": "Test", "value_raw": "Value", "unit_raw": "Unit", "ref_text": "Range", "flag": "Flag", "collected_at": "Collected"}
_NOT_LISTED = "that row isn't one the page listed"
CHANGED = f"this document changed since you opened the page, and {_NOT_LISTED}. Nothing was written; the rows below are as they are now"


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
        records = {doc_id: review._read_verified(review.verified_path(root, profile, doc_id), doc_id)}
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


def _heading(table: str) -> str:
    return "Lab results" if table == "lab_results" else review.OTHER_TABLES[table][1]


def _verified(root: Path, profile: str, doc_id: str) -> dict:
    if not (re.fullmatch(PROFILE, profile or "") and re.fullmatch(DOC_ID, doc_id or "")):
        raise UserError(f"document {doc_id} isn't verified")
    rec = review._read_verified(review.verified_path(root, profile, doc_id), doc_id)
    for table in TABLES:
        if not isinstance(rec.get(table, []), list):
            raise UserError(f"document {doc_id}'s `{table}` isn't a list")
    return rec


def _reopened(root: Path, profile: str, doc_id: str) -> bool:
    return review.is_reopened_current(root, profile, doc_id)


# What each kind of idea is on the Ruled out list (`differentials.SCOPES`).
_SCOPES = {ideas.CAUSE: "condition", ideas.TEST: "category", ideas.TREATMENT: "drug", ideas.ALLERGY: "allergen"}


def _to_rule_out(root: Path, profile: str, doc_id: str, items: list) -> dict[int, dict]:
    """row -> what the page's "Add to Ruled out" form is filled with, for each idea a clinician or the owner ruled out
    (`ideas.RULES_OUT`), or `ruled` when the list already has it from this document."""
    from diagnoser import possibilities

    _, ledger = possibilities.load(root, profile)
    known = {(x["doc_id"], x["match_label"].casefold()) for (who, _), x in ledger.exclusions.items() if who == profile and x["active"]}
    out: dict[int, dict] = {}
    for i, item in enumerate(items):
        if not isinstance(item, dict) or item.get("ruled_out_by") not in ideas.RULES_OUT or item.get("kind") not in _SCOPES:
            continue
        label, line, end = str(item.get("label") or ""), item.get("line"), item.get("line_end")
        out[i] = {"ruled": True} if (doc_id, label.casefold()) in known else {"rule_out": {
            "label": label, "scope": _SCOPES[item["kind"]], "reason": item.get("detail") or "", "page": item.get("page") if line is None else None,
            "lines": (f"{line}-{end}" if end and end != line else str(line)) if line is not None else None,
        }}
    return out


def page_model(root: Path, profile: str, doc_id: str, *, auto_read: bool | None = None) -> dict:
    """What the rows screen shows: every row of the verified document, each marked dropped or not.

    With `auto_read` (whether auto-read is on), each row also says when nobody has checked it (`review.row_marks`)."""
    from diagnoser import trust

    rec = _verified(root, profile, doc_id)
    marks = {} if auto_read is None else review.row_marks(root, profile, doc_id, rec, auto_read=auto_read)
    gone = dropped(root, profile, doc_id)
    tables, issues = [], []
    for table, (_prefix, fields) in review._tables().items():
        items = rec.get(table) or []
        if not items:
            continue
        keys = rowkey.keys(rec, table)
        labels = LAB_LABELS if table == "lab_results" else review.labels(table)
        offers = _to_rule_out(root, profile, doc_id, items) if table == "ideas" else {}
        if table == "symptoms":
            from diagnoser import symptom_links

            offers, issues = symptom_links.for_rows(root, profile, doc_id, items, keys, day_first=rec.get("date_order") == "day_first")
        tables.append({
            "table": table, "heading": _heading(table), "labels": [labels.get(f, f) for f in fields],
            "rows": [
                {"i": i, "key": keys[i], "page": item.get("page") if isinstance(item, dict) else None,
                 "place": place(item) if isinstance(item, dict) else "",
                 "cells": [review.shown(table, f, item.get(f) if isinstance(item, dict) else None) for f in fields],
                 "dropped": i in gone.get(table, set()), "mark": marks[table][i] if table in marks else ""}
                | (offers.get(i, {}) if i not in gone.get(table, set()) else {})
                for i, item in enumerate(items)
            ],
        })
    from diagnoser import history_form, inventory, long_texts, note_reading, possibilities

    return {
        "issues": issues, "systems": history_form.SYSTEMS,
        "bases": possibilities.BASIS_LABELS,
        "read_results": note_reading.held(root, profile, doc_id) is not None,
        "place": long_texts.where(inventory.Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(doc_id)),
        "profile": profile, "doc_id": doc_id, "doc_date": rec.get("doc_date"), "doc_type": rec.get("doc_type"),
        "source_kind": rec.get("source_kind"), "revision": rec.get("revision", 1), "auto_read": trust.is_auto_read_doc(rec),
        "imported": rec.get("source_kind") == "tabular" or not rec.get("verified_at"), "reopened": _reopened(root, profile, doc_id), "tables": tables,
    }


def act(root: Path, profile: str, doc_id: str, form: dict[str, str], machine: str, now: str | None = None) -> str:
    """Drop or restore one row from the page's form. Returns the page message: row_dropped, row_restored or unchanged.

    A second submit of the same choice changes nothing and appends nothing."""
    action, table = form.get("action", ""), form.get("table", "")
    try:
        row = int(form.get("row", ""))
    except ValueError:
        raise UserError(_NOT_LISTED) from None
    if action not in ("drop", "restore") or table not in TABLES or row < 0:
        raise UserError(_NOT_LISTED)
    rec = _verified(root, profile, doc_id)
    if row >= len(rec.get(table, [])):
        raise UserError(CHANGED)
    key = rowkey.keys(rec, table)[row]
    if form.get("row_key", key) != key:  # the document was corrected since the page was shown
        raise UserError(CHANGED)
    if _reopened(root, profile, doc_id):
        raise UserError(f"document {doc_id} is open for a correction; tick Drop on the review screen, or verify the correction first")
    gone = dropped(root, profile, doc_id).get(table, set())
    drop = action == "drop"
    if (row in gone) == drop:
        return "unchanged"
    # Rows after this one move by one in the cache's numbering, so no decision
    # recorded by position may name one of them (or this one).
    at = cache_row(row, gone - {row})
    named = review.decision_rows(root, profile, doc_id).get(table, {})
    moved = sorted(p for p in named if p >= at)
    if moved:
        counts: dict[str, int] = {}
        for p in moved:
            for k in named[p]:
                counts[k] = counts.get(k, 0) + 1
        what = ", ".join(f"{n} {review.PIN_KINDS[k]}(s)" for k, n in sorted(counts.items()))
        heading = _heading(table).lower()
        raise UserError(
            f"{'dropping' if drop else 'restoring'} {heading} row {row + 1} would move your decisions ({what}) that name "
            f"{heading} row(s) {', '.join(str(file_row(p, gone) + 1) for p in moved)} by position; it is left as it was"
        )
    events.append(root, profile, machine, events.new(KIND, now, doc_id=doc_id, table=table, row=row, row_key=key,
                                                       status="dropped" if drop else "restored"))
    return "row_dropped" if drop else "row_restored"
