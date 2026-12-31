"""The M1.0 inventory: `private/inventory.json` (PLAN §4.4, §6 M1.0).

Each document is keyed by `doc_id` (the first 16 hex digits of its SHA-256)
and records its raw root token, its path relative to that root, the hash, and
what M1.0 learns about it: kind and format, page count, and each page's kind
(digital, scan, scan with a text layer, blank). A tabular or text document
(PLAN §6.4) has a line count instead of pages.

Rules (PLAN §4.4):
- paths are relative to their raw root, use '/', and are NFC-normalized, and
  so are lookups, because files from a Mac or an iPhone can have NFD names;
- duplicates only warn: the same hash in several places is one document, with
  one primary location and the rest as `copies`;
- a moved file is re-linked by its hash;
- a raw root that isn't on this machine is left as it was, so the laptop and
  the desktop can each mount only some roots. A document is `missing` only
  when every root it was in has been scanned and it wasn't found;
- the owner assigns a profile on the page where a raw root mixes people (it
  is listed under more than one profile in `private/profiles.toml`). That
  choice is the only field the page writes, and a re-run keeps it;
- **a picture is a document only once the owner says so** on the page: a records
  folder can hold a photo of a rash or a person. `picture` holds that choice,
  and a re-run keeps it. Until then an image file is listed and counted as an
  other file, and `extract` never opens it;
- a folder or file listed under `[inventory] exclude` in machine.toml is never
  walked or read, and earlier entries found only there are dropped, not marked
  missing. It is for files that belong to no one in Diagnoser, such as another
  family member's;
- a new file that takes the place of an older document (the same path, or the
  same file name without its extension in the same folder, while the older one
  is no longer found) carries `new_copy_of`, that document's id. It is a
  warning only: the review queue and the extract dry run say so, and nothing is
  merged or skipped. Text and page counts aren't compared; the scan doesn't
  keep a text-layer hash, and reading every page again would cost more than
  the warning is worth. The owner can say on Setup's New papers page that the two
  differ: that clears the warning, and `kept_apart` carries the choice to later
  files in the same place, such as a monthly export that keeps its name;
- a text too long for one document is kept under `long_texts`, and its parts
  are the documents (long_texts.py): each has its own `doc_id`, from its lines,
  and says in `part` which lines of which file it is.

The scan reads raw files but prints only counts and tokens. File names and
paths go to `.local/logs/` and the page.
"""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from diagnoser.config import MachineConfig
from diagnoser.errors import UserError
from diagnoser.ideas import PERSONAL
from diagnoser.layout import OUR_TMP, check_layout, is_junk
from diagnoser.pages import (
    BLANK,
    CLASSIFIER_VERSION,
    DIGITAL,
    DOCUMENT_KINDS,
    IMAGE,
    LINE_KINDS,
    PAGE_FILE_KINDS,
    PAGE_KINDS,
    REREAD_KINDS,
    SCAN,
    SCAN_TEXT,
    TABULAR,
    TEXT,
    classify_file,
    is_web_asset,
    sniff,
    source_kind,
)
from diagnoser.paths import atomic_write_text, is_excluded_path, is_within, nfc, rel_key
from diagnoser.records import AUTHORS
from diagnoser.serve.tasks import TaskCancelled

VERSION = 2

KIND_LABELS = {DIGITAL: "digital", SCAN: "scan", SCAN_TEXT: "scan with a text layer", BLANK: "blank"}


# The owner's word on a picture (`Entry.picture`); None until it is given.
PICTURE_DOCUMENT, PICTURE_OTHER = "document", "not_document"
PICTURE_CHOICES = (PICTURE_DOCUMENT, PICTURE_OTHER)
# Who wrote a document (`Entry.author`, one of records.AUTHORS); None until the owner says. A personal one is sent only
# once the owner has seen what would go (`Entry.sending`, sending.py). KEEP_NOTE holds for any document, whoever wrote it
# and before anyone has said so: it is never sent.
SEND, KEEP_NOTE, LEAVE_OUT = "send", "note", "leave"
SENDING_CHOICES = (SEND, KEEP_NOTE, LEAVE_OUT)


def doc_id_for(sha256: str) -> str:
    return sha256[:16]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class Part:
    """Which lines of a long text a document is (long_texts.py)."""

    sha256: str  # the whole file's
    n: int  # the n-th of `total`
    total: int
    line: int  # its first and last line in the whole text, from 1
    line_end: int
    head: str  # a hash of its first lines, to find it again in a later copy of the file

    @property
    def words(self) -> str:
        return f"part {self.n} of {self.total}"


@dataclass
class Entry:
    doc_id: str
    root: str
    path: str
    sha256: str
    size: int | None = None
    kind: str | None = None  # pdf, image, tabular, text or other
    format: str | None = None
    pages: int | None = None
    page_kinds: list[str] = field(default_factory=list)
    problem: str | None = None  # encrypted, unreadable or too large
    lines: int | None = None  # a tabular or text document's line count
    classifier: str | None = None
    copies: list[tuple[str, str]] = field(default_factory=list)
    profile: str | None = None  # the owner's choice on the page, for a mixed raw root
    missing: bool = False
    new_copy_of: str | None = None  # doc_id of an older document this file took the place of (a warning only)
    kept_apart: str | None = None  # the doc_id `new_copy_of` held, once the owner said the two are different documents
    picture: str | None = None  # the owner's word on an image file: "document" or "not_document"
    author: str | None = None  # the owner's word on who wrote it: a clinic ("provider"), "self" or "ai"
    author_assumed: bool = False  # `author` is the folder's remembered answer; nobody has said it of this file
    sending: str | None = None  # the owner's word: "note" (keep it here) on any document, "send" or "leave" on a personal one
    approved: str | None = None  # for "send": the mark of exactly what the owner was shown (sending.py)
    part: Part | None = None  # for a part of a long text; `path` is the file's and `sha256` is of the part's own lines
    parts: list[tuple[str, int, int]] = field(default_factory=list)  # a long text's own: each part's doc_id, first and last line

    @property
    def name(self) -> str:
        """The file's name, with which part of it this is, for the page."""
        return PurePosixPath(self.path).name + (f" ({self.part.words})" if self.part else "")

    @property
    def file_sha256(self) -> str:
        """The hash of the file on disk, which a part's own `sha256` isn't."""
        return self.part.sha256 if self.part else self.sha256

    @property
    def locations(self) -> list[tuple[str, str]]:
        return [(self.root, self.path), *self.copies]

    @property
    def source_kind(self) -> str | None:
        """The document's route (pages.py); None for a file that isn't one, a picture the owner hasn't approved included."""
        return source_kind(self.kind or "", self.page_kinds) if self.is_document else None

    @property
    def is_document(self) -> bool:
        return self.kind in DOCUMENT_KINDS and (self.kind != IMAGE or self.picture == PICTURE_DOCUMENT)

    @property
    def picture_format(self) -> str | None:
        """The format of an image file, None for a PDF."""
        return None if self.kind == "pdf" else self.format

    @property
    def undecided_picture(self) -> bool:
        return self.kind == IMAGE and self.picture not in PICTURE_CHOICES

    @property
    def kept_as_note(self) -> bool:
        """A document the owner keeps on this computer, whoever wrote it: read into a scrubbed note, never sent."""
        return self.sending == KEEP_NOTE

    @property
    def left_out(self) -> bool:
        return self.author in PERSONAL and self.sending == LEAVE_OUT

    @classmethod
    def from_json(cls, doc_id: str, v: dict) -> "Entry":
        author = v.get("author") or v.get(_AUTHOR_OF_KEPT)
        return cls(
            doc_id=doc_id,
            root=v["root"],
            path=rel_key(v["path"]),
            sha256=v["sha256"],
            size=v.get("size"),
            kind=v.get("kind"),
            format=v.get("format"),
            pages=v.get("pages"),
            page_kinds=list(v.get("page_kinds", [])),
            problem=v.get("problem"),
            lines=v.get("lines"),
            classifier=v.get("classifier"),
            copies=sorted((c["root"], rel_key(c["path"])) for c in v.get("copies", [])),
            profile=v.get("profile"),
            missing=bool(v.get("missing", False)),
            new_copy_of=v.get("new_copy_of"),
            kept_apart=v.get("kept_apart"),
            picture=v.get("picture") if v.get("picture") in PICTURE_CHOICES else None,
            author=author if author in AUTHORS else None,
            author_assumed=bool(v.get("author_assumed", False)),
            sending=v.get("sending") if v.get("sending") in SENDING_CHOICES else None,
            approved=v.get("approved") if isinstance(v.get("approved"), str) else None,
            part=Part(**{k: v["part"][k] for k in _PART_FIELDS}) if v.get("part") else None,
            parts=[(p["doc_id"], p["line"], p["line_end"]) for p in v.get("parts", [])],
        )

    def to_json(self) -> dict:
        out: dict = {"root": self.root, "path": self.path, "sha256": self.sha256}
        for key in ("size", "kind", "format", "pages", "problem", "lines", "classifier", "profile", "new_copy_of", "kept_apart", "picture",
                    "author", "sending", "approved"):
            value = getattr(self, key)
            if value is not None:
                out[key] = value
        if self.kept_as_note and self.author is not None and self.author not in PERSONAL:
            out[_AUTHOR_OF_KEPT] = out.pop("author")
        if self.page_kinds:
            out["page_kinds"] = list(self.page_kinds)
        if self.copies:
            out["copies"] = [{"root": r, "path": p} for r, p in sorted(self.copies)]
        if self.missing:
            out["missing"] = True
        if self.author_assumed:
            out["author_assumed"] = True
        if self.part:
            out["part"] = {k: getattr(self.part, k) for k in _PART_FIELDS}
        if self.parts:
            out["parts"] = [{"doc_id": d, "line": a, "line_end": b} for d, a, b in self.parts]
        return out


# Where the file names the author of a clinic's document that is kept here. A version from before such a document could be kept
# would send it; it doesn't know this key, so it finds no author there and sends nothing until somebody gives one.
_AUTHOR_OF_KEPT = "author_of_kept"
_PART_FIELDS = ("sha256", "n", "total", "line", "line_end", "head")


@dataclass
class Inventory:
    entries: dict[str, Entry] = field(default_factory=dict)
    folder_authors: dict[tuple[str, str], str] = field(default_factory=dict)
    long_texts: dict[str, Entry] = field(default_factory=dict)  # the files read in parts, by their own hash; no documents

    @classmethod
    def load(cls, path: Path) -> "Inventory":
        """Read version 1 (M0: root, path, sha256) or version 2."""
        data = json.loads(path.read_text(encoding="utf-8"))
        docs = data.get("documents", {})
        folder_authors: dict[tuple[str, str], str] = {}
        raw_fa = data.get("folder_authors")
        if raw_fa is not None:
            if not isinstance(raw_fa, dict):
                raise TypeError("folder_authors must be a mapping")
            for r_tok, folders in raw_fa.items():
                if not isinstance(r_tok, str) or not isinstance(folders, dict):
                    raise TypeError("folder_authors entries must map root -> folder -> author")
                for folder, author in folders.items():
                    if not isinstance(folder, str) or author not in AUTHORS:
                        continue
                    norm_folder = "(top folder)" if folder in ("", ".", "(top folder)") else rel_key(folder)
                    folder_authors[(r_tok, norm_folder)] = author
        return cls({k: Entry.from_json(k, v) for k, v in docs.items()}, folder_authors=folder_authors,
                   long_texts={k: Entry.from_json(k, v) for k, v in data.get("long_texts", {}).items()})

    @classmethod
    def load_or_empty(cls, path: Path) -> "Inventory":
        if not path.exists():
            return cls()
        try:
            return cls.load(path)
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            raise UserError("private/inventory.json isn't a valid inventory; restore it from Drive's version history") from None

    def to_json(self) -> str:
        docs = {k: e.to_json() for k, e in sorted(self.entries.items())}
        out: dict = {"version": VERSION, "documents": docs}
        if self.long_texts:
            out["long_texts"] = {k: e.to_json() for k, e in sorted(self.long_texts.items())}
        if self.folder_authors:
            nested: dict[str, dict[str, str]] = {}
            for (r_tok, folder), author in sorted(self.folder_authors.items()):
                if author in AUTHORS:
                    nested.setdefault(r_tok, {})[folder] = author
            if nested:
                out["folder_authors"] = nested
        return json.dumps(out, indent=2, ensure_ascii=False, sort_keys=False) + "\n"

    def add(self, root: str, rel: str, sha256: str) -> Entry:
        e = Entry(doc_id_for(sha256), root, rel_key(rel), sha256)
        self.entries[e.doc_id] = e
        return e

    def lookup(self, root: str, rel: str) -> Entry | None:
        key = rel_key(rel)
        for e in self.entries.values():
            if (root, key) in e.locations:
                return e
        return None

    def whole_of(self, doc_id: str) -> Entry | None:
        """The long text that this document is a part of; None for any other document."""
        e = self.entries.get(doc_id)
        return self.long_texts.get(doc_id_for(e.part.sha256)) if e is not None and e.part else None

    def parts_of(self, doc_id: str) -> list[Entry]:
        """The parts of the long text that this document is a part of, in their order; none for any other document."""
        whole = self.whole_of(doc_id)
        return [self.entries[d] for d in dict.fromkeys(d for d, _, _ in whole.parts) if d in self.entries] if whole else []

    def by_hash(self, sha256: str) -> Entry | None:
        return self.entries.get(doc_id_for(sha256))


# ---- profiles ------------------------------------------------------------------


ONE_PERSONS = "own_folders"  # in a person's profile: the folders of theirs that hold nobody else's papers


class Owners(dict):
    """raw root token -> the profiles whose papers may be in it.

    `nobody_said`: the folders that only one person listed while somebody else of the household has no folder at all, as
    when a daughter adds her father without one and herself with the folder that holds both their papers. Each new paper
    there is asked about, as in a folder two people list, until somebody says that it holds one person's papers only.
    A paper already read stays with the person whose records hold it, whoever is added later (`holder`)."""

    def __init__(self, data_root: Path | None = None):
        super().__init__()
        self.nobody_said: dict[str, str] = {}  # the folder -> the one person who listed it
        self._data_root, self._files, self._held = data_root, None, {}

    def holder(self, doc_id: str) -> str | None:
        """The person whose records hold a document already read."""
        if self._data_root is None:
            return None
        if self._files is None:
            self._files = {}
            for kind in ("staging", "verified"):
                for p in sorted((self._data_root / kind).glob("*/*.json")):
                    self._files.setdefault(p.stem, []).append((kind, p))
        if doc_id not in self._held:
            self._held[doc_id] = None
            if at := self._files.get(doc_id):
                kind, path = at[-1]
                if len({p.parent.name for _, p in at}) > 1:  # a move between two people that was cut short, or two computers' work
                    from diagnoser import not_mine

                    path = next((p for _, p in at if p.parent.name == not_mine.holder(self._data_root, doc_id)), path)
                self._held[doc_id] = path.parent.name if kind == "verified" or _has_record(path) else None
        return self._held[doc_id]


def root_owners(data_root: Path) -> Owners:
    """raw root token -> the profiles that list it in private/profiles.toml, and those who may have papers there too."""
    path = data_root / "private" / "profiles.toml"
    owners = Owners(data_root)
    if not path.exists():
        return owners
    try:
        profiles = tomllib.loads(path.read_text(encoding="utf-8")).get("profiles", {})
        for token in sorted(profiles):
            for r in profiles[token].get("raw_roots", []):
                owners.setdefault(str(r), []).append(token)
        folderless = [t for t in sorted(profiles) if not profiles[t].get("raw_roots")]
        for r, people in owners.items():
            if folderless and len(people) == 1 and r not in profiles[people[0]].get(ONE_PERSONS, []):
                owners.nobody_said[r] = people[0]
                people += folderless
    except tomllib.TOMLDecodeError:
        raise UserError("private/profiles.toml isn't valid TOML") from None
    except UnicodeDecodeError:
        raise UserError("private/profiles.toml isn't saved as UTF-8") from None
    except (AttributeError, TypeError):
        raise UserError("private/profiles.toml isn't a [profiles.<token>] table for each profile") from None
    return owners


def profile_of(e: Entry, owners: dict[str, list[str]]) -> str | None:
    """The owner's choice where there is one, else the raw root's only profile, else whoever's records hold it already."""
    if e.profile:
        return e.profile
    o = owners.get(e.root, [])
    if len(o) == 1:
        return o[0]
    return owners.holder(e.doc_id) if isinstance(owners, Owners) and o else None


# ---- the scan ------------------------------------------------------------------


@dataclass
class Hit:
    root: str
    rel: str
    path: Path
    size: int


@dataclass
class ScanReport:
    inventory: Inventory
    owners: dict[str, list[str]]
    scanned: list[str] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)  # tokens in machine.toml whose folder isn't here
    not_mounted: list[str] = field(default_factory=list)  # tokens in profiles.toml but not in machine.toml
    files: int = 0
    new: int = 0
    relinked: int = 0
    newly_missing: int = 0
    reappeared: int = 0
    classified: int = 0
    unreadable_files: list[tuple[str, str]] = field(default_factory=list)
    links: list[tuple[str, str]] = field(default_factory=list)
    tmp_files: list[tuple[str, str]] = field(default_factory=list)
    ignored: int = 0
    excludes: int = 0  # paths under [inventory] exclude
    excluded: int = 0  # folders or files the walk skipped because of them
    dropped: int = 0  # earlier entries removed because every place they were is excluded
    new_copies: int = 0  # unread files that look like a new copy of a document already read
    long_texts: int = 0  # texts too long for one document, split in this scan
    new_parts: int = 0  # the parts among them that weren't known
    kept_parts: int = 0  # the ones that were

    @property
    def duplicates(self) -> int:
        files = [*self.inventory.entries.values(), *self.inventory.long_texts.values()]
        return sum(len(e.copies) for e in files if not e.missing)

    @property
    def missing(self) -> list[Entry]:
        return [e for e in self.inventory.entries.values() if e.missing]


def is_excluded(
    path: Path | str,
    exclude: Sequence[Path] = (),
    exclude_patterns: Sequence[str] = (),
    *,
    rel: str | None = None,
) -> bool:
    return is_excluded_path(path, exclude, exclude_patterns, rel=rel)


def _walk(
    base: Path,
    token: str,
    rep: ScanReport,
    prefix: str = "",
    exclude: Sequence[Path] | None = None,
    exclude_patterns: Sequence[str] = (),
):
    exclude = exclude or []
    try:
        entries = sorted(os.scandir(base), key=lambda d: d.name)
    except OSError:
        rep.unreadable_files.append((token, (prefix or ".") + "/"))
        return
    for d in entries:
        name = nfc(d.name)
        if is_junk(name):
            rep.ignored += 1
            continue
        rel = f"{prefix}/{name}" if prefix else name
        if (exclude or exclude_patterns) and is_excluded(d.path, exclude, exclude_patterns, rel=rel):
            rep.excluded += 1  # never walked or read
            continue
        if d.is_symlink() or d.is_junction():
            rep.links.append((token, rel))
            continue
        if d.is_dir(follow_symlinks=False):
            yield from _walk(Path(d.path), token, rep, rel, exclude, exclude_patterns)
            continue
        if name.lower().endswith(".tmp") or OUR_TMP.fullmatch(name):
            rep.tmp_files.append((token, rel))
            continue
        yield rel, Path(d.path)


MISSING_ROOT = (
    "inventory refused: the data root doesn't exist on this machine (is Drive running and syncing it?). "
    "Run `uv run diagnoser doctor`."
)


def _require_data_root(cfg: MachineConfig) -> Path:
    """Never create a stand-in data root: writing private/ into an empty folder would hide the real one."""
    if not cfg.data_root or not cfg.data_root.is_dir():
        raise UserError(MISSING_ROOT)
    return cfg.data_root


def _check_roots(cfg: MachineConfig) -> None:
    rep = check_layout(_require_data_root(cfg))
    if not rep.ok:
        raise UserError(f"inventory refused: the data root fails the allowed-names check ({rep.summary()}). Run `uv run diagnoser doctor`.")
    for token, base in cfg.raw_roots.items():
        if cfg.data_root and (is_within(cfg.data_root, base) or is_within(base, cfg.data_root)):
            raise UserError(
                f"inventory refused: raw root {token} and the data root overlap, so the inventory would read "
                "Diagnoser's own files. Move one of them, then run `uv run diagnoser doctor`."
            )


def scan(cfg: MachineConfig, *, classify: bool = True, on_progress=None, cancel=None) -> ScanReport:
    """Walk this machine's raw roots and return the merged inventory (not yet written)."""
    from diagnoser import long_texts

    _check_roots(cfg)
    if cancel is not None and cancel.is_set():
        raise TaskCancelled("Inventory scan cancelled.")
    root = cfg.data_root
    inv_path = root / "private" / "inventory.json"
    old = Inventory.load_or_empty(inv_path)
    files = {k: e for k, e in old.entries.items() if e.part is None} | old.long_texts  # what a file's own hash finds
    owners = root_owners(root)
    rep = ScanReport(inventory=Inventory(), owners=owners, excludes=len(cfg.exclude) + len(cfg.exclude_patterns))
    rep.not_mounted = sorted(set(owners) - set(cfg.raw_roots))

    def loc_excluded(loc: tuple[str, str]) -> bool:
        base = cfg.raw_roots.get(loc[0])
        return base is not None and is_excluded(base / loc[1], cfg.exclude, cfg.exclude_patterns, rel=loc[1])

    candidates: list[tuple[str, str, Path]] = []
    for token, base in sorted(cfg.raw_roots.items()):
        if not base.is_dir():
            rep.unavailable.append(token)
            continue
        rep.scanned.append(token)
        for rel, path in _walk(base, token, rep, exclude=cfg.exclude, exclude_patterns=cfg.exclude_patterns):
            if cancel is not None and cancel.is_set():
                raise TaskCancelled("Inventory scan cancelled.")
            candidates.append((token, rel, path))

    total = len(candidates)
    if on_progress is not None:
        on_progress(0, total)

    found: dict[str, list[Hit]] = {}
    for idx, (token, rel, path) in enumerate(candidates, start=1):
        if cancel is not None and cancel.is_set():
            raise TaskCancelled("Inventory scan cancelled.")
        try:
            sha = sha256_file(path)
            size = path.stat().st_size
        except OSError:
            rep.unreadable_files.append((token, rel))
        else:
            rep.files += 1
            found.setdefault(sha, []).append(Hit(token, rel_key(rel), path, size))
        if on_progress is not None:
            on_progress(idx, total)

    scanned = set(rep.scanned)
    entries: dict[str, Entry] = {}
    previous: dict[str, tuple[tuple[str, str], bool]] = {}
    old_places = {doc_id: list(e.locations) for doc_id, e in files.items()}
    excluded_only: dict[str, Entry] = {}
    for doc_id, e in files.items():
        previous[doc_id] = ((e.root, e.path), e.missing)
        if cfg.exclude or cfg.exclude_patterns:
            kept = [loc for loc in e.locations if not loc_excluded(loc)]
            if not kept:
                # Excluded, not missing: it leaves the inventory, unless the same file turns up elsewhere.
                excluded_only[doc_id] = e
                continue
            (e.root, e.path), e.copies = kept[0], kept[1:]
        # A missing document's last-known place is kept for the record, not as a location.
        e.copies = [] if e.missing else [loc for loc in e.locations if loc[0] not in scanned]
        entries[doc_id] = e

    hits_by_doc: dict[str, list[Hit]] = {}
    new_ids: set[str] = set()
    for sha, hits in found.items():
        doc_id = doc_id_for(sha)
        e = entries.get(doc_id)
        if e is None and doc_id in excluded_only:
            e = entries[doc_id] = excluded_only.pop(doc_id)  # re-linked, keeping the owner's profile
            e.copies = []
        if e is not None and e.sha256 != sha:
            raise UserError(f"two different files share doc_id {doc_id}; the inventory needs a longer id")
        if e is None:
            first = min(hits, key=lambda h: (h.root, h.rel))
            e = entries[doc_id] = Entry(doc_id, first.root, first.rel, sha)
            rep.new += 1
            new_ids.add(doc_id)
        e.copies = sorted(set(e.copies) | {(h.root, h.rel) for h in hits})
        e.size = hits[0].size
        hits_by_doc[doc_id] = sorted(hits, key=lambda h: (h.root, h.rel))
    rep.dropped = len(excluded_only)

    for doc_id, e in entries.items():
        locs = sorted(set(e.copies))
        prev = previous.get(doc_id)
        if not locs:
            e.copies = []
            if not e.missing:
                rep.newly_missing += 1
            e.missing = True
            continue
        primary = prev[0] if prev and prev[0] in locs else locs[0]
        if prev and prev[0] != primary:
            rep.relinked += 1
        if prev and prev[1]:
            rep.reappeared += 1
        e.root, e.path = primary
        e.copies = [loc for loc in locs if loc != primary]
        e.missing = False

    _flag_new_copies(entries, new_ids, old_places, scanned)

    if classify:
        for doc_id, hits in sorted(hits_by_doc.items()):
            if cancel is not None and cancel.is_set():
                raise TaskCancelled("Inventory scan cancelled.")
            e = entries[doc_id]
            if e.kind is not None and e.classifier == CLASSIFIER_VERSION:
                continue
            if e.kind is not None and e.kind not in REREAD_KINDS and e.classifier is not None:
                # A new classifier changes only what other files and pictures are, so the rest is never read again.
                e.classifier = CLASSIFIER_VERSION
                continue
            try:
                kind, fmt = sniff(hits[0].path)
            except OSError:
                e.kind, e.format, e.problem = "other", "none", "unreadable"
                e.pages, e.page_kinds, e.lines = None, [], None
            else:
                info = classify_file(hits[0].path, kind, fmt)
                e.kind, e.format, e.pages, e.page_kinds, e.problem, e.lines = (
                    info.kind, info.format, info.pages, info.page_kinds, info.problem, info.lines,
                )
            e.classifier = CLASSIFIER_VERSION
            rep.classified += 1

    long = long_texts.settle(cfg, rep, entries, old, new_ids, loc_excluded, split=classify)
    for doc_id in new_ids:
        _apply_folder_author(entries[doc_id], old.folder_authors)
    rep.inventory = Inventory(dict(sorted(entries.items())), folder_authors=dict(old.folder_authors), long_texts=long)
    rep.new_copies = new_copy_count(root, rep.inventory)
    return rep


def _stem_key(root: str, rel: str) -> tuple[str, str, str]:
    p = PurePosixPath(nfc(rel_key(rel)))
    return root, p.parent.as_posix(), p.stem.lower()


def _flag_new_copies(
    entries: dict[str, Entry],
    new_ids: set[str],
    old_places: dict[str, list[tuple[str, str]]],
    scanned: set[str],
) -> None:
    """Mark each new file that stands where an older document no longer is: the same path, else the same name in the same folder.

    The flag is set once, when the new file first appears, and kept until the owner says the two differ (`set_kept_apart`).
    A file that follows one kept apart in the same place is kept apart too, so a monthly export that keeps its name is
    not flagged each time. A copy named "name (1).pdf" in another folder while
    the original is still there is not caught: the original hasn't gone, and the scan doesn't compare content.

    A place counts as lost only in a root this scan covered, and when the older document isn't found there any more
    (the new file may well stand in it)."""
    if not new_ids:
        return
    by_path: dict[tuple[str, str], list[str]] = {}
    by_stem: dict[tuple[str, str, str], list[str]] = {}
    for doc_id, places in sorted(old_places.items()):
        if doc_id not in entries or doc_id in new_ids:
            continue
        e = entries[doc_id]
        kept = set() if e.missing else set(e.locations)
        for loc in places:
            if loc[0] not in scanned or loc in kept:
                continue
            by_path.setdefault(loc, []).append(doc_id)
            by_stem.setdefault(_stem_key(*loc), []).append(doc_id)
    for doc_id in sorted(new_ids):
        e = entries[doc_id]
        found: list[str] = []
        for loc in e.locations:
            found += by_path.get(loc, [])
        for loc in e.locations:
            found += by_stem.get(_stem_key(*loc), [])
        found = [d for d in found if d != doc_id]
        if any(entries[d].kept_apart for d in found):
            e.kept_apart = found[0]
        elif found:
            e.new_copy_of = found[0]
        if any(entries[d].kept_as_note for d in found):  # what the owner keeps here stays here when it is saved again
            e.sending = KEEP_NOTE


def _has_record(path: Path) -> bool:
    try:
        return "record" in json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return False


def is_read(data_root: Path, doc_id: str) -> bool:
    """A document that is verified, or staged with a record (a transcript cache alone is not)."""
    if any((data_root / "verified").glob(f"*/{doc_id}.json")):
        return True
    for path in (data_root / "staging").glob(f"*/{doc_id}.json"):
        try:
            if "record" in json.loads(path.read_text(encoding="utf-8")):
                return True
        except (OSError, ValueError):
            continue
    return False


_HOLDS = ("record", "transcripts", "not_mine", "moved_from")  # what a staging file can hold of a paper
DELETED = "deleted_at"  # in the staging file that is left of a paper deleted for good (`delete_paper`): when


def is_marker(staging: object) -> bool:
    """Whether a staging file is only what is left of a deleted paper. One that holds anything of a paper again (another
    computer's save won over the marker, say) is a paper like any other: it is listed, and can be deleted again."""
    return (isinstance(staging, dict) and bool(staging.get(DELETED)) and staging.get("status") == "skipped"
            and not any(staging.get(k) for k in _HOLDS))


def is_deleted(data_root: Path, doc_id: str) -> bool:
    """Whether the person deleted Diagnoser's copy of this paper for good. Its file may still be in their folder."""
    marked = False
    for path in (data_root / "staging").glob(f"*/{doc_id}.json"):
        try:
            staging = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if is_marker(staging):
            marked = True
        elif isinstance(staging, dict) and any(staging.get(k) for k in _HOLDS):
            return False  # another computer filed it under somebody else at the same moment
    return marked and not any((data_root / "verified").glob(f"*/{doc_id}.json"))


def read_original(data_root: Path, e: Entry) -> str | None:
    """The doc_id of a document already read that this file looks like a new copy of, else None."""
    if e.new_copy_of and e.new_copy_of != e.doc_id and is_read(data_root, e.new_copy_of) and not is_deleted(data_root, e.new_copy_of):
        return e.new_copy_of
    return None


def new_copy_count(data_root: Path, inv: Inventory) -> int:
    """Present files not read yet that look like a new copy of a document already read."""
    return sum(
        1 for e in inv.entries.values()
        if not e.missing and e.new_copy_of and read_original(data_root, e) and not is_read(data_root, e.doc_id)
    )


def set_kept_apart(data_root: Path, doc_id: str, apart: bool) -> bool:
    """The page's action: say a flagged file is a different document, or flag it again. Returns whether anything changed.

    Flagging again covers every file kept apart in the same place, or the next one there would still go unflagged."""
    path = data_root / "private" / "inventory.json"
    inv = Inventory.load_or_empty(path)
    e = inv.entries.get(doc_id)
    if e is None or not (e.new_copy_of if apart else e.kept_apart):
        return False
    if apart:
        e.kept_apart, e.new_copy_of = e.new_copy_of, None
    else:
        places = {_stem_key(*loc) for loc in e.locations}
        for other in inv.entries.values():
            if other.kept_apart and places & {_stem_key(*loc) for loc in other.locations}:
                other.new_copy_of, other.kept_apart = other.kept_apart, None
    atomic_write_text(path, inv.to_json())
    return True


def _apply_folder_author(e: Entry, folder_authors: dict[tuple[str, str], str]) -> bool:
    """Assign a saved folder default author to an undecided non-tabular document (never approving sending)."""
    if e.author is not None or not e.is_document or e.source_kind == TABULAR:
        return False
    author = folder_authors.get((e.root, folder_of(e.path)))
    if author not in AUTHORS:
        return False
    e.author, e.author_assumed = author, True
    return True


def ever_scanned(path: Path) -> bool:
    """Whether a scan wrote this list. `init` puts an empty one there first, in version 1, which no scan writes any more."""
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("version") != 1
    except FileNotFoundError:
        return False


def write(cfg: MachineConfig, inv: Inventory) -> None:
    """Write atomically, keeping any profile the page assigned, or choice about a picture, an author or a new copy it saved, while the scan ran."""
    path = _require_data_root(cfg) / "private" / "inventory.json"
    current = Inventory.load_or_empty(path)
    inv.folder_authors = dict(current.folder_authors)
    for doc_id, e in current.entries.items():
        if doc_id in inv.entries and e.profile and not inv.entries[doc_id].profile:
            inv.entries[doc_id].profile = e.profile
        if doc_id in inv.entries:
            for name in ("picture", "author", "author_assumed", "sending", "approved"):  # only the page sets these
                setattr(inv.entries[doc_id], name, getattr(e, name))
        if doc_id in inv.entries and (e.kept_apart or inv.entries[doc_id].kept_apart):  # only the page changes this on a known file
            inv.entries[doc_id].new_copy_of, inv.entries[doc_id].kept_apart = e.new_copy_of, e.kept_apart
    # Where a paper that is kept here stood, if this scan found it gone from there: another file has its place now.
    left = {_stem_key(*loc) for d, k in current.entries.items() if k.kept_as_note and (d not in inv.entries or inv.entries[d].missing) for loc in k.locations}
    for doc_id, e in inv.entries.items():
        if doc_id not in current.entries:
            _apply_folder_author(e, current.folder_authors)
            if e.part is None and left & {_stem_key(*loc) for loc in e.locations}:
                e.sending = KEEP_NOTE
            if (before := current.entries.get(e.new_copy_of or e.kept_apart or "")) is not None and before.kept_as_note:  # kept here while the scan ran
                e.sending = KEEP_NOTE
    for text in inv.long_texts.values():  # and the parts that a text kept here meanwhile got in this scan, as `long_texts._take_in` does
        parts = [inv.entries[d] for d, _, _ in text.parts if d in inv.entries]
        held = {p.kept_as_note for p in parts if p.doc_id in current.entries or p.sending}
        for p in parts:
            if p.doc_id not in current.entries and (held == {True} or True in held and p.author not in PERSONAL):
                p.sending = KEEP_NOTE
    atomic_write_text(path, inv.to_json())


def folder_of(rel_path: str) -> str:
    parent = PurePosixPath(rel_key(rel_path)).parent.as_posix()
    return "(top folder)" if parent in ("", ".") else parent


def folder_summary(inv: Inventory, owners: dict[str, list[str]]) -> list[dict]:
    """Group active (non-missing) entries by (root, folder) with document and web-asset counts."""
    groups: dict[tuple[str, str], dict] = {}
    for e in inv.entries.values():
        if e.missing:
            continue
        folder = folder_of(e.path)
        key = (e.root, folder)
        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "root": e.root,
                "folder": folder,
                "total": 0,
                "pdf_image": 0,
                "pictures": 0,
                "markdown_text": 0,
                "tabular": 0,
                "web_assets": 0,
                "other_docs": 0,
                "problems": 0,
                "profiles": set(),
            }
        g["total"] += 1
        if e.kind == IMAGE and not e.is_document:
            g["pictures"] += 1
        elif e.kind in PAGE_FILE_KINDS:
            g["pdf_image"] += 1
        elif e.kind == TEXT:
            g["markdown_text"] += 1
        elif e.kind == TABULAR:
            g["tabular"] += 1
        elif is_web_asset(e.kind, e.format):
            g["web_assets"] += 1
        else:
            g["other_docs"] += 1
        if e.problem:
            g["problems"] += 1
        prof = profile_of(e, owners)
        if prof:
            g["profiles"].add(prof)
    out = []
    for (_, _), g in sorted(groups.items(), key=lambda kv: (kv[0][0], "" if kv[0][1] == "(top folder)" else kv[0][1])):
        g["profiles"] = sorted(g["profiles"])
        out.append(g)
    return out


def forget_missing(
    data_root: Path,
    *,
    root_token: str = "",
    folder: str = "",
    doc_ids: list[str] | None = None,
    all_missing: bool = False,
) -> int:
    """Remove ONLY missing=True entries matching the selector from private/inventory.json."""
    path = data_root / "private" / "inventory.json"
    inv = Inventory.load_or_empty(path)
    if not inv.entries:
        return 0
    wanted_ids = set(doc_ids) if doc_ids is not None else None
    norm_folder = "(top folder)" if folder == "." else folder
    to_remove: list[str] = []
    for doc_id, e in inv.entries.items():
        if not e.missing:
            continue
        if all_missing:
            to_remove.append(doc_id)
        elif wanted_ids is not None:
            if doc_id in wanted_ids:
                to_remove.append(doc_id)
        elif root_token and e.root == root_token:
            if not norm_folder or folder_of(e.path) == norm_folder:
                to_remove.append(doc_id)
    if not to_remove:
        return 0
    for doc_id in to_remove:
        del inv.entries[doc_id]
    atomic_write_text(path, inv.to_json())
    return len(to_remove)


def assign_profiles(data_root: Path, choices: dict[str, str | None]) -> int:
    """The page's action: set (or clear, with None) the profile of documents in mixed raw roots."""
    path = data_root / "private" / "inventory.json"
    inv = Inventory.load_or_empty(path)
    owners = root_owners(data_root)
    changed = 0
    for doc_id in list(choices):  # the parts of one text are one person's: the page asks once
        for p in inv.parts_of(doc_id):
            choices = {p.doc_id: choices[doc_id]} | choices
    for doc_id, profile in choices.items():
        e = inv.entries.get(doc_id)
        if e is None:
            continue
        allowed = owners.get(e.root, [])
        if profile is not None and (len(allowed) < 2 or profile not in allowed):
            continue
        if e.profile != profile:
            e.profile = profile
            changed += 1
    if changed:
        atomic_write_text(path, inv.to_json())
    return changed


def unowned_folders(inv: Inventory, owners: dict[str, list[str]]) -> dict[str, int]:
    """Papers folder token -> how many files wait there, for the folders that are nobody's: there the owner says whose
    the folder is, and no file of it can be given to anyone before that."""
    out: dict[str, int] = {}
    for e in needs_profile(inv, owners):
        if not owners.get(e.root):
            out[e.root] = out.get(e.root, 0) + 1
    return dict(sorted(out.items()))


def undecided_pictures(inv: Inventory) -> int:
    """Image files here whose owner hasn't said yet whether they are documents."""
    return sum(1 for e in inv.entries.values() if e.undecided_picture and not e.missing)


def decide_pictures(data_root: Path, choices: dict[str, str | None]) -> int:
    """The page's action: say which image files are documents to read (None: not decided). Returns how many changed."""
    path = data_root / "private" / "inventory.json"
    inv = Inventory.load_or_empty(path)
    changed = 0
    for doc_id, choice in choices.items():
        e = inv.entries.get(doc_id)
        if e is None or e.kind != IMAGE or choice not in (None, *PICTURE_CHOICES) or e.picture == choice:
            continue
        e.picture = choice
        if choice == PICTURE_DOCUMENT:
            _apply_folder_author(e, inv.folder_authors)
        changed += 1
    if changed:
        atomic_write_text(path, inv.to_json())
    return changed


# ---- totals and details --------------------------------------------------------


@dataclass
class Totals:
    documents: int = 0
    pages: int = 0
    by_kind: dict[str, int] = field(default_factory=lambda: {k: 0 for k in PAGE_KINDS})
    lines: int = 0
    other_files: int = 0
    problems: dict[str, int] = field(default_factory=dict)
    by_format: dict[str, int] = field(default_factory=dict)  # every file, documents and others, by format

    def add(self, e: Entry) -> None:
        fmt = e.format or "none"
        self.by_format[fmt] = self.by_format.get(fmt, 0) + 1
        if not e.is_document:
            self.other_files += 1
        else:
            self.documents += 1
            self.pages += e.pages or 0
            self.lines += e.lines or 0
            for k in e.page_kinds:
                self.by_kind[k] = self.by_kind.get(k, 0) + 1
        if e.problem:
            self.problems[e.problem] = self.problems.get(e.problem, 0) + 1

    def line(self) -> str:
        kinds = ", ".join(f"{self.by_kind.get(k, 0)} {KIND_LABELS[k]}" for k in PAGE_KINDS)
        text = f"{self.documents} document(s), {self.pages} page(s) ({kinds})"
        if self.lines:
            text += f", {self.lines} line(s) of text and tables"
        text += f"; {self.other_files} other file(s)"
        if self.problems:
            text += "; " + ", ".join(f"{n} {p}" for p, n in sorted(self.problems.items()))
        if self.by_format:
            text += "; by format: " + self.formats()
        return text

    def formats(self) -> str:
        """`3 csv, 12 pdf, 1 xml`: every format, `other` ones included, never a file name."""
        return ", ".join(f"{n} {f}" for f, n in sorted(self.by_format.items()))


UNASSIGNED = ""  # the totals key for documents with no profile yet


def totals(inv: Inventory, owners: dict[str, list[str]]) -> dict[str, Totals]:
    out: dict[str, Totals] = {}
    for e in inv.entries.values():
        if e.missing:
            continue
        out.setdefault(profile_of(e, owners) or UNASSIGNED, Totals()).add(e)
    return dict(sorted(out.items()))


def needs_profile(inv: Inventory, owners: dict[str, list[str]]) -> list[Entry]:
    """The documents that nobody was picked for: a long text's parts count as one, so the page asks once.
    One the owner left out isn't asked about."""
    waiting = [
        e for e in inv.entries.values()
        if not e.missing and not e.left_out and not is_web_asset(e.kind, e.format) and (e.kind != IMAGE or e.is_document)
        and profile_of(e, owners) is None
    ]
    return list({e.file_sha256: e for e in reversed(waiting)}.values())[::-1]


def kinds_brief(e: Entry) -> str:
    if e.kind == IMAGE and not e.is_document:
        return f"{e.format}, a picture: " + ("not decided yet" if e.undecided_picture else "not a document")
    if not e.is_document:
        return e.format or "other"
    if e.part:
        return f"{e.format}, {e.part.words}: lines {e.part.line:,} to {e.part.line_end:,} of the file"
    if e.kind in LINE_KINDS:
        return f"{e.format}, " + (f"{e.lines} line(s)" if e.lines is not None else "lines unknown")
    counts = {k: e.page_kinds.count(k) for k in PAGE_KINDS if k in e.page_kinds}
    pages = f"{e.pages} page(s)" if e.pages is not None else "pages unknown"
    kinds = ", ".join(f"{n} {KIND_LABELS[k]}" for k, n in counts.items())
    return f"{e.format}, {pages}" + (f": {kinds}" if kinds else "")


def details(rep: ScanReport) -> str:
    """The full listing, with file names: for `.local/logs/` and the page only."""
    inv, owners = rep.inventory, rep.owners
    lines = ["Inventory details (names and paths: keep this file out of agents' reach).", ""]
    groups: dict[str, list[Entry]] = {}
    for e in inv.entries.values():
        if not e.missing:
            groups.setdefault(profile_of(e, owners) or UNASSIGNED, []).append(e)
    for profile in sorted(groups):
        lines.append(f"Profile {profile}:" if profile else "No profile yet:")
        for e in sorted(groups[profile], key=lambda x: (x.root, x.path)):
            extra = f" [{e.problem}]" if e.problem else ""
            lines.append(f"  {e.doc_id}  {e.root}/{e.path}  ({kinds_brief(e)}){extra}")
            for r, p in e.copies:
                lines.append(f"      also at {r}/{p}")
        lines.append("")
    for title, items in (
        ("Missing (every root they were in was scanned)", [f"{e.doc_id}  {e.root}/{e.path}" for e in rep.missing]),
        ("Unreadable files", [f"{r}/{p}" for r, p in rep.unreadable_files]),
        ("Links and junctions, skipped", [f"{r}/{p}" for r, p in rep.links]),
        ("Temporary files, skipped", [f"{r}/{p}" for r, p in rep.tmp_files]),
        ("Raw roots in machine.toml that aren't on this machine", rep.unavailable),
        ("Raw roots in profiles.toml that this machine doesn't mount", rep.not_mounted),
    ):
        if items:
            lines.append(f"{title}:")
            lines += [f"  {i}" for i in items]
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def summary_lines(rep: ScanReport) -> list[str]:
    """Counts and tokens only: safe for agents to read."""
    owners = rep.owners
    out = [
        f"Inventory: scanned {len(rep.scanned)} raw root(s)"
        + (f" ({', '.join(rep.scanned)})" if rep.scanned else "")
        + (f"; not on this machine: {', '.join(rep.unavailable)}" if rep.unavailable else "")
        + ".",
        f"Found {rep.files} file(s): {rep.new} new, {rep.relinked} re-linked, {rep.newly_missing} newly missing, "
        f"{rep.reappeared} back again, {rep.duplicates} duplicate cop(ies). Classified {rep.classified}.",
    ]
    for profile, t in totals(rep.inventory, owners).items():
        if profile:
            out.append(f"  {profile}: {t.line()}.")
    pending = needs_profile(rep.inventory, owners)
    if pending:
        by_root: dict[str, int] = {}
        for e in pending:
            by_root[e.root] = by_root.get(e.root, 0) + 1
        for token, n in sorted(by_root.items()):
            who = owners.get(token, [])
            why = f"raw root {token} is listed by {', '.join(who)}" if who else f"raw root {token} is in no profile"
            out.append(f"  No profile yet: {n} file(s), because {why}. Assign them on the page.")
    if waiting := undecided_pictures(rep.inventory):
        out.append(
            f"  Pictures not decided yet: {waiting}. None is read or sent until the owner says on the page's Inventory "
            "which are documents."
        )
    if rep.long_texts:
        out.append(
            f"  {rep.long_texts} text(s) too long for one document were split into parts: {rep.new_parts} new"
            + (f", {rep.kept_parts} already known" if rep.kept_parts else "") + "."
        )
    if rep.new_copies:
        out.append(
            f"  {rep.new_copies} new file(s) look like new copies of documents already read; "
            "`extract --dry-run` lists them. None is skipped."
        )
    if rep.missing:
        out.append(f"  Missing: {len(rep.missing)} document(s) no longer found in any scanned root.")
    skipped = len(rep.unreadable_files) + len(rep.links) + len(rep.tmp_files)
    if skipped:
        out.append(
            f"  Skipped: {len(rep.unreadable_files)} unreadable, {len(rep.links)} link(s), {len(rep.tmp_files)} temporary file(s)."
        )
    if rep.excludes:
        hint = "" if rep.excluded or rep.dropped else " None matched; check the paths with `uv run diagnoser doctor`."
        out.append(
            f"  Excluded: {rep.excludes} path(s) in machine.toml; {rep.excluded} folder(s) or file(s) skipped, "
            f"{rep.dropped} earlier entr(ies) removed.{hint}"
        )
    if rep.not_mounted:
        out.append(f"  Raw roots listed in profiles.toml but not mounted here: {', '.join(rep.not_mounted)}.")
    return out
