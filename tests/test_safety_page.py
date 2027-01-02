"""The Safety rules page (`/safety`) and the check-in's warning-sign boxes. Synthetic people and entries only."""

from __future__ import annotations

import ast
import dataclasses
from datetime import date
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser import events, issues, safety_drafts
from diagnoser import safety_rules as sf
from diagnoser.dates import day_words
from diagnoser.safety_drafts import DRAFTS, draft_hash
from diagnoser.serve import issues_phone, page_base
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, ServeState

PORT = 54395
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
CALF, FQ = "sr-calf-clot", "sr-fq-tendon"
SRC = Path(sf.__file__).parent


@pytest.fixture(autouse=True)
def rebuilds(monkeypatch):
    calls = []
    monkeypatch.setattr(page_base, "_auto_rebuild", lambda state, cfg: calls.append(cfg))
    monkeypatch.setattr(issues_phone, "_auto_rebuild", lambda state, cfg: calls.append(cfg))
    return calls


def client(fx) -> TestClient:
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    return TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)


def _draft(rule_id=CALF):
    return next(d for d in safety_drafts.DRAFTS if d.draft_id == rule_id)


def form(rule_id=CALF, profiles=("pa",), **extra) -> dict:
    return {"draft_id": rule_id, "draft_hash": draft_hash(_draft(rule_id)), "profiles": list(profiles), "earlier": "new"} | extra


def accept(c, *a, **extra):
    return c.post("/safety/accept", data=form(*a, **extra), headers=POST)


def rules(fx, profile="pa"):
    return sf.decisions_now(fx.data_root, profile).rules


def written(fx):
    return events.read(fx.data_root, sf.EVENT_KINDS)


def refused(fx, r, words):
    assert r.status_code == 422 and words in unescape(r.text), r.text[:500]
    assert written(fx) == []


def report(c, title="Zindle", profile="pa"):
    assert c.post(f"/issues/{profile}", data={"action": "create", "title": title}, headers=POST).status_code == 303


def log_checkin(fx, c, profile="pa", **data):
    [iid] = [i for p, i in issues.load(fx.data_root, profile).issues if p == profile]
    return c.post(f"/issues/{profile}", data={"action": "checkin", "issue_id": iid, "severity_omit": "1"} | data, headers=POST)


def test_the_page_lists_every_draft_with_its_words_and_sources_and_nothing_picked(fx):
    r = client(fx).get("/safety")
    text = unescape(r.text)
    assert r.status_code == 200 and r.headers["content-security-policy"] == CSP
    for d in DRAFTS:
        assert d.title in text and d.condition in text
        for s in d.sources:
            assert s.url in text and (not s.mark or s.mark in text)
        for c in d.choices:
            for o in c.options:
                assert o.label in text and o.note in text
                for m in safety_drafts.shown_messages(d, c, o):
                    assert m["message"] in text and m["ours"] in text
    assert text.count("not accepted") == 2 * len(DRAFTS)
    assert " checked" not in r.text[r.text.index('id="flags"'):]
    assert "No banner doesn't mean all clear" in text and "never reads typed words" in text


def test_accept_puts_the_rule_in_force_for_the_ticked_person_only(fx, rebuilds):
    c = client(fx)
    r = accept(c)
    assert r.status_code == 303 and "msg=rule_accepted" in r.headers["location"] and len(rebuilds) == 1
    assert list(rules(fx)) == [CALF] and rules(fx, "pb") == {}
    assert "in force since" in c.get("/safety").text
    assert accept(c, CALF, ("pa", "pb")).status_code == 303 and list(rules(fx, "pb")) == [CALF]


def test_accepting_needs_every_answer(fx):
    c = client(fx)
    refused(fx, accept(c, FQ), "pick one answer to “How long after the antibiotic")
    refused(fx, accept(c, FQ, **{"pick:window": "weeks", "pick:action": "help"}), "give a whole number")
    refused(fx, accept(c, FQ, **{"pick:window": "weeks", "number:window:months": "4", "pick:action": "help"}), "give a whole number")
    refused(fx, accept(c, earlier=""), "say whether the rule also reads")
    refused(fx, accept(c, CALF, ()), "tick at least one profile")
    refused(fx, accept(c, CALF, ("zz",)), "isn't in your profile settings")
    refused(fx, accept(c, draft_id="sr-nope"), "isn't in the table")
    assert accept(c, FQ, **{"pick:window": "weeks", "number:window:weeks": "4", "pick:action": "label"}).status_code == 303
    r = rules(fx)[FQ]
    assert r["clauses"][0]["window"] == {"n": 4, "unit": "weeks"} and r["picks"] == {"window": "weeks", "action": "label"}
    assert "a number of weeks after it ended: 4 weeks" in unescape(c.get("/safety").text)


def test_a_draft_that_changed_under_an_open_page_is_refused(fx):
    refused(fx, accept(client(fx), draft_hash="0" * 16), "the draft changed after this page was opened")


def test_a_signal_is_not_asked_about_earlier_entries(fx):
    assert accept(client(fx), "sr-signal-statin-muscle", earlier="").status_code == 303


def test_decline_and_withdraw(fx):
    c = client(fx)
    assert c.post("/safety/decline", data=form(), headers=POST).status_code == 303
    assert f"declined {day_words(date.today().isoformat())}" in c.get("/safety").text and rules(fx) == {}
    accept(c)
    r = c.post("/safety/decline", data=form(profiles=("pa", "pb")), headers=POST)
    assert r.status_code == 422 and "withdraw it first" in r.text and sf.decisions_now(fx.data_root, "pb").declined == {}
    assert c.post("/safety/withdraw", data={"profile": "pb", "rule_id": CALF}, headers=POST).status_code == 422
    assert c.post("/safety/withdraw", data={"profile": "pa", "rule_id": CALF}, headers=POST).status_code == 303
    assert rules(fx) == {} and f"withdrawn {day_words(date.today().isoformat())}" in c.get("/safety").text


def test_the_page_says_when_an_accepted_draft_changed_or_went(fx, monkeypatch):
    c = client(fx)
    accept(c)
    old = _draft()
    monkeypatch.setattr(safety_drafts, "DRAFTS", (dataclasses.replace(old, clauses=(dataclasses.replace(old.clauses[0], message="Other words."),)),))
    text = unescape(c.get("/safety").text)
    assert "the draft has changed since; your accepted copy stays in force" in text
    assert old.clauses[0].message in text and "Other words." in text
    monkeypatch.setattr(safety_drafts, "DRAFTS", ())
    text = unescape(c.get("/safety").text)
    assert "no longer in the table; your accepted copy stays in force" in text and old.clauses[0].message in text
    report(c)
    log_checkin(fx, c, **{"sign:calf_swollen": "1"})
    assert old.clauses[0].message in unescape(c.get("/issues").text)


def test_a_damaged_decision_is_said_out_loud(fx):
    events.append(fx.data_root, "pa", "desktop", events.new(sf.ACCEPTED, rule_id=CALF))
    assert "a rule you accepted may be missing" in client(fx).get("/safety").text


def test_the_issues_page_says_what_is_in_force(fx):
    c = client(fx)
    assert "No red-flag rule is in force for this person" in c.get("/issues").text
    accept(c)
    text = unescape(c.get("/issues").text)
    assert "1 red-flag rule in force" in text and "No banner doesn't mean all clear" in text
    assert "No red-flag rule is in force" in c.get("/issues?profile=pb").text


def test_a_ticked_box_raises_the_banner_and_typed_words_do_not(fx):
    c = client(fx)
    report(c)
    accept(c)
    assert log_checkin(fx, c, notes="calf swollen, warm and red").status_code == 303
    assert issues.load(fx.data_root, "pa").hits == []
    assert log_checkin(fx, c, **{"sign:calf_swollen": "1"}).status_code == 303  # a tick alone is a check-in
    text = unescape(c.get("/issues").text)
    assert _draft().clauses[0].message in text and "cdc.gov/blood-clots" in text
    assert "ticked: A calf or leg that is swollen and also warm or red" in text
    [hit] = issues.load(fx.data_root, "pa").open_hits("pa")
    assert c.post("/issues/pa", data={"action": "ack", "key": hit["key"]}, headers=POST).status_code == 303
    assert issues.load(fx.data_root, "pa").open_hits("pa") == []
    r = log_checkin(fx, c, **{"sign:made_up": "1"})
    assert r.status_code == 422 and "reload the page" in r.text


def test_an_accepted_signal_names_the_medicines_it_matches(fx):
    from diagnoser import regimen

    for e in (events.new(regimen.ADDED, "2026-01-05T12:00:00Z", item_id="it-00000000000000e1", name="Zindlestat", item_kind="rx",
                         ingredients=["Atorvastatin"]),):
        events.append(fx.data_root, "pa", "desktop", e)
    c = client(fx)
    accept(c, "sr-signal-statin-muscle", ("pa", "pb"))
    text = c.get("/safety").text
    assert "In the log: Zindlestat." in text and "No medicine in the log matches it by name." in text


def test_only_the_page_calls_the_writers():
    callers = set()
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in ("sf", "safety_rules") \
                    and node.attr in ("accept", "decline", "withdraw"):
                callers.add(path.relative_to(SRC).as_posix())
    assert callers == {"serve/safety.py"}


@pytest.mark.parametrize("path", ["accept", "decline", "withdraw"])
def test_a_post_from_elsewhere_is_refused(fx, path):
    r = client(fx).post(f"/safety/{path}", data=form(), headers={"Origin": "http://evil.example"})
    assert r.status_code == 403 and written(fx) == []
