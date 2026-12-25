"""`diagnoser share-check`: is the copy of the tool safe to hand to someone else (PLAN §6 M6, §7)?

The share is a `git archive` of HEAD, so that is what this reads, in memory, file names included:

- **Hard fails:** every identifier and display name in `private/`, the values in `.local/machine.toml`, the
  Windows user name and home path, the machine names, data files, and any planning doc that should be
  `export-ignore`d. A data file is known by its path (the guard's list), by its first bytes (a PDF, a SQLite
  or age file, an archive or an image, whatever its name), or by its shape (JSON, whole or line by line,
  carrying the keys of a Diagnoser record, event, run or bundle). Any other file with NUL bytes that doesn't
  decode as text (UTF-8, or UTF-16 with a byte-order mark) fails too, unless it is in `SHIPPED_BINARIES`: the
  repo ships no such file. Text in another encoding, with no NUL byte, isn't flagged; it is searched as cp1252.
  The members of a zip or gzip file are searched as well, their names included. So are the git user name,
  the git email and the owner part of the `origin` URL, read from git's settings when the check runs (a value
  that is not set is skipped), and a `.claude/` folder that should be `export-ignore`d.
- **For review:** health terms from the owner's own cache (issue titles, condition labels, symptoms, ideas,
  regimen items, allergens, suspected and ruled-out conditions), each whole and word by word; single parts of a listed name;
  and names of raw files and folders. Ordinary words land here, so the owner judges them.
- **History:** the same hard-fail strings and data files in every commit of every branch, where the archive
  doesn't have them. Commit messages, authors and branch names aren't read. A `git archive` leaves history behind; a push or a copied `.git` folder carries it.

A check that could not be made (no identities listed, no cache, a shallow clone) is reported as not checked,
and the result is then never clean. The command prints only counts and commit hashes. Paths, lines and
terms are on the page, which runs the check again: nothing is written to disk.

Matching ignores case and Unicode form, and lets the separators in a string vary (none, or up to three of
anything that isn't a letter or digit): `A B`, `a_b`, `A%20B` and a name wrapped over two lines are one string,
as are the slash forms of a path and the groupings of a number. A string's own spelling always matches.
"""

from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import subprocess
import tarfile
import tomllib
import unicodedata
import zipfile
import zlib
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path, PurePosixPath

from diagnoser.agent_scrub import birth_date
from diagnoser.config import Context, MachineConfig
from diagnoser.errors import UserError
from diagnoser.guard.precommit import path_reason
from diagnoser.layout import DATE, MACHINE
from diagnoser.scrub import MIN_PART

# Planning docs that `.gitattributes` keeps out of the archive. Listed here too, so a lost line there is caught.
PLANNING = ("plan.md", "docs/plans", "docs/owner", "docs/follow-ups.md", ".claude")
# What `init` names a machine by default; these say nothing about whose it is.
DEFAULT_MACHINE_IDS = frozenset({"desktop", "laptop"})
MIN_WORD = 5  # a health term is also looked for word by word, from this length up
MIN_FILE_STEM = 8

IDENTIFIER, MACHINE_VALUE = "identifier or display name from private/", "value from machine.toml"
USER_NAME, HOME, MACHINE_NAME = "Windows user name", "home path", "machine name"
DATA_FILE, PLANNING_DOC = "data file", "planning doc that should be export-ignored"
GIT_NAME, GIT_EMAIL, GIT_OWNER = "git user name", "git email", "git origin owner"
HEALTH, HEALTH_WORD ="health term", "one word of a health term"
NAME_PART, RAW_NAME, BINARY = "part of a listed name", "raw file or folder name", "file that isn't text"
SHORT_GIT_NAME = "short git user name"
SOFT = frozenset({HEALTH, HEALTH_WORD, NAME_PART, RAW_NAME, SHORT_GIT_NAME})

# Files the share may hold with NUL bytes that don't decode as text, by path. Empty: the repo ships none
# (`git ls-files --eol` shows every tracked file as text). Add a path here only for a file the repo itself
# makes, never for an export.
SHIPPED_BINARIES: frozenset[str] = frozenset()
# First bytes that make a file a data file whatever its name. A PDF is also found further into its first
# 1024 bytes, as `pages.sniff` and PDF readers find it, when the file isn't text.
_DATA_MAGIC = (
    (b"SQLite format 3\0", "a SQLite database"), (b"age-encryption.org/v1", "an age file"),
    (b"-----BEGIN AGE ENCRYPTED FILE-----", "an age file"),
)
# Archives and images (as `pages.sniff` knows them): data files too, unless in SHIPPED_BINARIES.
_PACKED_MAGIC = (
    (b"PK\x03\x04", "a zip archive"), (b"PK\x05\x06", "a zip archive"), (b"PK\x07\x08", "a zip archive"),
    (b"\x1f\x8b", "a gzip archive"), (b"\xfd7zXZ\0", "an xz archive"), (b"7z\xbc\xaf\x27\x1c", "a 7z archive"),
    (b"Rar!\x1a\x07", "a rar archive"), (b"\x28\xb5\x2f\xfd", "a zstd archive"),
    (b"\x89PNG\r\n\x1a\n", "an image"), (b"\xff\xd8\xff", "an image"), (b"II*\0", "an image"), (b"MM\0*", "an image"),
    (b"GIF87a", "an image"), (b"GIF89a", "an image"),
)
_HEIF_BRANDS = (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1", b"avif")
# Keys that make a JSON object Diagnoser's own data: a staged or verified record, an event (also as written
# by hand), a differential run, a context bundle.
_SHAPES = tuple(frozenset(s) for s in (
    {"doc_id", "revision"}, {"doc_id", "verified_at"}, {"doc_id", "doc_type"},
    {"kind", "ts", "profile"}, {"kind", "ts", "machine"},
    {"run_id", "context_hash"}, {"context_hash", "profile"}, {"context_hash", "issue_id"},
))
MAX_INSIDE = 16 << 20  # bytes read out of one archive, so a zip bomb can't stall the check
_SEP = r"(?:%20|[\W_]){0,3}"


@dataclass(frozen=True)
class Needle:
    kind: str
    term: str
    regex: re.Pattern
    anchor: str  # lowercase text any match contains, checked first because it is much faster ("" for none)


@dataclass(frozen=True)
class Hit:
    kind: str
    term: str  # shown on the page only
    path: str
    line: int | None = None
    commit: str | None = None


@dataclass
class Report:
    head: str
    files: int = 0
    commits: int = 0
    hard: list[Hit] = field(default_factory=list)
    review: list[Hit] = field(default_factory=list)
    history: list[Hit] = field(default_factory=list)
    not_checked: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.hard or self.not_checked)

    @property
    def history_commits(self) -> list[str]:
        return list(dict.fromkeys(h.commit for h in self.history))


# ---- what to look for --------------------------------------------------------------


def needle(kind: str, text: str) -> Needle | None:
    """A matcher for one string, or None when it has nothing to match (blank, or a single character)."""
    text = unicodedata.normalize("NFC", text).strip()
    tokens = re.findall(r"[^\W_]+", text)
    joined = "".join(tokens)
    if len(joined) < 2:
        return None
    digits = sum(c.isdigit() for c in joined)
    if digits >= 5 and digits * 2 > len(joined):  # a phone, SSN or record number: any grouping
        body, anchor = _SEP.join(re.escape(c) for c in joined), ""
        edge = r"\d"  # letters may touch it
    else:
        body, anchor = _SEP.join(re.escape(t) for t in tokens), max(tokens, key=len).lower()
        # Digits may touch a longer string (`zoquill2`); a short one would then match inside hashes.
        edge = r"[^\W\d_]" if len(joined) >= 6 and joined.isalpha() else r"[^\W_]"
    literal = re.escape(text)  # separators longer or odder than _SEP allows
    return Needle(kind, text, re.compile(rf"(?<!{edge})(?:{body}|{literal})(?!{edge})", re.IGNORECASE), anchor)


def _strings(value) -> list[str]:
    """Every string (and date) below a JSON or TOML value, keys excluded; a number counts as its digits."""
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, date):
        return [value.isoformat()]
    if isinstance(value, int) and not isinstance(value, bool):
        return [str(value)]
    if isinstance(value, dict):
        value = list(value.values())
    return [s for v in value for s in _strings(v)] if isinstance(value, list) else []


def _birth_dates(d: date) -> list[str]:
    month = f"{d:%B}"
    return [d.isoformat(), f"{d.month}/{d.day}/{d.year}", f"{d.month:02}/{d.day:02}/{d.year}", f"{d.month:02}/{d.day:02}/{d:%y}",
            f"{month} {d.day}, {d.year}", f"{d.day} {month} {d.year}", f"{month[:3]} {d.day}, {d.year}", f"{d.day} {month[:3]} {d.year}"]


def _read(path: Path, parse, what: str) -> dict:
    try:
        data = parse(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):  # JSON, TOML and UTF-8 errors are ValueErrors
        raise UserError(f"{what} can't be read, so the check can't run") from None
    if not isinstance(data, dict):
        raise UserError(f"{what} doesn't have the expected shape, so the check can't run")
    return data


def _private(root: Path, rep: Report) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    private = root / "private"
    names: list[str] = []
    people = _read(private / "identities.json", json.loads, "private/identities.json").get("profiles")
    if not isinstance(people, dict) or not _strings(people):
        rep.not_checked.append("identifiers (private/identities.json lists none)")
        people = {}
    for person in people.values():
        out += [(IDENTIFIER, s) for s in _strings(person)]
        if isinstance(person, dict):
            names += _strings(person.get("names"))
            # The street line alone identifies, without the town after it.
            out += [(IDENTIFIER, re.split(r"[,\n]", a)[0]) for a in _strings(person.get("addresses")) if re.match(r"\s*\d", a)]
            # A number is written with or without its country code.
            numbers = [re.sub(r"\D", "", p) for p in _strings(person.get("phones"))]
            out += [(IDENTIFIER, n[1:]) for n in numbers if len(n) == 11 and n[0] == "1"]
    profiles = _read(private / "profiles.toml", tomllib.loads, "private/profiles.toml").get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        rep.not_checked.append("display names (private/profiles.toml lists none)")
        profiles = {}
    for p in profiles.values():
        shown = _strings([p.get("display_name"), p.get("brief_name")])
        names += shown
        out += [(IDENTIFIER, s) for s in [*shown, *_strings(p.get("emails")), *_strings(p.get("genome_sample"))]]
        if born := birth_date(p):
            out += [(IDENTIFIER, s) for s in _birth_dates(date.fromisoformat(born))]
        elif p.get("birth_date") is not None:
            rep.not_checked.append("a birth date (private/profiles.toml holds one that isn't YYYY-MM-DD)")
    try:
        out.append((IDENTIFIER, (private / "import_key.txt").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    for n in names:  # `Last, First`, and first and last without what is between
        words = re.findall(r"[^\W_]+", n)
        if len(words) > 1:
            out += [(IDENTIFIER, f"{words[-1]} {words[0]}"), (IDENTIFIER, f"{words[0]} {words[-1]}")]
    out += [(NAME_PART, part) for n in names for part in re.split(r"[\s,.-]+", n) if len(part) >= MIN_PART]
    documents = _read(private / "inventory.json", json.loads, "private/inventory.json").get("documents")
    for entry in documents.values() if isinstance(documents, dict) else []:
        for part in str(entry.get("path", "") if isinstance(entry, dict) else "").split("/"):
            stem = part.rsplit(".", 1)[0]
            if len(stem) >= MIN_FILE_STEM:
                out.append((RAW_NAME, stem))
    return out


def _machine(ctx: Context, cfg: MachineConfig, user: str | None, computer: str | None) -> list[tuple[str, str]]:
    raw = _read(ctx.machine_toml, tomllib.loads, "machine.toml")
    out = [(MACHINE_VALUE, s) for s in _strings({k: v for k, v in raw.items() if k != "machine"})]
    ids = {cfg.machine_id}
    for path in (cfg.data_root / "events").glob("*/*/*.jsonl"):  # `<machine>-<yyyy-mm-dd>.jsonl`, from every machine
        if m := re.match(rf"({MACHINE})-{DATE}", path.name):
            ids.add(m.group(1))
    out += [(MACHINE_NAME, m) for m in sorted(ids - DEFAULT_MACHINE_IDS)]
    out += [(MACHINE_NAME, computer or ""), (USER_NAME, user or ""), (HOME, str(ctx.home))]
    out += [(RAW_NAME, p.name) for p in cfg.raw_roots.values() if len(p.name) >= MIN_FILE_STEM]
    return out


def _setting(repo: Path, key: str) -> str:
    """One of git's settings (this repo's, then the user's), or "" when it is not set or git can't say."""
    try:
        proc = subprocess.run(["git", "-C", str(repo), "config", "--get", key], capture_output=True)
    except OSError:
        return ""
    return proc.stdout.decode("utf-8", errors="replace").strip() if proc.returncode == 0 else ""


def _origin_owner(url: str) -> str:
    """The owner in a remote URL (`https://host/owner/repo.git`, `user@host:owner/repo.git`, `alias:owner/repo`):
    the segment before the repo's. "" for a local path, a `file:` URL, or a URL with no owner segment."""
    url = url.strip()
    if url.lower().startswith("file:"):
        return ""
    if "://" in url:
        path = url.split("://", 1)[1].partition("/")[2]
    else:
        host, colon, path = url.partition(":")
        if not colon or "/" in host or len(host.rsplit("@", 1)[-1]) < 2:  # no host, or a drive letter
            return ""
    parts = [p for p in path.split("/") if p]
    return parts[-2] if len(parts) >= 2 else ""


def _git_identity(repo: Path) -> list[tuple[str, str]]:
    """The git user name and email and the owner of `origin`: who the owner is, as git knows it."""
    name = _setting(repo, "user.name")
    # A name of one token shorter than MIN_PART ("Al") would match ordinary words: for review, not a hard fail.
    short = len(re.findall(r"[^\W_]+", name)) == 1 and len(name) < MIN_PART
    return [(SHORT_GIT_NAME if short else GIT_NAME, name), (GIT_EMAIL, _setting(repo, "user.email")),
            (GIT_OWNER, _origin_owner(_setting(repo, "remote.origin.url")))]


def _health(ctx: Context, rep: Report) -> list[tuple[str, str]]:
    from diagnoser import trends

    terms: list[str] = []
    conn = None
    try:
        conn = trends.open_cache(ctx.cache_db)
        if conn is None:
            rep.not_checked.append("health terms (no cache: run `uv run diagnoser rebuild`)")
            return []
        for sql in ("SELECT title FROM issues", "SELECT label FROM conditions", "SELECT substance FROM allergies",
                    "SELECT title FROM symptoms", "SELECT label FROM ideas",
                    "SELECT name_entered FROM regimen_items", "SELECT label FROM hypotheses",
                    "SELECT match_label FROM exclusions"):
            terms += [r[0] for r in conn.execute(sql) if isinstance(r[0], str)]
        for r in conn.execute("SELECT rxcui_ingredients FROM regimen_items"):
            terms += [n for i in json.loads(r[0]) for n in (i.get("name"), *i.get("aka", ())) if isinstance(n, str)]
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        rep.not_checked.append("health terms (the cache can't be read: run `uv run diagnoser rebuild`)")
        return []
    finally:
        if conn is not None:
            conn.close()
    whole = {" ".join(t.split()) for t in terms}
    words = {w for t in whole for w in re.findall(r"[^\W\d_]+", t) if len(w) >= MIN_WORD} - whole
    return [(HEALTH, t) for t in sorted(whole)] + [(HEALTH_WORD, w) for w in sorted(words)]


def _needles(pairs: list[tuple[str, str]]) -> list[Needle]:
    """One needle per distinct string. When two kinds name it, a hard-fail kind wins."""
    out: dict[str, Needle] = {}
    for kind, text in sorted(pairs, key=lambda p: p[0] in SOFT):
        n = needle(kind, text)
        if n is not None:
            out.setdefault(n.regex.pattern.lower(), n)
    return list(out.values())


# ---- reading git ------------------------------------------------------------------


def _git(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    try:
        proc = subprocess.run(["git", "-C", str(repo), *args], input=stdin, capture_output=True)
    except OSError:
        raise UserError("git can't be run, so the check can't run") from None
    if proc.returncode:  # git's own message can hold a path
        raise UserError(f"git {args[0]} failed, so the check can't run: it needs a git checkout with at least one commit")
    return proc.stdout


def _archive(repo: Path) -> dict[str, bytes]:
    """Every file the share would hold, by path. A link's content is its target."""
    with tarfile.open(fileobj=io.BytesIO(_git(repo, "archive", "--format=tar", "HEAD"))) as tar:
        return {m.name: (tar.extractfile(m).read() if m.isfile() else m.linkname.encode("utf-8"))
                for m in tar.getmembers() if not m.isdir()}


def _history(repo: Path) -> list[tuple[str, str, str]]:
    """(commit, path, blob) for each version of a file any commit of any branch added or changed, newest first."""
    commits = _git(repo, "rev-list", "--all", "HEAD")
    raw = _git(repo, "diff-tree", "--stdin", "-r", "-m", "--root", "--no-renames", "--no-abbrev", "-z", stdin=commits)
    out: list[tuple[str, str, str]] = []
    commit, tokens = "", iter(raw.decode("utf-8", errors="replace").split("\0"))
    for tok in tokens:
        tok = tok.strip("\n")
        if tok.startswith(":"):
            _old_mode, mode, _old, blob, _status = tok[1:].split(" ")
            path = next(tokens)
            if mode not in ("000000", "160000"):  # a deletion, or a submodule
                out.append((commit, path, blob))
        elif tok:
            commit = tok.split()[0]
    return list(dict.fromkeys(out))


def _blobs(repo: Path, ids: list[str]):
    """Yield (id, content), a few hundred at a time."""
    for i in range(0, len(ids), 300):
        chunk = ids[i : i + 300]
        out, at = _git(repo, "cat-file", "--batch", stdin="".join(f"{b}\n" for b in chunk).encode()), 0
        for blob in chunk:
            end = out.index(b"\n", at)
            header = out[at:end].split()
            if len(header) != 3:
                raise UserError("git history has an object that can't be read, so the check can't run")
            size = int(header[2])
            yield blob, out[end + 1 : end + 1 + size]
            at = end + 1 + size + 1


# ---- searching --------------------------------------------------------------------


def texts(data: bytes) -> list[str]:
    """The readings of a file's bytes to search: UTF-8, and those that also apply (UTF-16, cp1252, \\uXXXX escapes)."""
    out = [data.decode("utf-8", errors="ignore")]
    if b"\0" in data:
        out += [data[off:].decode(enc, errors="ignore") for enc in ("utf-16-le", "utf-16-be") for off in (0, 1)]
    elif len(out[0].encode("utf-8")) != len(data):
        out.append(data.decode("cp1252", errors="ignore"))
    if "\\u" in out[0]:
        out.append(re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), out[0]))
    return [unicodedata.normalize("NFC", t) for t in out]


def _search(needles: list[Needle], path: str, data: bytes, commit: str | None = None) -> list[Hit]:
    """One hit per needle and line, and per needle in the file's own name (line None)."""
    hits: dict[Hit, None] = {}
    name = unicodedata.normalize("NFC", path)
    for text, in_name in [(name, True), *((t, False) for t in texts(data))]:
        low = text.lower()
        for n in needles:
            if n.anchor in low:
                for m in n.regex.finditer(text):
                    hits[Hit(n.kind, n.term, path, None if in_name else text.count("\n", 0, m.start()) + 1, commit)] = None
    return list(hits)


def _scan(needles: list[Needle], path: str, data: bytes, commit: str | None = None) -> list[Hit]:
    """`_search` on the file, and on each member of it if it is a zip or gzip file (`<file>:<member>`)."""
    hits = _search(needles, path, data, commit)
    for member, body in _inside(path, data):
        hits += [replace(h, path=f"{path}:{member}") for h in _search(needles, member, body, commit)]
    return hits


def _inside(path: str, data: bytes) -> list[tuple[str, bytes]]:
    """(name, content) of each member of a zip file, or the content of a gzip file; one level deep, and at most
    `MAX_INSIDE` bytes in all. A member that can't be read (encrypted, damaged) is searched by its name alone, and
    an archive that can't be opened is left out: the file fails anyway."""
    unreadable = (zipfile.BadZipFile, zlib.error, RuntimeError, NotImplementedError, OSError, EOFError, ValueError)
    out: list[tuple[str, bytes]] = []
    if data.startswith(b"\x1f\x8b"):
        stem = PurePosixPath(path).name
        try:
            body = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(data, MAX_INSIDE)
        except unreadable:
            return out
        out.append((stem[:-3] if stem.lower().endswith(".gz") else stem, body))
    elif data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        budget = MAX_INSIDE
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
        except unreadable:
            return out
        with z:
            for info in z.infolist():
                body = b""
                if not info.is_dir() and budget > 0:
                    try:
                        with z.open(info) as f:
                            body = f.read(budget)
                    except unreadable:
                        pass
                budget -= len(body)
                out.append((info.filename, body))
    return out


def _as_text(data: bytes) -> str | None:
    """The file as text: UTF-8, or UTF-16 with its byte-order mark (as Windows PowerShell 5 writes `>`); else None."""
    try:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            return data.decode("utf-16")
        return None if b"\0" in data else data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _shaped(text: str) -> bool:
    """Whether the text is JSON, whole or a value per line, holding an object with Diagnoser's keys."""
    if not text.lstrip().startswith(("{", "[")):
        return False
    try:
        try:
            stack = [json.loads(text)]
        except ValueError:
            stack = [json.loads(line) for line in text.splitlines() if line.strip()]
    except (ValueError, RecursionError):
        return False
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            keys = value.keys()
            if any(s <= keys for s in _SHAPES) or ({"ts", "kind"} <= keys and str(value.get("id")).startswith("ev-")):
                return True
            stack += value.values()
        elif isinstance(value, list):
            stack += value
    return False


def _content_reason(path: str, data: bytes) -> str | None:
    head, text = data[:1024], _as_text(data)
    if data.startswith(b"%PDF-") or (b"%PDF-" in head and text is None):  # a source file may quote the header
        return "a PDF"
    for magic, what in _DATA_MAGIC if path in SHIPPED_BINARIES else _DATA_MAGIC + _PACKED_MAGIC:
        if data.startswith(magic):
            return what
    if path not in SHIPPED_BINARIES and ((head[:4] == b"RIFF" and head[8:12] == b"WEBP") or (head[4:8] == b"ftyp" and head[8:12] in _HEIF_BRANDS)):
        return "an image"
    return "Diagnoser's own data" if text is not None and _shaped(text) else None


def _data_file(path: str, data: bytes, commit: str | None = None) -> list[Hit]:
    """A data file, by its path or its content; or any other file with NUL bytes that doesn't decode as text and
    that the repo doesn't ship."""
    reason = path_reason(path) or (f"data file, by its content ({what})" if (what := _content_reason(path, data)) else None)
    if reason:
        return [Hit(DATA_FILE, reason, path, commit=commit)]
    if b"\0" in data and _as_text(data) is None and path not in SHIPPED_BINARIES:
        return [Hit(BINARY, "not on the list of files the repo ships", path, commit=commit)]
    return []


def _is_planning(path: str) -> bool:
    low = path.lower()
    return any(low == p or low.startswith(p + "/") for p in PLANNING)


def run(ctx: Context, cfg: MachineConfig, *, user: str | None = None, computer: str | None = None) -> Report:
    """The whole check. `user` and `computer` default to this Windows session's."""
    repo = ctx.repo
    top = _git(repo, "rev-parse", "--show-toplevel").decode("utf-8", errors="replace").strip()
    if not os.path.samefile(top, repo):
        raise UserError("Diagnoser isn't running from the top of its own git checkout, so there is no share to check")
    rep = Report(head=_git(repo, "rev-parse", "HEAD").decode().strip())
    if _git(repo, "rev-parse", "--is-shallow-repository").strip() == b"true":
        rep.not_checked.append("all of the history (this is a shallow clone)")

    user = user or os.environ.get("USERNAME") or ctx.home.name
    computer = computer or os.environ.get("COMPUTERNAME")
    needles = _needles(_private(cfg.data_root, rep) + _machine(ctx, cfg, user, computer) + _git_identity(repo) + _health(ctx, rep))
    hard_needles = [n for n in needles if n.kind not in SOFT]

    files = _archive(repo)
    rep.files = len(files)
    for path, data in sorted(files.items()):
        for h in _scan(needles, path, data):
            (rep.review if h.kind in SOFT else rep.hard).append(h)
        rep.hard += _data_file(path, data)
        if _is_planning(path):
            rep.hard.append(Hit(PLANNING_DOC, "it should be export-ignored", path))

    # A version the archive holds is judged above; any other that a commit holds is history.
    shared = set()
    for row in _git(repo, "ls-tree", "-r", "-z", "HEAD").decode("utf-8", errors="replace").split("\0"):
        if row:
            meta, path = row.split("\t", 1)
            if path in files:
                shared.add((path, meta.split()[2]))
    versions = _history(repo)
    order = {c: i for i, c in enumerate(dict.fromkeys(c for c, _, _ in versions))}
    rep.commits = len(order)
    where: dict[str, list[tuple[str, str]]] = {}
    for commit, path, blob in versions:
        if (path, blob) not in shared:
            where.setdefault(blob, []).append((commit, path))
    for blob, data in _blobs(repo, list(where)):
        for commit, path in where[blob]:
            rep.history += _scan(hard_needles, path, data, commit) + _data_file(path, data, commit)
    rep.history.sort(key=lambda h: (order[h.commit], h.path, h.line or 0))
    return rep


def summary_lines(rep: Report) -> list[str]:
    """What the command prints: counts, kinds and commit hashes, never a path or a term."""

    def counts(hits: list[Hit]) -> list[str]:
        files: dict[str, set[str]] = {}
        for h in hits:
            files.setdefault(h.kind, set()).add(h.path)
        n = Counter(h.kind for h in hits)
        return [f"  {kind}: {n[kind]} in {len(files[kind])} file(s)" for kind in sorted(n)]

    out = [f"Checked the git archive of HEAD {rep.head[:12]}: {rep.files} file(s), and {rep.commits} commit(s) of history."]
    out += [f"Hard fails: {len(rep.hard)}.", *counts(rep.hard), f"For review: {len(rep.review)}.", *counts(rep.review)]
    personal = {(h.commit, h.path) for h in rep.history}
    out.append(f"History only: {len(personal)} personal file version(s), in {len(rep.history_commits)} commit(s).")
    out += [f"  {c[:12]}" for c in rep.history_commits]
    out += [f"Not checked: {what}." for what in rep.not_checked]
    out.append("Files, lines and terms are on the page only: `uv run diagnoser serve`, then Share check.")
    return out
