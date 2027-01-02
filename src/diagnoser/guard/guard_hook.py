"""The PreToolUse hook for Claude Code and Antigravity: what it checks and how it answers.

    python -I ~/.config/diagnoser-guard/guard_hook.py claude|antigravity

`guard --apply-global` installs that copy of this file, with INSTALLED filled in, and it runs under the system
Python. So this file imports only the standard library, and keeps to syntax that Python 3.8 reads. In this repo
hook.py runs it on machine.toml instead.

Claude Code runs it for `Bash|PowerShell`, Antigravity for every tool. Both read the hook payload from stdin and
deny a call that names a denied path. Both fail closed: an unreadable payload or a broken machine.toml denies the
call. The reason names only labels, never paths.

- Claude Code: deny by exit 2, reason on stderr; `onFailure: "block"` covers crashes.
- Antigravity: print {"decision": "deny"|"allow", "reason": ...}; a crash still
  prints a deny, because its failure behaviour isn't documented.

Text is normalized (NFC, lowercase, `\\` to `/`, escaped spaces unescaped),
then checked for each denied path in several spellings:

- the absolute path without its drive letter, which also covers `C:\\...`,
  Git Bash's `/c/...` and WSL's `/mnt/c/...`;
- the path's last two components (`my drive/diagnoser`), which covers `~`,
  `$HOME`, `$env:USERPROFILE` and `%USERPROFILE%` forms, unless that suffix is
  part of the repo's own path;
- environment-variable forms for paths under the home or app-data folders;
- for `.local/`, any relative spelling (`.local`, `./.local`, `..\\.local`);
- every token resolved against the working directory, which catches `..` walks.

A guardrail, not a boundary: globs, `cd` chains and encoded commands get past it.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path

# In the installed copy: JSON of the repo and its denied folders. Without them every call is denied.
INSTALLED = None

ADVICE = "Diagnoser data is reachable only through `diagnoser` subcommands."


@dataclass(frozen=True)
class Denied:
    label: str  # printed instead of the path: "data root", "raw root r1", ...
    path: Path
    is_local: bool = False  # the repo's .local/


# ---- matching ----------------------------------------------------------------------

_HOME_SPELLINGS = ("~", "$home", "${home}", "$env:userprofile", "${env:userprofile}", "%userprofile%", "$env:home", "%home%")
_ENV_VARS = ("USERPROFILE", "LOCALAPPDATA", "APPDATA")

_REL_LOCAL = re.compile(r"""(?:^|[\s"'=(;|&<>,])(?:\.{1,2}/)*\.local(?:/|$|[\s"';|&)>,])""")
_TOKEN = re.compile(r'"([^"]*)"|\'([^\']*)\'|([^\s"\'<>|;&()]+)')


def norm_text(s: str) -> str:
    s = unicodedata.normalize("NFC", s).lower()
    s = s.replace("\\ ", " ").replace("` ", " ").replace("%20", " ")
    s = s.replace("\\", "/")
    return re.sub(r"/{2,}", "/", s)


def norm_path(p: str | os.PathLike) -> str:
    """An absolute path, normalized, without its drive letter: `/users/x/my drive/diagnoser`."""
    s = norm_text(str(p))
    s = re.sub(r"^[a-z]:", "", s)
    return s.rstrip("/") or "/"


def _is_name_char(c: str) -> bool:
    return c.isalnum() or c in "_-"


def _contains(hay: str, needle: str) -> bool:
    start = 0
    while (i := hay.find(needle, start)) != -1:
        j = i + len(needle)
        left_ok = not _is_name_char(needle[0]) or i == 0 or not _is_name_char(hay[i - 1])
        right_ok = j == len(hay) or not (
            _is_name_char(hay[j]) or (hay[j] == "." and j + 1 < len(hay) and _is_name_char(hay[j + 1]))
        )
        if left_ok and right_ok:
            return True
        start = i + 1
    return False


def spellings(d: Denied, repo_norm: str, env: dict[str, str] | None = None) -> set[str]:
    env = os.environ if env is None else env
    full = norm_path(d.path)
    out = {full}
    parts = [p for p in full.split("/") if p]
    if len(parts) >= 2:
        suffix = "/".join(parts[-2:])
        if suffix not in repo_norm:
            out.add(suffix)
    homes = [env.get("USERPROFILE"), env.get("HOME")]
    for base in filter(None, homes):
        b = norm_path(base)
        if full.startswith(b + "/"):
            rest = full[len(b):]
            out.update(sp + rest for sp in _HOME_SPELLINGS)
    for var in _ENV_VARS:
        base = env.get(var)
        if base:
            b = norm_path(base)
            if full == b or full.startswith(b + "/"):
                rest = full[len(b):]
                lv = var.lower()
                out.update({f"$env:{lv}{rest}", f"${{env:{lv}}}{rest}", f"%{lv}%{rest}"})
    return out


class Matcher:
    def __init__(self, denied: list[Denied], repo: str | os.PathLike, env: dict[str, str] | None = None):
        repo_norm = norm_path(repo)
        self.table = [(d.label, sorted(spellings(d, repo_norm, env), key=len, reverse=True)) for d in denied]
        self.check_relative_local = any(d.is_local for d in denied)

    def hits(self, text: str, cwd: str | None = None) -> list[str]:
        """Labels of the denied paths that `text` names (empty if none)."""
        if not text:
            return []
        n = norm_text(text)
        variants = [n, n.replace('"', "").replace("'", "")]
        variants += _resolved_tokens(text, cwd)
        found = []
        for label, forms in self.table:
            if any(_contains(v, f) for v in variants for f in forms):
                found.append(label)
        if self.check_relative_local and ".local" not in found and any(_REL_LOCAL.search(v) for v in variants[:2]):
            found.append(".local")
        return found

    def hits_any(self, strings, cwd: str | None = None) -> list[str]:
        found: list[str] = []
        for s in strings:
            for label in self.hits(s, cwd):
                if label not in found:
                    found.append(label)
        return found


def _resolved_tokens(raw: str, cwd: str | None) -> list[str]:
    if not cwd:
        return []
    base = norm_text(cwd).rstrip("/")
    out = []
    for m in _TOKEN.finditer(raw):
        tok = next((g for g in m.groups() if g is not None), "")
        if "=" in tok:
            tok = tok.split("=", 1)[1]
        if not tok or re.match(r"^[a-zA-Z]:", tok) or tok[0] in "/\\~$%-":
            continue
        out.append(posixpath.normpath(base + "/" + norm_text(tok)))
    return out


def iter_strings(obj):
    """Every string inside a JSON value (keys excluded)."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from iter_strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from iter_strings(v)


# ---- which arguments of an Antigravity call are checked ------------------------------

# Its tools and MCP servers name their arguments freely (AbsolutePath, TargetFile, SearchPath, CommandLine,
# file_path...), so an argument is known by the words in its name. The text a call writes or searches for is
# never checked: it may mention a protected folder without opening it. The last word says which a name is:
# `file_content` is a text, `content_file` a path.
_BODY_WORDS = frozenset("content contents replacement replacements body".split())
_PATH_WORDS = frozenset(
    "path paths pathname filepath filepaths searchpath file files filename filenames targetfile infile outfile "
    "dir directory directories workdir folder folders cwd root workspace repo repository database db notebook image "
    "source src destination dest dst target location uri uris url urls glob pattern includes excludes "
    "command commands commandline cmd input script code program shell exec run sql".split()
)
_ARGUMENT_WORDS = frozenset("args argv arguments".split())
_WORD = re.compile(r"[A-Z]+s?(?![a-z])|[A-Z]?[a-z]+")


def path_and_command_strings(value, checked: bool = False):
    """The strings that say where a call works or what it runs, never the text it writes."""
    if isinstance(value, str):
        if checked:
            yield value
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from path_and_command_strings(v, checked)
    elif isinstance(value, dict):
        for key, v in value.items():
            words = [w.lower() for w in _WORD.findall(str(key))]
            if not _BODY_WORDS.isdisjoint(words) and words[-1] not in _PATH_WORDS:
                yield from path_and_command_strings(v, False)  # a list of edits can still name its files
            elif not _ARGUMENT_WORDS.isdisjoint(words):
                yield from _argument_strings(v, checked)
            else:
                yield from path_and_command_strings(v, checked or not _PATH_WORDS.isdisjoint(words))


def _argument_strings(value, checked: bool = False):
    """Arguments given as an object or as its JSON text; a plain command line or list is checked whole."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = None
        if isinstance(parsed, (dict, list)):
            value = parsed
    yield from path_and_command_strings(value, checked or not isinstance(value, dict))


# ---- decisions -----------------------------------------------------------------------


def _reason(labels: list[str]) -> str:
    return f"Diagnoser guard: this call names a denied path ({', '.join(labels)}). {ADVICE}"


def decide_claude(payload: dict, matcher) -> list[str]:
    return matcher.hits_any(iter_strings(payload.get("tool_input") or {}), payload.get("cwd"))


def decide_antigravity(payload: dict, matcher) -> list[str]:
    call = payload.get("toolCall") or {}
    args = call.get("args") or {}
    cwd = args.get("Cwd") if isinstance(args, dict) else None
    if not cwd:
        roots = payload.get("workspacePaths") or []
        cwd = roots[0] if roots and isinstance(roots[0], str) else None
    return matcher.hits_any(_argument_strings(args), cwd)


def installed_matcher() -> Matcher:
    data = json.loads(INSTALLED)
    return Matcher([Denied(label, Path(path), is_local) for label, path, is_local in data["denied"]], data["repo"])


def main(argv: list[str] | None = None, load_matcher=installed_matcher) -> int:
    argv = sys.argv[1:] if argv is None else argv
    kind = argv[0] if argv else ""
    if kind not in ("claude", "antigravity"):
        sys.stderr.write("usage: guard_hook.py claude|antigravity\n")
        return 2
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("payload is not an object")
        matcher = load_matcher()
        labels = decide_claude(payload, matcher) if kind == "claude" else decide_antigravity(payload, matcher)
        reason = _reason(labels) if labels else None
    except Exception as exc:  # fail closed
        reason = f"Diagnoser guard couldn't check this call ({type(exc).__name__}), so it is denied. {ADVICE}"

    if kind == "claude":
        if reason:
            sys.stderr.write(reason + "\n")
            return 2
        return 0
    sys.stdout.write(json.dumps({"decision": "deny", "reason": reason} if reason else {"decision": "allow"}))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
