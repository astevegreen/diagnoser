"""`diagnoser import`: FHIR bundles into verified/ and the record tables (M1.1, PLAN §7)."""

import json
import shutil
import socket
import sqlite3

import pytest

from diagnoser import fhir
from diagnoser.fixtures import ADDRESS, MRN, OWNER, SPOUSE, fhir_bundle
from diagnoser.layout import check_layout
from diagnoser.rebuild import dump_hash, run_rebuild
from diagnoser.scrub import MASK, Scrubber


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("import tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def _drop(fx, name="health-records.json"):
    dest = fx.data_root / "inbox" / name
    shutil.copy2(fx.files["fhir_bundle"], dest)
    return dest


def _verified(fx, profile="pa"):
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((fx.data_root / "verified" / profile).glob("[0-9a-f]*.json"))]


def _rows(db, sql):
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def test_a_bundle_becomes_one_verified_fhir_document(fx, no_network):
    _drop(fx)
    rep = fhir.run_import(fx.data_root, "desktop", today="2026-11-30")
    assert (rep.imported, rep.unmatched, rep.already) == (1, 0, 0)
    assert rep.rows == {"lab_results": 3, "conditions": 1, "allergies": 1}
    assert rep.skipped_resources == 2  # the DiagnosticReport and the MedicationStatement (M2a)
    doc = next(d for d in _verified(fx) if d["source_kind"] == "fhir")
    assert doc["doc_date"] == "2025-03-14" and doc["extractor_version"] == fhir.EXTRACTOR_VERSION
    assert doc["conditions"] == [{"label": "Achilles tendinitis", "icd10": "M76.60", "onset": "2025-02"}]
    assert doc["allergies"] == [{"substance": "penicillin", "reaction": "hives", "basis": "clinician"}]


def test_a_comparator_is_kept(fx):
    _drop(fx)
    fhir.run_import(fx.data_root, "desktop")
    run_rebuild(fx.ctx, fx.cfg)
    rows = _rows(fx.ctx.cache_db, "SELECT comparator, value_raw, value_num, loinc FROM lab_results WHERE loinc = '1988-5'")
    assert rows == [("<", "<0.5", 0.5, "1988-5")]
    assert _rows(fx.ctx.cache_db, "SELECT count(*) FROM documents WHERE source_kind = 'fhir' AND status = 'verified'") == [(1,)]


def test_the_same_file_imported_twice_adds_nothing(fx, no_network):
    _drop(fx)
    fhir.run_import(fx.data_root, "desktop", today="2026-11-30")
    run_rebuild(fx.ctx, fx.cfg)
    first = dump_hash(fx.ctx.cache_db)

    _drop(fx, "health-records (1).json")  # the same bytes, dropped again a day later under another name
    rep = fhir.run_import(fx.data_root, "desktop", today="2026-12-01")
    assert (rep.imported, rep.already) == (0, 1)
    run_rebuild(fx.ctx, fx.cfg)
    assert dump_hash(fx.ctx.cache_db) == first
    archived = [p for p in (fx.data_root / "imports" / "pa" / "fhir").rglob("*") if p.is_file()]
    assert len(archived) == 1
    assert not any(p.name.startswith("health-records") for p in (fx.data_root / "inbox").iterdir())


def test_the_inbox_and_imports_pass_the_layout_check(fx):
    _drop(fx)
    fhir.run_import(fx.data_root, "desktop", today="2026-11-30")
    rep = check_layout(fx.data_root)
    assert rep.ok, rep.details()
    assert not any(c.endswith(".json") for c in rep.import_candidates)


def test_no_identifier_reaches_the_verified_file(fx):
    bundle = fhir_bundle()
    # Plant identifiers in the free text an import keeps.
    for e in bundle["entry"]:
        r = e["resource"]
        if r["resourceType"] == "Condition":
            r["code"]["text"] = f"Achilles tendinitis, per note for {OWNER} at {ADDRESS}"
        if r["resourceType"] == "AllergyIntolerance":
            r["reaction"][0]["manifestation"][0]["text"] = f"hives (chart {MRN})"
    (fx.data_root / "inbox" / "planted.json").write_text(json.dumps(bundle), encoding="utf-8")
    fhir.run_import(fx.data_root, "desktop")
    text = "\n".join(p.read_text(encoding="utf-8") for p in (fx.data_root / "verified").rglob("[0-9a-f]*.json")).lower()
    for s in fx.planted:
        assert s.lower() not in text, s
    assert "achilles tendinitis" in text and MASK.lower() in text


def test_a_patient_matching_no_profile_stays_in_the_inbox(fx):
    bundle = fhir_bundle()
    for e in bundle["entry"]:
        if e["resource"]["resourceType"] == "Patient":
            e["resource"]["name"] = [{"text": "Nobody Weknow"}]
            e["resource"]["identifier"] = []
    path = fx.data_root / "inbox" / "unknown.json"
    path.write_text(json.dumps(bundle), encoding="utf-8")
    rep = fhir.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.unmatched) == (0, 1) and path.exists()


def test_a_patient_matching_both_profiles_stays_in_the_inbox(fx):
    bundle = fhir_bundle()
    for e in bundle["entry"]:
        if e["resource"]["resourceType"] == "Patient":
            e["resource"]["name"].append({"text": SPOUSE})
    (fx.data_root / "inbox" / "both.json").write_text(json.dumps(bundle), encoding="utf-8")
    assert fhir.run_import(fx.data_root, "desktop").unmatched == 1


def test_other_files_are_left_alone(fx):
    shutil.copy2(fx.files["takeout_zip"], fx.data_root / "inbox")
    (fx.data_root / "inbox" / "notes.json").write_text(json.dumps({"hello": 1}), encoding="utf-8")
    rep = fhir.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.not_fhir) == (0, 2)
    assert (fx.data_root / "inbox" / fx.files["takeout_zip"].name).exists()


def test_cli_import_prints_counts_only(fx, run):
    _drop(fx)
    code, out, err = run(fx.ctx, "import")
    assert code == 0, err
    assert "Imported 1 FHIR bundle(s): 3 lab result(s), 1 condition(s), 1 allerg(ies)" in out
    for s in fx.planted:
        assert s.lower() not in (out + err).lower()


# ---- the scrubber ---------------------------------------------------------------


def test_scrubber_removes_names_parts_and_identifiers(fx):
    scrub = Scrubber.from_identities(fx.files["identities"])
    text = scrub(f"Seen with {SPOUSE}; Quillon called from {ADDRESS}, chart {MRN.lower()}.")
    assert all(s.lower() not in text.lower() for s in (SPOUSE, "Quillon", ADDRESS, MRN))
    assert text.startswith("Seen with [redacted]")


def test_scrubber_leaves_values_and_ordinary_words(fx):
    scrub = Scrubber.from_identities(fx.files["identities"])
    assert scrub("LDL cholesterol 112 mg/dL (<100)") == "LDL cholesterol 112 mg/dL (<100)"
    assert scrub(None) is None and scrub(5.4) == 5.4
