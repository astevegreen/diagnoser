"""Tests for Phase 2 PR 3: GUI excludes, glob patterns, folder summary, calm web assets, and forget-missing."""

from __future__ import annotations

import json
import re
import shutil
import types

import pytest
from fastapi.testclient import TestClient

from diagnoser import backup, doctor, formats, inventory, keystore, layout, setup_page, setup_papers
from diagnoser.config import ConfigError, MachineConfig
from diagnoser.fixtures import SPOUSE_FIRST, demo_fixtures
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import _enhance_integrity, CSP, SCRIPT_CSP, ServeState

PORT = 54341
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


@pytest.fixture
def fake_keyring(monkeypatch):
    store: dict[tuple[str, str], str] = {}

    class FakeBackend:
        pass

    kr = types.SimpleNamespace(
        get_password=lambda s, a: store.get((s, a)),
        set_password=lambda s, a, v: store.__setitem__((s, a), v),
        get_keyring=lambda: FakeBackend(),
    )
    monkeypatch.setattr(keystore, "_keyring", lambda: kr)
    return store


def _make_client(fx, mode: str = "real"):
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    if mode == "real":
        r = client.get("/_auth", params={"t": state.new_token()})
        assert r.status_code == 302
    return state, client


def _assert_unique_ids_and_refs(html: str) -> None:
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids)), f"Duplicate HTML IDs: {[x for x in ids if ids.count(x) > 1]}"
    id_set = set(ids)
    for target in re.findall(r'\bfor="([^"]+)"', html):
        assert target in id_set, f"Missing label target id={target!r}"
    for refs in re.findall(r'\baria-describedby="([^"]+)"', html):
        for ref in refs.split():
            assert ref in id_set, f"Missing aria-describedby target id={ref!r}"


# ---- 1. Config & glob exclude patterns ------------------------------------------------


def test_config_roundtrips_paths_and_glob_patterns_and_rejects_bad_entries(tmp_path):
    abs_dir = str((tmp_path / "skip_me").resolve())
    toml_text = (
        '[machine]\nid = "desktop"\nportable = false\n\n'
        "[inventory]\n"
        f'exclude = [{json.dumps(abs_dir)}, "*.pdf", "exports/*.md", "note?.txt"]\n'
    )
    cfg = MachineConfig.from_toml(toml_text)
    assert len(cfg.exclude) == 1 and str(cfg.exclude[0]) == abs_dir
    assert cfg.exclude_patterns == ["*.pdf", "exports/*.md", "note?.txt"]

    roundtrip = MachineConfig.from_toml(cfg.to_toml())
    assert roundtrip.exclude == cfg.exclude
    assert roundtrip.exclude_patterns == cfg.exclude_patterns

    # Non-glob relative paths still fail with ConfigError("... must be absolute")
    with pytest.raises(ConfigError, match="absolute"):
        MachineConfig.from_toml('[inventory]\nexclude = ["relative/folder"]\n')

    # Traversal and invalid entries in exclude are rejected
    for bad in ('"../secret/*.pdf"', '"sub/../*.md"'):
        with pytest.raises(ConfigError, match="\\.\\."):
            MachineConfig.from_toml(f"[inventory]\nexclude = [{bad}]\n")
    with pytest.raises(ConfigError):
        MachineConfig.from_toml('[inventory]\nexclude = ["*\\x07"]\n')

    with pytest.raises(ConfigError):
        MachineConfig.from_toml('[inventory]\nexclude = [123]\n')


def test_glob_patterns_skip_files_in_scan_layout_genome_backup_and_doctor(fx, monkeypatch):
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: False)
    pa1 = fx.cfg.raw_roots["pa1"]
    (pa1 / "exports").mkdir(exist_ok=True)
    (pa1 / "exports" / "summary.pdf").write_bytes(b"%PDF-1.4\n%fake\n")
    (pa1 / "exports" / "notes.md").write_text("# Exported note\n", encoding="utf-8")
    (pa1 / "keep.md").write_text("# Keep note\n", encoding="utf-8")

    # Initial scan records exports/notes.md and exports/summary.pdf
    rep0 = inventory.scan(fx.cfg)
    inventory.write(fx.cfg, rep0.inventory)
    summary_id = rep0.inventory.lookup("pa1", "exports/summary.pdf").doc_id
    notes_id = rep0.inventory.lookup("pa1", "exports/notes.md").doc_id
    keep_id = rep0.inventory.lookup("pa1", "keep.md").doc_id

    # Now add glob patterns: relative subpath exports/*.md and filename-only *.pdf? Wait: use specific *.md & exports/*.pdf
    cfg = fx.ctx.load()
    cfg.exclude_patterns = ["exports/*.pdf", "exports/*.md", "*.json"]
    fx.ctx.save(cfg)

    # 1. is_excluded handles filename-only, relative subpath, backslash, case-insensitive, and absolute globs
    assert inventory.is_excluded(pa1 / "exports" / "notes.md", [], ["exports/*.md"], rel="exports/notes.md")
    assert inventory.is_excluded(pa1 / "exports" / "notes.md", [], ["exports\\*.MD"], rel="exports/notes.md")
    assert inventory.is_excluded(pa1 / "exports" / "summary.pdf", [], ["*.PDF"], rel="exports/summary.pdf")
    assert not inventory.is_excluded(pa1 / "keep.md", [], ["exports/*.md"], rel="keep.md")
    assert inventory.is_excluded(pa1 / "keep.md", [], ["*.md"], rel="keep.md")
    abs_glob = (pa1 / "exports" / "*.pdf").as_posix()
    assert inventory.is_excluded(pa1 / "exports" / "summary.pdf", [], [abs_glob], rel="exports/summary.pdf")

    # 2. inventory.scan drops prior matching entries without marking them missing
    rep1 = inventory.scan(cfg)
    inventory.write(cfg, rep1.inventory)
    assert rep1.excludes == 3
    assert rep1.excluded >= 2
    assert rep1.dropped == 2
    assert rep1.newly_missing == 0
    assert summary_id not in rep1.inventory.entries
    assert notes_id not in rep1.inventory.entries
    assert keep_id in rep1.inventory.entries

    # 3. layout.iter_files respects exclude_patterns
    rels = [rel for rel, _ in layout.iter_files(pa1, cfg.exclude, exclude_patterns=cfg.exclude_patterns)]
    assert "exports/summary.pdf" not in rels
    assert "exports/notes.md" not in rels
    assert "keep.md" in rels

    # 4. formats.describe_genome respects exclude_patterns (*.json skipped)
    genome_all = formats.describe_genome(cfg.genome_reports)
    genome_filtered = formats.describe_genome(cfg.genome_reports, cfg.exclude, cfg.exclude_patterns)
    assert genome_all is not None and genome_filtered is not None
    assert genome_filtered.files < genome_all.files

    # 5. backup._members respects exclude_patterns
    members = [name for name, _ in backup._members(cfg)]
    assert "raw/pa1/keep.md" in members
    assert "raw/pa1/exports/summary.pdf" not in members
    assert "raw/pa1/exports/notes.md" not in members

    # 6. doctor reports pattern excludes cleanly without false warnings
    checks, _ = doctor.run_doctor(fx.ctx)
    by_title = {c.title: c for c in checks}
    assert by_title["Inventory excludes"].status == "ok"
    assert by_title["Inventory excludes"].detail == "3 pattern(s), skipped by the inventory and backup"

    # With both a path exclude and pattern excludes
    cfg.exclude = [fx.cfg.genome_reports / SPOUSE_FIRST]
    fx.ctx.save(cfg)
    checks2, _ = doctor.run_doctor(fx.ctx)
    by_title2 = {c.title: c for c in checks2}
    assert by_title2["Inventory excludes"].status == "ok"
    assert by_title2["Inventory excludes"].detail == "1 path(s), 3 pattern(s), skipped by the inventory and backup"


def test_backup_refuse_links_skips_excluded_pattern_folder(fx, monkeypatch):
    cfg = fx.ctx.load()
    linked_dir = cfg.raw_roots["pa1"] / "skip_linked_dir"
    linked_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(type(linked_dir), "is_junction", lambda self: self == linked_dir)

    # Without exclude pattern, backup._members refuses the junction
    with pytest.raises(Exception, match="symlink or junction"):
        backup._members(cfg)

    # With exclude pattern matching the directory name, backup._members skips it cleanly
    cfg.exclude_patterns = ["skip_linked_*"]
    members = [name for name, _ in backup._members(cfg)]
    assert not any("skip_linked_dir" in m for m in members)


# ---- 2. GUI folder-exclude picker on /setup --------------------------------------------


def test_raw_root_subfolders_depth_limit_junk_and_symlink_skipping(fx, monkeypatch):
    pa1 = fx.cfg.raw_roots["pa1"]
    (pa1 / "depth1" / "depth2" / "depth3").mkdir(parents=True, exist_ok=True)
    (pa1 / ".DS_Store").write_bytes(b"junk")
    (pa1 / "desktop.ini").write_text("junk", encoding="utf-8")
    (pa1 / ".tmp.drivedownload").mkdir(exist_ok=True)
    skipped_junction = pa1 / "linked_sub"
    skipped_junction.mkdir(exist_ok=True)
    monkeypatch.setattr(type(skipped_junction), "is_junction", lambda self: self == skipped_junction)

    cfg = fx.ctx.load()
    cfg.exclude = [pa1 / "depth1"]
    subs = setup_page.raw_root_subfolders(cfg)
    pa1_rels = [item["rel"] for item in subs if item["root"] == "pa1"]
    assert "depth1" in pa1_rels
    assert "depth1/depth2" in pa1_rels
    assert "depth1/depth2/depth3" not in pa1_rels  # depth > 2 excluded
    assert ".tmp.drivedownload" not in pa1_rels
    assert "linked_sub" not in pa1_rels
    depth1_item = next(i for i in subs if i["root"] == "pa1" and i["rel"] == "depth1")
    depth2_item = next(i for i in subs if i["root"] == "pa1" and i["rel"] == "depth1/depth2")
    assert depth1_item["checked"] is True
    assert depth2_item["checked"] is True  # marked checked via is_within


def test_setup_excludes_post_updates_config_preserves_other_sections_and_validates(fx, fake_keyring):
    pa1 = fx.cfg.raw_roots["pa1"]
    (pa1 / "subA" / "nested").mkdir(parents=True, exist_ok=True)
    (pa1 / "subB").mkdir(parents=True, exist_ok=True)
    deep_path = pa1 / "subA" / "nested" / "deep"
    deep_path.mkdir(parents=True, exist_ok=True)

    # Seed existing machine.toml settings that must be preserved
    cfg = fx.ctx.load()
    cfg.agent_settings.claude_training_off = True
    cfg.agent_settings.antigravity_telemetry_off = True
    cfg.agent_settings.confirmed_at = "2026-12-01T00:00:00+00:00"
    cfg.backup_recipients = ["age1examplekey"]
    cfg.exclude = [deep_path]
    fx.ctx.save(cfg)

    _, client = _make_client(fx, mode="real")

    # GET /setup renders checkboxes, custom_excludes (containing depth-3 path), SCRIPT_CSP + enhance.js, valid IDs
    get_resp = client.get("/setup")
    assert get_resp.status_code == 200
    assert get_resp.headers["content-security-policy"] == SCRIPT_CSP
    assert f'src="/static/enhance.js" integrity="{_enhance_integrity()}"' in get_resp.text
    _assert_unique_ids_and_refs(get_resp.text)
    assert 'action="/setup/excludes"' in get_resp.text
    assert 'value="pa1:subA"' in get_resp.text
    assert str(deep_path) in get_resp.text

    # Origin enforcement
    assert client.post("/setup/excludes", data={"exclude_folder": "pa1:subA"}).status_code == 403
    assert client.post("/setup/excludes", data={"exclude_folder": "pa1:subA"}, headers={"Origin": "http://evil.example"}).status_code == 403

    # Traversal / unknown root / relative custom path rejected with 422
    for bad_data in (
        {"exclude_folder": "pa1:../outside"},
        {"exclude_folder": "unknown:subA"},
        {"custom_excludes": "relative/non_glob_folder"},
        {"custom_excludes": "../bad/*.pdf"},
    ):
        r_bad = client.post("/setup/excludes", data=bad_data, headers=POST)
        assert r_bad.status_code == 422, bad_data

    # Valid POST saves selected folder checkboxes + custom path + glob patterns
    r_ok = client.post(
        "/setup/excludes",
        data={
            "exclude_folder": ["pa1:subB"],
            "custom_excludes": f"{deep_path}\n*.pdf\nexports/*.md\n",
        },
        headers=POST,
    )
    assert r_ok.status_code == 303
    assert r_ok.headers["location"] == "/setup?msg=excludes_saved#excludes"

    saved = fx.ctx.load()
    assert saved.exclude == [pa1 / "subB", deep_path]
    assert saved.exclude_patterns == ["*.pdf", "exports/*.md"]
    # Other sections preserved
    assert saved.agent_settings.confirmed is True
    assert saved.backup_recipients == ["age1examplekey"]
    assert saved.raw_roots == cfg.raw_roots

    follow = client.get("/setup?msg=excludes_saved")
    assert follow.status_code == 200
    assert "Folder and pattern exclusions saved." in follow.text

    # Profile switch from /setup/excludes canonicalizes cleanly
    r_sw = client.post("/profile/switch", data={"profile": "pb", "next": "/setup/excludes"}, headers=POST)
    assert r_sw.status_code == 303 and r_sw.headers["location"] == "/setup"


# ---- 3. Calm web assets, grouped folder summary & forget-missing -----------------------


def test_web_assets_calm_display_preserves_totals_and_preview_extract(fx, fake_keyring):
    pa1 = fx.cfg.raw_roots["pa1"]
    web_dir = pa1 / "portal_export" / "assets"
    web_dir.mkdir(parents=True, exist_ok=True)
    (web_dir / "app.js").write_text("console.log('ok');\n", encoding="utf-8")
    (web_dir / "styles.css").write_text("body { margin: 0; }\n", encoding="utf-8")
    (web_dir / "bundle.js.map").write_text('{"version":3}\n', encoding="utf-8")
    (web_dir / "font.woff2").write_bytes(b"wOF2" + b"\x00" * 32)
    (web_dir / "icon.svg").write_text("<svg></svg>\n", encoding="utf-8")

    # Add a web asset in mixed root hh1 too: it must not ask for profile assignment
    hh1 = fx.cfg.raw_roots["hh1"]
    (hh1 / "theme.css").write_text("p {}\n", encoding="utf-8")

    rep = inventory.scan(fx.cfg)
    inventory.write(fx.cfg, rep.inventory)

    # Totals.other_files and Totals.by_format remain intact (web assets counted in other_files/by_format)
    t = inventory.totals(rep.inventory, rep.owners)
    assert t["pa"].other_files == 1 + 5  # the fixtures' gdoc link + 5 web assets
    assert t["pa"].by_format["js"] == 1
    assert t["pa"].by_format["css"] == 1
    assert t["pa"].by_format["map"] == 1
    assert t["pa"].by_format["woff2"] == 1
    assert t["pa"].by_format["svg"] == 1
    # Mixed-root web asset does not trigger "needs a profile"
    assert all(e.format != "css" for e in inventory.needs_profile(rep.inventory, rep.owners))

    # folder_summary separates web_assets from other_docs
    folders = inventory.folder_summary(rep.inventory, rep.owners)
    assets_folder = next(f for f in folders if f["root"] == "pa1" and f["folder"] == "portal_export/assets")
    assert assets_folder["total"] == 5
    assert assets_folder["web_assets"] == 5
    assert assets_folder["other_docs"] == 0
    assert assets_folder["profiles"] == ["pa"]

    # setup_papers.preview_extract omits web assets from alarming "couldn't be opened" skips
    preview = setup_papers.preview_extract(fx.cfg)
    assert preview.web_assets == 6
    assert preview.skipped.get("couldn't be opened, or not a kind of file Diagnoser reads", 0) == 3  # 2 bad PDFs + 1 non-web other file, never web assets

    # /inventory renders calm muted note and folder summary, while keeping web assets out of Every file / mixed
    _, client = _make_client(fx, mode="real")
    inv_page = client.get("/inventory")
    assert inv_page.status_code == 200
    assert inv_page.headers["content-security-policy"] == CSP
    assert "<script" not in inv_page.text.lower()
    _assert_unique_ids_and_refs(inv_page.text)
    assert "6 web asset file(s) (.js, .css, .map, fonts) were skipped automatically." in inv_page.text
    assert 'id="folders"' in inv_page.text
    assert "portal_export/assets" in inv_page.text
    assert "theme.css" not in inv_page.text

    # /setup shows folder summary linked to /inventory#folders
    setup_resp = client.get("/setup")
    assert setup_resp.status_code == 200
    assert 'href="/inventory#folders"' in setup_resp.text
    assert "portal_export/assets" in setup_resp.text


def test_forget_missing_by_folder_and_all_and_csrf_protection(fx):
    pa1 = fx.cfg.raw_roots["pa1"]
    del_dir1 = pa1 / "old_exports"
    del_dir2 = pa1 / "archived_notes"
    del_dir1.mkdir()
    del_dir2.mkdir()
    (del_dir1 / "a.pdf").write_bytes(fx.files["digital"].read_bytes() + b"\n%unique1")
    (del_dir1 / "b.pdf").write_bytes(fx.files["digital"].read_bytes() + b"\n%unique2")
    (del_dir2 / "c.pdf").write_bytes(fx.files["digital"].read_bytes() + b"\n%unique3")

    rep0 = inventory.scan(fx.cfg)
    inventory.write(fx.cfg, rep0.inventory)
    id_a = rep0.inventory.lookup("pa1", "old_exports/a.pdf").doc_id
    id_b = rep0.inventory.lookup("pa1", "old_exports/b.pdf").doc_id
    id_c = rep0.inventory.lookup("pa1", "archived_notes/c.pdf").doc_id
    active_id = rep0.inventory.lookup("pa1", "Scanned referral.pdf").doc_id

    # Delete both folders on disk and re-scan -> those 3 become missing=True
    shutil.rmtree(del_dir1)
    shutil.rmtree(del_dir2)
    rep1 = inventory.scan(fx.cfg)
    inventory.write(fx.cfg, rep1.inventory)
    assert {e.doc_id for e in rep1.missing} == {id_a, id_b, id_c}

    # Direct helper refuses to delete active entries
    assert inventory.forget_missing(fx.data_root, doc_ids=[active_id]) == 0
    assert active_id in inventory.Inventory.load(fx.data_root / "private" / "inventory.json").entries

    _, client = _make_client(fx, mode="real")

    # GET /inventory shows grouped missing folders with Forget buttons
    page = client.get("/inventory")
    assert page.status_code == 200
    assert "Forget this folder" in page.text
    assert "Forget all missing files" in page.text
    assert "old_exports" in page.text and "archived_notes" in page.text
    _assert_unique_ids_and_refs(page.text)

    # Origin check enforced
    assert client.post("/inventory/forget-missing", data={"scope": "all"}).status_code == 403
    assert client.post("/inventory/forget-missing", data={"scope": "all"}, headers={"Origin": "http://evil.example"}).status_code == 403

    # Forget one folder ("old_exports")
    r_folder = client.post(
        "/inventory/forget-missing",
        data={"scope": "folder", "root": "pa1", "folder": "old_exports"},
        headers=POST,
    )
    assert r_folder.status_code == 303
    assert r_folder.headers["location"] == "/inventory?msg=missing_forgotten#missing"

    inv_mid = inventory.Inventory.load(fx.data_root / "private" / "inventory.json")
    assert id_a not in inv_mid.entries and id_b not in inv_mid.entries
    assert id_c in inv_mid.entries and inv_mid.entries[id_c].missing is True
    assert active_id in inv_mid.entries and inv_mid.entries[active_id].missing is False

    # Forget all remaining missing files
    r_all = client.post("/inventory/forget-missing", data={"scope": "all"}, headers=POST)
    assert r_all.status_code == 303
    inv_after = inventory.Inventory.load(fx.data_root / "private" / "inventory.json")
    assert id_c not in inv_after.entries
    assert active_id in inv_after.entries and inv_after.entries[active_id].missing is False

    # Unchanged when nothing missing matches
    r_none = client.post("/inventory/forget-missing", data={"scope": "all"}, headers=POST)
    assert r_none.status_code == 303
    assert r_none.headers["location"] == "/inventory?msg=unchanged#missing"


# ---- 4. --fixtures smoke check --------------------------------------------------------


def test_fixtures_mode_smoke_setup_excludes_and_inventory(tmp_path):
    dfx = demo_fixtures(tmp_path)
    state = ServeState(ctx=dfx.ctx, port=PORT, mode="fixtures")
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)

    r_setup = c.get("/setup")
    assert r_setup.status_code == 200
    assert r_setup.headers["content-security-policy"] == SCRIPT_CSP
    assert f'src="/static/enhance.js" integrity="{_enhance_integrity()}"' in r_setup.text
    assert 'action="/setup/excludes"' in r_setup.text
    _assert_unique_ids_and_refs(r_setup.text)

    r_inv = c.get("/inventory")
    assert r_inv.status_code == 200
    assert r_inv.headers["content-security-policy"] == CSP
    assert "<script" not in r_inv.text.lower()
    assert 'id="folders"' in r_inv.text
    _assert_unique_ids_and_refs(r_inv.text)

    r_post = c.post("/setup/excludes", data={"custom_excludes": "*.tmp"}, headers=POST)
    assert r_post.status_code == 303
    assert dfx.ctx.load().exclude_patterns == ["*.tmp"]

    r_forget = c.post("/inventory/forget-missing", data={"scope": "all"}, headers=POST)
    assert r_forget.status_code == 303


def test_unauthenticated_posts_rejected_and_nested_dedup_and_top_folder_forget(fx, fake_keyring):
    pa1 = fx.cfg.raw_roots["pa1"]
    (pa1 / "subA" / "nested").mkdir(parents=True, exist_ok=True)
    top_missing_1 = pa1 / "gone_top_1.pdf"
    top_missing_2 = pa1 / "gone_top_2.pdf"
    top_missing_1.write_bytes(fx.files["digital"].read_bytes() + b"\n%top1")
    top_missing_2.write_bytes(fx.files["digital"].read_bytes() + b"\n%top2")

    rep0 = inventory.scan(fx.cfg)
    inventory.write(fx.cfg, rep0.inventory)
    id_top_1 = rep0.inventory.lookup("pa1", "gone_top_1.pdf").doc_id
    id_top_2 = rep0.inventory.lookup("pa1", "gone_top_2.pdf").doc_id

    top_missing_1.unlink()
    top_missing_2.unlink()
    rep1 = inventory.scan(fx.cfg)
    inventory.write(fx.cfg, rep1.inventory)

    # Unauthenticated client in real mode (even with valid Origin) gets 403 on both new POST routes
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    unauth = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert unauth.post("/setup/excludes", data={"custom_excludes": "*.tmp"}, headers=POST).status_code == 403
    assert unauth.post("/inventory/forget-missing", data={"scope": "all"}, headers=POST).status_code == 403

    _, client = _make_client(fx, mode="real")

    # Selecting both parent and nested subfolder deduplicates to the parent folder
    r_dedup = client.post(
        "/setup/excludes",
        data={"exclude_folder": ["pa1:subA", "pa1:subA/nested"]},
        headers=POST,
    )
    assert r_dedup.status_code == 303
    saved = fx.ctx.load()
    assert saved.exclude == [pa1 / "subA"]
    assert saved.exclude_patterns == []

    # doctor reports only path excludes when exclude_patterns is empty
    checks, _ = doctor.run_doctor(fx.ctx)
    by_title = {c.title: c for c in checks}
    assert by_title["Inventory excludes"].status == "ok"
    assert "pattern(s)" not in by_title["Inventory excludes"].detail

    # Forget single missing file by doc_id, then remaining top-folder missing file by folder="(top folder)"
    r_one = client.post("/inventory/forget-missing", data={"doc_id": id_top_1}, headers=POST)
    assert r_one.status_code == 303
    assert r_one.headers["location"] == "/inventory?msg=missing_forgotten#missing"
    inv_mid = inventory.Inventory.load(fx.data_root / "private" / "inventory.json")
    assert id_top_1 not in inv_mid.entries
    assert id_top_2 in inv_mid.entries

    r_top = client.post(
        "/inventory/forget-missing",
        data={"scope": "folder", "root": "pa1", "folder": "(top folder)"},
        headers=POST,
    )
    assert r_top.status_code == 303
    assert r_top.headers["location"] == "/inventory?msg=missing_forgotten#missing"
    inv_after = inventory.Inventory.load(fx.data_root / "private" / "inventory.json")
    assert id_top_2 not in inv_after.entries


def test_doctor_reports_nfc_excluded_nfd_folder_as_ok(fx, fake_keyring, monkeypatch):
    import unicodedata

    monkeypatch.setattr(keystore, "has_gemini_key", lambda: False)
    nfd_dir = fx.files["nfd"].parent
    assert unicodedata.is_normalized("NFD", nfd_dir.name)

    # Create a nested NFD subfolder too so mixed NFC/NFD multi-segment lookup is also covered
    nfd_nested = nfd_dir / unicodedata.normalize("NFD", "Subcarpeta Ñandú")
    nfd_nested.mkdir(exist_ok=True)

    _, client = _make_client(fx, mode="real")
    nfc_rel = unicodedata.normalize("NFC", nfd_dir.name)
    nfc_nested_rel = f"{nfc_rel}/{unicodedata.normalize('NFC', 'Subcarpeta Ñandú')}"

    r = client.post(
        "/setup/excludes",
        data={"exclude_folder": [f"pa1:{nfc_rel}"]},
        headers=POST,
    )
    assert r.status_code == 303

    checks, _ = doctor.run_doctor(fx.ctx)
    by_title = {c.title: c for c in checks}
    assert by_title["Inventory excludes"].status == "ok"
    assert by_title["Inventory excludes"].detail == "1 path(s), skipped by the inventory and backup"

    # Also verify nested NFD subfolder selected as NFC resolves cleanly in doctor
    r2 = client.post(
        "/setup/excludes",
        data={"exclude_folder": [f"pa1:{nfc_nested_rel}"]},
        headers=POST,
    )
    assert r2.status_code == 303
    checks2, _ = doctor.run_doctor(fx.ctx)
    by_title2 = {c.title: c for c in checks2}
    assert by_title2["Inventory excludes"].status == "ok"
    assert by_title2["Inventory excludes"].detail == "1 path(s), skipped by the inventory and backup"
