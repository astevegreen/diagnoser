"""Suggested codes for hormones, heart risk, urine, clotting, stool and other tests, through to the charts (synthetic)."""

import json
import re

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import checks, lab_names, mappings, normalize, semen, trends
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

ORIGIN = "http://127.0.0.1:8793"
FIRST, SECOND = "d" * 16, "e" * 16
# (printed name, specimen, unit, the two days' values, code, standard unit, factor)
REPORTED = [
    ("Testosterone, Total", None, "ng/dL", (510.0, 480.0), "2986-8", "ng/dL", 1),
    ("Estradiol", "Serum", "pg/mL", (24.0, 28.0), "2243-4", "pg/mL", 1),
    ("FSH", "Serum", "IU/L", (4.1, 4.4), "15067-2", "mIU/mL", 1),
    ("Apolipoprotein B", None, "g/L", (0.8, 0.9), "1884-6", "mg/dL", 100),
    ("Lipoprotein (a)", None, "nmol/L", (40.0, 42.0), "43583-4", "nmol/L", 1),
    ("Protein", "Urine", "mg/dL", (6.0, 7.0), "2888-6", "mg/dL", 1),
    ("Protein", "24 hr urine", "g/24 h", (0.1, 0.12), "2889-4", "mg/24h", 1000),
    ("Albumin/Creatinine Ratio", "Urine", "mg/g creat", (8.0, 9.0), "9318-7", "mg/g", 1),
    ("Specific Gravity", "Urine", None, (1.015, 1.02), "2965-2", "ratio", 1),
    ("INR", "Plasma", None, (1.0, 1.1), "6301-6", "INR", 1),
    ("D-Dimer", "Plasma", "ug/mL FEU", (0.25, 0.3), "48065-7", "ng/mL FEU", 1000),
    ("Calprotectin", "Stool", "mcg/g", (31.0, 44.0), "38445-3", "ug/g", 1),
    ("Troponin I", "Plasma", "ng/mL", (0.01, 0.02), "10839-9", "ng/mL", 1),
    ("Troponin I, High Sensitivity", "Plasma", "ng/L", (4.0, 5.0), "89579-7", "ng/L", 1),
    ("NT-proBNP", None, "pg/mL", (50.0, 61.0), "33762-6", "pg/mL", 1),
    ("Thyroid Peroxidase (TPO) Ab", None, "IU/mL", (9.0, 12.0), "8099-4", "IU/mL", 1),
    ("TSI", None, "% baseline", (90.0, 101.0), "30166-3", "%", 1),
    ("Rheumatoid Factor (RF)", "Serum", "IU/mL", (10.0, 11.0), "11572-5", "IU/mL", 1),
    ("Immunoglobulin E, Total", None, "kU/L", (40.0, 44.0), "19113-0", "IU/mL", 1),
    ("WBC", "Blood", "x10(3)/mcL", (6.1, 6.4), "6690-2", "10^3/uL", 1),
    ("Lymphocytes %", "Blood", "%", (30.0, 31.0), "736-9", "%", 1),
    ("Glucose", "Serum", "mg/dL", (92.0, 95.0), "2345-7", "mg/dL", 1),
    ("ALT", None, "unit/L", (22.0, 24.0), "1742-6", "U/L", 1),
    ("LDL Direct", None, "mg/dL", (105.0, 98.0), "18262-6", "mg/dL", 1),
    ("CA 125", None, "unit/mL", (12.0, 13.0), "10334-1", "U/mL", 1),
    ("Vancomycin Trough", "Serum", "mcg/mL", (14.0, 15.0), "4092-3", "ug/mL", 1),
    ("Peanut IgE", None, "kU/L", (0.4, 0.3), "6206-7", "kU/L", 1),
]


def test_names_are_suggested_saved_converted_and_charted(fx):
    for doc_id, day, n in ((FIRST, "2025-02-03", 0), (SECOND, "2025-05-06", 1)):
        labs = [{"page": 1, "collected_at": day, "analyte_raw": name, "value_raw": f"{v[n]:g}", "value_num": v[n], "unit_raw": u, "specimen": sp}
                for name, sp, u, v, *_ in REPORTED]
        labs.append({"page": 1, "collected_at": day, "analyte_raw": "Protein", "value_raw": "7", "value_num": 7.0, "unit_raw": "g/dL", "specimen": "Serum"})
        doc = {"doc_id": doc_id, "source_kind": "digital", "doc_type": "lab_report", "doc_date": day, "pages": 1, "lab_results": labs}
        (fx.data_root / "verified" / "pa" / f"{doc_id}.json").write_text(json.dumps(doc), encoding="utf-8")
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    before = (fx.data_root / "mappings" / "loinc_map.json").read_bytes()
    client = TestClient(create_app(ServeState(ctx=fx.ctx, port=8793, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    forms = dict(re.findall(r'name="key" value="([^"]+)">.*?name="loinc" value="([^"]*)"', client.get("/mappings").text, re.DOTALL))
    want = {normalize.map_key(name, sp): code for name, sp, _u, _v, code, *_ in REPORTED}
    assert forms.items() >= want.items()
    assert forms["protein|serum or plasma"] == "2885-2"
    assert "protein" not in forms  # Protein with a serum specimen is auto-matched, not waiting as bare Protein
    assert forms["glucose"] == forms["wbc"] == ""  # never one code for blood and urine
    assert (fx.data_root / "mappings" / "loinc_map.json").read_bytes() == before and mappings.proposals(fx.data_root) == {}
    for key, code in want.items():
        r = client.post("/mappings", data={"key": key, "loinc": code, "action": "confirm"}, headers={"Origin": ORIGIN})
        assert r.headers["location"] == "/mappings?msg=mapped", key  # every row converts
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        charted = {t["loinc"]: t for t in trends.tests(conn, "pa")}
        for name, _sp, _u, values, code, std, f in REPORTED:
            assert (charted[code]["unit"], charted[code]["points"]) == (std, 2), name
            assert [p["value_std"] for p in trends.series(conn, "pa", code)] == pytest.approx([v * f for v in values]), name
    finally:
        conn.close()


@pytest.mark.parametrize("name, specimens, units, code", [
    ("Lp(a)", [None], ["mg/dL"], "10835-7"), ("Lp(a)", [None], ["nmol/L"], "43583-4"), ("Lp(a)", [None], ["mg/dL", "nmol/L"], None),
    ("D-Dimer", ["Plasma"], ["ng/mL DDU"], "48066-5"), ("D-Dimer", ["Plasma"], ["mg/L FEU"], "48065-7"),
    ("D-Dimer", ["Plasma"], ["ng/mL"], None),  # the unit doesn't say which kind
    ("D-Dimer", ["Plasma"], ["ng/mL FEU", "ng/mL"], None), ("D-Dimer", ["Plasma"], ["ng/mL DDU", "ng/mL"], None),
    ("D-Dimer", ["Plasma"], ["mcg FEU/mL"], "48065-7"), ("Urine Albumin/Creatinine Ratio", [None], ["mg/g Creat."], "9318-7"),
    ("Free PSA", [None], ["%"], "12841-3"), ("% Free PSA", [None], ["%"], "12841-3"), ("Free PSA", [None], ["ng/mL"], "10886-0"),
    ("Cortisol", [None], ["ug/dL"], None), ("Cortisol", ["Serum"], ["ug/dL"], "2143-6"), ("Cortisol", ["Saliva"], ["ug/dL"], None),
    ("Testosterone", ["Saliva"], ["ng/dL"], None), ("Testosterone", ["Serum", "Saliva"], ["ng/dL"], None),
    ("Creatinine", [None], ["mg/dL"], None), ("Creatinine", ["Serum"], ["mg/dL"], "2160-0"), ("Creatinine", ["Urine"], ["mg/dL"], "2161-8"),
    ("Urine Creatinine", [None], ["mg/dL"], "2161-8"), ("pH", ["Urine"], [None], "2756-5"), ("pH", [None], [None], None),
    ("Calprotectin", [None], ["ug/mL"], None),  # a blood calprotectin
    ("INR", ["Whole blood"], [None], None), ("Prolactin", ["Serum"], ["mIU/L"], None), ("AMH", ["Serum"], ["pmol/L"], None),
    ("Troponin T", ["Serum"], ["ng/mL"], "6598-7"), ("Troponin T", ["Serum"], ["ug/L"], "6598-7"), ("hs-Troponin T", ["Serum"], ["ng/L"], "67151-1"),
    ("Troponin T", ["Serum"], ["ng/L"], None), ("Troponin I", [None], ["pg/mL"], None),  # nothing says it is high-sensitivity
    ("Troponin I", [None], ["ng/mL", "ng/L"], None), ("Troponin", ["Serum"], ["ng/mL"], None),  # I or T?
    ("Troponin I", ["Whole blood"], ["ng/mL"], None), ("BNP", ["Blood"], ["pg/mL"], None),  # LOINC has codes of their own for whole blood
    ("B-Type Natriuretic Peptide (BNP)", ["Plasma"], ["pg/mL"], "30934-4"), ("BNP", ["Plasma"], ["pmol/L"], None), ("proBNP", ["Plasma"], ["pg/mL"], None),
    ("N-terminal pro-BNP", ["Plasma"], ["pmol/L"], None), ("Anti-TPO", [None], ["U/mL"], None), ("TPO Antibodies", [None], ["IU/mL"], "8099-4"),
    ("Thyroglobulin Antibody", ["Serum"], ["IU/mL"], "8098-6"), ("Thyroglobulin", ["Serum"], ["ng/mL"], None), ("TRAb", ["Serum"], ["IU/L"], "5385-0"),
    ("TRAb", ["Serum"], ["%"], None), ("TSI", ["Serum"], ["IU/L"], None), ("TSI", ["Serum"], [None], None), ("TSI", ["Serum"], ["%", "IU/L"], None),
    ("ANA Titer", ["Serum"], [], "29953-7"), ("ANA Titer", ["Serum"], ["titer"], "29953-7"), ("ANA", ["Serum"], [], None), ("ANA Titer", ["Synovial fluid"], [], None),
    ("Anti-CCP", ["Serum"], ["U/mL"], "53027-9"), ("CCP Antibody (IgG)", ["Serum"], ["U/mL"], "33935-8"), ("CCP Antibodies IgG/IgA", ["Serum"], ["units"], None),
    ("Anti-dsDNA", ["Serum"], ["IU/mL"], "5130-0"), ("dsDNA Ab IgG", ["Serum"], ["IU/mL"], "33800-4"), ("Anti-dsDNA", ["Serum"], [], None),
    ("t-Transglutaminase (tTG) IgA", ["Serum"], ["U/mL"], "31017-7"), ("t-Transglutaminase (tTG) IgG", ["Serum"], ["U/mL"], None),
    ("IgE", ["Serum"], ["IU/mL"], "19113-0"), ("IgE", ["Serum"], ["ng/mL"], None), ("Peanut IgE", ["Serum"], ["kU/L"], "6206-7"),
    ("FSH", ["Serum"], [], None), ("Glucose", ["Serum"], ["mg/dL"], "2345-7"),
])
def test_a_code_is_suggested_only_where_name_specimen_and_unit_agree(name, specimens, units, code):
    got = lab_names.suggest(name, specimens, units, any_specimen=False)
    assert (got and got["loinc"]) == code


# Names that blood, urine and other fluids share, each with a unit its blood code converts, and that code.
SHARED = [("Glucose", "mg/dL", "2345-7"), ("Creatinine", "mg/dL", "2160-0"), ("Urea Nitrogen", "mg/dL", "3094-0"), ("Sodium", "mmol/L", "2951-2"),
          ("Potassium", "mmol/L", "2823-3"), ("Chloride", "mmol/L", "2075-0"), ("Calcium", "mg/dL", "17861-6"), ("Protein, Total", "g/dL", "2885-2"),
          ("Albumin", "g/dL", "1751-7"), ("Bilirubin", "mg/dL", "1975-2"), ("Magnesium", "mg/dL", "19123-9"), ("Phosphorus", "mg/dL", "2777-1"),
          ("Uric Acid", "mg/dL", "3084-1"), ("IgG", "mg/dL", "2465-3"), ("Vancomycin", "ug/mL", "20578-1")]
COUNTED = [("WBC", "K/uL", "6690-2"), ("White Blood Cell Count", "cells/uL", "6690-2"), ("RBC", "M/uL", "789-8"), ("Neutrophils %", "%", "770-8"),
           ("Lymphocytes", "%", "736-9"), ("Lymphocytes", "K/uL", "731-0")]


@pytest.mark.parametrize("name, unit, code, specimen", [*((*r, "Serum") for r in SHARED), *((*r, "Blood") for r in COUNTED)])
def test_a_name_other_fluids_share_gets_its_blood_code_only_from_a_recorded_blood_specimen(name, unit, code, specimen):
    def got(*specimens, any_specimen=False):
        hint = lab_names.suggest(name, specimens, [unit], any_specimen=any_specimen)
        return hint and hint["loinc"]

    assert got(specimen) == code
    assert got(None) is None and got(specimen, None) is None  # the unit can't say it is blood
    assert got(specimen, any_specimen=True) is None  # it would cover a later urine row too
    assert lab_names.auto_code(name, None, unit, has_num=True) is None  # and never by itself
    for other in ("Urine", "24 hr urine", "CSF", "Pleural fluid", "Synovial fluid", "Stool"):
        assert got(other) != code and got(specimen, other) != code, other


@pytest.mark.parametrize("name, unit, code", [("Cholesterol", "mg/dL", "2093-3"), ("Triglycerides", "mg/dL", "2571-8"), ("Hemoglobin", "g/dL", "718-7"),
                                              ("Ammonia", "umol/L", "16362-6"), ("Lithium", "mmol/L", "14334-7")])
def test_a_name_other_fluids_rarely_print_is_taken_as_blood_and_its_note_says_so(name, unit, code):
    hint = lab_names.suggest(name, [None], [unit], any_specimen=True)
    assert hint["loinc"] == code and "another fluid" in hint["note"]
    for other in ("Urine", "Pleural fluid", "Stool"):  # one such row in the group, and there is no suggestion
        assert lab_names.suggest(name, [None, other], [unit], any_specimen=True) is None


@pytest.mark.parametrize("name, unit, code", [r for r in (*SHARED, *COUNTED) if r[0] != "Vancomycin" and r[1] != "cells/uL"])
def test_a_shared_name_is_assumed_blood_for_rows_with_no_specimen_only(name, unit, code):
    hint = lab_names.suggest(name, [None], [unit], any_specimen=True, unrecorded=True)
    assert hint["loinc"] == code and "assumes blood" in hint["note"]
    assert lab_names.CODES[code].specimens <= {"serum or plasma", "blood"}


@pytest.mark.parametrize("name, units", [
    ("eGFR", ["mL/min/1.73 m2"]), ("Vancomycin", ["ug/mL"]), ("Cortisol", ["ug/dL"]), ("pH", [None]), ("WBC", ["/uL"]), ("White Blood Cell Count", ["cells/uL"]),
    ("WBC", ["/HPF"]), ("Protein", ["mg/dL"]), ("Glucose", []), ("Glucose", ["mg/dL", "mg/24 h"]), ("Lymphocytes", ["%", "K/uL"]),
])
def test_an_unsure_name_or_unit_gets_no_suggestion_for_rows_with_no_specimen(name, units):
    assert lab_names.suggest(name, [None], units, any_specimen=True, unrecorded=True) is None


def test_no_blood_code_reaches_another_fluid_whatever_the_name():
    blood = {"serum or plasma", "blood"}
    for code, lab in lab_names.CODES.items():
        if lab.specimens <= blood:
            for name in (*lab.alone, *lab.with_specimen):
                for other in ("urine", "24 hour urine", "cerebrospinal fluid", "pleural fluid", "saliva"):
                    assert code not in lab_names._named(name, other), (name, other)


@pytest.mark.parametrize("name, specimens, units, code", [
    # Enough by themselves: only blood has them, or the name says blood.
    ("Hemoglobin", [None], ["g/dL"], "718-7"), ("Hemoglobin", [None], ["mg/dL"], None), ("Platelet Count", [None], ["Thousand/uL"], "777-3"), ("BUN", [None], ["mg/dL"], "3094-0"),
    ("Glucose, Serum", [None], ["mg/dL"], "2345-7"), ("Glucose, Fasting", [None], ["mg/dL"], "1558-6"), ("ABSOLUTE NEUTROPHILS", [None], ["cells/uL"], "751-8"),
    ("Neutrophils (Absolute)", [None], ["x10E3/uL"], "751-8"), ("Neutrophils Absolute", ["Blood"], ["%"], None), ("Eos (Absolute)", [None], ["x10E3/uL"], "711-2"),
    # One name, two codes: the unit decides, and mixed units decide nothing.
    ("Neutrophils", ["Blood"], ["%", "K/uL"], None), ("Reticulocyte Count", [None], ["%"], "17849-1"), ("Reticulocyte Count", [None], ["cells/uL"], "60474-4"),
    ("Reticulocyte Count", [None], ["%", "cells/uL"], None), ("T4", [None], ["ug/dL"], "3026-2"), ("T4", [None], ["ng/dL"], None), ("T4, Free (Direct)", [None], ["ng/dL"], "3024-7"),
    ("Glucose", ["Serum"], ["mg/dL", "mg/L"], None), ("RDW", ["Blood"], ["fL"], None), ("RDW-SD", ["Blood"], ["fL"], None),
    # Whole blood on a bedside device.
    ("Glucose", ["Whole blood"], ["mg/dL"], None), ("Sodium", ["Blood"], ["mmol/L"], None), ("Lithium", ["Blood"], ["mmol/L"], None),
    # Several codes for one kind of test.
    ("LDL Cholesterol Calculated", [None], ["mg/dL"], "13457-7"), ("LDL", [None], ["mg/dL"], "13457-7"), ("LDL Direct", [None], ["mg/dL"], "18262-6"),
    ("eGFR", ["Serum"], ["mL/min/1.73 m2"], None), ("eGFR (CKD-EPI)", ["Serum"], ["mL/min/1.73 m2"], None), ("eGFR CKD-EPI 2021", ["Serum"], ["mL/min/1.73"], "98979-8"),
    ("eGFR (MDRD)", ["Serum"], ["mL/min/1.73 m2"], "33914-3"), ("eGFR Non-African American", ["Serum"], ["mL/min/1.73 m2"], None),
    ("Vitamin D, 25-Hydroxy", [None], ["ng/mL"], "62292-8"), ("Vitamin D, 25-OH, D3", [None], ["ng/mL"], "1989-3"), ("Vitamin D, 25-OH, D2", [None], ["ng/mL"], None),
    ("Vitamin D, 1,25-Dihydroxy", [None], ["pg/mL"], None), ("Vitamin D", [None], ["pg/mL"], None),
    ("CRP", [None], ["mg/L"], "1988-5"), ("hs-CRP", [None], ["mg/L"], "30522-7"), ("Sed Rate", [None], ["mm/hr"], "30341-2"),
    ("Sed Rate by Westergren", [None], ["mm/hr"], "4537-7"), ("Sed Rate by Modified Westergren", [None], ["mm/hr"], None), ("TSH, 3rd Generation", [None], ["mIU/L"], None),
    ("TSH", [None], ["mcIU/mL"], "3016-3"), ("Insulin, Fasting", [None], ["uIU/mL"], None), ("Magnesium, RBC", ["Blood"], ["mg/dL"], None), ("Folate, RBC", ["Blood"], ["ng/mL"], None),
    ("Hemoglobin A1c", ["Blood"], ["% of total Hgb"], "4548-4"), ("Hemoglobin A1c", ["Blood"], ["mmol/mol"], None),
    # Drug levels, tumor markers, proteins and allergens.
    ("Vancomycin Trough", ["Serum"], ["ug/mL"], "4092-3"), ("Vancomycin Peak", ["Serum"], ["ug/mL"], "4090-7"), ("Vancomycin, Random", ["Serum"], ["ug/mL"], "4091-5"),
    ("Vancomycin Level", [None], ["mcg/mL"], "20578-1"), ("Vancomycin", ["Blood"], ["ug/mL"], None),  # as a culture prints the antibiotic
    ("Tacrolimus Level", ["Whole blood"], ["ng/mL"], "11253-2"), ("Tacrolimus Trough", ["Blood"], ["ng/mL"], "77348-1"), ("Tacrolimus", ["Serum"], ["ng/mL"], None),
    ("Phenytoin, Free", ["Serum"], ["ug/mL"], None), ("Digoxin", ["Serum"], ["nmol/L"], "10535-3"), ("AFP", [None], ["ng/mL"], "1834-1"), ("AFP, Tumor Marker", [None], ["ng/mL"], "53962-7"),
    ("AFP", [None], ["IU/mL"], None), ("CA 19-9", [None], ["U/mL"], "24108-3"), ("CA 19-9", [None], ["IU/mL"], None), ("CA 27.29", [None], ["U/mL"], "17842-6"),
    ("Ammonia", ["Plasma"], ["ug/dL"], None), ("Complement C3c", ["Serum"], ["mg/dL"], None), ("IgG Subclass 1", ["Serum"], ["mg/dL"], None),
    ("Peanut (F13) IgE", [None], ["kU/L"], "6206-7"), ("F013-IgE Peanut", [None], ["kU/L"], "6206-7"), ("Peanut IgE Class", [None], [None], None), ("Peanut IgG", [None], ["mcg/mL"], None),
    ("Birch IgE", [None], ["kU/L"], None), ("Birch (T3) IgE", [None], ["kU/L"], "15283-5"), ("Egg IgE", [None], ["kU/L"], None), ("Peanut IgE", ["Serum"], ["U/mL"], None),
])
def test_routine_names_and_their_look_alikes(name, specimens, units, code):
    got = lab_names.suggest(name, specimens, units, any_specimen=False)
    assert (got and got["loinc"]) == code


def test_a_note_says_what_an_unclear_name_is_assumed_to_be():
    for name, unit in (("LDL Cholesterol", "mg/dL"), ("Vitamin D, 25-Hydroxy", "ng/mL"), ("CRP", "mg/L"), ("VLDL", "mg/dL")):
        assert "assumed to be" in lab_names.suggest(name, [None], [unit], any_specimen=True)["note"], name


def test_a_code_for_any_specimen_needs_a_name_that_is_enough_alone():
    assert lab_names.suggest("Protein", ["Urine"], ["mg/dL"], any_specimen=True) is None
    assert lab_names.suggest("Urine Protein", ["Urine"], ["mg/dL"], any_specimen=True)["loinc"] == "2888-6"


def test_the_suggested_codes_are_in_the_unit_table_and_apart_from_semen():
    assert set(lab_names.CODES) <= set(normalize.UNITS) and not set(lab_names.CODES) & set(semen.CODES)
    for lab in lab_names.CODES.values():
        names = (*lab.alone, *lab.with_specimen)
        assert all(semen.name_key(n) == n for n in names) and len(set(names)) == len(names)
        assert all(sp == normalize.specimen_key(sp) for sp in lab.specimens)


def test_an_ana_titer_takes_its_code_and_stays_as_printed(fx):
    labs = [{"page": 1, "collected_at": "2025-02-03", "analyte_raw": "ANA Titer", "value_raw": "1:80", "value_text": "1:80", "specimen": "Serum"}]
    doc = {"doc_id": FIRST, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-02-03", "pages": 1, "lab_results": labs}
    (fx.data_root / "verified" / "pa" / f"{FIRST}.json").write_text(json.dumps(doc), encoding="utf-8")
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    client = TestClient(create_app(ServeState(ctx=fx.ctx, port=8793, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    assert 'value="29953-7"' in client.get("/mappings").text
    r = client.post("/mappings", data={"key": "ana titer", "loinc": "29953-7", "action": "confirm"}, headers={"Origin": ORIGIN})
    assert r.headers["location"] == "/mappings?msg=mapped"
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        row = conn.execute("SELECT loinc, value_text, value_std FROM lab_results WHERE doc_id = ?", (FIRST,)).fetchone()
        assert tuple(row) == ("29953-7", "1:80", None) and trends.series(conn, "pa", "29953-7") == []  # a dilution, never the number 80
    finally:
        conn.close()


def test_assays_that_do_not_compare_never_convert_into_each_other():
    for code in ("10839-9", "6598-7"):  # conventional troponin
        assert normalize.factor(code, "ng/L") is None and normalize.factor(code, "pg/mL") is None
    assert normalize.factor("30934-4", "pmol/L") is None and normalize.factor("33762-6", "pmol/L") is None
    for code in ("8099-4", "8098-6", "11572-5", "5130-0", "33800-4"):  # an assay's own unit is no international one
        assert normalize.factor(code, "U/mL") is None and normalize.factor(code, "IU/mL")
    for code in ("53027-9", "33935-8", "31017-7"):
        assert normalize.factor(code, "IU/mL") is None and normalize.factor(code, "units") is None
    assert normalize.factor("30166-3", "IU/L") is None and normalize.factor("5385-0", "%") is None and normalize.factor("19113-0", "ng/mL") is None
    assert not checks.same_unit("U/mL", "IU/mL") and not checks.same_unit("kU/L", "IU/mL")  # total IgE's kU/L bridges nothing
    assert not checks.same_unit("unit/mL", "IU/mL") and not checks.same_unit("kU/L", "kIU/L") and checks.same_unit("x10(3)/mcL", "10^3/uL")
    assert normalize.factor("19113-0", "kU/L") == normalize.factor("19113-0", "IU/mL")


def test_the_two_kinds_of_d_dimer_and_lipoprotein_a_never_convert_into_each_other():
    assert normalize.factor("48065-7", "ng/mL DDU") is None and normalize.factor("48066-5", "ng/mL FEU") is None
    assert normalize.factor("10835-7", "nmol/L") is None and normalize.factor("43583-4", "mg/dL") is None
    for code in ("48065-7", "48066-5"):
        assert normalize.factor(code, "ng/mL") is None
    for other in ("ng/mL DDU", "ng/mL", "ug/L"):  # a plain unit in both entries would bridge the two
        assert not checks.same_unit("ng/mL FEU", other)
    _, spots = checks._unit_spots("D-Dimer 230 ng/mL DDU 0-243".split())
    assert checks._unit_on_row("ng/mL DDU", spots) and not checks._unit_on_row("ng/mL FEU", spots)


def test_auto_code_only_matches_clear_unambiguous_entries():
    assert any(lab.clear for lab in lab_names.CODES.values())
    assert any(not lab.clear for lab in lab_names.CODES.values())
    assert all(not lab.note for lab in lab_names.CODES.values() if lab.clear)

    assert lab_names.auto_code("Ferritin", None, "ng/mL", has_num=True)["loinc"] == "2276-4"
    assert lab_names.auto_code("TSH", None, "mIU/L", has_num=True)["loinc"] == "3016-3"
    assert lab_names.auto_code("Protein", "Serum", "g/dL", has_num=True)["loinc"] == "2885-2"
    # Ambiguous bare names with no specimen never auto-code.
    assert lab_names.auto_code("Protein", None, "g/dL", has_num=True) is None
    assert lab_names.auto_code("Creatinine", None, "mg/dL", has_num=True) is None
    # Entries carrying a caveat note never auto-code.
    assert lab_names.auto_code("Vitamin D", None, "ng/mL", has_num=True) is None
    assert lab_names.auto_code("LDL", None, "mg/dL", has_num=True) is None
    # Unconvertible unit never auto-codes.
    assert lab_names.auto_code("Ferritin", None, "pmol/L", has_num=True) is None
    # Free PSA disambiguates by unit.
    assert lab_names.auto_code("Free PSA", None, "ng/mL", has_num=True)["loinc"] == "10886-0"
    assert lab_names.auto_code("Free PSA", None, "%", has_num=True)["loinc"] == "12841-3"
