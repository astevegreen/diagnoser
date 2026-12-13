"""Repo-level checks: export-ignore, ignore rules, and nothing personal in the code (PLAN §6 M0)."""

import ast
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# Spelled in two parts: CI skips the tests for a docs-only change unless a test names the doc (tools/ci-docs-only.mjs),
# and this test only plants a file of that name.
FOLLOW_UPS = "docs/follow-ups" + ".md"


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          check=True, capture_output=True)


def test_export_ignore_keeps_plans_out_of_git_archive(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    shutil.copy(REPO / ".gitattributes", repo / ".gitattributes")
    for rel in ("README.md", "PLAN.md", "docs/plans/handoff.md", "docs/owner/notes.md", FOLLOW_UPS,
                "docs/user/setup.md", "src/x.py"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "x", "--no-verify")
    out = tmp_path / "a.tar"
    _git(repo, "archive", "--format=tar", "-o", str(out), "HEAD")
    with tarfile.open(out) as tar:
        names = set(tar.getnames())
    assert {"README.md", "docs/user/setup.md", "src/x.py"} <= names
    assert not any(n in ("PLAN.md", FOLLOW_UPS) or n.startswith(("docs/plans", "docs/owner")) for n in names)


def test_gitignore_covers_machine_files():
    text = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    for line in (".local/", ".claude/settings.local.json", ".agents/hooks.json", ".handoff/", ".claude/worktrees/"):
        assert line in text


def test_no_owner_specifics_in_code():
    """No user names, home paths or drive mirrors written into code or tests."""
    home = re.compile(r"(?i)c:[\\/]+users[\\/]+(?!testuser|x\b|<)[a-z]")
    email = re.compile(r"[\w.+-]+@(?!example\.(?:com|org)\b)[\w-]+\.[a-z]{2,}", re.I)
    for path in [*REPO.joinpath("src").rglob("*.py"), *REPO.joinpath("tests").rglob("*.py")]:
        text = path.read_text(encoding="utf-8")
        assert not home.search(text), path.name
        assert not email.search(text), path.name


# A hint that tells the owner what to type: `diagnoser …`, <code>diagnoser …, "run diagnoser …".
# `diagnoser` is on PATH only inside the venv, so a bare one fails in the owner's terminal.
HINT = re.compile(r"(?:`|<code>|<pre>|\(|(?<!uv )\b[Rr]un |\bwith )diagnoser [a-z]")


def _owner_strings():
    """(where, text) for every string the code can show: constants outside docstrings, and template lines."""
    src = REPO / "src" / "diagnoser"
    for path in src.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                yield f"{path.relative_to(src).as_posix()}:{node.lineno}", node.value
    for path in sorted((src / "serve" / "templates").glob("*.html")):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            yield f"{path.relative_to(src).as_posix()}:{n}", line


def test_command_hints_say_uv_run():
    """Every command the owner is told to run starts `uv run diagnoser`, as the page's run step does."""
    from diagnoser.guard.rules import PRECOMMIT_MARK  # identifies an installed hook, so it never changes

    assert HINT.search("then run `diagnoser inventory`") and not HINT.search("run `uv run diagnoser inventory`")
    bad = [where for where, text in _owner_strings() if text != PRECOMMIT_MARK and HINT.search(text)]
    assert not bad, bad


def test_no_page_template_sends_the_reader_to_a_terminal_without_naming_a_button():
    """An empty state or hint that says "in a terminal" must also name the page button that does the thing.

    The commands that only a terminal can run (`init`, `backup --new-key`, the tour start) are exempt.
    """
    root = Path(__file__).resolve().parent.parent / "src" / "diagnoser" / "serve" / "templates"
    buttons = ("Update database", "Scan record folders", "Import inbox", "Extract new files", "Look up medication names", "Mappings")
    terminal_only = ("diagnoser init", "backup --new-key", "serve --fixtures")
    bad = []
    for path in sorted(root.glob("*.html")):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if "terminal" not in line.lower() or "Terminal:" in line:
                continue
            if any(t in line for t in terminal_only) or any(b in line for b in buttons):
                continue
            bad.append(f"{path.name}:{n}")
    assert not bad, bad
