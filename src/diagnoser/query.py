"""`query` and `doc`: the agents' read-only view of the cache (PLAN §4.5).

- **Read-only, twice over:** the cache is opened with `mode=ro` and
  `PRAGMA query_only`, and an authorizer allows only `SELECT` and reads of the
  tables and columns in `READABLE`. Writes, `ATTACH`, `PRAGMA` and the schema
  tables are refused; a column left out of `READABLE` (the facility, the
  clinician, the file hash, an event's `payload`, a follow-up's closing
  `reason`) reads as NULL, so `SELECT *` still works. The payload and the
  reason carry the owner's typed text, which can name someone no identities
  file lists; agents see each event's kind, time, profile and machine, and
  each follow-up's status, only.
- **No text transforms:** the scrubber sees only the final text, so SQL that
  splits, joins, encodes or rewrites text (`substr`, `group_concat(x, '')`,
  `hex`, `replace`, `char`, `printf`, the `||` operator...) would carry a name
  past it. Functions are an allowlist (`FUNCTIONS`) and `||` is refused.
- **Bounded:** one statement, at most `MAX_ROWS` rows, and a step budget so a
  runaway query stops instead of hanging.
- **Output rule:** every cell and every error passes through the scrubber
  (the profiles' known identifiers and the identifier patterns) before the
  CLI's `redact()`, so a name that slipped past extraction still isn't printed.
  SQLite's own error text quotes the query, so it is scrubbed too.
- **Outside the threat model:** boolean and timing oracles, that is probing a
  value with `WHERE ... LIKE 'Q%'` and reading only the row count or the time.
  The scrubber protects what is printed, not what a query can test; the
  columns left out of `READABLE` read as NULL, so they can't be probed.

`doc <doc_id>` prints one document from the cache as JSON: its readable
columns and its rows in each record table.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID
from diagnoser.scrub import MASK, Scrubber

MAX_ROWS = 500
STEP_BUDGET = 2_000_000  # progress-handler calls of 1000 VM steps each

# table -> readable columns. Columns not listed read as NULL.
READABLE: dict[str, tuple[str, ...]] = {
    "meta": ("key", "value"),
    "profiles": ("profile_id", "token", "birth_year", "sex"),
    "documents": (
        "doc_id", "profile_id", "root_token", "source_kind", "doc_type", "doc_date", "pages", "page_kinds",
        "quality", "status", "verified_at", "revision", "machine", "extractor_version",
    ),
    # Not `payload`: it holds the owner's typed text (reasons, notes) and fields such as a prescriber or a phone
    # response ID, which can name someone the identities file doesn't list, so the scrubber can't catch them.
    "events": ("id", "profile_id", "machine", "day", "seq", "event_id", "ts", "kind"),
    "lab_results": (
        "id", "doc_id", "page", "collected_at", "vendor", "specimen", "fasting", "analyte_raw", "loinc", "comparator",
        "value_raw", "value_num", "value_text", "unit_raw", "value_std", "unit_std", "ref_low", "ref_high",
        "ref_low_std", "ref_high_std", "ref_text", "flag", "duplicate_of",
    ),
    "conditions": ("id", "profile_id", "label", "icd10", "status", "onset", "doc_id", "page"),
    "allergies": ("id", "profile_id", "substance", "rxcui", "reaction", "severity", "basis", "doc_id", "page"),
    "imaging_studies": ("id", "doc_id", "page", "modality", "region", "impression", "incidental"),
    "notes": ("doc_id", "page", "section", "text"),
    # Not `reason`: rebuild copies it from the owner's typed closure reason, the same text as the event's payload.
    "follow_ups": ("id", "doc_id", "page", "text", "due_by", "status", "closed_by_doc"),
    "record_med_mentions": ("id", "doc_id", "page", "doc_date", "name_raw", "rxcui", "dose_raw", "sig_raw", "context"),
    # The owner's own log: IDs, dates, numbers and closed vocabularies only. Not what the owner typed: an issue's
    # title, site and notes, a check-in's descriptions, a medication's name, form, site, reasons and notes, and the
    # prescriber. `frequency` can carry typed text (`text`), and `rxcui_ingredients` holds typed ingredient names. A
    # dose amount means nothing without its unit, which is typed, so neither is here.
    "issues": ("issue_id", "profile_id", "onset", "status", "source"),
    "issue_checkins": ("id", "profile_id", "issue_id", "ts", "severity_0_10", "stiffness_min", "source", "event_id"),
    "issue_history": ("id", "profile_id", "issue_id", "ts", "change", "source"),
    "red_flag_hits": ("id", "profile_id", "issue_id", "rule_id", "trigger", "event_id", "ts", "acknowledged_at"),
    "regimen_items": ("item_id", "profile_id", "kind"),
    "regimen_periods": (
        "period_id", "item_id", "start_date", "start_precision", "stop_date", "stop_precision", "stopped_for_side_effect",
        "source",
    ),
    # Not `proposal`, `resolution` or `key`: they carry names, doses and the owner's typed reasons.
    "reconciliation_items": ("id", "profile_id", "kind", "mention_id", "period_id", "status", "resolved_at"),
    # Not `activity_key` (a keyed ID no query needs) or `source_file` (the import's folder).
    "garmin_activities": (
        "profile_id", "activity_type", "start_utc", "start_local", "local_date", "iso_week", "duration_s", "moving_s",
        "distance_m", "pace_s_per_km", "training_load",
    ),
    "garmin_weekly": ("*",),  # a view over the columns above
    "biometrics_daily": ("profile_id", "date", "source", "metric", "value", "unit"),
    "pgx_phenotypes": ("*",),
    "pgx_drug_links": ("*",),
}
# The SQL functions a query may call: an allowlist, because the scrubber sees only the final text. A function
# that splits, joins, encodes or rewrites text (substr, group_concat(x, ''), hex, replace, char, printf, quote,
# trim, lower...) turns a name into something the scrubber can't recognise. These return numbers or dates,
# compare, or pass a whole value through unchanged.
FUNCTIONS = frozenset({
    # aggregates (not group_concat or string_agg: a custom separator joins parts of a name)
    "count", "sum", "total", "avg", "min", "max",
    # window functions: they rank rows or pass another row's whole value through
    "row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile", "lag", "lead",
    "first_value", "last_value", "nth_value",
    # numbers
    "abs", "round", "sign", "floor", "ceil", "ceiling", "trunc", "sqrt", "pow", "power", "exp", "ln", "log", "log2",
    "log10", "mod",
    # dates and times
    "date", "time", "datetime", "julianday", "unixepoch", "strftime", "timediff",
    # whole values and comparisons (not lower or upper: the address detectors look at letter case)
    "coalesce", "ifnull", "nullif", "iif", "if", "typeof", "length", "like", "glob", "likely", "unlikely", "likelihood",
    # reading a JSON column's fields, whole (`documents.page_kinds`; `events.payload` isn't readable)
    "json_extract", "->", "->>", "json_valid", "json_type", "json_array_length",
})
# What the authorizer can't see: the `||` operator joins text with no function call. A string literal,
# a quoted name or a comment may hold the two characters, so they are blanked before looking.
_LITERALS = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`(?:[^`]|``)*`|\[[^\]]*\]|--[^\n]*|/\*.*?(?:\*/|\Z)", re.DOTALL)


def _concatenates(sql: str) -> bool:
    return "||" in _LITERALS.sub(" ", sql)


# The record tables `doc` prints, and the column naming the document in each.
DOC_TABLES = ("lab_results", "conditions", "allergies", "imaging_studies", "notes", "follow_ups", "record_med_mentions")
# The order `doc` prints each table's rows in; `notes` has no id column, so it goes by page and section.
_ORDER = {t: "id" for t in DOC_TABLES} | {"notes": "page, section"}


def _authorizer(action, arg1, arg2, _db, _trigger):
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        if not arg2:  # a read with no column (count(*), a CTE's rows) carries no values
            return sqlite3.SQLITE_OK
        cols = READABLE.get(arg1 or "")
        if cols is None:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK if "*" in cols or arg2 in cols else sqlite3.SQLITE_IGNORE
    if action == sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_OK if (arg2 or "").lower() in FUNCTIONS else sqlite3.SQLITE_DENY
    if action == getattr(sqlite3, "SQLITE_RECURSIVE", 33):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


class _Cache(sqlite3.Connection):
    """A connection that remembers whether the step budget stopped it (SQLite then reports "not authorized")."""

    stopped = False
    denied_function: str | None = None


def open_cache(db: Path) -> _Cache:
    if not db.exists():
        raise UserError("there is no cache yet; run `uv run diagnoser rebuild` first")
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, factory=_Cache)
    conn.execute("PRAGMA query_only = ON")

    def authorize(action, arg1, arg2, db, trigger):
        got = _authorizer(action, arg1, arg2, db, trigger)
        if action == sqlite3.SQLITE_FUNCTION and got == sqlite3.SQLITE_DENY:
            conn.denied_function = (arg2 or "").lower()
        return got

    conn.set_authorizer(authorize)
    steps = [0]

    def budget() -> int:
        steps[0] += 1
        if steps[0] > STEP_BUDGET:
            conn.stopped = True
            return 1
        return 0

    conn.set_progress_handler(budget, 1000)
    return conn


def _cell(v, scrub: Scrubber) -> str:
    if v is None:
        return ""
    if isinstance(v, bytes):
        return f"<{len(v)} bytes>"
    if isinstance(v, (int, float)):
        # Numbers are not scrubbed as text (scrub.py): a lab value is not a phone number. But CAST(x AS INTEGER),
        # x+0 or round(x) turn a text column's leading digits into a number, so a whole number that is a known
        # identifier's leading digits (long enough to be one) is masked as the text would be.
        if (isinstance(v, int) or v.is_integer()) and scrub.masks_number(int(v)):
            return MASK
        return str(v)
    return scrub(str(v)).replace("\t", " ").replace("\r", " ").replace("\n", " ")


def run_query(db: Path, sql: str, scrub: Scrubber, limit: int = MAX_ROWS) -> tuple[list[str], list[list[str]], bool]:
    """(column names, rows, truncated), every cell scrubbed. Errors are UserErrors with scrubbed text."""
    limit = max(1, min(limit, MAX_ROWS))
    if _concatenates(sql):
        raise UserError("the || operator isn't allowed in a query: joined text could carry a name past the scrubber")
    conn = open_cache(db)
    try:
        try:
            cur = conn.execute(sql)
            rows = cur.fetchmany(limit + 1)
        except (sqlite3.Warning, sqlite3.DatabaseError) as exc:
            text = str(exc)
            if conn.stopped or "interrupted" in text:
                raise UserError("the query ran too long and was stopped") from None
            if "one statement" in text:
                raise UserError("one statement at a time") from None
            if conn.denied_function:
                raise UserError(
                    f"the function {scrub(conn.denied_function)}() isn't allowed in a query: it could rewrite text past the "
                    "scrubber. Allowed: aggregates, window, number, date and time, comparison and JSON-reading functions"
                ) from None
            if "not authorized" in text or "prohibited" in text:
                raise UserError("only SELECT on the cache's tables is allowed") from None
            raise UserError(f"the query failed: {scrub(text)}") from None
        names = [scrub(d[0]) for d in cur.description or []]
        return names, [[_cell(v, scrub) for v in r] for r in rows[:limit]], len(rows) > limit
    finally:
        conn.close()


def document(db: Path, doc_id: str, scrub: Scrubber) -> dict:
    """One document's readable columns and its record rows, scrubbed."""
    if not re.fullmatch(DOC_ID, doc_id or ""):
        raise UserError("a doc_id is 16 lowercase hex characters")
    conn = open_cache(db)
    conn.row_factory = sqlite3.Row
    try:
        cols = ", ".join(f"d.{c}" for c in READABLE["documents"] if c != "profile_id")
        row = conn.execute(f"SELECT {cols}, p.token AS profile FROM documents d LEFT JOIN profiles p USING (profile_id) WHERE d.doc_id = ?",
                           (doc_id,)).fetchone()
        if row is None:
            raise UserError(f"no document {doc_id} in the cache")
        out = {k: _value(row[k], scrub) for k in row.keys() if row[k] is not None}
        for table in DOC_TABLES:
            tcols = [c for c in READABLE[table] if c not in ("doc_id", "profile_id")]
            rows = conn.execute(f"SELECT {', '.join(tcols)} FROM {table} WHERE doc_id = ? ORDER BY {_ORDER[table]}", (doc_id,)).fetchall()
            if rows:
                out[table] = [{k: _value(r[k], scrub) for k in r.keys() if r[k] is not None} for r in rows]
        return out
    finally:
        conn.close()


def _value(v, scrub: Scrubber):
    return scrub(v) if isinstance(v, str) else v


def dump_document(doc: dict) -> str:
    return json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=True)
