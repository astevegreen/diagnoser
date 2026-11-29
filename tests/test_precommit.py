"""The pre-commit guard blocks data files and data paths (PLAN §6 M0, §7 Guards)."""

import subprocess
from pathlib import Path

import pytest

from diagnoser.guard.precommit import check_staged, owner_needles, path_reason


@pytest.mark.parametrize(
    "path",
    [
        "labs.pdf", "docs/Scan.PDF", "cache/health.sqlite", "x.csv", "events.jsonl", "a.tsv", "b.db",
        "private/identities.json", "src/verified/pa/0123456789abcdef.json", ".local/machine.toml",
        "raw/pa1/notes.txt", "backup.tar.age", "inbox/log.gsheet", ".claude/settings.local.json", ".agents/hooks.json",
    ],
)
def test_data_paths_are_blocked(path):
    assert path_reason(path)


@pytest.mark.parametrize("path", ["README.md", "src/diagnoser/cli.py", "tests/test_layout.py", "pyproject.toml", "docs/user/setup.md"])
def test_code_paths_pass(path):
    assert path_reason(path) is None


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    return r


def test_staged_data_files_and_owner_strings_are_blocked(repo, tmp_path):
    home = tmp_path / "home" / "testuser"
    (repo / "ok.py").write_text("print('hello')\n", encoding="utf-8")
    (repo / "labs.pdf").write_bytes(b"%PDF-1.7")
    (repo / "private").mkdir()
    (repo / "private" / "x.json").write_text("{}", encoding="utf-8")
    (repo / "leak.md").write_text(f"see {home}\\My Drive\n", encoding="utf-8")
    (repo / "user.md").write_text("ask testuser about it\n", encoding="utf-8")
    _git(repo, "add", "-A")
    blocked = dict(check_staged(repo, owner_needles(home, "testuser", [])))
    assert set(blocked) == {"labs.pdf", "private/x.json", "leak.md", "user.md"}


def test_installed_hook_blocks_a_commit(repo, tmp_path):
    """The generated script, installed in a real repo, makes `git commit` fail on a data file."""
    import sys

    from diagnoser.guard.rules import precommit_script

    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text(precommit_script(Path(sys.executable)), encoding="utf-8", newline="\n")
    (repo / "labs.csv").write_text("a,b\n", encoding="utf-8")
    _git(repo, "add", "labs.csv")
    proc = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "labs.csv" in proc.stderr
