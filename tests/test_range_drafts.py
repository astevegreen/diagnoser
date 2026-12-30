"""Drafted set ranges (PLAN §6.5, M1 and M4): a row the owner could accept is refused unless it is well formed,
sourced, in its test's standard unit and in the owner's vocabularies; and the drafted table (M4) has a row for every
code in the unit table. The rows' tests are structural only: which numbers a source states is checked in review,
not here. Synthetic numbers and sources elsewhere."""

import dataclasses
import re
from itertools import combinations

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


# ---- the drafted table (M4) ------------------------------------------------------------------------------------

_BANDS = ("age-1-2", "age-2-5", "age-5-8", "age-8-12", "male-12-15", "male-15-18", "male-18-up", "female-12-15",
          "female-15-18", "female-18-up")
_SLUGS = {  # every draft's id, pinned: an id that changes is a new draft, and the owner's acceptance of it is lost
    "4548-4": ("ada-2026",), "2345-7": ("ada-2026-fasting",), "1558-6": ("ada-2026-fasting",),
    "13457-7": ("acc-aha-2026",), "18262-6": ("acc-aha-2026",), "43396-1": ("nhlbi-2024",),
    "2085-9": ("nhlbi-2024-male", "nhlbi-2024-female"),
    "2093-3": ("ncep-atp3-2001-adult",), "2571-8": ("ncep-atp3-2001-adult-fasting",),
    "718-7": tuple(f"cdc-1998-{b}" for b in _BANDS), "4544-3": tuple(f"cdc-1998-{b}" for b in _BANDS),
    **{code: ("nkf-2026",) for code in ("98979-8", "62238-1", "33914-3", "48642-3", "48643-1")},
    "1742-6": ("acg-2017",), "1920-8": ("acg-2017",), "6768-6": ("acg-2017",),
    "62292-8": ("iom-2011",), "30522-7": ("aha-2026",),
}
_PINNED = {f"rd-{code}-{slug}" for code, slugs in _SLUGS.items() for slug in slugs} | {
    f"rd-{code}-clsi-ep28" for code in normalize.UNITS if code not in _SLUGS}


def test_every_drafted_row_is_valid_as_the_page_would_record_it():
    assert range_drafts.DRAFTS and all(isinstance(d, Draft) for d in range_drafts.DRAFTS)
    for d in range_drafts.DRAFTS:
        assert set_ranges.check_range(range_drafts.accepted(d))["range_id"] == d.draft_id, d.draft_id
        assert d.locator.strip() and d.note.strip() and d.region == "US", d.draft_id
        assert d.pregnancy is None and d.menopause is None  # the owner's vocabularies are empty


def test_every_code_in_the_unit_table_has_a_row_and_a_name():
    assert {d.loinc for d in range_drafts.DRAFTS} == set(normalize.UNITS)  # never fewer: a tailored list would leak
    assert set(range_drafts.NAMES) == set(normalize.UNITS)
    assert all(name.strip() and name.isprintable() for name in range_drafts.NAMES.values())


def test_every_source_url_is_http_or_https():
    for d in range_drafts.DRAFTS:
        assert re.fullmatch(r"https?://\S+", d.source_url), d.draft_id


def test_the_draft_ids_are_unique_and_stable():
    ids = [d.draft_id for d in range_drafts.DRAFTS]
    assert len(ids) == len(set(ids))
    assert set(ids) == _PINNED


def test_no_two_rows_of_a_test_share_their_conditions_or_could_meet_one_reading():
    """So a profile can hold every row of a test at once: `set_ranges.accept` refuses two that overlap."""
    keys = [(d.loinc, *(getattr(d, k) for k in set_ranges.CONDITION_KEYS)) for d in range_drafts.DRAFTS]
    assert len(keys) == len(set(keys))
    payloads = [set_ranges.check_range(range_drafts.accepted(d)) for d in range_drafts.DRAFTS]
    clashes = [(a["range_id"], b["range_id"]) for a, b in combinations(payloads, 2) if set_ranges.overlaps(a, b)]
    assert clashes == []


def test_the_fasting_glucose_code_reuses_the_sourced_row_and_needs_no_mark():
    (plain,), (fasting,) = ([d for d in range_drafts.DRAFTS if d.loinc == c] for c in ("2345-7", "1558-6"))
    assert dataclasses.replace(fasting, draft_id=plain.draft_id, loinc=plain.loinc) == plain
    assert normalize.UNITS["1558-6"] == normalize.UNITS["2345-7"]

    def status(d: Draft, mark: bool | None = None):
        payload = range_drafts.accepted(d)
        held = payload | payload["conditions"] | {"unit_std": payload["unit"]}
        row = {"loinc": d.loinc, "value_num": 90.0, "value_std": 90.0, "unit_std": d.unit, "comparator": None}
        v = set_ranges.judge(row, [held], set(), set_ranges.variables_on("2024-09-15", (1981, None), "female", (), mark))
        return v.status, v.missing or v.printed_reason

    assert status(fasting) == ("within", None) and status(plain) == ("cant_judge", ("fasting",))
    assert status(fasting, mark=False) == ("printed", "no_set_range")  # the owner's mark wins over the code


def test_only_the_ckd_epi_codes_get_the_nkf_number():
    """The owner's choice, 21 Dec 2026: an MDRD result keeps the lab's printed range."""
    by_code = {d.loinc: d for d in range_drafts.DRAFTS}
    egfr = {c for c, name in range_drafts.NAMES.items() if name.startswith("eGFR")}
    mdrd = {c for c in egfr if "MDRD" in range_drafts.NAMES[c]}
    assert mdrd == {"33914-3", "48642-3", "48643-1"} and egfr - mdrd == {"98979-8", "62238-1"}
    for c in egfr - mdrd:
        assert (by_code[c].kind, by_code[c].low, by_code[c].body) == ("decision_limit", 90.0, "NKF")
    for c in mdrd:
        assert (by_code[c].kind, by_code[c].low, by_code[c].high) == ("lab_established", None, None)
        assert "MDRD" in by_code[c].note and "printed range stands" in by_code[c].note


def test_an_mdrd_range_accepted_from_the_earlier_draft_stays_and_reads_as_changed_since(fx):
    """The draft keeps its id, so the accepted copy keeps its numbers, says so, and re-accepting replaces it."""
    from diagnoser.serve.ranges import _status

    (now,) = [d for d in range_drafts.DRAFTS if d.loinc == "33914-3"]
    (ckd,) = [d for d in range_drafts.DRAFTS if d.loinc == "98979-8"]
    was = dataclasses.replace(ckd, draft_id=now.draft_id, loinc=now.loinc)
    set_ranges.accept(fx.data_root, "pa", "desktop", range_drafts.accepted(was), ts="2026-12-11T10:00:00Z")
    held = set_ranges.decisions_now(fx.data_root, "pa")
    assert held.ranges[now.draft_id]["low"] == 90.0
    assert _status(now, held) == ("warn", "accepted 11 Dec 2026; the draft has changed since")
    set_ranges.accept(fx.data_root, "pa", "desktop", range_drafts.accepted(now), ts="2026-12-21T10:00:00Z")
    held = set_ranges.decisions_now(fx.data_root, "pa")
    assert list(held.ranges) == [now.draft_id] and held.ranges[now.draft_id]["low"] is None


def test_the_numberless_kinds_carry_no_numbers_and_the_others_do():
    for d in range_drafts.DRAFTS:
        numbered = d.low is not None or d.high is not None
        assert numbered == (d.kind not in set_ranges.NUMBERLESS_KINDS), d.draft_id


def test_a_test_name_is_not_part_of_a_draft_so_renaming_one_keeps_its_hash(monkeypatch):
    """`draft_hash` covers every field, so a new field would mark every accepted range "changed since": the fields
    are pinned, and the page's plain names live apart in `NAMES`."""
    assert tuple(f.name for f in dataclasses.fields(Draft)) == (
        "draft_id", "loinc", "unit", "low", "high", "low_inclusive", "high_inclusive", "kind", "age_min", "age_max",
        "sex", "pregnancy", "menopause", "fasting", "region", "body", "document", "source_year", "source_url",
        "locator", "note")
    d = range_drafts.DRAFTS[0]
    before = range_drafts.draft_hash(d)
    monkeypatch.setitem(range_drafts.NAMES, d.loinc, "Synthetic new name")
    assert range_drafts.draft_hash(d) == before
