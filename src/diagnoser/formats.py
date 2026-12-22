"""Format listings for M1.0 (PLAN §6 M1.0, §9): what the exports look like inside.

- the Genome reports folder: every file, with the header row of each TSV or
  CSV and the key structure of each JSON (never the values);
- exports dropped into `inbox/`, such as a Google Health Takeout zip or the
  medical-records export: folders and extensions, the header of the first
  CSV or TSV and the keys of the first JSON in each folder, and, for FHIR,
  the count of each resourceType.

These settle the importers' formats. The listings name files and folders, so
they go only to `.local/logs/` and the page; commands print counts.
"""

from __future__ import annotations

import csv
import io
import json
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from diagnoser.layout import is_form_choices, is_junk, iter_files
from diagnoser.paths import is_excluded_path, nfc

MAX_JSON_BYTES = 20 << 20
MAX_KEYS = 40
MAX_NDJSON_LINES = 5000


@dataclass
class Listing:
    title: str
    files: int = 0
    headers: int = 0
    lines: list[str] = field(default_factory=list)


def _header(data: bytes, ext: str) -> list[str] | None:
    text = data.decode("utf-8-sig", errors="replace")
    first = text.splitlines()[0] if text else ""
    if not first:
        return None
    delim = "\t" if ext == "tsv" or ("\t" in first and ext != "csv") else ","
    return next(csv.reader(io.StringIO(first), delimiter=delim), None)


def _keys(obj) -> str:
    if isinstance(obj, dict):
        keys = list(obj)
        more = f", … {len(keys) - MAX_KEYS} more" if len(keys) > MAX_KEYS else ""
        return "{" + ", ".join(str(k) for k in keys[:MAX_KEYS]) + more + "}"
    if isinstance(obj, list):
        inner = _keys(obj[0]) if obj and isinstance(obj[0], (dict, list)) else (type(obj[0]).__name__ if obj else "")
        return f"[{len(obj)} × {inner}]"
    return type(obj).__name__


def _fhir_counts(resources) -> dict[str, int]:
    counts: dict[str, int] = {}
    for r in resources:
        if isinstance(r, dict) and isinstance(r.get("resourceType"), str):
            counts[r["resourceType"]] = counts.get(r["resourceType"], 0) + 1
    return dict(sorted(counts.items()))


def _json_shape(data: bytes) -> str:
    if len(data) > MAX_JSON_BYTES:
        return "JSON, too large to read here"
    try:
        obj = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "not valid JSON"
    shape = _keys(obj)
    if isinstance(obj, dict) and obj.get("resourceType") == "Bundle":
        entries = [e.get("resource") for e in obj.get("entry", []) if isinstance(e, dict)]
        counts = _fhir_counts(entries)
        shape += "; FHIR Bundle (" + (obj.get("type") or "no type") + "): " + (
            ", ".join(f"{k} {v}" for k, v in counts.items()) or "no entries"
        )
    elif isinstance(obj, dict) and isinstance(obj.get("resourceType"), str):
        shape += f"; FHIR {obj['resourceType']}"
    return shape


def _ndjson_shape(data: bytes) -> str:
    # Split as bytes: a text's splitlines() also splits inside a string at U+2028, U+2029 or U+0085.
    lines = [b.decode("utf-8", errors="replace") for b in data.removeprefix(b"\xef\xbb\xbf").splitlines()]
    objs = []
    for line in lines[:MAX_NDJSON_LINES]:
        try:
            objs.append(json.loads(line))
        except json.JSONDecodeError:
            return "not valid NDJSON"
    first = _keys(objs[0]) if objs else "empty"
    counts = _fhir_counts(objs)
    fhir = ("; FHIR: " + ", ".join(f"{k} {v}" for k, v in counts.items())) if counts else ""
    return f"{len(lines)} line(s), first {first}{fhir}"


def _describe(name: str, read) -> tuple[str, bool]:
    """One file: (description, whether a header or key structure was recorded)."""
    ext = PurePosixPath(name).suffix.lower().lstrip(".")
    try:
        if ext in ("tsv", "csv", "txt"):
            head = _header(read(64 << 10), ext)
            if ext == "txt" and (not head or len(head) < 2):
                return "text", False
            return ("columns: " + " | ".join(head)) if head else "empty", bool(head)
        if ext == "json":
            return _json_shape(read(None)), True
        if ext == "ndjson":
            return _ndjson_shape(read(None)), True
    except OSError:
        return "unreadable", False
    return ext or "no extension", False


def _from_entries(listing: Listing, entries, *, by_name: bool = False) -> Listing:
    """entries: (posix relative path, size, reader) sorted by path.

    An export repeats one format across many files, so the first file of each (folder,
    extension) is described. A Genome sample folder holds many different reports, and every
    sample has the same set, so there the first file of each name is (`by_name`).
    """
    seen_first: set = set()
    by_folder: dict[str, dict[str, int]] = {}
    for rel, size, read in entries:
        listing.files += 1
        folder = str(PurePosixPath(rel).parent)
        ext = PurePosixPath(rel).suffix.lower() or "(none)"
        counts = by_folder.setdefault(folder, {})
        counts[ext] = counts.get(ext, 0) + 1
        key = PurePosixPath(rel).name.lower() if by_name else (folder, ext)
        if key in seen_first:
            continue
        seen_first.add(key)
        desc, recorded = _describe(rel, read)
        listing.headers += int(recorded)
        listing.lines.append(f"  {rel} ({size} bytes): {desc}")
    listing.lines.append("  Files per folder and extension:")
    for folder in sorted(by_folder):
        exts = ", ".join(f"{e} {n}" for e, n in sorted(by_folder[folder].items()))
        listing.lines.append(f"    {folder}/: {exts}")
    return listing


def _folder_entries(base: Path, exclude: list[Path] | None = None, exclude_patterns: Sequence[str] = ()):
    for rel, path in iter_files(base, exclude, exclude_patterns=exclude_patterns):
        if is_excluded_path(path, exclude or (), exclude_patterns, rel=rel):
            continue  # [inventory] exclude: another person's files are never read

        def read(n, p=path):
            with open(p, "rb") as fh:
                return fh.read() if n is None else fh.read(n)

        yield nfc(rel), path.stat().st_size, read


def _zip_entries(zf: zipfile.ZipFile):
    for info in sorted(zf.infolist(), key=lambda i: i.filename):
        if info.is_dir() or any(is_junk(part) for part in PurePosixPath(info.filename).parts):
            continue
        if info.filename.startswith("__MACOSX/"):
            continue

        def read(n, i=info):
            with zf.open(i) as fh:
                return fh.read() if n is None else fh.read(n)

        yield nfc(info.filename), info.file_size, read


def describe_folder(title: str, base: Path) -> Listing:
    return _from_entries(Listing(title), _folder_entries(base))


def describe_genome(
    reports: Path | None,
    exclude: list[Path] | None = None,
    exclude_patterns: Sequence[str] = (),
) -> Listing | None:
    if reports is None or not reports.is_dir():
        return None
    return _from_entries(Listing("Genome reports"), _folder_entries(reports, exclude, exclude_patterns), by_name=True)


def describe_inbox(data_root: Path) -> list[Listing]:
    """Each export dropped in inbox/: a zip, a folder, or a single file."""
    inbox = data_root / "inbox"
    out: list[Listing] = []
    if not inbox.is_dir():
        return out
    for item in sorted(inbox.iterdir(), key=lambda p: p.name):
        name = nfc(item.name)
        if is_junk(name) or name == "phone" or is_form_choices(name) or name.lower().endswith(".gsheet"):
            continue
        title = f"inbox/{name}"
        if item.is_dir():
            out.append(describe_folder(title, item))
        elif name.lower().endswith(".zip"):
            try:
                with zipfile.ZipFile(item) as zf:
                    out.append(_from_entries(Listing(title), _zip_entries(zf)))
            except (OSError, zipfile.BadZipFile):
                out.append(Listing(title, lines=["  not a readable zip"]))
        else:
            def read(n, p=item):
                with open(p, "rb") as fh:
                    return fh.read() if n is None else fh.read(n)

            out.append(_from_entries(Listing(title), [(name, item.stat().st_size, read)]))
    return out
