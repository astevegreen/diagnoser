"""The owner's de-dup override on the page (PLAN §5.1 `lab_results.duplicate_of`; an owner action, §4.5).

`rebuild` (normalize.py) joins copies of one result and honours
`dedup_override` events: `separate` keeps two rows apart, `same` joins them
with `a` canonical. This module is the page's side:

- **Groups:** each set of rows `rebuild` joined, canonical first.
- **Near misses:** two rows of one profile with the same LOINC code and
  collection day, in different documents, that are not in one group: the
  values differ, or the owner kept them apart. `import` writes FHIR times in
  the profile's zone (fhir.py), so an evening draw has its own day and is
  joined. The next or previous day still counts when one side's time is in
  UTC and could be that day locally (a profile set to UTC, or a bundle
  imported before the zones): an evening draw west of UTC then carries the
  next day's date. A zone at UTC+0 in winter (Europe/London) writes `+00:00`
  too, so its rows get these offers as well; they are only offers, never
  joined without the owner. A pair the owner
  kept apart is listed whatever its days, so it can be joined again.
- **Writing:** "these are separate" and "these are the same, keep this one"
  append `dedup_override` events. Each row is named by its document and row
  key (rowkey.py), `{"doc_id", "row", "row_key"}`, because cache ids change on
  every rebuild. `rebuild` applies them; `row`, the position when the owner
  decided, names the row only in events from before row keys.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from diagnoser import rowkey, trust
from diagnoser.errors import UserError
from diagnoser.normalize import _overrides
from diagnoser.events import append as append_event

DECISIONS = ("separate", "same")

_ROWS = """
SELECT r.id, r.doc_id, r.row, r.loinc, r.analyte_raw, r.value_raw, r.unit_raw, r.value_std, r.unit_std, r.comparator,
       substr(r.collected_at, 1, 10) AS day, r.collected_at, r.duplicate_of, r.trust, d.source_kind, d.doc_type, d.doc_date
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
        rows = [dict(r) | {"row_key": keys.get((r["doc_id"], r["row"])), "mark": trust.mark(r["trust"])} for r in conn.execute(_ROWS, (profile,))]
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


def _kept_apart(conn: sqlite3.Connection) -> set[frozenset[int]]:
    """The pairs of row ids whose last word is `separate`. A group joined across the UTC day can leave one on two days."""
    return {pair for pair, (decision, _) in _overrides(conn).items() if decision == "separate"}


def near_misses(conn: sqlite3.Connection, profile: str) -> list[tuple[dict, dict]]:
    """Pairs with the same code in different documents that `rebuild` left apart: of one day (`_same_day`), or kept apart by the owner."""
    rows = [r for r in _rows(conn, profile) if r["loinc"] and r["day"]]
    root = {r["id"]: r["duplicate_of"] or r["id"] for r in rows}
    by_code: dict[str, list[dict]] = {}
    for r in sorted(rows, key=lambda r: (r["day"], r["id"])):
        by_code.setdefault(r["loinc"], []).append(r)
    kept_apart = _kept_apart(conn) if any(r["row_key"] for r in rows) else set()  # none in a cache from before row keys
    decided = {rid for pair in kept_apart for rid in pair}
    pairs = []
    for code in sorted(by_code):
        rs = by_code[code]
        for i, a in enumerate(rs):
            last = max(a["day"], _day_after(a["day"]))
            for b in rs[i + 1:]:
                if b["day"] > last and a["id"] not in decided:
                    break
                if a["doc_id"] != b["doc_id"] and root[a["id"]] != root[b["id"]] and (
                        _same_day(a, b) or {a["id"], b["id"]} in kept_apart):
                    pairs.append((a, b))
    return pairs


def page_model(conn: sqlite3.Connection, profile: str) -> dict:
    return {"groups": groups(conn, profile), "near": near_misses(conn, profile)}


def _ref(text: str, rows: dict[str, dict]) -> dict:
    if text not in rows:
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
    if any(r["row_key"] is None for r in (first, *rest)):
        raise UserError(rowkey.STALE)
    kept_apart = _kept_apart(conn)
    undo = decision == "separate" and all(_joined(first, b) for b in rest)  # whatever code and day each row has now
    if not undo and (not first["loinc"] or any(
            b["loinc"] != first["loinc"] or not (_same_day(first, b) or _joined(first, b) or {first["id"], b["id"]} in kept_apart)
            for b in rest)):
        raise UserError("only results with the same test and day can be joined or kept apart")
    ts = now or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    for b in rest:
        append_event(root, profile, machine, {
            "id": f"ev-{secrets.token_hex(8)}", "ts": ts, "kind": "dedup_override", "decision": decision,
            "a": {k: first[k] for k in ("doc_id", "row", "row_key")}, "b": {k: b[k] for k in ("doc_id", "row", "row_key")},
        })
    return len(rest)
