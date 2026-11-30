"""The review screen's logic (PLAN §6 M1 review, §8 risk 1): the owner verifies staged documents.

One staged document per screen, with its page images beside its fields. The
page works without scripts (the CSP allows none), so it is keyboard-driven by
the browser's own means: Tab between fields, `accesskey` on the buttons.

- **The queue:** every `staging/<profile>/<doc_id>.json` holding a `record`
  and not yet verified, by profile then doc_id.
- **Resumable:** "Save draft" keeps the typed values in the staging file under
  `review.draft`, so a review left halfway opens where it stopped, on either
  machine.
- **Every field:** lab results, conditions, allergies, imaging studies,
  notes, follow-ups and the medications named each get a row of editable fields with a Drop box,
  so every field is confirmed against the image (PLAN §6 M1.3). Columns the
  owner doesn't type (`page`, a follow-up's status, a later RxCUI) are kept.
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
  appends `document_revised`.

Page images are rendered from the raw file into memory for each request and
never written anywhere.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path

from diagnoser.checks import comparator, is_number, parse_range, to_number
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, PROFILE
from diagnoser.paths import atomic_write_text
from diagnoser.records import check_document
from diagnoser.scrub import Scrubber

LAB_FIELDS = ("analyte_raw", "value_raw", "unit_raw", "ref_text", "flag", "collected_at")
DOC_FIELDS = ("doc_type", "doc_date")
# table -> (form prefix, heading, the fields the owner confirms). A form key is `<prefix>-<row>-<field>`.
OTHER_TABLES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "conditions": ("cond", "Conditions", ("label", "icd10", "status", "onset")),
    "allergies": ("allergy", "Allergies", ("substance", "reaction", "severity", "basis")),
    "imaging_studies": ("img", "Imaging studies", ("modality", "region", "impression", "incidental")),
    "notes": ("note", "Notes", ("section", "text")),
    "follow_ups": ("fu", "Follow-ups", ("text", "due_by")),
    "med_mentions": ("med", "Medications named", ("name_raw", "dose_raw", "sig_raw", "context")),
}
FIELD_LABELS = {
    "label": "Condition", "icd10": "ICD-10", "status": "Status", "onset": "Onset", "substance": "Substance",
    "reaction": "Reaction", "severity": "Severity", "basis": "Basis", "modality": "Modality",
    "region": "Region", "impression": "Impression", "incidental": "Incidental finding", "section": "Section",
    "text": "Text", "due_by": "Due by",
    "name_raw": "Medication", "dose_raw": "Dose", "sig_raw": "How taken", "context": "Where named",
}
LONG_FIELDS = frozenset({"impression", "incidental", "text"})
_REQUIRED = {"conditions": "label", "allergies": "substance", "notes": "text", "follow_ups": "text", "med_mentions": "name_raw"}
_CONTEXTS = ("med_list", "started", "stopped", "prescribed", "allergy")
_BASIS = ("test", "clinician", "self")
PAGE_DPI = 110
REOPENED = "reopened"
_META = ("revision", "machine", "verified_at")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

CHECK_LABELS = {
    "page_has_no_words": "nothing could be read on this page to check against",
    "test_name_not_on_page": "the test name isn't on the page",
    "value_is_ref_bound": "the value is a reference-range bound, not the result",
    "value_from_other_row": "the value sits on another test's row",
    "value_not_on_row": "the value isn't on this test's row",
    "engines_disagree": "the local OCR reads a different value on this row",
    "passes_disagree": "the second reading of this poor page differs",
    "flag_disagrees": "the printed flag disagrees with the range",
    "out_of_range": "outside the range with no printed flag",
}


def staging_path(root: Path, profile: str, doc_id: str) -> Path:
    return root / "staging" / profile / f"{doc_id}.json"


def verified_path(root: Path, profile: str, doc_id: str) -> Path:
    return root / "verified" / profile / f"{doc_id}.json"


def queue(root: Path) -> list[tuple[str, str]]:
    """(profile, doc_id) of each staged document still to verify, in order."""
    out = []
    for path in sorted((root / "staging").glob("*/*.json")):
        profile, doc_id = path.parent.name, path.stem
        if not (re.fullmatch(PROFILE, profile) and re.fullmatch(DOC_ID, doc_id)):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if "record" not in data or data.get("status") == "verified":
                continue
        except (OSError, ValueError):
            continue
        if data.get("status") == REOPENED or not verified_path(root, profile, doc_id).exists():
            out.append((profile, doc_id))
    return out


def load(root: Path, profile: str, doc_id: str) -> dict:
    path = staging_path(root, profile, doc_id)
    try:
        staging = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise UserError(f"document {doc_id} isn't staged") from None
    if "record" not in staging:
        raise UserError(f"document {doc_id} isn't staged")
    if staging.get("status") == "verified":
        raise UserError(f"document {doc_id} is already verified")
    return staging


def is_staged(root: Path, profile: str, doc_id: str) -> bool:
    return staging_path(root, profile, doc_id).exists()


def record_hash(record: dict) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _draft(staging: dict) -> dict:
    """The saved draft, if it was made on this reading of the document."""
    review = staging.get("review") or {}
    return review.get("draft", {}) if review.get("record") == record_hash(staging["record"]) else {}


def screen(root: Path, profile: str, doc_id: str) -> dict:
    """What the screen shows: document fields, one row per lab result with its checks, the queue position."""
    staging = load(root, profile, doc_id)
    rec, draft = staging["record"], _draft(staging)
    checks: dict[tuple[str, int], list[str]] = {}
    for c in staging.get("checks", []):
        try:
            checks.setdefault((str(c.get("table")), int(c["index"])), []).append(c["kind"])
        except (KeyError, TypeError, ValueError):
            continue

    def rows(table: str, prefix: str, fields: tuple[str, ...]) -> list[dict]:
        out = []
        for i, item in enumerate(rec.get(table, [])):
            values = {f: draft.get(f"{prefix}-{i}-{f}", "" if item.get(f) is None else str(item[f])) for f in fields}
            kinds = sorted(set(checks.get((table, i), [])))
            out.append({
                "i": i, "page": item.get("page"), "values": values, "drop": draft.get(f"{prefix}-{i}-drop") == "on",
                "checks": [CHECK_LABELS.get(k, k.replace("_", " ")) for k in kinds],
            })
        return out

    labs = rows("lab_results", "lab", LAB_FIELDS)
    others = [
        {"table": t, "prefix": prefix, "heading": heading, "fields": fields, "rows": rows(t, prefix, fields)}
        for t, (prefix, heading, fields) in OTHER_TABLES.items() if rec.get(t)
    ]
    q = queue(root)
    here = q.index((profile, doc_id)) if (profile, doc_id) in q else -1
    return {
        "profile": profile, "doc_id": doc_id,
        "doc": {f: draft.get(f, str(rec.get(f) or "")) for f in DOC_FIELDS},
        "source_kind": rec.get("source_kind"), "quality": rec.get("quality"), "pages": rec.get("pages") or 1,
        "labs": labs,
        "first_check": next((lab["i"] for lab in labs if lab["checks"]), None),
        "flagged": sum(1 for lab in labs if lab["checks"]) + sum(1 for g in others for r in g["rows"] if r["checks"]),
        "focus": _focus(labs, others),
        "others": others, "field_labels": FIELD_LABELS, "long_fields": LONG_FIELDS,
        "has_draft": bool(draft),
        "reopened": staging.get("reopened") if staging.get("status") == REOPENED else None,
        "position": here + 1, "total": len(q),
        "next": q[here + 1] if 0 <= here < len(q) - 1 else None,
    }


def _focus(labs: list[dict], others: list[dict]) -> str | None:
    """The form field that gets the cursor: the first checked row's value in any table, in screen order."""
    for lab in labs:
        if lab["checks"]:
            return f"lab-{lab['i']}-value_raw"
    for g in others:
        for r in g["rows"]:
            if r["checks"]:
                return f"{g['prefix']}-{r['i']}-{g['fields'][0]}"
    return None


def _tables() -> dict[str, tuple[str, tuple[str, ...]]]:
    """Every table on the screen: table -> (form prefix, fields)."""
    return {"lab_results": ("lab", LAB_FIELDS)} | {t: (p, fs) for t, (p, _h, fs) in OTHER_TABLES.items()}


def _form_values(form: dict[str, str], record: dict) -> dict[str, str]:
    keep = {f: form[f] for f in DOC_FIELDS if f in form}
    for table, (prefix, fields) in _tables().items():
        for i in range(len(record.get(table, []))):
            for f in (*fields, "drop"):
                key = f"{prefix}-{i}-{f}"
                if key in form:
                    keep[key] = form[key]
    return keep


def save_draft(root: Path, profile: str, doc_id: str, form: dict[str, str], now: str | None = None) -> None:
    staging = load(root, profile, doc_id)
    staging["review"] = {
        "draft": _form_values(form, staging["record"]),
        "record": record_hash(staging["record"]), "saved_at": now or _now(),
    }
    atomic_write_text(staging_path(root, profile, doc_id), json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")


def _lab_from_form(lab: dict, form: dict[str, str], i: int) -> dict | None:
    if form.get(f"lab-{i}-drop") == "on":
        return None
    out = {k: v for k, v in lab.items() if k not in ("comparator", "value_num", "value_text", "ref_low", "ref_high")}
    for f in LAB_FIELDS:
        if f"lab-{i}-{f}" in form:
            out[f] = form[f"lab-{i}-{f}"].strip()
    value = out.get("value_raw", "")
    if is_number(value):
        out |= {"value_num": to_number(value), "comparator": comparator(value)}
    elif value:
        out["value_text"] = value
    low, high = parse_range(out.get("ref_text"))
    out |= {"ref_low": low, "ref_high": high}
    if not out.get("analyte_raw"):
        raise UserError(f"lab row {i + 1} has no test name; type one or tick Drop")
    if out.get("collected_at") and not _DATE.fullmatch(out["collected_at"]):
        raise UserError(f"lab row {i + 1}: the collection date isn't YYYY-MM-DD")
    return {k: v for k, v in out.items() if v not in (None, "")}


def _item_from_form(table: str, item: dict, form: dict[str, str], i: int) -> dict | None:
    prefix, heading, fields = OTHER_TABLES[table]
    if form.get(f"{prefix}-{i}-drop") == "on":
        return None
    out = dict(item)
    for f in fields:
        key = f"{prefix}-{i}-{f}"
        if key in form:
            out[f] = form[key].strip() if f in LONG_FIELDS else " ".join(form[key].split())
    where = f"{heading.lower()} row {i + 1}"
    need = _REQUIRED.get(table)
    if need and not out.get(need):
        raise UserError(f"{where} has no {FIELD_LABELS[need].lower()}; type one or tick Drop")
    if not any(out.get(f) for f in fields):
        raise UserError(f"{where} is empty; type what the page says or tick Drop")
    if out.get("due_by") and not _DATE.fullmatch(out["due_by"]):
        raise UserError(f"{where}: the due date isn't YYYY-MM-DD")
    if out.get("basis") and out["basis"] not in _BASIS:
        raise UserError(f"{where}: the basis is test, clinician or self")
    if out.get("context") and out["context"] not in _CONTEXTS:
        raise UserError(f"{where}: where named is {', '.join(_CONTEXTS[:-1])} or {_CONTEXTS[-1]}")
    return {k: v for k, v in out.items() if v not in (None, "")}


def verified_record(staging: dict, form: dict[str, str], machine: str, now: str, revision: int = 1) -> dict:
    rec = dict(staging["record"])
    for f in DOC_FIELDS:
        if f in form:
            rec[f] = form[f].strip() or None
    if rec.get("doc_date") and not _DATE.fullmatch(rec["doc_date"]):
        raise UserError("the document date isn't YYYY-MM-DD")
    labs = [_lab_from_form(lab, form, i) for i, lab in enumerate(rec.get("lab_results", []))]
    rec["lab_results"] = [lab for lab in labs if lab is not None]
    for table in OTHER_TABLES:
        items = [_item_from_form(table, item, form, i) for i, item in enumerate(rec.get(table, []))]
        rec[table] = [item for item in items if item is not None]
    rec |= {"revision": revision, "machine": machine, "verified_at": now}
    return {k: v for k, v in rec.items() if v not in (None, "") and v != []}


def verify(root: Path, profile: str, doc_id: str, form: dict[str, str], machine: str, now: str | None = None) -> dict:
    """Write the verified file and the event, then mark the staging file verified (it is kept). Returns the event."""
    now = now or _now()
    staging = load(root, profile, doc_id)
    target = verified_path(root, profile, doc_id)
    reopened = staging.get("status") == REOPENED
    if reopened:
        current = _read_verified(target, doc_id)
        mark = staging.get("reopened")
        from_revision = mark.get("from_revision") if isinstance(mark, dict) else None
        if not isinstance(from_revision, int) or current.get("revision", 1) != from_revision:
            raise UserError(f"document {doc_id} was verified again elsewhere since it was reopened; reopen it again")
        revision = from_revision + 1
    elif target.exists():
        raise UserError(f"document {doc_id} is already verified")
    else:
        revision, current = 1, None
    rec = verified_record(staging, form, machine, now, revision)
    check_document(doc_id, rec)
    scrub = Scrubber.from_identities(root / "private" / "identities.json")
    left = scrub.survivors(json.dumps(rec, ensure_ascii=False))
    if left:
        raise UserError(f"an identifier is in the fields ({', '.join(left)}); remove it, then verify")
    if not reopened and target.exists():
        raise UserError(f"document {doc_id} is already verified")
    target.parent.mkdir(parents=True, exist_ok=True)
    before = target.read_text(encoding="utf-8") if reopened else None
    atomic_write_text(target, json.dumps(rec, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    event = {
        "id": f"ev-{secrets.token_hex(8)}", "ts": now, "kind": "document_revised" if reopened else "document_verified",
        "doc_id": doc_id, "revision": revision, "edits": _edits(staging["record"], rec),
    }
    try:
        append_event(root, profile, machine, event)
    except OSError:
        # No verified file without its event; the staging file is untouched.
        if before is None:
            target.unlink()
        else:
            atomic_write_text(target, before)
        raise
    staging |= {"status": "verified", "verified_at": now}
    staging.pop("review", None)
    staging.pop("reopened", None)
    atomic_write_text(staging_path(root, profile, doc_id), json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    return event


def _read_verified(path: Path, doc_id: str) -> dict:
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise UserError(f"document {doc_id} isn't verified") from None
    if not isinstance(rec, dict):
        raise UserError(f"document {doc_id} isn't verified")
    return rec


def reopen(root: Path, profile: str, doc_id: str, machine: str, now: str | None = None) -> dict:
    """Send a verified document back through the screen for a correction. Returns the event."""
    now = now or _now()
    current = _read_verified(verified_path(root, profile, doc_id), doc_id)
    path = staging_path(root, profile, doc_id)
    try:
        before = path.read_text(encoding="utf-8") if path.exists() else None
        staging = json.loads(before) if before is not None else {}
    except (OSError, ValueError):
        raise UserError(f"document {doc_id}'s staging file can't be read") from None
    if not isinstance(staging, dict):
        raise UserError(f"document {doc_id}'s staging file can't be read")
    if staging.get("status") == REOPENED:
        raise UserError(f"document {doc_id} is already open for a correction")
    revision = current.get("revision", 1)
    if not isinstance(revision, int) or revision < 1:
        raise UserError(f"document {doc_id}'s revision isn't a whole number")
    earlier = staging.get("revisions")
    kept = [r for r in earlier if isinstance(r, dict)] if isinstance(earlier, list) else []
    if not any(r.get("revision", 1) == revision for r in kept):
        kept.append(current)
    staging |= {
        "record": {k: v for k, v in current.items() if k not in _META},
        "status": REOPENED, "reopened": {"from_revision": revision, "at": now, "machine": machine},
        "revisions": sorted(kept, key=lambda r: r.get("revision", 1)), "checks": [],
    }
    staging.pop("review", None)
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


def _edits(before: dict, after: dict) -> int:
    """How many fields the owner changed, plus the rows dropped, in every table: a count, never the values.

    A dropped row shifts the rows after it, so this counts differences, not an exact list of edits.
    """
    n = 0
    for table, (_prefix, fields) in _tables().items():
        a, b = before.get(table, []), after.get(table, [])
        n += abs(len(a) - len(b))
        for x, y in zip(a, b):
            n += sum(1 for f in fields if str(x.get(f) or "") != str(y.get(f) or ""))
    return n


def append_event(root: Path, profile: str, machine: str, event: dict) -> Path:
    day = event["ts"][:10]
    path = root / "events" / profile / day[:7] / f"{machine}-{day}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(event, sort_keys=True, ensure_ascii=False) + "\n")
    return path


def page_png(cfg, doc_id: str, page: int) -> bytes:
    """One page of the raw document as a PNG, rendered in memory; refuses a file that changed since the inventory."""
    import pymupdf

    from diagnoser.extract import locate
    from diagnoser.inventory import Inventory, sha256_file

    entry = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id)
    base = cfg.raw_roots.get(entry.root) if entry else None
    path = locate(base, entry.path) if base else None
    if path is None or sha256_file(path) != entry.sha256:
        raise UserError(f"document {doc_id}'s file isn't where the inventory saw it")
    with pymupdf.open(path, filetype=None if entry.kind == "pdf" else entry.format) as doc:
        if not 1 <= page <= doc.page_count:
            raise UserError(f"document {doc_id} has no page {page}")
        return doc[page - 1].get_pixmap(dpi=PAGE_DPI).tobytes("png")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
