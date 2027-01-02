"""CI runs the suite in parts, side by side (`--part`, tests/conftest.py), and one job named `test` decides."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import _part, in_part, pytest_collection_modifyitems

CI = (Path(__file__).parents[1] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_the_parts_hold_every_test_once_and_share_the_slow_ones(n):
    tests = [(f"tests/test_{i % 7}.py::test_{i}", i % 9 == 0) for i in range(100)]
    slow = {i for i, s in tests if s}
    parts = [in_part(tests, k, n) for k in range(1, n + 1)]
    assert sorted(i for p in parts for i in p) == sorted(i for i, _ in tests)
    assert max(len(p & slow) for p in parts) - min(len(p & slow) for p in parts) <= 1
    assert parts == [in_part(tests[::-1], k, n) for k in range(1, n + 1)]  # whatever order they were collected in


def test_the_option_trims_what_pytest_runs_to_its_part():
    items = [SimpleNamespace(nodeid=f"t::{i}", get_closest_marker=lambda name, i=i: name if i % 4 == 0 else None) for i in range(20)]
    ran = []
    for part in [(1, 3), (2, 3), (3, 3)]:
        left, mine = [], list(items)
        hook = SimpleNamespace(pytest_deselected=lambda items: left.extend(items))  # noqa: B023 - called before the loop moves on
        pytest_collection_modifyitems(SimpleNamespace(getoption=lambda name: part, hook=hook), mine)  # noqa: B023 - called before the loop moves on
        assert 6 <= len(mine) <= 7 and len(mine) + len(left) == 20
        ran += [item.nodeid for item in mine]
    assert sorted(ran) == sorted(item.nodeid for item in items)


@pytest.mark.parametrize("text", ["0/3", "4/3", "1", "1/0", "a/b", ""])
def test_a_part_that_does_not_exist_is_refused(text):
    with pytest.raises(pytest.UsageError):
        _part(text)


def test_ci_lists_every_part_and_splits_by_how_many_it_lists():
    parts = [int(p) for p in re.search(r"^ +part: \[(.+)\]$", CI, re.MULTILINE)[1].split(",")]
    assert parts == list(range(1, len(parts) + 1))
    assert "--part ${{ matrix.part }}/${{ strategy.job-total }}" in CI


def test_one_listed_part_runs_the_tool_tests():
    step = CI.split("- name: Run tool and hook tests", 1)[1].split("\n\n", 1)[0]
    assert "&& matrix.part == 1\n" in step  # the parts count up from 1, so there is always one
    assert CI.count("run: node --test") == 1


def test_the_required_job_runs_whatever_happens_and_passes_only_when_every_part_did():
    job = CI.split("\n  test:\n", 1)[1]
    assert "    needs: part\n" in job
    assert "    if: always()\n" in job
    assert "RESULT: ${{ needs.part.result }}" in job
    assert 'test "$RESULT" = success' in job
