"""Repo-level checks: export-ignore, ignore rules, and nothing personal in the code (PLAN §6 M0)."""

import re
import shutil
import subprocess
import tarfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          check=True, capture_output=True)


def test_export_ignore_keeps_plans_out_of_git_archive(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    shutil.copy(REPO / ".gitattributes", repo / ".gitattributes")
    for rel in ("README.md", "PLAN.md", "docs/plans/handoff.md", "docs/owner/notes.md", "docs/user/setup.md", "src/x.py"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "x", "--no-verify")
    out = tmp_path / "a.tar"
    _git(repo, "archive", "--format=tar", "-o", str(out), "HEAD")
    with tarfile.open(out) as tar:
        names = set(tar.getnames())
    assert {"README.md", "docs/user/setup.md", "src/x.py"} <= names
    assert not any(n == "PLAN.md" or n.startswith(("docs/plans", "docs/owner")) for n in names)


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
