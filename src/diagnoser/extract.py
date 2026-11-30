"""`diagnoser extract`: raw pages into `staging/` (PLAN §6 M1.2 digital PDFs; M1.3 adds scans).

For each inventoried document it extracts:

1. the PDF's text layer and word boxes (PyMuPDF), and each page rendered as
   an image, go to the transcriber in one inline request;
2. the reply is validated against the extraction contract and cached in the
   staging file by file hash, prompt version and model (transcribe.py);
3. the lab rows are checked against the page's own words (checks.py): the
   same-row check (AST and ALT swapped), a reference-range bound read as the
   result, and flags against the ranges;
4. the result is written to `staging/<profile>/<doc_id>.json`: the
   transcripts, a `record` in the verified format (records.py) with its free
   text scrubbed, the medication mentions kept for M2a, and the checks.

Nothing is verified here: the owner verifies on the page (M1 review), which
moves the record to `verified/`. Output is counts only.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from diagnoser.checks import Check, check_flags, check_lab_rows, comparator, is_number, parse_range, to_number
from diagnoser.contract import PROMPT_VERSION, Extraction
from diagnoser.errors import UserError
from diagnoser.inventory import Inventory, profile_of, root_owners, sha256_file
from diagnoser.ocr import Word
from diagnoser.pages import DIGITAL
from diagnoser.paths import atomic_write_text, nfc, rel_key
from diagnoser.scrub import Scrubber
from diagnoser.transcribe import PageInput, Transcriber, TranscribeRequest, transcribe_cached

DIGITAL_DPI = 150  # the page image beside the text layer; the text layer carries the characters


@dataclass
class ExtractReport:
    staged: int = 0
    cached: int = 0
    lab_rows: int = 0
    checks: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)  # reason -> count
    problems: list[str] = field(default_factory=list)  # doc_id: reason, for the log

    def skip(self, doc_id: str, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1
        self.problems.append(f"{doc_id}: {reason}")


def locate(base: Path, rel: str) -> Path | None:
    """The file at an inventory path, matching each part in NFC (names on disk may be NFD)."""
    cur = base
    for part in rel_key(rel).split("/"):
        direct = cur / part
        if direct.exists():
            cur = direct
            continue
        try:
            cur = next(p for p in cur.iterdir() if nfc(p.name) == part)
        except (StopIteration, OSError):
            return None
    return cur if cur.is_file() else None


def page_words(page) -> list[Word]:
    """A PDF page's text-layer words with their boxes, as `ocr.Word`s."""
    return [Word(w[4], 1.0, (w[0], w[1], w[2], w[3])) for w in page.get_text("words")]


def digital_pages(path: Path, page_numbers: list[int]) -> tuple[list[PageInput], dict[int, list[Word]]]:
    import pymupdf

    inputs, words = [], {}
    with pymupdf.open(path) as doc:
        for n in page_numbers:
            page = doc[n - 1]
            png = page.get_pixmap(dpi=DIGITAL_DPI).tobytes("png")
            inputs.append(PageInput(n, png, page.get_text()))
            words[n] = page_words(page)
    return inputs, words


def to_record(ex: Extraction, scrub: Scrubber) -> dict:
    """The extraction in the verified format, with free text scrubbed (PLAN §4.2)."""

    def clean(d: dict) -> dict:
        return {k: v for k, v in d.items() if v not in (None, "")}

    labs = []
    for r in ex.lab_results:
        num = to_number(r.value)
        is_num = is_number(r.value)
        low, high = parse_range(r.ref_range)
        labs.append(clean({
            "page": r.page,
            "collected_at": r.collected_at,
            "specimen": scrub(r.specimen),
            "analyte_raw": r.analyte,
            "comparator": comparator(r.value) if is_num else None,
            "value_raw": r.value,
            "value_num": num if is_num else None,
            "value_text": None if is_num else scrub(r.value),
            "unit_raw": r.unit,
            "ref_low": low,
            "ref_high": high,
            "ref_text": scrub(r.ref_range),
            "flag": r.flag,
        }))
    return clean({
        "doc_type": ex.doc_type,
        "doc_date": ex.doc_date,
        "facility": scrub(ex.facility),  # a known identity here would otherwise refuse the whole document
        "clinician": scrub(ex.clinician),
        "lab_results": labs,
        "conditions": [clean({"page": c.page, "label": scrub(c.label), "icd10": c.icd10, "status": c.status, "onset": c.onset}) for c in ex.conditions],
        "allergies": [clean({"page": a.page, "substance": scrub(a.substance), "reaction": scrub(a.reaction), "severity": a.severity, "basis": "clinician"}) for a in ex.allergies],
        "imaging_studies": [clean({"page": i.page, "modality": i.modality, "region": i.region, "impression": scrub(i.impression), "incidental": scrub(i.incidental)}) for i in ex.imaging_studies],
        "notes": [clean({"page": n.page, "section": n.section, "text": scrub(n.text)}) for n in ex.notes],
        "follow_ups": [clean({"page": f.page, "text": scrub(f.text), "due_by": f.due_by}) for f in ex.follow_ups],
    })


def stage(
    staging_path: Path,
    *,
    doc_id: str,
    profile: str,
    sha256: str,
    source_kind: str,
    pages: int,
    extraction: Extraction,
    checks: list[Check],
    scrub: Scrubber,
    model: str,
    extra: dict | None = None,
) -> None:
    """Write the staging file, keeping its transcripts and review progress."""
    staging = json.loads(staging_path.read_text(encoding="utf-8")) if staging_path.exists() else {}
    record = to_record(extraction, scrub) | {
        "doc_id": doc_id,
        "source_kind": source_kind,
        "pages": pages,
        "extractor_version": f"{PROMPT_VERSION}+{model}",
    }
    staging |= {
        "doc_id": doc_id,
        "profile": profile,
        "sha256": sha256,
        "status": "staged",
        "record": record,
        # Kept for M2a's record_med_mentions; the instructions (sig) are free text, so scrubbed.
        "med_mentions": [
            {k: (scrub(v) if k == "sig_raw" else v) for k, v in m.model_dump(exclude_none=True).items()} for m in extraction.med_mentions
        ],
        "checks": [c.as_dict() for c in checks],
        **(extra or {}),
    }
    left = scrub.survivors(json.dumps({k: v for k, v in staging.items() if k != "transcripts"}, ensure_ascii=False))
    if left:
        raise UserError(f"document {doc_id}: an identifier survived scrubbing ({', '.join(left)}); nothing staged")
    staging_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(staging_path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")


def extract_digital(path: Path, entry, profile: str, root: Path, transcriber: Transcriber, scrub: Scrubber, rep: ExtractReport) -> None:
    pages = [i for i, k in enumerate(entry.page_kinds, 1) if k == DIGITAL]
    inputs, words = digital_pages(path, pages)
    staging_path = root / "staging" / profile / f"{entry.doc_id}.json"
    ex, cached = transcribe_cached(transcriber, TranscribeRequest(entry.sha256, tuple(inputs)), staging_path)
    rows = [r.model_dump() for r in ex.lab_results]
    found = check_lab_rows(rows, words) + check_flags(rows)
    stage(
        staging_path, doc_id=entry.doc_id, profile=profile, sha256=entry.sha256, source_kind=entry.source_kind or "digital",
        pages=entry.pages or len(pages), extraction=ex, checks=found, scrub=scrub, model=transcriber.model,
    )
    rep.staged += 1
    rep.cached += int(cached)
    rep.lab_rows += len(rows)
    for c in found:
        rep.checks[c.kind] = rep.checks.get(c.kind, 0) + 1


def is_staged(root: Path, doc_id: str) -> bool:
    """A staging file holding a record (a transcript cache alone isn't a staged document)."""
    for path in (root / "staging").glob(f"*/{doc_id}.json"):
        try:
            if "record" in json.loads(path.read_text(encoding="utf-8")):
                return True
        except (OSError, ValueError):
            continue
    return False


def run_extract(cfg, transcriber: Transcriber, doc_ids: list[str] | None = None, on_error=None) -> ExtractReport:
    """Extract the given documents (again, if already staged), or every inventoried one not yet staged or verified."""
    root = cfg.data_root
    rep = ExtractReport()
    inv = Inventory.load_or_empty(root / "private" / "inventory.json")
    owners = root_owners(root)
    scrub = Scrubber.from_identities(root / "private" / "identities.json")
    wanted = doc_ids if doc_ids else sorted(inv.entries)
    for doc_id in wanted:
        entry = inv.entries.get(doc_id)
        if entry is None:
            rep.skip(doc_id, "not in the inventory")
            continue
        if any((root / "verified").glob(f"*/{doc_id}.json")):
            rep.skip(doc_id, "already verified")
            continue
        if not doc_ids and is_staged(root, doc_id):
            rep.skip(doc_id, "already staged; name it to extract again")
            continue
        if entry.missing or entry.problem or not entry.is_document:
            rep.skip(doc_id, "not a readable document")
            continue
        if entry.source_kind != "digital":
            rep.skip(doc_id, f"{entry.source_kind or 'unclassified'} pages wait for the scan path")
            continue
        profile = profile_of(entry, owners)
        if profile is None:
            rep.skip(doc_id, "no profile yet; assign it on the page")
            continue
        base = cfg.raw_roots.get(entry.root)
        path = locate(base, entry.path) if base else None
        if path is None:
            rep.skip(doc_id, "file not found; run the inventory again")
            continue
        if sha256_file(path) != entry.sha256:
            rep.skip(doc_id, "file changed since the inventory; run the inventory again")
            continue
        try:
            extract_digital(path, entry, profile, root, transcriber, scrub, rep)
        except UserError as exc:
            rep.skip(doc_id, str(exc))
        except AssertionError:  # the tests' network and client guards must stop the run
            raise
        except Exception as exc:  # an API, network or PDF failure skips this document, not the run
            log = f", traceback in {on_error(exc)}" if on_error else ""
            rep.skip(doc_id, f"failed ({type(exc).__name__}{log}); run it again by doc_id")
    return rep


def summary(rep: ExtractReport) -> list[str]:
    lines = [f"Staged {rep.staged} document(s) ({rep.cached} from the cache), {rep.lab_rows} lab row(s)."]
    if rep.checks:
        lines.append("  Checks for review: " + ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in sorted(rep.checks.items())) + ".")
    if rep.skipped:
        lines.append("  Skipped: " + ", ".join(f"{n} ({k})" for k, n in sorted(rep.skipped.items(), key=lambda kv: kv[0])) + ".")
    return lines
