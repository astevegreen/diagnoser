"""Medicines and allergies set beside the page they were read from (medicine_lines.py): what is marked, what is quoted as not
read, how rarely wrongly, and what Review and auto-read do with it. Invented papers."""

from __future__ import annotations

import html
import json
import re

import pytest
from starlette.testclient import TestClient

from diagnoser import (
    extract, inventory, medicine_lines, rebuild, review_files, review_mask, review_save, review_screen, review_words,
    trust,
)
from diagnoser.inventory import sha256_file
from diagnoser.medicine_lines import ALLERGY, MEDICINE, NAME, NO_NEAR, NUMBER, STATUS
from diagnoser.ocr import Word
from diagnoser.pdflib import pymupdf
from diagnoser.scrub import Scrubber
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from diagnoser.transcribe import FakeTranscriber

PORT = 8777
ORIGIN = f"http://127.0.0.1:{PORT}"
COLUMNS = (40, 200, 290, 400, 520)


def _page(*lines) -> dict[int, list[Word]]:
    """One page: a line is its text, or the texts of its columns. An empty one is a gap."""
    out = []
    for y, line in enumerate(lines):
        for x, cell in zip(COLUMNS, [line] if isinstance(line, str) else line, strict=False):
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
    (["He is allergic to penicillin, which gave him hives, and takes other antibiotics."], [_allergy("penicillin", "hives")]),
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


def test_a_medicine_changed_for_another_is_stopped_and_the_other_started():
    line = "Change omeprazole 20 mg to pantoprazole 40 mg once daily."
    stopped, started = _med("omeprazole 20 mg", None, "stopped"), _med("pantoprazole 40 mg", "once daily", "started")
    assert _found([line], [stopped, started]) == ([], [])
    assert _found([line], [stopped | {"context": "started"}, started | {"context": "stopped"}]) == ([(0, STATUS), (1, STATUS)], [])


# ---- columns of times ----------------------------------------------------------------------------

TIMES = [("Medication", "Morning", "Noon", "Evening"), ("Metformin 500 mg", "1", "", "1"), ("Atorvastatin 20 mg", "", "", "1")]
AT_NIGHT = _med("Atorvastatin 20 mg", "1 in the evening")


@pytest.mark.parametrize(("lines", "meds"), [
    (TIMES, [_med("Metformin 500 mg", "1 in the morning, 1 in the evening"), AT_NIGHT]),
    (TIMES, [_med("Metformin 500 mg", "1-0-1"), AT_NIGHT]),
    ([("Medikament", "Morgens", "Mittags", "Abends"), ("Metformin 500 mg", "1", "0", "1")], [_med("Metformin 500 mg", "morgens 1, abends 1")]),
    ([("Medicine", "8:00", "12:00", "6:00 PM"), ("Levodopa 100 mg", "1", "1", "2")], [_med("Levodopa 100 mg", "1 at 8 am, 1 at 12:00, 2 at 6 pm")]),
    ([("Medicine", "AM", "PM"), ("Metformin 500 mg", "x", "x")], [_med("Metformin 500 mg", "morning and evening")]),
    ([("Medicine", "Morning", "Evening"), ("Metformin 500 mg", "1 tab", "1 tab")], [_med("Metformin 500 mg", "1 tab twice daily")]),
    ([("Insulin", "Breakfast", "Lunch", "Dinner"), ("Humalog", "4 units", "6 units", "8 units")], [_med("Humalog", "4 units before breakfast, 6 units before lunch, 8 units before dinner")]),
    (["Levodopa 25/100 mg", "7:00 11:00 15:00", "Ramipril 5 mg daily"], [_med("Levodopa 25/100 mg", "7:00, 11:00, 15:00"), _med("Ramipril 5 mg", "daily")]),  # no table
])
def test_the_headings_of_columns_of_times_count_as_printed_beside_each_row(lines, meds):
    assert _found(lines, meds) == ([], [])


def test_a_time_alone_on_a_line_goes_with_the_medicines_under_it():
    lines = ["Morning", ("Ramipril 5 mg", "1 tablet"), ("Aspirin 81 mg", "1 tablet"), "Evening", ("Simvastatin 20 mg", "1 tablet")]
    meds = [_med("Ramipril 5 mg", "1 tablet in the morning"), _med("Aspirin 81 mg", "1 tablet, morning"), _med("Simvastatin 20 mg", "1 tablet in the evening")]
    assert _found(lines, meds) == ([], [])
    assert _found(lines, [meds[0], _med("Aspirin 81 mg", "1 tablet, evening"), meds[2]])[0] == [(1, NUMBER)]
    assert _found([*lines, "", "Metformin 500 mg twice daily"], [*meds, _med("Metformin 500 mg", "twice daily")]) == ([], [])
    assert _found(["Ramipril 5 mg", "Evening", "Aspirin 81 mg"], [_med("Ramipril 5 mg", "in the evening"), _med("Aspirin 81 mg")]) == ([], [])


def test_a_wrong_or_missing_time_in_a_column_is_said():
    assert _found(TIMES, [_med("Metformin 500 mg", "1 in the morning, 1 at noon"), AT_NIGHT])[0] == [(0, NUMBER)]
    assert _found(TIMES, [_med("Metformin 500 mg", "1 in the morning"), AT_NIGHT]) == ([], [("Metformin 500 mg 1 1", "Evening")])
    text = ["| Medication | Morning | Noon | Evening |", "|---|---|---|---|", "| Metformin 500 mg | 1 | 0 | 1 |"]
    said = lambda sig: [c.kind for c in medicine_lines.check_text({"med_mentions": [_med("Metformin 500 mg", sig)]}, text).checks]  # noqa: E731
    assert (said("morning and evening"), said("morning and noon")) == ([], [NUMBER])


# ---- two medicines on a line ------------------------------------------------------------------------

WEEKLY, DAILY = _med("Methotrexate 15 mg", "weekly"), _med("folic acid 5 mg", "daily")


@pytest.mark.parametrize("lines", [
    ["Methotrexate 15 mg weekly, folic acid 5 mg daily"], ["Methotrexate 15 mg weekly and folic acid 5 mg daily"], ["Methotrexate 15 mg weekly / folic acid 5 mg daily"],
    ["He takes methotrexate 15 mg weekly and folic acid 5 mg daily."], ["He takes 15 mg of methotrexate weekly and 5 mg of folic acid daily."],
    ["Weekly: methotrexate 15 mg. Daily: folic acid 5 mg."], [("Methotrexate 15 mg weekly", "", "Folic acid 5 mg daily")],
    [("Methotrexate 15 mg", "", "Folic acid 5 mg"), ("take weekly", "", "take daily")],
])
def test_how_often_belongs_to_the_medicine_it_is_printed_with(lines):
    assert _found(lines, [WEEKLY, DAILY]) == ([], [])
    marked = _found(lines, [WEEKLY | {"sig_raw": "daily"}, DAILY | {"sig_raw": "weekly"}])[0]
    assert marked == [(0, NUMBER), (1, NUMBER)]


def test_a_count_and_a_time_belong_to_their_medicine_too():
    line = "Methotrexate 2.5 mg 6 tablets weekly, folic acid 5 mg 1 tablet daily"
    assert _found([line], [_med("Methotrexate 2.5 mg", "6 tablets weekly"), _med("folic acid 5 mg", "1 tablet daily")]) == ([], [])
    assert (0, NUMBER) in _found([line], [_med("Methotrexate 2.5 mg", "1 tablet weekly"), _med("folic acid 5 mg", "6 tablets daily")])[0]
    line = "Fentanyl patch 25 mcg every 3 days, ramipril 5 mg daily"
    assert _found([line], [_med("Fentanyl patch 25 mcg", "every 3 days"), _med("ramipril 5 mg", "daily")]) == ([], [])
    assert _found([line], [_med("Fentanyl patch 25 mcg", "daily"), _med("ramipril 5 mg", "every 3 days")])[0] == [(0, NUMBER), (1, NUMBER)]


@pytest.mark.parametrize(("line", "meds"), [
    ("Metformin 500 mg and gliclazide 80 mg, both twice daily.", [_med("Metformin 500 mg", "twice daily"), _med("gliclazide 80 mg", "twice daily")]),
    ("Aspirin 81 mg, clopidogrel 75 mg and atorvastatin 40 mg once daily.", [_med("Aspirin 81 mg", "once daily"), _med("clopidogrel 75 mg", "once daily"), _med("atorvastatin 40 mg", "once daily")]),
    ("In the morning: ramipril 5 mg, bisoprolol 2.5 mg.", [_med("ramipril 5 mg", "in the morning"), _med("bisoprolol 2.5 mg", "in the morning")]),
])
def test_what_is_said_of_all_the_medicines_on_a_line_goes_with_each(line, meds):
    assert _found([line], meds) == ([], [])


@pytest.mark.parametrize("line", ["Ramipril 5 mg and Norvasc 5 mg daily", "Ramipril 5 mg / Norvasc 5 mg daily", "Ramipril 5 mg + Norvasc 5 mg daily", "Norvasc 5 mg and Ramipril 5 mg daily"])
def test_a_second_medicine_on_the_line_is_named_as_missing(line):
    for lines in ([line], ["Medications", line]):
        assert _found(lines, [_med("Ramipril 5 mg", "daily")]) == ([], [(line, "norvasc")])
    assert _found([("Ramipril 5 mg", "", "Norvasc 5 mg")], [_med("Ramipril 5 mg")]) == ([], [("Norvasc 5 mg", "")])


# ---- amounts, times and their short forms --------------------------------------------------------------


@pytest.mark.parametrize(("printed", "read", "marked"), [
    *((printed, read, marked) for printed in ("1 and 1/2", "1 & 1/2", "1-1/2", "one and one-half", "one and 1/2") for read, marked in (("1/2", True), ("1", True), ("1.5", False), ("1½", False), (printed, False))),
    ("1.5", "1 and 1/2", False), ("1/2", "1 and 1/2", True), ("one-half", "1/2", False), ("one-half", "1 1/2", True),
    ("one 1/2", "1/2", False), ("1½", "½", True), ("½", "1½", True), ("2 1/2", "1/2", True), ("1 1/2", "1/2", True), ("1½", "1.5", False), ("1.5", "1 1/2", False), ("1½", "one and a half", False), ("one and a half", "1.5", False),
])
def test_a_half_is_read_with_the_number_before_it(printed, read, marked):
    assert _found([f"Metoprolol 50 mg {printed} tablets daily"], [_med("Metoprolol 50 mg", f"{read} tablets daily")])[0] == ([(0, NUMBER)] if marked else [])


@pytest.mark.parametrize(("line", "med"), [
    ("Metformin 500 mg 1 tab AM and 1 tab PM", _med("Metformin 500 mg", "1 tab in the morning and 1 tab in the evening")),
    ("Metformin 500 mg OD", _med("Metformin 500 mg", "once daily")), ("Atorvastatin 40 mg ON", _med("Atorvastatin 40 mg", "at night")),
    ("Atorvastatin 40 mg at night", _med("Atorvastatin 40 mg", "ON")), ("Latanoprost one drop OD at night", _med("Latanoprost", "one drop right eye at night")),
    ("lisinopril (PRINIVIL,ZESTRIL) 10 MG tablet", _med("lisinopril 10 mg tablet")), ("Clonidine 0.1 mg daily if BP over 140/90", _med("Clonidine 0.1 mg", "daily")),
    ("Metformin 500 mg 2 daily", _med("Metformin 500 mg", "two tablets daily")), ("Warfarin 5 mg every Monday", _med("Warfarin 5 mg", "on Mondays")),
    ("Dulaglutide 0.75 mg weekly", _med("Dulaglutide 0.75 mg", "every 7 days")),
])
def test_short_forms_and_brands_in_brackets_are_no_mark(line, med):
    assert _found(["Medications", line], [med]) == ([], [])


@pytest.mark.parametrize(("line", "med"), [
    ("Metformin 500 mg 2 daily", _med("Metformin 500 mg", "1 daily")), ("Metformin 500 mg 1 tab AM", _med("Metformin 500 mg", "1 tab in the evening")),
    ("Methotrexate 15 mg on Mondays", _med("Methotrexate 15 mg", "on Fridays")), ("Eliquis 5 mg 1 tablet daily. Refills: 2", _med("Eliquis 5 mg", "2 tablets daily")),
])
def test_a_wrong_weekday_count_or_half_of_the_day_is_marked(line, med):
    assert _found(["Medications", line], [med])[0] == [(0, NUMBER)]


@pytest.mark.parametrize("line", ["Ramipril 5 mg daily with Norvasc 5 mg daily", "Ramipril 5 mg daily plus Norvasc 5 mg daily", "Ramipril 5 mg daily - Norvasc 5 mg daily", "He takes Ramipril 5 mg daily, together with Norvasc 5 mg daily."])
def test_a_medicine_after_with_plus_or_a_dash_is_named_as_missing(line):
    for lines in ([line], ["Medications", line]):
        assert _found(lines, [_med("Ramipril 5 mg", "daily")]) == ([], [(line, "norvasc")])
        assert _found(lines, [_med("Ramipril 5 mg", "daily"), _med("Norvasc 5 mg", "daily")]) == ([], [])


@pytest.mark.parametrize(("line", "med"), [
    ("Aspirin 81 mg daily, stop smoking", _med("Aspirin 81 mg", "daily")), ("Aspirin 81 mg daily. Stop drinking alcohol.", _med("Aspirin 81 mg", "daily")),
    ("Metoprolol was stopped in 2020 and restarted at 25 mg daily", _med("Metoprolol", "25 mg daily")), ("Metformin 500 mg twice daily (hold if vomiting)", _med("Metformin 500 mg", "twice daily")),
])
def test_a_stop_of_something_else_or_taken_back_is_no_stop(line, med):
    assert _found([line], [med]) == ([], [])


def test_a_stop_stands_when_another_medicine_was_restarted():
    line = "Metoprolol was stopped and restarted Zorbax 25 mg"
    assert _found([line], [_med("Metoprolol", None, "stopped")])[0] == []
    assert "the word that it was stopped" in _found([line], [_med("Metoprolol")])[1][0][1]


# ---- directions over their medicines ---------------------------------------------------------------------

LABELS = [("Take 1 tablet by mouth twice daily", "METFORMIN 500 MG TAB"), ("Take 2 tablets at bedtime", "SIMVASTATIN 20 MG TAB"), ("Take one tablet every morning", "LISINOPRIL 10 MG TAB")]


def _seen(lines, meds, **how):
    found = medicine_lines.check_pages({"med_mentions": meds, "allergies": []}, _page(*lines), **how)
    return [(c.index, c.kind) for c in found.checks], [u["line"] for u in found.lines], found.unchecked


@pytest.mark.parametrize("n", [1, 2, 3])
def test_a_direction_goes_with_the_medicine_printed_under_it(n):
    those = LABELS[:n]
    meds = [_med(name.removesuffix(" TAB"), how) for how, name in those]
    for lines in ([x for pair in those for x in pair], ["Medications", *(x for pair in those for x in pair)], ["EXAMPLE PHARMACY", "", *(x for how, name in those for x in (how + ".", name, "Qty: 60  Refills: 2", ""))]):
        assert _seen(lines, meds) == ([], [], []), lines
    lines = [x for pair in those for x in pair]
    if n > 1:  # each read one line off
        shifted = [_med(name.removesuffix(" TAB"), how) for (_h, name), how in zip(those, [*(h for h, _n in those[1:]), None], strict=False)]
        assert _seen(lines, shifted) == ([], [], [1])  # it fits as well as a list with its directions under the names


def test_a_direction_under_its_medicine_still_goes_with_it():
    meds = [_med(name.removesuffix(" TAB"), how) for how, name in LABELS]
    for sign in ("", "1. ", "\u2022 "):
        assert _seen([x for how, name in LABELS for x in (sign + name, how)], meds) == ([], [], [])


def test_when_nobody_can_tell_whose_a_direction_is_the_page_counts_as_not_checked():
    lines = [x for pair in LABELS[:2] for x in pair] + [LABELS[2][0]]  # it may go on from the page before, or to the next
    for sigs in ((LABELS[0][0], LABELS[1][0]), (LABELS[1][0], LABELS[2][0])):
        meds = [_med("METFORMIN 500 MG", sigs[0]), _med("SIMVASTATIN 20 MG", sigs[1])]
        assert _seen(lines, meds) == ([], [], [1])
        text = medicine_lines.check_text({"med_mentions": meds}, lines)
        assert text.unchecked == [0] and not text.checks and not text.lines
    said = "He takes metformin and lisinopril, twice daily and once daily respectively."
    assert _seen([said], [_med("metformin", "once daily"), _med("lisinopril", "twice daily")]) == ([], [], [1])


def test_a_direction_at_the_top_of_a_page_may_be_the_page_befores():  # so neither page is compared
    first, second = _page("SIMVASTATIN 20 MG TAB", LABELS[1][0], "METFORMIN 500 MG TAB"), _page(LABELS[0][0], "LISINOPRIL 10 MG TAB")
    meds = [_med("SIMVASTATIN 20 MG", LABELS[1][0]), _med("METFORMIN 500 MG", LABELS[0][0]), _med("LISINOPRIL 10 MG") | {"page": 2}]
    assert medicine_lines.check_pages({"med_mentions": meds}, {1: first[1], 2: second[1]}).unchecked == [1, 2]


# ---- a laboratory's report -----------------------------------------------------------------------------


def _result(analyte, value, unit=None):
    return {"page": 1, "analyte": analyte, "value": value, "unit": unit}


IGE = [("Peanut IgE", "<0.10", "kU/L", "Class 0"), ("Egg white IgE", "< 0.10", "kU/L", "Class 0"), ("Cat dander IgE", "0.35", "kU/L", "Class 1")]
GLUCOSE = [("Glucose", "95", "mg/dL"), ("Potassium", "4.1", "mmol/L")]


@pytest.mark.parametrize(("lines", "rows"), [
    *(([head, *IGE], IGE) for head in ("Allergens", "Food Allergens", "ALLERGY", "Allergens, food", ("Allergen", "Result", "Class"), ("Allergen", "Result", "Units", "Class"), ("Allergen", "kU/L", "Class"))),
    *(([head, ("Digoxin", "1.2", "ng/mL"), ("Vancomycin", "15", "mcg/mL")], [("Digoxin", "1.2", "ng/mL"), ("Vancomycin", "15", "mcg/mL")]) for head in ("DRUGS", "Therapeutic Drugs", "Medications")),
    (["Prescription Drugs", ("Oxycodone", "Negative", "<50 ng/mL")], [("Oxycodone", "Negative", None)]),
    *(([said, *between, *GLUCOSE], GLUCOSE) for said in ("Current medications: none", "Medications: None given", "Medications: Not provided", "Medications: Not given") for between in ((), ("", ("Test", "Result", "Units")))),
    (["Medications", "Not stated", "", *GLUCOSE], GLUCOSE),
])
def test_the_results_of_a_report_are_no_medicines_or_allergies(lines, rows):
    how = {"headings_only": True, "doc_type": "lab_report"}
    assert _found(lines, lab_results=[_result(*r[:3]) for r in rows], **how) == ([], [])


def test_not_taking_over_a_list_is_no_empty_list():
    assert ["Zorbax" in line for line, _missing in _found(["Medications", "Aspirin", "Not taking", "Zorbax"], [_med("Aspirin")])[1]] == [True]


def test_a_medicine_or_an_allergy_on_a_report_is_still_quoted():
    how = {"headings_only": True, "doc_type": "lab_report", "lab_results": [_result("Potassium", "4.1", "mmol/L"), _result("Digoxin", "1.2", "ng/mL")]}
    assert _found(["Medications", "Digoxin 0.125 mg daily", "", ("Digoxin", "1.2", "ng/mL")], **how) == ([], [("Digoxin 0.125 mg daily", "")])
    assert _found(["Medications", "Potassium 4.1, takes warfarin"], **how)[1] and _found(["Allergies: latex", ("Potassium", "4.1", "mmol/L")], **how)[1] == [("Allergies: latex", "")]


def test_a_fault_on_a_report_leaves_every_page_unchecked():
    assert medicine_lines.failed({"doc_type": "lab_report"}, {1: [], 2: []}).unchecked == [1, 2]
    assert medicine_lines.failed({"doc_type": "imaging_report"}, {1: [], 2: []}).unchecked == []


def test_lists_beside_problems_are_read_on_their_own():
    lines = [("Medications", "", "", "Problems"), ("Lisinopril 10 mg daily", "", "", "Hypertension"), ("Aspirin 81 mg daily", "", "", "Gout")]
    meds = [_med("Lisinopril 10 mg", "daily"), _med("Aspirin 81 mg", "daily")]
    assert _found(lines, meds) == ([], [])
    assert _found(lines, meds[:1]) == ([], [("Aspirin 81 mg daily", "")])


# ---- allergies said in a sentence, and denied --------------------------------------------------------------


@pytest.mark.parametrize("substance", ["latex", "sulfa", "contrast dye", "peanut", "PCN"])
def test_an_allergy_to_anything_is_seen_in_a_sentence(substance):
    for line in (f"She has a {substance} allergy.", f"She had a bad reaction to {substance}.", f"History of {substance} allergy."):
        assert _found([line]) == ([], [(line, substance.lower())])
        assert _found([line], allergies=[_allergy(substance)]) == ([], [])
    for line in (f"She has no {substance} allergy.", f"No reaction to {substance}.", f"Her mother has a {substance} allergy.", f"Do you have a {substance} allergy? No"):
        assert _found([line]) == ([], [])


@pytest.mark.parametrize("line", [
    "Seen in the allergy clinic.", "He had a good reaction to physiotherapy.", "Pupils: normal reaction to light.", "Seasonal allergies.", "No known drug allergies.", "Allergies were reviewed.",
    "He takes a tablet for his allergies.", "Mild reaction to the vaccine, sore arm for a day.", "Are you allergic to latex? No",
])
def test_a_sentence_that_names_no_allergy_is_not_quoted(line):
    assert _found([line]) == ([], [])


DENIALS = [
    "He is not allergic to penicillin.", "Patient denies allergy to penicillin.", "No allergy to penicillin.", "No known penicillin allergy.", "Penicillin allergy: no",
    "Are you allergic to penicillin? No", "No reaction to penicillin.", "No history of penicillin allergy.", "No evidence of penicillin allergy.",
    "There is no record of a penicillin allergy.", "She isn't allergic to penicillin.", "She doesn\u2019t have a penicillin allergy.", "He hasn't had a reaction to penicillin.", "Not penicillin allergic.",
    "Not known to be allergic to penicillin.", "Penicillin: No known allergy", "Penicillin - not allergic", "Penicillin allergy ruled out.", "Penicillin allergy has been excluded.",
    "Allergy to penicillin was ruled out.", "Tested negative for penicillin allergy.", "She has no penicillin allergy.", "Denies penicillin allergy.",
    "Allergic to penicillin  No",
]


@pytest.mark.parametrize("line", DENIALS)
def test_a_plain_denial_of_one_allergy_gives_the_neutral_mark_when_read_and_no_quote_when_not(line):
    for lines in ([line], ["Allergies", line]):
        assert _found(lines, allergies=[_allergy("penicillin")]) == ([(0, NO_NEAR)], []), lines
        assert _found(lines) == ([], []), lines
    assert _found([line], [_med("penicillin", None, "allergy")])[0] == [(0, NO_NEAR)]


def test_an_answer_on_a_form_is_about_its_own_question():
    for line in ("Are you allergic to latex? No", "Latex allergy: No"):
        for stated in ("She has a peanut allergy", "Peanut allergy: yes"):
            assert _found([line, stated], allergies=[_allergy("peanut"), _allergy("latex")]) == ([(1, NO_NEAR)], [])
            assert _found([line, stated]) == ([], [(stated, "peanut")])
    assert _found(["Latex allergy: Yes"]) == ([], [("Latex allergy: Yes", "latex")])


def test_a_denial_of_every_allergy_is_not_quoted():
    for line in ("You told us you aren't allergic to any medicines.", "He isn't known to have any allergies to medicines.", "No history of drug allergy."):
        assert _found([line]) == ([], [])


def test_a_medicine_named_beside_a_denied_allergy_is_still_quoted():
    assert _found(["No penicillin allergy, takes ramipril."]) == ([], [("No penicillin allergy, takes ramipril.", "penicillin")])
    assert _found(["Denies penicillin allergy. Ramipril 5 mg daily."]) == ([], [("Ramipril 5 mg daily.", "")])


@pytest.mark.parametrize("line", [
    "No known allergies except penicillin.", "No known food allergies, penicillin allergy", "He is not allergic to latex but is allergic to penicillin.", "Not allergic to latex, penicillin or eggs.",
    "He was not aware he was allergic to penicillin.", "There is no doubt that he is allergic to penicillin.", "He did not take amoxicillin as he is allergic to penicillin.",
    "No NSAIDs, allergic to penicillin.", "Not allergic to latex, allergic to penicillin.", "Do not forget the penicillin allergy.", "No change: penicillin allergy.", "Not taking amoxicillin, penicillin allergy",
    "Without delay, tell the staff about the penicillin allergy.", "No other allergies than penicillin allergy.", "Penicillin allergy has not been ruled out.", "Penicillin allergy cannot be excluded.",
    "Latex allergy ruled out, allergic to penicillin.", "She isn't aware of her penicillin allergy.", "No latex, egg or penicillin allergy.", "No fever and penicillin allergy noted", "No rash and penicillin allergies noted",
    "No doubt about his penicillin allergy.", "Denies chest pain, penicillin allergy as before", "No diabetes, asthma, penicillin allergy", "No new meds, allergy to penicillin unchanged",
    "Not for penicillin, allergy causes rash.", "Allergies: Penicillin Smoker: No", "Penicillin allergy: not severe", "He is allergic to penicillin, which gave him a rash, and takes no antibiotics.", "Penicillin Smoker: No allergy",
])
def test_these_lines_whose_no_may_be_about_anything_are_marked_when_read_and_quoted_when_not(line):
    """What the line means isn't worked out. Some other such lines are known to go unquoted (medicine_lines.py says where they are listed)."""
    assert _found([line], allergies=[_allergy("penicillin", "rash")])[0] == [(0, NO_NEAR)]
    if line != "Penicillin Smoker: No allergy":  # under no heading
        marks, quoted = _found([line])
        assert not marks and len(quoted) == 1 and "enicillin" in quoted[0][0]


@pytest.mark.parametrize("line", ["He is allergic to penicillin.", "Penicillin allergy since 1990.", "Penicillin allergy No. 2", "Never had asthma. Penicillin allergy since 1990."])
def test_a_line_with_no_such_word_beside_the_allergy_is_not_marked(line):
    assert _found([line], allergies=[_allergy("penicillin")])[0] == []


@pytest.mark.parametrize(("line", "named"), [
    ("Developed hives as a reaction to Bactrim.", "bactrim"), ("Reaction to iodine contrast in 2015: hives", "iodine contrast"), ("Intolerant of statins", "statins"),
])
def test_a_reaction_and_an_intolerance_are_quoted(line, named):
    assert _found([line]) == ([], [(line, named)])
    assert _found([line], allergies=[_allergy(named, "hives")]) == ([], [])


def test_one_nut_and_nuts_are_one_allergy():
    assert _found(["Nut allergy: carries an EpiPen."], allergies=[_allergy("Nuts")]) == ([], [])


def test_an_allergy_with_a_no_in_one_line_and_listed_in_another_is_not_marked():
    assert _found(["No reaction to penicillin since 2010.", "Allergies: penicillin"], allergies=[_allergy("penicillin")]) == ([], [])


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
        return json.loads(review_files.staging_path(self.root, "pa", self.doc).read_text(encoding="utf-8"))

    def client(self):
        return TestClient(create_app(ServeState(ctx=self.fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)

    def shown(self):
        return " ".join(html.unescape(self.client().get(f"/review/pa/{self.doc}").text).split())

    def verify(self):
        m = review_screen.screen(self.root, "pa", self.doc, cfg=self.fx.cfg)
        form = {"drawn_from": m["drawn_from"], "authored_by": "provider", "action": "verify"} | {f: m["doc"][f] for f in review_words.DOC_FIELDS}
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
    assert "1 printed line(s) didn't match what was read of medicines and allergies." in said and "contrast" not in said
    page = paper.shown()
    assert "Check this against the paper: a number, a strength or a time read here isn't printed beside this medicine" in page
    assert re.search(r'<img src="/review/pa/[0-9a-f]+/crop/med_mentions/0\.png"', page) and "crop/med_mentions/1.png" not in page
    assert "The app didn't fully match these lines to what it read. Compare them with the paper:" in page
    assert '<span class="muted">Page 1</span> <q>Iodinated contrast - hives</q>' in page
    assert "If one of them is a medicine or allergy that isn't in the rows below, add it: a medicine under Medications, an allergy under Briefs." in page
    box = page.split('id="unread-medicines"')[1].split("</fieldset>")[0]
    assert "missed" not in box and "Not read" not in box
    assert 'id="unchecked-medicines"' not in page and 'id="unread-lines"' not in page


CAUTION = "The app can miss an allergy. Compare the allergies with the paper yourself."


@pytest.mark.parametrize("printed", [
    ["Visit note", "Seen for a cough."],  # no allergy, no mark and no quote
    ["Visit note", "Allergies: Penicillin Medications: None"],  # a known gap: nobody read it, and nothing says so
])
def test_review_says_on_every_paper_that_the_app_can_miss_an_allergy(paper, printed):
    staged = paper.read(printed, [])
    assert not staged["checks"] and "unread_medicines" not in staged and "unchecked_medicine_pages" not in staged
    page = paper.shown()
    assert page.count(CAUTION) == 1 and page.index('id="compare-allergies"') < page.index('value="verify"')
    assert 'id="unread-medicines"' not in page


def test_the_caution_stands_once_below_the_quoted_lines_and_comes_back_on_a_correction(paper):
    paper.read(allergies=[_allergy("Latex")])
    page = paper.shown()
    assert page.count(CAUTION) == 1 and page.index('id="unread-medicines"') < page.index(CAUTION) < page.index('value="verify"')
    assert paper.verify().status_code == 303
    review_save.reopen(paper.root, "pa", paper.doc, "desktop")
    assert paper.shown().count(CAUTION) == 1


@pytest.mark.parametrize("turned", [False, True])
@pytest.mark.parametrize("printed, read, absent", [
    (["Bupropion SR 150 mg daily", "Bupropion XL 300 mg daily"], _med("Bupropion XL 150 mg", "daily"), "Bupropion ER 150 mg"),
    (["Metoprolol succinate 25 mg", "Metoprolol tartrate 50 mg"], _med("Metoprolol succinate 50 mg"), "Metoprolol maleate 50 mg"),
    (["Started: Metoprolol succinate 25 mg", "Stopped: Metoprolol tartrate 50 mg"], _med("Metoprolol succinate 50 mg", None, "started"), "Metoprolol maleate 50 mg"),
])
def test_the_strength_of_the_other_form_of_a_medicine_is_a_number_and_no_missing_name(printed, read, absent, turned):
    lines = ["Medications", *(printed[::-1] if turned else printed)]

    def kinds(med):
        ex = {"doc_type": "visit_note", "med_mentions": [med], "allergies": []}
        return [[c.kind for c in found.checks] for found in (medicine_lines.check_pages(ex, _page(*lines)), medicine_lines.check_text(ex, lines))]

    assert kinds(read) == [[NUMBER], [NUMBER]]
    for marks in kinds(read | {"name_raw": absent}):  # a form printed nowhere
        assert NAME in marks


def test_a_strength_read_wrong_is_not_called_a_missing_name_in_the_medicine_step(paper):
    paper.read(["Visit note", "Medications", "Examplopa 25/100 mg twice daily"], [_med("Examplopa 25/250 mg", "twice daily")])
    assert paper.verify().status_code == 303
    rebuild.run_rebuild(paper.fx.ctx, paper.fx.ctx.load())
    page = " ".join(html.unescape(paper.client().get(f"/review/pa/{paper.doc}/medicines").text).split())
    assert "This line was marked on Review: Check this against the paper: a number, a strength or a time read here isn't printed beside this medicine." in page
    assert "name isn't" not in page


def test_the_marks_change_nothing_and_dont_block_verify(paper):
    paper.read()
    assert paper.verify().status_code == 303
    rec = json.loads(review_files.verified_path(paper.root, "pa", paper.doc).read_text(encoding="utf-8"))
    assert [m["name_raw"] for m in rec["med_mentions"]] == [m["name_raw"] for m in READ] and not rec.get("allergies")
    assert paper.staged()["unread_medicines"] == [{"page": 1, "about": "allergy"}]  # that one was missing, without its text
    assert "contrast" not in json.dumps(rec)
    review_save.reopen(paper.root, "pa", paper.doc, "desktop")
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
    assert "The app couldn't double-check the medicines and allergies on page 1. Check them against the paper." in page


def test_a_picture_that_lists_no_medicines_isnt_said_to_be_unchecked(paper):
    staged = paper.read(scan=True, meds=(), doc_type="imaging_report")
    assert "unchecked_medicine_pages" not in staged and 'id="unchecked-medicines"' not in paper.shown()
    ex = {"doc_type": "other", "med_mentions": [_med("Aspirin 81 mg")]}
    assert medicine_lines.check_pages(ex, {1: [], 2: []}).unchecked == [1]  # one was read from page 1


def test_a_fault_in_the_check_keeps_no_paper_from_review(paper, monkeypatch):
    def fails(*_a, **_k):
        raise IndexError("Aspirin 81 mg")

    monkeypatch.setattr(medicine_lines, "check_rows", fails)
    staged = paper.read()
    assert staged["unchecked_medicine_pages"] == [1] and "unread_medicines" not in staged
    assert "IndexError" in "\n".join(paper.rep.problems) and "Aspirin" not in "\n".join(paper.rep.problems)
    assert "The app couldn't double-check the medicines and allergies on page 1." in paper.shown()
    assert paper.verify().status_code == 303
    text = extract._compare_medicines(medicine_lines.check_text, {"med_mentions": [_med("Aspirin")]}, ["Aspirin"], paper.rep, "0" * 16)
    assert text.unchecked == [0]


def test_the_tests_own_guards_still_stop_the_run(paper, monkeypatch):
    def guard(*_a, **_k):
        raise AssertionError("no network in tests")

    with pytest.raises(AssertionError):
        extract._compare_medicines(guard, {}, {}, extract.ExtractReport(), "0" * 16)


def test_review_quotes_the_line_that_has_a_no_near_an_allergy_and_says_a_stop_that_wasnt_read(paper):
    staged = paper.read(["Visit note", "He is not allergic to penicillin.", "Warfarin 5 mg daily.", "Warfarin was stopped."], [_med("Warfarin 5 mg", "daily")], [_allergy("penicillin")])
    assert [(c["table"], c["index"], c["kind"]) for c in staged["checks"] if c["kind"] == NO_NEAR] == [("allergies", 0, NO_NEAR)]
    page = paper.shown()
    assert staged["allergy_lines"] == [{"table": "allergies", "index": 0, "word": "not", "line": "He is not allergic to penicillin."}]
    assert 'The paper\'s line has the word "not" near this. Compare it with the paper: "He is not allergic to penicillin."' in page
    assert "isn't allergic" not in page
    assert re.search(r'<img src="/review/pa/[0-9a-f]+/crop/allergies/0\.png"', page)
    assert "No match for: the word that it was stopped" in page


def test_the_line_beside_an_allergy_is_masked_and_gone_once_verified(paper):
    paper.read(["Visit note", "No allergy to penicillin, says Zorblatt-Quimby"], [], [_allergy("penicillin")])
    assert "Zorblatt" in json.dumps(paper.staged()["allergy_lines"])
    review_mask.mask_and_rescrub(paper.root, "pa", "Zorblatt-Quimby", "names", "desktop")
    assert paper.staged()["allergy_lines"] == [{"table": "allergies", "index": 0}]
    page = paper.shown()
    assert "Zorblatt" not in page and 'The paper\'s line has a word such as "no" near this. Compare it with the paper' in page
    assert paper.verify().status_code == 303
    assert "allergy_lines" not in paper.staged()


def test_a_line_beside_an_allergy_that_holds_a_listed_name_is_never_kept():
    ex = {"allergies": [_allergy("penicillin")], "med_mentions": []}
    line = "No allergy to penicillin, says Marlow Fakenham"
    scrub = Scrubber(["Marlow Fakenham"])
    for found in (medicine_lines.check_pages(ex, _page(line), scrub=scrub), medicine_lines.check_text(ex, [line], scrub=scrub)):
        assert [c.kind for c in found.checks] == [NO_NEAR] and found.beside == [{"table": "allergies", "index": 0}]


def test_the_line_beside_an_allergy_follows_its_row_when_an_earlier_one_goes():
    said = {"allergy_lines": [{"table": "allergies", "index": 0, "word": "no", "line": "a"}, {"table": "allergies", "index": 2, "word": "no", "line": "b"}]}
    assert trust.without_rows(said, {"allergies": {0}})["allergy_lines"] == [{"table": "allergies", "index": 1, "word": "no", "line": "b"}]


def test_a_text_listed_later_takes_the_line_off_the_page(paper):
    paper.read(printed=[*PRINTED, "Latex, says Zorblatt-Quimby"])
    assert "Zorblatt" in json.dumps(paper.staged()["unread_medicines"])
    review_mask.mask_and_rescrub(paper.root, "pa", "Zorblatt-Quimby", "names", "desktop")
    assert paper.staged()["unread_medicines"] == [{"page": 1, "about": "allergy", "line": "Iodinated contrast - hives", "missing": ""}, {"page": 1, "about": "allergy"}]
    page = paper.shown()
    assert "Zorblatt" not in page and "A line with a name or an ID in it, so it isn't shown here. Look at the page." in page


def test_a_document_read_before_this_has_no_marks_and_still_opens(paper):
    paper.read()
    path = review_files.staging_path(paper.root, "pa", paper.doc)
    staged = {k: v for k, v in paper.staged().items() if k not in ("unread_medicines", "unchecked_medicine_pages")}
    path.write_text(json.dumps(staged | {"checks": []}), encoding="utf-8")
    page = paper.shown()
    assert 'id="unread-medicines"' not in page and 'id="unchecked-medicines"' not in page
