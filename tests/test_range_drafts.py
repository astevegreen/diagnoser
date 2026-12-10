"""Drafted set ranges (PLAN §6.5, M1): a row the owner could accept is refused unless it is well formed, sourced,
in its test's standard unit and in the owner's vocabularies. Synthetic numbers and sources only."""

import dataclasses

import pytest

from diagnoser import normalize, range_drafts, set_ranges
from diagnoser.range_drafts import Draft

TEST = "1759-0"  # any code in the unit table; the numbers below are made up, far from any real range
UNIT = normalize.UNITS[TEST][0]


def draft(**changes):
    base = {"draft_id": f"rd-{TEST}-synthetic", "loinc": TEST, "unit": UNIT, "low": 10.0, "high": 20.0,
            "body": "Synthetic Body", "document": "Synthetic guideline", "source_year": 2001}
    return Draft(**(base | changes))


def test_a_well_formed_row_is_kept_and_frozen():
    d = draft(high=20.0, high_inclusive=False, age_min=40, age_max=50, sex="female", fasting=True,
              source_url="https://example.org/synthetic", locator="table 0", note="synthetic")
    assert (d.low, d.high, d.kind, d.region) == (10.0, 20.0, "reference", "US")
    with pytest.raises(dataclasses.FrozenInstanceError):
        d.low = 1.0  # type: ignore[misc]


def test_one_bound_is_enough():
    assert draft(low=None).high == 20.0 and draft(high=None).low == 10.0


@pytest.mark.parametrize("change", [
    {"body": ""}, {"body": "   "}, {"document": ""}, {"document": None},
    {"source_year": 0}, {"source_year": -1}, {"source_year": True}, {"source_year": "2001"},
])
def test_a_row_without_its_source_or_year_is_refused(change):
    with pytest.raises(ValueError, match="source"):
        draft(**change)


@pytest.mark.parametrize("unit", ["mg/dL", "", "Ratio", " ratio"])
def test_a_unit_other_than_the_standard_one_is_refused(unit):
    with pytest.raises(ValueError, match="unit"):
        draft(unit=unit)


@pytest.mark.parametrize("loinc", ["1759-1", "1759", "12-5", ""])  # a wrong check digit, no check digit, not in the table
def test_a_code_the_unit_table_lacks_is_refused(loinc):
    with pytest.raises(ValueError, match="LOINC"):
        draft(loinc=loinc, draft_id=f"rd-{loinc}-synthetic")


@pytest.mark.parametrize("draft_id", [f"rd-{TEST}-", f"rd-{TEST}-Synthetic", f"rd-{TEST}-a b", "rd-4537-7-synthetic", "synthetic", None])
def test_a_draft_id_is_rd_loinc_slug(draft_id):
    with pytest.raises(ValueError, match="id"):
        draft(draft_id=draft_id)


@pytest.mark.parametrize("change", [
    {"low": 20.0, "high": 10.0},
    {"low": 10.0, "high": 10.0, "high_inclusive": False},
    {"low": 10.0, "high": 10.0, "low_inclusive": False},
])
def test_low_above_high_or_an_empty_range_is_refused(change):
    with pytest.raises(ValueError, match="below"):
        draft(**change)
    assert draft(low=10.0, high=10.0).low == 10.0  # one value, both bounds in


@pytest.mark.parametrize("change", [{"low": "10"}, {"high": True}, {"high": float("nan")}, {"low": float("-inf")}])
def test_a_bound_that_isnt_a_number_is_refused(change):
    with pytest.raises(ValueError, match="numbers"):
        draft(**change)


def test_a_kind_outside_the_kinds_is_refused():
    with pytest.raises(ValueError, match="kind"):
        draft(kind="normal")
    for kind in set_ranges.KINDS:
        numbers = {} if kind in set_ranges.NUMBERLESS_KINDS else {"low": 10.0}
        assert draft(kind=kind, **({"low": None, "high": None} | numbers)).kind == kind


@pytest.mark.parametrize("kind", ["method_dependent", "lab_established"])
@pytest.mark.parametrize("numbers", [{"low": 10.0, "high": None}, {"low": None, "high": 20.0}, {}])
def test_a_method_dependent_or_lab_established_row_carries_no_numbers(kind, numbers):
    with pytest.raises(ValueError, match="no numbers"):
        draft(kind=kind, **numbers)
    assert draft(kind=kind, low=None, high=None).low is None


@pytest.mark.parametrize("kind", ["reference", "decision_limit", "risk_target"])
def test_a_kind_with_numbers_needs_one(kind):
    with pytest.raises(ValueError, match="needs a low or a high"):
        draft(kind=kind, low=None, high=None)


@pytest.mark.parametrize("change", [{"pregnancy": "p-1"}, {"menopause": "m-1"}, {"pregnancy": ""}])
def test_a_value_outside_the_owners_vocabulary_is_refused(change):
    with pytest.raises(ValueError, match="vocabulary"):
        draft(**change)


def test_a_value_inside_the_owners_vocabulary_is_kept(monkeypatch):
    monkeypatch.setattr(set_ranges, "PREGNANCY_VALUES", ("p-1",))
    monkeypatch.setattr(set_ranges, "MENOPAUSE_VALUES", ("m-1",))
    d = draft(sex="female", pregnancy="p-1", menopause="m-1")
    assert (d.pregnancy, d.menopause) == ("p-1", "m-1")
    with pytest.raises(ValueError, match="vocabulary"):
        draft(pregnancy="p-2")


@pytest.mark.parametrize("change", [{"pregnancy": "p-1"}, {"menopause": "m-1"}])
def test_a_male_draft_is_never_conditioned_on_pregnancy_or_menopause(monkeypatch, change):
    monkeypatch.setattr(set_ranges, "PREGNANCY_VALUES", ("p-1",))
    monkeypatch.setattr(set_ranges, "MENOPAUSE_VALUES", ("m-1",))
    with pytest.raises(ValueError, match="male draft"):
        draft(sex="male", **change)
    assert draft(**change)  # any sex: the female-only rule rules it out for a male profile at judging


@pytest.mark.parametrize("change", [
    {"age_min": -1}, {"age_min": 4.5}, {"age_max": True}, {"age_min": 50, "age_max": 50}, {"age_min": 50, "age_max": 40},
    {"sex": "f"}, {"sex": ""}, {"fasting": 1}, {"fasting": "yes"}, {"low_inclusive": 0}, {"high_inclusive": None},
])
def test_ages_sex_fasting_and_bound_rules_are_well_formed(change):
    with pytest.raises(ValueError):
        draft(**change)


def test_the_table_is_empty_until_drafted_and_every_row_is_valid_and_unique():
    assert range_drafts.DRAFTS == ()  # drafted from public sources in its own step
    assert all(isinstance(d, Draft) for d in range_drafts.DRAFTS)
    ids = [d.draft_id for d in range_drafts.DRAFTS]
    assert len(ids) == len(set(ids))
