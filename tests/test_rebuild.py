"""`diagnoser rebuild`: deterministic and offline (PLAN §4.4, §7 Rebuild)."""

import socket

import pytest

from diagnoser.errors import UserError
from diagnoser.rebuild import dump_hash, run_rebuild


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("rebuild tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.mark.real_disk_flush
def test_two_rebuilds_give_identical_dump_hashes(fx, no_network):
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert {k: counts[k] for k in ("profiles", "documents", "events")} == {"profiles": 2, "documents": 5, "events": 2}
    first = dump_hash(fx.ctx.cache_db)
    run_rebuild(fx.ctx, fx.cfg)
    assert dump_hash(fx.ctx.cache_db) == first


@pytest.mark.plants_files
def test_rebuild_refuses_a_failing_layout(fx):
    (fx.data_root / "private" / "profiles (conflict).toml").write_text("", encoding="utf-8")
    with pytest.raises(UserError):
        run_rebuild(fx.ctx, fx.cfg)


def test_rebuild_cleans_our_interrupted_writes(fx):
    (fx.data_root / "mappings" / "aliases.json.0a1b2c3d.tmp").write_text("x", encoding="utf-8")
    _, removed = run_rebuild(fx.ctx, fx.cfg)
    assert removed == 1


def test_stray_tmp_files_are_not_read_as_events(fx):
    """The layout check only warns about a .tmp file that isn't ours, so rebuild must step over it."""
    run_rebuild(fx.ctx, fx.cfg)
    clean = dump_hash(fx.ctx.cache_db)
    events = fx.data_root / "events"
    for p in (events / "stray.tmp", events / "pa" / "stray.tmp", events / "pa" / "2025-03" / "stray.tmp"):
        p.write_text("{}\n", encoding="utf-8")
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert {k: counts[k] for k in ("profiles", "documents", "events")} == {"profiles": 2, "documents": 5, "events": 2}
    assert dump_hash(fx.ctx.cache_db) == clean


def test_bad_event_line_is_reported_without_content(fx):
    month = fx.data_root / "events" / "pa" / "2025-03"
    (month / "desktop-2025-03-15.jsonl").write_text("{not json about Quillon\n", encoding="utf-8")
    with pytest.raises(UserError) as exc:
        run_rebuild(fx.ctx, fx.cfg)
    assert "Quillon" not in str(exc.value)


def test_cli_rebuild_prints_counts(fx, run):
    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    assert "2 profile(s), 5 document(s), 2 event(s), 4 record(s)" in out


# ---- the §5.1 record tables (records.py) -------------------------------------------

import json
import sqlite3

from diagnoser.records import RECORD_COLUMNS


def _rows(db, sql):
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _verified_path(fx):
    return next((fx.data_root / "verified" / "pa").glob("[0-9a-f]*.json"))


def test_rebuild_loads_verified_records(fx, no_network):
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["lab_results"] == 3 and counts["follow_ups"] == 1
    db = fx.ctx.cache_db
    labs = _rows(db, "SELECT analyte_raw, value_num, comparator, ref_high FROM lab_results ORDER BY id")
    assert labs[1] == ("LDL cholesterol", 112.0, None, 100.0)
    (status, verified_at, extractor), = _rows(db, "SELECT status, verified_at, extractor_version FROM documents WHERE status = 'verified'")
    assert (status, extractor) == ("verified", "fixture") and verified_at
    assert _rows(db, "SELECT status FROM follow_ups") == [("open",)]


def test_every_record_table_loads_and_rebuilds_identically(fx, no_network):
    """One item in every table, with the profile filled in for conditions and allergies."""
    path = _verified_path(fx)
    v = json.loads(path.read_text(encoding="utf-8"))
    v |= {
        "conditions": [{"label": "Zindlewort syndrome", "icd10": "K99.60", "status": "active", "onset": "2025-02", "page": 1}],
        "allergies": [{"substance": "penicillin", "reaction": "hives", "basis": "clinician", "page": 1}],
        "imaging_studies": [{"page": 1, "modality": "US", "region": "foot", "impression": "synthetic shimmer"}],
        "measurements": [{"page": 1, "kind": "bone_density", "name": "T-score", "value_raw": "-0.4", "value_num": -0.4}],
        "immunizations": [{"page": 1, "vaccine": "Tdap", "given_at": "2019", "status": "given"}],
        "procedures": [{"page": 1, "name": "Colonoscopy", "status": "planned"}],
        "family_history": [{"page": 1, "relation": "mother", "condition": "Zindlewort syndrome", "status": "present"}],
        "questionnaires": [{"page": 1, "instrument": "PHQ-9", "score_raw": "9", "score_num": 9, "score_max": 27, "answered_at": "2025-02-01"}],
        "cultures": [{"page": 1, "specimen": "Urine", "organism": "Escherichia coli", "collected_at": "2025-02-01"}],
        "susceptibilities": [{"page": 1, "organism": "Escherichia coli", "antibiotic": "Ampicillin", "value_raw": ">=32", "result": "R"}],
        "notes": [{"page": 1, "section": "assessment", "text": "Synthetic narrative."}],
        "med_mentions": [{"page": 1, "name_raw": "Examplestatin 20 mg", "dose_raw": "20 mg", "context": "med_list"}],
        "ideas": [{"page": 1, "kind": "cause", "label": "Zindlewort deficiency", "raised_by": "ai", "ruled_out_by": "clinician"}],
        "symptoms": [{"page": 1, "title": "tingling in both feet", "onset": "March 2024", "status": "active"}],
    }
    path.write_text(json.dumps(v), encoding="utf-8")
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert all(counts[t] >= 1 for t in RECORD_COLUMNS)
    db = fx.ctx.cache_db
    assert _rows(db, "SELECT p.token FROM conditions c JOIN profiles p USING (profile_id)") == [("pa",)]
    assert _rows(db, "SELECT p.token FROM allergies a JOIN profiles p USING (profile_id)") == [("pa",)]
    assert _rows(db, "SELECT name_raw, doc_date, context FROM record_med_mentions") == [("Examplestatin 20 mg", v["doc_date"], "med_list")]
    first = dump_hash(db)
    run_rebuild(fx.ctx, fx.cfg)
    assert dump_hash(db) == first


def test_loading_is_idempotent(fx, no_network):
    """Rebuild replaces the cache: a second run neither adds rows nor changes ids."""
    run_rebuild(fx.ctx, fx.cfg)
    before = _rows(fx.ctx.cache_db, "SELECT id, doc_id, analyte_raw FROM lab_results ORDER BY id")
    run_rebuild(fx.ctx, fx.cfg)
    assert _rows(fx.ctx.cache_db, "SELECT id, doc_id, analyte_raw FROM lab_results ORDER BY id") == before


@pytest.mark.parametrize(
    "change, needle",
    [
        (lambda v: v.update(results=[]), "unknown key `results`"),
        (lambda v: v["lab_results"][0].update(value="5.4"), "unknown key `value`"),
        (lambda v: v["lab_results"][0].pop("analyte_raw"), "no `analyte_raw`"),
        (lambda v: v["lab_results"][0].update(unit_raw={"x": 1}), "nested value"),
        (lambda v: v.update(doc_id="0" * 16), "different doc_id"),
        (lambda v: v.update(facility={"x": 1}), "nested value"),
        (lambda v: v.update(quality="fair"), "`quality` isn't one of"),
        (lambda v: v["follow_ups"][0].update(status="later"), "`status` isn't one of"),
        (lambda v: v.update(allergies=[{"substance": "x", "basis": "guess"}]), "`basis` isn't one of"),
        (lambda v: v.update(notes={"text": "x"}), "isn't a list"),
        (lambda v: v.update(notes=["x"]), "isn't an object"),
    ],
)
def test_a_malformed_verified_document_is_refused_by_key_not_value(fx, change, needle):
    path = _verified_path(fx)
    v = json.loads(path.read_text(encoding="utf-8"))
    change(v)
    path.write_text(json.dumps(v), encoding="utf-8")
    with pytest.raises(UserError) as exc:
        run_rebuild(fx.ctx, fx.cfg)
    assert needle in str(exc.value)
    assert "5.4" not in str(exc.value)


def test_the_same_doc_in_two_profiles_is_refused(fx):
    path = _verified_path(fx)
    (fx.data_root / "verified" / "pb").mkdir()
    (fx.data_root / "verified" / "pb" / path.name).write_bytes(path.read_bytes())
    with pytest.raises(UserError, match="more than one profile"):
        run_rebuild(fx.ctx, fx.cfg)


@pytest.mark.parametrize("text, needle", [("{not json", "isn't valid JSON"), ("[1, 2]", "isn't a JSON object")])
def test_a_verified_file_that_isnt_a_json_object_is_refused(fx, text, needle):
    _verified_path(fx).write_text(text, encoding="utf-8")
    with pytest.raises(UserError, match=needle):
        run_rebuild(fx.ctx, fx.cfg)


@pytest.mark.parametrize("line", ["[1, 2]", '"a note about Quillon"', "42", "null", "true"])
def test_an_event_line_that_isnt_an_object_is_refused_by_line(fx, line):
    month = fx.data_root / "events" / "pa" / "2025-03"
    month.mkdir(parents=True, exist_ok=True)
    good = '{"id": "ev-1", "ts": "2025-03-15T00:00:00Z", "kind": "note"}'
    (month / "desktop-2025-03-15.jsonl").write_text(f"{good}\n{line}\n", encoding="utf-8")
    with pytest.raises(UserError) as exc:
        run_rebuild(fx.ctx, fx.cfg)
    msg = str(exc.value)
    assert "events/pa/2025-03/desktop-2025-03-15.jsonl" in msg and "line 2" in msg and "JSON object" in msg and "Quillon" not in msg


# ---- Garmin (garmin.py) -------------------------------------------------------------


def _garmin_import(fx):
    import shutil

    from diagnoser import garmin

    shutil.copyfile(fx.files["garmin_zip"], fx.data_root / "inbox" / "garmin-export.zip")
    rep = garmin.run_import(fx.data_root, today="2026-11-30")
    assert rep.imported == 1


_GARMIN_ROWS = (
    "SELECT p.token, COUNT(*) FROM {} JOIN profiles p USING (profile_id) GROUP BY p.token ORDER BY p.token"
)


def test_rebuild_fills_the_garmin_tables_once(fx, no_network):
    _garmin_import(fx)
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert (counts["garmin_activities"], counts["biometrics_daily"]) == (6, 7 + 3 * 3)
    db = fx.ctx.cache_db
    acts = _rows(db, "SELECT * FROM garmin_activities ORDER BY profile_id, activity_key")
    bio = _rows(db, "SELECT * FROM biometrics_daily ORDER BY profile_id, date, source, metric")
    assert _rows(db, _GARMIN_ROWS.format("garmin_activities")) == [("pa", 6)]  # pb has no garmin flag: nothing
    assert _rows(db, _GARMIN_ROWS.format("biometrics_daily")) == [("pa", 16)]
    assert _rows(db, "SELECT SUM(activities) FROM garmin_weekly") == [(6,)]
    first = dump_hash(db)
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert (counts["garmin_activities"], counts["biometrics_daily"]) == (6, 16)
    assert _rows(db, "SELECT * FROM garmin_activities ORDER BY profile_id, activity_key") == acts
    assert _rows(db, "SELECT * FROM biometrics_daily ORDER BY profile_id, date, source, metric") == bio
    assert dump_hash(db) == first


def test_rebuild_without_a_garmin_import_leaves_the_tables_empty(fx, no_network):
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert (counts["garmin_activities"], counts["biometrics_daily"]) == (0, 0)
    db = fx.ctx.cache_db
    assert _rows(db, "SELECT value FROM meta WHERE key = 'schema_version'") == [("m1.19-papers-compared",)]
    for table in ("garmin_activities", "garmin_weekly", "biometrics_daily"):
        assert _rows(db, f"SELECT COUNT(*) FROM {table}") == [(0,)]


def test_the_garmin_flag_governs_the_import_not_the_rebuild(fx):
    """Rebuild derives the cache from the import folders; dropping the flag later doesn't drop the rows."""
    _garmin_import(fx)
    toml = fx.data_root / "private" / "profiles.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("garmin = true", "garmin = false"), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    assert _rows(fx.ctx.cache_db, _GARMIN_ROWS.format("garmin_activities")) == [("pa", 6)]


def test_the_page_and_the_cache_order_same_second_events_alike(fx):
    """events.read sorts as rebuild does (ts, day, machine, seq), never by the random id."""
    import json
    import sqlite3

    from diagnoser import events
    from diagnoser.rebuild import build

    ts = "2026-11-30T12:00:00Z"
    folder = fx.data_root / "events" / "pa" / "2026-11"
    folder.mkdir(parents=True, exist_ok=True)
    lines = [{"id": "ev-ffffffffffffffff", "ts": ts, "kind": "probe", "n": 1}, {"id": "ev-0000000000000000", "ts": ts, "kind": "probe", "n": 2}]
    (folder / "laptop-2026-11-30.jsonl").write_text("".join(json.dumps(e) + "\n" for e in lines), encoding="utf-8")
    (folder / "desktop-2026-11-30.jsonl").write_text(json.dumps({"id": "ev-9", "ts": ts, "kind": "probe", "n": 0}) + "\n", encoding="utf-8")
    page = [ev["n"] for _p, ev in events.read(fx.data_root, ("probe",))]
    conn = sqlite3.connect(":memory:")
    try:
        build(conn, fx.data_root)
        cache = [json.loads(p)["n"] for (p,) in conn.execute("SELECT payload FROM events WHERE kind = 'probe' ORDER BY ts, day, machine, seq")]
    finally:
        conn.close()
    assert page == cache == [0, 1, 2]
    assert [ev["n"] for _p, ev in events.read(fx.data_root, ("probe",), "pa")] == [0, 1, 2]


def test_events_in_unknown_profile_folder_are_ignored(fx):
    import json

    folder = fx.data_root / "events" / "pz" / "2026-11"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "desktop-2026-11-30.jsonl").write_text(
        json.dumps({"id": "ev-0000000000000001", "ts": "2026-11-30T12:00:00Z", "kind": "probe"}) + "\n",
        encoding="utf-8",
    )
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["events"] == 2


@pytest.mark.parametrize("bad", [
    {"id": "ev-0000000000000001", "ts": {"bad": 1}, "kind": "probe"},
    {"id": ["bad"], "ts": "2026-11-30T12:00:00Z", "kind": "probe"},
])
def test_malformed_event_ts_or_id_is_refused(fx, bad):
    import json

    folder = fx.data_root / "events" / "pa" / "2026-11"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "desktop-2026-11-30.jsonl").write_text(json.dumps(bad) + "\n", encoding="utf-8")
    with pytest.raises(UserError, match="malformed event time or id"):
        run_rebuild(fx.ctx, fx.cfg)
