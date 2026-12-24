"""The /ask-records skill: its queries run, and it reaches the records only through commands the owner cleared."""

import re
from pathlib import Path
from typing import get_args

from diagnoser import contract, query, rebuild
from test_query import qfx  # noqa: F401  (a fixture)

ROOT = Path(__file__).parents[1]
SKILL = (ROOT / ".claude" / "skills" / "ask-records" / "SKILL.md").read_text(encoding="utf-8")
QUERIES = re.findall(r"```sql\n(.*?)```", SKILL, re.DOTALL)


def test_every_query_in_the_skill_runs(qfx, run):  # noqa: F811
    assert len(QUERIES) == 2
    for sql in (*QUERIES, "SELECT token FROM profiles", "SELECT count(*) FROM documents WHERE profile_id IS NULL"):
        code, out, err = run(qfx.ctx, "query", sql)
        assert code == 0, err
    code, out, _ = run(qfx.ctx, "query", QUERIES[1])
    assert "verified" in out


def test_the_columns_the_skill_names_are_readable():
    for table, columns in {
        "lab_results": ("analyte_raw", "loinc", "value_raw", "unit_raw", "ref_text", "flag", "duplicate_of", "collected_at", "page", "line"),
        "notes": ("text",), "home_readings": ("measured_at",), "record_med_mentions": ("name_raw",),
        "immunizations": ("status",), "procedures": ("status",), "family_history": ("status",),
    }.items():
        assert set(columns) <= set(query.READABLE[table]), table
    assert "name" not in query.READABLE["regimen_items"]  # the skill sends the owner to the Medications page for names


def test_the_skill_explains_every_status():
    listed = re.search(r"status TEXT NOT NULL CHECK \(status IN \(([^)]*)\)\)", rebuild.SCHEMA).group(1)
    assert all(f"`{s}`" in SKILL for s in re.findall(r"'(\w+)'", listed))
    for row, happened in ((contract.ImmunizationRow, "given"), (contract.ProcedureRow, "done"), (contract.FamilyHistoryRow, "present")):
        assert happened in get_args(row.model_fields["status"].annotation) and f"`{happened}`" in SKILL


def test_it_uses_only_cleared_commands():
    used = set(re.findall(r"uv run diagnoser (\w+)", SKILL))
    assert used == {"query", "doc"}
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    cleared = agents.split("only the ones the owner has cleared", 1)[1].split("The file tools", 1)[0]
    assert all(f"`{c}`" in cleared for c in used)
