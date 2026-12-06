"""An agent's proposed medication-log entry (PLAN §4.5 agent writes, §5.2; run 2 item 12).

`diagnoser regimen propose` appends a `regimen_proposed` event under the
profile. It writes nothing to the log itself: `rebuild` turns each valid
proposal into an open `reconciliation_items` row of kind `proposed`, and only
the owner, on the Medications page, can turn it into log entries (Confirm,
in `medications.py`: the add and start forms filled in from the proposal,
saved as the owner edits them, the start marked `source=reconciled`). So a
proposal alone leaves `regimen_items`, `regimen_periods`, `regimen_on` and
`regimen_near` unchanged.

The event:

- `proposal_id` (`pr-<hex>`, stable across rebuilds), `by` ("agent");
- `entry`: `name`, `item_kind`, `ingredients` (names), the dose
  (`dose_amount`, `dose_unit`), `start` and optionally `stop`, each
  `{date, precision}`, and optionally `doc_id`, the record it was read from.

There is no free-text note: an agent's prose could carry anything, and the
record it came from is named by its `doc_id`. A proposal that doesn't fit
(a bad date, an unknown kind) is skipped and counted at rebuild, like the
log's own events; the CLI refuses it before it is written.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
from pathlib import Path

from diagnoser import events, regimen
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID
from diagnoser.scrub import Scrubber, refuse_proposed

PROPOSED = "regimen_proposed"
COUNTS = ("regimen_proposals", "regimen_proposals_skipped")
MAX_NAME = 120
MAX_INGREDIENTS = 20
_PROPOSAL_ID = re.compile(r"pr-[0-9a-f]{16}")


def precision_of(date: str | None) -> str:
    """The precision a date is written to: 2024-01-10 day, 2024-01 month, 2024 year; none is unknown."""
    if not date:
        return "unknown"
    for precision in ("day", "month", "year"):
        if regimen._FORMATS[precision].fullmatch(date):
            return precision
    raise UserError("write a date as YYYY-MM-DD, YYYY-MM or YYYY")


def _when(value) -> dict:
    if not isinstance(value, dict):
        raise regimen.Skip("a date isn't {date, precision}")
    date = regimen.check_date(value.get("date"), value.get("precision"))
    return {"date": date, "precision": value["precision"]}


def check_entry(entry) -> dict:
    """The canonical entry, or Skip. Its message never holds a value."""
    if not isinstance(entry, dict):
        raise regimen.Skip("the entry isn't an object")
    name = entry.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME:
        raise regimen.Skip(f"the name must be 1 to {MAX_NAME} characters")
    if entry.get("item_kind") not in regimen.KINDS:
        raise regimen.Skip("the kind isn't rx, otc, vitamin, supplement or other")
    ingredients = entry.get("ingredients") or []
    if (not isinstance(ingredients, list) or len(ingredients) > MAX_INGREDIENTS
            or not all(isinstance(i, str) and i.strip() and len(i) <= MAX_NAME for i in ingredients)):
        raise regimen.Skip("the ingredients aren't a short list of names")
    amount = entry.get("dose_amount")
    if amount is not None and (isinstance(amount, bool) or not isinstance(amount, (int, float)) or not 0 < amount < 1e6):
        raise regimen.Skip("the dose isn't a positive number")
    unit = entry.get("dose_unit")
    if unit is not None and (not isinstance(unit, str) or not unit.strip() or len(unit) > 20):
        raise regimen.Skip("the dose unit must be 1 to 20 characters")
    out = {
        "name": " ".join(name.split()), "item_kind": entry["item_kind"],
        "ingredients": [" ".join(i.split()) for i in ingredients],
        "dose_amount": amount, "dose_unit": unit.strip() if unit else None,
        "start": _when(entry.get("start")),
        "stop": _when(entry["stop"]) if entry.get("stop") is not None else None,
    }
    if out["stop"] is not None:
        start_lo = regimen.bounds(out["start"]["date"], out["start"]["precision"])[0]
        stop_hi = regimen.bounds(out["stop"]["date"], out["stop"]["precision"])[1]
        if stop_hi < start_lo:
            raise regimen.Skip("the stop is before the start")
    doc_id = entry.get("doc_id")
    if doc_id is not None and not (isinstance(doc_id, str) and re.fullmatch(DOC_ID, doc_id)):
        raise regimen.Skip("the doc_id isn't one")
    out["doc_id"] = doc_id
    return {k: v for k, v in out.items() if v is not None}


def propose(root: Path, conn: sqlite3.Connection, profile: str, entry: dict, machine: str, now: str | None = None) -> str:
    """Append a `regimen_proposed` event under `profile`; returns the proposal id. Changes no log entry."""
    if conn.execute("SELECT 1 FROM profiles WHERE token = ?", (profile,)).fetchone() is None:
        raise UserError("no profile in the cache has that token; run `uv run diagnoser rebuild` if it is new")
    try:
        canon = check_entry(entry)
    except regimen.Skip as exc:
        raise UserError(f"not proposed: {exc}") from None
    refuse_proposed(root, {"name": [canon["name"]], "ingredients": canon["ingredients"], "unit": [canon.get("dose_unit")]})
    if (amount := canon.get("dose_amount")) is not None:
        if Scrubber.from_identities(root / "private" / "identities.json").masks_number(amount):
            raise UserError("not proposed: an identifier is in the dose_amount (known); leave it out")
    doc_id = canon.get("doc_id")
    if doc_id is not None and conn.execute(
        "SELECT 1 FROM documents d JOIN profiles p ON p.profile_id = d.profile_id WHERE d.doc_id = ? AND p.token = ?",
        (doc_id, profile),
    ).fetchone() is None:
        raise UserError("not proposed: no document of that profile in the cache has that doc_id")
    proposal_id = f"pr-{secrets.token_hex(8)}"
    events.append(root, profile, machine, events.new(PROPOSED, now, proposal_id=proposal_id, by="agent", entry=canon))
    return proposal_id


def apply(conn: sqlite3.Connection) -> dict[str, int]:
    """Fill `reconciliation_items` with the open proposals, one row each, in time order."""
    rows = conn.execute(
        "SELECT profile_id, payload FROM events WHERE kind = ? ORDER BY ts, day, machine, seq, id", (PROPOSED,),
    ).fetchall()
    seen: set[str] = set()
    added = skipped = 0
    for profile_id, payload in rows:
        ev = json.loads(payload)
        pid = ev.get("proposal_id")
        try:
            if profile_id is None or not isinstance(pid, str) or not _PROPOSAL_ID.fullmatch(pid) or pid in seen:
                raise regimen.Skip("the proposal id is malformed or already used")
            canon = check_entry(ev.get("entry"))
            if "doc_id" in canon and conn.execute(
                "SELECT 1 FROM documents WHERE doc_id = ? AND profile_id = ?", (canon["doc_id"], profile_id),
            ).fetchone() is None:
                raise regimen.Skip("the doc_id isn't one of this profile's documents")
        except regimen.Skip:
            skipped += 1
            continue
        seen.add(pid)
        proposal = {"proposal_id": pid, "by": "agent", "proposed_at": ev.get("ts"), "entry": canon}
        conn.execute(
            "INSERT INTO reconciliation_items (profile_id, kind, proposal, status) VALUES (?, 'proposed', ?, 'open')",
            (profile_id, json.dumps(proposal, sort_keys=True, ensure_ascii=False, separators=(",", ":"))),
        )
        added += 1
    return {"regimen_proposals": added, "regimen_proposals_skipped": skipped}
