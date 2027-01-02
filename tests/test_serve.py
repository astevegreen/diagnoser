"""The local page: cookie, one-time token, Host and Origin checks, reopen, nothing on disk (PLAN §4.5, §7)."""

import threading
import time
import urllib.request

import pytest
from fastapi.testclient import TestClient

from diagnoser.serve import launcher
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import COOKIE, ServeState

PORT = 54321
ORIGIN = f"http://127.0.0.1:{PORT}"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def page(fx):
    clock = Clock()
    opened = []
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real", opener=opened.append, clock=clock)
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    return state, client, clock, opened


def _login(state, client):
    r = client.get("/_auth", params={"t": state.new_token()})
    assert r.status_code == 302
    return r


def test_requests_without_the_cookie_are_refused(page):
    state, client, *_ = page
    assert client.get("/").status_code == 403
    assert client.get("/static/app.css").status_code == 403
    assert client.post("/settings/agent-data", headers={"Origin": ORIGIN}).status_code == 403


def test_token_works_once_and_sets_a_strict_httponly_cookie(page):
    state, client, *_ = page
    token = state.new_token()
    r = client.get("/_auth", params={"t": token})
    assert r.status_code == 302 and r.headers["location"] == "/"
    assert r.headers["referrer-policy"] == "no-referrer"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and COOKIE in cookie
    assert client.get("/").status_code == 200
    client.cookies.clear()
    assert client.get("/_auth", params={"t": token}).status_code == 403


def test_token_expires_after_a_minute(page):
    state, client, clock, _ = page
    token = state.new_token()
    clock.t += 61
    assert client.get("/_auth", params={"t": token}).status_code == 403
    assert client.get("/").status_code == 403


def test_wrong_host_is_refused(page):
    state, client, *_ = page
    _login(state, client)
    assert client.get("/", headers={"Host": "localhost:54321"}).status_code == 421
    assert client.get("/", headers={"Host": "127.0.0.1:1"}).status_code == 421
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 421


def test_writes_need_the_right_origin(page):
    state, client, *_ = page
    _login(state, client)
    form = {"claude_training_off": "on", "antigravity_telemetry_off": "on"}
    assert client.post("/settings/agent-data", data=form).status_code == 403  # no Origin
    assert client.post("/settings/agent-data", data=form, headers={"Origin": "null"}).status_code == 403
    assert client.post("/settings/agent-data", data=form, headers={"Origin": "http://evil.example"}).status_code == 403
    r = client.post("/settings/agent-data", data=form, headers={"Origin": ORIGIN})
    assert r.status_code == 303


def test_settings_gate_is_confirmed_and_revoked_on_the_page(page, fx):
    state, client, *_ = page
    _login(state, client)
    r = client.post("/settings/agent-data", data={"claude_training_off": "on"}, headers={"Origin": ORIGIN})
    assert r.headers["location"] == "/?msg=both"
    assert not fx.ctx.load().agent_settings.confirmed
    client.post("/settings/agent-data", data={"claude_training_off": "on", "antigravity_telemetry_off": "on"}, headers={"Origin": ORIGIN})
    assert fx.ctx.load().agent_settings.confirmed
    assert "Confirmed on" in client.get("/").text
    client.post("/settings/agent-data/revoke", headers={"Origin": ORIGIN})
    assert not fx.ctx.load().agent_settings.confirmed


def test_page_shows_status_and_strict_headers(page):
    state, client, *_ = page
    _login(state, client)
    r = client.get("/")
    assert r.status_code == 200
    assert "Agent data settings" in r.text and "Disk encryption" in r.text
    assert "pa" in r.text and "pb" in r.text
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp and "script" not in csp
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "same-origin"
    assert "<script" not in r.text


def test_reopen_needs_no_cookie_and_opens_a_fresh_token(page):
    state, client, _, opened = page
    assert client.post("/_reopen").status_code == 204
    assert client.post("/_reopen", headers={"Origin": "http://evil.example"}).status_code == 403
    for _ in range(500):  # up to 10 s: the window opens in a thread, and the machine may be busy
        if opened:
            break
        time.sleep(0.02)
    assert len(opened) == 1 and opened[0].startswith(f"{ORIGIN}/_auth?t=")
    token = opened[0].split("t=", 1)[1]
    assert client.get("/_auth", params={"t": token}).status_code == 302


def test_fixtures_mode_needs_no_token(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    client = TestClient(create_app(state), base_url=ORIGIN)
    r = client.get("/")
    assert r.status_code == 200 and "Synthetic fixtures" in r.text
    assert state.entry_url() == f"{ORIGIN}/"
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 421


# ---- the real server: second launch, lock file, nothing secret on disk ---------------------


def _all_bytes(*roots):
    for root in roots:
        for p in root.rglob("*"):
            if p.is_file():
                try:
                    yield p, p.read_bytes()
                except OSError:
                    pass


def test_second_launch_reopens_without_a_second_server(fx, monkeypatch):
    urls = []
    def factory(ctx, fixtures):
        return urls.append
    done = threading.Event()

    def first():
        try:
            launcher.serve(fx.ctx, fixtures=False, opener_factory=factory, say=lambda s: None)
        finally:
            done.set()

    t = threading.Thread(target=first, daemon=True)
    t.start()
    lock = launcher.lock_path(fx.ctx, fixtures=False)
    for _ in range(200):
        if lock.exists() and urls:
            break
        time.sleep(0.05)
    assert lock.exists() and len(urls) == 1
    info = launcher.read_lock(lock)
    assert set(info) == {"port", "pid", "mode"} and info["mode"] == "real"

    said = []
    assert launcher.serve(fx.ctx, fixtures=False, opener_factory=factory, say=said.append) == 0
    assert "already running" in said[0]
    for _ in range(100):
        if len(urls) == 2:
            break
        time.sleep(0.05)
    assert len(urls) == 2 and urls[0] != urls[1]

    # Log in through the real server, then check no token or session id reached the disk.
    token = urls[1].split("t=", 1)[1]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    resp = opener.open(urls[1])
    cookie = resp.headers["set-cookie"].split(";")[0].split("=", 1)[1]
    secrets_ = [token.encode(), cookie.encode(), urls[0].split("t=", 1)[1].encode()]
    for path, data in _all_bytes(fx.base):
        for s in secrets_:
            assert s not in data, path.name

    req = urllib.request.Request(f"http://127.0.0.1:{info['port']}/_quit", data=b"", method="POST",
                                 headers={"Origin": f"http://127.0.0.1:{info['port']}", "Cookie": f"{COOKIE}={cookie}"})
    assert opener.open(req).status == 200
    assert done.wait(10)
    assert not lock.exists()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

    def http_error_302(self, req, fp, code, msg, headers):
        return fp


def test_stale_lock_is_removed(fx):
    lock = launcher.lock_path(fx.ctx, fixtures=False)
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text('{"port": 1, "pid": 999999999, "mode": "real"}', encoding="utf-8")
    assert launcher.try_reopen(lock) is False
    assert not lock.exists()


def test_idle_timeout(fx):
    clock = Clock()
    state = ServeState(ctx=fx.ctx, port=PORT, clock=clock, idle_seconds=240 * 60)
    assert not state.idle()
    clock.t += 240 * 60 + 1
    assert state.idle()
