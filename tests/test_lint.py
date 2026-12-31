"""The lint (`[tool.ruff]` in pyproject.toml) is part of the suite, so `uv run pytest` is still the whole Python gate."""

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _ruff(*args, stdin=None):
    return subprocess.run([sys.executable, "-m", "ruff", "check", "--no-cache", "--output-format", "concise", *args],
                          cwd=REPO, input=stdin, capture_output=True, text=True, encoding="utf-8")


def test_the_code_passes_the_lint():
    done = _ruff(".")
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_lint_refuses_a_name_that_is_never_defined():
    done = _ruff("--stdin-filename", "src/diagnoser/example.py", "-", stdin="def f():\n    return never_defined\n")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "F821" in done.stdout
