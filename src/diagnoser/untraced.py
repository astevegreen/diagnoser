"""Counting the owner's decisions that no longer find their row, for the `rebuild` summary.

A decision names its row by row key (`rowkey.py`). When the corrections don't
lead from the key to the verified file (one isn't synced yet, came from older
code, or lost to another machine's correction of the same revision), the
decision applies to nothing: a closed follow-up is open again, a lab row the
owner dropped is back, or a symptom put in an issue is loose. Nothing else would say so.

Each decision counts once: the last word on one row (or pair, or question), by
the row's content. Deciding again on the same content clears it; a row the lost
correction itself changed has new content, so there the count stays until the
correction's event arrives. Not counted:

- an event `rebuild` ignores anyway: malformed, in another profile's folder,
  or on a document with no verified record here;
- a decision whose row a known correction took away, or a de-dup pair that has
  lost its other row;
- a drop or a restore that asks for what is already so, as far as the events
  say; a lost restore of a row they never drop counts while any row of its
  table is dropped.
"""

from __future__ import annotations

import json
import sqlite3
from itertools import product

from diagnoser import followups, issues, missing_records, reconcile, rowdrop, rowkey

DEDUP = "dedup_override"
LINKS = (issues.REPORTED, issues.SYMPTOM_ATTACHED, issues.SYMPTOM_DETACHED)  # what puts a document's symptom in an issue, or takes it out
KINDS = (rowdrop.KIND, followups.KIND, DEDUP, reconcile.ANSWERED, missing_records.MARKED, *LINKS)


def _named(ev: dict) -> tuple[tuple, str, list[dict]] | None:
    """(what is decided, table, the rows it names), or None for an event its reader in `rebuild` would ignore."""
    kind = ev.get("kind")
    if kind == rowdrop.KIND:
        return ((kind,), ev["table"], [ev]) if rowdrop._target(ev) else None
    if kind in LINKS:  # an issue reported without a symptom names no row
        symptom = issues.named_symptom(ev)
        return (("symptom", str(ev.get("issue_id"))), "symptoms", [symptom]) if symptom else None
    if kind == followups.KIND:
        return ((kind,), "follow_ups", [ev]) if followups._target(ev) else None
    if kind == missing_records.MARKED:  # only a mark on a follow-up names a row; a mention is named by what it asks for
        return ((kind,), "follow_ups", [ev]) if missing_records._target(ev) and ev["gap"] == missing_records.FOLLOW_UP else None
    if kind == DEDUP:
        sides = [ev.get("a"), ev.get("b")]
        ok = ev.get("decision") in ("separate", "same") and all(isinstance(s, dict) for s in sides)
        return ((kind,), "lab_results", sides) if ok else None
    at = reconcile._mention(ev.get("key")) if ev.get("action") in reconcile.ACTIONS else None
    return ((kind, at[0], at[3]), "med_mentions", [{"doc_id": at[1], "row": at[2]} | {k: ev[k] for k in ("row_key",) if k in ev}]) if at else None


def count(conn: sqlite3.Connection, records: dict[str, dict], drops: dict[tuple[int, str], dict[str, set[int]]]) -> int:
    """How many decisions are lost. `records` are the verified documents and `drops` the rows `rowdrop` left out."""
    labs = rowkey.Resolver(conn, "lab_results")
    owner = dict(conn.execute("SELECT doc_id, profile_id FROM documents"))
    stamps = {doc_id: rowkey.stamp(rec) for doc_id, rec in records.items()}
    prints = {doc_id: rowkey.prints(rec.get("lab_results", [])) for doc_id, rec in records.items()}
    lost: dict[tuple, bool] = {}  # decision -> whether its last word is lost
    in_force: dict[tuple, str] = {}  # a row's drop status as `rebuild` applies it
    for pid, payload in conn.execute(
        f"SELECT profile_id, payload FROM events WHERE kind IN ({', '.join('?' * len(KINDS))}) ORDER BY ts, day, machine, seq, id", KINDS
    ):
        ev = json.loads(payload)
        what, table, rows = _named(ev) or ((), "", [])
        if pid is None or not rows or any(
            not isinstance(r.get("doc_id"), str) or r["doc_id"] not in records or owner.get(r["doc_id"]) != pid for r in rows
        ):
            continue
        ids, then, missing, void = [], [], False, False  # each row by its content now, and by its content when decided
        for r in rows:
            doc_id, key = r["doc_id"], r.get("row_key")
            then.append((doc_id, str(key).split(".", 1)[-1] if "row_key" in r else str(r.get("row"))))
            if "row_key" not in r:  # by position, from before row keys
                if ev["kind"] == DEDUP and isinstance(r.get("row"), int) and r["row"] >= 0:
                    f_idx = rowdrop.file_row(r["row"], drops.get((pid, doc_id), {}).get("lab_results", set()))
                    fp = prints[doc_id][f_idx] if f_idx < len(prints[doc_id]) else None
                    ids.append((doc_id, fp) if fp is not None else then[-1])
                else:
                    ids.append(then[-1])
                void |= len(rows) == 2 and labs.row_id(r, pid) is None
            elif rowkey.leads(key, labs.history.get(doc_id, {}), stamps[doc_id]):
                now = rowkey.trace(key, table, labs.history.get(doc_id, {}), stamps[doc_id])
                ids.append((doc_id, now))
                void |= now is None or (len(rows) == 2 and labs.row_id(r, pid) is None)
            else:
                ids.append(then[-1])
                missing = True
        if not missing:  # it is the last word on an earlier lost one, also when a correction has changed or dropped the row since
            lost |= {(pid, *what, table, frozenset(p)): False for p in product(*zip(ids, then, strict=True))}
        if void:
            continue
        name = (pid, *what, table, frozenset(ids))
        undo = ev["kind"] == issues.SYMPTOM_DETACHED or (ev["kind"] == missing_records.MARKED and ev["status"] == missing_records.OPEN)
        lost[name] = missing and not undo  # a lost undo leaves the row unmarked, or in no issue, as asked
        if ev["kind"] == rowdrop.KIND and not missing:
            in_force[name] = ev["status"]
        elif ev["kind"] == rowdrop.KIND:
            # A restore of a row not seen before may be of a drop made by position or before an edit: any drop in its table.
            unseen = "dropped" if ev["status"] == "restored" and drops.get((pid, rows[0]["doc_id"]), {}).get(table) else "restored"
            lost[name] = ev["status"] != in_force.setdefault(name, unseen)
    return sum(lost.values())
