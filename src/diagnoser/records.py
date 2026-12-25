"""The §5.1 record tables, and loading a verified document's records into them.

A verified document is `verified/<profile>/<doc_id>.json`: the document's own
fields at the top level, and one list per record table (`lab_results`,
`conditions`, `allergies`, `imaging_studies`, `notes`, `follow_ups`,
`med_mentions`, `measurements`, `immunizations`, `procedures`,
`family_history`, `questionnaires`, `cultures`, `susceptibilities`, `ideas`,
`symptoms`). Each item holds that table's columns, less the ones the loader fills in itself
(`id`, `doc_id`, `profile_id`; for `med_mentions`, which loads into
`record_med_mentions`, also the document's `doc_date`). An unknown key is an error, so a typo in an
extractor or an importer can't drop a field silently. Errors name only the
doc_id, the table and the key, never a value.

Row ids follow the order of documents (by doc_id) and of items within each
document, so the same files always give the same ids (PLAN §4.4). The rows of a
document agents may not see (`measurements.withheld`, for the tables in
`WITHHELD_TABLES`) are numbered after every other document's, so the ids an
agent reads have no gap that would say one exists; `rebuild` loads them last
(`load_withheld`).
"""

from __future__ import annotations

import re
import sqlite3

from diagnoser import date_order, family, ideas, measurements, versioning
from diagnoser.errors import UserError
from diagnoser.pages import DIGITAL, LINE_KINDS, SCAN, SCAN_TEXT, TABULAR, TEXT
from diagnoser.regimen import CONTEXTS

# Documents whose rows cite a page; `blank` has no rows to cite.
PAGED_KINDS = (DIGITAL, SCAN, SCAN_TEXT, "mixed")
# Who wrote a document (PLAN §6.4, §6.6): a clinic or lab, the owner, or an AI chat the owner had.
AUTHORS = ("provider", "self", "ai")
AUTHORED_KINDS = (TEXT, *PAGED_KINDS)  # the kinds that have an author; a table or a FHIR file is a clinic's record

# table -> the columns a verified JSON item may carry, in table order.
RECORD_COLUMNS: dict[str, tuple[str, ...]] = {
    "lab_results": (
        "page", "line", "line_end", "collected_at", "vendor", "specimen", "fasting", "analyte_raw", "loinc", "comparator",
        "value_raw", "value_num", "value_text", "unit_raw", "value_std", "unit_std",
        "ref_low", "ref_high", "ref_low_std", "ref_high_std", "ref_text", "flag", "duplicate_of",
    ),
    "conditions": ("label", "icd10", "status", "onset", "page", "line", "line_end"),
    "allergies": ("substance", "rxcui", "reaction", "severity", "basis", "certainty", "page", "line", "line_end"),
    "imaging_studies": ("page", "line", "line_end", "modality", "region", "impression", "incidental"),
    "notes": ("page", "line", "line_end", "section", "text"),
    "follow_ups": ("page", "line", "line_end", "text", "due_by", "status", "closed_by_doc", "reason"),
    "med_mentions": ("page", "line", "line_end", "name_raw", "rxcui", "dose_raw", "sig_raw", "context"),
    "measurements": (
        "page", "line", "line_end", "kind", "name", "section", "site", "method", "measured_at", "comparator",
        "value_raw", "value_num", "value_text", "unit_raw", "ref_low", "ref_high", "ref_text", "flag",
        "setting", "position",
    ),
    "immunizations": (
        "page", "line", "line_end", "vaccine", "cvx", "given_at", "dose", "manufacturer", "site", "given_where", "status",
    ),
    "procedures": (
        "page", "line", "line_end", "name", "code", "code_system", "done_at", "site", "side", "findings", "outcome", "status",
        "specimen", "diagnosis", "grade", "margin",
    ),
    "family_history": ("page", "line", "line_end", "relation", "condition", "status", "onset_age", "death_age", "detail"),
    "questionnaires": ("page", "line", "line_end", "instrument", "subscale", "answered_at", "score_raw", "score_num", "score_max", "severity"),
    "cultures": ("page", "line", "line_end", "test", "specimen", "collected_at", "organism", "isolate", "result", "growth"),
    "susceptibilities": (
        "page", "line", "line_end", "organism", "isolate", "specimen", "collected_at", "antibiotic", "comparator", "value_raw", "value_num",
        "unit_raw", "result", "method",
    ),
    "ideas": ("kind", "label", "raised_by", "ruled_out_by", "detail", "page", "line", "line_end"),
    "symptoms": (
        "title", "body_site", "onset", "ended", "course", "triggers", "relief", "treatment_tried", "status", "detail",
        "page", "line", "line_end",
    ),
}
# Tables with a `withheld` column: their rows can be a pregnancy's, which no agent sees (`measurements.withheld`).
WITHHELD_TABLES = measurements.WITHHELD_TABLES
# A JSON list whose table has another name; its table is created with the regimen tables (regimen.py).
TABLE_NAMES = {"med_mentions": "record_med_mentions"}
# Tables keyed to a profile as well as a document (a condition, an allergy, an idea or a symptom outlives the document).
PROFILE_TABLES = ("conditions", "allergies", "ideas", "symptoms")
# A vaccination or a procedure always says whether it happened, and only one that did carries a date. Their dates keep the
# precision printed: YYYY-MM-DD, YYYY-MM or YYYY.
GIVEN, DONE = "given", "done"
IMMUNIZATION_STATUSES = (GIVEN, "not_given")
PROCEDURE_STATUSES = (DONE, "planned", "not_done")
# table -> (its date, the one status that may carry it)
HAPPENED = {"immunizations": ("given_at", GIVEN), "procedures": ("done_at", DONE)}

# The document fields a verified JSON may carry beside the record lists.
DOCUMENT_KEYS = (
    "doc_id", "source_kind", "doc_type", "doc_date", "facility", "clinician", "pages", "lines", "mapping", "authored_by",
    "quality", "revision", "machine", "extractor_version", "verified_at", "reading", "not_checked", "answered",
    "date_order", "date_order_basis",
)

SCHEMA = """
CREATE TABLE lab_results (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    collected_at TEXT,
    vendor TEXT,
    specimen TEXT,
    fasting INTEGER,
    analyte_raw TEXT NOT NULL,
    loinc TEXT,
    loinc_source TEXT,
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
    trust TEXT NOT NULL DEFAULT 'confirmed' CHECK (trust IN ('confirmed', 'imported', 'auto_read', 'not_checked')),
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
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line))
);
CREATE TABLE allergies (
    id INTEGER PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    substance TEXT NOT NULL,
    rxcui TEXT,
    reaction TEXT,
    severity TEXT,
    basis TEXT CHECK (basis IN ('test', 'clinician', 'self')),
    certainty TEXT CHECK (certainty = 'suspected'),
    doc_id TEXT REFERENCES documents(doc_id),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line))
);
CREATE TABLE imaging_studies (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    modality TEXT,
    region TEXT,
    impression TEXT,
    incidental TEXT
);
CREATE TABLE notes (
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    section TEXT,
    text TEXT NOT NULL
);
CREATE TABLE follow_ups (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    text TEXT NOT NULL,
    due_by TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'dismissed')),
    closed_by_doc TEXT,
    reason TEXT
);
-- Measured values that aren't lab results (measurements.py): body scans, bone density, gut microbiome, sizes on an
-- image, vital signs, the numbers of heart, lung, sleep, nerve, hearing, eye, EEG, allergy skin, bladder, gut and balance tests. `withheld` marks the rows of a document whose measurements stay out of every agent's view.
CREATE TABLE measurements (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    withheld INTEGER NOT NULL CHECK (withheld IN (0, 1)),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    kind TEXT NOT NULL CHECK (kind IN ('body_composition', 'bone_density', 'microbiome', 'imaging', 'vital_sign', 'heart_test',
        'lung_test', 'sleep_test', 'nerve_test', 'hearing_test', 'eye_test', 'eeg_test', 'allergy_skin_test', 'bladder_test', 'gut_test',
        'balance_test', 'other')),
    name TEXT NOT NULL,
    section TEXT,
    site TEXT,
    method TEXT,
    measured_at TEXT,
    comparator TEXT,
    value_raw TEXT,
    value_num REAL,
    value_text TEXT,
    unit_raw TEXT,
    ref_low REAL,
    ref_high REAL,
    ref_text TEXT,
    flag TEXT,
    trust TEXT NOT NULL DEFAULT 'confirmed' CHECK (trust IN ('confirmed', 'imported', 'auto_read', 'not_checked')),
    setting TEXT CHECK (setting IN ('clinic', 'home')),
    position TEXT
);
CREATE TABLE immunizations (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    vaccine TEXT NOT NULL,
    cvx TEXT,
    given_at TEXT,
    dose TEXT,
    manufacturer TEXT,
    site TEXT,
    given_where TEXT,
    status TEXT NOT NULL CHECK (status IN ('given', 'not_given')),
    CHECK (given_at IS NULL OR status = 'given')
);
CREATE TABLE procedures (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    name TEXT NOT NULL,
    code TEXT,
    code_system TEXT,
    done_at TEXT,
    site TEXT,
    side TEXT,
    findings TEXT,
    outcome TEXT,
    status TEXT NOT NULL CHECK (status IN ('done', 'planned', 'not_done')),
    specimen TEXT,
    diagnosis TEXT,
    grade TEXT,
    margin TEXT,
    CHECK (done_at IS NULL OR status = 'done')
);
-- A relative's illness, never the patient's own (family.py). `relation` holds relation words only, never a name; `absent`
-- says the relative, or the family, doesn't have it; an age is an age, never a date.
CREATE TABLE family_history (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    relation TEXT NOT NULL,
    condition TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('present', 'absent')),
    onset_age TEXT,
    death_age TEXT,
    detail TEXT
);
-- A printed score of a questionnaire (questionnaires.py). The answer to a single question is never stored. `score_max`
-- and `severity` only as printed: neither is worked out.
CREATE TABLE questionnaires (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    withheld INTEGER NOT NULL CHECK (withheld IN (0, 1)),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    instrument TEXT NOT NULL,
    subscale TEXT,
    answered_at TEXT,
    score_raw TEXT NOT NULL,
    score_num REAL,
    score_max TEXT,
    severity TEXT
);
-- What a culture grew, a row per organism, or its words when it names none (cultures.py).
CREATE TABLE cultures (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    withheld INTEGER NOT NULL CHECK (withheld IN (0, 1)),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    test TEXT,
    specimen TEXT,
    collected_at TEXT,
    organism TEXT,
    isolate TEXT,
    result TEXT,
    growth TEXT,
    CHECK (organism IS NOT NULL OR result IS NOT NULL)
);
-- One antibiotic against one organism, which the row names itself: no row depends on another's place or id.
CREATE TABLE susceptibilities (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    withheld INTEGER NOT NULL CHECK (withheld IN (0, 1)),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    organism TEXT NOT NULL,
    isolate TEXT,
    specimen TEXT,
    collected_at TEXT,
    antibiotic TEXT NOT NULL,
    comparator TEXT,
    value_raw TEXT,
    value_num REAL,
    unit_raw TEXT,
    result TEXT,
    method TEXT,
    CHECK (value_raw IS NOT NULL OR result IS NOT NULL)
);
-- What somebody thinks the person may have, or should have tested or try, and who raised it (ideas.py). Never a fact:
-- no agent and no brief reads this table.
CREATE TABLE ideas (
    id INTEGER PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    kind TEXT NOT NULL CHECK (kind IN ('cause', 'test', 'treatment', 'allergy')),
    label TEXT NOT NULL,
    raised_by TEXT NOT NULL CHECK (raised_by IN ('clinician', 'self', 'ai', 'web', 'other_person')),
    ruled_out_by TEXT CHECK (ruled_out_by IN ('clinician', 'self', 'ai', 'web', 'other_person')),
    detail TEXT,
    doc_id TEXT REFERENCES documents(doc_id),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line))
);
-- What the person feels or notices, one row a document (ideas.py). `onset` and `ended` as written.
CREATE TABLE symptoms (
    id INTEGER PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    title TEXT NOT NULL,
    body_site TEXT,
    onset TEXT,
    ended TEXT,
    course TEXT,
    triggers TEXT,
    relief TEXT,
    treatment_tried TEXT,
    status TEXT NOT NULL CHECK (status IN ('active', 'resolved', 'unknown')),
    detail TEXT,
    doc_id TEXT REFERENCES documents(doc_id),
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line))
);
"""

_DEFAULTS = {"follow_ups": {"status": "open"}, "measurements": {"kind": "other"}}
QUALITY = ("good", "poor")
_ENUMS = {
    "allergies": {"basis": ("test", "clinician", "self"), "certainty": (ideas.SUSPECTED,)},
    "follow_ups": {"status": ("open", "closed", "dismissed")},
    "med_mentions": {"context": CONTEXTS},
    "measurements": {"kind": measurements.KINDS, "setting": measurements.SETTINGS},
    "immunizations": {"status": IMMUNIZATION_STATUSES},
    "procedures": {"status": PROCEDURE_STATUSES},
    "family_history": {"status": family.STATUSES},
    "ideas": {"kind": ideas.KINDS, "raised_by": ideas.PEOPLE, "ruled_out_by": ideas.PEOPLE},
    "symptoms": {"status": ideas.SYMPTOM_STATUSES},
}
_REQUIRED = {
    "lab_results": "analyte_raw", "conditions": "label", "allergies": "substance", "notes": "text", "follow_ups": "text",
    "med_mentions": "name_raw", "measurements": "name", "immunizations": "vaccine", "procedures": "name",
    "family_history": "condition", "questionnaires": "instrument", "susceptibilities": "antibiotic",
    "ideas": "label", "symptoms": "title",
}
_ALSO_REQUIRED = {"ideas": ("kind", "raised_by"), "symptoms": ("status",)}


def check_document(doc_id: str, v: dict, known: dict | None = None) -> None:
    """Refuse a verified JSON with a key the schema doesn't know, or an item missing its required field.

    `known` holds what the inventory says of the document (`source_kind`, `lines`); the JSON's own values win."""
    if not isinstance(v, dict):
        raise UserError(f"verified document {doc_id} isn't a JSON object")
    for key in v:
        if key not in DOCUMENT_KEYS and key not in RECORD_COLUMNS:
            raise UserError(versioning.unknown_key_message(f"verified document {doc_id}", key))
        if key == "reading":
            from diagnoser import trust

            trust.check_reading_block(doc_id, v[key])
        elif key in ("not_checked", "answered"):
            from diagnoser import trust

            trust.check_row_list(doc_id, v, key)
        elif key in DOCUMENT_KEYS and isinstance(v[key], (dict, list)):
            raise UserError(f"verified document {doc_id}: `{key}` holds a nested value")
    if v.get("quality") not in (None, *QUALITY):
        raise UserError(f"verified document {doc_id}: `quality` isn't one of {', '.join(QUALITY)}")
    for key, allowed in (("date_order", date_order.ORDERS), ("date_order_basis", date_order.BASES)):
        if v.get(key) not in (None, *allowed):
            raise UserError(f"verified document {doc_id}: `{key}` isn't one of {', '.join(allowed)}")
    if v.get("doc_id") not in (None, doc_id):
        raise UserError(f"verified document {doc_id} names a different doc_id inside")
    known = known or {}
    kind = v.get("source_kind") or known.get("source_kind")
    lines = v["lines"] if v.get("lines") is not None else known.get("lines")
    if v.get("lines") is not None and (not _count(v["lines"], 0) or kind in PAGED_KINDS or kind == "fhir"):
        raise UserError(f"verified document {doc_id}: `lines` is for a text or tabular document and is a whole number of 0 or more")
    if v.get("authored_by") is not None and (kind not in AUTHORED_KINDS or v["authored_by"] not in AUTHORS):
        raise UserError(f"verified document {doc_id}: `authored_by` is for a text or paged document and is one of {', '.join(AUTHORS)}")
    if v.get("mapping") is not None and (kind != TABULAR or not isinstance(v["mapping"], str) or not v["mapping"]):
        raise UserError(f"verified document {doc_id}: `mapping` is for a tabular document and names its mapping")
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
            for key in _ALSO_REQUIRED.get(table, ()):
                if item.get(key) in (None, ""):
                    raise UserError(f"verified document {doc_id}: {table} item {n} has no `{key}`")
            if table in HAPPENED:
                day, happened = HAPPENED[table]
                if item.get("status") in (None, ""):
                    raise UserError(f"verified document {doc_id}: {table} item {n} has no `status`")
                if item["status"] != happened and item.get(day) not in (None, ""):
                    raise UserError(f"verified document {doc_id}: {table} item {n} has a `{day}` but its status isn't `{happened}`")
            if table == "family_history":
                _check_relative(doc_id, n, item)
            _check_said(doc_id, table, n, item)
            _check_place(doc_id, kind, lines, f"{table} item {n}", item)


def _check_relative(doc_id: str, n: int, item: dict) -> None:
    """A relative is kept by relation alone: no other word beside it, and no date where an age belongs."""
    at = f"verified document {doc_id}: family_history item {n}"
    for key in ("relation", "status"):
        if item.get(key) in (None, ""):
            raise UserError(f"{at} has no `{key}`")
    if family.relation(str(item["relation"])) != item["relation"]:
        raise UserError(f"{at} `relation` holds something besides a relation")
    for key in family.AGES:
        if item.get(key) not in (None, "") and family.age(str(item[key])) != item[key]:
            raise UserError(f"{at} `{key}` isn't an age")
    for key in ("condition", "detail"):
        if item.get(key) and family.undated(str(item[key])) != item[key]:
            raise UserError(f"{at} `{key}` holds a date or a year")


def _check_said(doc_id: str, table: str, n: int, item: dict) -> None:
    """A questionnaire row holds a score, a culture an organism or a result, a susceptibility its organism and what was found."""
    at = f"verified document {doc_id}: {table} item {n}"
    if table == "questionnaires":
        if item.get("score_raw") in (None, ""):
            raise UserError(f"{at} has no `score_raw`")
        if item.get("score_max") not in (None, "") and not re.fullmatch(r"\d+(?:[.,]\d+)?", str(item["score_max"])):
            raise UserError(f"{at} `score_max` isn't a number as printed")
    if table == "susceptibilities" and item.get("organism") in (None, ""):
        raise UserError(f"{at} has no `organism`")
    either = {"cultures": ("organism", "result"), "susceptibilities": ("value_raw", "result")}.get(table)
    if either and all(item.get(k) in (None, "") for k in either):
        raise UserError(f"{at} has no `{either[0]}` and no `{either[1]}`")


def _count(value, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _check_place(doc_id: str, kind, lines, at: str, item: dict) -> None:
    """A row's place (PLAN §5.1): a text or tabular document's rows cite lines and no page, a PDF's rows a page and
    no line, FHIR rows no line; `line_end` comes only with `line` and never below it, nor past the document's lines."""
    page, line, end = item.get("page"), item.get("line"), item.get("line_end")
    for key, value in (("page", page), ("line", line), ("line_end", end)):
        if value is not None and not _count(value, 1):
            raise UserError(f"verified document {doc_id}: {at} `{key}` isn't a whole number of 1 or more")
    if end is not None and (line is None or end < line):
        raise UserError(f"verified document {doc_id}: {at} has a `line_end` without a `line` or below it")
    if kind in LINE_KINDS and page is not None:
        raise UserError(f"verified document {doc_id}: {at} cites a page in a {kind} document, which has lines")
    if kind in PAGED_KINDS and line is not None:
        raise UserError(f"verified document {doc_id}: {at} cites a line in a {kind} document, which has pages")
    if kind == "fhir" and line is not None:  # FHIR rows cite neither; a page is still accepted, as it was before lines
        raise UserError(f"verified document {doc_id}: {at} cites a line in a FHIR document, which has none")
    if lines is not None and line is not None and max(line, end or line) > lines:
        raise UserError(f"verified document {doc_id}: {at} cites a line past the document's {lines}")


def load_records(
    conn: sqlite3.Connection,
    doc_id: str,
    profile_id: int | None,
    v: dict,
    withheld: frozenset[str] = frozenset(),
    tiers: dict[str, list[str]] | None = None,
    drop_indices: dict[str, set[int]] | None = None,
) -> dict[str, int]:
    """Insert one checked verified document's records. Returns the row count per table.

    Rows whose derived tier is ``needs_review`` are held back (skipped). ``tiers`` uses original
    file row indices when ``drop_indices`` is given; otherwise it matches ``items`` positionally.
    The rows of the tables `withheld` from agents are counted but left for `load_withheld`, so their ids come last."""
    from diagnoser.trust import CONFIRMED, NEEDS_REVIEW

    counts = {}
    for table, cols in RECORD_COLUMNS.items():
        items = v.get(table, [])
        dropped = (drop_indices or {}).get(table, set())
        t_tiers = (tiers or {}).get(table)
        kept: list[tuple[dict, str]] = []
        for idx, item in enumerate(items):
            if idx in dropped:
                continue
            tier = t_tiers[idx] if (t_tiers is not None and idx < len(t_tiers)) else CONFIRMED
            if tier == NEEDS_REVIEW:
                continue
            kept.append((item, tier))
        if table in WITHHELD_TABLES:
            counts[table] = len(kept)
            if table not in withheld:
                _insert_marked(conn, table, doc_id, kept, 0)
            continue
        lead = ("doc_id", "profile_id") if table in PROFILE_TABLES else ("doc_id",)
        lead_values = [doc_id, profile_id][: len(lead)]
        if table in TABLE_NAMES:
            lead, lead_values = ("doc_id", "doc_date"), [doc_id, v.get("doc_date")]
        has_trust = table == "lab_results"
        names = (*lead, *cols, *(("trust",) if has_trust else ()))
        sql = f"INSERT INTO {TABLE_NAMES.get(table, table)} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})"
        for item, tier in kept:
            item = _DEFAULTS.get(table, {}) | {k: x for k, x in item.items() if x is not None}
            row = lead_values + [_cell(item.get(c)) for c in cols] + ([tier] if has_trust else [])
            conn.execute(sql, row)
        counts[table] = len(kept)
    return counts


def load_withheld(
    conn: sqlite3.Connection,
    doc_id: str,
    v: dict,
    tables: frozenset[str],
    tiers: dict[str, list[str]] | None = None,
    drop_indices: dict[str, set[int]] | None = None,
) -> None:
    """Insert a document's rows that agents may not see; `rebuild` calls it after every `load_records`."""
    from diagnoser.trust import CONFIRMED, NEEDS_REVIEW

    for table in WITHHELD_TABLES:
        if table in tables:
            dropped = (drop_indices or {}).get(table, set())
            t_tiers = (tiers or {}).get(table)
            kept: list[tuple[dict, str]] = []
            for idx, item in enumerate(v.get(table, [])):
                if idx in dropped:
                    continue
                tier = t_tiers[idx] if (t_tiers is not None and idx < len(t_tiers)) else CONFIRMED
                if tier == NEEDS_REVIEW:
                    continue
                kept.append((item, tier))
            _insert_marked(conn, table, doc_id, kept, 1)


def _insert_marked(conn: sqlite3.Connection, table: str, doc_id: str, items: list[tuple[dict, str]], withheld: int) -> None:
    cols = RECORD_COLUMNS[table]
    has_trust = table == "measurements"
    names = ("doc_id", "withheld", *cols, *(("trust",) if has_trust else ()))
    sql = f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})"
    for item, tier in items:
        item = _DEFAULTS.get(table, {}) | {k: x for k, x in item.items() if x not in (None, "")}
        conn.execute(sql, [doc_id, withheld, *(_cell(item.get(c)) for c in cols), *([tier] if has_trust else [])])


def _cell(value):
    return int(value) if isinstance(value, bool) else value
