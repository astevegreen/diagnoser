"""Who wrote a document, what of it would go to Gemini, and the owner's word on sending it (PLAN §6.6).

**The author comes first.** Every document Gemini would read needs one of
`AUTHORS`, given on the New papers page: a clinic, the owner, or an AI chat. One
without is skipped and counted, like an undecided picture, and never assumed to
be a clinic's.

**A clinic's document** is sent as it always was. **A personal one** (`self` or
`ai`) is masked more widely (`textdoc.Masker` with `personal`) and goes nowhere
until the owner has looked at exactly what would be sent:

- a text, Word or web-page file: its masked, numbered lines;
- a PDF page with its own text: that text, masked, and no picture of the page;
- a scan or a photo: the picture, on which nothing can be masked.

`outgoing` builds that, both for the page that shows it and for `extract`, which
sends it. Its `mark` is a hash of the author, the masked text, and the file and
pages whose pictures go. The owner's approval keeps the mark (`Entry.approved`),
so another file, another author, or a privacy list that masks something else
asks again. `extract` checks it on what it is about to send.

**Every request**, a clinic's document too, is held to the `way` the document
was to go: `recheck` works it out again right before each one, from the
inventory, the profiles, the privacy list and the file as they are then. The
page can change any of them while a run goes on.

`blocked`, which only says whether a document would go, for the pages' lists and
counts, may take the mark of a text from `_marks` instead of masking it again.
Nothing that sends or approves does: `require`, `recheck` and `outgoing` always
mask what the file holds then.

**Kept here** (`Entry.kept_as_note`, `keep_here`) stands above all of it: a document
of any author, or of none yet, is read into a note on this computer and never sent.
A new author, or a folder's, doesn't lift it. Only the owner does: by taking it back
on the New papers page, or with the button of "Read results from this".

Only the page records any of this; no CLI command does.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from diagnoser import pictures, textdoc
from diagnoser.errors import UserError
from diagnoser.inventory import KEEP_NOTE, LEAVE_OUT, PERSONAL, SEND, Entry, Inventory, folder_of, is_read, profile_of, root_owners, sha256_file
from diagnoser.pages import BLANK, DIGITAL, TABULAR, TEXT
from diagnoser.paths import atomic_write_text, rel_key
from diagnoser.records import AUTHORS

NO_AUTHOR = "no author yet; say on the New papers page who wrote it"
NOT_APPROVED = "written by you or with an AI, and not approved; look at what would be sent on the New papers page"
CHANGED = "what would be sent changed since you approved it; look at it again on the New papers page"
FILE_CHANGED = "file changed since the inventory; run the inventory again"
CHANGED_MEANWHILE = "what you said about it, or your privacy list, changed while this run went on; run it again"
DELETED_MEANWHILE = "it was deleted for good while it was being read, so nothing of it was kept"
MOVED_MEANWHILE = "it was given to another person while it was being read, so it wasn't filed; read it again to file it under them"
SENT_BEFORE = "already sent to Gemini, but not sent again: "  # and why: a second reading, or another try, that didn't go
NOT_AS_SHOWN = "not on the New papers page as it was when you started this, or it changed since; open the page again"
LEFT_OUT = "left out on the New papers page"
KEPT_HERE = "kept on this computer, so it isn't sent; take that back on the New papers page first"
UNREADABLE = "what would be sent couldn't be read; open the file to check it, or leave it out on the New papers page"
WAITING = (NO_AUTHOR, NOT_APPROVED, CHANGED)  # the ones that wait for the owner


@dataclass(frozen=True)
class OutPage:
    page: int  # 1-based
    text: str | None  # the masked text that is sent; None when the page goes as its picture
    pictures: int = 0  # pictures on a page sent as text, which aren't sent


@dataclass(frozen=True)
class Outgoing:
    """What a personal document would send, exactly."""

    author: str
    lines: tuple[str, ...] | None  # a text document's masked lines, None for a paged one
    pages: tuple[OutPage, ...]
    mark: str

    @property
    def masked(self) -> dict[int, str]:
        """The pages sent as text."""
        return {p.page: p.text for p in self.pages if p.text is not None}

    @property
    def as_pictures(self) -> list[int]:
        return [p.page for p in self.pages if p.text is None]


def _mark(entry: Entry, lines: list[str] | None, pages: list[OutPage]) -> str:
    """The hash an approval keeps. A picture is named by its file and page: the same file draws the same picture."""
    shown = {"author": entry.author, "file": entry.sha256, "lines": lines, "pages": [[p.page, p.text] for p in pages]}
    return hashlib.sha256(json.dumps(shown, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def each_page(path: Path, kinds: list[str], picture: str | None):
    """(page number, kind, PyMuPDF page) for every page that isn't blank, one open at a time. `picture` is the format of
    an image file, None for a PDF."""
    from diagnoser.pdflib import pymupdf

    if picture is not None:
        for n, kind in enumerate(kinds, 1):
            with pictures.page_document(path, picture, n) as doc:
                yield n, kind, doc[0]
        return
    with pymupdf.open(path) as doc:
        for n, kind in enumerate(kinds, 1):
            if kind != BLANK and n <= doc.page_count:
                yield n, kind, doc[n - 1]


def outgoing(path: Path, entry: Entry, masker: textdoc.Masker) -> Outgoing:
    """What `path` would send, masked now with a `personal` masker. Raises UserError for a text that can't be read."""
    key = _mark_key(path, entry, masker)
    out = _outgoing(path, entry, masker)
    if key is not None and _mark_key(path, entry, masker) == key:  # else the file was saved while it was read
        if len(_marks) >= MOST_MARKS:
            _marks.clear()
        _marks[key] = out.mark
    return out


def _outgoing(path: Path, entry: Entry, masker: textdoc.Masker) -> Outgoing:
    if entry.source_kind == TEXT:
        lines = textdoc.masked_entry(path, entry, masker)
        return Outgoing(entry.author, tuple(lines), (), _mark(entry, lines, []))
    out: list[OutPage] = []
    with contextlib.closing(each_page(path, entry.page_kinds, entry.picture_format)) as pages:
        for n, kind, page in pages:
            if kind == DIGITAL:
                text = "\n".join(masker.lines(page.get_text().split("\n")))
                out.append(OutPage(n, text, len(page.get_image_info())))
            else:
                out.append(OutPage(n, None))
    return Outgoing(entry.author, None, tuple(out), _mark(entry, None, out))


# The marks of texts masked before, since masking 3,000 lines takes a good part of a second and a page asks for the same
# parts several times. In memory only, and of hashes only: no text, name or path. The key is everything a mark comes
# from (`_mark_key`), so a changed file, part, author or privacy list is never found here and is masked again. The
# masking code can't change while the program runs.
_marks: dict[tuple, str] = {}
MOST_MARKS = 5000


def _mark_key(path: Path, entry: Entry, masker: textdoc.Masker) -> tuple | None:
    """What the mark of a text comes from, with the file as it is now; None for a paged document or an unreadable file."""
    if entry.source_kind != TEXT:
        return None
    try:
        now = sha256_file(path)
    except OSError:
        return None
    part = (entry.part.sha256, entry.part.line, entry.part.line_end) if entry.part else None
    return now, entry.sha256, entry.format, part, entry.author, masker.version


def _known_mark(path: Path, entry: Entry, masker: textdoc.Masker) -> str:
    """The mark `outgoing` would give now, from `_marks` when nothing it comes from changed."""
    key = _mark_key(path, entry, masker)
    return (_marks.get(key) if key else None) or outgoing(path, entry, masker).mark


def needs_author(entry: Entry) -> bool:
    """Whether Gemini could read this document, so someone has to say who wrote it. A table is read on this computer."""
    return entry.is_document and entry.source_kind != TABULAR


def undecided(entry: Entry) -> str | None:
    """Why the owner's word, as the inventory holds it, doesn't let this document be sent, or None. An approval still
    has to fit what would be sent now: `blocked` and `require` check that against the file."""
    if entry.kept_as_note:
        return KEPT_HERE
    if entry.author not in AUTHORS:
        return NO_AUTHOR
    if entry.author not in PERSONAL:
        return None
    if entry.left_out:
        return LEFT_OUT
    return None if entry.sending == SEND and entry.approved else NOT_APPROVED


def require(entry: Entry, path: Path, masker: textdoc.Masker) -> Outgoing | None:
    """The gate every document passes right before it is sent: a UserError when the owner hasn't cleared it, else what
    to send of a personal one, or None for a clinic's, which is sent as it is. `masker` is a `personal` one."""
    if (reason := undecided(entry)) is not None:
        raise UserError(reason)
    if entry.author not in PERSONAL:
        return None
    out = outgoing(path, entry, masker)
    if out.mark != entry.approved:
        raise UserError(CHANGED)
    return out


def way(entry: Entry, profile: str | None, listed: str) -> str:
    """How a document goes, as a page promised it: a hash of whose it is, who wrote it, what the owner allowed (for a
    personal one the mark of exactly what they saw), what they said of a picture, whether the file is there, its hash
    and its pages. `listed` is the version of the masker for a clinic's text (`textdoc.Masker.version`): that text goes
    with the names on the list masked, so another list is another way. It stands apart after a dot, since it counts only
    for a text that is sent (`same_way`). Whether a text stays here as a note is the confirm form's own tick."""
    how = [entry.doc_id, profile, entry.author, entry.sending, entry.approved, entry.picture, entry.missing, entry.sha256,
           entry.file_sha256, entry.source_kind, entry.page_kinds]
    masked = entry.source_kind == TEXT and entry.author not in PERSONAL
    return _short(json.dumps(how, sort_keys=True)) + (f".{_short(listed)}" if masked else "")


def _short(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def same_way(held: str, now: str, sent: bool = True) -> bool:
    """Whether a document goes as `held` said. One that isn't `sent` stays on this computer, so the list it is masked
    with may change: it is scrubbed with the one that holds then."""
    return held == now if sent else held.partition(".")[0] == now.partition(".")[0]


def recheck(root: Path, entry: Entry, path: Path, held: str, sent: bool = False) -> None:
    """The one gate right before every request: a UserError unless the inventory, whose folder it is, the privacy list and
    the file, as they are on disk now, still make this document go the way (`way`) it was `held` to: what the page
    promised, or what held when the run began. A run lasts, and any of them can change meanwhile. `sent` says a request
    with this document has gone out before, which the reason then says too."""
    try:
        now = Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(entry.doc_id)
        if now is None:
            raise UserError(CHANGED_MEANWHILE)
        if now.kept_as_note:
            raise UserError(KEPT_HERE)
        if (now.author, now.sending, now.approved) != (entry.author, entry.sending, entry.approved):
            raise UserError(undecided(now) or CHANGED_MEANWHILE)
        personal = now.author in PERSONAL
        masker = textdoc.Masker.from_identities(root / "private" / "identities.json", personal=personal)
        if not same_way(held, way(now, profile_of(now, root_owners(root)), masker.version)):
            raise UserError(CHANGED_MEANWHILE)
        try:
            same_file = sha256_file(path) == now.file_sha256
        except OSError:
            same_file = False
        if not same_file:
            raise UserError(FILE_CHANGED)
        if personal:
            require(now, path, masker)
    except UserError as exc:
        if sent:
            raise UserError(f"{SENT_BEFORE}{exc}") from None
        raise


def blocked(entry: Entry, path: Path, masker: textdoc.Masker) -> str | None:
    """Why `require` would refuse this document, or None: for a count of what a run would send, never to send by."""
    if (reason := undecided(entry)) is not None:
        return reason
    if entry.author not in PERSONAL:
        return None
    try:
        return None if _known_mark(path, entry, masker) == entry.approved else CHANGED
    except UserError as exc:
        return str(exc)
    except AssertionError:  # the tests' network guard
        raise
    except Exception:  # a PDF or picture that won't open: the run itself would skip it
        return UNREADABLE


# ---- the owner's word, from the page ------------------------------------------------


def _change(root: Path, change) -> int:
    """Apply `change` to the inventory; it returns how many entries it altered, and nothing is written for none."""
    path = root / "private" / "inventory.json"
    inv = Inventory.load_or_empty(path)
    changed = change(inv)
    if changed:
        atomic_write_text(path, inv.to_json())
    return changed


def _set_author(entry: Entry, author: str | None) -> bool:
    if entry.author == author:
        said, entry.author_assumed = entry.author_assumed, False  # the folder's answer, now given for the file itself
        return said
    entry.author, entry.author_assumed = author, False
    entry.approved = None  # what was approved was another author's masking
    if not entry.kept_as_note:  # that one stays here, whoever wrote it
        entry.sending = None
    return True


def set_authors(root: Path, choices: dict[str, str | None]) -> int:
    """Say who wrote each document (None: not decided). Returns how many changed. A new author drops the old approval, and
    replaces the one in a draft saved on Review before."""
    from diagnoser import review_files

    def change(inv: Inventory) -> int:
        changed = [
            (doc_id, author) for doc_id, author in choices.items()
            if (e := inv.entries.get(doc_id)) is not None and needs_author(e) and author in (None, *AUTHORS) and _set_author(e, author)
        ]
        for doc_id, author in changed:
            review_files.take_author(root, doc_id, author)
        return len(changed)

    return _change(root, change)


def set_folder_author(root: Path, root_token: str, folder: str, author: str | None, *, apply_undecided: bool = True) -> int:
    """Save (or clear, with None) the default author for one folder. Optionally applies to undecided files there."""
    if not root_token or not folder or author not in (None, *AUTHORS):
        return 0
    norm_folder = "(top folder)" if folder in ("", ".", "(top folder)") else rel_key(folder)
    from diagnoser import review_files

    def change(inv: Inventory) -> int:
        changed = 0
        key = (root_token, norm_folder)
        if author is None:
            if inv.folder_authors.pop(key, None) is not None:
                changed += 1
        elif inv.folder_authors.get(key) != author:
            inv.folder_authors[key] = author
            changed += 1
        if apply_undecided and author in AUTHORS:
            for e in inv.entries.values():
                if e.root == root_token and folder_of(e.path) == norm_folder and needs_author(e) and e.author is None:
                    if _set_author(e, author):
                        review_files.take_author(root, e.doc_id, author)
                        changed += 1
        return changed

    return _change(root, change)


def set_folder_authors(root: Path, choices: dict[tuple[str, str], str | None]) -> int:
    """Update or clear multiple saved folder default authors without altering already-assigned files."""
    def change(inv: Inventory) -> int:
        changed = 0
        for (root_token, folder), author in choices.items():
            if not root_token or not folder or author not in (None, *AUTHORS):
                continue
            norm_folder = "(top folder)" if folder in ("", ".", "(top folder)") else rel_key(folder)
            key = (root_token, norm_folder)
            if author is None:
                if inv.folder_authors.pop(key, None) is not None:
                    changed += 1
            elif inv.folder_authors.get(key) != author:
                inv.folder_authors[key] = author
                changed += 1
        return changed

    return _change(root, change)


def keep_author(root: Path, doc_id: str, author: str | None) -> None:
    """Review's word on the author is the one a later send goes by. Nothing for a document the inventory doesn't have."""
    if author in AUTHORS:
        set_authors(root, {doc_id: author})


def decide(root: Path, doc_id: str, choice: str | None, mark: str | None = None, author: str | None = None) -> bool:
    """Keep the owner's word on one document: SEND with the mark of what they were shown or LEAVE_OUT, for a personal one;
    KEEP_NOTE, or None for undecided, for any. `author` is set with it when given. Returns whether anything changed."""
    return bool(decide_each(root, {doc_id: mark}, choice, author))


def decide_each(root: Path, marks: dict[str, str | None], choice: str | None, author: str | None = None) -> int:
    """`decide` for documents looked through together, such as a long text's parts: each keeps its own mark, all in one
    write. Returns how many changed."""
    if choice not in (None, SEND, KEEP_NOTE, LEAVE_OUT) or any((choice == SEND) != bool(mark) for mark in marks.values()):
        raise UserError("pick what to do with this document")
    from diagnoser import review_files

    def change(inv: Inventory) -> int:
        changed = 0
        for doc_id, mark in marks.items():
            e = inv.entries.get(doc_id)
            if e is None or not needs_author(e):
                continue
            before = (e.author, e.sending, e.approved)
            if author in AUTHORS and _set_author(e, author):
                review_files.take_author(root, doc_id, author)
            if e.author in PERSONAL or choice in (None, KEEP_NOTE):
                e.sending, e.approved = choice, mark
            changed += (e.author, e.sending, e.approved) != before
        return changed

    return _change(root, change)


def keep_here(root: Path, doc_ids: Iterable[str], keep: bool) -> int:
    """Keep documents that aren't read yet on this computer, whoever wrote them, or take that back: then each waits or goes as
    its author says, and a personal one is looked at again. An answer for a part of a long text goes for all of the text.
    Returns how many changed."""
    def change(inv: Inventory) -> int:
        wanted = dict.fromkeys(p for d in doc_ids for p in (d, *(x.doc_id for x in inv.parts_of(d))))
        changed = 0
        for doc_id in wanted:
            e = inv.entries.get(doc_id)
            if e is None or not needs_author(e) or e.kept_as_note == keep or e.left_out or is_read(root, doc_id):
                continue
            e.sending, e.approved = (KEEP_NOTE if keep else None), None
            changed += 1
        return changed

    return _change(root, change)
