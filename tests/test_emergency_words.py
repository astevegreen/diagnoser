"""The fixed emergency words stand beside every place a person types a symptom, word for word, and are never printed."""

import re
from pathlib import Path

from fastapi.testclient import TestClient
from test_brief_preview import _assemble

from diagnoser import brief
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import ServeState, create_app

PORT = 8799
ORIGIN = f"http://127.0.0.1:{PORT}"
TEMPLATES = Path(brief.__file__).parent / "serve" / "templates"
WORDS = ("If something is new and sudden, such as chest pressure, severe trouble breathing, weakness or numbness down one side, trouble speaking, "
         "a drooping face, sudden loss of sight, the worst headache of your life, vomiting blood, or black or bloody stool, "
         "don't wait for this page: call your local emergency number now.")


def _said(html):
    return re.findall(r'<p class="banner warn emergency">(.*?)</p>', html)


def test_every_place_carries_the_same_words(fx):
    c = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    briefs, home = c.get("/briefs?profile=pa").text, c.get("/?profile=pa").text
    assert _said(briefs) == [WORDS] and _said(home) == [WORDS]
    assert briefs.index(WORDS) < briefs.index('id="brief-questions-input"')
    assert home.index(WORDS) < home.index('id="home-note-text"')
    page = c.get("/issues?profile=pa").text
    assert _said(page) == [WORDS] and page.index('id="add"') < page.index(WORDS)  # no issue yet: the new-issue form's
    c.post("/issues/pa", data={"action": "create", "title": "Knee ache"}, headers={"Origin": ORIGIN})
    page = c.get("/issues?profile=pa").text
    assert _said(page) == [WORDS, WORDS]  # one for an issue's history and check-in, which stand together; one for the new-issue form
    assert page.index(WORDS) < page.index("History questions:") < page.index('id="checkin-') < page.rindex(WORDS)


def test_the_words_live_in_one_place_and_never_on_the_brief(fx):
    assert [p.name for p in TEMPLATES.glob("*.html") if "new and sudden" in p.read_text(encoding="utf-8")] == ["_emergency.html"]
    run_rebuild(fx.ctx, fx.cfg)
    assert "new and sudden" not in brief.render_html(_assemble(fx))
