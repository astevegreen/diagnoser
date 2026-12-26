"""Medicines and allergies set beside the page they were read from (medicine_lines.py): what is marked, what is quoted as not
read, how rarely wrongly, and what Review and auto-read do with it. Invented papers."""

from __future__ import annotations

import html
import json
import re

import pytest
from starlette.testclient import TestClient

from diagnoser import extract, inventory, medicine_lines, review
from diagnoser.inventory import sha256_file
from diagnoser.medicine_lines import ALLERGY, MEDICINE, NAME, NUMBER, STATUS
from diagnoser.ocr import Word
from diagnoser.pdflib import pymupdf
from diagnoser.scrub import Scrubber
from diagnoser.serve.app import ServeState, create_app
from diagnoser.transcribe import FakeTranscriber

PORT = 8777
ORIGIN = f"http://127.0.0.1:{PORT}"
COLUMNS = (40, 200, 290, 400, 520)


def _page(*lines) -> dict[int, list[Word]]:
    """One page: a line is its text, or the texts of its columns. An empty one is a gap."""
    out = []
    for y, line in enumerate(lines):
        for x, cell in zip(COLUMNS, [line] if isinstance(line, str) else line):
            for w in cell.split():
                out.append(Word(w, 1.0, (x, y * 20, x + 5 * len(w), y * 20 + 12)))
                x += 5 * len(w) + 3
    return {1: out}


def _med(name, sig=None, context="med_list", dose=None):
    return {"page": 1, "name_raw": name, "dose_raw": dose, "sig_raw": sig, "context": context}


def _allergy(substance, reaction=None, severity=None):
    return {"page": 1, "substance": substance, "reaction": reaction, "severity": severity}


def _found(lines, meds=(), allergies=(), scrub=None, **more):
    """([(row, mark)], [(line, what of it)])"""
    how = {k: more.pop(k) for k in ("headings_only", "scans", "hardly_read") if k in more}
    found = medicine_lines.check_pages({"med_mentions": list(meds), "allergies": list(allergies)} | more, _page(*lines), scrub=scrub, **how)
    return [(c.index, c.kind) for c in found.checks], [(u.get("line"), u.get("missing")) for u in found.lines]


# ---- read as printed: nothing is said -------------------------------------------------------

AFTER_VISIT = [
    "After-visit summary", "Date of birth: 1960-01-02", "Dr. Example Fakemore", "", "Reason for visit: blood pressure check", "Vitals: BP 142/88, pulse 72, weight 81 kg",
    "", "Allergies", "Penicillin - hives", "No known food allergies", "", "Current medications", "amlodipine 5 MG tablet", "Commonly known as: NORVASC",
    "Take 1 tablet (5 mg total) by mouth daily.", "Qty: 90 tablet, Refills: 3", "metFORMIN 500 MG tablet", "Commonly known as: GLUCOPHAGE",
    "Take 1 tablet (500 mg total) by mouth 2 (two) times a day with meals.", "Last filled: 03/04/2025", "", "What changed today",
    "START taking hydrochlorothiazide 12.5 mg once a day in the morning.", "STOP taking ibuprofen.", "CONTINUE metformin as before.", "",
    "Follow-up", "Return in 3 months. Call 555-0100 if you feel dizzy.", "Eat less salt: under 2000 mg of sodium a day."]
AFTER_VISIT_READ = [
    _med("amlodipine 5 MG tablet", "Take 1 tablet (5 mg total) by mouth daily"),
    _med("metFORMIN 500 MG tablet", "Take 1 tablet (500 mg total) by mouth 2 (two) times a day with meals"),
    _med("hydrochlorothiazide 12.5 mg", "once a day in the morning", "started"), _med("ibuprofen", None, "stopped")]
LETTER = [
    "Dear colleague,", "Thank you for referring this 64 year old man with atrial fibrillation. He was started on apixaban",
    "5 mg twice daily in March 2024 and has had no bleeding. His bisoprolol was increased from 2.5 mg to",
    "5 mg once daily because his heart rate was 96 at rest. We stopped his aspirin 75 mg.",
    "He is allergic to trimethoprim, which gave him a rash. LDL was 2.1 mmol/L and creatinine 88 umol/L.",
    "He should continue atorvastatin 40 mg at night. There is no family history of early heart disease.",
    "His mother took warfarin for many years. I will see him again in 6 months."]
LETTER_READ = [_med("apixaban 5 mg", "twice daily", "started"), _med("bisoprolol 5 mg", "once daily", "prescribed"), _med("aspirin 75 mg", None, "stopped"),
               _med("atorvastatin 40 mg", "at night")]

RIGHT = {
    "brand and generic both printed": (["Coumadin (warfarin) 5 mg once daily"], [_med("warfarin 5 mg", "once daily")]),
    "generic and brand both printed": (["Warfarin (Coumadin) 5 mg tablet, take 1 tablet by mouth daily"], [_med("Coumadin", "1 tablet daily", dose="5 mg")]),
    "half in figures": (["Metoprolol 50 mg   take 1/2 tablet twice a day"], [_med("Metoprolol 50 mg", "half a tablet twice daily")]),
    "half in words": (["Metoprolol 50 mg   half a tablet BID"], [_med("Metoprolol 50 mg", "½ tablet twice daily")]),
    "decimal commas": (["Bisoprolol 2,5 mg   1-0-0", "Digoxin 0,125 mg   1 x täglich"], [_med("Bisoprolol 2.5 mg", "1-0-0"), _med("Digoxin 0,125 mg", "1x täglich")]),
    "a dose over two lines": (["Levodopa 25/100 mg   one tablet at 7:00,", "12:00 and 17:00"], [_med("Levodopa 25/100 mg", "one tablet at 7:00, 12:00 and 17:00")]),
    "how to take it on the next line": (["Medications", "Metformin 500 mg", "Take 2 tablets twice daily with meals", "Lisinopril 10 mg", "Take one tablet in the morning"],
                                        [_med("Metformin 500 mg", "Take 2 tablets twice daily with meals"), _med("Lisinopril 10 mg", "one tablet in the morning")]),
    "a table, a name on two lines": (
        [("Medication", "Dose", "How often", "Reason"), ("Metoprolol", "50 mg", "Twice daily", "Blood pressure"), ("succinate",), ("Atorvastatin", "20 mg", "At bedtime", "Cholesterol"),
         ("Vitamin D3", "1000 IU", "Daily", "Bones")],
        [_med("Metoprolol succinate", "twice daily", dose="50 mg"), _med("Atorvastatin", "at bedtime", dose="20 mg"), _med("Vitamin D3", "daily", dose="1000 IU")]),
    "times": (["Furosemide 40 mg at 8 am and 2 pm"], [_med("Furosemide 40 mg", "at 08:00 and 14:00")]),
    "thousands": (["Vitamin D3 2,000 IU daily", "Methotrexate 2.5 mg: 6 tablets (15 mg) once a week on Mondays"],
                  [_med("Vitamin D3 2000 IU", "daily"), _med("Methotrexate 2.5 mg", "6 tablets (15 mg) once a week on Mondays")]),
    "an inhaler": (["Albuterol 90 mcg/actuation inhaler, 2 puffs every 4-6 hours as needed"], [_med("Albuterol 90 mcg/actuation inhaler", "2 puffs every 4-6 hours as needed")]),
    "a pharmacy's label": (["EXAMPLE PHARMACY 555-0100", "Rx# 1234567", "AMOXICILLIN 500MG CAPSULES", "TAKE 1 CAPSULE BY MOUTH", "THREE TIMES DAILY FOR 7 DAYS", "QTY 21  REFILLS 0"],
                           [_med("AMOXICILLIN 500MG CAPSULES", "TAKE 1 CAPSULE BY MOUTH THREE TIMES DAILY FOR 7 DAYS", "prescribed")]),
    "headings that say what changed": (["NEW", "Apixaban 5 mg twice a day", "STOPPED", "Warfarin", "Aspirin 81 mg", "UNCHANGED", "Metoprolol 25 mg twice a day"],
                                       [_med("Apixaban 5 mg", "twice a day", "started"), _med("Warfarin", None, "stopped"), _med("Aspirin 81 mg", None, "stopped"),
                                        _med("Metoprolol 25 mg", "twice a day")]),
    "words that say what changed": (["We increased lisinopril from 10 mg to 20 mg once a day.", "Do not stop metoprolol suddenly.", "Ramipril was replaced by valsartan 80 mg."],
                                    [_med("lisinopril 20 mg", "increased, once a day"), _med("metoprolol"), _med("Ramipril", None, "stopped"), _med("valsartan 80 mg", None, "started")]),
    "a stop and a start in one sentence": (["Stop aspirin and start clopidogrel 75 mg daily."], [_med("aspirin", None, "stopped"), _med("clopidogrel 75 mg", "daily", "started")]),
    "strengths before the names": (["He takes 5 mg of ramipril and 40 mg of atorvastatin."], [_med("ramipril 5 mg"), _med("atorvastatin 40 mg")]),
    "a strength before each name in a list": (["Medications: 81 mg aspirin, 25 mg metoprolol"], [_med("aspirin 81 mg"), _med("metoprolol 25 mg")]),
    "one release said twice": (["Bupropion XL 150 mg daily"], [_med("Bupropion XL (extended release) 150 mg", "daily")]),
    "iron": (["Continue ferrous sulfate 325 mg once daily."], [_med("ferrous sulfate 325 mg", "once daily")]),
    "words that only look like a medicine's": (["Fetus in cephalic presentation.", "She has cephalgia."], []),
    "advice for anyone, and no allergy": (["Patients with hypersensitivity to iodine should tell staff.", "He is not allergic to penicillin."], []),
    "a dose that goes down": (["Medications", "Prednisone 20 mg, reducing 5 mg weekly", "Metformin 500 mg twice daily, breakfast dose 500 mg"],
                              [_med("Prednisone 20 mg", "reducing 5 mg weekly"), _med("Metformin 500 mg", "twice daily, breakfast dose 500 mg")]),
    "forms and kinds": (["Medications", "Zinc lozenges 10 mg", "Potassium supplement 20 meq daily", "Insulin human regular 10 units"],
                        [_med("Zinc 10 mg"), _med("Potassium 20 meq", "daily"), _med("Insulin regular 10 units")]),
    "changed from one to another": (["Changed from ramipril 5 mg to valsartan 80 mg."], [_med("ramipril 5 mg", None, "stopped"), _med("valsartan 80 mg", None, "started")]),
    "a dose changed": (["Metoprolol 50 mg changed from once daily to twice daily."], [_med("Metoprolol 50 mg", "changed to twice daily")]),
    "a German plan": (["Medikamente", "Ramipril 5 mg   1-0-0-0", "Pantoprazol 20 mg   morgens nüchtern", "Ibuprofen 400 mg   bei Bedarf"],
                      [_med("Ramipril 5 mg", "1-0-0-0"), _med("Pantoprazol 20 mg", "morgens nüchtern"), _med("Ibuprofen 400 mg", "bei Bedarf")]),
    "a German letter": (["Aktuelle Medikation:", "L-Thyroxin 75 µg 1-0-0", "Bisoprolol 2,5 mg ½-0-0", "Allergien: keine bekannt", "Procedere: Kontrolle in 3 Monaten."],
                        [_med("L-Thyroxin 75 µg", "1-0-0"), _med("Bisoprolol 2,5 mg", "1/2-0-0")]),
    "a repeat list with pack sizes": (["Repeat medication", "Allopurinol 300mg tablets - One To Be Taken Each Day - 28 tablet", "Last issued 12 Feb 2025"],
                                      [_med("Allopurinol 300mg tablets", "One To Be Taken Each Day")]),
    "a clinic's address under the list": (["Medications", "Aspirin 81 mg daily", "Example Clinic, 12 Sample Street", "Page 1 of 2"], [_med("Aspirin 81 mg", "daily")]),
    "nothing taken": (["Medications", "You are not taking any medicines.", "Allergies", "None known"], []),
    "what a scan is made with": (["CT abdomen with contrast", "Contrast: 100 mL iohexol 350 mg/mL intravenous", "Findings: liver normal. Cyst 14 mm in the left kidney."], []),
    "a laboratory's comment": (["LDL cholesterol 140 mg/dL", "LDL cholesterol and apolipoprotein B are above target."], []),
}


@pytest.mark.parametrize("name", list(RIGHT))
def test_a_paper_read_right_gets_no_mark(name):
    lines, meds = RIGHT[name]
    assert _found(lines, meds) == ([], [])


def test_a_visit_summary_and_a_letter_read_right_get_no_mark():
    assert _found(AFTER_VISIT, AFTER_VISIT_READ, [_allergy("Penicillin", "hives")]) == ([], [])
    assert _found(LETTER, LETTER_READ, [_allergy("trimethoprim", "rash")]) == ([], [])


# ---- a number, a strength, a time ------------------------------------------------------------


@pytest.mark.parametrize(("line", "med"), [
    ("Carbidopa/levodopa 25/100 mg one tablet at 7:00 and 11:00", _med("Carbidopa/levodopa 25/250 mg", "one tablet at 7:00 and 11:00")),
    ("Carbidopa/levodopa 25/100 mg", _med("Carbidopa/levodopa 100/25 mg")),
    ("Levothyroxine 50 mcg daily", _med("Levothyroxine 50 mg", "daily")),
    ("Bisoprolol 2,5 mg daily", _med("Bisoprolol 25 mg", "daily")),
    ("Methotrexate 10 mg once weekly in the evening", _med("Methotrexate 10 mg", "once daily in the evening")),
    ("Atorvastatin 40 mg at night", _med("Atorvastatin 40 mg", "in the morning")),
    ("Pramipexole 0.5 mg at 7:00 and 12:00", _med("Pramipexole 0.5 mg", "at 7:00, 12:00 and 17:00")),
    ("Metoprolol 50 mg half a tablet daily", _med("Metoprolol 50 mg", "two tablets daily")),
])
def test_a_number_that_isnt_beside_the_medicine_marks_the_row(line, med):
    assert _found(["Medications", line], [med]) == ([(0, NUMBER)], [])  # once, not on the row and as a line too


def test_two_medicines_numbers_swapped_mark_both():
    lines = ["Insulin glargine 20 units at bedtime", "Insulin lispro 4 units with meals"]
    assert _found(lines, [_med("Insulin glargine", "4 units at bedtime"), _med("Insulin lispro", "20 units with meals")])[0] == [(0, NUMBER), (1, NUMBER)]


def test_a_name_that_isnt_on_the_page_marks_the_row_and_quotes_the_line():
    assert _found(["Hydroxyzine 25 mg at night"], [_med("Hydralazine 25 mg", "at night")]) == ([(0, NAME)], [("Hydroxyzine 25 mg at night", "")])


# ---- a printed line that wasn't read, or not in full -------------------------------------------


@pytest.mark.parametrize(("lines", "meds", "quoted"), [
    (["Pramipexole 0.5 mg at 7:00, 12:00 and 17:00"], [_med("Pramipexole 0.5 mg", "at 7:00 and 12:00")], [("Pramipexole 0.5 mg at 7:00, 12:00 and 17:00", "17:00")]),
    (["Carbidopa/levodopa 25/100 mg twice daily", "Extra half tablet of carbidopa/levodopa if needed"], [_med("Carbidopa/levodopa 25/100 mg", "twice daily")],
     [("Extra half tablet of carbidopa/levodopa if needed", "extra, half, if needed")]),
    ([("Medication", "Dose", "How often"), ("Metoprolol", "50 mg", "Twice daily"), ("Atorvastatin", "20 mg", "At bedtime"), ("Fish oil", "", "Daily")],
     [_med("Metoprolol", "twice daily", dose="50 mg")], [("Atorvastatin 20 mg At bedtime", ""), ("Fish oil Daily", "")]),
    (["Medications: aspirin 81 mg, metformin 500 mg BID, atorvastatin 20 mg qhs"], [_med("aspirin 81 mg"), _med("atorvastatin 20 mg", "qhs")],
     [("Medications: aspirin 81 mg, metformin 500 mg BID, atorvastatin 20 mg qhs", "metformin, 500 mg, bid")]),
    (["Prednisone: 40 mg for 3 days, 20 mg for 3 days, then stop"], [_med("Prednisone", "40 mg for 3 days")], [("Prednisone: 40 mg for 3 days, 20 mg for 3 days, then stop", "20 mg")]),
    (["Seen for her knee.", "Celecoxib 200 mg was given."], [], [("Celecoxib 200 mg was given.", "")]),
])
def test_a_printed_line_no_row_covers_is_quoted(lines, meds, quoted):
    assert _found(lines, meds) == ([], quoted)


@pytest.mark.parametrize(("printed", "read"), [
    (("Insulin glargine 20 units at bedtime", "Insulin lispro 20 units at bedtime"), _med("Insulin glargine 20 units", "at bedtime")),
    (("Calcium carbonate 500 mg daily", "Magnesium carbonate 500 mg daily"), _med("Calcium carbonate 500 mg", "daily")),
    (("Folic acid 5 mg daily", "Ascorbic acid 5 mg daily"), _med("Folic acid 5 mg", "daily")),
    (("Vitamin D 1000 IU daily", "Vitamin B12 1000 IU daily"), _med("Vitamin D 1000 IU", "daily")),
])
def test_a_medicine_that_shares_a_word_with_one_that_was_read_is_quoted(printed, read):
    assert _found(["Medications", *printed], [read]) == ([], [(printed[1], "")])


@pytest.mark.parametrize("printed, read, mark", [
    ("Vitamin D 1000 IU daily", _med("Vitamin C 1000 IU", "daily"), NAME),
    ("Metoprolol tartrate 50 mg daily", _med("Metoprolol succinate 50 mg", "daily"), NAME),
    ("Bupropion XL 150 mg daily", _med("Bupropion SR 150 mg", "daily"), NAME),
    ("Oxycodone 5 mg q4h prn", _med("Oxycodone 5 mg", "q12h prn"), NUMBER),
    ("Baclofen 10 mg x2 daily", _med("Baclofen 10 mg", "x3 daily"), NUMBER),
    ("Lisinopril 20 mg daily (not taking)", _med("Lisinopril 20 mg", "daily"), STATUS),
])
def test_what_stands_close_to_the_name_counts(printed, read, mark):
    assert (0, mark) in _found(["Medications", printed], [read])[0]


def test_every_so_many_hours_is_one_thing_in_figures_and_words():
    for printed, read in (("q4h", "every 4 hours"), ("every 4 hours", "q4h"), ("Q 6 hrs", "every 6 hours")):
        assert _found(["Medications", f"Oxycodone 5 mg {printed}"], [_med("Oxycodone 5 mg", read)]) == ([], [])
    assert _found(["Medications", "Bupropion hydrochloride XR 150 mg"], [_med("Bupropion HCl extended release 150 mg")]) == ([], [])
    assert _found(["Medications", "Bupropion XL 150 mg"], [_med("Bupropion 150 mg")]) == ([], [("Bupropion XL 150 mg", "xl")])


def test_medicines_on_one_line_are_each_looked_at():
    assert _found(["Medications", "Eliquis 5 mg, Zocor 5 mg"], [_med("Eliquis 5 mg")]) == ([], [("Eliquis 5 mg, Zocor 5 mg", "zocor")])
    assert _found(["Medications", "Aspirin, Eliquis, Zocor"], [_med("Aspirin")]) == ([], [("Aspirin, Eliquis, Zocor", "eliquis, zocor")])
    assert _found(["Medications", "Zinc sulfate 220 mg daily"], [_med("Zinc 220 mg", "daily")]) == ([], [("Zinc sulfate 220 mg daily", "sulfate")])
    line = "Medications: Eliquis 5 mg, Zocor 5 mg"
    assert _found([line], [_med("Eliquis 5 mg")]) == ([], [(line, "zocor")])
    assert _found(["Medications: aspirin 81 mg, metoprolol 25 mg"], [_med("aspirin 25 mg"), _med("metoprolol 81 mg")])[0] == [(0, NUMBER), (1, NUMBER)]


def test_a_laboratory_result_of_the_same_name_doesnt_cover_a_medicine():
    lines = ["Medications", "Potassium chloride 20 meq daily", "", "Labs", "Potassium 4.1 mmol/L"]
    assert _found(lines, lab_results=[{"page": 1, "analyte_raw": "Potassium", "value_raw": "4.1"}]) == ([], [("Potassium chloride 20 meq daily", "")])


def test_the_headings_of_a_table_are_no_medicine():
    for heads in (("Medication", "Sig", "Dispense", "Refill"), ("Medication", "Dose", "Prescriber")):
        assert _found(["Current Outpatient Medications", heads, ("Metformin", "500 mg")], [_med("Metformin", dose="500 mg")]) == ([], [])


def test_a_line_kept_only_as_a_note_wasnt_read_as_a_medicine_or_an_allergy():
    line = "Iodinated contrast - hives"
    assert _found(["Allergies", line], notes=[{"page": 1, "text": line}])[1] == [(line, "")]


@pytest.mark.parametrize(("lines", "read", "quoted"), [
    (["Allergies", "Penicillin - anaphylaxis", "Iodinated contrast - hives, new this admission"], [_allergy("Penicillin", "anaphylaxis")],
     [("Iodinated contrast - hives, new this admission", "")]),
    (["Allergies: penicillin, sulfa (rash), latex"], [_allergy("penicillin"), _allergy("sulfa")], [("Allergies: penicillin, sulfa (rash), latex", "rash, latex")]),
    (["Adverse reactions", "Codeine: nausea"], [_allergy("Codeine", "hives")], [("Codeine: nausea", "nausea")]),
    (["Allergies", "Penicillin - hives", "Latex - hives"], [_allergy("Penicillin", "hives")], [("Latex - hives", "")]),  # the same reaction
    (["Allergies", "Cephalexin - rash"], [_allergy("Ceftriaxone", "rash")], [("Cephalexin - rash", "")]),
    (["Allergies", "Contrast dye"], [_allergy("Hair dye")], [("Contrast dye", "")]),
    (["Allergies: No known drug allergies, latex"], [], [("Allergies: No known drug allergies, latex", "")]),
    (["She had anaphylaxis to peanuts."], [], [("She had anaphylaxis to peanuts.", "")]),
    (["He is allergic to penicillin and latex."], [_allergy("penicillin")], [("He is allergic to penicillin and latex.", "latex")]),
    (["Allergic to penicillin, codeine and shellfish."], [_allergy("codeine")], [("Allergic to penicillin, codeine and shellfish.", "penicillin, shellfish")]),
    (["Allergies", "She had a bad reaction to codeine in 2010."], [], [("She had a bad reaction to codeine in 2010.", "")]),
    (["Allergies", "Codeine should be avoided because it made him very sick."], [], [("Codeine should be avoided because it made him very sick.", "")]),
    (["He is allergic to latex and takes ramipril."], [], [("He is allergic to latex and takes ramipril.", "")]),
    (["Allergies: Penicillin - hives.", "Latex - rash."], [_allergy("Penicillin", "hives")], [("Latex - rash.", "")]),
    (["Allergic to: latex"], [], [("Allergic to: latex", "")]),
    (["He is allergic to (1) latex and (2) eggs."], [_allergy("latex")], [("He is allergic to (1) latex and (2) eggs.", "eggs")]),
    (["He is allergic to penicillin as well as latex."], [_allergy("penicillin")], [("He is allergic to penicillin as well as latex.", "latex")]),
    *[([line], [_allergy("penicillin", "hives")], [(line, left)]) for line, left in [
        ("He is allergic to penicillin (hives) and latex.", "latex"), ("He is allergic to penicillin (hives), latex (rash).", "latex"),
        ("He is allergic to penicillin, which caused hives, and latex.", "latex"), ("He is allergic to penicillin with hives and to latex with a rash.", "latex"),
        ("He is allergic to penicillin, and is also allergic to latex.", "latex"), ("He is allergic to penicillin but also to latex.", "latex"), ("He is allergic to penicillin and a contrast dye.", "a contrast dye"),
        ("He is allergic to penicillin and contrast used for CT scans.", "contrast")]],
    (["He does not smoke and is allergic to latex."], [], [("He does not smoke and is allergic to latex.", "")]),
    (["Allergies", "Latex should be avoided because it made him very sick."], [], [("Latex should be avoided because it made him very sick.", "")]),
    (["He is allergic to trimethoprim."], [], [("He is allergic to trimethoprim.", "")]),
    ([("MEDICATIONS", "", "", "ALLERGIES"), ("Lisinopril 10 mg daily", "", "", "Penicillin"), ("Aspirin 81 mg daily", "", "", "Shellfish")], [_allergy("Penicillin")], [("Shellfish", "")]),
])
def test_an_allergy_nobody_read_is_quoted(lines, read, quoted):
    meds = [_med("Lisinopril 10 mg", "daily"), _med("Aspirin 81 mg", "daily")] if len(lines[0]) == 4 else []
    assert _found(lines, meds, read) == ([], quoted)


@pytest.mark.parametrize(("lines", "read"), [
    (["Allergies", "Latex (gloves) - rash", "Sulfa (sulfonamide antibiotics) - rash"], [_allergy("Latex", "rash"), _allergy("Sulfa", "rash")]),
    (["He is allergic to penicillin, which gave him hives, and takes no antibiotics."], [_allergy("penicillin", "hives")]),
    (["Allergy: penicillin, causes hives.", "Ferritin"], [_allergy("penicillin", "hives")]),
    (["Allergies: none known.", "He has no allergies to medicines."], []),
    (["ALLERGIES (reviewed 12 May 2024)", "Codeine: nausea, childhood", "Bee stings - swelling", "Updated by Dr. Fakemore"], [_allergy("Codeine", "nausea"), _allergy("Bee stings", "swelling")]),
    (["Allergies and adverse reactions", ("Substance", "Reaction", "Severity", "Noted"), ("Penicillin", "Hives", "Moderate", "2010"),
      ("Iodinated contrast", "Shortness of breath", "Severe", "2024"), ("Eggs", "", "")],
     [_allergy("Penicillin", "Hives", "Moderate"), _allergy("Iodinated contrast", "Shortness of breath", "Severe"), _allergy("Eggs")]),
])
def test_allergies_read_in_full_are_not_quoted(lines, read):
    assert _found(lines, (), read) == ([], [])


@pytest.mark.parametrize(("line", "read", "reaction"), [
    ("He is allergic to penicillin, severe rash in 2010.", "penicillin", "rash"), ("He is allergic to codeine, stomach upset.", "codeine", "stomach upset"),
    ("He is allergic to penicillin and we avoided it.", "penicillin", None), ("He is allergic to penicillin and avoids it.", "penicillin", None),
    ("He is allergic to penicillin, confirmed on testing.", "penicillin", None), ("He is allergic to penicillin and lives alone.", "penicillin", None),
    ("He is allergic to latex (gloves) and otherwise well.", "latex", None), ("He reports an allergy to penicillin and asthma.", "penicillin", None),
    ("He is allergic to penicillin, with hives as a child.", "penicillin", "hives"), ("She is allergic to pollen and uses a nasal spray in spring.", "pollen", None),
    ("He is allergic to bee stings and carries an EpiPen.", "bee stings", None), ("Because he is allergic to pollen, surgery was delayed.", "pollen", None),
    ("He is allergic to the following: latex.", "latex", None), ("Please tell us if you have any reaction to a medicine we give you.", "latex", None),
])
def test_what_a_letter_says_beside_an_allergy_is_no_other_allergy(line, read, reaction):
    assert _found([line], (), [_allergy(read, reaction)]) == ([], [])


def test_an_allergy_and_a_medicine_in_one_sentence_are_both_asked_for():
    line = "He is allergic to latex and takes ramipril 5 mg."
    assert _found([line], [_med("ramipril 5 mg")]) == ([], [(line, "")])
    assert _found([line], [_med("ramipril 50 mg")], [_allergy("latex")]) == ([(0, NUMBER)], [])


def test_a_laboratorys_report_is_asked_only_for_what_stands_under_a_heading():
    lines = ["Glucose 91 mg/dL", "Biotin 5 mg a day may disturb this test."]
    assert _found(lines, headings_only=True) == ([], [])
    assert _found([*lines, "", "Medications", "Metformin 500 mg twice daily"], headings_only=True)[1] == [("Metformin 500 mg twice daily", "")]


# ---- started, stopped, continued ---------------------------------------------------------------


@pytest.mark.parametrize(("line", "med"), [
    ("Amantadine 100 mg stopped, because of swollen ankles", _med("Amantadine 100 mg", "stopped, because of swollen ankles", "started")),
    ("Amantadine 100 mg stopped", _med("Amantadine 100 mg")),
    ("Amantadine 100 mg started today", _med("Amantadine 100 mg", None, "stopped")),
    ("Continue amantadine 100 mg", _med("Amantadine 100 mg", None, "started")),
    ("We increased amantadine from 50 mg to 100 mg", _med("Amantadine 100 mg", "reduced from 50 mg")),
])
def test_a_status_that_isnt_the_word_printed_marks_the_row(line, med):
    assert _found([line], [med]) == ([(0, STATUS)], [])


def test_the_heading_over_a_medicine_says_its_status():
    lines = ["NEW", "Apixaban 5 mg twice a day", "STOPPED", "Warfarin"]
    assert _found(lines, [_med("Apixaban 5 mg", "twice a day", "stopped"), _med("Warfarin")]) == ([(0, STATUS), (1, STATUS)], [])


# ---- pages with nothing to compare with, scans and what is masked ---------------------------------


def test_a_page_with_no_text_is_said_once_and_marks_no_row():
    ex = {"med_mentions": [_med("Aspirin 81 mg"), _med("Warfarin"), _med("Digoxin")], "allergies": [_allergy("Latex")]}
    for words, more in (({1: []}, {}), (_page("Asprn 8l"), {"scans": {1}, "hardly_read": {1}}), (_page("zzxq vvw", "kkj wwq"), {"scans": {1}})):
        found = medicine_lines.check_pages(ex, words, **more)
        assert (found.checks, found.lines, found.unchecked) == ([], [], [1])


def test_a_scan_forgives_a_letter_in_a_name_but_not_a_number():
    lines = ["Medications", "Lisinoprll 10 mg daily", "Metformin 500 mg twice daily"]
    meds = [_med("Lisinopril 10 mg", "daily"), _med("Metformin 500 mg", "twice daily")]
    assert _found(lines, meds, scans={1}) == ([], [])
    assert _found(lines, meds) != ([], [])
    assert _found(lines, [_med("Lisinopril 40 mg", "daily"), meds[1]], scans={1}) == ([(0, NUMBER)], [])


def test_a_scan_forgives_a_letter_in_a_salt_but_not_another_salt():
    assert _found(["Metoprolol succlnate 50 mg"], [_med("Metoprolol succinate 50 mg")], scans={1}) == ([], [])
    assert _found(["Metoprolol tartrate 50 mg"], [_med("Metoprolol succinate 50 mg")], scans={1})[0] == [(0, NAME)]


@pytest.mark.parametrize(("printed", "read"), [("Prednisolone 5 mg", "Prednisone 5 mg"), ("Cefuroxime 250 mg", "Cefotaxime 250 mg"), ("Hydroxyzine 25 mg", "Hydralazine 25 mg")])
def test_a_scan_doesnt_take_one_medicine_for_another_with_a_like_name(printed, read):
    others = ["Lisinopril 10 mg", "Metformin 500 mg", "Atorvastatin 20 mg"]
    found = _found(["Medications", printed, *others], [_med(read), *map(_med, others)], scans={1})
    assert found == ([(0, NAME)], [(printed, "")])


def test_a_bare_insulin_doesnt_cover_a_named_one():
    lines = ["Medications", "Insulin glargine 20 units", "Insulin lispro 20 units"]
    assert _found(lines, [_med("Insulin 20 units")])[1] == [("Insulin glargine 20 units", ""), ("Insulin lispro 20 units", "")]


def test_a_line_with_a_listed_text_is_not_quoted():
    scrub = Scrubber(["Quillon Testperson"])
    found = medicine_lines.check_pages({}, _page("Allergies", "Latex, says Quillon Testperson"), scrub=scrub)
    assert found.lines == [{"page": 1, "about": ALLERGY}]
    text = medicine_lines.check_text({}, ["Allergies", "", "- Latex, says Quillon Testperson"], scrub=scrub)
    assert text.lines == [{"page": None, "at_line": 3, "about": ALLERGY}]


def test_a_text_document_is_set_beside_its_lines():
    lines = ["# Visit", "", "## Medications", "", "| Medicine | Dose |", "|---|---|", "| Sertraline | 50 mg |", "| Lorazepam | 0.5 mg |", "", "**Allergies:** latex"]
    row = {"line": 7, "name_raw": "Sertraline", "dose_raw": "500 mg", "context": "med_list"}
    found = medicine_lines.check_text({"med_mentions": [row]}, lines)
    assert [(c.index, c.kind, c.line) for c in found.checks] == [(0, NUMBER, 7)]
    assert [(u["at_line"], u["about"], u["line"]) for u in found.lines] == [(8, MEDICINE, "Lorazepam 0.5 mg"), (10, ALLERGY, "Allergies: latex")]


# ---- from the PDF to the page -------------------------------------------------------------------

PRINTED = ["Example Clinic", "Date: 2025-03-14", "", "Medications", "Carbidopa/levodopa 25/100 mg twice daily", "Aspirin 81 mg daily", "", "Allergies", "Iodinated contrast - hives"]
READ = [_med("Carbidopa/levodopa 25/250 mg", "twice daily"), _med("Aspirin 81 mg", "daily")]


class Paper:
    def __init__(self, fx):
        self.fx, self.root = fx, fx.data_root
        self.path = fx.files["letterhead"].parent / "medicines.pdf"

    def read(self, printed=PRINTED, meds=READ, allergies=(), doc_type="visit_note", scan=False, **run):
        with pymupdf.open() as doc:
            page = doc.new_page(width=612, height=792)
            for y, line in enumerate(printed):
                page.insert_text((40, 60 + 22 * y), line, fontsize=10)
            if scan:
                picture = page.get_pixmap(dpi=100).tobytes("png")
                doc.delete_page(0)
                doc.new_page(width=612, height=792).insert_image(pymupdf.Rect(0, 0, 612, 792), stream=picture)
            doc.save(self.path)
        inventory.write(self.fx.cfg, inventory.scan(self.fx.cfg).inventory)
        sha = sha256_file(self.path)
        self.doc = sha[:16]
        reply = {"doc_type": doc_type, "doc_date": "2025-03-14", "med_mentions": list(meds), "allergies": list(allergies)}
        self.rep = extract.run_extract(self.fx.cfg, FakeTranscriber({sha: reply}), [self.doc], **run)
        assert self.rep.staged == 1, self.rep.problems
        return self.staged()

    def staged(self):
        return json.loads(review.staging_path(self.root, "pa", self.doc).read_text(encoding="utf-8"))

    def client(self):
        return TestClient(create_app(ServeState(ctx=self.fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)

    def shown(self):
        return " ".join(html.unescape(self.client().get(f"/review/pa/{self.doc}").text).split())

    def verify(self):
        m = review.screen(self.root, "pa", self.doc, cfg=self.fx.cfg)
        form = {"drawn_from": m["drawn_from"], "authored_by": "provider", "action": "verify"} | {f: m["doc"][f] for f in review.DOC_FIELDS}
        for group in m["others"]:
            form |= {f"{group['prefix']}-{r['i']}-{f}": v for r in group["rows"] for f, v in r["values"].items()}
        return self.client().post(f"/review/pa/{self.doc}", data=form, headers={"origin": ORIGIN})


@pytest.fixture
def paper(fx):
    return Paper(fx)


def test_review_marks_the_row_with_its_crop_and_quotes_the_missed_allergy(paper):
    staged = paper.read()
    assert [(c["table"], c["index"], c["kind"]) for c in staged["checks"] if c["kind"] in medicine_lines.KINDS] == [("med_mentions", 0, NUMBER)]
    assert staged["unread_medicines"] == [{"page": 1, "about": "allergy", "line": "Iodinated contrast - hives", "missing": ""}] and "unread_lines" not in staged
    said = "\n".join(extract.summary(paper.rep))
    assert "1 printed line(s) about a medicine or an allergy weren't read in full." in said and "contrast" not in said
    page = paper.shown()
    assert "Check this against the paper: a number, a strength or a time read here isn't printed beside this medicine" in page
    assert re.search(r'<img src="/review/pa/[0-9a-f]+/crop/med_mentions/0\.png"', page) and "crop/med_mentions/1.png" not in page
    assert "Medicines and allergies that may have been missed" in page
    assert '<span class="muted">Page 1, allergy</span> <q>Iodinated contrast - hives</q> <span class="muted">Not read: the whole line</span>' in page
    assert 'id="unchecked-medicines"' not in page and 'id="unread-lines"' not in page


def test_the_marks_change_nothing_and_dont_block_verify(paper):
    paper.read()
    assert paper.verify().status_code == 303
    rec = json.loads(review.verified_path(paper.root, "pa", paper.doc).read_text(encoding="utf-8"))
    assert [m["name_raw"] for m in rec["med_mentions"]] == [m["name_raw"] for m in READ] and not rec.get("allergies")
    assert paper.staged()["unread_medicines"] == [{"page": 1, "about": "allergy"}]  # that one was missing, without its text
    assert "contrast" not in json.dumps(rec)
    review.reopen(paper.root, "pa", paper.doc, "desktop")
    assert 'id="unread-medicines"' not in paper.shown()  # the person who verified it had seen it


def test_reading_it_again_in_full_clears_the_marks(paper):
    paper.read()
    staged = paper.read(meds=[_med("Carbidopa/levodopa 25/100 mg", "twice daily"), READ[1]], allergies=[_allergy("Iodinated contrast", "hives")])
    assert "unread_medicines" not in staged and not [c for c in staged["checks"] if c["kind"] in medicine_lines.KINDS]


def test_a_scan_with_no_words_says_once_that_nothing_could_be_compared(paper):
    staged = paper.read(scan=True)
    assert staged["unchecked_medicine_pages"] == [1] and "unread_medicines" not in staged
    assert not [c for c in staged["checks"] if c["kind"] in medicine_lines.KINDS]
    page = paper.shown()
    assert page.count("double-check") == 1
    assert "The app couldn't read enough text on page 1 to double-check the medicines and allergies there. Check them against the paper." in page


def test_a_text_listed_later_takes_the_line_off_the_page(paper):
    paper.read(printed=[*PRINTED, "Latex, says Zorblatt-Quimby"])
    assert "Zorblatt" in json.dumps(paper.staged()["unread_medicines"])
    review.mask_and_rescrub(paper.root, "pa", "Zorblatt-Quimby", "names", "desktop")
    assert paper.staged()["unread_medicines"] == [{"page": 1, "about": "allergy", "line": "Iodinated contrast - hives", "missing": ""}, {"page": 1, "about": "allergy"}]
    page = paper.shown()
    assert "Zorblatt" not in page and "A line with a name or an ID in it, so it isn't shown here. Look at the page." in page


def test_a_document_read_before_this_has_no_marks_and_still_opens(paper):
    paper.read()
    path = review.staging_path(paper.root, "pa", paper.doc)
    staged = {k: v for k, v in paper.staged().items() if k not in ("unread_medicines", "unchecked_medicine_pages")}
    path.write_text(json.dumps(staged | {"checks": []}), encoding="utf-8")
    page = paper.shown()
    assert 'id="unread-medicines"' not in page and 'id="unchecked-medicines"' not in page
