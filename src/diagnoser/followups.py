"""Closing a follow-up (PLAN §5.1 `follow_ups`, §4.5 "follow-up closures" are owner-only).

The owner closes or dismisses an open follow-up on the trends page, optionally
naming the later document that answered it. The page appends a
`follow_up_closed` event; `rebuild` applies the last one per follow-up to
`status`, `closed_by_doc` and `reason`. A follow-up is named in events by its
document and position, `{"doc_id", "row"}`, because cache ids change on every
rebuild (as the de-dup overrides are).

The page also reads the event files, so a follow-up leaves the open list as
soon as it is closed, before the next `rebuild`.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from diagnoser import events
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID
from diagnoser.scrub import Scrubber

KIND = "follow_up_closed"
STATUSES = ("closed", "dismissed")
MAX_REASON = 200
COUNTS = ("follow_ups_closed",)


def _target(ev: dict) -> tuple[str, int] | None:
    try:
        doc_id, row = str(ev["doc_id"]), int(ev["row"])
    except (KeyError, TypeError, ValueError):
        return None
    if not re.fullmatch(DOC_ID, doc_id) or row < 0 or ev.get("status") not in STATUSES:
        return None
    return doc_id, row


def apply(conn: sqlite3.Connection) -> dict[str, int]:
    """Set each closed follow-up's status from the events in the cache; the last event per follow-up wins."""
    last: dict[tuple[str, int], dict] = {}
    for (payload,) in conn.execute("SELECT payload FROM events WHERE kind = ? ORDER BY ts, day, machine, seq, id", (KIND,)):
        ev = json.loads(payload)
        target = _target(ev)
        if target:
            last[target] = ev
    ids = {
        (doc_id, row): fid
        for fid, doc_id, row in conn.execute(
            "SELECT id, doc_id, ROW_NUMBER() OVER (PARTITION BY doc_id ORDER BY id) - 1 FROM follow_ups ORDER BY id"
        )
    }
    n = 0
    for target, ev in sorted(last.items()):
        fid = ids.get(target)
        if fid is None:
            continue
        conn.execute(
            "UPDATE follow_ups SET status = ?, closed_by_doc = ?, reason = ? WHERE id = ?",
            (ev["status"], ev.get("closed_by_doc") or None, ev.get("reason") or None, fid),
        )
        n += 1
    return {"follow_ups_closed": n}


def closed_in_files(root: Path, profile: str) -> set[tuple[str, int]]:
    """The follow-ups this profile's event files close, including any made since the last rebuild."""
    return {t for _p, ev in events.read(root, (KIND,), profile) if (t := _target(ev))}


def later_documents(conn: sqlite3.Connection, profile: str, doc_id: str) -> list[dict]:
    """The profile's documents dated after the follow-up's own document, oldest first: the "answered by" choices."""
    rows = conn.execute(
        """
        SELECT d.doc_id, d.doc_date, d.doc_type FROM documents d JOIN profiles p USING (profile_id)
        WHERE p.token = ? AND d.doc_id != ? AND d.doc_date IS NOT NULL AND d.doc_date != ''
          AND d.doc_date > COALESCE((SELECT doc_date FROM documents WHERE doc_id = ?), '')
        ORDER BY d.doc_date, d.doc_id
        """,
        (profile, doc_id, doc_id),
    ).fetchall()
    return [{"doc_id": r[0], "doc_date": r[1], "doc_type": r[2]} for r in rows]


def close(root: Path, conn: sqlite3.Connection, profile: str, form: dict[str, str], machine: str, now: str | None = None) -> dict:
    """Check the page's form against the cache and append the event. Returns it."""
    doc_id, status = form.get("doc_id", ""), form.get("status", "")
    if not re.fullmatch(DOC_ID, doc_id) or status not in STATUSES:
        raise UserError("that follow-up isn't one the page listed")
    try:
        row = int(form.get("row", ""))
    except ValueError:
        raise UserError("that follow-up isn't one the page listed") from None
    found = conn.execute(
        """
        SELECT f.status FROM (SELECT f.*, ROW_NUMBER() OVER (PARTITION BY f.doc_id ORDER BY f.id) - 1 AS row FROM follow_ups f) f
        JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
        WHERE p.token = ? AND f.doc_id = ? AND f.row = ?
        """,
        (profile, doc_id, row),
    ).fetchone()
    if found is None or found[0] != "open" or (doc_id, row) in closed_in_files(root, profile):
        raise UserError("that follow-up isn't one the page listed")
    by = form.get("closed_by_doc", "").strip()
    if by and by not in {d["doc_id"] for d in later_documents(conn, profile, doc_id)}:
        raise UserError("the answering document must be one of this profile's later documents")
    reason = " ".join(form.get("reason", "").split())
    if len(reason) > MAX_REASON:
        raise UserError(f"the reason is longer than {MAX_REASON} characters")
    if reason:
        left = Scrubber.from_identities(root / "private" / "identities.json").survivors(reason)
        if left:
            raise UserError(f"an identifier is in the reason ({', '.join(left)}); remove it, then save")
    event = events.new(KIND, now, doc_id=doc_id, row=row, status=status, closed_by_doc=by or None, reason=reason or None)
    events.append(root, profile, machine, event)
    return event
