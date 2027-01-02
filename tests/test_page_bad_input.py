"""Damaged files and odd input get a page that says what to do, never a 500 (PLAN §4.5)."""

import pytest
from fastapi.testclient import TestClient

from diagnoser import mappings
from diagnoser.fixtures import write_demo_history
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import COOKIE, CSP, ServeState

PORT = 8774
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
LIPID = "d000000000000003"  # the demo document with an open follow-up
E_ACUTE = chr(0xE9)


def _client(fx, mode="fixtures"):
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    return state, TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)


@pytest.fixture
def client(fx):
    return _client(fx)[1]


def test_a_token_or_cookie_that_is_not_ascii_is_refused(fx):
    state, client = _client(fx, "real")
    token = state.new_token()
    state.new_session()
    assert client.get("/_auth", params={"t": E_ACUTE}).status_code == 403
    assert client.get("/", headers={b"cookie": f"{COOKIE}={E_ACUTE}".encode("latin-1")}).status_code == 403
    assert client.get("/_auth", params={"t": token}).status_code == 302  # the real token still works


@pytest.mark.parametrize("row", ["99999999999999999999", "-1", "x", ""])
def test_a_follow_up_row_out_of_range_is_refused(fx, client, row):
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    r = client.post("/trends/pa/follow-up", data={"doc_id": LIPID, "row": row, "status": "closed"}, headers=POST)
    assert r.status_code == 422 and "isn&#39;t one the page listed" in r.text


@pytest.mark.parametrize("data", [b"[1]", b"not json", b'{"t": "bad code"}', "{}".encode("utf-16")])
def test_a_malformed_map_is_named_on_the_page(fx, client, data):
    path = fx.data_root / "mappings" / "loinc_map.json"
    path.write_bytes(data)
    r = client.get("/mappings")
    assert r.status_code == 422 and "mappings/loinc_map.json" in r.text
    assert r.headers["content-security-policy"] == CSP
    r = client.post("/mappings", data={"key": "ferritin", "loinc": "2276-4", "action": "confirm"}, headers=POST)
    assert r.status_code == 422 and "mappings/loinc_map.json" in r.text
    assert path.read_bytes() == data


def test_a_rejection_that_cannot_be_written_is_reported(fx, client, monkeypatch):
    def fail(*args):
        raise PermissionError(13, "locked", "Z:/planted-name.jsonl")

    monkeypatch.setattr(mappings, "reject", fail)
    r = client.post("/mappings", data={"key": "ferritin", "action": "reject"}, headers=POST)
    assert r.status_code == 422 and "couldn&#39;t be written" in r.text and "planted-name" not in r.text


@pytest.mark.parametrize("data", [
    '[profiles.pa]\ndisplay_name = "Ren\u00e9 Example"\n'.encode("cp1252"),
    b'profiles = "pa"\n',
    b'[profiles]\npa = "x"\n',
], ids=["ansi", "profiles is a text", "a profile is a text"])
def test_a_malformed_profiles_file_is_named_on_the_page(fx, client, data):
    (fx.data_root / "private" / "profiles.toml").write_bytes(data)
    for url in ("/", "/inventory"):
        r = client.get(url)
        assert r.status_code == 200 and "private/profiles.toml isn&#39;t" in r.text, url
    for url in ("/issues", "/medications", "/phone", "/briefs"):
        r = client.get(url)
        assert r.status_code == 200 and "Example" not in r.text, url


@pytest.mark.parametrize("damage", ["not a database", "cut short"])
def test_a_damaged_cache_names_the_button_and_a_rebuild_replaces_it(fx, client, damage):
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    db = fx.ctx.cache_db
    db.write_bytes(b"not a database " * 400 if damage == "not a database" else db.read_bytes()[:8192])
    for url in ("/trends", "/duplicates", "/mappings", "/medications"):
        r = client.get(url)
        assert r.status_code == 503 and "Update database on Setup" in r.text and "uv run" not in r.text, url
        assert r.headers["content-security-policy"] == CSP
    r = client.post("/trends/pa/follow-up", data={"doc_id": LIPID, "row": "0", "status": "closed"}, headers=POST)
    assert r.status_code == 503
    run_rebuild(fx.ctx, fx.cfg)  # no handle was left open on the damaged file, which Windows would refuse to replace
    assert client.get("/trends").status_code == 200
