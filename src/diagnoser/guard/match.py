"""Does a command or tool argument name a denied path?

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

import os
import posixpath
import re
import unicodedata

from diagnoser.guard.denyset import Denied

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
