"""Words an ordinary person can use, on the pages they see (AI playtest round of 25 Dec 2026). Synthetic people only."""

import json
import re
from html import unescape

import pytest
from fastapi.testclient import TestClient
from test_brief_preview import _assemble

from diagnoser import brief, inventory
from diagnoser.fixtures import stage_review_demo, write_demo_brief
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import _profiles, ServeState

PORT = 8795
ORIGIN = f"http://127.0.0.1:{PORT}"
DAY = "2026-11-30"


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _text(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def test_home_says_what_the_ai_question_means_and_keeps_the_details_for_the_technical_owner(fx):
    text = _text(_client(fx).get("/").text)
    assert "can't read your records through Diagnoser until you confirm two privacy settings" in text
    assert "with what is on your privacy lists hidden" in text  # the fact itself: what they could read
    assert text.count("refuse to run") == 1 and "For whoever types commands: these are the Agent data settings" in text


def test_the_review_page_names_the_person_and_says_what_hiding_does(fx):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    doc = sha256_file(fx.files["letterhead"])[:16]
    c = _client(fx)
    name = dict(_profiles(fx.data_root))["pa"]
    text = _text(c.get(f"/review/pa/{doc}").text)
    assert name and name != "pa" and f"Add it to {name}'s privacy list" in text and "Profile pa" not in text
    assert "hides it in every paper it has read, checked or not, and from AI tools" in text and "Gemini" in text
    assert "re-scrub" not in text and "staged" not in text


@pytest.mark.parametrize(("n", "line", "link"), [
    (1, "1 difference between this list and the patient's papers is not checked yet", "Check it on Medications"),
    (3, "3 differences between this list and the patient's papers are not checked yet", "Check them on Medications"),
])
def test_the_brief_says_what_is_still_to_compare_and_the_screen_says_where(fx, monkeypatch, n, line, link):
    run_rebuild(fx.ctx, fx.cfg)
    b = _assemble(fx)
    b["sections"]["medications"]["open_reconciliation"] = n
    monkeypatch.setattr(brief, "current", lambda *a, **kw: b)
    saved, screen = _text(brief.render_html(b)), _client(fx).get("/briefs/pa/preview").text
    assert line in saved and link not in saved and "reconciled" not in saved
    assert line in _text(screen) and link in _text(screen) and 'href="/medications?profile=pa#paper-medicines"' in screen


def test_a_saved_brief_says_how_many_pages_are_the_summary(fx):
    write_demo_brief(fx, "pa", DAY)  # a PDF of two pages
    c = _client(fx)
    page = lambda: _text(c.get(f"/briefs/pa/{DAY}").text)  # noqa: E731
    saved = fx.data_root / "exports" / "pa" / f"{DAY}-brief" / brief.INPUT
    held = {"kind": brief.KIND, "profile": "pa"}
    saved.write_text(json.dumps(held), encoding="utf-8")
    assert "2 pages: the summary first, then copies of any pages it cites from your papers" in page()  # saved by an older version
    saved.write_text(json.dumps(held | {"brief_pages": 1}), encoding="utf-8")
    assert "2 pages: 1 page of summary, then 1 page copied from your papers" in page()
    saved.write_text(json.dumps(held | {"brief_pages": 2}), encoding="utf-8")
    assert "2 pages of summary" in page() and "copied from" not in page()
    assert "one-page" not in _text(c.get("/briefs?profile=pa").text).casefold()
