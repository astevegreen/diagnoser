"""How a page names a document: its type and date, with the id after it in small print.

A bare id (`doc_1a2b...`) says nothing to the owner. `label` turns a document's type and date into
"lab report, 2025-03-03" (what is known when one is missing; "document" when neither is), the day
printed the way every page prints one (`dates.local_day`). The file name and path never come into it:
nothing here reads them. `lookup` reads the types and dates of a profile's documents from the cache,
for a page whose rows carry only an id (the template macro `doc_ref` in `_doc.html` prints the pair).
"""

from __future__ import annotations

import sqlite3

from diagnoser.dates import local_day


def label(doc_type, doc_date) -> str:
    """"lab report, 2025-03-03"; "lab report" or "2025-03-03" when one is unknown; "document" when both are."""
    kind = str(doc_type or "").replace("_", " ").strip()
    day = local_day(doc_date).strip() if doc_date else ""
    return ", ".join(p for p in (kind, day) if p) or "document"


def lookup(conn: sqlite3.Connection | None, profile: str) -> dict[str, dict]:
    """`{doc_id: {"doc_type", "doc_date"}}` for the profile's documents; empty without a cache."""
    if conn is None or not profile:
        return {}
    rows = conn.execute(
        "SELECT d.doc_id, d.doc_type, d.doc_date FROM documents d JOIN profiles p USING (profile_id) WHERE p.token = ?",
        (profile,),
    ).fetchall()
    return {r["doc_id"]: {"doc_type": r["doc_type"], "doc_date": r["doc_date"]} for r in rows}
