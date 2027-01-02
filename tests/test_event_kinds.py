"""Every kind of entry the log can hold is in `event_kinds.KINDS`, and the code treats each one as that list says
(ARCHITECTURE 5.3 and 5.4; docs/architecture/checklists.md, "An event kind").

`conftest.py` checks the other half while the whole suite runs: an entry of a kind the list lacks fails its test."""

import ast
import importlib
import re
from functools import cache
from pathlib import Path

import pytest
from event_kinds import HIDDEN, KINDS, MADE_UP, NAMED, NO_WORDS, OTHERS, RENAMED, TYPED, why_not

from diagnoser import allergy_log, evidence, phone, query, set_ranges, untraced

SRC = Path(__file__).resolve().parents[1] / "src" / "diagnoser"
ONLY_A_KEY = {"map_removed", "loinc_auto_undone"}  # their only words are a test's name in `key`, which is never read as an allergy
# A fault today: a lab named "... Allergy ..." could hold back "No known allergies". The list may only get shorter.
TAKEN_FOR_THEIRS = {"auto_read_allowed"}


def _strings_in(node: ast.expr, module) -> list[str]:
    """What an expression can be, read from the module's own constants. Empty when only a run can say."""
    if isinstance(node, ast.IfExp):
        return [*_strings_in(node.body, module), *_strings_in(node.orelse, module)]
    try:
        value = eval(compile(ast.Expression(node), "<kind>", "eval"), dict(vars(module)))
    except Exception:
        return []
    return [value] if isinstance(value, str) else []


@cache
def _modules() -> dict:
    out = {}
    for path in sorted(SRC.rglob("*.py")):
        if path.name not in ("__init__.py", "__main__.py"):
            name = ".".join(path.relative_to(SRC).with_suffix("").parts)
            out[name] = (importlib.import_module(f"diagnoser.{name}"), ast.parse(path.read_text(encoding="utf-8")))
    return out


def _written(module, tree: ast.AST) -> set[str]:
    """The kinds a module writes: the first argument of `events.new`, and `kind` beside an `id` and a `ts`."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.args and ast.unparse(node.func).endswith("events.new"):
            found.update(_strings_in(node.args[0], module))
        elif isinstance(node, ast.Dict):
            fields = {k.value: v for k, v in zip(node.keys, node.values, strict=False) if isinstance(k, ast.Constant)}
            if {"id", "ts", "kind"} <= set(fields):
                found.update(_strings_in(fields["kind"], module))
    return found


def _spoken_of(module, tree: ast.AST) -> set[str]:
    """Every kind a module names, spelled out or through a constant of its own or another module's."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.update(KINDS.keys() & set(re.findall(r"[a-z_]+", node.value)))  # in SQL too
        elif isinstance(node, (ast.Name, ast.Attribute)):
            try:
                value = eval(compile(ast.Expression(node), "<name>", "eval"), dict(vars(module)))
            except Exception:
                continue
            for v in value if isinstance(value, (tuple, list, set, frozenset, dict)) else (value,):
                if isinstance(v, str) and v in KINDS:
                    found.add(v)
    return found


def test_every_kind_the_code_writes_is_listed():
    written = {kind: name for name, (module, tree) in _modules().items() for kind in _written(module, tree)}
    assert len(written) > 80  # the search still finds them
    missing = {k: name for k, name in written.items() if k not in KINDS and k not in MADE_UP}
    assert not missing, "add each to tests/event_kinds.py (docs/architecture/checklists.md, An event kind)"


def test_a_kind_is_seen_however_it_is_written():
    module = importlib.import_module("diagnoser.followups")
    code = "KIND2 = 1\nevents.new(KIND, a=1)\nx = {'id': 1, 'ts': 2, 'kind': 'made_up'}\nevents.new('a' if x else 'b')\n"
    assert _written(module, ast.parse(code)) == {module.KIND, "made_up", "a", "b"}


@pytest.mark.parametrize("kind", KINDS)
def test_the_module_named_as_its_reader_knows_the_kind(kind):
    module, tree = _modules()[KINDS[kind].read_by]
    assert kind in _spoken_of(module, tree)


def _listed(field: str, *values) -> set[str]:
    return {k for k, v in KINDS.items() if getattr(v, field) in values}


def test_agents_see_each_kind_as_the_list_says():
    """`query`'s own SQL, run over one entry of every kind."""
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE events (id, profile_id, machine, day, seq, kind)")
    conn.executemany("INSERT INTO events VALUES (?, 1, 'desktop', '2026-01-01', ?, ?)", [(n, n, k) for n, k in enumerate(KINDS)])
    seen = conn.execute(f"SELECT rowid - 1, {query.COPIED_AS['events', 'kind']} FROM events WHERE NOT ({query.ROWS_LEFT_OUT['events']})").fetchall()
    names = list(KINDS)
    shown = {names[at]: said for at, said in seen}
    assert set(KINDS) - shown.keys() == _listed("agents", HIDDEN)
    assert {k for k, said in shown.items() if said == query.SET_RANGE_DECISION} == _listed("agents", RENAMED) == set(set_ranges.EVENT_KINDS)
    assert {k for k, said in shown.items() if said == k} == _listed("agents", NAMED)


def test_evidence_is_refused_for_exactly_the_kinds_the_list_says():
    assert set(evidence.WATCHED) == {k for k, v in KINDS.items() if v.evidence}


def test_every_group_of_kinds_in_the_code_is_of_listed_kinds():
    for group in (phone.PHONE_KINDS, untraced.KINDS, allergy_log._NOT_THEIRS, evidence.WATCHED):
        assert set(group) <= KINDS.keys()


def test_words_that_arent_the_persons_never_count_as_an_allergy_they_typed():
    """Such words would hold back "No known allergies" (`allergy_log._NOT_THEIRS`)."""
    assert _listed("words", OTHERS) - ONLY_A_KEY - allergy_log._NOT_THEIRS == TAKEN_FOR_THEIRS
    assert "key" in allergy_log._NOT_WORDS
    mended = {"lab_key", "model"} <= allergy_log._NOT_WORDS
    assert mended != bool(TAKEN_FOR_THEIRS), "mended: move auto_read_allowed from TAKEN_FOR_THEIRS to ONLY_A_KEY"


def test_an_entry_the_list_does_not_describe_fails_the_test_that_writes_it():
    assert "isn't in" in why_not({"kind": "made_up"}) and not why_not({"kind": None})
    assert "holds words" in why_not({"kind": "checkin_retracted", "ts": "x", "more": [{"reason": "typed by mistake"}]})
    assert not why_not({"kind": "issue_closed", "reason": "got better"})


def test_every_module_writes_through_the_checked_append():
    """`conftest.py` checks an entry by standing in for `events.append`."""
    from conftest import _append_known

    held = {name: vars(module)[found] for name, (module, _tree) in _modules().items() for found in ("append", "append_event")
            if getattr(vars(module).get(found), "__module__", None) in ("diagnoser.events", "conftest")}
    assert held and all(f.__name__ == _append_known.__name__ for f in held.values())


def test_the_list_uses_its_own_words():
    for kind, v in KINDS.items():
        assert re.fullmatch(r"[a-z][a-z_]+", kind)
        assert v.words in (TYPED, OTHERS, NO_WORDS) and v.agents in (NAMED, RENAMED, HIDDEN) and isinstance(v.evidence, bool), kind
