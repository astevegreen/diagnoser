"""`query` and `doc`: the agents' read-only view of the cache (PLAN §4.5).

- **A copy, not the cache:** `query` runs the agent's SQL on an in-memory copy of the tables it names. The copy
  holds only the columns in `READABLE`; any other column (the facility, the clinician, the file hash, an event's
  `payload`, a follow-up's closing `reason`) is there as NULL, so `SELECT *` still works. Text goes into the copy
  already scrubbed, so no arithmetic, join or comparison can reach what the scrubber hides. The payload and the
  reason carry the owner's typed text, which can name someone no identities file lists; agents see each event's
  kind, time, profile and machine, and each follow-up's status, only.
- **My set range (PLAN §6.5):** agents read the accepted ranges (`set_ranges`), never the verdicts, the tests kept
  on the printed range, or the pregnancy and menopause periods (`set_range_verdicts`, `set_range_printed`,
  `range_conditions`): `context` gives each reading's verdict (`set_ranges.for_agents`: the owner's own, but judged
  without a period on a test with a pregnancy or menopause range). A range
  conditioned on pregnancy or menopause isn't copied at all, and every set-range decision's event reads as one kind
  (`SET_RANGE_DECISION`): a decision's day still shows, but not whether it was a period, a fasting mark, a
  withdrawal or a kept test (`COPIED_AS`, `ROWS_LEFT_OUT`).
- **Pregnancy scans:** the measurements of a document that holds a fetal or obstetric one aren't copied, printed by
  `doc` or counted: their date would date a pregnancy (`measurements.withheld`, `ROWS_LEFT_OUT`). The same goes for
  a questionnaire asked around a birth and a culture of a pregnancy's sample (`measurements.withheld_tables`).
- **Ideas stay on the page:** what somebody suspects or suggested (`ideas`) is in neither command: `doc` says only how
  many a document has. The text (`notes`) of a document an AI wrote is left out too, read or kept as a local note: its
  guesses and facts aren't told apart there (`ROWS_LEFT_OUT`). A `symptoms` row is there, with who wrote its document (`documents.authored_by`).
- **Readings typed on the page:** agents read them in `home_readings`, each `typed_by` the owner, with a device's own
  ID masked too (`home_readings.agent_device`). Their events still aren't copied, neither the kind nor the time
  (`home_readings.KINDS`, `ROWS_LEFT_OUT`): they would say a reading was removed. The events left are numbered afresh,
  so no gap says where one was (`COPIED_AS`).
- **Diaries:** agents see nothing of one (`diaries.KINDS`, `ROWS_LEFT_OUT`): no table holds its entries, and its events aren't copied.
- **What was sent:** which papers went to Gemini, and when (`sent_papers.KINDS`, `ROWS_LEFT_OUT`), is the owner's own check. No
  command needs it, so its events aren't copied.
- **Read-only, twice over:** the cache is opened with `mode=ro` and `PRAGMA query_only`, and closed before the
  agent's SQL runs. An authorizer, as a second layer, allows only `SELECT` and reads of what `READABLE` lists.
  Writes, `ATTACH`, `PRAGMA` and the schema tables are refused. It can't be the only layer: SQLite never asks it
  about a column named in `USING`.
- **No text transforms:** the output is scrubbed too, but the scrubber sees only the final text, so SQL that
  splits, joins, encodes or rewrites text (`substr`, `group_concat(x, '')`,
  `hex`, `replace`, `char`, `printf`, the `||` operator...) would carry a name
  past it. Functions are an allowlist (`FUNCTIONS`) and `||` is refused.
- **Bounded:** one statement, at most `MAX_ROWS` rows, and a step budget so a
  runaway query stops instead of hanging. Sorting and temporary tables stay in memory, under `HEAP_LIMIT`
  for the whole process, so a query can't fill the disk.
- **Output rule:** every cell and every error passes through the scrubber
  (the profiles' known identifiers and the identifier patterns) before the
  CLI's `redact()`, so a name that slipped past extraction still isn't printed.
  SQLite's own error text quotes the query, so it is scrubbed too.
- **Outside the threat model:** boolean and timing oracles on text the scrubber doesn't know, that is probing a
  value with `WHERE ... LIKE 'Q%'` and reading only the row count. Known identifiers and the columns left out
  can't be probed, because the copy doesn't hold them. A number in a number column is copied as it is (a lab
  value must add up) and masked only in the output, so arithmetic on it isn't caught.

`doc <doc_id>` prints one document from the cache as JSON: its readable
columns and its rows in each record table.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from diagnoser import allergy_log, diaries, genome_reports, home_readings, ideas, measurements, sent_papers, set_ranges
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID
from diagnoser.scrub import MASK, Scrubber

MAX_ROWS = 500
STEP_BUDGET = 2_000_000  # progress-handler calls of 1000 VM steps each
HEAP_LIMIT = 256_000_000  # bytes SQLite may hold in this process while a query runs
TOO_LONG = "the query ran too long and was stopped"

# table -> readable columns. Columns not listed read as NULL.
READABLE: dict[str, tuple[str, ...]] = {
    "meta": ("key", "value"),
    "profiles": ("profile_id", "token", "birth_year", "sex"),
    "documents": (
        "doc_id", "profile_id", "root_token", "source_kind", "doc_type", "doc_date", "pages", "page_kinds",
        "lines", "mapping", "authored_by", "quality", "status", "verified_at", "revision", "machine", "extractor_version",
        "held_rows", "auto_read_rows",
    ),
    # Not `payload`: it holds the owner's typed text (reasons, notes) and fields such as a prescriber or a phone
    # response ID, which can name someone the identities file doesn't list, so the scrubber can't catch them.
    "events": ("id", "profile_id", "machine", "day", "seq", "event_id", "ts", "kind"),
    "lab_results": (
        "id", "doc_id", "page", "line", "line_end", "collected_at", "vendor", "specimen", "fasting", "analyte_raw", "loinc", "comparator",
        "value_raw", "value_num", "value_text", "unit_raw", "value_std", "unit_std", "ref_low", "ref_high",
        "ref_low_std", "ref_high_std", "ref_text", "flag", "trust", "duplicate_of",
    ),
    "conditions": ("id", "profile_id", "label", "icd10", "status", "onset", "doc_id", "page", "line", "line_end"),
    "allergies": ("id", "profile_id", "substance", "rxcui", "certainty", "reaction", "severity", "basis", "doc_id", "page", "line", "line_end"),
    # Not `ideas`, by its absence here: a guess read beside facts would pass for one.
    "symptoms": (
        "id", "profile_id", "title", "body_site", "onset", "ended", "course", "triggers", "relief", "treatment_tried", "status", "detail",
        "doc_id", "page", "line", "line_end",
    ),
    "imaging_studies": ("id", "doc_id", "page", "line", "line_end", "modality", "region", "impression", "incidental"),
    # Not `withheld`: it only marks the rows left out (`ROWS_LEFT_OUT`).
    "measurements": (
        "id", "doc_id", "page", "line", "line_end", "kind", "name", "section", "site", "method", "measured_at", "comparator",
        "value_raw", "value_num", "value_text", "unit_raw", "ref_low", "ref_high", "ref_text", "flag", "trust", "setting", "position",
    ),
    # Not `given_where`: a clinic's name, kept from agents as `documents.facility` is.
    "immunizations": ("id", "doc_id", "page", "line", "line_end", "vaccine", "cvx", "given_at", "dose", "manufacturer", "site", "status"),
    "procedures": (
        "id", "doc_id", "page", "line", "line_end", "name", "code", "code_system", "done_at", "site", "side", "findings", "outcome", "status",
        "specimen", "diagnosis", "grade", "margin",
    ),
    # Relatives' illnesses, by relation only (family.py).
    "family_history": ("id", "doc_id", "page", "line", "line_end", "relation", "condition", "status", "onset_age", "death_age", "detail"),
    # Printed scores only: the answer to a single question is never stored (questionnaires.py). No `withheld`, as above.
    "questionnaires": ("id", "doc_id", "page", "line", "line_end", "instrument", "subscale", "answered_at", "score_raw", "score_num", "score_max", "severity"),
    "cultures": ("id", "doc_id", "page", "line", "line_end", "test", "specimen", "collected_at", "organism", "isolate", "result", "growth"),
    "susceptibilities": (
        "id", "doc_id", "page", "line", "line_end", "organism", "isolate", "specimen", "collected_at", "antibiotic", "comparator", "value_raw",
        "value_num", "unit_raw", "result", "method",
    ),
    # The home readings typed on Trends, less the removed ones (owner, 23 Dec 2026). `device` goes through `agent_device`.
    "home_readings": ("id", "profile_id", "name", "measured_at", "value_raw", "value_num", "unit_raw", "site", "position", "device", "typed_by"),
    "notes": ("doc_id", "page", "line", "line_end", "section", "text"),
    # Not `reason`: rebuild copies it from the owner's typed closure reason, the same text as the event's payload.
    "follow_ups": ("id", "doc_id", "page", "line", "line_end", "text", "due_by", "status", "closed_by_doc"),
    "record_med_mentions": ("id", "doc_id", "page", "line", "line_end", "doc_date", "name_raw", "rxcui", "dose_raw", "sig_raw", "context"),
    # The owner's own log: IDs, dates, numbers and closed vocabularies only. Not what the owner typed: an issue's
    # title, site and notes, a check-in's descriptions, a medication's name, form, site, reasons and notes, and the
    # prescriber. `frequency` can carry typed text (`text`), and `rxcui_ingredients` holds typed ingredient names. A
    # dose amount means nothing without its unit, which is typed, so neither is here.
    "issues": ("issue_id", "profile_id", "onset", "ended", "status", "source", "body_system"),
    "issue_symptoms": ("profile_id", "issue_id", "symptom_id"),  # which documents' symptoms the owner put in which issue
    # The history's answers and an agent's clarifying questions: which were asked, answered or set aside, and when.
    # Not the question, answer, typed detail or term: `context` gives those, scrubbed, for the issue a run is about.
    "issue_answers": ("id", "profile_id", "issue_id", "key", "answered_at", "source", "ask_id"),
    "clarify_questions": ("id", "profile_id", "issue_id", "ask_id", "n", "asked_at", "status"),
    "issue_checkins": ("id", "profile_id", "issue_id", "ts", "local_date", "severity_0_10", "stiffness_min", "source", "event_id"),
    "issue_history": ("id", "profile_id", "issue_id", "ts", "change", "source"),
    "red_flag_hits": ("id", "profile_id", "issue_id", "rule_id", "trigger", "event_id", "ts", "acknowledged_at"),
    "regimen_items": ("item_id", "profile_id", "kind"),
    "regimen_periods": (
        "period_id", "item_id", "start_date", "start_precision", "stop_date", "stop_precision", "stopped_for_side_effect",
        "source", "planned_ranges",  # dates only: the replay keeps a plan of YYYY-MM-DD days and nothing else
    ),
    # Not `proposal`, `resolution` or `key`: they carry names, doses and the owner's typed reasons.
    "reconciliation_items": ("id", "profile_id", "kind", "mention_id", "period_id", "status", "resolved_at"),
    # Not `activity_key` (a keyed ID no query needs) or `source_file` (the import's folder). `activity_type` is one of
    # garmin.ACTIVITY_TYPES or "other", at import and again at load.
    "garmin_activities": (
        "profile_id", "activity_type", "start_utc", "start_local", "local_date", "iso_week", "duration_s", "moving_s",
        "distance_m", "pace_s_per_km", "training_load",
    ),
    # A view over the columns above: one row per week and activity type.
    "garmin_weekly": ("profile_id", "iso_week", "activity_type", "activities", "duration_s", "distance_m", "pace_s_per_km", "training_load"),
    "biometrics_daily": ("profile_id", "date", "source", "metric", "value", "unit"),
    # A view over the rows above: the preferred source per metric (PLAN §5.1).
    "v_biometrics_daily_unified": ("profile_id", "date", "source", "metric", "value", "unit"),
    "pgx_phenotypes": ("*",),
    "pgx_drug_links": ("*",),
    # The other Genome reports (the owner, 9 Dec 2026): the columns `context` lists, every row. `line` is the row's
    # record number in its file, the last part of its ref. Not the coordinates, read depths, quality scores,
    # reference IDs or the PRS's per-superpopulation run. Text goes through `genome_reports.agent_text`.
    **{t: ("profile_id", *(("bucket",) if t == "genome_variants" else ()), "line", *cols) for t, cols in genome_reports.AGENT_COLUMNS.items()},
    genome_reports.SETS: ("profile_id", "imported_on", "report_set", "import_order", "reports"),
    # The owner's accepted ranges (PLAN §6.5): the numbers, the range's own conditions and the citation, all from the
    # drafted table or the owner's changed numbers, never typed text. `age_min` and `age_max` are a range's band, not
    # the person's age: nothing an agent reads ties a reading to the range that judged it. Not `pregnancy` or
    # `menopause` (`ROWS_LEFT_OUT`), nor `accepted_at` or `event_id`, which would tell the accepted ranges' events
    # apart from the other set-range decisions (`COPIED_AS`), nor `draft_hash`, a hash no query needs.
    "set_ranges": (
        "profile_id", "range_id", "loinc", "unit_std", "low", "high", "low_inclusive", "high_inclusive", "kind", "age_min", "age_max",
        "sex", "fasting", "body", "document", "source_year", "source_url", "based_on", "changed",
    ),
}
# Set-range decisions, one kind to agents: the event of a pregnancy or menopause period would date it, and one
# of a fasting mark or the other decisions would tell it apart from them (`set_ranges.EVENT_KINDS`).
SET_RANGE_DECISION = "set_range_decision"
# A readable column copied as an expression rather than as it is. An event's `id` and `seq` (its line in its file) are
# numbered afresh over the rows that are copied, in the same order: a gap would say that a typed reading's event was left out,
# and its neighbours' times when it was saved. Nothing refers to either number: `event_id`, as other tables hold it, is
# the event's own text id. A window function sees only the rows `ROWS_LEFT_OUT` keeps.
COPIED_AS = {
    ("events", "id"): 'ROW_NUMBER() OVER (ORDER BY "id")',
    ("events", "seq"): 'ROW_NUMBER() OVER (PARTITION BY "profile_id", "machine", "day" ORDER BY "seq", "id")',
    ("events", "kind"): f"""CASE WHEN "kind" IN ({", ".join(f"'{k}'" for k in set_ranges.EVENT_KINDS)}) THEN '{SET_RANGE_DECISION}' ELSE "kind" END""",
}
# A text column with a scrubber of its own, called with the shared one.
CLEANED_BY = {("home_readings", "device"): home_readings.agent_device}
# Rows the copy leaves out. A range conditioned on pregnancy or menopause would say which condition a verdict
# could turn on (PLAN §6.5's 9a.1: agents see only the verdict and what is missing); with the two columns read
# as NULL it would pass for a range of anyone, so the whole row stays out. The measurements of a pregnancy scan's
# document would date the pregnancy; `rebuild` numbers them last, so the ids that are left have no gap.
# A home reading typed on the page is read in `home_readings`; its events would say when it was saved, or that one was
# removed. A diary isn't for agents at all (owner, 26 Dec 2026). Nor is an answer to a positive skin test that adds nothing to the allergy list
# (`allergy_log.SKIN_KINDS`): its event would say that, and when, one was given. The owner's pages read the cache itself, so the copy, not `rebuild`, closes the gap those events leave (`COPIED_AS`).
# What was sent to Gemini (`sent_papers.KINDS`) is no use to an agent.
# The text of a document an AI wrote can hold its guesses: all of it when the document was kept as a local note, which
# "Read results from this" leaves in place beside the rows read. A section's name is the owner's to edit, so the author
# alone decides.
ROWS_LEFT_OUT = {
    "notes": f"doc_id IN (SELECT doc_id FROM documents WHERE authored_by = '{ideas.AI}')",
    "set_ranges": "pregnancy IS NOT NULL OR menopause IS NOT NULL", **dict.fromkeys(measurements.WITHHELD_TABLES, "withheld = 1"),
    "events": f"""COALESCE(kind, '') IN ({", ".join(f"'{k}'" for k in (*home_readings.KINDS, *diaries.KINDS, *allergy_log.SKIN_KINDS, *sent_papers.KINDS))})""",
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
DOC_TABLES = ("lab_results", "conditions", "allergies", "imaging_studies", "measurements", "notes", "follow_ups", "record_med_mentions",
              "immunizations", "procedures", "family_history", "questionnaires", "cultures", "susceptibilities", "symptoms")
# What `doc` counts and doesn't print: the document's ideas, and its text when an AI wrote it.
NOT_SHOWN = {"ideas": "ideas_not_shown", "notes": "notes_not_shown"}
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


def _read_only(db: Path) -> _Cache:
    if not db.exists():
        raise UserError("there is no cache yet; run `uv run diagnoser rebuild` first")
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, factory=_Cache)
    conn.execute("PRAGMA query_only = ON")
    return conn


def open_cache(db: Path) -> _Cache:
    return _guard(_read_only(db))


def open_copy(db: Path, sql: str, scrub: Scrubber) -> _Cache:
    """An in-memory copy of the `READABLE` tables that `sql` names: columns left out are NULL, text is scrubbed."""
    source = _read_only(db)
    copy = sqlite3.connect(":memory:", factory=_Cache, isolation_level=None)
    try:
        copy.execute("PRAGMA temp_store = MEMORY")
        copy.execute(f"PRAGMA hard_heap_limit = {HEAP_LIMIT}")
        named, seen = sql.lower(), {}

        def clean(v, how):
            if not isinstance(v, str):
                return v
            if (how, v) not in seen:
                seen[how, v] = how(scrub, v) if how else scrub(v)
            return seen[how, v]

        for table, readable in READABLE.items():
            # A table the SQL reads is spelled in it, whatever the quoting; the rest needn't be copied.
            info = source.execute(f"PRAGMA table_info({table})").fetchall() if table in named else []
            if not info:
                continue
            # An INTEGER PRIMARY KEY column is the rowid, so `rowid` keeps its meaning on the copy.
            lone = sum(r[5] > 0 for r in info) == 1
            cols = [(r[1], f"{r[2]} PRIMARY KEY" if lone and r[5] and r[2].upper() == "INTEGER" else r[2]) for r in info]
            copy.execute(f"CREATE TABLE {table} ({', '.join(f'\"{c}\" {kind}' for c, kind in cols)})")
            fields = ", ".join(COPIED_AS.get((table, c), f'"{c}"') if "*" in readable or c in readable else "NULL" for c, _kind in cols)
            where = f" WHERE NOT ({ROWS_LEFT_OUT[table]})" if table in ROWS_LEFT_OUT else ""
            whole = genome_reports.agent_text if table in genome_reports.AGENT_COLUMNS else None
            how = [CLEANED_BY.get((table, c), whole) for c, _kind in cols]
            copy.execute("BEGIN")
            copy.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(cols))})",
                             (tuple(map(clean, row, how)) for row in source.execute(f"SELECT {fields} FROM {table}{where}")))
            copy.execute("COMMIT")
        copy.execute("PRAGMA query_only = ON")
    except BaseException:
        copy.close()
        raise
    finally:
        source.close()
    return _guard(copy)


def _guard(conn: _Cache) -> _Cache:
    """Set the authorizer and the step budget on a connection."""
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
        # x+0 or round(x) turn a text column's leading digits into a number, so a number that is a known
        # identifier's leading digits (long enough to be one) is masked as the text would be.
        if scrub.masks_number(v):
            return MASK
        return str(v)
    return scrub(str(v)).replace("\t", " ").replace("\r", " ").replace("\n", " ")


def run_query(db: Path, sql: str, scrub: Scrubber, limit: int = MAX_ROWS) -> tuple[list[str], list[list[str]], bool]:
    """(column names, rows, truncated), every cell scrubbed. Errors are UserErrors with scrubbed text."""
    limit = max(1, min(limit, MAX_ROWS))
    if _concatenates(sql):
        raise UserError("the || operator isn't allowed in a query: joined text could carry a name past the scrubber")
    try:
        conn = open_copy(db, sql, scrub)
    except MemoryError:
        raise UserError(TOO_LONG) from None
    except sqlite3.DatabaseError as exc:
        raise UserError(f"the cache can't be read: {scrub(str(exc))}") from None
    try:
        try:
            cur = conn.execute(sql)
            rows = cur.fetchmany(limit + 1)
        except MemoryError:
            raise UserError(TOO_LONG) from None
        except (sqlite3.Warning, sqlite3.DatabaseError) as exc:
            text = str(exc)
            if conn.stopped or "interrupted" in text:
                raise UserError(TOO_LONG) from None
            if "one statement" in text:
                raise UserError("one statement at a time") from None
            if conn.denied_function:
                raise UserError(
                    f"the function {scrub(conn.denied_function)}() isn't allowed in a query: it could rewrite text past the "
                    "scrubber. Allowed: aggregates, window, number, date and time, comparison and JSON-reading functions"
                ) from None
            if "not authorized" in text or "prohibited" in text or "no such table" in text:  # the copy has no other table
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
    conn = _read_only(db)
    conn.row_factory = sqlite3.Row
    try:
        # Asked before the guard, which reads the marking column as NULL and refuses PRAGMA. A cache from before a table or
        # a column has neither, and is read without it.
        held = {t: {r[1] for r in conn.execute(f"PRAGMA table_info({t})")} for t in DOC_TABLES}
        counted = {"ideas": "SELECT COUNT(*) FROM ideas WHERE doc_id = ?", "notes": f"SELECT COUNT(*) FROM notes WHERE doc_id = ? AND {ROWS_LEFT_OUT['notes']}"}
        hidden = {t: n for t, sql in counted.items() if conn.execute(f"PRAGMA table_info({t})").fetchone() and (n := conn.execute(sql, (doc_id,)).fetchone()[0])}
        kept = {t for t in measurements.WITHHELD_TABLES if held[t] and conn.execute(
            f"SELECT 1 FROM {t} WHERE doc_id = ? AND withheld = 1 LIMIT 1", (doc_id,)).fetchone()}
        _guard(conn)
        cols = ", ".join(f"d.{c}" for c in READABLE["documents"] if c != "profile_id")
        row = conn.execute(f"SELECT {cols}, p.token AS profile FROM documents d LEFT JOIN profiles p USING (profile_id) WHERE d.doc_id = ?",
                           (doc_id,)).fetchone()
        if row is None:
            raise UserError(f"no document {doc_id} in the cache")
        out = {k: _value(row[k], scrub) for k in row.keys() if row[k] is not None}
        for table in DOC_TABLES:
            if not held[table] or table in kept or table in hidden:
                continue
            tcols = [c for c in READABLE[table] if c not in ("doc_id", "profile_id") and c in held[table]]
            rows = conn.execute(f"SELECT {', '.join(tcols)} FROM {table} WHERE doc_id = ? ORDER BY {_ORDER[table]}", (doc_id,)).fetchall()
            if rows:
                out[table] = [{k: _value(r[k], scrub) for k in r.keys() if r[k] is not None} for r in rows]
        return out | {NOT_SHOWN[t]: n for t, n in hidden.items()}
    finally:
        conn.close()


def _value(v, scrub: Scrubber):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return MASK if scrub.masks_number(v) else v  # as in `_cell`
    return scrub(v) if isinstance(v, str) else v


def dump_document(doc: dict) -> str:
    return json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=True)
