"""Auto-read on Setup: allowing a lab and model again after a wrong value stopped it, and the paid reading test (owner, 25 Dec 2026)."""

from __future__ import annotations

import html
import json
import sqlite3
import types

import pytest
from fastapi.testclient import TestClient

from diagnoser import (
    cli, events, extract, gates, keystore, reading_testset, rebuild, review_rulings, rowkey, setup_reading_test,
    transcribe, trust,
)
from diagnoser.contract import PROMPT_VERSION
from diagnoser.errors import GateRefused
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from test_reading_testset import _perfect, _reader
from test_setup_task_failures import _wait, fake_keyring  # noqa: F401  (a fixture)
from test_trust_consumers import ORIGIN, PORT, POST, _auto_doc, _client, _lab, _qualify, _reviewed_seed

DOC, OTHER, LATER = "aaaa000011112222", "bbbb000011112222", "cccc000011112222"
MODEL = "test-model-1"


def _tiers(fx, doc_id: str) -> set[str]:
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return {t for (t,) in conn.execute("SELECT trust FROM lab_results WHERE doc_id = ?", (doc_id,))}
    finally:
        conn.close()


def _wrong(client, fx, doc_id: str) -> None:
    rec = json.loads((fx.data_root / "verified" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    form = {"doc_id": doc_id, "table": "lab_results", "row_key": rowkey.keys(rec, "lab_results")[0], "reason": "wrong number"}
    assert "msg=row_rejected" in client.post("/trust/pa/reject-row", data=form, headers=POST).headers["location"]


def _allow(client, ids) -> str:
    r = client.post("/setup/auto-read/allow", data={"stop": ids}, headers=POST)
    assert r.status_code == 303
    return r.headers["location"]


@pytest.fixture
def afx(fx):
    """Auto-read on, a passed model, a lab reviewed before, and two documents read automatically."""
    _qualify(fx.data_root)
    _reviewed_seed(fx.data_root)
    _auto_doc(fx.data_root, DOC, [_lab("Glucose", 92.0, flag=""), _lab("Calcium", 9.4, loinc=None, low=8.6, high=10.2, flag="")])
    _auto_doc(fx.data_root, OTHER, [_lab("Glucose", 95.0, collected="2026-04-14", flag="")], doc_date="2026-04-14")
    cfg = fx.ctx.load()
    cfg.auto_read_digital_labs = True
    fx.ctx.save(cfg)
    run_rebuild(fx.ctx, cfg)
    return fx


# ---- a stopped lab ------------------------------------------------------------------------


def test_a_stopped_lab_is_listed_and_can_be_allowed_again(afx):
    root = afx.data_root
    _state, client = _client(afx)
    assert _tiers(afx, DOC) == _tiers(afx, OTHER) == {trust.AUTO_READ}
    assert review_rulings.stopped_labs(root) == [] and "Stopped after a wrong value" not in client.get("/setup").text

    _wrong(client, afx, DOC)
    assert trust.AUTO_READ not in _tiers(afx, OTHER)
    [stop] = review_rulings.stopped_labs(root)
    assert (stop["lab"], stop["model"], stop["waiting"]) == ("SynthLab", MODEL, [("pa", DOC)]) and len(stop["ids"]) == 1
    page = client.get("/setup").text
    assert "Stopped after a wrong value" in page and "1 stopped" in page and f'href="/review/pa/{DOC}"' in page
    assert f'name="stop" value="{stop["ids"][0]}"' in page

    assert _allow(client, stop["ids"]) == "/setup?msg=lab_allowed#auto-read"
    assert review_rulings.stopped_labs(root) == []
    assert _tiers(afx, OTHER) == {trust.AUTO_READ}  # the database was updated too
    assert trust.AUTO_READ not in _tiers(afx, DOC)  # the document with the wrong value still waits for a person
    assert "Allowed again" in client.get("/setup?msg=lab_allowed").text


def test_a_later_wrong_value_stops_the_lab_again(afx):
    _state, client = _client(afx)
    _wrong(client, afx, DOC)
    [first] = review_rulings.stopped_labs(afx.data_root)
    _allow(client, first["ids"])
    _wrong(client, afx, OTHER)
    [again] = review_rulings.stopped_labs(afx.data_root)
    assert again["ids"] != first["ids"] and again["waiting"] == [("pa", OTHER)]
    assert _allow(client, first["ids"]) == "/setup?msg=lab_not_stopped#auto-read"  # a page loaded before the second one
    assert [s["ids"] for s in review_rulings.stopped_labs(afx.data_root)] == [again["ids"]]


def test_a_wrong_value_the_page_didnt_show_still_stops_the_lab(afx):
    """Two wrong values, one found after the page was loaded: allowing the first leaves the second in force."""
    _state, client = _client(afx)
    _wrong(client, afx, DOC)
    [shown] = review_rulings.stopped_labs(afx.data_root)
    review_rulings.reject_row(afx.data_root, "pa", OTHER, "lab_results", rowkey.keys(
        json.loads((afx.data_root / "verified" / "pa" / f"{OTHER}.json").read_text(encoding="utf-8")), "lab_results")[0], "laptop")
    location = _allow(client, shown["ids"])
    assert location == "/setup?msg=lab_still_stopped#auto-read" and "still stopped" in client.get(location).text
    [left] = review_rulings.stopped_labs(afx.data_root)
    assert left["waiting"] == [("pa", OTHER)] and trust.AUTO_READ not in _tiers(afx, OTHER)


def test_the_order_of_the_two_computers_events_doesnt_matter():
    wrong = {"id": "ev-1", "kind": trust.ROW_REJECTED, "doc_id": DOC, "lab_key": "synthlab", "model": MODEL}
    allow = {"id": "ev-2", "kind": trust.LAB_ALLOWED, "lab_key": "synthlab", "model": MODEL, "lifts": ["ev-1"]}
    for evs in ([wrong, allow], [allow, wrong]):
        _confirmed, suspended, wrong_docs = trust.from_events([(1, e) for e in evs], {})
        assert suspended == set() and wrong_docs == {DOC}
    for bad in ({}, {"lifts": "ev-1"}, {"lifts": [["ev-1"]]}, {"lifts": ["ev-9"]}):
        broken = {k: v for k, v in allow.items() if k != "lifts"} | bad
        assert trust.from_events([(1, wrong), (1, broken)], {})[1] == {("synthlab", MODEL)}
    for bad_id in (None, ["ev-1"], {"ev": 1}):  # a damaged id can't be lifted, so the lab stays stopped
        assert trust.from_events([(1, wrong | {"id": bad_id}), (1, allow)], {})[1] == {("synthlab", MODEL)}


def test_a_damaged_id_doesnt_break_setup(afx):
    _state, client = _client(afx)
    append = {"id": ["ev-1"], "ts": "2026-01-01T00:00:00Z", "kind": trust.ROW_REJECTED, "doc_id": DOC, "table": "lab_results", "row_key": "x",
              "lab_key": "synthlab", "model": MODEL}
    events.append(afx.data_root, "pa", "desktop", append)
    assert "1 stopped" in client.get("/setup").text
    assert _allow(client, review_rulings.stopped_labs(afx.data_root)[0]["ids"]) == "/setup?msg=lab_not_stopped#auto-read"


def test_allowing_a_lab_is_for_the_page_only(afx):
    _state, client = _client(afx)
    _wrong(client, afx, DOC)
    ids = review_rulings.stopped_labs(afx.data_root)[0]["ids"]
    assert client.post("/setup/auto-read/allow", data={"stop": ids}).status_code == 403  # no Origin
    stranger = TestClient(create_app(ServeState(ctx=afx.ctx, port=PORT, mode="real")), base_url=ORIGIN, follow_redirects=False)
    assert stranger.post("/setup/auto-read/allow", data={"stop": ids}, headers=POST).status_code in (401, 403)
    assert len(review_rulings.stopped_labs(afx.data_root)) == 1


def test_a_save_while_another_task_runs_says_the_database_is_behind(afx):
    state, client = _client(afx)
    _wrong(client, afx, DOC)
    ids = review_rulings.stopped_labs(afx.data_root)[0]["ids"]
    assert state.run_lock.acquire(blocking=False)
    try:
        location = _allow(client, ids)
    finally:
        state.run_lock.release()
    assert "another task is running" in client.get(location.split("#")[0]).text and review_rulings.stopped_labs(afx.data_root) == []


# ---- the reading test ---------------------------------------------------------------------


@pytest.fixture
def tfx(fx, monkeypatch, fake_keyring):  # noqa: F811
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: True)
    return fx


def _start(client):
    r = client.post("/setup/tasks/reading-test", headers={**POST, "Accept": "application/json"})
    assert r.is_success, r.text
    return _wait(client, r.json()["task_id"], timeout=60.0)


def _use(monkeypatch, reader, model=transcribe.DEFAULT_MODEL):
    reader.model = model
    monkeypatch.setattr(cli, "make_transcriber", lambda: reader)
    return reader


def test_setup_says_what_the_test_sends_and_costs_before_it_runs(tfx):
    _state, client = _client(tfx)
    page = html.unescape(client.get("/setup").text)
    section = page[page.index('id="reading-test"'):page.index("Run the reading test")]
    assert f"{len(reading_testset.CASES)} made-up lab reports" in section and "nothing of yours is sent" in section
    assert f"{reading_testset.PAGES} pages go to Gemini, {extract.estimate(reading_testset.PAGES)}" in section
    assert "hasn't taken the test yet" in section


def test_a_pass_is_kept_and_shown_with_its_day(tfx, monkeypatch):
    reader = _use(monkeypatch, _reader(_perfect()))
    _state, client = _client(tfx)
    done = _start(client)
    assert done["status"] == "completed" and done["progress_text"] == f"{len(reading_testset.CASES)} of {len(reading_testset.CASES)} reports done", done
    assert len(reader.calls) == len(reading_testset.CASES)
    assert sum(len(c.pages) for c in reader.calls) == reading_testset.PAGES  # the page count the cost is worked out from
    [entry] = trust.load_qualifications(tfx.data_root)
    assert entry["passed"] and (entry["reader"], entry["model"], entry["prompt_version"]) == (transcribe.READER, transcribe.DEFAULT_MODEL, PROMPT_VERSION)
    assert entry["test_set"] == reading_testset.TEST_SET and entry["mistakes"] == []
    page = client.get("/setup").text
    assert "<strong>passed</strong> on" in page and "have changed since then" not in page
    monkeypatch.setattr(reading_testset, "TEST_SET", "another")
    assert "have changed since then" in client.get("/setup").text


def test_a_fail_replaces_the_pass_and_says_what_went_wrong(tfx, monkeypatch):
    trust.record_qualification(tfx.data_root, reader=transcribe.READER, model=transcribe.DEFAULT_MODEL, prompt_version=PROMPT_VERSION,
                               checks_version=trust.CHECKS_VERSION, passed=True)
    replies = _perfect()
    replies["single_date_panel"]["lab_results"][0]["value_raw"] = "1"
    _use(monkeypatch, _reader(replies))
    _state, client = _client(tfx)
    _start(client)
    [entry] = trust.load_qualifications(tfx.data_root)
    assert not entry["passed"] and entry["silent_errors"] + entry["caught_errors"] >= 1 and entry["mistakes"]
    page = html.unescape(client.get("/setup").text)
    assert "<strong>failed</strong> on" in page and entry["mistakes"][0] in page


def test_the_verdict_reaches_the_values_already_read(afx, monkeypatch, fake_keyring):  # noqa: F811
    """With auto-read on, a failed test sends what the model read back to Review at once."""
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: True)
    replies = _perfect()
    del replies["single_date_panel"]["lab_results"][0]
    _use(monkeypatch, _reader(replies), MODEL)
    _state, client = _client(afx)
    assert _tiers(afx, OTHER) == {trust.AUTO_READ}
    _start(client)
    assert trust.AUTO_READ not in _tiers(afx, OTHER)


class _Failing:
    model = transcribe.DEFAULT_MODEL

    def __init__(self, exc):
        self.exc = exc

    def transcribe(self, request):
        raise self.exc


@pytest.mark.parametrize(("exc", "said"), [
    (transcribe.GeminiError("x", transcribe.QUOTA_REACHED, 429), "the Gemini quota is used up (HTTP 429)"),
    (transcribe.GeminiError("x", "network"), "Gemini couldn't be reached."),
    (transcribe.GeminiError("x", "request", 400), "Gemini refused a request (HTTP 400)"),
])
def test_a_run_gemini_stops_keeps_the_last_verdict(tfx, monkeypatch, exc, said):
    trust.record_qualification(tfx.data_root, reader=transcribe.READER, model=transcribe.DEFAULT_MODEL, prompt_version=PROMPT_VERSION,
                               checks_version=trust.CHECKS_VERSION, passed=True)
    before = trust.load_qualifications(tfx.data_root)
    monkeypatch.setattr(cli, "make_transcriber", lambda: _Failing(exc))
    state, client = _client(tfx)
    body = json.dumps(_start(client))
    assert said in body and "the result from before still counts" in body
    assert trust.load_qualifications(tfx.data_root) == before and not state.run_lock.locked()


@pytest.mark.parametrize("sent", [3, len(reading_testset.CASES)])  # in the middle, and while the last report is read
def test_a_cancelled_run_keeps_nothing_and_stops_sending(tfx, monkeypatch, sent):
    reader = _use(monkeypatch, _reader(_perfect()))
    state, client = _client(tfx)
    read = reader.transcribe

    def read_then_cancel(request):
        if len(reader.calls) == sent - 1:
            next(iter(state.tasks.values())).cancel_event.set()
        return read(request)

    monkeypatch.setattr(reader, "transcribe", read_then_cancel)
    done = _start(client)
    assert done["status"] == "cancelled" and "still paid for" in json.dumps(done), done
    assert len(reader.calls) == sent and trust.load_qualifications(tfx.data_root) == []


def test_the_test_is_refused_without_a_key_in_demo_mode_or_without_encryption(fx, monkeypatch, fake_keyring):  # noqa: F811
    made = []
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: False)
    monkeypatch.setattr(cli, "make_transcriber", lambda: made.append(1) or transcribe.GeminiTranscriber())
    _state, client = _client(fx)
    page = client.get("/setup").text
    assert "The test needs a Gemini key" in page and "Run the reading test" not in page
    r = client.post("/setup/tasks/reading-test", headers=POST)
    assert r.status_code == 422 and "needs an AI reader (Gemini) key" in r.text and "Extract local notes" not in r.text

    demo = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    r = TestClient(create_app(demo), base_url=ORIGIN, follow_redirects=False).post("/setup/tasks/reading-test", headers=POST)
    assert r.status_code == 422 and "Demo mode never calls the live Gemini API" in html.unescape(r.text) and len(made) == 1

    def refuse(*_a, **_k):
        raise GateRefused("encryption is off")

    monkeypatch.setattr(gates, "check_encryption", refuse)
    r = client.post("/setup/tasks/reading-test", headers=POST)
    assert "encryption is off" in r.text and len(made) == 1 and trust.load_qualifications(fx.data_root) == []


def test_a_database_that_cant_be_updated_after_the_verdict_is_said(afx, monkeypatch):
    def refuse(*_a, **_k):
        raise OSError("C:/secret/place")

    monkeypatch.setattr(rebuild, "run_rebuild", refuse)
    said = setup_reading_test.run_reading_test_action(types.SimpleNamespace(ctx=afx.ctx), afx.ctx.load(), _reader(_perfect()))
    assert "press Update database on Setup" in said and "secret" not in said  # the verdict itself is kept
    assert any(e["model"] == "fake" and e["passed"] for e in trust.load_qualifications(afx.data_root))
