"""What a rebuild skips is said on every page until it is fixed, and has a way back: cut-off event lines, import folders
whose extract can't be read, and Drive's conflict copies of an archived phone response. Synthetic data only."""

import json
import re
import shutil
import sqlite3
from datetime import timedelta, timezone
from html import unescape
from pathlib import Path

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient
from test_wearables import _confirm, _fit_csv

from diagnoser import brief, dates, differential_record, evidence, events, extracts, garmin, issue_timeline, issues, phone, skipped, wearables
from diagnoser.doctor import run_doctor
from diagnoser.errors import UserError
from diagnoser.fixtures import EMAIL, GARMIN_ACTIVITIES, garmin_activity, garmin_export
from diagnoser.layout import check_layout, phone_copies
from diagnoser.rebuild import dump_hash, run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8781
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
BROKEN = '{"activities": [{"key": "ab'  # an extract from before the version came first, cut short
CUT = b'{"id": "ev-cut", "kind": "note", "text": "half a wobble'


@pytest.fixture
def client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN)


def _sql(fx, sql):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


# ---- cut-off event lines on the page --------------------------------------------------------


def _events_file(fx):
    return fx.data_root / "events" / "pa" / "2025-03" / f"{fx.cfg.machine_id}-2025-03-14.jsonl"


def _event_place(fx):
    return f"events/pa/2025-03/{fx.cfg.machine_id}-2025-03-14.jsonl line 3"


def test_update_database_warns_about_a_cut_line_on_every_page_until_it_is_gone(fx, client):
    good = _events_file(fx).read_bytes()
    _events_file(fx).write_bytes(good + CUT)
    r = client.post("/setup/run/rebuild", headers=POST)
    page = unescape(re.sub(r"</?a\b[^>]*>", "", r.text))
    assert r.url.path == "/setup" and "1 item(s) were skipped or need a look" in page
    assert "Skipped 1 event line(s)" in page and _event_place(fx) in page and "wobble" not in page
    for cause in ("cut short", "edited by hand", "still syncing", "correct the typo", "press Update database"):
        assert cause in page
    for path in ("/", "/issues", "/medications", "/setup", "/"):  # not only once
        assert _event_place(fx) in client.get(path).text

    _events_file(fx).write_bytes(good)
    r = client.post("/setup/run/rebuild", headers=POST)
    assert "Skipped 1 event" not in r.text and "need a look" not in r.text and _event_place(fx) not in client.get("/").text


def test_the_refresh_after_a_save_shows_the_warning_on_the_page_it_lands_on(fx, client):
    run_rebuild(fx.ctx, fx.cfg)
    _events_file(fx).write_bytes(_events_file(fx).read_bytes() + CUT)
    assert _event_place(fx) not in client.get("/issues").text
    r = client.post("/issues/pa", data={"action": "create", "title": "Sore zindle"}, headers=POST)
    assert r.status_code == 200 and "Sore zindle" in r.text, r.text[:2000]
    assert "Skipped 1 event line(s)" in r.text and _event_place(fx) in r.text


def test_a_cache_from_before_the_table_gives_no_warning_and_no_error(fx, client):
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    conn.execute("DROP TABLE skipped_data")
    conn.commit()
    conn.close()
    assert skipped.notices(fx.ctx.cache_db) == [] and client.get("/").status_code == 200


# ---- check-ins without a local_date ----------------------------------------------------------

WEST, EAST = timezone(timedelta(hours=-8)), timezone(timedelta(hours=9))
ISSUE = "is-00000000000000e1"


def _checkins(fx):
    put = lambda kind, ts, **f: events.append(fx.data_root, "pa", fx.cfg.machine_id, events.new(kind, ts, **f))  # noqa: E731
    put(issues.REPORTED, "2026-03-01T09:00:00Z", issue_id=ISSUE, issue="Sore zindle", onset="2026-02")
    put(issues.CHECKIN, "2026-03-06T02:00:00Z", issue_id=ISSUE, severity=4)  # 5 Mar in the west, and no local_date
    put(issues.CHECKIN, "2026-03-06T04:00:00Z", issue_id=ISSUE, severity=7, local_date="2026-03-05")  # two hours later


def test_every_reader_puts_a_check_in_without_a_local_date_on_its_local_day(fx, monkeypatch):
    monkeypatch.setattr(dates, "LOCAL_ZONE", WEST)
    _checkins(fx)
    run_rebuild(fx.ctx, fx.cfg)
    book = issues.load(fx.data_root, "pa")
    mine = [c for c in book.ordered_checkins() if c["issue_id"] == ISSUE]
    assert [c["severity_0_10"] for c in mine] == [4, 7]
    assert [issues.day_of(c) for c in mine] == [issue_timeline._at(c) for c in mine] == ["2026-03-05"] * 2
    assert differential_record.evidence_date("issue_checkins", mine[0]) == "2026-03-05"
    assert [r["severity_0_10"] for r in issues._timeline(book, ISSUE) if r["kind"] == "checkin"] == [7, 4]

    conn = sqlite3.connect(fx.ctx.cache_db)
    conn.row_factory = sqlite3.Row
    try:
        pid = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pa'").fetchone()[0]
        got = evidence.build(conn, fx.data_root, pid, "pa", ISSUE, "2026-03-10")["checkins"]
        assert [c["severity_0_10"] for c in got] == [4, 7]
        conn.row_factory = None
        rows = brief._issues(conn, "pa", brief.LIMITS)["rows"]
        assert [r["severities"] for r in rows if r["issue_id"] == ISSUE] == [[4, 7]]
    finally:
        conn.close()


def test_the_cache_and_its_check_in_ids_are_the_same_in_every_zone(fx, monkeypatch):
    _checkins(fx)
    seen = set()
    for zone in (WEST, timezone.utc, EAST):
        monkeypatch.setattr(dates, "LOCAL_ZONE", zone)
        run_rebuild(fx.ctx, fx.cfg)
        seen.add(dump_hash(fx.ctx.cache_db))
    assert len(seen) == 1
    ids = _sql(fx, f"SELECT severity_0_10 FROM issue_checkins WHERE issue_id = '{ISSUE}' ORDER BY id")
    assert ids == [(7,), (4,)]  # as before this change, so a citation of issue_checkins/<id> still names the same row


# ---- import folders whose extract can't be read ------------------------------------------------


def _garmin_folders(fx, tmp_path):
    """Three exports, oldest first: ids 1-6, then 6 more plus the first again, then one more."""
    first = GARMIN_ACTIVITIES
    extra = [garmin_activity(9001, "running", "2024-06-01 08:00:00"), garmin_activity(9002, "cycling", "2024-06-02 08:00:00")]
    for i, acts in enumerate((first, [first[0], extra[0]], [extra[0], extra[1]])):
        src = garmin_export(tmp_path / f"g{i}.zip", activities=acts)
        shutil.copyfile(src, fx.data_root / "inbox" / f"g{i}.zip")
        assert garmin.run_import(fx.data_root, today=f"2026-11-{10 + i}").imported == 1
    return garmin.import_dirs(fx.data_root / "imports" / "pa" / "garmin")


def _set(path, **changes):
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | changes), encoding="utf-8")


def _activities(fx):
    return _sql(fx, "SELECT activity_key, source_file FROM garmin_activities ORDER BY activity_key")


def test_a_mix_of_good_older_and_damaged_folders_rebuilds_warns_and_is_repaired(fx, tmp_path, client):
    good, older, damaged = _garmin_folders(fx, tmp_path)
    run_rebuild(fx.ctx, fx.cfg)
    daily = "SELECT date, metric, value, source_file FROM biometrics_daily ORDER BY date, metric"
    before, days = _activities(fx), _sql(fx, daily)
    assert len(before) == 8
    _set(older / "garmin.json", version=0)
    (damaged / "garmin.json").write_text(BROKEN, encoding="utf-8")

    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["import_folders_skipped"] == 2
    assert {f for _k, f in _activities(fx)} == {f"garmin/{good.name}"} and len(_activities(fx)) == 6
    page = unescape(re.sub(r"</?a\b[^>]*>", "", client.get("/").text))
    assert "Skipped 2 Garmin or wearable import folder(s)" in page and "press Import inbox & Garmin on Setup" in page
    assert f"{older.name} (written by an older version of Diagnoser)" in page and f"{damaged.name} (its extract is damaged" in page

    r = client.post("/setup/run/import", headers=POST)  # nothing in the inbox: the archived zips are read again
    assert "2 import folder(s) that couldn't be read were read again" in unescape(r.text)
    run_rebuild(fx.ctx, fx.cfg)
    assert _activities(fx) == before and _sql(fx, daily) == days  # each once, in the same order of precedence
    assert "Skipped 2" not in client.get("/").text


def test_a_new_import_beside_skipped_folders_counts_no_activity_twice(fx, tmp_path):
    _good, older, damaged = _garmin_folders(fx, tmp_path)
    for folder in (older, damaged):
        next(folder.glob("*.zip")).unlink()  # no original: they stay skipped
    _set(older / "garmin.json", version=0)
    (damaged / "garmin.json").write_text(BROKEN, encoding="utf-8")
    acts = [GARMIN_ACTIVITIES[0], garmin_activity(9001, "running", "2024-06-01 08:00:00"), garmin_activity(9003, "running", "2024-06-03 08:00:00")]
    garmin_export(fx.data_root / "inbox" / "g9.zip", activities=acts)
    rep = garmin.run_import(fx.data_root, today="2026-11-20")
    assert (rep.imported, rep.activities, rep.new_activities) == (1, 3, 1)  # the older extract still says 9001 was known
    assert len(rep.skipped_folders) == 2 and all("no whole original there" in s for s in rep.skipped_folders)
    assert "Skipped 2 import folder(s)" in garmin.summary(rep) and "may include activities a skipped folder also holds" in garmin.summary(rep)
    run_rebuild(fx.ctx, fx.cfg)
    keys = [k for k, _f in _activities(fx)]
    assert len(keys) == len(set(keys)) == 8


def test_putting_the_export_in_the_inbox_again_restores_a_folder_that_lost_its_original(fx, tmp_path):
    _good, _older, damaged = _garmin_folders(fx, tmp_path)
    order = (damaged / "import_order").read_text(encoding="utf-8")
    next(damaged.glob("*.zip")).unlink()
    (damaged / "garmin.json").write_text(BROKEN, encoding="utf-8")
    shutil.copyfile(tmp_path / "g2.zip", fx.data_root / "inbox" / "again.zip")
    rep = garmin.run_import(fx.data_root, today="2026-11-20")
    assert (rep.imported, rep.new_activities, rep.skipped_folders) == (1, 1, [])
    assert garmin._read_extract(damaged, "pa").state == "ok" and (damaged / "again.zip").is_file()
    assert (damaged / "import_order").read_text(encoding="utf-8") == order
    assert len(garmin.import_dirs(damaged.parent)) == 3


def test_without_the_key_file_nothing_is_written_again(fx, tmp_path):
    _good, _older, damaged = _garmin_folders(fx, tmp_path)
    (damaged / "garmin.json").write_text(BROKEN, encoding="utf-8")
    key = fx.data_root / "private" / garmin.KEY_FILE
    key.unlink()
    shutil.copyfile(tmp_path / "g2.zip", fx.data_root / "inbox" / "again.zip")
    rep = garmin.run_import(fx.data_root, today="2026-11-20")
    assert rep.repaired == rep.imported == 0 and "import_key.txt is missing" in rep.skipped_folders[0]
    assert (damaged / "garmin.json").read_text(encoding="utf-8") == BROKEN and not key.exists()
    assert (fx.data_root / "inbox" / "again.zip").is_file()


def test_a_garmin_extract_from_newer_code_refuses_and_is_never_written_over(fx, tmp_path):
    _good, _older, newer = _garmin_folders(fx, tmp_path)
    _set(newer / "garmin.json", version=2)
    held = (newer / "garmin.json").read_bytes()
    with pytest.raises(UserError, match="update this machine"):
        run_rebuild(fx.ctx, fx.cfg)
    assert "update this machine" in garmin.run_import(fx.data_root).skipped_folders[0]
    next(newer.glob("*.zip")).unlink()
    shutil.copyfile(tmp_path / "g2.zip", fx.data_root / "inbox" / "again.zip")
    with pytest.raises(UserError, match="update this machine"):
        garmin.run_import(fx.data_root)
    assert (newer / "garmin.json").read_bytes() == held and (fx.data_root / "inbox" / "again.zip").is_file()


def test_an_extract_that_parses_but_misses_what_the_load_reads_is_skipped(fx, tmp_path):
    good, *_ = _garmin_folders(fx, tmp_path)
    _set(good / "garmin.json", activities=[{"key": "k1"}])
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["import_folders_skipped"] == 1 and len(_activities(fx)) == 3


@pytest.mark.parametrize("folders", ["older", "damaged"])
def test_a_lost_key_file_never_spreads_a_new_key(fx, tmp_path, folders):
    """A second export in the inbox must not make a new key that the next run repairs the old folders with."""
    _good, older, damaged = _garmin_folders(fx, tmp_path)
    _set(older / "garmin.json", version=0) if folders == "older" else (damaged / "garmin.json").write_text(BROKEN, encoding="utf-8")
    key = fx.data_root / "private" / garmin.KEY_FILE
    held = key.read_bytes()
    key.unlink()
    garmin_export(fx.data_root / "inbox" / "new.zip", activities=[garmin_activity(9009, "running", "2024-07-01 08:00:00")])
    for _ in range(2):
        rep = garmin.run_import(fx.data_root)
        assert (rep.imported, rep.repaired, key.exists()) == (0, 0, False) and "import_key.txt is missing" in rep.problems[0]
    key.write_bytes(held)
    rep = garmin.run_import(fx.data_root)
    assert (rep.imported, rep.repaired) == (1, 1)
    run_rebuild(fx.ctx, fx.cfg)
    assert len(_activities(fx)) == 9


def test_an_older_extract_stored_with_another_key_is_not_written_over(fx, tmp_path):
    _good, older, _damaged = _garmin_folders(fx, tmp_path)
    _set(older / "garmin.json", version=0)
    held = (older / "garmin.json").read_bytes()
    (fx.data_root / "private" / garmin.KEY_FILE).write_text("ab" * 32 + "\n", encoding="utf-8")
    rep = garmin.run_import(fx.data_root)
    assert rep.repaired == 0 and "isn't the one" in rep.skipped_folders[0] and (older / "garmin.json").read_bytes() == held
    again = fx.data_root / "inbox" / "again.zip"
    shutil.copyfile(tmp_path / "g1.zip", again)  # nor by importing the same export again
    rep = garmin.run_import(fx.data_root)
    assert rep.imported == 0 and "isn't the one" in rep.problems[0] and again.is_file() and (older / "garmin.json").read_bytes() == held


def _one_import(fx, tmp_path, module):
    """One import folder of this importer, its extract, and a way to put its original in the inbox again."""
    if module is garmin:
        shutil.copyfile(garmin_export(tmp_path / "one.zip"), fx.data_root / "inbox" / "one.zip")
        source, inbox = "garmin", fx.data_root / "inbox" / "one.zip"
    else:
        _confirm(fx)
        source, inbox = "fit", _wearable(fx)
    kept = inbox.read_bytes()
    assert module.run_import(fx.data_root).imported == 1
    (folder,) = module.import_dirs(fx.data_root / "imports" / "pa" / source)
    return folder, folder / module.EXTRACT, inbox, kept


@pytest.mark.parametrize("module", [garmin, wearables])
def test_a_newer_extract_cut_in_the_middle_still_refuses(fx, tmp_path, module):
    _folder, path, *_ = _one_import(fx, tmp_path, module)
    text = extracts.dump(json.loads(path.read_text(encoding="utf-8")) | {"version": 2})
    path.write_text(text[: len(text) * 2 // 3], encoding="utf-8")
    held = path.read_bytes()
    rep = module.run_import(fx.data_root)
    assert rep.repaired == 0 and "update this machine" in rep.skipped_folders[0] and path.read_bytes() == held
    with pytest.raises(UserError, match="update this machine"):
        run_rebuild(fx.ctx, fx.cfg)


@pytest.mark.parametrize("module", [garmin, wearables])
def test_an_empty_extract_waits_until_its_original_is_imported_again(fx, tmp_path, module):
    folder, path, inbox, kept = _one_import(fx, tmp_path, module)
    path.write_bytes(b"")
    rep = module.run_import(fx.data_root)
    assert rep.repaired == 0 and "its extract is empty" in rep.skipped_folders[0] and path.read_bytes() == b""
    assert run_rebuild(fx.ctx, fx.cfg)[0]["import_folders_skipped"] == 1
    inbox.write_bytes(kept)
    rep = module.run_import(fx.data_root)
    assert (rep.imported, rep.skipped_folders, inbox.exists()) == (1, [], False)
    assert run_rebuild(fx.ctx, fx.cfg)[0]["import_folders_skipped"] == 0 and len(list(folder.iterdir())) == 3


@pytest.mark.parametrize("module", [garmin, wearables])
def test_a_folder_with_no_extract_at_all_is_reported_and_read_again(fx, tmp_path, module):
    folder, path, inbox, kept = _one_import(fx, tmp_path, module)
    path.unlink()  # deleted, or the original has synced and the extract hasn't
    rep = module.run_import(fx.data_root)
    assert rep.repaired == 0 and "it has no extract" in rep.skipped_folders[0] and not path.exists()
    assert run_rebuild(fx.ctx, fx.cfg)[0]["import_folders_skipped"] == 1
    inbox.write_bytes(kept)
    rep = module.run_import(fx.data_root)
    assert (rep.imported, rep.skipped_folders, inbox.exists()) == (1, [], False)
    assert run_rebuild(fx.ctx, fx.cfg)[0]["import_folders_skipped"] == 0 and len(list(folder.iterdir())) == 3


@pytest.mark.parametrize("module", [garmin, wearables])
def test_an_extract_that_cant_be_opened_is_skipped_and_never_written(fx, tmp_path, module, monkeypatch):
    folder, path, inbox, kept = _one_import(fx, tmp_path, module)
    held = path.read_bytes()
    next(f for f in folder.iterdir() if f.suffix == inbox.suffix).unlink()  # so the inbox file isn't an archived one
    inbox.write_bytes(kept)
    real = Path.read_bytes

    def locked(self):
        if self == path:
            raise PermissionError("held by Drive")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", locked)
    assert run_rebuild(fx.ctx, fx.cfg)[0]["import_folders_skipped"] == 1
    assert "can't be opened right now" in skipped.notices(fx.ctx.cache_db)[0].places[0]
    rep = module.run_import(fx.data_root)
    assert (rep.imported, rep.repaired, inbox.exists(), len(rep.skipped_folders)) == (0, 0, True, 1)
    monkeypatch.undo()
    assert path.read_bytes() == held


def test_a_repair_prints_no_column_name_when_the_mapping_is_broken(fx, tmp_path):
    _folder, path, *_ = _one_import(fx, tmp_path, wearables)
    path.write_text(BROKEN, encoding="utf-8")
    mapping = fx.data_root / "mappings" / "sources" / "pa" / "fit.toml"
    mapping.write_text(mapping.read_text(encoding="utf-8").replace("unit =", "unti ="), encoding="utf-8")
    text = wearables.summary(wearables.run_import(fx.data_root))
    assert "its mapping can't be used" in text and "Average weight" not in text


def test_an_older_wearable_extract_is_not_read_again_by_another_table(fx, tmp_path):
    _folder, path, *_ = _one_import(fx, tmp_path, wearables)
    _set(path, version=0, table="another")
    rep = wearables.run_import(fx.data_root)
    assert rep.repaired == 0 and "not exactly one mapping fits" in rep.skipped_folders[0]


def _wearable(fx, name="day.csv", day="2026-11-02", weight="80"):
    path = fx.data_root / "inbox" / name
    path.write_text(_fit_csv(f"{day},1,0,0,0,0,{weight},100"), encoding="utf-8")
    return path


def _weights(fx):
    return _sql(fx, "SELECT date, value FROM biometrics_daily WHERE metric = 'weight' AND source = 'fit' ORDER BY date")


def test_wearable_folders_are_skipped_reported_and_read_again(fx, run):
    confirm_settings(fx)
    _confirm(fx)
    for i, day in enumerate(("2026-11-02", "2026-11-03", "2026-11-04")):
        _wearable(fx, day=day, weight=str(80 + i))
        assert wearables.run_import(fx.data_root, today=f"2026-12-0{i + 1}").imported == 1
    _good, older, damaged = wearables.import_dirs(fx.data_root / "imports" / "pa" / "fit")
    _set(older / "daily.json", version=0)
    (damaged / "daily.json").write_bytes(b'{"mapping_hash": "\xff\xfe\x01')
    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    assert "Skipped 2 Garmin or wearable import folder(s)" in out and older.name in out and damaged.name in out
    assert _weights(fx) == [("2026-11-02", 80)]
    code, out, err = run(fx.ctx, "import")
    assert code == 0 and "Read 2 import folder(s) again from the archived original" in out, err
    run_rebuild(fx.ctx, fx.cfg)
    assert _weights(fx) == [("2026-11-02", 80), ("2026-11-03", 81), ("2026-11-04", 82)]


def test_a_wearable_folder_two_mappings_fit_waits_for_the_file_and_its_pick(fx):
    _confirm(fx)
    src = _wearable(fx)
    kept = src.read_bytes()
    wearables.run_import(fx.data_root, today="2026-12-01")
    (folder,) = wearables.import_dirs(fx.data_root / "imports" / "pa" / "fit")
    (folder / "daily.json").write_text(BROKEN, encoding="utf-8")
    mapping = fx.data_root / "mappings" / "sources" / "pa" / "fit.toml"
    held = mapping.read_text(encoding="utf-8")
    mapping.unlink()  # no mapping fits the archived file now
    rep = wearables.run_import(fx.data_root)
    assert rep.repaired == 0 and "not exactly one mapping fits" in rep.skipped_folders[0]
    mapping.write_text(held, encoding="utf-8")
    src.write_bytes(kept)
    rep = wearables.run_import(fx.data_root)
    assert rep.repaired == 1 and rep.already == 1 and rep.skipped_folders == [] and not src.exists()
    assert len([f for f in folder.iterdir() if f.suffix == ".csv"]) == 1


def test_a_newer_wearable_extract_that_lost_its_original_is_left_alone(fx):
    _confirm(fx)
    src = _wearable(fx)
    kept = src.read_bytes()
    wearables.run_import(fx.data_root, today="2026-12-01")
    (folder,) = wearables.import_dirs(fx.data_root / "imports" / "pa" / "fit")
    _set(folder / "daily.json", version=2)
    held = (folder / "daily.json").read_bytes()
    next(folder.glob("*.csv")).unlink()
    src.write_bytes(kept)
    rep = wearables.run_import(fx.data_root)
    assert (rep.refused, rep.imported, src.exists()) == (1, 0, True) and (folder / "daily.json").read_bytes() == held
    with pytest.raises(UserError, match="update this machine"):
        run_rebuild(fx.ctx, fx.cfg)


# ---- Drive's conflict copies in the phone archive ------------------------------------------------

RID = "2_ABaOnudXYZ789"


def _answer(severity=5, rid=RID):
    return json.dumps({"version": 1, "response_id": rid, "submitted_at": "2026-11-20T14:30:00Z", "local_date": "2026-11-20", "email": EMAIL,
                       "section": "checkin", "profile": "pa", "answers": {"issue": "Sore zindle", "severity": severity, "stiffness": 5}})


def _archive(fx, **files):
    folder = fx.data_root / "imports" / "phone" / "2026-11"
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def test_an_identical_conflict_copy_is_accepted_and_folded_by_the_next_import(fx, client):
    folder = _archive(fx, **{f"{RID}.json": _answer(), f"{RID} (1).json": _answer()})
    assert check_layout(fx.data_root).ok and not check_layout(fx.data_root).warnings
    run_rebuild(fx.ctx, fx.cfg)
    assert "phone response" not in "".join(n.text for n in skipped.notices(fx.ctx.cache_db))
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.folded, rep.copies_differ) == (1, []) and [p.name for p in folder.iterdir()] == [f"{RID}.json"]


def test_a_conflict_copy_that_differs_is_kept_and_reported_everywhere(fx, client, run):
    confirm_settings(fx)
    place = f"imports/phone/2026-11/{RID} (1).json"
    folder = _archive(fx, **{f"{RID}.json": _answer(5), f"{RID} (1).json": _answer(8), f"{RID} (2).json": _answer(8)})
    rep = check_layout(fx.data_root)
    assert rep.ok and [w for w in rep.warnings if place in w] and place in (fx.ctx.logs_dir / run_doctor(fx.ctx)[1]).read_text(encoding="utf-8")
    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0 and "Found 1 second copy(ies)" in out and RID not in out, err
    page = unescape(client.get("/").text)
    assert "Found 1 second copy(ies) of an archived phone response" in page and place in page
    code, out, err = run(fx.ctx, "import")
    assert code == 0 and "1 second copy(ies) of a response differ" in out and RID not in out, err
    assert {p.name for p in folder.iterdir()} == {f"{RID}.json", f"{RID} (1).json"}  # (2) said the same as (1)


def test_a_copy_left_without_its_first_still_counts_as_imported(fx):
    _archive(fx, **{f"{RID} (1).json": _answer()})
    (fx.data_root / "inbox" / "phone" / f"{RID}.json").write_text(_answer(), encoding="utf-8")
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.already, rep.events) == (0, 1, 0)


def test_an_inbox_copy_that_differs_from_the_archived_one_is_reported(fx):
    folder = _archive(fx, **{f"{RID}.json": _answer(5)})
    (fx.data_root / "inbox" / "phone" / f"{RID} (1).json").write_text(_answer(8), encoding="utf-8")
    rep = phone.run_import(fx.data_root, "desktop")
    assert rep.already == 1 and len(rep.copies_differ) == 1 and (folder / f"{RID} (1).json").is_file()
    assert phone_copies(fx.data_root)[1] == [f"imports/phone/2026-11/{RID} (1).json"]  # rebuild and doctor keep saying so


@pytest.mark.plants_files
def test_other_names_in_the_archive_are_still_refused(fx):
    _archive(fx, **{f"{RID} (1) (1).json": "{}", f"{RID} copy.json": "{}"})
    assert len(check_layout(fx.data_root).unexpected) == 2


def test_the_backup_takes_conflict_copies(fx):
    from diagnoser import backup

    _archive(fx, **{f"{RID}.json": _answer(5), f"{RID} (1).json": _answer(8)})
    assert f"data/imports/phone/2026-11/{RID} (1).json" in {name for name, _p in backup._members(fx.cfg)}
