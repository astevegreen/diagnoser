"""Tests for the bundled synthetic reading test set (v2 plan §3.4)."""

from diagnoser.reading_testset import CASES, KNOWN_GAPS, evaluate_all


def test_bundled_reading_testset_has_zero_false_alarms_and_matches_known_gaps():
    report = evaluate_all()
    assert len(report.cases) == len(CASES) == 8
    assert report.false_alarms == []

    # Every scenario expected to be caught is caught by the expected check kind.
    for case_res in report.cases:
        for sc in case_res.scenarios:
            if sc.expected_caught:
                assert sc.caught, f"{sc.case_id}/{sc.scenario_id} missed {sc.expected_kind}: got {sc.kinds}"
            else:
                assert not sc.caught, f"{sc.case_id}/{sc.scenario_id} unexpectedly caught {sc.expected_kind}: got {sc.kinds}"

    # The exact set of missed row-level scenarios matches KNOWN_GAPS.
    missed = {(s.case_id, s.scenario_id) for s in report.missed_scenarios}
    assert missed == KNOWN_GAPS

    # Print date beside collection date still exposes both candidate dates at document level.
    by_id = {c.case_id: c for c in report.cases}
    assert by_id["print_date_beside_collection"].candidate_dates == ("2025-03-14", "2025-03-16")

    # Wrong-person check reports profile token only, never names.
    assert by_id["wrong_person"].truth_wrong_person == ("pb",)
    for sc in report.caught_scenarios + report.missed_scenarios:
        joined = " ".join(sc.kinds)
        assert "Testperson" not in joined and "Samplewood" not in joined and "Quillon" not in joined and "Alex" not in joined
