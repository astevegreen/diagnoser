"""What an AI would be shown of a verified paper, for the person to look at, and what is kept from it.

Split from review.py, which re-exports those that something uses."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from diagnoser import ideas, measurements
from diagnoser.errors import UserError
from diagnoser.inventory import Inventory
from diagnoser.layout import DOC_ID, PROFILE
from diagnoser.review_files import is_reopened_current, _read_verified, verified_path
from diagnoser.review_trust import paper_checked
from diagnoser.review_words import OTHER_TABLES
from diagnoser.scrub import MASK, Scrubber


def _project_verified_for_ai(
    rec: dict, profile: str, doc_id: str, drops: dict[str, set[int]], inv_entry, scrubber: Scrubber
) -> dict:
    from diagnoser import query, rowdrop

    clean_rec, withheld = rowdrop.without(rec, drops), measurements.withheld_tables(rec)
    doc_meta = {
        "doc_id": doc_id,
        "profile": profile,
        "status": "verified",
        "root_token": inv_entry.root if inv_entry else None,
        "page_kinds": json.dumps(inv_entry.page_kinds) if inv_entry and inv_entry.page_kinds else None,
    }
    out: dict = {}
    kept = {"ideas": len(clean_rec.get("ideas") or [])}
    if clean_rec.get("authored_by") == ideas.AI:
        kept["notes"] = len(clean_rec.get("notes") or [])
    for col in (*query.READABLE["documents"], "profile"):
        if col == "profile_id":
            continue
        val = doc_meta[col] if col in doc_meta else clean_rec.get(col)
        if val is not None:
            out[col] = query._value(val, scrubber)
    for table in query.DOC_TABLES:
        json_table = "med_mentions" if table == "record_med_mentions" else table
        items = clean_rec.get(json_table) or []
        if not items or table in withheld or kept.get(table):
            continue
        tcols = [c for c in query.READABLE[table] if c not in ("doc_id", "profile_id")]
        projected = []
        for item in items:
            if not isinstance(item, dict):
                continue
            row_src = dict(item)
            if table == "follow_ups" and "status" not in row_src:
                row_src["status"] = "open"
            if table == "record_med_mentions" and clean_rec.get("doc_date") is not None:
                row_src["doc_date"] = clean_rec.get("doc_date")
            row_out = {c: query._value(row_src[c], scrubber) for c in tcols if row_src.get(c) is not None}
            if row_out:
                projected.append(row_out)
        if projected:
            out[table] = projected
    return out | {query.NOT_SHOWN[t]: n for t, n in kept.items() if n}


def ai_preview(data_root: Path, cache_db: Path, profile: str, doc_id: str) -> dict:
    """Return the exact AI-visible JSON projection and hidden-field summary for a verified document."""
    from diagnoser import agent_scrub, query, rowdrop, trends

    if not (re.fullmatch(PROFILE, profile or "") and re.fullmatch(DOC_ID, doc_id or "")):
        raise FileNotFoundError(f"verified document {doc_id} not found")
    vpath = verified_path(data_root, profile, doc_id)
    if not vpath.is_file():
        raise FileNotFoundError(f"verified document {doc_id} not found")
    rec = _read_verified(vpath, doc_id)
    scrubber = agent_scrub.for_agents(data_root)
    drops = rowdrop.dropped(data_root, profile, doc_id)
    inv_entry = Inventory.load_or_empty(data_root / "private" / "inventory.json").entries.get(doc_id)

    doc: dict | None = None
    from_cache = False
    cache_stale = False
    if cache_db.exists():
        try:
            conn = trends.open_cache(cache_db)
            if conn is not None:
                conn.row_factory = None
                try:
                    row = conn.execute(
                        "SELECT d.profile_id, d.status, d.revision FROM documents d JOIN profiles p USING (profile_id) "
                        "WHERE d.doc_id = ? AND p.token = ?",
                        (doc_id, profile),
                    ).fetchone()
                    if row is not None and row[1] == "verified" and row[2] == rec.get("revision", 1):
                        cached_drops = rowdrop.from_cache(conn, {doc_id: rec}).get((row[0], doc_id), {})
                        if cached_drops == drops:
                            doc = query.document(cache_db, doc_id, scrubber)
                            from_cache = True
                        else:
                            cache_stale = True
                    else:
                        cache_stale = True
                finally:
                    conn.close()
        except (sqlite3.DatabaseError, UserError):
            doc = None
            cache_stale = True

    if doc is None:
        doc = _project_verified_for_ai(rec, profile, doc_id, drops, inv_entry, scrubber)

    json_text = query.dump_document(doc)
    dropped_count = sum(len(s) for s in drops.values())
    hidden_fields = [
        {
            "name": "facility",
            "label": "Facility",
            "present": bool(rec.get("facility")),
            "detail": "Present on record, hidden from AI" if rec.get("facility") else "Not present on record",
        },
        {
            "name": "clinician",
            "label": "Clinician",
            "present": bool(rec.get("clinician")),
            "detail": "Present on record, hidden from AI" if rec.get("clinician") else "Not present on record",
        },
        {
            "name": "sha256",
            "label": "File hash (sha256)",
            "present": bool(inv_entry and inv_entry.sha256),
            "detail": "Stored in inventory/cache, hidden from AI" if (inv_entry and inv_entry.sha256) else "Not present",
        },
        {
            "name": "raw_path",
            "label": "Raw file path & filename",
            "present": bool(inv_entry and inv_entry.path),
            "detail": "Kept only in private inventory, never sent to AI" if (inv_entry and inv_entry.path) else "Not present",
        },
        {
            "name": "dropped_rows",
            "label": "Dropped rows",
            "present": dropped_count > 0,
            "detail": f"{dropped_count} row(s) excluded from AI view" if dropped_count else "0 dropped rows",
        },
        {
            "name": "follow_up_reason",
            "label": "Follow-up closure reasons",
            "present": any(isinstance(f, dict) and f.get("reason") for f in rec.get("follow_ups", [])),
            "detail": "Excluded from AI-readable follow_ups columns",
        },
    ]
    if n := doc.get(query.NOT_SHOWN["ideas"]):
        hidden_fields.append({"name": "ideas", "label": OTHER_TABLES["ideas"][1], "present": True,
                              "detail": f"{n} kept from AI, which sees only how many: nobody has established them"})
    if n := doc.get(query.NOT_SHOWN["notes"]):
        hidden_fields.append({"name": "notes", "label": "The text", "present": True,
                              "detail": "Kept from AI: an AI wrote it, so its guesses and the facts aren't told apart there"})
    held = measurements.withheld_tables(rec)
    for table in (t for t in measurements.WITHHELD_TABLES if t in held):
        said = "a pregnancy scan's" if table == "measurements" else "asked or taken around a pregnancy"
        hidden_fields.append({
            "name": table, "label": OTHER_TABLES[table][1], "present": True,
            "detail": f"Kept from AI, all of this document's: they read as {said}, and their date would date the pregnancy",
        })
    return {
        "profile": profile,
        "doc_id": doc_id,
        "doc": doc,
        "json_text": json_text,
        "checked": paper_checked(rec),
        "doc_date": rec.get("doc_date"),
        "doc_type": rec.get("doc_type"),
        "from_cache": from_cache,
        "cache_stale": cache_stale,
        "reopened": is_reopened_current(data_root, profile, doc_id),
        "redacted_count": json_text.count(MASK),
        "hidden_fields": hidden_fields,
    }
