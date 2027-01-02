"""What the Review page shows for one paper: its rows, checks and source lines, and the plain page when it can't be drawn.

**The review screen as a whole** (PLAN §6 M1 review, §8 risk 1), where the owner verifies staged documents. Its parts are
the `review_*.py` modules, each named for what it holds.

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

import hashlib
import json
import re
from pathlib import Path

from diagnoser import date_order, doclines, ideas, markdown_view, medicine_lines, typed_over
from diagnoser.dates import day_words, normalize_valid_compact_date, resolve_date_form
from diagnoser.errors import UserError
from diagnoser.pages import LINE_KINDS, TABULAR, TEXT
from diagnoser.place import place
from diagnoser.records import AUTHORED_KINDS, HAPPENED
from diagnoser.review_counts import _date_refused
from diagnoser.review_facts import known_fact_decisions, _order_unsure
from diagnoser.review_files import _author, _author_checks, _draft, _drawn_from, load, _load_for, open_reading, _read_verified, verified_path
from diagnoser.review_form import (
    _add_rows, _can_add, _each_row_its_own_date, _event_adds, _form_values, _left_out_lines, _medicines_left, _prefilled, _shown_candidate_dates,
)
from diagnoser.review_pages import CROP_DPI, page_sizes, row_crop_boxes
from diagnoser.review_queue import progress_counts, _waiting_items
from diagnoser.review_save import _whose
from diagnoser.review_words import (
    _ANY_PARTIAL, CHECK_LABELS, CHOICES, _CONTEXT_CODES, CONTEXT_LABELS, _DATED, _DAY_FIELDS, DIAGNOSED, DOC_CHECK_LABELS, DOC_FIELDS,
    _DOC_TYPE_CODES, DOC_TYPES, _fact_key, FIELD_LABELS, FOLDED, KIND_LABELS, LAB_FIELDS, labels, LONG_FIELDS, _ORDER_KEYS, OTHER_TABLES,
    REOPENED, SAID, SAID_LABELS, SETTING_LABELS, STATUS_LABELS,
)
from diagnoser.scrub import MASK


def _second_words(staging: dict) -> tuple[dict[tuple, str], list[str]]:
    """What a second model read otherwise (`trust.second_checks`), in words: by (table, row, check kind) for the rows of
    the record, and a list of what stands on none of them. Shown for comparison only: nothing fills it in."""
    from diagnoser import trust

    def words(table: str, row: dict) -> str:
        name = "analyte_raw" if table == "lab_results" else "name"
        lead = " ".join(str(row[f]) for f in (name, "value_raw", "unit_raw") if row.get(f)) or "a row with a name or ID in it, not shown"
        more = ("ref_text", "flag", "specimen", "section", "site", "method", "kind", "setting", "position", _DATED[table])
        return ", ".join([lead, *(f"{FIELD_LABELS[f].lower()} {day_words(row[f]) if f == _DATED[table] else row[f]}" for f in more if row.get(f))])

    on_rows: dict[tuple, str] = {}
    notes: list[str] = []
    for c in staging.get("checks") or []:
        if not isinstance(c, dict) or not str(c.get("kind")).startswith("second_model_"):
            continue
        second, table = c.get("second") if isinstance(c.get("second"), dict) else {}, c.get("table")
        read = "; ".join(words(table, r) for r in second.get(table) or [] if isinstance(r, dict)) if table in FOLDED else ""
        if c["kind"] == trust.SECOND_ALSO:
            notes.append(f"a result that isn't below, on page {c.get('page')}: {read or 'one with a name or ID in it, not shown'}")
        elif c["kind"] == trust.SECOND_DOCUMENT:
            if "facility" in second:
                notes.append(f"the laboratory as {second['facility']}" if second["facility"] else "no laboratory")
            if "doc_date" in second:
                notes.append(f"the document's date as {day_words(second['doc_date'])}")
            if "doc_type" in second:
                notes.append(f"the kind of document as {dict(DOC_TYPES).get(second['doc_type'], second['doc_type'] or 'unknown')}")
            if not second:
                notes.append("the laboratory, the date or the kind of document differently")
        elif read:
            on_rows[table, c.get("index"), c["kind"]] = f": {read}"
    return on_rows, notes


def source_lines(cfg, doc_id: str, expected_sha256: str | None = None) -> tuple[list[str] | None, str | None]:
    """A text document's numbered lines, read per request after the hash check; else (None, reason)."""
    got, reason, _ = source_document(cfg, doc_id, expected_sha256)
    return (got.lines if got is not None else None), reason


def source_document(cfg, doc_id: str, expected_sha256: str | None = None):
    """(the converted document, None, its format), or (None, why its lines can't be shown, None)."""
    from diagnoser import textdoc
    from diagnoser.extract import locate
    from diagnoser.inventory import Inventory, sha256_file

    entry = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id)
    base = cfg.raw_roots.get(entry.root) if entry else None
    path = locate(base, entry.path) if base else None
    if path is None or entry.kind != TEXT:
        return None, "The source file isn't where the inventory saw it, so its lines can't be shown.", None
    want = expected_sha256 or entry.sha256
    if (want != entry.sha256 or sha256_file(path) != entry.file_sha256) if entry.part else sha256_file(path) != want:
        return None, "The source file changed since the inventory saw it, so its lines aren't shown.", None
    try:
        return textdoc.read_entry(path, entry), None, entry.format
    except (OSError, ValueError, UserError):
        return None, "The source file couldn't be read, so its lines can't be shown.", None


def _has_verified_mapping(root: Path, profile: str, mapping: str | None, version: str | None) -> bool:
    if not mapping or not version:
        return False
    vdir = root / "verified" / profile
    if not vdir.is_dir():
        return False
    for p in vdir.glob("*.json"):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("mapping") == mapping and rec.get("extractor_version") == version:
            return True
    return False


def _tabular_labs(root: Path, profile: str, doc_id: str, staging: dict, labs: list[dict]) -> tuple[bool, list[dict]]:
    """Full table for first/checked/reopened tabular docs, else deterministic 10-row hash sample."""
    rec = staging["record"]
    is_full = (
        staging.get("status") == REOPENED
        or bool(staging.get("checks"))
        or staging.get("encoding") == "cp1252"
        or not _has_verified_mapping(root, profile, rec.get("mapping"), rec.get("extractor_version"))
    )
    if is_full or len(labs) <= 10:
        return is_full, labs
    picked = sorted(
        labs,
        key=lambda r: hashlib.sha256(f"{doc_id}:{r['i']}:{r['values'].get('analyte_raw', '')}".encode("utf-8")).hexdigest(),
    )[:10]
    picked.sort(key=lambda r: r["i"])
    return False, picked


def _count_redacted_in_record(record: dict) -> int:
    count = 0
    for key in ("facility", "clinician"):
        val = record.get(key)
        if isinstance(val, str):
            count += val.count(MASK)
    for table in ("lab_results", *OTHER_TABLES):
        for item in record.get(table, []) or []:
            if isinstance(item, dict):
                for val in item.values():
                    if isinstance(val, str):
                        count += val.count(MASK)
    return count


def screen(root: Path, profile: str, doc_id: str, typed: dict[str, str] | None = None, cfg=None) -> dict:
    """What the screen shows: document fields, one row per lab result with its checks, the queue position.

    `typed` is a submitted form that couldn't be saved; its values are shown in place of the saved draft's."""
    from diagnoser import date_settle

    staging = load(root, profile, doc_id) if typed is None else _load_for(root, profile, doc_id, typed)
    drawn_from = _drawn_from(staging)
    draft = _draft(staging) if typed is None else _form_values(typed, staging["record"])
    auto_read = bool(cfg is not None and cfg.auto_read_digital_labs)
    waiting = _waiting_items(root, auto_read=auto_read)
    here_waiting = next((data for p, d, data in waiting if (p, d) == (profile, doc_id)), {})
    doubt = here_waiting.get("_date_doubt")
    if doubt:
        staging = date_order.in_doubt(staging, doubt)
    staging, said_order = date_order.reread(staging, draft.get("date_order")), draft.get("date_order_said") == "on"
    rec = _prefilled(staging)
    gone: dict[str, set[int]] = {}
    reopened = staging.get("status") == REOPENED
    if reopened:  # rows dropped on the Rows page are in the verified record, marked here
        from diagnoser import rowdrop

        gone = rowdrop.dropped(root, profile, doc_id)
    known_conds, known_allergies = ({}, {}) if reopened else known_fact_decisions(root, profile, exclude_doc=doc_id)
    author = _author(root, doc_id, staging)
    checks: dict[tuple[str, int], list[str]] = {}
    seconds, second_notes = _second_words(staging)
    beside = {(b.get("table"), b.get("index")): medicine_lines.says_no_near(b) for b in staging.get("allergy_lines") or [] if isinstance(b, dict)}
    for c in [*staging.get("checks", []), *_author_checks(staging, draft.get("authored_by", author))]:
        try:
            checks.setdefault((str(c.get("table")), int(c["index"])), []).append(c["kind"])
        except (KeyError, TypeError, ValueError):
            continue

    reads = {(r.get("table"), r.get("i"), r.get("field")): r for r in staging.get("date_reads") or [] if isinstance(r, dict)}

    def date_read(table: str, i: int | None, field: str, shown: str) -> str | None:
        """The printed text a shown date was read from; none once the owner has changed the date."""
        r = reads.get((table, i, field))
        return str(r["printed"]) if r and r.get("iso") == shown else None

    def rows(table: str, prefix: str, fields: tuple[str, ...]) -> list[dict]:
        out = []
        for i, item in enumerate(rec.get(table, [])):
            values = {}
            for f in fields:
                raw_val = draft.get(f"{prefix}-{i}-{f}", "" if item.get(f) is None else str(item[f]))
                if f == _DAY_FIELDS.get(table):
                    raw_val = normalize_valid_compact_date(raw_val) or ""
                values[f] = raw_val
            kinds = sorted(set(checks.get((table, i), [])))
            remembered_fact = None
            said = None
            if table == "conditions":
                prior = known_conds.get(_fact_key(values.get("label"))) if not reopened else None
                if prior is not None and any(k in (ideas.WHO_DIAGNOSED, ideas.CONDITION_DOUBT) for k in kinds):
                    kinds = [k for k in kinds if k not in (ideas.WHO_DIAGNOSED, ideas.CONDITION_DOUBT)]
                    said = {"value": draft.get(f"{prefix}-{i}-{SAID}") or prior, "waiting": False}
                    remembered_fact = dict(SAID_LABELS)[prior]
                else:
                    said = _offered(kinds, draft.get(f"{prefix}-{i}-{SAID}", ""))
            elif table == "allergies" and not reopened and ideas.ALLERGY_DOUBT in kinds:
                prior = known_allergies.get(_fact_key(values.get("substance")))
                if prior is not None:
                    kinds = [k for k in kinds if k != ideas.ALLERGY_DOUBT]
                    if f"{prefix}-{i}-certainty" not in draft:
                        values["certainty"] = prior
                    remembered_fact = "Not confirmed" if prior == ideas.SUSPECTED else "Stated"
            if table in _DAY_FIELDS and _date_refused(table, values.get(_DAY_FIELDS[table])):  # of the value shown: gone once fixed
                kinds.append("event_date_unread" if table in HAPPENED else "date_unread")
            printed = next((p for f in _DAY_FIELDS.values() if f in values and (p := date_read(table, i, f, values[f]))), None)
            out.append({
                "only_date": kinds in (["date_unread"], ["event_date_unread"]),
                "i": i, "page": item.get("page"), "place": place(item), "values": values, "drop": draft.get(f"{prefix}-{i}-drop") == "on",
                "checks": [(beside.get((table, i)) if k == medicine_lines.NO_NEAR else None) or CHECK_LABELS.get(k, k.replace("_", " ")) + seconds.get((table, i, k), "") for k in kinds],
                "said": said,
                "remembered_fact": remembered_fact,
                "page_dropped": i in gone.get(table, set()),
                "date_read": printed, "date_how": date_order.how(staging, printed, said_order),
            })
            if table in FOLDED:
                out[-1]["line"] = _line(table, out[-1])
        return out

    labs = rows("lab_results", "lab", LAB_FIELDS)
    for lab, staged in zip(labs, staging["record"].get("lab_results", []), strict=False):
        offered = rec["lab_results"][lab["i"]].get("collected_at")
        lab["date_from_doc"] = bool(offered) and not staged.get("collected_at") and lab["values"]["collected_at"] == offered
    others = [
        {"table": t, "prefix": prefix, "heading": heading, "fields": fields, "labels": labels(t), "rows": rows(t, prefix, fields)}
        for t, (prefix, heading, fields) in OTHER_TABLES.items() if rec.get(t)
    ]
    for group in others:
        if field := _DATED.get(group["table"]):
            for row, staged in zip(group["rows"], staging["record"][group["table"]], strict=False):
                offered = rec[group["table"]][row["i"]].get(field)
                row["date_from_doc"] = bool(offered) and not staged.get(field) and row["values"][field] == offered
    reading = open_reading(staging)
    from diagnoser import long_texts, note_reading
    from diagnoser.inventory import Inventory

    q = [(p, d) for p, d, _data in waiting]
    here = q.index((profile, doc_id)) if (profile, doc_id) in q else -1
    tabular_full = False
    if rec.get("source_kind") == TABULAR:
        tabular_full, labs = _tabular_labs(root, profile, doc_id, staging, labs)
    source, source_issue, source_format = (None, None, None)
    if rec.get("source_kind") == TEXT:
        source, source_issue, source_format = source_document(cfg, doc_id, staging.get("sha256")) if cfg is not None else (
            None, "The source file isn't available here, so its lines can't be shown.", None)
    text_lines = source.lines if source is not None else None
    converted = source_format in doclines.VERSIONS  # its lines are ours, not Markdown: shown as numbered lines only
    rendered_markdown = markdown_view.render_markdown(text_lines) if text_lines is not None and not converted else None
    text_redacted = sum(line.count(MASK) for line in text_lines) if text_lines else 0
    redacted_count = max(_count_redacted_in_record(staging["record"]), text_redacted)
    read = rec | {"authored_by": author}
    doc_vals = {f: draft.get(f, str(read.get(f) or "")) for f in DOC_FIELDS}
    doc_vals["doc_date"] = normalize_valid_compact_date(doc_vals["doc_date"]) or ""
    doc_date_read = date_read("record", None, "doc_date", doc_vals["doc_date"])
    page_images = rec.get("source_kind") not in ("fhir", *LINE_KINDS)
    flagged_specs: list[tuple[str, int, int, dict]] = []
    if page_images and cfg is not None:
        for lab in labs:
            if lab["checks"] and isinstance(lab.get("page"), int) and lab["page"] >= 1:
                flagged_specs.append(("lab_results", lab["i"], lab["page"], rec.get("lab_results", [])[lab["i"]]))
        for group in others:
            for row in group["rows"]:
                if row["checks"] and isinstance(row.get("page"), int) and row["page"] >= 1:
                    flagged_specs.append((group["table"], row["i"], row["page"], rec.get(group["table"], [])[row["i"]]))
    crops = row_crop_boxes(cfg, doc_id, flagged_specs) if flagged_specs else {}
    for table, shown in (("lab_results", labs), *((g["table"], g["rows"]) for g in others)):
        for row in shown:
            box = crops.get((table, row["i"]))
            row["crop_url"] = f"/review/{profile}/{doc_id}/crop/{table}/{row['i']}.png" if box else None
            row["crop_size"] = (round((box[2] - box[0]) * CROP_DPI / 72), round((box[3] - box[1]) * CROP_DPI / 72)) if box else None
    flagged_count = sum(1 for lab in labs if lab["checks"]) + sum(1 for g in others for r in g["rows"] if r["checks"])
    total_rows = len(labs) + sum(len(g["rows"]) for g in others)
    order_unsure = _order_unsure(staging, doubt, said_order)
    # A correction shows every row: the person came to look at the document again. So does a document whose date order is
    # unsure: every row's date is in doubt then, and a row left folded would count with it.
    folded = {} if reopened or order_unsure or not flagged_count or rec.get("source_kind") == TABULAR else {
        t: {"rows": ",".join(quiet), "count": len(quiet), "checked": draft.get(f"checked-{t}") == "on"}
        for t, shown in (("lab_results", labs), *((g["table"], g["rows"]) for g in others))
        if t in FOLDED and (quiet := [str(r["i"]) for r in shown if not r["checks"]])
    }
    return {
        "profile": profile, "doc_id": doc_id, "drawn_from": drawn_from,
        "doc": doc_vals, "doc_date_read": doc_date_read, "doc_date_how": date_order.how(staging, doc_date_read, said_order),
        "doc_date_check": CHECK_LABELS["date_unread"] if _date_refused("record", doc_vals["doc_date"]) else None,
        "doc_types": DOC_TYPES, "doc_type_codes": _DOC_TYPE_CODES,
        "context_labels": CONTEXT_LABELS, "context_codes": _CONTEXT_CODES, "kind_labels": KIND_LABELS,
        "status_labels": STATUS_LABELS, "setting_labels": SETTING_LABELS, "choices": CHOICES, "said_labels": SAID_LABELS,
        "rules_out": ideas.RULES_OUT,
        "lab_adds": _add_rows(draft, "lab_results") if _can_add(rec) else None,
        "adds": _add_rows(draft) if _can_add(rec) else None, "event_adds": _event_adds(draft) if _can_add(rec) else [],
        "source_kind": rec.get("source_kind"), "quality": rec.get("quality"),
        "has_author": rec.get("source_kind") in AUTHORED_KINDS,
        "was_sent": rec.get("source_kind") in AUTHORED_KINDS and not ideas.local_note(rec),
        "pages": rec.get("pages") or 1, "lines": rec.get("lines") or 0,
        "tabular_full": tabular_full, "mapping": rec.get("mapping"),
        # A FHIR export has no pages to render; a text document shows numbered lines.
        "page_images": page_images,
        "page_sizes": page_sizes(cfg, doc_id) if page_images else {},
        "text_lines": text_lines, "rendered_markdown": rendered_markdown, "source_issue": source_issue,
        "converted": {"what": "Word file" if source_format == "docx" else "web page",
                      "left_out": doclines.left_out_words(source.left_out)} if converted else None,
        "redacted_count": redacted_count,
        "uncited_lines": staging.get("uncited_lines") or [],
        "unread_lines": (unread_lines := _left_out_lines(staging, draft)),
        "unread_medicines": _medicines_left(staging), "unchecked_medicine_pages": staging.get("unchecked_medicine_pages") or [],
        # The count alone, where no line of the page is quoted: on a scan, and for a report read before lines were kept.
        "unread_rows": [u for u in staging.get("unread_rows") or [] if u.get("page") not in {x["page"] for x in unread_lines}],
        "doc_checks": ([here_waiting["_date_doubt_said"]] if doubt else []) + ([w] if (w := date_settle.waits(staging)) else [])
        + [DOC_CHECK_LABELS[k] for k in DOC_CHECK_LABELS if any(c.get("kind") == k for c in staging.get("checks") or [])
           and not (k == "multiple_candidate_dates" and _each_row_its_own_date(staging["record"], draft))],
        "whose": _whose(root, profile, staging, draft),
        "typed_over": typed_over.questions(staging, draft, cfg=cfg, doc_id=doc_id, reopened=reopened),
        "second_notes": second_notes,
        "candidate_dates": _shown_candidate_dates(staging, labs, others, draft),
        "date_order": date_order.shown(staging, said_order),
        "encoding": staging.get("encoding"),
        "labs": labs,
        "first_check": next((lab["i"] for lab in labs if lab["checks"]), None),
        "flagged": flagged_count,
        "total_rows": total_rows,
        "folded": folded,
        "folded_total": sum(f["count"] for f in folded.values()),
        "focused_review": bool(folded),
        "focus": _focus(labs, others),
        "others": others, "field_labels": FIELD_LABELS, "long_fields": LONG_FIELDS,
        "has_draft": bool(draft) and typed is None,
        "reopened": staging.get("reopened") if staging.get("status") == REOPENED else None,
        "reading": reading and {
            "at": reading.get("at") or "", "carried": reading.get("carried") or 0, "doc_date": (reading.get("saw") or {}).get("doc_date"),
            "doc_type": dict(DOC_TYPES).get((reading.get("saw") or {}).get("doc_type"), (reading.get("saw") or {}).get("doc_type")),
        },
        "read_results": note_reading.held(root, profile, doc_id) is not None,
        "place": long_texts.where(Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(doc_id)),
        "position": here + 1, "total": len(q),
        "next": q[here + 1] if 0 <= here < len(q) - 1 else None,
        "progress": progress_counts(root, auto_read=auto_read),
    }


def fallback_screen(profile: str, doc_id: str, form: dict[str, str]) -> dict:
    """Reconstruct a review screen model from submitted form values alone when the staging file can't be read."""
    def _indices(prefix: str) -> list[int]:
        found = set()
        pat = re.compile(rf"^{re.escape(prefix)}-(\d+)-")
        for k in form:
            m = pat.match(k)
            if m:
                found.add(int(m.group(1)))
        return sorted(found)

    labs = [
        {
            "i": i, "page": None, "place": "",
            "values": {f: form.get(f"lab-{i}-{f}", "") for f in LAB_FIELDS},
            "drop": form.get(f"lab-{i}-drop") == "on",
            "checks": [], "page_dropped": False, "date_from_doc": False,
        }
        for i in _indices("lab")
    ]
    others = []
    for table, (prefix, heading, fields) in OTHER_TABLES.items():
        idxs = _indices(prefix)
        if not idxs:
            continue
        others.append({
            "table": table, "prefix": prefix, "heading": heading, "fields": fields, "labels": labels(table),
            "rows": [
                {
                    "i": i, "page": None, "place": "",
                    "values": {
                        f: (
                            resolve_date_form(form, f"{prefix}-{i}-{f}")
                            if f in _ANY_PARTIAL.get(table, ())
                            and (f"{prefix}-{i}-{f}" in form or f"{prefix}-{i}-{f}_partial" in form)
                            else form.get(f"{prefix}-{i}-{f}", "")
                        )
                        for f in fields
                    },
                    "drop": form.get(f"{prefix}-{i}-drop") == "on",
                    "said": {"value": form[f"{prefix}-{i}-{SAID}"], "waiting": False} if f"{prefix}-{i}-{SAID}" in form else None,
                    "checks": [], "page_dropped": False,
                }
                for i in idxs
            ],
        })
    return {
        "profile": profile, "doc_id": doc_id, "drawn_from": form.get("drawn_from", ""),
        "doc": {f: form.get(f, "") for f in DOC_FIELDS},
        "doc_types": DOC_TYPES, "doc_type_codes": _DOC_TYPE_CODES,
        "context_labels": CONTEXT_LABELS, "context_codes": _CONTEXT_CODES, "kind_labels": KIND_LABELS,
        "status_labels": STATUS_LABELS, "setting_labels": SETTING_LABELS, "choices": CHOICES, "said_labels": SAID_LABELS,
        "rules_out": ideas.RULES_OUT,
        "lab_adds": _add_rows(form, "lab_results"),
        "adds": _add_rows(form), "event_adds": _event_adds(form),
        "source_kind": "digital", "quality": None, "has_author": True, "was_sent": False,
        "pages": 1, "lines": 0, "tabular_full": False, "mapping": None,
        "page_images": False, "text_lines": None, "rendered_markdown": None, "source_issue": None,
        "redacted_count": 0,
        "uncited_lines": [], "unread_lines": [], "unread_medicines": [], "unchecked_medicine_pages": [], "unread_rows": [], "doc_checks": [], "whose": None, "typed_over": [],
        "candidate_dates": [], "encoding": None,
        "labs": labs, "first_check": None, "flagged": 0, "total_rows": len(labs) + sum(len(g["rows"]) for g in others),
        "folded": {}, "folded_total": 0, "focused_review": False, "focus": None,
        # Posted again as they came, so a row nobody checked doesn't become checked on the way through this page.
        "kept_fields": [(k, form[k]) for t in FOLDED for k in (f"folded-{t}", f"checked-{t}") if k in form]
        + [(k, form[k]) for k in _ORDER_KEYS if k in form],
        "others": others, "field_labels": FIELD_LABELS, "long_fields": LONG_FIELDS,
        "has_draft": False, "reopened": None, "position": 0, "total": 0, "next": None,
        "progress": {"verified": 0, "waiting": 0, "total": 0, "skipped": 0},
    }


def _line(table: str, row: dict) -> dict | None:
    """What one line says of a result that needs no boxes yet, or None when the row is drawn with its boxes.

    Verify counts the row as checked, so the line says everything its boxes hold: that no unit, range, flag or date was
    read, and every other filled field by name. A row with a warning, a dropped one, and one without a name
    or a value keep their boxes."""
    values = row["values"]
    name = values["analyte_raw" if table == "lab_results" else "name"]
    if row["checks"] or row["drop"] or row["page_dropped"] or not (name and values["value_raw"]):
        return None
    day = values[_DATED[table]]
    words = {"kind": dict(KIND_LABELS), "setting": dict(SETTING_LABELS)}  # as the boxes say them
    shown_apart = ("analyte_raw", "name", "value_raw", "unit_raw", "ref_text", "flag", _DATED[table])
    return {"name": name, "value": values["value_raw"], "unit": values["unit_raw"], "range": values["ref_text"], "flag": values["flag"],
            "day": day_words(day) if day else "",
            "more": [(labels(table).get(f, f), words.get(f, {}).get(v, v)) for f, v in values.items() if v and f not in shown_apart]}


def _offered(kinds: list[str], picked: str) -> dict | None:
    """The choice a condition offers of who diagnosed it: None when nothing asks, `waiting` when verify waits for it."""
    waiting = ideas.WHO_DIAGNOSED in kinds
    if not (waiting or ideas.CONDITION_DOUBT in kinds or picked):
        return None
    return {"value": picked or ("" if waiting else DIAGNOSED), "waiting": waiting}


def _focus(labs: list[dict], others: list[dict]) -> str | None:
    """The form field that gets the cursor: the first checked row's value in any table, in screen order, or its date
    when that is all there is to look at."""
    for lab in labs:
        if lab["checks"]:
            return f"lab-{lab['i']}-{'collected_at' if lab.get('only_date') else 'value_raw'}"
    for g in others:
        for r in g["rows"]:
            if r["checks"]:
                if (r.get("said") or {}).get("waiting"):
                    return f"{g['prefix']}-{r['i']}-{SAID}"
                return f"{g['prefix']}-{r['i']}-{_DAY_FIELDS[g['table']] if r.get('only_date') else g['fields'][0]}"
    return None


def ruled_out(root: Path, profile: str, doc_id: str) -> bool:
    """Whether a verified document has an idea its Rows page offers for the Ruled out list."""
    rec = _read_verified(verified_path(root, profile, doc_id), doc_id)
    return any(i.get("ruled_out_by") in ideas.RULES_OUT for i in rec.get("ideas") or [])
