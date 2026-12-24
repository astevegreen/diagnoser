"""Bundled synthetic lab-report test set for qualifying reading checks and models (v2 plan §3.4).

Every patient name, number, date, and lab layout in this module is invented. Each `TestCase` renders a
real digital PDF in memory via PyMuPDF with explicit column coordinates so `extract.page_words` produces
realistic word bounding boxes. Step 1 evaluates the deterministic reading checks against every case's
ground truth (`truth`) and planted-error scenarios (`planted_errors`), recording both caught checks and
known gaps where checks alone cannot protect a row.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from diagnoser.checks import (
    check_dates,
    check_flags,
    check_lab_rows,
    check_wrong_person,
    printed_lines,
    unread_result_rows,
)
from diagnoser.extract import page_words
from diagnoser.ocr import Word
from diagnoser.pdflib import pymupdf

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
    expected_kind: str
    note: str = ""


@dataclass(frozen=True)
class TestCase:
    id: str
    title: str
    profile: str
    lines: tuple[tuple[tuple[float, str], ...], ...]  # rows of (x_pt, text) cells, spaced vertically
    truth: tuple[dict, ...]
    planted_errors: tuple[PlantedError, ...]
    skip_dates: frozenset[str] = frozenset({"1985-06-15"})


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
            if c.truth_checks:
                bad.append(f"{c.case_id}:checks={c.truth_checks}")
            if c.truth_unread:
                bad.append(f"{c.case_id}:unread={c.truth_unread}")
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
) -> dict:
    return {
        "page": page,
        "analyte": analyte,
        "value": value,
        "unit": unit,
        "ref_range": ref_range,
        "collected_at": collected_at,
        "flag": flag,
    }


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
        truth=(
            _lab("AST", "31", "U/L", "10-40"),
            _lab("ALT", "44", "U/L", "7-56"),
            _lab("Glucose", "91", "mg/dL", "70-99"),
            _lab("Creatinine", "0.98", "mg/dL", "0.74-1.35"),
        ),
        planted_errors=(
            PlantedError(
                id="swapped_ast_alt",
                description="AST and ALT values swapped",
                rows=(
                    _lab("AST", "44", "U/L", "10-40"),
                    _lab("ALT", "31", "U/L", "7-56"),
                    _lab("Glucose", "91", "mg/dL", "70-99"),
                    _lab("Creatinine", "0.98", "mg/dL", "0.74-1.35"),
                ),
                expected_caught=True,
                expected_kind="value_from_other_row",
            ),
            PlantedError(
                id="ref_bound_as_result",
                description="Glucose upper reference bound read as result",
                rows=(
                    _lab("AST", "31", "U/L", "10-40"),
                    _lab("ALT", "44", "U/L", "7-56"),
                    _lab("Glucose", "99", "mg/dL", "70-99"),
                    _lab("Creatinine", "0.98", "mg/dL", "0.74-1.35"),
                ),
                expected_caught=True,
                expected_kind="value_is_ref_bound",
            ),
            PlantedError(
                id="fabricated_value",
                description="Creatinine value invented (not printed)",
                rows=(
                    _lab("AST", "31", "U/L", "10-40"),
                    _lab("ALT", "44", "U/L", "7-56"),
                    _lab("Glucose", "91", "mg/dL", "70-99"),
                    _lab("Creatinine", "1.22", "mg/dL", "0.74-1.35"),
                ),
                expected_caught=True,
                expected_kind="value_not_on_row",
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
        truth=(
            _lab("Glucose", "91", "mg/dL", "70-99", collected_at="2025-03-14"),
            _lab("Glucose", "99", "mg/dL", "70-99", collected_at="2025-01-10"),
            _lab("Glucose", "70", "mg/dL", "70-99", collected_at="2024-09-01"),
            _lab("LDL", "112", "mg/dL", "<100", collected_at="2025-03-14", flag="H"),
            _lab("LDL", "100", "mg/dL", "<100", collected_at="2025-01-10"),
            _lab("LDL", "92", "mg/dL", "<100", collected_at="2024-09-01"),
        ),
        planted_errors=(
            PlantedError(
                id="swapped_date_columns",
                description="Glucose draws assigned to swapped date columns",
                rows=(
                    _lab("Glucose", "91", "mg/dL", "70-99", collected_at="2025-01-10"),
                    _lab("Glucose", "99", "mg/dL", "70-99", collected_at="2025-03-14"),
                    _lab("Glucose", "70", "mg/dL", "70-99", collected_at="2024-09-01"),
                    _lab("LDL", "112", "mg/dL", "<100", collected_at="2025-03-14", flag="H"),
                    _lab("LDL", "100", "mg/dL", "<100", collected_at="2025-01-10"),
                    _lab("LDL", "92", "mg/dL", "<100", collected_at="2024-09-01"),
                ),
                expected_caught=True,
                expected_kind="date_from_other_column",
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
            ((40, "Collected: 03/14/2025"), (260, "Printed: 03/16/2025")),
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
                expected_caught=False,
                expected_kind="unread_result_row",
                note="unread_result_rows requires a printed reference range to avoid prose false alarms.",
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
            _lab("Urine Protein", "Negative"),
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
                expected_caught=False,
                expected_kind="unread_result_row",
                note="unread_result_rows only counts printed numbers with reference ranges.",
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
)

KNOWN_GAPS: frozenset[tuple[str, str]] = frozenset({
    ("print_date_beside_collection", "print_date_used_as_collection"),
    ("no_reference_ranges", "missing_row_no_range"),
    ("word_results", "missing_word_result_row"),
})


def render_words(case: TestCase) -> dict[int, list[Word]]:
    """Render a `TestCase` as a digital PDF in memory and extract its page words with real bounding boxes."""
    with pymupdf.open() as doc:
        page = doc.new_page(width=612, height=792)
        y = 72.0
        for row in case.lines:
            for x, text in row:
                page.insert_text((x, y), text, fontsize=10, fontname="helv")
            y += 22.0
        pdf_bytes = doc.tobytes()
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        return {1: page_words(doc[0])}


def _run_checks(
    case: TestCase,
    rows: list[dict],
    words: dict[int, list[Word]],
) -> tuple[tuple[str, ...], int, tuple[str, ...], tuple[str, ...]]:
    checks = check_lab_rows(rows, words) + check_flags(rows)
    date_checks, candidates = check_dates(rows, [], words, skip_dates=set(case.skip_dates))
    checks += date_checks
    unread = unread_result_rows(rows, [], words)
    all_lines = "\n".join(" ".join(line) for line in printed_lines(words))
    wrong = check_wrong_person(all_lines, case.profile, TEST_IDENTITIES)
    kinds = sorted({c.kind for c in checks})
    if unread:
        kinds.append("unread_result_row")
    if wrong:
        kinds.append("wrong_person")
    return tuple(sorted(set(kinds))), sum(u["count"] for u in unread), tuple(wrong), tuple(candidates)


def evaluate_case(case: TestCase) -> CaseResult:
    words = render_words(case)
    truth_kinds, truth_unread, truth_wrong, candidates = _run_checks(case, [dict(r) for r in case.truth], words)
    row_truth_checks = tuple(k for k in truth_kinds if k != "wrong_person") if case.id == "wrong_person" else truth_kinds
    scenarios: list[ScenarioResult] = []
    for err in case.planted_errors:
        kinds, _unread, _wrong, sc_candidates = _run_checks(case, [dict(r) for r in err.rows], words)
        scenarios.append(
            ScenarioResult(
                case_id=case.id,
                scenario_id=err.id,
                expected_caught=err.expected_caught,
                expected_kind=err.expected_kind,
                caught=err.expected_kind in kinds,
                kinds=kinds,
                candidate_dates=sc_candidates,
            )
        )
    return CaseResult(
        case_id=case.id,
        truth_checks=row_truth_checks,
        truth_unread=truth_unread,
        truth_wrong_person=truth_wrong,
        candidate_dates=candidates,
        scenarios=tuple(scenarios),
    )


def evaluate_all() -> EvaluationReport:
    return EvaluationReport(cases=tuple(evaluate_case(c) for c in CASES))
