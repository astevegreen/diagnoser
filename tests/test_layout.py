"""Allowed names in every managed folder (PLAN §4.4, §7 Drive)."""

import unicodedata

import pytest

from diagnoser.inventory import Inventory
from diagnoser.layout import check_layout, cleanup_our_tmp


def test_fixture_layout_is_clean(fx):
    rep = check_layout(fx.data_root)
    assert rep.ok, rep.details()
    assert not rep.warnings and not rep.import_candidates
    assert rep.ignored >= 4  # .DS_Store, Thumbs.db, desktop.ini, AppleDouble


@pytest.mark.plants_files
def test_conflict_copies_fail_in_private_and_mappings(fx):
    (fx.data_root / "private" / "inventory (1).json").write_text("{}", encoding="utf-8")
    (fx.data_root / "mappings" / "loinc_map (conflict).json").write_text("{}", encoding="utf-8")
    rep = check_layout(fx.data_root)
    assert not rep.ok
    assert "private/inventory (1).json" in rep.unexpected
    assert "mappings/loinc_map (conflict).json" in rep.unexpected


@pytest.mark.plants_files
def test_unknown_top_level_entry_fails(fx):
    (fx.data_root / "notes.txt").write_text("x", encoding="utf-8")
    (fx.data_root / "scratch").mkdir()
    rep = check_layout(fx.data_root)
    assert {"notes.txt", "scratch/"} <= set(rep.unexpected)


def test_missing_managed_folder_fails(fx):
    (fx.data_root / "locks").rmdir()
    rep = check_layout(fx.data_root)
    assert rep.missing == ["locks"]
    assert not rep.ok


def test_phone_imports_and_gsheet_are_accepted(fx):
    month = fx.data_root / "imports" / "phone" / "2025-03"
    month.mkdir(parents=True)
    (month / "2_ABaOnudABC123.json").write_text("{}", encoding="utf-8")
    (fx.data_root / "inbox" / "phone" / "2_ABaOnudXYZ789.json").write_text("{}", encoding="utf-8")
    rep = check_layout(fx.data_root)
    assert rep.ok and not rep.import_candidates, rep.details()


@pytest.mark.plants_files
def test_import_folders_keep_their_own_names(fx):
    d = fx.data_root / "imports" / "pa" / "garmin" / "2025-03-14-0a1b2c3d"
    d.mkdir(parents=True)
    (d / "Activities Export (1).csv").write_text("x", encoding="utf-8")
    assert check_layout(fx.data_root).ok
    (fx.data_root / "imports" / "pa" / "garmin" / "export.zip").write_text("x", encoding="utf-8")
    assert not check_layout(fx.data_root).ok


@pytest.mark.plants_files
def test_event_file_must_match_its_month(fx):
    (fx.data_root / "events" / "pa" / "2025-03" / "desktop-2025-04-01.jsonl").write_text("", encoding="utf-8")
    rep = check_layout(fx.data_root)
    assert "events/pa/2025-03/desktop-2025-04-01.jsonl" in rep.unexpected


def test_os_junk_is_ignored_everywhere(fx):
    for folder in ("staging", "events", "exports", "refcache", "locks"):
        # (A Mac's "Icon\r" can't exist on NTFS; is_junk covers it for other file systems.)
        for name in (".DS_Store", "._something", "Thumbs.db", "desktop.ini"):
            (fx.data_root / folder / name).write_bytes(b"x")
    (fx.data_root / "staging" / ".tmp.drivedownload").mkdir()
    rep = check_layout(fx.data_root)
    assert rep.ok, rep.details()


def test_tmp_files_warn_and_ours_are_cleaned_up(fx):
    (fx.data_root / "private" / "upload.tmp").write_text("x", encoding="utf-8")
    ours = fx.data_root / "private" / "inventory.json.0a1b2c3d.tmp"
    ours.write_text("x", encoding="utf-8")
    rep = check_layout(fx.data_root)
    assert rep.ok
    assert rep.warnings == ["private/upload.tmp"]
    assert rep.our_tmp == ["private/inventory.json.0a1b2c3d.tmp"]
    assert cleanup_our_tmp(fx.data_root, rep) == 1
    assert not ours.exists()


def test_inbox_drops_are_import_candidates_not_failures(fx):
    (fx.data_root / "inbox" / "Garmin export.zip").write_bytes(b"PK")
    (fx.data_root / "inbox" / "folder from phone").mkdir()
    (fx.data_root / "inbox" / "folder from phone" / "x.json").write_text("{}", encoding="utf-8")
    rep = check_layout(fx.data_root)
    assert rep.ok
    assert set(rep.import_candidates) == {"inbox/Garmin export.zip", "inbox/folder from phone/x.json"}


def test_refcache_mismatch_only_warns(fx):
    (fx.data_root / "refcache" / "rxnav").mkdir()
    (fx.data_root / "refcache" / "rxnav" / "oops.txt").write_text("x", encoding="utf-8")
    rep = check_layout(fx.data_root)
    assert rep.ok
    assert rep.warnings == ["refcache/rxnav/oops.txt"]


def test_nfd_name_resolves_to_the_same_inventory_entry(fx):
    inv = Inventory.load(fx.data_root / "private" / "inventory.json")
    rel_nfd = fx.files["nfd"].relative_to(fx.cfg.raw_roots["pa1"]).as_posix()
    assert not unicodedata.is_normalized("NFC", rel_nfd)
    rel_nfc = unicodedata.normalize("NFC", rel_nfd)
    a, b = inv.lookup("pa1", rel_nfd), inv.lookup("pa1", rel_nfc)
    assert a is not None and a == b


@pytest.mark.plants_files
def test_nfd_names_in_managed_folders_are_reported_in_nfc(fx):
    (fx.data_root / "verified" / unicodedata.normalize("NFD", "pé")).mkdir()
    rep = check_layout(fx.data_root)
    assert "verified/pé/" in rep.unexpected


@pytest.mark.plants_files
def test_summary_has_counts_but_no_names(fx):
    (fx.data_root / "private" / "Quillon notes.txt").write_text("x", encoding="utf-8")
    rep = check_layout(fx.data_root)
    assert "Quillon" not in rep.summary()
    assert "Quillon" in rep.details()


def test_drive_conflict_copies_of_lock_and_form_files_warn_with_advice(fx):
    (fx.data_root / "locks" / "verify (1).lock").write_text("", encoding="utf-8")
    (fx.data_root / "inbox" / "form_choices (2).json").write_text("{}", encoding="utf-8")
    rep = check_layout(fx.data_root)
    assert rep.ok and not rep.import_candidates, rep.details()
    assert len(rep.warnings) == 2
    assert all("safe to delete" in w for w in rep.warnings)
    assert (fx.data_root / "locks" / "verify (1).lock").exists()  # never deleted for the owner


@pytest.mark.plants_files
def test_a_conflict_copy_of_any_other_shared_file_still_fails(fx):
    (fx.data_root / "private" / "profiles (1).toml").write_text("", encoding="utf-8")
    (fx.data_root / "locks" / "verify (copy).lock").write_text("", encoding="utf-8")
    rep = check_layout(fx.data_root)
    assert not rep.ok
    assert "private/profiles (1).toml" in rep.unexpected and "locks/verify (copy).lock" in rep.unexpected
