"""The fixed emergency words stand beside every place a person types a symptom, word for word, and are never printed."""

import re
from pathlib import Path

from fastapi.testclient import TestClient
from ideas_docs import Shelf
from test_brief_preview import _assemble
from test_phone_notes import _issue, _note

from diagnoser import brief, events, issues
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8799
ORIGIN = f"http://127.0.0.1:{PORT}"
TEMPLATES = Path(brief.__file__).parent / "serve" / "templates"
WORDS = ("If something is new and sudden, such as chest pressure, severe trouble breathing, weakness or numbness down one side, trouble speaking, "
         "a drooping face, sudden loss of sight, the worst headache of your life, vomiting blood, or black or bloody stool, "
         "don't wait for this page: call your local emergency number now.")


def _said(html):
    return re.findall(r'<p class="banner warn emergency(?: large)?">(.*?)</p>', html)


def test_every_place_carries_the_same_words(fx):
    c = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    briefs, home = c.get("/briefs?profile=pa").text, c.get("/?profile=pa").text
    assert _said(briefs) == [WORDS] and _said(home) == [WORDS, WORDS]
    assert briefs.index(WORDS) < briefs.index('id="brief-questions-input"')
    note = home.index('id="home-quick-note"')
    assert note < home.rindex(WORDS) < home.index('id="home-note-text"')
    # In large type before anything else on the first page, and nowhere else (owner, 26 Dec 2026).
    large = '<p class="banner warn emergency large">'
    assert home.count(large) == 1 and home.index("<h1>") < home.index(large) < home.index("<h2") and large not in briefs
    page = c.get("/issues?profile=pa").text
    assert _said(page) == [WORDS] and page.index('id="add"') < page.index(WORDS)  # no issue yet: the new-issue form's
    c.post("/issues/pa", data={"action": "create", "title": "Knee ache"}, headers={"Origin": ORIGIN})
    page = c.get("/issues?profile=pa").text
    assert _said(page) == [WORDS, WORDS]  # one for an issue's history and check-in, which stand together; one for the new-issue form
    ask(fx)
    page = c.get("/issues?profile=pa").text
    assert _said(page) == [WORDS, WORDS] and page.index(WORDS) < page.index("Questions about possible causes") < page.index("History questions:")
    assert page.index(WORDS) < page.index("History questions:") < page.index('id="checkin-') < page.rindex(WORDS)


def ask(fx):
    """An AI tool's questions about the one issue there is."""
    ((_profile, issue_id),) = issues.load(fx.data_root, "pa").issues
    questions = [{"question": "Is it worse at night?", "why": "Synthetic reason"}]
    events.append(fx.data_root, "pa", "desktop", events.new(issues.ASKED, "2099-01-01T00:00:00Z", issue_id=issue_id, ask_id="ask-00000000000000aa", by="agent", questions=questions))
    book = issues.load(fx.data_root, "pa")
    assert book.asks and not book.skipped


def test_a_note_from_the_phone_is_edited_beside_the_words(fx):
    _issue(fx)
    c = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    assert _said(c.get("/phone?profile=pa").text) == []  # no note: nothing to type
    _note(fx)
    _note(fx, note="Zindle ache again", rid="r-901")
    page = c.get("/phone?profile=pa").text
    assert _said(page) == [WORDS] and page.count('name="notes"') == 2 and page.index(WORDS) < page.index('name="triggers"')


def test_an_issue_started_from_a_paper_s_symptom_stands_beside_the_words(fx):
    shelf = Shelf(fx)
    doc = shelf.put("journal")
    shelf.verify(doc, cond_0_said="clinician", cond_1_said="idea")
    run_rebuild(fx.ctx, fx.cfg)
    c = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    page = c.get(f"/review/pa/{doc}/rows").text
    assert _said(page) == [WORDS] and page.index(WORDS) < page.index("Start an issue from this")


def test_the_words_live_in_one_place_and_never_on_the_brief(fx):
    assert [p.name for p in TEMPLATES.glob("*.html") if "new and sudden" in p.read_text(encoding="utf-8")] == ["_emergency.html"]
    run_rebuild(fx.ctx, fx.cfg)
    assert "new and sudden" not in brief.render_html(_assemble(fx))
