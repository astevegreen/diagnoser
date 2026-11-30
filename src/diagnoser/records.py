"""The §5.1 record tables, and loading a verified document's records into them.

A verified document is `verified/<profile>/<doc_id>.json`: the document's own
fields at the top level, and one list per record table (`lab_results`,
`conditions`, `allergies`, `imaging_studies`, `notes`, `follow_ups`,
`med_mentions`). Each
item holds that table's columns, less the ones the loader fills in itself
(`id`, `doc_id`, `profile_id`; for `med_mentions`, which loads into
`record_med_mentions`, also the document's `doc_date`). An unknown key is an error, so a typo in an
extractor or an importer can't drop a field silently. Errors name only the
doc_id, the table and the key, never a value.

Row ids follow the order of documents (by doc_id) and of items within each
document, so the same files always give the same ids (PLAN §4.4).
"""

from __future__ import annotations

import sqlite3

from diagnoser.errors import UserError

# table -> the columns a verified JSON item may carry, in table order.
RECORD_COLUMNS: dict[str, tuple[str, ...]] = {
    "lab_results": (
        "page", "collected_at", "vendor", "specimen", "fasting", "analyte_raw", "loinc", "comparator",
        "value_raw", "value_num", "value_text", "unit_raw", "value_std", "unit_std",
        "ref_low", "ref_high", "ref_low_std", "ref_high_std", "ref_text", "flag", "duplicate_of",
    ),
    "conditions": ("label", "icd10", "status", "onset", "page"),
    "allergies": ("substance", "rxcui", "reaction", "severity", "basis", "page"),
    "imaging_studies": ("page", "modality", "region", "impression", "incidental"),
    "notes": ("page", "section", "text"),
    "follow_ups": ("page", "text", "due_by", "status", "closed_by_doc", "reason"),
    "med_mentions": ("page", "name_raw", "rxcui", "dose_raw", "sig_raw", "context"),
}
# A JSON list whose table has another name; its table is created with the regimen tables (regimen.py).
TABLE_NAMES = {"med_mentions": "record_med_mentions"}
MED_CONTEXTS = ("med_list", "started", "stopped", "prescribed", "allergy")
# Tables keyed to a profile as well as a document (a condition or an allergy outlives the document).
PROFILE_TABLES = ("conditions", "allergies")

# The document fields a verified JSON may carry beside the record lists.
DOCUMENT_KEYS = (
    "doc_id", "source_kind", "doc_type", "doc_date", "facility", "clinician", "pages", "quality",
    "revision", "machine", "extractor_version", "verified_at",
)

SCHEMA = """
CREATE TABLE lab_results (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    page INTEGER,
    collected_at TEXT,
    vendor TEXT,
    specimen TEXT,
    fasting INTEGER,
    analyte_raw TEXT NOT NULL,
    loinc TEXT,
    comparator TEXT,
    value_raw TEXT,
    value_num REAL,
    value_text TEXT,
    unit_raw TEXT,
    value_std REAL,
    unit_std TEXT,
    ref_low REAL,
    ref_high REAL,
    ref_low_std REAL,
    ref_high_std REAL,
    ref_text TEXT,
    flag TEXT,
    duplicate_of INTEGER REFERENCES lab_results(id)
);
CREATE TABLE conditions (
    id INTEGER PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    label TEXT NOT NULL,
    icd10 TEXT,
    status TEXT,
    onset TEXT,
    doc_id TEXT REFERENCES documents(doc_id),
    page INTEGER
);
CREATE TABLE allergies (
    id INTEGER PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    substance TEXT NOT NULL,
    rxcui TEXT,
    reaction TEXT,
    severity TEXT,
    basis TEXT CHECK (basis IN ('test', 'clinician', 'self')),
    doc_id TEXT REFERENCES documents(doc_id),
    page INTEGER
);
CREATE TABLE imaging_studies (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    page INTEGER,
    modality TEXT,
    region TEXT,
    impression TEXT,
    incidental TEXT
);
CREATE TABLE notes (
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    page INTEGER,
    section TEXT,
    text TEXT NOT NULL
);
CREATE TABLE follow_ups (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    page INTEGER,
    text TEXT NOT NULL,
    due_by TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'dismissed')),
    closed_by_doc TEXT,
    reason TEXT
);
"""

_DEFAULTS = {"follow_ups": {"status": "open"}}
QUALITY = ("good", "poor")
_ENUMS = {
    "allergies": {"basis": ("test", "clinician", "self")},
    "follow_ups": {"status": ("open", "closed", "dismissed")},
    "med_mentions": {"context": MED_CONTEXTS},
}
_REQUIRED = {
    "lab_results": "analyte_raw", "conditions": "label", "allergies": "substance", "notes": "text", "follow_ups": "text",
    "med_mentions": "name_raw",
}


def check_document(doc_id: str, v: dict) -> None:
    """Refuse a verified JSON with a key the schema doesn't know, or an item missing its required field."""
    if not isinstance(v, dict):
        raise UserError(f"verified document {doc_id} isn't a JSON object")
    for key in v:
        if key not in DOCUMENT_KEYS and key not in RECORD_COLUMNS:
            raise UserError(f"verified document {doc_id} has an unknown key `{key}`")
        if key in DOCUMENT_KEYS and isinstance(v[key], (dict, list)):
            raise UserError(f"verified document {doc_id}: `{key}` holds a nested value")
    if v.get("quality") not in (None, *QUALITY):
        raise UserError(f"verified document {doc_id}: `quality` isn't one of {', '.join(QUALITY)}")
    if v.get("doc_id") not in (None, doc_id):
        raise UserError(f"verified document {doc_id} names a different doc_id inside")
    for table, cols in RECORD_COLUMNS.items():
        items = v.get(table, [])
        if not isinstance(items, list):
            raise UserError(f"verified document {doc_id}: `{table}` isn't a list")
        for n, item in enumerate(items, 1):
            if not isinstance(item, dict):
                raise UserError(f"verified document {doc_id}: {table} item {n} isn't an object")
            for key in item:
                if key not in cols:
                    raise UserError(f"verified document {doc_id}: {table} item {n} has an unknown key `{key}`")
                if isinstance(item[key], (dict, list)):
                    raise UserError(f"verified document {doc_id}: {table} item {n} `{key}` holds a nested value")
            for key, allowed in _ENUMS.get(table, {}).items():
                if item.get(key) not in (None, *allowed):
                    raise UserError(f"verified document {doc_id}: {table} item {n} `{key}` isn't one of {', '.join(allowed)}")
            need = _REQUIRED.get(table)
            if need and item.get(need) in (None, ""):
                raise UserError(f"verified document {doc_id}: {table} item {n} has no `{need}`")


def load_records(conn: sqlite3.Connection, doc_id: str, profile_id: int | None, v: dict) -> dict[str, int]:
    """Insert one checked verified document's records. Returns the row count per table."""
    counts = {}
    for table, cols in RECORD_COLUMNS.items():
        items = v.get(table, [])
        lead = ("doc_id", "profile_id") if table in PROFILE_TABLES else ("doc_id",)
        lead_values = [doc_id, profile_id][: len(lead)]
        if table in TABLE_NAMES:
            lead, lead_values = ("doc_id", "doc_date"), [doc_id, v.get("doc_date")]
        names = (*lead, *cols)
        sql = f"INSERT INTO {TABLE_NAMES.get(table, table)} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})"
        for item in items:
            item = _DEFAULTS.get(table, {}) | {k: x for k, x in item.items() if x is not None}
            row = lead_values + [_cell(item.get(c)) for c in cols]
            conn.execute(sql, row)
        counts[table] = len(items)
    return counts


def _cell(value):
    return int(value) if isinstance(value, bool) else value
