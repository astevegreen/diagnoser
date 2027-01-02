"""Lab normalization in rebuild: the LOINC map, the unit table and de-duplication (PLAN §5.1, §7 Normalization and labs)."""

import json
import shutil
import sqlite3

import pytest
from conftest import confirm_settings

from diagnoser import fhir, normalize
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER
from diagnoser.inventory import sha256_file
from diagnoser.lab_names import ALLERGENS
from diagnoser.rebuild import build

def _import_fhir(fx):
    shutil.copy2(fx.files["fhir_bundle"], fx.data_root / "inbox" / "health-records.json")
    rep = fhir.run_import(fx.data_root, "desktop", today="2026-11-30")
    assert rep.imported == 1, rep


def _cache(fx):
    conn = sqlite3.connect(":memory:")
    counts = build(conn, fx.data_root)
    return conn, counts


def _rows(conn, sql, *args):
    return conn.execute(sql, args).fetchall()


def _verified(fx, doc_id, labs, doc_type="lab_report", profile="pa"):
    folder = fx.data_root / "verified" / profile
    folder.mkdir(parents=True, exist_ok=True)
    doc = {"doc_id": doc_id, "source_kind": "digital", "doc_type": doc_type, "doc_date": "2025-03-14", "pages": 1, "lab_results": labs}
    (folder / f"{doc_id}.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _lab(analyte, value, unit, **extra):
    num = float(value.lstrip("<>"))
    return {"page": 1, "collected_at": "2025-03-14", "analyte_raw": analyte, "value_raw": value, "value_num": num, "unit_raw": unit, **extra}


def _vendor_doc(conn):
    return conn.execute("SELECT doc_id FROM documents WHERE doc_type = 'lab_report' AND source_kind = 'digital'").fetchone()[0]


def _event(fx, ev, day="2025-03-20"):
    month = fx.data_root / "events" / "pa" / day[:7]
    month.mkdir(parents=True, exist_ok=True)
    path = month / f"desktop-{day}.jsonl"
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(ev, sort_keys=True) + "\n")


# ---- the LOINC map -----------------------------------------------------------------


@pytest.mark.parametrize(("code", "ok"), [("4548-4", True), ("13457-7", True), ("3016-3", True), ("1988-5", True), ("4548-3", False), ("4548", False), ("x-1", False)])
def test_loinc_codes_are_checked_by_their_check_digit(code, ok):
    assert normalize.loinc_ok(code) is ok


@pytest.mark.parametrize(("name", "key"), [("Hemoglobin A1c", "hemoglobin a1c"), ("  Glucose,  fasting ", "glucose fasting"), ("HbA1c (%)", "hba1c %")])
def test_test_names_are_keyed_case_and_punctuation_free(name, key):
    assert normalize.analyte_key(name) == key


def test_the_map_round_trips_byte_for_byte(fx):
    text = (fx.data_root / "mappings" / "loinc_map.json").read_text(encoding="utf-8")
    m = normalize.read_map(text)
    assert m == {"hemoglobin a1c": "4548-4", "ldl cholesterol": "13457-7", "tsh": "3016-3"}
    assert normalize.dump_map(m) == text
    assert normalize.read_map(normalize.dump_map({"Hemoglobin A1c": "4548-4"})) == {"hemoglobin a1c": "4548-4"}


@pytest.mark.parametrize(
    "text",
    ["not json", "[]", json.dumps({"hemoglobin a1c": "4548-3"}), json.dumps({"Hemoglobin A1c": "4548-4"}), json.dumps({"tsh": 3016})],
)
def test_a_map_off_the_format_is_refused_without_its_entries(text):
    with pytest.raises(UserError) as exc:
        normalize.read_map(text)
    assert "hemoglobin" not in str(exc.value).lower() and "tsh" not in str(exc.value).lower()


def test_rebuild_maps_the_vendor_report_by_the_map(fx):
    conn, counts = _cache(fx)
    assert counts["loinc_mapped"] == 3
    rows = _rows(conn, "SELECT analyte_raw, loinc FROM lab_results ORDER BY id")
    assert rows == [("Hemoglobin A1c", "4548-4"), ("LDL cholesterol", "13457-7"), ("TSH", "3016-3")]


def test_a_code_already_on_the_row_wins_over_the_map(fx):
    _verified(fx, "1" * 16, [_lab("TSH", "1.9", "mIU/L", loinc="11580-8")], doc_type="visit_note")
    conn, _ = _cache(fx)
    assert _rows(conn, "SELECT loinc FROM lab_results WHERE doc_id = ?", "1" * 16) == [("11580-8",)]


# ---- units -------------------------------------------------------------------------


def test_a_unit_conversion_also_converts_the_reference_bounds(fx):
    _verified(fx, "2" * 16, [_lab("LDL cholesterol", "2.9", "mmol/L", ref_high=2.6, collected_at="2025-06-01")])
    conn, _ = _cache(fx)
    ((value, unit, low, high),) = _rows(conn, "SELECT value_std, unit_std, ref_low_std, ref_high_std FROM lab_results WHERE doc_id = ?", "2" * 16)
    assert unit == "mg/dL" and value == pytest.approx(2.9 * 38.67) and high == pytest.approx(2.6 * 38.67) and low is None


# (LOINC, unit as the table keys it) -> the standard unit, and a value of 2 with the range 1-3 in it.
# Written out, not computed from the table: a changed factor has to be changed here too.
CONVERTED = {
    ("4548-4", "%"): ("%", 2.0, 1.0, 3.0),
    ("13457-7", "mg/dl"): ("mg/dL", 2.0, 1.0, 3.0),
    ("13457-7", "mmol/l"): ("mg/dL", 77.34, 38.67, 116.01),
    ("3016-3", "miu/l"): ("mIU/L", 2.0, 1.0, 3.0),
    ("3016-3", "uiu/ml"): ("mIU/L", 2.0, 1.0, 3.0),
    ("3016-3", "mu/l"): ("mIU/L", 2.0, 1.0, 3.0),
    ("1988-5", "mg/l"): ("mg/L", 2.0, 1.0, 3.0),
    ("1988-5", "mg/dl"): ("mg/L", 20.0, 10.0, 30.0),
}


@pytest.mark.parametrize(("loinc", "unit"), sorted(CONVERTED))
def test_unit_factors_convert_value_and_both_bounds_through_rebuild(fx, loinc, unit):
    # Through a whole rebuild for the fixtures' four; every other entry is checked by the table tests below.
    assert unit in normalize.UNITS[loinc][1]
    _verified(fx, "e" * 16, [_lab("Any name", "2", unit, loinc=loinc, ref_low=1, ref_high=3)])
    conn, _ = _cache(fx)
    ((std, *numbers),) = _rows(conn, "SELECT unit_std, value_std, ref_low_std, ref_high_std FROM lab_results WHERE doc_id = ?", "e" * 16)
    assert (std, *numbers) == (CONVERTED[loinc, unit][0], *map(pytest.approx, CONVERTED[loinc, unit][1:]))


def test_a_new_entry_converts_through_rebuild_too(fx):
    _verified(fx, "7" * 16, [_lab("Glucose", "5.5", "mmol/L", loinc="2345-7", ref_low=3.9, ref_high=5.6)])
    conn, _ = _cache(fx)
    ((std, value, low, high),) = _rows(conn, "SELECT unit_std, value_std, ref_low_std, ref_high_std FROM lab_results WHERE doc_id = ?", "7" * 16)
    assert std == "mg/dL" and value == pytest.approx(99.09, rel=1e-3) and low == pytest.approx(70.26, rel=1e-3) and high == pytest.approx(100.9, rel=1e-3)


# One known value per entry (more where it has several units), in the unit printed and in the standard unit.
# Written out from the published SI conversion factors (Young DS, Ann Intern Med 1987;106:114-129, as in the
# AMA Manual of Style), not from the table: a wrong factor in the table fails here.
# (LOINC, value as printed, unit as the table keys it, value in the standard unit)
KNOWN = [
    ("4548-4", 6.5, "%", 6.5),
    ("13457-7", 2.586, "mmol/l", 100.0),  # x 0.02586
    ("3016-3", 2.0, "uiu/ml", 2.0),
    ("1988-5", 0.5, "mg/dl", 5.0),
    # CBC
    ("6690-2", 6500, "cells/ul", 6.5),
    ("6690-2", 6.5, "10^9/l", 6.5),
    ("789-8", 4.8, "10^12/l", 4.8),
    ("718-7", 8.688, "mmol/l", 14.0),  # x 0.6206
    ("718-7", 140, "g/l", 14.0),
    ("4544-3", 0.42, "l/l", 42.0),
    ("787-2", 90, "um3", 90),
    ("785-6", 1.8618, "fmol", 30.0),  # x 0.06206
    ("786-4", 21.10, "mmol/l", 34.0),  # x 0.6206
    ("788-0", 13.0, "%", 13.0),
    ("777-3", 250, "10^9/l", 250),
    ("777-3", 250, "k/ul", 250),
    ("751-8", 3500, "cells/ul", 3.5),
    ("731-0", 2000, "/ul", 2.0),
    ("742-7", 500, "cells/ul", 0.5),
    ("711-2", 0.2, "10*9/l", 0.2),
    ("704-7", 50, "cells/ul", 0.05),
    ("770-8", 60, "%", 60),
    ("736-9", 30, "%", 30),
    ("5905-5", 7, "%", 7),
    ("713-8", 2, "%", 2),
    ("706-2", 1, "%", 1),
    # CMP
    ("2345-7", 5.551, "mmol/l", 100.0),  # x 0.05551
    ("1558-6", 5.551, "mmol/l", 100.0),
    ("3094-0", 4.998, "mmol/l", 14.0),  # x 0.357 (urea)
    ("2160-0", 88.4, "umol/l", 1.0),  # x 88.4
    ("2160-0", 0.0884, "mmol/l", 1.0),
    ("98979-8", 90, "ml/min/1.73m2", 90),
    ("62238-1", 90, "ml/min/{1.73_m2}", 90),
    ("33914-3", 60, "ml/min/1.73m2", 60),
    ("48642-3", 60, "ml/min/1.73m2", 60),
    ("48643-1", 60, "ml/min/1.73m2", 60),
    ("2951-2", 140, "meq/l", 140),
    ("2823-3", 4.0, "meq/l", 4.0),
    ("2075-0", 102, "meq/l", 102),
    ("2028-9", 25, "meq/l", 25),
    ("1963-8", 25, "meq/l", 25),
    ("17861-6", 2.495, "mmol/l", 10.0),  # x 0.2495
    ("2885-2", 70, "g/l", 7.0),
    ("1751-7", 40, "g/l", 4.0),
    ("10834-0", 30, "g/l", 3.0),
    ("1759-0", 1.5, "", 1.5),
    ("1975-2", 17.10, "umol/l", 1.0),  # x 17.10
    ("6768-6", 0.5, "ukat/l", 30.0),  # x 0.01667
    ("1920-8", 0.5, "ukat/l", 30.0),
    ("1742-6", 0.5, "ukat/l", 30.0),
    # lipids
    ("2093-3", 5.172, "mmol/l", 200.0),  # x 0.02586
    ("2085-9", 1.293, "mmol/l", 50.0),
    ("43396-1", 3.879, "mmol/l", 150.0),
    ("13458-5", 0.7758, "mmol/l", 30.0),
    ("18262-6", 2.586, "mmol/l", 100.0),
    ("2571-8", 1.6935, "mmol/l", 150.0),  # x 0.01129
    # thyroid
    ("3024-7", 16.09, "pmol/l", 1.25),  # x 12.87
    ("3024-7", 12.5, "pg/ml", 1.25),
    ("3051-0", 4.608, "pmol/l", 3.0),  # x 1.536
    ("3026-2", 102.96, "nmol/l", 8.0),  # x 12.87
    ("3053-6", 1.8432, "nmol/l", 120.0),  # x 0.01536
    ("3053-6", 1.2, "ng/ml", 120.0),
    # iron studies
    ("2498-4", 17.91, "umol/l", 100.0),  # x 0.1791
    ("2500-7", 62.685, "umol/l", 350.0),
    ("2276-4", 50, "ug/l", 50),
    ("2502-3", 30, "%", 30),
    # vitamins
    ("62292-8", 74.88, "nmol/l", 30.0),  # x 2.496
    ("1989-3", 49.92, "nmol/l", 20.0),
    ("2132-9", 295.12, "pmol/l", 400.0),  # x 0.7378
    ("2284-8", 22.66, "nmol/l", 10.0),  # x 2.266
    # other chemistry
    ("19123-9", 0.8228, "mmol/l", 2.0),  # x 0.4114
    ("19123-9", 1.6456, "meq/l", 2.0),
    ("2777-1", 1.1624, "mmol/l", 3.6),  # x 0.3229
    ("3084-1", 356.88, "umol/l", 6.0),  # x 59.48
    ("3084-1", 0.35688, "mmol/l", 6.0),
    ("20448-7", 10, "miu/l", 10),
    ("30522-7", 0.1, "mg/dl", 1.0),
    ("30341-2", 15, "mm/hr", 15),
    ("4537-7", 15, "mm/h", 15),
    # semen analysis
    ("3160-9", 3.2, "cc", 3.2),
    ("9780-8", 45, "m/ml", 45),
    ("9780-8", 45_000_000, "/ml", 45),
    ("9780-8", 45_000, "/ul", 45),
    ("107184-4", 140, "million/ejaculate", 140),
    ("107184-4", 140_000_000, "/ejaculate", 140),
    ("6800-7", 55, "%", 55),
    ("14194-5", 40, "%", 40),
    ("10620-3", 15, "%", 15),
    ("10611-2", 45, "%", 45),
    ("10622-9", 6, "%", 6),
    ("10613-8", 70, "%", 70),
    ("2752-4", 7.8, "", 7.8),
    ("10580-9", 0.5, "hours", 30),
    ("10579-1", 0.4, "10^6/ml", 0.4),
    ("10585-8", 400, "/ul", 0.4),
    ("104620-0", 12, "%", 12),
    ("107482-2", 60, "x10^6", 60),
    # hormones
    ("2986-8", 17.335, "nmol/l", 500.0),  # x 0.03467
    ("2986-8", 5.0, "ng/ml", 500.0),
    ("2991-8", 346.7, "pmol/l", 100.0),  # x 3.467
    ("2991-8", 10.0, "ng/dl", 100.0),
    ("2990-0", 6.934, "nmol/l", 200.0),
    ("13967-5", 40, "nmol/l", 40),
    ("2243-4", 367.1, "pmol/l", 100.0),  # x 3.671
    ("2839-9", 31.80, "nmol/l", 10.0),  # x 3.180
    ("15067-2", 6.2, "iu/l", 6.2),
    ("10501-5", 5.1, "miu/ml", 5.1),
    ("2842-3", 12, "ug/l", 12),
    ("38476-8", 2.5, "ng/ml", 2.5),
    ("2143-6", 275.9, "nmol/l", 10.0),  # x 27.59
    ("2191-5", 5.428, "umol/l", 200.0),  # x 0.02714
    ("1668-3", 3.026, "nmol/l", 100.0),  # x 0.03026
    ("2731-8", 4.244, "pmol/l", 40.0),  # x 0.1061
    # heart risk
    ("1884-6", 0.9, "g/l", 90),
    ("1869-7", 1.4, "g/l", 140),
    ("10835-7", 300, "mg/l", 30),
    ("43583-4", 75, "nmol/l", 75),
    ("13965-9", 9.5, "umol/l", 9.5),
    # kidney and urine
    ("33863-2", 0.09, "mg/dl", 0.9),
    ("3097-3", 15, "", 15),
    ("9318-7", 3.39, "mg/mmol", 30.0),  # x 0.113
    ("9318-7", 0.03, "mg/mg", 30.0),
    ("14959-1", 30, "ug/mgcreat", 30),
    ("1754-1", 1.2, "mg/dl", 12),
    ("14957-5", 12, "ug/ml", 12),
    ("2161-8", 8.84, "mmol/l", 100.0),  # x 0.0884
    ("2888-6", 0.1, "g/l", 10),
    ("2890-2", 0.15, "g/g", 150),
    ("2889-4", 0.12, "g/24h", 120),
    ("2965-2", 1.015, "", 1.015),
    ("5811-5", 1.02, "", 1.02),
    ("2756-5", 6.0, "", 6.0),
    ("5803-2", 6.5, "ph", 6.5),
    # other blood tests
    ("2857-1", 1.1, "ug/l", 1.1),
    ("10886-0", 0.3, "ng/ml", 0.3),
    ("12841-3", 27, "%", 27),
    ("2324-2", 0.5, "ukat/l", 30.0),
    ("2157-6", 2.0, "ukat/l", 120.0),
    ("2532-0", 3.0, "ukat/l", 180.0),
    ("3040-3", 0.5, "ukat/l", 30.0),
    ("1798-8", 1.0, "ukat/l", 60.0),
    ("1968-7", 3.42, "umol/l", 0.2),  # x 17.10
    # clotting
    ("5902-2", 11.5, "sec", 11.5),
    ("6301-6", 1.0, "", 1.0),
    ("14979-9", 29, "seconds", 29),
    ("3173-2", 29, "sec", 29),
    ("3255-7", 3.0, "g/l", 300),
    ("48065-7", 0.35, "mg/lfeu", 350),
    ("48066-5", 0.2, "ug/mlddu", 200),
    # stool
    ("38445-3", 45, "mg/kg", 45),
    ("25907-7", 420, "ug/g", 420),
    # heart muscle and strain
    ("10839-9", 0.02, "ug/l", 0.02),
    ("6598-7", 0.01, "ng/ml", 0.01),
    ("89579-7", 0.006, "ng/ml", 6),
    ("67151-1", 9, "pg/ml", 9),
    ("30934-4", 35, "ng/l", 35),
    ("33762-6", 60, "pg/ml", 60),
    # antibodies
    ("8099-4", 9, "iu/ml", 9),
    ("8098-6", 1.5, "kiu/l", 1.5),
    ("5385-0", 1.1, "miu/ml", 1.1),
    ("30166-3", 95, "%baseline", 95),
    ("29953-7", 80, "titer", 80),
    ("11572-5", 11, "iu/ml", 11),
    ("53027-9", 8, "u/ml", 8),
    ("33935-8", 8, "u/ml", 8),
    ("5130-0", 3, "iu/ml", 3),
    ("33800-4", 3, "iu/ml", 3),
    ("31017-7", 2, "u/ml", 2),
    ("19113-0", 42, "ku/l", 42),
    # reticulocytes, proteins, ammonia
    ("17849-1", 1.2, "%", 1.2),
    ("4679-7", 1.2, "%", 1.2),
    ("60474-4", 54000, "cells/ul", 54),
    ("60474-4", 0.054, "10^6/ul", 54),
    ("14196-0", 0.054, "10^12/l", 54),
    ("4542-7", 1.2, "g/l", 120),
    ("2064-4", 280, "mg/l", 28),
    ("2465-3", 11, "g/l", 1100),
    ("2458-8", 2.0, "g/l", 200),
    ("2472-9", 1.1, "g/l", 110),
    ("4485-9", 1.2, "g/l", 120),
    ("4498-2", 0.25, "g/l", 25),
    ("16362-6", 30, "umol/l", 30),
    # tumor markers
    ("2039-6", 1.5, "ug/l", 1.5),
    ("1834-1", 3, "ug/l", 3),
    ("53962-7", 3, "ng/ml", 3),
    ("10334-1", 12, "u/ml", 12),
    ("24108-3", 10, "u/ml", 10),
    ("6875-9", 14, "u/ml", 14),
    ("17842-6", 20, "u/ml", 20),
    # drug levels
    ("11253-2", 7.5, "ug/l", 7.5),
    ("77348-1", 7.5, "ng/ml", 7.5),
    ("3520-4", 150, "ug/l", 150),
    ("53828-0", 150, "ug/l", 150),
    ("20578-1", 14, "mg/l", 14),
    ("4092-3", 14, "mg/l", 14),
    ("4090-7", 30, "mg/l", 30),
    ("4091-5", 18, "ug/ml", 18),
    ("14334-7", 0.8, "meq/l", 0.8),
    ("10535-3", 1.281, "nmol/l", 1.0),  # x 1.281
    ("4086-5", 520.05, "umol/l", 75.0),  # x 6.934
    ("3968-5", 59.46, "umol/l", 15.0),  # x 3.964
    ("3432-2", 33.864, "umol/l", 8.0),  # x 4.233
    # IgE to one allergen
    *((code, 0.35, "ku/l", 0.35) for code in ALLERGENS),
]


def test_every_entry_has_a_known_value():
    assert {code for code, *_ in KNOWN} == set(normalize.UNITS)


@pytest.mark.parametrize(("loinc", "printed", "unit", "std"), KNOWN)
def test_a_known_value_converts_both_ways(loinc, printed, unit, std):
    got = normalize.factor(loinc, unit)
    assert got is not None and got[0] == normalize.UNITS[loinc][0]
    f = got[1]
    assert printed * f == pytest.approx(std, rel=2e-3)  # into the standard unit
    assert std / f == pytest.approx(printed, rel=2e-3)  # and back


@pytest.mark.parametrize("loinc", sorted(normalize.UNITS))
def test_each_entry_is_a_valid_code_whose_standard_unit_is_its_own_identity(loinc):
    std, factors = normalize.UNITS[loinc]
    assert normalize.loinc_ok(loinc)
    assert factors[normalize.unit_key(std)] == 1.0
    assert all(k == normalize.unit_key(k) for k in factors), "keys are written as unit_key writes them"
    assert all(f > 0 and f == f and f != float("inf") for f in factors.values())


# Each unit as (dimension, size in a base unit), so every pair of units in one entry can be checked against
# the others: g/L, mol/L, eq/L, cells/L, a fraction, mol/s per L (katal), and units with no conversion.
_DIM = {
    **{u: ("g/L", s) for u, s in {"g/dl": 10, "g/l": 1, "mg/dl": 1e-2, "mg/l": 1e-3, "ug/dl": 1e-5, "ug/l": 1e-6, "ng/ml": 1e-6,
                                  "ng/dl": 1e-8, "ng/l": 1e-9, "pg/ml": 1e-9}.items()},
    **{u: ("mol/L", s) for u, s in {"mmol/l": 1e-3, "umol/l": 1e-6, "nmol/l": 1e-9, "pmol/l": 1e-12}.items()},
    "meq/l": ("eq/L", 1e-3),
    **{u: ("cells/L", 1e9) for u in ("10^3/ul", "k/ul", "thou/ul", "thousand/ul", "10^9/l", "giga/l")},
    **{u: ("cells/L", 1e6) for u in ("/ul", "cells/ul")},
    **{u: ("cells/L", 1e12) for u in ("10^6/ul", "m/ul", "mil/ul", "million/ul", "10^12/l", "tera/l")},
    "%": ("fraction", 0.01), "l/l": ("fraction", 1),
    "fl": ("L", 1e-15), "um3": ("L", 1e-15),
    "pg": ("g", 1e-12), "fmol": ("mol", 1e-15),
    "u/l": ("kat/L", 1e-6 / 60), "iu/l": ("kat/L", 1e-6 / 60), "ukat/l": ("kat/L", 1e-6),  # 1 U = 1 umol/min
    "miu/l": ("IU/L", 1e-3), "mu/l": ("IU/L", 1e-3), "uiu/ml": ("IU/L", 1e-3),
    **{u: ("mL/min/1.73m2", 1) for u in ("ml/min/1.73", "ml/min/1.73m2", "ml/min/1.73m^2", "ml/min/1.73m²", "ml/min/{1.73_m2}", "ml/min/1.73sqm")},
    "mm/h": ("mm/h", 1), "mm/hr": ("mm/h", 1),
    "": ("ratio", 1), "ratio": ("ratio", 1), "{ratio}": ("ratio", 1),
    "ph": ("ratio", 1), "[ph]": ("ratio", 1), "phunits": ("ratio", 1),  # pH has no dimension
    "ml": ("L", 1e-3), "cc": ("L", 1e-3),
    **{u: ("s", 60) for u in ("min", "mins", "minute", "minutes")}, **{u: ("s", 3600) for u in ("h", "hr", "hour", "hours")},
    **{u: ("cells/L", 1e9) for u in ("10^6/ml", "million/ml", "millions/ml", "mill/ml", "mio/ml", "m/ml", "millionsperm/ml", "millionperml")},
    **{u: ("cells/L", 1e3) for u in ("/ml", "cells/ml", "sperm/ml")},
    **{u + per: ("cells", 1e6) for per in ("", "/ejaculate", "/ejac") for u in ("10^6", "million", "millions", "mill", "mio")},
    **{u: ("cells", 1e6) for u in ("millionsperm", "m/ejaculate", "m/ejac", "millionperejaculate")},
    **{u: ("cells", 1) for u in ("/ejaculate", "sperm/ejaculate")},
    "ug/ml": ("g/L", 1e-3), "miu/ml": ("IU/L", 1), "mu/ml": ("IU/L", 1), "inr": ("ratio", 1), "{inr}": ("ratio", 1),
    **{u: ("s", 1) for u in ("s", "sec", "sec.", "secs", "second", "seconds")},
    **{f"{u}{c}": dim for c in ("", "creat", "creat.", "{creat}", "crea", "creatinine", "cr", "ofcreatinine") for u, dim in {
        "mg/g": ("g/g", 1e-3), "ug/mg": ("g/g", 1e-3), "mg/mg": ("g/g", 1), "g/g": ("g/g", 1), "mg/mmol": ("g/mol", 1), "g/mol": ("g/mol", 1)}.items()},
    **{f"{u}{per}": ("g/day", s) for u, s in (("mg", 1e-3), ("g", 1)) for per in ("/24h", "/24hr", "/24hrs", "/24hour", "/24hours", "/day", "/d")},
    **{u: ("g/g", 1e-6) for u in ("ug/g", "mg/kg", "ug/gstool", "ug/g{stool}")},
    # FEU and DDU are dimensions of their own.
    **{unit: (kind, s) for kind in ("feu", "ddu") for m, v, s in (("ng", "ml", 1e-6), ("ug", "l", 1e-6), ("ug", "ml", 1e-3), ("mg", "l", 1e-3))
       for unit in (f"{m}/{v}{kind}", f"{m}/{v}{{{kind}}}", f"{m}/{v}({kind})", f"{m}{kind}/{v}")},
}
_DIM |= {"iu/ml": ("IU/L", 1e3), "kiu/l": ("IU/L", 1e3), "u/ml": ("assay U/L", 1e3), "titer": ("dilution", 1), "{titer}": ("dilution", 1),
         "%baseline": ("fraction", 0.01), "%ofbaseline": ("fraction", 0.01), "%oftotalhgb": ("fraction", 0.01), "%oftotalhb": ("fraction", 0.01)}
_IN_IU = {"15067-2", "10501-5", "5385-0"}  # FSH, LH and TRAb: their "U/L" and "IU/L" are international units, not an enzyme's activity


def _dimension(loinc, unit):
    if loinc in _IN_IU and unit in ("u/l", "iu/l"):
        return "IU/L", 1
    if (loinc == "19113-0" or loinc in ALLERGENS) and unit in ("ku/l", "kua/l"):  # an IgE's U is the international unit
        return "IU/L", 1e3
    if (loinc, unit) == ("29953-7", ""):  # a titer printed with no unit
        return "dilution", 1
    return _DIM[unit]


# g/mol (IUPAC atomic weights; molecular formula sums), and the charge for mEq. Typed here apart from the table.
_MOLAR = {
    "13457-7": 386.65, "2093-3": 386.65, "2085-9": 386.65, "43396-1": 386.65, "13458-5": 386.65, "18262-6": 386.65,  # C27H46O
    "2571-8": 885.43,  # triolein C57H104O6
    "718-7": 16114.5, "786-4": 16114.5, "785-6": 16114.5,  # hemoglobin per monomer (tetramer 64458 / 4)
    "2345-7": 180.156,  # C6H12O6
    "1558-6": 180.156,
    "3094-0": 28.014,  # urea N2: two N per urea
    "2160-0": 113.12,  # C4H7N3O
    "17861-6": 40.078,  # Ca
    "1975-2": 584.66,  # C33H36N4O6
    "3024-7": 776.87, "3026-2": 776.87,  # C15H11I4NO4
    "3051-0": 650.98, "3053-6": 650.98,  # C15H12I3NO4
    "2498-4": 55.845, "2500-7": 55.845,  # Fe
    "62292-8": 400.64, "1989-3": 400.64,  # 25-OH D3, C27H44O2
    "2132-9": 1355.37,  # C63H88CoN14O14P
    "2284-8": 441.40,  # C19H19N7O6
    "19123-9": 24.305,  # Mg
    "2777-1": 30.974,  # P
    "3084-1": 168.11,  # C5H4N4O3
    "2986-8": 288.42, "2991-8": 288.42, "2990-0": 288.42,  # testosterone C19H28O2
    "2243-4": 272.38,  # C18H24O2
    "2839-9": 314.46,  # C21H30O2
    "2143-6": 362.46,  # C21H30O5
    "2191-5": 368.49,  # C19H28O5S
    "1668-3": 330.46,  # C21H30O3
    "2731-8": 9424.7,  # PTH 1-84
    "2161-8": 113.12, "9318-7": 113.12, "14959-1": 113.12, "2890-2": 113.12,  # creatinine
    "1968-7": 584.66,
    "10535-3": 780.94,  # digoxin C41H64O14
    "4086-5": 144.21,  # valproic acid C8H16O2
    "3968-5": 252.27,  # phenytoin C15H12N2O2
    "3432-2": 236.27,  # carbamazepine C15H12N2O
}
_CHARGE = {"19123-9": 2}


def _expected_factor(loinc, unit, std):
    """The factor from `unit` to `std`, worked out from the dimensions above and the analyte's molar mass."""
    (du, su), (ds, ss) = _dimension(loinc, unit), _dimension(loinc, normalize.unit_key(std))
    if du == "eq/L":  # equivalents to moles
        du, su = "mol/L", su / _CHARGE.get(loinc, 1)
    if du == ds:
        return su / ss
    grams = {("mol/L", "g/L"), ("mol", "g")}
    if (du, ds) in grams:
        return su * _MOLAR[loinc] / ss
    if (ds, du) in grams:
        return su / _MOLAR[loinc] / ss
    if (du, ds) == ("g/mol", "g/g"):  # per mole of creatinine to per gram of it
        return su / _MOLAR[loinc] / ss
    raise AssertionError(f"{unit} doesn't convert to {std}")


@pytest.mark.parametrize(("loinc", "unit"), sorted((c, u) for c, (_, factors) in normalize.UNITS.items() for u in factors))
def test_every_factor_agrees_with_its_dimensions_and_molar_mass(loinc, unit):
    std, factors = normalize.UNITS[loinc]
    assert factors[unit] == pytest.approx(_expected_factor(loinc, unit, std), rel=1e-3)


def test_spellings_of_one_unit_are_one_unit(fx):
    _verified(fx, "3" * 16, [_lab("TSH", "2.0", "µIU/mL", collected_at="2025-06-01"), _lab("TSH", "2.2", "uIU/ml", collected_at="2025-07-01")])
    conn, _ = _cache(fx)
    assert _rows(conn, "SELECT value_std, unit_std FROM lab_results WHERE doc_id = ? ORDER BY id", "3" * 16) == [(2.0, "mIU/L"), (2.2, "mIU/L")]


@pytest.mark.parametrize("printed, key", [
    *((p, "10^3/ul") for p in ("x10(3)/mcL", "x10^3/mcL", "X10E3/uL", "10*3/uL", "10**3/uL", "10 ^3 / µL", "x 10³/uL", "×10^3/μL", "10^3/mcL")),
    *((p, "10^6/ul") for p in ("x10(6)/mcL", "x10^6/mcL", "x10E6/uL")), ("x10^12/L", "10^12/l"), ("10⁹/L", "10^9/l"), ("K/mcL", "k/ul"), ("cells/mcL", "cells/ul"),
    ("unit/L", "u/l"), ("Units/L", "u/l"), ("unit/mL", "u/ml"), ("mcg/dL", "ug/dl"), ("mcIU/mL", "uiu/ml"), ("mcmol/L", "umol/l"), ("m[IU]/L", "miu/l"),
    ("gm/dL", "g/dl"), ("mg/gm creat", "mg/gcreat"),
    # Not folded: a lost superscript, a bare word, and look-alikes that mean another unit.
    ("103/uL", "103/ul"), ("10/uL", "10/ul"), ("100/uL", "100/ul"), ("units", "units"), ("K/uL", "k/ul"), ("mm/h", "mm/h"), ("mg/mmol creat", "mg/mmolcreat"),
])
def test_only_spellings_that_always_mean_one_unit_are_folded(printed, key):
    assert normalize.unit_key(printed) == key and normalize.unit_key(key) == key


def test_folding_keeps_an_assays_own_unit_and_the_codes_kept_apart():
    for code in ("8099-4", "8098-6", "11572-5", "5130-0", "33800-4"):  # IU/mL antibodies
        assert all(normalize.factor(code, u) is None for u in ("unit/mL", "units/mL", "U/mL"))
    for code in ("10334-1", "24108-3", "6875-9", "17842-6", "31017-7"):  # the assay's own unit
        assert normalize.factor(code, "unit/mL") == ("U/mL", 1.0) and normalize.factor(code, "IU/mL") is None and normalize.factor(code, "units") is None
    assert normalize.factor("1742-6", "unit/L") == ("U/L", 1.0) and normalize.factor("15067-2", "units/L") == ("mIU/mL", 1.0)
    assert normalize.factor("6690-2", "x10(6)/mcL") is None and normalize.factor("789-8", "x10(3)/mcL") is None
    assert normalize.factor("2039-6", "IU/mL") is None and normalize.factor("1834-1", "IU/mL") is None and normalize.factor("16362-6", "ug/dL") is None


def test_folded_spellings_convert_and_the_printed_unit_stays_as_printed(fx):
    _verified(fx, "6" * 16, [_lab("WBC", "6.1", "x10(3)/mcL", loinc="6690-2"), _lab("RBC", "4.8", "x10(6)/mcL", loinc="789-8"), _lab("ALT", "22", "unit/L", loinc="1742-6")])
    conn, _ = _cache(fx)
    assert _rows(conn, "SELECT value_raw, unit_raw, value_std, unit_std FROM lab_results WHERE doc_id = ? ORDER BY id", "6" * 16) == [
        ("6.1", "x10(3)/mcL", 6.1, "10^3/uL"), ("4.8", "x10(6)/mcL", 4.8, "10^6/uL"), ("22", "unit/L", 22.0, "U/L")]


def test_a_unit_not_in_the_table_is_left_for_review(fx):
    _verified(fx, "4" * 16, [_lab("TSH", "2.0", "furlongs", collected_at="2025-06-01")])
    conn, counts = _cache(fx)
    assert _rows(conn, "SELECT value_std, unit_std FROM lab_results WHERE doc_id = ?", "4" * 16) == [(None, None)]
    assert counts["units_unknown"] == 1


def test_a_comparator_is_kept_through_normalization(fx):
    _import_fhir(fx)
    conn, _ = _cache(fx)
    assert _rows(conn, "SELECT comparator, value_num, value_std, unit_std FROM lab_results WHERE loinc = '1988-5'") == [("<", 0.5, 0.5, "mg/L")]


# ---- de-duplication ----------------------------------------------------------------


def test_the_same_draw_in_the_vendor_report_and_fhir_is_counted_once(fx):
    _import_fhir(fx)
    conn, counts = _cache(fx)
    vendor = _vendor_doc(conn)
    assert counts["duplicates"] == 2  # A1c and LDL; CRP is only in FHIR, TSH only in the PDF
    rows = _rows(
        conn,
        "SELECT r.loinc, d.source_kind, c.doc_id FROM lab_results r JOIN documents d USING (doc_id) "
        "LEFT JOIN lab_results c ON c.id = r.duplicate_of WHERE r.duplicate_of IS NOT NULL ORDER BY r.loinc",
    )
    assert rows == [("13457-7", "fhir", vendor), ("4548-4", "fhir", vendor)]
    assert _rows(conn, "SELECT COUNT(*) FROM lab_results WHERE duplicate_of IS NULL AND loinc = '4548-4'") == [(1,)]


def test_fhir_outranks_a_summary_when_there_is_no_vendor_report(fx):
    _import_fhir(fx)
    (fx.data_root / "verified" / "pa" / f"{sha256_file(fx.files['digital'])[:16]}.json").unlink()  # no vendor report
    _verified(fx, "5" * 16, [_lab("Hemoglobin A1c", "5.40", "%")], doc_type="visit_note")  # 5.40 is 5.4 within rounding
    conn, _ = _cache(fx)
    ((source,),) = _rows(
        conn, "SELECT d.source_kind FROM lab_results r JOIN documents d USING (doc_id) WHERE r.loinc = '4548-4' AND r.duplicate_of IS NULL"
    )
    assert source == "fhir"
    assert _rows(conn, "SELECT duplicate_of IS NOT NULL FROM lab_results WHERE doc_id = ?", "5" * 16) == [(1,)]


def test_a_different_value_or_day_is_not_a_duplicate(fx):
    _verified(fx, "6" * 16, [_lab("Hemoglobin A1c", "5.5", "%"), _lab("TSH", "2.1", "mIU/L", collected_at="2025-03-15")], doc_type="visit_note")
    conn, counts = _cache(fx)
    assert counts["duplicates"] == 0


def test_the_owners_override_keeps_two_rows_apart_or_joins_them(fx):
    _import_fhir(fx)
    conn, _ = _cache(fx)
    vendor = _vendor_doc(conn)
    fdoc = conn.execute("SELECT doc_id FROM documents WHERE source_kind = 'fhir'").fetchone()[0]
    a1c_vendor, a1c_fhir = {"doc_id": vendor, "row": 0}, {"doc_id": fdoc, "row": 0}

    _event(fx, {"id": "ev-1", "ts": "2025-03-20T09:00:00Z", "kind": "dedup_override", "decision": "separate", "a": a1c_vendor, "b": a1c_fhir})
    conn, counts = _cache(fx)
    assert counts["duplicates"] == 1  # only LDL now
    assert _rows(conn, "SELECT duplicate_of FROM lab_results WHERE loinc = '4548-4'") == [(None,), (None,)]

    # a later event wins: the same result after all, with the FHIR copy canonical
    _event(fx, {"id": "ev-2", "ts": "2025-03-20T10:00:00Z", "kind": "dedup_override", "decision": "same", "a": a1c_fhir, "b": a1c_vendor})
    conn, counts = _cache(fx)
    ((canon,),) = _rows(conn, "SELECT d.source_kind FROM lab_results r JOIN documents d USING (doc_id) WHERE r.loinc = '4548-4' AND r.duplicate_of IS NULL")
    assert canon == "fhir" and counts["duplicates"] == 2


def test_rebuild_stays_deterministic_with_normalization(fx):
    _import_fhir(fx)
    a, _ = _cache(fx)
    b, _ = _cache(fx)
    assert list(a.iterdump()) == list(b.iterdump())


def test_cli_rebuild_prints_the_lab_counts_only(fx, run):
    confirm_settings(fx)
    _import_fhir(fx)
    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    assert "Labs: 3 mapped to LOINC by the map, 6 in standard units (0 unit(s) not in the table), 2 duplicate(s)." in out
    for s in ["Hemoglobin", "4548-4", "mg/dL", OWNER]:
        assert s not in out + err


def _canonical(conn, doc_id):
    ((rid, dup),) = _rows(conn, "SELECT id, duplicate_of FROM lab_results WHERE doc_id = ? AND loinc = '4548-4'", doc_id)
    return dup or rid


def test_separate_cannot_be_joined_around_through_a_third_copy(fx):
    _import_fhir(fx)
    conn, _ = _cache(fx)
    vendor = _vendor_doc(conn)
    fdoc = conn.execute("SELECT doc_id FROM documents WHERE source_kind = 'fhir'").fetchone()[0]
    (a1c,) = conn.execute("SELECT value_raw FROM lab_results WHERE doc_id = ? AND loinc = '4548-4'", (vendor,)).fetchone()
    _verified(fx, "7" * 16, [_lab("Hemoglobin A1c", a1c, "%")], doc_type="visit_note")  # agrees with both
    _event(fx, {"id": "ev-1", "ts": "2025-03-20T09:00:00Z", "kind": "dedup_override", "decision": "separate",
                "a": {"doc_id": vendor, "row": 0}, "b": {"doc_id": fdoc, "row": 0}})
    conn, _ = _cache(fx)
    assert _canonical(conn, vendor) != _canonical(conn, fdoc)
    assert _canonical(conn, "7" * 16) in (_canonical(conn, vendor), _canonical(conn, fdoc))


def test_rows_in_one_document_are_never_duplicates(fx):
    _verified(fx, "8" * 16, [_lab("TSH", "2.0", "mIU/L", collected_at="2025-06-01"), _lab("TSH", "2.0", "mIU/L", collected_at="2025-06-01")])
    _, counts = _cache(fx)
    assert counts["duplicates"] == 0


def test_another_profile_or_comparator_is_not_a_duplicate(fx):
    _verified(fx, "9" * 16, [_lab("TSH", "2.0", "mIU/L", collected_at="2025-06-01"), _lab("TSH", "<2.0", "mIU/L", collected_at="2025-06-02", comparator="<")])
    _verified(fx, "a" * 16, [_lab("TSH", "2.0", "mIU/L", collected_at="2025-06-01")], profile="pb")
    _verified(fx, "b" * 16, [_lab("TSH", "2.0", "mIU/L", collected_at="2025-06-02")], doc_type="visit_note")
    _, counts = _cache(fx)
    assert counts["duplicates"] == 0


@pytest.mark.parametrize(
    ("first", "second"),
    [(("LDL cholesterol", "2.9", "mmol/L"), ("LDL cholesterol", "112", "mg/dL")), (("TSH", "0.98", "mIU/L"), ("TSH", "1.0", "mIU/L"))],
)
def test_one_result_in_two_units_or_precisions_is_one_result(fx, first, second):
    _verified(fx, "c" * 16, [_lab(*first, collected_at="2025-06-01")])
    _verified(fx, "d" * 16, [_lab(*second, collected_at="2025-06-01")], doc_type="visit_note")
    conn, counts = _cache(fx)
    assert counts["duplicates"] == 1
    assert _rows(conn, "SELECT doc_id FROM lab_results WHERE duplicate_of IS NOT NULL") == [("d" * 16,)]


def test_a_map_with_two_spellings_of_one_name_is_refused():
    with pytest.raises(UserError):
        normalize.dump_map({"TSH": "3016-3", "tsh": "11580-8"})


def test_apply_again_gives_the_same_cache_and_keeps_the_row_factory(fx):
    _import_fhir(fx)
    conn, _ = _cache(fx)
    once = list(conn.iterdump())
    conn.execute("UPDATE lab_results SET value_std = 99, unit_std = 'x', ref_low_std = 1, ref_high_std = 2, duplicate_of = id")
    conn.row_factory = sqlite3.Row
    normalize.apply(conn, fx.data_root)
    assert conn.row_factory is sqlite3.Row
    conn.row_factory = None
    assert list(conn.iterdump()) == once


# ---- the map by name and specimen ---------------------------------------------------------

GLUCOSE, URINE_GLUCOSE = "2345-7", "2350-7"


def _set_map(fx, entries):
    (fx.data_root / "mappings" / "loinc_map.json").write_text(normalize.dump_map(entries), encoding="utf-8")


@pytest.mark.parametrize("printed, key", [
    ("Serum", "serum or plasma"), ("PLASMA", "serum or plasma"), ("Ser/Plas", "serum or plasma"), ("Serum specimen (specimen)", "serum or plasma"),
    ("Whole Blood", "blood"), ("Urine, random", "urine"), ("24-hour urine", "24 hour urine"), ("CSF", "cerebrospinal fluid"), ("Feces", "stool"),
    ("Semen", "semen"), ("Ejaculate", "semen"), ("Seminal Fluid", "semen"), ("Semen specimen", "semen"), ("Seminal plasma", "seminal plasma"),
    ("Semen, washed", "semen washed"),
    ("Zindle fluid", "zindle fluid"), ("Sample B", "sample b"), ("specimen", "specimen"), (None, ""), ("  ", ""), ("-", ""),
])
def test_specimen_spellings(printed, key):
    assert normalize.specimen_key(printed) == key
    assert normalize.specimen_key(key) == key  # a key names itself


def test_every_listed_specimen_spelling_is_folded_and_listed_once():
    spellings = [x for name, others in normalize.SPECIMENS.items() for x in (name, *others)]
    assert len(spellings) == len(set(spellings)) and all(normalize.analyte_key(x) == x for x in spellings)


def test_the_specimens_own_entry_wins_and_the_name_covers_the_rest(fx):
    _verified(fx, "c" * 16, [_lab("Glucose", "92", "mg/dL", specimen="Serum"), _lab("Glucose", "3", "mg/dL", specimen="Urine"),
                             _lab("Glucose", "90", "mg/dL"), _lab("Glucose", "50", "mg/dL", specimen="Zindle fluid"),
                             _lab("Glucose", "7", "mg/dL", specimen="Urine", loinc=GLUCOSE)])
    _set_map(fx, {"glucose": GLUCOSE, "glucose|urine": URINE_GLUCOSE})
    conn, _ = _cache(fx)
    got = [c for (c,) in _rows(conn, "SELECT loinc FROM lab_results WHERE doc_id = ? ORDER BY id", "c" * 16)]
    assert got == [GLUCOSE, URINE_GLUCOSE, GLUCOSE, GLUCOSE, GLUCOSE]  # the last one's own code is kept
    again, _ = _cache(fx)
    assert list(conn.iterdump()) == list(again.iterdump())


def test_with_no_entry_for_the_name_only_the_mapped_specimen_gets_a_code(fx):
    _verified(fx, "c" * 16, [_lab("Glucose", "92", "mg/dL"), _lab("Glucose", "3", "mg/dL", specimen="Urine")])
    _set_map(fx, {"glucose|urine": URINE_GLUCOSE})
    conn, _ = _cache(fx)
    assert _rows(conn, "SELECT loinc FROM lab_results WHERE doc_id = ? ORDER BY id", "c" * 16) == [(None,), (URINE_GLUCOSE,)]


def test_an_old_map_file_reads_and_dumps_unchanged_and_covers_every_specimen(fx):
    old = {"glucose": GLUCOSE, "tsh": "3016-3"}
    text = json.dumps(old, indent=2) + "\n"  # as the page wrote it before entries could name a specimen
    assert normalize.read_map(text) == old and normalize.dump_map(old) == text
    assert {normalize.map_entry(old, "Glucose", sp) for sp in ("Serum", "Urine", None)} == {"glucose"}


def test_an_entry_saved_in_a_spelling_listed_since_still_counts():
    m = {"glucose|feces": GLUCOSE}  # `feces` is keyed `stool` now
    assert normalize.read_map(normalize.dump_map(m)) == m
    assert normalize.map_entry(m, "Glucose", "Feces") == "glucose|feces"


def test_an_entry_for_no_recorded_specimen_reads_back_and_reaches_nothing_else():
    m = {"glucose": URINE_GLUCOSE, "glucose|(none)": GLUCOSE}
    assert normalize.blank_key("Glucose") == "glucose|(none)" and normalize.read_map(normalize.dump_map(m)) == m
    for blank in (None, "", " - "):
        assert normalize.map_entry(m, "Glucose", blank, blank_ok=True) == "glucose|(none)"
        assert normalize.map_entry(m, "Glucose", blank) == "glucose"
    for printed in ("Urine", "Serum", "None", "(none)", "specimen", "Not recorded"):
        assert normalize.map_entry(m, "Glucose", printed, blank_ok=True) == "glucose"


def test_a_key_this_version_does_not_know_refuses_the_whole_file_and_says_to_update():
    with pytest.raises(UserError, match="newer Diagnoser"):
        normalize.read_map(json.dumps({"glucose|(later kind)": GLUCOSE, "tsh": "3016-3"}))


@pytest.mark.parametrize("key", ["glucose|", "|urine", "|(none)", "(none)", "glucose|(None)", "glucose|(none)|urine", "glucose|urine|x", "glucose|Urine", "glucose | urine"])
def test_a_malformed_specimen_key_is_refused(key):
    with pytest.raises(UserError, match="entry 1 "):
        normalize.read_map(json.dumps({key: GLUCOSE}))


@pytest.mark.parametrize("entries", [{"glucose": GLUCOSE, "glucose|urine": URINE_GLUCOSE}, {"glucose|urine": URINE_GLUCOSE},
                                     {"glucose|serum or plasma": GLUCOSE}, {}])
def test_a_cumulative_export_never_joins_two_specimens(fx, entries):
    """Two exports of one table hold a blood and a urine result with one name, day and value."""
    for _n, doc_id in enumerate(("c" * 16, "d" * 16)):
        _verified(fx, doc_id, [_lab("Glucose", "5", "zz", specimen="Serum"), _lab("Glucose", "5", "zz", specimen="Urine")])
        path = fx.data_root / "verified" / "pa" / f"{doc_id}.json"
        doc = json.loads(path.read_text(encoding="utf-8")) | {"source_kind": "tabular", "mapping": "labs", "lines": 3}
        for line, row in enumerate(doc["lab_results"], 2):  # a table's rows cite lines, not pages
            del row["page"]
            row["line"] = line
        path.write_text(json.dumps(doc), encoding="utf-8")
    _set_map(fx, entries)
    conn, _ = _cache(fx)
    pairs = _rows(conn, "SELECT a.specimen, b.specimen FROM lab_results a JOIN lab_results b ON a.duplicate_of = b.id "
                        "WHERE a.doc_id IN (?, ?) ORDER BY a.id", "c" * 16, "d" * 16)
    assert pairs == [("Serum", "Serum"), ("Urine", "Urine")]


def _cum_pairs(fx, *docs):
    """The joined specimens after verifying each document as an export of one table; each row is a specimen or None."""
    for n, specimens in enumerate(docs):
        doc_id = "cd"[n] * 16
        _verified(fx, doc_id, [_lab("Glucose", "5", "zz", **({"specimen": s} if s else {})) for s in specimens])
        path = fx.data_root / "verified" / "pa" / f"{doc_id}.json"
        doc = json.loads(path.read_text(encoding="utf-8")) | {"source_kind": "tabular", "mapping": "labs", "lines": 3}
        for line, row in enumerate(doc["lab_results"], 2):
            del row["page"]
            row["line"] = line
        path.write_text(json.dumps(doc), encoding="utf-8")
    _set_map(fx, {"glucose|urine": URINE_GLUCOSE})
    conn, _ = _cache(fx)
    return _rows(conn, "SELECT a.specimen, b.specimen FROM lab_results a JOIN lab_results b ON a.duplicate_of = b.id "
                       "WHERE a.doc_id IN (?, ?) ORDER BY a.id", "c" * 16, "d" * 16)


def test_a_result_with_no_specimen_joins_its_like_before_a_urine_one(fx):
    pairs = _cum_pairs(fx, [None], ["Urine", None])
    assert pairs == [(None, None)]


@pytest.mark.parametrize("docs", [([None], ["Urine", "Serum"]), (["Urine", "Serum"], [None])])
def test_a_result_with_no_specimen_and_two_candidates_joins_neither(fx, docs):
    assert _cum_pairs(fx, *docs) == []


def test_a_result_with_no_specimen_still_joins_its_only_match(fx):
    assert len(_cum_pairs(fx, [None], ["Urine"])) == 1


def test_a_specimen_is_checked_across_the_whole_group(fx):
    """The row with none is already one result with a serum row, by its code, so a urine row of the export can't join."""
    _verified(fx, "e" * 16, [_lab("Glucose", "5", "mg/dL", specimen="Serum", loinc=GLUCOSE)])
    for doc_id, row in (("c" * 16, _lab("Glucose", "5", "mg/dL", loinc=GLUCOSE)), ("d" * 16, _lab("Glucose", "5", "mg/dL", specimen="Urine"))):
        _verified(fx, doc_id, [row])
        path = fx.data_root / "verified" / "pa" / f"{doc_id}.json"
        doc = json.loads(path.read_text(encoding="utf-8")) | {"source_kind": "tabular", "mapping": "labs", "lines": 3}
        del doc["lab_results"][0]["page"]
        doc["lab_results"][0]["line"] = 2
        path.write_text(json.dumps(doc), encoding="utf-8")
    _set_map(fx, {})
    conn, _ = _cache(fx)
    pairs = _rows(conn, "SELECT a.specimen, b.specimen FROM lab_results a JOIN lab_results b ON a.duplicate_of = b.id "
                        "WHERE a.doc_id IN (?, ?, ?)", "c" * 16, "d" * 16, "e" * 16)
    assert len(pairs) == 1 and "Urine" not in pairs[0]


def test_a_cache_from_before_the_map_was_recorded_is_behind_only_a_map_with_specimens(fx):
    conn, _ = _cache(fx)
    entries = normalize.load_map(fx.data_root)
    assert not normalize.map_behind(conn, entries) and normalize.map_behind(conn, entries | {"glucose": GLUCOSE})
    conn.execute("DELETE FROM meta WHERE key = 'loinc_map'")
    assert not normalize.map_behind(conn, entries) and normalize.map_behind(conn, entries | {"glucose|urine": URINE_GLUCOSE})
