"""Naming a row of a verified document by its content, so an owner decision stays on its row.

An event names a row by its document, its table and a **row key**,
`<stamp>.<hash>.<n>`, for example `2-60303ae2.9f86d081884c7d65.0`:

- **hash:** the first 16 hex digits of the SHA-256 of the row as the verified
  file holds it: every column, empty ones left out, as canonical JSON.
- **n:** which of the document's identical rows in that table, counted from 0
  in file order. Rows dropped on the page are counted too, because the file
  keeps them, so dropping or restoring a row changes no key.
- **stamp:** the version of the document the key was read from: its revision
  and the first 8 hex digits of a hash of all its rows. A correction writes, in
  its `document_revised` event, the stamps it went `from` and `to`, and what
  each changed row became (`rows`: table -> old `<hash>.<n>` -> the new one, or
  null when dropped). `trace` follows those from the key's stamp to the current
  one, so a decision follows its row through a value fix, and one made on a
  cache older than the correction still finds its row.

A key that no longer names a row applies to nothing; it never falls back to a
position. The same holds when the corrections don't lead from the key's stamp
to the file on disk: one isn't synced yet, came from older code, or lost to
another machine's correction of the same revision. `untraced` counts those, for
the `rebuild` summary. Events from before row keys name a row by position only: they keep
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
_KEY = re.compile(r"([1-9][0-9]{0,5}-[0-9a-f]{8})\.([0-9a-f]{16}\.[0-9]{1,5})")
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

# the stamp a correction led to -> the stamp it started from, and table -> old print -> new print, or None for a dropped row
History = dict[str, tuple[str, dict[str, dict[str, str | None]]]]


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


def stamp(record: dict) -> str:
    """`<revision>-<hash of every row>`: which version of the document this is."""
    text = json.dumps([prints(record.get(t)) for t in sorted(RECORD_COLUMNS)], separators=(",", ":"))
    return f"{revision(record)}-{hashlib.sha256(text.encode('ascii')).hexdigest()[:8]}"


def keys(record: dict, table: str) -> list[str]:
    """The key of each row of one table of a verified record, in file order."""
    version = stamp(record)
    return [f"{version}.{p}" for p in prints(record.get(table))]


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


def lineage(evs: Iterable[dict]) -> dict[str, History]:
    """doc_id -> its corrections, from `document_revised` events in order (the last per resulting stamp wins).

    An event without stamps is from before row keys, so it says nothing about any row."""
    out: dict[str, History] = {}
    for ev in evs:
        doc_id, old, new, rows = (ev.get(k) for k in ("doc_id", "from", "to", "rows"))
        if ev.get("kind") == REVISED and all(isinstance(v, str) for v in (doc_id, old, new)) and isinstance(rows, dict):
            out.setdefault(doc_id, {})[new] = (old, {t: m for t, m in rows.items() if isinstance(m, dict)})
    return out


def _steps(row_key, history: History, current: str | None) -> tuple[str, list[dict]] | None:
    """The key's print, and what each correction since made of the rows, latest first; None if the way isn't known."""
    m = _KEY.fullmatch(row_key) if isinstance(row_key, str) else None
    if not m:
        return None
    steps, seen = [], set()
    while current != m.group(1):
        if current not in history or current in seen:
            return None
        seen.add(current)
        current, tables = history[current]
        steps.append(tables)
    return m.group(2), steps


def trace(row_key, table: str, history: History, current: str | None) -> str | None:
    """The print a key's row has in the version stamped `current`; None if it was dropped or the way there isn't known."""
    got = _steps(row_key, history, current)
    if got is None:
        return None
    now, steps = got
    for tables in reversed(steps):
        now = tables.get(table, {}).get(now, now)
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
            kept = [k for i, k in enumerate(keys(rec, table)) if i not in out]
            conn.executemany("INSERT INTO row_keys VALUES (?, ?, ?, ?)",
                             [(table, rid, doc_id, k) for rid, k in zip(ids[doc_id], kept, strict=True)])


def _named(ev: dict) -> tuple[tuple, list[tuple[str, object]]]:
    """What a decision is about, and the (doc_id, row key) pairs it names. Deciding on the same content again is the same decision."""
    def row(side: dict) -> tuple:
        key = side.get("row_key")
        return str(side.get("doc_id")), str(key).split(".", 1)[-1]

    kind = ev.get("kind")
    if kind == "dedup_override":
        sides = [s for s in (ev.get("a"), ev.get("b")) if isinstance(s, dict)]
        return (kind, frozenset(map(row, sides))), [(s.get("doc_id"), s["row_key"]) for s in sides if "row_key" in s]
    if kind == "reconciliation_answered":  # `<kind>:<doc_id>:<row>:<item_id>` when it names a row
        parts = (str(ev.get("key")).split(":", 3) + [""] * 4)[:4]
        ev, about = ev | {"doc_id": parts[1]}, (parts[0], parts[3])
    else:
        about = (ev.get("table"),)
    return (kind, *map(str, about), row(ev)), [(ev.get("doc_id"), ev["row_key"])] if "row_key" in ev else []


DECISIONS = ("row_dropped", "follow_up_closed", "dedup_override", "reconciliation_answered")


def untraced(conn: sqlite3.Connection, records: dict[str, dict]) -> int:
    """How many of the owner's decisions apply to nothing because the corrections don't lead from a row key to the file.

    Not counted: a decision whose row a correction or the page dropped, one on a document that isn't verified here,
    one made again since on the same content, and a restore of a drop that doesn't apply either."""
    history, stamps = Resolver(conn, "lab_results").history, {}
    owner = dict(conn.execute("SELECT doc_id, profile_id FROM documents"))
    last: dict[tuple, bool] = {}  # decision -> whether its last word is lost
    applied: set[tuple] = set()
    for pid, payload in conn.execute(
        f"SELECT profile_id, payload FROM events WHERE kind IN ({', '.join('?' * len(DECISIONS))}) ORDER BY ts, day, machine, seq, id", DECISIONS
    ):
        ev = json.loads(payload)
        what, rows = _named(ev)
        rows = [(d, k) for d, k in rows if isinstance(d, str) and d in records and pid is not None and owner.get(d) == pid]
        if not rows:
            continue
        for d, _k in rows:
            if d not in stamps:
                stamps[d] = stamp(records[d])
        lost = any(_steps(k, history.get(d, {}), stamps[d]) is None for d, k in rows)
        last[pid, *what] = lost and (ev.get("status") != "restored" or (pid, *what) in applied)
        if not lost:
            applied.add((pid, *what))
    return sum(last.values())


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
        self._by_print, self._by_position, self._stamp, self._position = {}, {}, {}, {}
        for doc_id, rid, n, k in conn.execute(
            "SELECT doc_id, row_id, ROW_NUMBER() OVER (PARTITION BY doc_id ORDER BY row_id) - 1, key FROM row_keys WHERE tbl = ?",
            (table,),
        ):
            self._stamp[doc_id], now = k.split(".", 1)
            self._by_print[doc_id, now] = rid
            self._by_position[doc_id, n] = rid
            self._position[rid] = n
        self._owner = dict(conn.execute("SELECT doc_id, profile_id FROM documents"))
        evs = []
        for pid, payload in conn.execute(
            "SELECT profile_id, payload FROM events WHERE kind = ? ORDER BY ts, day, machine, seq, id", (REVISED,)
        ):
            ev = json.loads(payload)
            doc_id = ev.get("doc_id")
            if pid is not None and isinstance(doc_id, str) and self._owner.get(doc_id) == pid:
                evs.append(ev)
        self.history = lineage(evs)

    def position(self, named: dict, profile_id: int | None) -> int | None:
        """The place of the row `named` names among its document's rows, as the cache numbers them, or None."""
        return self._position.get(self.row_id(named, profile_id))

    def row_id(self, named: dict, profile_id: int | None) -> int | None:
        """The cache id of the row `named` (`doc_id` with `row_key`, or with `row` alone) names, or None.

        `profile_id` is the event's: an event counts only for its own profile's documents."""
        doc_id = named.get("doc_id")
        if not isinstance(doc_id, str) or profile_id is None or self._owner.get(doc_id) != profile_id:
            return None
        if "row_key" in named:
            now = trace(named["row_key"], self._table, self.history.get(doc_id, {}), self._stamp.get(doc_id))
            return self._by_print.get((doc_id, now))
        try:
            return self._by_position.get((doc_id, int(named["row"])))
        except (KeyError, TypeError, ValueError):
            return None
