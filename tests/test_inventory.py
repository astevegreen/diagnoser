"""The M1.0 inventory (PLAN §6 M1.0; §4.4 rules; §7 Drive, Leaks, Rebuild)."""

import json
import shutil
import sqlite3
import unicodedata
from pathlib import Path

import pytest
from conftest import windows_only
from fastapi.testclient import TestClient

from diagnoser import formats, inventory
from diagnoser.config import ConfigError, MachineConfig
from diagnoser.errors import UserError
from diagnoser.fixtures import EMAIL, INVENTORY_CASES, OWNER, SPOUSE_FIRST
from diagnoser.inventory import Inventory, assign_profiles, decide_pictures, needs_profile, scan, totals, write
from diagnoser.pages import CLASSIFIER_VERSION, classify_file, sniff
from diagnoser.paths import is_within, rel_key


def _scan(fx):
    rep = scan(fx.cfg)
    write(fx.cfg, rep.inventory)
    return rep


def _inv_path(fx):
    return fx.data_root / "private" / "inventory.json"


def _entry(rep_or_inv, key):
    inv = getattr(rep_or_inv, "inventory", rep_or_inv)
    token, rel, *_ = INVENTORY_CASES[key]
    e = inv.lookup(token, rel)
    assert e is not None, key
    return e


# ---- finding and classifying ----------------------------------------------------


def test_fixture_files_match_the_cases(fx):
    for key, (token, rel, _kinds, _problem) in INVENTORY_CASES.items():
        path = fx.files[key]
        assert path.exists(), key
        assert rel_key(path.relative_to(fx.cfg.raw_roots[token]).as_posix()) == rel


@pytest.mark.parametrize("key", sorted(INVENTORY_CASES))
def test_every_case_is_found_and_classified(fx, key):
    rep = _scan(fx)
    _token, _rel, kinds, problem = INVENTORY_CASES[key]
    e = _entry(rep, key)
    assert e.problem == problem
    if kinds is None:
        assert e.kind == "other" and e.page_kinds == [] and e.pages is None
    else:
        assert e.page_kinds == kinds
        assert e.pages == (len(kinds) if kinds else None)
    assert e.classifier == CLASSIFIER_VERSION


def test_scans_with_a_text_layer_take_the_scan_route(fx):
    rep = _scan(fx)
    assert _entry(rep, "scan_text_layer").source_kind == "scan_with_text_layer"
    assert _entry(rep, "ocr_under_image").source_kind == "scan_with_text_layer"
    assert _entry(rep, "letterhead").source_kind == "digital"
    assert _entry(rep, "packet").source_kind == "mixed"
    assert _entry(rep, "docx").source_kind == "text"
    photo = _entry(rep, "photo")
    assert photo.source_kind is None  # not a document until the owner says so (tests/test_pictures.py)
    photo.picture = "document"
    assert photo.source_kind == "scan"


def test_file_kind_comes_from_the_bytes_not_the_name(fx, tmp_path):
    fake = tmp_path / "really a pdf.txt"
    shutil.copy(fx.files["digital"], fake)
    assert sniff(fake) == ("pdf", "pdf")
    renamed = tmp_path / "photo.pdf"
    shutil.copy(fx.files["photo"], renamed)
    assert sniff(renamed) == ("image", "png")


def test_a_bad_file_gives_a_label_never_an_exception(fx):
    info = classify_file(fx.files["corrupt"], "pdf", "pdf")
    assert info.problem == "unreadable" and info.pages is None
    heic = fx.base / "photo.heic"
    heic.write_bytes(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64)
    assert sniff(heic) == ("image", "heic")
    assert classify_file(heic, "image", "heic").problem == "unreadable"


def test_duplicates_are_one_document_with_copies(fx):
    rep = _scan(fx)
    e = _entry(rep, "digital")
    assert _entry(rep, "duplicate") is e
    assert e.copies == [("pa1", INVENTORY_CASES["duplicate"][1])]
    assert rep.duplicates == 1


def test_nfd_and_nfc_names_resolve_to_one_entry(fx):
    rep = _scan(fx)
    token, rel, *_ = INVENTORY_CASES["nfd"]
    assert rep.inventory.lookup(token, unicodedata.normalize("NFD", rel)) is _entry(rep, "nfd")
    stored = json.loads(_inv_path(fx).read_text(encoding="utf-8"))["documents"][_entry(rep, "nfd").doc_id]["path"]
    assert unicodedata.is_normalized("NFC", stored)


def test_os_junk_and_temporary_files_are_left_out(fx):
    rep = _scan(fx)
    names = {loc[1].rsplit("/", 1)[-1] for e in rep.inventory.entries.values() for loc in e.locations}
    assert not {n for n in names if n.startswith("._") or n.lower() in {".ds_store", "thumbs.db", "desktop.ini"}}
    assert rep.tmp_files == [("pa1", "upload.tmp")]
    assert rep.ignored >= 8


@windows_only
def test_junctions_are_skipped(fx):
    import _winapi

    target = fx.base / "elsewhere"
    target.mkdir()
    shutil.copy(fx.files["digital"], target / "not ours.pdf")
    try:
        _winapi.CreateJunction(str(target), str(fx.cfg.raw_roots["pa1"] / "linked"))
    except OSError:
        pytest.skip("can't create a junction here")
    rep = _scan(fx)
    assert rep.links == [("pa1", "linked")]
    assert rep.inventory.lookup("pa1", "linked/not ours.pdf") is None


# ---- re-runs, moves, machines ---------------------------------------------------------


def test_the_m0_inventory_is_upgraded_in_place(fx):
    before = Inventory.load(_inv_path(fx))
    assert len(before.entries) == 5 and all(e.classifier is None for e in before.entries.values())
    _scan(fx)
    after = Inventory.load(_inv_path(fx))
    assert set(before.entries) <= set(after.entries)
    assert all(e.classifier == CLASSIFIER_VERSION for e in after.entries.values())
    assert json.loads(_inv_path(fx).read_text(encoding="utf-8"))["version"] == 2


@pytest.mark.asks_author  # it compares the file's bytes, and the scan writes no author
def test_a_second_run_changes_nothing(fx):
    _scan(fx)
    first = _inv_path(fx).read_bytes()
    rep = _scan(fx)
    assert _inv_path(fx).read_bytes() == first
    assert (rep.new, rep.relinked, rep.newly_missing, rep.classified) == (0, 0, 0, 0)


def test_a_moved_file_is_relinked_by_its_hash(fx):
    doc_id = _entry(_scan(fx), "scan").doc_id
    moved = fx.cfg.raw_roots["pa1"] / "2024" / "referral.pdf"
    moved.parent.mkdir()
    fx.files["scan"].rename(moved)
    rep = _scan(fx)
    e = rep.inventory.entries[doc_id]
    assert (e.root, e.path, e.missing) == ("pa1", "2024/referral.pdf", False)
    assert rep.relinked == 1 and rep.new == 0


def test_a_deleted_file_is_missing_then_back(fx):
    doc_id = _entry(_scan(fx), "spouse").doc_id
    saved = fx.files["spouse"].read_bytes()
    fx.files["spouse"].unlink()
    rep = _scan(fx)
    assert rep.inventory.entries[doc_id].missing and rep.newly_missing == 1
    assert doc_id not in {e.doc_id for e in needs_profile(rep.inventory, rep.owners)}
    fx.files["spouse"].write_bytes(saved)
    rep = _scan(fx)
    assert not rep.inventory.entries[doc_id].missing and rep.reappeared == 1


def test_a_root_this_machine_doesnt_have_keeps_its_entries(fx):
    doc_id = _entry(_scan(fx), "spouse").doc_id
    fx.cfg.raw_roots["pb1"] = fx.base / "not-synced-here"
    rep = _scan(fx)
    assert rep.unavailable == ["pb1"]
    e = rep.inventory.entries[doc_id]
    assert not e.missing and (e.root, e.path) == ("pb1", "Thyroid panel.pdf")
    del fx.cfg.raw_roots["pb1"]
    rep = _scan(fx)
    assert rep.not_mounted == ["pb1"] and not rep.inventory.entries[doc_id].missing


def test_a_raw_root_that_overlaps_the_data_root_is_refused(fx):
    fx.cfg.raw_roots["big"] = fx.ctx.home / "My Drive"
    with pytest.raises(UserError, match="overlap"):
        scan(fx.cfg)


# ---- excluded folders (another person's files) -------------------------------------


def test_an_excluded_folder_is_skipped_and_its_entries_leave(fx):
    doc_id = _entry(_scan(fx), "nfd").doc_id
    fx.cfg.exclude = [fx.files["nfd"].parent]  # an NFD folder name, matched in NFC
    rep = _scan(fx)
    assert doc_id not in rep.inventory.entries  # dropped, not marked missing
    assert (rep.excludes, rep.excluded, rep.dropped, rep.newly_missing, rep.new) == (1, 1, 1, 0, 0)
    assert any(line.startswith("  Excluded: 1 path(s) in machine.toml; 1 folder(s) or file(s) skipped, 1 earlier")
               for line in inventory.summary_lines(rep))
    assert doc_id not in Inventory.load(_inv_path(fx)).entries
    fx.cfg.exclude = []
    rep = _scan(fx)
    assert doc_id in rep.inventory.entries and rep.new == 1


def test_an_excluded_folder_is_never_opened(fx, monkeypatch):
    excluded = fx.files["nfd"].parent
    real_scandir = inventory.os.scandir
    opened = []
    monkeypatch.setattr(inventory.os, "scandir", lambda p: (opened.append(Path(p)), real_scandir(p))[1])
    fx.cfg.exclude = [excluded]
    scan(fx.cfg, classify=False)
    assert opened and not any(is_within(p, excluded) for p in opened)


def test_a_copy_outside_the_excluded_folder_keeps_the_document(fx):
    e = _entry(_scan(fx), "digital")
    assert e.copies == [("pa1", "copies/2025-03-14 Lab results (1).pdf")]
    fx.cfg.exclude = [fx.files["duplicate"].parent]
    rep = _scan(fx)
    kept = rep.inventory.entries[e.doc_id]
    assert (kept.path, kept.copies, kept.missing) == ("2025-03-14 Lab results.pdf", [], False)
    inv = Inventory.load(_inv_path(fx))
    inv.entries[e.doc_id].profile = "pa"  # as if chosen on the page
    _inv_path(fx).write_text(inv.to_json(), encoding="utf-8")
    # Now only the file itself is excluded: the copy it was last seen without becomes the primary.
    fx.cfg.exclude = [fx.files["digital"]]
    rep = _scan(fx)
    kept = rep.inventory.entries[e.doc_id]
    assert (kept.path, kept.copies, kept.missing) == ("copies/2025-03-14 Lab results (1).pdf", [], False)
    assert (rep.dropped, rep.relinked, rep.new, rep.newly_missing) == (0, 1, 0, 0)
    assert kept.profile == "pa"


def test_an_exclude_that_matches_nothing_says_so(fx):
    fx.cfg.exclude = [fx.cfg.raw_roots["pa1"] / "no such folder"]
    lines = inventory.summary_lines(_scan(fx))
    assert any("None matched; check the paths with `uv run diagnoser doctor`." in line for line in lines)


def test_an_exclude_path_must_be_absolute():
    with pytest.raises(ConfigError, match="absolute"):
        MachineConfig.from_toml('[inventory]\nexclude = ["relative/folder"]\n')


def test_the_genome_listing_skips_an_excluded_sample(fx):
    assert formats.describe_genome(fx.cfg.genome_reports).files == 9
    assert formats.describe_genome(fx.cfg.genome_reports, [fx.cfg.genome_reports / SPOUSE_FIRST]).files == 1


# ---- profiles -----------------------------------------------------------------------


def test_a_mixed_root_needs_the_owners_choice(fx):
    rep = _scan(fx)
    assert decide_pictures(fx.data_root, {_entry(rep, "photo").doc_id: "document"}) == 1
    rep = _scan(fx)
    pending = {e.doc_id for e in needs_profile(rep.inventory, rep.owners)}
    joint, photo = _entry(rep, "joint").doc_id, _entry(rep, "photo").doc_id
    assert pending == {joint, photo}
    assert assign_profiles(fx.data_root, {joint: "pa", photo: "pb"}) == 2
    rep = _scan(fx)
    assert not needs_profile(rep.inventory, rep.owners)
    t = totals(rep.inventory, rep.owners)
    assert "" not in t
    assert t["pb"].documents == 2 and t["pb"].by_kind["scan"] == 1


def test_assignments_only_name_a_profile_that_lists_the_root(fx):
    rep = _scan(fx)
    joint, spouse = _entry(rep, "joint").doc_id, _entry(rep, "spouse").doc_id
    assert assign_profiles(fx.data_root, {joint: "zz", spouse: "pa", "0" * 16: "pa"}) == 0
    assert assign_profiles(fx.data_root, {joint: "pa"}) == 1
    assert assign_profiles(fx.data_root, {joint: None}) == 1
    assert Inventory.load(_inv_path(fx)).entries[joint].profile is None


def test_a_choice_made_during_a_scan_is_kept(fx):
    rep = scan(fx.cfg)
    joint = _entry(rep, "joint").doc_id
    write(fx.cfg, rep.inventory)
    assign_profiles(fx.data_root, {joint: "pb"})  # the owner, on the page, while a second scan runs
    rep2 = scan(fx.cfg)
    rep2.inventory.entries[joint].profile = None
    write(fx.cfg, rep2.inventory)
    assert Inventory.load(_inv_path(fx)).entries[joint].profile == "pb"


def test_totals_per_person(fx):
    rep = _scan(fx)
    t = totals(rep.inventory, rep.owners)
    assert set(t) == {"", "pa", "pb"}
    pa = t["pa"]
    assert (pa.documents, pa.pages, pa.lines, pa.other_files) == (10, 9, 5, 1)
    assert pa.by_kind == {"digital": 4, "scan": 2, "scan_with_text_layer": 2, "blank": 1}
    assert pa.problems == {"encrypted": 1, "unreadable": 1}
    assert (t[""].documents, t[""].pages, t[""].other_files) == (1, 1, 1)  # the joint visit, and a picture not decided yet


# ---- the command ----------------------------------------------------------------------


def _assert_clean(fx, text):
    low = text.lower()
    for s in fx.planted:
        assert s.lower() not in low, f"planted string printed: {s!r}"
    assert str(fx.base).lower() not in low and str(fx.base).replace("\\", "/").lower() not in low


def test_the_command_prints_counts_and_tokens_only(fx, run):
    for key in ("fhir_bundle", "takeout_zip"):
        shutil.copy(fx.files[key], fx.data_root / "inbox")
    code, out, err = run(fx.ctx, "inventory")
    assert code == 0, err
    _assert_clean(fx, out + err)
    assert "pa: 10 document(s), 9 page(s)" in out
    assert "No profile yet: 1 file(s), because raw root hh1 is listed by pa, pb" in out
    assert "Pictures not decided yet: 1." in out
    assert "Genome reports: 9 file(s), 7 header(s)" in out and "inbox/: 2 export(s) listed" in out
    log = next(fx.ctx.logs_dir.glob("inventory-*.txt")).read_text(encoding="utf-8")
    assert f"{OWNER} packet.pdf" in log and "FHIR Bundle (collection)" in log
    assert "columns: gene | diplotype | phenotype | tier | drugs | guidance | source" in log
    assert EMAIL not in log  # keys only, never values


def test_the_command_reports_exclusions_as_counts(fx, run):
    cfg = fx.ctx.load()
    cfg.exclude = [fx.files["nfd"].parent, fx.cfg.genome_reports / SPOUSE_FIRST]
    fx.ctx.save(cfg)
    assert fx.ctx.load().exclude == cfg.exclude  # machine.toml keeps them when the page rewrites it
    code, out, err = run(fx.ctx, "inventory")
    assert code == 0, err
    _assert_clean(fx, out + err)
    # The fixtures' M0 inventory already lists the excluded folder's file.
    assert "Excluded: 2 path(s) in machine.toml; 1 folder(s) or file(s) skipped, 1 earlier entr(ies) removed." in out
    assert "Genome reports: 1 file(s)" in out
    log = next(fx.ctx.logs_dir.glob("inventory-*.txt")).read_text(encoding="utf-8")
    assert "Resultado" not in log and "pgx_medication_card" not in log


def test_the_command_needs_raw_roots(fx, run):
    cfg = fx.ctx.load()
    cfg.raw_roots = {}
    fx.ctx.save(cfg)
    code, out, err = run(fx.ctx, "inventory")
    assert code == 2 and "[raw_roots]" in err


def test_the_command_warns_when_the_deny_rules_are_stale(fx, run):
    code, out, err = run(fx.ctx, "inventory")
    assert code == 0 and "diagnoser guard --apply" in err


def test_the_command_refuses_an_overlap_without_naming_paths(fx, run):
    cfg = fx.ctx.load()
    cfg.raw_roots["big"] = fx.ctx.home / "My Drive"
    fx.ctx.save(cfg)
    code, out, err = run(fx.ctx, "inventory")
    assert code == 2 and "raw root big and the data root overlap" in err
    _assert_clean(fx, out + err)


def test_a_missing_data_root_is_refused_and_never_created(fx, run):
    shutil.rmtree(fx.data_root)  # Drive not running: the folder isn't there
    code, out, err = run(fx.ctx, "inventory")
    assert code == 2 and "the data root doesn't exist" in err
    assert not fx.data_root.exists()
    _assert_clean(fx, out + err)
    with pytest.raises(UserError, match="doesn't exist"):
        write(fx.cfg, Inventory())
    assert not fx.data_root.exists()


@pytest.mark.plants_files
def test_a_data_root_that_fails_the_names_check_is_refused(fx, run):
    (fx.data_root / "stray folder").mkdir()
    code, out, err = run(fx.ctx, "inventory")
    assert code == 2 and "allowed-names check (1 unexpected" in err
    _assert_clean(fx, out + err)


def test_rebuild_reads_page_kinds_and_assigned_profiles(fx, run):
    rep = _scan(fx)
    joint = _entry(rep, "joint").doc_id
    assign_profiles(fx.data_root, {joint: "pb"})
    fx.files["spouse"].unlink()
    _scan(fx)
    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        rows = {r[0]: r[1:] for r in conn.execute(
            "SELECT d.doc_id, p.token, d.source_kind, d.pages, d.page_kinds, d.status FROM documents d "
            "LEFT JOIN profiles p USING (profile_id)"
        )}
    finally:
        conn.close()
    assert rows[joint] == ("pb", "digital", 1, '["digital"]', "inventoried")
    assert rows[_entry(rep, "packet").doc_id][1:4] == ("mixed", 3, '["digital", "scan", "blank"]')
    assert rows[_entry(rep, "spouse").doc_id][-1] == "missing"


# ---- the page -------------------------------------------------------------------------

PORT = 54322
ORIGIN = f"http://127.0.0.1:{PORT}"


@pytest.fixture
def client(fx):
    from diagnoser.serve.app import create_app
    from diagnoser.serve.page_base import ServeState

    _scan(fx)
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    return state, c


def test_the_inventory_page_needs_the_session(client):
    state, c = client
    assert c.get("/inventory").status_code == 403
    assert c.post("/inventory/assign", headers={"Origin": ORIGIN}).status_code == 403


def test_the_owner_assigns_profiles_on_the_page(fx, client):
    state, c = client
    assert c.get("/_auth", params={"t": state.new_token()}).status_code == 302
    page = c.get("/inventory")
    assert page.status_code == 200
    assert "Joint visit 2024.pdf" in page.text and "Whose is each document?" in page.text
    joint = _entry(Inventory.load(_inv_path(fx)), "joint").doc_id
    photo = _entry(Inventory.load(_inv_path(fx)), "photo").doc_id
    assert f'name="doc-{photo}"' not in page.text  # not asked of a picture before it is a document
    decide_pictures(fx.data_root, {photo: "document"})
    form = {f"doc-{joint}": "pa", f"doc-{photo}": "pb"}
    assert c.post("/inventory/assign", data=form).status_code == 403  # no Origin
    r = c.post("/inventory/assign", data=form, headers={"Origin": ORIGIN})
    assert r.status_code == 303 and r.headers["location"] == "/inventory?msg=assigned"
    inv = Inventory.load(_inv_path(fx))
    assert (inv.entries[joint].profile, inv.entries[photo].profile) == ("pa", "pb")
    r = c.post("/inventory/assign", data={f"doc-{joint}": "zz", "doc-../x": "pa"}, headers={"Origin": ORIGIN})
    assert r.headers["location"] == "/inventory?msg=unchanged"
    home = c.get("/")
    assert "Open the inventory" in home.text and "need a profile" not in home.text


def test_the_page_lists_export_formats(fx, client):
    state, c = client
    shutil.copy(fx.files["fhir_bundle"], fx.data_root / "inbox")
    c.get("/_auth", params={"t": state.new_token()})
    page = c.get("/inventory").text
    assert "FHIR Bundle (collection)" in page and "Observation 9" in page
    assert "diplotype | phenotype | tier" in page


def test_serve_fixtures_shows_an_inventoried_demo(tmp_path, bitlocker):
    from diagnoser.fixtures import demo_fixtures

    fx = demo_fixtures(tmp_path / "demo")
    inv = Inventory.load(_inv_path(fx))
    assert all(e.classifier for e in inv.entries.values())
    assert (fx.data_root / "inbox" / "health-records.json").exists()
    assert inventory.needs_profile(inv, inventory.root_owners(fx.data_root))
    from diagnoser import trends

    conn = trends.open_cache(fx.ctx.cache_db)
    assert conn is not None  # the demo builds the cache, so /trends has a series to show
    try:
        assert {t["loinc"] for t in trends.tests(conn, "pa")} >= {"4548-4", "13457-7"}
        assert conn.execute("SELECT COUNT(*) FROM garmin_weekly").fetchone()[0]  # and the tracking demo: the issue timeline's load
    finally:
        conn.close()
