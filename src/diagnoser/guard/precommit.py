"""The pre-commit guard: blocks data files and data paths (PLAN §6, M0).

Blocked:
- data files: *.pdf, *.sqlite, *.csv, *.jsonl, *.tsv, plus *.sqlite3, *.db,
  *.gsheet, *.age, *.fit, *.tcx and *.gpx;
- data paths: any path with a managed-folder component (private/, staging/,
  verified/, events/, ...), `.local/` or `raw/`;
- machine-specific generated files (.claude/settings.local.json, .agents/hooks.json);
- text that contains this machine's home folder, Windows user name, or any
  path from machine.toml.

Synthetic fixtures are generated at test time, so nothing is exempt.
`git commit --no-verify` skips it; that is the owner's call.

CI runs the path rule alone (`--paths`, NUL-separated names on stdin) over
each change's files, so a bypassed hook is still caught there. The content
rule needs this machine's config, so only the hook runs it.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

from diagnoser.layout import MANAGED

DATA_EXTENSIONS = (
    ".pdf", ".sqlite", ".sqlite3", ".db", ".csv", ".jsonl", ".tsv", ".gsheet", ".age", ".fit", ".tcx", ".gpx",
    ".docx", ".xlsx", ".xls", ".rtf", ".odt",
    ".heic", ".heif", ".tif", ".tiff",  # a phone's photos and scans; the page and the docs use PNG, JPG and HTML
)
DATA_DIRS = frozenset(MANAGED) | {".local", "raw"}
MACHINE_FILES = frozenset({".claude/settings.local.json", ".agents/hooks.json"})


def path_reason(path: str) -> str | None:
    p = PurePosixPath(path.replace("\\", "/"))
    if p.as_posix() in MACHINE_FILES:
        return "machine-specific generated file"
    if p.suffix.lower() in DATA_EXTENSIONS:
        return f"data file ({p.suffix.lower()})"
    for part in p.parts[:-1]:
        if part.lower() in DATA_DIRS:
            return f"data path ({part}/)"
    return None


def owner_needles(home: Path, user: str | None, extra_paths: list[Path]) -> list[tuple[str, re.Pattern]]:
    """Strings that must never be committed: this machine's home, user name and configured paths."""
    needles: list[tuple[str, re.Pattern]] = []
    for label, path in [("home folder", home), *[("configured path", p) for p in extra_paths]]:
        s = str(path).rstrip("\\/")
        if len(s) < 4:
            continue
        forms = {s, s.replace("\\", "/"), s.replace("\\", "\\\\")}
        drive, rest = os.path.splitdrive(s)
        if len(drive) == 2:
            forms.add(f"/{drive[0].lower()}{rest.replace(chr(92), '/')}")
        needles.append((label, re.compile("|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True)), re.I)))
    if user and len(user) >= 3:
        needles.append(("Windows user name", re.compile(rf"(?<![A-Za-z0-9]){re.escape(user)}(?![A-Za-z0-9])", re.I)))
    return needles


def content_reason(data: bytes, needles) -> str | None:
    if b"\0" in data[:8192]:
        return None
    text = data.decode("utf-8", errors="ignore")
    for label, rx in needles:
        if rx.search(text):
            return f"contains this machine's {label}"
    return None


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def staged(repo: Path) -> list[str]:
    out = _git(repo, "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR")
    return [p for p in out.decode("utf-8", errors="replace").split("\0") if p]


def check_staged(repo: Path, needles) -> list[tuple[str, str]]:
    blocked = []
    for path in staged(repo):
        reason = path_reason(path)
        if reason is None:
            reason = content_reason(_git(repo, "show", f":{path}"), needles)
        if reason:
            blocked.append((path, reason))
    return blocked


def check_paths(paths: list[str]) -> list[tuple[str, str]]:
    """The path rule over a list of repo-relative paths: (path, reason) for each blocked one."""
    return [(p, r) for p in paths if p and (r := path_reason(p))]


def ci_main(stdin: bytes) -> int:
    """`--paths`: the path rule over NUL-separated names, as `git diff --name-only -z` prints them."""
    blocked = check_paths(stdin.decode("utf-8", errors="replace").split("\0"))
    for path, reason in blocked:
        sys.stderr.write(f"blocked: {path}: {reason}\n")
    if blocked:
        sys.stderr.write(f"The data path guard blocked {len(blocked)} file(s) (diagnoser.guard.precommit).\n")
    return 1 if blocked else 0


def main(argv: list[str] | None = None) -> int:
    from diagnoser.config import Context

    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--paths"]:
        return ci_main(sys.stdin.buffer.read())

    ctx = Context.discover()
    # git runs the hook from the top of the work tree being committed.
    repo = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").decode().strip())
    try:
        cfg = ctx.load()
    except Exception:
        cfg = None
    paths = []
    if cfg is not None:
        paths = [p for p in [cfg.data_root, cfg.genome_reports, *cfg.raw_roots.values(), *cfg.extra_denied] if p]
    user = os.environ.get("USERNAME") or ctx.home.name
    blocked = check_staged(repo, owner_needles(ctx.home, user, paths))
    if not blocked:
        return 0
    sys.stderr.write("Diagnoser pre-commit guard blocked this commit:\n")
    for path, reason in blocked:
        sys.stderr.write(f"  {path}: {reason}\n")
    sys.stderr.write("Unstage these files (git restore --staged <file>).\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
