"""`diagnoser extract`: raw pages into `staging/` (PLAN §6 M1.2 digital PDFs, M1.3 scans).

For each inventoried document it extracts:

1. every page that isn't blank goes to the transcriber in one inline request:
   - a digital page as its text layer plus a 150 dpi image; its word boxes
     come from the text layer;
   - a scan, including one with an invisible text layer, as a 200 dpi JPEG
     only. The local engine (RapidOCR, ocr.py) reads a 300 dpi grey render
     offline, and its words stand in for the text layer in the checks. A
     scanner's own hidden OCR layer is never used: it is the kind of reading
     the checks exist to catch;
2. the reply is validated against the extraction contract and cached in the
   staging file by file hash, prompt version and model (transcribe.py). A reply
   that is refused is kept as well, so `--all` skips the document rather than
   paying again; naming its doc_id sends it again;
3. the lab rows are checked against the page's own words (checks.py): the
   same-row check (AST and ALT swapped), a reference-range bound read as the
   result, and flags against the ranges. On a scan, a value the local engine
   reads differently on its row is `engines_disagree`;
   - a scan page is poor when the local engine's mean confidence is low, it
     reads almost nothing, or a doubt check fires on it. Poor pages go to the
     transcriber a second time, alone, and each row whose value the two
     passes read differently is `passes_disagree`. The document's `quality`
     is `poor` when any page is;
4. the result is written to `staging/<profile>/<doc_id>.json`: the
   transcripts, a `record` in the verified format (records.py) with its free
   text scrubbed, the medication mentions kept for M2a, and the checks.
   A lab row's test name, unit, value, flag and date aren't free text, so
   they aren't scrubbed: the checks match them against the page. When one
   still holds a known identity or an identifier's shape, that row's fields
   are blanked and the row is flagged `identity_in_row` (owner, 1 Dec 2026),
   so the document reaches the review screen, where the owner drops the row
   (a row without a test name can't be verified). The rows of `measurements`
   (body scans, microbiome reports, sizes on an image) are checked, compared
   with the second reading and blanked the same way, with their minus signs
   kept. A blood pressure is checked as printed and only then split into its
   systolic and diastolic rows (`split_pressures`). Vaccinations and
   procedures are checked for a name the page doesn't print, words that say
   one didn't happen, and a date it doesn't print with that precision.
   Family history keeps a relative by relation alone (family.py), and is
   checked for an illness the page doesn't print and a "no" its status
   doesn't match; a condition printed only beside a relative is flagged.
   A questionnaire's score is checked for being printed, and an antibiotic
   for standing under the organism its row names (questionnaires.py,
   cultures.py).
   Anything else that survives scrubbing still stages nothing.

With auto-read on, a digital lab PDF can be read once more, whole and by a second
Gemini model the owner named on Setup (`SecondReader`). It is sent only when both
models have passed the reading test and the document holds a result that the
second reading alone keeps in Review (trust.py: no printed range). It isn't the
second look at a poor scan page above, which the same model takes. The first
reading is staged before it, so nothing that goes wrong with it loses anything:
the rows then wait in Review as they do with one model.

A photo or scan image is read as a scan, one page per picture or TIFF page, from
its pixels alone (pictures.py). It is read only once the owner has said on the
Inventory page that it is a document: until then a run skips and counts it.

A Markdown, plain-text, Word or web-page document (PLAN §6.4 route B) takes
another way: its numbered lines, with the listed identities masked, go to the transcriber
as text alone, under the text contract, and its rows cite lines; the checks
read those lines (textdoc.py). Staging, the identity-row blanking and the
scrub are the same. A table (route A) waits for its importer.

Nothing is sent before the owner has said who wrote it, and a document they or
an AI chat wrote goes only as they approved it, masked, or stays here as a
local note (sending.py). `extract_document` and `extract_text_document` check
that themselves, so every way into them does.

Before it sends anything, a run can count the pages it would send (`dry_run`,
the same choice of documents as the run itself) with an estimate of their cost.
A run over the machine's page ceiling (machine.toml `[extract] page_ceiling`,
default 50) asks first, and a document longer than it is refused: split it.

Every request that holds a paper is written down right before it goes, or it
doesn't go (`_ask`, sent_papers.py).

Nothing is verified here: the owner verifies on the page (M1 review), which
moves the record to `verified/`. Output is counts only.
"""

from __future__ import annotations

import contextlib
import json
import secrets
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from functools import partial
from itertools import count
from pathlib import Path

from diagnoser.config import EXTRACT_PAGE_CEILING
from diagnoser.checks import (EVENTS, Check, check_dates, check_events, check_family, check_flags, check_homes, check_lab_rows, check_measurement_flags, check_measurements, check_own_conditions, check_doubts,
                              check_skin_allergies, check_wrong_person, comparator, page_dates, is_number, measured_fields, parse_range, printed_lines, signed_number, to_number, unread_result_rows)
from diagnoser import cultures, date_order, doclines, family, ideas, left_out, medicine_lines, questionnaires, sending, sent_papers, textdoc, whose_paper
from diagnoser.contract import PROMPT_VERSION, TEXT_PROMPT_VERSION, Extraction, TextExtraction
from diagnoser.dates import date_precision, detect_doc_date, is_iso_day, read_event_date
from diagnoser.errors import UserError
from diagnoser.inventory import DELETED, PERSONAL, Inventory, is_deleted, is_read, profile_of, read_original, root_owners, sha256_file
from diagnoser import ocr
from diagnoser.checks import _norm, _same_value
from diagnoser.measurements import split_pressure
from diagnoser.ocr import Word
from diagnoser.pages import BLANK, DIGITAL, IMAGE, SCAN, SCAN_TEXT, TABULAR, TEXT, TOO_LARGE
from diagnoser.paths import atomic_write_text, nfc, rel_key
from diagnoser.scrub import Scrubber, load_identities
from diagnoser.sending import each_page
from diagnoser import transcribe
from diagnoser.transcribe import READER, SECOND_READER_SLOT, PageInput, Transcriber, TranscribeRequest, rejected_slots, transcribe_cached

DIGITAL_DPI = 150  # the page image beside the text layer; the text layer carries the characters
SCAN_DPI = 200  # the scan image the transcriber reads (PLAN §6 M1.3: 200-300 dpi)
# A scan page goes as a colour JPEG at this quality: print stays sharp at 200 dpi, and a page is a fraction
# of the PNG's size (a speckled scan's PNG ran to megabytes, so only a few pages fit in one inline request).
SCAN_JPEG_QUALITY = 85
# An estimate only: what one page sent to Gemini costs, low and high, in US dollars (PLAN D-1 step 7).
# A Markdown or text document sent to Gemini counts as one page; a poor scan page read twice costs more.
PAGE_COST_USD = (0.01, 0.02)
POOR_CONF = 0.80  # a scan page whose words the local engine reads below this, on average, is poor
POOR_WORDS = 3  # ... or one where it reads fewer words than this
IDENTITY_IN_ROW = "identity_in_row"
# A lab row's fields that aren't scrubbed, because the checks match them against the page.
UNSCRUBBED_LAB_FIELDS = ("analyte_raw", "unit_raw", "value_raw", "value_num", "comparator", "flag", "collected_at")
# table -> those fields. A measurement's name and value are matched against the page as a lab row's are.
UNSCRUBBED_FIELDS = {
    "lab_results": UNSCRUBBED_LAB_FIELDS,
    "measurements": ("name", "unit_raw", "value_raw", "value_num", "comparator", "flag", "measured_at"),
}
DOUBT = {"engines_disagree", "value_from_other_row", "value_is_ref_bound", "test_name_not_on_page", "page_has_no_words",
         "value_from_other_column", "organism_not_sure", "same_antibiotic_twice", "printed_more_often"}
SECOND_PASS_HINT = (
    "Second reading. These pages read poorly the first time. Transcribe them again from the image alone, "
    "character by character, and leave a field out rather than guess."
)
# The second reading sends its pages at the highest image level (owner, 8 Dec 2026); the first keeps the default.
SECOND_PASS_RESOLUTION = "MEDIA_RESOLUTION_ULTRA_HIGH"
ALREADY_VERIFIED = "already verified"
ALREADY_STAGED = "already staged; name it to extract again"
UNDECIDED_PICTURE = "a picture you haven't decided on; say on the Inventory page whether it is a document"
DECLINED_PICTURE = "a picture marked as not a document on the Inventory page"
EXTRACTABLE = (DIGITAL, SCAN, SCAN_TEXT, "mixed")
PAGE_NOTE_VERSION = "page-note-1"  # a PDF or an image kept as local notes, one a page; a text file's is `text-note-…`


# The checks a staging file says it had besides those `trust.CHECKS_VERSION` names: a report staged by a version without
# one of them is never read automatically until it is checked again (`redo_from_kept`).
STAGED_CHECKS = ("medicines",)  # medicine_lines.py


def all_checks_ran(staging: dict) -> bool:
    """Whether a staging file says every check of `STAGED_CHECKS` was made on its document."""
    ran = staging.get("checks_run")
    return isinstance(ran, list) and set(STAGED_CHECKS) <= set(ran)


@dataclass
class ExtractReport:
    staged: int = 0
    auto_read: int = 0
    text_staged: int = 0  # of `staged`, the Markdown and text documents (route B)
    tabular_staged: int = 0  # of `staged`, the mapped lab tables (route A)
    cached: int = 0
    lab_rows: int = 0
    measured_rows: int = 0  # body scans, microbiome reports, sizes on an image and vital signs, as printed (measurements.py)
    event_rows: int = 0  # vaccinations and procedures, done or not
    family_rows: int = 0  # relatives' illnesses, had or not
    questionnaire_rows: int = 0  # printed scores
    culture_rows: int = 0  # organisms grown, or what a culture says when it names none
    susceptibility_rows: int = 0  # antibiotics tested, per organism
    symptom_rows: int = 0
    idea_rows: int = 0  # causes, tests and treatments somebody only thought of
    poor_pages: int = 0
    uncited_lines: int = 0  # lines of text documents holding a number that no row cites
    unread_medicines: int = 0  # printed lines with no match among the medicines and allergies read (medicine_lines.py)
    unread_lines: int = 0  # printed lines on digital pages that look like a result and match no row read (left_out.py)
    unread_rows: int = 0  # results-table rows on PDF or scan pages holding a number that no row read
    checks: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)  # reason -> count
    problems: list[str] = field(default_factory=list)  # doc_id: reason, for the log
    usage: list[str] = field(default_factory=list)  # doc_id: Gemini token counts, for the log
    tokens: dict[str, int] = field(default_factory=dict)  # prompt, output, thinking: totals over the run
    cancelled: bool = False
    second_read: int = 0  # documents a second model read too, for auto-read
    second_failed: int = 0  # ... and those it should have read and didn't: their rows wait in Review
    second_same: bool = False  # Gemini said the second model is the first one under another name
    stopped: str = ""  # why the run stopped early on Gemini errors: a key, a quota, or Gemini unavailable
    to_read: int = 0  # documents the run set out to read; `staged` of them were
    unread: dict[str, int] = field(default_factory=dict)  # of `skipped`, the reasons of documents it had set out to read
    unanswered: dict[str, int] = field(default_factory=dict)  # the kinds of Gemini failure met (`GeminiError.kind`) -> documents
    left: int = 0  # documents the stop left unread (a key or quota stop counts the one it hit); they wait for the next run

    @property
    def elsewhere(self) -> int:
        """Of the documents the run set out to read, those that had been read by the time it came to them: on another computer, or by the command line on this one."""
        return self.unread.get(ALREADY_VERIFIED, 0) + self.unread.get(ALREADY_STAGED, 0)

    def rows_read(self) -> str:
        """`12 lab row(s)`, and the other kinds of result there are any of."""
        return (f"{self.lab_rows} lab row(s)" + (f", {self.measured_rows} measurement(s)" if self.measured_rows else "")
                + (f", {self.event_rows} vaccination(s) and procedure(s)" if self.event_rows else "")
                + (f", {self.family_rows} family history row(s)" if self.family_rows else "")
                + (f", {self.questionnaire_rows} questionnaire score(s)" if self.questionnaire_rows else "")
                + (f", {self.culture_rows} culture row(s)" if self.culture_rows else "")
                + (f", {self.susceptibility_rows} antibiotic result(s)" if self.susceptibility_rows else "")
                + (f", {self.symptom_rows} symptom(s)" if self.symptom_rows else "")
                + (f", {self.idea_rows} idea(s) kept apart" if self.idea_rows else ""))

    def skip(self, doc_id: str, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1
        if self.to_read:  # counted once the run knows what it sets out to read
            self.unread[reason] = self.unread.get(reason, 0) + 1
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


@dataclass
class ReadPages:
    inputs: list[PageInput]
    words: dict[int, list[Word]]  # page -> the words the checks compare against
    scans: set[int]  # pages read by the local engine
    conf: dict[int, float]  # scan page -> the local engine's mean confidence


def scan_words(page, engine) -> list[Word]:
    """A scan page's words, read by the local engine with the network shut."""
    from diagnoser.pdflib import pymupdf

    grey = page.get_pixmap(dpi=ocr.DPI, colorspace=pymupdf.csGRAY).tobytes("png")
    with ocr.no_network():
        return engine.read(grey)


def read_pages(path: Path, kinds: list[str], engine, picture: str | None = None, as_text: dict[int, str] | None = None) -> ReadPages:
    """Every page that isn't blank: a digital page through its text layer, a scan through the local engine.

    `as_text` holds the pages of a personal document that go as this masked text, without their picture (sending.py)."""
    out = ReadPages([], {}, set(), {})
    with contextlib.closing(each_page(path, kinds, picture)) as each:
        for n, kind, page in each:
            if as_text is not None and n in as_text:
                out.inputs.append(PageInput(n, None, as_text[n]))
                out.words[n] = page_words(page)
                continue
            if kind == DIGITAL:
                out.inputs.append(PageInput(n, page.get_pixmap(dpi=DIGITAL_DPI).tobytes("png"), page.get_text()))
                out.words[n] = page_words(page)
                continue
            out.inputs.append(PageInput(n, scan_image(page), mime="image/jpeg"))
            words = scan_words(page, engine)
            out.words[n] = words
            out.scans.add(n)
            out.conf[n] = sum(w.conf for w in words) / len(words) if words else 0.0
    return out


def scan_image(page) -> bytes:
    """A scan page as the transcriber reads it: a 200 dpi colour JPEG."""
    return page.get_pixmap(dpi=SCAN_DPI).tobytes("jpeg", jpg_quality=SCAN_JPEG_QUALITY)


def scan_checks(found: list[Check], scans: set[int]) -> list[Check]:
    """On a scan the page's words are the local engine's: a value missing from its row is the engines disagreeing."""
    return [Check(c.table, c.index, c.page, "engines_disagree") if c.page in scans and c.kind == "value_not_on_row" else c for c in found]


def poor_pages(read: ReadPages, found: list[Check]) -> list[int]:
    doubtful = {c.page for c in found if c.kind in DOUBT}
    return sorted(n for n in read.scans if read.conf[n] < POOR_CONF or len(read.words[n]) < POOR_WORDS or n in doubtful)


def compare_passes(first: list[dict], second: list[dict], pages: list[int]) -> list[Check]:
    """A row on a poor page that the second pass leaves out or reads differently."""

    def key(r: dict) -> tuple[int, str]:
        return r["page"], " ".join(_norm(t) for t in r["analyte"].split())

    again: dict[tuple[int, str], str] = {}
    for r in second:
        again.setdefault(key(r), r["value"])
    return [
        Check("lab_results", i, r["page"], "passes_disagree")
        for i, r in enumerate(first)
        if r["page"] in pages and (key(r) not in again or not _same_value(r["value"], again[key(r)]))
    ]


def compare_measured_passes(first: list[dict], second: list[dict], pages: list[int]) -> list[Check]:
    """`compare_passes` for measurements: a reading is named by what it measures, where and when, and its sign counts."""

    def key(r: dict) -> tuple:
        return (r["page"], *(" ".join(_norm(t) for t in (r.get(k) or "").split()) for k in ("name", "site", "section", "measured_at")))

    def value(r: dict):
        num = signed_number(r["value"])
        return _norm(r["value"]) if num is None else (comparator(r["value"]), num)

    again: dict[tuple, set] = {}
    for r in second:
        again.setdefault(key(r), set()).add(value(r))
    return [Check("measurements", i, r["page"], "passes_disagree") for i, r in enumerate(first)
            if r["page"] in pages and value(r) not in again.get(key(r), set())]


def compare_event_passes(table: str, first: list[dict], second: list[dict], pages: list[int], *, day_first: bool = False) -> list[Check]:
    """`compare_passes` for vaccinations and procedures: both readings must agree on whether it happened, and when."""
    name, day, _ = EVENTS[table]

    def read(r: dict) -> tuple:
        return r["page"], " ".join(_norm(t) for t in r[name].split()), r["status"], read_event_date(r.get(day), day_first=day_first)[0]

    again = {read(r) for r in second}
    return [Check(table, i, r["page"], "passes_disagree") for i, r in enumerate(first) if r["page"] in pages and read(r) not in again]


def compare_family_passes(first: list[dict], second: list[dict], pages: list[int]) -> list[Check]:
    """`compare_passes` for family history: both readings must agree on the relative, the illness, and whether they have it."""

    def read(r: dict) -> tuple:
        return r["page"], family.relation(r["relation"]), " ".join(_norm(t) for t in r["condition"].split()), r["status"]

    again = {read(r) for r in second}
    return [Check("family_history", i, r["page"], "passes_disagree") for i, r in enumerate(first) if r["page"] in pages and read(r) not in again]


def _said(text) -> str:
    """Printed words as two readings are compared: spaces and case don't count."""
    return "".join(_norm(t) for t in str(text or "").split())


def compare_medicine_passes(first: list[dict], second: list[dict], pages: list[int]) -> list[Check]:
    """`compare_passes` for medicines: both readings must agree on the name, the dose, how it is taken and where it is named."""

    def read(r: dict) -> tuple:
        return r["page"], *(_said(r.get(k)) for k in ("name_raw", "dose_raw", "sig_raw", "context"))

    again = {read(r) for r in second}
    return [Check("med_mentions", i, r["page"], "passes_disagree") for i, r in enumerate(first) if r["page"] in pages and read(r) not in again]


def compare_allergy_passes(first: list[dict], second: list[dict], pages: list[int]) -> list[Check]:
    """`compare_passes` for allergies: both readings must agree on what to, the reaction, how bad and how sure."""

    def read(r: dict) -> tuple:
        return r["page"], *(_said(r.get(k)) for k in ("substance", "reaction", "severity", "certainty"))

    again = {read(r) for r in second}
    return [Check("allergies", i, r["page"], "passes_disagree") for i, r in enumerate(first) if r["page"] in pages and read(r) not in again]


# table -> what two readings of a row must agree on
_READINGS = {"questionnaires": questionnaires.reading, "cultures": cultures.culture_reading, "susceptibilities": cultures.test_reading}


def compare_other_passes(table: str, first: list[dict], second: list[dict], pages: list[int]) -> list[Check]:
    """`compare_passes` for questionnaires, cultures and susceptibilities: a row the second reading doesn't give the same."""
    again = {_READINGS[table](r) for r in second}
    return [Check(table, i, r["page"], "passes_disagree") for i, r in enumerate(first) if r["page"] in pages and _READINGS[table](r) not in again]


def split_pressures(record: dict, checks: list[Check], reads: list[dict]) -> list[Check]:
    """Split each blood pressure of `record` into its two rows (measurements.py), once the checks have seen the printed
    value. The checks, returned, and the dates read follow their rows: what was said of a pressure is said of both halves."""
    rows, places = [], []
    for row in record.get("measurements") or []:
        halves = split_pressure(row)
        places.append(range(len(rows), len(rows) + len(halves)))
        rows += halves
    if len(rows) == len(places):
        return checks
    record["measurements"] = rows
    reads[:] = [x for r in reads for x in ([r | {"i": i} for i in places[r["i"]]] if r["table"] == "measurements" else [r])]
    return [x for c in checks for x in ([replace(c, index=i) for i in places[c.index]] if c.table == "measurements" else [c])]


def _at(item) -> dict:
    """Where a row is: a PDF's page, or a text document's line and, for a run, its last line."""
    if hasattr(item, "page"):
        return {"page": item.page}
    return {"line": item.line, "line_end": item.line_end if item.line_end not in (None, item.line) else None}


def to_record(ex: Extraction | TextExtraction, scrub: Scrubber, reads: list[dict] | None = None, order: dict | None = None) -> dict:
    """The extraction in the verified format, with free text scrubbed (PLAN §4.2).

    A printed date (`03/14/2025`) is read as an ISO day in the document's `order` (`date_order.work_out`), month first
    without one; each one that was reinterpreted is added to `reads` (table, row, field, the printed text, the ISO
    value) so the review screen can say so.
    A two-digit year is read as a past one, so only for the document's and the collection dates: a follow-up's
    due date can lie ahead, and keeps it as printed."""

    which, on = (order["order"], date.fromisoformat(order["on"])) if order else (date_order.MONTH_FIRST, None)

    def day(value, table: str, i: int | None, field: str):
        iso, printed = date_order.read(table, value, which, on)
        if printed is not None and reads is not None:
            reads.append({"table": table, "i": i, "field": field, "printed": printed, "iso": iso})
        return iso

    def clean(d: dict) -> dict:
        return {k: v for k, v in d.items() if v not in (None, "")}

    labs = []
    for n, r in enumerate(ex.lab_results):
        num = to_number(r.value)
        is_num = is_number(r.value)
        low, high = parse_range(r.ref_range)
        labs.append(clean({
            **_at(r),
            "collected_at": day(r.collected_at, "lab_results", n, "collected_at"),
            "specimen": scrub(r.specimen),
            "analyte_raw": r.analyte,
            "comparator": comparator(r.value) if is_num else None,
            "value_raw": r.value if is_num else scrub(r.value),  # a text result is free text, scrubbed as value_text is
            "value_num": num if is_num else None,
            "value_text": None if is_num else scrub(r.value),
            "unit_raw": r.unit,
            "ref_low": low,
            "ref_high": high,
            "ref_text": scrub(r.ref_range),
            "flag": r.flag,
        }))
    measured = []
    for n, r in enumerate(ex.measurements):
        cols = measured_fields(r.value, r.ref_range)
        if cols["value_num"] is None:  # a value in words is free text, as a lab row's is
            cols |= {"value_raw": scrub(r.value), "value_text": scrub(r.value)}
        measured.append(clean({
            **_at(r),
            "kind": r.kind,
            "name": r.name,
            "section": scrub(r.section),
            "site": scrub(r.site),
            "method": scrub(r.method),
            "measured_at": day(r.measured_at, "measurements", n, "measured_at"),
            **cols,
            "unit_raw": r.unit,
            "ref_text": scrub(r.ref_range),
            "flag": r.flag,
            "setting": r.setting,
            "position": scrub(r.position),
        }))

    def when(row, table: str, i: int) -> str | None:
        """The date of a vaccination or a procedure that happened, with the precision printed; none for one that didn't."""
        _, col, happened = EVENTS[table]
        if row.status != happened:
            return None
        iso, printed = date_order.read(table, getattr(row, col), which, on)
        if printed is not None and reads is not None:
            reads.append({"table": table, "i": i, "field": col, "printed": printed, "iso": iso})
        return iso if date_precision(iso) else scrub(iso)

    vaccines = [clean({**_at(r), "vaccine": scrub(r.vaccine), "given_at": when(r, "immunizations", n), "dose": scrub(r.dose),
                       "manufacturer": scrub(r.manufacturer), "site": scrub(r.site), "given_where": scrub(r.given_where), "status": r.status})
                for n, r in enumerate(ex.immunizations)]
    procedures = [clean({**_at(r), "name": scrub(r.name), "done_at": when(r, "procedures", n), "status": r.status}
                        | {k: scrub(getattr(r, k)) for k in ("site", "side", "findings", "outcome", "specimen", "diagnosis", "grade", "margin")})
                  for n, r in enumerate(ex.procedures)]
    relatives = [clean({**_at(r), "relation": family.relation(r.relation) or family.RELATIVE, "condition": family.undated(scrub(r.condition)), "status": r.status,
                        "detail": family.undated(scrub(r.detail))} | {k: scrub(family.age(getattr(r, k))) for k in family.AGES}) for r in ex.family_history]
    scores = [clean({**_at(r), "instrument": scrub(r.instrument), "subscale": scrub(r.subscale), "answered_at": day(r.answered_at, "questionnaires", n, "answered_at"),
                     "severity": scrub(r.severity)} | _score(r, scrub)) for n, r in enumerate(ex.questionnaires)]
    grown = [clean({**_at(r), "collected_at": day(r.collected_at, "cultures", n, "collected_at")}
                   | {k: scrub(getattr(r, k)) for k in ("test", "specimen", "organism", "isolate", "result", "growth")}) for n, r in enumerate(ex.cultures)]
    tested = [clean({**_at(r), "collected_at": day(r.collected_at, "susceptibilities", n, "collected_at"), "unit_raw": scrub(r.unit)} | cultures.value_fields(r.value, scrub)
                    | {k: scrub(getattr(r, k)) for k in ("organism", "isolate", "specimen", "antibiotic", "result", "method")}) for n, r in enumerate(ex.susceptibilities)]
    thought = [clean({**_at(r), "kind": r.kind, "label": scrub(r.label), "raised_by": r.raised_by, "ruled_out_by": r.ruled_out_by, "detail": scrub(r.detail)}) for r in ex.ideas]
    felt = [clean({**_at(r), "status": r.status} | {k: scrub(getattr(r, k)) for k in textdoc.FREE_TEXT["symptoms"]}) for r in ex.symptoms]
    return clean({
        "doc_type": ex.doc_type,
        "doc_date": day(ex.doc_date, "record", None, "doc_date"),
        "facility": scrub(ex.facility),  # a known identity here would otherwise refuse the whole document
        "clinician": scrub(ex.clinician),
        "lab_results": labs,
        **({"measurements": measured} if measured else {}),
        "conditions": [clean({**_at(c), "label": scrub(c.label), "icd10": c.icd10, "status": c.status, "onset": c.onset}) for c in ex.conditions],
        "allergies": [clean({**_at(a), "substance": scrub(a.substance), "reaction": scrub(a.reaction), "severity": a.severity, "basis": "clinician", "certainty": a.certainty}) for a in ex.allergies],
        "imaging_studies": [clean({**_at(i), "modality": i.modality, "region": i.region, "impression": scrub(i.impression), "incidental": scrub(i.incidental)}) for i in ex.imaging_studies],
        "notes": [clean({**_at(n), "section": n.section, "text": scrub(n.text)}) for n in ex.notes],
        "follow_ups": [
            clean({**_at(f), "text": scrub(f.text), "due_by": day(f.due_by, "follow_ups", n, "due_by")}) for n, f in enumerate(ex.follow_ups)
        ],
        "med_mentions": [clean({**_at(m), "name_raw": scrub(m.name_raw), "dose_raw": scrub(m.dose_raw), "sig_raw": scrub(m.sig_raw),
                                "context": m.context}) for m in ex.med_mentions],
        **({"immunizations": vaccines} if vaccines else {}),
        **({"procedures": procedures} if procedures else {}),
        **({"family_history": relatives} if relatives else {}),
        **({"questionnaires": scores} if scores else {}),
        **({"cultures": grown} if grown else {}),
        **({"susceptibilities": tested} if tested else {}),
        **({"ideas": thought} if thought else {}),
        **({"symptoms": felt} if felt else {}),
    })


def _score(r, scrub: Scrubber) -> dict:
    """A score's columns; one in words is free text, scrubbed."""
    cols = questionnaires.score_fields(r.score, r.max_score)
    return cols if cols["score_num"] is not None else cols | {"score_raw": scrub(cols["score_raw"])}


def blank_identity_rows(record: dict, scrub: Scrubber) -> list[Check]:
    """Blank each lab row or measurement whose unscrubbed fields still hold an identifier, and flag it for the owner to drop.

    The row keeps its page, its range and its scrubbed text; the fields in UNSCRUBBED_FIELDS are removed."""
    flagged = []
    for table, fields in UNSCRUBBED_FIELDS.items():
        for i, row in enumerate(record.get(table) or []):
            raw = json.dumps({k: row.get(k) for k in fields}, ensure_ascii=False)
            if scrub.survivors(raw):
                for k in fields:
                    row.pop(k, None)
                flagged.append(Check(table, i, row.get("page", 0), IDENTITY_IN_ROW, line=row.get("line")))
    return flagged


def stage(
    staging_path: Path,
    *,
    doc_id: str,
    profile: str,
    sha256: str,
    source_kind: str,
    pages: int | None,
    extraction: Extraction | TextExtraction | None = None,
    checks: list[Check],
    scrub: Scrubber,
    model: str = "",
    quality: str | None = None,
    extra: dict | None = None,
    lines: int | None = None,
    version: str | None = None,
    record: dict | None = None,
    reading=None,
) -> list[Check]:
    """Write the staging file, keeping its transcripts and review progress. Returns the rows it blanked, as checks.

    A paged document gives `pages`; a text or tabular document gives `lines` and its own `version` instead.
    `reading` (note_reading.Reading) puts the record onto the local note it was read from."""
    staging = json.loads(staging_path.read_text(encoding="utf-8")) if staging_path.exists() else {}
    extra = dict(extra or {})
    reads: list[dict] = list(extra.pop("date_reads", []))
    base_record = dict(record) if record is not None else to_record(extraction, scrub, reads)
    checks = split_pressures(base_record, checks, reads)  # after every check on the printed value
    full_record = base_record | {
        "doc_id": doc_id,
        "source_kind": source_kind,
        **({"pages": pages} if pages is not None else {"lines": lines}),
        "extractor_version": version or f"{PROMPT_VERSION}+{model}",
    } | ({"quality": quality} if quality else {})
    blanked = blank_identity_rows(full_record, scrub)
    checks = [*checks, *blanked]
    # Of the reading before this one, with where it was put then.
    for k in ("date_reads", "date_order", "unread_rows", "unread_lines", "unread_medicines", "allergy_lines", "unchecked_medicine_pages",
              "checks_run", "waits_for", "wrong_person", whose_paper.FIELD, whose_paper.CHECKED, "not_mine", DELETED, "deleted_machine"):
        staging.pop(k, None)
    if extra.get("date_order") is None:
        extra.pop("date_order", None)
    staging |= {
        "doc_id": doc_id,
        "profile": profile,
        "sha256": sha256,
        "status": "staged",
        "record": full_record,
        "checks": [c.as_dict() for c in checks],
        **extra,
        **({"date_reads": reads} if reads else {}),
    }
    staging.pop("dismissed_at", None)
    staging.pop("dismissed_machine", None)
    staging.pop("dismissed_review", None)
    kept = {"transcripts", "moved_from"}  # local only, never shown: not checked. The second holds the files of whoever had the paper before
    if reading is not None:
        staging = reading.onto(full_record, [c.as_dict() for c in checks], extra | {"date_reads": reads}) | {"sha256": sha256}
        kept.add("revisions")  # what the note was before stays as it was, here and under `before`
    checked = {k: v for k, v in staging.items() if k not in kept}
    if reading is not None:
        checked["reading"] = {k: v for k, v in staging["reading"].items() if k != "before"}
    left = scrub.survivors(json.dumps(checked, ensure_ascii=False))
    if left:
        raise UserError(f"document {doc_id}: an identifier survived scrubbing ({', '.join(left)}); nothing staged")
    if reading is not None:
        reading.check_unchanged()
    if staging_path.parent.parent.name == "staging":  # root/staging/<profile>/<doc_id>.json, as every caller builds it
        _still_theirs(staging_path.parents[2], doc_id, profile)
    staging_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(staging_path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    return blanked


def _still_theirs(root: Path, doc_id: str, profile: str) -> None:
    """Refuse when the paper was given to someone else (on Inventory, or with "This paper isn't mine") while it was being
    read: whose it is was worked out at its turn, and a reading takes a while. A paper the inventory doesn't list, or that
    is nobody's for certain, keeps the person it was read for. Refuse too when it was deleted for good."""
    if is_deleted(root, doc_id):
        raise UserError(sending.DELETED_MEANWHILE)
    try:
        entry = Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(doc_id)
        now = profile_of(entry, root_owners(root)) if entry is not None else None
    except (UserError, OSError, ValueError):
        raise UserError(sending.CHANGED_MEANWHILE) from None
    if now is not None and now != profile:
        raise UserError(sending.MOVED_MEANWHILE)


def _maybe_auto_read(
    root: Path,
    profile: str,
    doc_id: str,
    staging_path: Path,
    *,
    model: str,
    unread: list[dict],
    candidates: list[str],
    wrong: list[str],
    scrub: Scrubber,
    machine: str,
    read_again: Callable[[], dict | None] | None = None,
    second_model: str = "",
    staging: dict | None = None,
    why: list[str] | None = None,
) -> bool:
    """Write ``verified/<profile>/<doc_id>.json`` (empty ``verified_at`` + ``reading``) when at least one row qualifies.

    Strictly gated on ``auto_read=True`` (caller), digital lab PDF, provider author, ``records.check_document``,
    ``Scrubber``, and ``trust.derive_document_tiers`` against existing verified docs, qualifications, and events.

    ``read_again`` has ``second_model`` read the document too, and returns its record, or None when that failed. It is
    called, and paid for, only when a row waits for nothing but a second reading that agrees. What it read otherwise is
    kept as checks in the staging file, even when no row qualifies, so Review shows it.

    ``staging`` is the staging file as it would be with a date order a person just gave (`date_settle.py`).
    ``why`` takes the reason it waits for a person when Review would show none otherwise (a key of `date_settle.WAITS`).
    """
    from diagnoser import date_settle, records, trust

    def waits(reason: str) -> bool:
        if why is not None:
            why.append(reason)
        return False

    target = root / "verified" / profile / f"{doc_id}.json"
    if target.exists() or any((root / "verified").glob(f"*/{doc_id}.json")):
        return False
    staging = json.loads(staging_path.read_text(encoding="utf-8")) if staging is None else staging
    rec = dict(staging.get("record") or {})
    if rec.get("source_kind") != DIGITAL or rec.get("authored_by") != "provider" or rec.get("doc_type") not in trust.LAB_TYPES:
        return False
    if staging.get("filed_by_hand") or not staging.get(whose_paper.CHECKED):  # a person moved it here, or its name was never compared
        return False
    # A result may be missing, or a line on medicines or allergies has no match or couldn't be double-checked: the whole report waits for a person to look (left_out.py, medicine_lines.py)
    if staging.get("unread_lines") or staging.get("unread_medicines") or staging.get("unchecked_medicine_pages"):
        return False
    if not all_checks_ran(staging):  # staged by a version that didn't make one of them: it is checked again first
        return False
    checks = list(staging.get("checks") or [])
    if wrong:
        checks.append({"kind": "wrong_person"})
    if len(candidates) >= 2:
        checks.append({"kind": "multiple_candidate_dates"})
    order = staging.get("date_order") or {}
    if moved := date_order.standing(root, profile, staging):
        return waits(date_settle.UNREADABLE if moved == date_order.UNREADABLE else date_settle.ORDER_CHANGED)
    if order.get("hold"):
        checks.append({"kind": date_order.UNSURE})
    reading = {
        "reader": READER,
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "checks_version": trust.CHECKS_VERSION,
        "checks": checks,
        "unread_pages": sorted({int(u["page"]) for u in unread if isinstance(u.get("page"), int) and not isinstance(u.get("page"), bool) and u["page"] >= 1}),
        "candidate_dates_count": len(candidates),
        "lab_key": trust.lab_key(rec),
    }
    auto_rec = {k: v for k, v in rec.items() if v not in (None, "") and v != []}
    auto_rec |= {"revision": 1, "machine": machine, "reading": reading} | date_order.fields(order)
    auto_rec.pop("verified_at", None)
    try:
        records.check_document(doc_id, auto_rec)
    except UserError:  # Review says what is wrong with it; the extraction itself went well
        return False
    left = list(scrub.survivors(json.dumps({k: v for k, v in auto_rec.items() if k != "reading"}, ensure_ascii=False)))
    if left:
        return False

    tiers_of = partial(_tiers_now, root, profile, doc_id)
    tiers = tiers_of(auto_rec)
    if tiers is None:
        return waits(date_settle.UNREADABLE)
    if read_again is not None:
        def with_second(agreed: list) -> dict:
            return auto_rec | {"reading": reading | {"second_reader": READER, "second_model": second_model, "second_reader_agreed": agreed}}

        every_row = [[t, i] for t in sorted(trust.AUTO_READ_TABLES) for i in range(len(auto_rec.get(t) or []))]
        if tiers_of(with_second(every_row)) != tiers:
            def untouched(staging: dict) -> dict:
                return {k: v for k, v in staging.items() if k != "transcripts"}

            before = untouched(staging)
            try:
                again = read_again()
            except OwnerChanged:  # what they said about the document no longer holds, so nothing of it counts unseen
                return False
            try:  # that took a while: the owner may have opened, verified or dismissed the document on Review meanwhile
                staging = json.loads(staging_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return False
            if target.exists() or untouched(staging) != before:
                return False
            if again is not None:
                differs = trust.second_checks(auto_rec, again)
                for c in differs:
                    if scrub.survivors(json.dumps(c, ensure_ascii=False)):  # its reason stays, without what it read
                        c.pop("second", None)
                auto_rec = with_second(trust.agreed_rows(auto_rec, again))
                if differs:  # for Review, whether or not a row of it counts
                    auto_rec["reading"]["checks"] = [*checks, *differs]
                    staging["checks"] = [*(staging.get("checks") or []), *differs]
                    atomic_write_text(staging_path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
            tiers = tiers_of(auto_rec)
            if tiers is None:
                return waits(date_settle.UNREADABLE)
            if moved := date_order.standing(root, profile, staging):  # that took a while, and another report may have come to Review
                return waits(date_settle.UNREADABLE if moved == date_order.UNREADABLE else date_settle.ORDER_CHANGED)
    if not any(tier == trust.AUTO_READ for row_tiers in tiers.values() for tier in row_tiers):
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target, json.dumps(auto_rec, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    staging["status"] = "auto_read"
    staging.pop("waits_for", None)
    try:
        atomic_write_text(staging_path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:  # never one without the other: Review still has it as waiting
        target.unlink(missing_ok=True)
        raise
    return True


def _tiers_now(root: Path, profile: str, doc_id: str, auto_rec: dict) -> dict[str, list[str]] | None:
    """The trust tier of each row of a document read automatically, by what is verified, qualified and stopped right now.

    None while a verified file or an event file can't be opened: it may be the one that says the lab prints its dates the
    other way, or that stopped the lab."""
    import re as _re

    from diagnoser import records, trust
    from diagnoser.layout import DOC_ID, PROFILE, is_junk

    existing_records: dict[str, dict] = {}
    vroot = root / "verified"
    if vroot.is_dir():
        for prof_dir in sorted(vroot.iterdir()):
            if not prof_dir.is_dir() or is_junk(prof_dir.name) or not _re.fullmatch(PROFILE, prof_dir.name):
                continue
            for path in sorted(prof_dir.iterdir()):
                if not (path.is_file() and path.suffix == ".json" and not is_junk(path.name) and _re.fullmatch(DOC_ID, path.stem)):
                    continue
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    return None
                if isinstance(data, dict):
                    existing_records[path.stem] = data
    from diagnoser import events

    ev_list: list[tuple[int, dict]] = []
    eroot = root / "events"
    profiles_seen = {profile}
    if eroot.is_dir():
        for prof_dir in sorted(eroot.iterdir()):
            if prof_dir.is_dir():
                profiles_seen.add(prof_dir.name)
    for pid, prof in enumerate(sorted(profiles_seen), 1):
        found, skipped = events.read_counted(root, (*trust.EVENT_KINDS, "document_revised"), prof)
        if skipped:
            return None
        ev_list += [(pid, ev) for _who, ev in found]
    all_records = dict(existing_records)
    all_records[doc_id] = auto_rec
    confirmed_pos, suspended, wrong_docs = trust.from_events(ev_list, all_records)
    my_pid = sorted(profiles_seen).index(profile) + 1
    doc_confirmed = {t: confirmed_pos.get((my_pid, doc_id, t), set()) for t in records.RECORD_COLUMNS}
    return trust.derive_document_tiers(
        doc_id,
        auto_rec,
        enabled=True,
        confirmed_rows=doc_confirmed,
        qualifications=trust.load_qualifications(root),
        reviewed_labs=trust.first_doc_reviewed_labs(existing_records),
        suspended=suspended,
        wrong_docs=wrong_docs,
    )


def pair_ready(cfg, model: str | None) -> str:
    """The second model a run sends pages to, or "": auto-read is on, and `model` has passed the reading test alone and
    together with it, for the prompt and checks this build uses."""
    from diagnoser import trust

    second = transcribe.second_model(cfg, model)
    if not (second and model and getattr(cfg, "auto_read_digital_labs", False)):
        return ""
    passed = partial(trust.is_qualified, trust.load_qualifications(cfg.data_root), reader=READER, model=model,
                     prompt_version=PROMPT_VERSION, checks_version=trust.CHECKS_VERSION)
    return second if passed() and passed(second_reader=READER, second_model=second) else ""


def _ask(request: TranscribeRequest, still: Callable[..., None], root: Path, profile: str, machine: str, doc_id: str, model: str,
         reading: str = sent_papers.FIRST) -> TranscribeRequest:
    """The request with what is done right before each time it goes: `still` checks that it may, then it is written down.
    One that can't be written down doesn't go. A reply that is kept is used without either."""
    def before(sent: bool = False) -> None:
        sent = sent or reading != sent_papers.FIRST  # these follow an earlier request with the same paper
        still(sent=sent)
        try:
            sent_papers.record(root, profile, machine, doc_id, model, request, reading)
        except UserError as exc:
            raise UserError(f"{sending.SENT_BEFORE}{exc}") if sent else exc from None

    return replace(request, before=before)


class OwnerChanged(UserError):
    """What the owner says about a document changed between its two readings, so it wasn't sent to the second model."""


@dataclass
class SecondReader:
    """Another model that reads a document again for auto-read. Whatever goes wrong with it, the first reading stands."""

    transcriber: Transcriber
    cancel: object = None
    on_error: Callable | None = None
    off: bool = False  # Gemini refused the key or the quota, or was unavailable too often: not asked again in this run
    in_a_row: int = 0
    same: bool = False  # Gemini said the first model answered under this name too: not asked again in this run

    def read(self, request: TranscribeRequest, staging_path: Path, doc_id: str, rep: ExtractReport) -> Extraction | None:
        if self.cancel is not None and self.cancel.is_set():
            return None
        if self.same:
            return None
        if self.off:
            rep.second_failed += 1
            return None
        try:
            ex, _cached = transcribe_cached(self.transcriber, request, staging_path, slot=SECOND_READER_SLOT)
        except transcribe.Cancelled:
            rep.cancelled = True
            return None
        except AssertionError:  # the tests' network and client guards must stop the run
            raise
        except Exception as exc:
            unavailable = isinstance(exc, transcribe.GeminiError) and exc.unavailable
            self.in_a_row = self.in_a_row + 1 if unavailable else 0
            self.off = getattr(exc, "stops", False) or self.in_a_row >= GEMINI_ERRORS_IN_A_ROW
            why = str(exc)
            if not isinstance(exc, UserError):
                why = f"failed ({type(exc).__name__}" + (f", traceback in {self.on_error(exc)}" if self.on_error else "") + ")"
            rep.second_failed += 1
            rep.problems.append(f"{doc_id}: second model: {why}")
            if isinstance(exc, OwnerChanged):
                raise
            return None
        self.in_a_row = 0
        if transcribe.read_by_one_model(staging_path):
            self.same = rep.second_same = True
            rep.problems.append(f"{doc_id}: second model: Gemini answered both readings with the same model, so the second one doesn't count")
            return None
        rep.second_read += 1
        return ex


def _other_texts(ex: Extraction) -> list[tuple[int, str]]:
    """What was read into the tables that hold no lab result or measurement, as (page, text)."""
    return [(r["page"], " ".join(str(v) for v in r.values() if v is not None))
            for table, items in ex.model_dump().items() if table not in ("lab_results", "measurements") and isinstance(items, list)
            for r in items if isinstance(r, dict) and isinstance(r.get("page"), int)]


def _compare_medicines(check, ex: dict, printed, rep: ExtractReport, doc_id: str, **how) -> medicine_lines.Found:
    """`medicine_lines.check_pages` or `check_text`. A fault in it never keeps a paper from Review: its pages then count as not
    double-checked, and only the kind of the fault is told."""
    try:
        return check(ex, printed, **how)
    except AssertionError:  # the tests' network and client guards must stop the run
        raise
    except Exception as exc:
        rep.problems.append(f"{doc_id}: its medicines and allergies couldn't be double-checked ({type(exc).__name__}); Review says so")
        return medicine_lines.failed(ex, printed if isinstance(printed, dict) else None)


def _medicines_left(found: medicine_lines.Found, rep: ExtractReport) -> dict:
    """What staging keeps of the printed lines about medicines and allergies: quoted on the Review screen only."""
    if found.lines:
        rep.unread_medicines += len(found.lines)
        rep.checks["medicine_line_to_compare"] = rep.checks.get("medicine_line_to_compare", 0) + len(found.lines)
    return ({"unread_medicines": found.lines} if found.lines else {}) | ({"allergy_lines": found.beside} if found.beside else {}) | ({"unchecked_medicine_pages": found.unchecked} if found.unchecked else {})


def extract_document(
    path: Path, entry, profile: str, root: Path, transcriber: Transcriber, scrub: Scrubber, engine, rep: ExtractReport,
    personal: textdoc.Masker, held: str,
    *,
    auto_read: bool = False,
    machine: str = "desktop",
    second: SecondReader | None = None,
    reading=None,
) -> None:
    """A PDF or an image: its pages to the transcriber, its rows checked against them. `personal` masks one the owner or
    an AI wrote, of which only what the owner approved is sent. `held` is the way (`sending.way`) it goes: every request is
    checked against it. `second` reads it again where auto-read needs that.
    `reading` (note_reading.Reading) puts the rows onto its local note, which the owner always checks: no auto-read."""
    from diagnoser import date_settle, trust

    checked_with = date_settle.known_people(root)  # before any of it is used: a change while the page is read counts as one
    cleared = sending.require(entry, path, personal)
    read = read_pages(path, entry.page_kinds, engine, entry.picture_format, cleared.masked if cleared else None)
    if not read.inputs:
        raise UserError("every page is blank")
    staging_path = root / "staging" / profile / f"{entry.doc_id}.json"
    said = {"author": cleared.author, "approved": cleared.mark} if cleared else {}
    still = partial(sending.recheck, root, entry, path, held)  # reading the pages takes a while
    ask = partial(_ask, root=root, profile=profile, machine=machine, doc_id=entry.doc_id)
    ex, cached = transcribe_cached(transcriber, ask(TranscribeRequest(entry.sha256, tuple(read.inputs), **said), still, model=transcriber.model), staging_path)
    all_lines = [" ".join(line) for line in printed_lines(read.words)]
    order = date_order.work_out(root, profile, entry.doc_id, all_lines, ex, scrub(ex.facility))
    day_first = date_order.day_first(order)
    rows = [r.model_dump() for r in ex.lab_results]
    measured = [r.model_dump() for r in ex.measurements]
    found = scan_checks(check_lab_rows(rows, read.words) + check_measurements(measured, read.words, rows), read.scans)
    digital = {p: ws for p, ws in read.words.items() if p not in read.scans}  # a local engine's words are too often wrong to go by
    found += left_out.check_ranges("lab_results", rows, digital) + left_out.check_ranges("measurements", measured, digital)
    found += check_flags(rows) + check_measurement_flags(measured)
    found += [Check(t, i, {"measurements": measured, "lab_results": rows}[t][i]["page"], kind) for t, i, kind in check_homes(measured, rows)]
    found += [Check(t, i, getattr(ex, t)[i].page, "allergy_only_tested") for t, i in check_skin_allergies(
        [a.model_dump() for a in ex.allergies], [m.model_dump() for m in ex.med_mentions], measured, printed_lines(read.words))]
    events = {t: [r.model_dump() for r in getattr(ex, t)] for t in EVENTS}
    found += [c for t, items in events.items() for c in check_events(t, items, read.words, day_first=day_first)]
    relatives = [r.model_dump() for r in ex.family_history]
    found += check_family(relatives, read.words) + check_own_conditions([r.model_dump() for r in ex.conditions], read.words)
    found += [c for t in ("conditions", "allergies") for c in check_doubts(t, [r.model_dump() for r in getattr(ex, t)], read.words)]
    others = {t: [r.model_dump() for r in getattr(ex, t)] for t in _READINGS}
    found += questionnaires.check(others["questionnaires"], read.words)
    found += cultures.check(others["cultures"], others["susceptibilities"], read.words, rows)
    # Set beside the page like a lab row, a scan by the local engine's words. A laboratory's report, or a text the person or an AI
    # wrote, names medicines in passing: there only a printed heading makes a line one of theirs.
    medicines = _compare_medicines(
        medicine_lines.check_pages, ex.model_dump(), read.words, rep, entry.doc_id, scans=read.scans, hardly_read=[p for p in read.scans if read.conf[p] < POOR_CONF], scrub=scrub,
        headings_only=ex.doc_type in trust.LAB_TYPES or cleared is not None)
    found += medicines.checks
    births = _birth_dates(root)
    date_checks, candidates = check_dates(rows, measured, read.words, skip_dates=births, day_first=day_first)
    found += date_checks
    poor = poor_pages(read, found)
    unread = unread_result_rows(rows, measured, read.words, others)
    extra: dict = {"poor_pages": poor, "speaker_marks": ideas.shows_speakers(all_lines)}
    lines_left: list[dict] = []
    if ex.doc_type in trust.LAB_TYPES or rows:
        lines_left = left_out.left_out_lines(rows, measured, digital, _other_texts(ex), scrub)
    if lines_left:
        # The button beside a line, and the row it fills in, go by a number: any but one that reads as a listed text.
        numbers = (n for n in count(secrets.randbelow(900_000) + 100_000) if scrub(str(n)) == str(n) and not scrub.survivors(json.dumps({"id": n})))
        # Quoted on the Review screen only: never in a summary, a log or a verified file.
        extra["unread_lines"] = [found | {"id": next(numbers)} if "line" in found else found for found in lines_left]
    extra |= _medicines_left(medicines, rep) | {"checks_run": list(STAGED_CHECKS)}
    if order:  # the dates Review offers in either order, for a person who switches it
        turned = {d.iso for ws in read.words.values() for d in page_dates(ws, skip_dates=births, day_first=not day_first)}
        # What these checks went by, should its order be settled later (date_settle.py).
        extra |= {"checks_version": trust.CHECKS_VERSION, "checked_with": checked_with}
        extra["date_order"] = order | {"read_as": order["order"], "offered": {order["order"]: candidates, date_order.OTHER[order["order"]]: sorted(turned)}}
    if unread:
        extra["unread_rows"] = unread
    if len(candidates) >= 2:
        extra["candidate_dates"] = candidates
    wrong = _whose(root, profile, all_lines, extra, rep, scan=bool(read.scans))
    if read.scans:
        extra["ocr_engine"] = f"{getattr(engine, 'name', 'ocr')} {engine.version()}"
    if poor:
        again = tuple(p for p in read.inputs if p.page in poor)
        reread, _ = transcribe_cached(
            transcriber, ask(TranscribeRequest(entry.sha256, again, hint=SECOND_PASS_HINT, media_resolution=SECOND_PASS_RESOLUTION, **said),
                             still, model=transcriber.model, reading=sent_papers.SECOND_LOOK),
            staging_path, slot="second", pages=poor,
        )
        found += compare_passes(rows, [r.model_dump() for r in reread.lab_results], poor)
        found += compare_measured_passes(measured, [r.model_dump() for r in reread.measurements], poor)
        for t, items in events.items():
            found += compare_event_passes(t, items, [r.model_dump() for r in getattr(reread, t)], poor, day_first=day_first)
        found += compare_family_passes(relatives, [r.model_dump() for r in reread.family_history], poor)
        for t, items in others.items():
            found += compare_other_passes(t, items, [r.model_dump() for r in getattr(reread, t)], poor)
        found += compare_medicine_passes([m.model_dump() for m in ex.med_mentions], [m.model_dump() for m in reread.med_mentions], poor)
        found += compare_allergy_passes([a.model_dump() for a in ex.allergies], [a.model_dump() for a in reread.allergies], poor)

    def as_record(ex: Extraction, reads: list[dict]) -> dict:
        rec = to_record(ex, scrub, reads, order) | _authored(entry)  # one order for the document, whoever reads it
        if not rec.get("doc_date"):
            header_lines = read.inputs[0].text_layer.splitlines() if read.inputs and read.inputs[0].text_layer else None
            # A photo's name often holds the day it was taken ("IMG_20250314"), which isn't the document's date.
            detected = detect_doc_date(None if entry.kind == IMAGE else entry.path, header_lines, scrub=scrub)
            if detected:
                rec["doc_date"] = detected
        return rec

    def still_second(sent: bool = True) -> None:
        try:
            still(sent=True)
        except UserError as exc:
            raise OwnerChanged(str(exc)) from None

    def read_again() -> dict | None:
        """The second model's record of the same request, taken through the same steps as the first's."""
        request = ask(TranscribeRequest(entry.sha256, tuple(read.inputs), **said), still_second, model=second.transcriber.model, reading=sent_papers.SECOND_MODEL)
        ex = second.read(request, staging_path, entry.doc_id, rep)
        if ex is None:
            return None
        printed: list[dict] = []
        rec = as_record(ex, printed)
        split_pressures(rec, [], printed)
        blank_identity_rows(rec, scrub)  # as the first record's are: Review shows what this one read
        return rec | {"date_reads": printed}

    reads: list[dict] = []
    rec = as_record(ex, reads)
    extra["date_reads"] = reads
    found += stage(
        staging_path, doc_id=entry.doc_id, profile=profile, sha256=entry.sha256, source_kind=entry.source_kind or DIGITAL,
        pages=entry.pages or len(entry.page_kinds), extraction=ex, checks=found, scrub=scrub, model=transcriber.model,
        quality="poor" if poor else "good", extra=extra, record=rec, reading=reading,
    )
    if reading is not None:
        reading.log()
    why: list[str] = []
    if auto_read and reading is None and _maybe_auto_read(
        root, profile, entry.doc_id, staging_path,
        model=transcriber.model, unread=unread, candidates=candidates, wrong=wrong,
        scrub=scrub, machine=machine, why=why,
        **({"read_again": read_again, "second_model": second.transcriber.model} if second is not None else {}),
    ):
        rep.auto_read += 1
    elif why:
        date_settle.note(root, profile, entry.doc_id, why[-1])
    rep.staged += 1
    rep.cached += int(cached)
    rep.lab_rows += len(rows)
    rep.measured_rows += len(measured)
    rep.event_rows += sum(map(len, events.values()))
    rep.family_rows += len(relatives)
    rep.questionnaire_rows += len(others["questionnaires"])
    rep.culture_rows += len(others["cultures"])
    rep.susceptibility_rows += len(others["susceptibilities"])
    rep.symptom_rows += len(ex.symptoms)
    rep.idea_rows += len(ex.ideas)
    rep.poor_pages += len(poor)
    rep.unread_lines += len(lines_left)
    if lines_left:
        rep.checks["line_left_out"] = rep.checks.get("line_left_out", 0) + len(lines_left)
    total_unread = sum(u["count"] for u in unread)
    rep.unread_rows += total_unread
    if total_unread:
        rep.checks["unread_result_row"] = rep.checks.get("unread_result_row", 0) + total_unread
    for kind in [*(c.kind for c in found), *(c["kind"] for c in ideas.author_checks(rec, entry.author, extra["speaker_marks"]))]:
        rep.checks[kind] = rep.checks.get(kind, 0) + 1


def _birth_year(root: Path, profile: str) -> int | None:
    try:
        data = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8"))
        yr = data.get("profiles", {}).get(profile, {}).get("birth_year")
        return yr if isinstance(yr, int) and not isinstance(yr, bool) else None
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None


def _birth_dates(root: Path) -> set[str]:
    try:
        data = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return set()
    return {
        str(info["birth_date"]).strip()
        for info in (data.get("profiles") or {}).values()
        if isinstance(info, dict) and is_iso_day(str(info.get("birth_date") or "").strip())
    }


def _wrong_person(root: Path, profile: str, text: str) -> list[str]:
    return check_wrong_person(text, profile, load_identities(root / "private" / "identities.json"))


def _whose(root: Path, profile: str, lines: list[str], extra: dict, rep: ExtractReport, *, scan: bool = False) -> list[str]:
    """Put into `extra` what the page says about whose it is (whose_paper.py), and count it. Returns something when it
    may be somebody else's, so that nothing of it is read automatically. That it was looked at is kept too: a paper read
    before there was such a look is never read automatically without it."""
    extra[whose_paper.CHECKED] = True
    found = whose_paper.look(lines, profile, whose_paper.people(root), scan=scan)
    wrong = [] if found.own else _wrong_person(root, profile, "\n".join(lines))
    if block := found.staged():
        if not found.like and whose_paper.known(root, profile, found.key):  # said to be theirs on an earlier paper
            extra[whose_paper.FIELD] = block | {"said": whose_paper.MINE}
            return []
        extra[whose_paper.FIELD] = block
    if wrong:
        extra["wrong_person"] = wrong
    if wrong or found.why:
        rep.checks["wrong_person"] = rep.checks.get("wrong_person", 0) + 1
    return [*wrong, *found.why]


def extract_tabular_document(path: Path, entry, profile: str, root: Path, scrub: Scrubber, rep: ExtractReport) -> None:
    """A CSV or TSV lab export matched to a `labs` mapping of its own profile (route A, never sent to Gemini)."""
    from diagnoser import sources

    tables = [t for t in sources.load_profile_tables(root, profile, layout="labs") if sources.matches_file(path, t)]
    if not tables:
        raise UserError("no matching source mapping")
    if len(tables) > 1:
        raise UserError("matches more than one source mapping")
    tbl = tables[0]
    rows, found, encoding, total_lines, latest_day = sources.parse_labs_file(path, tbl, birth_year=_birth_year(root, profile))
    for r in rows:
        if r.get("specimen"):
            r["specimen"] = scrub(r["specimen"])
        if r.get("value_text"):
            r["value_text"] = scrub(r["value_text"])
        if r.get("ref_text"):
            r["ref_text"] = scrub(r["ref_text"])
    record = {
        "doc_type": "lab_export",
        "doc_date": latest_day,
        "mapping": tbl.mapping_id,
        "lab_results": rows,
    }
    staging_path = root / "staging" / profile / f"{entry.doc_id}.json"
    found += stage(
        staging_path, doc_id=entry.doc_id, profile=profile, sha256=entry.sha256, source_kind=TABULAR, pages=None,
        record=record, checks=found, scrub=scrub, lines=total_lines, version=f"tabular-{tbl.mapping_hash}",
        extra={"encoding": encoding},
    )
    rep.staged += 1
    rep.tabular_staged += 1
    rep.lab_rows += len(rows)
    if encoding == "cp1252":
        rep.checks["decoded_as_windows_1252"] = rep.checks.get("decoded_as_windows_1252", 0) + 1
    for c in found:
        rep.checks[c.kind] = rep.checks.get(c.kind, 0) + 1


def _authored(entry) -> dict:
    """The author the owner gave, for the record; nothing while there is none."""
    return {"authored_by": entry.author} if entry.author else {}


def extract_pages_as_note(
    path: Path, entry, profile: str, root: Path, scrub: Scrubber, engine, rep: ExtractReport, personal: textdoc.Masker
) -> None:
    """A PDF or an image the owner keeps on this computer, as one scrubbed note a page, without calling Gemini: a
    digital page's own text, a scan as the local engine reads it."""
    notes, scans = [], 0
    raw_texts: list[str] = []
    with contextlib.closing(each_page(path, entry.page_kinds, entry.picture_format)) as each:
        for n, kind, page in each:
            if kind == DIGITAL:
                lines = page.get_text().split("\n")
            else:
                lines, scans = [" ".join(words) for words in printed_lines({n: scan_words(page, engine)})], scans + 1
            raw_texts.extend(lines)
            if text := scrub("\n".join(personal.lines([line.rstrip() for line in lines]))).strip():
                notes.append({"page": n, "section": "full_text", "text": text})
    if not notes:
        raise UserError("no text could be read on this computer, so there is nothing to keep as a note")
    record: dict = {"doc_type": "other", "notes": notes} | _authored(entry)
    detected = detect_doc_date(None if entry.kind == IMAGE else entry.path, notes[0]["text"].split("\n")[:15], scrub=scrub)
    if detected:
        record["doc_date"] = detected
    extra: dict = {"ocr_engine": f"{getattr(engine, 'name', 'ocr')} {engine.version()}"} if scans else {}
    extra["date_order"] = date_order.work_out(root, profile, entry.doc_id, raw_texts)
    _whose(root, profile, raw_texts, extra, rep, scan=bool(scans))
    found = stage(
        root / "staging" / profile / f"{entry.doc_id}.json", doc_id=entry.doc_id, profile=profile, sha256=entry.sha256,
        source_kind=entry.source_kind or DIGITAL, pages=entry.pages or len(entry.page_kinds), record=record, checks=[],
        scrub=scrub, version=PAGE_NOTE_VERSION,
        extra=extra or None,
    )
    rep.staged += 1
    for c in found:
        rep.checks[c.kind] = rep.checks.get(c.kind, 0) + 1


def extract_text_as_note(
    path: Path, entry, profile: str, root: Path, scrub: Scrubber, rep: ExtractReport
) -> None:
    """A route B document stored locally as one scrubbed note, without calling Gemini."""
    read = textdoc.read_entry(path, entry)
    lines, encoding = read.lines, read.encoding
    order = date_order.work_out(root, profile, entry.doc_id, lines)
    whose: dict = {}
    _whose(root, profile, lines, whose, rep)
    converter = textdoc.converter_version(entry.format)
    # A converter's mark inside a listed name, or a part's cut through one, hides it from the scrubber.
    if entry.format in doclines.VERSIONS or entry.author in PERSONAL or entry.part:
        lines = textdoc.masked_entry(path, entry, textdoc.Masker.from_identities(root / "private" / "identities.json", entry.author in PERSONAL))
    scrubbed = scrub("\n".join(lines))
    note: dict = {"line": 1, "section": "full_text", "text": scrubbed}
    if len(lines) > 1:
        note["line_end"] = len(lines)
    record: dict = {"doc_type": "other", "notes": [note]} | _authored(entry)
    detected = detect_doc_date(None if entry.part else entry.path, scrubbed.split("\n")[:15], scrub=scrub)
    if detected:
        record["doc_date"] = detected
    staging_path = root / "staging" / profile / f"{entry.doc_id}.json"
    extra = {"converter": converter, "encoding": encoding, "uncited_lines": [], "date_order": order} | whose
    found = stage(
        staging_path, doc_id=entry.doc_id, profile=profile, sha256=entry.sha256, source_kind=TEXT, pages=None,
        record=record, checks=[], scrub=scrub, extra=extra, lines=len(lines),
        version=f"text-note-{converter}",
    )
    rep.staged += 1
    rep.text_staged += 1
    if encoding == "cp1252":
        rep.checks["decoded_as_windows_1252"] = rep.checks.get("decoded_as_windows_1252", 0) + 1
    for c in found:
        rep.checks[c.kind] = rep.checks.get(c.kind, 0) + 1


def _text_request(entry, masked: list[str], cleared: sending.Outgoing | None = None) -> TranscribeRequest:
    return TranscribeRequest(
        entry.sha256, (), prompt_version=TEXT_PROMPT_VERSION, text=textdoc.numbered(masked),
        converter=textdoc.converter_version(entry.format),
        **({"author": cleared.author, "approved": cleared.mark} if cleared else {}),
    )


def kept_reply(root: Path, profile: str, entry, model: str, out: sending.Outgoing | None = None) -> str | None:
    """What an earlier send of a document left: "read" (a reply that is used again, free), "refused" (one that was
    paid for and didn't fit) or None. Reads the staging file only. `out` is what a personal one would send now."""
    try:
        staging = json.loads((root / "staging" / profile / f"{entry.doc_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if entry.source_kind == TEXT:
        request = _text_request(entry, [], out)
    else:
        request = TranscribeRequest(entry.sha256, (), **({"author": out.author, "approved": out.mark} if out else {}))
    if transcribe.has_reply(staging, request, model):
        return "read"
    return "refused" if rejected_slots(staging, entry.sha256, (request.prompt_version,), model, out.mark if out else None) else None


def extract_text_document(
    path: Path, entry, profile: str, root: Path, transcriber: Transcriber, scrub: Scrubber, masker: textdoc.Masker, rep: ExtractReport,
    personal: textdoc.Masker, held: str, reading=None, *, machine: str = "desktop",
) -> None:
    """A route B document: its masked, numbered lines to the transcriber, its rows checked against them. `personal`
    masks one the owner or an AI wrote, of which only what the owner approved is sent. `held`: see `extract_document`."""
    from diagnoser import trust

    cleared = sending.require(entry, path, personal)
    read = textdoc.read_entry(path, entry)
    lines, encoding = read.lines, read.encoding
    masked = list(cleared.lines) if cleared else textdoc.masked_entry(path, entry, masker)
    staging_path = root / "staging" / profile / f"{entry.doc_id}.json"
    request = _ask(_text_request(entry, masked, cleared), partial(sending.recheck, root, entry, path, held), root, profile, machine,
                   entry.doc_id, transcriber.model)
    ex, cached = transcribe_cached(transcriber, request, staging_path)
    rows = {t: [r.model_dump() for r in getattr(ex, t)] for t in textdoc.TABLES}
    order = date_order.work_out(root, profile, entry.doc_id, lines, ex, scrub(ex.facility))
    found, uncited = textdoc.check_text(rows, masked, day_first=date_order.day_first(order))
    medicines = _compare_medicines(medicine_lines.check_text, ex.model_dump(), masked, rep, entry.doc_id, headings_only=ex.doc_type in trust.LAB_TYPES or cleared is not None, scrub=scrub)
    found += medicines.checks
    extra = _medicines_left(medicines, rep) | {"checks_run": list(STAGED_CHECKS), "converter": request.converter, "encoding": encoding, "uncited_lines": uncited, "speaker_marks": ideas.shows_speakers(masked), "date_order": order}
    _whose(root, profile, lines, extra, rep)
    reads = []
    rec = to_record(ex, scrub, reads, order) | _authored(entry)
    extra["date_reads"] = reads
    if not rec.get("doc_date"):
        detected = detect_doc_date(None if entry.part else entry.path, masked[:15], scrub=scrub)
        if detected:
            rec["doc_date"] = detected
    found += stage(
        staging_path, doc_id=entry.doc_id, profile=profile, sha256=entry.sha256, source_kind=TEXT, pages=None,
        extraction=ex, checks=found, scrub=scrub, model=transcriber.model, extra=extra, lines=len(lines),
        version=f"{TEXT_PROMPT_VERSION}+{request.converter}+{transcriber.model}", record=rec, reading=reading,
    )
    if reading is not None:
        reading.log()
    rep.staged += 1
    rep.text_staged += 1
    rep.cached += int(cached)
    rep.lab_rows += len(rows["lab_results"])
    rep.measured_rows += len(rows["measurements"])
    rep.event_rows += sum(len(rows[t]) for t in EVENTS)
    rep.family_rows += len(rows["family_history"])
    rep.questionnaire_rows += len(rows["questionnaires"])
    rep.culture_rows += len(rows["cultures"])
    rep.susceptibility_rows += len(rows["susceptibilities"])
    rep.symptom_rows += len(rows["symptoms"])
    rep.idea_rows += len(rows["ideas"])
    rep.uncited_lines += len(uncited)
    if encoding == "cp1252":  # shown on the review screen: the characters may not be what was written
        rep.checks["decoded_as_windows_1252"] = rep.checks.get("decoded_as_windows_1252", 0) + 1
    for kind in [*(c.kind for c in found), *(c["kind"] for c in ideas.author_checks(rec, entry.author, extra["speaker_marks"]))]:
        rep.checks[kind] = rep.checks.get(kind, 0) + 1


def is_staged(root: Path, doc_id: str) -> bool:
    """A staging file holding a record (a transcript cache alone isn't a staged document)."""
    for path in (root / "staging").glob(f"*/{doc_id}.json"):
        try:
            if "record" in json.loads(path.read_text(encoding="utf-8")):
                return True
        except (OSError, ValueError):
            continue
    return False


def taken_out(root: Path, doc_id: str) -> str:
    """The profile a paper was taken out of (not_mine.py) while it is in nobody's records, or "". Its staging file holds the
    version that was checked, which another reading would replace."""
    for path in (root / "staging").glob(f"*/{doc_id}.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("status") == "skipped" and data.get("not_mine"):
            return path.parent.name
    return ""


def has_open_reading(root: Path, doc_id: str) -> bool:
    """A staged local note whose results were read (note_reading.py) and wait for the owner."""
    from diagnoser.review_files import open_reading

    for path in (root / "staging").glob(f"*/{doc_id}.json"):
        try:
            if open_reading(json.loads(path.read_text(encoding="utf-8"))):
                return True
        except (OSError, ValueError):
            continue
    return False


def is_rejected(root: Path, doc_id: str, sha256: str, model: str, approved: str | None = None) -> bool:
    """A staging file keeping a paid reply that was refused (transcribe.py), for this file, model and approval and a prompt this build sends."""
    for path in (root / "staging").glob(f"*/{doc_id}.json"):
        try:
            staging = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(staging, dict) and rejected_slots(staging, sha256, (PROMPT_VERSION, TEXT_PROMPT_VERSION), model, approved):
            return True
    return False


def uses_gemini(entry, text_as_note: bool) -> bool:
    """Whether a run would send this document, once it is cleared: not a table, nor one kept on this computer as a note."""
    return entry.source_kind != TABULAR and not (text_as_note and entry.source_kind == TEXT) and not entry.kept_as_note


def pages_sent(entry, text_as_note: bool = False) -> int:
    """The pages a document sends to Gemini: its pages that aren't blank, one for a text document, none when it stays local."""
    if not uses_gemini(entry, text_as_note):
        return 0
    if entry.source_kind == TEXT:
        return 1
    return sum(1 for k in entry.page_kinds if k != BLANK)


def second_pages(entry, text_as_note: bool = False) -> int:
    """The pages a second model may be sent: a digital document's from a clinic or a lab. Whether it needs them shows only
    once the first model has read it, so this is the most, not a forecast."""
    return pages_sent(entry, text_as_note) if entry.source_kind == DIGITAL and entry.author == "provider" else 0


def too_long(entry, ceiling: int, text_as_note: bool = False) -> bool:
    """A PDF or image with more pages than the ceiling, blank ones included: refused, for the owner to split.

    The run's own ceiling counts only the pages it sends (`pages_sent`)."""
    if entry.source_kind == TEXT or not uses_gemini(entry, text_as_note):
        return False
    return (entry.pages if entry.pages is not None else len(entry.page_kinds)) > ceiling


def split_reason(ceiling: int) -> str:
    return f"over {ceiling} pages; split it into files of {ceiling} pages or fewer"


def page_ceiling(cfg) -> int:
    return getattr(cfg, "extract_page_ceiling", EXTRACT_PAGE_CEILING)


def estimate(pages: int) -> str:
    """The cost of sending `pages` pages, as a range of US dollars: an estimate, never a price."""
    low, high = PAGE_COST_USD
    return f"about ${pages * low:.2f} to ${pages * high:.2f}"


PROBE_TEXT = "Synthetic probe page. Sample Laboratory. Test Panel. Example Analyte 1.0 unit (reference 0.5 - 1.5)."


def probe_request() -> TranscribeRequest:
    """One synthetic page, made in memory: nothing is read from a data root or a raw root."""
    import hashlib

    from diagnoser.pdflib import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), PROBE_TEXT, fontsize=11)
    image = page.get_pixmap(dpi=100).tobytes("png")
    doc.close()
    return TranscribeRequest(
        sha256=hashlib.sha256(image).hexdigest(), pages=(PageInput(1, image, PROBE_TEXT),), prompt_version=PROMPT_VERSION,
    )


def probe(transcriber: Transcriber) -> list[str]:
    """Send one synthetic page with the real configuration; the lines to print. Nothing is cached or written.

    Raises `GeminiError` when Gemini gave no answer at all (a timeout, the network, its own trouble)."""
    model = getattr(transcriber, "model", None) or "unknown model"
    note = ""
    try:
        transcriber.transcribe(probe_request())
    except transcribe.GeminiError as exc:
        if exc.code is None or exc.unavailable:
            raise
        return [f"rejected: {exc.code} ({exc.kind}); model {model}."]
    except transcribe.RejectedReply:
        note = " The reply did not fit the extraction contract, which a probe does not need."
    used = (getattr(transcriber, "usage", None) or [{}])[-1]
    lines = [f"accepted; model {model}.{note}",
             f"Tokens: prompt {used.get('prompt', 0)}, output {used.get('output', 0)}, thinking {used.get('thinking', 0)}."]
    if used.get("thinking"):
        lines.append("The model thinks by default: thinking tokens are billed as output, so the per-page cost estimate may be low.")
    else:
        lines.append("No thinking tokens were reported.")
    return lines


REJECTED_SKIP = "Gemini was paid once; its reply didn't fit; name the doc_id to send it again"


class Batch:
    """The documents a run goes through, in order, and why it skips one before reading its file.

    `run_extract` and `dry_run` share it, so a dry run counts exactly the documents a real run would send.
    `model` is the transcriber's, or None when there is none.
    `promised` maps each document that may be read to how it goes (`sending.way`): the ones a page named and checked.
    Any other, or one that would go another way by its turn, is skipped. Naming them so doesn't read any again.
    A run without a page's promise holds what it sends to what held when it began (`hold`).
    `again`: the page's button to send papers again whose paid reply couldn't be used, as naming them does."""

    def __init__(self, cfg, model: str | None, doc_ids=None, *, text_as_note=False, file_types=None, limit=None, reading=None, promised=None, again=False):
        self.root = root = cfg.data_root
        self.again = again
        self.reading = reading  # note_reading.Reading: the one named document is a local note, verified or not
        self._listed: tuple[bytes | None] | None = None  # what `read_lists` last read
        self.inv = Inventory.load_or_empty(root / "private" / "inventory.json")
        self.owners = root_owners(root)
        self.promised = promised
        self.on_page = promised is not None
        self.named = bool(doc_ids) and promised is None
        self.model = model
        self.text_as_note = text_as_note
        self.second = pair_ready(cfg, model)
        self.ceiling = page_ceiling(cfg)
        wanted = list(doc_ids) if doc_ids is not None else sorted(self.inv.entries)
        if doc_ids is None and (file_types is not None or limit is not None):
            wanted = [d for d in wanted if self._ready(d)]
        if file_types is not None:
            wanted = [d for d in wanted if (e := self.inv.entries.get(d)) is not None and _matches_file_types(e, file_types)]
        if limit is not None:
            if limit < 0:
                raise UserError("Extract batch limit must be positive.")
            wanted = sorted(wanted, key=self.pages)[:limit]  # smallest first, so a test batch stays a small one
        self.wanted = wanted
        # The filters leave these out of `wanted`; a run still says how many pictures wait for the owner.
        self.waiting_pictures = [
            d for d, e in sorted(self.inv.entries.items()) if e.undecided_picture and not e.missing
        ] if doc_ids is None and (file_types is not None or limit is not None) else []
        # So do the documents whose author, or whose go-ahead, is still to come.
        self.waiting_sending = [
            (d, why) for d in sorted(self.inv.entries)
            if self._ready(d, cleared=False) and (why := self._not_cleared(self.inv.entries[d])) in sending.WAITING
        ] if doc_ids is None and (file_types is not None or limit is not None) else []

    def read_lists(self) -> None:
        """The privacy list as it is now: the scrubber, and the maskers of a clinic's text and of a personal document.
        Built again only when the file changed."""
        path = self.root / "private" / "identities.json"
        raw = path.read_bytes() if path.exists() else None
        if self._listed is not None and self._listed == (raw,):
            return
        self.scrub = Scrubber.from_identities(path)
        self.masker = textdoc.Masker.from_identities(path)
        self.personal = textdoc.Masker.from_identities(path, personal=True)
        self._listed = (raw,)

    def refresh(self, doc_id: str) -> str | None:
        """Take in what the owner did on the page since the run began, right before a document is read: who wrote it,
        whether it may go, the privacy list. Why it is skipped now, or None."""
        try:
            now = Inventory.load_or_empty(self.root / "private" / "inventory.json").entries.get(doc_id)
            self.owners = root_owners(self.root)
            self.read_lists()
        except (UserError, OSError):
            return "the inventory or your privacy list couldn't be read; run it again"
        if now is None:
            return "not in the inventory"
        stayed = not uses_gemini(self.inv.entries[doc_id], self.text_as_note)
        self.inv.entries[doc_id] = now
        if stayed and uses_gemini(now, self.text_as_note):  # its pages weren't in the count the owner confirmed
            return sending.CHANGED_MEANWHILE
        return self.skip_reason(doc_id)

    def way(self, doc_id: str) -> str:
        entry = self.inv.entries[doc_id]
        return sending.way(entry, profile_of(entry, self.owners), self.masker.version)

    def hold(self, doc_ids: list[str]) -> None:
        """With no page's promise: whatever goes to Gemini goes as it would have when the run began, or not at all.
        Two changes are taken in at a document's turn, since neither sends more: a longer privacy list, and the word that
        it stays here. From its turn on, the privacy list is held too (`sending.recheck`)."""
        if self.promised is None:
            self.promised = {d: self.way(d) for d in doc_ids if uses_gemini(self.inv.entries[d], self.text_as_note)}

    def _held(self, doc_id: str) -> bool:
        """Whether the document still goes as it was held to."""
        if self.promised is None:
            return True
        held, sent = self.promised.get(doc_id), uses_gemini(self.inv.entries[doc_id], self.text_as_note)
        if self.on_page:
            return held is not None and sending.same_way(held, self.way(doc_id), sent)
        return held is None or not sent or sending.same_way(held, self.way(doc_id), sent=False)

    def _not_cleared(self, entry) -> str | None:
        """What the owner has yet to say, or said against, before this document is read (sending.py)."""
        if entry.left_out:
            return sending.LEFT_OUT
        return sending.undecided(entry) if uses_gemini(entry, self.text_as_note) else None

    def pages(self, doc_id: str) -> int:
        entry = self.inv.entries.get(doc_id)
        return pages_sent(entry, self.text_as_note) if entry is not None else 0

    def second_pages(self, doc_id: str) -> int:
        entry = self.inv.entries.get(doc_id)
        return second_pages(entry, self.text_as_note) if self.second and entry is not None else 0

    def _ready(self, doc_id: str, cleared: bool = True) -> bool:
        entry = self.inv.entries.get(doc_id)
        return not (
            entry is None
            or entry.missing
            or entry.problem
            or not entry.is_document
            or entry.source_kind not in (*EXTRACTABLE, TEXT, TABULAR)
            or any((self.root / "verified").glob(f"*/{doc_id}.json"))
            or is_staged(self.root, doc_id)
            or (self.model is not None and uses_gemini(entry, self.text_as_note)
                and is_rejected(self.root, doc_id, entry.sha256, self.model, entry.approved))
            or too_long(entry, self.ceiling, self.text_as_note)
            or (cleared and self._not_cleared(entry) is not None)
        )

    def skip_reason(self, doc_id: str) -> str | None:
        """Why the run skips a document before reading its file, or None when it goes on to read it."""
        root, entry = self.root, self.inv.entries.get(doc_id)
        if entry is None:
            return "not in the inventory"
        if self.reading is None:
            if any((root / "verified").glob(f"*/{doc_id}.json")):
                return ALREADY_VERIFIED
            if self.named and (who := taken_out(root, doc_id)):
                return f"taken out of {who}'s records as somebody else's; put it back or file it under its owner on Review first"
            if self.named and is_deleted(root, doc_id):
                return "deleted for good, so it isn't read again"
            if self.named and has_open_reading(root, doc_id):
                return "results read from its note wait on Review; verify them or set the reading aside there"
        if not self.named and is_staged(root, doc_id):
            return ALREADY_STAGED
        if entry.kind == IMAGE and not entry.is_document and not entry.missing:
            return UNDECIDED_PICTURE if entry.undecided_picture else DECLINED_PICTURE
        if entry.problem == TOO_LARGE and not entry.missing:
            return "a picture or a text that is too large, or a file of too many pages; save it smaller, or split it"
        if entry.missing or entry.problem or not entry.is_document:
            return "not a readable document"
        if entry.source_kind not in (*EXTRACTABLE, TEXT, TABULAR):
            return "every page is blank" if entry.source_kind == BLANK else "pages not classified; run the inventory again"
        if (
            not self.named and not self.again and self.model is not None and uses_gemini(entry, self.text_as_note)
            and is_rejected(root, doc_id, entry.sha256, self.model, entry.approved)
        ):
            return REJECTED_SKIP
        if too_long(entry, self.ceiling, self.text_as_note):
            return split_reason(self.ceiling)
        if entry.left_out:  # nobody has to say whose it is
            return sending.LEFT_OUT
        if profile_of(entry, self.owners) is None:
            return "no profile yet; assign it on the page"
        if (why := self._not_cleared(entry)) is not None:
            return why
        if not self._held(doc_id):
            return sending.NOT_AS_SHOWN if self.on_page else sending.CHANGED_MEANWHILE
        return None


@dataclass
class DryRun:
    """What a run would send, counted before it sends anything."""

    documents: int = 0  # documents that would go to Gemini
    pages: int = 0  # the pages they send, `second_pages` included
    second_pages: int = 0  # the most pages that go again, to the second model
    second_model: str = ""  # that model, when a run would use it
    local: int = 0  # documents staged on this computer without Gemini: mapped tables, text kept as notes
    ceiling: int = EXTRACT_PAGE_CEILING
    skipped: dict[str, int] = field(default_factory=dict)  # reason -> count
    send_ids: list[str] = field(default_factory=list)  # the documents that would go to Gemini
    new_copy_ids: list[tuple[str, str]] = field(default_factory=list)  # (doc_id, the read doc_id it looks like a new copy of); a warning only

    @property
    def new_copies(self) -> int:
        return len(self.new_copy_ids)

    @property
    def over(self) -> bool:
        return self.pages > self.ceiling

    @property
    def estimate(self) -> str:
        return estimate(self.pages)


def dry_run(cfg, model: str | None, doc_ids=None, *, text_as_note=False, file_types=None, limit=None) -> DryRun:
    """Count the documents and pages a run with these arguments would send to Gemini; sends and writes nothing.

    A named document already staged is counted, though its reply may come from the cache: the count is an upper bound."""
    batch = Batch(cfg, model, doc_ids, text_as_note=text_as_note, file_types=file_types, limit=limit)
    out = DryRun(ceiling=batch.ceiling, second_model=batch.second)
    if batch.waiting_pictures:
        out.skipped[UNDECIDED_PICTURE] = len(batch.waiting_pictures)
    for _, why in batch.waiting_sending:
        out.skipped[why] = out.skipped.get(why, 0) + 1
    personal = textdoc.Masker.from_identities(batch.root / "private" / "identities.json", personal=True)
    for doc_id in batch.wanted:
        reason = batch.skip_reason(doc_id)
        entry = batch.inv.entries.get(doc_id)
        if reason is None:
            base = cfg.raw_roots.get(entry.root)
            if (path := locate(base, entry.path) if base else None) is None:
                reason = "file not found; run the inventory again"
            elif uses_gemini(entry, text_as_note):
                reason = sending.blocked(entry, path, personal)
        if reason is not None:
            out.skipped[reason] = out.skipped.get(reason, 0) + 1
        else:
            if uses_gemini(entry, text_as_note):
                out.documents += 1
                out.send_ids.append(doc_id)
                out.pages += batch.pages(doc_id) + batch.second_pages(doc_id)
                out.second_pages += batch.second_pages(doc_id)
            else:
                out.local += 1
            original = read_original(batch.root, entry)
            if original is not None and not is_read(batch.root, doc_id):
                out.new_copy_ids.append((doc_id, original))
    return out


NEW_COPY_LIST_CAP = 20


def new_copy_lines(dr: DryRun, *, dry: bool = True) -> list[str]:
    """The documents in a run that look like new copies of ones already read, as doc_ids only (never a file name).

    `dry` is the dry run's wording; a real run is already under way, so its advice is for next time."""
    if not dr.new_copy_ids:
        return []
    which = "of these" if dr.pages else "in this run"  # a run that sends no page prints no "Sending" line to point back to
    leave = (
        "to leave them out, name the doc_ids you do want."
        if dry
        else "to leave them out, cancel (Ctrl+C) and name the doc_ids you do want next time."
    )
    lines = [
        f"  {dr.new_copies} {which} look like new copies of documents already read (a re-saved or re-downloaded file). "
        f"Nothing is skipped; {leave}"
    ]
    lines += [f"    {new} looks like a new copy of {old}" for new, old in dr.new_copy_ids[:NEW_COPY_LIST_CAP]]
    if dr.new_copies > NEW_COPY_LIST_CAP:
        lines.append(f"    +{dr.new_copies - NEW_COPY_LIST_CAP} more")
    return lines


def doubted_lines(doc_ids: list[str], *, dry: bool = True) -> list[str]:
    """The documents that would go to Gemini though they may be somebody else's, as doc_ids only. A notice: only the page asks."""
    if not doc_ids:
        return []
    leave = "to leave them out, name the doc_ids you do want" if dry else "to leave them out, cancel (Ctrl+C) and name the doc_ids you do want"
    lines = [f"  {len(doc_ids)} of these may be somebody else's: the name or birth date printed on them isn't that of the person they are "
             f"down as. Nothing is skipped; {leave}, or read them from the page, which asks first."]
    lines += [f"    {d}" for d in doc_ids[:NEW_COPY_LIST_CAP]]
    if len(doc_ids) > NEW_COPY_LIST_CAP:
        lines.append(f"    +{len(doc_ids) - NEW_COPY_LIST_CAP} more")
    return lines


def second_line(dr: DryRun) -> list[str]:
    """What the page count says about the second model; nothing when it isn't sent any."""
    if not dr.second_pages:
        return []
    return [f"  Up to {dr.second_pages} of those pages may go to the second model ({dr.second_model}), which reads a lab report again when a "
            "result on it can't be checked. The estimate takes one price a page for both models; another model can cost more."]


def dry_run_lines(dr: DryRun) -> list[str]:
    low, high = PAGE_COST_USD
    lines = [
        f"Nothing sent. {dr.documents} document(s) would go to Gemini, {dr.pages} page(s) in all: "
        f"{estimate(dr.pages)} (an estimate, at ${low:.2f} to ${high:.2f} a page).",
        *second_line(dr),
    ]
    if dr.local:
        lines.append(f"  {dr.local} document(s) would be staged on this computer without Gemini.")
    lines += new_copy_lines(dr)
    if dr.skipped:
        lines.append("  Skipped: " + ", ".join(f"{n} ({k})" for k, n in sorted(dr.skipped.items())) + ".")
    if dr.over:
        lines.append(f"  That is over this machine's ceiling of {dr.ceiling} pages (machine.toml [extract] page_ceiling): "
                     "a run asks first, and `--yes` goes ahead.")
    return lines
GEMINI_ERRORS_IN_A_ROW = 3  # documents in a row Gemini is unavailable for (not a refused request) before the run stops


def stop_message(err: transcribe.GeminiError | None) -> str:
    """Why the run stopped, in plain words: a rejected key, a used-up quota, or Gemini unavailable."""
    if err is not None and err.kind == transcribe.KEY_REJECTED:
        return (f"Stopped: {transcribe.KEY_REJECTED}. Gemini refused the API key (HTTP {err.code}); "
                "the owner stores a new one with `uv run diagnoser set-gemini-key`.")
    if err is not None and err.kind == transcribe.QUOTA_REACHED:
        return f"Stopped: {transcribe.QUOTA_REACHED} (HTTP {err.code}). Try again once Gemini's quota resets."
    return f"Stopped: {transcribe.UNAVAILABLE} ({GEMINI_ERRORS_IN_A_ROW} Gemini errors in a row)."


def _log_usage(rep: ExtractReport, doc_id: str, calls: list[dict]) -> None:
    if not calls:
        return
    total = {k: sum(int(c.get(k, 0)) for c in calls) for k in ("prompt", "output", "thinking")}
    for k, n in total.items():
        rep.tokens[k] = rep.tokens.get(k, 0) + n
    rep.usage.append(
        f"{doc_id}: {len(calls)} Gemini call(s), {total['prompt']} prompt, {total['output']} output, {total['thinking']} thinking token(s)"
    )


def make_engine():
    """The local OCR engine for scans; its models load on the first page it reads."""
    return ocr.RapidOCREngine()


def _matches_file_types(entry, file_types) -> bool:
    wanted = {str(t).strip().lower() for t in file_types if str(t).strip()}
    if not wanted or "all" in wanted:
        return True
    sk = entry.source_kind
    if ("pdf" in wanted or "image" in wanted) and sk in EXTRACTABLE:
        return True
    if "text" in wanted and sk == TEXT:
        return True
    if ("csv" in wanted or "tabular" in wanted) and sk == TABULAR:
        return True
    return sk in wanted


def run_extract(
    cfg,
    transcriber: Transcriber | None,
    doc_ids: list[str] | None = None,
    on_error=None,
    engine=None,
    *,
    text_as_note: bool = False,
    file_types=None,
    limit: int | None = None,
    on_progress=None,
    cancel=None,
    reading=None,
    second_transcriber: Transcriber | None = None,
    promised: dict[str, str] | None = None,
    again: bool = False,
    decide_waiting: bool = True,
) -> ExtractReport:
    """Extract the given documents (again, if already staged), or every inventoried one not yet staged or verified.

    `engine` is the local OCR engine for scans: RapidOCR unless a test hands in another.
    With `text_as_note=True`, text, Word and web-page files are staged locally as scrubbed notes without calling Gemini.
    `reading` (note_reading.Reading) reads its one local note for results; only the page's confirm screen makes one.
    `promised` holds the run to the documents a page named, each going as it said (Batch); `again` sends the ones among them
    whose earlier reply couldn't be used.
    `second_transcriber` is the owner's second model; it is used only once it and `transcriber` have passed the reading test.
    `on_progress(tried, total, read)`: a paper that was tried isn't always one that was read.
    `decide_waiting`: first decide again on the reports that waited for a reason that may have gone (`date_settle.decide_again`),
    with no model asked; they count as read automatically.
    """
    from diagnoser import date_settle

    root = cfg.data_root
    engine = engine or make_engine()
    machine = str(getattr(cfg, "machine_id", "desktop"))
    rep = ExtractReport()
    if decide_waiting and (doc_ids is None or promised is not None):  # a run the owner started, not one for named documents
        rep.auto_read += len(date_settle.decide_again(root, cfg))
    batch = Batch(cfg, transcriber.model if transcriber is not None else None, doc_ids,
                  text_as_note=text_as_note, file_types=file_types, limit=limit, reading=reading, promised=promised, again=again)
    inv, wanted, skip_reason = batch.inv, batch.wanted, batch.skip_reason
    batch.read_lists()
    for doc_id in batch.waiting_pictures:
        rep.skip(doc_id, UNDECIDED_PICTURE)
    for doc_id, why in batch.waiting_sending:
        rep.skip(doc_id, why)

    to_read: list[str] = []
    for doc_id in wanted:
        if (reason := skip_reason(doc_id)) is not None:
            rep.skip(doc_id, reason)
        else:
            to_read.append(doc_id)
    batch.hold(to_read)

    total = rep.to_read = len(to_read)
    if on_progress is not None:
        on_progress(0, total, 0)
    if cancel is not None and hasattr(transcriber, "cancel"):
        transcriber.cancel = cancel  # Gemini checks it between attempts too
    second = None
    if second_transcriber is not None and batch.second and second_transcriber.model == batch.second:
        second = SecondReader(second_transcriber, cancel, on_error)
        if cancel is not None and hasattr(second_transcriber, "cancel"):
            second_transcriber.cancel = cancel
    # Counted for the second model when the run began. One whose author changes to a clinic later isn't in the estimate.
    counted_twice = {d for d in to_read if batch.second_pages(d)}
    in_a_row = 0  # documents in a row that Gemini was unavailable for (500/503 after retries, a timeout, the network)
    logged: set[tuple[str, int | None]] = set()  # one traceback per kind of Gemini error, not one per document

    def waiting(after: int) -> int:
        """The documents after `after` that the loop would have gone on to read: what a stop leaves for the next run.
        The others are skipped with their reason, as the loop would have done."""
        left = 0
        for d in to_read[after + 1:]:
            if (reason := skip_reason(d)) is None:
                left += 1
            else:
                rep.skip(d, reason)
        return left

    for idx, doc_id in enumerate(to_read):
        if cancel is not None and cancel.is_set():
            rep.cancelled = True
            break
        if (reason := skip_reason(doc_id) or batch.refresh(doc_id)) is not None:
            rep.skip(doc_id, reason)
        else:
            entry, scrub = inv.entries[doc_id], batch.scrub
            profile = profile_of(entry, batch.owners)
            base = cfg.raw_roots.get(entry.root)
            path = locate(base, entry.path) if base else None
            if path is None:
                rep.skip(doc_id, "file not found; run the inventory again")
            elif sha256_file(path) != entry.file_sha256:
                rep.skip(doc_id, sending.FILE_CHANGED)
            else:
                readers = [transcriber, *([second.transcriber] if second else [])]
                paid = [len(getattr(r, "usage", None) or []) for r in readers]
                failed: transcribe.GeminiError | None = None
                try:
                    if entry.source_kind == TEXT:
                        if (text_as_note or entry.kept_as_note) and reading is None:
                            extract_text_as_note(path, entry, profile, root, scrub, rep)
                        else:
                            if transcriber is None:
                                raise UserError("a Gemini API key is needed to structure text, Word and web-page files (or use --text-as-note)")
                            extract_text_document(path, entry, profile, root, transcriber, scrub, batch.masker, rep, batch.personal, batch.way(doc_id), reading, machine=machine)
                    elif entry.source_kind == TABULAR:
                        extract_tabular_document(path, entry, profile, root, scrub, rep)
                    elif entry.kept_as_note:
                        extract_pages_as_note(path, entry, profile, root, scrub, engine, rep, batch.personal)
                    else:
                        if transcriber is None:
                            raise UserError("a Gemini API key is needed for PDFs and scanned images")
                        extract_document(
                            path, entry, profile, root, transcriber, scrub, engine, rep, batch.personal, batch.way(doc_id),
                            auto_read=bool(getattr(cfg, "auto_read_digital_labs", False)),
                            machine=machine,
                            second=second if doc_id in counted_twice else None,
                            reading=reading,
                        )
                except transcribe.Cancelled:
                    rep.cancelled = True
                except transcribe.GeminiError as exc:
                    failed = exc
                except UserError as exc:
                    rep.skip(doc_id, str(exc))
                except AssertionError:  # the tests' network and client guards must stop the run
                    raise
                except Exception as exc:  # a PDF or other failure skips this document, not the run
                    log = f", traceback in {on_error(exc)}" if on_error else ""
                    rep.skip(doc_id, f"failed ({type(exc).__name__}{log}); run it again by doc_id")
                _log_usage(rep, doc_id, [u for r, n in zip(readers, paid, strict=False) for u in (getattr(r, "usage", None) or [])[n:]])
                if rep.cancelled:
                    break
                if failed is None:
                    in_a_row = 0
                else:
                    rep.unanswered[failed.kind] = rep.unanswered.get(failed.kind, 0) + 1
                    if on_error and (failed.kind, failed.code) not in logged:  # Gemini's own words, once per kind
                        logged.add((failed.kind, failed.code))
                        rep.problems.append(f"{failed}: Gemini's answer in {on_error(failed.__cause__ or failed)}")
                    if failed.stops:  # this document and the rest wait for the next run
                        rep.stopped, rep.left = stop_message(failed), 1 + waiting(idx)
                        break
                    rep.skip(doc_id, str(failed))
                    if failed.unavailable:  # a request Gemini refuses (400) fails only its own document
                        in_a_row += 1
                    if in_a_row >= GEMINI_ERRORS_IN_A_ROW:
                        rep.stopped, rep.left = stop_message(None), waiting(idx)
                        break
        if on_progress is not None:
            on_progress(idx + 1, total, rep.staged)
    return rep


NOT_KEPT = "no reply is kept on this computer for it, so nothing was sent"


class KeptReplies:
    """A transcriber that sends nothing: `transcribe_cached` takes the reply this computer kept, and anything else is
    refused before it goes, so nothing is paid (`redo_from_kept`)."""

    def __init__(self, model: str):
        self.model = model
        self.usage: list[dict[str, int]] = []

    def prepare(self) -> None:
        raise UserError(NOT_KEPT)

    def transcribe(self, request: TranscribeRequest) -> dict:
        raise UserError(NOT_KEPT)


class _NoOcr:
    """The local engine of a run that reads digital pages only: never asked."""

    name = "none"

    def version(self) -> str:
        return "none"

    def read(self, image: bytes) -> list[Word]:
        raise UserError("a scanned page isn't checked again here")


def redo_from_kept(cfg, doc_id: str, model: str) -> bool:
    """Make every check of a staged digital document again, from its original file on this computer and the reply `model`
    gave that is kept for it, and decide on auto-read again (`date_settle.decide`). No model is asked. False when it
    couldn't be done: the file is gone or changed, it isn't digital, no reply is kept for it, or the owner has said
    something against reading it since."""
    try:
        entry = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id)
    except (UserError, OSError, ValueError):
        return False
    if entry is None or entry.source_kind != DIGITAL or any(kind not in (DIGITAL, BLANK) for kind in entry.page_kinds or ()):
        return False
    rep = run_extract(cfg, KeptReplies(model), [doc_id], engine=_NoOcr(), decide_waiting=False)
    return rep.staged == 1 and not rep.skipped and not rep.unanswered


def second_summary(rep: ExtractReport) -> str:
    """What came of the second model's readings, in one or two sentences."""
    said = [f"{rep.second_read} document(s) also read by the second model."] if rep.second_read else []
    if rep.second_failed:
        said.append(f"The second model couldn't read {rep.second_failed} document(s), so the results that needed it wait in Review.")
    if rep.second_same:
        said.append("Gemini answered for the second model with the one Diagnoser already reads with, so the results that needed "
                    "a second opinion wait in Review. Name a different model on Setup, under Auto-read.")
    return " ".join(said)


def summary(rep: ExtractReport) -> list[str]:
    lines = [f"Staged {rep.staged} document(s) ({rep.cached} from the cache), {rep.rows_read()}."]
    if rep.staged:
        pdf_n = rep.staged - rep.text_staged - rep.tabular_staged
        tail = f", {rep.tabular_staged} mapped table" if rep.tabular_staged else ""
        lines.append(f"  By route: {pdf_n} PDF or image, {rep.text_staged} text, Word or web page{tail}.")
    if rep.poor_pages:
        lines.append(f"  {rep.poor_pages} poor scan page(s) extracted twice.")
    if second_summary(rep):
        lines.append("  " + second_summary(rep))
    if rep.uncited_lines:
        lines.append(f"  {rep.uncited_lines} line(s) of text documents hold a number that no row cites.")
    if rep.unread_lines:
        lines.append(f"  {rep.unread_lines} printed line(s) that look like a result weren't read. Review shows them.")
    if rep.unread_medicines:
        lines.append(f"  {rep.unread_medicines} printed line(s) didn't match what was read of medicines and allergies. Review shows them, to compare with the paper.")
    if rep.unread_rows:
        lines.append(f"  {rep.unread_rows} results-table row(s) on PDF or scan pages hold a number that no row read.")
    if rep.checks:
        lines.append("  Checks for review: " + ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in sorted(rep.checks.items())) + ".")
    if rep.tokens:
        t = rep.tokens
        lines.append(
            f"  Gemini tokens: {t.get('prompt', 0)} prompt, {t.get('output', 0)} output, {t.get('thinking', 0)} thinking; per document in the log."
        )
    if rep.skipped:
        lines.append("  Skipped: " + ", ".join(f"{n} ({k})" for k, n in sorted(rep.skipped.items(), key=lambda kv: kv[0])) + ".")
    if rep.stopped:
        lines.append(f"{rep.stopped} {rep.left} document(s) left waiting for the next run.")
    return lines
