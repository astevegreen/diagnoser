"""My set range, the pure model (PLAN §6.5, M1): the person on the collection day, the range that applies, and
the verdict. Synthetic numbers only: no range here is a real reference range."""

import sqlite3
from datetime import date

import pytest

from diagnoser import checks, normalize
from diagnoser import set_ranges as sr
from diagnoser.set_ranges import Verdict

TEST = "1759-0"  # any code in the unit table; the numbers below are made up, far from any real range
UNIT = normalize.UNITS[TEST][0]
OTHER = "4537-7"  # a second code, for ranges of another test
BIRTH = (1979, 6)  # synthetic


def rng(range_id="r1", low=10.0, high=20.0, *, loinc=TEST, unit=UNIT, low_inclusive=True, high_inclusive=True,
        kind="reference", **conditions):
    cond = {"age_min": None, "age_max": None, "sex": None, "pregnancy": None, "menopause": None, "fasting": None}
    return {"range_id": range_id, "loinc": loinc, "unit_std": unit, "low": low, "high": high,
            "low_inclusive": low_inclusive, "high_inclusive": high_inclusive, "kind": kind, **cond, **conditions}


def lab(value=15.0, *, loinc=TEST, unit=UNIT, comparator=None, value_num="same", value_std="same"):
    return {"loinc": loinc, "comparator": comparator, "unit_std": unit,
            "value_num": value if value_num == "same" else value_num,
            "value_std": value if value_std == "same" else value_std}


def on(day="2024-09-15", birth=BIRTH, sex="male", conditions=(), fasting=None):
    return sr.variables_on(day, birth, sex, conditions, fasting)


def period(variable, value, start_first, start_last, end_first=None, end_last=None):
    return {"variable": variable, "value": value, "start_first": start_first, "start_last": start_last,
            "end_first": end_first, "end_last": end_last}


def printed(reason, range_id=None):
    return Verdict("printed", range_id=range_id, printed_reason=reason)


# ---- the constants -------------------------------------------------------------------------------------------


def test_the_owners_vocabularies_and_the_kinds_are_the_plans():
    """The labels the owner approved on 26 Dec 2026, word for word, in the order shown."""
    assert [sr.period_label("pregnancy", v) for v in sr.PREGNANCY_VALUES] == [
        "Not pregnant", "Pregnant, first trimester", "Pregnant, second trimester", "Pregnant, third trimester",
        "Recently gave birth (postpartum)", "Not sure"]
    assert [sr.period_label("menopause", v) for v in sr.MENOPAUSE_VALUES] == [
        "Before menopause (pre-menopause)", "Around menopause (perimenopause)", "After menopause (post-menopause)", "Not sure"]
    assert len(set(sr.PREGNANCY_VALUES) | set(sr.MENOPAUSE_VALUES)) == 10  # no value means two things
    assert sr.UNSURE <= set(sr.PREGNANCY_VALUES) | set(sr.MENOPAUSE_VALUES) and len(sr.UNSURE) == 2
    assert set(sr.PREGNANT) <= set(sr.PREGNANCY_VALUES) and len(sr.PREGNANT) == 3
    assert sr.KINDS == ("reference", "decision_limit", "risk_target", "method_dependent", "lab_established")
    assert set(sr.NUMBERLESS_KINDS) <= set(sr.KINDS)
    assert set(sr.PRINTED_REASONS) == {"no_loinc", "no_std_unit", "not_numeric", "no_set_range", "kept_printed",
                                       "unit_changed", "conflict", "undated"}


def test_fasting_codes_are_codes_the_unit_table_knows():
    assert all(normalize.loinc_ok(c) and c in normalize.UNITS for c in sr.FASTING_LOINCS)


@pytest.mark.parametrize("kwargs", [
    {"status": "outside"},
    {"status": "printed"},
    {"status": "printed", "printed_reason": "because"},
    {"status": "within", "printed_reason": "no_loinc"},
    {"status": "cant_judge"},
    {"status": "within", "missing": ("sex",)},
])
def test_a_verdict_of_the_wrong_shape_is_refused(kwargs):
    with pytest.raises(ValueError):
        Verdict(**kwargs)


# ---- two clocks ----------------------------------------------------------------------------------------------


def test_two_clocks_the_band_is_the_age_on_the_day_and_the_numbers_are_todays():
    bands = [rng("r40", 10, 20, age_min=40, age_max=50), rng("r50", 12, 18, age_min=50)]
    day = on("2024-09-15")  # born 1979-06: 45 on the day
    assert day.ages == {45}
    assert sr.age_candidates(BIRTH, "2031-09-15") == {52}  # 52 "today": the reading still takes the 40-49 band
    assert sr.judge(lab(19), bands, set(), day) == Verdict("within", range_id="r40")
    replaced = [rng("r40", 10, 15, age_min=40, age_max=50), bands[1]]  # the owner replaces the 40-49 numbers
    assert sr.judge(lab(19), replaced, set(), day) == Verdict("above", range_id="r40")


def test_a_reading_at_fifty_takes_the_next_band():
    bands = [rng("r40", 10, 20, age_min=40, age_max=50), rng("r50", 12, 18, age_min=50)]
    assert sr.judge(lab(19), bands, set(), on("2029-07-01")) == Verdict("above", range_id="r50")


# ---- the birth month and the year-only fallback --------------------------------------------------------------


@pytest.mark.parametrize("entry, birth", [
    ({"birth_date": date(1979, 6, 15)}, (1979, 6)),
    ({"birth_date": "1979-06-15"}, (1979, 6)),
    ({"birth_date": "1979-06-15", "birth_year": 1981}, (1979, 6)),  # the birth date wins
    ({"birth_year": 1979}, (1979, None)),
    ({"birth_date": "06/15/1979", "birth_year": 1979}, (1979, None)),  # a malformed date falls back
    ({"birth_date": "1979-02-30", "birth_year": 1979}, (1979, None)),  # not a real day
    ({"birth_year": 0}, None),  # the template's placeholder
    ({"birth_year": True}, None),
    ({"birth_year": "1979"}, None),
    ({}, None),
])
def test_birth_is_read_to_the_month_or_the_year(entry, birth):
    assert sr.birth_of(entry) == birth


@pytest.mark.parametrize("day, ages", [
    ("2024-05-31", {44}),
    ("2024-06-01", {44, 45}),  # in the birth month: the day of birth is never read
    ("2024-06-30", {44, 45}),
    ("2024-07-01", {45}),
    ("2024-01-10", {44}),
    ("2024-12-31", {45}),
    ("1979-06-02", {0}),  # in the birth month of the birth year: born by then
    ("1979-05-31", set()),  # before the birth
])
def test_ages_with_the_birth_month(day, ages):
    assert sr.age_candidates(BIRTH, day) == ages


@pytest.mark.parametrize("day", ["2024-01-01", "2024-06-15", "2024-12-31"])
def test_ages_with_the_year_only_are_always_two(day):
    assert sr.age_candidates((1979, None), day) == {44, 45}


def test_a_band_edge_in_the_birth_month_cant_be_judged_but_elsewhere_can():
    edge = [rng("r45", age_min=45, age_max=50)]
    assert sr.judge(lab(), edge, set(), on("2024-06-15")) == Verdict("cant_judge", missing=("exact age",))
    assert sr.judge(lab(), edge, set(), on("2024-07-01")) == Verdict("within", range_id="r45")
    assert sr.judge(lab(), edge, set(), on("2024-05-31")) == printed("no_set_range")  # 44: outside the band
    inner = [rng("r40", age_min=40, age_max=50)]  # 44 and 45 are both in it
    assert sr.judge(lab(), inner, set(), on("2024-06-15")) == Verdict("within", range_id="r40")


def test_the_year_only_fallback_judges_away_from_a_band_edge():
    edge, inner = [rng("r45", age_min=45, age_max=50)], [rng("r40", age_min=40, age_max=50)]
    year_only = on("2024-09-15", birth=(1979, None))
    assert sr.judge(lab(), edge, set(), year_only) == Verdict("cant_judge", missing=("birth month",))
    assert sr.judge(lab(), inner, set(), year_only) == Verdict("within", range_id="r40")


# ---- each missing variable -----------------------------------------------------------------------------------


@pytest.mark.parametrize("variables, condition, missing", [
    ({"birth": None}, {"age_min": 40, "age_max": 50}, "birth year"),
    ({"birth": (1979, None)}, {"age_min": 45, "age_max": 50}, "birth month"),
    ({"day": "2024-06-15"}, {"age_min": 45, "age_max": 50}, "exact age"),
    ({"sex": None}, {"sex": "female"}, "sex"),
    ({"sex": "female"}, {"pregnancy": "p-1"}, "pregnancy"),
    ({"sex": "female"}, {"menopause": "m-1"}, "menopause"),
    ({}, {"fasting": True}, "fasting"),
])
def test_each_missing_variable_is_named_never_guessed(variables, condition, missing):
    verdict = sr.judge(lab(), [rng(**condition)], set(), on(**variables))
    assert verdict == Verdict("cant_judge", missing=(missing,))


def test_several_missing_variables_are_named_in_one_order():
    ranges = [rng("a", fasting=True, age_min=45, age_max=50), rng("b", sex="female", menopause="m-1")]
    verdict = sr.judge(lab(), ranges, set(), on("2024-09-15", birth=(1979, None), sex=""))
    assert verdict == Verdict("cant_judge", missing=("birth month", "sex", "menopause", "fasting"))


def test_one_excluding_condition_rules_a_range_out_whatever_else_is_missing():
    ranges = [rng("a", sex="female", fasting=True, age_min=45, age_max=50)]
    assert sr.judge(lab(), ranges, set(), on(birth=(1979, None), sex="male")) == printed("no_set_range")


def test_sex_is_read_from_the_managed_words_only():
    assert on(sex=" Female ").sex == "female"
    assert on(sex="F").sex is None and on(sex=None).sex is None


def test_the_fasting_mark_settles_a_fasting_condition():
    ranges = [rng("fast", 10, 20, fasting=True), rng("fed", 30, 40, fasting=False)]
    assert sr.judge(lab(15), ranges, set(), on(fasting=True)) == Verdict("within", range_id="fast")
    assert sr.judge(lab(15), ranges, set(), on(fasting=0)) == Verdict("below", range_id="fed")


def test_a_fasting_code_counts_as_fasting_unless_the_owner_marked_the_draw(monkeypatch):
    ranges = [rng("fast", fasting=True)]
    assert sr.judge(lab(), ranges, set(), on()) == Verdict("cant_judge", missing=("fasting",))
    monkeypatch.setattr(sr, "FASTING_LOINCS", frozenset({TEST}))
    assert sr.judge(lab(), ranges, set(), on()) == Verdict("within", range_id="fast")
    assert sr.judge(lab(), ranges, set(), on(fasting=False)) == printed("no_set_range")


# ---- pregnancy and menopause periods -------------------------------------------------------------------------


def test_a_period_counts_only_on_the_days_it_surely_covers():
    # started some day in March 2024 (month precision), ended some day in August 2024
    p = [period("pregnancy", "p-1", "2024-03-01", "2024-03-31", "2024-08-01", "2024-08-31")]
    assert on("2024-03-15", sex="female", conditions=p).pregnancy is None  # may not have started
    assert on("2024-04-01", sex="female", conditions=p).pregnancy == "p-1"
    assert on("2024-08-01", sex="female", conditions=p).pregnancy == "p-1"
    assert on("2024-08-15", sex="female", conditions=p).pregnancy is None  # may have ended
    assert on("2024-09-01", sex="female", conditions=p).pregnancy is None  # no period covers it


def test_an_open_end_runs_to_now_and_an_unknown_start_never_surely_covers():
    open_end = [period("menopause", "m-1", "2020-01-01", "2020-12-31")]  # started in 2020 (year precision)
    assert on("2020-06-01", sex="female", conditions=open_end).menopause is None
    assert on("2030-01-01", sex="female", conditions=open_end).menopause == "m-1"
    unknown = [period("menopause", "m-1", "0000-01-01", "9999-12-31")]  # regimen.bounds of an unknown start
    assert on("2030-01-01", sex="female", conditions=unknown).menopause is None


def test_two_periods_that_disagree_on_a_day_leave_it_unknown():
    p = [period("menopause", "m-1", "2020-01-01", "2020-01-01", "2024-12-31", "2024-12-31"),
         period("menopause", "m-2", "2024-01-01", "2024-12-31")]  # began some day in 2024
    assert on("2023-06-01", sex="female", conditions=p).menopause == "m-1"
    assert on("2024-06-01", sex="female", conditions=p).menopause is None  # m-1 surely, m-2 maybe
    assert on("2025-06-01", sex="female", conditions=p).menopause == "m-2"
    same = [period("menopause", "m-1", "2020-01-01", "2020-01-01"), period("menopause", "m-1", "2021-01-01", "2021-12-31")]
    assert on("2021-06-01", sex="female", conditions=same).menopause == "m-1"


def test_a_period_of_one_variable_says_nothing_of_another():
    p = [period("pregnancy", "p-1", "2024-01-01", "2024-01-01")]
    assert on("2024-06-01", sex="female", conditions=p).menopause is None


def test_a_male_profile_is_never_asked_about_pregnancy_or_menopause():
    ranges = [rng("rp", 10, 20, pregnancy="p-1"), rng("rm", 10, 20, menopause="m-1"),
              rng("rmale", 30, 40, sex="male"), rng("rf", 50, 60, sex="female", pregnancy="p-2")]
    male = sr.judge(lab(35), ranges, set(), on(sex="male"))
    assert male == Verdict("within", range_id="rmale")
    for fasting in (None, True, False):
        for birth in (None, (1979, None), BIRTH):
            verdict = sr.judge(lab(35), ranges, set(), on(sex="male", birth=birth, fasting=fasting))
            assert "pregnancy" not in verdict.missing and "menopause" not in verdict.missing
    female = sr.judge(lab(35), ranges, set(), on(sex="female"))
    assert female == Verdict("cant_judge", missing=("pregnancy", "menopause"))
    unknown = sr.judge(lab(35), ranges, set(), on(sex=None))
    assert unknown == Verdict("cant_judge", missing=("sex", "pregnancy", "menopause"))


# ---- every printed reason ------------------------------------------------------------------------------------


CASES = {
    "no_loinc": (lab(loinc=None), [rng()], set(), on()),
    "not_numeric": (lab(value_num=None, value_std=None), [rng()], set(), on()),
    "no_std_unit": (lab(value_std=None, unit=None), [rng()], set(), on()),
    "unit_changed": (lab(), [rng(unit="mg/dL")], set(), on()),
    "kept_printed": (lab(), [rng()], {(TEST, UNIT)}, on()),
    "no_set_range": (lab(), [rng(loinc=OTHER, unit=normalize.UNITS[OTHER][0])], set(), on()),
    "conflict": (lab(), [rng("a"), rng("b", 12, 18)], set(), on()),
    "undated": (lab(), [rng()], set(), on(day=None)),
}


@pytest.mark.parametrize("reason", sorted(CASES))
def test_every_printed_reason(reason):
    assert sr.judge(*CASES[reason]) == printed(reason)


def test_the_cases_cover_every_printed_reason():
    assert set(CASES) == set(sr.PRINTED_REASONS)


def test_the_printed_reasons_come_in_the_plans_order():
    nothing = lab(loinc=None, value_num=None, value_std=None, unit=None)
    assert sr.judge(nothing, [rng()], {(TEST, UNIT)}, on(day=None)) == printed("no_loinc")
    assert sr.judge(lab(value_num=None, value_std=None), [rng()], set(), on()) == printed("not_numeric")
    assert sr.judge(lab(unit="mg/dL"), [], {(TEST, "mg/dL")}, on()) == printed("unit_changed")
    assert sr.judge(lab(), [rng(unit="mg/dL")], {(TEST, UNIT)}, on(day=None)) == printed("unit_changed")
    assert sr.judge(lab(), [rng()], {(TEST, UNIT)}, on(day=None)) == printed("kept_printed")
    assert sr.judge(lab(), [], set(), on(day=None)) == printed("no_set_range")  # no range: the day doesn't matter


def test_a_code_the_unit_table_lacks_has_no_standard_unit():
    assert sr.judge(lab(loinc="12-5"), [rng(loinc="12-5")], set(), on()) == printed("no_std_unit")


@pytest.mark.parametrize("kind", ["method_dependent", "lab_established"])
def test_a_range_without_numbers_leaves_the_printed_range_and_says_which(kind):
    assert sr.judge(lab(), [rng("rx", None, None, kind=kind)], set(), on()) == printed("no_set_range", "rx")


def test_a_collection_time_is_cut_to_its_day_and_a_malformed_one_is_undated():
    assert on("2024-09-15T08:30:00").day == "2024-09-15"
    assert on(date(2024, 9, 15)).day == "2024-09-15"
    assert on("2024-13-01").day is None and on("").day is None
    assert sr.judge(lab(), [rng()], set(), on("15/09/2024")) == printed("undated")


@pytest.mark.parametrize("birth", [BIRTH, (1979, None)])
def test_a_day_before_the_birth_is_undated_not_a_missing_birth_year(birth):
    v = on("1978-03-01", birth=birth)
    assert v.day is None and v.ages == frozenset()
    banded = [rng("r40", age_min=40, age_max=50)]
    assert sr.judge(lab(), banded, set(), v) == printed("undated")


# ---- overlaps ------------------------------------------------------------------------------------------------


def test_overlapping_ranges_give_conflict_and_adjacent_bands_never_do():
    overlap = [rng("a", age_min=40, age_max=50), rng("b", 12, 18, age_min=45, age_max=55)]
    assert sr.judge(lab(), overlap, set(), on("2026-09-15")) == printed("conflict")  # 47: both
    assert sr.judge(lab(), overlap, set(), on("2022-09-15")) == Verdict("within", range_id="a")  # 43: one
    adjacent = [rng("a", age_min=40, age_max=50), rng("b", 12, 18, age_min=50, age_max=60)]
    for year in range(2019, 2039):
        assert sr.judge(lab(), adjacent, set(), on(f"{year}-09-15")).printed_reason != "conflict"


def test_a_sure_conflict_wins_over_a_range_that_cant_be_judged():
    ranges = [rng("a"), rng("b", 12, 18), rng("c", 30, 40, fasting=True)]
    assert sr.judge(lab(), ranges, set(), on()) == printed("conflict")


def test_select_only_looks_at_the_test_it_is_given():
    other = rng("o", loinc=OTHER, unit=normalize.UNITS[OTHER][0])
    assert sr.judge(lab(), [rng("mine"), other], set(), on()) == Verdict("within", range_id="mine")
    assert sr.select([], on()) == printed("no_set_range")


# ---- comparators and exclusive bounds ------------------------------------------------------------------------


@pytest.mark.parametrize("num, comp, low, low_incl, high, high_incl, expected", [
    (15, None, 10, True, 20, True, "within"),
    (20, None, 10, True, 20, True, "within"),
    (20, None, 10, True, 20, False, "above"),  # "<20": 20 itself is outside
    (19.99, None, 10, True, 20, False, "within"),
    (10, None, 10, True, 20, True, "within"),
    (10, None, 10, False, 20, True, "below"),  # ">10": 10 itself is outside
    (25, None, None, True, 20, True, "above"),
    (5, None, 10, True, None, True, "below"),
    (5, None, None, True, 20, True, "within"),
    (25, ">", 10, True, 20, True, "above"),
    (20, ">", 10, True, 20, True, "above"),
    (20, ">", 10, True, 20, False, "above"),
    (19, ">", 10, True, 20, False, "not_outside"),
    (20, ">=", 10, True, 20, True, "not_outside"),  # may be 20, inside
    (20, ">=", 10, True, 20, False, "above"),  # 20 and up are all outside
    (5, ">", 10, True, 20, True, "not_outside"),  # never provably below
    (5, "<", 10, True, 20, True, "below"),
    (10, "<", 10, True, 20, True, "below"),
    (11, "<", 10, False, 20, True, "not_outside"),
    (10, "<=", 10, True, 20, True, "not_outside"),  # may be 10, inside
    (10, "<=", 10, False, 20, True, "below"),
    (25, "<", 10, True, 20, True, "not_outside"),  # never provably above
    (15, "<", 10, True, 20, True, "not_outside"),  # never "within": it could be anything below
    (15, "~", 10, True, 20, True, "not_outside"),  # a comparator this code doesn't know
    (25, ">", None, True, None, True, "not_outside"),
])
def test_comparators_and_exclusive_bounds(num, comp, low, low_incl, high, high_incl, expected):
    assert sr.outside_set(num, comp, low, low_incl, high, high_incl) == expected


def test_inclusive_bounds_mirror_the_review_screens_rule():
    for comp in (None, "", ">", ">=", "<", "<=", "ad"):
        for low in (None, 10.0):
            for high in (None, 20.0):
                for num in (5.0, 10.0, 15.0, 20.0, 25.0):
                    printed_rule = checks.outside(num, comp, low, high)
                    mine = sr.outside_set(num, comp, low, True, high, True)
                    assert (mine == "above") == (printed_rule == "H"), (num, comp, low, high)
                    assert (mine == "below") == (printed_rule == "L"), (num, comp, low, high)
                    if comp:
                        assert mine != "within"


def test_judge_reads_the_standard_value_and_its_comparator():
    ranges = [rng("r", 10, 20, high_inclusive=False)]
    assert sr.judge(lab(25, comparator=">"), ranges, set(), on()) == Verdict("above", range_id="r")
    assert sr.judge(lab(20), ranges, set(), on()) == Verdict("above", range_id="r")
    assert sr.judge(lab(15, comparator="<"), ranges, set(), on()) == Verdict("not_outside", range_id="r")
    converted = lab(15, value_num=1.5)  # judged in the standard unit, never the printed one
    assert sr.judge(converted, ranges, set(), on()) == Verdict("within", range_id="r")


# ---- cache-shaped rows ---------------------------------------------------------------------------------------


def test_sqlite_rows_work_as_the_cache_will_give_them():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT ? AS loinc, 25.0 AS value_num, 20.0 AS value_std, ? AS unit_std, NULL AS comparator",
                       (TEST, UNIT)).fetchone()
    r = conn.execute(
        "SELECT 'r1' AS range_id, ? AS loinc, ? AS unit_std, 10.0 AS low, 20.0 AS high, 1 AS low_inclusive,"
        " 0 AS high_inclusive, 'reference' AS kind, NULL AS age_min, NULL AS age_max, NULL AS sex,"
        " 'p-1' AS pregnancy, NULL AS menopause, 1 AS fasting", (TEST, UNIT)).fetchone()
    c = conn.execute("SELECT 'pregnancy' AS variable, 'p-1' AS value, '2024-01-01' AS start_first,"
                     " '2024-01-31' AS start_last, NULL AS end_first, NULL AS end_last").fetchone()
    variables = sr.variables_on("2024-09-15", BIRTH, "female", [c], 1)
    assert sr.judge(row, [r], {(OTHER, "x")}, variables) == Verdict("above", range_id="r1")
