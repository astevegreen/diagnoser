"""Which papers "New papers" can read now and why the others wait, before anything is sent."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath

from diagnoser import extract, inventory, not_mine, pages, sending, sources, textdoc, transcribe, whose_paper, whose_peek
from diagnoser.config import EXTRACT_PAGE_CEILING, MachineConfig
from diagnoser.errors import UserError


@dataclass(frozen=True)
class ReadyFile:
    """A file that the next run would read, as the confirm screen names it."""

    doc_id: str
    name: str  # a long text's parts share their file's
    profile: str
    kind: str  # "pdf", "text", "csv", or "note" for one the owner keeps here
    pages: int  # the pages Gemini would get
    file_sha256: str
    way: str = ""  # how it goes (sending.way), which the run is held to
    author: str | None = None
    assumed: bool = False  # `author` is only the folder's remembered answer
    checked: bool = False  # the owner's or an AI chat's own: it goes masked, as the owner saw and allowed it
    parts: int = 1


@dataclass
class ExtractPreview:
    ready_pdf: int = 0
    ready_text: int = 0
    ready_csv: int = 0
    unmapped_csv: int = 0
    already_done: int = 0
    web_assets: int = 0
    kept_notes: int = 0  # the documents the owner chose to keep on this computer as notes; none is sent
    skipped: dict[str, int] = field(default_factory=dict)
    files: list[ReadyFile] = field(default_factory=list)  # every document counted as ready, one by one
    ways: dict[str, str] = field(default_factory=dict)  # doc_id -> how it goes, for `files` and the tables without a mapping
    pdf_pages: int = 0  # the pages of the ready PDFs and images that aren't blank
    pages: int = 0  # the pages Gemini would get: those, plus one for each text note it reads, plus `second_pages`
    second_pages: int = 0  # the most pages that go again, to the second model (extract.second_pages)
    second_model: str = ""  # that model, when a run would use it
    ceiling: int = EXTRACT_PAGE_CEILING  # machine.toml [extract] page_ceiling

    @property
    def estimate(self) -> str:
        return extract.estimate(self.pages)

    @property
    def page_cost(self) -> str:
        low, high = extract.PAGE_COST_USD
        return f"${low:.2f} to ${high:.2f}"

    @property
    def over(self) -> bool:
        return self.pages > self.ceiling

    @property
    def uses_gemini_count(self) -> int:
        return self.ready_pdf + self.ready_text

    @property
    def total_ready(self) -> int:
        return self.ready_pdf + self.ready_text + self.ready_csv + self.kept_notes

    @property
    def by_file(self) -> list[ReadyFile]:
        """The ready files as the owner knows them, by name: a long text is one, with its parts counted."""
        out: dict[tuple, ReadyFile] = {}
        for f in self.files:
            key = (f.file_sha256, f.kind, f.author, f.assumed)
            had = out.get(key)
            out[key] = f if had is None else replace(had, pages=had.pages + f.pages, parts=had.parts + 1)
        return sorted(out.values(), key=lambda f: f.name.lower())

    @property
    def shown_files(self) -> str:
        """The files the confirm screen names and how each goes, for its hidden field (`parse_shown`)."""
        return " ".join(f"{f.doc_id}:{f.way}" for f in self.files)

    @property
    def refused(self) -> int:
        """The papers whose reply was paid for and couldn't be used: only the page's own button sends them again."""
        return self.skipped.get(UNUSABLE, 0)

    @property
    def total_skipped(self) -> int:
        return self.unmapped_csv + sum(self.skipped.values())


SEND_AGAIN = "again"  # the batch of papers whose reply couldn't be used, sent only by its own button on New papers
UNUSABLE = "the AI reader answered, but its answer couldn't be used"
VALID_EXTRACT_TYPES = frozenset({"all", "pdf", "text", "csv", SEND_AGAIN})
EXTRACT_BATCH_CHOICES = (3, 5, 10)  # the confirm screen's batch sizes (setup_extract.html)


def parse_batch_limit(raw: str | int | None) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, int):
        if isinstance(raw, bool) or raw <= 0:
            raise UserError("Batch limit must be a positive whole number.")
        return raw
    cleaned = str(raw).strip()
    if not cleaned:
        return None
    try:
        val = int(cleaned)
    except ValueError:
        raise UserError("Batch limit must be a positive whole number.") from None
    if val <= 0:
        raise UserError("Batch limit must be a positive whole number.")
    return val


def select_extract_candidates(
    cfg: MachineConfig,
    *,
    file_type: str = "all",
    batch_limit: int | None = None,
    text_as_note: bool = False,
    model: str = transcribe.DEFAULT_MODEL,
) -> tuple[list[str] | None, ExtractPreview]:
    """Select filtered/limited ready document IDs and compute the matching ExtractPreview.

    A document whose paid Gemini reply was refused (under the default model) is skipped while it would go to Gemini;
    a text file staged as a local note never does. `SEND_AGAIN` picks exactly those, under every other rule here. One without an
    author, or a personal one the owner hasn't cleared, waits (sending.py)."""
    if file_type not in VALID_EXTRACT_TYPES:
        raise UserError("Unknown extract file type filter.")
    if batch_limit is not None and (isinstance(batch_limit, bool) or not isinstance(batch_limit, int) or batch_limit <= 0):
        raise UserError("Batch limit must be a positive whole number.")

    root, again = cfg.data_root, file_type == SEND_AGAIN
    text_as_note = text_as_note and not again
    ceiling = extract.page_ceiling(cfg)
    preview = ExtractPreview(ceiling=ceiling)
    if root is None:
        return ([] if (file_type != "all" or batch_limit is not None) else None), preview
    second_model = preview.second_model = extract.pair_ready(cfg, model)
    second_pages: dict[str, int] = {}  # doc_id -> the pages the second model may get

    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    owners = inventory.root_owners(root)
    try:
        tables = sources.load_all_tables(root)
    except (UserError, OSError):
        tables = []

    by_profile: dict[str, list[sources.SourceTable]] = {}
    for tbl in tables:
        by_profile.setdefault(tbl.profile, []).append(tbl)

    def _skip(reason: str) -> None:
        preview.skipped[reason] = preview.skipped.get(reason, 0) + 1

    personal = textdoc.Masker.from_identities(root / "private" / "identities.json", personal=True) if inv.entries else None
    listed = textdoc.Masker.from_identities(root / "private" / "identities.json").version if inv.entries else ""
    ready: dict[str, ReadyFile] = {}
    ready_items: list[tuple[str, str, int, bool]] = []  # doc_id, file type, pages Gemini would get, kept as a local note
    for doc_id, entry in sorted(inv.entries.items()):
        if any((root / "verified").glob(f"*/{doc_id}.json")) or extract.is_staged(root, doc_id):
            preview.already_done += 1
            continue
        uses_gemini = extract.uses_gemini(entry, text_as_note)
        if again and not (uses_gemini and extract.is_rejected(root, doc_id, entry.sha256, model, entry.approved)):
            continue
        if not entry.missing and not entry.problem and pages.is_web_asset(entry.kind, entry.format):
            preview.web_assets += 1
            continue
        if entry.kind == pages.IMAGE and not entry.is_document and not entry.missing:
            _skip(NO_PICTURE_ANSWER if entry.undecided_picture
                  else "pictures marked as not documents")
            continue
        if entry.missing:
            _skip(NO_LONGER_THERE)
            continue
        if entry.problem or not entry.is_document:
            _skip("couldn't be opened, or not a kind of file Diagnoser reads")
            continue
        if entry.source_kind not in (*extract.EXTRACTABLE, pages.TEXT, pages.TABULAR):
            _skip("blank or unclassified")
            continue
        if uses_gemini and not again and extract.is_rejected(root, doc_id, entry.sha256, model, entry.approved):
            _skip(UNUSABLE)
            continue
        if extract.too_long(entry, ceiling, text_as_note):
            _skip(extract.split_reason(ceiling))
            continue
        if entry.left_out:  # nobody has to say whose it is
            _skip(SENDING_SKIPS[sending.LEFT_OUT])
            continue
        prof = inventory.profile_of(entry, owners)
        if prof is None:
            _skip(NO_PERSON if owners.get(entry.root) else NOBODYS_FOLDER)
            continue
        base = cfg.raw_roots.get(entry.root)
        path = extract.locate(base, entry.path) if base else None
        if path is None:
            _skip("file not found on this machine")
            continue
        why = sending.blocked(entry, path, personal) if uses_gemini else None
        if why is not None:
            _skip(SENDING_SKIPS.get(why, why))
            continue
        sent = extract.pages_sent(entry, text_as_note)
        kind = "note" if entry.kept_as_note else {pages.TEXT: "text", pages.TABULAR: "csv"}.get(entry.source_kind, "pdf")
        ready[doc_id] = ReadyFile(doc_id, PurePosixPath(entry.path).name, prof, kind, sent, entry.file_sha256,
                                  way=sending.way(entry, prof, listed), author=entry.author, assumed=entry.author_assumed,
                                  checked=uses_gemini and entry.author in inventory.PERSONAL)
        if entry.kept_as_note:
            preview.kept_notes += 1
            ready_items.append((doc_id, "text" if entry.source_kind == pages.TEXT else "pdf", 0, True))
        elif entry.source_kind == pages.TEXT:
            preview.ready_text += 1
            ready_items.append((doc_id, "text", sent, False))
        elif entry.source_kind == pages.TABULAR:
            ptables = [t for t in by_profile.get(prof, []) if t.layout == "labs"]
            if sum(1 for t in ptables if sources.matches_file(path, t)) == 1:
                preview.ready_csv += 1
                ready_items.append((doc_id, "csv", 0, False))
            else:
                preview.unmapped_csv += 1
        else:
            preview.ready_pdf += 1
            preview.pdf_pages += sent
            ready_items.append((doc_id, "pdf", sent, False))
            if second_model:
                second_pages[doc_id] = extract.second_pages(entry, text_as_note)
    preview.second_pages = sum(second_pages.values())
    preview.pages = sum(n for _, _, n, _ in ready_items) + preview.second_pages

    preview.files = [ready[doc_id] for doc_id, _, _, _ in ready_items]
    preview.ways = {doc_id: f.way for doc_id, f in ready.items()}

    if file_type == "all" and batch_limit is None:
        return None, preview

    filtered = [item for item in ready_items if file_type in ("all", SEND_AGAIN) or item[1] == file_type]
    if batch_limit is not None:  # smallest first: a test batch of 3 files is never 3 long ones
        filtered = sorted(filtered, key=lambda item: item[2])[:batch_limit]

    second = sum(second_pages.get(doc_id, 0) for doc_id, _, _, _ in filtered)
    batch_preview = ExtractPreview(
        ready_pdf=sum(1 for _, cat, _, kept in filtered if cat == "pdf" and not kept),
        ready_text=sum(1 for _, cat, _, kept in filtered if cat == "text" and not kept),
        ready_csv=sum(1 for _, cat, _, _ in filtered if cat == "csv"),
        kept_notes=sum(1 for _, _, _, kept in filtered if kept),
        unmapped_csv=preview.unmapped_csv,
        already_done=preview.already_done,
        web_assets=preview.web_assets,
        skipped=dict(preview.skipped),
        files=[ready[doc_id] for doc_id, _, _, _ in filtered],
        ways={doc_id: ready[doc_id].way for doc_id, _, _, _ in filtered},
        pdf_pages=sum(n for _, cat, n, _ in filtered if cat == "pdf"),
        pages=sum(n for _, _, n, _ in filtered) + second,
        second_pages=second,
        second_model=second_model,
        ceiling=ceiling,
    )
    return [item[0] for item in filtered], batch_preview


class Doubts(dict):
    """doc_id -> why the paper may be somebody else's. `left`: the papers nobody had time to look at yet."""

    left: tuple[str, ...] = ()


def whose_doubts(cfg: MachineConfig, files: list[ReadyFile], *, seconds: float | None = whose_peek.SECONDS) -> Doubts:
    """doc_id -> why a paper that is ready to read may not be the person's it is down as, in plain words. Looked up on this
    computer, before anything is sent, for the papers with text of their own (whose_peek.py)."""
    if cfg.data_root is None or not files:
        return Doubts()
    known = whose_paper.people(cfg.data_root)
    inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
    names = not_mine.household(cfg.data_root)
    found = whose_peek.look(cfg, [inv.entries[f.doc_id] for f in files if f.doc_id in inv.entries], known, seconds=seconds)
    out = Doubts()
    out.left = found.left
    for f in files:
        peek = found.get(f.doc_id)
        if peek is not None and (block := (peek.doubt or {}).get(f.profile)) is not None:
            if not block["like"] and whose_paper.known(cfg.data_root, f.profile, block["key"]):
                continue  # the same name was said to be theirs on an earlier paper
            out[f.doc_id] = whose_paper.words(block, names.get(f.profile, f.profile), names)
    return out


def doubted_ids(cfg: MachineConfig, doc_ids: list[str]) -> list[str]:
    """Those of `doc_ids` that may be somebody else's, for the command line: never a name."""
    if cfg.data_root is None or not doc_ids:
        return []
    inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
    owners = inventory.root_owners(cfg.data_root)
    files = [ReadyFile(doc_id=d, name="", profile=inventory.profile_of(inv.entries[d], owners) or "", kind="", pages=0, file_sha256="")
             for d in doc_ids if d in inv.entries]
    found = whose_doubts(cfg, files, seconds=None)
    return [d for d in doc_ids if d in found]


NO_PERSON = "nobody has said whose they are"
NOBODYS_FOLDER = "in a papers folder that is nobody's yet"
NO_PICTURE_ANSWER = "pictures not decided yet: say on the Inventory page which are documents"
NO_LONGER_THERE = "no longer in the folder"
# Why a file waits, as the New papers page says it (sending.py gives the reasons an `extract` run prints).
SENDING_SKIPS = {
    sending.NO_AUTHOR: "nobody has said who wrote it",
    sending.NOT_APPROVED: "written by you or an AI, and not checked before sending",
    sending.CHANGED: "what would be sent changed since you checked it",
    sending.LEFT_OUT: "left out by you",
    sending.UNREADABLE: "couldn't be opened to show what would be sent",
}


def preview_extract(cfg: MachineConfig) -> ExtractPreview:
    """Read-only preview of unextracted files ready for extraction, plus skipped/unmapped counts."""
    _, preview = select_extract_candidates(cfg)
    return preview
