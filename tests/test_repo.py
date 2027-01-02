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


RULE_DOCS = ("ARCHITECTURE.md", "docs/architecture/checklists.md", "docs/decisions/README.md")


def test_the_rule_documents_ship_and_name_only_what_exists():
    """A rule that names a test, a page, a section or a `module.name` that is gone would say it is held when nothing holds it."""
    def ignored(rel):
        out = subprocess.run(["git", "-C", str(REPO), "check-attr", "export-ignore", "--", rel], check=True, capture_output=True, text=True)
        return out.stdout.strip().endswith(": set")

    def anchors(path):
        heads = re.findall(r"^#+ (.+)$", path.read_text(encoding="utf-8"), re.M)
        return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in heads}

    for rel in RULE_DOCS:
        path = REPO / rel
        text = path.read_text(encoding="utf-8")
        assert not ignored(rel), rel
        for name in re.findall(r"\btest_\w+\.py\b", text):
            assert (REPO / "tests" / name).is_file(), f"{rel} names {name}"
        for module, name in re.findall(r"`([a-z]\w*)\.(\w+)`", text):
            if module.startswith("test_"):
                continue
            source = REPO / "src" / "diagnoser" / f"{module}.py"
            assert source.is_file(), f"{rel} names {module}.{name}"
            assert name == "py" or re.search(rf"\b{name}\b", source.read_text(encoding="utf-8")), f"{rel} names {module}.{name}"
        for target in re.findall(r"\]\(([^)\s]+)\)", text):
            file, _, anchor = target.partition("#")
            linked = (path.parent / file).resolve() if file else path
            assert linked.is_file(), f"{rel} links to {target}"
            assert not ignored(linked.relative_to(REPO).as_posix()), f"{rel} links to {target}, which isn't shipped"
            assert not anchor or anchor in anchors(linked), f"{rel} links to {target}"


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


def _terminal_hints_without_a_button(lines):
    """Lines that send the reader to a terminal, or say `uv run diagnoser import|rebuild|extract|inventory`, with no page button named."""
    buttons = ("Update database", "Scan record folders", "Import inbox", "Read new papers", "Look up medication names",
               "Re-extract with the current mapping", "Re-read this note")
    terminal_only = ("diagnoser init", "backup --new-key", "serve --fixtures", "diagnoser doc")
    cmd = re.compile(r"diagnoser (?:import|rebuild|extract|inventory)\b")
    for n, line in lines:
        if "terminal" not in line.lower() and not cmd.search(line):
            continue
        if any(t in line for t in terminal_only) or any(b in line for b in buttons):
            continue
        yield n


def test_no_page_template_sends_the_reader_to_a_terminal_without_naming_a_button():
    """A banner or hint that says "terminal", or tells the reader to run import, rebuild, extract or inventory, names the page button too.

    The commands that only a terminal can run (`init`, `backup --new-key`, the tour start, review_ai's agent text) are exempt.
    A "(Terminal: ...)" footnote counts only when its own line also names the button.
    """
    root = Path(__file__).resolve().parent.parent / "src" / "diagnoser" / "serve" / "templates"
    bad = [
        f"{path.name}:{n}"
        for path in sorted(root.glob("*.html"))
        for n in _terminal_hints_without_a_button(enumerate(path.read_text(encoding="utf-8").splitlines(), start=1))
    ]
    assert not bad, bad


def test_the_terminal_check_catches_the_old_banners():
    old = [
        (1, "There is no cache yet. Run <code>uv run diagnoser rebuild</code> in a terminal, then reload this page."),
        (2, "then run <code>uv run diagnoser import</code> and <code>uv run diagnoser rebuild</code>."),
        (3, "Press Update database on Setup. (Terminal: <code>uv run diagnoser rebuild</code>.)"),
    ]
    assert list(_terminal_hints_without_a_button(old)) == [1, 2]


def test_setup_links_in_templates_and_flash_texts_name_a_real_step():
    from diagnoser.serve.messages import MESSAGES as app_messages

    here = Path(__file__).resolve().parent.parent / "src" / "diagnoser"
    ids = set(re.findall(r'^\s+id="([a-z_]+)",$', (here / "setup_checklist.py").read_text(encoding="utf-8"), re.M))
    assert {"inventory", "extract_review", "import_rebuild"} <= ids
    templates = "".join(p.read_text(encoding="utf-8") for p in sorted((REPO / "src/diagnoser/serve/templates").glob("*.html")))
    assert 'id="update-database"' in templates and '#step-import_rebuild">Update database' not in templates
    texts = [p.read_text(encoding="utf-8") for p in sorted((here / "serve" / "templates").glob("*.html"))]
    texts += [t for _, t in app_messages.values()]
    texts += [(here / "serve" / f).read_text(encoding="utf-8") for f in ("app.py", "home_page.py", "inventory_page.py", "issues_phone.py", "medicines_page.py", "messages.py", "nav.py",
                                                                      "page_base.py", "review_page.py", "review_rows_page.py", "settings_page.py", "source_pages.py", "trends_page.py")]
    linked = {m for t in texts for m in re.findall(r"/setup#step-([a-z_]+)", t)}
    assert linked and linked <= ids, linked - ids


def test_flash_texts_name_the_button_not_the_command():
    from diagnoser.serve.messages import MESSAGES as app_messages
    from diagnoser.serve.possibilities import MESSAGES as poss_messages

    assert "Update database on Setup" in app_messages["dedup"][1] and "diagnoser" not in app_messages["dedup"][1]
    assert "rebuild" not in poss_messages["exclusion_added"][1]
