"""Whose direction, time or answer it is, when it isn't on the medicine's own line. A layout that the check knows gives marks for
what was read of the wrong medicine; in any other the page counts as not checked (`BANNER`)."""

import re

import pytest
from test_medicine_lines import NO_NEAR, NUMBER, _allergy, _found, _med, _page, _result, _seen

from diagnoser import medicine_lines

BANNER = ([], [], [1])
QUIET = ([], [], [])
NAMES = ["METFORMIN 500 MG", "SIMVASTATIN 20 MG", "LISINOPRIL 10 MG"]
HOW = ["TAKE 1 TABLET TWICE DAILY", "TAKE 2 TABLETS AT BEDTIME", "TAKE 3 TABLETS EVERY MORNING"]
RIGHT = [_med(n, h) for n, h in zip(NAMES, HOW, strict=False)]
UP = [_med(n, h) for n, h in zip(NAMES, [*HOW[1:], None], strict=False)]  # each read with the next one's direction
DOWN = [_med(n, h) for n, h in zip(NAMES, [None, *HOW[:-1]], strict=False)]  # with the one before


def _each(*parts):
    """`parts` for each medicine; "%n" is its name and "%h" its direction."""
    return [part.replace("%n", f"{n} TAB").replace("%h", h) for n, h in zip(NAMES, HOW, strict=False) for part in parts]


@pytest.mark.parametrize("lines", [
    _each("%h", "%n"), ["Current medications", *_each("%h", "%n")], ["EXAMPLE PHARMACY 555-0100", "12 Sample Street", "JANE SAMPLE", *_each("%h", "%n")],
    _each("%h", "Refills: 2", "%n"), _each("%h", "%n", "Qty: 60 Refills: 2"), _each("Rx# 123456  03/04/2025", "%h", "%n"), _each("%h", "Rx# 123456", "%n", "Dr. Fake"),
    _each("Directions: %h", "%n"), _each("Sig: %h", "%n"), [x.lower() for x in _each("%h", "%n")], [x.replace("TAKE ", "") for x in _each("%h", "%n")],
    ["TAKE 1 TABLET BY MOUTH", "TWICE DAILY WITH MEALS", "METFORMIN 500 MG TAB", "TAKE 2 TABLETS BY MOUTH", "AT BEDTIME", "SIMVASTATIN 20 MG TAB", "TAKE 3 TABLETS BY MOUTH", "EVERY MORNING", "LISINOPRIL 10 MG TAB"],
    _each("How to take: %h", "Medicine: %n"), _each("1) %h", "%n", "For blood pressure"), _each("How to take:", "%h", "%n"),
])
def test_directions_over_their_medicines(lines):
    assert _seen(lines, RIGHT) == QUIET
    assert _seen(lines, UP) == BANNER  # as good as a list with its directions under the names: the page can't be approved


@pytest.mark.parametrize("lines", [
    _each("%n", "%h"), ["Medication and directions", *_each("%n", "%h")], ["Directions", *_each("%n", "%h")], [("Medication", "Directions"), *_each("%n", "%h")],
    ["Take these medicines daily:", *_each("%n", "%h")], ["Take these every day", *_each("%n", "%h")], ["Take your medicines as listed below", *_each("%n", "%h")], ["Daily medicines", *_each("%n", "%h")],
    _each("%n", "Qty: 60 Refills: 2", "%h"), _each("%n", "%h", "Refills: 2"), _each("Medicine: %n", "How to take: %h"), _each("Name: %n", "Dose: %h"), _each("%n", "- %h", "For blood pressure"),
])
def test_directions_under_their_medicines(lines):
    assert _seen(lines, RIGHT) == QUIET
    assert _seen(lines, DOWN) == BANNER


def test_a_direction_in_the_same_row_is_marked():
    for lines in ([(h, "", "", f"{n} TAB") for n, h in zip(NAMES, HOW, strict=False)], [(f"{n} TAB", "", "", h) for n, h in zip(NAMES, HOW, strict=False)]):
        assert _seen(lines, RIGHT) == QUIET
        assert [k for _i, k in _seen(lines, UP)[0]] == [NUMBER, NUMBER]
        assert [k for _i, k in _seen(lines, DOWN)[0]] == [NUMBER, NUMBER]


@pytest.mark.parametrize("odd", [
    "TAKE AS DIRECTED", "USE AS DIRECTED", "TAKE WITH FOOD", "TAKE ONE-HALF TABLET DAILY", "TAKE 1/2 TABLET DAILY", "TAKE 1 CAP AT NOON", "USE AS NEEDED", "MAY TAKE 1 TABLET EVERY 6 HOURS",
    "TAKE BY MOUTH ONCE A WEEK", "TAKE 1 TAB PO BID", "1 TAB PO QHS", "ONE TABLET EACH DAY", "TAKE 1 TABLET", "Please take 1 tablet twice daily", "BY MOUTH TWICE DAILY",
    "TAKE 1 TABLET BY MOUTH DAILY FOR BLOOD PRESSURE", "TAKE 1 TABLET DAILY - STOP IF DIZZY", "TAKE 1 TABLET DAILY (NEW DOSE)", "TAKE 1 TABLET DAILY WITH ASPIRIN",
])
@pytest.mark.parametrize("place", [0, 1])
def test_a_direction_in_other_words_counts_as_one(odd, place):
    how = HOW[1:]
    how.insert(place, odd)
    lines = [x for n, h in zip(NAMES, how, strict=False) for x in (h, f"{n} TAB")]
    assert _seen(lines, [_med(n, h) for n, h in zip(NAMES, how, strict=False)]) == QUIET
    assert _seen(lines, [_med(n, h) for n, h in zip(NAMES, [*how[1:], None], strict=False)]) == BANNER


@pytest.mark.parametrize("lines", [
    ["ASPIRIN 81 MG", *_each("%h", "%n")], [*_each("%n", "%h"), "ZETIA 10 MG"],  # by turns, and nothing tells which goes with which
    ["Take twice daily", *_each("%n", "%h")], [(HOW[0], "", "", HOW[1]), (NAMES[0], "", "", NAMES[1])],
])
def test_a_layout_that_nobody_can_tell_is_not_checked(lines):
    for meds in (RIGHT, UP, DOWN):
        assert _seen(lines, meds)[0::2] == ([], [1])


def test_two_directions_in_a_row_are_not_checked():
    lines = [HOW[2], "Rx# 123456", HOW[0], "", NAMES[0], HOW[1]]
    assert _seen(lines, [RIGHT[0]]) == BANNER and _seen(lines, [UP[0]]) == BANNER


def test_a_pair_split_over_two_pages_leaves_both_unchecked():
    def pages(first, second, meds):
        return medicine_lines.check_pages({"med_mentions": [*meds[:2], meds[2] | {"page": 2}], "allergies": []}, {1: _page(*first)[1], 2: _page(*second)[1]})

    below, above = _each("%n", "%h"), _each("%h", "%n")
    assert pages(below[:5], [below[5], "Thank you"], RIGHT).unchecked == [1, 2]
    for meds in (RIGHT, UP):
        assert pages(above[:5], above[5:], meds).unchecked == [1, 2]
    for lines in (below, above):
        whole = pages(lines[:4], lines[4:], RIGHT)
        assert not whole.checks and not whole.lines and not whole.unchecked
    assert pages(above[:4], above[4:], [UP[0], _med(NAMES[1]), RIGHT[2]]).unchecked == [1]


@pytest.mark.parametrize(("first", "second"), [
    ("Once daily:", "Twice daily:"), ("Every morning:", "At bedtime:"), ("Every morning", "At bedtime"), ("Morning:", "Bedtime:"), ("In the morning", "In the evening"), ("Take in the morning:", "Take at bedtime:"),
    ("Daily", "Weekly"), ("Weekly:", "Daily:"), ("Take once a day", "Take twice a day"), ("As needed:", "Every day:"), ("8 am", "8 pm"), ("Breakfast", "Dinner"), ("Morning medicines", "Evening medicines"), ("AM", "PM"),
])
def test_a_time_over_a_group_goes_with_each_medicine_under_it(first, second):
    names = ["Ramipril 5 mg", "Aspirin 81 mg", "Zocor 20 mg", "Lasix 40 mg"]
    one, two = (h.strip(":").replace("Take ", "").replace(" medicines", "").lower() for h in (first, second))
    lines = [first, *names[:2], second, *names[2:]]
    for before in ([], ["Medications"], ["Example Clinic", ""]):
        assert _seen([*before, *lines], [_med(n, h) for n, h in zip(names, (one, one, two, two), strict=False)]) == QUIET
        marks, quoted, unchecked = _seen([*before, *lines], [_med(n, h) for n, h in zip(names, (two, two, one, one), strict=False)])
        assert {i for i, _k in marks} >= {2, 3} and len(marks) + len(quoted) == 4 and not unchecked
        assert _seen([*before, *lines], [_med(n, h) for n, h in zip(names, (one, one, two, one), strict=False)]) != QUIET
    assert medicine_lines.check_text({"med_mentions": [_med(n, h) for n, h in zip(names, (one, one, two, two), strict=False)]}, lines).checks == []


@pytest.mark.parametrize(("lines", "meds"), [
    (["Once daily:", "Ramipril 5 mg", "Aspirin 81 mg"], ["once daily", "once daily"]),
    (["Daily medications", "Ramipril 5 mg", "1 tablet daily", "Aspirin 81 mg", "1 tablet daily"], ["1 tablet daily", "1 tablet daily"]),
    (["Daily medications:", "Ramipril 5 mg once daily", "Aspirin 81 mg once daily"], ["once daily", "once daily"]),
    (["Medications", "Take every day:", "Ramipril 5 mg", "Aspirin 81 mg"], ["daily", "daily"]), (["Medications to take every day", "Ramipril 5 mg", "Aspirin 81 mg"], ["daily", "daily"]),
    (["Take your blood pressure every day.", "Ramipril 5 mg", "Take 1 tablet once daily", "Aspirin 81 mg", "Take 1 tablet once daily"], ["1 tablet once daily", "1 tablet once daily"]),
    (["Take your blood pressure every day.", "Ramipril 5 mg once daily", "Aspirin 81 mg once daily"], ["once daily", "once daily"]),
    (["Take all medicines twice a day with food unless told otherwise.", "", "Current medications", "Ramipril 5 mg", "once daily"], ["once daily"]),
    (["Discharge instructions", "Take pain relief every 6 hours as needed.", "Drink water.", "Ramipril 5 mg", "1 tablet daily"], ["1 tablet daily"]),
    (["Each day he walks two miles.", "He takes ramipril 5 mg daily."], ["daily"]), (["Two weeks ago she had a fall. She sleeps badly every night", "Ramipril 5 mg once daily"], ["once daily"]),
    (["Every morning he feels stiff. We continue", "ramipril 5 mg", "once daily."], ["once daily"]), (["As needed", "Ramipril 5 mg", "Regular", "Aspirin 81 mg once daily"], ["as needed", "once daily"]),
    (["3 times daily: Ramipril 5 mg", "Aspirin 81 mg once daily"], ["3 times daily", "once daily"]), (["Page 2 of 3", "Take 1 tablet daily", "", "Ramipril 5 mg", "Take 1 tablet twice daily"], ["1 tablet twice daily"]),
    (["Morning", "Ramipril 5 mg", "Take 2 tablets", "Evening", "Aspirin 81 mg", "Take 1 tablet"], ["2 tablets in the morning", "1 tablet in the evening"]),
])
def test_an_ordinary_list_read_right_is_checked_and_has_no_mark(lines, meds):
    assert _seen(lines, [_med(n, h) for n, h in zip(("Ramipril 5 mg", "Aspirin 81 mg"), meds, strict=False)]) == QUIET


@pytest.mark.parametrize("said", [
    "He takes metformin and lisinopril, twice daily and once daily respectively.", "Metformin and lisinopril were changed to 1000 mg and 20 mg respectively.", "Metformin and lisinopril, twice and once daily, resp.",
])
def test_what_is_said_of_two_in_turn_is_not_checked(said):
    for sigs in (("twice daily", "once daily"), ("once daily", "twice daily")):
        assert _seen([said], [_med("metformin", sigs[0]), _med("lisinopril", sigs[1])]) == BANNER


def test_in_turn_of_something_else_leaves_the_page_checked():
    assert _seen(["Left and right eye pressures were 14 and 16 respectively.", "Metformin 500 mg twice daily"], [_med("Metformin 500 mg", "twice daily")]) == QUIET


@pytest.mark.parametrize("pack", ["Refills: 2", "Refill 2 times", "Refills remaining: 2", "2 refills left", "Refills  2", "No. of refills: 2", "Repeat x2", "Qty: 2", "Quantity 60", "Refill: 2 by 01/02/2026"])
def test_what_is_in_the_pack_is_no_dose(pack):
    lines = ["Medications", "Eliquis 5 mg", "Take 1 tablet daily", pack]
    assert _seen(lines, [_med("Eliquis 5 mg", "1 tablet daily")]) == QUIET
    assert _seen(lines, [_med("Eliquis 5 mg", "2 tablets daily")])[0] == [(0, NUMBER)]


@pytest.mark.parametrize(("printed", "read"), [
    ("one-and-a-half tablets", "1.5 tablets"), ("1 and one half tablets", "1.5 tablets"), ("1.5 tabs", "1 1/2 tabs"), ("two and one-half tablets", "2.5 tablets"), ("1 (one) and 1/2 tablets", "1.5 tablets"),
    ("1 1/2 (one and one-half) tablets", "1.5 tablets"), ("1 to 1 1/2 tablets", "1 to 1.5 tablets"), ("one and one half tablet", "1\u00bd tablet"),
])
def test_a_number_and_a_half_in_any_writing(printed, read):
    lines = ["Medications", f"Warfarin 5 mg {printed} daily"]
    assert _seen(lines, [_med("Warfarin 5 mg", f"{read} daily")]) == QUIET
    assert _seen(lines, [_med("Warfarin 5 mg", "1/2 tablet daily")])[0] == [(0, NUMBER)]


# ---- questions and their answers ----------------------------------------------------------------

@pytest.mark.parametrize("line", [
    ("Latex allergy? No", "", "Penicillin allergy? Yes"), ("Latex allergy: No", "", "Penicillin allergy: Yes"), "Latex allergy: No, Penicillin allergy: Yes", "Allergic to latex? No. Allergic to penicillin? Yes.",
    "Allergies: latex - no, penicillin - yes", "Penicillin allergy? Yes  Latex allergy? No", "Any other allergies? No. Allergic to penicillin.",
    "Asthma? No  Penicillin allergy? Yes  Diabetes? No", "Penicillin allergy? Yes  Smoker? No", "Smoker? No   Allergic to penicillin? Yes", "Allergic to penicillin? YES   Smoker? NO   Drinks alcohol? NO",
    "Penicillin allergy: yes, latex allergy: no", "Allergic to penicillin: yes; latex: no", "Allergic to latex? No   Allergic to penicillin? Yes", "Allergic to penicillin? Yes   Allergic to latex? No",
    "Penicillin allergy? Yes", "Any allergies? Yes - penicillin", "Are you allergic to penicillin? Yes, rash", ("Latex allergy", "Penicillin allergy"),
])
def test_a_yes_beside_another_questions_no_is_an_allergy(line):
    lines = [line, ("No", "Yes")] if line == ("Latex allergy", "Penicillin allergy") else [line]
    assert _found(lines, allergies=[_allergy("penicillin")]) == ([], [])
    marks, quoted = _found(lines)
    assert not marks and len(quoted) == 1 and "enicillin" in quoted[0][0]
    if isinstance(line, str):
        text = medicine_lines.check_text({"doc_type": "visit_note", "med_mentions": [], "allergies": [_allergy("penicillin")]}, [line])
        assert not text.checks and not text.lines


def test_questions_on_lines_of_their_own():
    asked = ["Allergic to penicillin? Yes", "Allergic to latex? No"]
    assert _found(asked, allergies=[_allergy("penicillin")]) == ([], []) and _found(asked)[1] == [(asked[0], "")]
    assert _found(asked, allergies=[_allergy("latex")]) == ([(0, NO_NEAR)], [(asked[0], "")])
    assert _found(["Allergic to penicillin?", "No"], allergies=[_allergy("penicillin")])[0] == [(0, NO_NEAR)]
    assert _found(["Allergic to latex?", "Allergic to penicillin?", "No", "Yes"], allergies=[_allergy("penicillin")])[0] == []  # whose answer is whose isn't certain
    table = ["Allergies", ("Substance", "Reaction", "Active"), ("Penicillin", "Hives", "Yes"), ("Latex", "Rash", "No")]
    assert _found(table, allergies=[_allergy("Penicillin", "hives"), _allergy("Latex", "rash")]) == ([], [])
    text = medicine_lines.check_text({"doc_type": "visit_note", "med_mentions": [], "allergies": [_allergy("penicillin")]}, ["| Penicillin allergy | Yes | Latex allergy | No |"])
    assert not text.checks and not text.lines


@pytest.mark.parametrize("line", ["Do you have a penicillin allergy? No", "Allergic to penicillin: N", "Penicillin allergy: none known"])
def test_one_question_answered_no_is_a_denial(line):
    assert _found([line], allergies=[_allergy("penicillin")]) == ([(0, NO_NEAR)], []) and _found([line]) == ([], [])


@pytest.mark.parametrize("line", ["Any drug allergies? No   Penicillin allergy? No", "Penicillin allergy  [ ] Yes  [x] No", "Penicillin allergy? [x] No [ ] Yes"])
def test_the_answer_beside_the_allergy_is_the_one_that_counts(line):
    assert _found([line], allergies=[_allergy("penicillin")]) == ([(0, NO_NEAR)], []) and _found([line]) == ([], [])


def test_an_answer_about_every_allergy_marks_none():
    assert _found(["Allergies? None known"], allergies=[_allergy("penicillin")]) == ([], [])
    assert _found(["Penicillin allergy? [ ] No [x] Yes"], allergies=[_allergy("penicillin")]) == ([], []) and len(_found(["Penicillin allergy? [ ] No [x] Yes"])[1]) == 1


def test_a_medicine_asked_about_is_quoted_only_when_it_is_taken():
    assert _found(["Do you take warfarin? No"]) == ([], []) and _found(["Do you take warfarin? Yes"])[1] == [("Do you take warfarin? Yes", "")]


def _both(line, allergies=()):
    """What a PDF with the cells of `line` says, and a text with two spaces, a tab or a bar between them: (marks, quoted), all the same."""
    cells = line if isinstance(line, tuple) else (line,)
    ex = {"doc_type": "visit_note", "med_mentions": [], "allergies": [_allergy(a) for a in allergies]}
    words, left = [], 0
    for cell in cells:  # each cell where the one before has ended
        for w in _page(cell)[1]:
            words.append(type(w)(w.text, 1.0, (w.box[0] + left, w.box[1], w.box[2] + left, w.box[3])))
        left = max(w.box[2] for w in words) + 20
    out = []
    for found in [medicine_lines.check_pages(ex, {1: words}), *(medicine_lines.check_text(ex, [gap.join(cells)]) for gap in ("  ", "\t", " | "))]:
        assert not found.unchecked
        out.append(([(c.index, c.kind) for c in found.checks], [" ".join(re.sub(r"[|]", " ", u["line"]).split()) for u in found.lines]))
    assert all(o == out[0] for o in out), out
    return out[0]


OTHERS = ["Smoker: No", "Smoker: Never", "Smoker? No", "Latex allergy: No", "Latex allergy? No", "Latex: No", "Food allergies: No", "Food allergies: None", "Food allergies: None known", "Contrast allergy: No", "Pregnant: No",
          "Tobacco use: No", "Diabetic: No", "Pacemaker: No", "Anticoagulants: No", "Interpreter needed: No", "Advance directive: None", "Special diet: No", "ISOLATION: NONE", "Fall risk: No"]
HEADS = ["Allergies: Penicillin", "Drug allergies: Penicillin", "Allergies (drug): Penicillin", "Allergies? Penicillin", "Allergies? Yes Penicillin", "Drug allergies? Yes Penicillin", "Penicillin allergy", "Allergic to: penicillin"]


@pytest.mark.parametrize("other", OTHERS)
@pytest.mark.parametrize("head", HEADS)
def test_a_no_in_the_next_cell_is_about_something_else(head, other):
    for line in ((head, other), (other, head), (head, other, "Alcohol: No")):
        assert _both(line, ["penicillin"]) == ([], []), line
        marks, quoted = _both(line)
        assert not marks and len(quoted) == 1 and "enicillin" in quoted[0], (line, quoted)


@pytest.mark.parametrize("other", ["Smoker: No", "Latex: No", "Pregnant? No", "Latex allergy: No", "Latex allergy? No", "Food allergies: None", "ISOLATION: NONE"])
@pytest.mark.parametrize("head", ["Allergies: Penicillin", "Drug allergies? Yes Penicillin", "Allergies? Yes Penicillin", "Penicillin allergy", "ALLERGIES: PENICILLIN"])
def test_with_single_spaces_these_lines_are_shown_and_quoted(head, other):
    """Not every such line is: medicine_lines.py says where the ones known to go unquoted are listed."""
    assert _both(f"{head} {other}", ["penicillin"])[0] == [(0, NO_NEAR)]
    marks, quoted = _both(f"{head} {other}")
    assert not marks and len(quoted) == 1 and "enicillin" in quoted[0].lower()


@pytest.mark.parametrize("line", [
    "Allergies: Penicillin. Smoker: No.", "Allergies: Penicillin, Smoker: No", "Allergies: Penicillin; Latex: No", "Penicillin allergy - pacemaker: no", "Allergy: penicillin (gloves) Latex allergy: none",
    "Allergies: penicillin. No food allergies.", "Penicillin allergy. Latex allergy: no", "Smoker: No Allergies: Penicillin", ("Allergies? Yes", "Penicillin", "Latex? No"),
    ("Drug allergies? Yes Penicillin", "Latex allergy? No"), ("Sex: F", "Allergies: Penicillin", "Smoker: No"),
])
def test_a_line_that_can_be_cut_for_sure(line):
    assert _both(line, ["penicillin"]) == ([], [])
    marks, quoted = _both(line)
    assert not marks and len(quoted) == 1 and "enicillin" in quoted[0]


@pytest.mark.parametrize("line", ["Penicillin allergy: No", "No known drug allergies", "Allergic to latex? No", "No latex allergy, no egg allergy", "Tree nut allergy: No", "Allergies: Bee stings: No", ("Latex allergy:", "No")])
def test_a_plain_denial_of_one_thing_is_not_quoted(line):
    assert _both(line) == ([], [])


@pytest.mark.parametrize("line", ["Allergies: Bees Smoker: No", "Allergies: Peanut, egg: No", "Allergies: Penicillin Latex: No", "No known allergies to latex, penicillin"])
def test_these_denials_that_may_name_two_things_are_quoted(line):
    marks, quoted = _both(line)
    assert not marks and len(quoted) == 1


# ---- a laboratory's report --------------------------------------------------------------------------

SCREEN = [("Oxycodone", "Negative", "50 ng/mL"), ("Morphine", "Negative", "300 ng/mL")]
MILK = ("Milk", "<0.10", "kU/L")


def _report(lines, rows, **more):
    return _found(lines, headings_only=True, doc_type="lab_report", lab_results=[_result(*r) for r in rows], **more)


@pytest.mark.parametrize("head", [
    ("Drug", "Screen", "Cutoff"), ("Drug", "Result", "Cutoff"), ("Drug", "Screen Result", "Cutoff Level"), ("Drug Class", "Result", "Cutoff"), ("Drug", "Result", "Confirmation"), ("Drug Name", "Outcome", "Cutoff"),
    ("Drugs Tested", "Result"), ("Medication", "Result", "Expected"), ("Prescribed Medication", "Result", "Consistent"), ("Drug", "Detected", "Expected"),
])
def test_the_headings_over_a_drug_screen_are_no_medicines(head):
    for before in ([], ["Drug Screen"], ["Prescribed medications: None"]):
        assert _report([*before, head, *SCREEN], [r[:2] for r in SCREEN]) == ([], [])


@pytest.mark.parametrize("notes", [
    ["Class 0: <0.10 Negative", "Class 1: 0.10-0.34 Low"], ["", "Class 0  <0.10  Negative", "Class 1  0.10-0.34  Low"], ["", "Interpretation", "Class 0  <0.10  Absent"], ["Negative: less than 0.10 kU/L"],
    ["Performed at Example Laboratory, Springfield"], ["Total IgE  45  kU/L"], ["Comment: Results must be interpreted with clinical history."], ["IgE Class Interpretation", "0 <0.10 Absent"],
    ["Report date 01/02/2026"], ["* Reference range not established"], ["Collected 01/02/2026 08:00"], ["Page 1 of 1"], ["This test was developed by Example Laboratory."],
])
def test_the_notes_under_a_result_are_no_allergies(notes):
    for head in ("Allergens", "Food Allergen Panel", ("Allergen", "Result", "Units")):
        assert _report([head, MILK, *notes], [MILK]) == ([], [])


def test_what_a_person_takes_or_is_allergic_to_is_quoted_on_a_report_all_the_same():
    glucose = ("Glucose", "95", "mg/dL")
    assert _report(["Medications: Lisinopril", glucose], [glucose])[1] == [("Medications: Lisinopril", "")]
    assert _report(["Reported medications: Percocet", ("Drug", "Result", "Cutoff"), *SCREEN], [r[:2] for r in SCREEN])[1] == [("Reported medications: Percocet", "")]
    assert _report(["Medications", "Zorbax 25 mg daily", ("Digoxin", "1.2", "ng/mL")], [("Digoxin", "1.2", "ng/mL")])[1] == [("Zorbax 25 mg daily", "")]
    for said in ("Medications: N/A", "Medication: NONE", "Allergies: NKDA", "Allergies: None"):
        assert _report([said, glucose], [glucose]) == ([], [])
