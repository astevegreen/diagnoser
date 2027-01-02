"""How a paper's rows were checked, as the pages say it: by a person, read automatically, or waiting in Review.

Split from review.py, which re-exports those that something uses."""

from __future__ import annotations

import json
import re
from pathlib import Path

from diagnoser import date_order
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, PROFILE, is_junk
from diagnoser.review_files import _read_verified, verified_path

_KIND_BADGES = {
    "digital": "PDF / image",
    "scan": "PDF / image",
    "scan_with_text_layer": "PDF / image",
    "mixed": "PDF / image",
    "text": "Text / Word / web page",
    "tabular": "Spreadsheet",
    "fhir": "FHIR",
}


# verified records, qualifications, reviewed labs, confirmed row indices (keyed by profile token), suspended pairs, documents with a wrong value, documents whose date order is in doubt now (and why)
_TrustContext = tuple[dict[str, dict], list[dict], set[str], dict[tuple[str, str, str], set[int]], set[tuple[str, str]], set[str], dict[str, str]]


def _load_trust_context(root: Path) -> _TrustContext:
    """Load what `trust.derive_document_tiers` needs, from the files."""
    from diagnoser import events, trust

    records_by_id: dict[str, dict] = {}
    owner_of: dict[str, str] = {}
    profiles_seen: set[str] = set()
    vroot = root / "verified"
    if vroot.is_dir():
        for prof_dir in sorted(vroot.iterdir()):
            if not prof_dir.is_dir() or is_junk(prof_dir.name) or not re.fullmatch(PROFILE, prof_dir.name):
                continue
            profiles_seen.add(prof_dir.name)
            for f in sorted(prof_dir.iterdir()):
                if f.is_file() and f.suffix == ".json" and not is_junk(f.name) and re.fullmatch(DOC_ID, f.stem):
                    try:
                        rec = json.loads(f.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if isinstance(rec, dict):
                        records_by_id[f.stem] = rec
                        owner_of[f.stem] = prof_dir.name
    eroot = root / "events"
    if eroot.is_dir():
        for prof_dir in sorted(eroot.iterdir()):
            if prof_dir.is_dir() and re.fullmatch(PROFILE, prof_dir.name):
                profiles_seen.add(prof_dir.name)
    profile_list = sorted(profiles_seen)
    pid_map = {p: i for i, p in enumerate(profile_list, 1)}
    tok_map = {i: p for p, i in pid_map.items()}
    ev_list: list[tuple[int, dict]] = []
    for p in profile_list:
        pid = pid_map[p]
        for _who, ev in events.read(root, (*trust.EVENT_KINDS, "document_revised"), p):
            ev_list.append((pid, ev))
    confirmed_int, suspended, wrong_docs = trust.from_events(ev_list, records_by_id)
    confirmed_tok = {(tok_map[pid], doc_id, tbl): pos for (pid, doc_id, tbl), pos in confirmed_int.items()}
    return (
        records_by_id,
        trust.load_qualifications(root),
        trust.first_doc_reviewed_labs(records_by_id),
        confirmed_tok,
        suspended,
        wrong_docs,
        date_order.doubted(root, {doc_id: (owner_of[doc_id], rec) for doc_id, rec in records_by_id.items()}),
    )


def dates_in_doubt(root: Path) -> dict[str, str]:
    """The documents read automatically whose date order is in doubt now (`date_order.doubted`); none when the files can't be read."""
    try:
        return _load_trust_context(root)[-1]
    except (UserError, OSError):
        return {}


def doubts_note(before: dict[str, str], after: dict[str, str]) -> str:
    """What a page says of the reports whose dates came into doubt between two `dates_in_doubt`; "" when none did."""
    n = len(set(after) - set(before))
    if not n:
        return ""
    return (f"{n} report{'s' if n > 1 else ''} read automatically earlier may have month and day swapped, "
            f"so {'they wait' if n > 1 else 'it waits'} in Review for you to check the dates")


def _auto_read_tier_counts(
    profile: str,
    doc_id: str,
    vrec: dict,
    *,
    auto_read: bool,
    trust_ctx: _TrustContext,
) -> tuple[int, int, dict[str, list[str]]]:
    """Return ``(held_count, auto_read_count, tiers)`` for an auto-read verified document."""
    from diagnoser import trust
    from diagnoser.records import RECORD_COLUMNS

    _records, quals, reviewed_labs, confirmed_tok, suspended, wrong_docs, date_doubts = trust_ctx
    doc_confirmed = {t: confirmed_tok.get((profile, doc_id, t), set()) for t in RECORD_COLUMNS}
    tiers = trust.derive_document_tiers(
        doc_id,
        vrec,
        enabled=auto_read,
        confirmed_rows=doc_confirmed,
        qualifications=quals,
        reviewed_labs=reviewed_labs,
        suspended=suspended,
        wrong_docs=wrong_docs,
        date_doubts=date_doubts,
    )
    held = sum(1 for row_tiers in tiers.values() for tier in row_tiers if tier == trust.NEEDS_REVIEW)
    promoted = sum(1 for row_tiers in tiers.values() for tier in row_tiers if tier == trust.AUTO_READ)
    return held, promoted, tiers


def paper_checked(rec: dict) -> str:
    """What the top of a paper's page says of how it was checked, by the same split as `trust.derive_document_tiers`."""
    from diagnoser import trust

    if trust.is_auto_read_doc(rec):
        return "read automatically, not verified by a person"
    if rec.get("source_kind") == "tabular" or not rec.get("verified_at"):
        return "imported from a file, not checked line by line"
    return f"verified, revision {rec.get('revision', 1)}"


def row_marks(root: Path, profile: str, doc_id: str, rec: dict, *, auto_read: bool) -> dict[str, list[str]]:
    """table -> what the Rows page says beside each row nobody checked, "" beside the others. Empty when a person checked every row."""
    from diagnoser import trust

    if rec.get("verified_at") and rec.get("source_kind") != "tabular" and not trust.is_auto_read_doc(rec) and not rec.get(trust.NOT_CHECKED):
        return {}
    _held, _promoted, tiers = _auto_read_tier_counts(profile, doc_id, rec, auto_read=auto_read, trust_ctx=_load_trust_context(root))
    return {t: ["Waiting in Review" if tier == trust.NEEDS_REVIEW else trust.mark(tier) for tier in row_tiers] for t, row_tiers in tiers.items()}


def not_checked_rows(root: Path, profile: str, doc_id: str) -> dict[str, set[int]]:
    """table -> the rows of a document a person verified that nobody has checked yet, on Review or since."""
    from diagnoser import trust

    try:
        rec = _read_verified(verified_path(root, profile, doc_id), doc_id)
    except UserError:
        return {}
    marks = row_marks(root, profile, doc_id, rec, auto_read=False)
    found = {t: {i for i, m in enumerate(ms) if m == trust.MARKS[trust.NOT_CHECKED]} for t, ms in marks.items()}
    return {t: rows for t, rows in found.items() if rows}
