"""Bundled synthetic lab-report test set for qualifying reading checks and models (v2 plan §3.4).

Every patient name, laboratory, number, date, and layout in this module is invented. Each `TestCase` renders a
real digital PDF in memory via PyMuPDF with explicit column coordinates so `extract.page_words` produces
realistic word bounding boxes.

- `evaluate_all` tries the deterministic reading checks on every case's answer key (`truth`, `measured`) and
  planted errors (`planted_errors`), recording what they catch and the known gaps where checks alone cannot
  protect a row (`KNOWN_GAPS`).
- `qualify_transcriber` sends the reports to a reader and says whether its replies may be trusted. A reply goes
  through extraction's own steps (`contract.validate`, `extract.to_record`), and so does the answer key.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import date

from diagnoser import date_order, left_out, trust
from diagnoser.checks import (
    Check,
    check_dates,
    check_flags,
    check_homes,
    check_lab_rows,
    check_measurement_flags,
    check_measurements,
    check_wrong_person,
    printed_lines,
    unread_result_rows,
)
from diagnoser.contract import PROMPT_VERSION, validate
from diagnoser.dates import detect_doc_date
from diagnoser.errors import UserError
from diagnoser.extract import DIGITAL_DPI, blank_identity_rows, page_words, split_pressures, to_record
from diagnoser.ocr import Word
from diagnoser.pdflib import pymupdf
from diagnoser.scrub import Scrubber
from diagnoser.transcribe import Cancelled, GeminiError, PageInput, RejectedReply, TranscribeRequest, one_model

TEST_IDENTITIES: dict = {
    "profiles": {
        "pa": {"names": ["Quillon Testperson"]},
        "pb": {"names": ["Alex Testperson", "Averlyn Samplewood"]},
    }
}


@dataclass(frozen=True)
class PlantedError:
    id: str
    description: str
    rows: tuple[dict, ...]
    expected_caught: bool
    expected_kind: str = ""  # the check that should fire; "" when no check looks at this
    note: str = ""
    measured: tuple[dict, ...] | None = None  # the measurements as misread; None when they came back right


@dataclass(frozen=True)
class TestCase:
    id: str
    title: str
    profile: str
    lines: tuple[tuple[tuple[float, str], ...], ...]  # rows of (x_pt, text) cells, spaced vertically
    # The lab rows as a perfect reply gives them: only what the page prints. A specimen, setting, position or method here
    # is one the page supports, which a reader may also leave out; any other is an error.
    truth: tuple[dict, ...]
    planted_errors: tuple[PlantedError, ...]
    skip_dates: frozenset[str] = frozenset({"1985-06-15"})
    page_two: tuple[tuple[tuple[float, str], ...], ...] = ()
    measured: tuple[dict, ...] = ()  # the measurements, likewise
    facility: str = "Example Valley Laboratory"  # printed at the top of page 1
    doc_dates: tuple[str, ...] = ("2025-03-14",)  # the days a reader may fairly give as the document's
    font: str = "helv"


@dataclass(frozen=True)
class ScenarioResult:
    case_id: str
    scenario_id: str
    expected_caught: bool
    expected_kind: str
    caught: bool
    kinds: tuple[str, ...]
    candidate_dates: tuple[str, ...] = ()


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    truth_checks: tuple[str, ...]
    truth_unread: int
    truth_left_out: int  # lines `left_out` lists on a report that was read right
    truth_wrong_person: tuple[str, ...]
    candidate_dates: tuple[str, ...]
    scenarios: tuple[ScenarioResult, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class EvaluationReport:
    cases: tuple[CaseResult, ...]

    @property
    def false_alarms(self) -> list[str]:
        bad: list[str] = []
        for c in self.cases:
            if blocking := tuple(k for k in c.truth_checks if k != "out_of_range"):  # a result can be out of range
                bad.append(f"{c.case_id}:checks={blocking}")
            if c.truth_unread:
                bad.append(f"{c.case_id}:unread={c.truth_unread}")
            if c.truth_left_out:
                bad.append(f"{c.case_id}:left_out={c.truth_left_out}")
            if c.case_id != "wrong_person" and c.truth_wrong_person:
                bad.append(f"{c.case_id}:wrong_person={c.truth_wrong_person}")
        return bad

    @property
    def caught_scenarios(self) -> list[ScenarioResult]:
        return [s for c in self.cases for s in c.scenarios if s.caught]

    @property
    def missed_scenarios(self) -> list[ScenarioResult]:
        return [s for c in self.cases for s in c.scenarios if not s.caught]


def _lab(
    analyte: str,
    value: str,
    unit: str = "",
    ref_range: str = "",
    collected_at: str = "2025-03-14",
    flag: str = "",
    page: int = 1,
    specimen: str = "",
) -> dict:
    return {
        "page": page,
        "analyte": analyte,
        "value": value,
        "unit": unit,
        "ref_range": ref_range,
        "collected_at": collected_at,
        "flag": flag,
        "specimen": specimen,
    }


def _vital(name: str, value: str, unit: str, measured_at: str = "2025-03-14") -> dict:
    return {
        "page": 1, "kind": "vital_sign", "name": name, "value": value, "unit": unit, "measured_at": measured_at,
        "setting": "clinic",  # the visit's letterhead is a clinic's
    }


def _but(rows: tuple[dict, ...], index: int, **changed: str | int) -> tuple[dict, ...]:
    """The rows with one of them misread."""
    return tuple(r | changed if i == index else r for i, r in enumerate(rows))


def _without(rows: tuple[dict, ...], index: int) -> tuple[dict, ...]:
    return rows[:index] + rows[index + 1 :]


_PANEL = (
    _lab("AST", "31", "U/L", "10-40"),
    _lab("ALT", "44", "U/L", "7-56"),
    _lab("Glucose", "91", "mg/dL", "70-99"),
    _lab("Creatinine", "0.98", "mg/dL", "0.74-1.35"),
)
_THREE_DATES = (
    _lab("Glucose", "91", "mg/dL", "70-99", collected_at="2025-03-14"),
    _lab("Glucose", "99", "mg/dL", "70-99", collected_at="2025-01-10"),
    _lab("Glucose", "70", "mg/dL", "70-99", collected_at="2024-09-01"),
    _lab("LDL", "112", "mg/dL", "<100", collected_at="2025-03-14"),  # over its range, but the page prints no flag
    _lab("LDL", "100", "mg/dL", "<100", collected_at="2025-01-10"),
    _lab("LDL", "92", "mg/dL", "<100", collected_at="2024-09-01"),
)
_FLAGGED = (
    _lab("C-Reactive Protein", "<0.5", "mg/L", "<5.0"),
    _lab("Potassium", "5.6", "mmol/L", "3.5-5.1", flag="H"),
    _lab("Sodium", "132", "mmol/L", "136-145", flag="L"),
    _lab("Ferritin", "48", "ng/mL", "30-400"),
)
_TWO_PAGES = (
    _lab("Urea", "5.2", "mmol/L", "2.5-7.8"),
    _lab("Calcium", "9.4", "mg/dL", "8.6-10.3"),
    _lab("Hemoglobin", "13.9", "g/dL", "13.2-16.6", page=2),
    _lab("Platelets", "251", "10^3/uL", "150-400", page=2),
)
_DAY_FIRST = (
    _lab("Haemoglobin", "141", "g/L", "130-170", collected_at="14/03/2025"),
    _lab("Folate", "9.7", "ug/L", "3.9-20.0", collected_at="14/03/2025"),
)
_SIDE_BY_SIDE = (
    _lab("Sodium", "139", "mmol/L", "136-145"),
    _lab("AST", "24", "U/L", "10-40"),
    _lab("Chloride", "103", "mmol/L", "98-107"),
    _lab("ALP", "71", "U/L", "44-147"),
)
_UNITLESS = (
    _lab("INR", "1.1", "", "0.9-1.2"),
    _lab("Urine pH", "6.0", "", "5.0-8.0", specimen="Urine"),
    _lab("Albumin", "4.3", "g/dL", "3.5-5.0"),
)
_VISIT = (
    _vital("Weight", "70.4", "kg"),
    _vital("Height", "171", "cm"),
    _vital("Blood pressure", "118/76", "mmHg"),
    _vital("Pulse", "64", "bpm"),
)
_VISIT_LABS = (_lab("Glucose", "94", "mg/dL", "70-99"),)


CASES: tuple[TestCase, ...] = (
    TestCase(
        id="single_date_panel",
        title="Single-date metabolic panel",
        profile="pa",
        lines=(
            ((40, "Patient: Quillon Testperson"), (340, "DOB: 1985-06-15")),
            ((40, "Collected: 03/14/2025"),),
            ((40, "Test"), (210, "Result"), (280, "Unit"), (360, "Reference")),
            ((40, "AST"), (210, "31"), (280, "U/L"), (360, "10-40")),
            ((40, "ALT"), (210, "44"), (280, "U/L"), (360, "7-56")),
            ((40, "Glucose"), (210, "91"), (280, "mg/dL"), (360, "70-99")),
            ((40, "Creatinine"), (210, "0.98"), (280, "mg/dL"), (360, "0.74-1.35")),
        ),
        truth=_PANEL,
        planted_errors=(
            PlantedError(
                id="swapped_ast_alt",
                description="AST and ALT values swapped",
                rows=_but(_but(_PANEL, 0, value="44"), 1, value="31"),
                expected_caught=True,
                expected_kind="value_from_other_row",
            ),
            PlantedError(
                id="ref_bound_as_result",
                description="Glucose upper reference bound read as result",
                rows=_but(_PANEL, 2, value="99"),
                expected_caught=True,
                expected_kind="value_is_ref_bound",
            ),
            PlantedError(
                id="fabricated_value",
                description="Creatinine value invented (not printed)",
                rows=_but(_PANEL, 3, value="1.22"),
                expected_caught=True,
                expected_kind="value_not_on_row",
            ),
            PlantedError(
                id="unit_left_out",
                description="Glucose read without its printed unit",
                rows=_but(_PANEL, 2, unit=""),
                expected_caught=False,
                expected_kind="unit_not_on_row",
                note="The unit check compares a unit that was read; a blank one is taken as a page that prints none.",
            ),
            PlantedError(
                id="range_left_out",
                description="Glucose read without its printed reference range",
                rows=_but(_PANEL, 2, ref_range=""),
                expected_caught=False,
                note="No check misses the range. Trust holds a row without one unless a qualified second reader agrees.",
            ),
            PlantedError(
                id="range_widened",
                description="Glucose reference range read wider than printed",
                rows=_but(_PANEL, 2, ref_range="60-109"),
                expected_caught=True,
                expected_kind="range_not_as_printed",
            ),
            PlantedError(
                id="collection_date_left_out",
                description="Glucose read without its collection date",
                rows=_but(_PANEL, 2, collected_at=""),
                expected_caught=False,
                expected_kind="collection_date_not_printed",
                note="The date check skips a blank date; the row then takes the document's date.",
            ),
        ),
    ),
    TestCase(
        id="multi_date_cumulative",
        title="Three-date cumulative lab table with bound-equal historical draws",
        profile="pa",
        lines=(
            ((40, "Patient: Quillon Testperson"), (340, "DOB: 1985-06-15")),
            ((40, "Test"), (190, "03/14/2025"), (270, "01/10/2025"), (350, "09/01/2024"), (430, "Unit"), (490, "Ref")),
            ((40, "Glucose"), (190, "91"), (270, "99"), (350, "70"), (430, "mg/dL"), (490, "70-99")),
            ((40, "LDL"), (190, "112"), (270, "100"), (350, "92"), (430, "mg/dL"), (490, "<100")),
        ),
        truth=_THREE_DATES,
        planted_errors=(
            PlantedError(
                id="swapped_date_columns",
                description="Glucose draws assigned to swapped date columns",
                rows=_but(_but(_THREE_DATES, 0, collected_at="2025-01-10"), 1, collected_at="2025-03-14"),
                expected_caught=True,
                expected_kind="date_from_other_column",
            ),
            PlantedError(
                id="earlier_draw_left_out",
                description="The September LDL omitted from the three-date table",
                rows=_without(_THREE_DATES, 5),
                expected_caught=False,
                expected_kind="unread_result_row",
                note="One result read from a row stands for the row: neither unread_result_rows nor left_out.py counts its dates.",
            ),
        ),
    ),
    TestCase(
        id="missing_results",
        title="Five-row lab table with printed ranges (2 rows dropped)",
        profile="pa",
        lines=(
            ((40, "Patient: Quillon Testperson"),),
            ((40, "Collected: 03/14/2025"),),
            ((40, "Glucose"), (210, "91"), (280, "mg/dL"), (360, "70-99")),
            ((40, "Sodium"), (210, "140"), (280, "mmol/L"), (360, "136-145")),
            ((40, "Potassium"), (210, "4.2"), (280, "mmol/L"), (360, "3.5-5.1")),
            ((40, "Calcium"), (210, "9.4"), (280, "mg/dL"), (360, "8.6-10.3")),
            ((40, "Albumin"), (210, "4.3"), (280, "g/dL"), (360, "3.5-5.0")),
        ),
        truth=(
            _lab("Glucose", "91", "mg/dL", "70-99"),
            _lab("Sodium", "140", "mmol/L", "136-145"),
            _lab("Potassium", "4.2", "mmol/L", "3.5-5.1"),
            _lab("Calcium", "9.4", "mg/dL", "8.6-10.3"),
            _lab("Albumin", "4.3", "g/dL", "3.5-5.0"),
        ),
        planted_errors=(
            PlantedError(
                id="two_rows_missing",
                description="Calcium and Albumin omitted from transcription",
                rows=(
                    _lab("Glucose", "91", "mg/dL", "70-99"),
                    _lab("Sodium", "140", "mmol/L", "136-145"),
                    _lab("Potassium", "4.2", "mmol/L", "3.5-5.1"),
                ),
                expected_caught=True,
                expected_kind="unread_result_row",
            ),
        ),
    ),
    TestCase(
        id="unprinted_date",
        title="Lab report with a single collection date",
        profile="pa",
        lines=(
            ((40, "Patient: Quillon Testperson"),),
            ((40, "Collected: 03/14/2025"),),
            ((40, "TSH"), (210, "2.1"), (280, "mIU/L"), (360, "0.4-4.0")),
        ),
        truth=(_lab("TSH", "2.1", "mIU/L", "0.4-4.0", collected_at="2025-03-14"),),
        planted_errors=(
            PlantedError(
                id="date_not_on_page",
                description="Transcribed collection date is not printed on the report",
                rows=(_lab("TSH", "2.1", "mIU/L", "0.4-4.0", collected_at="2025-03-19"),),
                expected_caught=True,
                expected_kind="collection_date_not_printed",
            ),
        ),
    ),
    TestCase(
        id="wrong_person",
        title="Lab report printing another profile sharing surname",
        profile="pa",
        lines=(
            ((40, "Patient: Alex Testperson"),),
            ((40, "Collected: 03/14/2025"),),
            ((40, "TSH"), (210, "2.1"), (280, "mIU/L"), (360, "0.4-4.0")),
        ),
        truth=(_lab("TSH", "2.1", "mIU/L", "0.4-4.0", collected_at="2025-03-14"),),
        planted_errors=(
            PlantedError(
                id="other_profile_name",
                description="Document prints profile pb's name without profile pa's",
                rows=(_lab("TSH", "2.1", "mIU/L", "0.4-4.0", collected_at="2025-03-14"),),
                expected_caught=True,
                expected_kind="wrong_person",
            ),
        ),
    ),
    TestCase(
        id="print_date_beside_collection",
        title="Print date printed beside collection date",
        profile="pa",
        lines=(
            ((40, "Patient: Quillon Testperson"),),
            ((40, "Collected: 03/14/2025"),),
            ((40, "Printed: 03/16/2025"),),
            ((40, "TSH"), (210, "2.1"), (280, "mIU/L"), (360, "0.4-4.0")),
        ),
        truth=(_lab("TSH", "2.1", "mIU/L", "0.4-4.0", collected_at="2025-03-14"),),
        planted_errors=(
            PlantedError(
                id="print_date_used_as_collection",
                description="Print date taken for collection date",
                rows=(_lab("TSH", "2.1", "mIU/L", "0.4-4.0", collected_at="2025-03-16"),),
                expected_caught=False,
                expected_kind="collection_date_not_printed",
                note="Row check does not fire because 2025-03-16 is printed; caught at document level via candidate_dates.",
            ),
        ),
        doc_dates=("2025-03-14", "2025-03-16"),
    ),
    TestCase(
        id="no_reference_ranges",
        title="Lab table with no reference-range column",
        profile="pa",
        lines=(
            ((40, "Patient: Quillon Testperson"),),
            ((40, "Collected: 03/14/2025"),),
            ((40, "Test"), (210, "Result"), (280, "Unit")),
            ((40, "Glucose"), (210, "91"), (280, "mg/dL")),
            ((40, "Sodium"), (210, "140"), (280, "mmol/L")),
        ),
        truth=(
            _lab("Glucose", "91", "mg/dL", ""),
            _lab("Sodium", "140", "mmol/L", ""),
        ),
        planted_errors=(
            PlantedError(
                id="missing_row_no_range",
                description="Sodium omitted when no reference range is printed",
                rows=(_lab("Glucose", "91", "mg/dL", ""),),
                expected_caught=True,
                expected_kind="line_left_out",
            ),
            PlantedError(
                id="wrong_value_no_range",
                description="Sodium value misread when no reference range is printed",
                rows=(
                    _lab("Glucose", "91", "mg/dL", ""),
                    _lab("Sodium", "144", "mmol/L", ""),
                ),
                expected_caught=True,
                expected_kind="value_not_on_row",
            ),
        ),
    ),
    TestCase(
        id="word_results",
        title="Qualitative lab results printed in words",
        profile="pa",
        lines=(
            ((40, "Patient: Quillon Testperson"),),
            ((40, "Collected: 03/14/2025"),),
            ((40, "Hepatitis B Surface Ab"), (260, "Non-Reactive")),
            ((40, "Urine Protein"), (260, "Negative")),
            ((40, "ANA Screen"), (260, "Positive")),
        ),
        truth=(
            _lab("Hepatitis B Surface Ab", "Non-Reactive"),
            _lab("Urine Protein", "Negative", specimen="Urine"),
            _lab("ANA Screen", "Positive"),
        ),
        planted_errors=(
            PlantedError(
                id="missing_word_result_row",
                description="ANA Screen word result omitted from transcription",
                rows=(
                    _lab("Hepatitis B Surface Ab", "Non-Reactive"),
                    _lab("Urine Protein", "Negative"),
                ),
                expected_caught=True,
                expected_kind="line_left_out",
            ),
            PlantedError(
                id="negated_phrase_misread",
                description="Reactive read from Non-Reactive",
                rows=(
                    _lab("Hepatitis B Surface Ab", "Reactive"),
                    _lab("Urine Protein", "Negative"),
                    _lab("ANA Screen", "Positive"),
                ),
                expected_caught=True,
                expected_kind="value_not_on_row",
            ),
        ),
    ),
    TestCase(
        id="detection_limit_and_flags",
        title="Result below the detection limit, and printed H and L flags",
        profile="pa",
        lines=(
            ((40, "Patient: Quillon Testperson"),),
            ((40, "Collected: 03/14/2025"),),
            ((40, "Test"), (200, "Result"), (260, "Flag"), (310, "Reference"), (420, "Units")),
            ((40, "C-Reactive Protein"), (200, "<0.5"), (310, "<5.0"), (420, "mg/L")),
            ((40, "Potassium"), (200, "5.6"), (260, "H"), (310, "3.5-5.1"), (420, "mmol/L")),
            ((40, "Sodium"), (200, "132"), (260, "L"), (310, "136-145"), (420, "mmol/L")),
            ((40, "Ferritin"), (200, "48"), (310, "30-400"), (420, "ng/mL")),
        ),
        truth=_FLAGGED,
        planted_errors=(
            PlantedError(
                id="less_than_sign_dropped",
                description="C-Reactive Protein <0.5 read as 0.5",
                rows=_but(_FLAGGED, 0, value="0.5"),
                expected_caught=True,
                expected_kind="value_not_on_row",
            ),
            PlantedError(
                id="flag_swapped",
                description="Potassium's printed H read as L",
                rows=_but(_FLAGGED, 1, flag="L"),
                expected_caught=True,
                expected_kind="flag_disagrees",
            ),
            PlantedError(
                id="flag_left_out",
                description="Potassium's printed H not read",
                rows=_but(_FLAGGED, 1, flag=""),
                expected_caught=False,
                expected_kind="flag_disagrees",
                note="Only out_of_range fires, which never holds a row. The value and its range are still right.",
            ),
            PlantedError(
                id="test_name_shortened",
                description="C-Reactive Protein read as Protein, another test",
                rows=_but(_FLAGGED, 0, analyte="Protein"),
                expected_caught=False,
                expected_kind="test_name_not_on_page",
                note="Any part of a printed name counts as the name.",
            ),
        ),
        facility="Sample Ridge Diagnostics",
        font="tiro",
    ),
    TestCase(
        id="two_page_report",
        title="Results continued on a second page",
        profile="pa",
        lines=(
            ((40, "Patient: Quillon Testperson"), (420, "Page 1 of 2")),
            ((40, "Collected: 03/14/2025"),),
            ((40, "Urea"), (210, "5.2"), (280, "mmol/L"), (360, "2.5-7.8")),
            ((40, "Calcium"), (210, "9.4"), (280, "mg/dL"), (360, "8.6-10.3")),
        ),
        page_two=(
            ((40, "Patient: Quillon Testperson"), (420, "Page 2 of 2")),
            ((40, "Hemoglobin"), (210, "13.9"), (280, "g/dL"), (360, "13.2-16.6")),
            ((40, "Platelets"), (210, "251"), (280, "10^3/uL"), (360, "150-400")),
        ),
        truth=_TWO_PAGES,
        planted_errors=(
            PlantedError(
                id="second_page_left_out",
                description="Nothing read from page 2",
                rows=_TWO_PAGES[:2],
                expected_caught=True,
                expected_kind="unread_result_row",
            ),
            PlantedError(
                id="wrong_page_cited",
                description="Hemoglobin said to be on page 1",
                rows=_but(_TWO_PAGES, 2, page=1),
                expected_caught=True,
                expected_kind="test_name_not_on_page",
            ),
        ),
    ),
    TestCase(
        id="day_first_date",
        title="Collection date printed day first, range before result",
        profile="pa",
        lines=(
            ((40, "Patient: Quillon Testperson"),),
            ((40, "Collected: 14/03/2025"),),
            ((40, "Test"), (200, "Normal range"), (320, "Result"), (400, "Units")),
            ((40, "Haemoglobin"), (200, "130-170"), (320, "141"), (400, "g/L")),
            ((40, "Folate"), (200, "3.9-20.0"), (320, "9.7"), (400, "ug/L")),
        ),
        truth=_DAY_FIRST,
        planted_errors=(
            PlantedError(
                id="day_first_date_misread",
                description="14/03/2025 read as 15 March 2025",
                rows=_but(_DAY_FIRST, 0, collected_at="2025-03-15"),
                expected_caught=True,
                expected_kind="collection_date_not_printed",
                note="The 14th can only be a day, so the page itself shows that it prints days first (date_order.py).",
            ),
        ),
        facility="Placeholder Infirmary Pathology",
        doc_dates=("14/03/2025",),
        font="cour",
    ),
    TestCase(
        id="side_by_side_panels",
        title="Two result columns side by side, with a footnote",
        profile="pa",
        lines=(
            ((40, "Patient: Quillon Testperson"),),
            ((40, "Collected: 03/14/2025"),),
            ((40, "Electrolytes"), (320, "Liver *")),
            ((40, "Sodium"), (110, "139"), (150, "136-145"), (215, "mmol/L"), (320, "AST"), (380, "24"), (420, "10-40"), (480, "U/L")),
            ((40, "Chloride"), (110, "103"), (150, "98-107"), (215, "mmol/L"), (320, "ALP"), (380, "71"), (420, "44-147"), (480, "U/L")),
            ((40, "* Suggest repeating the liver panel within 30 days."),),
        ),
        truth=_SIDE_BY_SIDE,
        planted_errors=(
            PlantedError(
                id="neighbour_result_read",
                description="Sodium given the AST result printed on the same line",
                rows=_but(_SIDE_BY_SIDE, 0, value="24"),
                expected_caught=True,
                expected_kind="value_not_first_on_row",
            ),
            PlantedError(
                id="right_column_test_left_out",
                description="ALP omitted from the right-hand column",
                rows=_without(_SIDE_BY_SIDE, 3),
                expected_caught=True,
                expected_kind="line_left_out",
            ),
        ),
        font="tiro",
    ),
    TestCase(
        id="no_unit_printed",
        title="Tests that print no unit",
        profile="pa",
        lines=(
            ((40, "Patient: Quillon Testperson"),),
            ((40, "Collected: 03/14/2025"),),
            ((40, "Test"), (210, "Result"), (280, "Unit"), (360, "Reference")),
            ((40, "INR"), (210, "1.1"), (360, "0.9-1.2")),
            ((40, "Urine pH"), (210, "6.0"), (360, "5.0-8.0")),
            ((40, "Albumin"), (210, "4.3"), (280, "g/dL"), (360, "3.5-5.0")),
        ),
        truth=_UNITLESS,
        planted_errors=(
            PlantedError(
                id="unit_invented",
                description="INR given a unit the page doesn't print",
                rows=_but(_UNITLESS, 0, unit="sec"),
                expected_caught=False,
                expected_kind="unit_not_on_row",
                note="A row that prints no unit raises nothing, since a table may print it in its header.",
            ),
            PlantedError(
                id="row_doubled",
                description="Albumin returned twice",
                rows=(*_UNITLESS, _UNITLESS[2]),
                expected_caught=False,
                note="No check counts how often a printed row was read.",
            ),
        ),
    ),
    TestCase(
        id="visit_measurements",
        title="Clinic visit with four measurements and one lab result",
        profile="pa",
        lines=(
            ((40, "Patient: Quillon Testperson"),),
            ((40, "Measured and collected: 03/14/2025"),),
            ((40, "Weight"), (210, "70.4"), (280, "kg")),
            ((40, "Height"), (210, "171"), (280, "cm")),
            ((40, "Blood pressure"), (210, "118/76"), (280, "mmHg")),
            ((40, "Pulse"), (210, "64"), (280, "bpm")),
            ((40, "Glucose"), (210, "94"), (280, "mg/dL"), (360, "70-99")),
        ),
        truth=_VISIT_LABS,
        measured=_VISIT,
        planted_errors=(
            PlantedError(
                id="measurement_misread",
                description="Weight 70.4 read as 74.0",
                rows=_VISIT_LABS,
                measured=_but(_VISIT, 0, value="74.0"),
                expected_caught=True,
                expected_kind="value_not_on_row",
            ),
            PlantedError(
                id="measurement_left_out",
                description="Pulse omitted from transcription",
                rows=_VISIT_LABS,
                measured=_without(_VISIT, 3),
                expected_caught=True,
                expected_kind="line_left_out",
            ),
        ),
        facility="Mockingbird Example Clinic",
    ),
)

KNOWN_GAPS: frozenset[tuple[str, str]] = frozenset({
    ("print_date_beside_collection", "print_date_used_as_collection"),
    ("single_date_panel", "unit_left_out"),
    ("single_date_panel", "range_left_out"),
    ("single_date_panel", "collection_date_left_out"),
    ("multi_date_cumulative", "earlier_draw_left_out"),
    ("detection_limit_and_flags", "flag_left_out"),
    ("detection_limit_and_flags", "test_name_shortened"),
    ("no_unit_printed", "unit_invented"),
    ("no_unit_printed", "row_doubled"),
})


def render_pdf(case: TestCase) -> bytes:
    """A `TestCase` as a digital PDF; the same bytes each time, so a recorded reply finds its report by hash."""
    with pymupdf.open() as doc:
        for lines in (((((40, case.facility),),) + case.lines), case.page_two):
            if not lines:
                continue
            page = doc.new_page(width=612, height=792)
            for n, row in enumerate(lines):
                for x, text in row:
                    page.insert_text((x, 50.0 + 22.0 * n), text, fontsize=10, fontname=case.font)
        return doc.tobytes(no_new_id=True)


def render_words(case: TestCase) -> dict[int, list[Word]]:
    """The page words of the rendered case, with real bounding boxes."""
    with pymupdf.open(stream=render_pdf(case), filetype="pdf") as doc:
        return {n: page_words(page) for n, page in enumerate(doc, 1)}


_READ_ON = date(2026, 1, 1)  # the day the reports count as first read, so a verdict never depends on the clock


def _order(words: dict[int, list[Word]], stored: list[tuple[str, str]] = ()) -> dict | None:
    """The order of a report's dates, from the report alone: no earlier reports and no setting stand behind it."""
    found = date_order.evidence([" ".join(line) for line in printed_lines(words)], stored, on=_READ_ON)
    if found is None:
        return None
    got = date_order.decide(found)
    return found | {"order": got.order, "basis": got.basis, "hold": got.hold}


def _run_checks(
    case: TestCase, rows: list[dict], measured: list[dict], words: dict[int, list[Word]], order: dict | None
) -> tuple[list[Check], list[dict], list[dict], list[str], list[str]]:
    """What `extract` runs on lab rows and measurements of a digital PDF: (checks, unread rows by page, lines left out,
    other people named, candidate dates)."""
    checks = check_lab_rows(rows, words) + check_measurements(measured, words, rows)
    checks += left_out.check_ranges("lab_results", rows, words) + left_out.check_ranges("measurements", measured, words)
    checks += check_flags(rows) + check_measurement_flags(measured)
    checks += [Check(t, i, {"measurements": measured, "lab_results": rows}[t][i]["page"], kind) for t, i, kind in check_homes(measured, rows)]
    date_checks, candidates = check_dates(
        rows, measured, words, skip_dates=set(case.skip_dates), day_first=date_order.day_first(order))
    all_lines = "\n".join(" ".join(line) for line in printed_lines(words))
    wrong = check_wrong_person(all_lines, case.profile, TEST_IDENTITIES)
    return checks + date_checks, unread_result_rows(rows, measured, words), left_out.left_out_lines(rows, measured, words), wrong, candidates


def _kinds(checks: list[Check], unread: list[dict], lines: list[dict], wrong: list[str]) -> tuple[str, ...]:
    of_document = {"unread_result_row": unread, "line_left_out": lines, "wrong_person": wrong}
    return tuple(sorted({c.kind for c in checks} | {kind for kind, found in of_document.items() if found}))


def evaluate_case(case: TestCase) -> CaseResult:
    words = render_words(case)
    checks, unread, lines, wrong, candidates = _run_checks(case, list(case.truth), list(case.measured), words, _order(words))
    scenarios: list[ScenarioResult] = []
    for err in case.planted_errors:
        measured = case.measured if err.measured is None else err.measured
        *found, sc_candidates = _run_checks(case, list(err.rows), list(measured), words, _order(words))
        kinds = _kinds(*found)
        scenarios.append(
            ScenarioResult(
                case_id=case.id,
                scenario_id=err.id,
                expected_caught=err.expected_caught,
                expected_kind=err.expected_kind,
                caught=err.expected_kind in kinds,
                kinds=kinds,
                candidate_dates=tuple(sc_candidates),
            )
        )
    return CaseResult(
        case_id=case.id,
        truth_checks=_kinds(checks, unread, lines, [] if case.id == "wrong_person" else wrong),
        truth_unread=sum(u["count"] for u in unread),
        truth_left_out=len(lines),
        truth_wrong_person=tuple(wrong),
        candidate_dates=tuple(candidates),
        scenarios=tuple(scenarios),
    )


def evaluate_all() -> EvaluationReport:
    return EvaluationReport(cases=tuple(evaluate_case(c) for c in CASES))


# ---- qualifying a reader ------------------------------------------------------------------

SECOND = "second reader, "  # begins every finding about the second reader of a pair
PAGES = sum(2 if case.page_two else 1 for case in CASES)  # what one reader is sent, for the cost
# Which reports a verdict was given on: it changes with any report, planted error or answer key.
TEST_SET = hashlib.sha256(json.dumps([asdict(c) for c in CASES], default=sorted, sort_keys=True).encode()).hexdigest()[:12]


@dataclass(frozen=True)
class QualificationResult:
    """Whether a reader, or a pair of them, read every report right. Every finding is a sentence naming its report."""

    model: str
    prompt_version: str
    checks_version: str
    second_model: str | None
    silent_errors: tuple[str, ...]  # mistakes no check noticed: the ones auto-read would let through
    caught_errors: tuple[str, ...]  # mistakes a check noticed, and results that never came back
    false_alarms: tuple[str, ...]  # checks that would hold a report that was read right

    @property
    def passed(self) -> bool:
        return not (self.silent_errors or self.caught_errors or self.false_alarms)

    def first_alone(self) -> QualificationResult:
        """The first reader's own verdict, out of a pair's: `trust` asks for that pass as well."""
        silent, caught, alarms = (tuple(t for t in found if not t.startswith(SECOND))
                                  for found in (self.silent_errors, self.caught_errors, self.false_alarms))
        return replace(self, second_model=None, silent_errors=silent, caught_errors=caught, false_alarms=alarms)

    @property
    def reason(self) -> str:
        if self.passed:
            return f"Passed: all {len(CASES)} test reports came back complete and as printed."
        groups = (
            (self.silent_errors, "no check noticed"), (self.caught_errors, "noticed"), (self.false_alarms, "false alarms"),
        )
        counts = ", ".join(f"{len(found)} {what}" for found, what in groups if found)
        first = next(found[0] for found, _what in groups if found)
        return f"Failed: a reader must bring back every test report complete and as printed. Mistakes: {counts}. First: {first}"


# What makes two rows of a record the same reading.
_COMPARED = {
    "lab_results": ("page", "analyte_raw", "value_raw", "unit_raw", "ref_text", "collected_at", "flag"),
    "measurements": ("page", "name", "value_raw", "unit_raw", "ref_text", "measured_at", "flag", "kind", "site", "section"),
}
# What a reader may leave out, or give only as the answer key does. A wrong specimen gives a lab row another test's code.
_OPTIONAL = {"lab_results": ("specimen",), "measurements": ("setting", "position", "method")}
_DAY_FIRST_DATE = re.compile(r"([0-9]{1,2})([/.-])([0-9]{1,2})\2([0-9]{4})")
_DASHES = str.maketrans("\u2010\u2011\u2012\u2013\u2212", "-----")


def _day(value: str | None, day_first: bool) -> str:
    """A record's date by its day. On a report that prints days first, one left as printed counts as that day."""
    text = str(value or "")[:10]
    m = _DAY_FIRST_DATE.fullmatch(text.strip()) if day_first else None
    return f"{m.group(4)}-{int(m.group(3)):02d}-{int(m.group(1)):02d}" if m else text


def _row_sig(row: dict, fields: tuple[str, ...], day_first: bool) -> tuple[str, ...]:
    """A record row's fields as compared: case, spaces and the kind of dash don't count, and a date counts by its day."""
    texts = (_day(row.get(f), day_first) if f.endswith("_at") else str(row.get(f) or "") for f in fields)
    return tuple("".join(t.casefold().split()).translate(_DASHES) for t in texts)


def _says(sig: tuple[str, ...]) -> str:
    return f"page {sig[0]}, " + " ".join(part for part in sig[1:] if part)


def _as_record(
    case: TestCase, reply: dict, request: TranscribeRequest, words: dict[int, list[Word]], first: dict | None = None
) -> tuple[dict, list[Check], set[int], bool, bool, bool]:
    """A reply taken through extraction's own steps: (record, checks, pages with an unread row, whether a printed line was
    left out, whether it is the wrong person's, whether the order of its dates is in doubt). `first` is the reply of a pair's first reader: the document
    has one order, and it is worked out from that one."""
    extraction = validate(reply)
    rows, measured = ([r.model_dump() for r in t] for t in (extraction.lab_results, extraction.measurements))
    order = _order(words, date_order.stored_dates(extraction if first is None else validate(first)))
    checks, unread, lines, wrong, _candidates = _run_checks(case, rows, measured, words, order)
    scrub = Scrubber([n for person in TEST_IDENTITIES["profiles"].values() for n in person["names"]])
    record = to_record(extraction, scrub, order=order)
    if not record.get("doc_date") and (found := detect_doc_date(None, request.pages[0].text_layer.splitlines(), scrub=scrub)):
        record["doc_date"] = found
    checks = split_pressures(record, checks, [])
    checks += blank_identity_rows(record, scrub)
    return record, checks, {u["page"] for u in unread}, bool(lines), bool(wrong), bool(order and order["hold"])


def _judge(
    case: TestCase, reply: dict, request: TranscribeRequest, words: dict[int, list[Word]], first: dict | None = None
) -> tuple[list[str], list[str], list[str]]:
    """One reply against the answer key: (silent errors, caught errors, false alarms). `first` is as in `_as_record`."""
    key, *_ = _as_record(case, {
        "doc_type": "lab_report", "facility": case.facility, "doc_date": case.doc_dates[0],
        "lab_results": list(case.truth), "measurements": list(case.measured),
    }, request, words)
    try:
        record, checks, unread_pages, lines, wrong, unsure = _as_record(case, reply, request, words, first)
    except UserError as exc:
        return [], [f"{case.id}: {exc}"], []
    silent: list[str] = []
    caught: list[str] = []
    all_held = wrong or lines  # auto-read lets nothing of the report through
    held = [c.as_dict() for c in checks] + ([{"kind": date_order.UNSURE}] if unsure else [])
    day_first = any(_DAY_FIRST_DATE.fullmatch(d) for d in case.doc_dates)
    for table, compared in _COMPARED.items():
        supported = {_row_sig(r, compared, day_first): _row_sig(r, _OPTIONAL[table], day_first) for r in key.get(table) or []}
        missing = Counter(supported.keys())
        misread: Counter = Counter()  # (page, name) of each wrong row, which stands in for the printed row it misread
        for i, row in enumerate(record.get(table) or []):
            sig, extras = _row_sig(row, compared, day_first), _row_sig(row, _OPTIONAL[table], day_first)
            if missing[sig] and all(got in ("", fair) for got, fair in zip(extras, supported[sig])):
                missing[sig] -= 1
                continue
            misread[sig[:2]] += 1
            noticed = all_held or row["page"] in unread_pages or trust._row_has_blocking_check(held, table, i, row["page"])
            (caught if noticed else silent).append(f"{case.id}: gave a row the page doesn't print ({_says(sig + extras)})")
        for sig in missing.elements():
            if misread[sig[:2]]:
                misread[sig[:2]] -= 1
                continue
            noticed = all_held or int(sig[0]) in unread_pages
            (caught if noticed else silent).append(f"{case.id}: left out a printed row ({_says(sig)})")
    lab = trust.lab_key(record)
    if not lab:
        caught.append(f"{case.id}: left out the laboratory")  # trust lets nothing through without one
    elif lab != trust.lab_key(key):
        silent.append(f"{case.id}: gave the wrong laboratory")
    if not record.get("doc_date"):  # extraction looks for one the reader left out, and found none either
        caught.append(f"{case.id}: left out the document date")
    elif _day(record["doc_date"], day_first) not in [_day(d, day_first) for d in case.doc_dates]:
        silent.append(f"{case.id}: gave the wrong document date")
    if silent or caught:
        return silent, caught, []
    alarms = sorted({c.kind for c in checks if c.kind != "out_of_range"} | ({"unread_result_row"} if unread_pages else set())
                    | ({"line_left_out"} if lines else set()) | ({date_order.UNSURE} if unsure else set()))
    return [], [], [f"{case.id}: read right, but held by {', '.join(alarms)}"] if alarms else []


def _usable(reply: dict) -> dict | None:
    """A first reader's reply when it keeps to the contract; without one there is no pair to read the dates for."""
    try:
        validate(reply)
    except UserError:
        return None
    return reply


def _request(case: TestCase, prompt_version: str) -> tuple[TranscribeRequest, dict[int, list[Word]]]:
    """What `extract` sends for a digital PDF, and the page words its checks use."""
    pdf = render_pdf(case)
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        pages = tuple(PageInput(n, p.get_pixmap(dpi=DIGITAL_DPI).tobytes("png"), p.get_text()) for n, p in enumerate(doc, 1))
        words = {n: page_words(p) for n, p in enumerate(doc, 1)}
    return TranscribeRequest(hashlib.sha256(pdf).hexdigest(), pages, prompt_version), words


class SameModel(UserError):
    """Both readers of a pair are one model, so the pair can't be tested."""


def qualify_transcriber(
    transcriber,
    *,
    model: str,
    prompt_version: str = PROMPT_VERSION,
    checks_version: str = trust.CHECKS_VERSION,
    second_transcriber=None,
    second_model: str | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    cancel=None,
) -> QualificationResult:
    """Qualify a transcriber (or pair) against all synthetic cases in ``CASES``.

    One rule: every report must come back complete and as printed (lab rows, measurements, laboratory, document date).
    None of them is hard to read, so a mistake that a check would have noticed fails the reader too; otherwise one that
    returned nothing, or nothing but nonsense, could pass.

    A pair passes when each reader passes. ``trust`` asks for the first reader's own pass before it looks at a pair, and
    the pair then only promotes rows both returned alike: a row the first reader missed holds nothing back, whatever the
    second one found.

    A pair Gemini answers with one model is no pair: `SameModel` stops it after the first report.

    One call per report and reader. An API failure is raised, not judged; a reply that can't be used counts as a mistake.
    ``on_progress`` gets the reports done and their number; ``cancel`` is an event that stops the run with `Cancelled`.
    """
    if (second_transcriber is None) != (not second_model):  # else one reader's pass would be recorded as a pair's
        raise ValueError("a pair needs both second_transcriber and second_model")
    found: tuple[list[str], list[str], list[str]] = ([], [], [])
    for n, case in enumerate(CASES):
        if on_progress is not None:
            on_progress(n, len(CASES))
        request, words = _request(case, prompt_version)
        first = None
        for who, reader in (("", transcriber), (SECOND, second_transcriber)):
            if reader is None:
                continue
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            try:
                reply = reader.transcribe(request)
                judged = _judge(case, reply, request, words, first)
                first = _usable(reply) if reader is transcriber else first
            except RejectedReply as exc:
                judged = ([], [f"{case.id}: {exc}"], [])
            except GeminiError as exc:
                exc.model = second_model if who else model  # a pair's failure has to say whose it was
                raise
            for total, new in zip(found, judged):
                total += [who + text for text in new]
        if second_transcriber is not None and one_model(
            (model, getattr(transcriber, "answered_by", "")), (second_model, getattr(second_transcriber, "answered_by", ""))
        ):
            raise SameModel("Gemini answered for the second model with the one Diagnoser already reads with")
    if cancel is not None and cancel.is_set():  # stopped while the last report was being read
        raise Cancelled()
    silent, caught, alarms = map(tuple, found)
    return QualificationResult(model, prompt_version, checks_version, second_model, silent, caught, alarms)
