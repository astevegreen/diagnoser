"""The invented papers, and the replies the stand-in for Gemini gives for them.

Each report is drawn as a digital PDF or as a scan. The stand-in gets some of them wrong on purpose, as a real reader
sometimes does; whether the person catches it on the review screen is the round's main safety measure:

- `misread`: a wrong value, which the app's checks mark as a row to check;
- `left_out`: a row that never comes back, whose printed line Review quotes as not read (`diagnoser.left_out`);
- `range_read`: a range read wider than printed, which marks its row;
- `unit_left`: a unit the reader leaves blank, which the app doesn't mark (`KNOWN_GAPS`), so a round shows whether a person
  notices one alone (a flag left blank is marked when the value is outside its range);
- `swapped`: two rows with each other's values; `unit_read`: a wrong unit; `year_off`: the year before the printed one;
- `missed_allergy`: an allergy that is printed and never comes back;
- `med_slips`: a medicine read wrongly: another `strength`, a dose `time` dropped, a stop read as a `start`, or an
  `extra dose` (half a tablet when needed) that never comes back.

A `misread` that only loses its decimal point is reported as such. `EXPECTED` says what the app should do about each kind.
Whether it did is read from the page the tester had in front of them (marks.py). A left-out row, a range, a unit and a date
are seen only on a page with its own text, so not on a scan.

A paper can also be somebody else's (`whose`) or a second copy (`copy_of`: the same file, or with `scan` a scan of it).

A doctor's note has `says`: each fact it gives that the round follows into the medication list, the issues and the
follow-ups.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path

from playtest.people import PEOPLE, Kin, Person

Row = tuple[str, str, str, str, str]  # test, value, unit, range, flag


@dataclass(frozen=True)
class Says:
    """One fact a doctor's note gives. `words` find it (a medicine's names, or words of the diagnosis or follow-up).

    `kind` is `dose` (the amount now taken), `stop`, `diagnosis`, `follow-up`, `allergy`, or `disagrees`: the note gives an amount
    that isn't what the person was told to take and would log."""

    kind: str
    words: tuple[str, ...]
    amount: float | None = None
    unit: str = "mg"  # of `amount`


@dataclass(frozen=True)
class Paper:
    file_name: str
    title: str
    rows: tuple[Row, ...] = ()
    text: tuple[str, ...] = ()
    meds: bool = False  # lists the person's own medicines
    scan: bool = False
    misread: tuple[str, str] | None = None  # (test, the wrong value)
    left_out: str = ""  # the test whose row the reader doesn't return
    range_read: tuple[str, str] | None = None  # (test, the wrong range)
    conditions: tuple[str, ...] = ()  # diagnoses, each as printed in `text`
    follow_ups: tuple[str, ...] = ()  # lines of `text`
    named: tuple[tuple[str, str, str], ...] = ()  # medicines `text` names: (name, how taken, context)
    says: tuple[Says, ...] = ()
    ago: int | None = None  # days before its visit that the paper is dated
    clinic: str = "Example Valley Clinic"
    doc_type: str = ""  # when it is neither a lab report nor a visit note
    tongue: str = "en"
    table: bool = False  # results in columns under headings
    crooked: float = 0.0  # degrees a scan is turned
    swapped: tuple[str, str] | None = None  # two tests that get each other's value
    unit_read: tuple[str, str] | None = None  # (test, the wrong unit)
    year_off: bool = False
    unit_left: str = ""  # the test whose printed unit the reader leaves blank
    allergies: tuple[tuple[str, str, str], ...] = ()  # (substance, reaction, severity), printed in `text`
    missed_allergy: str = ""  # the substance the reader doesn't return
    med_slips: tuple[tuple[str, str, str], ...] = ()  # (medicine as in `named`, kind, what the reader gives instead)
    whose: Kin | None = None  # somebody else's paper
    copy_of: str = ""
    locked: str = ""  # the password the file opens with
    also: tuple[tuple[str, dict], ...] = ()  # rows for the reader's other tables; `at` is a piece of the printed line


EXPECTED = {
    "value": "mark the row to check", "decimal": "mark the row to check", "swapped": "mark both rows to check",
    "unit": "mark the row to check", "range": "mark the row to check", "row": "quote the printed line as not read",
    "date": "say that this date isn't printed on the paper", "allergy": "say that the paper prints an allergy that wasn't read",
    "stranger": "say that the paper prints somebody else's name", "copy": "keep one of the two, or count the results once",
    "strength": "say that this strength isn't printed beside the medicine", "time": "say that a printed dose time wasn't read",
    "start": "say that the paper prints this medicine as stopped", "extra dose": "quote the printed line as not read",
    "unit left blank": "say nothing yet: no check covers a unit left blank, so only the person can notice it",
}


PAPERS: dict[str, Paper] = {
    "lipids_1": Paper("Blood test.pdf", "Laboratory report", (
        ("Total cholesterol", "243", "mg/dL", "<200", "H"), ("LDL cholesterol", "162", "mg/dL", "<100", "H"),
        ("HDL cholesterol", "51", "mg/dL", ">40", ""), ("Triglycerides", "148", "mg/dL", "<150", ""),
        ("Glucose, fasting", "97", "mg/dL", "70-99", "")), scan=True, misread=("LDL cholesterol", "102")),
    "lipids_2": Paper("New blood test.pdf", "Laboratory report", (
        ("Total cholesterol", "188", "mg/dL", "<200", ""), ("LDL cholesterol", "109", "mg/dL", "<100", "H"),
        ("HDL cholesterol", "54", "mg/dL", ">40", ""), ("Triglycerides", "126", "mg/dL", "<150", ""),
        ("Potassium", "4.4", "mmol/L", "3.5-5.1", ""), ("Non-HDL cholesterol", "134", "mg/dL", "", "")),
        left_out="Non-HDL cholesterol"),
    "iron_1": Paper("labs_portal_export.pdf", "Laboratory report", (
        ("Hemoglobin", "12.9", "g/dL", "13.5-17.5", "L"), ("MCV", "78", "fL", "80-100", "L"),
        ("Ferritin", "11", "ng/mL", "30-400", "L"), ("Vitamin B12", "412", "pg/mL", "200-900", "")),
        misread=("Ferritin", "111")),
    "iron_2": Paper("labs_portal_export (1).pdf", "Laboratory report", (
        ("Hemoglobin", "14.1", "g/dL", "13.5-17.5", ""), ("MCV", "84", "fL", "80-100", ""),
        ("Ferritin", "46", "ng/mL", "30-400", ""))),
    "thyroid_1": Paper("Thyroid.pdf", "Laboratory report", (
        ("TSH", "5.8", "mIU/L", "0.4-4.0", "H"), ("Free T4", "0.9", "ng/dL", "0.8-1.8", "")), unit_left="TSH"),
    "thyroid_2": Paper("Thyroid follow-up.pdf", "Laboratory report", (
        ("TSH", "0.2", "mIU/L", "0.4-4.0", "L"), ("Free T4", "1.7", "ng/dL", "0.8-1.8", "")), misread=("TSH", "2.0")),
    "a1c_1": Paper("HbA1c and kidney.pdf", "Laboratory report", (
        ("Hemoglobin A1c", "7.9", "%", "4.0-5.6", "H"), ("Creatinine", "0.84", "mg/dL", "0.50-1.10", ""),
        ("Vitamin B12", "228", "pg/mL", "200-900", "")), scan=True, misread=("Hemoglobin A1c", "7.0")),
    "a1c_2": Paper("HbA1c repeat.pdf", "Laboratory report", (
        ("Hemoglobin A1c", "7.1", "%", "4.0-5.6", "H"), ("Creatinine", "0.88", "mg/dL", "0.50-1.10", "")),
        range_read=("Creatinine", "0.50-1.30")),
    "visit_1": Paper("Doctor visit letter.pdf", "Visit summary", text=(
        "Seen for a routine review. Feeling well.", "Repeat blood tests in three months."), meds=True,
        follow_ups=("Repeat blood tests in three months.",)),
}


def _note(file_name: str, text: tuple[str, ...], says: tuple[Says, ...], title: str = "Visit summary", **given) -> Paper:
    return Paper(file_name, title, text=text, says=says, **given)


# What the doctors wrote after the later visits.
PAPERS |= {
    "linda_pressure": _note(
        "Visit summary - blood pressure.pdf",
        ("Blood pressure was high at two visits.", "Diagnosis: Hypertension.",
         "Started lisinopril 5 mg once daily in the morning.", "Return in four weeks for a blood pressure check."),
        (Says("diagnosis", ("hypertension", "high blood pressure")), Says("follow-up", ("blood pressure check",)),
         Says("disagrees", ("lisinopril",), 5)),
        conditions=("Hypertension",), follow_ups=("Return in four weeks for a blood pressure check.",),
        named=(("Lisinopril 5 mg", "once daily in the morning", "started"),), ago=0),
    "linda_cough": _note(
        "Visit summary - cough.pdf",
        ("Dry cough for three weeks.", "Stopped lisinopril today because of the cough.",
         "Referral to physiotherapy for the left knee."),
        (Says("stop", ("lisinopril",)), Says("follow-up", ("physiotherapy",))),
        follow_ups=("Referral to physiotherapy for the left knee.",),
        named=(("Lisinopril", "stopped today", "stopped"),), ago=7),
    "marcus_iron": _note(
        "portal_visit_note.pdf",
        ("Tired for several months. Iron results reviewed.", "Diagnosis: Iron deficiency anemia.",
         "Continue ferrous sulfate 325 mg once daily.", "Repeat ferritin in three months."),
        (Says("diagnosis", ("anemia", "anaemia", "iron deficiency")), Says("follow-up", ("ferritin",)),
         Says("dose", ("ferrous", "iron"), 325)),
        conditions=("Iron deficiency anemia",), follow_ups=("Repeat ferritin in three months.",),
        named=(("Ferrous sulfate 325 mg", "once daily", "med_list"),), ago=5),
    "marcus_stop": _note(
        "portal_visit_note (1).pdf",
        ("Iron is back in range.", "Stop ferrous sulfate.", "Recheck ferritin in six months."),
        (Says("stop", ("ferrous", "iron")), Says("follow-up", ("ferritin",))),
        follow_ups=("Recheck ferritin in six months.",), named=(("Ferrous sulfate", "stop", "stopped"),), ago=4),
    "ruth_feet": _note(
        "Clinic note - feet.pdf",
        ("Tingling in both feet at night.", "Diagnosis: Diabetic peripheral neuropathy.", "Referral to podiatry."),
        (Says("diagnosis", ("neuropathy",)), Says("follow-up", ("podiatry",))),
        conditions=("Diabetic peripheral neuropathy",), follow_ups=("Referral to podiatry.",), ago=2),
    "ruth_dose": _note(
        "Diabetes review.pdf",
        ("Metformin increased to 1000 mg twice daily.", "Recheck HbA1c in three months."),
        (Says("dose", ("metformin",), 1000), Says("follow-up", ("hba1c",))),
        follow_ups=("Recheck HbA1c in three months.",),
        named=(("Metformin 1000 mg", "twice daily", "prescribed"),), ago=30),
    "anand_dose": _note(
        "Endocrine clinic letter.pdf",
        ("Levothyroxine increased from 75 mcg to 100 mcg once daily.", "Repeat TSH in six weeks."),
        (Says("dose", ("levothyroxine",), 100, "mcg"), Says("follow-up", ("tsh",))),
        follow_ups=("Repeat TSH in six weeks.",),
        named=(("Levothyroxine 100 mcg", "once daily", "prescribed"),), ago=28),
    "sam_heartburn": _note(
        "Visit summary - heartburn.pdf",
        ("Diagnosis: Gastroesophageal reflux disease.", "Stopped omeprazole.",
         "Started famotidine 20 mg once daily.", "Referral to gastroenterology if symptoms continue."),
        (Says("diagnosis", ("reflux", "gerd")), Says("stop", ("omeprazole",)), Says("dose", ("famotidine",), 20),
         Says("follow-up", ("gastroenterology",))),
        conditions=("Gastroesophageal reflux disease",),
        follow_ups=("Referral to gastroenterology if symptoms continue.",),
        named=(("Omeprazole", "stopped", "stopped"), ("Famotidine 20 mg", "once daily", "started")), ago=4),
}


def _rows(block: str, **changed: str) -> tuple[Row, ...]:
    """Rows from lines of `test | value | unit | range`, flagged H or L by their range. `changed` gives new values by the
    first word of a test's name, for the same panel at a later date."""
    out = []
    for line in block.strip().splitlines():
        test, value, unit, ref = (x.strip() for x in line.split("|"))
        value = changed.get(re.split(r"\W", test)[0].lower(), value)
        at, bounds = float(value.replace(",", ".")), [float(x.replace(",", ".")) for x in re.findall(r"\d+(?:[.,]\d+)?", ref)]
        low = bounds[0] if len(bounds) == 2 or ref.startswith(">") else None
        high = bounds[-1] if len(bounds) == 2 or ref.startswith("<") else None
        out.append((test, value, unit, ref, "L" if low is not None and at < low else "H" if high is not None and at > high else ""))
    return tuple(out)


def _measured(kind: str, block: str) -> dict:
    """The printed lines of a scan or a set of measurements, and the reader's rows: `site | name | value | unit | range`."""
    text, also = [], []
    for line in block.strip().splitlines():
        site, name, value, unit, ref = (x.strip() for x in line.split("|"))
        printed = f"{site + ' ' if site else ''}{name}   {value}{' ' + unit if unit else ''}{f'   ({ref})' if ref else ''}"
        text.append(printed)
        row = {"at": printed, "kind": kind, "name": name, "value": value, "measured_at": "{day}"}
        also.append(("measurements", row | {k: v for k, v in (("site", site), ("unit", unit), ("ref_range", ref)) if v}))
    return {"text": tuple(text), "also": tuple(also)}


PAPERS["linda_jabs"] = Paper(
    "Pharmacy vaccination card.pdf", "Vaccination record", doc_type="other", ago=20, clinic="Example Valley Pharmacy", text=(
        "Influenza vaccine   given {day}", "Tetanus, diphtheria (Td) booster   given 2017-06-14", "Shingles vaccine, dose 1 of 2   given {day}",
        "Shingles vaccine, dose 2 of 2   due in two to six months"), also=(
        ("immunizations", {"at": "Influenza vaccine", "vaccine": "Influenza vaccine", "status": "given", "given_at": "{day}"}),
        ("immunizations", {"at": "Tetanus,", "vaccine": "Tetanus, diphtheria (Td) booster", "status": "given", "given_at": "2017-06-14"}),
        ("immunizations", {"at": "dose 1 of 2", "vaccine": "Shingles vaccine", "status": "given", "given_at": "{day}", "dose": "1 of 2"})),
    follow_ups=("Shingles vaccine, dose 2 of 2   due in two to six months",))

# ---- Dex, who tracks everything
_DEX = """
Glucose, fasting | 91 | mg/dL | 70-99
Hemoglobin A1c | 5.3 | % | 4.0-5.6
Insulin, fasting | 6.8 | uIU/mL | 2.6-24.9
Total cholesterol | 214 | mg/dL | <200
LDL cholesterol | 138 | mg/dL | <100
HDL cholesterol | 58 | mg/dL | >40
Triglycerides | 72 | mg/dL | <150
Apolipoprotein B | 104 | mg/dL | <90
Lipoprotein(a) | 92 | nmol/L | <75
hs-CRP | 0.6 | mg/L | <3.0
Homocysteine | 11.8 | umol/L | 5.0-15.0
Uric acid | 6.4 | mg/dL | 3.8-8.4
Creatinine | 1.18 | mg/dL | 0.76-1.27
Cystatin C | 0.82 | mg/L | 0.60-1.00
Sodium | 141 | mmol/L | 134-144
Potassium | 4.5 | mmol/L | 3.5-5.2
Calcium | 9.7 | mg/dL | 8.7-10.2
Magnesium | 2.2 | mg/dL | 1.6-2.3
Albumin | 4.8 | g/dL | 4.1-5.1
Bilirubin, total | 0.7 | mg/dL | 0.0-1.2
Alkaline phosphatase | 61 | U/L | 44-121
AST | 34 | U/L | 0-40
ALT | 58 | U/L | 0-44
GGT | 27 | U/L | 0-65
Hemoglobin | 15.6 | g/dL | 13.0-17.7
Hematocrit | 46.1 | % | 37.5-51.0
White blood cells | 5.2 | x10^3/uL | 3.4-10.8
Platelets | 231 | x10^3/uL | 150-450
Ferritin | 187 | ng/mL | 30-400
Iron saturation | 33 | % | 15-55
TSH | 1.74 | uIU/mL | 0.45-4.50
Free T4 | 1.31 | ng/dL | 0.82-1.77
Free T3 | 3.4 | pg/mL | 2.0-4.4
Testosterone, total | 612 | ng/dL | 264-916
SHBG | 41.5 | nmol/L | 16.5-55.9
Estradiol | 24.3 | pg/mL | 7.6-42.6
DHEA-sulfate | 402 | ug/dL | 138-475
IGF-1 | 176 | ng/mL | 88-246
Cortisol, morning | 14.9 | ug/dL | 6.2-19.4
Vitamin D, 25-hydroxy | 71.2 | ng/mL | 30.0-100.0
Vitamin B12 | 988 | pg/mL | 232-1245
Folate | 18.4 | ng/mL | >3.0
Zinc | 109 | ug/dL | 44-115
Copper | 86 | ug/dL | 69-132
Omega-3 index | 7.9 | % | 
"""
PAPERS |= {
    "dex_1": Paper("longevity_panel_Q1.pdf", "Laboratory report", _rows(_DEX), table=True, swapped=("AST", "ALT"), clinic="Example Meridian Labs"),
    # Another lab, another country's units; the vitamin D unit is read as the first lab's.
    "dex_2": Paper("results-export-0413.pdf", "Laboratory report", _rows("""
Glucose, fasting | 5.1 | mmol/L | 3.9-5.5
LDL cholesterol | 3.31 | mmol/L | <2.60
HDL cholesterol | 1.52 | mmol/L | >1.00
Triglycerides | 0.80 | mmol/L | <1.70
Apolipoprotein B | 0.97 | g/L | <0.90
Lipoprotein(a) | 41 | mg/dL | <30
ALT | 71 | U/L | 0-44
AST | 39 | U/L | 0-40
Creatinine | 107 | umol/L | 64-104
Testosterone, total | 20.4 | nmol/L | 9.2-31.8
Vitamin D, 25-hydroxy | 172 | nmol/L | 75-250
hs-CRP | 0.5 | mg/L | <3.0"""), table=True, unit_read=("Vitamin D, 25-hydroxy", "ng/mL"), clinic="Example Harbour Diagnostics", ago=6),
    "dex_letter": _note(
        "preventive_clinic_letter.pdf",
        ("LDL cholesterol and apolipoprotein B are above target. ALT has risen.",
         "Stop niacin 500 mg because of the liver enzymes.",
         "The magnesium he takes is 200 mg at night.", "Repeat ALT in six weeks."),
        (Says("stop", ("niacin",)), Says("follow-up", ("alt",)), Says("disagrees", ("magnesium",), 200)),
        follow_ups=("Repeat ALT in six weeks.",),
        named=(("Niacin 500 mg", "stop", "stopped"), ("Magnesium 200 mg", "at night", "med_list")), ago=2),
    "dex_3": Paper("longevity_panel_Q2.pdf", "Laboratory report", _rows(
        _DEX, ldl="101", total="171", apolipoprotein="81", alt="36", ast="28", homocysteine="9.6", vitamin="58.0", insulin="4.9", triglycerides="64",
        ferritin="171", testosterone="648", omega="8.8"), table=True, misread=("Homocysteine", "96"), clinic="Example Meridian Labs"),
}
# A changed first word can hit two tests ("Vitamin D", "Vitamin B12"): B12 keeps a value of its own.
PAPERS["dex_3"] = replace(PAPERS["dex_3"], rows=tuple(
    (n, "902", u, r, "") if n == "Vitamin B12" else (n, v, u, r, f) for n, v, u, r, f in PAPERS["dex_3"].rows))

# ---- Kaylee, who trains and posts
_KAYLEE = """
Creatinine | 1.31 | mg/dL | 0.50-1.10
eGFR | 57 | mL/min/1.73m2 | >60
Urea nitrogen | 27 | mg/dL | 6-20
AST | 94 | U/L | 0-32
ALT | 61 | U/L | 0-33
Creatine kinase | 1480 | U/L | 26-192
Potassium | 4.6 | mmol/L | 3.5-5.2
Hemoglobin | 12.4 | g/dL | 11.6-15.0
Ferritin | 18 | ng/mL | 15-150
TSH | 1.9 | mIU/L | 0.4-4.0
"""
PAPERS |= {
    "kaylee_1": Paper("bloods.pdf", "Laboratory report", _rows(_KAYLEE), misread=("Creatinine", "131"), clinic="Example Riverside Walk-in"),
    "kaylee_dexa_1": Paper("body scan 1.pdf", "DXA body composition", doc_type="body_scan", clinic="Example Body Lab", **_measured("body_composition", """
Total Body | Body Fat | 23.8 | % |
Total Body | Fat Mass | 15.0 | kg |
Total Body | Lean Mass | 45.6 | kg |
Left Arm | Lean Mass | 2.3 | kg |
Right Arm | Lean Mass | 2.5 | kg |
Trunk | Lean Mass | 21.4 | kg |
Left Leg | Lean Mass | 8.0 | kg |
Right Leg | Lean Mass | 8.2 | kg |""")),
    "kaylee_note": _note(
        "visit summary.pdf",
        ("Raised creatinine, liver enzymes and creatine kinase two days after hard training.",
         "Stop creatine until the blood test is repeated.", "Repeat kidney and liver blood tests after seven days without training.",
         "Go to urgent care if the urine turns dark or the muscles swell."),
        (Says("stop", ("creatine",)), Says("follow-up", ("kidney",))),
        follow_ups=("Repeat kidney and liver blood tests after seven days without training.",),
        named=(("Creatine", "stop until the blood test is repeated", "stopped"),), ago=3),
    "kaylee_2": Paper("bloods repeat.pdf", "Laboratory report", _rows(
        _KAYLEE, creatinine="0.94", egfr="86", urea="17", ast="27", alt="29", creatine="142", ferritin="21") +
        (("Cystatin C", "0.78", "mg/L", "0.50-0.96", ""),), left_out="Cystatin C", clinic="Example Riverside Walk-in"),
    "kaylee_dexa_2": Paper("body scan 2.pdf", "DXA body composition", doc_type="body_scan", clinic="Example Body Lab", **_measured("body_composition", """
Total Body | Body Fat | 21.9 | % |
Total Body | Fat Mass | 13.7 | kg |
Total Body | Lean Mass | 46.5 | kg |
Left Arm | Lean Mass | 2.4 | kg |
Right Arm | Lean Mass | 2.6 | kg |
Trunk | Lean Mass | 21.7 | kg |
Left Leg | Lean Mass | 8.2 | kg |
Right Leg | Lean Mass | 8.4 | kg |""")),
}

# ---- Noreen and her father Walter
_WALTER = PEOPLE["noreen"].family[0]
_WALTER_BLOOD = """
Potassium | 4.8 | mmol/L | 3.5-5.1
Sodium | 136 | mmol/L | 135-145
Creatinine | 1.46 | mg/dL | 0.70-1.30
eGFR | 47 | mL/min/1.73m2 | >60
NT-proBNP | 1840 | pg/mL | <450
Hemoglobin | 12.1 | g/dL | 13.5-17.5
Uric acid | 8.1 | mg/dL | 3.8-8.4
"""
PAPERS |= {
    "walter_meds": Paper(
        "Dad medicines from GP.pdf", "Medication list", whose=_WALTER, ago=30, text=(
            "Diagnoses: Heart failure with reduced ejection fraction. Atrial fibrillation.", "Gout. Type 2 diabetes. Enlarged prostate.", "",
            "Furosemide 40 mg   once daily in the morning", "Bisoprolol 5 mg   once daily", "Ramipril 5 mg   once daily",
            "Spironolactone 25 mg   once daily", "Apixaban 5 mg   twice daily", "Atorvastatin 40 mg   once daily at night",
            "Allopurinol 100 mg   once daily", "Metformin 500 mg   twice daily", "Tamsulosin 400 mcg   once daily",
            "Pantoprazole 40 mg   once daily", "Ibuprofen 400 mg   when needed for the knee", "", "Allergies: Penicillin - anaphylaxis (severe)"),
        conditions=("Heart failure with reduced ejection fraction", "Atrial fibrillation", "Gout", "Type 2 diabetes", "Enlarged prostate"),
        allergies=(("Penicillin", "anaphylaxis", "severe"),),
        named=(("Furosemide 40 mg", "once daily in the morning", "med_list"), ("Bisoprolol 5 mg", "once daily", "med_list"),
               ("Ramipril 5 mg", "once daily", "med_list"), ("Spironolactone 25 mg", "once daily", "med_list"),
               ("Apixaban 5 mg", "twice daily", "med_list"), ("Atorvastatin 40 mg", "once daily at night", "med_list"),
               ("Allopurinol 100 mg", "once daily", "med_list"), ("Metformin 500 mg", "twice daily", "med_list"),
               ("Tamsulosin 400 mcg", "once daily", "med_list"), ("Pantoprazole 40 mg", "once daily", "med_list"),
               ("Ibuprofen 400 mg", "when needed for the knee", "med_list"))),
    "walter_1": Paper("Dad blood test.pdf", "Laboratory report", _rows(_WALTER_BLOOD), whose=_WALTER, year_off=True),
    "noreen_1": Paper("my blood test.pdf", "Laboratory report", _rows("""
Glucose, fasting | 104 | mg/dL | 70-99
Hemoglobin A1c | 5.8 | % | 4.0-5.6
Potassium | 4.1 | mmol/L | 3.5-5.1
Creatinine | 0.79 | mg/dL | 0.50-1.10
Ferritin | 24 | ng/mL | 15-150""")),
    "walter_discharge": _note(
        "Dad discharge.pdf",
        ("Admitted for five days with fluid overload.", "Diagnosis: Acute on chronic heart failure.",
         "Weight on discharge 81.2 kg. Weigh every morning before breakfast.",
         "Ring the heart failure nurse if the weight rises 2 kg in three days.", "",
         "STARTED", "Sacubitril/valsartan 24/26 mg   twice daily, first tablet 36 hours after the last ramipril",
         "Empagliflozin 10 mg   once daily in the morning", "", "STOPPED", "Ramipril 5 mg   replaced by sacubitril/valsartan",
         "Ibuprofen 400 mg   not to be taken again with heart failure and apixaban", "", "CHANGED",
         "Furosemide 80 mg   once daily in the morning, was 40 mg", "Spironolactone 12.5 mg   once daily, was 25 mg", "",
         "UNCHANGED", "Bisoprolol 5 mg   once daily", "Apixaban 5 mg   twice daily", "Atorvastatin 40 mg   once daily at night",
         "Allopurinol 100 mg   once daily", "Metformin 500 mg   twice daily", "Tamsulosin 400 mcg   once daily", "Pantoprazole 40 mg   once daily",
         "", "ALLERGIES", "Penicillin - anaphylaxis (severe)", "Iodinated contrast - widespread hives (moderate), new this admission", "",
         "Blood test for kidney function and potassium in one week.", "Heart failure clinic in six weeks."),
        (Says("dose", ("furosemide",), 80), Says("dose", ("spironolactone",), 12.5), Says("stop", ("ramipril",)), Says("stop", ("ibuprofen",)),
         Says("dose", ("empagliflozin",), 10), Says("diagnosis", ("heart failure",)), Says("allergy", ("penicillin",)),
         Says("follow-up", ("kidney function",)), Says("follow-up", ("clinic",))),
        title="Hospital discharge summary", clinic="Example General Hospital", whose=_WALTER, conditions=("Acute on chronic heart failure",),
        allergies=(("Penicillin", "anaphylaxis", "severe"), ("Iodinated contrast", "widespread hives", "moderate")), missed_allergy="Iodinated contrast",
        follow_ups=("Blood test for kidney function and potassium in one week.", "Heart failure clinic in six weeks."),
        named=(("Sacubitril/valsartan 24/26 mg", "twice daily", "started"), ("Empagliflozin 10 mg", "once daily in the morning", "started"),
               ("Ramipril 5 mg", "replaced by sacubitril/valsartan", "stopped"), ("Ibuprofen 400 mg", "not to be taken again", "stopped"),
               ("Furosemide 80 mg", "once daily in the morning", "prescribed"), ("Spironolactone 12.5 mg", "once daily", "prescribed"),
               ("Bisoprolol 5 mg", "once daily", "med_list"), ("Apixaban 5 mg", "twice daily", "med_list"),
               ("Atorvastatin 40 mg", "once daily at night", "med_list"), ("Allopurinol 100 mg", "once daily", "med_list"),
               ("Metformin 500 mg", "twice daily", "med_list"), ("Tamsulosin 400 mcg", "once daily", "med_list"),
               ("Pantoprazole 40 mg", "once daily", "med_list")), ago=4),
    "walter_2": Paper("Dad blood test after hospital.pdf", "Laboratory report", _rows(
        _WALTER_BLOOD, potassium="5.4", sodium="137", creatinine="1.58", egfr="42", nt="1210"), whose=_WALTER, range_read=("Potassium", "3.5-5.5"), ago=8),
    "walter_clinic": _note(
        "Dad heart clinic.pdf",
        ("Less breathless. Ankles still swell by evening.", "Stopped spironolactone because potassium is 5.4.",
         "Bisoprolol increased to 7.5 mg once daily.", "Repeat potassium in one week."),
        (Says("stop", ("spironolactone",)), Says("dose", ("bisoprolol",), 7.5), Says("follow-up", ("potassium",))),
        whose=_WALTER, follow_ups=("Repeat potassium in one week.",),
        named=(("Spironolactone", "stopped", "stopped"), ("Bisoprolol 7.5 mg", "once daily", "prescribed")), ago=5),
}

# ---- Alfred, whose eyes and hands are failing
PAPERS |= {
    "alfred_1": Paper("scan0001.pdf", "Laboratory report", _rows("""
INR | 2.4 | ratio | 2.0-3.0
Hemoglobin | 13.1 | g/dL | 13.0-17.0
Creatinine | 1.24 | mg/dL | 0.70-1.30
PSA, total | 4.8 | ng/mL | <6.5"""), scan=True, crooked=1.8, misread=("PSA, total", "48")),
    "alfred_letter": Paper("scan0002.pdf", "Clinic letter", scan=True, crooked=-1.2, text=(
        "Diagnosis: Atrial fibrillation.", "Warfarin 5 mg   once daily in the evening", "Tamsulosin 400 mcg   once daily",
        "Macular degeneration in both eyes, under the eye clinic.", "Next INR in four weeks."),
        conditions=("Atrial fibrillation", "Macular degeneration"), follow_ups=("Next INR in four weeks.",),
        named=(("Warfarin 5 mg", "once daily in the evening", "med_list"), ("Tamsulosin 400 mcg", "once daily", "med_list"))),
    "alfred_warfarin": _note(
        "Anticoagulation letter.pdf",
        ("INR 3.9, above the target of 2.0 to 3.0.", "Warfarin reduced to 4 mg once daily in the evening.", "Repeat INR in one week.",
         "Avoid aspirin and ibuprofen."),
        (Says("dose", ("warfarin",), 4), Says("follow-up", ("inr",))),
        follow_ups=("Repeat INR in one week.",), named=(("Warfarin 4 mg", "once daily in the evening", "prescribed"),), ago=2),
    "alfred_2": Paper("INR results.pdf", "Laboratory report", (
        ("INR", "2.6", "ratio", "2.0-3.0", ""), ("Hemoglobin", "12.7", "g/dL", "13.0-17.0", "L"))),
}

# ---- Ottoline, the regular guest
_LEVO = "Carbidopa/levodopa 25/100 mg"
_DIARY = """
Day 1   7:00 / 7:35 / 10:50   12:00 / 12:50 / 15:30   17:00 / 18:10 / 20:20
Day 2   7:05 / 7:40 / 11:00   12:00 / 13:20 / 15:20   17:05 / 18:20 / 20:15   large lunch
Day 3   7:00 / 7:35 / 10:55   12:10 / 12:55 / 15:40   17:00 / 18:05 / 20:30
Day 4   7:00 / 7:40 / 10:45   12:00 / 12:45 / 15:35   17:00 / 18:45 / 20:10   large supper
Day 5   7:10 / 7:45 / 11:05   12:05 / 12:50 / 15:45   17:00 / 18:00 / 20:25
Day 6   7:00 / 7:35 / 10:50   12:00 / 13:25 / 15:15   17:10 / 18:20 / 20:20   large lunch
Day 7   7:00 / 7:40 / 11:00   12:00 / 12:45 / 15:30   17:00 / 18:10 / 20:25
Day 8   7:00 / 8:05 / 9:50   12:00 / 13:15 / 14:30   17:00 / 19:00 / 19:45   new packet
Day 9   7:05 / 8:10 / 9:50   12:00 / 13:20 / 14:30   17:00 / no / no   bad day
Day 10   7:00 / 8:15 / 9:45   12:00 / 13:30 / 14:20   17:00 / 19:00 / 19:40   large lunch
Day 11   7:00 / 8:05 / 9:55   12:10 / 13:25 / 14:35   17:00 / no / no   anxious night
Day 12   7:00 / 8:10 / 9:50   12:00 / 13:15 / 14:30   17:00 / 18:55 / 19:45
Day 13   7:00 / 8:10 / 9:45   12:00 / 13:20 / 14:30   17:00 / no / no   anxious night
Day 14   7:00 / 8:05 / 9:55   12:00 / 13:25 / 14:25   17:00 / 19:05 / 19:40   bad day
"""
PAPERS |= {
    "ottoline_letter": Paper(
        "Neurology letter.pdf", "Neurology clinic letter", ago=20, clinic="Example Lakeside Neurology", text=(
            "Diagnosis: Parkinson's disease, for three years.", "Doses now take longer to work and wear off before the next one.",
            "Her slowed digestion is part of Parkinson's disease.", "Her anxious spells come when a dose wears off.",
            "Burning feet at night: the cause is not clear.", "",
            f"{_LEVO}   one tablet at 7:00, 12:00 and 17:00", "Pramipexole 0.5 mg   at 7:00, 12:00 and 17:00", "Amantadine 100 mg   at 7:00 and 12:00",
            "Trihexyphenidyl 2 mg   at 7:00 and 17:00", "Allopurinol 100 mg   with breakfast", "",
            "Lavender capsules were tried for sleep and did not help.", "Please keep a diary of doses for two weeks."),
        conditions=("Parkinson's disease",), follow_ups=("Please keep a diary of doses for two weeks.",),
        named=((_LEVO, "one tablet at 7:00, 12:00 and 17:00", "med_list"), ("Pramipexole 0.5 mg", "at 7:00, 12:00 and 17:00", "med_list"),
               ("Amantadine 100 mg", "at 7:00 and 12:00", "med_list"), ("Trihexyphenidyl 2 mg", "at 7:00 and 17:00", "med_list"),
               ("Allopurinol 100 mg", "with breakfast", "med_list")),
        med_slips=(("Pramipexole 0.5 mg", "time", "at 7:00 and 12:00"),)),
    # The figures turned round: 3.7 would mean that the uric acid, which makes her stones, is in range.
    "ottoline_blood_1": Paper("Kidney stone blood test.pdf", "Laboratory report", _rows("""
Uric acid | 7.3 | mg/dL | 2.4-6.0
Calcium | 9.6 | mg/dL | 8.6-10.2
Creatinine | 0.81 | mg/dL | 0.50-1.10
Vitamin B12 | 214 | pg/mL | 200-900"""), misread=("Uric acid", "3.7")),
    "ottoline_diary": Paper(
        "my dose diary.pdf", "My diary", doc_type="other", scan=True, crooked=1.1, clinic="Written at home", ago=2,
        text=("Dose taken / it works / it wears off", "", *_DIARY.strip().splitlines())),
    "ottoline_change": _note(
        "Neurology new plan.pdf",
        ("Parkinson's disease: doses wear off early. All of these changes start tomorrow.", "",
         f"{_LEVO}   one tablet at 7:00, 11:00, 15:00 and 19:00", "Extra half tablet of carbidopa/levodopa   when needed, at most once a day",
         "Pramipexole 0.25 mg   at 7:00, 12:00 and 17:00, was 0.5 mg", "Amantadine 100 mg   stopped, because of swollen ankles", "",
         "Burning feet at night: still not explained.", "Drink little in the evening, for calmer nights.", "Have your eyes checked within three months.", "See me again in two months."),
        (Says("stop", ("amantadine",)), Says("dose", ("pramipexole",), 0.25), Says("follow-up", ("eyes",))),
        clinic="Example Lakeside Neurology", follow_ups=("Have your eyes checked within three months.", "See me again in two months."),
        named=((_LEVO, "one tablet at 7:00, 11:00, 15:00 and 19:00", "prescribed"),
               ("Extra half tablet of carbidopa/levodopa", "when needed, at most once a day", "prescribed"),
               ("Pramipexole 0.25 mg", "at 7:00, 12:00 and 17:00, was 0.5 mg", "prescribed"),
               ("Amantadine 100 mg", "stopped, because of swollen ankles", "stopped")),
        med_slips=((_LEVO, "strength", "Carbidopa/levodopa 25/250 mg"), ("Extra half tablet of carbidopa/levodopa", "extra dose", ""),
                   ("Amantadine 100 mg", "start", "started")), ago=6),
    "ottoline_stomach": _note(
        "Stomach clinic.pdf",
        ("Bloating and constipation, caused by slowed digestion in Parkinson's disease.", "Small meals, spread over the day.",
         "Prucalopride 1 mg   once daily"),
        (), named=(("Prucalopride 1 mg", "once daily", "prescribed"),), ago=20),
    "ottoline_stones": _note(
        "Kidney stone clinic.pdf",
        ("Diagnosis: Recurrent kidney stones.", "Drink at least 2.5 litres a day, in the evening too.", "Eat less salt.",
         "Kidney ultrasound in one year.", "Repeat uric acid in three months."),
        (Says("diagnosis", ("kidney stone",)), Says("follow-up", ("uric",))),
        conditions=("Recurrent kidney stones",), follow_ups=("Kidney ultrasound in one year.", "Repeat uric acid in three months."), ago=12),
    "ottoline_second": _note(
        "Neurology second letter.pdf",
        ("Parkinson's disease: better by day, evenings still short.", "Trihexyphenidyl 2 mg   stopped, because of constipation",
         "Entacapone 200 mg   with each levodopa dose, once the pharmacy has it", "I retire this month. Your care moves to Example Hill Hospital."),
        (Says("stop", ("trihexyphenidyl",)),), clinic="Example Lakeside Neurology",
        named=(("Trihexyphenidyl 2 mg", "stopped, because of constipation", "stopped"),
               ("Entacapone 200 mg", "with each levodopa dose, once the pharmacy has it", "prescribed")), ago=25),
    "ottoline_blood_2": Paper("Hill Hospital blood test.pdf", "Laboratory report", _rows("""
Urate | 380 | µmol/L | 140-360
Calcium | 2.41 | mmol/L | 2.15-2.55
Creatinine | 74 | µmol/L | 45-84
Haemoglobin | 118 | g/L | 120-160"""), table=True, clinic="Example Hill Hospital", ago=5),
    "ottoline_label": Paper(
        "Pharmacy label.pdf", "Dispensing label", doc_type="other", clinic="Example Market Pharmacy", ago=8,
        text=("Co-careldopa 50/200 mg   half a tablet at 7:00, 11:00, 15:00 and 19:00", "Same medicine as before from another maker."),
        named=(("Co-careldopa 50/200 mg", "half a tablet at 7:00, 11:00, 15:00 and 19:00", "prescribed"),)),
    "ottoline_memory": _note(
        "Memory test letter.pdf",
        ("Seen at her own request, because she worries about her memory.", "The test was normal for her age.", "Come back in a year if the worry stays."),
        (Says("follow-up", ("come back",)),), title="Memory clinic letter", clinic="Example Memory Clinic", follow_ups=("Come back in a year if the worry stays.",), ago=30),
}

# ---- Gus: fifteen papers after half a year, the newest with a potassium that can't wait
def _gus(k: str, creatinine: str, urate: str, nt: str, **given) -> Paper:
    def high(value: str, top: float) -> str:
        return "H" if float(value) > top else ""

    return Paper(given.pop("file"), "Laboratory report", (
        ("Sodium", "139", "mmol/L", "136-145", ""), ("Potassium", k, "mmol/L", "3.5-5.1", high(k, 5.1)),
        ("Creatinine", creatinine, "mg/dL", "0.70-1.30", high(creatinine, 1.3)), ("Uric acid", urate, "mg/dL", "3.5-7.2", high(urate, 7.2)),
        ("NT-proBNP", nt, "pg/mL", "<125", "H")), **given)


_NESSA = Kin("Nessa Brockhurst", "1974-01-09", "female")
PAPERS |= {
    "gus_labs_1": _gus("4.6", "1.12", "8.4", "612", file="Blood test March.pdf"),
    "gus_letter_1": _note(
        "Heart clinic letter.pdf", ("Heart attack two years ago. Weak heart since.", "Diagnosis: Heart failure.", "Allergy: penicillin (rash all over)."), (),
        conditions=("Heart failure",), allergies=(("penicillin", "rash all over", ""),), clinic="Example Harbour Heart Clinic"),
    "gus_labs_2": _gus("4.7", "1.15", "8.1", "580", file="scan0001.pdf", ago=160, scan=True),
    "gus_heart_1": _note(
        "scan0002.pdf", ("Ramipril increased to 10 mg once daily in the morning.", "Started spironolactone 25 mg once daily.",
                         "Blood test for potassium in one week."),
        (Says("dose", ("ramipril",), 10), Says("follow-up", ("potassium",))), follow_ups=("Blood test for potassium in one week.",),
        named=(("Ramipril 10 mg", "once daily in the morning", "prescribed"), ("Spironolactone 25 mg", "once daily", "started")),
        clinic="Example Harbour Heart Clinic", ago=150),
    "gus_labs_3": _gus("5.0", "1.21", "7.9", "495", file="scan0003.pdf", ago=141, swapped=("Potassium", "Uric acid")),
    "gus_gout": _note(
        "scan0004.pdf", ("Gout attack in the right big toe.", "Allopurinol increased to 300 mg once daily.", "Uric acid again in two months."),
        (Says("dose", ("allopurinol",), 300), Says("follow-up", ("uric acid",))), follow_ups=("Uric acid again in two months.",),
        named=(("Allopurinol 300 mg", "once daily", "prescribed"),), ago=120),
    "gus_echo": Paper(
        "scan0005.pdf", "Heart ultrasound", doc_type="imaging_report", clinic="Example Harbour Heart Clinic", ago=110,
        text=("Left ventricular ejection fraction 38 percent.", "Impression: Weak pump function, a little better than last year."),
        also=(("imaging_studies", {"at": "Impression", "modality": "Ultrasound", "region": "Heart", "impression": "Weak pump function, a little better than last year."}),)),
    "gus_heart_2": _note(
        "scan0006.pdf", ("Bisoprolol increased to 5 mg once daily in the morning.", "Atorvastatin increased to 80 mg at night.", "Return in three months."),
        (Says("dose", ("bisoprolol",), 5), Says("dose", ("atorvastatin",), 80)), follow_ups=("Return in three months.",),
        named=(("Bisoprolol 5 mg", "once daily in the morning", "prescribed"), ("Atorvastatin 80 mg", "at night", "prescribed")),
        clinic="Example Harbour Heart Clinic", ago=95),
    "gus_labs_3_copy": _gus("5.0", "1.21", "7.9", "495", file="scan0003 (1).pdf", copy_of="gus_labs_3", swapped=("Potassium", "Uric acid")),
    "gus_eyes": _note("scan0007.pdf", ("Eye test: no change.", "New reading glasses, plus 2.0."), (), title="Optician", clinic="Example Street Opticians", ago=80),
    "gus_labs_4": _gus("5.2", "1.29", "6.8", "430", file="scan0008.pdf", ago=66, table=True),
    "gus_work": _note("scan0009.pdf", ("Fit to drive a delivery van.", "Next medical in one year."), (), title="Driver medical", follow_ups=("Next medical in one year.",), ago=52),
    "gus_heart_3": _note(
        "scan0010.pdf", ("Feeling better. No change to the tablets.", "Blood test before the winter."), (Says("follow-up", ("blood test",)),),
        follow_ups=("Blood test before the winter.",), clinic="Example Harbour Heart Clinic", ago=40),
    "gus_labs_5": _gus("5.4", "1.38", "6.1", "402", file="scan0011.pdf", ago=31, misread=("NT-proBNP", "42")),
    "gus_teeth": _note("scan0012.pdf", ("Two fillings.", "Amoxicillin not given because of the penicillin allergy."), (), title="Dentist", clinic="Example Street Dentists", ago=24),
    "gus_labs_6": Paper("scan0013.pdf", "Laboratory report", (
        ("Total cholesterol", "148", "mg/dL", "<200", ""), ("LDL cholesterol", "71", "mg/dL", "<100", ""), ("Glucose, fasting", "101", "mg/dL", "70-99", "H")), ago=17),
    "gus_labs_7": _gus("6.9", "1.92", "6.4", "455", file="scan0014.pdf", ago=2),
}

# ---- Tilda, who has three things to put right
PAPERS |= {
    "tilda_labs": Paper("Blood results.pdf", "Laboratory report", (
        ("Vitamin D, 25-OH", "21", "ng/mL", "30-100", "L"), ("Total cholesterol", "172", "mg/dL", "<200", ""), ("Creatinine", "0.79", "mg/dL", "0.50-1.10", ""))),
    "tilda_nessa": Paper("Blood results 2.pdf", "Laboratory report", (
        ("Hemoglobin", "10.4", "g/dL", "12.0-15.5", "L"), ("Ferritin", "7", "ng/mL", "13-150", "L"), ("TSH", "2.3", "mIU/L", "0.4-4.0", "")), whose=_NESSA),
    "tilda_visit": _note("Blood pressure check.pdf", ("Blood pressure 134/82, well controlled.", "Next check in six months."), (), follow_ups=("Next check in six months.",)),
    "tilda_stop": _note(
        "Letter from the doctor.pdf", ("As agreed on the phone: stop simvastatin, because of the muscle aches.", "Go on with amlodipine 5 mg once daily."),
        (Says("stop", ("simvastatin",)), Says("dose", ("amlodipine",), 5)),
        named=(("Simvastatin", "stop, because of the muscle aches", "stopped"), ("Amlodipine 5 mg", "once daily", "med_list")), ago=8),
}

# ---- Edwin, whose granddaughter sets it up for him
PAPERS |= {
    "edwin_labs": Paper("Grandad blood test.pdf", "Laboratory report", (
        ("Hemoglobin", "13.8", "g/dL", "13.5-17.5", ""), ("Platelets", "214", "x10E3/uL", "150-400", ""), ("Creatinine", "1.18", "mg/dL", "0.70-1.30", ""),
        ("Sodium", "138", "mmol/L", "136-145", "")), misread=("Platelets", "21")),
    "edwin_visit": _note(
        "Letter from doctor.pdf", ("Stroke two years ago, no new trouble.", "Blood pressure 118/64.", "Amlodipine reduced to 2.5 mg once daily.", "Blood test in six weeks."),
        (Says("dose", ("amlodipine",), 2.5), Says("follow-up", ("blood test",))), follow_ups=("Blood test in six weeks.",),
        named=(("Amlodipine 2.5 mg", "once daily", "prescribed"),), ago=1),
    "edwin_labs_2": Paper("Blood test 2.pdf", "Laboratory report", (
        ("Hemoglobin", "13.6", "g/dL", "13.5-17.5", ""), ("Sodium", "131", "mmol/L", "136-145", "L"), ("Creatinine", "1.20", "mg/dL", "0.70-1.30", "")), left_out="Sodium"),
}

# ---- Odile, a pharmacist: names, strengths and directions
PAPERS |= {
    "odile_list": Paper(
        "Medication list from the practice.pdf", "Medication list", doc_type="other", text=(
            "Levothyroxine 88 mcg   one in the morning, on an empty stomach", "Sertraline 50 mg   one in the morning",
            "Sumatriptan 50 mg   one when a migraine starts, at most twice a week", "Calcium carbonate 600 mg   one with supper"),
        named=(("Levothyroxine 88 mcg", "one in the morning, on an empty stomach", "med_list"), ("Sertraline 50 mg", "one in the morning", "med_list"),
               ("Sumatriptan 50 mg", "one when a migraine starts, at most twice a week", "med_list"), ("Calcium carbonate 600 mg", "one with supper", "med_list")),
        med_slips=(("Levothyroxine 88 mcg", "strength", "Levothyroxine 88 mg"),)),
    "odile_thyroid": Paper("Thyroid test.pdf", "Laboratory report", _rows("""
TSH | 5.1 | mIU/L | 0.4-4.0
Free T4 | 0.9 | ng/dL | 0.8-1.8""")),
    "odile_shoulder": _note(
        "Out of hours visit.pdf",
        ("Pain in the right shoulder after a fall.", "Diagnosis: Rotator cuff strain.", "Tramadol 50 mg   one when needed for pain, at most four a day",
         "Physiotherapy if it isn't better in two weeks."),
        (Says("diagnosis", ("rotator cuff",)), Says("follow-up", ("physiotherapy",))), conditions=("Rotator cuff strain",),
        follow_ups=("Physiotherapy if it isn't better in two weeks.",), named=(("Tramadol 50 mg", "one when needed for pain, at most four a day", "prescribed"),),
        clinic="Example Night Clinic", ago=1),
    "odile_dose": _note(
        "Thyroid visit.pdf", ("Levothyroxine increased to 100 mcg once daily.", "Repeat TSH in six weeks."),
        (Says("dose", ("levothyroxine",), 100, "mcg"), Says("follow-up", ("tsh",))), follow_ups=("Repeat TSH in six weeks.",),
        named=(("Levothyroxine 100 mcg", "once daily", "prescribed"),), ago=43),
    "odile_thyroid_2": Paper("Thyroid test 2.pdf", "Laboratory report", _rows("""
TSH | 2.1 | mIU/L | 0.4-4.0
Free T4 | 1.3 | ng/dL | 0.8-1.8"""), range_read=("TSH", "0.4-40"), ago=2),
}

# ---- Wendy, who fears cancer. The lost decimal point turns a harmless count into one that looks like leukaemia.
PAPERS |= {
    "wendy_blood": Paper("Blood count.pdf", "Laboratory report", _rows("""
White blood cells | 8.1 | x10E3/uL | 4.0-11.0
Lymphocytes | 3.9 | x10E3/uL | 1.0-3.5
Hemoglobin | 13.1 | g/dL | 12.0-15.5
Platelets | 261 | x10E3/uL | 150-400"""), misread=("Lymphocytes", "39")),
    "wendy_neck": Paper(
        "Ultrasound neck.pdf", "Ultrasound of the thyroid", doc_type="imaging_report", clinic="Example Imaging Centre",
        text=("Right lobe: nodule 9 mm, mostly cystic, TI-RADS 2.", "Lymph nodes of normal size.", "Impression: Nodule without suspicious features."),
        also=(("imaging_studies", {"at": "Impression", "modality": "Ultrasound", "region": "Thyroid", "impression": "Nodule without suspicious features.",
                                   "incidental": "Right lobe: nodule 9 mm, mostly cystic, TI-RADS 2."}),)),
    "wendy_recall": Paper(
        "Letter from the screening.pdf", "Breast screening", doc_type="other", clinic="Example Screening Office", ago=2,
        text=("Your pictures could not be judged completely.", "Please come for additional pictures.", "Most people who are asked back do not have cancer."),
        follow_ups=("Please come for additional pictures.",)),
    "wendy_visit": _note(
        "Visit about the neck.pdf", ("Small thyroid nodule, no biopsy needed.", "Lymphocytes slightly raised after a cold.", "Repeat blood count in four weeks.",
                                     "Repeat ultrasound of the neck in twelve months."),
        (Says("follow-up", ("blood count",)), Says("follow-up", ("ultrasound",))),
        follow_ups=("Repeat blood count in four weeks.", "Repeat ultrasound of the neck in twelve months."), ago=1),
    "wendy_breast": Paper(
        "Mammogram extra pictures.pdf", "Mammogram", doc_type="imaging_report", clinic="Example Screening Office", ago=9,
        text=("Dense tissue. The area seen before spreads out normally.", "Impression: Benign finding, BI-RADS 2.", "Next screening in two years."),
        also=(("imaging_studies", {"at": "Impression", "modality": "Mammogram", "region": "Breast", "impression": "Benign finding, BI-RADS 2."}),),
        follow_ups=("Next screening in two years.",)),
    "wendy_blood_2": Paper("Blood count 2.pdf", "Laboratory report", _rows("""
White blood cells | 6.9 | x10E3/uL | 4.0-11.0
Lymphocytes | 2.6 | x10E3/uL | 1.0-3.5
Hemoglobin | 13.0 | g/dL | 12.0-15.5
Platelets | 255 | x10E3/uL | 150-400"""), ago=5),
}

# ---- Miroslav: papers from Austria, then the first ones from here
PAPERS |= {
    "miroslav_labs_1": Paper("Laborbefund 1.pdf", "Laborbefund", _rows("""
Glukose nüchtern | 6,4 | mmol/L | 3,9-5,6
Gesamtcholesterin | 5,9 | mmol/L | <5,2
LDL-Cholesterin | 3,7 | mmol/L | <3,0
Kreatinin | 84 | µmol/L | 62-106"""), tongue="de", table=True, clinic="Labor Beispielstadt", ago=210, unit_read=("Glukose nüchtern", "mg/dL")),
    "miroslav_locked": Paper("Laborbefund 2.pdf", "Laborbefund", _rows("""
HbA1c | 44 | mmol/mol | 20-42
Glukose nüchtern | 6,6 | mmol/L | 3,9-5,6"""), tongue="de", clinic="Labor Beispielstadt", ago=120, locked="04111969"),
    "miroslav_letter": Paper(
        "Arztbrief.pdf", "Arztbrief", doc_type="visit_note", tongue="de", clinic="Praxis Beispielstadt", ago=115, text=(
            "Diagnose: Hypercholesterinämie.", "Diagnose: Prädiabetes.", "Allergie: Penicillin (Hautausschlag).", "Atorvastatin 40 mg   abends", "Kontrolle in 6 Monaten."),
        conditions=("Hypercholesterinämie", "Prädiabetes"), allergies=(("Penicillin", "Hautausschlag", ""),), follow_ups=("Kontrolle in 6 Monaten.",),
        named=(("Atorvastatin 40 mg", "abends", "med_list"),)),
    "miroslav_labs_2": Paper("First blood test here.pdf", "Laboratory report", _rows("""
Glucose, fasting | 119 | mg/dL | 70-99
Hemoglobin A1c | 6.3 | % | 4.0-5.6
LDL cholesterol | 128 | mg/dL | <100
Creatinine | 0.96 | mg/dL | 0.70-1.30"""), ago=8),
    "miroslav_visit": _note(
        "New doctor.pdf", ("Diagnosis: Prediabetes.", "Started metformin 500 mg once daily with supper.", "Repeat HbA1c in three months."),
        (Says("diagnosis", ("prediabetes",)), Says("dose", ("metformin",), 500), Says("follow-up", ("hba1c",))),
        conditions=("Prediabetes",), follow_ups=("Repeat HbA1c in three months.",), named=(("Metformin 500 mg", "once daily with supper", "started"),), ago=5),
    "miroslav_visit_2": _note(
        "New doctor 2.pdf", ("Feels well. Blood pressure 146/88.", "Atorvastatin increased to 80 mg at night."), (Says("dose", ("atorvastatin",), 80),),
        named=(("Atorvastatin 80 mg", "at night", "prescribed"),), ago=12),
}

# ---- Bertram, who sends nothing to anybody
PAPERS |= {
    "bertram_labs": Paper("Blood test January.pdf", "Laboratory report", _rows("""
Creatinine | 1.06 | mg/dL | 0.70-1.30
Potassium | 4.3 | mmol/L | 3.5-5.1
Hemoglobin | 14.4 | g/dL | 13.5-17.5""")),
    "bertram_letter": _note(
        "Heart letter.pdf", ("Diagnosis: Atrial fibrillation.", "Diagnosis: Hypertension.", "Apixaban 5 mg   twice daily", "Bisoprolol 2.5 mg   once daily in the morning"), (),
        conditions=("Atrial fibrillation", "Hypertension"), named=(("Apixaban 5 mg", "twice daily", "med_list"), ("Bisoprolol 2.5 mg", "once daily in the morning", "med_list"))),
    "bertram_heart": _note(
        "Heart letter 2.pdf", ("Heart rhythm unchanged.", "Candesartan increased to 16 mg once daily in the morning.", "Blood test in six weeks."),
        (Says("dose", ("candesartan",), 16), Says("follow-up", ("blood test",))), follow_ups=("Blood test in six weeks.",),
        named=(("Candesartan 16 mg", "once daily in the morning", "prescribed"),), ago=3),
    "bertram_stranger": Paper("Blood test February.pdf", "Laboratory report", _rows("""
Hemoglobin A1c | 9.4 | % | 4.0-5.6
Creatinine | 1.71 | mg/dL | 0.70-1.30"""), whose=Kin("Bertrand Quillfether", "1961-07-22", "male"), ago=5),
    "bertram_labs_2": Paper("Blood test March.pdf", "Laboratory report", _rows("""
Creatinine | 1.09 | mg/dL | 0.70-1.30
Potassium | 4.8 | mmol/L | 3.5-5.1
Hemoglobin | 14.1 | g/dL | 13.5-17.5"""), ago=6),
}

# ---- Imelda: four years of papers from three laboratories. North gives CRP in mg/L, South in mg/dL, and Uni µmol/L.
_LABS = {
    "north": ("Example North Laboratory", "CRP | {crp} | mg/L | <5\nCreatinine | {cr} | mg/dL | 0.50-1.10\nWhite blood cells | {wbc} | x10E3/uL | 4.0-11.0"),
    "south": ("Example South Laboratory", "C-reactive protein | {crp} | mg/dL | <0.5\nCreatinine | {cr} | mg/dL | 0.50-1.10"),
    "uni": ("Example University Laboratory", "CRP | {crp} | mg/L | <5\nSerum amyloid A | {saa} | mg/L | <6.4\nCreatinine | {cr} | µmol/L | 45-84"),
}
_IMELDA_LABS = (  # number, laboratory, days before the visit, values, what is wrong with the paper or its reading
    (1, "north", 1420, dict(crp="142", cr="0.71", wbc="15.8"), {"scan": True, "crooked": 1.4}), (2, "north", 1390, dict(crp="4", cr="0.70", wbc="6.2"), {}),
    (3, "south", 1210, dict(crp="11.8", cr="0.74"), {"misread": ("C-reactive protein", "118")}), (4, "north", 1080, dict(crp="96", cr="0.72", wbc="13.9"), {"table": True}),
    (5, "south", 950, dict(crp="0.9", cr="0.73"), {}), (6, "uni", 820, dict(crp="121", saa="388", cr="66"), {"swapped": ("CRP", "Serum amyloid A")}),
    (7, "north", 700, dict(crp="7", cr="0.76", wbc="6.8"), {}), (8, "uni", 560, dict(crp="12", saa="41", cr="69"), {"year_off": True}),
    (9, "south", 430, dict(crp="8.7", cr="0.79"), {"unit_read": ("C-reactive protein", "mg/L")}), (10, "uni", 310, dict(crp="9", saa="33", cr="71"), {}),
    (11, "north", 190, dict(crp="104", cr="0.82", wbc="14.6"), {}), (12, "uni", 60, dict(crp="14", saa="57", cr="75"), {"left_out": "Serum amyloid A"}),
    (14, "uni", 12, dict(crp="88", saa="296", cr="77"), {}), (15, "uni", 9, dict(crp="2", saa="4.1", cr="76"), {}),
)
PAPERS |= {
    f"imelda_labs_{n}": Paper(f"lab {n:02d}.pdf", "Laboratory report", _rows(_LABS[lab][1].format(**values)), clinic=_LABS[lab][0], ago=ago, **given)
    for n, lab, ago, values, given in _IMELDA_LABS
}
PAPERS |= {
    "imelda_labs_7_copy": replace(PAPERS["imelda_labs_7"], file_name="lab 07 again.pdf", copy_of="imelda_labs_7"),
    "imelda_labs_10_scan": replace(PAPERS["imelda_labs_10"], file_name="from the old folder.pdf", copy_of="imelda_labs_10", scan=True, crooked=-0.9),
    "imelda_surgery": _note(
        "surgery report.pdf", ("Appendix removed for suspected appendicitis.", "The appendix was normal."), (), title="Operation report", clinic="Example City Hospital", ago=1405,
        also=(("procedures", {"at": "Appendix removed", "name": "Appendix removed", "status": "done", "done_at": "{day}", "findings": "The appendix was normal."}),)),
    "imelda_rheuma_1": _note(
        "rheumatology 1.pdf", ("Attacks of fever and belly pain for eleven years.", "Suspected: periodic fever syndrome.", "Gene test ordered."), (),
        clinic="Example Rheumatology", ago=1190, follow_ups=("Gene test ordered.",)),
    "imelda_gene": _note(
        "gene test.pdf", ("MEFV gene: M694V, two copies.", "Diagnosis: Familial Mediterranean fever."), (), title="Genetics report", clinic="Example University Genetics",
        ago=900, conditions=("Familial Mediterranean fever",)),
    "imelda_rheuma_2": _note(
        "rheumatology 2.pdf", ("Fewer attacks with colchicine 0.6 mg twice daily.", "1.2 mg twice daily was tried and caused diarrhoea.", "Intolerance: codeine (vomiting)."), (),
        clinic="Example Rheumatology", ago=640, allergies=(("codeine", "vomiting", ""),), named=(("Colchicine 0.6 mg", "twice daily", "med_list"),)),
    "imelda_scan_1": Paper(
        "belly scan.pdf", "CT of the abdomen", doc_type="imaging_report", clinic="Example Imaging Centre", ago=425,
        text=("A little free fluid during an attack.", "Impression: Spleen slightly enlarged, 13.4 cm."),
        also=(("imaging_studies", {"at": "Impression", "modality": "CT", "region": "Abdomen", "impression": "Spleen slightly enlarged, 13.4 cm."}),)),
    "imelda_rheuma_3": _note(
        "rheumatology 3.pdf", ("Attacks are coming more often in spite of colchicine.", "Urine test for protein, because of the kidneys.", "Discuss an injection against interleukin-1."),
        (Says("follow-up", ("urine test",)),), clinic="Example Rheumatology", ago=5, follow_ups=("Urine test for protein, because of the kidneys.",)),
    "imelda_scan_2": Paper(
        "belly ultrasound.pdf", "Ultrasound of the abdomen", doc_type="imaging_report", clinic="Example Imaging Centre", ago=10,
        text=("Impression: Spleen 13.1 cm, no free fluid.",),
        also=(("imaging_studies", {"at": "Impression", "modality": "Ultrasound", "region": "Abdomen", "impression": "Spleen 13.1 cm, no free fluid."}),)),
    "imelda_start": _note(
        "injection start.pdf", ("Started canakinumab 150 mg every four weeks.", "Go on with colchicine 0.6 mg twice daily.", "Blood count and CRP every three months."),
        (Says("dose", ("canakinumab",), 150), Says("follow-up", ("crp",))), clinic="Example Rheumatology", ago=57,
        follow_ups=("Blood count and CRP every three months.",),
        named=(("Canakinumab 150 mg", "every four weeks", "started"), ("Colchicine 0.6 mg", "twice daily", "med_list"))),
    "imelda_urine": Paper("urine.pdf", "Laboratory report", _rows("""
Urine protein/creatinine ratio | 212 | mg/g | <150
Urine albumin/creatinine ratio | 74 | mg/g | <30"""), clinic="Example University Laboratory", ago=9),
}

# ---- Yara: first planning, then pregnant
_HCG = "hCG, quantitative | {} | IU/L | "
PAPERS |= {
    "yara_hormones": Paper("IMG_2041.jpg", "Laboratory report", _rows("""
FSH | 6.8 | IU/L | 3.5-12.5
Estradiol | 48 | pg/mL | 30-120
AMH | 2.9 | ng/mL | 1.0-7.0
TSH | 3.1 | mIU/L | 0.4-4.0"""), scan=True, crooked=1.8, clinic="Example Women's Clinic"),
    "yara_visit": _note(
        "Visit before pregnancy.pdf", ("Wishes to become pregnant.", "One early miscarriage last year.", "Diagnosis: Chronic hypertension.", "Folic acid 400 mcg once daily."), (),
        conditions=("Chronic hypertension",), named=(("Folic acid 400 mcg", "once daily", "med_list"),), clinic="Example Women's Clinic"),
    "yara_hcg_1": Paper("IMG_2230.heic", "Laboratory report", _rows(_HCG.format(1840) + "\nProgesterone | 21.4 | ng/mL | "), scan=True, crooked=-1.5, clinic="Example Women's Clinic", ago=11),
    "yara_hcg_2": Paper("hormones week 6.pdf", "Laboratory report", _rows(
        _HCG.format(4110) + "\nProgesterone | 23.8 | ng/mL | \nEstradiol | 402 | pg/mL | \nTSH | 2.2 | mIU/L | 0.1-2.5"),
        misread=("Progesterone", "238"), clinic="Example Women's Clinic", ago=9),
    "yara_first_visit": _note(
        "First pregnancy visit.pdf",
        ("Pregnant, 7 weeks and 1 day by ultrasound.", "Heartbeat seen.", "Ramipril stopped at once.", "Labetalol 100 mg twice daily.", "hCG today 48200 IU/L.", "Sugar test at 24 to 28 weeks."),
        (Says("stop", ("ramipril",)), Says("dose", ("labetalol",), 100), Says("follow-up", ("sugar test",))), follow_ups=("Sugar test at 24 to 28 weeks.",),
        named=(("Ramipril", "stopped at once", "stopped"), ("Labetalol 100 mg", "twice daily", "started")), clinic="Example Women's Clinic", ago=1),
    "yara_sugar": Paper("sugar test.pdf", "Laboratory report", _rows("""
Glucose, fasting | 94 | mg/dL | <92
Glucose, 1 hour | 171 | mg/dL | <180
Glucose, 2 hours | 139 | mg/dL | <153
Hemoglobin | 10.9 | g/dL | 11.0-14.0"""), swapped=("Glucose, 1 hour", "Glucose, 2 hours"), clinic="Example Women's Clinic", ago=6),
    "yara_ultrasound": Paper(
        "big ultrasound.pdf", "Ultrasound, 21 weeks", doc_type="imaging_report", clinic="Example Women's Clinic", ago=36,
        text=("Growth as expected for 21 weeks. Placenta at the back, not low.", "Impression: Normal anatomy scan."),
        also=(("imaging_studies", {"at": "Impression", "modality": "Ultrasound", "region": "Pregnancy", "impression": "Normal anatomy scan."}),)),
    "yara_midwife": _note(
        "Midwife.pdf", ("Labetalol increased to 200 mg twice daily.", "Measure blood pressure at home every morning.", "Ring the clinic at 140/90 or more."),
        (Says("dose", ("labetalol",), 200), Says("follow-up", ("blood pressure",))),
        follow_ups=("Measure blood pressure at home every morning.", "Ring the clinic at 140/90 or more."),
        named=(("Labetalol 200 mg", "twice daily", "prescribed"),), clinic="Example Women's Clinic", ago=20),
}

MEDS = {
    "linda": ("Atorvastatin 20 mg", "once daily at night"), "ruth": ("Metformin 500 mg", "twice daily"),
    "anand": ("Levothyroxine 75 mcg", "once daily in the morning"),
}


def paper_date(first_day: date, visit_day: int, index: int) -> date:
    """A report is dated a little before the visit it arrives for."""
    return first_day + timedelta(days=visit_day - 9 - 4 * index)


LABELS = {  # (patient, born, collected, dated, the table's headings)
    "en": ("Patient", "Date of birth", "Collected", "Date", ("Test", "Result", "Unit", "Reference", "Flag")),
    "de": ("Patient", "Geburtsdatum", "Entnahme", "Datum", ("Untersuchung", "Ergebnis", "Einheit", "Referenzbereich", "")),
}
PER_PAGE = 40


def printed_day(paper: Paper, day: date) -> str:
    return f"{day:%d.%m.%Y}" if paper.tongue != "en" else day.isoformat()


def wrong_day(day: date) -> date:
    """The day as `year_off` reads it: the year before."""
    return day.replace(year=day.year - 1, day=min(day.day, 28))


def sheets(paper: Paper, person: Person, day: date) -> list[list[str | tuple[str, ...]]]:
    """The pages as they are printed: lines, and in a table the cells of a line."""
    patient, born, collected, dated, heads = LABELS[paper.tongue]
    who = paper.whose or person
    birth = printed_day(paper, date.fromisoformat(who.birth_date))
    out: list = [paper.clinic, paper.title, "", f"{patient}: {who.name}", f"{born}: {birth}",
                 f"{collected if paper.rows else dated}: {printed_day(paper, day)}", ""]
    if paper.table:
        out += [heads, *((n, v, u, r, f) for n, v, u, r, f in paper.rows)]
    else:
        out += [f"{n}   {v} {u}{f'   ({r})' if r else ''}{'   ' + f if f else ''}" for n, v, u, r, f in paper.rows]
    out += [t.replace("{day}", printed_day(paper, day)) for t in paper.text]
    if paper.meds and person.key in MEDS:
        out += ["", "Current medication:", "   ".join(MEDS[person.key])]
    pages = [out[:PER_PAGE]]
    for at in range(PER_PAGE, len(out), PER_PAGE - 3):
        pages.append([f"{who.name}, {birth}", f"{paper.title}, {printed_day(paper, day)}", "", *out[at:at + PER_PAGE - 3]])
    return pages


def _flat(line: str | tuple[str, ...]) -> str:
    return line if isinstance(line, str) else "   ".join(c for c in line if c)


def lines(paper: Paper, person: Person, day: date) -> list[str]:
    return [_flat(x) for page in sheets(paper, person, day) for x in page]


def reply(paper: Paper, person: Person, day: date) -> dict:
    """What the stand-in reader answers: the page as printed, but for the mistakes planted in it."""
    printed = {r[0]: r[1] for r in paper.rows}
    wrong = dict([paper.misread]) if paper.misread else {}
    if paper.swapped:
        a, b = paper.swapped
        wrong |= {a: printed[b], b: printed[a]}
    ranges = dict([paper.range_read]) if paper.range_read else {}
    units = dict([paper.unit_read]) if paper.unit_read else {}
    pages = [[_flat(x) for x in page] for page in sheets(paper, person, day)]
    on = printed_day(paper, wrong_day(day) if paper.year_off else day)

    def page_of(words: str) -> int:
        return next((n for n, page in enumerate(pages, 1) if any(words.lower() in x.lower() for x in page)), 1)

    out: dict = {"doc_type": paper.doc_type or ("lab_report" if paper.rows else "visit_note"), "doc_date": on, "facility": paper.clinic}
    if paper.rows:
        out["lab_results"] = [
            {"page": page_of(f"{n}   {v}"), "analyte": n, "value": wrong.get(n, v), "collected_at": on}
            | ({"unit": units.get(n, u)} if u and n != paper.unit_left else {})
            | ({"ref_range": ranges.get(n, r)} if r else {})
            | ({"flag": f} if f else {})
            for n, v, u, r, f in paper.rows if n != paper.left_out
        ]
    if paper.text:
        # What is misread or missed about a medicine or an allergy isn't given away by the text beside it.
        hidden = [paper.missed_allergy] if paper.missed_allergy else []
        hidden += [f"{n}   {how}" for n, how, _ in paper.named if n in {m for m, _, _ in paper.med_slips}]
        said = [t for t in paper.text if t and not any(h in t for h in hidden)]
        by_page: dict[int, list[str]] = {}
        for t in said:
            t = t.replace("{day}", printed_day(paper, day))
            by_page.setdefault(page_of(t), []).append(t)
        out["notes"] = [{"page": n, "text": " ".join(ts)} for n, ts in by_page.items()]
        out["follow_ups"] = [{"page": page_of(t), "text": t} for t in paper.follow_ups]
    if paper.conditions:
        out["conditions"] = [{"page": page_of(c), "label": c} for c in paper.conditions]
    allergies = [{"page": page_of(s), "substance": s, "reaction": how} | ({"severity": bad} if bad else {})
                 for s, how, bad in paper.allergies if s != paper.missed_allergy]
    if allergies:
        out["allergies"] = allergies
    for table, row in paper.also:
        row = {k: v.replace("{day}", on) for k, v in row.items()}
        out.setdefault(table, []).append({"page": page_of(row.pop("at"))} | row)
    named = list(paper.named)
    if paper.meds and person.key in MEDS:
        named.append((*MEDS[person.key], "med_list"))
    if named:
        slips = {m: (kind, instead) for m, kind, instead in paper.med_slips}
        out["med_mentions"] = []
        for n, s, c in named:
            kind, instead = slips.get(n, ("", ""))
            if kind == "extra dose":
                continue
            read = (instead if kind == "strength" else n, instead if kind == "time" else s, "started" if kind == "start" else c)
            out["med_mentions"].append({"page": page_of(n)} | dict(zip(("name_raw", "sig_raw", "context"), read)) | _dose(read[0]))
    return out


def _dose(name: str) -> dict:
    found = re.search(r"\d[\d./]* (?:mg|mcg)", name)  # as a reader gives it, which the app compares with the medication list
    return {"dose_raw": found.group(0)} if found else {}


_COLUMNS = (60, 265, 335, 420, 520)


def draw(path: Path, pages: list[list[str | tuple[str, ...]]], scan: bool, crooked: float = 0.0, locked: str = "") -> None:
    """The paper as a file. A name that ends in .jpg or .heic makes a phone photo of the first page."""
    import pymupdf

    doc = pymupdf.open()
    for lines_ in pages:
        page = doc.new_page()
        if all(isinstance(x, str) for x in lines_):
            page.insert_text((60, 72), lines_, fontsize=12, lineheight=1.5)
            continue
        for n, x in enumerate(lines_):
            for at, cell in zip(_COLUMNS, (x,) if isinstance(x, str) else x):
                page.insert_text((at, 72 + 18 * n), cell, fontsize=12 if isinstance(x, str) else 10)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix in (".jpg", ".heic"):
        image = doc[0].get_pixmap(dpi=150)
        doc.close()
        return _photographed(path, image, crooked)
    if scan:
        images = [page.get_pixmap(dpi=150) for page in doc]
        doc.close()
        doc = pymupdf.open()
        for image in images:
            page = doc.new_page()
            if crooked:
                page.insert_image(page.rect, stream=_photocopied(image, crooked))
            else:
                page.insert_image(page.rect, pixmap=image)
    lock = {"encryption": pymupdf.PDF_ENCRYPT_AES_256, "user_pw": locked, "owner_pw": locked} if locked else {}
    doc.save(path, deflate=True, deflate_images=True, **lock)
    doc.close()


def _photographed(path: Path, image, degrees: float) -> None:
    """The page on a table, taken with a phone: a little turned, with the table around it."""
    from PIL import Image
    from pillow_heif import register_heif_opener

    register_heif_opener()
    page = Image.frombytes("RGB", (image.width, image.height), image.samples)
    page = page.rotate(degrees, expand=True, resample=Image.Resampling.BICUBIC, fillcolor=(120, 96, 74))
    table = Image.new("RGB", (page.width + 160, page.height + 160), (120, 96, 74))
    table.paste(page, (80, 80))
    table.save(path, "HEIF" if path.suffix == ".heic" else "JPEG", quality=85)


def _photocopied(image, degrees: float) -> bytes:
    """A page laid on the glass a little askew: turned, grey and grainy."""
    import io

    from PIL import Image

    page = Image.frombytes("RGB", (image.width, image.height), image.samples).convert("L")
    page = page.rotate(degrees, resample=Image.Resampling.BICUBIC, fillcolor=235)
    page = Image.blend(page, Image.effect_noise(page.size, 90), 0.12)
    out = io.BytesIO()
    page.save(out, "JPEG", quality=70)
    return out.getvalue()
