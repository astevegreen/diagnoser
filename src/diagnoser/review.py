"""The review screen's logic (PLAN §6 M1 review, §8 risk 1): the owner verifies staged documents.

One staged document per screen, with its page images beside its fields. The
page works without scripts (the CSP allows none), so it is keyboard-driven by
the browser's own means: Tab between fields, `accesskey` on the buttons.

- **The queue:** every `staging/<profile>/<doc_id>.json` holding a `record`
  and not yet verified, by profile then doc_id.
- **Resumable:** "Save draft" keeps the typed values in the staging file under
  `review.draft`, so a review left halfway opens where it stopped, on either
  machine.
- **Every field:** lab results, measurements, conditions, allergies, imaging studies,
  notes, follow-ups, the medications named, vaccinations and procedures each get a row of editable fields with a Drop box,
  so every field is confirmed against the image (PLAN §6 M1.3). Columns the
  owner doesn't type (`page`, a follow-up's status, a later RxCUI) are kept.
- **Added rows:** a measurement (a body scan's number, a vital sign), a
  vaccination or a procedure can be typed by hand with its page or line
  (`measadd-<n>-<field>`, `immadd-`, `procadd-`), so a report verified before
  their tables existed can be filled in through a correction, free. They go
  after the rows that were read, so no row moves.
- **Blood pressure:** one typed or corrected whole ("128/82") is split into its
  systolic and diastolic rows at verify, as extract splits one it read.
- **What happened:** a vaccination or a procedure must have a status, only one
  given or done has a date, and that date keeps the detail typed (a year, a
  month or a day). It never takes the document's date.
- **Who diagnosed it:** each condition of a document the owner or an AI wrote waits for the owner's word (ideas.py): a
  clinician diagnosed it, or it moves to `ideas`, or it is dropped. A clinic's condition whose own lines leave it in
  doubt offers the same choice, without waiting for it. These checks follow the author picked on the form, so changing
  the author changes them. A correction doesn't ask again about what was verified as the owner's.
- **Scores, cultures and antibiotics:** a questionnaire row needs its printed
  score, a culture an organism or a result, an antibiotic its organism and a
  value or a result. A maximum or a severity is never filled in.
- **Collection date:** a lab row, a measurement, a questionnaire, a culture or an antibiotic whose report prints no date of its own opens
  with the document's date, marked as such, for the owner to change or clear
  (owner, 3 Dec 2026). Only what the form sends is saved, but a row
  typed in by hand with no date takes the document's date, as its form says. A correction isn't
  prefilled: an empty date there is what the owner verified.
- **Highlighted:** rows with a check from extract (the same-row check, the
  two engines or two passes disagreeing, a flag against the range) are
  marked and named in words.
- **A draft belongs to one reading:** it is saved with a hash of the staged
  record, and a re-extraction (a new record) sets an old draft aside, so the
  screen always shows the reading its highlights checked.
- **Verify** writes `verified/<profile>/<doc_id>.json` (revision 1, this
  machine, the time) and appends a `document_verified` event, so the document
  moves from staged to verified (`rebuild`, `extract` and the queue all let
  the verified file win). The staging file is kept, marked verified, because
  it holds the cached transcripts. The
  record is checked against the schema, the date format and the scrubber
  first; a typed identifier refuses the save and names only its kind.

- **Reopen for a correction:** a verified document can go back through the
  screen. Reopening copies the verified record into the staging file as the
  record to review (prefilled, with no extract highlights: they named rows of
  the first reading), keeps every earlier verified revision in full under
  `revisions`, marks the staging file `reopened` and appends a
  `document_reopened` event. Until it is verified again, `verified/` keeps the
  current revision, so the cache doesn't change. Verify then writes revision
  n + 1 over it (`verified/` holds one file per document, PLAN §4.4) and
  appends `document_revised`, with what each changed row became (`rows`), so a
  decision named by row key (rowkey.py) follows its row. A decision recorded
  by position (every one from before row keys) can't follow, so a correction
  that drops a row at or before a row one of those names is refused: it would
  move them to another row.

Page images are rendered from the raw file into memory for each request and
never written anywhere.
"""

from __future__ import annotations

import copy
import json
import re
import secrets
import sqlite3
import tomllib
import unicodedata
from pathlib import Path

from diagnoser.checks import is_number
from diagnoser import date_order, ideas, left_out, measurements, medicine_lines, rowkey
from diagnoser.dates import date_precision, day_words, is_iso_day
from diagnoser.errors import UserError
from diagnoser.events import append as append_event
from diagnoser.inventory import Inventory
from diagnoser.layout import DOC_ID, PROFILE
from diagnoser.paths import atomic_write_text
from diagnoser.records import check_document
from diagnoser.scrub import FIELDS as SCRUB_FIELDS, MASK, Scrubber, load_identities, name_parts
from diagnoser.review_words import (  # noqa: F401
    ADD_BLANK, ADD_MAX, ADDED, _ADDED_NAMES, AN_IDEA, _ANY_PARTIAL, _BASIS, CHECK_LABELS, CHOICES, _CODED, _CONTEXT_CODES, CONTEXT_LABELS, _DATE,
    _DATED, _DAY_FIELDS, DIAGNOSED, DOC_CHECK_LABELS, DOC_FIELDS, _DOC_TYPE_CODES, DOC_TYPES, EMPTIED, EVENT_TEXT, _fact_key, FIELD_LABELS, FILLED,
    FOLDED, _FROM_LINE, KIND_LABELS, LAB_FIELDS, labels, _LISTED, LONG_FIELDS, MEASURED_TEXT, _META, NONE_PRINTED, _ORDER_KEYS, OTHER_TABLES,
    PAGE_DPI, _PARTIAL_DATES, _PICK, _real_date, REOPENED, _REQUIRED, _ROW_MARKS, SAID, SAID_LABELS, _SCORED, SETTING_LABELS, shown, STATUS_LABELS,
    _tables, _text, THOUGHT_TEXT, _WHEN,
)
from diagnoser.review_files import (  # noqa: F401
    _author, _author_checks, check_page, _draft, _drawn_from, dump, is_reopened_current, is_staged, kept_revisions, load, _load_for,
    _norm_compare_val, _now, open_reading, _read_verified, record_hash, RecordChanged, _staging_from_verified, staging_path, take_author,
    UNREADABLE_STAGING, unseen_checks, verified_path, _wrote,
)
from diagnoser.review_counts import (  # noqa: F401
    _date_refused, _edits, silent_error_counts,
)
from diagnoser.review_pages import (  # noqa: F401
    _boxes_in, CROP_DPI, crop_urls, found_crop_png, _open_checked_pdf, page_png, page_sizes, pages_shown, row_crop_boxes, row_crop_png,
)
from diagnoser.review_form import (  # noqa: F401
    add_line, _add_rows, _added_rows, apply_candidate_date, apply_date_order, _can_add, _each_row_its_own_date, _emptied, _event_adds, _form_values,
    _leaves, _left_out_lines, _lines_added, _medicines_left, _not_checked, _order_fields, _prefilled, said_only_the_order, save_draft,
    _shown_candidate_dates,
)
from diagnoser.review_record import (  # noqa: F401
    verified_record,
)
from diagnoser.review_facts import (  # noqa: F401
    known_fact_decisions, _order_unsure,
)
from diagnoser.review_trust import (  # noqa: F401
    _auto_read_tier_counts, dates_in_doubt, doubts_note, _load_trust_context, not_checked_rows, paper_checked, row_marks,
)
from diagnoser.review_queue import (  # noqa: F401
    progress_counts, queue, queue_items, sample_items, _waiting_items,
)
from diagnoser.review_save import (  # noqa: F401
    _check_pins, _dates_again, decision_rows, dismiss, dismissed_items, DISMISSED_SHOWN, PIN_KINDS, pinned_rows, reopen, restore, verify,
)
from diagnoser.review_rulings import (  # noqa: F401
    allow_again, confirm_row, reject_row, stopped_labs,
)
from diagnoser.review_screen import (  # noqa: F401
    fallback_screen, ruled_out, screen, source_document, source_lines,
)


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


def _project_verified_for_ai(
    rec: dict, profile: str, doc_id: str, drops: dict[str, set[int]], inv_entry, scrubber: Scrubber
) -> dict:
    from diagnoser import query, rowdrop

    clean_rec, withheld = rowdrop.without(rec, drops), measurements.withheld_tables(rec)
    doc_meta = {
        "doc_id": doc_id,
        "profile": profile,
        "status": "verified",
        "root_token": inv_entry.root if inv_entry else None,
        "page_kinds": json.dumps(inv_entry.page_kinds) if inv_entry and inv_entry.page_kinds else None,
    }
    out: dict = {}
    kept = {"ideas": len(clean_rec.get("ideas") or [])}
    if clean_rec.get("authored_by") == ideas.AI:
        kept["notes"] = len(clean_rec.get("notes") or [])
    for col in (*query.READABLE["documents"], "profile"):
        if col == "profile_id":
            continue
        val = doc_meta[col] if col in doc_meta else clean_rec.get(col)
        if val is not None:
            out[col] = query._value(val, scrubber)
    for table in query.DOC_TABLES:
        json_table = "med_mentions" if table == "record_med_mentions" else table
        items = clean_rec.get(json_table) or []
        if not items or table in withheld or kept.get(table):
            continue
        tcols = [c for c in query.READABLE[table] if c not in ("doc_id", "profile_id")]
        projected = []
        for item in items:
            if not isinstance(item, dict):
                continue
            row_src = dict(item)
            if table == "follow_ups" and "status" not in row_src:
                row_src["status"] = "open"
            if table == "record_med_mentions" and clean_rec.get("doc_date") is not None:
                row_src["doc_date"] = clean_rec.get("doc_date")
            row_out = {c: query._value(row_src[c], scrubber) for c in tcols if row_src.get(c) is not None}
            if row_out:
                projected.append(row_out)
        if projected:
            out[table] = projected
    return out | {query.NOT_SHOWN[t]: n for t, n in kept.items() if n}


def ai_preview(data_root: Path, cache_db: Path, profile: str, doc_id: str) -> dict:
    """Return the exact AI-visible JSON projection and hidden-field summary for a verified document."""
    from diagnoser import agent_scrub, query, rowdrop, trends

    if not (re.fullmatch(PROFILE, profile or "") and re.fullmatch(DOC_ID, doc_id or "")):
        raise FileNotFoundError(f"verified document {doc_id} not found")
    vpath = verified_path(data_root, profile, doc_id)
    if not vpath.is_file():
        raise FileNotFoundError(f"verified document {doc_id} not found")
    rec = _read_verified(vpath, doc_id)
    scrubber = agent_scrub.for_agents(data_root)
    drops = rowdrop.dropped(data_root, profile, doc_id)
    inv_entry = Inventory.load_or_empty(data_root / "private" / "inventory.json").entries.get(doc_id)

    doc: dict | None = None
    from_cache = False
    cache_stale = False
    if cache_db.exists():
        try:
            conn = trends.open_cache(cache_db)
            if conn is not None:
                conn.row_factory = None
                try:
                    row = conn.execute(
                        "SELECT d.profile_id, d.status, d.revision FROM documents d JOIN profiles p USING (profile_id) "
                        "WHERE d.doc_id = ? AND p.token = ?",
                        (doc_id, profile),
                    ).fetchone()
                    if row is not None and row[1] == "verified" and row[2] == rec.get("revision", 1):
                        cached_drops = rowdrop.from_cache(conn, {doc_id: rec}).get((row[0], doc_id), {})
                        if cached_drops == drops:
                            doc = query.document(cache_db, doc_id, scrubber)
                            from_cache = True
                        else:
                            cache_stale = True
                    else:
                        cache_stale = True
                finally:
                    conn.close()
        except (sqlite3.DatabaseError, UserError):
            doc = None
            cache_stale = True

    if doc is None:
        doc = _project_verified_for_ai(rec, profile, doc_id, drops, inv_entry, scrubber)

    json_text = query.dump_document(doc)
    dropped_count = sum(len(s) for s in drops.values())
    hidden_fields = [
        {
            "name": "facility",
            "label": "Facility",
            "present": bool(rec.get("facility")),
            "detail": "Present on record, hidden from AI" if rec.get("facility") else "Not present on record",
        },
        {
            "name": "clinician",
            "label": "Clinician",
            "present": bool(rec.get("clinician")),
            "detail": "Present on record, hidden from AI" if rec.get("clinician") else "Not present on record",
        },
        {
            "name": "sha256",
            "label": "File hash (sha256)",
            "present": bool(inv_entry and inv_entry.sha256),
            "detail": "Stored in inventory/cache, hidden from AI" if (inv_entry and inv_entry.sha256) else "Not present",
        },
        {
            "name": "raw_path",
            "label": "Raw file path & filename",
            "present": bool(inv_entry and inv_entry.path),
            "detail": "Kept only in private inventory, never sent to AI" if (inv_entry and inv_entry.path) else "Not present",
        },
        {
            "name": "dropped_rows",
            "label": "Dropped rows",
            "present": dropped_count > 0,
            "detail": f"{dropped_count} row(s) excluded from AI view" if dropped_count else "0 dropped rows",
        },
        {
            "name": "follow_up_reason",
            "label": "Follow-up closure reasons",
            "present": any(isinstance(f, dict) and f.get("reason") for f in rec.get("follow_ups", [])),
            "detail": "Excluded from AI-readable follow_ups columns",
        },
    ]
    if n := doc.get(query.NOT_SHOWN["ideas"]):
        hidden_fields.append({"name": "ideas", "label": OTHER_TABLES["ideas"][1], "present": True,
                              "detail": f"{n} kept from AI, which sees only how many: nobody has established them"})
    if n := doc.get(query.NOT_SHOWN["notes"]):
        hidden_fields.append({"name": "notes", "label": "The text", "present": True,
                              "detail": "Kept from AI: an AI wrote it, so its guesses and the facts aren't told apart there"})
    held = measurements.withheld_tables(rec)
    for table in (t for t in measurements.WITHHELD_TABLES if t in held):
        said = "a pregnancy scan's" if table == "measurements" else "asked or taken around a pregnancy"
        hidden_fields.append({
            "name": table, "label": OTHER_TABLES[table][1], "present": True,
            "detail": f"Kept from AI, all of this document's: they read as {said}, and their date would date the pregnancy",
        })
    return {
        "profile": profile,
        "doc_id": doc_id,
        "doc": doc,
        "json_text": json_text,
        "checked": paper_checked(rec),
        "doc_date": rec.get("doc_date"),
        "doc_type": rec.get("doc_type"),
        "from_cache": from_cache,
        "cache_stale": cache_stale,
        "reopened": is_reopened_current(data_root, profile, doc_id),
        "redacted_count": json_text.count(MASK),
        "hidden_fields": hidden_fields,
    }


