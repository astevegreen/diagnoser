"""A person's word on a single row: right, wrong, and letting a lab stopped by a wrong value be read automatically again.

Split from review.py, which re-exports those that something uses."""

from __future__ import annotations

import re
import secrets
from collections.abc import Iterable
from pathlib import Path

from diagnoser import rowkey
from diagnoser.errors import UserError
from diagnoser.events import append as append_event
from diagnoser.layout import DOC_ID, PROFILE
from diagnoser.review_files import _now, _read_verified, verified_path
from diagnoser.review_save import reopen
from diagnoser.scrub import Scrubber


def _unchecked_row(rec: dict, doc_id: str, table: str, row_key: str) -> None:
    """Refuse a row that isn't waiting for a person's word: it must be on the current revision, and either of a document
    read automatically or one Review saved as not checked."""
    from diagnoser import trust

    auto = trust.is_auto_read_doc(rec)
    skipped = trust.listed_rows(rec, trust.NOT_CHECKED, table)
    if not auto and not skipped:
        raise UserError(f"document {doc_id} is not an auto-read document, and none of its rows are marked Not checked")
    keys = rowkey.keys(rec, table)
    if row_key not in keys:
        raise UserError("that row is no longer on the current revision; reload the page")
    if not auto and keys.index(row_key) not in skipped:
        raise UserError("that row was already checked; reload the page")


def confirm_row(
    root: Path,
    profile: str,
    doc_id: str,
    table: str,
    row_key: str,
    machine: str,
    *,
    source: str = "sample",
    now: str | None = None,
) -> dict:
    """Confirm a single row nobody has checked (auto-read, or left unticked on Review) by row key."""
    from diagnoser import trust

    if table not in trust.AUTO_READ_TABLES:
        raise UserError("only lab or measurement rows can be confirmed individually")
    if not re.fullmatch(PROFILE, profile) or not re.fullmatch(DOC_ID, doc_id):
        raise UserError("invalid profile or document id")
    if source not in ("sample", "brief"):
        raise UserError("invalid confirmation source")
    now = now or _now()
    rec = _read_verified(verified_path(root, profile, doc_id), doc_id)
    _unchecked_row(rec, doc_id, table, row_key)
    event = {
        "id": f"ev-{secrets.token_hex(8)}",
        "ts": now,
        "kind": trust.ROW_CONFIRMED,
        "doc_id": doc_id,
        "table": table,
        "row_key": row_key,
        "source": source,
    }
    append_event(root, profile, machine, event)
    return event


def reject_row(
    root: Path,
    profile: str,
    doc_id: str,
    table: str,
    row_key: str,
    machine: str,
    *,
    reason: str = "",
    now: str | None = None,
) -> dict:
    """Reject a wrong row on an auto-read document, suspending auto-read for its ``(lab_key, model)`` until `allow_again`.

    A wrong row nobody opened in a document a person verified says nothing about auto-read: that document is reopened
    for a correction instead, and the event returned is `reopen`'s."""
    from diagnoser import normalize, trust

    if table not in trust.AUTO_READ_TABLES:
        raise UserError("only lab or measurement rows can be rejected individually")
    if not re.fullmatch(PROFILE, profile) or not re.fullmatch(DOC_ID, doc_id):
        raise UserError("invalid profile or document id")
    now = now or _now()
    rec = _read_verified(verified_path(root, profile, doc_id), doc_id)
    _unchecked_row(rec, doc_id, table, row_key)
    if not trust.is_auto_read_doc(rec):
        return reopen(root, profile, doc_id, machine, now)
    clean_reason = " ".join((reason or "").split())[:200]
    if clean_reason:
        scrub = Scrubber.from_identities(root / "private" / "identities.json")
        left = scrub.survivors(clean_reason, free_text=True)
        if left:
            raise UserError(f"an identifier is in the rejection reason ({', '.join(left)}); remove it, then reject")
    reading = rec["reading"]
    raw_lk = reading.get("lab_key")
    lk = normalize.analyte_key(raw_lk) if raw_lk else trust.lab_key(rec)
    event = {
        "id": f"ev-{secrets.token_hex(8)}",
        "ts": now,
        "kind": trust.ROW_REJECTED,
        "doc_id": doc_id,
        "table": table,
        "row_key": row_key,
        "lab_key": lk,
        "model": str(reading.get("model") or ""),
    }
    if clean_reason:
        event["reason"] = clean_reason
    append_event(root, profile, machine, event)
    return event


def _stops(root: Path) -> list[tuple[str, dict]]:
    """(profile, event) for each "Wrong value" that stopped a lab and model and that the owner hasn't lifted."""
    from diagnoser import events, trust

    eroot = root / "events"
    if not eroot.is_dir():
        return []
    evs = [
        (d.name, ev) for d in sorted(eroot.iterdir()) if d.is_dir() and re.fullmatch(PROFILE, d.name)
        for _who, ev in events.read(root, (trust.ROW_REJECTED, trust.LAB_ALLOWED), d.name)
    ]
    allowed = trust.lifted(ev for _profile, ev in evs)
    return [(profile, ev) for profile, ev in evs if trust.still_stops(ev, allowed)]


def stopped_labs(root: Path) -> list[dict]:
    """The labs and models a "Wrong value" stopped, the latest first: the lab as its document prints it, the model, the
    ids that stopped it (what `allow_again` takes), the last one's time, and the documents that still wait for a check."""
    from diagnoser import trust

    found: dict[tuple[str, str], dict] = {}
    for profile, ev in _stops(root):
        pair = trust.stopped_pair(ev)
        lab, model = pair
        item = found.setdefault(pair, {"lab": lab, "model": model, "ids": [], "ts": "", "waiting": []})
        item["ids"].append(str(ev.get("id")))
        item["ts"] = max(item["ts"], str(ev.get("ts") or ""))
        doc_id = str(ev.get("doc_id"))
        try:
            rec = _read_verified(verified_path(root, profile, doc_id), doc_id)
        except UserError:
            continue
        if trust.lab_key(rec) == lab:  # the key is lower case with the punctuation gone
            item["lab"] = str(rec.get("facility") or next((r["vendor"] for r in rec.get("lab_results") or [] if r.get("vendor")), lab)).strip()
        if trust.is_auto_read_doc(rec) and (profile, doc_id) not in item["waiting"]:
            item["waiting"].append((profile, doc_id))
    return sorted(found.values(), key=lambda i: i["ts"], reverse=True)


def allow_again(root: Path, ids: Iterable[str], machine: str, *, now: str | None = None) -> str:
    """Let a stopped lab and model be read automatically again, by lifting the "Wrong value" events the owner was shown.

    Returns the message key: `lab_allowed`; `lab_still_stopped` when one found since then, so not among `ids`, still stops
    the lab; or `lab_not_stopped` when none of `ids` stops anything any more."""
    from diagnoser import trust

    asked = set(ids)
    lifts: dict[tuple[str, str, str], list[str]] = {}
    for profile, ev in _stops(root):
        if isinstance(ev.get("id"), str) and ev["id"] in asked:
            lifts.setdefault((profile, *trust.stopped_pair(ev)), []).append(ev["id"])
    for (profile, lab, model), named in lifts.items():
        append_event(root, profile, machine, {
            "id": f"ev-{secrets.token_hex(8)}", "ts": now or _now(), "kind": trust.LAB_ALLOWED,
            "lab_key": lab, "model": model, "lifts": named,
        })
    if not lifts:
        return "lab_not_stopped"
    stopped = {trust.stopped_pair(ev) for _profile, ev in _stops(root)}
    return "lab_still_stopped" if any((lab, model) in stopped for _profile, lab, model in lifts) else "lab_allowed"
