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
])
def test_an_unclear_dose_text_matches_nothing(text, logs):
    assert [log for log in logs if _accepts(text, log)] == []


@pytest.mark.parametrize("text", [None, "", "as directed", "every 8 hours", "2 times daily", "#30", "vitamin B12"])
def test_a_text_without_a_dose_is_not_compared(text):
    assert dosetext.read(text) is None


def test_a_log_entry_without_a_unit_is_compared_with_the_first_dose_only():
    assert _accepts("2 tablets (20 mg each)", "2") and not _accepts("2 tablets (20 mg each)", "40")
    assert _accepts("20 mg", "20") and not _accepts("20 mg, 2 tablets", "20")
