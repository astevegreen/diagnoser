"""Tests for the bundled synthetic reading test set and the verdict it gives on a reader (v2 plan §3.4)."""

from __future__ import annotations

import copy
import dataclasses
import hashlib

import pytest

from diagnoser import reading_testset
from diagnoser.contract import PROMPT_VERSION
from diagnoser.reading_testset import CASES, KNOWN_GAPS, evaluate_all, qualify_transcriber, render_pdf
from diagnoser.transcribe import FakeTranscriber, GeminiError, RejectedReply


def test_bundled_reading_testset_has_zero_false_alarms_and_matches_known_gaps():
    report = evaluate_all()
    assert len(report.cases) == len(CASES) == 14
    assert report.false_alarms == []

    # Every scenario expected to be caught is caught by the expected check kind; a known gap sets off nothing that holds a row.
    for case_res in report.cases:
        for sc in case_res.scenarios:
            if sc.expected_caught:
                assert sc.caught, f"{sc.case_id}/{sc.scenario_id} missed {sc.expected_kind}: got {sc.kinds}"
            else:
                assert set(sc.kinds) <= {"out_of_range"}, f"{sc.case_id}/{sc.scenario_id} unexpectedly caught: got {sc.kinds}"

    # The exact set of missed row-level scenarios matches KNOWN_GAPS.
    missed = {(s.case_id, s.scenario_id) for s in report.missed_scenarios}
    assert missed == KNOWN_GAPS

    # Print date near the collection date still exposes both candidate dates at document level.
    by_id = {c.case_id: c for c in report.cases}
    assert by_id["print_date_beside_collection"].candidate_dates == ("2025-03-14", "2025-03-16")

    # Wrong-person check reports profile token only, never names.
    assert by_id["wrong_person"].truth_wrong_person == ("pb",)
    for sc in report.caught_scenarios + report.missed_scenarios:
        joined = " ".join(sc.kinds)
        assert "Testperson" not in joined and "Samplewood" not in joined and "Quillon" not in joined and "Alex" not in joined


# ---- qualifying a reader ------------------------------------------------------------------


def _printed(day: str) -> str:
    """An answer key's ISO day as the US-style reports print it; the day-first report's is in its printed form already."""
    return f"{day[5:7]}/{day[8:10]}/{day[:4]}" if day[4:5] == "-" else day


def _perfect() -> dict[str, dict]:
    """By case id, the raw JSON a perfect reader sends: the prompt's own field names, text and dates as printed."""
    out = {}
    for case in CASES:
        labs = [{k: v for k, v in r.items() if v != ""} | {"collected_at": _printed(r["collected_at"])} for r in case.truth]
        measured = [dict(r) | {"measured_at": _printed(r["measured_at"])} for r in case.measured]
        out[case.id] = {
            "doc_type": "lab_report", "doc_date": _printed(case.doc_dates[0]), "facility": case.facility,
            "lab_results": labs, "measurements": measured,
        }
    return out


SHA = {case.id: hashlib.sha256(render_pdf(case)).hexdigest() for case in CASES}


def _reader(replies: dict[str, dict]) -> FakeTranscriber:
    return FakeTranscriber({SHA[case_id]: reply for case_id, reply in replies.items()})


def _qualify(replies: dict[str, dict], second: dict[str, dict] | None = None):
    pair = {} if second is None else {"second_transcriber": _reader(second), "second_model": "m2"}
    return qualify_transcriber(_reader(replies), model="m1", **pair)


def test_a_perfect_reply_in_the_prompts_own_format_passes():
    replies = _perfect()
    assert replies["single_date_panel"]["lab_results"][0] == {
        "page": 1, "analyte": "AST", "value": "31", "unit": "U/L", "ref_range": "10-40", "collected_at": "03/14/2025",
    }
    reader = _reader(replies)
    result = qualify_transcriber(reader, model="m1")
    assert (result.silent_errors, result.caught_errors, result.false_alarms) == ((), (), ())
    assert result.passed and result.reason.startswith("Passed")
    # What is sent is what extraction sends: both pages, an image and the text layer each, and this build's prompt.
    two_pages = next(c for c in reader.calls if c.sha256 == SHA["two_page_report"])
    assert [p.page for p in two_pages.pages] == [1, 2] and all(p.image and p.text_layer for p in two_pages.pages)
    assert {c.prompt_version for c in reader.calls} == {PROMPT_VERSION}


def test_harmless_differences_still_pass():
    replies = _perfect()
    panel = replies["single_date_panel"]
    panel["lab_results"][0] |= {"collected_at": "2025-03-14", "ref_range": "10 \u2013 40", "unit": "u/l"}
    panel["lab_results"].reverse()
    replies["day_first_date"] |= {"doc_date": "2025-03-14"}  # the right day, though the page prints 14/03/2025
    for row in replies["day_first_date"]["lab_results"]:
        row["collected_at"] = "2025-03-14"
    del replies["word_results"]["lab_results"][1]["specimen"]  # "Urine Protein": saying Urine is fair, and so is leaving it out
    for row in replies["visit_measurements"]["measurements"]:
        del row["setting"]
    replies["print_date_beside_collection"]["doc_date"] = "03/16/2025"  # printed as well, so a fair reading
    assert _qualify(replies).passed


def _row(table: str, i: int, **changed):
    return lambda reply: reply[table][i].update(changed)


def _drop(table: str, i: int):
    return lambda reply: reply[table].pop(i)


def _extra(table: str, row: dict):
    return lambda reply: reply[table].append(row)


WEIGHT_999 = {"page": 1, "kind": "vital_sign", "name": "Weight", "value": "999", "unit": "kg"}
SILENT = "silent_errors"
CAUGHT = "caught_errors"


@pytest.mark.parametrize(
    ("case_id", "break_it", "where"),
    [
        pytest.param("no_reference_ranges", _row("lab_results", 1, value="144"), CAUGHT, id="wrong value"),
        pytest.param("no_unit_printed", _row("lab_results", 0, unit="sec"), SILENT, id="wrong unit"),
        pytest.param("single_date_panel", _row("lab_results", 0, unit="mmol/L"), CAUGHT, id="wrong unit, noticed"),
        pytest.param("single_date_panel", _row("lab_results", 0, unit=None), SILENT, id="blank unit"),
        pytest.param("single_date_panel", _row("lab_results", 2, ref_range="60-109"), CAUGHT, id="wrong range"),
        pytest.param("single_date_panel", _row("lab_results", 2, ref_range=None), SILENT, id="blank range"),
        pytest.param("print_date_beside_collection", _row("lab_results", 0, collected_at="03/16/2025"), SILENT, id="wrong date"),
        pytest.param("day_first_date", _row("lab_results", 0, collected_at="2025-03-15"), CAUGHT, id="wrong day-first date"),
        pytest.param("single_date_panel", _row("lab_results", 0, collected_at="14/03/2025"), CAUGHT, id="US date turned day first"),
        pytest.param("day_first_date", _row("lab_results", 0, collected_at="2025-14-03"), SILENT, id="day-first date read month first"),
        pytest.param("day_first_date", lambda r: r.update(doc_date="2025-14-03"), SILENT, id="day-first document date read month first"),
        pytest.param("single_date_panel", _row("lab_results", 1, collected_at=None), SILENT, id="blank date"),
        pytest.param("detection_limit_and_flags", _row("lab_results", 1, flag=None), SILENT, id="printed flag left out"),
        pytest.param("multi_date_cumulative", _row("lab_results", 3, flag="H"), SILENT, id="flag the page doesn't print"),
        pytest.param("no_reference_ranges", _drop("lab_results", 1), CAUGHT, id="missing row"),
        pytest.param("multi_date_cumulative", _drop("lab_results", 5), SILENT, id="missing earlier draw"),
        pytest.param("missing_results", _drop("lab_results", 4), CAUGHT, id="missing row, noticed"),
        pytest.param("no_unit_printed", _extra("lab_results", {
            "page": 1, "analyte": "Albumin", "value": "4.3", "unit": "g/dL", "ref_range": "3.5-5.0", "collected_at": "03/14/2025",
        }), SILENT, id="extra row"),
        pytest.param("single_date_panel", _extra("measurements", WEIGHT_999), CAUGHT, id="invented measurement"),
        pytest.param("visit_measurements", _extra("measurements", WEIGHT_999 | {"value": "70.4", "measured_at": "03/14/2025"}),
                     SILENT, id="extra measurement"),
        pytest.param("visit_measurements", _drop("measurements", 3), CAUGHT, id="missing measurement"),
        pytest.param("visit_measurements", _row("measurements", 2, value="118/67"), CAUGHT, id="wrong blood pressure"),
        pytest.param("single_date_panel", lambda r: r.update(facility="Other Invented Laboratory"), SILENT, id="wrong facility"),
        pytest.param("single_date_panel", lambda r: r.pop("facility"), CAUGHT, id="no facility"),
        pytest.param("single_date_panel", lambda r: r.update(doc_date="06/15/1985"), SILENT, id="wrong document date"),
        pytest.param("single_date_panel", lambda r: r.pop("doc_date"), CAUGHT, id="no document date"),
        pytest.param("single_date_panel", _row("lab_results", 2, specimen="Urine"), SILENT, id="invented specimen"),
        pytest.param("no_unit_printed", _row("lab_results", 1, specimen="Serum"), SILENT, id="another specimen than the name says"),
        pytest.param("visit_measurements", _row("measurements", 0, setting="home"), SILENT, id="invented setting"),
        pytest.param("visit_measurements", _row("measurements", 3, position="standing"), SILENT, id="invented position"),
        pytest.param("visit_measurements", _row("measurements", 0, method="bathroom scale"), SILENT, id="invented method"),
        pytest.param("single_date_panel", lambda r: r.update(labs=r.pop("lab_results")), CAUGHT, id="outside the contract"),
    ],
)
def test_one_mistake_in_one_report_fails_the_reader(case_id, break_it, where):
    replies = _perfect()
    break_it(replies[case_id])
    result = _qualify(replies)
    found = getattr(result, where)
    assert len(found) == 1 and found[0].startswith(f"{case_id}: "), result
    assert len(result.silent_errors) + len(result.caught_errors) == 1 and result.false_alarms == ()
    assert not result.passed and result.reason.startswith("Failed") and found[0] in result.reason


def test_a_document_date_left_out_is_fair_only_where_extraction_finds_it(monkeypatch):
    replies = _perfect()
    for reply in replies.values():
        del reply["doc_date"]
    result = _qualify(replies)
    assert result.caught_errors == tuple(f"{case.id}: left out the document date" for case in CASES)

    case = next(c for c in CASES if c.id == "unprinted_date")  # printed as an ISO day, extraction reads it off the page
    iso = dataclasses.replace(case, lines=(case.lines[0], ((40, "Collected: 2025-03-14"),), *case.lines[2:]))
    monkeypatch.setattr(reading_testset, "CASES", (iso,))
    reader = FakeTranscriber({hashlib.sha256(render_pdf(iso)).hexdigest(): replies["unprinted_date"]})
    assert qualify_transcriber(reader, model="m1").passed


def test_a_reader_that_returns_little_or_only_nonsense_fails():
    mostly_empty = _perfect()
    for case_id, reply in mostly_empty.items():
        if case_id not in ("no_reference_ranges", "word_results"):
            reply["lab_results"], reply["measurements"] = [], []
    result = _qualify(mostly_empty)
    assert not result.passed and any(e.startswith("missing_results: left out") for e in result.caught_errors)

    nonsense = _perfect()  # a check catches every row, so none of it is silent
    for reply in nonsense.values():
        for row in reply["lab_results"] + reply["measurements"]:
            row["value"] = "199/177" if "/" in row["value"] else "7777"
    result = _qualify(nonsense)
    assert result.silent_errors == () and not result.passed


def test_a_pair_needs_both_readers_right():
    perfect = _perfect()
    assert _qualify(perfect, perfect).passed

    # The second reader found the row. The page lists the line, so auto-read holds the report, but the reader still failed.
    drops_a_row = copy.deepcopy(perfect)
    drops_a_row["no_reference_ranges"]["lab_results"].pop()
    result = _qualify(drops_a_row, perfect)
    assert not result.passed and result.caught_errors[0].startswith("no_reference_ranges: left out")

    result = _qualify(perfect, drops_a_row)
    assert not result.passed and result.caught_errors[0].startswith("second reader, no_reference_ranges: left out")

    shared = copy.deepcopy(perfect)
    shared["single_date_panel"]["lab_results"][2]["ref_range"] = None
    assert len(_qualify(shared, shared).silent_errors) == 2


@pytest.mark.parametrize("half", [{"second_model": "m2"}, {"second_transcriber": _reader({})}])
def test_half_a_pair_is_refused(half):
    with pytest.raises(ValueError, match="pair"):
        qualify_transcriber(_reader(_perfect()), model="m1", **half)


def test_an_unusable_reply_fails_and_an_api_failure_gives_no_verdict():
    class Fails:
        def __init__(self, exc: Exception):
            self.exc = exc

        def transcribe(self, request):
            raise self.exc

    result = qualify_transcriber(Fails(RejectedReply("the reply wasn't JSON")), model="m1")
    assert not result.passed and len(result.caught_errors) == len(CASES)
    with pytest.raises(GeminiError):
        qualify_transcriber(Fails(GeminiError("unavailable", "network")), model="m1")
