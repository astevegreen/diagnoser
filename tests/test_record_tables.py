"""Every table of facts read from papers has an answer to four questions, so none is forgotten when one is added
(docs/architecture/checklists.md, "A record type"): what agents see of it, how a decision finds its rows, whether search
reads it, and whether its rows can date a pregnancy.

A table missing here fails, and so does an answer the code doesn't give. Changing an answer is a decision: what agents see
is the owner's (AGENTS.md)."""

import ast
import inspect
import re
from typing import NamedTuple

import pytest

from diagnoser import evidence, measurements, query, records, regimen, rowkey
from diagnoser.serve import search

ALL, NOT_A_PREGNANCYS, NOT_AN_AIS, NONE = "every row", "all but a pregnancy's", "all but an AI's text", "no row"  # what agents see
FIRST, LATER, NO_KEY = "from the start", "added later", "no key"  # how a decision finds a row


class Table(NamedTuple):
    agents: str  # which rows `query` and `doc` give
    kept_back: tuple[str, ...]  # the columns that read as empty to an agent
    evidence: bool  # whether an AI's evidence for an issue reads it
    key: str  # where it stands in `rowkey`
    searched: bool
    withheld: bool  # a row can be a pregnancy's, so it has the `withheld` mark


TABLES = {
    "lab_results": Table(ALL, (), True, FIRST, True, False),
    "conditions": Table(ALL, (), True, FIRST, True, False),
    "allergies": Table(ALL, (), True, FIRST, True, False),
    "imaging_studies": Table(ALL, (), True, FIRST, True, False),
    "notes": Table(NOT_AN_AIS, (), False, NO_KEY, True, False),  # evidence names the `doc` command instead; no decision names a note
    "follow_ups": Table(ALL, ("reason",), False, FIRST, True, False),  # `reason` is what the person typed
    "med_mentions": Table(ALL, (), False, FIRST, True, False),
    "measurements": Table(NOT_A_PREGNANCYS, (), True, LATER, True, True),
    "immunizations": Table(ALL, ("given_where",), True, LATER, True, False),  # a clinic's name
    "procedures": Table(ALL, (), True, LATER, True, False),
    "family_history": Table(ALL, (), True, LATER, True, False),
    "questionnaires": Table(NOT_A_PREGNANCYS, (), True, LATER, True, True),
    "cultures": Table(NOT_A_PREGNANCYS, (), True, LATER, True, True),
    "susceptibilities": Table(NOT_A_PREGNANCYS, (), True, LATER, True, True),
    "ideas": Table(NONE, (), False, LATER, True, False),  # a guess read beside facts would pass for one
    "symptoms": Table(ALL, (), True, LATER, True, False),
}
# The order `rowkey.LATER` had in Dec 2026. A new table goes after these: in the middle, it would change the stamp of every
# older paper, and the decisions made on its rows would come loose (ARCHITECTURE 4.5).
LATER_SO_FAR = ("measurements", "immunizations", "procedures", "family_history", "questionnaires", "cultures", "susceptibilities", "ideas", "symptoms")


def _strings(module) -> set[str]:
    return {n.value for n in ast.walk(ast.parse(inspect.getsource(module))) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def test_every_record_table_is_listed():
    assert set(TABLES) == set(records.RECORD_COLUMNS), "answer the four questions for a new table here (docs/architecture/checklists.md, a record type)"


@pytest.mark.parametrize("table", TABLES)
def test_agents_see_what_the_list_says(table):
    said, name = TABLES[table], records.TABLE_NAMES.get(table, table)
    if said.agents == NONE:
        assert name not in query.READABLE and name not in query.DOC_TABLES and table in query.NOT_SHOWN
        return
    assert name in query.READABLE and name in query.DOC_TABLES
    hidden = tuple(c for c in records.RECORD_COLUMNS[table] if c not in query.READABLE[name])
    assert hidden == said.kept_back, "a column agents can't read, or a new one they can: decide it, then say so here"
    left_out = query.ROWS_LEFT_OUT.get(name)
    if said.agents == ALL:
        assert left_out is None and table not in query.NOT_SHOWN
    elif said.agents == NOT_A_PREGNANCYS:
        assert left_out == "withheld = 1" and said.withheld
    else:
        assert "authored_by" in left_out and table in query.NOT_SHOWN


@pytest.mark.parametrize("table", TABLES)
def test_evidence_reads_what_the_list_says(table):
    name = records.TABLE_NAMES.get(table, table)
    assert any(f"FROM {name} " in f"{s} " for s in _strings(evidence)) == TABLES[table].evidence


def test_rows_that_can_date_a_pregnancy_are_marked():
    assert {t for t, said in TABLES.items() if said.withheld} == set(measurements.WITHHELD_TABLES)
    for table, said in TABLES.items():
        create = (records.SCHEMA + regimen.SCHEMA).split(f"CREATE TABLE {records.TABLE_NAMES.get(table, table)} (", 1)[1].split(");", 1)[0]
        assert ("withheld INTEGER NOT NULL" in create) == said.withheld, table


def test_every_table_says_how_a_decision_finds_its_rows():
    assert {t for t, said in TABLES.items() if said.key == NO_KEY} == set(records.RECORD_COLUMNS) - set(rowkey.KEYED)
    assert {t for t, said in TABLES.items() if said.key == LATER} == set(rowkey.LATER)


def test_later_only_grows_at_its_end():
    assert rowkey.LATER[:len(LATER_SO_FAR)] == LATER_SO_FAR
    assert rowkey.LATER == LATER_SO_FAR, "a new table is last, as it should be: add it to LATER_SO_FAR"


def _searched() -> set[str]:
    """The tables search reads: given to its `_rows`, or named in its SQL. A tab with a table's name reads nothing."""
    calls = [n for n in ast.walk(ast.parse(inspect.getsource(search))) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_rows"]
    return {n.args[1].value for n in calls} | {t for s in _strings(search) for t in re.findall(r"\bFROM (\w+)", s)}


def test_search_reads_what_the_list_says():
    assert {t for t, said in TABLES.items() if said.searched} == set(TABLES) & _searched()
