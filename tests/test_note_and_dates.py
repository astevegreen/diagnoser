"""What a person typed is kept as they typed it: a quick note can start an issue from its own words, and a new dose with no
date gets none, not the day it was typed in. Synthetic entries only."""

import re
from datetime import date
from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import brief, events, issues, medications, regimen
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8801
ORIGIN = f"http://127.0.0.1:{PORT}"
NOTE = "dizzy when standing up, three mornings this week"


@pytest.fixture
def c(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _send(c, **data):
    return c.post("/home/quick-note/pa", data=data, headers={"Origin": ORIGIN})


def _draft(c):
    html = unescape(_send(c, action="draft", note=NOTE).text)
    return html, re.search(r'name="form_id" value="([0-9a-f]{16})"', html)[1]


def test_a_note_with_no_issue_is_saved_as_a_new_one_with_one_press(fx, c):
    html, form_id = _draft(c)
    assert "come back to log this note" not in html and '<option value="new" selected>' in html
    assert re.search(r'id="home-note-title"[^>]*value="dizzy when standing up', html) and f">{NOTE}</textarea>" in html
    sent = {"action": "confirm", "form_id": form_id, "issue_id": "new", "title": "Dizzy when standing up", "notes": NOTE,
            "checkin_date": date.today().isoformat()}
    for _press in range(2):  # a second press adds nothing
        r = _send(c, **sent)
        assert r.status_code == 303 and "msg=note_issue_started" in r.headers["location"]
        said = "Saved: a new issue, with your note as its first check-in."
        assert said in c.get(r.headers["location"]).text and said not in c.get("/?profile=pa&msg=note_issue_started").text
    book = issues.load(fx.data_root, "pa")
    (checkin,) = book.ordered_checkins()
    assert [i["title"] for i in book.issues.values()] == ["Dizzy when standing up"]
    assert checkin["notes"] == NOTE and (("pa", checkin["issue_id"]) in book.issues)
    assert "your note as its first check-in" in c.get(r.headers["location"]).text


def test_a_refused_new_issue_keeps_the_words_and_saves_nothing(fx, c):
    _html, form_id = _draft(c)
    r = _send(c, action="confirm", form_id=form_id, issue_id="new", title=" ", notes=NOTE)
    html = unescape(r.text)
    assert r.status_code == 422 and "give the new issue a short name" in html and f">{NOTE}</textarea>" in html
    assert '<option value="new" selected>' in html
    assert not issues.load(fx.data_root, "pa").issues


def test_with_issues_the_person_picks_and_a_new_one_is_offered(fx, c):
    issues.act(fx.data_root, "pa", {"action": "create", "title": "Knee ache"}, "desktop")
    html, _form_id = _draft(c)
    assert "Knee ache" in html and '<option value="new">Something new' in html


def test_a_new_dose_without_a_date_claims_none(fx, c):
    item = "it-00000000000000d2"
    for n, ev in enumerate((events.new(regimen.ADDED, item_id=item, name="Examplestatin", item_kind="rx", ingredients=["Examplestatin"]),
                            events.new(regimen.STARTED, item_id=item, date="2024-04", precision="month", dose_amount=20, dose_unit="mg"))):
        events.append(fx.data_root, "pa", "desktop", ev | {"ts": f"2026-01-05T09:0{n}:00Z"})
    form = unescape(c.get("/medications?profile=pa").text).split('name="action" value="change"')[1].split("</form>")[0]
    assert re.search(rf'id="change-{item}-date"[^>]*value=""', form)  # it offers no date of its own
    r = c.post("/medications/pa", data={"action": "change", "item_id": item, "dose_amount": "40", "dose_unit": "mg"}, headers={"Origin": ORIGIN})
    assert "msg=med_changed" in r.headers["location"]
    assert medications.load(fx.data_root, "pa").open[item]["start_precision"] == "unknown"
    run_rebuild(fx.ctx, fx.cfg)
    made = brief.current(fx.data_root, fx.ctx.cache_db, "pa")
    (row,) = made["sections"]["medications"]["rows"]
    assert (row["dose"], row["since"], row["taking_since"]) == ("40 mg", "start date not given", "2024-04")
    assert "start date not given; taking it since Apr 2024" in brief.render_html(made)


def test_a_medicine_added_without_a_date_claims_none(fx, c):
    c.post("/medications/pa", data={"action": "add", "name": "Longtaken", "item_kind": "rx", "taking_now": "yes", "dose_amount": "5", "dose_unit": "mg"},
           headers={"Origin": ORIGIN})
    run_rebuild(fx.ctx, fx.cfg)
    made = brief.current(fx.data_root, fx.ctx.cache_db, "pa")
    (row,) = made["sections"]["medications"]["rows"]
    assert row["since"] == "start date not given" and date.today().isoformat() not in str(row)
