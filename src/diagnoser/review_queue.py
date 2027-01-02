"""The papers waiting in Review: the queue, its counts, and the sample of rows read automatically.

Split from review.py, which re-exports those that something uses."""

from __future__ import annotations

import json
import re
from pathlib import Path

from diagnoser import date_order
from diagnoser.dates import is_iso_day, normalize_valid_compact_date
from diagnoser.inventory import Inventory, is_marker, read_original
from diagnoser.layout import DOC_ID, PROFILE, is_junk
from diagnoser.review_counts import _date_refused
from diagnoser.review_facts import _fact_settled_check, known_fact_decisions
from diagnoser.review_files import _author_checks, _draft, is_reopened_current, open_reading, _staging_from_verified, verified_path, _wrote
from diagnoser.review_pages import crop_urls
from diagnoser.review_trust import _auto_read_tier_counts, _KIND_BADGES, _load_trust_context
from diagnoser.review_words import _DAY_FIELDS


def _waiting_items(root: Path, *, auto_read: bool = False) -> list[tuple[str, str, dict]]:
    """Waiting `(profile, doc_id, staging)` entries sorted newest-first, tie-broken by `(profile, doc_id)`.

    Auto-read documents (empty ``verified_at`` with a ``reading`` block) stay in the waiting queue
    whenever any row derives to ``needs_review`` — including when ``auto_read=False`` or suspended.
    """
    from diagnoser import not_mine, trust

    raw: list[tuple[str, str, str, dict]] = []
    trust_ctx = None
    found: list[tuple[str, str, dict]] = []
    settled: set[tuple[str, str]] = set()  # the documents whose staging file says what they are, or can't be read
    for path in sorted((root / "staging").glob("*/*.json")):
        profile, doc_id = path.parent.name, path.stem
        if not (re.fullmatch(PROFILE, profile) and re.fullmatch(DOC_ID, doc_id)):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):  # it may be half synced: left alone, and listed when it was read automatically
            settled.add((profile, doc_id))
            if (data := _staging_from_verified(root, profile, doc_id)) is not None:
                found.append((profile, doc_id, data | {"_unreadable": True}))
            continue
        if not isinstance(data, dict) or "record" not in data:
            continue
        settled.add((profile, doc_id))
        if data.get("status") not in ("verified", "skipped") and not (data.get("moved_from") and not_mine.unfinished(root, profile, doc_id, data)):
            found.append((profile, doc_id, data))
    for path in sorted((root / "verified").glob("*/*.json")):
        profile, doc_id = path.parent.name, path.stem
        if (profile, doc_id) not in settled and re.fullmatch(PROFILE, profile) and re.fullmatch(DOC_ID, doc_id):
            if (data := _staging_from_verified(root, profile, doc_id)) is not None:
                found.append((profile, doc_id, data))
    drafted = {doc_id: (profile, data) for profile, doc_id, data in found
               if data.get("status") == "staged" and _draft(data) and isinstance(data["record"], dict) and not verified_path(root, profile, doc_id).exists()}
    draft_doubts = date_order.drafts_doubted(root, drafted)
    for profile, doc_id, data in found:
        vp = verified_path(root, profile, doc_id)
        keep = reopened = is_reopened_current(root, profile, doc_id, data)
        if not vp.exists():
            keep = True
            if why := draft_doubts.get(doc_id):
                data = data | {"_date_doubt": why, "_date_doubt_said": f"{date_order.DOUBTS[why]}, so month and day may be swapped here. Check each date."}
        else:
            try:
                vrec = json.loads(vp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                vrec = None
            if isinstance(vrec, dict) and trust.is_auto_read_doc(vrec):
                if trust_ctx is None:
                    trust_ctx = _load_trust_context(root)
                held, promoted, _tiers = _auto_read_tier_counts(profile, doc_id, vrec, auto_read=auto_read, trust_ctx=trust_ctx)
                if held > 0:
                    if why := trust_ctx[-1].get(doc_id):
                        data = data | {"_date_doubt": why, "_date_doubt_said": (
                            f"{date_order.DOUBTS[why]}, so month and day may be swapped here. This report was read automatically: check each date. "
                            "Results nobody has checked stay out of Trends and briefs until you verify it.")}
                    if not reopened:
                        data = data | {"_auto_read_held": held, "_auto_read_promoted": promoted}
                    keep = True
        if keep:
            rec = data["record"]
            doc_date = normalize_valid_compact_date(str(rec.get("doc_date") or "").strip()) or ""
            raw.append((profile, doc_id, doc_date, data))
    raw.sort(key=lambda it: (it[0], it[1]))
    raw.sort(key=lambda it: (is_iso_day(it[2]), it[2]), reverse=True)
    return [(profile, doc_id, data) for profile, doc_id, _doc_date, data in raw]


def queue(root: Path, *, auto_read: bool = False) -> list[tuple[str, str]]:
    """(profile, doc_id) of each staged document still to verify, newest-first."""
    return [(profile, doc_id) for profile, doc_id, _data in _waiting_items(root, auto_read=auto_read)]


def queue_items(root: Path, *, auto_read: bool = False) -> list[dict]:
    """Queue entries with display metadata and duplicate hints for the review queue page."""
    waiting = _waiting_items(root, auto_read=auto_read)
    inv = Inventory.load_or_empty(root / "private" / "inventory.json")
    facts_by_profile: dict[str, tuple[dict[str, str], dict[str, str]]] = {}
    type_counts: dict[tuple[str, str, str], set[str]] = {}
    stem_counts: dict[tuple[str, str, str], int] = {}
    rows: list[tuple[dict, object, str]] = []
    for profile, doc_id, staging in waiting:
        rec = staging["record"]
        entry = inv.entries.get(doc_id)
        inv_name = Path(entry.path).name if entry and entry.path else ""
        filename = entry.name if inv_name else doc_id
        doc_date = normalize_valid_compact_date(str(rec.get("doc_date") or "").strip()) or ""
        doc_type = str(rec.get("doc_type") or "").strip()
        source_kind = str(rec.get("source_kind") or "").strip()
        kind_badge = _KIND_BADGES.get(source_kind, source_kind.replace("_", " ") if source_kind else "Document")
        reopened = is_reopened_current(root, profile, doc_id, staging)
        if profile not in facts_by_profile:
            facts_by_profile[profile] = known_fact_decisions(root, profile)
        known_conds, known_allergies = facts_by_profile[profile]
        all_checks = [*staging.get("checks", []), *_author_checks(staging, _draft(staging).get("authored_by") or _wrote(staging, entry))]
        if reopened:
            flagged_checks = len(all_checks)
        else:
            flagged_checks = sum(
                1 for c in all_checks
                if not _fact_settled_check(c, rec, known_conds, known_allergies)
            )
        item = {
            "profile": profile,
            "doc_id": doc_id,
            "filename": filename,
            "doc_date": doc_date,
            "doc_type": doc_type,
            "source_kind": source_kind,
            "kind_badge": kind_badge,
            "pages": rec.get("pages") or 0,
            "lines": rec.get("lines") or 0,
            "flagged": flagged_checks + _unread_dates(rec),
            "reopened": reopened,
            "reading": open_reading(staging) is not None,
            "has_draft": bool(_draft(staging)),
            "auto_read_held": int(staging.get("_auto_read_held") or 0),
            "auto_read_promoted": int(staging.get("_auto_read_promoted") or 0),
            "date_doubt": staging.get("_date_doubt_said") or "",
            "unreadable": bool(staging.get("_unreadable")),
            "possible_duplicate": False,
            "new_copy_of": (read_original(root, entry) if entry else None) or "",
        }
        if profile and doc_date and doc_type:
            tk = (profile, doc_date, doc_type)
            type_counts.setdefault(tk, set()).add(entry.file_sha256 if entry else doc_id)  # the parts of one text are no copies
        stem = Path(inv_name).stem.lower() if inv_name and not entry.part else ""
        if profile and doc_date and stem:
            sk = (profile, doc_date, stem)
            stem_counts[sk] = stem_counts.get(sk, 0) + 1
        rows.append((item, entry, stem))

    out: list[dict] = []
    for item, entry, stem in rows:
        p, d, t = item["profile"], item["doc_date"], item["doc_type"]
        dup_copies = bool(entry and entry.copies)
        dup_type = bool(p and d and t and len(type_counts.get((p, d, t), ())) >= 2)
        dup_stem = bool(p and d and stem and stem_counts.get((p, d, stem), 0) >= 2)
        item["possible_duplicate"] = dup_copies or dup_type or dup_stem or bool(item["new_copy_of"])
        out.append(item)
    return out


def progress_counts(root: Path, *, auto_read: bool = False) -> dict[str, int]:
    """Counts of verified, waiting, total (never double-counting reopened docs), and dismissed documents."""
    waiting_list = queue(root, auto_read=auto_read)
    waiting_set = set(waiting_list)
    waiting = len(waiting_list)

    verified_only = 0
    vroot = root / "verified"
    if vroot.is_dir():
        for prof_dir in vroot.iterdir():
            if not prof_dir.is_dir() or is_junk(prof_dir.name) or not re.fullmatch(PROFILE, prof_dir.name):
                continue
            for f in prof_dir.iterdir():
                if f.is_file() and f.suffix == ".json" and not is_junk(f.name) and re.fullmatch(DOC_ID, f.stem):
                    if (prof_dir.name, f.stem) not in waiting_set:
                        verified_only += 1

    skipped = 0
    sroot = root / "staging"
    if sroot.is_dir():
        for prof_dir in sroot.iterdir():
            if not prof_dir.is_dir() or is_junk(prof_dir.name) or not re.fullmatch(PROFILE, prof_dir.name):
                continue
            for f in prof_dir.iterdir():
                if f.is_file() and f.suffix == ".json" and not is_junk(f.name) and re.fullmatch(DOC_ID, f.stem):
                    try:
                        data = json.loads(f.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if (
                        isinstance(data, dict)
                        and "record" in data
                        and data.get("status") == "skipped"
                        and not is_marker(data)
                        and not verified_path(root, prof_dir.name, f.stem).exists()
                    ):
                        skipped += 1

    return {
        "verified": verified_only,
        "waiting": waiting,
        "total": verified_only + waiting,
        "skipped": skipped,
    }


def sample_items(root: Path, *, auto_read: bool = False, cfg=None) -> list[dict]:
    """Unconfirmed audit sample rows from auto-read docs (1 in 10 docs, up to 5 rows each), each with its picture's
    address (`crop_url`) when `cfg` says where the documents are and the row is found on its page."""
    from diagnoser import trust

    vroot = root / "verified"
    if not auto_read or not vroot.is_dir():  # switched off, every such row waits in Review instead
        return []
    trust_ctx = _load_trust_context(root)
    out: list[dict] = []
    for prof_dir in sorted(vroot.iterdir()):
        if not prof_dir.is_dir() or is_junk(prof_dir.name) or not re.fullmatch(PROFILE, prof_dir.name):
            continue
        profile = prof_dir.name
        for f in sorted(prof_dir.iterdir()):
            if not (f.is_file() and f.suffix == ".json" and not is_junk(f.name) and re.fullmatch(DOC_ID, f.stem)):
                continue
            doc_id = f.stem
            try:
                vrec = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(vrec, dict) or not trust.is_auto_read_doc(vrec):
                continue
            _held, _promoted, tiers = _auto_read_tier_counts(profile, doc_id, vrec, auto_read=auto_read, trust_ctx=trust_ctx)
            picked = trust.sample_rows(doc_id, vrec, tiers)
            crops = crop_urls(cfg, profile, doc_id, [(t, i, (vrec.get(t) or [])[i]) for t, i, _rk in picked])
            for table, idx, rk in picked:
                row = (vrec.get(table) or [])[idx]
                out.append({
                    "profile": profile,
                    "doc_id": doc_id,
                    "table": table,
                    "index": idx,
                    "row_key": rk,
                    "row": row,
                    "crop_url": crops.get((table, idx)),
                })
    return out


def _unread_dates(record: dict) -> int:
    """How many dates of a staged record verify would refuse as they are."""
    return _date_refused("record", record.get("doc_date")) + sum(
        _date_refused(table, item.get(f)) for table, f in _DAY_FIELDS.items() for item in record.get(table) or []
    )
