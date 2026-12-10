"""Reading a record's dose text (dosetext.py): a real difference from the log is never accepted, and an unclear text is listed."""

import pytest

from diagnoser import dosetext


def _accepts(text, log):
    """`log` is an amount and unit as the medication log holds them, "20 mg"."""
    amount, _, unit = log.partition(" ")
    stated = dosetext.read(text)
    assert stated is not None, "the text holds an amount"
    return dosetext.matches(stated, float(amount), unit or None)


@pytest.mark.parametrize("text, right, wrong", [
    # a concentration: the amount taken says the dose (audit C-1)
    ("10 mL (20 mg/5 mL)", ["10 mL", "40 mg"], ["5 mL", "20 mg"]),
    ("20 mg/5 mL, 10 mL", ["10 mL", "40 mg"], ["5 mL", "20 mg"]),
    ("5 mL of 100 mg/5 mL", ["5 mL", "100 mg"], ["10 mL"]),
    ("20 mg per 5 mL, take 10 mL", ["10 mL", "40 mg"], ["5 mL", "20 mg"]),
    ("2.5 mL (10 mg/mL)", ["2.5 mL", "25 mg"], ["10 mg", "1 mL"]),
    ("10 mg (20 mg/5 mL)", ["10 mg"], ["20 mg", "5 mL"]),
    # joined, bracketed and multiplied amounts (C-2)
    ("5 mg/10 mg alternating", [], ["5 mg", "10 mg"]),
    ("500 mg/125 mg", ["500 mg"], ["125 mg"]),
    ("3 puffs (90 mcg/puff)", ["3 puffs", "270 mcg"], ["90 mcg"]),
    ("90 mcg per puff, 2 puffs", ["2 puff", "180 mcg"], ["90 mcg"]),
    ("90 mcg/actuation, 2 puffs", ["2 puffs"], ["90 mcg", "1 puff"]),
    ("4 x 500 mg", ["2000 mg", "2 g"], ["500 mg", "4 mg"]),
    ("4×500mg", ["2000 mg"], ["500 mg"]),
    ("1/2 of a 20 mg tablet", ["10 mg", "0.5 tablet"], ["20 mg"]),
    ("half of a 20 mg tablet", ["10 mg"], ["20 mg"]),
    ("½ of a 20 mg tablet", ["10 mg"], ["20 mg"]),
    ("2 tablets (20 mg each)", ["40 mg", "2 tablets"], ["20 mg"]),
    ("2 tablets of 20 mg", ["40 mg", "2 tablets"], ["20 mg"]),
    ("2 x 20 mg", ["40 mg"], ["20 mg", "2 mg"]),
    ("two 20 mg tablets", ["40 mg", "2 tablets"], ["20 mg"]),
    ("20 mg x2", ["40 mg"], ["20 mg"]),
    ("20mgx2", ["40 mg"], ["20 mg"]),
    ("20 mg x 2 tablets", ["40 mg", "2 tablets"], ["20 mg"]),
    ("20 mg, 2 tablets", ["40 mg", "2 tablets"], ["20 mg"]),
    ("20 mg tablet, take 2 tablets (40 mg)", ["40 mg"], ["20 mg", "80 mg"]),
    ("1 tablet (20 mg) (40 mg total)", ["40 mg"], ["20 mg"]),
    ("2 tablets (20 mg each), total 40 mg", ["40 mg"], ["20 mg"]),
    ("increase from 10 mg to 20 mg", ["20 mg"], ["10 mg"]),
    ("1-2 tablets (20 mg each)", ["20 mg", "40 mg", "1 tablet", "2 tablets"], ["30 mg"]),
    # units spelled two ways (C-3); units against IU stay two units (the owner's call)
    ("1 tab", ["1 tablet", "1 tablets", "1 Tab."], ["2 tab", "1 capsule"]),
    ("1 capsule", ["1 cap", "1 caps"], ["1 tablet"]),
    ("10 units", ["10 unit", "10 Units"], ["20 unit", "10 IU"]),
    ("20 mgs", ["20 mg"], ["20 mcg"]),
    ("1000 IU", ["1000 iu"], ["1000 units"]),
    # plain ones
    ("20 mg tablet, take 1 tablet", ["20 mg", "1 tablet"], ["40 mg"]),
    ("20 mg every 4-6 hours", ["20 mg"], ["4 mg", "6 mg"]),
    ("20 mg 2x daily x 10 days", ["20 mg"], ["40 mg", "200 mg"]),
    ("100 mg (5 mL)", ["100 mg", "5 mL"], ["10 mL"]),
    ("25 mcg/24 h", ["25 mcg"], ["24 mcg"]),
    ("vitamin B12 1000 mcg", ["1 mg"], ["12 mcg"]),
    ("40/10/25 mg", ["40 mg"], ["10 mg", "25 mg"]),
    ("600 mg/400 IU", ["600 mg"], ["400 IU"]),
    ("5 mg-325 mg", ["5 mg"], ["325 mg"]),
    ("5-325 mg", ["5 mg"], ["325 mg"]),
    ("Tab20mg", ["20 mg"], ["40 mg"]),
    ("1½ tablets", ["1.5 tablet"], ["1 tablet", "0.5 tablet"]),
    ("one and a half tablets", ["1.5 tablet"], ["1 tablet", "0.5 tablet"]),
    ("1 or 2 tablets", ["1 tablet", "2 tablets"], ["3 tablets"]),
    ("40 mg #30", ["40 mg"], ["30 mg", "1200 mg"]),
    ("take 2 tablets (40 mg total) by mouth 2 times daily", ["40 mg", "2 tablets"], ["20 mg", "80 mg"]),
    ("20 mg tablet, 2 tablets, 80 mg total daily", ["2 tablets"], ["80 mg", "20 mg"]),
    ("20 mg tablet, take two (2) tablets", ["40 mg", "2 tablets"], ["20 mg"]),
    ("20 mg x 1 dose", ["20 mg"], []),
    ("17 g in 8 oz of water", ["17 g"], ["8 g"]),
    ("disp 20 mg tablets", ["20 mg"], ["40 mg"]),
    ("K10 mEq", ["10 mEq"], ["20 mEq"]),
    ("decreased to 10 mg", ["10 mg"], ["20 mg"]),
    ("1 & 1/2 tablets", ["1.5 tablet"], ["0.5 tablet"]),
    ("1\u20442 tablet", ["0.5 tablet"], ["2 tablet"]),
    ("10 mg tablet, take \u215b tablet", ["1.25 mg"], ["10 mg"]),
    ("1 half tablet", ["0.5 tablet"], ["1.5 tablet"]),
    ("300 mg 1 am", ["300 mg"], []),
    ("20 mg at 8 am and 8 pm", ["20 mg"], ["160 mg"]),
    ("20 mg x 5 nights", ["20 mg"], ["100 mg"]),
    ("6-8 units", ["6 units", "8 units"], ["7 units"]),
    ("5-20 mg", ["5 mg"], ["20 mg"]),  # a combination's strengths, or a range
    ("25-100 mg 2 tablets", ["50 mg", "2 tablets"], ["25 mg", "100 mg", "200 mg"]),
    ("20 mg tab (30 total)", [], ["30 mg", "30 tablet"]),
    ("20 mg tablet, 2 tablets total", ["40 mg", "2 tablets"], ["20 mg"]),
    ("1 000 mg", ["1000 mg"], ["1 mg"]),
    ("2 500 mg tablets", ["1000 mg", "2 tablets"], ["500 mg", "2500 mg"]),
    ("two 500 mg", ["1000 mg"], ["500 mg"]),
    ("0,125 mg", ["0.125 mg", "125 mcg"], ["125 mg"]),
    ("U-100 insulin 20 units", ["20 units", "20 U"], ["2000 units", "100 units"]),
    ("U300 30 units", ["30 units"], ["9000 units"]),
    ("10u", ["10 units"], ["10 IU"]),
    ("insulin 70/30 20 units", ["20 units"], ["70 units", "30 units"]),
    ("100 unit/mL (3 mL) pen, inject 10 units", ["10 units"], ["100 units", "300 units", "3 mL"]),
    ("108 (90 base) mcg/act inhale 2 puffs", ["2 puffs"], ["108 mcg", "90 mcg"]),
    ("500 mg tablet Take 1,000 mg by mouth 2 times daily", ["1000 mg"], ["500 mg"]),
    ("250 mg/5 mL, take 5 mL, disp 100 mL", ["250 mg", "5 mL"], ["100 mL", "5000 mg"]),
    ("1 tsp", ["1 teaspoon"], ["1 mL", "5 mL"]),
    ("10 mL (2 tsp)", ["10 mL", "2 teaspoons"], ["20 mL"]),
    ("1 1/2 tsp", ["1.5 teaspoon"], ["1 tsp", "0.5 tsp"]),
    ("2 1/2 mL", ["2.5 mL"], ["2 mL", "1 mL"]),
    ("5 mg tablet, take 10 mg, 2 tablets", ["2 tablets"], ["20 mg", "5 mg"]),
    ("1000 mg tablet Take 500 mg by mouth daily for type 2 diabetes", ["500 mg"], ["1000 mg"]),
    ("20 mg tablet Take 10 mg by mouth, stage 2 hypertension", ["10 mg"], ["20 mg"]),
    ("20 mg daily for type 2 diabetes", ["20 mg"], ["40 mg"]),
    ("20 mg tablet take 10 mg am and 10 mg pm", ["10 mg"], ["20 mg"]),
    ("500 mg tablet Take 1,000 mg (2 tablets) by mouth daily", ["1000 mg", "2 tablets"], ["500 mg", "2000 mg"]),
    ("50 mg tablet, take 25 mg (1/2 tablet) daily", ["25 mg", "0.5 tablet"], ["50 mg", "12.5 mg"]),
    ("8-2 mg tablet", ["8 mg"], ["2 mg", "16 mg"]),
    ("1 250 000 units", ["1250000 units"], ["250000 units"]),
    ("u 100 20 units", ["20 units"], ["2000 units"]),
    ("inject 0.5 mL (50 mg total) into the skin every 7 days", ["50 mg", "0.5 mL"], ["25 mg"]),
])
def test_a_dose_text_says_one_dose_per_unit(text, right, wrong):
    assert [log for log in right if not _accepts(text, log)] == []
    assert [log for log in wrong if _accepts(text, log)] == []


@pytest.mark.parametrize("text, logs", [
    ("20 mg/5 mL", ["20 mg", "5 mL", "40 mg"]),  # the strength only: how much is taken isn't said
    ("90 mcg/puff", ["90 mcg"]),
    ("5 mg/kg", ["5 mg"]),
    ("2 tablets (20 mg)", ["20 mg", "40 mg"]),  # 20 mg each, or together
    ("20 mg (2 tablets)", ["20 mg", "40 mg"]),
    ("20 mg 2 daily", ["20 mg", "40 mg"]),  # two tablets, or twice
    ("20 mg x2 daily", ["20 mg", "40 mg"]),
    ("20 mg x 2/day", ["20 mg", "40 mg"]),
    ("3 x 1 tablet", ["1 tablet", "3 tablets"]),
    ("1 tablet x 2", ["1 tablet", "2 tablets"]),
    ("1/2 mg", ["0.5 mg", "1 mg", "2 mg"]),  # half a milligram, or 1 mg and 2 mg
    ("20 mg in the morning, 10 mg at night", ["20 mg", "10 mg", "30 mg"]),
    ("10 mg daily, increase to 20 mg", ["10 mg", "20 mg"]),
    ("increase from 10 mg to 20 mg after 2 weeks", ["10 mg", "20 mg"]),
    ("from 10 to 20 mg", ["10 mg", "20 mg"]),
    ("20 mg, max 2 tablets", ["20 mg", "40 mg"]),
    ("10 mg twice daily (20 mg total)", ["10 mg", "20 mg"]),
    ("1 tablet in the morning, 2 tablets at night (20 mg each)", ["1 tablet", "2 tablets", "20 mg", "40 mg", "60 mg"]),
    ("10 mg-20", ["10 mg", "20 mg"]),
    ("5 mg and 10 mg on alternate days", ["5 mg", "10 mg"]),
    ("20 to 10 mg", ["20 mg", "10 mg"]),
    ("10 mg to 20 mg", ["20 mg", "10 mg"]),  # a range, or a change
    ("20 mg in 5 mL", ["20 mg", "5 mL"]),
    ("20 mg = 2 tablets", ["20 mg", "40 mg"]),
    ("1 cap (20 mg) + 1 cap (30 mg)", ["1 cap", "2 cap", "20 mg", "30 mg"]),
    ("1 cap (20 mg) and 1 cap (30 mg)", ["1 cap", "2 cap", "20 mg", "30 mg"]),
    ("30 mg divided in 2 doses", ["30 mg", "60 mg", "15 mg"]),
    ("30 mg divided bid", ["30 mg"]),
    ("15 mg/day in 3 doses", ["15 mg", "45 mg"]),
    ("20 mg x 3 doses", ["60 mg"]),
    ("twenty-five mg", ["5 mg", "25 mg"]),
    ("twenty mg", ["20 mg"]),
    ("max 4000 mg/day", ["4000 mg"]),
    ("reduced from 20 mg", ["20 mg"]),
    ("previously 20 mg", ["20 mg"]),
    ("increase by 10 mg", ["10 mg"]),
    ("1-1-2", ["1 tablet", "2 tablet"]),  # morning, noon and night
    ("5 mL (20 mg/0 mL)", ["5 mL", "20 mg"]),  # a misread number
    ("3 puffs (90 mcg/0 puff)", ["90 mcg", "3 puffs"]),
    ("0 mg/0 tablet 3 tablets", ["3 tablets"]),
    ("20 mg total daily", ["20 mg"]),  # the day's total
    ("total daily dose 40 mg", ["40 mg"]),
    ("20 mg tablet: take 1 tablet (40 mg total)", ["20 mg", "40 mg"]),
    ("2 half tablets", ["2.5 tablet", "1 tablet"]),
    ("two \u00bd tablets", ["2.5 tablet", "1 tablet"]),
    ("two 1/2 tablets", ["2.5 tablet", "1 tablet"]),
    ("2 x 5 mg tablets take 10 mg", ["20 mg", "5 mg"]),
    ("2 x 5 mg tablets take 5 mg", ["10 mg", "5 mg"]),
    ("50/25 mg day/night", ["50 mg", "25 mg"]),
    ("25 mg/50 mg day/night", ["25 mg", "50 mg"]),
    ("20 mg and 20 mg, 40 mg total", ["40 mg"]),
    ("20 mg, 1 and 1, 40 mg total", ["40 mg"]),
    ("4-5 mg tabs", ["4 mg", "5 mg"]),  # four of 5 mg, or a range
    ("2-2.5 mg tabs", ["2 mg", "2.5 mg"]),
    ("Take 4 - 5 mg tabs daily", ["4 mg", "5 mg"]),
    ("take 2 \u2013 2.5 mg tablets", ["2 mg", "2.5 mg"]),
    ("100 mg tablet Take 50 mg by mouth every 12 hours for 2 doses", ["100 mg"]),
    ("50 mg tablet take 25 mg, 2 tablets", ["50 mg", "100 mg"]),
    ("20 mg tablet Take 10 mg 2x", ["20 mg"]),
    ("10 mg tablet Take 5 mg daily in 2 doses", ["10 mg"]),
    ("10 mg tablet, take one third tablet", ["10 mg"]),
    ("three quarters of a 20 mg tablet", ["20 mg", "60 mg"]),
    ("6-6-8 units before meals", ["6 units", "8 units"]),
    ("10/8/12 units", ["10 units", "12 units"]),
    ("10 units/8 units/12 units", ["10 units", "8 units", "12 units"]),
    ("50/25 mg AM/PM", ["50 mg", "25 mg"]),
    ("25 mg/50 mg am/pm", ["25 mg", "50 mg"]),
    ("20 mg 1/0/1", ["20 mg"]),
    ("1 500 mg", ["500 mg", "1500 mg"]),
    ("10 500 units", ["500 units", "5000 units"]),
    ("take 2 times 20 mg", ["20 mg", "40 mg"]),
    ("2 tabs AM and PM (80 mg total)", ["80 mg"]),
    ("5 mg " * 200, ["5 mg"]),  # far longer than a dose
])
def test_an_unclear_dose_text_matches_nothing(text, logs):
    assert [log for log in logs if _accepts(text, log)] == []


@pytest.mark.parametrize("text", [
    "20 mg AM and PM (40 mg total)", "20 mg morning and evening, total 40 mg", "20 mg am & hs, total 40 mg",
    "20 mg with breakfast and dinner (40 mg total)", "20 mg, 1 tab qAM and qPM (40 mg total)", "20 mg twice (40 mg total)",
])
def test_the_days_total_is_not_the_dose(text):
    assert not _accepts(text, "40 mg")


@pytest.mark.parametrize("text", [
    "20 mg 1 AM 2 PM", "20 mg 2 AM 2 PM", "20 mg, 1 AM / 2 PM", "20 mg 1 a.m., 2 p.m.", "20 mg 1 morning 2 nights", "20 mg x 2 am",
    "20 mg tabs ii po qd", "20 mg ii tabs", "20 mg #2 tabs bid", "20 mg tablet, take double", "20 mg tablet, take a couple",
    "20 mg halved", "20 mg twice the dose", "20 mg 2 times the dose", "20 mg quadruple", "20 mg tt tabs", "TDD 20 mg", "old dose 20 mg", "stop 20 mg", "20 mg discontinued",
])
def test_a_count_or_a_past_dose_in_words_is_not_the_strength_alone(text):
    assert not _accepts(text, "20 mg")


@pytest.mark.parametrize("text", [None, "", "as directed", "every 8 hours", "2 times daily", "#30", "vitamin B12", "insulin U-100"])
def test_a_text_without_a_dose_is_not_compared(text):
    assert dosetext.read(text) is None


def test_a_log_entry_without_a_unit_is_compared_with_the_first_dose_only():
    assert _accepts("2 tablets (20 mg each)", "2") and not _accepts("2 tablets (20 mg each)", "40")
    assert _accepts("20 mg", "20") and not _accepts("20 mg, 2 tablets", "20")


def test_tablet_count_dash_and_class_span_do_not_misread():
    assert not _accepts("6 - 2.5 mg tablets", "6 mg")
    assert _accepts("class 2 to 3 25 mg", "25 mg") and not _accepts("class 2 to 3 25 mg", "75 mg")


@pytest.mark.parametrize("text, log", [
    ("10 units", "10 IU"), ("10 u", "10 iu"), ("1000 IU", "1000 units"), ("1,000 units", "1000 IU"), ("600 mg/400 units", "600 mg"),
])
def test_units_and_iu_match_only_when_named_the_same(text, log):
    amount, _, unit = log.partition(" ")
    stated = dosetext.read(text)
    assert dosetext.matches(stated, float(amount), unit, units_are_iu=True)
    assert dosetext.matches(stated, float(amount), unit) == (unit == "mg")  # apart by default: the owner names them


@pytest.mark.parametrize("text, log", [("20 units", "10 IU"), ("10 units", "10 mg"), ("10 mg", "10 IU"), ("10 IU", "10 mL")])
def test_naming_units_and_iu_the_same_changes_nothing_else(text, log):
    amount, _, unit = log.partition(" ")
    assert not dosetext.matches(dosetext.read(text), float(amount), unit, units_are_iu=True)
