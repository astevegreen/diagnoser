"""Every module that reads lab results or measurements from the database shows how each value was checked, or has a reason
not to (ARCHITECTURE 3.1 and 3.4). The trials below read one row of each state that the database holds.

`needs_review` rows never reach the database: `tests/test_not_checked_rows.py` and `tests/test_trust.py`."""

import ast
import contextlib
import itertools
import json
import re
import sqlite3
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from diagnoser import (body_scans, brief, dedup, evidence, followups, home_readings, issue_timeline, issues, microbiome, query, review, scrub, skin_tests, test_numbers,
                       trends, trust, vital_signs)
from diagnoser.fixtures_tracking import ISSUE, write_demo_tracking
from diagnoser.rebuild import run_rebuild
from diagnoser.serve import search
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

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
    "serve.nav": "asks whether a table has any row, to grey out a page",
    "serve.briefs": "reads row keys only; the brief it shows comes from `brief`, which has a trial",
    "serve.loose_ends": "counts results",
    "serve.ranges": "counts the names each test is printed under; prints no result",
    "serve.range_facts": "reads test names and days of draws for the fasting marks; prints no result",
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


OTHER = "fedcba9876543210"


def _only(fx, *states: str) -> None:
    """One document for each state, all with the same values of the same day."""
    with contextlib.closing(sqlite3.connect(fx.ctx.cache_db)) as conn, conn:
        pid = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pa'").fetchone()[0]
        for table in ("set_range_verdicts", "lab_results", "measurements"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM row_keys WHERE tbl IN ('lab_results', 'measurements')")
        for doc, state in zip((DOC, OTHER), states, strict=False):
            conn.execute("INSERT OR IGNORE INTO documents (doc_id, profile_id, source_kind, doc_type, doc_date, pages, authored_by, status, verified_at) "
                         "VALUES (?, ?, 'digital', 'lab_report', ?, 1, 'provider', 'verified', '2026-03-15T10:00:00Z')", (doc, pid, DAY))
            conn.execute("INSERT INTO lab_results (doc_id, page, collected_at, analyte_raw, loinc, value_raw, value_num, unit_raw, value_std, unit_std, "
                         "ref_low, ref_high, ref_low_std, ref_high_std, flag, trust) "
                         "VALUES (?, 1, ?, 'Glucose', '2345-7', '123', 123, 'mg/dL', 123, 'mg/dL', 70, 99, 70, 99, 'H', ?)", (doc, DAY, state))
            for kind, name, raw, num, unit, text in MEASURED:
                conn.execute("INSERT INTO measurements (doc_id, withheld, page, kind, name, measured_at, value_raw, value_num, value_text, unit_raw, trust) "
                             "VALUES (?, 0, 1, ?, ?, ?, ?, ?, ?, ?, ?)", (doc, kind, name, DAY, raw, num, text, unit, state))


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


def _joined(found) -> list[str]:
    """The mark of each point that several papers give."""
    if getattr(found, "also_in", None):
        return [found.mark]
    inside = found.values() if isinstance(found, dict) else found if isinstance(found, list | tuple) else vars(found).values() if hasattr(found, "__dict__") else ()
    return [m for x in inside for m in _joined(x)]


@pytest.mark.parametrize("module", ["body_scans", "microbiome", "test_numbers", "vital_signs"])
def test_one_value_in_two_papers_has_the_mark_with_less_doubt(shelf, module):
    order = (trust.CONFIRMED, trust.IMPORTED, trust.AUTO_READ)  # least doubt first
    for one, other in itertools.permutations(order, 2):
        _only(shelf, one, other)
        with contextlib.closing(sqlite3.connect(shelf.ctx.cache_db)) as conn, conn:  # readings join by their time, and a gut trend needs two days
            conn.execute("UPDATE measurements SET measured_at = measured_at || 'T08:00:00' WHERE kind = 'vital_sign'")
            columns = "doc_id, withheld, page, kind, name, value_raw, value_num, value_text, unit_raw, trust"
            conn.execute(f"INSERT INTO measurements ({columns}, measured_at) SELECT {columns}, '2026-02-01' FROM measurements WHERE kind = 'microbiome'")
        with _opened(shelf) as conn:
            marks = _joined(getattr(sys.modules[f"diagnoser.{module}"], module)(conn, "pa"))
        assert marks and set(marks) == {trust.mark(min(one, other, key=order.index))}, (module, one, other)


def test_the_printed_brief_says_so_beside_a_result_and_an_earlier_one(shelf):
    _only(shelf, trust.IMPORTED)
    with contextlib.closing(sqlite3.connect(shelf.ctx.cache_db)) as conn, conn:
        conn.execute("UPDATE lab_results SET value_raw = '88', value_num = 88, value_std = 88, flag = NULL")
        conn.execute("INSERT INTO lab_results (doc_id, page, collected_at, analyte_raw, loinc, value_raw, value_num, unit_raw, value_std, unit_std, "
                     "ref_low, ref_high, ref_low_std, ref_high_std, flag, trust) "
                     "SELECT doc_id, page, '2026-04-02', analyte_raw, loinc, '123', 123, unit_raw, 123, unit_std, ref_low, ref_high, ref_low_std, ref_high_std, 'H', trust FROM lab_results")
    html = brief.render_html(brief.current(shelf.data_root, shelf.ctx.cache_db, "pa", TODAY))
    row = re.search(r"<tr><td>Glucose.*?</tr>", html)[0]
    assert "<td>H; Imported</td>" in row and "88 mg/dL (14 Mar 2026, Imported)" in row


def test_the_rows_page_says_how_each_row_arrived(shelf):
    rows = {"lab_results": [{"page": 1, "analyte_raw": "Glucose", "value_raw": "88"}]}
    checked = {"verified_at": "2026-03-15T10:00:00Z", "source_kind": "digital"}
    for rec, said in ((rows, ["Imported"]), (rows | checked | {"source_kind": "tabular"}, ["Imported"]), (rows | checked, None)):
        assert review.row_marks(shelf.data_root, "pa", DOC, rec, auto_read=False).get("lab_results") == said


def test_a_papers_pages_never_call_an_imported_one_verified(shelf):
    app = TestClient(create_app(ServeState(ctx=shelf.ctx, port=8377, mode="fixtures")), base_url="http://127.0.0.1:8377", follow_redirects=False)
    path = shelf.data_root / "verified" / "pa" / f"{DOC}.json"
    paper = {"doc_id": DOC, "source_kind": "digital", "doc_type": "lab_report", "doc_date": DAY, "pages": 1,
             "lab_results": [{"page": 1, "analyte_raw": "Glucose", "value_raw": "88"}]}
    checked = {"verified_at": "2026-03-15T10:00:00Z"}
    for rec, verified in ((paper, False), (paper | checked | {"source_kind": "tabular"}, False), (paper | checked, True)):
        path.write_text(json.dumps(rec), encoding="utf-8")
        for view in ("rows", "ai-view"):
            page = app.get(f"/review/pa/{DOC}/{view}").text
            assert ("verified, revision" in page) == verified and ("imported from a file, not checked line by line" in page) != verified, view


def test_the_states_are_the_ones_the_document_names():
    """A new state needs a word for people in ARCHITECTURE 3.1, and a mark or a reason to have none."""
    assert set(trust.TIERS) == {"confirmed", "imported", "auto_read", "not_checked", "needs_review"}
    assert set(trust.MARKS) == {"imported", "auto_read", "not_checked"} and set(trust.UNCHECKED) == {"auto_read", "not_checked"}
