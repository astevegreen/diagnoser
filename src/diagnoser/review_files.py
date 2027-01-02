"""The files behind the review screen: a document's staging and verified file, which reading a page was drawn from, and who wrote it.

Split from review.py, which re-exports these names."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from diagnoser import ideas
from diagnoser.dates import normalize_valid_compact_date
from diagnoser.errors import UserError
from diagnoser.inventory import PERSONAL, Inventory
from diagnoser.paths import atomic_write_text
from diagnoser.records import AUTHORED_KINDS, AUTHORS
from diagnoser.review_words import _META, REOPENED


def staging_path(root: Path, profile: str, doc_id: str) -> Path:
    return root / "staging" / profile / f"{doc_id}.json"


def verified_path(root: Path, profile: str, doc_id: str) -> Path:
    return root / "verified" / profile / f"{doc_id}.json"


def is_reopened_current(root: Path, profile: str, doc_id: str, staging: dict | None = None) -> bool:
    """Whether `staging` holds a current reopen mark (its `from_revision` matches or exceeds the verified file's)."""
    if staging is None:
        try:
            staging = json.loads(staging_path(root, profile, doc_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
    if not isinstance(staging, dict) or staging.get("status") != REOPENED:
        return False
    vpath = verified_path(root, profile, doc_id)
    if not vpath.exists():
        return True
    try:
        current = _read_verified(vpath, doc_id)
    except UserError:
        return False
    rev = current.get("revision", 1)
    mark = staging.get("reopened")
    opened = mark.get("from_revision") if isinstance(mark, dict) else None
    return isinstance(rev, int) and isinstance(opened, int) and not isinstance(opened, bool) and opened >= rev


def open_reading(staging: dict) -> dict | None:
    """What a staging file says of the results read from its local note (note_reading.py), while they wait for the owner."""
    reading = staging.get("reading") if isinstance(staging, dict) else None
    ok = isinstance(reading, dict) and isinstance(reading.get("before"), dict) and staging.get("status") in ("staged", REOPENED)
    return reading if ok else None


def dump(staging: dict) -> str:
    return json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def kept_revisions(staging: dict, current: dict) -> list[dict]:
    """The staging file's earlier revisions with the one in force among them."""
    earlier = staging.get("revisions")
    kept = [r for r in earlier if isinstance(r, dict)] if isinstance(earlier, list) else []
    if not any(r.get("revision", 1) == current.get("revision", 1) for r in kept):
        kept.append(current)
    return sorted(kept, key=lambda r: r.get("revision", 1))


def _staging_from_verified(root: Path, profile: str, doc_id: str) -> dict | None:
    """What Review opens for a document read automatically whose staging file is gone, or holds no record: its verified
    record, with the warnings kept there. None for any other document.

    Nothing is written until the person saves a draft, verifies or dismisses it."""
    from diagnoser import trust

    try:
        text = verified_path(root, profile, doc_id).read_text(encoding="utf-8")
        rec = json.loads(text) if '"reading"' in text else None  # most verified files aren't one: skip the parse
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or not trust.is_auto_read_doc(rec):
        return None
    try:  # one that holds only what was paid for keeps it
        kept = json.loads(staging_path(root, profile, doc_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        kept = None
    reading = rec["reading"]
    return (kept if isinstance(kept, dict) else {}) | {
        "doc_id": doc_id, "profile": profile, "status": "auto_read",
        "record": {k: v for k, v in rec.items() if k not in _META},
        "checks": [c for c in reading.get("checks") or [] if isinstance(c, dict) and "kind" in c],
        # The verified file keeps which pages had an unread row, not how many.
        "unread_rows": [{"page": p} for p in reading.get("unread_pages") or []],
    }


# A document read automatically whose staging file is there and can't be read: it may be half synced, so it is left alone.
UNREADABLE_STAGING = ("This report was read automatically, and its file in the staging folder can't be opened: it may still be "
                      "syncing. Wait until Google Drive has finished, then reload. If it stays like this, the file is damaged: "
                      "move it out of the staging folder, and the report opens here from what was read.")


def load(root: Path, profile: str, doc_id: str) -> dict:
    path = staging_path(root, profile, doc_id)
    try:
        staging = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        if _staging_from_verified(root, profile, doc_id) is not None:
            raise UserError(UNREADABLE_STAGING) from None
        raise UserError(f"document {doc_id} isn't staged") from None
    if "record" not in staging:
        staging = _staging_from_verified(root, profile, doc_id)
        if staging is None:
            raise UserError(f"document {doc_id} isn't staged")
    if staging.get("status") == "verified":
        raise UserError(f"document {doc_id} is already verified")
    if staging.get("status") == "skipped":
        raise UserError(f"document {doc_id} was dismissed")
    return staging


def is_staged(root: Path, profile: str, doc_id: str) -> bool:
    return staging_path(root, profile, doc_id).exists()


def record_hash(record: dict) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _drawn_from(staging: dict) -> str:
    """What a page says it was drawn from: the record, and how often masking emptied boxes or hid lines of this document."""
    return record_hash(staging["record"]) + (f".{staging['masked']}" if staging.get("masked") else "")


class RecordChanged(UserError):
    """A page's form was drawn from another record than the one staged now. Its fields name rows by position, so they may
    stand for other rows."""

    def __init__(self):
        super().__init__("This document changed since you opened this page, so nothing was written. What you typed is still below, "
                         "to copy into the document as it is now")


def _load_for(root: Path, profile: str, doc_id: str, form: dict[str, str]) -> dict:
    """The staging file a form is about, for whatever goes by its rows. The page's forms say which record they were drawn
    from, and the route puts an empty `drawn_from` in one that doesn't. Judged on the very read that is used."""
    staging = load(root, profile, doc_id)
    if "drawn_from" in form and form["drawn_from"] != _drawn_from(staging):
        raise RecordChanged()
    return staging


def check_page(root: Path, profile: str, doc_id: str, form: dict[str, str]) -> None:
    """Raise `RecordChanged` for an outdated page before anything is written. A document that can't be opened now passes:
    the action says why, and judges the page itself on the read it uses."""
    try:
        _load_for(root, profile, doc_id, form)
    except RecordChanged:
        raise
    except UserError:
        pass


def _draft(staging: dict) -> dict:
    """The saved draft, if it was made on this reading of the document."""
    review = staging.get("review") or {}
    return review.get("draft", {}) if review.get("record") == record_hash(staging["record"]) else {}


def _author(root: Path, doc_id: str, staging: dict) -> str | None:
    """Who wrote a document, as Review offers it when no draft says: the owner's word on the New papers page, which can be
    newer than what was staged, else the record's. A document verified before goes by its record."""
    try:
        entry = Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(doc_id)
    except (UserError, OSError):
        entry = None
    return _wrote(staging, entry)


def _wrote(staging: dict, entry) -> str | None:
    """`_author`, from the document's inventory entry."""
    rec = staging["record"]
    if staging.get("status") != REOPENED and rec.get("source_kind") in AUTHORED_KINDS and entry is not None and entry.author in AUTHORS:
        return entry.author
    return rec.get("authored_by")


def _author_checks(staging: dict, author: str | None) -> list[dict]:
    """The checks that follow from who wrote the document (ideas.py). None on a correction of one verified as personal:
    the owner answered them then."""
    rec = staging["record"]
    if rec.get("source_kind") not in AUTHORED_KINDS:
        return []
    if staging.get("status") == REOPENED and open_reading(staging) is None and rec.get("authored_by") in PERSONAL:
        return []
    return ideas.author_checks(rec, author, staging.get("speaker_marks"))


def take_author(root: Path, doc_id: str, author: str | None) -> None:
    """The owner just said on the New papers page who wrote a document: a draft saved on Review before that takes it over."""
    for path in (root / "staging").glob(f"*/{doc_id}.json"):
        try:
            staging = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:  # Review says so when it is opened
            continue
        if "record" not in staging or not (draft := _draft(staging)) or draft.get("authored_by") in (None, author):
            continue
        staging["review"]["draft"] = {k: v for k, v in draft.items() if k != "authored_by"} | ({"authored_by": author} if author else {})
        atomic_write_text(path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")


def _read_verified(path: Path, doc_id: str) -> dict:
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise UserError(f"document {doc_id} isn't verified") from None
    if not isinstance(rec, dict):
        raise UserError(f"document {doc_id} isn't verified")
    return rec


def unseen_checks(rec: dict) -> list[dict]:
    """The warnings on a verified file's rows that nobody has answered: a document read automatically has them."""
    from diagnoser import trust

    checks = rec["reading"].get("checks") or [] if trust.is_auto_read_doc(rec) else []
    return [c for c in checks if isinstance(c, dict) and ("table" in c and "index" in c or c.get("kind") in trust.SECOND_NO_ROW)]


def _norm_compare_val(val, is_date: bool = False) -> str:
    text = " ".join(str(val or "").split())
    return normalize_valid_compact_date(text) or "" if is_date else text


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
