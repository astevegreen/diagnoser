"""What saves, reopens, dismisses and restores a paper on Review, and the earlier decisions a correction must not move.

Split from review.py, which re-exports those that something uses."""

from __future__ import annotations

import json
import re
import secrets
from pathlib import Path

from diagnoser import date_order, medicine_lines, rowkey, typed_over, whose_paper
from diagnoser.dates import normalize_valid_compact_date
from diagnoser.errors import UserError
from diagnoser.events import append as append_event
from diagnoser.inventory import Inventory, is_marker
from diagnoser.layout import DOC_ID, PROFILE, is_junk
from diagnoser.paths import atomic_write_text
from diagnoser.records import check_document
from diagnoser.regimen import POSITIONAL_KEYS as _POSITIONAL_KEYS
from diagnoser.review_counts import _edits, silent_error_counts
from diagnoser.review_facts import known_fact_decisions, _order_unsure
from diagnoser.review_files import (
    _author, is_reopened_current, kept_revisions, load, _load_for, _now, open_reading, _read_verified, staging_path, unseen_checks, verified_path,
)
from diagnoser.review_form import _leaves, _not_checked, _order_fields, _prefilled
from diagnoser.review_queue import _waiting_items
from diagnoser.review_record import verified_record
from diagnoser.review_words import _DAY_FIELDS, EVENT_TEXT, MEASURED_TEXT, _META, OTHER_TABLES, REOPENED, _tables, THOUGHT_TEXT
from diagnoser.scrub import Scrubber

# The owner's decisions that may name a row of a document by its position, `{doc_id, row}` (cache ids change on
# every rebuild); one with a `row_key` doesn't, and pins nothing. Event kind -> what the decision is called in a refusal. The first three name a row as the
# cache numbers it; a dropped row (rowdrop.py) is named by its place in the verified file.
PIN_KINDS = {
    "dedup_override": "de-dup decision",
    "follow_up_closed": "follow-up closure",
    "reconciliation_answered": "medication answer",
    "row_dropped": "dropped row",
}
_DECISION_KINDS = ("dedup_override", "follow_up_closed", "reconciliation_answered")


def _row(value) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def pinned_rows(root: Path, profile: str, doc_id: str) -> dict[str, dict[int, list[str]]]:
    """table -> row position in the verified file -> the kind of each of the owner's decisions that names that row.

    The decisions name rows as the cache numbers them, which skips the rows dropped on the page, so their
    positions are mapped back to the file's; each row dropped by position is a pinned row itself. Decisions named by
    row key aren't here: they follow their row."""
    from diagnoser import rowdrop

    gone = rowdrop.dropped(root, profile, doc_id)
    out: dict[str, dict[int, list[str]]] = {}
    for table, rows in decision_rows(root, profile, doc_id).items():
        for n, kinds in rows.items():
            out.setdefault(table, {}).setdefault(rowdrop.file_row(n, gone.get(table, set())), []).extend(kinds)
    for table, rows in rowdrop.dropped_by_position(root, profile, doc_id).items():
        for n in rows:
            out.setdefault(table, {}).setdefault(n, []).append(rowdrop.KIND)
    return out


def decision_rows(root: Path, profile: str, doc_id: str) -> dict[str, dict[int, list[str]]]:
    """table -> row position, as the cache numbers it -> the kind of each decision (de-dup, follow-up closure,
    medication answer) that names that row of this document by position (those with a `row_key` are left out)."""
    from diagnoser import events

    out: dict[str, dict[int, list[str]]] = {}

    def pin(table: str, row, kind: str) -> None:
        n = _row(row)
        if n is not None:
            out.setdefault(table, {}).setdefault(n, []).append(kind)

    for _who, ev in events.read(root, _DECISION_KINDS, profile):
        kind = ev["kind"]
        if kind == "dedup_override":
            for side in (ev.get("a"), ev.get("b")):
                if isinstance(side, dict) and side.get("doc_id") == doc_id and "row_key" not in side:
                    pin("lab_results", side.get("row"), kind)
        elif kind == "follow_up_closed":
            if ev.get("doc_id") == doc_id and "row_key" not in ev:
                pin("follow_ups", ev.get("row"), kind)
        elif isinstance(ev.get("key"), str) and "row_key" not in ev:
            parts = ev["key"].split(":", 3)
            if len(parts) == 4 and parts[0] in _POSITIONAL_KEYS and parts[1] == doc_id:
                pin("med_mentions", parts[2], kind)
    return out


def _check_pins(root: Path, profile: str, doc_id: str, record: dict, form: dict[str, str]) -> None:
    """Refuse a correction that drops a row at or before a row the owner's decisions name by position.

    Dropping such a row would shift the later rows up, so a de-dup decision, a follow-up closure or a
    medication answer would silently move to another row. Edits that keep every row (value fixes),
    and drops after the last pinned row, pass. The message holds counts and row numbers only.
    """
    pins = pinned_rows(root, profile, doc_id)
    for table, (prefix, _fields) in _tables().items():
        rows = pins.get(table)
        if not rows:
            continue
        last = max(rows)
        dropped = [i for i in range(min(last + 1, len(record.get(table, [])))) if _leaves(form, prefix, i)]
        if not dropped:
            continue
        counts: dict[str, int] = {}
        for kinds in rows.values():
            for k in kinds:
                counts[k] = counts.get(k, 0) + 1
        what = ", ".join(f"{n} {PIN_KINDS[k]}(s)" for k, n in sorted(counts.items()))
        heading = "lab" if table == "lab_results" else OTHER_TABLES[table][1].lower()
        raise UserError(
            f"dropping {heading} row(s) {', '.join(str(i + 1) for i in dropped)} would move your earlier decisions "
            f"({what}) that name {heading} row(s) {', '.join(str(i + 1) for i in sorted(rows))} by position; "
            f"untick Drop on rows up to {last + 1}, or fix the values instead"
        )


def verify(root: Path, profile: str, doc_id: str, form: dict[str, str], machine: str, now: str | None = None, *, cfg=None) -> dict:
    """Write the verified file and the event, then mark the staging file verified (it is kept). Returns the event.

    With `cfg`, as the page calls it, a value typed over one that stands on the paper is asked about first (typed_over.py), and
    reports that waited only for the order this one teaches are read automatically where that is on."""
    from diagnoser import not_mine, trust

    now = now or _now()
    staging = _load_for(root, profile, doc_id, form)
    if (form.get("reading") or "") != (open_reading(staging) or {}).get("at", ""):
        # The form was opened before the note's results were read, or before that reading was set aside.
        raise UserError("the rows of this document changed after this page was opened; what you typed is kept as a draft, so check the rows below, then verify")
    if _not_checked(form, date_order.reread(staging, form.get("date_order"))):
        # `screen` folds no row away while the date order is unsure, so this form was opened before that. Its folded rows
        # would be saved with dates in doubt that the person was told raised no warning.
        auto_read = bool(cfg is not None and cfg.auto_read_digital_labs)
        doubt = next((data.get("_date_doubt") for p, d, data in _waiting_items(root, auto_read=auto_read) if (p, d) == (profile, doc_id)), None)
        if _order_unsure(staging, doubt, form.get("date_order_said") == "on"):
            raise UserError("after this page was opened, it became unsure whether this document's dates are month first or day first, so nothing was "
                            "verified; what you typed is kept as a draft. The page below is up to date and shows every row: check each date, then "
                            "verify. If you can't see the rows, reload the page")
    if who := not_mine.elsewhere(root, profile, doc_id, staging):  # checked for two people, it would stop every update of the database
        raise UserError(not_mine.still_there(root, who))
    asked = whose_paper.asks(root, profile, staging)
    if asked and form.get("whose") != whose_paper.MINE:
        raise UserError(whose_paper.SAY_FIRST)
    target = verified_path(root, profile, doc_id)
    reopened = staging.get("status") == REOPENED
    revising_auto = False
    if reopened:
        current = _read_verified(target, doc_id)
        mark = staging.get("reopened")
        from_revision = mark.get("from_revision") if isinstance(mark, dict) else None
        if not isinstance(from_revision, int) or current.get("revision", 1) != from_revision:
            raise UserError(f"document {doc_id} was verified again elsewhere since it was reopened; reopen it again")
        revision = from_revision + 1
        _check_pins(root, profile, doc_id, staging["record"], form)
    elif target.exists():
        existing = _read_verified(target, doc_id)
        if not trust.is_auto_read_doc(existing):
            raise UserError(f"document {doc_id} is already verified")
        current = existing
        from_revision = existing.get("revision", 1)
        if not isinstance(from_revision, int) or from_revision < 1:
            from_revision = 1
        revision = from_revision + 1
        revising_auto = True
        _check_pins(root, profile, doc_id, staging["record"], form)
    else:
        revision, current = 1, None
    known = ({}, {}) if reopened else known_fact_decisions(root, profile, exclude_doc=doc_id)  # as `screen` shows them
    staged, staging = staging, date_order.reread(staging, form.get("date_order"))  # as the page gave its dates
    over = typed_over.questions(staging, form, cfg=cfg, doc_id=doc_id, reopened=reopened) if cfg is not None else []
    if any(not q["said"] for q in over):
        raise UserError(typed_over.SAY_FIRST)
    form = typed_over.settled(form, over)
    rec = verified_record(staging, form, machine, now, revision, _author(root, doc_id, staging), known=known, current=current if reopened else None)
    rec = {k: v for k, v in rec.items() if k not in ("reading", "date_order", "date_order_basis")}
    rec |= _order_fields(staged, form, checked=not rec.get(trust.NOT_CHECKED))
    check_document(doc_id, rec)
    scrub = Scrubber.from_identities(root / "private" / "identities.json")
    left = list(scrub.survivors(json.dumps(rec, ensure_ascii=False)))
    free_fields = [c.get("onset") for c in rec.get("conditions", [])] + [
        m.get(k) for m in rec.get("med_mentions", []) for k in ("name_raw", "dose_raw", "sig_raw", "context")
    ] + [m.get(k) for m in rec.get("measurements", []) for k in MEASURED_TEXT] + [
        r.get(k) for t, fields in (EVENT_TEXT | THOUGHT_TEXT).items() for r in rec.get(t, []) for k in fields
    ]
    for val in free_fields:
        if isinstance(val, str) and val:
            for kind in scrub.survivors(val, free_text=True):
                if kind not in left:
                    left.append(kind)
    if left:
        raise UserError(f"an identifier is in the fields ({', '.join(left)}); remove it, then verify")
    if not (reopened or revising_auto) and target.exists():
        raise UserError(f"document {doc_id} is already verified")
    target.parent.mkdir(parents=True, exist_ok=True)
    before = target.read_text(encoding="utf-8") if (reopened or revising_auto) else None
    atomic_write_text(target, json.dumps(rec, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    is_rev = reopened or revising_auto
    event = {
        "id": f"ev-{secrets.token_hex(8)}", "ts": now, "kind": "document_revised" if is_rev else "document_verified",
        "doc_id": doc_id, "revision": revision, "edits": _edits(_prefilled(staged), rec), **({"whose": whose_paper.MINE} if asked else {}),
    }
    if not reopened:
        # Dates in the wrong order are errors the checks missed, unless the document was held for its order.
        read_as = staging if (staged.get("date_order") or {}).get("hold") else staged
        event |= silent_error_counts(_prefilled(read_as), rec, staging.get("checks") or [], _not_checked(form, staging))
    if is_rev:
        dropped = {t: {i for i in range(len(staging["record"].get(t, []))) if _leaves(form, prefix, i)}
                   for t, (prefix, _fields) in _tables().items()}
        # Results read from a note follow the note's own rows, so what each row of the verified file became is read off
        # the front of every table; the rows after them are new.
        was = current if (revising_auto or open_reading(staging)) else staged["record"]
        event |= {"from": rowkey.stamp(was | {"revision": from_revision}), "to": rowkey.stamp(rec),
                  "rows": rowkey.renames(was, rec, dropped)}
    try:
        append_event(root, profile, machine, event)
    except OSError:
        # No verified file without its event; the staging file is untouched.
        if before is None:
            target.unlink()
        else:
            atomic_write_text(target, before)
        raise
    left_out = {t: {i for i in range(len(staging["record"].get(t) or [])) if _leaves(form, _tables()[t][0], i)} for t in _DAY_FIELDS}
    staging = staged | date_order.settled(staging, rec, left_out) | {"status": "verified", "verified_at": now} | ({whose_paper.FIELD: whose_paper.answered(staged)} if asked else {})
    for k in ("review", "reopened", "reading", "unread_lines", "allergy_lines"):  # the lines aren't listed again, and no later masking reads this file
        staging.pop(k, None)
    if isinstance(staging.get("unread_medicines"), list):  # that one was missing can still be said, without its text
        staging["unread_medicines"] = medicine_lines.pages_only(staging["unread_medicines"])
    try:
        staging_path(root, profile, doc_id).parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(staging_path(root, profile, doc_id), json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        pass  # the verified file and its event are saved, so it is verified; a correction's old mark is stale, and `reopen` replaces it
    if rec.get("date_order_basis") in date_order.KNOWN or date_order.proves(staged):  # what this lab's documents still waiting may go by
        _dates_again(root, profile, cfg)
    return event


def _dates_again(root: Path, profile: str, cfg, *, dismissed: bool = False) -> None:
    from diagnoser import date_settle

    try:
        date_settle.rework(root, profile, cfg, date_settle.DISMISSED if dismissed else None)
    except OSError:
        pass  # they keep the order they were read in, which their pages say


def reopen(root: Path, profile: str, doc_id: str, machine: str, now: str | None = None) -> dict:
    """Send a verified document back through the screen for a correction. Returns the event.

    One a person verified opens with no warnings: they were answered then. One read automatically keeps those of its rows,
    since nobody has seen them."""
    from diagnoser import paper_diagnoses, paper_medicines

    now = now or _now()
    current = _read_verified(verified_path(root, profile, doc_id), doc_id)
    unseen = unseen_checks(current)
    path = staging_path(root, profile, doc_id)
    try:
        before = path.read_text(encoding="utf-8") if path.exists() else None
        staging = json.loads(before) if before is not None else {}
    except (OSError, ValueError):
        raise UserError(f"document {doc_id}'s staging file can't be read") from None
    if not isinstance(staging, dict):
        raise UserError(f"document {doc_id}'s staging file can't be read")
    revision = current.get("revision", 1)
    if not isinstance(revision, int) or revision < 1:
        raise UserError(f"document {doc_id}'s revision isn't a whole number")
    # A mark for an earlier revision is stale (verified elsewhere since, or the staging file couldn't be marked): `verify` refuses it.
    if is_reopened_current(root, profile, doc_id, staging):
        raise UserError(f"document {doc_id} is already open for a correction")
    seen_marks, seen_doubts = paper_medicines.marked(staging), paper_diagnoses.marked(staging)
    staging |= {
        "medicine_marks": seen_marks,  # shown again beside the lines the correction leaves alone (paper_medicines.marks)
        "diagnosis_marks": seen_doubts,  # the same for the diagnoses (paper_diagnoses.marked)
        "record": {k: v for k, v in current.items() if k not in _META},
        "status": REOPENED, "reopened": {"from_revision": revision, "at": now, "machine": machine},
        "revisions": kept_revisions(staging, current),
        "checks": unseen,
    }
    if not unseen:
        staging.pop("allergy_lines", None)
    staging.pop("review", None)
    staging.pop("not_mine", None)  # of a paper that was being taken out when something went wrong: it is theirs still
    staging.pop("reading", None)  # one left by a correction made elsewhere since
    staging.pop("verified_at", None)
    event = {"id": f"ev-{secrets.token_hex(8)}", "ts": now, "kind": "document_reopened", "doc_id": doc_id, "revision": revision}
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    try:
        append_event(root, profile, machine, event)
    except OSError:
        # No reopened staging file without its event: put the earlier one back.
        if before is None:
            path.unlink()
        else:
            atomic_write_text(path, before)
        raise
    return event


def dismiss(root: Path, profile: str, doc_id: str, machine: str, reason: str = "", now: str | None = None) -> dict:
    """Mark a staged document skipped so it leaves the review queue without touching its raw file."""
    from diagnoser import not_mine

    now = now or _now()
    staging = load(root, profile, doc_id)
    if open_reading(staging):
        raise UserError("these results were read from a note you already had; use Set this reading aside, which keeps the note")
    if staging.get("status") == REOPENED:
        raise UserError("this document is already verified; finish or cancel the correction instead")
    vp = verified_path(root, profile, doc_id)
    removed_auto_before: str | None = None
    if vp.exists():
        from diagnoser import trust

        existing = _read_verified(vp, doc_id)
        if not trust.is_auto_read_doc(existing):
            raise UserError("this document is already verified; finish or cancel the correction instead")
        removed_auto_before = vp.read_text(encoding="utf-8")
    clean_reason = " ".join((reason or "").split())[:200]
    if clean_reason:
        scrub = Scrubber.from_identities(root / "private" / "identities.json")
        left = scrub.survivors(clean_reason, free_text=True)
        if left:
            raise UserError(f"an identifier is in the dismiss reason ({', '.join(left)}); remove it, then dismiss")
    path = staging_path(root, profile, doc_id)
    before = path.read_text(encoding="utf-8") if path.exists() else None
    event = {
        "id": f"ev-{secrets.token_hex(8)}",
        "ts": now,
        "kind": "document_dismissed",
        "doc_id": doc_id,
    }
    if clean_reason:
        event["reason"] = clean_reason
    staging |= {
        "status": "skipped",
        "dismissed_at": now,
        "dismissed_machine": machine,
    }
    if "review" in staging:  # kept so Restore brings the draft back (`restore`)
        staging["dismissed_review"] = staging.pop("review")
    path.parent.mkdir(parents=True, exist_ok=True)
    not_mine.forget_unfinished(root, profile, doc_id)
    # Before the files, so that no database made earlier passes for current when the computer goes off in between.
    append_event(root, profile, machine, event)
    unlinked = False
    try:
        atomic_write_text(path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
        if removed_auto_before is not None:
            vp.unlink()
            unlinked = True
    except OSError:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            atomic_write_text(path, before)
        if unlinked and removed_auto_before is not None:
            atomic_write_text(vp, removed_auto_before)
        append_event(root, profile, machine, event | {"id": f"ev-{secrets.token_hex(8)}", "kind": "document_restored"})
        raise
    if date_order.proves(staging):  # it no longer doubts its lab's order; the others still wait for a person, for this can be undone
        _dates_again(root, profile, None, dismissed=True)
    return event


DISMISSED_SHOWN = 200  # an older one can't be restored or deleted from the page


def restore(root: Path, profile: str, doc_id: str, machine: str, now: str | None = None) -> dict:
    """Undo a dismissal: the document goes back to the review queue with its draft, and a `document_restored` event is appended."""
    now = now or _now()
    path = staging_path(root, profile, doc_id)
    try:
        staging = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise UserError(f"document {doc_id} isn't staged") from None
    if not isinstance(staging, dict) or "record" not in staging or staging.get("status") != "skipped":
        raise UserError("that document isn't dismissed; reload the page")
    if is_marker(staging):
        raise UserError("that paper was deleted for good, so there is nothing to put back")
    if staging.get("not_mine"):
        raise UserError("that paper was taken out as somebody else's; use Put it back")
    if verified_path(root, profile, doc_id).exists():
        raise UserError("this document is already verified")
    before = path.read_text(encoding="utf-8")
    staging["status"] = "staged"  # a reopened correction can't be dismissed (`dismiss`), so it was staged
    for k in ("dismissed_at", "dismissed_machine"):
        staging.pop(k, None)
    if "dismissed_review" in staging:
        staging["review"] = staging.pop("dismissed_review")
    event = {"id": f"ev-{secrets.token_hex(8)}", "ts": now, "kind": "document_restored", "doc_id": doc_id}
    atomic_write_text(path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    try:
        append_event(root, profile, machine, event)
    except OSError:
        atomic_write_text(path, before)
        raise
    if date_order.of(staging):  # it may doubt its lab's order again, and what settled its own may have changed since
        _dates_again(root, profile, None)
    return event


def dismissed_items(root: Path, limit: int = DISMISSED_SHOWN) -> list[dict]:
    """The dismissed documents, newest dismissal first, for the Review page's Restore list: ids, dates and the file name only."""
    sroot = root / "staging"
    if not sroot.is_dir():
        return []
    inv = Inventory.load_or_empty(root / "private" / "inventory.json")
    out: list[dict] = []
    for path in sroot.glob("*/*.json"):
        profile, doc_id = path.parent.name, path.stem
        if not (re.fullmatch(PROFILE, profile) and re.fullmatch(DOC_ID, doc_id)) or is_junk(path.name):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or "record" not in data or data.get("status") != "skipped":
            continue
        if is_marker(data) or verified_path(root, profile, doc_id).exists():
            continue
        rec = data["record"] if isinstance(data["record"], dict) else {}
        out.append({
            "profile": profile,
            "doc_id": doc_id,
            "filename": e.name if (e := inv.entries.get(doc_id)) and e.path else doc_id,
            "doc_date": normalize_valid_compact_date(str(rec.get("doc_date") or "").strip()) or "",
            "dismissed_at": str(data.get("dismissed_at") or ""), "not_mine": bool(data.get("not_mine")),
        })
    out.sort(key=lambda d: (d["dismissed_at"], d["profile"], d["doc_id"]), reverse=True)
    return out[:limit]


def _whose(root: Path, profile: str, staging: dict, draft: dict) -> dict | None:
    """The notice that a paper may be somebody else's, or None. `said`: "mine" when that was picked on a page that wasn't saved."""
    from diagnoser import not_mine

    if (found := whose_paper.asks(root, profile, staging)) is None:
        return None
    names = not_mine.household(root)
    me = names.get(profile, profile)
    return {"me": me, "several": len(names) > 1, "says": whose_paper.words(found, me, names), "said": draft.get("whose", "")}
