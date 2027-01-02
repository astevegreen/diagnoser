"""Why a report that could have been read automatically waits for a person, and deciding on it again (date_settle.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser import date_order, date_settle, errors, events, extract, review_files, review_queue, review_save, trust
from diagnoser.contract import PROMPT_VERSION
from diagnoser.date_order import DAY_FIRST
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from test_date_order import ORIGIN, PORT, reports  # noqa: F401  (a fixture)
from test_date_settle import _a_verified_file_held, _an_event_file_held, _off, _save, _unqualified, held  # noqa: F401  (a fixture)

_READ_TEXT, _READ_COUNTED = Path.read_text, events.read_counted


def _waits(r) -> str | None:
    return r.staged(r.doc).get("waits_for")


def _shown(r) -> list[str]:
    return r.screen(r.doc)["doc_checks"]


@pytest.mark.parametrize("held_file", [_a_verified_file_held, _an_event_file_held])
def test_a_file_that_cant_be_opened_says_why_and_is_decided_again_once_it_opens(held, held_file):
    held_file(held)
    assert _save(held) == [] and _waits(held) == date_settle.UNREADABLE
    assert date_settle.WAITS[date_settle.UNREADABLE] in _shown(held)
    held.patch.setattr(type(held.root), "read_text", _READ_TEXT)  # it opens
    held.patch.setattr(events, "read_counted", _READ_COUNTED)
    (held.root / "verified" / "pa" / f"{'e' * 16}.json").unlink(missing_ok=True)
    assert date_settle.decide_again(held.root, held.fx.cfg) == [held.doc]
    assert held.verified(held.doc)["reading"] and "waits_for" not in held.staged(held.doc)


def test_an_extract_run_decides_again_first(held, monkeypatch):
    asked = []
    monkeypatch.setattr(date_settle, "decide_again", lambda root, cfg: asked.append(root) or ["x"])
    assert extract.run_extract(held.fx.cfg, None, [], engine=object(), promised={}).auto_read == 1 and asked
    asked.clear()
    extract.run_extract(held.fx.cfg, None, [held.doc], engine=object())  # one for named documents doesn't
    assert not asked


def test_an_order_that_changed_while_it_was_read_says_why(held, monkeypatch):
    monkeypatch.setattr(date_order, "standing", lambda *a: date_order.CHANGED)
    assert _save(held) == [] and _waits(held) == date_settle.ORDER_CHANGED
    assert date_settle.WAITS[date_settle.ORDER_CHANGED] in _shown(held)


def test_a_report_released_by_a_dismissal_says_why(reports):
    first = reports.add()
    reports.switch(first, DAY_FIRST)
    reports.verify(first)
    reports.add("06/04/2025")
    proving = reports.add("03/14/2025")
    reports.doc = reports.add("07/04/2025")
    assert reports.staged(reports.doc)["date_order"]["hold"] and _waits(reports) is None
    review_save.dismiss(reports.root, "pa", proving, "desktop")
    assert not reports.staged(reports.doc)["date_order"]["hold"] and reports.verified(reports.doc) is None
    assert _waits(reports) == date_settle.DISMISSED and date_settle.WAITS[date_settle.DISMISSED] in _shown(reports)
    review_save.restore(reports.root, "pa", proving, "desktop")  # doubted again: the page says so, and not that it was dismissed
    assert reports.staged(reports.doc)["date_order"]["hold"] and date_settle.WAITS[date_settle.DISMISSED] not in _shown(reports)


def test_settled_while_auto_read_was_off_is_decided_again_when_it_goes_on(held):
    _off(held)
    assert _save(held) == [] and _waits(held) == date_settle.AUTO_READ_OFF
    assert date_settle.WAITS[date_settle.AUTO_READ_OFF] in _shown(held)
    held.fx.ctx.save(held.fx.cfg)
    page = TestClient(create_app(ServeState(ctx=held.fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    assert page.post("/setup/auto-read", data={"auto_read_digital_labs": "on"}, headers={"origin": ORIGIN}).status_code == 303
    assert held.verified(held.doc)["reading"] and held.staged(held.doc)["status"] == "auto_read"


def test_settled_before_the_model_passed_is_decided_again_when_it_passes(held):
    _unqualified(held)
    assert _save(held) == [] and _waits(held) == date_settle.NOT_QUALIFIED
    trust.record_qualification(held.root, reader="gemini", model="fake", prompt_version=PROMPT_VERSION, checks_version=trust.CHECKS_VERSION, passed=True)
    assert date_settle.decide_again(held.root, held.fx.cfg) == [held.doc]


def test_a_passed_reading_test_decides_again_on_what_waited_for_it(held, monkeypatch):
    import types

    from diagnoser import reading_testset, rebuild, setup_reading_test

    _unqualified(held)
    assert _save(held) == [] and _waits(held) == date_settle.NOT_QUALIFIED
    verdict = types.SimpleNamespace(model="fake", prompt_version=PROMPT_VERSION, checks_version=trust.CHECKS_VERSION, passed=True,
                                    silent_errors=[], caught_errors=[], false_alarms=[], second_model="", reason="It passed.")
    monkeypatch.setattr(reading_testset, "qualify_transcriber", lambda *_a, **_k: types.SimpleNamespace(first_alone=lambda: verdict))
    monkeypatch.setattr(rebuild, "run_rebuild", lambda *_a, **_k: None)
    setup_reading_test.run_reading_test_action(types.SimpleNamespace(ctx=held.fx.ctx), held.fx.cfg, types.SimpleNamespace(model="fake"))
    assert held.verified(held.doc)["reading"] and held.staged(held.doc)["status"] == "auto_read"


def test_a_reason_goes_when_the_report_is_read_again(held):
    _off(held)
    _save(held)
    staging = held.staged(held.doc)
    assert staging["waits_for"] == date_settle.AUTO_READ_OFF
    with pytest.MonkeyPatch.context() as m:
        from diagnoser import transcribe

        m.setattr(extract, "transcribe_cached", transcribe.transcribe_cached)
        held.fx.cfg.auto_read_digital_labs = False
        extract.run_extract(held.fx.cfg, extract.KeptReplies("fake"), [held.doc], engine=object())
    assert "waits_for" not in held.staged(held.doc)


def test_a_staged_report_says_which_checks_ran_and_one_without_the_medicines_check_is_checked_again(held):
    assert set(held.staged(held.doc)["checks_run"]) >= set(extract.STAGED_CHECKS)
    staging = held.staged(held.doc)
    del staging["checks_run"]  # staged before medicines were checked against the paper
    review_files.staging_path(held.root, "pa", held.doc).write_text(json.dumps(staging), encoding="utf-8")
    with pytest.MonkeyPatch.context() as m:
        m.setattr(extract, "redo_from_kept", lambda *a: False)  # its file can't be read again
        assert _save(held) == [] and held.verified(held.doc) is None and _waits(held) == date_settle.NOT_RECHECKED
    from test_date_settle import _kept_only

    held.patch.setattr(extract, "transcribe_cached", _kept_only)
    assert date_settle.decide_again(held.root, held.fx.cfg) == [held.doc]
    assert held.staged(held.doc)["checks_run"] == list(extract.STAGED_CHECKS)


# ---- a document read automatically whose staging file can't be read ----------------------------


def test_one_whose_staging_file_cant_be_read_is_listed_and_left_alone(held, monkeypatch):
    _save(held)  # read automatically
    path = review_files.staging_path(held.root, "pa", held.doc)
    hold = {"lab_results": [0]}  # a person still has to look at a row
    vp = held.root / "verified" / "pa" / f"{held.doc}.json"
    vp.write_text(json.dumps(held.verified(held.doc) | {"reading": held.verified(held.doc)["reading"] | {"unread_pages": [1]}}), encoding="utf-8")
    assert hold
    before = path.read_bytes()
    path.write_text("{half synced", encoding="utf-8")
    items = review_queue.queue_items(held.root, auto_read=True)
    (item,) = [i for i in items if i["doc_id"] == held.doc]
    assert item["unreadable"]
    with pytest.raises(errors.UserError, match="may still be syncing"):
        review_files.load(held.root, "pa", held.doc)
    page = TestClient(create_app(ServeState(ctx=held.fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    held.fx.ctx.save(held.fx.cfg)
    text = page.get("/review").text
    assert "Can&#39;t be opened yet" in text or "Can't be opened yet" in text
    assert f"/review/pa/{held.doc}/dismiss" not in text
    assert path.read_text(encoding="utf-8") == "{half synced" and before
