"""Every module that reads lab results or measurements from the database shows how each value was checked, or has a reason
not to (ARCHITECTURE 3.1 and 3.4). The trials below read one row of each state that the database holds.

`needs_review` rows never reach the database: `tests/test_not_checked_rows.py` and `tests/test_trust.py`."""

import ast
import contextlib
import re
import sqlite3
from pathlib import Path

import pytest

from diagnoser import (body_scans, brief, dedup, evidence, followups, home_readings, issue_timeline, issues, microbiome, query, scrub, skin_tests, test_numbers,
                       trends, trust, vital_signs)
from diagnoser.fixtures_tracking import ISSUE, write_demo_tracking
from diagnoser.rebuild import run_rebuild
from diagnoser.serve import search

SRC = Path(__file__).resolve().parents[1] / "src" / "diagnoser"
DOC, DAY, TODAY = "0123456789abcdef", "2026-03-14", "2026-12-02"

# ---- who reads results -----------------------------------------------------------------

NO_NEED = {
    "cultures": "reads the culture tables only; they hold no state",
    "genome_reports": "reads the Genome reports only",
    "lab_names": "reads names, samples and units to tell whether a report is of blood; prints no value",
    "mappings": "reads names and units for the map of tests, to offer a code for a name; prints no result",
    "missing_records": "asks which tests a paper holds, to say what may be missing; prints no value",
    "normalize": "adds codes and units, and keeps a checked copy before one nobody checked (`tests/test_trust_consumers.py`)",
    "rowkey": "names rows by their content",
    "serve.app": "asks whether a table has any row, to grey out a page",
    "serve.briefs": "reads row keys only; the brief it shows comes from `brief`, which has a trial",
    "serve.loose_ends": "counts results",
    "serve.ranges": "reads test names and days of draws; prints no result",
    "serve.upkeep": "asks which tests a person has, for the drafted ranges",
    "set_ranges": "judges each result; the verdict is shown only beside the result, by `trends`, `brief` and `evidence`",
}


def _reads_results(source: str) -> bool:
    """Whether the code names either table in SQL, or a table that is only known when it runs."""
    texts = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.JoinedStr):
            texts.append("".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            texts.append(node.value)
    return any(re.search(r"\b(FROM|JOIN)\s+(lab_results\b|measurements\b|\{\})", t) for t in texts)


def test_every_module_that_reads_results_is_listed():
    found = {".".join(p.relative_to(SRC).with_suffix("").parts) for p in SRC.rglob("*.py") if _reads_results(p.read_text(encoding="utf-8"))}
    listed = [*SHOWS, *LEAVES_OUT, *NO_NEED]
    assert len(listed) == len(set(listed))
    assert found == set(listed), "give a new reader of results a trial in SHOWS or LEAVES_OUT, or a reason in NO_NEED (ARCHITECTURE 3.1)"


def test_a_reader_is_seen_however_it_names_the_table():
    assert _reads_results('conn.execute("SELECT 1 FROM lab_results")') and _reads_results('x = f"... JOIN measurements m {y}"')
    assert _reads_results('conn.execute(f"SELECT * FROM {table}")') and not _reads_results('conn.execute("SELECT 1 FROM notes")')


# ---- one row of each state -------------------------------------------------------------

MEASURED = (("body_composition", "Body weight", "70.7", 70.7, "kg", None), ("vital_sign", "Pulse", "71", 71.0, "bpm", None),
            ("microbiome", "Shannon index", "3.7", 3.7, None, None), ("heart_test", "QTc", "407", 407.0, "ms", None),
            ("allergy_skin_test", "Synthetic cat hair", "positive", None, None, "positive"))


@pytest.fixture
def shelf(fx):
    """The cache with nothing in the two tables but what `_only` puts there."""
    write_demo_tracking(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _only(fx, state: str) -> None:
    with contextlib.closing(sqlite3.connect(fx.ctx.cache_db)) as conn, conn:
        pid = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pa'").fetchone()[0]
        for table in ("set_range_verdicts", "lab_results", "measurements"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM row_keys WHERE tbl IN ('lab_results', 'measurements')")
        conn.execute("INSERT OR IGNORE INTO documents (doc_id, profile_id, source_kind, doc_type, doc_date, pages, authored_by, status, verified_at) "
                     "VALUES (?, ?, 'digital', 'lab_report', ?, 1, 'provider', 'verified', '2026-03-15T10:00:00Z')", (DOC, pid, DAY))
        conn.execute("INSERT INTO lab_results (doc_id, page, collected_at, analyte_raw, loinc, value_raw, value_num, unit_raw, value_std, unit_std, "
                     "ref_low, ref_high, ref_low_std, ref_high_std, flag, trust) "
                     "VALUES (?, 1, ?, 'Glucose', '2345-7', '123', 123, 'mg/dL', 123, 'mg/dL', 70, 99, 70, 99, 'H', ?)", (DOC, DAY, state))
        for kind, name, raw, num, unit, text in MEASURED:
            conn.execute("INSERT INTO measurements (doc_id, withheld, page, kind, name, measured_at, value_raw, value_num, value_text, unit_raw, trust) "
                         "VALUES (?, 0, 1, ?, ?, ?, ?, ?, ?, ?, ?)", (DOC, kind, name, DAY, raw, num, text, unit, state))


def _brief(fx, conn):
    return brief.current(fx.data_root, fx.ctx.cache_db, "pa", TODAY)["sections"]["labs"]


def _search(fx, conn):
    found = []
    for tried in ("Glucose", "Pulse"):
        finder = search._Finder(search.patterns(tried))
        search._results(conn, "pa", finder)
        search._measurements(conn, "pa", finder)
        found.append(finder.__dict__)
    return found


def _timeline(fx, conn):
    model = issue_timeline.model(issues.load(fx.data_root, "pa"), conn, "pa", ISSUE, TODAY, home_readings.load(fx.data_root, "pa"))
    return issue_timeline.chart_html(model)


def _evidence(fx, conn):
    pid = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pa'").fetchone()[0]
    bundle = evidence.build(conn, fx.data_root, pid, "pa", ISSUE, TODAY)
    return [bundle["labs"], bundle["measurements"]]


# module -> what it gives, and how many marks that holds: one fewer means that a value lost its own. Agents get the state's own name, people the words of `trust.MARKS`.
SHOWS = {
    "body_scans": (lambda fx, conn: body_scans.body_scans(conn, "pa"), 1),
    "brief": (_brief, 1),
    "dedup": (lambda fx, conn: dedup._rows(conn, "pa"), 1),  # the rows that the Duplicates page compares
    "evidence": (_evidence, 1 + len(MEASURED)),
    "issue_timeline": (_timeline, 16),  # a day of labs and one for each kind measured, in the drawing and its list
    "microbiome": (lambda fx, conn: microbiome.microbiome(conn, "pa"), 2),
    "query": (lambda fx, conn: query.document(fx.ctx.cache_db, DOC, scrub.Scrubber([])), 1 + len(MEASURED)),
    "serve.search": (_search, 2),
    "test_numbers": (lambda fx, conn: test_numbers.test_numbers(conn, "pa"), 2),
    "trends": (lambda fx, conn: [trends.tests(conn, "pa"), trends.chart_html("2345-7", trends.series(conn, "pa", "2345-7"))], 2),
    "vital_signs": (lambda fx, conn: vital_signs.vital_signs(conn, "pa"), 1),
}
TO_AGENTS = {"evidence", "query"}
# module -> what it gives, which holds nothing of a row nobody checked
LEAVES_OUT = {
    "followups": lambda fx, conn: [x for x in followups._profile_records(conn, "pa")[0] if DOC in repr(tuple(x))],  # it closes a follow-up
    "skin_tests": lambda fx, conn: skin_tests.from_cache(conn, "pa"),  # it asks for an allergy
}


def _opened(fx):
    conn = trends.open_cache(fx.ctx.cache_db)
    assert conn is not None
    return contextlib.closing(conn)


@pytest.mark.parametrize("module", SHOWS)
def test_a_value_nobody_checked_says_so(shelf, module):
    gives, least = SHOWS[module]
    words = {s: s for s in trust.LOADED_TIERS} if module in TO_AGENTS else trust.MARKS
    for state in trust.LOADED_TIERS:
        _only(shelf, state)
        with _opened(shelf) as conn:
            said = repr(gives(shelf, conn))
        for other, word in words.items():
            count = len(re.findall(rf"(?<![\w-]){re.escape(word)}(?![\w-])", said))
            assert count >= least if other == state else count == 0, (module, state, word, count)


@pytest.mark.parametrize("module", LEAVES_OUT)
def test_a_value_nobody_checked_is_not_used(shelf, module):
    for state in trust.LOADED_TIERS:
        _only(shelf, state)
        with _opened(shelf) as conn:
            assert bool(LEAVES_OUT[module](shelf, conn)) == (state not in trust.UNCHECKED), (module, state)


def test_the_states_are_the_ones_the_document_names():
    """A new state needs a word for people in ARCHITECTURE 3.1, and a mark or a reason to have none."""
    assert set(trust.TIERS) == {"confirmed", "imported", "auto_read", "not_checked", "needs_review"}
    assert set(trust.MARKS) == {"imported", "auto_read", "not_checked"} and set(trust.UNCHECKED) == {"auto_read", "not_checked"}
