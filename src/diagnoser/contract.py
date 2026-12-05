"""The extraction contract: what a transcriber returns for one document (PLAN §3, §6 M1.2-M1.3).

Gemini only transcribes and structures (PLAN §4.6): every value is copied as
printed, as a string, and nothing is interpreted. Checks, flags against the
ranges and normalization happen afterwards, in code (`extract`, M1.2). The
schemas forbid extra keys, so a reply that drifts from the contract fails
validation instead of slipping a field past review.

`PROMPT_VERSION` names the prompt and the schema together. Change either and
bump it: extractions are cached by file hash and prompt version, so a bump
re-extracts on the next run and an unchanged pair never pays twice.
`tests/test_contract.py` pins a hash of both, so a change can't land unbumped.
"""

from __future__ import annotations

import hashlib
import json

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

PROMPT_VERSION = "extract-2"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LabRow(_Strict):
    page: int = Field(ge=1, description="1-based page number the row is printed on")
    analyte: str = Field(description="the test name exactly as printed")
    value: str = Field(description="the result exactly as printed, including any < or > sign")
    unit: str | None = Field(default=None, description="the unit as printed")
    ref_range: str | None = Field(default=None, description="the reference range exactly as printed")
    flag: str | None = Field(default=None, description="an H, L or other flag printed beside the result")
    collected_at: str | None = Field(default=None, description="the collection date or time as printed")
    specimen: str | None = None


class ConditionRow(_Strict):
    page: int = Field(ge=1)
    label: str
    icd10: str | None = None
    status: str | None = None
    onset: str | None = None


class AllergyRow(_Strict):
    page: int = Field(ge=1)
    substance: str
    reaction: str | None = None
    severity: str | None = None


class ImagingRow(_Strict):
    page: int = Field(ge=1)
    modality: str | None = None
    region: str | None = None
    impression: str | None = None
    incidental: str | None = None


class NoteRow(_Strict):
    page: int = Field(ge=1)
    section: str | None = None
    text: str


class FollowUpRow(_Strict):
    page: int = Field(ge=1)
    text: str
    due_by: str | None = None


class MedMentionRow(_Strict):
    """A medication named in the document; reviewed on the screen, then loaded into `record_med_mentions` (M2a)."""

    page: int = Field(ge=1)
    name_raw: str = Field(description="the medication's name exactly as printed, brand or generic, with its strength if printed with it")
    dose_raw: str | None = Field(default=None, description="the dose as printed, as 20 mg or 1 tablet")
    sig_raw: str | None = Field(default=None, description="how it is taken, as printed, as once daily at night")
    context: Literal["med_list", "started", "stopped", "prescribed", "allergy"] | None = Field(
        default=None,
        description="where it is named: med_list (a list of current medications), started, stopped, prescribed, or allergy",
    )


class Extraction(_Strict):
    doc_type: str = Field(description="lab_report, visit_note, imaging_report, referral, letter or other")
    doc_date: str | None = None
    facility: str | None = None
    clinician: str | None = None
    lab_results: list[LabRow] = []
    conditions: list[ConditionRow] = []
    allergies: list[AllergyRow] = []
    imaging_studies: list[ImagingRow] = []
    notes: list[NoteRow] = []
    follow_ups: list[FollowUpRow] = []
    med_mentions: list[MedMentionRow] = []


PROMPT = """\
You transcribe one medical document into JSON that follows the given schema.

Rules:
- Copy every value exactly as printed, as a string: keep "<", ">", decimal
  places and units as they appear. Never compute, convert, round or correct.
- One lab_results item per printed result row. The test name, its value, its
  unit and its reference range must come from the same printed row.
- Put the reference range in ref_range, never in value.
- Give the 1-based page number of every item.
- One med_mentions item per medication the document names: in a medication
  list, started, stopped or prescribed in the text, or named as an allergy.
  Copy name, dose and instructions as printed; don't look up or expand them.
- Leave out the patient's identity: no names, dates of birth, addresses,
  phone numbers, emails, record numbers or other identifiers, in any field.
- Do not interpret, summarize or add medical judgement. If a field is not
  printed, leave it out.
- The text layer, when given, is the document's own text for that page; use
  it to read characters, and the image to see which values share a row.
"""


def contract_hash() -> str:
    """A hash of the prompt and the schema, which tests pin to `PROMPT_VERSION`."""
    blob = json.dumps({"prompt": PROMPT, "schema": Extraction.model_json_schema()}, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def validate(raw: dict) -> Extraction:
    """Parse a transcriber's reply. The error names field paths and error kinds, never the values."""
    from diagnoser.errors import UserError

    try:
        return Extraction.model_validate(raw)
    except ValidationError as exc:
        where = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '(top)'}: {e['type']}" for e in exc.errors(include_input=False, include_url=False)[:10]
        )
        raise UserError(f"the transcriber's reply doesn't fit the extraction contract ({where})") from None


# ---- route B: a Markdown or plain-text document (PLAN §6.4) -------------------------
#
# The same transcription with the text alone: every row cites the numbered lines it
# comes from (`line`, and `line_end` for a run of lines) in place of a page. Its own
# version, pinned beside the PDF one; the cache key adds the converter's version.

TEXT_PROMPT_VERSION = "text-1"


class _Lines(_Strict):
    line: int = Field(ge=1, description="the number of the first line the item is written on")
    line_end: int | None = Field(default=None, ge=1, description="the number of the last line, when the item runs over several")


class TextLabRow(_Lines):
    analyte: str = Field(description="the test name exactly as written")
    value: str = Field(description="the result exactly as written, including any < or > sign")
    unit: str | None = Field(default=None, description="the unit as written")
    ref_range: str | None = Field(default=None, description="the reference range exactly as written")
    flag: str | None = Field(default=None, description="an H, L or other flag written beside the result")
    collected_at: str | None = Field(default=None, description="the collection date or time as written")
    specimen: str | None = None


class TextConditionRow(_Lines):
    label: str
    icd10: str | None = None
    status: str | None = None
    onset: str | None = None


class TextAllergyRow(_Lines):
    substance: str
    reaction: str | None = None
    severity: str | None = None


class TextImagingRow(_Lines):
    modality: str | None = None
    region: str | None = None
    impression: str | None = None
    incidental: str | None = None


class TextNoteRow(_Lines):
    section: str | None = None
    text: str


class TextFollowUpRow(_Lines):
    text: str
    due_by: str | None = None


class TextMedMentionRow(_Lines):
    name_raw: str = Field(description="the medication's name exactly as written, brand or generic, with its strength if written with it")
    dose_raw: str | None = Field(default=None, description="the dose as written, as 20 mg or 1 tablet")
    sig_raw: str | None = Field(default=None, description="how it is taken, as written, as once daily at night")
    context: Literal["med_list", "started", "stopped", "prescribed", "allergy"] | None = Field(
        default=None,
        description="where it is named: med_list (a list of current medications), started, stopped, prescribed, or allergy",
    )


class TextExtraction(_Strict):
    doc_type: str = Field(description="lab_report, visit_note, imaging_report, referral, letter, personal_note or other")
    doc_date: str | None = None
    facility: str | None = None
    clinician: str | None = None
    lab_results: list[TextLabRow] = []
    conditions: list[TextConditionRow] = []
    allergies: list[TextAllergyRow] = []
    imaging_studies: list[TextImagingRow] = []
    notes: list[TextNoteRow] = []
    follow_ups: list[TextFollowUpRow] = []
    med_mentions: list[TextMedMentionRow] = []


TEXT_PROMPT = """\
You transcribe one medical document, given as numbered lines of text, into JSON
that follows the given schema.

Rules:
- Copy every value exactly as written, as a string: keep "<", ">", decimal
  places and units as they appear. Never compute, convert, round or correct.
- One lab_results item per written result. The test name, its value, its unit
  and its reference range must come from the same line or run of lines.
- Put the reference range in ref_range, never in value. A date is never a value.
- Give every item the number of the line it is written on, in line, and the
  last line in line_end when it runs over several lines. The numbers are the
  ones before each line; never count lines yourself.
- One med_mentions item per medication the document names: in a medication
  list, started, stopped or prescribed in the text, or named as an allergy.
  Copy name, dose and instructions as written; don't look up or expand them.
- Leave out the patient's identity: no names, dates of birth, addresses, phone
  numbers, emails, record numbers or other identifiers, in any field. Text
  shown as [redacted] stays out.
- The Markdown marks (#, *, _, |, -) are layout, not values.
- Do not interpret, summarize or add medical judgement. If a field is not
  written, leave it out.
"""


def text_contract_hash() -> str:
    """A hash of the text prompt and its schema, which tests pin to `TEXT_PROMPT_VERSION`."""
    blob = json.dumps({"prompt": TEXT_PROMPT, "schema": TextExtraction.model_json_schema()}, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def validate_text(raw: dict) -> TextExtraction:
    """Parse a transcriber's reply for a text document; the error names field paths and kinds, never values."""
    from diagnoser.errors import UserError

    try:
        return TextExtraction.model_validate(raw)
    except ValidationError as exc:
        where = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '(top)'}: {e['type']}" for e in exc.errors(include_input=False, include_url=False)[:10]
        )
        raise UserError(f"the transcriber's reply doesn't fit the text extraction contract ({where})") from None
