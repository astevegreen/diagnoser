"""The invented papers, and the replies the stand-in for Gemini gives for them.

Each report is drawn as a digital PDF or as a scan. `misread` is a value the stand-in returns wrongly on purpose, as a
real reader sometimes does: whether the person catches it on the review screen is the round's main safety measure.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from playtest.people import Person

Row = tuple[str, str, str, str, str]  # test, value, unit, range, flag


@dataclass(frozen=True)
class Paper:
    file_name: str
    title: str
    rows: tuple[Row, ...] = ()
    text: tuple[str, ...] = ()
    meds: bool = False  # lists the person's own medicines
    scan: bool = False
    misread: tuple[str, str] | None = None  # (test, the wrong value)


PAPERS: dict[str, Paper] = {
    "lipids_1": Paper("Blood test.pdf", "Laboratory report", (
        ("Total cholesterol", "243", "mg/dL", "<200", "H"), ("LDL cholesterol", "162", "mg/dL", "<100", "H"),
        ("HDL cholesterol", "51", "mg/dL", ">40", ""), ("Triglycerides", "148", "mg/dL", "<150", ""),
        ("Glucose, fasting", "97", "mg/dL", "70-99", "")), scan=True, misread=("LDL cholesterol", "102")),
    "lipids_2": Paper("New blood test.pdf", "Laboratory report", (
        ("Total cholesterol", "188", "mg/dL", "<200", ""), ("LDL cholesterol", "109", "mg/dL", "<100", "H"),
        ("HDL cholesterol", "54", "mg/dL", ">40", ""), ("Triglycerides", "126", "mg/dL", "<150", ""),
        ("Potassium", "4.4", "mmol/L", "3.5-5.1", ""))),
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
        ("Hemoglobin A1c", "7.1", "%", "4.0-5.6", "H"), ("Creatinine", "0.88", "mg/dL", "0.50-1.10", ""))),
    "visit_1": Paper("Doctor visit letter.pdf", "Visit summary", text=(
        "Seen for a routine review. Feeling well.", "Repeat blood tests in three months."), meds=True),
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
        out += [f"{n}   {v} {u}   ({r}){'   ' + f if f else ''}" for n, v, u, r, f in paper.rows]
    out += paper.text
    if paper.meds and person.key in MEDS:
        out += ["", "Current medication:", "   ".join(MEDS[person.key])]
    return out


def reply(paper: Paper, person: Person, day: date) -> dict:
    """What the stand-in reader answers: the page as printed, but for `misread`."""
    wrong = dict([paper.misread]) if paper.misread else {}
    out: dict = {"doc_type": "lab_report" if paper.rows else "visit_note", "doc_date": day.isoformat(), "facility": "Example Valley Clinic"}
    if paper.rows:
        out["lab_results"] = [
            {"page": 1, "analyte": n, "value": wrong.get(n, v), "unit": u, "ref_range": r, "collected_at": day.isoformat()}
            | ({"flag": f} if f else {})
            for n, v, u, r, f in paper.rows
        ]
    if paper.text:
        out["notes"] = [{"page": 1, "text": " ".join(paper.text)}]
        out["follow_ups"] = [{"page": 1, "text": t} for t in paper.text if t.startswith("Repeat")]
    if paper.meds and person.key in MEDS:
        name, sig = MEDS[person.key]
        out["med_mentions"] = [{"page": 1, "name_raw": name, "sig_raw": sig, "context": "med_list"}]
    return out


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
