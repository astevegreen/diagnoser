"""Garmin import: the account data export into weekly activity volume, HRV and load (PLAN §6 M2b)."""

import json
import shutil
import sqlite3
import zipfile

import pytest
from conftest import confirm_settings

from diagnoser import garmin
from diagnoser.errors import UserError
from diagnoser.fixtures import (
    ADDRESS,
    GARMIN_ACTIVITIES,
    GARMIN_DEVICE_ID,
    GARMIN_PROFILE_ID,
    GARMIN_USER,
    garmin_activity,
    garmin_export,
)
from diagnoser.layout import check_layout
from diagnoser.rebuild import build as rebuild

TODAY = "2026-11-30"


def _drop(fx, name="garmin-export.zip", src=None):
    dest = fx.data_root / "inbox" / name
    shutil.copyfile(src or fx.files["garmin_zip"], dest)
    return dest


def _base(fx, profile="pa"):
    return fx.data_root / "imports" / profile / "garmin"


def _cache(fx):
    conn = sqlite3.connect(":memory:")
    rebuild(conn, fx.data_root)  # profiles and the rest; the Garmin hookup into rebuild comes later
    counts = garmin.build(conn, fx.data_root)
    return conn, counts


def _weekly(conn):
    return conn.execute(
        "SELECT iso_week, activity_type, activities, duration_s, distance_m, pace_s_per_km, training_load "
        "FROM garmin_weekly ORDER BY iso_week, activity_type"
    ).fetchall()


# ---- import ---------------------------------------------------------------------------


def test_import_archives_the_zip_beside_its_extract(fx):
    _drop(fx)
    rep = garmin.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.activities, rep.new_activities, rep.malformed, rep.missing) == (1, 6, 6, 0, {})
    assert (rep.hrv_days, rep.load_days) == (7, 3)
    assert not list((fx.data_root / "inbox").glob("*.zip"))
    (folder,) = garmin.import_dirs(_base(fx))
    assert folder.name.startswith(f"{TODAY}-")
    assert sorted(p.name for p in folder.iterdir()) == ["garmin-export.zip", "garmin.json", "import_order"]
    assert (folder / "garmin-export.zip").read_bytes() == fx.files["garmin_zip"].read_bytes()
    assert check_layout(fx.data_root).ok


def test_an_identical_zip_dropped_again_adds_nothing(fx):
    _drop(fx)
    garmin.run_import(fx.data_root, today=TODAY)
    _drop(fx, "garmin-export (1).zip")
    rep = garmin.run_import(fx.data_root, today="2026-12-01")
    assert (rep.imported, rep.already, rep.activities) == (0, 1, 0)
    assert not list((fx.data_root / "inbox").glob("*.zip"))  # the identical copy is dropped: one is archived
    assert len(garmin.import_dirs(_base(fx))) == 1


def test_a_later_export_is_deduplicated_by_activity_and_the_newest_wins(fx, tmp_path):
    _drop(fx)
    garmin.run_import(fx.data_root, today=TODAY)
    changed = [dict(a) for a in GARMIN_ACTIVITIES]
    changed[0]["distance"] = 1_000_000 + 50_000  # the same activity, corrected to 10.5 km in the later export
    later = changed + [garmin_activity(21000000007, "running", "2027-01-08T13:00:00Z", duration_s=1500, distance_m=5000)]
    _drop(fx, "later.zip", garmin_export(tmp_path / "later.zip", later))
    rep = garmin.run_import(fx.data_root, today="2027-01-09")
    assert (rep.imported, rep.activities, rep.new_activities) == (1, 7, 1)
    assert [d.name[:10] for d in garmin.import_dirs(_base(fx))] == [TODAY, "2027-01-09"]
    conn, counts = _cache(fx)
    assert counts["garmin_activities"] == 7
    assert conn.execute("SELECT COUNT(DISTINCT activity_key) FROM garmin_activities").fetchone() == (7,)
    dist, src = conn.execute(
        "SELECT distance_m, source_file FROM garmin_activities WHERE start_utc = '2026-12-21T12:00:00Z'"
    ).fetchone()
    assert dist == 10500.0 and src.startswith("garmin/2027-01-09-")


def test_malformed_records_are_counted_not_fatal(fx, tmp_path):
    bad = [
        {"activityType": "running", "startTimeGmt": 1798000000000},  # no activityId
        {"activityId": 31, "activityType": "running", "startTimeGmt": "soon"},
        {"activityId": 32, "activityType": "running", "startTimeGmt": 1798000000000, "distance": -5},
        {"activityId": 33, "activityType": "running", "startTimeGmt": 1798000000000, "duration": True},
        "not an activity",
    ]
    _drop(fx, src=garmin_export(tmp_path / "x.zip", GARMIN_ACTIVITIES + bad))
    rep = garmin.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.activities, rep.malformed) == (1, 6, 5)


def test_an_unreadable_member_file_is_counted_and_the_rest_imports(fx, tmp_path):
    path = garmin_export(tmp_path / "x.zip")
    with zipfile.ZipFile(path, "a") as zf:
        zf.writestr("DI_CONNECT/DI-Connect-Fitness/other_1_summarizedActivities.json", "{not json")
    _drop(fx, src=path)
    rep = garmin.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.activities, rep.malformed) == (1, 6, 1)


def test_missing_hrv_and_load_files_are_counted(fx, tmp_path):
    _drop(fx, src=garmin_export(tmp_path / "x.zip", hrv=False))
    rep = garmin.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.activities, rep.hrv_days, rep.load_days) == (1, 6, 0, 3)
    assert rep.missing == {"HRV file": 1}
    assert "Not in the export: HRV file (1)." in garmin.summary(rep)
    conn, counts = _cache(fx)
    assert conn.execute("SELECT COUNT(*) FROM biometrics_daily WHERE metric = 'hrv_overnight'").fetchone() == (0,)

    _drop(fx, "y.zip", garmin_export(tmp_path / "y.zip", [], hrv=False, load=False))
    rep = garmin.run_import(fx.data_root, today=TODAY)
    assert rep.imported == 1 and rep.missing == {"HRV file": 1, "training-load file": 1}


def test_an_export_without_an_activities_file_still_brings_hrv(fx, tmp_path):
    path = tmp_path / "x.zip"
    with zipfile.ZipFile(garmin_export(tmp_path / "full.zip")) as src, zipfile.ZipFile(path, "w") as dst:
        for info in src.infolist():
            if "summarizedActivities" not in info.filename:
                dst.writestr(info, src.read(info))
    _drop(fx, src=path)
    rep = garmin.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.activities, rep.hrv_days, rep.missing) == (1, 0, 7, {"activities file": 1})


def test_other_zips_are_left_for_the_other_importers(fx):
    _drop(fx, "takeout.zip", fx.files["takeout_zip"])
    (fx.data_root / "inbox" / "broken.zip").write_bytes(b"not a zip")
    rep = garmin.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.unmatched, rep.problems) == (0, 0, [])
    assert sorted(p.name for p in (fx.data_root / "inbox").glob("*.zip")) == ["broken.zip", "takeout.zip"]


@pytest.mark.parametrize("flags", [("false", "false"), ("true", "true")])
def test_without_exactly_one_garmin_profile_the_zip_stays(fx, flags):
    toml = fx.data_root / "private" / "profiles.toml"
    text = toml.read_text(encoding="utf-8").replace("garmin = true", f"garmin = {flags[0]}")
    toml.write_text(text.replace("[profiles.pb]", f"[profiles.pb]\ngarmin = {flags[1]}"), encoding="utf-8")
    _drop(fx)
    rep = garmin.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.unmatched) == (0, 1)
    assert (fx.data_root / "inbox" / "garmin-export.zip").exists()
    assert "garmin = true" in rep.problems[0]
    assert not _base(fx).exists() and not _base(fx, "pb").exists()


def test_an_interrupted_import_is_finished_by_the_next_run(fx):
    _drop(fx)
    garmin.run_import(fx.data_root, today=TODAY)
    (folder,) = garmin.import_dirs(_base(fx))
    shutil.move(folder / "garmin-export.zip", fx.data_root / "inbox" / "garmin-export.zip")  # as if the move never ran
    rep = garmin.run_import(fx.data_root, today="2026-12-01")
    assert (rep.imported, rep.already, rep.new_activities) == (1, 0, 6)
    assert garmin.import_dirs(_base(fx)) == [folder]
    assert (folder / "garmin-export.zip").is_file()


# ---- parsing --------------------------------------------------------------------------


def test_units_and_pace():
    a = garmin.parse_activity(garmin_activity(1, "running", "2026-12-21T12:00:00Z", tz_hours=1, duration_s=3000, distance_m=10000))
    assert (a["duration_s"], a["distance_m"], a["moving_s"]) == (3000.0, 10000.0, 2970.0)
    assert (a["start_utc"], a["start_local"]) == ("2026-12-21T12:00:00Z", "2026-12-21T13:00:00")
    assert garmin.pace(a["duration_s"], a["distance_m"]) == 300.0  # 5:00 per km
    assert garmin.pace(1600, 5000) == 320.0
    assert garmin.pace(1800, None) is None and garmin.pace(None, 5000) is None and garmin.pace(1800, 0) is None


def test_activity_type_and_timestamps_are_tolerant():
    a = garmin_activity(2, "x", "2026-12-21T12:00:00Z")
    a["activityType"] = {"typeKey": "Trail_Running", "parentTypeId": 1}
    a["startTimeGmt"], a["startTimeLocal"] = "2026-12-21 12:00:00", "2026-12-21 13:00:00.0"
    p = garmin.parse_activity(a)
    assert (p["type"], p["start_utc"], p["start_local"]) == ("trail_running", "2026-12-21T12:00:00Z", "2026-12-21T13:00:00")
    a["activityType"] = "../weird type!"
    assert garmin.parse_activity(a)["type"] == "other"
    del a["activityType"]
    assert garmin.parse_activity(a)["type"] == "unknown"
    del a["startTimeLocal"]  # no local time: the UTC one stands in
    assert garmin.parse_activity(a)["start_local"] == "2026-12-21T12:00:00"


def test_iso_weeks_across_the_year_end():
    from datetime import date

    assert garmin.iso_week(date(2026, 12, 27)) == "2026-W52"
    assert garmin.iso_week(date(2026, 12, 31)) == "2026-W53"
    assert garmin.iso_week(date(2027, 1, 1)) == "2026-W53"  # a Friday: still the last week of 2026
    assert garmin.iso_week(date(2027, 1, 3)) == "2026-W53"
    assert garmin.iso_week(date(2027, 1, 4)) == "2027-W01"


# ---- cache ----------------------------------------------------------------------------


def test_weekly_volume_distance_and_pace_per_type(fx):
    _drop(fx)
    garmin.run_import(fx.data_root, today=TODAY)
    conn, counts = _cache(fx)
    assert counts == {"garmin_activities": 6, "biometrics_daily": 7 + 3 * 3}
    assert _weekly(conn) == [
        ("2026-W52", "cycling", 1, 3600.0, 30000.0, 120.0, 90.0),
        ("2026-W52", "running", 2, 4600.0, 15000.0, 306.7, 180.0),  # (3000 + 1600) s over 15 km
        # 1 Jan 2027 belongs to 2026-W53; so does the ride late on Sunday 3 Jan local time,
        # though it was already Monday 4 Jan (2027-W01) in UTC.
        ("2026-W53", "cycling", 1, 1800.0, 15000.0, 120.0, 50.0),
        ("2026-W53", "running", 1, 2500.0, 8000.0, 312.5, 100.0),
        ("2027-W01", "running", 1, 1800.0, 6000.0, 300.0, 70.0),
    ]
    row = conn.execute(
        "SELECT start_utc, start_local, local_date, iso_week FROM garmin_activities WHERE activity_type = 'cycling' ORDER BY start_utc DESC"
    ).fetchone()
    assert row == ("2027-01-04T03:00:00Z", "2027-01-03T22:00:00", "2027-01-03", "2026-W53")


def test_weekly_pace_ignores_activities_without_a_distance(fx, tmp_path):
    acts = [
        garmin_activity(41, "running", "2027-01-05T13:00:00Z", duration_s=1800, distance_m=6000),
        garmin_activity(42, "running", "2027-01-06T13:00:00Z", duration_s=1200),  # treadmill, no distance
        garmin_activity(43, "strength_training", "2027-01-06T18:00:00Z", duration_s=2400),
    ]
    _drop(fx, src=garmin_export(tmp_path / "x.zip", acts))
    garmin.run_import(fx.data_root, today=TODAY)
    conn, _ = _cache(fx)
    assert _weekly(conn) == [
        ("2027-W01", "running", 2, 3000.0, 6000.0, 300.0, None),
        ("2027-W01", "strength_training", 1, 2400.0, None, None, None),
    ]


def test_hrv_and_training_load_go_to_biometrics_daily(fx):
    _drop(fx)
    garmin.run_import(fx.data_root, today=TODAY)
    conn, _ = _cache(fx)
    rows = conn.execute(
        "SELECT date, metric, value, unit, source FROM biometrics_daily WHERE date IN ('2026-12-21', '2026-12-23', '2026-12-24') "
        "ORDER BY date, metric"
    ).fetchall()
    assert rows == [
        ("2026-12-21", "acwr", 1.1, None, "garmin"),
        ("2026-12-21", "hrv_overnight", 41.0, "ms", "garmin"),
        ("2026-12-21", "training_load_acute", 410.0, None, "garmin"),
        ("2026-12-21", "training_load_chronic", 380.0, None, "garmin"),
        ("2026-12-23", "acwr", 1.2, None, "garmin"),  # the later of the day's two entries
        ("2026-12-23", "hrv_overnight", 43.0, "ms", "garmin"),
        ("2026-12-23", "training_load_acute", 455.0, None, "garmin"),
        ("2026-12-23", "training_load_chronic", 382.0, None, "garmin"),
        ("2026-12-24", "acwr", 1.2, None, "garmin"),  # calendarDate given in epoch milliseconds
        ("2026-12-24", "hrv_overnight", 44.0, "ms", "garmin"),
        ("2026-12-24", "training_load_acute", 470.0, None, "garmin"),
        ("2026-12-24", "training_load_chronic", 384.0, None, "garmin"),
    ]


def test_the_cache_is_deterministic(fx, tmp_path):
    _drop(fx)
    garmin.run_import(fx.data_root, today=TODAY)
    dumps = []
    for _ in range(2):
        conn, _ = _cache(fx)
        dumps.append("\n".join(conn.iterdump()))
    assert dumps[0] == dumps[1]


def test_an_import_for_an_unknown_profile_refuses_the_rebuild(fx):
    _drop(fx)
    garmin.run_import(fx.data_root, today=TODAY)
    (fx.data_root / "imports" / "pa").rename(fx.data_root / "imports" / "pz")
    with pytest.raises(UserError, match="profile pz"):
        _cache(fx)


def test_a_corrupt_extract_refuses_the_rebuild(fx):
    _drop(fx)
    garmin.run_import(fx.data_root, today=TODAY)
    (folder,) = garmin.import_dirs(_base(fx))
    (folder / "garmin.json").write_text("{", encoding="utf-8")
    with pytest.raises(UserError, match="unreadable garmin.json"):
        _cache(fx)


# ---- privacy --------------------------------------------------------------------------


def test_no_user_name_or_device_id_in_output_extract_or_cache(fx, run):
    confirm_settings(fx)
    _drop(fx)
    code, out, err = run(fx.ctx, "import")
    assert code == 0, err
    assert "Garmin: 1 export(s) imported, 6 activit(ies) (6 new), 7 HRV day(s), 3 training-load day(s)" in out
    assert "other file(s) left in inbox/" in out and "0 other file(s)" in out  # the zip isn't counted by FHIR
    (folder,) = garmin.import_dirs(_base(fx))
    conn, _ = _cache(fx)
    dump = "\n".join(conn.iterdump())
    extract = (folder / "garmin.json").read_text(encoding="utf-8")
    activity_ids = [str(a["activityId"]) for a in GARMIN_ACTIVITIES]
    for text in (out + err, dump, extract):
        low = text.lower()
        for s in [*fx.planted, GARMIN_USER, GARMIN_DEVICE_ID, GARMIN_PROFILE_ID, ADDRESS, "47.6062", *activity_ids]:
            assert s.lower() not in low, s
    assert json.loads(extract)["activities"][0].keys() == {
        "key", "type", "start_utc", "start_local", "duration_s", "moving_s", "distance_m", "training_load"
    }
