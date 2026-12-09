"""`diagnoser import`: FHIR bundles into verified/ and the record tables (M1.1, PLAN §7)."""

import json
import shutil
import socket
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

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
    assert rep.rows == {"lab_results": 3, "conditions": 1, "allergies": 1, "med_mentions": 1}
    assert rep.skipped_resources == 1  # the DiagnosticReport
    doc = next(d for d in _verified(fx) if d["source_kind"] == "fhir")
    assert doc["doc_date"] == "2025-03-14" and doc["extractor_version"] == fhir.EXTRACTOR_VERSION
    assert doc["conditions"] == [{"label": "Zindlewort syndrome", "icd10": "K99.60", "onset": "2025-02"}]
    assert doc["allergies"] == [{"substance": "penicillin", "reaction": "hives", "basis": "clinician"}]


NEW_YORK = ZoneInfo("America/New_York")


@pytest.mark.parametrize("value, expected", [
    ("2025-01-16T02:00:00Z", "2025-01-15T21:00:00-05:00"),  # 21:00 local, the next day in UTC
    ("2025-07-16T01:00:00+00:00", "2025-07-15T21:00:00-04:00"),  # summer time
    ("2025-01-16T09:30:00+01:00", "2025-01-16T03:30:00-05:00"),  # another zone's offset
    ("2025-01-16T02:00Z", "2025-01-15T21:00:00-05:00"),  # no seconds
    ("2025-01-16T02:00:00.250Z", "2025-01-15T21:00:00.250000-05:00"),
    ("2025-01-16", "2025-01-16"),  # a date has no time to convert
    ("2025-01", "2025-01"),
    ("2025-01-16T02:00:00", "2025-01-16T02:00:00"),  # no zone: taken as written
    ("not a time", "not a time"),
    (None, None),
])
def test_a_time_with_a_zone_is_written_in_the_profiles_zone(value, expected):
    assert fhir.local_time(value, NEW_YORK) == expected


def test_without_a_zone_set_this_machines_zone_is_used():
    assert fhir.local_time("2025-01-16T02:00:00Z", None) == datetime.fromisoformat("2025-01-16T02:00:00+00:00").astimezone().isoformat()


def test_import_writes_times_in_the_profiles_zone(fx):
    bundle = fhir_bundle()
    for e in bundle["entry"]:
        if e["resource"]["resourceType"] == "Observation":
            e["resource"]["effectiveDateTime"] = "2025-01-16T02:00:00Z"
        if e["resource"]["resourceType"] == "Condition":
            e["resource"]["onsetDateTime"] = "2024-12-01T03:00:00Z"
    (fx.data_root / "inbox" / "evening.json").write_text(json.dumps(bundle), encoding="utf-8")
    assert fhir.run_import(fx.data_root, "desktop", zones={"pa": NEW_YORK, "pb": None}).imported == 1
    (doc,) = (d for d in _verified(fx) if d["source_kind"] == "fhir")
    assert {r["collected_at"] for r in doc["lab_results"]} == {"2025-01-15T21:00:00-05:00"}
    assert doc["doc_date"] == "2025-01-15" and doc["conditions"][0]["onset"] == "2024-11-30T22:00:00-05:00"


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
            r["code"]["text"] = f"Zindlewort syndrome, per note for {OWNER} at {ADDRESS}"
        if r["resourceType"] == "AllergyIntolerance":
            r["reaction"][0]["manifestation"][0]["text"] = f"hives (chart {MRN})"
    (fx.data_root / "inbox" / "planted.json").write_text(json.dumps(bundle), encoding="utf-8")
    fhir.run_import(fx.data_root, "desktop")
    text = "\n".join(p.read_text(encoding="utf-8") for p in (fx.data_root / "verified").rglob("[0-9a-f]*.json")).lower()
    for s in fx.planted:
        assert s.lower() not in text, s
    assert "zindlewort syndrome" in text and MASK.lower() in text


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


def test_cli_import_uses_the_profiles_zone_from_machine_toml(fx, run):
    cfg = fx.ctx.load()
    cfg.time_zones = {"pa": "Asia/Tokyo"}  # far from this machine and CI, so a dropped setting shows
    fx.ctx.machine_toml.write_text(cfg.to_toml(), encoding="utf-8")
    bundle = fhir_bundle()
    for e in bundle["entry"]:
        if e["resource"]["resourceType"] == "Observation":
            e["resource"]["effectiveDateTime"] = "2025-01-16T13:00:00Z"  # 22:00 in Tokyo
    (fx.data_root / "inbox" / "evening.json").write_text(json.dumps(bundle), encoding="utf-8")
    code, out, err = run(fx.ctx, "import")
    assert code == 0, err
    (doc,) = (d for d in _verified(fx) if d["source_kind"] == "fhir")
    assert {r["collected_at"] for r in doc["lab_results"]} == {"2025-01-16T22:00:00+09:00"}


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


# ---- the mapping paths, and refusals ------------------------------------------------


def test_observation_value_kinds_ranges_and_flags():
    scrub = Scrubber([])
    obs = {
        "resourceType": "Observation",
        "code": {"coding": [{"system": "http://loinc.org", "code": "5778-6", "display": "Color of urine"}]},
        "effectivePeriod": {"start": "2025-04-01"},
        "valueCodeableConcept": {"text": "yellow"},
    }
    assert fhir.lab_result(obs, scrub) == {
        "analyte_raw": "Color of urine", "loinc": "5778-6", "collected_at": "2025-04-01", "value_text": "yellow", "value_raw": "yellow",
    }
    obs = {
        "code": {"text": "Glucose"},
        "valueString": "see note",
        "referenceRange": [{"text": "70-99 fasting"}],
        "interpretation": [{"coding": [{"code": "H"}]}],
    }
    item = fhir.lab_result(obs, scrub)
    assert (item["value_text"], item["ref_text"], item["flag"]) == ("see note", "70-99 fasting", "H")
    assert fhir.lab_result({"code": {"text": "x"}}, scrub) is None  # no value: skipped


def _verification(kind, code):
    return {"coding": [{"system": f"http://terminology.hl7.org/CodeSystem/{kind}", "code": code}]}


def test_resources_recorded_by_mistake_are_not_imported(fx):
    bundle = fhir_bundle()
    by_id = {e["resource"]["id"]: e["resource"] for e in bundle["entry"]}

    def add(source, rid, **fields):
        bundle["entry"].append({"resource": by_id[source] | {"id": rid} | fields})

    for status in ("entered-in-error", "cancelled", "registered"):
        add("obs-ldl", f"obs-{status}", status=status, valueQuantity={"value": 612, "unit": "mg/dL"})
    for status in ("entered-in-error", "refuted"):
        add("cond-1", f"cond-{status}", code={"text": "Asthma"}, verificationStatus=_verification("condition-ver-status", status))
        add("alg-1", f"alg-{status}", code={"text": "latex"}, verificationStatus=_verification("allergyintolerance-verification", status))
    (fx.data_root / "inbox" / "mistakes.json").write_text(json.dumps(bundle), encoding="utf-8")
    rep = fhir.run_import(fx.data_root, "desktop")
    assert rep.rows == {"lab_results": 3, "conditions": 1, "allergies": 1, "med_mentions": 1}
    assert rep.skipped_resources == 1 + 7  # the DiagnosticReport, and the seven above
    doc = next(d for d in _verified(fx) if d["source_kind"] == "fhir")
    assert [r["value_num"] for r in doc["lab_results"]] == [5.4, 112, 0.5]
    assert [c["label"] for c in doc["conditions"]] == ["Zindlewort syndrome"]
    assert [a["substance"] for a in doc["allergies"]] == ["penicillin"]


@pytest.mark.parametrize("status", ["final", "amended", "corrected", "preliminary", "unknown", None])
def test_a_result_in_any_other_status_is_imported(status):
    obs = {"status": status, "code": {"text": "Glucose"}, "valueQuantity": {"value": 88, "unit": "mg/dL"}}
    assert fhir.lab_result(obs, Scrubber([]))["value_num"] == 88


@pytest.mark.parametrize("status", ["confirmed", "unconfirmed", "provisional", "differential"])
def test_a_diagnosis_or_allergy_not_called_a_mistake_is_imported(status):
    scrub = Scrubber([])
    assert fhir.condition({"code": {"text": "Asthma"}, "verificationStatus": _verification("condition-ver-status", status)}, scrub)
    assert fhir.allergy({"code": {"text": "latex"}, "verificationStatus": _verification("allergyintolerance-verification", status)}, scrub)


def test_a_verification_status_written_as_a_plain_code_is_read():
    scrub = Scrubber([])  # the older FHIR shape: a code, not a CodeableConcept
    assert fhir.condition({"code": {"text": "Asthma"}, "verificationStatus": "entered-in-error"}, scrub) is None
    assert fhir.condition({"code": {"text": "Asthma"}, "verificationStatus": "confirmed"}, scrub) == {"label": "Asthma"}


def test_condition_status_and_allergy_codes_and_severity():
    scrub = Scrubber([])
    cond = {"code": {"text": "Asthma"}, "clinicalStatus": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-clinical", "code": "active"}]}}
    assert fhir.condition(cond, scrub)["status"] == "active"
    alg = {
        "code": {"coding": [{"system": "http://www.nlm.nih.gov/research/umls/rxnorm", "code": "7980", "display": "penicillin G"}]},
        "criticality": "high",
    }
    assert fhir.allergy(alg, scrub) == {"substance": "penicillin G", "rxcui": "7980", "severity": "high", "basis": "clinician"}


def test_a_bundle_with_a_bom_is_read(fx):
    (fx.data_root / "inbox" / "bom.json").write_bytes(b"\xef\xbb\xbf" + fx.files["fhir_bundle"].read_bytes())
    assert fhir.run_import(fx.data_root, "desktop").imported == 1


def test_a_json_file_that_isnt_json_or_is_malformed_fhir_is_left_and_the_run_goes_on(fx, run):
    (fx.data_root / "inbox" / "a-broken.json").write_text("{not json", encoding="utf-8")
    bundle = fhir_bundle()
    bundle["entry"][1]["resource"]["code"]["coding"] = ["not an object"]
    (fx.data_root / "inbox" / "b-malformed.json").write_text(json.dumps(bundle), encoding="utf-8")
    _drop(fx, "c-good.json")
    code, out, err = run(fx.ctx, "import")
    assert code == 0, err
    assert "Imported 1 FHIR bundle(s)" in out and "1 refused, 1 other file(s)" in out
    assert "Files left in inbox/, and why" in out
    assert (fx.data_root / "inbox" / "a-broken.json").exists() and (fx.data_root / "inbox" / "b-malformed.json").exists()


def test_nothing_is_written_when_an_identifier_survives(fx, monkeypatch):
    monkeypatch.setattr(fhir, "bundle_record", lambda b, d, s, m: ({"doc_id": d, "source_kind": "fhir", "notes_leak": SPOUSE}, 0))
    _drop(fx)
    rep = fhir.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.refused) == (0, 1)
    assert not any(d.get("source_kind") == "fhir" for d in _verified(fx))


def test_a_redrop_is_archived_under_the_profile_that_owns_the_document(fx, monkeypatch):
    _drop(fx)
    fhir.run_import(fx.data_root, "desktop", today="2026-11-30")
    monkeypatch.setattr(fhir, "match_profile", lambda b, i: "pb")
    _drop(fx, "again.json")
    assert fhir.run_import(fx.data_root, "desktop", today="2026-12-01").already == 1
    assert not (fx.data_root / "imports" / "pb").exists()


@pytest.mark.parametrize(
    "text",
    ["SSN 123-45-6789 on file", "write to someone@example.org", "call (212) 555-0199", "MRN: AB12345",
     "Member ID 99881234", "lives at 22 Oak Hollow Road", "Springfield, IL 62704"],
)
def test_detectors_catch_shapes_the_list_misses(text):
    out = Scrubber([])(text)
    assert MASK in out


@pytest.mark.parametrize("text", ["Account reviewed", "Platelets 250 x10^3/uL (150-400)", "Repeat on 2025-06-14"])
def test_detectors_leave_ordinary_text(text):
    assert Scrubber([])(text) == text
