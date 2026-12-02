"""Naming a row of a verified document by its content, so an owner decision stays on its row.

An event names a row by its document, its table and a **row key**,
`<revision>.<hash>.<n>`, for example `2.9f86d081884c7d65.0`:

- **hash:** the first 16 hex digits of the SHA-256 of the row as the verified
  file holds it: every column, empty ones left out, as canonical JSON.
- **n:** which of the document's identical rows in that table, counted from 0
  in file order. Rows dropped on the page are counted too, because the file
  keeps them, so dropping or restoring a row changes no key.
- **revision:** the document revision the key was read from. A correction
  writes, in its `document_revised` event, what each changed row became
  (`rows`: table -> old `<hash>.<n>` -> the new one, or null when dropped).
  `trace` follows those from the key's revision to the current one, so a
  decision follows its row through a value fix, and one made on a cache older
  than the correction still finds its row.

A key that no longer names a row applies to nothing; it never falls back to a
position. Events from before row keys name a row by position only: they keep
applying by position, and the pages still refuse a drop that would move them
(`review.decision_rows`).

`rebuild` writes the current key of each cached row to `row_keys`, which the
pages read and agents can't (it isn't in `query.READABLE`).
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable

from diagnoser.records import RECORD_COLUMNS, TABLE_NAMES

REVISED = "document_revised"
_KEY = re.compile(r"([1-9][0-9]{0,5})\.([0-9a-f]{16}\.[0-9]{1,5})")
# The record lists whose rows have a cache id; `notes` has none, and no decision names one.
KEYED = tuple(t for t in RECORD_COLUMNS if t != "notes")
STALE = "the cache doesn't name its rows by content yet; run `uv run diagnoser rebuild`, then try again"

SCHEMA = """
CREATE TABLE row_keys (
    tbl TEXT NOT NULL,
    row_id INTEGER NOT NULL,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    key TEXT NOT NULL,
    PRIMARY KEY (tbl, row_id)
);
"""

# revision -> table -> old print -> new print, or None for a dropped row
Renames = dict[int, dict[str, dict[str, str | None]]]


def prints(items) -> list[str]:
    """`<hash>.<n>` for each row of one table, in file order."""
    seen: dict[str, int] = {}
    out = []
    for item in items if isinstance(items, list) else []:
        content = {k: v for k, v in item.items() if v not in (None, "")} if isinstance(item, dict) else item
        text = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        n = seen.get(digest, 0)
        seen[digest] = n + 1
        out.append(f"{digest}.{n}")
    return out


def revision(record: dict) -> int:
    r = record.get("revision")
    return r if isinstance(r, int) and not isinstance(r, bool) and r >= 1 else 1


def key(record: dict, table: str, row: int) -> str:
    """The key of one row of a verified record, by its place in the file."""
    return f"{revision(record)}.{prints(record.get(table))[row]}"


def renames(before: dict, after: dict, dropped: dict[str, set[int]]) -> dict[str, dict[str, str | None]]:
    """What a correction made of each row: `before` with its `dropped` rows gone is `after`, in the same order.

    Only the rows whose print changed, for the `document_revised` event's `rows`."""
    out: dict[str, dict[str, str | None]] = {}
    for table in RECORD_COLUMNS:
        new = iter(prints(after.get(table)))
        changed = {}
        for i, old in enumerate(prints(before.get(table))):
            now = None if i in dropped.get(table, set()) else next(new)
            if now != old:
                changed[old] = now
        if changed:
            out[table] = changed
    return out


def lineage(evs: Iterable[dict]) -> dict[str, Renames]:
    """doc_id -> its corrections' renames, from `document_revised` events in order (the last per revision wins)."""
    out: dict[str, Renames] = {}
    for ev in evs:
        doc_id, rev, rows = ev.get("doc_id"), ev.get("revision"), ev.get("rows")
        if ev.get("kind") != REVISED or not isinstance(doc_id, str) or isinstance(rev, bool) or not isinstance(rev, int):
            continue
        tables = {t: m for t, m in rows.items() if isinstance(m, dict)} if isinstance(rows, dict) else {}
        out.setdefault(doc_id, {})[rev] = tables
    return out


def trace(row_key, table: str, history: Renames) -> str | None:
    """The print a key's row has now, after the corrections since the key's revision; None if it was dropped."""
    m = _KEY.fullmatch(row_key) if isinstance(row_key, str) else None
    if not m:
        return None
    now: str | None = m.group(2)
    for rev in sorted(r for r in history if r > int(m.group(1))):
        now = history[rev].get(table, {}).get(now, now)
        if not isinstance(now, str):
            return None
    return now


def store(conn: sqlite3.Connection, records: dict[str, dict], gone: dict[str, dict[str, set[int]]]) -> None:
    """Fill `row_keys` for the loaded records; `gone` is doc_id -> table -> the file rows the cache leaves out."""
    for table in KEYED:
        ids: dict[str, list[int]] = {}
        for doc_id, rid in conn.execute(f"SELECT doc_id, id FROM {TABLE_NAMES.get(table, table)} ORDER BY id"):
            ids.setdefault(doc_id, []).append(rid)
        for doc_id in sorted(ids):
            rec = records[doc_id]
            out = gone.get(doc_id, {}).get(table, set())
            kept = [p for i, p in enumerate(prints(rec.get(table))) if i not in out]
            conn.executemany("INSERT INTO row_keys VALUES (?, ?, ?, ?)",
                             [(table, rid, doc_id, f"{revision(rec)}.{p}") for rid, p in zip(ids[doc_id], kept, strict=True)])


def by_position(conn: sqlite3.Connection, table: str) -> dict[tuple[str, int], str]:
    """(doc_id, position as the cache numbers it) -> row key. Empty for a cache from before row keys."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'row_keys'").fetchone():
        return {}
    rows = conn.execute(
        "SELECT doc_id, ROW_NUMBER() OVER (PARTITION BY doc_id ORDER BY row_id) - 1, key FROM row_keys WHERE tbl = ?", (table,)
    )
    return {(r[0], r[1]): r[2] for r in rows}


class Resolver:
    """Cache ids for the rows events name, in `rebuild`: by row key when the event has one, else by position."""

    def __init__(self, conn: sqlite3.Connection, table: str):
        self._table = table
        self._by_print, self._by_position = {}, {}
        for doc_id, rid, n, k in conn.execute(
            "SELECT doc_id, row_id, ROW_NUMBER() OVER (PARTITION BY doc_id ORDER BY row_id) - 1, key FROM row_keys WHERE tbl = ?",
            (table,),
        ):
            self._by_print[doc_id, k.split(".", 1)[1]] = rid
            self._by_position[doc_id, n] = rid
        owner = dict(conn.execute("SELECT doc_id, profile_id FROM documents"))
        evs = []
        for pid, payload in conn.execute(
            "SELECT profile_id, payload FROM events WHERE kind = ? ORDER BY ts, day, machine, seq, id", (REVISED,)
        ):
            ev = json.loads(payload)
            doc_id = ev.get("doc_id")
            if pid is not None and isinstance(doc_id, str) and owner.get(doc_id) == pid:
                evs.append(ev)
        self._lineage = lineage(evs)

    def row_id(self, named: dict) -> int | None:
        """The cache id of the row `named` (`doc_id` with `row_key`, or with `row` alone) names, or None."""
        doc_id = named.get("doc_id")
        if not isinstance(doc_id, str):
            return None
        if "row_key" in named:
            return self._by_print.get((doc_id, trace(named["row_key"], self._table, self._lineage.get(doc_id, {}))))
        try:
            return self._by_position.get((doc_id, int(named["row"])))
        except (KeyError, TypeError, ValueError):
            return None
