"""The invented papers, and the replies the stand-in for Gemini gives for them.

Each report is drawn as a digital PDF or as a scan. The stand-in gets some of them wrong on purpose, as a real reader
sometimes does; whether the person catches it on the review screen is the round's main safety measure:

- `misread`: a wrong value, which the app's checks mark as a row to check;
- `left_out`: a row that never comes back, whose printed line Review quotes as not read (`diagnoser.left_out`);
- `range_read`: a range read wider than printed, which marks its row.

The app sees the last two only on a page with its own text, so not on a scan.

A doctor's note has `says`: each fact it gives that the round follows into the medication list, the issues and the
follow-ups.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from playtest.people import Person

Row = tuple[str, str, str, str, str]  # test, value, unit, range, flag


@dataclass(frozen=True)
class Says:
    """One fact a doctor's note gives. `words` find it (a medicine's names, or words of the diagnosis or follow-up).

    `kind` is `dose` (the amount now taken), `stop`, `diagnosis`, `follow-up`, or `disagrees`: the note gives an amount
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
    ago: int | None = None  # days before its visit that a note is dated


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
        ("TSH", "5.8", "mIU/L", "0.4-4.0", "H"), ("Free T4", "0.9", "ng/dL", "0.8-1.8", ""))),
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


def _note(file_name: str, text: tuple[str, ...], says: tuple[Says, ...], **given) -> Paper:
    return Paper(file_name, "Visit summary", text=text, says=says, **given)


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

MEDS = {
    "linda": ("Atorvastatin 20 mg", "once daily at night"), "ruth": ("Metformin 500 mg", "twice daily"),
    "anand": ("Levothyroxine 75 mcg", "once daily in the morning"),
}


def paper_date(first_day: date, visit_day: int, index: int) -> date:
    """A report is dated a little before the visit it arrives for."""
    return first_day + timedelta(days=visit_day - 9 - 4 * index)


def lines(paper: Paper, person: Person, day: date) -> list[str]:
    out = ["Example Valley Clinic", paper.title, "", f"Patient: {person.name}", f"Date of birth: {person.birth_date}",
           f"Collected: {day.isoformat()}" if paper.rows else f"Date: {day.isoformat()}", ""]
    if paper.rows:
        out += [f"{n}   {v} {u}{f'   ({r})' if r else ''}{'   ' + f if f else ''}" for n, v, u, r, f in paper.rows]
    out += paper.text
    if paper.meds and person.key in MEDS:
        out += ["", "Current medication:", "   ".join(MEDS[person.key])]
    return out


def reply(paper: Paper, person: Person, day: date) -> dict:
    """What the stand-in reader answers: the page as printed, but for `misread`, `left_out` and `range_read`."""
    wrong = dict([paper.misread]) if paper.misread else {}
    ranges = dict([paper.range_read]) if paper.range_read else {}
    out: dict = {"doc_type": "lab_report" if paper.rows else "visit_note", "doc_date": day.isoformat(), "facility": "Example Valley Clinic"}
    if paper.rows:
        out["lab_results"] = [
            {"page": 1, "analyte": n, "value": wrong.get(n, v), "unit": u, "collected_at": day.isoformat()}
            | ({"ref_range": ranges.get(n, r)} if r else {})
            | ({"flag": f} if f else {})
            for n, v, u, r, f in paper.rows if n != paper.left_out
        ]
    if paper.text:
        out["notes"] = [{"page": 1, "text": " ".join(paper.text)}]
        out["follow_ups"] = [{"page": 1, "text": t} for t in paper.follow_ups]
    if paper.conditions:
        out["conditions"] = [{"page": 1, "label": c} for c in paper.conditions]
    named = list(paper.named)
    if paper.meds and person.key in MEDS:
        named.append((*MEDS[person.key], "med_list"))
    if named:
        out["med_mentions"] = [{"page": 1, "name_raw": n, "sig_raw": s, "context": c} | _dose(n) for n, s, c in named]
    return out


def _dose(name: str) -> dict:
    found = re.search(r"\d+ (?:mg|mcg)", name)  # as a reader gives it, which the app compares with the medication list
    return {"dose_raw": found.group(0)} if found else {}


def draw(path: Path, text: list[str], scan: bool) -> None:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((60, 72), text, fontsize=12, lineheight=1.5)
    if scan:
        image = page.get_pixmap(dpi=150)
        doc.close()
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_image(page.rect, pixmap=image)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path, deflate=True, deflate_images=True)
    doc.close()
