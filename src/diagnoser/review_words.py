"""The words of the review screen: each table's fields, labels and choices, and the kinds of check in words.

Split from review.py, which re-exports those that something uses."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from diagnoser import date_order, family, ideas, left_out, measurements, medicine_lines
from diagnoser.dates import day_words
from diagnoser.records import HAPPENED
from diagnoser.regimen import CONTEXTS as _CONTEXTS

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


def _fact_key(text: str | None) -> str:
    return " ".join(re.sub(r"[^\w\s]+", " ", unicodedata.normalize("NFC", text or "").casefold()).split())


def labels(table: str) -> dict[str, str]:
    """The words for a table's fields on the owner's pages."""
    return FIELD_LABELS | _OWN_LABELS.get(table, {})


def shown(table: str, field: str, value) -> str:
    """A field's value as the owner's pages print it: a choice in its words, and a date with the month as a word."""
    if field in _SHOWN_AS_DATES:
        return day_words(str(value or ""))
    _, choices = CHOICES.get(table, {}).get(field, ("", ()))
    return dict(choices).get(value) or str(value or "")


def _tables() -> dict[str, tuple[str, tuple[str, ...]]]:
    """Every table on the screen: table -> (form prefix, fields)."""
    return {"lab_results": ("lab", LAB_FIELDS)} | {t: (p, fs) for t, (p, _h, fs) in OTHER_TABLES.items()}


MEASURED_TEXT = ("section", "site", "method", "ref_text", "value_text", "position")  # a measurement's free text, scrubbed as it is read
# The free text of a vaccination, a procedure, a relative's illness, a questionnaire, a culture and an antibiotic, scrubbed the same way.
EVENT_TEXT = {t: tuple(f for f in OTHER_TABLES[t][2] if f not in ("status", "score_max", _DATED.get(t), *_CODED)) for t in _LISTED}
THOUGHT_TEXT = {t: tuple(f for f in OTHER_TABLES[t][2] if f not in CHOICES[t]) for t in ("symptoms", "ideas")}  # and of a symptom and an idea


def _real_date(text: str) -> bool:
    """A date (and time) that matched its pattern and is on the calendar and the clock."""
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return False
    return True


def _text(v) -> str:
    return "" if v is None else str(v).strip()
