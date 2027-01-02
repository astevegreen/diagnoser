"""Masking a detail everywhere: one listed later is masked in every paper already read, and a page from before it is refused.

Split from review.py, which re-exports those that something uses."""

from __future__ import annotations

import copy
import json
import re
import secrets
import tomllib
import unicodedata
from pathlib import Path

from diagnoser import date_order, left_out, medicine_lines, rowkey
from diagnoser.checks import is_number
from diagnoser.dates import date_precision, day_words, is_iso_day
from diagnoser.errors import UserError
from diagnoser.events import append as append_event
from diagnoser.inventory import Inventory
from diagnoser.layout import DOC_ID, PROFILE
from diagnoser.paths import atomic_write_text
from diagnoser.records import check_document
from diagnoser.review_counts import _edits
from diagnoser.review_files import _draft, load, _now, open_reading, _read_verified, record_hash, staging_path
from diagnoser.review_form import _added_rows, _emptied
from diagnoser.review_save import _check_pins
from diagnoser.review_screen import fallback_screen
from diagnoser.review_words import (
    ADDED, _ANY_PARTIAL, _DATED, DOC_TYPES, EMPTIED, EVENT_TEXT, FILLED, _FROM_LINE, MEASURED_TEXT, _META, NONE_PRINTED, REOPENED, _tables,
    THOUGHT_TEXT,
)
from diagnoser.scrub import FIELDS as SCRUB_FIELDS, MASK, Scrubber, load_identities, name_parts


def refused_screen(root: Path, profile: str, doc_id: str, form: dict[str, str]) -> dict:
    """What a page refused by `RecordChanged` shows: the fields as typed, and in words what they can't hold. On a page
    from before a masking, the boxes that may hold a piece of a listed text are emptied here too: all that a button filled
    in, when the list of texts can't be read."""
    try:
        masked = load(root, profile, doc_id).get("masked")
    except UserError:
        masked = 1
    if masked and not form.get("drawn_from", "").endswith(f".{masked}"):
        try:
            listed = Scrubber.from_identities(root / "private" / "identities.json")
        except UserError:
            listed = None
        form, _pages = _empty_pieces(form, listed)
    model, notes = fallback_screen(profile, doc_id, form), []
    ticked = [lab["i"] for lab in model["labs"] if f"lab-{lab['i']}-analyte_raw" not in form]  # a table posts its Drop ticks alone
    if ticked:
        notes.append(f"You had ticked Drop for result {', '.join(str(i + 1) for i in ticked)} of the table, counted from its first.")
        model["labs"] = [lab for lab in model["labs"] if lab["i"] not in ticked]
        model["total_rows"] -= len(ticked)
    if form.get("action") == "apply_date" and form.get("picked_doc_date"):
        notes.append(f"You had picked {day_words(form['picked_doc_date'])} as the date for all rows.")
    return model | {"stale": True, "typed_notes": notes}


def _scrub_seconds(checks, scrubber: Scrubber) -> bool:
    """Mask what a second model read, kept in `checks`, as the record's own rows are. Returns whether anything changed."""
    from diagnoser import extract

    changed = False
    for c in checks if isinstance(checks, list) else ():
        if isinstance(c, dict) and isinstance(c.get("second"), dict):
            new = _scrub_record_fields(c["second"], scrubber)
            extract.blank_identity_rows(new, scrubber)
            for t, day in _DATED.items():
                for row in new.get(t) or []:
                    if not row.get(day):  # blanked: what it was read from goes too
                        row.pop("date_read", None)
            changed, c["second"] = changed or new != c["second"], new
    return changed


def _empty_pieces(draft: dict, listed: Scrubber | None) -> tuple[dict, list[str]]:
    """The draft with every box that may hold a piece of a newly listed text emptied, and the pages those boxes name: only
    a box `add_line` filled in, since its line was cut out of a row and the rest of the text may be missing. A row typed
    by hand is masked like any other text. The row keeps which boxes they were, for `_to_fill`.
    With no list to go by (None), every box the button filled in goes."""
    out, pages = dict(draft), []
    for table in ("lab_results", "measurements"):
        for n, row in _added_rows({k: v for k, v in draft.items() if isinstance(v, str)}, table).items():
            found = [f for f in _FROM_LINE if row.get(FILLED) and row.get(f) and (listed is None or left_out.holds_piece(row[f], listed))]
            if found:
                was = [f for f in _emptied(row) if f not in found]
                out |= {f"{ADDED[table]}-{n}-{f}": "" for f in (*found, NONE_PRINTED)} | {f"{ADDED[table]}-{n}-{EMPTIED}": " ".join([*was, *found])}
                pages.append(row.get("at") or "")
    return out, pages


def _paper(root: Path, doc_id: str, record: dict, scrubber: Scrubber) -> str:
    """A paper as the person knows it: its file, what it is and its date."""
    entry = Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(doc_id)
    what = [dict(DOC_TYPES).get(record.get("doc_type"), ""), str(record.get("doc_date") or "")]
    return f"{scrubber(entry.name) if entry and entry.path else doc_id} ({', '.join(filter(None, what))})"


class PartialMaskError(UserError):
    """Raised when a pinned verified document blocks auto-drop after other records were updated."""

    def __init__(self, message: str, *, staged_updated: int = 0, verified_updated: int = 0) -> None:
        super().__init__(message)
        self.staged_updated = staged_updated
        self.verified_updated = verified_updated


def _remap_draft(draft: dict, prefix: str, drop_indices: set[int]) -> dict:
    """Drop `<prefix>-<i>-*` entries in `drop_indices` and shift the table's later row indices down to match."""
    remapped: dict = {}
    for k, v in draft.items():
        m = re.match(rf"^{prefix}-(\d+)-(.+)$", k)
        if m:
            idx = int(m.group(1))
            if idx in drop_indices:
                continue
            new_idx = idx - sum(1 for d in drop_indices if d < idx)
            remapped[f"{prefix}-{new_idx}-{m.group(2)}"] = v
        else:
            remapped[k] = v
    return remapped


def _scrub_record_fields(record: dict, scrubber: Scrubber) -> dict:
    """Return a deep copy of `record` with all free-text fields re-scrubbed via `scrubber`."""
    out = copy.deepcopy(record)
    if isinstance(out.get("reading"), dict):
        _scrub_seconds(out["reading"].get("checks"), scrubber)
    for key in ("facility", "clinician"):
        if isinstance(out.get(key), str):
            out[key] = scrubber(out[key])
    for row in out.get("lab_results", []) or []:
        if not isinstance(row, dict):
            continue
        for key in ("specimen", "ref_text", "vendor", "value_text"):
            if isinstance(row.get(key), str):
                row[key] = scrubber(row[key])
        if row.get("value_num") is None and isinstance(row.get("value_raw"), str) and not is_number(row["value_raw"]):
            row["value_raw"] = scrubber(row["value_raw"])
    for row in out.get("measurements", []) or []:
        if not isinstance(row, dict):
            continue
        for key in MEASURED_TEXT:
            if isinstance(row.get(key), str):
                row[key] = scrubber(row[key])
        if row.get("value_num") is None and isinstance(row.get("value_raw"), str):
            row["value_raw"] = scrubber(row["value_raw"])
    for table, fields in (EVENT_TEXT | THOUGHT_TEXT).items():
        for row in out.get(table, []) or []:
            for key in fields if isinstance(row, dict) else ():
                if isinstance(row.get(key), str) and not (key in _ANY_PARTIAL.get(table, ()) and date_precision(row[key])):
                    row[key] = scrubber(row[key])
    for row in out.get("conditions", []) or []:
        if not isinstance(row, dict):
            continue
        if isinstance(row.get("label"), str):
            row["label"] = scrubber(row["label"])
        if isinstance(row.get("onset"), str) and not is_iso_day(row["onset"]):
            row["onset"] = scrubber(row["onset"])
    for row in out.get("allergies", []) or []:
        if not isinstance(row, dict):
            continue
        for key in ("substance", "reaction"):
            if isinstance(row.get(key), str):
                row[key] = scrubber(row[key])
    for row in out.get("imaging_studies", []) or []:
        if not isinstance(row, dict):
            continue
        for key in ("impression", "incidental"):
            if isinstance(row.get(key), str):
                row[key] = scrubber(row[key])
    for row in out.get("notes", []) or []:
        if isinstance(row, dict) and isinstance(row.get("text"), str):
            row["text"] = scrubber(row["text"])
    for row in out.get("follow_ups", []) or []:
        if not isinstance(row, dict):
            continue
        for key in ("text", "reason"):
            if isinstance(row.get(key), str):
                row[key] = scrubber(row[key])
    for row in out.get("med_mentions", []) or []:
        if not isinstance(row, dict):
            continue
        for key in ("name_raw", "dose_raw", "sig_raw"):
            if isinstance(row.get(key), str):
                row[key] = scrubber(row[key])
    return out


def _masked_whole(rec: dict, scrubber: Scrubber) -> dict:
    """The same, the rows whose own fields hold a listed detail blanked too."""
    from diagnoser import extract

    out = _scrub_record_fields(rec, scrubber)
    extract.blank_identity_rows(out, scrubber)
    return out


def _rescrub_before(staging: dict, scrubber: Scrubber) -> bool:
    """Mask the note kept under an open reading (note_reading.py) too, since setting the reading aside brings it back."""
    reading = open_reading(staging)
    if reading is None or not isinstance(reading["before"].get("record"), dict):
        return False
    before = reading["before"]
    old = copy.deepcopy(before)
    was = record_hash(before["record"])
    before["record"] = _scrub_record_fields(before["record"], scrubber)
    draft = before.get("review")
    if isinstance(draft, dict) and isinstance(draft.get("draft"), dict):
        draft["draft"] = {k: scrubber(v) if isinstance(v, str) else v for k, v in draft["draft"].items()}
        if draft.get("record") == was:
            draft["record"] = record_hash(before["record"])
    return before != old


def _mask_quoted(staging: dict, scrubber: Scrubber) -> tuple[bool, bool]:
    """Mask what a staging file quotes from the page beside its record: the second reader's words, and the lines nobody read.
    Returns (whether anything but the left-out results changed, whether one of those did)."""
    changed, pieces_gone = _scrub_seconds(staging.get("checks"), scrubber), False
    if isinstance(kept_lines := staging.get("unread_lines"), list):
        kept_lines = [u for u in kept_lines if isinstance(u, dict) and "page" in u]
        staging["unread_lines"] = left_out.masked_again(kept_lines, scrubber)
        pieces_gone = staging["unread_lines"] != kept_lines
    if isinstance(medicines := staging.get("unread_medicines"), list):
        staging["unread_medicines"] = left_out.masked_again([u for u in medicines if isinstance(u, dict) and "page" in u], scrubber)
        changed = staging["unread_medicines"] != medicines or changed
    if isinstance(beside := staging.get("allergy_lines"), list):
        staging["allergy_lines"] = medicine_lines.beside_again([b for b in beside if isinstance(b, dict)], scrubber)
        changed = staging["allergy_lines"] != beside or changed
    return bool(changed), pieces_gone


def _mask_kept(kept: dict, scrubber: Scrubber, listed: Scrubber) -> None:
    """The same for a file that is kept to be put back (not_mine.py), and the boxes of its draft that may hold a piece."""
    changed = any(_mask_quoted(kept, scrubber))
    draft = kept.get("review")
    if isinstance(draft, dict) and isinstance(draft.get("draft"), dict):
        draft["draft"], pages = _empty_pieces(draft["draft"], listed)
        changed = changed or bool(pages)
    if changed:  # a page opened before this still holds them: `_drawn_from` refuses it
        kept["masked"] = (kept.get("masked") or 0) + 1


def emptied_note(papers: list[str]) -> str:
    """What the page says after boxes were emptied (`_empty_pieces`); "" for none."""
    return f"Some boxes you had added were emptied, because they may have held part of that text. Fill them in again from the paper: {'; '.join(papers)}." if papers else ""


def mask_and_rescrub(
    root: Path, profile: str, term: str, field: str, machine: str, now: str | None = None
) -> dict[str, int]:
    """Add `term` under `profile`/`field` in `private/identities.json` and re-scrub staged and verified records."""
    from diagnoser import extract, not_mine, trust

    now = now or _now()
    if not re.fullmatch(PROFILE, profile or ""):
        raise UserError("Invalid profile token.")
    id_path = root / "private" / "identities.json"
    data = load_identities(id_path)
    known_profiles = set(data["profiles"])
    p_path = root / "private" / "profiles.toml"
    if p_path.exists():
        try:
            pdata = tomllib.loads(p_path.read_text(encoding="utf-8")).get("profiles") or {}
            if isinstance(pdata, dict):
                known_profiles.update(pdata)
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            pass
    if profile not in known_profiles:
        raise UserError(f"Profile {profile} isn't configured.")
    if field not in SCRUB_FIELDS:
        raise UserError("Choose what kind of detail to mask.")
    clean_term = unicodedata.normalize("NFC", term or "").strip()
    if "\n" in clean_term or "\r" in clean_term:
        raise UserError("Enter a single word or phrase on one line.")
    if len(clean_term) < 2:
        raise UserError("Enter at least 2 characters to mask.")
    if clean_term.casefold() == MASK:
        raise UserError("That marker is already redacted.")

    profiles_map = dict(data["profiles"])
    existing_profile = profiles_map.get(profile, {})
    person: dict = {k: v for k, v in existing_profile.items() if k not in SCRUB_FIELDS}
    for f in SCRUB_FIELDS:
        person[f] = list(existing_profile.get(f, []))
    existing_norm = {unicodedata.normalize("NFC", s).strip() for s in person[field]}
    if clean_term not in existing_norm:
        person[field].append(clean_term)
        profiles_map[profile] = person
        new_data = dict(data)
        new_data["profiles"] = profiles_map
        atomic_write_text(id_path, json.dumps(new_data, indent=2, ensure_ascii=False) + "\n")

    scrubber = Scrubber.from_identities(id_path)
    listed_now = Scrubber([clean_term, *(name_parts(clean_term) if field == "names" else ())])
    emptied: list[str] = []  # the papers with boxes to fill in again

    staged_updated = 0
    sroot = root / "staging"
    if sroot.is_dir():
        for path in sorted(sroot.glob("*/*.json")):
            p, d = path.parent.name, path.stem
            if not (re.fullmatch(PROFILE, p) and re.fullmatch(DOC_ID, d)):
                continue
            try:
                staging = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(staging, dict) or not isinstance(staging.get("record"), dict):
                continue
            if staging.get("status") == "verified":
                continue
            old_hash, pieces_gone = record_hash(staging["record"]), False
            new_rec = _scrub_record_fields(staging["record"], scrubber)
            blanked_checks = extract.blank_identity_rows(new_rec, scrubber)
            blanked_keys = {f"{_tables()[c.table][0]}-{c.index}-{f}" for c in blanked_checks for f in extract.UNSCRUBBED_FIELDS[c.table]}
            changed = new_rec != staging["record"]
            if blanked_checks:
                existing_checks = list(staging.get("checks") or [])
                existing_keys = {
                    (c.get("table"), c.get("index"), c.get("kind"))
                    for c in existing_checks
                    if isinstance(c, dict)
                }
                for c in blanked_checks:
                    cd = c.as_dict()
                    if (cd.get("table"), cd.get("index"), cd.get("kind")) not in existing_keys:
                        existing_checks.append(cd)
                        changed = True
                staging["checks"] = existing_checks
            staging["record"] = new_rec
            changed = _rescrub_before(staging, scrubber) or changed
            changed = not_mine.rescrub(staging, lambda rec: _masked_whole(rec, scrubber), scrubber, lambda kept: _mask_kept(kept, scrubber, listed_now)) or changed
            quoted, pieces_gone = _mask_quoted(staging, scrubber)
            changed = quoted or changed
            # A dismissed document keeps its draft under "dismissed_review" so
            # Restore can bring it back; it must be rescrubbed like a live one.
            for rev_key in ("review", "dismissed_review"):
                rev_obj = staging.get(rev_key)
                if not (isinstance(rev_obj, dict) and isinstance(rev_obj.get("draft"), dict)):
                    continue
                was_current = rev_obj.get("record") == old_hash
                # An emptied row keeps its page, so Verify asks for the value instead of the result going missing.
                draft, pages = _empty_pieces(rev_obj["draft"], listed_now)
                if pages:
                    pieces_gone = True
                    where = " and ".join(f"page {n}" for n in dict.fromkeys(pages) if n)
                    emptied.append(_paper(root, d, staging["record"], scrubber) + (f", {where}" if where else ""))
                new_draft: dict = {}
                for k, v in draft.items():
                    if isinstance(v, str):
                        new_draft[k] = "" if k in blanked_keys else scrubber(v)
                    else:
                        new_draft[k] = v
                if new_draft != rev_obj["draft"]:
                    rev_obj["draft"] = new_draft
                    changed = True
                if was_current:
                    new_hash = record_hash(new_rec)
                    if rev_obj.get("record") != new_hash:
                        rev_obj["record"] = new_hash
                        changed = True
            if pieces_gone:  # a page opened before this still holds them: `_drawn_from` refuses it
                staging["masked"] = (staging.get("masked") or 0) + 1
            if changed or pieces_gone:
                atomic_write_text(path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
                if staging.get("status") != "skipped":
                    staged_updated += 1

    verified_updated = 0
    pin_error: str | None = None
    vroot = root / "verified"
    if vroot.is_dir():
        for vpath in sorted(vroot.glob("*/*.json")):
            p, d = vpath.parent.name, vpath.stem
            if not (re.fullmatch(PROFILE, p) and re.fullmatch(DOC_ID, d)):
                continue
            try:
                before = _read_verified(vpath, d)
            except UserError:
                continue
            after_base = _scrub_record_fields(before, scrubber)
            probe = copy.deepcopy(after_base)
            blanked = extract.blank_identity_rows(probe, scrubber)
            to_drop: dict[str, set[int]] = {}
            for c in blanked:
                to_drop.setdefault(c.table, set()).add(c.index)
            if not to_drop and after_base == before:
                continue
            if to_drop:
                drop_form = {f"{_tables()[t][0]}-{i}-drop": "on" for t, rows in to_drop.items() for i in rows}
                try:
                    _check_pins(root, p, d, before, drop_form)
                except UserError as exc:
                    if pin_error is None:
                        pin_error = (
                            f"Added to privacy list, but verified document {d} couldn't be updated automatically: "
                            f"{exc}. Reopen the record to correct it manually."
                        )
                    continue
                for t, rows in to_drop.items():
                    kept_rows = [row for i, row in enumerate(after_base.get(t, [])) if i not in rows]
                    if kept_rows:
                        after_base[t] = kept_rows
                    else:
                        after_base.pop(t, None)
            prev_rev = before.get("revision", 1)
            revision = (prev_rev if isinstance(prev_rev, int) and not isinstance(prev_rev, bool) else 1) + 1
            after = {k: v for k, v in after_base.items() if v not in (None, "") and v != []}
            after |= {"revision": revision, "machine": machine}
            if trust.is_auto_read_doc(before):  # still read by nobody: masking a word checks no value
                after["reading"] = trust.without_rows(after["reading"], to_drop)
            else:
                after["verified_at"] = now
            check_document(d, after)
            before_text = vpath.read_text(encoding="utf-8")
            atomic_write_text(vpath, json.dumps(after, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
            event = {
                "id": f"ev-{secrets.token_hex(8)}",
                "ts": now,
                "kind": "document_revised",
                "doc_id": d,
                "revision": revision,
                "edits": _edits(before, after),
                "from": rowkey.stamp(before),
                "to": rowkey.stamp(after),
                "rows": rowkey.renames(before, after, to_drop),
            }
            try:
                append_event(root, p, machine, event)
            except OSError:
                atomic_write_text(vpath, before_text)
                raise

            spath = staging_path(root, p, d)
            if spath.exists():
                try:
                    st = json.loads(spath.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    st = None
                if isinstance(st, dict):
                    earlier = st.get("revisions")
                    kept = [r for r in earlier if isinstance(r, dict)] if isinstance(earlier, list) else []
                    if not any(r.get("revision", 1) == before.get("revision", 1) for r in kept):
                        kept.append(before)
                    st["revisions"] = sorted(kept, key=lambda r: r.get("revision", 1))
                    if st.get("status") == REOPENED and isinstance(st.get("reopened"), dict):
                        st["reopened"]["from_revision"] = revision
                        under = (open_reading(st) or {}).get("before", {})  # the note under a reading keeps its history too
                        if under:
                            under["revisions"] = st["revisions"]
                        mark = under.get("reopened")
                        if isinstance(mark, dict):  # the correction a reading was put onto
                            mark["from_revision"] = revision
                    # Review shows an automatic reading's own staged rows: they keep the places the verified file gives them.
                    if to_drop and (st.get("status") == REOPENED and isinstance(st.get("reopened"), dict)
                                    or st.get("status") == "auto_read" and trust.is_auto_read_doc(after)):
                        had_draft = bool(_draft(st))
                        st = trust.without_rows(st, to_drop)
                        st["record"] = {k: v for k, v in after.items() if k not in _META}
                        if had_draft and isinstance(st.get("review"), dict) and isinstance(st["review"].get("draft"), dict):
                            for t, rows in to_drop.items():
                                st["review"]["draft"] = _remap_draft(st["review"]["draft"], _tables()[t][0], rows)
                            st["review"]["record"] = record_hash(st["record"])
                    elif to_drop and isinstance(st.get("date_reads"), list):
                        st["date_reads"] = date_order.moved(st["date_reads"], to_drop)
                    atomic_write_text(spath, json.dumps(st, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
            verified_updated += 1

    if pin_error is not None:
        raise PartialMaskError(" ".join(filter(None, (pin_error, emptied_note(emptied)))), staged_updated=staged_updated, verified_updated=verified_updated)
    return {"staged_updated": staged_updated, "verified_updated": verified_updated, "emptied": emptied}
