"""Tests for Phase 2 PR 4: live progress tasks, cancellation, backup route, and extract batch/type controls."""

from __future__ import annotations

import json
import re
import threading
import time
import types
from html import unescape
from pathlib import Path

import pytest
from conftest import pressed
from fastapi.testclient import TestClient

from diagnoser import backup, cli, extract, inventory, keystore, setup_actions, sources
from diagnoser.fixtures import demo_fixtures
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import _enhance_integrity, CSP, SCRIPT_CSP, ServeState
from diagnoser.serve.tasks import TASK_ID_RE, TaskCancelled

PORT = 54351
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
JSON_POST = {"Origin": ORIGIN, "Accept": "application/json"}
JSON_GET = {"Accept": "application/json"}
REPO = Path(__file__).resolve().parents[1]
ENHANCE_JS = REPO / "src" / "diagnoser" / "serve" / "static" / "enhance.js"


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


def _wait_for_task(client: TestClient, task_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        r = client.get(f"/setup/tasks/{task_id}/status", headers=JSON_GET)
        assert r.status_code == 200
        last = r.json()
        if last["status"] != "running":
            return last
        time.sleep(0.02)
    raise AssertionError(f"Task {task_id} did not finish within {timeout}s; last={last}")


def _add_ready_notes_and_csv(fx, *, notes: int = 5):
    root = fx.data_root
    cfg = fx.ctx.load()
    pa1 = cfg.raw_roots["pa1"]
    for i in range(notes):
        (pa1 / f"synth_note_{i}.md").write_text(
            f"# Synth note {i}\nTSH {2.0 + i * 0.1:.1f} mIU/L\n",
            encoding="utf-8",
        )
    (pa1 / "mapped_panel.csv").write_text(
        "Test,Value,Unit,Date\nTSH,2.1,mIU/L,2026-01-10\n",
        encoding="utf-8",
    )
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
    for folder in ("verified", "staging"):
        target = root / folder
        if target.is_dir():
            for p in target.rglob("*"):
                if p.is_file():
                    p.unlink()
    rep = inventory.scan(cfg)
    inventory.write(cfg, rep.inventory)
    return cfg


# ---- 1. Async Task Runner, run_lock, Progress & Idle Refresh --------------------------


def test_async_task_inventory_reports_progress_holds_run_lock_and_touches_clock(fx, fake_keyring, monkeypatch):
    now = [100.0]
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real", clock=lambda: now[0])
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302

    entered = threading.Event()
    release = threading.Event()
    real_scan = inventory.scan

    def slow_scan(cfg, *, on_progress=None, cancel=None, **kw):
        if on_progress is not None:
            on_progress(0, 4)
            on_progress(2, 4)
        entered.set()
        assert release.wait(timeout=5.0)
        return real_scan(cfg, on_progress=on_progress, cancel=cancel, **kw)

    monkeypatch.setattr(inventory, "scan", slow_scan)

    now[0] = 200.0
    r = client.post("/setup/tasks/inventory", headers=JSON_POST)
    assert r.status_code == 202
    payload = r.json()
    tid = payload["task_id"]
    assert TASK_ID_RE.fullmatch(tid)
    assert payload["status_url"] == f"/setup/tasks/{tid}/status"
    assert payload["cancel_url"] == f"/setup/tasks/{tid}/cancel"

    assert entered.wait(timeout=5.0)
    # Concurrent task or sync run is refused with 409 while task holds run_lock
    r_busy_async = client.post("/setup/tasks/import", headers=JSON_POST)
    assert r_busy_async.status_code == 409
    assert "already running" in r_busy_async.json()["error"].lower()
    r_busy_sync = client.post("/setup/run/inventory", headers=POST)
    assert r_busy_sync.status_code == 409

    # Poll shows X of Y files done and refreshes state.last_activity
    now[0] = 350.0
    st = client.get(payload["status_url"], headers=JSON_GET).json()
    assert st["status"] == "running"
    assert st["done"] == 2 and st["total"] == 4 and st["unit"] == "file"
    assert st["progress_text"] == "2 of 4 files done"
    assert state.last_activity == 350.0

    release.set()
    done_st = _wait_for_task(client, tid)
    assert done_st["status"] == "completed"
    assert "Scanned " in done_st["message"]

    # run_lock is released on completion
    assert state.run_lock.acquire(blocking=False)
    state.run_lock.release()


def test_async_task_precondition_failure_releases_run_lock(portable_fx, bitlocker, fake_keyring):
    bitlocker(2)  # BitLocker off on portable machine -> GateRefused (403)
    state, client = _make_client(portable_fx, mode="real")
    for action in ("inventory", "import", "extract", "backup"):
        r = client.post(f"/setup/tasks/{action}", headers=JSON_POST)
        assert r.status_code == 403, action
        assert "BitLocker" in r.json()["error"]
        assert state.run_lock.acquire(blocking=False), f"run_lock leaked on 403 for {action}"
        state.run_lock.release()

    # Precondition 422 also releases run_lock
    bitlocker(1)
    r_bad_extract = client.post("/setup/tasks/extract", data={"batch_limit": "not_a_number"}, headers=JSON_POST)
    assert r_bad_extract.status_code == 422
    assert state.run_lock.acquire(blocking=False)
    state.run_lock.release()

    r_bad_backup = client.post("/setup/tasks/backup", data={"backup_dest": ""}, headers=JSON_POST)
    assert r_bad_backup.status_code == 422
    assert state.run_lock.acquire(blocking=False)
    state.run_lock.release()


# ---- 2. Clean Cancellation Across Inventory, Extract, Import & Backup ------------------


def test_cancel_inventory_task_leaves_inventory_json_untouched(fx, fake_keyring, monkeypatch):
    inv_path = fx.data_root / "private" / "inventory.json"
    sentinel = json.dumps({"version": 2, "documents": {"deadbeef00000001": {"root": "pa1", "path": "sentinel.pdf", "sha256": "a" * 64}}})
    inv_path.write_text(sentinel, encoding="utf-8")

    state, client = _make_client(fx, mode="real")
    entered = threading.Event()
    proceed = threading.Event()
    real_sha = inventory.sha256_file

    def slow_sha(p):
        entered.set()
        proceed.wait(timeout=5.0)
        return real_sha(p)

    monkeypatch.setattr(inventory, "sha256_file", slow_sha)

    r = client.post("/setup/tasks/inventory", headers=JSON_POST)
    assert r.status_code == 202
    tid = r.json()["task_id"]
    assert entered.wait(timeout=5.0)

    r_cancel = client.post(f"/setup/tasks/{tid}/cancel", headers=JSON_POST)
    assert r_cancel.status_code == 200 and r_cancel.json()["ok"] is True
    proceed.set()

    final = _wait_for_task(client, tid)
    assert final["status"] == "cancelled"
    assert inv_path.read_text(encoding="utf-8") == sentinel
    assert state.run_lock.acquire(blocking=False)
    state.run_lock.release()


def test_cancel_extract_preserves_already_staged_files_and_marks_cancelled(fx, fake_keyring):
    cfg = _add_ready_notes_and_csv(fx, notes=4)
    ev = threading.Event()
    seen_progress: list[tuple[int, int, int]] = []

    def on_prog(done: int, total: int, read: int):
        seen_progress.append((done, total, read))
        if done >= 2:
            ev.set()

    rep = extract.run_extract(
        cfg,
        None,
        text_as_note=True,
        file_types={"text"},
        on_progress=on_prog,
        cancel=ev,
    )
    assert rep.cancelled is True
    assert rep.staged == 2
    assert seen_progress == [(0, 5, 0), (1, 5, 1), (2, 5, 2)]  # four notes and the fixtures' Word file
    staged_files = list((fx.data_root / "staging" / "pa").glob("*.json"))
    assert len(staged_files) == 2

    # Also test async task cancel path via HTTP
    state, client = _make_client(fx, mode="real")
    ev_entered = threading.Event()
    ev_resume = threading.Event()
    real_note = extract.extract_text_as_note

    def slow_note(*args, **kwargs):
        ev_entered.set()
        ev_resume.wait(timeout=5.0)
        return real_note(*args, **kwargs)

    # Restore slow_note on extract module via monkeypatch-style try/finally
    extract.extract_text_as_note = slow_note
    try:
        r = client.post(
            "/setup/tasks/extract",
            data=pressed(client, file_type="text", text_as_note="1"),
            headers=JSON_POST,
        )
        assert r.status_code == 202
        tid = r.json()["task_id"]
        assert ev_entered.wait(timeout=5.0)
        assert client.post(f"/setup/tasks/{tid}/cancel", headers=JSON_POST).status_code == 200
        ev_resume.set()
        final = _wait_for_task(client, tid)
        assert final["status"] == "cancelled"
        assert "1 file(s)" in final["message"]
    finally:
        extract.extract_text_as_note = real_note
    assert state.run_lock.acquire(blocking=False)
    state.run_lock.release()


def test_import_action_reports_five_steps_and_cancels_between_importers(fx):
    state, _ = _make_client(fx, mode="real")
    steps: list[tuple[int, int]] = []
    cancel = threading.Event()

    def on_prog(done: int, total: int):
        steps.append((done, total))
        if done == 2:
            cancel.set()

    with pytest.raises(TaskCancelled, match="2 of 5"):
        setup_actions.run_import_action(state, fx.ctx.load(), on_progress=on_prog, cancel=cancel)
    assert steps == [(0, 5), (1, 5), (2, 5)]

    # Full run completes 0..4
    steps_full: list[tuple[int, int]] = []
    msg = setup_actions.run_import_action(
        state,
        fx.ctx.load(),
        on_progress=lambda d, t: steps_full.append((d, t)),
    )
    assert "Import complete:" in msg
    assert steps_full == [(0, 5), (1, 5), (2, 5), (3, 5), (4, 5), (5, 5)]


def test_cancel_backup_leaves_no_partial_archive_or_tmp_file(fx, tmp_path, fake_keyring, monkeypatch):
    import pyrage

    ident = pyrage.x25519.Identity.generate()
    cfg = fx.ctx.load()
    cfg.backup_recipients = [str(ident.to_public())]
    fx.ctx.save(cfg)

    dest = tmp_path / "external_usb"
    dest.mkdir()

    # Cancel mid-write_tar via on_progress
    progress_calls: list[tuple[int, int]] = []
    ev = threading.Event()

    def on_prog(done: int, total: int):
        progress_calls.append((done, total))
        if done >= 1:
            ev.set()

    with pytest.raises(TaskCancelled):
        backup.run_backup(fx.ctx, cfg, dest, on_progress=on_prog, cancel=ev)
    assert progress_calls[0][0] == 0 and progress_calls[-1][0] >= 1
    assert list(dest.iterdir()) == []

    # Cancel via async /setup/tasks/backup route
    state, client = _make_client(fx, mode="real")
    entered = threading.Event()
    resume = threading.Event()
    real_write_tar = backup.write_tar

    def slow_write_tar(out, members, machine_id, *, on_progress=None, cancel=None):
        def _prog(d, t):
            if on_progress is not None:
                on_progress(d, t)
            if d == 1:
                entered.set()
                resume.wait(timeout=5.0)

        return real_write_tar(out, members, machine_id, on_progress=_prog, cancel=cancel)

    monkeypatch.setattr(backup, "write_tar", slow_write_tar)
    r = client.post("/setup/tasks/backup", data={"backup_dest": str(dest)}, headers=JSON_POST)
    assert r.status_code == 202
    tid = r.json()["task_id"]
    assert entered.wait(timeout=5.0)
    assert client.post(f"/setup/tasks/{tid}/cancel", headers=JSON_POST).status_code == 200
    resume.set()

    final = _wait_for_task(client, tid)
    assert final["status"] == "cancelled"
    assert list(dest.iterdir()) == []
    assert state.run_lock.acquire(blocking=False)
    state.run_lock.release()


# ---- 3. Zero-JS Fallback, Status HTML Page, CSP & Security -----------------------------


def test_zero_js_task_lifecycle_and_html_status_page(fx, fake_keyring, monkeypatch):
    state, client = _make_client(fx, mode="real")
    entered = threading.Event()
    resume = threading.Event()
    real_scan = inventory.scan

    def slow_scan(cfg, *, on_progress=None, cancel=None, **kw):
        if on_progress is not None:
            on_progress(1, 3)
        entered.set()
        resume.wait(timeout=5.0)
        return real_scan(cfg, on_progress=on_progress, cancel=cancel, **kw)

    monkeypatch.setattr(inventory, "scan", slow_scan)

    # POST without Accept: application/json -> 303 redirect to HTML task status page
    r_start = client.post("/setup/tasks/inventory", headers=POST)
    assert r_start.status_code == 303
    loc = r_start.headers["location"]
    assert re.fullmatch(r"/setup/tasks/[0-9a-f]{16}", loc)
    tid = loc.rsplit("/", 1)[-1]

    assert entered.wait(timeout=5.0)
    r_page = client.get(loc)
    assert r_page.status_code == 200
    assert r_page.headers["content-security-policy"] == SCRIPT_CSP
    assert f'src="/static/enhance.js" integrity="{_enhance_integrity()}" defer' in r_page.text
    assert '<noscript><meta http-equiv="refresh" content="2"></noscript>' in r_page.text
    assert "1 of 3 files done" in r_page.text
    assert "<progress" in r_page.text
    assert f'action="/setup/tasks/{tid}/cancel"' in r_page.text
    _assert_unique_ids_and_refs(r_page.text)

    # Zero-JS cancel redirects back to status page
    r_cancel = client.post(f"/setup/tasks/{tid}/cancel", headers=POST)
    assert r_cancel.status_code == 303
    assert r_cancel.headers["location"] == loc
    resume.set()

    final = _wait_for_task(client, tid)
    assert final["status"] == "cancelled"
    r_after = client.get(loc)
    assert r_after.status_code == 200
    assert 'http-equiv="refresh"' not in r_after.text

    # Unknown task returns 404 with strict CSP on HTML
    r_404_html = client.get("/setup/tasks/0000000000000000")
    assert r_404_html.status_code == 404
    assert r_404_html.headers["content-security-policy"] == CSP
    assert client.get("/setup/tasks/0000000000000000/status", headers=JSON_GET).status_code == 404
    assert client.post("/setup/tasks/0000000000000000/cancel", headers=POST).status_code == 404


def test_task_and_backup_routes_enforce_host_origin_auth_and_redaction(fx, tmp_path, fake_keyring):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    unauth = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)

    # Unauthenticated requests fail with 403 and strict CSP
    for path in ("/setup/tasks/inventory", "/setup/run/backup", "/setup/tasks/0000000000000000/cancel"):
        r = unauth.post(path, headers=POST)
        assert r.status_code == 403 and r.headers["content-security-policy"] == CSP
    assert unauth.get("/setup/tasks/0000000000000000").status_code == 403
    assert unauth.get("/setup/tasks/0000000000000000/status").status_code == 403

    # Authenticated client checks Origin and Host
    assert unauth.get("/_auth", params={"t": state.new_token()}).status_code == 302
    for path in ("/setup/tasks/inventory", "/setup/run/backup", "/setup/tasks/0000000000000000/cancel"):
        assert unauth.post(path).status_code == 403
        assert unauth.post(path, headers={"Origin": "http://evil.example"}).status_code == 403
        assert unauth.post(path, headers={"Host": "evil.example", "Origin": ORIGIN}).status_code == 421

    # backup_dest is redacted in errors on /setup/run/backup and /setup/tasks/backup; what was typed stays only in its own box
    secret_dest = str(tmp_path / "missing_secret_drive_folder")
    r_sync_err = unauth.post("/setup/run/backup", data={"backup_dest": secret_dest}, headers=POST)
    assert r_sync_err.status_code == 422
    assert secret_dest not in re.sub(r'<input[^>]*id="backup-dest"[^>]*>', "", r_sync_err.text)

    r_async_err = unauth.post("/setup/tasks/backup", data={"backup_dest": secret_dest}, headers=JSON_POST)
    assert r_async_err.status_code == 422
    assert secret_dest not in r_async_err.json()["error"]

    # _SETUP_POST_ONLY canonicalization on profile switch
    for post_path in ("/setup/run/backup", "/setup/tasks/inventory", "/setup/tasks/extract", "/setup/tasks/import", "/setup/tasks/backup",
                      "/setup/tasks/reading-test", "/setup/auto-read/allow"):
        r_sw = unauth.post("/profile/switch", data={"profile": "pb", "next": post_path}, headers=POST)
        assert r_sw.status_code == 303 and r_sw.headers["location"] == "/setup", post_path


# ---- 4. Extract File-Type Filter & Batch Limit -----------------------------------------


def test_extract_batch_limit_and_file_type_filter_without_gemini_key(fx, fake_keyring, monkeypatch):
    _add_ready_notes_and_csv(fx, notes=5)
    monkeypatch.setattr(cli, "make_transcriber", lambda: (_ for _ in ()).throw(AssertionError("should not require Gemini")))

    _, client = _make_client(fx, mode="real")

    # GET /setup/run/extract renders both selectors and SRI enhance.js
    # A PDF waits and there is no key: no read form, but a link to each kind that needs none
    first = client.get("/setup/run/extract").text
    links = [unescape(h) for h in re.findall(r'href="(/setup/run/extract\?[^"]*)"', first)]
    assert "Text, Word &amp; web pages only" not in first and any("file_type=csv" in h for h in links) and any("file_type=text" in h for h in links)
    r_preview = client.get(next(h for h in links if "file_type=text" in h))
    assert r_preview.status_code == 200
    assert r_preview.headers["content-security-policy"] == SCRIPT_CSP
    assert f'src="/static/enhance.js" integrity="{_enhance_integrity()}"' in r_preview.text
    # Without a key, neither the PDFs nor everything at once is offered while a PDF waits
    assert "All ready files" not in r_preview.text and "PDFs &amp; scanned images only" not in r_preview.text
    for label in (
        "Text, Word &amp; web pages only",
        "Mapped spreadsheets only",
        "All matching files",
        "3 files (test batch)",
        "5 files (test batch)",
        "10 files",
    ):
        assert label in r_preview.text
    _assert_unique_ids_and_refs(r_preview.text)

    # Extract only 3 Markdown/text notes locally even though PDFs are waiting and no Gemini key exists
    r_text = client.post(
        "/setup/run/extract",
        data=pressed(client, file_type="text", batch_limit="3", text_as_note="1"),
        headers=POST,
    )
    assert r_text.status_code == 303 and r_text.headers["location"] == "/setup"
    banner = client.get("/setup").text
    assert "Extracted 3 file(s)" in banner

    staged_files = list((fx.data_root / "staging" / "pa").glob("*.json"))
    assert len(staged_files) == 3
    for sf in staged_files:
        doc = json.loads(sf.read_text(encoding="utf-8"))
        assert doc["record"]["source_kind"] == "text"

    # Extract mapped CSV locally without Gemini key even though PDFs are still waiting
    r_csv = client.post("/setup/run/extract", data=pressed(client, file_type="csv"), headers=POST)
    assert r_csv.status_code == 303
    assert "Extracted 1 file(s)" in client.get("/setup").text

    # Invalid batch limit returns 422 with SCRIPT_CSP on /setup/run/extract
    r_bad = client.post("/setup/run/extract", data={"batch_limit": "0"}, headers=POST)
    assert r_bad.status_code == 422
    assert r_bad.headers["content-security-policy"] == SCRIPT_CSP


def test_backup_sync_route_and_fixtures_mode_smoke(fx, tmp_path, fake_keyring):
    # Real mode sync backup
    import pyrage

    ident = pyrage.x25519.Identity.generate()
    cfg = fx.ctx.load()
    cfg.backup_recipients = [str(ident.to_public())]
    fx.ctx.save(cfg)

    ext_dest = tmp_path / "usb_drive"
    ext_dest.mkdir()
    _, real_c = _make_client(fx, mode="real")
    r_bk = real_c.post("/setup/run/backup", data={"backup_dest": str(ext_dest)}, headers=POST)
    assert r_bk.status_code == 303
    assert len(list(ext_dest.glob("*.tar.age"))) == 1
    setup_html = real_c.get("/setup").text
    assert "Last backed up on" in setup_html
    assert str(ext_dest) not in setup_html

    # --fixtures mode smoke check
    fx_tree = demo_fixtures(tmp_path / "fx_tree")
    pa1 = fx_tree.cfg.raw_roots["pa1"]
    for i in range(4):
        (pa1 / f"fx_note_{i}.md").write_text(f"# Note {i}\nResting HR 60 bpm\n", encoding="utf-8")
    rep = inventory.scan(fx_tree.cfg)
    inventory.write(fx_tree.cfg, rep.inventory)

    state_fx = ServeState(ctx=fx_tree.ctx, port=PORT, mode="fixtures")
    c_fx = TestClient(create_app(state_fx), base_url=ORIGIN, follow_redirects=False)

    # Backup refused in --fixtures mode (422)
    r_fx_bk = c_fx.post("/setup/run/backup", data={"backup_dest": str(ext_dest)}, headers=POST)
    assert r_fx_bk.status_code == 422 and "Demo mode" in r_fx_bk.text

    # Async inventory task works in --fixtures mode
    r_inv = c_fx.post("/setup/tasks/inventory", headers=JSON_POST)
    assert r_inv.status_code == 202
    inv_done = _wait_for_task(c_fx, r_inv.json()["task_id"])
    assert inv_done["status"] == "completed"

    # Extract text batch works in --fixtures mode with text_as_note=1
    r_ext = c_fx.post(
        "/setup/run/extract",
        data=pressed(c_fx, file_type="text", batch_limit="3", text_as_note="1"),
        headers=POST,
    )
    assert r_ext.status_code == 303
    assert "Extracted 3 file(s)" in c_fx.get("/setup").text

    # Verify enhance.js safety rules
    js_text = ENHANCE_JS.read_text(encoding="utf-8")
    assert '"use strict"' in js_text
    assert "addEventListener" in js_text
    for forbidden in ("innerHTML", "eval(", "Function(", "document.write"):
        assert forbidden not in js_text


def test_the_live_progress_script_may_call_this_page_and_nothing_else():
    # enhance.js starts and polls tasks with fetch(); under default-src 'none' a browser blocks that without connect-src.
    parts = [p.split() for p in SCRIPT_CSP.split(";")]
    assert ["default-src", "'none'"] in parts and ["connect-src", "'self'"] in parts
