"""Tests for one-click Setup pipeline actions, extract preview/confirm, locks, gates, and redaction."""

from __future__ import annotations

import json
import types

import pytest
from conftest import pressed
from fastapi.testclient import TestClient

from diagnoser import cli, extract, fixtures, inventory, keystore, setup_checklist, setup_page, sources
from diagnoser.errors import UserError
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 54323
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
FAKE_SECRET_KEY = "AIzaLEAKEDsecretKEY0123456789xyz"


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


def test_setup_page_shows_action_buttons_instead_of_copy_paste_commands(fx, fake_keyring):
    _, client = _make_client(fx)
    r = client.get("/setup")
    assert r.status_code == 200
    assert 'action="/setup/run/inventory"' in r.text
    assert 'href="/setup/run/extract"' in r.text
    assert 'action="/setup/run/import"' in r.text
    assert 'action="/setup/run/rebuild"' in r.text
    assert "uv run diagnoser inventory" not in r.text
    assert "uv run diagnoser extract" not in r.text
    assert "uv run diagnoser import" not in r.text
    assert "uv run diagnoser rebuild" not in r.text


def test_run_inventory_button_scans_and_shows_counts_summary(fx, fake_keyring):
    # Start with an empty inventory
    (fx.data_root / "private" / "inventory.json").write_text(
        json.dumps({"version": 2, "documents": {}}),
        encoding="utf-8",
    )
    _, client = _make_client(fx)
    r = client.post("/setup/run/inventory", headers=POST)
    assert r.status_code == 303
    assert r.headers["location"] == "/setup"

    after = client.get("/setup")
    assert after.status_code == 200
    assert "Scanned " in after.text
    assert "file(s)" in after.text
    # Second GET pops the one-time banner
    assert "Scanned " not in client.get("/setup").text.split('<section id="checklist"')[0]


def test_run_import_button_imports_and_shows_counts(fx, fake_keyring):
    # Drop the synthetic Garmin export zip into inbox/
    dst = fx.data_root / "inbox" / "garmin_export.zip"
    fixtures.garmin_export(dst)

    _, client = _make_client(fx)
    r = client.post("/setup/run/import", headers=POST)
    assert r.status_code == 303
    assert r.headers["location"] == "/setup"

    after = client.get("/setup")
    assert after.status_code == 200
    assert "Import complete: 1 Garmin export(s)" in after.text
    assert "FHIR bundle(s)" in after.text
    assert "phone check-in(s)" in after.text


def test_run_rebuild_button_builds_database_and_shows_counts(fx, fake_keyring):
    if fx.ctx.cache_db.exists():
        fx.ctx.cache_db.unlink()

    _, client = _make_client(fx)
    r = client.post("/setup/run/rebuild", headers=POST)
    assert r.status_code == 303
    assert r.headers["location"] == "/setup"
    assert fx.ctx.cache_db.exists()

    after = client.get("/setup")
    assert after.status_code == 200
    assert "Database updated:" in after.text
    assert "profile(s)" in after.text
    assert "document(s)" in after.text


def test_extract_two_step_preview_and_confirm(fx, fake_keyring, monkeypatch):
    root = fx.data_root
    cfg = fx.ctx.load()

    # Add a synthetic markdown note, a mapped CSV, and an unmapped CSV in pa1
    pa1 = cfg.raw_roots["pa1"]
    (pa1 / "visit_summary.md").write_text("# Visit note\nTSH 2.1 mIU/L\n", encoding="utf-8")
    (pa1 / "mapped_labs.csv").write_text("Test,Value,Unit,Date\nTSH,2.1,mIU/L,2026-01-10\n", encoding="utf-8")
    (pa1 / "unmapped_labs.csv").write_text("ColA,ColB\nfoo,bar\n", encoding="utf-8")

    # Add a confirmed source mapping for mapped_labs.csv
    mp = sources.mapping_path(root, "pa", "synth-labs")
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_text(
        'source = "synth-labs"\n\n'
        "[tables.main]\n"
        'layout = "labs"\n'
        'test = "Test"\n'
        'value = "Value"\n'
        'unit = "Unit"\n'
        'collected_at = "Date"\n'
        'date_format = "%Y-%m-%d"\n',
        encoding="utf-8",
    )

    # Clear verified/staging so we have fresh unextracted files, then scan
    for folder in ("verified", "staging"):
        target = root / folder
        if target.is_dir():
            for p in target.rglob("*"):
                if p.is_file():
                    p.unlink()
    rep = inventory.scan(cfg)
    inventory.write(cfg, rep.inventory)

    # Step 1: GET /setup/run/extract shows preview counts without running extract
    _, client = _make_client(fx)
    for module in (setup_page, setup_checklist):  # without one no read button is offered (test_key_first.py)
        monkeypatch.setattr(module, "_has_gemini_key", lambda _state: (True, None))
    preview_resp = client.get("/setup/run/extract")
    assert preview_resp.status_code == 200
    assert "ready to read" in preview_resp.text
    assert "Gemini AI reader" in preview_resp.text
    assert "Yes, read these papers" in preview_resp.text
    assert "without a column mapping yet" in preview_resp.text

    preview = setup_page.preview_extract(cfg)
    assert preview.ready_pdf >= 1
    assert preview.ready_text >= 1
    assert preview.ready_csv == 1
    assert preview.unmapped_csv == 1

    # Step 2: POST /setup/run/extract runs extract with monkeypatched transcriber and redirects with counts
    called = []

    def fake_run_extract(c, transcriber, doc_ids=None, on_error=None, engine=None, promised=None):
        called.append(True)
        r_out = extract.ExtractReport(staged=2, lab_rows=5)
        r_out.skip("0123456789abcdef", "unmapped")
        return r_out

    monkeypatch.setattr(cli, "make_transcriber", lambda: object())
    monkeypatch.setattr(extract, "run_extract", fake_run_extract)

    r = client.post("/setup/run/extract", data=pressed(client), headers=POST)
    assert r.status_code == 303
    assert r.headers["location"] == "/setup"
    assert called == [True]

    after = client.get("/setup")
    assert 'Extracted 2 file(s) (5 lab row(s)) <a href="/review">ready for your review</a>.' in after.text
    assert "1 file(s) skipped." in after.text


def test_concurrent_run_lock_refuses_double_click(fx, fake_keyring):
    state, client = _make_client(fx)
    assert state.run_lock.acquire(blocking=False)
    try:
        for path in ("/setup/run/inventory", "/setup/run/import", "/setup/run/rebuild", "/setup/run/extract"):
            r = client.post(path, headers=POST)
            assert r.status_code == 409
            assert "already running" in r.text.lower()
    finally:
        state.run_lock.release()


def test_portable_bitlocker_off_refuses_all_setup_actions(portable_fx, bitlocker, fake_keyring):
    bitlocker(2)  # BitLocker off on portable machine
    _, client = _make_client(portable_fx)
    for path in ("/setup/run/inventory", "/setup/run/import", "/setup/run/rebuild", "/setup/run/extract"):
        r = client.post(path, headers=POST)
        assert r.status_code == 403
        assert "BitLocker" in r.text


def test_origin_refusal_on_all_setup_run_routes(fx, fake_keyring):
    _, client = _make_client(fx)
    for path in ("/setup/run/inventory", "/setup/run/import", "/setup/run/rebuild", "/setup/run/extract"):
        assert client.post(path).status_code == 403
        assert client.post(path, headers={"Origin": "null"}).status_code == 403
        assert client.post(path, headers={"Origin": "http://evil.example"}).status_code == 403


def test_errors_are_redacted_and_never_expose_paths_names_or_keys(fx, fake_keyring, monkeypatch):
    import re

    _, client = _make_client(fx)
    secret_path = str(fx.data_root / "private" / "secret_file.pdf")

    def _alert_text(html: str) -> str:
        m = re.search(r'<p class="banner fail" role="alert">(.*?)</p>', html, re.S)
        assert m is not None
        return m.group(1)

    # 1. UserError containing a path, a planted name, and an API key is redacted in the error banner
    def raise_user_error(*args, **kwargs):
        raise UserError(f"Failed reading {secret_path} for {fixtures.OWNER} with key {FAKE_SECRET_KEY}")

    monkeypatch.setattr(setup_page, "run_inventory_action", raise_user_error)
    r_user = client.post("/setup/run/inventory", headers=POST)
    assert r_user.status_code == 422
    alert = _alert_text(r_user.text)
    assert secret_path not in r_user.text
    assert FAKE_SECRET_KEY not in r_user.text
    assert fixtures.OWNER not in alert
    assert "[redacted]" in alert
    assert "[redacted-key]" in alert

    # 2. Unexpected Exception logs full traceback to logs_dir and shows only a fixed safe message in HTML
    def raise_boom(*args, **kwargs):
        raise RuntimeError(f"Crash at {secret_path} for {fixtures.OWNER} key={FAKE_SECRET_KEY}")

    monkeypatch.setattr(setup_page, "run_rebuild_action", raise_boom)
    r_err = client.post("/setup/run/rebuild", headers=POST)
    assert r_err.status_code == 500
    alert_err = _alert_text(r_err.text)
    assert secret_path not in r_err.text
    assert FAKE_SECRET_KEY not in r_err.text
    assert fixtures.OWNER not in alert_err
    assert "newest error file" in alert_err
    assert list(fx.ctx.logs_dir.glob("error-*.log"))


def test_extract_in_fixtures_mode_refuses_live_gemini_and_keyring(fx, monkeypatch):
    def explode(*args, **kwargs):
        raise AssertionError("fixtures mode must never construct GeminiTranscriber or touch keyring")

    monkeypatch.setattr(cli, "make_transcriber", explode)
    kr = types.SimpleNamespace(get_password=explode, set_password=explode, get_keyring=explode)
    monkeypatch.setattr(keystore, "_keyring", lambda: kr)

    _, client = _make_client(fx, mode="fixtures")
    r = client.post("/setup/run/extract", headers=POST)
    assert r.status_code == 422
    assert "Demo mode never calls the live Gemini API" in r.text
