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
import hashlib
import json
import math
import re
import secrets
import sqlite3
import tomllib
import unicodedata
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from diagnoser.checks import comparator, is_number, measured_fields, parse_range, signed_number, to_number
from diagnoser import cultures, date_order, doclines, family, ideas, left_out, markdown_view, measurements, medicine_lines, pictures, questionnaires, rowkey, typed_over, whose_paper
from diagnoser.dates import date_precision, day_words, is_ahead, is_iso_day, normalize_compact_date, normalize_valid_compact_date, resolve_date_form
from diagnoser.errors import UserError
from diagnoser.events import append as append_event
from diagnoser.inventory import PERSONAL, Inventory, is_marker, read_original
from diagnoser.layout import DOC_ID, PROFILE, is_junk
from diagnoser.pages import IMAGE, LINE_KINDS, TABULAR, TEXT
from diagnoser.paths import atomic_write_text
from diagnoser.place import place
from diagnoser.records import AUTHORED_KINDS, AUTHORS, HAPPENED, check_document
from diagnoser.regimen import CONTEXTS as _CONTEXTS
from diagnoser.regimen import POSITIONAL_KEYS as _POSITIONAL_KEYS
from diagnoser.scrub import FIELDS as SCRUB_FIELDS, MASK, Scrubber, load_identities, name_parts

LAB_FIELDS = ("analyte_raw", "value_raw", "unit_raw", "ref_text", "flag", "collected_at")
DOC_FIELDS = ("doc_type", "doc_date", "authored_by")
# table -> (form prefix, heading, the fields the owner confirms). A form key is `<prefix>-<row>-<field>`.
OTHER_TABLES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "measurements": ("meas", "Measurements", ("name", "value_raw", "unit_raw", "site", "method", "measured_at", "ref_text", "flag", "section", "kind", "setting", "position")),
    "conditions": ("cond", "Conditions", ("label", "icd10", "status", "onset")),
    "allergies": ("allergy", "Allergies", ("substance", "certainty", "reaction", "severity", "basis")),
    "imaging_studies": ("img", "Imaging studies", ("modality", "region", "impression", "incidental")),
    "notes": ("note", "Notes", ("section", "text")),
    "follow_ups": ("fu", "Follow-ups", ("text", "due_by")),
    "med_mentions": ("med", "Medications named", ("name_raw", "dose_raw", "sig_raw", "context")),
    "immunizations": ("imm", "Vaccinations", ("vaccine", "status", "given_at", "dose", "manufacturer", "site", "given_where", "cvx")),
    "procedures": ("proc", "Procedures", ("name", "status", "done_at", "site", "side", "findings", "outcome", "specimen", "diagnosis", "grade", "margin",
                                          "code", "code_system")),
    "family_history": ("fam", "Family history", ("relation", "condition", "status", "onset_age", "death_age", "detail")),
    "questionnaires": ("quest", "Questionnaires", ("instrument", "subscale", "score_raw", "score_max", "severity", "answered_at")),
    "cultures": ("cult", "Cultures", ("organism", "growth", "result", "test", "specimen", "collected_at", "isolate")),
    "susceptibilities": ("susc", "Antibiotics tested", ("organism", "antibiotic", "value_raw", "unit_raw", "result", "method", "specimen", "collected_at", "isolate")),
    "symptoms": ("symp", "Symptoms", ("title", "body_site", "status", "onset", "ended", "course", "triggers", "relief", "treatment_tried", "detail")),
    "ideas": ("idea", "Ideas, not facts", ("label", "kind", "raised_by", "ruled_out_by", "detail")),
}
FIELD_LABELS = {
    "label": "Condition", "icd10": "ICD-10", "status": "Status", "onset": "Onset", "substance": "Substance",
    "reaction": "Reaction", "severity": "Severity", "basis": "Basis", "modality": "Modality",
    "region": "Region", "impression": "Impression", "incidental": "Incidental finding", "section": "Section",
    "text": "Text", "due_by": "Due by",
    "name": "Measure", "value_raw": "Value", "unit_raw": "Unit", "site": "Region or organ", "method": "Device or method",
    "measured_at": "Measured on", "ref_text": "Range", "flag": "Flag", "kind": "Kind",
    "name_raw": "Medication", "dose_raw": "Dose", "sig_raw": "How taken", "context": "Where named",
    "setting": "Taken at", "position": "Position",
    "vaccine": "Vaccine", "given_at": "Given on", "dose": "Dose number", "manufacturer": "Manufacturer", "given_where": "Given at", "cvx": "CVX code",
    "done_at": "Done on", "side": "Side", "findings": "Findings", "outcome": "Outcome", "specimen": "Specimen", "diagnosis": "Pathology diagnosis",
    "grade": "Grade", "margin": "Margin", "code": "Code", "code_system": "Code system",
    "relation": "Relative", "condition": "Illness", "onset_age": "Age when it began", "death_age": "Age at death, if from this", "detail": "Detail",
    "instrument": "Questionnaire", "subscale": "Part, if not the total", "score_raw": "Score", "score_max": "Out of, if printed", "answered_at": "Filled in on",
    "organism": "Organism", "growth": "Amount grown", "result": "Result in words", "test": "Culture", "collected_at": "Collected on", "isolate": "Isolate number",
    "antibiotic": "Antibiotic",
    "certainty": "How sure", "title": "Symptom", "body_site": "Where in the body", "ended": "Ended", "course": "How it has gone",
    "triggers": "What brings it on", "relief": "What eases it", "treatment_tried": "What was tried",
    "raised_by": "Raised by", "ruled_out_by": "Ruled out by",
}
# Where a table's column needs other words than the same column elsewhere.
_OWN_LABELS = {"procedures": {"name": "Procedure", "site": "Body site"}, "immunizations": {"site": "Body site"}, "family_history": {"status": "Has it"},
               "questionnaires": {"severity": "Severity, only if printed"},
               "susceptibilities": {"value_raw": "MIC or zone", "result": "S, I, R, SDD or NS", "method": "Method"},
               "symptoms": {"status": "Now", "onset": "Began"}, "ideas": {"label": "Idea", "kind": "What it is", "detail": "Reason given"}}
LONG_FIELDS = frozenset({"impression", "incidental", "text", "findings", "diagnosis"})
_REQUIRED = {"conditions": "label", "allergies": "substance", "notes": "text", "follow_ups": "text", "med_mentions": "name_raw", "measurements": "name",
             "immunizations": "vaccine", "procedures": "name", "family_history": "condition", "questionnaires": "instrument", "susceptibilities": "antibiotic",
             "symptoms": "title", "ideas": "label"}
# table -> field -> (what an empty choice says, the choices). A field that can't be empty says "pick one".
_PICK = "pick one"
CHOICES: dict[str, dict[str, tuple[str, tuple[tuple[str, str], ...]]]] = {
    "allergies": {"certainty": ("Stated", ((ideas.SUSPECTED, "Not confirmed"),))},
    "symptoms": {"status": (_PICK, tuple(ideas.STATUS_LABELS.items()))},
    "ideas": {"kind": (_PICK, tuple(ideas.KIND_LABELS.items())), "raised_by": (_PICK, tuple(ideas.PEOPLE_LABELS.items())),
              "ruled_out_by": ("Nobody", tuple(ideas.PEOPLE_LABELS.items()))},
}
# The owner's word on a condition, `cond-<row>-said`: a clinician diagnosed it, or it is an idea.
SAID, DIAGNOSED, AN_IDEA = "said", "clinician", "idea"
SAID_LABELS = ((DIAGNOSED, "A clinician diagnosed this"), (AN_IDEA, "Nobody has: move it to Ideas"))
_BASIS = ("test", "clinician", "self")
DOC_TYPES: tuple[tuple[str, str], ...] = (
    ("lab_report", "Lab report"),
    ("lab_panel", "Lab panel"),
    ("visit_note", "Visit note"),
    ("imaging_report", "Imaging report"),
    ("body_scan", "Body scan"),
    ("microbiome_report", "Microbiome report"),
    ("referral", "Referral"),
    ("letter", "Letter"),
    ("personal_note", "Personal note"),
    ("lab_export", "Lab export"),
    ("fhir_bundle", "FHIR bundle"),
    ("other", "Other"),
)
_DOC_TYPE_CODES = frozenset(k for k, _ in DOC_TYPES)
KIND_LABELS: tuple[tuple[str, str], ...] = tuple((k, measurements.title(k)) for k in measurements.KINDS)
SETTING_LABELS: tuple[tuple[str, str], ...] = (("clinic", "A clinic"), ("home", "Home"))
# Whether a vaccination or a procedure happened, in the words of every page. Only the first of each did. For a relative,
# whether they have the illness.
STATUS_LABELS: dict[str, tuple[tuple[str, str], ...]] = {
    "immunizations": (("given", "Given"), ("not_given", "Not given")),
    "procedures": (("done", "Done"), ("planned", "Planned, not done yet"), ("not_done", "Not done")),
    "family_history": tuple(family.STATUS_LABELS.items()),
}
# A row the owner adds by hand, for something the reading missed or a report verified before its table existed: form keys
# `<prefix>-<n>-<field>`, with `at` for its page or line. Verify puts them after the rows that were read.
ADDED = {"lab_results": "labadd", "measurements": "measadd", "immunizations": "immadd", "procedures": "procadd", "family_history": "famadd",
         "questionnaires": "questadd", "cultures": "cultadd", "susceptibilities": "suscadd"}
FILLED = "from_line"  # on an added row that the button beside an unread line made: that line's key
EMPTIED = "emptied"  # on such a row, the boxes that masking emptied (`_empty_pieces`)
NONE_PRINTED = "none_printed"  # the person's tick that the paper has nothing for an emptied unit or range
_ROW_MARKS = (FILLED, EMPTIED, NONE_PRINTED)  # posted with a row, and no part of it
_FROM_LINE = {"name": "name", "analyte_raw": "test", "value_raw": "value", "unit_raw": "unit", "ref_text": "range"}  # the boxes that button fills in from the line's own words
_ADDED_NAMES = {"lab_results": "lab result", "measurements": "measurement", "immunizations": "vaccination", "procedures": "procedure", "family_history": "family history row",
                "questionnaires": "questionnaire score", "cultures": "culture", "susceptibilities": "antibiotic result"}
_SCORED = ("questionnaires", "cultures", "susceptibilities")
_LISTED = (*HAPPENED, "family_history", *_SCORED)  # the tables whose add forms are drawn alike (`_event_adds`)
_CODED = ("cvx", "code", "code_system")  # from a FHIR export only: never typed
ADD_BLANK = 4  # empty rows offered under the filled ones; a saved draft offers this many more
ADD_MAX = 200
CONTEXT_LABELS: tuple[tuple[str, str], ...] = (
    ("med_list", "Medication list"),
    ("started", "Started"),
    ("stopped", "Stopped"),
    ("prescribed", "Prescribed"),
    ("allergy", "Allergy"),
)
_CONTEXT_CODES = frozenset(_CONTEXTS)
PAGE_DPI = 110
REOPENED = "reopened"
_ORDER_KEYS = ("date_order", "date_order_said")  # the order the page gave the dates in, and "on" once the person picked it
_META = ("revision", "machine", "verified_at", "reading", "not_checked", "answered")
# The tables whose rows Review may fold away when nothing is doubtful about them: only numbers, which the checks read
# against the page. A row of any other table is always shown, since no check says its words are right.
FOLDED = ("lab_results", "measurements")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# A collection time may carry the time of day, as a FHIR export gives it: `2025-03-14T08:10:00Z`.
_WHEN = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?")

CHECK_LABELS = {
    "page_has_no_words": "nothing could be read on this page to check against",
    "test_name_not_on_page": "the test name isn't on the page",
    "test_name_not_on_lines": "the test name isn't on those lines",
    "value_is_ref_bound": "the value is a reference-range bound, not the result",
    "value_from_other_row": "the value sits on another test's row",
    "value_from_other_line": "the value sits on another line",
    "value_not_on_row": "the value isn't on this test's row",
    "value_not_first_on_row": "the value is on this test's row but isn't the first result after its name",
    "value_not_next_to_name": "the value isn't the first result after the test name",
    "unit_not_on_row": "the unit isn't on this test's row",
    "unit_left_out": "the paper seems to print a unit here, but none was read",
    "unit_differs_from_range": "the unit differs from the range's printed unit, so the flag wasn't checked",
    medicine_lines.NUMBER: "Check this against the paper: a number, a strength or a time read here isn't printed beside this medicine",
    medicine_lines.NAME: "Check this against the paper: this medicine's name isn't printed there as it was read",
    medicine_lines.STATUS: "Check this against the paper: whether this was started, stopped, changed or continued isn't what is printed beside it",
    medicine_lines.NO_NEAR: medicine_lines.says_no_near({}),  # with its word and its line, where they can be shown
    "text_not_on_lines": "the text doesn't match those lines",
    "line_not_in_document": "the cited line isn't in the document",
    "value_from_other_column": "the value stands under another measure's heading",
    "also_a_lab_result": "this result is also among the lab results; keep it in one place",
    "value_not_a_number": "the value has digits but isn't a number under this mapping's decimal mark",
    "bad_collection_date": "the collection date is in the future or before the birth year",
    "date_unread": "the date can't be read as year, month and day (it may be printed in the other order); type it as YYYY-MM-DD",
    "engines_disagree": "the local OCR reads a different value on this row",
    "passes_disagree": "the second reading of this poor page differs",
    "second_model_differs": "the second model read this row differently",
    "second_model_missed": "the second model didn't find this row on the page",
    left_out.RANGE_DIFFERS: "the range printed on this test's line isn't the one read here; check the range",
    "flag_disagrees": "the printed flag disagrees with the range",
    "out_of_range": "outside the range with no printed flag",
    "name_not_on_page": "the name isn't on the page",
    "may_not_have_happened": "the page has words beside this that may say it didn't happen; check the status",
    "date_not_printed": "this date isn't printed with that much detail; keep only the year or the month if that is all there is",
    "collection_date_not_printed": "this collection date isn't printed on the document; check the page",
    "date_from_other_column": "this value sits under a different date column on the page; check the date",
    "date_left_out": "a date was read for something that didn't happen, so it was left out",
    "date_ahead": "the date is in the future; something planned isn't done",
    "event_date_unread": "the date can't be read; type it as YYYY-MM-DD, YYYY-MM or YYYY, with the detail that is printed",
    "relation_unread": "the relative couldn't be read from the page, so it says only relative; type the relation, as mother",
    "age_left_out": "what was read as an age is a date or a year, so it was left out; type the age if the page prints one",
    "may_be_absent": "the page has a \"no\" beside this illness; check whether the relative has it",
    "may_be_present": "nothing on the page beside this illness says no; check whether the relative has it",
    "may_be_relatives": "the page names this beside a relative; if it isn't the person's own illness, tick Drop and add it to the family history",
    "allergy_only_tested": "a skin test tested this, and no line was found that calls it an allergy; a positive skin test isn't an allergy, so look in the document and tick Drop only if it doesn't say the person is allergic",
    "belongs_in_labs": "this reads as an allergy blood test or a urea breath test, which are lab results; tick Drop if the lab results have it",
    "belongs_in_measurements": "this reads as a skin test or a hydrogen or methane breath test; tick Drop and add it to the measurements if it isn't there",
    "value_not_on_lines": "the value isn't on those lines",
    "one_answer": "this reads as the answer to one question, and those aren't kept; tick Drop",
    "same_antibiotic_twice": "this antibiotic is given twice for this organism; check whether one belongs to another organism",
    "printed_more_often": "the page shows more results for this antibiotic than were read; check that each organism has its own",
    "max_not_printed": "this highest possible score isn't printed; clear it unless the document gives it",
    "score_over_max": "the score is above the highest possible score beside it",
    "severity_not_printed": "these severity words aren't printed; clear them unless the document gives them",
    "severity_from_key": "these severity words stand only in a key of score bands; keep them only if the document gives them as the result",
    "organism_not_on_page": "the organism isn't on the page",
    "organism_not_sure": "the page doesn't plainly show this antibiotic under this organism; check which organism the value stands under",
    "says_nothing": "nothing was read beside the name; type what the page says or tick Drop",
    ideas.CONDITION_DOUBT: "the words beside this say it may be only possible or suspected; if no clinician diagnosed it, move it to Ideas",
    ideas.ALLERGY_DOUBT: "the words beside this say the allergy may be only suspected; if so, set How sure to Not confirmed",
    ideas.WHO_DIAGNOSED: "a clinic didn't write this document, so say who diagnosed this",
    ideas.AI_SUGGESTION: "the AI may only have suggested this; tick Drop unless it is something you told it",
    ideas.NO_SPEAKERS: "the text doesn't show who said what, so this may be the AI's words and not yours; tick Drop unless it is right",
    "identity_in_row": "a name or ID was read on this row, so it was blanked; tick Drop",
}


# What Review says once, above the rows, for a check about the whole document. They reach it only from a verified
# file (`_staging_from_verified`), which keeps that they were raised but not the names or the dates.
DOC_CHECK_LABELS = {
    "wrong_person": "This document may print another person's name and not this one's. Check that it is in the right person's folder before verifying.",
    date_order.UNSURE: "This document's dates could be read month first or day first, and nothing settled which. Check each date.",
    "multiple_candidate_dates": "This document prints several dates. Check that each row has its collection date.",
}


# The date field of a table that verify refuses unless it is a real day.
_DAY_FIELDS = {"lab_results": "collected_at", "follow_ups": "due_by", "measurements": "measured_at",
               "immunizations": "given_at", "procedures": "done_at",
               "questionnaires": "answered_at", "cultures": "collected_at", "susceptibilities": "collected_at"}
# The tables whose rows open with the document's date when the page prints none of their own.
_DATED = {t: _DAY_FIELDS[t] for t in ("lab_results", "measurements", *_SCORED)}
# table -> its date that may be a year or a month alone; the screen offers a date box and a text box for it.
_PARTIAL_DATES = {"conditions": "onset"} | {t: day for t, (day, _) in HAPPENED.items()}
# Every field that holds a date, for a page that only shows the row (`shown`).
_SHOWN_AS_DATES = {*_DAY_FIELDS.values(), *_PARTIAL_DATES.values(), "onset", "ended"}
# The same for every table: a symptom has two such dates, and no add form.
_ANY_PARTIAL = {t: (day,) for t, day in _PARTIAL_DATES.items()} | {"symptoms": ("onset", "ended")}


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


def _unchecked_row(rec: dict, doc_id: str, table: str, row_key: str) -> None:
    """Refuse a row that isn't waiting for a person's word: it must be on the current revision, and either of a document
    read automatically or one Review saved as not checked."""
    from diagnoser import trust

    auto = trust.is_auto_read_doc(rec)
    skipped = trust.listed_rows(rec, trust.NOT_CHECKED, table)
    if not auto and not skipped:
        raise UserError(f"document {doc_id} is not an auto-read document, and none of its rows are marked Not checked")
    keys = rowkey.keys(rec, table)
    if row_key not in keys:
        raise UserError("that row is no longer on the current revision; reload the page")
    if not auto and keys.index(row_key) not in skipped:
        raise UserError("that row was already checked; reload the page")


def confirm_row(
    root: Path,
    profile: str,
    doc_id: str,
    table: str,
    row_key: str,
    machine: str,
    *,
    source: str = "sample",
    now: str | None = None,
) -> dict:
    """Confirm a single row nobody has checked (auto-read, or left unticked on Review) by row key."""
    from diagnoser import trust

    if table not in trust.AUTO_READ_TABLES:
        raise UserError("only lab or measurement rows can be confirmed individually")
    if not re.fullmatch(PROFILE, profile) or not re.fullmatch(DOC_ID, doc_id):
        raise UserError("invalid profile or document id")
    if source not in ("sample", "brief"):
        raise UserError("invalid confirmation source")
    now = now or _now()
    rec = _read_verified(verified_path(root, profile, doc_id), doc_id)
    _unchecked_row(rec, doc_id, table, row_key)
    event = {
        "id": f"ev-{secrets.token_hex(8)}",
        "ts": now,
        "kind": trust.ROW_CONFIRMED,
        "doc_id": doc_id,
        "table": table,
        "row_key": row_key,
        "source": source,
    }
    append_event(root, profile, machine, event)
    return event


def reject_row(
    root: Path,
    profile: str,
    doc_id: str,
    table: str,
    row_key: str,
    machine: str,
    *,
    reason: str = "",
    now: str | None = None,
) -> dict:
    """Reject a wrong row on an auto-read document, suspending auto-read for its ``(lab_key, model)`` until `allow_again`.

    A wrong row nobody opened in a document a person verified says nothing about auto-read: that document is reopened
    for a correction instead, and the event returned is `reopen`'s."""
    from diagnoser import normalize, trust

    if table not in trust.AUTO_READ_TABLES:
        raise UserError("only lab or measurement rows can be rejected individually")
    if not re.fullmatch(PROFILE, profile) or not re.fullmatch(DOC_ID, doc_id):
        raise UserError("invalid profile or document id")
    now = now or _now()
    rec = _read_verified(verified_path(root, profile, doc_id), doc_id)
    _unchecked_row(rec, doc_id, table, row_key)
    if not trust.is_auto_read_doc(rec):
        return reopen(root, profile, doc_id, machine, now)
    clean_reason = " ".join((reason or "").split())[:200]
    if clean_reason:
        scrub = Scrubber.from_identities(root / "private" / "identities.json")
        left = scrub.survivors(clean_reason, free_text=True)
        if left:
            raise UserError(f"an identifier is in the rejection reason ({', '.join(left)}); remove it, then reject")
    reading = rec["reading"]
    raw_lk = reading.get("lab_key")
    lk = normalize.analyte_key(raw_lk) if raw_lk else trust.lab_key(rec)
    event = {
        "id": f"ev-{secrets.token_hex(8)}",
        "ts": now,
        "kind": trust.ROW_REJECTED,
        "doc_id": doc_id,
        "table": table,
        "row_key": row_key,
        "lab_key": lk,
        "model": str(reading.get("model") or ""),
    }
    if clean_reason:
        event["reason"] = clean_reason
    append_event(root, profile, machine, event)
    return event


def _stops(root: Path) -> list[tuple[str, dict]]:
    """(profile, event) for each "Wrong value" that stopped a lab and model and that the owner hasn't lifted."""
    from diagnoser import events, trust

    eroot = root / "events"
    if not eroot.is_dir():
        return []
    evs = [
        (d.name, ev) for d in sorted(eroot.iterdir()) if d.is_dir() and re.fullmatch(PROFILE, d.name)
        for _who, ev in events.read(root, (trust.ROW_REJECTED, trust.LAB_ALLOWED), d.name)
    ]
    allowed = trust.lifted(ev for _profile, ev in evs)
    return [(profile, ev) for profile, ev in evs if trust.still_stops(ev, allowed)]


def stopped_labs(root: Path) -> list[dict]:
    """The labs and models a "Wrong value" stopped, the latest first: the lab as its document prints it, the model, the
    ids that stopped it (what `allow_again` takes), the last one's time, and the documents that still wait for a check."""
    from diagnoser import trust

    found: dict[tuple[str, str], dict] = {}
    for profile, ev in _stops(root):
        pair = trust.stopped_pair(ev)
        lab, model = pair
        item = found.setdefault(pair, {"lab": lab, "model": model, "ids": [], "ts": "", "waiting": []})
        item["ids"].append(str(ev.get("id")))
        item["ts"] = max(item["ts"], str(ev.get("ts") or ""))
        doc_id = str(ev.get("doc_id"))
        try:
            rec = _read_verified(verified_path(root, profile, doc_id), doc_id)
        except UserError:
            continue
        if trust.lab_key(rec) == lab:  # the key is lower case with the punctuation gone
            item["lab"] = str(rec.get("facility") or next((r["vendor"] for r in rec.get("lab_results") or [] if r.get("vendor")), lab)).strip()
        if trust.is_auto_read_doc(rec) and (profile, doc_id) not in item["waiting"]:
            item["waiting"].append((profile, doc_id))
    return sorted(found.values(), key=lambda i: i["ts"], reverse=True)


def allow_again(root: Path, ids: Iterable[str], machine: str, *, now: str | None = None) -> str:
    """Let a stopped lab and model be read automatically again, by lifting the "Wrong value" events the owner was shown.

    Returns the message key: `lab_allowed`; `lab_still_stopped` when one found since then, so not among `ids`, still stops
    the lab; or `lab_not_stopped` when none of `ids` stops anything any more."""
    from diagnoser import trust

    asked = set(ids)
    lifts: dict[tuple[str, str, str], list[str]] = {}
    for profile, ev in _stops(root):
        if isinstance(ev.get("id"), str) and ev["id"] in asked:
            lifts.setdefault((profile, *trust.stopped_pair(ev)), []).append(ev["id"])
    for (profile, lab, model), named in lifts.items():
        append_event(root, profile, machine, {
            "id": f"ev-{secrets.token_hex(8)}", "ts": now or _now(), "kind": trust.LAB_ALLOWED,
            "lab_key": lab, "model": model, "lifts": named,
        })
    if not lifts:
        return "lab_not_stopped"
    stopped = {trust.stopped_pair(ev) for _profile, ev in _stops(root)}
    return "lab_still_stopped" if any((lab, model) in stopped for _profile, lab, model in lifts) else "lab_allowed"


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


def _prefilled(staging: dict) -> dict:
    """The staged record as the screen offers it: a row of a `_DATED` table with no date takes the document's date."""
    rec = dict(staging["record"])
    if isinstance(rec.get("doc_date"), str):
        rec["doc_date"] = normalize_valid_compact_date(rec["doc_date"])
    for table, field in (*_DATED.items(), ("follow_ups", "due_by")):
        if rec.get(table):
            rec[table] = [r | {field: normalize_valid_compact_date(r[field])} if isinstance(r.get(field), str) else r for r in rec[table]]
    day = rec.get("doc_date")
    corrected = staging.get("status") == REOPENED and open_reading(staging) is None  # rows read from a note are new ones
    if corrected or not (isinstance(day, str) and _DATE.fullmatch(day) and _real_date(day)):
        return rec
    # A home reading isn't of the visit's day.
    return rec | {"lab_results": rec.get("lab_results", [])} | {
        table: [r if r.get(field) or r.get("setting") == "home" else r | {field: day} for r in rec[table]] for table, field in _DATED.items() if rec.get(table)}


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


def _date_refused(table: str, value) -> bool:
    """Whether verify would refuse this date, so the screen marks it first: "14/03/2025" left as printed, 30 February."""
    text = normalize_compact_date(value) if isinstance(value, str) else None
    if table in HAPPENED:
        return bool(text) and not date_precision(text)
    pattern = _WHEN if table in _DATED else _DATE
    return bool(text) and not (pattern.fullmatch(text) and _real_date(text))


def _unread_dates(record: dict) -> int:
    """How many dates of a staged record verify would refuse as they are."""
    return _date_refused("record", record.get("doc_date")) + sum(
        _date_refused(table, item.get(f)) for table, f in _DAY_FIELDS.items() for item in record.get(table) or []
    )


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


def _fact_key(text: str | None) -> str:
    return " ".join(re.sub(r"[^\w\s]+", " ", unicodedata.normalize("NFC", text or "").casefold()).split())


def known_fact_decisions(root: Path, profile: str, *, exclude_doc: str | None = None) -> tuple[dict[str, str], dict[str, str]]:
    """The conditions and allergies a doubt was raised about and a person settled, for one profile (ask once per fact).

    A row counts only when the question was put on the document and answered there (`trust.ANSWERED`): one that was read
    in, imported, or verified with no doubt on it settles nothing, so a later document that doubts it is still flagged.

    Returns `(conditions_map, allergies_map)`:
    - `conditions_map`: normalized label -> `DIAGNOSED` or `AN_IDEA` (`DIAGNOSED` wins over older `AN_IDEA`).
    - `allergies_map`: normalized substance -> `""` (stated) or `ideas.SUSPECTED` (stated wins over suspected).
    """
    from diagnoser import rowdrop, trust

    conds: dict[str, str] = {}
    allergies: dict[str, str] = {}
    vdir = root / "verified" / profile
    if not vdir.is_dir():
        return conds, allergies
    records: list[tuple[str, str, dict]] = []
    for path in vdir.iterdir():
        if not path.is_file() or path.suffix != ".json" or is_junk(path.name) or not re.fullmatch(DOC_ID, path.stem):
            continue
        if path.stem == exclude_doc:
            continue
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("verified_at") and rec.get(trust.ANSWERED):
            records.append((str(rec["verified_at"]), path.stem, rec))
    records.sort(key=lambda item: (item[0], item[1]))
    for _at, d_id, rec in records:
        gone = rowdrop.dropped(root, profile, d_id)
        asked = {t: trust.listed_rows(rec, trust.ANSWERED, t) - gone.get(t, set()) for t in ("conditions", "ideas", "allergies")}
        for i, row in enumerate(rec.get("conditions") or []):
            if i not in asked["conditions"] or not isinstance(row, dict):
                continue
            key = _fact_key(row.get("label"))
            if key:
                conds[key] = DIAGNOSED
        for i, row in enumerate(rec.get("ideas") or []):
            if i not in asked["ideas"] or not isinstance(row, dict) or row.get("kind") != ideas.CAUSE:
                continue
            key = _fact_key(row.get("label"))
            if key:
                conds.setdefault(key, AN_IDEA)
        for i, row in enumerate(rec.get("allergies") or []):
            if i not in asked["allergies"] or not isinstance(row, dict):
                continue
            key = _fact_key(row.get("substance"))
            if not key:
                continue
            if row.get("certainty") == ideas.SUSPECTED:
                allergies.setdefault(key, ideas.SUSPECTED)
            else:
                allergies[key] = ""
    return conds, allergies


def _fact_settled_check(check: dict, rec: dict, known_conds: dict[str, str], known_allergies: dict[str, str]) -> bool:
    """Whether a single condition/allergy doubt or author check is already settled by an earlier verified document."""
    try:
        table, idx, kind = str(check.get("table")), int(check["index"]), check.get("kind")
    except (KeyError, TypeError, ValueError):
        return False
    rows = rec.get(table) or []
    if not (0 <= idx < len(rows)) or not isinstance(rows[idx], dict):
        return False
    if table == "conditions" and kind in (ideas.WHO_DIAGNOSED, ideas.CONDITION_DOUBT):
        return _fact_key(rows[idx].get("label")) in known_conds
    if table == "allergies" and kind == ideas.ALLERGY_DOUBT:
        return _fact_key(rows[idx].get("substance")) in known_allergies
    return False


def _order_unsure(staging: dict, doubt: str | None, said: bool) -> bool:
    """Whether nothing settles if this document's dates are month first or day first. `said` is the person's own answer."""
    return not said and bool(
        doubt or (date_order.of(staging) or {}).get("hold") or any(c.get("kind") == date_order.UNSURE for c in staging.get("checks") or []))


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


def _whose(root: Path, profile: str, staging: dict, draft: dict) -> dict | None:
    """The notice that a paper may be somebody else's, or None. `said`: "mine" when that was picked on a page that wasn't saved."""
    from diagnoser import not_mine

    if (found := whose_paper.asks(root, profile, staging)) is None:
        return None
    names = not_mine.household(root)
    me = names.get(profile, profile)
    return {"me": me, "several": len(names) > 1, "says": whose_paper.words(found, me, names), "said": draft.get("whose", "")}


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


def labels(table: str) -> dict[str, str]:
    """The words for a table's fields on the owner's pages."""
    return FIELD_LABELS | _OWN_LABELS.get(table, {})


def shown(table: str, field: str, value) -> str:
    """A field's value as the owner's pages print it: a choice in its words, and a date with the month as a word."""
    if field in _SHOWN_AS_DATES:
        return day_words(str(value or ""))
    _, choices = CHOICES.get(table, {}).get(field, ("", ()))
    return dict(choices).get(value) or str(value or "")


def ruled_out(root: Path, profile: str, doc_id: str) -> bool:
    """Whether a verified document has an idea its Rows page offers for the Ruled out list."""
    rec = _read_verified(verified_path(root, profile, doc_id), doc_id)
    return any(i.get("ruled_out_by") in ideas.RULES_OUT for i in rec.get("ideas") or [])


def _tables() -> dict[str, tuple[str, tuple[str, ...]]]:
    """Every table on the screen: table -> (form prefix, fields)."""
    return {"lab_results": ("lab", LAB_FIELDS)} | {t: (p, fs) for t, (p, _h, fs) in OTHER_TABLES.items()}


def _can_add(record: dict) -> bool:
    """Rows are typed from a page or a line the screen shows; a FHIR export or a table has neither."""
    return record.get("source_kind") not in ("fhir", TABULAR)


def _added_rows(form: dict[str, str], table: str = "measurements") -> dict[int, dict[str, str]]:
    """The rows of one table typed by hand on the form: n -> field -> text. A row with only a choice picked is empty."""
    day = _PARTIAL_DATES.get(table)
    out: dict[int, dict[str, str]] = {}
    for key, value in form.items():
        m = re.fullmatch(rf"{ADDED[table]}-([0-9]{{1,3}})-([a-z_]+)", key)
        if m and int(m.group(1)) < ADD_MAX and m.group(2).removesuffix("_partial").removesuffix("_was") in ("at", *_ROW_MARKS, *_tables()[table][1]):
            out.setdefault(int(m.group(1)), {})[m.group(2)] = " ".join(value.split())
    for row in out.values():
        if day and f"{day}_partial" in row:
            row[day] = resolve_date_form(row, day)
            row.pop(f"{day}_partial")
            row.pop(f"{day}_was_partial", None)
    return {n: row for n, row in sorted(out.items()) if any(v for f, v in row.items() if f not in ("kind", "setting", "status", *_ROW_MARKS))}


def _add_rows(form: dict[str, str], table: str = "measurements") -> dict:
    """The add form's rows: what was typed, renumbered from 0, then empty ones. `emptied` says, for each typed row, whether
    masking left boxes to fill in, and which of them the paper may print nothing for."""
    typed = list(_added_rows(form, table).values())
    return {"rows": [*typed, *({} for _ in range(min(ADD_BLANK, max(0, ADD_MAX - len(typed)))))], "typed": len(typed),
            "emptied": [{"open": bool(_to_fill(r)), "may_be_none": [_FROM_LINE[f] for f in _to_fill(r | {NONE_PRINTED: ""}) if f in _MAY_BE_NONE]} for r in typed]}


_MAY_BE_NONE = ("unit_raw", "ref_text")


def _emptied(row: dict[str, str]) -> list[str]:
    """The boxes of an added row that masking emptied. A row marked before the boxes were noted says only that some were, so
    it may be any that is empty."""
    if row.get(FILLED) == EMPTIED and not row.get(EMPTIED):
        return [f for f in _FROM_LINE if row.get(f) == ""]
    return [f for f in (row.get(EMPTIED) or "").split() if f in _FROM_LINE]


def _to_fill(row: dict[str, str]) -> list[str]:
    """The boxes of an added row that masking emptied and nobody has filled in, or ticked as not printed, since."""
    return [f for f in _emptied(row) if not row.get(f) and not (f in _MAY_BE_NONE and row.get(NONE_PRINTED) == "on")]


def _event_adds(form: dict[str, str]) -> list[dict]:
    """The add forms of the `_LISTED` tables. `date` is a date that may be a year or a month alone, `day` one that is a whole day."""
    return [_add_rows(form, t) | {"table": t, "prefix": ADDED[t], "what": _ADDED_NAMES[t], "labels": labels(t), "date": _PARTIAL_DATES.get(t), "day": _DATED.get(t),
                                  "fields": [f for f in OTHER_TABLES[t][2] if f not in _CODED]} for t in _LISTED]


def _added(record: dict, form: dict[str, str], table: str = "measurements") -> list[dict]:
    """The rows of one table added by hand, as the record holds them."""
    if not _can_add(record):
        return []
    line = record.get("source_kind") == TEXT
    last = record.get("lines") if line else record.get("pages")
    out = []
    for n, row in enumerate(_added_rows(form, table).values()):
        where, at = f"added {_ADDED_NAMES[table]} {n + 1}", row.pop("at", "")
        to_fill, from_line = _to_fill(row), bool(row.get(FILLED))
        for mark in _ROW_MARKS:
            row.pop(mark, None)
        if not at.isascii() or not at.isdigit() or int(at) < 1 or (isinstance(last, int) and int(at) > last):
            raise UserError(f"{where}: type the {'line' if line else 'page'} it is on, a number from 1{f' to {last}' if last else ''}")
        prefix = _tables()[table][0]
        if table == "lab_results":
            item = _lab_from_form({"line" if line else "page": int(at)}, {f"{prefix}-0-{f}": v for f, v in row.items()}, 0, where=where)
            if not item.get("value_raw"):
                raise UserError(f"{where} has no value; type it as the page prints it, or clear the row")
        else:
            item = _item_from_form(table, {"line" if line else "page": int(at)}, {f"{prefix}-0-{f}": v for f, v in row.items()}, 0, where=where)
        if table == "measurements" and not item.get("value_raw"):
            raise UserError(f"{where} has no value; type it as the page prints it, or clear the row")
        if to_fill:
            raise UserError(f"{where}: the {' and the '.join(_FROM_LINE[f] for f in to_fill)} may have held part of a text you asked to hide, so it was emptied. "
                            "Fill it in from the paper, or tick that the paper prints none")
        if table == "lab_results" and not from_line and not item.get("collected_at") and record.get("doc_date"):
            # So that it reaches its chart; the form says so. A row filled in from a printed line has no date only where
            # the page's results have several, so it stays undated.
            item["collected_at"] = record["doc_date"]
        if table == "measurements" and not item.get("measured_at") and item.get("setting") != "home" and record.get("doc_date"):
            item["measured_at"] = record["doc_date"]  # as the rows that were read are offered; the form says so
        if table in _SCORED and not item.get(_DATED[table]) and record.get("doc_date"):
            item[_DATED[table]] = record["doc_date"]
        out.append(item)
    return out


def _keyed_lines(staging: dict) -> dict[str, dict]:
    """The `unread_lines` by what names them on the form: a number drawn when the document was read (extract.py), so it says
    nothing of the line and names no line of another reading. One read before there were numbers goes by its position."""
    return {str(u.get("id") or n): u for n, u in enumerate(staging.get("unread_lines") or []) if isinstance(u, dict)}


def _line_table(found: dict) -> tuple[str, dict[str, str]]:
    """The add form a left-out line belongs in, and what it fills in there."""
    if found.get("vital"):
        fields = {"kind": "vital_sign", "name": found["name"]}
        table = "measurements"
    else:
        fields, table = {"analyte_raw": found["name"]}, "lab_results"
    return table, fields | {"at": str(found["page"]), "value_raw": found["value"], "unit_raw": found.get("unit") or "", "ref_text": found.get("range") or ""}


def _still_its_line(row: dict[str, str], line: str, fields: dict[str, str]) -> bool:
    """Whether a row filled in from a line still has its name and its value. An empty box is still to fill in. When the line
    left the value open, a number may belong to either, so whatever the line prints will do: "Vitamin B12" and "450"."""
    def printed(text: str) -> bool:
        letters = r"\s*".join(map(re.escape, "".join(text.split())))
        return re.search(rf"(?<![\w.,]){letters}(?![\w]|[.,]\d)", line, re.IGNORECASE) is not None

    pairs = [(row.get(f) or "", fields[f]) for f in ("name", "analyte_raw", "value_raw") if f in fields]
    return all(not typed or typed == was or (not fields["value_raw"] and printed(typed)) for typed, was in pairs)


def _lines_added(lines: dict[str, dict], form: dict[str, str]) -> tuple[set[str], set[str]]:
    """The keys of the lines an added row stands for, and of those whose own row was typed over with something else. Worked
    out for all of them at once, so that no row stands for two: first the rows the buttons filled in, then each row left
    takes one line left with its page, name, value and unit, or without a unit of its own one that has the rest."""
    added, changed = set(), set()
    for table in ("lab_results", "measurements"):
        here = {}
        for key, found in lines.items():
            if found.get("line") and (made := _line_table(found))[0] == table:
                here[key] = {f: " ".join(v.split()) for f, v in made[1].items()}
        left = []
        for row in _added_rows(form, table).values():
            key = row.get(FILLED)
            if key in here and key not in added and _still_its_line(row, lines[key]["line"], here[key]):
                added.add(key)
                continue
            if key in here:
                changed.add(key)
            left.append(row)
        for own_unit in (True, False):
            for row in list(left):
                for key, fields in here.items():
                    if (key not in added and fields["value_raw"] and (row.get("unit_raw", "") == fields["unit_raw"] if own_unit else not row.get("unit_raw"))
                            and all(row.get(f, "") == fields[f] for f in ("at", "name", "analyte_raw", "value_raw") if f in fields)):
                        added.add(key)
                        left.remove(row)
                        break
    return added, changed - added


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


def _left_out_lines(staging: dict, draft: dict[str, str]) -> list[dict]:
    """The printed lines no row was read from, as the screen lists them. A correction doesn't list them again: they were
    in front of the person who verified the document."""
    if staging.get("status") == REOPENED and open_reading(staging) is None:
        return []
    lines = _keyed_lines(staging)
    added, changed = _lines_added(lines, draft)
    return [{"page": u.get("page"), "line": u.get("line"), "key": key, "added": key in added, "changed": key in changed} for key, u in lines.items()]


def _medicines_left(staging: dict) -> list[dict]:
    """The printed lines with no match among the medicines and allergies read, each kind together. A correction doesn't list
    them again, as with `_left_out_lines`."""
    if staging.get("status") == REOPENED and open_reading(staging) is None:
        return []
    lines = [u for u in staging.get("unread_medicines") or [] if isinstance(u, dict)]
    return sorted(lines, key=lambda u: u.get("about") != medicine_lines.MEDICINE)


def add_line(root: Path, profile: str, doc_id: str, form: dict[str, str], key: str, now: str | None = None) -> str:
    """Fill an added row in from one of the left-out lines, for the person to check, saved as a draft. Returns its table."""
    staging = _load_for(root, profile, doc_id, form)
    lines = _keyed_lines(staging)
    found = lines.get(key)
    if not found or not found.get("line"):
        raise UserError("the list of lines changed after this page was opened; what you typed is kept as a draft, so look at the list below")
    table, fields = _line_table(found)
    updated = dict(form)
    if key not in _lines_added(lines, form)[0]:
        taken = _added_rows(form, table)
        n = next((n for n in range(ADD_MAX) if n not in taken), None)
        if n is None:
            raise UserError(f"no more than {ADD_MAX} rows can be added to one document")
        updated |= {f"{ADDED[table]}-{n}-{f}": v for f, v in (fields | {FILLED: key, EMPTIED: "", NONE_PRINTED: ""}).items()}
        if table == "lab_results":  # an empty measurement date takes the document's by itself; a result from a line stays undated, in no trend
            labs = _prefilled(date_order.reread(staging, form.get("date_order"))).get("lab_results") or []
            days = {form.get(f"lab-{i}-collected_at", r.get("collected_at") or "") for i, r in enumerate(labs)
                    if r.get("page") == found["page"] and not _leaves(form, "lab", i)} or {form.get("doc_date", "")}
            updated[f"{ADDED[table]}-{n}-collected_at"] = days.pop() if len(days) == 1 else ""
    save_draft(root, profile, doc_id, updated, now=now)
    return table


def _form_values(form: dict[str, str], record: dict) -> dict[str, str]:
    keep = {f: form[f] for f in (*DOC_FIELDS, *_ORDER_KEYS) if f in form}
    keep |= {f"{prefix}-{n}-{f}": v for t, prefix in ADDED.items() for n, row in enumerate(_added_rows(form, t).values()) for f, v in row.items()}
    for table, (prefix, fields) in _tables().items():
        for i in range(len(record.get(table, []))):
            for f in (*fields, "drop", SAID):
                key = f"{prefix}-{i}-{f}"
                if f in _ANY_PARTIAL.get(table, ()):
                    if key in form or f"{key}_partial" in form:
                        keep[key] = resolve_date_form(form, key)
                elif key in form:
                    keep[key] = form[key]
    keep |= {k: v for k, v in form.items() if re.fullmatch(r"over-(?:lab|meas)-[0-9]{1,4}", k)}  # which value was meant (typed_over.py)
    if form.get("whose") == whose_paper.MINE:
        keep["whose"] = whose_paper.MINE
    keep |= {f"checked-{t}": "on" for t in FOLDED if form.get(f"checked-{t}") == "on"}
    return keep


def _not_checked(form: dict[str, str], staging: dict) -> dict[str, set[int]]:
    """table -> the staged rows the page had folded away, whose list nobody ticked as checked.

    A row the person changed or dropped is left out: they had it in front of them. A date the document prints more than
    once over isn't such a change, since one press puts it on every row (`apply_candidate_date`)."""
    out = {}
    offered = _prefilled(staging)
    for_all = set(staging.get("candidate_dates") or [])
    for t in FOLDED:
        if form.get(f"checked-{t}") == "on":
            continue
        rows, (prefix, fields) = offered.get(t) or [], _tables()[t]
        named = {int(x) for x in form.get(f"folded-{t}", "").split(",") if x.isdecimal()}
        left = set()
        for i in named:
            own = [f for f in fields if f != _DATED[t] or form.get(f"{prefix}-{i}-{f}") not in for_all]
            if i < len(rows) and not _leaves(form, prefix, i) and not _typed_over(form, prefix, i, own, rows[i]):
                left.add(i)
        if left:
            out[t] = left
    return out


def _typed_over(form: dict[str, str], prefix: str, i: int, fields: list[str], row: dict) -> bool:
    """Whether the form holds another value for any field of a row than the page first offered."""
    return any(_norm_compare_val(form[key]) != _norm_compare_val(row.get(f)) for f in fields if (key := f"{prefix}-{i}-{f}") in form)


def _each_row_its_own_date(record: dict, draft: dict[str, str]) -> bool:
    """Whether the paper holds vaccinations or procedures and nothing else, as a vaccine card does: each keeps the day the page
    prints for it (`HAPPENED`), so there is no row a single collection date could go on. A row typed in that takes one (`_DATED`)
    counts, and so does anything else read from the paper: a visit letter has a day of its own."""
    others = any(record.get(t) for t in ("lab_results", *OTHER_TABLES) if t not in HAPPENED)
    return any(record.get(t) for t in HAPPENED) and not others and not any(_added_rows(draft, t) for t in _DATED)


def _shown_candidate_dates(staging: dict, labs: list[dict], others: list[dict], draft: dict[str, str]) -> list[str]:
    """Candidate dates for the single-question prompt: hidden on reopened docs, multi-date tables and vaccine cards."""
    cands = [d for d in (staging.get("candidate_dates") or []) if isinstance(d, str) and is_iso_day(d)]
    if len(cands) < 2 or staging.get("status") == REOPENED or _each_row_its_own_date(staging["record"], draft):
        return []
    distinct = {r["values"].get("collected_at") for r in labs if r["values"].get("collected_at")}
    for g in others:
        if g["table"] == "measurements":
            distinct |= {r["values"].get("measured_at") for r in g["rows"] if r["values"].get("measured_at")}
    return cands if len(distinct) <= 1 else []


def apply_candidate_date(root: Path, profile: str, doc_id: str, form: dict[str, str], picked_date: str, now: str | None = None) -> None:
    """Apply one chosen candidate date to `doc_date` and every non-dropped dated row, saved as a draft."""
    staging = date_order.reread(_load_for(root, profile, doc_id, form), form.get("date_order"))
    picked = (picked_date or "").strip()
    allowed = set(staging.get("candidate_dates") or [])
    if not is_iso_day(picked) or picked not in allowed:
        raise UserError("pick one of the dates printed on this document")
    updated = dict(form)
    updated["doc_date"] = picked
    rec = staging["record"]
    for table, field in _DATED.items():
        prefix = _tables()[table][0]
        for i, row in enumerate(rec.get(table) or []):
            if form.get(f"{prefix}-{i}-drop") == "on":
                continue
            if table == "measurements" and (form.get(f"{prefix}-{i}-setting") or row.get("setting")) == "home":
                continue
            updated[f"{prefix}-{i}-{field}"] = picked
    updated |= {f"{ADDED['lab_results']}-{n}-collected_at": picked for n in _added_rows(form, "lab_results")}
    save_draft(root, profile, doc_id, updated, now=now)


def apply_date_order(root: Path, profile: str, doc_id: str, form: dict[str, str], order: str, now: str | None = None) -> None:
    """Read every date of the document month first or day first, as the person says, saved as a draft.

    A date they typed themselves stays; one they picked from the page's own list turns with the rest."""
    if order not in date_order.ORDERS:
        raise UserError("pick month first or day first")
    staging = date_order.reread(_load_for(root, profile, doc_id, form), form.get("date_order"))
    then = date_order.reread(staging, order)
    before, after = _prefilled(staging), _prefilled(then)
    offered, offers = set(staging.get("candidate_dates") or []), set(then.get("candidate_dates") or [])
    updated = dict(form)

    def turn(key: str, old, new, partial: bool = False) -> None:
        value = (resolve_date_form(form, key) if partial else form.get(key)) if key in form or f"{key}_partial" in form else old
        if (normalize_compact_date(value) or "") != (old or ""):
            if value not in offered or date_order.turned(value) not in offers:
                return
            new = date_order.turned(value)
        for k in (f"{key}_partial", f"{key}_was_partial"):
            updated.pop(k, None)
        updated[key] = new or ""

    if order != (date_order.of(staging) or {}).get("order"):
        turn("doc_date", before.get("doc_date"), after.get("doc_date"))
        for table, field in _DAY_FIELDS.items():
            for i, (old, new) in enumerate(zip(before.get(table) or [], after.get(table) or [], strict=True)):
                turn(f"{_tables()[table][0]}-{i}-{field}", old.get(field), new.get(field), field in _ANY_PARTIAL.get(table, ()))
        # An added row's date, when it is one the rows beside it were read with (`add_line` fills it in from them) or one of
        # the page's own list, as for the rows that were read.
        turns = {o.get("collected_at"): n.get("collected_at") for o, n in zip(before.get("lab_results") or [], after.get("lab_results") or [], strict=True)}
        for table, field in _DATED.items():
            for n, row in _added_rows(form, table).items():
                value = row.get(field) or ""
                new = turns.get(normalize_compact_date(value) or None) if table == "lab_results" else None
                if not new and value in offered and date_order.turned(value) in offers:
                    new = date_order.turned(value)
                if new:
                    updated[f"{ADDED[table]}-{n}-{field}"] = new
    save_draft(root, profile, doc_id, updated | {"date_order": order, "date_order_said": "on"}, now=now)


def said_only_the_order(root: Path, profile: str, doc_id: str, form: dict[str, str]) -> bool:
    """Whether a page posted by the date-order switch holds nothing else a person said: no draft, nothing typed, dropped,
    added or ticked. Only then may the document be read automatically in place of being reviewed (`date_settle.switch`)."""
    staging = _load_for(root, profile, doc_id, form)
    if staging.get("status") != "staged" or staging.get("review") or form.get("date_order") != (date_order.of(staging) or {}).get("order"):
        return False
    offered = _prefilled(staging) | {"authored_by": _author(root, doc_id, staging)}
    if any(f in form and _norm_compare_val(form[f]) != _norm_compare_val(offered.get(f)) for f in DOC_FIELDS):
        return False
    if any(_added_rows(form, t) for t in ADDED) or any(form.get(f"checked-{t}") == "on" for t in FOLDED):
        return False
    values = _form_values(form, staging["record"])
    return not any(
        _leaves(values, prefix, i) or values.get(f"{prefix}-{i}-{SAID}") or _typed_over(values, prefix, i, fields, row)
        for t, (prefix, fields) in _tables().items() for i, row in enumerate(offered.get(t) or []))


def _order_fields(staging: dict, form: dict[str, str], *, checked: bool) -> dict:
    """What the verified file says of the document's date order (`date_order.verified_fields`)."""
    asked = form.get("date_order")
    offered = _prefilled(date_order.reread(staging, asked))

    def final(table: str, i: int | None, field: str) -> str | None:
        if table == "record":
            return normalize_compact_date(form.get(field, offered.get(field)))
        rows, prefix = offered.get(table) or [], _tables()[table][0]
        if i is None or i >= len(rows) or _leaves(form, prefix, i):
            return None
        key = f"{prefix}-{i}-{field}"
        typed = key in form or f"{key}_partial" in form
        return normalize_compact_date(resolve_date_form(form, key) if typed else rows[i].get(field))

    return date_order.verified_fields(staging, asked, final, checked=checked, said=form.get("date_order_said") == "on")


def save_draft(root: Path, profile: str, doc_id: str, form: dict[str, str], now: str | None = None) -> None:
    staging = _load_for(root, profile, doc_id, form)
    staging["review"] = {
        "draft": _form_values(form, staging["record"]),
        "record": record_hash(staging["record"]), "saved_at": now or _now(),
    }
    path = staging_path(root, profile, doc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")


MEASURED_TEXT = ("section", "site", "method", "ref_text", "value_text", "position")  # a measurement's free text, scrubbed as it is read
# The free text of a vaccination, a procedure, a relative's illness, a questionnaire, a culture and an antibiotic, scrubbed the same way.
EVENT_TEXT = {t: tuple(f for f in OTHER_TABLES[t][2] if f not in ("status", "score_max", _DATED.get(t), *_CODED)) for t in _LISTED}
THOUGHT_TEXT = {t: tuple(f for f in OTHER_TABLES[t][2] if f not in CHOICES[t]) for t in ("symptoms", "ideas")}  # and of a symptom and an idea
_VALUE_COLS = ("comparator", "value_num", "value_text")
_RANGE_COLS = ("ref_low", "ref_high")


def _real_date(text: str) -> bool:
    """A date (and time) that matched its pattern and is on the calendar and the clock."""
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return False
    return True


def _text(v) -> str:
    return "" if v is None else str(v).strip()


def _lab_from_form(lab: dict, form: dict[str, str], i: int, where: str | None = None) -> dict | None:
    """One lab row from the form. The derived columns are kept when the text they came from is unchanged.

    A FHIR row carries structured bounds and a typed number, often with no range text, so recomputing
    them from the text alone would lose them on a reopen. They are recomputed only when the owner
    changed `value_raw` or `ref_text` (or the row never had them).
    """
    where = where or f"lab row {i + 1}"
    if form.get(f"lab-{i}-drop") == "on":
        return None
    out = {k: v for k, v in lab.items() if k not in (*_VALUE_COLS, *_RANGE_COLS)}
    for f in LAB_FIELDS:
        if f"lab-{i}-{f}" in form:
            val = form[f"lab-{i}-{f}"].strip()
            if f == "collected_at":
                val = normalize_compact_date(val) or ""
            out[f] = val
    if isinstance(out.get("collected_at"), str) and out["collected_at"]:
        out["collected_at"] = normalize_compact_date(out["collected_at"]) or ""
    value = out.get("value_raw", "")
    if _text(value) == _text(lab.get("value_raw")) and any(lab.get(k) is not None for k in ("value_num", "value_text")):
        out |= {k: lab.get(k) for k in _VALUE_COLS}
    elif is_number(value):
        out |= {"value_num": to_number(value), "comparator": comparator(value)}
    elif value:
        out["value_text"] = value
    if _text(out.get("ref_text")) == _text(lab.get("ref_text")) and any(lab.get(k) is not None for k in _RANGE_COLS):
        out |= {k: lab.get(k) for k in _RANGE_COLS}
    else:
        low, high = parse_range(out.get("ref_text"))
        out |= {"ref_low": low, "ref_high": high}
    if not out.get("analyte_raw"):
        raise UserError(f"{where} has no test name; type one or tick Drop")
    if out.get("collected_at") and not _WHEN.fullmatch(out["collected_at"]):
        raise UserError(f"{where}: the collection date isn't YYYY-MM-DD, or YYYY-MM-DDTHH:MM with a time")
    if out.get("collected_at") and not _real_date(out["collected_at"]):
        raise UserError(f"{where}: the collection date isn't a real date")
    if any(isinstance(v, float) and not math.isfinite(v) for v in out.values()):  # JSON has no Infinity
        raise UserError(f"{where}: a number is too large; type it as the page prints it")
    return {k: v for k, v in out.items() if v not in (None, "")}


def _measured(out: dict, item: dict, where: str) -> dict:
    """A measurement's derived columns, read again from the value and the range only where the owner changed them."""
    for f, cols in (("value_raw", _VALUE_COLS), ("ref_text", _RANGE_COLS)):
        if _text(out.get(f)) == _text(item.get(f)) and any(item.get(k) is not None for k in cols):
            out |= {k: item.get(k) for k in cols}
        else:
            read = measured_fields(_text(out.get("value_raw")) or None, _text(out.get("ref_text")) or None)
            out |= {k: read[k] for k in cols}
    if measurements.is_pressure_half(out) and "/" in _text(out.get("ref_text")):
        out |= {"ref_low": None, "ref_high": None}  # a range printed for the pair bounds neither half
    if isinstance(out.get("measured_at"), str) and out["measured_at"]:
        out["measured_at"] = normalize_compact_date(out["measured_at"]) or ""
        if not _WHEN.fullmatch(out["measured_at"]):
            raise UserError(f"{where}: the date it was measured isn't YYYY-MM-DD")
        if not _real_date(out["measured_at"]):
            raise UserError(f"{where}: the date it was measured isn't a real date")
    if any(isinstance(v, float) and not math.isfinite(v) for v in out.values()):  # JSON has no Infinity
        raise UserError(f"{where}: a number is too large; type it as the page prints it")
    if out.get("kind") and out["kind"] not in measurements.KINDS:
        raise UserError(f"{where}: pick one of the kinds in the list")
    if out.get("setting") and out["setting"] not in measurements.SETTINGS:
        raise UserError(f"{where}: where it was taken is a clinic, home or not stated")
    return out


def _happened(table: str, out: dict, where: str) -> dict:
    """A vaccination or a procedure must say whether it happened, and only one that did has a date."""
    day, happened = HAPPENED[table]
    choices = dict(STATUS_LABELS[table])
    if out.get("status") not in choices:
        raise UserError(f"{where}: pick a status ({', '.join(choices.values())})")
    if out.get(day):
        if out["status"] != happened:
            raise UserError(f"{where} has a date but isn't marked {choices[happened].lower()}; clear the date or change the status")
        if not date_precision(out[day]):
            raise UserError(f"{where}: the date isn't a real date as YYYY-MM-DD, YYYY-MM or YYYY")
        if is_ahead(out[day]):
            raise UserError(f"{where}: the date is in the future, so it can't be marked {choices[happened].lower()}")
    return out


def _relative(out: dict, where: str) -> dict:
    """A relative by relation alone, whether they have the illness, and ages that are ages (family.py)."""
    relation = family.relation(out.get("relation"))
    if relation is None:
        raise UserError(f"{where}: type which relative by relation only, as mother or maternal aunt; never a name")
    choices = dict(STATUS_LABELS["family_history"])
    if out.get("status") not in choices:
        raise UserError(f"{where}: pick whether they have it ({', '.join(choices.values())})")
    for key in family.AGES:
        if out.get(key) and family.age(out[key]) is None:
            raise UserError(f"{where}: type an age, as 52 or 40s; never a date or a year")
    if any(family.undated(out.get(key)) != out.get(key) for key in ("condition", "detail")):
        raise UserError(f"{where}: leave dates and years out of the illness and the detail; type an age instead")
    return out | {"relation": relation}


def _scored(table: str, out: dict, where: str) -> dict:
    """A questionnaire's score, a culture or an antibiotic as typed, with the numbers read from the text. Nothing is worked out."""
    if table == "questionnaires":
        if not out.get("score_raw"):
            raise UserError(f"{where} has no score; type it as the page prints it, or tick Drop")
        if questionnaires.one_answer(out):
            raise UserError(f"{where} reads as the answer to one question, and those aren't kept; tick Drop, or name the part it is the score of")
        if out.get("score_max") and questionnaires.maximum(out["score_max"]) != out["score_max"]:
            raise UserError(f"{where}: the highest possible score isn't a number")
        out |= questionnaires.score_fields(out["score_raw"], out.get("score_max"))
    else:
        if table == "susceptibilities":
            if not out.get("organism"):
                raise UserError(f"{where} has no organism; type the one this antibiotic was tested against, or tick Drop")
            out |= cultures.value_fields(out.get("value_raw"))
        if cultures.says_nothing(table, out):
            need = "an organism or a result in words" if table == "cultures" else "a value or a result"
            raise UserError(f"{where} needs {need}; type what the page says or tick Drop")
    day = out.get(_DATED[table])
    if day and not (_WHEN.fullmatch(day) and _real_date(day)):
        raise UserError(f"{where}: the date isn't a real date as YYYY-MM-DD")
    if any(isinstance(v, float) and not math.isfinite(v) for v in out.values()):  # JSON has no Infinity
        raise UserError(f"{where}: a number is too large; type it as the page prints it")
    return out


def _item_from_form(table: str, item: dict, form: dict[str, str], i: int, where: str | None = None) -> dict | None:
    prefix, heading, fields = OTHER_TABLES[table]
    if form.get(f"{prefix}-{i}-drop") == "on":
        return None
    out = dict(item)
    for f in fields:
        key = f"{prefix}-{i}-{f}"
        if f in _ANY_PARTIAL.get(table, ()):
            if key in form or f"{key}_partial" in form:
                val = " ".join(resolve_date_form(form, key).split())
                out[f] = normalize_valid_compact_date(val) or ""
        elif key in form:
            val = form[key].strip() if f in LONG_FIELDS else " ".join(form[key].split())
            if f == _DAY_FIELDS.get(table):
                val = normalize_compact_date(val) or ""
            out[f] = val
    if table == "follow_ups" and isinstance(out.get("due_by"), str) and out["due_by"]:
        out["due_by"] = normalize_compact_date(out["due_by"]) or ""
    where = where or f"{heading.lower()} row {i + 1}"
    if table == "measurements":
        out = _measured(out, item, where)
    need = _REQUIRED.get(table)
    if table in HAPPENED and (not need or out.get(need)):
        out = _happened(table, out, where)
    if table == "family_history" and out.get(need):
        out = _relative(out, where)
    if need and not out.get(need):
        raise UserError(f"{where} has no {labels(table)[need].lower()}; type one or tick Drop")
    if not any(out.get(f) for f in fields):
        raise UserError(f"{where} is empty; type what the page says or tick Drop")
    if table in _SCORED:
        out = _scored(table, out, where)
    if out.get("due_by") and not _DATE.fullmatch(out["due_by"]):
        raise UserError(f"{where}: the due date isn't YYYY-MM-DD")
    if out.get("due_by") and not _real_date(out["due_by"]):
        raise UserError(f"{where}: the due date isn't a real date")
    if out.get("basis") and out["basis"] not in _BASIS:
        raise UserError(f"{where}: the basis is test, clinician or self")
    if out.get("context") and out["context"] not in _CONTEXTS:
        raise UserError(f"{where}: where named is {', '.join(_CONTEXTS[:-1])} or {_CONTEXTS[-1]}")
    for f, (empty, choices) in CHOICES.get(table, {}).items():
        if out.get(f) not in dict(choices) and (out.get(f) or empty == _PICK):
            raise UserError(f"{where}: pick {labels(table)[f].lower()} from its list")
    return {k: v for k, v in out.items() if v not in (None, "")}


def _diagnosed(
    items: list[dict | None],
    waiting: set[int],
    form: dict[str, str],
    author: str | None,
    known_conds: dict[str, str] | None = None,
) -> list[dict]:
    """Take each condition the owner says nobody diagnosed out of `items`, and return them as ideas. Refuses while one of
    the rows `waiting` for the owner's word has none (and no earlier verified document settled it)."""
    prefix, moved = OTHER_TABLES["conditions"][0], []
    for i, item in enumerate(items):
        said = form.get(f"{prefix}-{i}-{SAID}", "")
        if item is None:
            continue
        if not said and i in waiting and known_conds:
            said = known_conds.get(_fact_key(item.get("label")), "")
        if said == DIAGNOSED:
            continue
        if said == AN_IDEA:
            moved.append(ideas.from_condition(item, author))
            items[i] = None
        elif i in waiting:
            raise UserError(f"conditions row {i + 1}: a clinic didn't write this document, so pick whether a clinician diagnosed this or it "
                            "moves to Ideas, or tick Drop")
    return moved


def _leaves(form: dict[str, str], prefix: str, i: int) -> bool:
    """Whether the form takes a row out of its table: dropped, or a condition moved to the ideas."""
    return form.get(f"{prefix}-{i}-drop") == "on" or (prefix == OTHER_TABLES["conditions"][0] and form.get(f"{prefix}-{i}-{SAID}") == AN_IDEA)


def _undate_home(items: list[dict | None], staging: dict) -> None:
    """Take back the document's date the screen offered a row the owner then marked as taken at home; the screen says so."""
    for item, read, offered in zip(items, staging["record"].get("measurements", []), _prefilled(staging).get("measurements", []), strict=True):
        if item and item.get("setting") == "home" and not read.get("measured_at") and item.get("measured_at") == offered.get("measured_at"):
            item.pop("measured_at", None)


def verified_record(
    staging: dict,
    form: dict[str, str],
    machine: str,
    now: str,
    revision: int = 1,
    author: str | None = None,
    *,
    known: tuple[dict[str, str], dict[str, str]] = ({}, {}),
    current: dict | None = None,
) -> dict:
    """`author` is who wrote it when the form doesn't say (`_author`), `known` what earlier documents settled
    (`known_fact_decisions`), and `current` the verified record a correction replaces."""
    from diagnoser import trust

    rec = dict(staging["record"])
    for f in ("doc_type", "doc_date"):
        if f in form:
            val = form[f].strip()
            if f == "doc_date":
                val = normalize_compact_date(val) or ""
            rec[f] = val or None
    if isinstance(rec.get("doc_date"), str) and rec["doc_date"]:
        rec["doc_date"] = normalize_compact_date(rec["doc_date"]) or None
    author = ((form["authored_by"] if "authored_by" in form else author or rec.get("authored_by")) or "").strip()
    if rec.get("source_kind") in AUTHORED_KINDS and author in AUTHORS:
        rec["authored_by"] = author
    elif rec.get("source_kind") == TEXT:
        raise UserError("pick who wrote this text document (a clinic or lab, you, or an AI chat)")
    else:  # a PDF read before authors were asked for keeps none
        rec.pop("authored_by", None)
    if rec.get("doc_date") and not _DATE.fullmatch(rec["doc_date"]):
        raise UserError("the document date isn't YYYY-MM-DD")
    if rec.get("doc_date") and not _real_date(rec["doc_date"]):
        raise UserError("the document date isn't a real date")
    labs = [_lab_from_form(lab, form, i) for i, lab in enumerate(rec.get("lab_results", []))]
    rec["lab_results"] = [lab for lab in labs if lab is not None]
    stays = {"lab_results": [i for i, lab in enumerate(labs) if lab is not None]}  # table -> the staged place of each row kept
    waiting = {c["index"] for c in _author_checks(staging, rec.get("authored_by")) if c["kind"] == ideas.WHO_DIAGNOSED}
    moved: list[dict] = []
    moved_from: list[int] = []
    for table in OTHER_TABLES:
        items = [_item_from_form(table, item, form, i) for i, item in enumerate(rec.get(table, []))]
        if table == "measurements":
            _undate_home(items, staging)
        if table == "conditions":
            kept = [i for i, item in enumerate(items) if item is not None]
            moved = _diagnosed(items, waiting, form, rec.get("authored_by"), known_conds=known[0])
            moved_from = [i for i in kept if items[i] is None]
        rec[table] = [item for item in items if item is not None]
        stays[table] = [i for i, item in enumerate(items) if item is not None]
    answered = _answered(staging, form, rec, stays, moved_from, moved, waiting, known, current or {})
    rec["ideas"] += moved  # after the ideas that were read, so none of those moves
    # A whole blood pressure, typed or corrected, is split as extract splits one. Its systolic row keeps the place and
    # the diastolic goes after the rows that were read, so every row stays where the decisions on it expect it.
    halves = [measurements.split_pressure(m) for m in rec["measurements"]]
    unseen = {t: [n for n, i in enumerate(stays[t]) if i in rows] for t, rows in _not_checked(form, staging).items()}
    if "measurements" in unseen:  # a second half is as unseen as the row it was split from
        ends = [n for n, h in enumerate(halves) for _ in h[1:]]
        unseen["measurements"] += [len(halves) + k for k, n in enumerate(ends) if n in unseen["measurements"]]
    rec["measurements"] = [h[0] for h in halves] + [m for h in halves for m in h[1:]]
    rec["measurements"] += [m for row in _added(rec, form) for m in measurements.split_pressure(row)]
    rec["lab_results"] += _added(rec, form, "lab_results")
    for table in _LISTED:
        rec[table] += _added(rec, form, table)
    if rec.get("authored_by"):
        if rec["authored_by"] in PERSONAL:
            for item in rec["allergies"]:
                item["basis"] = "self"
        elif staging["record"].get("authored_by") in PERSONAL:
            for item in rec["allergies"]:
                if item.get("basis") == "self":
                    item["basis"] = "clinician"
    rec |= {"revision": revision, "machine": machine, "verified_at": now}
    rec |= {trust.NOT_CHECKED: {t: rows for t, rows in unseen.items() if rows}, trust.ANSWERED: answered}
    return {k: v for k, v in rec.items() if v not in (None, "") and v != [] and v != {}}


def _answered(
    staging: dict,
    form: dict[str, str],
    rec: dict,
    stays: dict[str, list[int]],
    moved_from: list[int],
    moved: list[dict],
    waiting: set[int],
    known: tuple[dict[str, str], dict[str, str]],
    current: dict,
) -> dict[str, list[int]]:
    """table -> the rows of the new record whose doubt this form settles, for `trust.ANSWERED`.

    An answer an earlier document gave, only repeated here, isn't a new one; one that changes it is. A correction keeps
    the answers of the rows it keeps. `rec["ideas"]` doesn't hold the `moved` conditions yet."""
    from diagnoser import trust

    def doubted(table: str, kind: str) -> set[int]:
        return {c.get("index") for c in staging.get("checks") or [] if isinstance(c, dict) and c.get("table") == table and c.get("kind") == kind}

    out: dict[str, set[int]] = {t: set() for t in trust.ROW_LISTS[trust.ANSWERED]}
    for t, rows in out.items():
        before = trust.listed_rows(current, trust.ANSWERED, t)
        rows |= {n for n, i in enumerate(stays[t]) if i in before}
    before = trust.listed_rows(current, trust.ANSWERED, "conditions")
    prefix = OTHER_TABLES["conditions"][0]
    places = [("conditions", n, i, rec["conditions"][n]) for n, i in enumerate(stays["conditions"])]
    places += [("ideas", len(rec["ideas"]) + k, i, moved[k]) for k, i in enumerate(moved_from)]
    for table, n, i, row in places:
        said = form.get(f"{prefix}-{i}-{SAID}")
        if table == "ideas" and i in before:
            out[table].add(n)
        elif i in waiting | doubted("conditions", ideas.CONDITION_DOUBT) and said and said != known[0].get(_fact_key(row.get("label"))):
            out[table].add(n)
    prefix = OTHER_TABLES["allergies"][0]
    asked = doubted("allergies", ideas.ALLERGY_DOUBT)
    for n, i in enumerate(stays["allergies"]):
        row = rec["allergies"][n]
        said = ideas.SUSPECTED if row.get("certainty") == ideas.SUSPECTED else ""
        if i in asked and f"{prefix}-{i}-certainty" in form and said != known[1].get(_fact_key(row.get("substance"))):
            out["allergies"].add(n)
    return {t: sorted(rows) for t, rows in out.items() if rows}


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


def _norm_compare_val(val, is_date: bool = False) -> str:
    text = " ".join(str(val or "").split())
    return normalize_valid_compact_date(text) or "" if is_date else text


def _is_numeric_row(table: str, row: dict) -> bool:
    if row.get("value_num") is not None:
        return True
    raw = row.get("value_raw")
    if table == "lab_results":
        return is_number(raw)
    return signed_number(raw) is not None


def _row_place(row: dict) -> tuple[int | None, int | None]:
    return row.get("page"), row.get("line")


def _row_identity_key(table: str, row: dict) -> tuple[str, ...]:
    if table == "lab_results":
        return (_norm_compare_val(row.get("analyte_raw")).casefold(),)
    return (
        _norm_compare_val(row.get("name")).casefold(),
        _norm_compare_val(row.get("site")).casefold(),
        _norm_compare_val(row.get("section")).casefold(),
    )


def silent_error_counts(before: dict, after: dict, checks: list[dict], skipped: dict[str, set[int]] | None = None) -> dict[str, int]:
    """Content-matched forward-only silent-error counts for `document_verified`: counts only, never values.

    Evaluates numeric `lab_results` and `measurements` rows:
    - `unchecked_rows`: staged numeric rows with no reading check (ignoring `out_of_range` alone) and a valid date.
    - `unchecked_edits`: those unchecked numeric rows that were changed, dropped, or re-dated.
    - `rows_added`: verified rows that matched no staged row (neither exactly nor as an in-place edit).
    - `skipped_rows`: the rows folded away and not ticked as checked (`skipped`), which are in none of the others: an
      error there would have gone uncounted. Its presence marks a count that allows for them.
    """
    skipped = skipped or {}
    flagged: set[tuple[str, int]] = set()
    for c in checks:
        if not isinstance(c, dict) or c.get("kind") == "out_of_range":
            continue
        if "table" in c and "index" in c:
            try:
                flagged.add((str(c["table"]), int(c["index"])))
            except (TypeError, ValueError):
                continue

    unchecked_rows = 0
    unchecked_edits = 0
    rows_added = 0

    for table, fields in (("lab_results", LAB_FIELDS), ("measurements", OTHER_TABLES["measurements"][2])):
        date_field = _DAY_FIELDS[table]
        staged = list(before.get(table) or [])
        verified = list(after.get(table) or [])

        def _vec(r: dict) -> tuple[str, ...]:
            return tuple(_norm_compare_val(r.get(f), is_date=(f == date_field)) for f in fields)  # noqa: B023 - called before the loop moves on

        s_vecs = [_vec(r) for r in staged]
        v_vecs = [_vec(r) for r in verified]
        s_places = [_row_place(r) for r in staged]
        v_places = [_row_place(r) for r in verified]

        exact_s: set[int] = set()
        exact_v: set[int] = set()
        # Pass 1: exact content match, order-independent, preferring the same (page, line).
        for i, sv in enumerate(s_vecs):
            same = [j for j, vv in enumerate(v_vecs) if j not in exact_v and vv == sv]
            if not same:
                continue
            pick = next((j for j in same if v_places[j] == s_places[i]), same[0])
            exact_s.add(i)
            exact_v.add(pick)

        # Pass 2: match modified-in-place rows on remaining unmatched indices.
        rem_s = [i for i in range(len(staged)) if i not in exact_s]
        rem_v = [j for j in range(len(verified)) if j not in exact_v]
        edited_v: set[int] = set()
        pairs: list[tuple[int, int, int, int]] = []
        s_ids = [_row_identity_key(table, r) for r in staged]
        v_ids = [_row_identity_key(table, r) for r in verified]
        for i in rem_s:
            for j in rem_v:
                same_id = s_ids[i] == v_ids[j] and any(s_ids[i])
                same_pl = s_places[i] == v_places[j]
                same_val = _norm_compare_val(staged[i].get("value_raw")) == _norm_compare_val(verified[j].get("value_raw"))
                if same_id and same_pl:
                    tier = 0
                elif same_id:
                    tier = 1
                elif same_pl and same_val and same_val != "":
                    tier = 2
                else:
                    continue
                score = sum(1 for a, b in zip(s_vecs[i], v_vecs[j], strict=False) if a == b)
                pairs.append((tier, -score, i, j))
        pairs.sort()
        matched_s: set[int] = set()
        for _tier, _neg, i, j in pairs:
            if i in matched_s or j in edited_v:
                continue
            matched_s.add(i)
            edited_v.add(j)

        for i, r in enumerate(staged):
            if i in skipped.get(table, ()):
                continue
            is_checked = (table, i) in flagged or _date_refused(table, r.get(date_field))
            if _is_numeric_row(table, r) and not is_checked:
                unchecked_rows += 1
                if i not in exact_s:
                    unchecked_edits += 1
        rows_added += len(verified) - len(exact_v) - len(edited_v)

    return {
        "unchecked_rows": unchecked_rows,
        "unchecked_edits": unchecked_edits,
        "rows_added": rows_added,
        "skipped_rows": sum(len(rows) for rows in skipped.values()),
    }


def _edits(before: dict, after: dict) -> int:
    """How many fields the owner changed, plus the rows dropped, in every table: a count, never the values.

    A dropped row shifts the rows after it, so this counts differences, not an exact list of edits.
    """
    n = 0
    for table, (_prefix, fields) in _tables().items():
        a, b = before.get(table, []), after.get(table, [])
        n += abs(len(a) - len(b))
        for x, y in zip(a, b, strict=False):
            n += sum(1 for f in fields if str(x.get(f) or "") != str(y.get(f) or ""))
    return n


def page_sizes(cfg, doc_id: str, dpi: int = PAGE_DPI) -> dict[int, tuple[int, int]]:
    """Page number -> the width and height `page_png` draws it at, in pixels, so Review keeps each picture's room before it
    arrives and nothing below it moves then. {} when the file can't be read; its pictures then take their room as they come."""
    from diagnoser.extract import locate
    from diagnoser.inventory import Inventory, sha256_file

    def pixels(w: float, h: float) -> tuple[int, int]:
        return round(w * dpi / 72), round(h * dpi / 72)

    if cfg is None or not cfg.data_root:
        return {}
    try:
        entry = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id)
        if entry is None or entry.kind != IMAGE:
            doc = _open_checked_pdf(cfg, doc_id)
            if doc is None:
                return {}
            with doc:
                return {n: pixels(page.rect.width, page.rect.height) for n, page in enumerate(doc, 1)}
        base = cfg.raw_roots.get(entry.root)
        path = locate(base, entry.path) if base else None
        if path is None or sha256_file(path) != entry.sha256:
            return {}
        return {n: pixels(*size) for n, size in enumerate(pictures.page_sizes(path, entry.format), 1)}
    except Exception:  # noqa: BLE001  a locked, damaged or missing file: MuPDF's errors derive straight from Exception
        return {}


def page_png(cfg, doc_id: str, page: int, dpi: int = PAGE_DPI) -> bytes:
    """One page of the raw document as a PNG, rendered in memory; refuses a file that changed since the inventory."""
    from diagnoser.pdflib import pymupdf

    from diagnoser.extract import locate
    from diagnoser.inventory import Inventory, sha256_file

    entry = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id)
    if entry is not None and entry.kind in LINE_KINDS:
        raise UserError(f"document {doc_id} has lines, not pages")
    base = cfg.raw_roots.get(entry.root) if entry else None
    path = locate(base, entry.path) if base else None
    if path is None or sha256_file(path) != entry.sha256:
        raise UserError(f"document {doc_id}'s file isn't where the inventory saw it")
    if entry.kind == IMAGE:
        with pictures.page_document(path, entry.format, page) as doc:
            return doc[0].get_pixmap(dpi=dpi).tobytes("png")
    with pymupdf.open(path) as doc:
        if not 1 <= page <= doc.page_count:
            raise UserError(f"document {doc_id} has no page {page}")
        return doc[page - 1].get_pixmap(dpi=dpi).tobytes("png")


def pages_shown(cfg, doc_id: str, wanted: Iterable[int]) -> set[int]:
    """Which of these pages `page_png` can show now: the file is the one the inventory saw, and each page was really drawn, very
    small. The file is read once, however many pages are asked about."""
    from diagnoser.extract import locate

    out: set[int] = set()
    try:
        entry = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id)
        if entry is not None and entry.kind == IMAGE:
            base = cfg.raw_roots.get(entry.root)
            path = locate(base, entry.path) if base else None
            if path is None or hashlib.sha256(path.read_bytes()).hexdigest() != entry.sha256:
                return out
            for n in wanted:
                try:
                    with pictures.page_document(path, entry.format, n) as doc:
                        doc[0].get_pixmap(dpi=_TINY_DPI)
                    out.add(n)
                except Exception:  # noqa: BLE001  this page only
                    continue
            return out
        doc = _open_checked_pdf(cfg, doc_id)
        if doc is None:
            return out
        with doc:
            for n in wanted:
                if 1 <= n <= doc.page_count:
                    try:
                        doc[n - 1].get_pixmap(dpi=_TINY_DPI)
                        out.add(n)
                    except Exception:  # noqa: BLE001
                        continue
    except Exception:  # noqa: BLE001  a locked, damaged or missing file: MuPDF's errors derive straight from Exception
        return out
    return out


_TINY_DPI = 9
CROP_DPI = 150
_CROP_TOKEN = re.compile(r"[a-z0-9]+")


def _row_crop_terms(table: str, row: dict) -> tuple[str, str]:
    """`(primary_text, secondary_text)` used to locate a row on its PDF page."""
    if table == "lab_results":
        return str(row.get("analyte_raw") or ""), str(row.get("value_raw") or "")
    if table == "measurements":
        return str(row.get("name") or ""), str(row.get("value_raw") or "")
    if table == "conditions":
        return str(row.get("label") or ""), ""
    if table == "allergies":
        return str(row.get("substance") or ""), str(row.get("reaction") or "")
    if table == "med_mentions":
        return str(row.get("name_raw") or ""), str(row.get("dose_raw") or "")
    if table == "immunizations":
        return str(row.get("vaccine") or ""), ""
    if table == "procedures":
        return str(row.get("name") or ""), ""
    if table == "family_history":
        return str(row.get("condition") or ""), str(row.get("relation") or "")
    if table == "questionnaires":
        return str(row.get("instrument") or ""), str(row.get("score_raw") or "")
    if table == "cultures":
        return str(row.get("organism") or row.get("result") or ""), str(row.get("growth") or "")
    if table == "susceptibilities":
        return str(row.get("antibiotic") or ""), str(row.get("value_raw") or row.get("result") or "")
    if table == "imaging_studies":
        return str(row.get("region") or row.get("modality") or ""), str(row.get("impression") or "")
    if table == "symptoms":
        return str(row.get("title") or ""), ""
    if table == "ideas":
        return str(row.get("label") or ""), ""
    return str(row.get("text") or ""), ""


def _locate_row_band(words: list, primary: str, secondary: str) -> tuple[float, float] | None:
    """Locate the printed row matching `primary` (and optionally `secondary`), returning `(y0, y1)` or None."""
    from diagnoser.checks import rows as group_rows

    p_tokens = [t for t in _CROP_TOKEN.findall(primary.casefold()) if len(t) >= 2]
    if not p_tokens:
        p_tokens = _CROP_TOKEN.findall(primary.casefold())
    if not p_tokens or not words:
        return None
    p_set = set(p_tokens)
    s_tokens = _CROP_TOKEN.findall(secondary.casefold())
    s_num = to_number(secondary) if secondary else None
    need = max(1, (len(p_set) + 1) // 2)

    best: tuple[tuple[int, int, int, int], tuple[float, float]] | None = None
    for row_words in group_rows(words):
        texts = [w.text.casefold() for w in row_words]
        row_tokens = set()
        for t in texts:
            row_tokens.update(_CROP_TOKEN.findall(t))
        matched = len(p_set & row_tokens)
        if matched < need:
            continue
        sec_hit = 0
        if s_tokens and any(st in row_tokens for st in s_tokens):
            sec_hit = 1
        elif s_num is not None and any(to_number(t) == s_num for t in texts):
            sec_hit = 1
        all_primary = 1 if matched == len(p_set) else 0
        score = (all_primary, matched, sec_hit, -len(row_words))
        band = (min(w.box[1] for w in row_words), max(w.box[3] for w in row_words))
        if best is None or score > best[0]:
            best = (score, band)
    return best[1] if best is not None else None


def _lines_with(words: list, text: str) -> int:
    """How many printed lines have every word of `text`."""
    from diagnoser.checks import rows as group_rows

    want = set(_CROP_TOKEN.findall(text.casefold()))
    return sum(1 for row in group_rows(words) if want and want <= {t for w in row for t in _CROP_TOKEN.findall(w.text.casefold())})


def _open_checked_pdf(cfg, doc_id: str):
    """A document's PDF, opened from the very bytes that were checked against the inventory's hash, so the file is read
    once and can't change between the check and the picture. None when there is no such PDF, or it changed."""
    from diagnoser.extract import locate
    from diagnoser.pdflib import pymupdf

    entry = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id)
    if entry is None or entry.kind != "pdf":
        return None
    base = cfg.raw_roots.get(entry.root)
    path = locate(base, entry.path) if base else None
    if path is None:
        return None
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != entry.sha256:
        return None
    return pymupdf.open(stream=data, filetype="pdf")


def _boxes_in(doc, flagged_rows: list[tuple[str, int, int, dict]], alone: bool = False) -> dict[tuple[str, int], tuple[float, float, float, float]]:
    """The clip rect `(x0, y0, x1, y1)` of each row that can be found on its page of an open PDF. `alone`: only where one line
    of the page has all its words, so the picture can't be of another line that says the same ("No diabetes")."""
    from diagnoser.ocr import Word

    boxes: dict[tuple[str, int], tuple[float, float, float, float]] = {}
    page_cache: dict[int, tuple[object, list[Word]]] = {}
    for table, idx, page_num, row in flagged_rows:
        if not isinstance(page_num, int) or not (1 <= page_num <= doc.page_count):
            continue
        if page_num not in page_cache:
            page = doc[page_num - 1]
            words = [Word(w[4], 1.0, (w[0], w[1], w[2], w[3])) for w in page.get_text("words")]
            page_cache[page_num] = (page.rect, words)
        rect, words = page_cache[page_num]
        primary, secondary = _row_crop_terms(table, row)
        band = None if alone and _lines_with(words, primary) != 1 else _locate_row_band(words, primary, secondary)
        if band is None:
            continue
        y0, y1 = band
        pad = max(36.0, 2.5 * (y1 - y0))
        above = max(144.0, 10 * (y1 - y0)) if alone else pad  # and as far as the heading of a short list, such as "Family history"
        top, bottom = max(float(rect.y0), y0 - above), min(float(rect.y1), y1 + pad)
        if bottom > top:  # on a page stored turned, a row can be placed off the page as shown: no picture then
            boxes[(table, idx)] = (float(rect.x0), top, float(rect.x1), bottom)
    return boxes


def row_crop_boxes(
    cfg, doc_id: str, flagged_rows: list[tuple[str, int, int, dict]], alone: bool = False
) -> dict[tuple[str, int], tuple[float, float, float, float]]:
    """Compute PDF clip rects `(x0, y0, x1, y1)` for flagged rows, opening the PDF once. Returns `{}` on error."""
    if not flagged_rows or cfg is None or cfg.data_root is None:
        return {}
    try:
        doc = _open_checked_pdf(cfg, doc_id)
        if doc is None:
            return {}
        with doc:
            return _boxes_in(doc, flagged_rows, alone)
    except Exception:
        return {}


def crop_urls(cfg, profile: str, doc_id: str, rows: list[tuple[str, int, dict]]) -> dict[tuple[str, int], str]:
    """(table, position) -> the address of a row's picture, for the rows that can be found on their page."""
    boxes = row_crop_boxes(cfg, doc_id, [(table, i, row.get("page"), row) for table, i, row in rows])
    return {(table, i): f"/review/{profile}/{doc_id}/crop/{table}/{i}.png" for table, i in boxes}


def row_crop_png(cfg, root: Path, profile: str, doc_id: str, table: str, index: int, dpi: int = CROP_DPI) -> bytes:
    """Render one row's cropped PNG band in memory; raises UserError when missing or unlocatable.

    `index` is a place in the verified document, or on Review's screen while the document waits there."""
    from diagnoser import trust

    if table not in _tables():
        raise UserError("unknown table")
    rows = vrec = None
    vp = verified_path(root, profile, doc_id)
    if vp.is_file():
        try:
            vrec = json.loads(vp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            vrec = None
        if isinstance(vrec, dict) and trust.is_auto_read_doc(vrec):
            rows = vrec.get(table) or []
    if rows is None:
        try:
            rows = load(root, profile, doc_id)["record"].get(table) or []
        except UserError:  # nothing of it is open on Review
            if not isinstance(vrec, dict):
                raise
            rows = vrec.get(table) or []
    if not (0 <= index < len(rows)):
        raise UserError("row not found")
    row = rows[index]
    page_num = row.get("page")
    if not isinstance(page_num, int) or page_num < 1:
        raise UserError("row has no page number")
    return found_crop_png(cfg, doc_id, (table, index, page_num, row), dpi)


def found_crop_png(cfg, doc_id: str, spec: tuple[str, int, int, dict], dpi: int = CROP_DPI, alone: bool = False) -> bytes:
    """The PNG band of a row, (table, index, page, row), where its page prints it; raises UserError when that can't be found."""
    from diagnoser.pdflib import pymupdf

    table, index, page_num, _row = spec
    doc = _open_checked_pdf(cfg, doc_id)
    if doc is None:
        raise UserError(f"document {doc_id}'s file isn't a PDF where the inventory saw it")
    with doc:
        box = _boxes_in(doc, [spec], alone).get((table, index))
        if box is None:
            raise UserError("that row couldn't be located on the page")
        return doc[page_num - 1].get_pixmap(dpi=dpi, clip=pymupdf.Rect(*box)).tobytes("png")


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


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
