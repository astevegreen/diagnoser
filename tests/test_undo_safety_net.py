"""Undo and soft delete: restoring a dismissed record, removing and bringing back a check-in, back-dating one (Phase 3)."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import (
    events, inventory, issues, redflags, review_files, review_form, review_mask, review_queue, review_save,
)
from diagnoser.errors import UserError
from diagnoser.fixtures import stage_review_demo
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import build
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8791
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _staged(fx):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    return sha256_file(fx.files["letterhead"])[:16]


# ---- dismissed records --------------------------------------------------------------------


def test_restore_puts_a_dismissed_document_back_with_its_draft(fx):
    doc = _staged(fx)
    review_form.save_draft(fx.data_root, "pa", doc, {"doc_type": "other"})
    review_save.dismiss(fx.data_root, "pa", doc, "desktop", now="2026-12-06T12:00:00Z")
    assert ("pa", doc) not in review_queue.queue(fx.data_root)
    listed = review_save.dismissed_items(fx.data_root)
    assert [(d["profile"], d["doc_id"]) for d in listed] == [("pa", doc)]
    assert listed[0]["dismissed_at"] == "2026-12-06T12:00:00Z"

    ev = review_save.restore(fx.data_root, "pa", doc, "desktop", now="2026-12-06T12:05:00Z")
    assert ev["kind"] == "document_restored" and ev["doc_id"] == doc
    st = json.loads(review_files.staging_path(fx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert st["status"] == "staged"
    assert not any(k.startswith("dismissed_") for k in st)
    assert st["review"]  # the draft is back
    assert ("pa", doc) in review_queue.queue(fx.data_root)
    assert review_save.dismissed_items(fx.data_root) == []
    kinds = [e["kind"] for _p, e in events.read(fx.data_root, ("document_dismissed", "document_restored"))]
    assert kinds == ["document_dismissed", "document_restored"]


def test_restore_refuses_a_document_that_is_not_dismissed(fx):
    doc = _staged(fx)
    with pytest.raises(UserError, match="isn't dismissed"):
        review_save.restore(fx.data_root, "pa", doc, "desktop")


def test_restore_rolls_back_when_the_event_cant_be_written(fx, monkeypatch):
    doc = _staged(fx)
    review_save.dismiss(fx.data_root, "pa", doc, "desktop")
    before = review_files.staging_path(fx.data_root, "pa", doc).read_text(encoding="utf-8")

    def full_disk(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(review_save, "append_event", full_disk)
    with pytest.raises(OSError):
        review_save.restore(fx.data_root, "pa", doc, "desktop")
    assert review_files.staging_path(fx.data_root, "pa", doc).read_text(encoding="utf-8") == before


def test_the_dismissed_banner_offers_undo_and_the_list_offers_restore(fx):
    doc = _staged(fx)
    c = _client(fx)
    r = c.post(f"/review/pa/{doc}/dismiss", headers=POST)
    assert r.headers["location"] == f"/review?msg=dismissed&undo=pa/{doc}"
    page = c.get(r.headers["location"]).text
    assert f'action="/review/pa/{doc}/restore"' in page
    assert "Dismissed by mistake?" in page
    assert "Recently dismissed (1)" in page

    # An undo value that isn't profile/doc_id is dropped, not echoed into a form.
    bad = c.get("/review?msg=dismissed&undo=../../x").text
    assert "Dismissed by mistake?" not in bad

    r2 = c.post(f"/review/pa/{doc}/restore", headers=POST)
    assert r2.status_code == 303 and r2.headers["location"] == f"/review/pa/{doc}?msg=restored"
    assert "back in the review queue" in c.get(r2.headers["location"]).text
    assert ("pa", doc) in review_queue.queue(fx.data_root)

    again = c.post(f"/review/pa/{doc}/restore", headers=POST)
    assert again.status_code == 422 and "isn't dismissed" in unescape(again.text)


# ---- check-ins ----------------------------------------------------------------------------


def _issue(c, title="Left zindle pain"):
    r = c.post("/issues/pa", data={"action": "create", "title": title}, headers=POST)
    assert "msg=issue_created" in r.headers["location"]


def _issue_id(fx, title="Left zindle pain"):
    return next(i["issue_id"] for i in issues.load(fx.data_root, "pa").issues.values() if i["title"] == title)


def test_a_checkin_can_be_undone_and_brought_back(fx):
    c = _client(fx)
    _issue(c)
    iid = _issue_id(fx)
    r = c.post("/issues/pa", data={"action": "checkin", "issue_id": iid, "severity": "4"}, headers=POST)
    loc = r.headers["location"]
    assert "msg=checkin_logged&undo=ev-" in loc
    ev_id = loc.split("undo=")[1]
    page = c.get(loc).text
    assert "Undo this check-in" in page and f'value="{ev_id}"' in page
    assert len(issues.load(fx.data_root, "pa").checkins) == 1

    r = c.post("/issues/pa", data={"action": "remove_checkin", "checkin_id": ev_id}, headers=POST)
    assert r.headers["location"].endswith(f"msg=checkin_removed&undo={ev_id}")
    assert issues.load(fx.data_root, "pa").checkins == []
    assert "Bring it back" in c.get(r.headers["location"]).text

    r = c.post("/issues/pa", data={"action": "restore_checkin", "checkin_id": ev_id}, headers=POST)
    assert "msg=checkin_restored" in r.headers["location"]
    book = issues.load(fx.data_root, "pa")
    assert [x["event_id"] for x in book.checkins] == [ev_id]

    # Bringing back twice, or removing an unknown id, is refused.
    assert c.post("/issues/pa", data={"action": "restore_checkin", "checkin_id": ev_id}, headers=POST).status_code == 422
    assert c.post("/issues/pa", data={"action": "remove_checkin", "checkin_id": "ev-0000000000000000"}, headers=POST).status_code == 422


def test_issues_says_check_in_saved_only_while_it_is_there(fx):
    c = _client(fx)
    _issue(c)
    at = c.post("/issues/pa", data={"action": "checkin", "issue_id": _issue_id(fx), "severity": "4"}, headers=POST).headers["location"]
    page = c.get(at).text
    assert "Check-in saved." in page and "Undo this check-in" in page
    ev_id = at.split("undo=")[1]
    for other in (at.replace("profile=pa", "profile=pb"), "/issues?profile=pa&msg=checkin_logged", at.replace(ev_id, "ev-" + "0" * 16)):
        page = c.get(other).text
        assert "Check-in saved." not in page and "Undo this check-in" not in page, other
    c.post("/issues/pa", data={"action": "remove_checkin", "checkin_id": ev_id}, headers=POST)
    page = c.get(at).text  # the way back in the browser, or a reload, after the Undo
    assert "Check-in saved." not in page and "Undo this check-in" not in page
    c.post("/issues/pa", data={"action": "restore_checkin", "checkin_id": ev_id}, headers=POST)
    assert "Check-in saved." in c.get(at).text


def test_a_removed_checkin_leaves_the_cache_and_comes_back(fx):
    c = _client(fx)
    _issue(c)
    iid = _issue_id(fx)
    c.post("/issues/pa", data={"action": "checkin", "issue_id": iid, "severity": "4"}, headers=POST)
    ev_id = issues.load(fx.data_root, "pa").checkins[0]["event_id"]
    issues.act(fx.data_root, "pa", {"action": "remove_checkin", "checkin_id": ev_id}, "desktop")

    conn = sqlite3.connect(":memory:")
    build(conn, fx.data_root)
    assert conn.execute("SELECT COUNT(*) FROM issue_checkins").fetchone() == (0,)
    issues.act(fx.data_root, "pa", {"action": "restore_checkin", "checkin_id": ev_id}, "desktop")
    conn = sqlite3.connect(":memory:")
    build(conn, fx.data_root)
    assert conn.execute("SELECT event_id FROM issue_checkins").fetchall() == [(ev_id,)]


def test_a_removal_under_another_profile_does_nothing(fx):
    c = _client(fx)
    _issue(c)
    iid = _issue_id(fx)
    c.post("/issues/pa", data={"action": "checkin", "issue_id": iid, "severity": "4"}, headers=POST)
    ev_id = issues.load(fx.data_root, "pa").checkins[0]["event_id"]
    with pytest.raises(UserError):
        issues.act(fx.data_root, "pb", {"action": "remove_checkin", "checkin_id": ev_id}, "desktop")
    # A hand-written event under the other profile is skipped by the replay.
    book = issues.replay([("pa", e) for _p, e in events.read(fx.data_root, issues.REPLAY_KINDS, "pa")]
                         + [("pb", events.new(issues.CHECKIN_RETRACTED, "2099-01-01T00:00:00Z", checkin_id=ev_id))])
    assert len(book.checkins) == 1 and book.skipped == 1


def test_a_checkin_can_be_dated_to_an_earlier_day(fx):
    c = _client(fx)
    _issue(c)
    iid = _issue_id(fx)
    day = (date.today() - timedelta(days=3)).isoformat()
    r = c.post("/issues/pa", data={"action": "checkin", "issue_id": iid, "severity": "2", "checkin_date": day}, headers=POST)
    assert "msg=checkin_logged" in r.headers["location"]
    assert issues.load(fx.data_root, "pa").checkins[0]["local_date"] == day
    page = c.get("/issues?profile=pa").text
    assert 'name="checkin_date"' in page and f'max="{date.today().isoformat()}"' in page


@pytest.mark.parametrize("delta, why", [(-1, "8 Dec 2026 hasn't come yet .today is 7 Dec 2026"), (issues.BACKDATE_DAYS + 1, "at most")])
def test_a_checkin_date_out_of_bounds_is_refused(delta, why):
    today = date(2026, 12, 7)
    with pytest.raises(UserError, match=why):
        issues._checkin_day({"checkin_date": (today - timedelta(days=delta)).isoformat()}, today)


def test_an_empty_checkin_date_is_today():
    assert issues._checkin_day({}, date(2026, 12, 7)) == "2026-12-07"
    assert issues._checkin_day({"checkin_date": "20261205"}, date(2026, 12, 7)) == "2026-12-05"


def test_a_term_masked_while_dismissed_is_gone_from_the_restored_draft(fx):
    doc = _staged(fx)
    review_form.save_draft(fx.data_root, "pa", doc, {"doc_type": "other", "authored_by": "Dr Zoravex"})
    assert "Zoravex" in review_files.staging_path(fx.data_root, "pa", doc).read_text(encoding="utf-8")
    review_save.dismiss(fx.data_root, "pa", doc, "desktop")
    review_mask.mask_and_rescrub(fx.data_root, "pa", "Zoravex", "names", "desktop")
    review_save.restore(fx.data_root, "pa", doc, "desktop")
    st = json.loads(review_files.staging_path(fx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert "Zoravex" not in json.dumps(st["review"]["draft"])
    assert st["review"]["record"] == review_files.record_hash(st["record"])


def test_a_removed_checkin_takes_its_red_flag_hit_and_brings_it_back(fx, monkeypatch):
    monkeypatch.setattr(redflags, "RULES", (redflags.Rule("r1", frozenset({"checkin"}), lambda ctx: True, "b"),))
    c = _client(fx)
    _issue(c)
    iid = _issue_id(fx)
    issues.act(fx.data_root, "pa", {"action": "checkin", "issue_id": iid, "severity": "4"}, "desktop")
    book = issues.load(fx.data_root, "pa")
    ev_id = book.checkins[0]["event_id"]
    assert [h["event_id"] for h in book.hits] == [ev_id]

    issues.act(fx.data_root, "pa", {"action": "remove_checkin", "checkin_id": ev_id}, "desktop")
    assert issues.load(fx.data_root, "pa").hits == []
    issues.act(fx.data_root, "pa", {"action": "restore_checkin", "checkin_id": ev_id}, "desktop")
    assert [h["event_id"] for h in issues.load(fx.data_root, "pa").hits] == [ev_id]


def _phone_checkin(fx, title):
    ev = events.new(issues.CHECKIN, "2026-12-01T10:00:00Z", via="phone", issue=title, severity=3)
    events.append(fx.data_root, "pa", "desktop", ev)
    return ev["id"]


def test_a_waiting_checkin_can_be_removed_and_brought_back(fx):
    ev_id = _phone_checkin(fx, "Right zindle")
    assert [x["event_id"] for x in issues.load(fx.data_root, "pa").unmatched] == [ev_id]
    issues.act(fx.data_root, "pa", {"action": "remove_checkin", "checkin_id": ev_id}, "desktop")
    assert issues.load(fx.data_root, "pa").unmatched == []
    issues.act(fx.data_root, "pa", {"action": "restore_checkin", "checkin_id": ev_id}, "desktop")
    assert [x["event_id"] for x in issues.load(fx.data_root, "pa").unmatched] == [ev_id]


def test_a_waiting_checkin_restored_after_its_title_was_taken_joins_the_issue(fx):
    ev_id = _phone_checkin(fx, "Right zindle")
    issues.act(fx.data_root, "pa", {"action": "remove_checkin", "checkin_id": ev_id}, "desktop")
    _issue(_client(fx), "Right zindle")
    issues.act(fx.data_root, "pa", {"action": "restore_checkin", "checkin_id": ev_id}, "desktop")
    book = issues.load(fx.data_root, "pa")
    assert book.unmatched == []
    assert [(x["event_id"], x["issue_id"]) for x in book.checkins] == [(ev_id, _issue_id(fx, "Right zindle"))]


def test_a_restored_checkin_that_joins_an_issue_moves_its_red_flag_hit_there(fx, monkeypatch):
    monkeypatch.setattr(redflags, "RULES", (redflags.Rule("r1", frozenset({"checkin"}), lambda ctx: True, "b"),))
    ev_id = _phone_checkin(fx, "Right zindle")
    assert [(h["event_id"], h["issue_id"]) for h in issues.load(fx.data_root, "pa").hits] == [(ev_id, None)]
    issues.act(fx.data_root, "pa", {"action": "remove_checkin", "checkin_id": ev_id}, "desktop")
    _issue(_client(fx), "Right zindle")
    issues.act(fx.data_root, "pa", {"action": "restore_checkin", "checkin_id": ev_id}, "desktop")
    iid = _issue_id(fx, "Right zindle")
    assert [(h["event_id"], h["issue_id"]) for h in issues.load(fx.data_root, "pa").hits] == [(ev_id, iid)]


def test_each_checkin_row_has_a_remove_button(fx):
    c = _client(fx)
    _issue(c)
    issues.act(fx.data_root, "pa", {"action": "checkin", "issue_id": _issue_id(fx), "severity": "4"}, "desktop")
    attached = issues.load(fx.data_root, "pa").checkins[0]["event_id"]
    unnamed = _phone_checkin(fx, "")
    page = c.get("/issues", params={"profile": "pa"}).text
    for ev_id in (attached, unnamed):
        assert f'name="action" value="remove_checkin"><input type="hidden" name="checkin_id" value="{ev_id}">' in page
