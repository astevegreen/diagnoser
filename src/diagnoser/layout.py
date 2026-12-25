"""The data-root layout and the allowed-names check for every managed folder (PLAN §4.4).

Anything that isn't an allowed name is a hard failure, except:
- OS junk files are ignored: desktop.ini, Thumbs.db, and (from
  Apple devices) .DS_Store, ._* and Icon\\r;
- Drive for desktop's own temporary folders are ignored (to confirm on the
  machines, PLAN §9);
- `*.tmp` files warn; ours (`<name>.<8 hex>.tmp`) are cleaned up by init and rebuild;
- in `inbox/`, anything unexpected is an import candidate, not a failure;
- in `refcache/`, a mismatch only warns, because it can be re-fetched.

Reports hold data-root-relative paths. Commands print only counts; the list
itself goes to `.local/logs/` and the page.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from diagnoser.paths import is_excluded_path, is_within, nfc

MANAGED = (
    "private",
    "staging",
    "verified",
    "events",
    "differentials",
    "imports",
    "inbox",
    "exports",
    "mappings",
    "refcache",
    "locks",
)
# Backed up (PLAN §4.4); the cache and refcache/ are rebuilt instead.
BACKED_UP = ("private", "staging", "verified", "events", "differentials", "imports", "inbox", "exports", "mappings")

PRIVATE_FILES = ("identities.json", "profiles.toml", "inventory.json", "import_key.txt", "wearable_assignments.json", "backup_state.json")  # import_key: garmin.py; assignments: wearables.py; backup_state: backup.py
MAPPING_FILES = ("loinc_map.json", "aliases.json", "reading_qualifications.json")

JUNK_NAMES = {"desktop.ini", "thumbs.db", ".ds_store", "icon\r"}
# Drive for desktop's own temporary folders. Which ones it writes inside
# folders is a PLAN §9 fact for M0 to confirm on the machines.
DRIVE_TEMP_NAMES = {".tmp.drivedownload", ".tmp.driveupload"}

PROFILE = r"[a-z][a-z0-9_-]{0,31}"
DOC_ID = r"[0-9a-f]{16}"
MACHINE = r"[a-z0-9][a-z0-9-]{0,31}"
DATE = r"\d{4}-\d{2}-\d{2}"
MONTH = r"\d{4}-\d{2}"
RUN_ID = r"\d{8}T\d{6}Z-[0-9a-f]{6}"
SLUG = r"[a-z][a-z0-9-]{0,31}"
RESPONSE_ID = r"[A-Za-z0-9_-]{1,128}"

_PROFILE = re.compile(PROFILE)
_MONTH = re.compile(MONTH)
_SLUG = re.compile(SLUG)
_DOC_FILE = re.compile(rf"{DOC_ID}\.(?:json|md)")
_EVENT_FILE = re.compile(rf"{MACHINE}-(?P<date>{DATE})\.jsonl")
_RUN_FILE = re.compile(rf"{RUN_ID}\.json")
_IMPORT_DIR = re.compile(rf"{DATE}-[0-9a-f]{{8}}")
_EXPORT_DIR = re.compile(rf"{DATE}-{SLUG}")
_RESPONSE_FILE = re.compile(rf"{RESPONSE_ID}\.json")
# Drive's copy when both machines archived one response: `<id> (1).json`. `phone_copies` compares it with the first.
_RESPONSE_COPY = re.compile(rf"({RESPONSE_ID}) \((\d{{1,3}})\)\.json")
_REFCACHE_FILE = re.compile(r"[0-9a-f]{16,64}\.json")
_LOCK_FILE = re.compile(r"[a-z0-9_-]{1,64}\.lock")
OUR_TMP = re.compile(r".+\.[0-9a-f]{8}\.tmp")
# Google Drive's copy when two machines save one file at once: `name (1).ext`.
_CONFLICT_LOCK = re.compile(r"[a-z0-9_-]{1,64} \(\d{1,3}\)\.lock")
_CONFLICT_BACKUP_STATE = re.compile(r"backup_state \(\d{1,3}\)\.json")
_CONFLICT_CHOICES = re.compile(r"form_choices \(\d{1,3}\)\.json")
CONFLICT_ADVICE = (
    " (a copy Google Drive made when two machines saved at once; it is safe to delete "
    "once no other machine is running Diagnoser)"
)

OK, BAD, FREE, CANDIDATE, WARN = "ok", "bad", "free", "candidate", "warn"
CONFLICT = "conflict"  # a Drive conflict copy of a lock, form or backup-record file: warn with advice, never delete


def is_form_choices(name: str) -> bool:
    """The Form's choices in inbox/, or Drive's conflict copy of them (`form_choices (1).json`): never an import."""
    return name == "form_choices.json" or _CONFLICT_CHOICES.fullmatch(name) is not None


def is_junk(name: str) -> bool:
    low = name.lower()
    return low in JUNK_NAMES or name.startswith("._") or low in DRIVE_TEMP_NAMES


@dataclass
class LayoutReport:
    root_missing: bool = False
    missing: list[str] = field(default_factory=list)
    unexpected: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    our_tmp: list[str] = field(default_factory=list)
    import_candidates: list[str] = field(default_factory=list)
    ignored: int = 0

    @property
    def ok(self) -> bool:
        return not (self.root_missing or self.missing or self.unexpected)

    def summary(self) -> str:
        if self.root_missing:
            return "the data root doesn't exist"
        parts = [
            f"{len(self.unexpected)} unexpected",
            f"{len(self.missing)} missing folder(s)",
            f"{len(self.warnings) + len(self.our_tmp)} warning(s)",
            f"{len(self.import_candidates)} import candidate(s)",
            f"{self.ignored} OS or Drive file(s) ignored",
        ]
        return ", ".join(parts)

    def details(self) -> str:
        """The file list, for `.local/logs/` and the page only."""
        out = []
        for title, items in (
            ("Missing managed folders", self.missing),
            ("Unexpected (hard fail)", self.unexpected),
            ("Warnings", self.warnings + [f"{p} (interrupted write; cleaned up by init and rebuild)" for p in self.our_tmp]),
            ("Import candidates in inbox/", self.import_candidates),
        ):
            if items:
                out.append(f"{title}:")
                out += [f"  {p}" for p in items]
        return "\n".join(out) or "Everything in the data root has an allowed name."


# ---- rules per managed folder (parts are relative to the folder) ------------


def _rule_private(parts: tuple[str, ...], is_dir: bool) -> str:
    if not is_dir and len(parts) == 1:
        if parts[0] in PRIVATE_FILES:
            return OK
        if _CONFLICT_BACKUP_STATE.fullmatch(parts[0]):
            return CONFLICT  # two machines wrote the shared backup record at once; the next backup rewrites it
    return BAD


def _rule_docs(parts, is_dir):  # staging/ and verified/
    if is_dir:
        return OK if len(parts) == 1 and _PROFILE.fullmatch(parts[0]) else BAD
    return OK if len(parts) == 2 and _PROFILE.fullmatch(parts[0]) and _DOC_FILE.fullmatch(parts[1]) else BAD


def _rule_events(parts, is_dir):
    if not _PROFILE.fullmatch(parts[0]):
        return BAD
    if is_dir:
        return OK if len(parts) == 1 or (len(parts) == 2 and _MONTH.fullmatch(parts[1])) else BAD
    if len(parts) == 3 and _MONTH.fullmatch(parts[1]):
        m = _EVENT_FILE.fullmatch(parts[2])
        if m and m.group("date")[:7] == parts[1]:
            return OK
    return BAD


def _rule_differentials(parts, is_dir):
    if is_dir:
        return OK if len(parts) == 1 and _PROFILE.fullmatch(parts[0]) else BAD
    return OK if len(parts) == 2 and _PROFILE.fullmatch(parts[0]) and _RUN_FILE.fullmatch(parts[1]) else BAD


def _phone_dir(name: str) -> bool:  # imports/phone/<yyyy-mm>/, or quarantine/ for responses import refused
    return bool(_MONTH.fullmatch(name)) or name == "quarantine"


def phone_id(name: str) -> str:
    """The response ID an archived file is named for, the same for Drive's conflict copies of it."""
    m = _RESPONSE_COPY.fullmatch(name)
    return m.group(1) if m else Path(name).stem


def phone_copies(root: Path) -> tuple[list[Path], list[str]]:
    """Drive's conflict copies in the phone archive: (those with the same bytes as a file kept before them, the places of
    those that differ). The first is `<id>.json`, or the lowest numbered copy when that is gone. A file that can't be
    read now is in neither list."""
    same: list[Path] = []
    differ: list[str] = []
    base = root / "imports" / "phone"
    try:
        folders = sorted(d for d in base.iterdir() if _phone_dir(d.name) and d.is_dir())
    except OSError:
        return same, differ
    for folder in folders:
        copies: dict[str, list[tuple[int, Path]]] = {}
        try:
            for p in folder.iterdir():
                if m := _RESPONSE_COPY.fullmatch(nfc(p.name)):
                    copies.setdefault(m.group(1), []).append((int(m.group(2)), p))
        except OSError:
            continue
        for rid, found in sorted(copies.items()):
            first = folder / f"{rid}.json"
            kept: list[bytes] = []
            try:
                if first.is_file():
                    kept.append(first.read_bytes())
            except OSError:
                continue
            for _n, p in sorted(found):
                try:
                    data = p.read_bytes()
                except OSError:
                    continue
                if data in kept:
                    same.append(p)
                    continue
                if kept:
                    differ.append(f"imports/phone/{folder.name}/{nfc(p.name)}")
                kept.append(data)
    return same, differ


def _rule_imports(parts, is_dir):
    if parts[0] == "phone":
        if is_dir:
            return OK if len(parts) == 1 or (len(parts) == 2 and _phone_dir(parts[1])) else BAD
        named = len(parts) == 3 and (_RESPONSE_FILE.fullmatch(parts[2]) or _RESPONSE_COPY.fullmatch(parts[2]))
        return OK if named and _phone_dir(parts[1]) else BAD
    if not _PROFILE.fullmatch(parts[0]):
        return BAD
    if len(parts) >= 2 and not _SLUG.fullmatch(parts[1]):
        return BAD
    if len(parts) >= 3:
        if not _IMPORT_DIR.fullmatch(parts[2]):
            return BAD
        if len(parts) == 3:
            return FREE if is_dir else BAD
        return FREE  # inside an import folder, files keep their own names
    return OK if is_dir else BAD


def _rule_exports(parts, is_dir):
    if not _PROFILE.fullmatch(parts[0]):
        return BAD
    if len(parts) == 1:
        return OK if is_dir else BAD
    if not _EXPORT_DIR.fullmatch(parts[1]):
        return BAD
    if len(parts) == 2:
        return FREE if is_dir else BAD
    return FREE


def _rule_mappings(parts, is_dir):
    if len(parts) == 1:
        if is_dir:
            return OK if parts[0] == "sources" else BAD
        return OK if parts[0] in MAPPING_FILES else BAD
    if parts[0] == "sources":
        if len(parts) == 2:
            return OK if is_dir and _PROFILE.fullmatch(parts[1]) else BAD
        if len(parts) == 3:
            return OK if not is_dir and _PROFILE.fullmatch(parts[1]) and parts[2].endswith(".toml") and _SLUG.fullmatch(parts[2][:-5]) else BAD
    return BAD


def _rule_inbox(parts, is_dir):
    if len(parts) == 1:
        if is_dir:
            return OK if parts[0] == "phone" else CANDIDATE
        if parts[0] == "form_choices.json" or parts[0].lower().endswith(".gsheet"):
            return OK
        if _CONFLICT_CHOICES.fullmatch(parts[0]):
            return CONFLICT
        return CANDIDATE
    if parts[0] == "phone" and len(parts) == 2 and not is_dir and _RESPONSE_FILE.fullmatch(parts[1]):
        return OK
    return CANDIDATE


def _rule_refcache(parts, is_dir):
    if is_dir:
        return OK if len(parts) == 1 and _SLUG.fullmatch(parts[0]) else WARN
    return OK if len(parts) == 2 and _SLUG.fullmatch(parts[0]) and _REFCACHE_FILE.fullmatch(parts[1]) else WARN


def _rule_locks(parts, is_dir):
    if not is_dir and len(parts) == 1:
        if _LOCK_FILE.fullmatch(parts[0]):
            return OK
        if _CONFLICT_LOCK.fullmatch(parts[0]):
            return CONFLICT
    return BAD


RULES = {
    "private": _rule_private,
    "staging": _rule_docs,
    "verified": _rule_docs,
    "events": _rule_events,
    "differentials": _rule_differentials,
    "imports": _rule_imports,
    "inbox": _rule_inbox,
    "exports": _rule_exports,
    "mappings": _rule_mappings,
    "refcache": _rule_refcache,
    "locks": _rule_locks,
}


def _walk(folder: Path, rule, prefix: tuple[str, ...], rep: LayoutReport, top: str, free: bool = False) -> None:
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name)
    except OSError:
        rep.unexpected.append("/".join((top, *prefix)) + "/ (unreadable)")
        return
    for entry in entries:
        name = nfc(entry.name)
        if is_junk(name):
            rep.ignored += 1
            continue
        parts = (*prefix, name)
        rel = "/".join((top, *parts))
        if entry.is_symlink() or entry.is_junction():
            rep.unexpected.append(rel + " (link)")
            continue
        is_dir = entry.is_dir(follow_symlinks=False)
        if not is_dir and name.lower().endswith(".tmp"):
            (rep.our_tmp if OUR_TMP.fullmatch(name) else rep.warnings).append(rel)
            continue
        verdict = FREE if free else rule(parts, is_dir)
        if verdict == BAD:
            rep.unexpected.append(rel + ("/" if is_dir else ""))
            continue
        if verdict == CONFLICT:
            rep.warnings.append(rel + CONFLICT_ADVICE)
            continue
        if verdict == WARN:
            rep.warnings.append(rel + ("/" if is_dir else ""))
            if not is_dir:
                continue
        if verdict == CANDIDATE and not is_dir:
            rep.import_candidates.append(rel)
            continue
        if is_dir:
            _walk(Path(entry.path), rule, parts, rep, top, free=(verdict == FREE))


def check_layout(root: Path) -> LayoutReport:
    rep = LayoutReport()
    if not root.is_dir():
        rep.root_missing = True
        return rep
    present = set()
    for entry in sorted(os.scandir(root), key=lambda e: e.name):
        name = nfc(entry.name)
        if is_junk(name):
            rep.ignored += 1
            continue
        if name in MANAGED and entry.is_dir(follow_symlinks=False) and not (entry.is_symlink() or entry.is_junction()):
            present.add(name)
            _walk(Path(entry.path), RULES[name], (), rep, name)
        elif not entry.is_dir() and name.lower().endswith(".tmp"):
            (rep.our_tmp if OUR_TMP.fullmatch(name) else rep.warnings).append(name)
        else:
            rep.unexpected.append(name + ("/" if entry.is_dir() else ""))
    rep.warnings += [f"{p} (a second copy of a phone response, with different contents; both are kept)" for p in phone_copies(root)[1]]
    rep.missing = [m for m in MANAGED if m not in present]
    return rep


def cleanup_our_tmp(root: Path, rep: LayoutReport) -> int:
    """Remove our own interrupted `*.tmp` writes. Returns how many were removed."""
    n = 0
    for rel in rep.our_tmp:
        try:
            (root / rel).unlink()
            n += 1
        except FileNotFoundError:
            pass
    rep.our_tmp = []
    return n


def iter_files(base: Path, exclude: list[Path] | None = None, onerror=None, exclude_patterns: Sequence[str] = ()):
    """Yield (relative posix path, absolute path) for every non-junk file below `base`, sorted.
    A folder or file matching `exclude` or `exclude_patterns` is skipped, and an excluded folder isn't entered.
    A folder that can't be read is skipped, unless `onerror` (called with the OSError) raises."""
    ex = exclude or []

    def _rel(rel_dir: Path, name: str) -> str:
        r = (rel_dir / name).as_posix()
        return r[2:] if r.startswith("./") else r

    for dirpath, dirnames, filenames in os.walk(base, onerror=onerror):
        rel_dir = Path(dirpath).relative_to(base)
        dirnames[:] = sorted(
            d for d in dirnames
            if not is_junk(d) and not is_excluded_path(Path(dirpath) / d, ex, exclude_patterns, rel=_rel(rel_dir, d))
        )
        for name in sorted(filenames):
            rel = _rel(rel_dir, name)
            if is_junk(name) or is_excluded_path(Path(dirpath) / name, ex, exclude_patterns, rel=rel):
                continue
            yield rel, Path(dirpath) / name
