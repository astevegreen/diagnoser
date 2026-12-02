"""The owner's de-dup override on the page (PLAN §5.1 `lab_results.duplicate_of`; an owner action, §4.5).

`rebuild` (normalize.py) joins copies of one result and honours
`dedup_override` events: `separate` keeps two rows apart, `same` joins them
with `a` canonical. This module is the page's side:

- **Groups:** each set of rows `rebuild` joined, canonical first.
- **Near misses:** two rows of one profile with the same LOINC code and
  collection day, in different documents, that are not in one group: the
  values differ, or the owner kept them apart.
- **Writing:** "these are separate" and "these are the same, keep this one"
  append `dedup_override` events. Each row is named by its document and row
  key (rowkey.py), `{"doc_id", "row", "row_key"}`, because cache ids change on
  every rebuild. `rebuild` applies them; `row`, the position when the owner
  decided, names the row only in events from before row keys.
"""

from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from diagnoser import rowkey
from diagnoser.errors import UserError
from diagnoser.review import append_event

DECISIONS = ("separate", "same")

_ROWS = """
SELECT r.id, r.doc_id, r.row, r.loinc, r.analyte_raw, r.value_raw, r.unit_raw, r.value_std, r.unit_std, r.comparator,
       substr(r.collected_at, 1, 10) AS day, r.duplicate_of, d.source_kind, d.doc_type
FROM (SELECT r.*, ROW_NUMBER() OVER (PARTITION BY r.doc_id ORDER BY r.id) - 1 AS row FROM lab_results r) r
JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ?
ORDER BY r.id
"""


def _rows(conn: sqlite3.Connection, profile: str) -> list[dict]:
    """The profile's results. `ref` names one in the page's forms, with its row key, so a form shown before a rebuild
    that moved the rows is refused."""
    keys = rowkey.by_position(conn, "lab_results")
    before = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) | {"row_key": keys.get((r["doc_id"], r["row"]))} for r in conn.execute(_ROWS, (profile,))]
        return [r | {"ref": f"{r['doc_id']}:{r['row']}:{r['row_key'] or ''}"} for r in rows]
    finally:
        conn.row_factory = before


def groups(conn: sqlite3.Connection, profile: str) -> list[dict]:
    """Each group `rebuild` joined: the canonical row and its copies, by LOINC code and day."""
    rows = _rows(conn, profile)
    by_id = {r["id"]: r for r in rows}
    out: dict[int, dict] = {}
    for r in rows:
        if r["duplicate_of"] is not None and r["duplicate_of"] in by_id:
            canon = by_id[r["duplicate_of"]]
            out.setdefault(canon["id"], {"canonical": canon, "copies": []})["copies"].append(r)
    return sorted(out.values(), key=lambda g: (g["canonical"]["day"] or "", g["canonical"]["loinc"] or "", g["canonical"]["id"]))


def near_misses(conn: sqlite3.Connection, profile: str) -> list[tuple[dict, dict]]:
    """Pairs with the same code and day in different documents that `rebuild` left apart."""
    rows = [r for r in _rows(conn, profile) if r["loinc"] and r["day"]]
    root = {r["id"]: r["duplicate_of"] or r["id"] for r in rows}
    by_key: dict[tuple, list[dict]] = {}
    for r in rows:
        by_key.setdefault((r["loinc"], r["day"]), []).append(r)
    pairs = []
    for key in sorted(by_key):
        rs = by_key[key]
        for i, a in enumerate(rs):
            for b in rs[i + 1:]:
                if a["doc_id"] != b["doc_id"] and root[a["id"]] != root[b["id"]]:
                    pairs.append((a, b))
    return pairs


def page_model(conn: sqlite3.Connection, profile: str) -> dict:
    return {"groups": groups(conn, profile), "near": near_misses(conn, profile)}


def _ref(text: str, rows: dict[str, dict]) -> dict:
    if text not in rows:
        raise UserError("that result isn't one the page listed")
    return rows[text]


def _joined(a: dict, b: dict) -> bool:
    """Already one result, whatever code and day each has now."""
    return (a["duplicate_of"] or a["id"]) == (b["duplicate_of"] or b["id"])


def override(root: Path, conn: sqlite3.Connection, profile: str, decision: str, a: str, others: list[str], machine: str,
             now: str | None = None) -> int:
    """Append one `dedup_override` event per pair (a, b) for b in `others`. Returns how many were written."""
    if decision not in DECISIONS:
        raise UserError("choose separate or same")
    rows = {r["ref"]: r for r in _rows(conn, profile)}
    first = _ref(a, rows)
    rest = [_ref(b, rows) for b in dict.fromkeys(others)]
    if not rest or any(b["ref"] == first["ref"] for b in rest):
        raise UserError("name two different results")
    undo = decision == "separate" and all(_joined(first, b) for b in rest)
    if not undo and (not (first["loinc"] and first["day"]) or any(b["loinc"] != first["loinc"] or b["day"] != first["day"] for b in rest)):
        raise UserError("only results with the same test and day can be joined or kept apart")
    if any(r["row_key"] is None for r in (first, *rest)):
        raise UserError(rowkey.STALE)
    ts = now or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    for b in rest:
        append_event(root, profile, machine, {
            "id": f"ev-{secrets.token_hex(8)}", "ts": ts, "kind": "dedup_override", "decision": decision,
            "a": {k: first[k] for k in ("doc_id", "row", "row_key")}, "b": {k: b[k] for k in ("doc_id", "row", "row_key")},
        })
    return len(rest)
