"""The papers not read yet as the pages show them: the counts, the papers folders, who wrote each one, and what is checked before sending."""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from diagnoser import extract, inventory, pages, review_queue, sending, sources, textdoc
from diagnoser.config import Context, MachineConfig
from diagnoser.errors import UserError
from diagnoser.paths import is_within
from diagnoser.setup_papers import (
    NO_LONGER_THERE, NO_PERSON, NO_PICTURE_ANSWER, NOBODYS_FOLDER, SENDING_SKIPS, UNUSABLE, ExtractPreview,
)


# Files that wait for nothing: gone, or set aside by the owner's own word.
_SETTLED = frozenset({NO_LONGER_THERE, "pictures marked as not documents", SENDING_SKIPS[sending.LEFT_OUT]})
AUTHOR_LABELS = {"provider": "A clinic, lab or pharmacy", "self": "Me", "ai": "An AI chat, or its summary"}


def unread_documents(root: Path, inv: inventory.Inventory, staged: bool = False) -> list[inventory.Entry]:
    """The documents here that need an author and aren't read yet, in folder order. With `staged`, the ones read already
    that wait in Review: `extract <doc_id>` can read one again, and goes by the same word."""
    done = {p.stem for p in (root / "verified").glob("*/*.json")}
    return sorted(
        (e for e in inv.entries.values() if sending.needs_author(e) and not e.missing and not e.problem and e.doc_id not in done
         and extract.is_staged(root, e.doc_id) == staged and not inventory.is_deleted(root, e.doc_id)),
        key=lambda e: (e.root, inventory.folder_of(e.path), e.path),
    )


@dataclass(frozen=True)
class NewPapers:
    """The files of the last scan that aren't read yet, for everybody. A file with copies counts once."""

    now: int = 0  # New papers can read them now, or offers to send one again whose reply couldn't be used
    later: int = 0  # can't be read yet; New papers says why (#waiting)
    asked: int = 0  # of `later`: the owner has to say who wrote them, or look at what would be sent
    unmapped: int = 0  # of `later`: spreadsheets without a column mapping

    @property
    def unread(self) -> int:
        """What New papers can go on with: read them, or ask who wrote them."""
        return self.now + self.asked

    @property
    def words(self) -> str:
        """For Home, through `banner_links.linked`."""
        out = f"New papers, for everybody: {self.now or 'none'} can be read now"
        return out + (f", {self.later} can't be read yet (see why they wait)" if self.later else "")


def new_papers(cfg: MachineConfig, inv: inventory.Inventory, owners: dict[str, list[str]]) -> NewPapers:
    """Counted from the inventory, since Home shows it on every visit: of the files, only spreadsheets are opened, to match
    their columns. So New papers may still find a file gone, or changed since the owner looked at it. It also lists files of
    a kind that is never read, such as a video; those aren't papers, so they aren't counted here."""
    root = cfg.data_root
    assert root is not None
    verified = {p.stem for p in (root / "verified").glob("*/*.json")}
    kept = {p.stem for p in (root / "staging").glob("*/*.json")}
    ceiling = extract.page_ceiling(cfg)
    try:
        tables = [t for t in sources.load_all_tables(root) if t.layout == "labs"]
    except (UserError, OSError):
        tables = []
    now: set[str] = set()
    later: set[str] = set()
    asked: set[str] = set()
    unmapped: set[str] = set()
    for doc_id, e in inv.entries.items():
        if doc_id in verified or e.missing or e.left_out or (doc_id in kept and extract.is_staged(root, doc_id)):
            continue
        sha = e.file_sha256
        if e.undecided_picture:
            later.add(sha)
            continue
        if not e.is_document:
            if e.problem and e.kind != pages.IMAGE and not pages.is_web_asset(e.kind, e.format):
                later.add(sha)
            continue
        whose = inventory.profile_of(e, owners)
        if (e.problem or e.source_kind not in (*extract.EXTRACTABLE, pages.TEXT, pages.TABULAR) or whose is None
                or extract.too_long(e, ceiling)):
            later.add(sha)
        elif e.source_kind == pages.TABULAR:
            base = cfg.raw_roots.get(e.root)
            path = extract.locate(base, e.path) if base else None
            fits = path is not None and sum(1 for t in tables if t.profile == whose and sources.matches_file(path, t)) == 1
            (now if fits else unmapped).add(sha)
        else:
            (asked if sending.undecided(e) in sending.WAITING else now).add(sha)
    asked, unmapped = asked - now, unmapped - now
    return NewPapers(len(now), len((later | asked | unmapped) - now), len(asked), len(unmapped))


def folder_words(ctx: Context, path: Path) -> str:
    """A papers folder as the owner finds it in File Explorer: from their own user folder on, without its name."""
    if ".shortcut-targets-by-id" in path.parts:  # where Drive keeps a folder that someone shared; nobody browses there
        return f"{path.name} (shared with you in Google Drive)"
    if is_within(path, ctx.home) and (rel := os.path.relpath(path, ctx.home)) != ".":
        return rel
    return str(path)


def folder_label(ctx: Context, path: Path) -> str:
    """A papers folder by its name and its place, as "Papers, in Documents": never the code it has in the settings."""
    words = folder_words(ctx, path)
    if not path.name or words.startswith(f"{path.name} ("):  # a whole disk, or a shared folder that says so itself
        return words
    return f"{path.name}, in {'your own user folder' if words == path.name else Path(words).parent}"


def folder_labels(ctx: Context, cfg: MachineConfig) -> dict[str, str]:
    """Each papers folder's label. Two that would read the same, as two shared folders of one name can, are numbered."""
    labels = {token: folder_label(ctx, path) for token, path in sorted(cfg.raw_roots.items())}
    same: dict[str, list[str]] = {}
    for token, label in labels.items():
        same.setdefault(label, []).append(token)
    return {t: f"{label}, folder {same[label].index(t) + 1}" if len(same[label]) > 1 else label for t, label in labels.items()}


def nothing_new(ctx: Context, cfg: MachineConfig, preview: ExtractPreview) -> tuple[str, str]:
    """(level, text) right after a look in the papers folders that found nothing to read: which folder, and what to do."""
    there, gone = _papers_folders(ctx, cfg)
    out = []
    if there:
        out.append(f"No new papers were found. Put the new paper in {_one_of(there)}.")
    if gone:
        out.append(_not_opened(gone))
    out.append("Then press Add new papers again.")
    return "warn" if gone else "info", " ".join(out + _others(cfg, preview))


def nothing_waiting(ctx: Context, cfg: MachineConfig, preview: ExtractPreview) -> tuple[str, str]:
    """(level, text) for New papers when it has nothing to read. The page doesn't look in the folders, so it speaks of the last look."""
    there, gone = _papers_folders(ctx, cfg)
    if not (cfg.data_root / "private" / "inventory.json").is_file():
        out = ["Your papers folders haven't been looked at yet. Press Add new papers to look."]
    else:
        out = [f"Nothing {'else ' if preview.refused else ''}is waiting to be read from the last look in your papers folders. Press Add new papers to look again."]
    if there:
        out.append(f"A new paper goes in {_one_of(there)}.")
    if gone:
        out.append(_not_opened(gone))
    return "warn" if gone else "info", " ".join(out + _others(cfg, preview))


def _papers_folders(ctx: Context, cfg: MachineConfig) -> tuple[list[str], list[str]]:
    """The papers folders that are there, and the ones that aren't."""
    there, gone = [], []
    for path in cfg.raw_roots.values():
        (there if path.is_dir() else gone).append(folder_words(ctx, path))
    return there, gone


def _one_of(folders: list[str]) -> str:
    return f"this folder: {folders[0]}" if len(folders) == 1 else f"one of these folders: {'; '.join(folders)}"


def _not_opened(gone: list[str]) -> str:
    return (f"{'This folder' if len(gone) == 1 else 'These folders'} couldn't be opened: {'; '.join(gone)}. "
            "If that is on another disk or in Google Drive, connect the disk or start Drive.")


def _others(cfg: MachineConfig, preview: ExtractPreview) -> list[str]:
    out = []
    if waiting := len(review_queue.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))):
        out.append(f"{waiting} paper(s) read earlier {'is' if waiting == 1 else 'are'} ready for your review.")
    if held := preview.unmapped_csv + sum(n for why, n in preview.skipped.items() if why not in _SETTLED and why != UNUSABLE):
        out.append(f"{held} other file(s) there can't be read as they are: see why they wait.")
    return out


def waits_on_inventory(preview: ExtractPreview) -> tuple[str, str, str] | None:
    """(text, address, button) when nothing is ready but files wait for an answer that is given on Inventory."""
    if n := preview.skipped.get(NOBODYS_FOLDER, 0):
        return (f"{n} new paper(s) can't be read yet: nobody has said whose papers are in {'its' if n == 1 else 'their'} folder.",
                "/inventory#whose-folder", "Next: say whose folder it is")
    if n := preview.skipped.get(NO_PERSON, 0):
        return (f"{n} new paper(s) can't be read yet: nobody has said whose {'it is' if n == 1 else 'they are'}.",
                "/inventory#assign", "Next: say whose " + ("it is" if n == 1 else "they are"))
    if n := preview.skipped.get(NO_PICTURE_ANSWER, 0):
        return (f"{n} picture(s) can't be read yet: nobody has said whether {'it is a paper' if n == 1 else 'they are papers'} to read.",
                "/inventory#pictures", "Next: look at the picture" + ("" if n == 1 else "s"))
    return None


def waiting_for_owner(root: Path, inv: inventory.Inventory) -> int:
    """The unread documents nobody gave an author, and the personal ones not decided on."""
    return len({e.file_sha256 for e in unread_documents(root, inv) if sending.undecided(e) in sending.WAITING and not e.kept_as_note})


def authors_model(cfg: MachineConfig) -> dict[str, Any]:
    """Who wrote each unread document, for the New papers page: the undecided by folder, the decided, and the personal ones
    with what the owner has said about sending them. `kept` are those that stay on this computer, whoever wrote them; one with no
    author waits for nothing. `staged` are those read already, which wait in Review."""
    root = cfg.data_root
    out: dict[str, Any] = {"folders": [], "decided": [], "personal": [], "staged": [], "kept": [], "folder_defaults": [], "undecided": 0, "to_check": 0, "labels": AUTHOR_LABELS}
    if root is None:
        return out
    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    out["folder_defaults"] = [
        {"root": r_tok, "folder": folder, "author": author}
        for (r_tok, folder), author in sorted(inv.folder_authors.items())
    ]
    waiting = unread_documents(root, inv)
    personal = textdoc.Masker.from_identities(root / "private" / "identities.json", personal=True) if waiting else None
    folders: dict[tuple[str, str], dict[str, Any]] = {}

    def _row(e: inventory.Entry) -> dict[str, Any]:
        return {"doc_id": e.doc_id, "name": e.name, "root": e.root, "folder": inventory.folder_of(e.path), "author": e.author or "",
                "assumed": e.author_assumed}

    out["staged"] = [_row(e) | {"personal": e.author in inventory.PERSONAL} for e in unread_documents(root, inv, staged=True)]
    for e in waiting:
        row = _row(e)
        folder = row["folder"]
        if e.kept_as_note:
            out["kept"].append(row)
        if e.author is None and e.kept_as_note:
            continue
        if e.author is None:
            group = folders.setdefault((e.root, folder), {"key": f"f{len(folders)}", "root": e.root, "folder": folder, "files": []})
            group["files"].append(row)
            out["undecided"] += 1
            continue
        out["decided"].append(row)
        if e.author not in inventory.PERSONAL:
            continue
        why = sending.undecided(e)
        if why is None:
            base = cfg.raw_roots.get(e.root)
            path = extract.locate(base, e.path) if base else None
            why = sending.blocked(e, path, personal) if path is not None else None
        state = "kept" if e.kept_as_note else {None: "send", sending.LEFT_OUT: "left", sending.CHANGED: "changed"}.get(why, "check")
        out["personal"].append(row | {"state": state})
        out["to_check"] += state in ("check", "changed")
    out["folders"] = list(folders.values())
    return out


def personal_file(cfg: MachineConfig, doc_id: str) -> tuple[inventory.Entry, Path]:
    """(entry, path) of an unread document the owner or an AI wrote, unchanged since the scan; else a refusal."""
    root = cfg.data_root
    entry = inventory.Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(doc_id) if root else None
    if entry is None or not sending.needs_author(entry) or entry.author not in inventory.PERSONAL:
        raise UserError("only a file that you or an AI chat wrote is checked before sending; say who wrote it on the New papers page first")
    base = cfg.raw_roots.get(entry.root)
    path = extract.locate(base, entry.path) if base and not entry.missing else None
    if path is None or entry.problem:
        raise UserError("the file can't be read where it was last seen. Press Scan record folders on Setup, then try again")
    if inventory.sha256_file(path) != entry.file_sha256:
        raise UserError("the file changed since the last scan. Press Scan record folders on Setup, then check it again")
    return entry, path


def personal_masker(root: Path) -> textdoc.Masker:
    return textdoc.Masker.from_identities(root / "private" / "identities.json", personal=True)


def page_picture(path: Path, entry: inventory.Entry, page: int) -> bytes:
    """The picture a scan page is sent as: the very JPEG `extract` makes."""
    with contextlib.closing(sending.each_page(path, entry.page_kinds, entry.picture_format)) as pages_:
        for n, kind, drawn in pages_:
            if n == page and kind != pages.DIGITAL:
                return extract.scan_image(drawn)
    raise UserError("that page isn't sent as a picture")


def new_copy_rows(cfg: MachineConfig) -> dict[str, list[dict[str, str]]]:
    """Files not verified yet that stand where a document already read was (`flagged`), and those the owner kept apart (`apart`)."""
    root = cfg.data_root
    out: dict[str, list[dict[str, str]]] = {"flagged": [], "apart": []}
    if root is None:
        return out
    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    for doc_id, e in sorted(inv.entries.items()):
        original = inventory.read_original(root, e) or e.kept_apart
        if e.missing or not original:
            continue
        if not e.kept_apart and any((root / "verified").glob(f"*/{doc_id}.json")):
            continue
        out["apart" if e.kept_apart else "flagged"].append({
            "doc_id": doc_id,
            "name": e.name,
            "original": original,
            "where": "Waiting in Review" if extract.is_staged(root, doc_id) else "Not extracted yet",
        })
    return out
