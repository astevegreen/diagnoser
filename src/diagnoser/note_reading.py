"""Reading results out of a document kept as a local note (owner, 21 Dec 2026, option 1).

A text document taken in without Gemini is one scrubbed note
(`extract.extract_text_as_note`), and a PDF or a picture is one a page
(`extract.extract_pages_as_note`), so its results reach no chart, brief or
scanner. "Read results from this" on the page sends it to Gemini after a
confirm screen, one document at a time, and puts the rows through the usual
review. Only the page starts it; no CLI command does.

What the document was before decides where the reading goes:

- **In review** (staged, with or without a draft): it stays in review, with the
  reading's rows on the screen.
- **Verified:** it opens as a correction, so `verified/` keeps the note until
  the owner verifies, which then writes the next revision and a
  `document_revised` event.
- **Verified and open for a correction:** the same, on that correction.
- **Dismissed, or already read into rows:** refused.

**Nothing of the note is lost.** Its own rows stay first, in the same places,
and the reading's rows follow them, so a decision naming a row of the note keeps its row
by position and by row key, and a typed draft still fits its fields. The type,
date, facility and clinician the owner has confirmed win over the reading's;
the screen says when the reading saw another date or type. The author is the
one the owner gave on the confirm screen, which nothing is sent without.

**Setting a reading aside** puts the staging file back as it was, from
`reading.before`. Only the transcripts stay, so reading it again is free.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from diagnoser import events, review_files, review_words, whose_paper
from diagnoser.errors import UserError
from diagnoser.inventory import Inventory, profile_of, root_owners, sha256_file
from diagnoser.layout import DOC_ID, PROFILE, is_junk
from diagnoser.ideas import LOCAL_NOTES
from diagnoser.pages import DIGITAL, SCAN, SCAN_TEXT, TEXT
from diagnoser.paths import atomic_write_text
from diagnoser.scrub import Scrubber

KINDS = (TEXT, DIGITAL, SCAN, SCAN_TEXT, "mixed")  # the kinds of document that can be kept as notes, and that Gemini can read
READ, SET_ASIDE = "document_note_read", "document_reading_set_aside"  # event kinds: an audit trail, they change nothing
_TABLES = ("lab_results", *review_words.OTHER_TABLES)
_CONFIRMED = ("doc_type", "doc_date")  # the fields the review screen offers, beside the author
UNSET_TYPE = "other"  # what every local note is staged as, so it says nothing about the document


def is_note(record) -> bool:
    """A record that is only a local note: made without Gemini, with no row in any other table."""
    return (
        isinstance(record, dict)
        and record.get("source_kind") in KINDS
        and str(record.get("extractor_version") or "").startswith(LOCAL_NOTES)
        and not any(record.get(t) for t in _TABLES if t != "notes")
    )


@dataclass(frozen=True)
class Held:
    """A document kept as a local note, as it stands now."""

    profile: str
    doc_id: str
    status: str  # "staged", "reopened" or "verified"
    revision: int | None  # the verified revision in force, or None when never verified
    record: dict  # the note's record, without the verified file's own fields
    staging: dict  # the staging file, {} when there is none

    @property
    def mark(self) -> tuple:
        """Says whether the note changed while it was being read (a draft saved meanwhile doesn't count)."""
        return self.status, self.revision, review_files.record_hash(self.record)

    @property
    def drafted_author(self) -> str | None:
        """Who wrote it, as a draft saved on Review says."""
        return review_files._draft(self.staging).get("authored_by") or None if self.status != "verified" else None


def _staging(root: Path, profile: str, doc_id: str) -> dict | None:
    """The staging file, {} when there is none, None when it can't be read."""
    path = review_files.staging_path(root, profile, doc_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def held(root: Path, profile: str, doc_id: str) -> Held | None:
    """The document as a local note that can be read for results, or None."""
    if not (re.fullmatch(PROFILE, profile or "") and re.fullmatch(DOC_ID, doc_id or "")):
        return None
    staging = _staging(root, profile, doc_id)
    if staging is None:
        return None
    target = review_files.verified_path(root, profile, doc_id)
    if target.exists():
        try:
            current = review_files._read_verified(target, doc_id)
        except UserError:
            return None
        reopened = review_files.is_reopened_current(root, profile, doc_id, staging)
        if not is_note(current) or (reopened and review_files.open_reading(staging)):
            return None
        record = {k: v for k, v in current.items() if k not in review_words._META}
        return Held(profile, doc_id, "reopened" if reopened else "verified", current.get("revision", 1), record, staging)
    if staging.get("status") != "staged" or review_files.open_reading(staging) or not is_note(staging.get("record")):
        return None
    return Held(profile, doc_id, "staged", None, staging["record"], staging)


def asks_whose(root: Path, note: Held) -> bool:
    """Whether nobody has said yet that the paper is this person's. An answer saved in the draft counts; one that a person
    verified is theirs."""
    if note.status == "verified" or review_files._draft(note.staging).get("whose") == whose_paper.MINE:
        return False
    return whose_paper.asks(root, note.profile, note.staging) is not None


def require(root: Path, profile: str, doc_id: str) -> Held:
    """`held`, or a refusal in plain words."""
    note = held(root, profile, doc_id)
    if note is not None:
        if asks_whose(root, note):
            raise UserError("this paper may be somebody else's, so it isn't sent yet. Answer Whose paper is this? at the top of its page. "
                            "If it's yours, pick Yes, it's mine, press Save draft or Verify, then come back here")
        return note
    staging = _staging(root, profile, doc_id) or {}
    if review_files.open_reading(staging):
        raise UserError("the results of this document are already read and wait on Review; verify them, or set the reading aside there")
    if staging.get("status") == "skipped":
        raise UserError("this document was dismissed; restore it on Review first")
    raise UserError("only a document kept as a local note can be read for results here, and this one isn't")


def source(cfg, profile: str, doc_id: str):
    """(inventory entry, path) of the note's original file, unchanged since the inventory saw it; else a refusal."""
    from diagnoser.extract import locate

    root = cfg.data_root
    entry = Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(doc_id)
    base = cfg.raw_roots.get(entry.root) if entry is not None else None
    path = locate(base, entry.path) if base is not None and not entry.missing else None
    if path is None:
        raise UserError("the original file isn't where it was last seen, so there is nothing to read. Put it back and press "
                        "Scan record folders on Setup. The note stays as it is")
    try:
        same = sha256_file(path) == entry.file_sha256
    except OSError:
        raise UserError("the original file couldn't be opened; close it in other programs and try again. The note stays as it is") from None
    if not same:
        raise UserError("the original file changed since this note was made, so it isn't the same document any more. Press "
                        "Scan record folders on Setup to take the changed file in as a new one. The note stays as it is")
    if entry.problem or entry.source_kind not in KINDS:
        raise UserError("the original file can't be read. The note stays as it is")
    if profile_of(entry, root_owners(root)) != profile:
        raise UserError("the original file is assigned to another profile now, so its results can't go to this one. The note stays as it is")
    return entry, path


def check_identities(root: Path, note: Held) -> None:
    """Refuse before anything is sent when the note itself couldn't be staged: Gemini would be paid for nothing."""
    text = json.dumps([note.record, review_files._draft(note.staging) if note.status != "verified" else {}], ensure_ascii=False)
    if left := Scrubber.from_identities(root / "private" / "identities.json").survivors(text):
        raise UserError(f"an identifier is in the note ({', '.join(left)}); open it on Review and mask it first")


_CHANGED = ("the document changed while it was being read, so nothing was replaced; Gemini's reply is kept, so "
            "reading it again costs nothing")


class Reading:
    """One reading of one note: `extract.stage` hands it the read record, and it returns the staging file to write."""

    def __init__(self, cfg, note: Held, now: str | None = None, still_wanted: Callable[[], bool] | None = None):
        self.root, self.machine, self.note = cfg.data_root, cfg.machine_id, note
        self.now = now or review_files._now()
        self.still_wanted = still_wanted or (lambda: True)

    def onto(self, record: dict, checks: list[dict], extra: dict) -> dict:
        note = held(self.root, self.note.profile, self.note.doc_id)
        if note is None or note.mark != self.note.mark:
            raise UserError(_CHANGED)
        if not self.still_wanted():
            raise UserError("cancelled; the note stays as it was, and Gemini's reply is kept, so reading it again costs nothing")
        self._onto = note
        typed = note.drafted_author
        if typed and typed != self.note.drafted_author:
            record = {k: v for k, v in record.items() if k != "authored_by"}  # typed on Review since the confirm screen
        return _combined(self.root, note, record, checks, extra, self.machine, self.now)

    def check_unchanged(self) -> None:
        """Right before the write: refuse if a draft or a Verify landed since `onto` read the note."""
        if held(self.root, self.note.profile, self.note.doc_id) != self._onto:
            raise UserError(_CHANGED)

    def log(self) -> None:
        """The event, once the staging file is written. Without it the reading is taken back."""
        try:
            events.append(self.root, self.note.profile, self.machine,
                          events.new(READ, self.now, doc_id=self.note.doc_id, revision=self.note.revision))
        except OSError:
            _put_back(self.root, self.note.profile, self.note.doc_id)
            raise UserError("the event file couldn't be written, so the reading was taken back; try again") from None


def _combined(root: Path, note: Held, read: dict, checks: list[dict], extra: dict, machine: str, now: str) -> dict:
    """The staging file with the reading on it: the note's rows first, in their places, then the rows read."""
    old = note.staging
    draft = review_files._draft(old) if note.status != "verified" else {}
    seen = note.status != "staged" or bool(draft)  # the owner has confirmed or typed the note's own fields
    record = dict(read)
    for f in ("facility", "clinician"):
        if note.record.get(f):
            record[f] = note.record[f]
    saw: dict[str, str] = {}  # what the reading saw in a field the owner had already set otherwise
    for f in _CONFIRMED:
        ours = note.record.get(f)
        if f == "doc_type" and ours == UNSET_TYPE:
            ours = None
        if ours and (seen or not record.get(f)):
            record[f] = ours
        typed = str(draft.get(f) or "").strip()
        if not typed or (f == "doc_type" and typed == UNSET_TYPE):
            draft = {k: v for k, v in draft.items() if k != f}  # an empty field of the draft doesn't hide what was read
            typed = ""
        kept = typed or str(record.get(f) or "")
        if read.get(f) and str(read[f]) != kept:
            saw[f] = str(read[f])
    if read.get("authored_by"):  # the owner's word on the confirm screen, newer than the draft's
        draft = {k: v for k, v in draft.items() if k != "authored_by"}
    elif note.record.get("authored_by"):
        record["authored_by"] = note.record["authored_by"]
    carried = {t: len(note.record.get(t) or []) for t in _TABLES}
    for t in _TABLES:
        if rows := [*(note.record.get(t) or []), *(read.get(t) or [])]:
            record[t] = rows
    before = copy.deepcopy({k: v for k, v in old.items() if k != "transcripts"})
    out = {k: v for k, v in old.items() if k not in ("review", "verified_at", "reopened", "date_reads", "date_order", "reading")}
    out |= {k: v for k, v in extra.items() if k != "date_reads" and not (k == "date_order" and v is None)}
    out |= {
        "doc_id": note.doc_id, "profile": note.profile, "status": "staged", "record": record,
        "checks": [c | {"index": c["index"] + carried.get(c["table"], 0)} for c in checks],
        "reading": {"at": now, "machine": machine, "before": before, "carried": carried["notes"], "saw": saw},
    }
    said, block = old.get(whose_paper.FIELD) or {}, out.get(whose_paper.FIELD) or {}
    if said.get("said") and block.get("key") == said.get("key"):  # the same printed name on the same paper: it was answered
        out[whose_paper.FIELD] = block | {"said": said["said"]}
    out["allergy_lines"] = [b | {"index": b["index"] + carried.get(b["table"], 0)} for b in extra.get("allergy_lines") or []]
    reads = [
        r if r.get("i") is None else r | {"i": r["i"] + carried.get(r["table"], 0)}
        for r in extra.get("date_reads") or [] if r.get("i") is not None or r.get("field") not in saw
    ]
    if reads:
        out["date_reads"] = reads
    if draft:
        out["review"] = {**old["review"], "draft": draft, "record": review_files.record_hash(record)}
    if note.status != "staged":
        current = review_files._read_verified(review_files.verified_path(root, note.profile, note.doc_id), note.doc_id)
        out |= {"status": review_words.REOPENED, "reopened": {"from_revision": note.revision, "at": now, "machine": machine},
                "revisions": review_files.kept_revisions(old, current)}
    return out


def _put_back(root: Path, profile: str, doc_id: str) -> dict:
    """Write the staging file as it was before the reading, with the transcripts kept. Returns the one it replaced."""
    staging = _staging(root, profile, doc_id)
    reading = review_files.open_reading(staging or {})
    if reading is None:
        raise UserError("no reading of a note is open on this document; reload the page")
    before = dict(reading["before"])
    if "transcripts" in staging:
        before["transcripts"] = staging["transcripts"]
    atomic_write_text(review_files.staging_path(root, profile, doc_id), review_files.dump(before))
    return staging


def set_aside(root: Path, profile: str, doc_id: str, machine: str, now: str | None = None) -> str:
    """Drop an open reading: the note is as it was, its draft too. Returns the note's status again."""
    staging = _put_back(root, profile, doc_id)
    try:
        events.append(root, profile, machine, events.new(SET_ASIDE, now, doc_id=doc_id))
    except OSError:
        atomic_write_text(review_files.staging_path(root, profile, doc_id), review_files.dump(staging))
        raise
    note = held(root, profile, doc_id)
    return note.status if note is not None else "verified"


def verified_notes(root: Path) -> list[dict]:
    """The verified documents that are only local notes and have no reading open, newest first, for the Review page."""
    inv = Inventory.load_or_empty(root / "private" / "inventory.json")
    out = []
    for path in (root / "verified").glob("*/*.json"):
        if is_junk(path.name):
            continue
        raw = path.read_bytes()
        if not any(v.encode() in raw for v in LOCAL_NOTES):
            continue
        note = held(root, path.parent.name, path.stem)
        if note is None:
            continue
        entry = inv.entries.get(note.doc_id)
        out.append({
            "profile": note.profile, "doc_id": note.doc_id, "doc_date": note.record.get("doc_date") or "",
            "doc_type": note.record.get("doc_type"),
            "filename": entry.name if entry is not None and entry.path else note.doc_id,
        })
    out.sort(key=lambda d: (d["profile"], d["doc_id"]))
    out.sort(key=lambda d: d["doc_date"], reverse=True)
    return out
