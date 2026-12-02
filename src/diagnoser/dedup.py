"""The owner's de-dup override on the page (PLAN §5.1 `lab_results.duplicate_of`; an owner action, §4.5).

`rebuild` (normalize.py) joins copies of one result and honours
`dedup_override` events: `separate` keeps two rows apart, `same` joins them
with `a` canonical. This module is the page's side:

- **Groups:** each set of rows `rebuild` joined, canonical first.
- **Near misses:** two rows of one profile with the same LOINC code and
  collection day, in different documents, that are not in one group: the
  values differ, or the owner kept them apart. The next or previous day counts
  when one side's time is in UTC (FHIR exports) and could be that day locally:
  an evening draw west of UTC carries the next day's date. A pair the owner
  kept apart is listed whatever its days, so it can be joined again.
- **Writing:** "these are separate" and "these are the same, keep this one"
  append `dedup_override` events. Rows are named by document and position,
  `{"doc_id", "row"}`, because cache ids change on every rebuild. `rebuild`
  applies them.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID
from diagnoser.normalize import _overrides
from diagnoser.review import append_event

DECISIONS = ("separate", "same")
_REF = re.compile(rf"({DOC_ID}):(\d{{1,4}})")

_ROWS = """
SELECT r.id, r.doc_id, r.row, r.loinc, r.analyte_raw, r.value_raw, r.unit_raw, r.value_std, r.unit_std, r.comparator,
       substr(r.collected_at, 1, 10) AS day, r.collected_at, r.duplicate_of, d.source_kind, d.doc_type
FROM (SELECT r.*, ROW_NUMBER() OVER (PARTITION BY r.doc_id ORDER BY r.id) - 1 AS row FROM lab_results r) r
JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ?
ORDER BY r.id
"""


def _rows(conn: sqlite3.Connection, profile: str) -> list[dict]:
    before = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) | {"ref": f"{r['doc_id']}:{r['row']}"} for r in conn.execute(_ROWS, (profile,))]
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


_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T(\d{2}):\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]00:00)")


def _same_day(a: dict, b: dict) -> bool:
    """The same collection day, or the next or previous one when one side is in UTC and its time could be the other's day locally."""
    if not (a["day"] and b["day"]):
        return False
    if a["day"] == b["day"]:
        return True
    ua, ub = (_UTC.fullmatch(r["collected_at"]) for r in (a, b))
    if bool(ua) == bool(ub):
        return False
    utc, local, hour = (a, b, int(ua.group(1))) if ua else (b, a, int(ub.group(1)))
    try:
        ahead = (date.fromisoformat(local["day"]) - date.fromisoformat(utc["day"])).days
    except ValueError:
        return False
    return (ahead == -1 and hour < 12) or (ahead == 1 and hour >= 10)  # local time runs from UTC-12 to UTC+14


def _day_after(day: str) -> str:
    try:
        return (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    except (ValueError, OverflowError):
        return day


def _kept_apart(conn: sqlite3.Connection) -> set[frozenset[str]]:
    """The pairs of refs whose last word is `separate`. A group joined across the UTC day can leave one on two days."""
    return {frozenset(f"{doc}:{row}" for doc, row in pair) for pair, (decision, _) in _overrides(conn).items() if decision == "separate"}


def near_misses(conn: sqlite3.Connection, profile: str) -> list[tuple[dict, dict]]:
    """Pairs with the same code in different documents that `rebuild` left apart: of one day (`_same_day`), or kept apart by the owner."""
    rows = [r for r in _rows(conn, profile) if r["loinc"] and r["day"]]
    root = {r["id"]: r["duplicate_of"] or r["id"] for r in rows}
    by_code: dict[str, list[dict]] = {}
    for r in sorted(rows, key=lambda r: (r["day"], r["id"])):
        by_code.setdefault(r["loinc"], []).append(r)
    kept_apart = _kept_apart(conn)
    decided = {ref for pair in kept_apart for ref in pair}
    pairs = []
    for code in sorted(by_code):
        rs = by_code[code]
        for i, a in enumerate(rs):
            last = max(a["day"], _day_after(a["day"]))
            for b in rs[i + 1:]:
                if b["day"] > last and a["ref"] not in decided:
                    break
                if a["doc_id"] != b["doc_id"] and root[a["id"]] != root[b["id"]] and (
                        _same_day(a, b) or {a["ref"], b["ref"]} in kept_apart):
                    pairs.append((a, b))
    return pairs


def page_model(conn: sqlite3.Connection, profile: str) -> dict:
    return {"groups": groups(conn, profile), "near": near_misses(conn, profile)}


def _ref(text: str, rows: dict[str, dict]) -> dict:
    m = _REF.fullmatch(text or "")
    if not m or text not in rows:
        raise UserError("that result isn't one the page listed")
    return rows[text]


def _joined(a: dict, b: dict) -> bool:
    """Already one result: a group may span two days through its UTC row."""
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
    kept_apart = _kept_apart(conn)
    if not first["loinc"] or any(
            b["loinc"] != first["loinc"] or not (_same_day(first, b) or _joined(first, b) or {first["ref"], b["ref"]} in kept_apart)
            for b in rest):
        raise UserError("only results with the same test and day can be joined or kept apart")
    ts = now or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    for b in rest:
        append_event(root, profile, machine, {
            "id": f"ev-{secrets.token_hex(8)}", "ts": ts, "kind": "dedup_override", "decision": decision,
            "a": {"doc_id": first["doc_id"], "row": first["row"]}, "b": {"doc_id": b["doc_id"], "row": b["row"]},
        })
    return len(rest)
