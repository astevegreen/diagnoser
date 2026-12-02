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


@pytest.mark.parametrize(("loinc", "unit"), sorted({(c, u) for c, (_, factors) in normalize.UNITS.items() for u in factors} | set(CONVERTED)))
def test_every_unit_factor_converts_value_and_both_bounds(fx, loinc, unit):
    assert (loinc, unit) in CONVERTED, "a unit new to the table needs its expected values here"
    _verified(fx, "e" * 16, [_lab("Any name", "2", unit, loinc=loinc, ref_low=1, ref_high=3)])
    conn, _ = _cache(fx)
    ((std, *numbers),) = _rows(conn, "SELECT unit_std, value_std, ref_low_std, ref_high_std FROM lab_results WHERE doc_id = ?", "e" * 16)
    assert (std, *numbers) == (CONVERTED[loinc, unit][0], *map(pytest.approx, CONVERTED[loinc, unit][1:]))


def test_spellings_of_one_unit_are_one_unit(fx):
    _verified(fx, "3" * 16, [_lab("TSH", "2.0", "µIU/mL", collected_at="2025-06-01"), _lab("TSH", "2.2", "uIU/ml", collected_at="2025-07-01")])
    conn, _ = _cache(fx)
    assert _rows(conn, "SELECT value_std, unit_std FROM lab_results WHERE doc_id = ? ORDER BY id", "3" * 16) == [(2.0, "mIU/L"), (2.2, "mIU/L")]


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
