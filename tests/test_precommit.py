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


# ---- the CI step: the path rule alone over a change's files ---------------------------


def test_ci_path_rule_passes_code_and_blocks_data(capsys):
    from diagnoser.guard.precommit import ci_main

    assert ci_main(b"src/diagnoser/cli.py\0tests/test_cli.py\0") == 0
    names = "src/ok.py\0verified/pa/0123456789abcdef.json\0docs/scan.pdf\0raw/notes.txt\0Clínica/x.py\0"
    assert ci_main(names.encode("utf-8")) == 1
    err = capsys.readouterr().err
    assert "verified/pa/0123456789abcdef.json: data path (verified/)" in err
    assert "docs/scan.pdf: data file (.pdf)" in err and "raw/notes.txt: data path (raw/)" in err
    assert "src/ok.py" not in err and "3 file(s)" in err


def test_ci_step_runs_the_path_rule_with_two_commits_of_history():
    from pathlib import Path

    ci = (Path(__file__).parents[1] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "fetch-depth: 2" in ci
    assert "git diff --name-only -z --diff-filter=ACMRT HEAD^1 HEAD | uv run" in ci
    assert "diagnoser.guard.precommit --paths" in ci


def test_ci_runs_the_path_rule_on_every_change_even_docs_only():
    """The docs-only fast path skips the test steps, never the guard (owner, 4 Dec 2026)."""
    from pathlib import Path

    ci = (Path(__file__).parents[1] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    guard = ci.split("- name: Data path guard", 1)[1].split("- name:", 1)[0]
    assert "if:" not in guard
    assert ci.count("if: steps.changes.outputs.docs_only != 'true'") == 2
    classify = ci.split("- name: Classify change", 1)[1].split("- name:", 1)[0]
    assert "if: github.event_name == 'pull_request'" in classify  # pushes to main always run everything


def test_the_module_reads_paths_from_stdin_as_ci_runs_it():
    import sys

    cmd = [sys.executable, "-m", "diagnoser.guard.precommit", "--paths"]
    blocked = subprocess.run(cmd, input=b"src/x.py\0verified/x.json\0", capture_output=True)
    assert blocked.returncode == 1 and b"verified/x.json" in blocked.stderr
    assert subprocess.run(cmd, input=b"src/x.py\0", capture_output=True).returncode == 0


def test_every_tracked_file_passes_the_path_rule():
    import subprocess
    from pathlib import Path

    from diagnoser.guard.precommit import check_paths

    out = subprocess.run(["git", "ls-files", "-z"], cwd=Path(__file__).parents[1], capture_output=True, check=True).stdout
    assert check_paths(out.decode("utf-8").split("\0")) == []
