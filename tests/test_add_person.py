"""Setup's guided "Add another person" flow (Phase 3)."""

from __future__ import annotations

import tomllib
from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import layout, phone, scrub, setup_add_person
from diagnoser.errors import UserError
from diagnoser.fixtures import SPOUSE_EMAIL
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from test_phone import _drop, _phone_events

PORT = 54361
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
NEW_EMAIL = "third.person@example.com"


def _client(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return client


def _profiles(fx):
    return tomllib.loads((fx.data_root / "private" / "profiles.toml").read_text(encoding="utf-8"))["profiles"]


def test_the_next_token_skips_used_ones():
    assert setup_add_person.next_profile_token(set()) == "pa"
    assert setup_add_person.next_profile_token({"pa", "pb"}) == "pc"
    assert setup_add_person.next_profile_token({"pa", "pc"}) == "pb"
    assert setup_add_person.next_profile_token({f"p{c}" for c in "abcdefghijklmnopqrstuvwxyz"}) == "p1"


def test_adding_a_person_from_the_page_writes_their_profile_and_opens_their_privacy_list(fx):
    client = _client(fx)
    page = client.get("/setup").text
    assert 'action="/setup/profiles/add"' in page and "Add another person" in page

    r = client.post("/setup/profiles/add", headers=POST, data={
        "display_name": "Third Person", "birth_date": "1990-02-03", "emails": f"{NEW_EMAIL}\n\n",
        "raw_roots": ["hh1"], "logged_by": ["pa"],
    })
    assert (r.status_code, r.headers["location"]) == (303, "/setup?msg=profile_added#identities"), unescape(r.text)[:400]

    profiles = _profiles(fx)
    assert profiles["pc"]["display_name"] == "Third Person"
    assert str(profiles["pc"]["birth_date"]) == "1990-02-03"
    assert profiles["pc"]["emails"] == [NEW_EMAIL]
    assert profiles["pc"]["raw_roots"] == ["hh1"]
    assert profiles["pc"]["can_log_for"] == ["pc"]
    assert profiles["pa"]["can_log_for"] == ["pa", "pb", "pc"]  # the ticked person may log for them
    assert profiles["pb"]["can_log_for"] == ["pb"]
    assert profiles["pa"]["garmin"] is True  # the rest of the file is untouched

    ids = scrub.load_identities(fx.data_root / "private" / "identities.json")["profiles"]
    assert "pc" in ids and all(ids["pc"][f] == [] for f in scrub.FIELDS)
    assert layout.check_layout(fx.data_root).ok

    page = client.get("/setup?msg=profile_added").text
    assert "New person added" in page and "before any AI tool sees" not in page
    assert "Gemini reader still go as they are." in page.replace("&#39;", "'")
    assert "Add someone else in the household" in page
    assert 'action="/setup/identities"' in page and 'value="pc"' in page
    assert '<section id="identities"' in page and "<details class=\"setup-disclosure\" open>" in page


def test_the_phone_form_accepts_the_new_person_and_whoever_may_log_for_them(fx):
    setup_add_person.add_profile(fx.data_root, fx.ctx.load(), {
        "display_name": "Third Person", "emails": NEW_EMAIL, "raw_roots": [], "logged_by": ["pa"],
    })
    _drop(fx, "r-300", profile="pc", email=NEW_EMAIL, answers={"issue": "left knee", "stiffness": "0"})
    _drop(fx, "r-301", profile="pc", answers={"issue": "left knee", "stiffness": "5"})  # the owner, ticked
    report = phone.run_import(fx.data_root, "desktop")
    assert report.imported == 2
    assert {p for p, _ev in _phone_events(fx)} == {"pc"}


def test_the_new_person_cannot_log_for_others(fx):
    setup_add_person.add_profile(fx.data_root, fx.ctx.load(), {"display_name": "Third Person", "emails": NEW_EMAIL})
    _drop(fx, "r-302", profile="pa", email=NEW_EMAIL, answers={"issue": "left knee", "stiffness": "0"})
    assert phone.run_import(fx.data_root, "desktop").imported == 0


@pytest.mark.parametrize("form, says", [
    ({"display_name": "  "}, "display name"),
    ({"display_name": "X", "birth_date": "1990-02-30"}, "real calendar date"),
    ({"display_name": "X", "emails": "not-an-email"}, "full email address"),
    ({"display_name": "X", "raw_roots": ["zz9"]}, "records folders"),
    ({"display_name": "X", "logged_by": ["pz"]}, "existing people"),
    ({"display_name": "X", "emails": SPOUSE_EMAIL.upper()}, "already belongs"),
])
def test_bad_input_is_refused_and_nothing_is_written(fx, form, says):
    path = fx.data_root / "private" / "profiles.toml"
    before = path.read_bytes()
    with pytest.raises(UserError, match=says):
        setup_add_person.add_profile(fx.data_root, fx.ctx.load(), form)
    assert path.read_bytes() == before


def test_a_refusal_on_the_page_keeps_the_strict_page_and_saves_nothing(fx):
    client = _client(fx)
    before = (fx.data_root / "private" / "profiles.toml").read_bytes()
    r = client.post("/setup/profiles/add", headers=POST, data={"display_name": "X", "emails": "nope"})
    assert r.status_code == 422 and "full email address" in unescape(r.text)
    assert (fx.data_root / "private" / "profiles.toml").read_bytes() == before
    assert client.post("/setup/profiles/add", data={"display_name": "X"}).status_code == 403  # no Origin


def test_a_crlf_file_with_no_can_log_for_gets_one(fx):
    path = fx.data_root / "private" / "profiles.toml"
    text = path.read_text(encoding="utf-8").replace('can_log_for = ["pb"]\n', "")
    path.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    setup_add_person.add_profile(fx.data_root, fx.ctx.load(), {"display_name": "Third Person", "logged_by": ["pb"]})
    profiles = _profiles(fx)
    assert profiles["pb"]["can_log_for"] == ["pb", "pc"]  # it defaulted to itself, and keeps that
    assert profiles["pc"]["emails"] == [] and profiles["pc"]["raw_roots"] == []


def test_a_failed_privacy_list_says_the_person_was_added(fx, monkeypatch):
    def boom(*_a, **_k):
        raise OSError("disk")
    monkeypatch.setattr(setup_add_person, "save_identities", boom)
    client = _client(fx)
    r = client.post("/setup/profiles/add", headers=POST, data={"display_name": "Third Person"})
    assert r.status_code == 422 and "don't add them again" in unescape(r.text)
    assert "pc" in _profiles(fx)
