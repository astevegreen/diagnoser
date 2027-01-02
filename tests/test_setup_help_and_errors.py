"""Tests for Phase 2 PR 6: inline setup help, progressive disclosure, calm status, and plain-English error fixes."""

from __future__ import annotations

import json
import re
import types
from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import (
    cli, extract, fhir, garmin, inventory, issues, keystore, medications, phone, rebuild, setup_actions, setup_fixes,
)
from diagnoser.errors import GateRefused
from diagnoser.fixtures import demo_fixtures
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import _enhance_integrity, SCRIPT_CSP, ServeState

PORT = 54361
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
JSON_POST = {"Origin": ORIGIN, "Accept": "application/json"}
FAKE_KEY = "AIzaSYNTHETICkey0123456789abcdef"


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


def _assert_only_enhance_script(html: str) -> None:
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", html, re.I | re.S)
    assert len(scripts) == 1, scripts
    attrs, body = scripts[0]
    assert body.strip() == ""
    assert 'src="/static/enhance.js"' in attrs
    assert f'integrity="{_enhance_integrity()}"' in attrs
    assert "defer" in attrs
    assert not re.search(r"\bon[a-z]+\s*=", html, re.I)


def _open_sections(html: str) -> dict[str, bool]:
    out: dict[str, bool] = {}
    for sec in ("identities", "profiles", "gemini-key", "excludes", "backup"):
        m = re.search(
            rf'<section id="{sec}"[^>]*>\s*<details class="setup-disclosure"([^>]*)>',
            html,
            re.S,
        )
        assert m is not None, f"Missing disclosure in section {sec}"
        out[sec] = bool(re.search(r"\bopen\b", m.group(1)))
    return out


# ---- 1. Inline help on /setup and /setup/run/extract ------------------------------------


def test_setup_inline_help_and_safety_reminders(fx, fake_keyring):
    _, client = _make_client(fx, mode="real")
    r = client.get("/setup")
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == SCRIPT_CSP
    _assert_only_enhance_script(r.text)
    _assert_unique_ids_and_refs(r.text)

    plain = unescape(r.text)
    # Privacy list rules
    assert "Last, First" in plain
    assert "upper/lowercase" in plain and "word order" in plain
    assert "7+ digits" in plain
    assert "MRN" in plain and "Acct" in plain and "Member ID" in plain and "Policy" in plain
    assert "10-digit US" in plain and "+1" in plain
    assert "email shape detector" in plain

    # Profile settings: Genome sample folder-name-only syntax with synthetic example Alex
    assert "Alex" in plain
    assert "Folder name only" in plain
    assert "never a full path or slashes" in plain

    # Gemini key: what it is needed for + Paste only here, never in chat beside input
    assert "Needed to read PDFs and photos. Not needed for spreadsheets and notes." in plain
    assert "Paste only here, never in chat." in plain
    assert re.search(
        r'<div class="secret-input-row">\s*<input[^>]*id="gemini-key-input"[^>]*>\s*<span id="gemini-key-safety"[^>]*>Paste only here, never in chat\.</span>',
        r.text,
        re.S,
    )


def test_extract_preview_inline_help_for_controls(fx, fake_keyring):
    cfg = fx.ctx.load()
    pa1 = cfg.raw_roots["pa1"]
    (pa1 / "note_help.md").write_text("# Note\nResting HR 60 bpm\n", encoding="utf-8")
    for folder in ("verified", "staging"):
        target = fx.data_root / folder
        if target.is_dir():
            for p in target.rglob("*"):
                if p.is_file():
                    p.unlink()
    rep = inventory.scan(cfg)
    inventory.write(cfg, rep.inventory)

    _, client = _make_client(fx, mode="real")
    keystore.store_gemini_key(FAKE_KEY)  # in the fake vault: without a key the form isn't offered (test_key_first.py)
    r = client.get("/setup/run/extract")
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == SCRIPT_CSP
    _assert_only_enhance_script(r.text)
    _assert_unique_ids_and_refs(r.text)

    plain = unescape(r.text)
    assert 'id="extract-file-type-hint"' in r.text
    assert 'id="extract-batch-limit-hint"' in r.text
    assert 'id="extract-text-as-note-hint"' in r.text
    assert "Mapped spreadsheets only" in plain
    assert "3- or 5-file test batch" in plain
    assert "scrubs your privacy list and saves each note locally" in plain


# ---- 2. Progressive disclosure & calm status language -----------------------------------


def test_progressive_disclosure_opens_only_next_step_and_errored_section(fx, fake_keyring):
    root = fx.data_root
    (root / "private" / "identities.json").write_text(
        json.dumps({"version": 1, "profiles": {"pa": {"names": []}, "pb": {"names": []}}}),
        encoding="utf-8",
    )
    profiles_toml = root / "private" / "profiles.toml"  # a birth date each, so the profile step is done
    profiles_toml.write_text(
        profiles_toml.read_text(encoding="utf-8").replace("]\ndisplay_name", "]\nbirth_date = 1979-04-17\ndisplay_name"),
        encoding="utf-8",
    )
    (root / "private" / "inventory.json").write_text(
        json.dumps({"version": 2, "documents": {}}),
        encoding="utf-8",
    )
    for folder in ("verified", "staging", "events"):
        target = root / folder
        if target.is_dir():
            for p in target.rglob("*"):
                if p.is_file():
                    p.unlink()
    if fx.ctx.cache_db.exists():
        fx.ctx.cache_db.unlink()

    _, client = _make_client(fx, mode="real")

    # 1. Step 1 (profiles) is already done -> Step 2 (identities) is next_step -> only #identities is open
    r0 = client.get("/setup")
    assert r0.status_code == 200
    assert 'class="next-step-card"' in r0.text
    assert "2. Fill in your privacy list" in r0.text
    assert _open_sections(r0.text) == {
        "identities": True,
        "profiles": False,
        "gemini-key": False,
        "excludes": False,
        "backup": False,
    }

    # 2. Complete identities -> Step 3 (gemini_key) becomes next_step -> only #gemini-key is open
    for tok, name in (("pa", "Synth Alpha"), ("pb", "Synth Beta")):
        h = re.search(rf'name="profile" value="{tok}">\s*<input type="hidden" name="list_hash" value="([0-9a-f]{{16}})"', client.get("/setup").text).group(1)
        assert client.post("/setup/identities", data={"profile": tok, "names": name, "list_hash": h}, headers=POST).status_code == 303
    r1 = client.get("/setup")
    assert _open_sections(r1.text) == {
        "identities": False,
        "profiles": False,
        "gemini-key": True,
        "excludes": False,
        "backup": False,
    }

    # 3. Validation error in #profiles opens #profiles even while next_step is #gemini-key
    r_prof_err = client.post(
        "/setup/profiles",
        data={"profile": "pa", "display_name": "Synth Owner", "genome_sample": "bad/path"},
        headers=POST,
    )
    assert r_prof_err.status_code == 422
    assert _open_sections(r_prof_err.text) == {
        "identities": False,
        "profiles": True,
        "gemini-key": False,
        "excludes": False,
        "backup": False,
    }

    # 4. Complete remaining steps -> all 5 disclosures collapse by default
    assert client.post("/setup/gemini-key", data={"gemini_key": FAKE_KEY}, headers=POST).status_code == 303
    assert client.post(
        "/settings/agent-data",
        data={"claude_training_off": "on", "antigravity_telemetry_off": "on"},
        headers=POST,
    ).status_code == 303
    cfg = fx.ctx.load()
    rep = inventory.scan(cfg)
    inventory.write(cfg, rep.inventory)
    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    owners = inventory.root_owners(root)
    pending = inventory.needs_profile(inv, owners)
    if pending:
        inventory.assign_profiles(root, {e.doc_id: "pa" for e in pending})
    vdir = root / "verified" / "pa"
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "1111111111111111.json").write_text(
        json.dumps({
            "doc_id": "1111111111111111",
            "source_kind": "digital",
            "doc_type": "lab_report",
            "doc_date": "2026-01-10",
            "pages": 1,
            "revision": 1,
            "machine": "desktop",
            "verified_at": "2026-01-10T00:00:00Z",
        }),
        encoding="utf-8",
    )
    rebuild.run_rebuild(fx.ctx, cfg)
    medications.act(root, "pa", {"action": "confirm", "items": []}, cfg.machine_id, cache_db=fx.ctx.cache_db)
    issues.act(root, "pa", {"action": "create", "title": "Knee ache"}, cfg.machine_id)
    rebuild.run_rebuild(fx.ctx, cfg)  # the new issue makes the cache stale until the next rebuild

    r_done = client.get("/setup")
    assert r_done.status_code == 200
    assert "All 10 setup steps are complete." in r_done.text
    assert _open_sections(r_done.text) == {
        "identities": False,
        "profiles": False,
        "gemini-key": False,
        "excludes": False,
        "backup": False,
    }


def test_calm_status_badges_for_optional_steps_and_sections(fx, fake_keyring):
    root = fx.data_root
    # CSV-only inventory so Gemini key is optional (local mode ready)
    (root / "private" / "inventory.json").write_text(
        json.dumps({
            "version": 2,
            "documents": {
                "aaaaaaaaaaaaaaaa": {
                    "root": "pa1",
                    "path": "labs.csv",
                    "sha256": "a" * 64,
                    "kind": "tabular",
                    "format": "csv",
                    "lines": 10,
                }
            },
        }),
        encoding="utf-8",
    )
    _, client = _make_client(fx, mode="real")
    r = client.get("/setup")
    assert r.status_code == 200
    assert "Optional — local mode ready" in r.text
    assert "badge calm" in r.text
    assert "banner calm" in r.text


# ---- 3. Plain-English errors & direct fix buttons --------------------------------------


def test_recoverable_errors_render_plain_english_and_direct_fix_buttons(fx, fake_keyring, monkeypatch):
    # Scan inventory so pending PDFs exist (needs_gemini=True)
    cfg = fx.ctx.load()
    for folder in ("verified", "staging"):
        target = fx.data_root / folder
        if target.is_dir():
            for p in target.rglob("*"):
                if p.is_file():
                    p.unlink()
    rep_inv = inventory.scan(cfg)
    inventory.write(cfg, rep_inv.inventory)

    # 1. Missing Gemini key on extract -> plain-English + FixAction to #gemini-key and /setup/run/extract
    _, client = _make_client(fx, mode="real")
    r_key = client.post("/setup/run/extract", headers=POST)
    assert r_key.status_code == 422
    assert "No AI reader (Gemini) key is saved yet." in r_key.text
    assert "log" not in r_key.text.lower().split("error-fixes")[0].split('role="alert"')[-1]
    assert 'href="/setup#gemini-key"' in r_key.text
    assert 'href="/setup/run/extract"' in r_key.text
    assert _open_sections(r_key.text)["gemini-key"] is True

    # Async JSON precheck also includes fixes array alongside error
    r_key_json = client.post("/setup/tasks/extract", headers=JSON_POST)
    assert r_key_json.status_code == 422
    payload = r_key_json.json()
    assert "No AI reader (Gemini) key is saved yet." in payload["error"]
    assert any(fix["href"] == "/setup#gemini-key" for fix in payload["fixes"])

    # 2. Unconfirmed agent settings -> FixAction to /#agent-data
    monkeypatch.setattr(
        setup_actions,
        "run_inventory_action",
        lambda *a, **kw: (_ for _ in ()).throw(
            GateRefused(
                "extract refused: on this machine the owner hasn't yet confirmed that Claude's model-training "
                "setting and Antigravity's Enable Telemetry are off."
            )
        ),
    )
    r_agent = client.post("/setup/run/inventory", headers=POST)
    assert r_agent.status_code == 403
    assert "AI privacy settings are not confirmed" in r_agent.text
    assert 'href="/#agent-data"' in r_agent.text

    # 3. No raw roots -> plain English, no command + FixAction to /#layout
    cfg = fx.ctx.load()
    cfg.raw_roots = {}
    fx.ctx.save(cfg)
    monkeypatch.undo()
    r_roots = client.post("/setup/run/inventory", headers=POST)
    assert r_roots.status_code == 422
    assert "No record folders are set up on this computer yet." in r_roots.text
    assert "ask the person who set this up" in r_roots.text and "uv run" not in r_roots.text
    assert 'href="/#layout"' in r_roots.text

    # 4. Missing backup key -> plain-English + FixAction to #backup
    r_bkey = client.post("/setup/run/backup", data={"backup_dest": ""}, headers=POST)
    assert r_bkey.status_code == 422
    assert "/setup/backup/key" in r_bkey.text
    assert 'href="/setup#backup"' in r_bkey.text
    assert _open_sections(r_bkey.text)["backup"] is True

    # 5. Unmapped CSV & unassigned profile helpers map directly to /sources and /inventory#assign
    plain_csv, fixes_csv = setup_fixes.explain_error(fx.ctx, cfg, "no matching source mapping")
    assert "column mapping" in plain_csv.lower()
    assert any(f.href == "/sources" for f in fixes_csv)

    plain_assign, fixes_assign = setup_fixes.explain_error(fx.ctx, cfg, "no profile yet; assign it on the page")
    assert "Inventory" in plain_assign
    assert any(f.href == "/inventory#assign" for f in fixes_assign)

    # 6. Unexpected 500 error keeps "newest error file", redacts details, and offers Back to Setup fix button
    monkeypatch.setattr(
        setup_actions,
        "run_rebuild_action",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom with secret")),
    )
    r_500 = client.post("/setup/run/rebuild", headers=POST)
    assert r_500.status_code == 500
    assert "newest error file" in r_500.text
    assert 'class="error-fixes"' in r_500.text
    assert 'href="/setup"' in r_500.text


def test_portable_bitlocker_error_renders_fix_link(portable_fx, bitlocker, fake_keyring):
    bitlocker(2)
    _, p_client = _make_client(portable_fx, mode="real")
    r_bl = p_client.post("/setup/run/inventory", headers=POST)
    assert r_bl.status_code == 403
    assert "BitLocker" in r_bl.text
    assert 'href="/#encryption"' in r_bl.text


def test_partial_import_and_extract_summaries_give_plain_next_steps_not_logs(fx, fake_keyring, monkeypatch):
    _, client = _make_client(fx, mode="real")

    monkeypatch.setattr(garmin, "run_import", lambda root: types.SimpleNamespace(imported=1, problems=["bad zip"]))
    monkeypatch.setattr(fhir, "run_import", lambda root, mid, zones=None: fhir.ImportReport(already=1, to_check={"pa": 1}, problems=["unmatched bundle"]))
    monkeypatch.setattr(phone, "run_import", lambda root, mid, cache_db=None: types.SimpleNamespace(imported=2, problems=["unmatched item"]))
    monkeypatch.setattr(phone, "write_choices", lambda root: None)

    r_imp = client.post("/setup/run/import", headers=POST)
    assert r_imp.status_code == 303
    after_imp = client.get("/setup")
    assert "check the log folder" not in after_imp.text.lower()
    assert "Phone queue" in after_imp.text
    assert "already in, so nothing was added" in after_imp.text and 'href="/briefs#allergies"' in after_imp.text
    assert "check Garmin owner under About each person" in after_imp.text
    assert 'href="/phone"' in after_imp.text
    assert 'href="/setup#profiles"' in after_imp.text

    def fake_run_extract(*_a, **_kw):
        rep = extract.ExtractReport(staged=1, lab_rows=3)
        rep.skip("0123456789abcdef", "no profile yet; assign it on the page")
        rep.skip("fedcba9876543210", "no matching source mapping")
        rep.to_read = 1  # the two others were left out before it began
        return rep

    monkeypatch.setattr(cli, "make_transcriber", lambda: object())
    monkeypatch.setattr(extract, "run_extract", fake_run_extract)
    r_ext = client.post("/setup/run/extract", data={"shown_pages": "0", "shown_files": "-"}, headers=POST)
    assert r_ext.status_code == 303
    after_ext = client.get("/setup")
    assert 'Extracted 1 file(s) (3 lab row(s)) <a href="/review">ready for your review</a>.' in after_ext.text
    assert "2 file(s) skipped." in after_ext.text
    assert "check the log folder" not in after_ext.text.lower()
    assert 'href="/inventory#assign"' in after_ext.text
    assert 'href="/sources"' in after_ext.text
    assert 'href="/review"' in after_ext.text


def test_an_extract_that_read_nothing_says_so(fx, fake_keyring, monkeypatch):
    _, client = _make_client(fx, mode="real")
    rep = extract.ExtractReport()
    rep.skip("0123456789abcdef", "no profile yet; assign it on the page")
    monkeypatch.setattr(cli, "make_transcriber", lambda: object())
    monkeypatch.setattr(extract, "run_extract", lambda *_a, **_kw: rep)
    r = client.post("/setup/run/extract", data={"shown_pages": "0", "shown_files": "-"}, headers=POST)
    assert r.status_code == 422 and "No papers were read. Some skipped files need a person assigned " in r.text
    assert re.search(r'href="/inventory#assign"[^>]*>Assign profiles on Inventory<', r.text)
    assert "ready for your review" not in r.text and "Extracted 0" not in r.text


def test_fixtures_mode_smoke_setup_help_and_extract(tmp_path):
    dfx = demo_fixtures(tmp_path)
    state = ServeState(ctx=dfx.ctx, port=PORT, mode="fixtures")
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)

    r_setup = client.get("/setup")
    assert r_setup.status_code == 200
    assert r_setup.headers["content-security-policy"] == SCRIPT_CSP
    _assert_only_enhance_script(r_setup.text)
    _assert_unique_ids_and_refs(r_setup.text)
    assert "Paste only here, never in chat." in r_setup.text
    assert "Folder name only" in r_setup.text

    r_ext = client.get("/setup/run/extract")
    assert r_ext.status_code == 200
    assert r_ext.headers["content-security-policy"] == SCRIPT_CSP
    _assert_only_enhance_script(r_ext.text)
    _assert_unique_ids_and_refs(r_ext.text)


def test_static_key_saved_confirmation_does_not_show_add_key_fix_button(fx, fake_keyring):
    assert setup_fixes.suggest_notice_fixes("AI reader key saved in your Windows password vault.") == []
    assert setup_fixes.suggest_notice_fixes("AI reader key saved for this demo session only. Your real Windows password vault was not touched.") == []

    _, client = _make_client(fx, mode="real")
    for msg_code in ("gemini_key_saved", "gemini_key_demo"):
        r = client.get(f"/setup?msg={msg_code}")
        assert r.status_code == 200
        assert "Add AI reader key" not in r.text
        assert 'class="error-fixes"' not in r.text
