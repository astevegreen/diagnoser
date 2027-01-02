"""Setup tasks that fail in the worker thread, and a task started on a machine with no config (audit COD-2).

The pre-start refusals have their own tests (test_live_progress_and_extract_controls.py); these cover what happens
after the thread has started: the failure reaches the status page as plain text with no path in it, and the
run lock is released so the next task can start.
"""

from __future__ import annotations

import time
import types

import pytest
from fastapi.testclient import TestClient

from diagnoser import inventory, keystore
from diagnoser.config import Context
from diagnoser.errors import GateRefused, UserError
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 54352
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
JSON_POST = {"Origin": ORIGIN, "Accept": "application/json"}
JSON_GET = {"Accept": "application/json"}


@pytest.fixture(autouse=True)
def fake_keyring(monkeypatch):
    store: dict[tuple[str, str], str] = {}
    kr = types.SimpleNamespace(
        get_password=lambda s, a: store.get((s, a)),
        set_password=lambda s, a, v: store.__setitem__((s, a), v),
        get_keyring=lambda: object(),
    )
    monkeypatch.setattr(keystore, "_keyring", lambda: kr)


def _client(ctx):
    state = ServeState(ctx=ctx, port=PORT, mode="real")
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return state, client


def _wait(client, task_id, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = client.get(f"/setup/tasks/{task_id}/status", headers=JSON_GET)
        assert r.status_code == 200
        body = r.json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError("task did not finish")


def _run_failing_scan(fx, monkeypatch, exc):
    state, client = _client(fx.ctx)

    def boom(cfg, **kw):
        raise exc

    monkeypatch.setattr(inventory, "scan", boom)
    r = client.post("/setup/tasks/inventory", headers=JSON_POST)
    assert r.status_code == 202
    body = _wait(client, r.json()["task_id"])
    # The lock is released in the worker's `finally`, which may run just after the status flips.
    deadline = time.monotonic() + 2
    while not state.run_lock.acquire(blocking=False):
        assert time.monotonic() < deadline, "run_lock leaked after a failed task"
        time.sleep(0.02)
    state.run_lock.release()
    return state, body


def test_worker_gate_refusal_fails_the_task_with_the_plain_message(fx, monkeypatch):
    # Guards: `except GateRefused` in setup_tasks.py's _worker.
    _, body = _run_failing_scan(fx, monkeypatch, GateRefused("BitLocker is off on this drive"))
    assert body["status"] == "failed"
    assert "BitLocker" in body["error"]


def test_worker_user_error_fails_the_task_and_redacts_paths(fx, monkeypatch):
    # Guards: `except UserError` in setup_tasks.py's _worker, and the redaction inside explain_error.
    raw = str(fx.cfg.raw_roots["pa1"])
    _, body = _run_failing_scan(fx, monkeypatch, UserError(f"could not read {raw} today"))
    assert body["status"] == "failed"
    assert "could not read" in body["error"]
    assert raw not in body["error"]


def test_worker_crash_fails_the_task_without_leaking_the_exception_and_logs_it(fx, monkeypatch):
    # Guards: the generic `except Exception` in setup_tasks.py's _worker (state.log + the fixed message).
    raw = str(fx.cfg.raw_roots["pa1"])
    state, body = _run_failing_scan(fx, monkeypatch, RuntimeError(f"disk exploded at {raw}"))
    assert body["status"] == "failed"
    assert "couldn't finish" in body["error"]
    assert "disk exploded" not in body["error"] and raw not in body["error"]
    logs = [p for p in state.ctx.logs_dir.iterdir() if p.is_file()]
    assert logs, "the traceback should be written to the log folder"
    assert any("RuntimeError: disk exploded" in p.read_text(encoding="utf-8") for p in logs), "the log should hold this crash"


def test_worker_crash_on_import_task_also_fails_cleanly(fx, monkeypatch):
    # Guards: the same handlers for a second action, so the branch isn't specific to the inventory call.
    from diagnoser import setup_actions

    state, client = _client(fx.ctx)

    def boom(*a, **kw):
        raise RuntimeError("synthetic importer crash")

    monkeypatch.setattr(setup_actions, "run_import_action", boom)
    r = client.post("/setup/tasks/import", headers=JSON_POST)
    assert r.status_code == 202
    body = _wait(client, r.json()["task_id"])
    assert body["status"] == "failed" and "couldn't finish" in body["error"]
    assert "synthetic importer crash" not in body["error"]


def _no_config_ctx(tmp_path):
    return Context(repo=tmp_path / "repo", app_data=tmp_path / "appdata", home=tmp_path / "home")


@pytest.mark.parametrize("action", ["inventory", "import", "extract", "refs", "backup"])
def test_no_config_json_gets_a_422_naming_whom_to_ask(tmp_path, action):
    # Guards: the `cfg is None or cfg.data_root is None` JSON branch of setup_start_task.
    state, client = _client(_no_config_ctx(tmp_path))
    r = client.post(f"/setup/tasks/{action}", headers=JSON_POST)
    assert r.status_code == 422
    assert r.json()["error"] == "This computer isn't set up yet. Ask the person who set this up to finish it."
    assert not state.tasks
    assert state.run_lock.acquire(blocking=False)
    state.run_lock.release()


def test_no_config_html_redirects_to_the_setup_notice(tmp_path):
    # Guards: the HTML redirect branch of the same check.
    state, client = _client(_no_config_ctx(tmp_path))
    r = client.post("/setup/tasks/inventory", headers=POST)
    assert r.status_code == 303
    assert r.headers["location"] == "/setup?msg=noconfig"
    assert not state.tasks
