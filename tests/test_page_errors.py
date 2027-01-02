"""A page that fails shows a fixed text with every security header, and prints nothing (PLAN §4.5)."""

import threading
import time
import urllib.error
import urllib.request

import pytest
from fastapi.testclient import TestClient

from diagnoser import inventory
from diagnoser.fixtures import stage_review_demo
from diagnoser.serve import home_page
from diagnoser.serve import launcher
from diagnoser.serve import page_base
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, ServeState

PORT = 54322
ORIGIN = f"http://127.0.0.1:{PORT}"
PLANTED = "Z:/Planted Folder/planted-name.pdf"
HEADERS = {
    "content-security-policy": CSP,
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
    "cache-control": "no-store",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
}


def _fail(*args, **kwargs):
    raise PermissionError(13, "locked by planted-name", PLANTED)


def _client(fx, **kw):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures", **kw)
    return state, TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)


def _logs(fx):
    return [p.read_text(encoding="utf-8") for p in fx.ctx.logs_dir.glob("error-*.log")]


def _silent(capfd):
    out, err = capfd.readouterr()
    return out == "" and err == ""


def _has_all(headers):
    return {k: headers.get(k) for k in HEADERS} == HEADERS


def test_a_failing_page_gives_a_fixed_text_the_headers_and_a_log(fx, monkeypatch, capfd):
    monkeypatch.setattr(home_page, "page_model", _fail)
    _, client = _client(fx)
    r = client.get("/")
    assert r.status_code == 500 and _has_all(r.headers)
    assert "planted" not in r.text.lower() and "PermissionError" not in r.text
    assert _silent(capfd)
    assert len(_logs(fx)) == 1 and "planted-name" in _logs(fx)[0]


def test_a_failing_page_still_answers_when_the_log_cannot_be_written(fx, monkeypatch, capfd):
    monkeypatch.setattr(home_page, "page_model", _fail)
    monkeypatch.setattr(page_base, "log_exception", _fail)
    _, client = _client(fx)
    r = client.get("/")
    assert r.status_code == 500 and _has_all(r.headers) and "planted" not in r.text.lower()
    assert _silent(capfd)


def test_a_file_name_that_is_not_unicode_is_logged_too(fx, monkeypatch, capfd):
    def fail(*args, **kwargs):
        raise PermissionError(13, "locked", PLANTED + chr(0xD800))

    monkeypatch.setattr(home_page, "page_model", fail)
    _, client = _client(fx)
    r = client.get("/")
    assert r.status_code == 500 and _has_all(r.headers) and _silent(capfd)
    assert len(_logs(fx)) == 1 and "planted-name" in _logs(fx)[0]


def test_a_locked_raw_file_shows_no_path(fx, monkeypatch, capfd):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    doc_id = inventory.sha256_file(fx.files["letterhead"])[:16]
    monkeypatch.setattr(inventory, "sha256_file", _fail)
    _, client = _client(fx)
    r = client.get(f"/review/pa/{doc_id}/page/1.png")
    assert r.status_code == 404 and _has_all(r.headers)
    assert r.text == "This page can't be shown: its file couldn't be read."
    assert _silent(capfd)
    assert len(_logs(fx)) == 1


@pytest.mark.parametrize("headers", [{"Host": "evil.example"}, {"Origin": "http://evil.example"}])
def test_a_refused_request_carries_the_headers(fx, headers):
    _, client = _client(fx)
    r = client.post("/settings/agent-data", headers=headers)
    assert r.status_code in (421, 403) and _has_all(r.headers)


def test_refused_requests_do_not_keep_the_server_alive(fx):
    now = [1000.0]
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real", clock=lambda: now[0], idle_seconds=60)
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    now[0] += 61
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 421
    assert client.post("/_reopen", headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.get("/").status_code == 403  # no cookie
    assert client.get("/_auth", params={"t": "wrong"}).status_code == 403
    assert client.get("/_reopen").status_code == 405
    assert state.idle()
    assert client.post("/_reopen").status_code == 204  # a second launch counts
    assert not state.idle()
    now[0] += 61
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    assert not state.idle()
    now[0] += 61
    assert client.get("/").status_code == 200
    assert not state.idle()


# ---- the real server ---------------------------------------------------------------


def _serve(fx, opener, **kw):
    sock = launcher.bind_local()
    state = ServeState(ctx=fx.ctx, port=sock.getsockname()[1], mode="fixtures", opener=opener, **kw)
    return state, launcher.Server(state, sock, launcher.lock_path(fx.ctx, True), "fixtures")


def test_the_real_server_prints_nothing_when_a_page_or_a_later_window_fails(fx, monkeypatch, capfd):
    monkeypatch.setattr(home_page, "page_model", _fail)
    calls = []

    def opener(url):
        calls.append(url)
        if len(calls) > 1:
            _fail()

    state, server = _serve(fx, opener)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(200):
        if calls:
            break
        time.sleep(0.05)
    web = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with pytest.raises(urllib.error.HTTPError) as err:
        web.open(state.origin + "/")
    assert err.value.code == 500 and _has_all(err.value.headers)
    assert web.open(urllib.request.Request(state.origin + "/_reopen", data=b"", method="POST")).status == 204
    for _ in range(200):
        if len(_logs(fx)) == 2:
            break
        time.sleep(0.05)
    server.stop()
    t.join(10)
    assert len(calls) == 2 and len(_logs(fx)) == 2
    assert _silent(capfd)


def test_a_first_window_that_cannot_open_stops_the_server_and_reaches_the_caller(fx, capfd):
    _, server = _serve(fx, _fail)
    with pytest.raises(PermissionError):
        server.run()
    assert not server.lock.exists()
    assert _silent(capfd)
