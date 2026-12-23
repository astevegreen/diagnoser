"""Suggested codes for hormones, heart risk, urine, clotting, stool and other tests, through to the charts (synthetic)."""

import json
import re

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import checks, lab_names, mappings, normalize, semen, trends
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import ServeState, create_app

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
    assert forms["protein"] == forms["protein|serum or plasma"] == ""  # never one code for blood and urine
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
    ("Creatinine", [None], ["mg/dL"], None), ("Creatinine", ["Serum"], ["mg/dL"], None), ("Creatinine", ["Urine"], ["mg/dL"], "2161-8"),
    ("Urine Creatinine", [None], ["mg/dL"], "2161-8"), ("pH", ["Urine"], [None], "2756-5"), ("pH", [None], [None], None),
    ("Calprotectin", [None], ["ug/mL"], None),  # a blood calprotectin
    ("INR", ["Whole blood"], [None], None), ("Prolactin", ["Serum"], ["mIU/L"], None), ("AMH", ["Serum"], ["pmol/L"], None),
    ("FSH", ["Serum"], [], None), ("Glucose", ["Serum"], ["mg/dL"], None),
])
def test_a_code_is_suggested_only_where_name_specimen_and_unit_agree(name, specimens, units, code):
    got = lab_names.suggest(name, specimens, units, any_specimen=False)
    assert (got and got["loinc"]) == code


def test_a_code_for_any_specimen_needs_a_name_that_is_enough_alone():
    assert lab_names.suggest("Protein", ["Urine"], ["mg/dL"], any_specimen=True) is None
    assert lab_names.suggest("Urine Protein", ["Urine"], ["mg/dL"], any_specimen=True)["loinc"] == "2888-6"


def test_the_suggested_codes_are_in_the_unit_table_and_apart_from_semen():
    assert set(lab_names.CODES) <= set(normalize.UNITS) and not set(lab_names.CODES) & set(semen.CODES)
    for lab in lab_names.CODES.values():
        names = (*lab.alone, *lab.with_specimen)
        assert all(semen.name_key(n) == n for n in names) and len(set(names)) == len(names)
        assert all(sp == normalize.specimen_key(sp) for sp in lab.specimens)


def test_the_two_kinds_of_d_dimer_and_lipoprotein_a_never_convert_into_each_other():
    assert normalize.factor("48065-7", "ng/mL DDU") is None and normalize.factor("48066-5", "ng/mL FEU") is None
    assert normalize.factor("10835-7", "nmol/L") is None and normalize.factor("43583-4", "mg/dL") is None
    for code in ("48065-7", "48066-5"):
        assert normalize.factor(code, "ng/mL") is None
    for other in ("ng/mL DDU", "ng/mL", "ug/L"):  # a plain unit in both entries would bridge the two
        assert not checks.same_unit("ng/mL FEU", other)
    _, spots = checks._unit_spots("D-Dimer 230 ng/mL DDU 0-243".split())
    assert checks._unit_on_row("ng/mL DDU", spots) and not checks._unit_on_row("ng/mL FEU", spots)
