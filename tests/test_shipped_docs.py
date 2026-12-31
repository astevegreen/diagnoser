"""What a person reads in the documents that ship: where their papers go (ARCHITECTURE 5.1), and links that lead somewhere.

CI skips the tests for a change to notes alone (`tools/ci-docs-only.mjs`), so a bad link in one of the smaller documents
shows on `main`'s own run. README.md and setup-windows.md always get the full run."""

import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
README, GUIDE = REPO / "README.md", REPO / "docs" / "setup-windows.md"

# Today's faults (Dec 2026). They may only get fewer: never add one, and take one out when it is mended.
ONLY_IN_THE_README: list[str] = []  # words of the README's list that the setup guide leaves out
LINKS_TO_UNSHIPPED: set[tuple[str, str]] = set()


def _lines(text: str, start: str, end: str, mark: str) -> list[str]:
    part = text.split(start, 1)[1].split(end, 1)[0]
    return [line.strip().removeprefix(mark) for line in part.splitlines() if line.strip().startswith(mark)]


def test_both_lists_of_what_leaves_the_computer_agree():
    readme = _lines(README.read_text(encoding="utf-8"), "\n## Where your papers go\n", "\n## ", "> - ")
    guide = _lines(GUIDE.read_text(encoding="utf-8"), "\n3. **Know where the data goes:**\n", "\n## ", "- ")
    assert len(readme) >= 7 and readme[-1].startswith("Everything else stays")
    said = "\n".join(readme)
    for words in ONLY_IN_THE_README:
        assert said.count(words) == 1 and words not in "\n".join(guide), f"mended: take {words!r} out of ONLY_IN_THE_README"
        said = said.replace(words, "")
    assert said.splitlines() == guide, "README.md and section 3 of docs/setup-windows.md must list the same things, word for word (ARCHITECTURE 5.1)"


def _shipped() -> set[str]:
    """Every file of the repo that goes into a download (`.gitattributes`: no `export-ignore`)."""
    files = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"], check=True, capture_output=True).stdout
    said = subprocess.run(["git", "-C", str(REPO), "check-attr", "-z", "--stdin", "export-ignore"], input=files, check=True, capture_output=True).stdout
    parts = said.decode("utf-8").split("\0")
    held = {path for path, _attr, value in zip(parts[::3], parts[1::3], parts[2::3], strict=False) if value == "set"}
    return {f for f in files.decode("utf-8").split("\0") if f and f not in held}


def links(text: str) -> list[str]:
    """The files a Markdown page links to, without web addresses, places on the page and examples in code."""
    text = re.sub(r"^\s*```.*?^\s*```", "", text, flags=re.M | re.S)
    text = re.sub(r"`[^`\n]*`", "", text)
    found = re.findall(r"\]\(<?([^)\s>]+)", text) + re.findall(r"^\[[^\]]+\]:\s*(\S+)", text, re.M) + re.findall(r"""(?:href|src)=["']([^"']+)""", text)
    return [t.partition("#")[0] for t in found if not re.match(r"[a-z][a-z0-9+.-]*:|#", t, re.I)]


def test_no_shipped_page_links_to_one_that_is_not():
    shipped = _shipped()
    folders = {p.as_posix() for f in shipped for p in Path(f).parents}
    pages = sorted(f for f in shipped if f.endswith(".md"))
    assert {"README.md", "ARCHITECTURE.md", "docs/setup-windows.md"} <= set(pages) and "PLAN.md" not in shipped
    bad = set()
    for page in pages:
        path = REPO / page
        for target in links(path.read_text(encoding="utf-8")):
            there = (path.parent / target).resolve()
            rel = there.relative_to(REPO).as_posix() if there.is_relative_to(REPO) else str(target)
            if rel not in shipped and rel not in folders:
                bad.add((page, rel))
    assert bad == LINKS_TO_UNSHIPPED, "a shipped page links to a file that a download doesn't hold, or a listed link is mended: then take it out"


def test_every_way_of_linking_is_seen():
    text = "[a](x.md#p) [b](<y.md>) [c](https://e.org/z.md) [d](#here) `[e](code.md)`\n```\n[f](fence.md)\n```\n[g]: w.md\n<img src=\"p.png\">\n"
    assert links(text) == ["x.md", "y.md", "w.md", "p.png"]
