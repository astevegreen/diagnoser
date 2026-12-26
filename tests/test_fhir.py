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
    assert rep.rows == {"lab_results": 3, "conditions": 1, "ideas": 0, "allergies": 1, "med_mentions": 1, "measurements": 2, "immunizations": 1, "procedures": 1, "family_history": 1,
                        "questionnaires": 1, "cultures": 1, "susceptibilities": 1}
    assert rep.skipped_resources == 4  # the DiagnosticReport, the vaccination not done, the answer to one question and the antibiotic tied to no culture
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


def _loinc(code, display):
    return {"coding": [{"system": "http://loinc.org", "code": code, "display": display}]}


def _q(value, unit=None, comparator=None):
    return {k: v for k, v in {"value": value, "unit": unit, "comparator": comparator}.items() if v is not None}


@pytest.mark.parametrize("value, expected", [
    ({"valueInteger": 7}, {"value_num": 7, "value_raw": "7"}),
    ({"valueInteger": 0}, {"value_num": 0, "value_raw": "0"}),
    ({"valueBoolean": True}, {"value_text": "true", "value_raw": "true"}),
    ({"valueBoolean": False}, {"value_text": "false", "value_raw": "false"}),
    ({"valueRange": {"low": _q(3, "mg/dL"), "high": _q(5, "mg/dL")}}, {"value_text": "3-5 mg/dL", "value_raw": "3-5 mg/dL"}),
    ({"valueRange": {"low": _q(3, "mg/dL"), "high": _q(5, "g/L")}}, {"value_text": "3 mg/dL-5 g/L", "value_raw": "3 mg/dL-5 g/L"}),
    ({"valueRange": {"low": _q(2.5)}}, {"value_text": ">=2.5", "value_raw": ">=2.5"}),
    ({"valueRange": {"high": _q(9, "U/L")}}, {"value_text": "<=9 U/L", "value_raw": "<=9 U/L"}),
    ({"valueRatio": {"numerator": _q(1), "denominator": _q(128)}}, {"value_text": "1:128", "value_raw": "1:128"}),
    ({"valueRatio": {"numerator": _q(1, comparator="<"), "denominator": _q(10)}}, {"value_text": "<1:10", "value_raw": "<1:10"}),
    ({"valueDateTime": "2025-04-01"}, {"value_text": "2025-04-01", "value_raw": "2025-04-01"}),
    ({"valueTime": "07:30:00"}, {"value_text": "07:30:00", "value_raw": "07:30:00"}),
    ({"valuePeriod": {"start": "2025-04-01", "end": "2025-04-03"}}, {"value_text": "2025-04-01 to 2025-04-03", "value_raw": "2025-04-01 to 2025-04-03"}),
    ({"valuePeriod": {"start": "2025-04-01"}}, {"value_text": "from 2025-04-01", "value_raw": "from 2025-04-01"}),
])
def test_every_r4_value_kind_but_sampled_data_is_kept(value, expected):
    obs = {"code": _loinc("0000-0", "Test analyte")} | value
    rows, unread = fhir.lab_results(obs, Scrubber([]))
    assert (rows, unread) == ([{"analyte_raw": "Test analyte", "loinc": "0000-0"} | expected], False)


@pytest.mark.parametrize("value", [
    {"valueSampledData": {"origin": {"value": 0}, "period": 10, "dimensions": 1, "data": "1 2 3"}},
    {"valueAttachment": {"contentType": "text/plain"}},  # a kind newer than R4
    {"valueInteger": "7"},  # not shaped as R4 says
    {"valueBoolean": "yes"},
    {"valueRange": "3-5"},
    {"valueRange": {"low": "3", "high": _q(5)}},
    {"valueRatio": ["1", "128"]},
    {"valueRatio": {"numerator": 1, "denominator": _q(128)}},
    {"valuePeriod": "2025-04-01/2025-04-03"},
])
def test_a_value_kind_not_read_is_flagged_not_dropped_silently(value):
    rows, unread = fhir.lab_results({"code": {"text": "Trace"}} | value, Scrubber([]))
    assert (rows, unread) == ([], True)


def test_an_empty_value_is_no_value():
    for value in ({"valueRange": {}}, {"valueRatio": {"numerator": _q(1)}}, {"valuePeriod": {}}, {"valueDateTime": ""}):
        assert fhir.lab_results({"code": {"text": "x"}} | value, Scrubber([])) == ([], False), value


def test_each_component_is_a_row_with_its_own_code_range_and_flag():
    obs = {
        "status": "final",
        "code": _loinc("85354-9", "Blood pressure panel"),
        "effectiveDateTime": "2025-04-01",
        "specimen": {"display": "arm"},
        "valueString": "seated",  # a top-level value beside components: both are kept
        "component": [
            {"code": _loinc("8480-6", "Systolic blood pressure"), "valueQuantity": _q(118, "mm[Hg]"),
             "referenceRange": [{"high": {"value": 120}}], "interpretation": [{"coding": [{"code": "N"}]}]},
            {"code": _loinc("8462-4", "Diastolic blood pressure"), "valueQuantity": _q(76, "mm[Hg]"),
             "referenceRange": [{"high": {"value": 80}}]},
            {"code": {"text": "Cuff size"}, "valueCodeableConcept": {"text": "adult"}},
            {"code": {"text": "Not measured"}, "dataAbsentReason": {"text": "not asked"}},  # no value: no row
        ],
        "referenceRange": [{"text": "the panel's own range"}],
        "interpretation": [{"coding": [{"code": "A"}]}],
    }
    rows, unread = fhir.lab_results(obs, Scrubber([]))
    assert not unread
    shared = {"collected_at": "2025-04-01", "specimen": "arm"}
    assert rows == [
        {"analyte_raw": "Blood pressure panel", "loinc": "85354-9", "value_text": "seated", "value_raw": "seated",
         "ref_text": "the panel's own range", "flag": "A"} | shared,
        {"analyte_raw": "Systolic blood pressure", "loinc": "8480-6", "value_num": 118, "value_raw": "118", "unit_raw": "mm[Hg]",
         "ref_high": 120, "flag": "N"} | shared,
        {"analyte_raw": "Diastolic blood pressure", "loinc": "8462-4", "value_num": 76, "value_raw": "76", "unit_raw": "mm[Hg]",
         "ref_high": 80} | shared,
        {"analyte_raw": "Cuff size", "value_text": "adult", "value_raw": "adult"} | shared,
    ]
    assert fhir.lab_result(obs, Scrubber([]))["value_text"] == "seated"  # the Observation's own value only


def test_a_component_not_read_flags_the_observation_and_keeps_the_rest():
    obs = {
        "code": {"text": "Trace panel"},
        "component": [
            {"code": {"text": "Rate"}, "valueInteger": 61},
            {"code": {"text": "Waveform"}, "valueSampledData": {"origin": {"value": 0}, "period": 10, "dimensions": 1}},
        ],
    }
    rows, unread = fhir.lab_results(obs, Scrubber([]))
    assert unread and [r["analyte_raw"] for r in rows] == ["Rate"]


def test_a_status_with_no_result_drops_the_components_too():
    obs = {"status": "entered-in-error", "code": {"text": "x"}, "component": [{"code": {"text": "y"}, "valueInteger": 1}]}
    assert fhir.lab_results(obs, Scrubber([])) == ([], False)


def _value_kinds_bundle():
    """The fixture bundle, plus one observation per value kind, two with components and one not read."""
    bundle = fhir_bundle()
    template = next(e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == "Observation")
    base = {k: v for k, v in template.items() if not k.startswith("value") and k not in ("referenceRange", "interpretation")}
    added = [
        ("obs-int", "0001-1", {"valueInteger": 3}),
        ("obs-ratio", "0002-2", {"valueRatio": {"numerator": _q(1), "denominator": _q(64)}}),
        ("obs-range", "0003-3", {"valueRange": {"low": _q(2, "mmol/L"), "high": _q(4, "mmol/L")}}),
        ("obs-bool", "0004-4", {"valueBoolean": False}),
        ("obs-date", "0005-5", {"valueDateTime": "2025-02-20"}),
        ("obs-panel", "0006-6", {"component": [
            {"code": _loinc("0007-7", "Part one"), "valueQuantity": _q(10, "U/L")},
            {"code": _loinc("0008-8", "Part two"), "valueQuantity": _q(10, "U/L")},  # same value: its own row all the same
        ]}),
        ("obs-both", "0009-9", {"valueQuantity": _q(42, "U/L"), "component": [{"code": _loinc("0010-0", "Part three"), "valueInteger": 2}]}),
        ("obs-wave", "0011-1", {"valueSampledData": {"origin": {"value": 0}, "period": 10, "dimensions": 1, "data": "1 2"}}),
    ]
    for rid, code, value in added:
        bundle["entry"].append({"resource": base | {"id": rid, "code": _loinc(code, f"Synthetic {rid}")} | value})
    return bundle


def test_a_bundle_keeps_every_value_kind_and_component(fx, run):
    (fx.data_root / "inbox" / "kinds.json").write_text(json.dumps(_value_kinds_bundle()), encoding="utf-8")
    code, out, err = run(fx.ctx, "import")
    assert code == 0, err
    assert "12 lab result(s)" in out  # the fixture's 3, five value kinds, two components, a value and its component
    assert "4 resource(s) skipped, 1 observation(s) with a value we don't read." in out
    (doc,) = (d for d in _verified(fx) if d["source_kind"] == "fhir")
    assert doc["extractor_version"] == "fhir-import-11"
    run_rebuild(fx.ctx, fx.cfg)
    rows = dict(_rows(fx.ctx.cache_db, "SELECT loinc, coalesce(value_text, value_raw) FROM lab_results WHERE loinc LIKE '00%'"))
    assert rows == {
        "0001-1": "3", "0002-2": "1:64", "0003-3": "2-4 mmol/L", "0004-4": "false", "0005-5": "2025-02-20",
        "0007-7": "10", "0008-8": "10", "0009-9": "42", "0010-0": "2",
    }
    keys = _rows(fx.ctx.cache_db, "SELECT k.key FROM row_keys k JOIN documents d USING (doc_id) WHERE k.tbl = 'lab_results' AND d.source_kind = 'fhir'")
    assert len(keys) == 12 == len(set(keys))  # component rows from one observation don't share a row key


def test_a_malformed_value_is_counted_and_the_bundle_still_imports(fx):
    bundle = _value_kinds_bundle()
    bundle["entry"] = [e for e in bundle["entry"] if e["resource"].get("id") != "obs-wave"]
    obs = next(e["resource"] for e in bundle["entry"] if e["resource"].get("id") == "obs-range")
    obs["valueRange"] = "2-4 mmol/L"  # a string where R4 has an object
    (fx.data_root / "inbox" / "malformed.json").write_text(json.dumps(bundle), encoding="utf-8")
    rep = fhir.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.refused) == (1, 0)
    assert (rep.rows["lab_results"], rep.unread_values, rep.skipped_resources) == (11, 1, 4)


def test_the_summary_names_unread_values_only_when_there_are_some():
    rep = fhir.ImportReport(imported=1)
    assert "value we don't read" not in fhir.summary(rep)
    rep.unread_values = 2
    assert "0 resource(s) skipped, 2 observation(s) with a value we don't read." in fhir.summary(rep)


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
    assert rep.rows == {"lab_results": 3, "conditions": 1, "ideas": 0, "allergies": 1, "med_mentions": 1, "measurements": 2, "immunizations": 1, "procedures": 1, "family_history": 1,
                        "questionnaires": 1, "cultures": 1, "susceptibilities": 1}
    assert rep.skipped_resources == 4 + 7  # the four of the bundle, and the seven above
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
    monkeypatch.setattr(fhir, "bundle_record", lambda b, d, s, m: ({"doc_id": d, "source_kind": "fhir", "notes_leak": SPOUSE}, 0, 0))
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


# ---- what an allergy's entry says beside its name ----------------------------------------------------------------


def _allergy_row(**res) -> dict:
    return fhir.allergy({"resourceType": "AllergyIntolerance", **res}, Scrubber([]))


def _reaction(text, severity=None, **more):
    return {"manifestation": [{"text": text}], **({"severity": severity} if severity else {}), **more}


@pytest.mark.parametrize(("more", "reaction", "severity"), [
    ({"note": [{"text": "went into shock"}], "reaction": [_reaction("rash", "mild", note=[{"text": "then shock"}])]}, "rash (mild), then shock; went into shock", None),
    ({"reaction": [_reaction("rash", "mild", note=[{"text": "then shock"}]), _reaction("wheeze", "severe")]}, "rash (mild), then shock; wheeze (severe)", None),
    ({"note": [{"text": "word " * 200 + "end"}]}, "word " * 200 + "end", None),
    ({"note": {"text": "one note, no list"}}, "one note, no list", None),
    ({"criticality": "high", "reaction": [_reaction("rash", "mild")]}, "rash (mild); criticality: high", None),
    ({"criticality": "high", "note": [{"text": "went into shock"}], "reaction": [_reaction("rash", "mild")]}, "rash (mild); criticality: high; went into shock", None),
    ({"criticality": "high", "note": [{"text": "went into shock"}], "reaction": [_reaction("rash")]}, "rash; criticality: high; went into shock", None),
    ({"reaction": [_reaction("rash", "mild", description="after an hour")]}, "rash (mild), after an hour", None),
    ({"note": [{"text": "went into shock"}], "reaction": [{"severity": "mild"}]}, "reaction not named (mild); went into shock", None),
    ({"reaction": [{"severity": "mild"}]}, None, "mild"),
    ({"criticality": "high", "reaction": [_reaction("rash", "mild"), _reaction("wheeze", "severe")]}, "rash (mild); wheeze (severe); criticality: high", None),
    ({"criticality": "low", "reaction": [_reaction("rash", "mild")]}, "rash", "mild"),
])
def test_notes_and_a_high_criticality_are_kept_beside_a_named_allergy(more, reaction, severity):
    row = _allergy_row(code={"text": "Penicillin"}, **more)
    assert (row["substance"], row.get("reaction"), row.get("severity"), row.get("certainty")) == ("Penicillin", reaction, severity, None)


def test_a_denial_gains_nothing_by_a_criticality():
    row = _allergy_row(code={"text": "No known allergies"}, criticality="high", reaction=[{"severity": "mild"}])
    assert "reaction" not in row and row["substance"] == "No known allergies"


@pytest.mark.parametrize(("reactions", "reaction", "severity"), [
    ([_reaction("hives", "mild"), _reaction("anaphylaxis", "severe")], "hives (mild); anaphylaxis (severe)", None),
    ([_reaction("hives"), _reaction("anaphylaxis", "severe")], "hives; anaphylaxis (severe)", None),
    ([_reaction("hives", "mild"), {"severity": "severe"}], "hives (mild); reaction not named (severe)", None),
    ([{"manifestation": [{"text": "hives"}, {"text": "wheeze"}], "severity": "mild"}, _reaction("anaphylaxis", "severe")], "hives, wheeze (mild); anaphylaxis (severe)", None),
    ([_reaction("hives", "severe"), _reaction("wheeze", "severe")], "hives (severe); wheeze (severe)", None),
    ([_reaction("hives", "mild"), {}], "hives", "mild"),
    ([{"description": "throat closed", "severity": "severe"}], "throat closed (severe)", None),
    ([_reaction("hives", description="hives"), {"manifestation": [{"coding": [{"system": "http://snomed.info/sct", "code": "39579001"}]}]}], "hives; SNOMED CT 39579001", None),
])
def test_each_severity_stays_beside_its_own_reaction_and_no_reaction_is_lost(reactions, reaction, severity):
    row = _allergy_row(code={"text": "Penicillin"}, reaction=reactions)
    assert (row["substance"], row.get("reaction"), row.get("severity")) == ("Penicillin", reaction, severity)


@pytest.mark.parametrize(("code", "causes", "name"), [
    ({"text": "Drug allergy"}, [{"text": "Penicillin"}, {"text": "penicillin"}, {"text": "Codeine"}], "Drug allergy; Penicillin; Codeine"),
    ({"text": "Penicillin"}, [{"text": " penicillin "}], "Penicillin"),
    ({"text": "Penicillin", "coding": [{"system": fhir.RXNORM, "code": "7980"}]}, [{"coding": [{"system": fhir.RXNORM, "code": "7980"}]}], "Penicillin"),
    ({"text": "Drug allergy"}, [{"coding": [{"system": fhir.RXNORM, "code": "7980"}]}], "Drug allergy; RxNorm 7980"),
    ({"coding": [{"system": "urn:x", "code": "q1"}]}, [{"text": "Penicillin"}], "Penicillin; code q1"),
    ({"text": "Drug allergy", "coding": [{"system": fhir.RXNORM, "code": "7980", "display": "Penicillin G"}]}, [], "Drug allergy; Penicillin G"),
    ({"text": "Penicillin", "coding": [{"system": "urn:x", "code": "9", "display": "Allergy to penicillin (disorder)"}]}, [], "Penicillin"),
    ({"text": "Penicillin", "coding": [{"system": "urn:x", "code": "9", "display": "Penicillin G"}]}, [], "Penicillin; Penicillin G"),
    ({"text": "Drug allergy", "coding": [{"system": fhir.RXNORM, "code": "7980"}]}, [{"coding": [{"system": fhir.RXNORM, "code": "7980"}]}], "Drug allergy; RxNorm 7980"),
    ({"coding": [{"system": fhir.RXNORM, "code": "7980"}]}, [{"coding": [{"system": "urn:x", "code": "LATEX"}]}], "unnamed allergy (RxNorm 7980); code LATEX"),
    ({"text": " ", "coding": [{"system": fhir.RXNORM, "code": "7980", "display": " Penicillin "}]}, [], "Penicillin"),
    ({"text": "  "}, [{"text": " "}], "unnamed allergy"),
    ({"text": "Drug allergy", "coding": [{"system": fhir.RXNORM, "code": "7980"}]}, [], "Drug allergy; RxNorm 7980"),
    ({"text": "Allergy to a drug", "coding": [{"system": "http://fdasis.nlm.nih.gov", "code": "Q42T66VG0C"}]}, [{"text": "Latex"}], "Allergy to a drug; Latex; UNII Q42T66VG0C"),
    ({"text": "Penicillin", "coding": [{"system": fhir.RXNORM, "code": "7980"}]}, [], "Penicillin"),
    ({"text": "Vitamin"}, [{"text": "Vitamin A"}], "Vitamin; Vitamin A"),
    ({"text": "Allergy to a penicillin"}, [{"text": "Penicillin"}], "Allergy to a penicillin"),
])
def test_every_substance_that_differs_from_the_name_is_kept(code, causes, name):
    row = _allergy_row(code=code, reaction=[{"substance": c} for c in causes])
    assert row["substance"] == name and "certainty" not in row


@pytest.mark.parametrize(("coding", "name"), [
    ({"system": "urn:oid:2.16.840.1.113883.6.88", "code": "7980"}, "unnamed allergy (RxNorm 7980)"),
    ({"system": "urn:oid:2.16.840.1.113883.4.9", "code": "Q42T66VG0C"}, "unnamed allergy (UNII Q42T66VG0C)"),
    ({"system": "https://fdasis.nlm.nih.gov", "code": "Q42T66VG0C"}, "unnamed allergy (UNII Q42T66VG0C)"),
    ({"system": "urn:x", "code": "PENICILLIN"}, "PENICILLIN"),
    ({"system": "urn:x", "code": "NOVOCAIN_ALLERGY"}, "NOVOCAIN_ALLERGY"),
    *(({"system": "urn:x", "code": code}, None) for code in ("1234", "NKDA1", "NOKNOWNALLERGY", "DRUG_ALLERGY", "ALG1", "UNK", "b2debeef-aa")),
])
def test_a_substances_code_beside_a_denial_is_an_allergy_to_check(coding, name):
    row = _allergy_row(code={"text": "No known allergies", "coding": [coding]})
    assert (row["substance"], row.get("certainty")) == ((name, "suspected") if name else ("No known allergies", None))


def test_an_rxnorm_oid_gives_the_rxcui():
    coding = [{"system": "urn:oid:2.16.840.1.113883.6.88", "code": "7980"}]
    assert _allergy_row(code={"text": "Penicillin", "coding": coding})["rxcui"] == "7980"
