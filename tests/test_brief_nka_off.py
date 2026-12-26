"""NKA is off (`allergy_log.NKA_PRINTS`) while the owner decides how it is worded: no route prints it or asks for it, and the
allergies on the list work as ever."""

import json

import pytest
from test_brief import _verified
from test_brief_allergies import DAY, DOC, NKA, NOT_RECORDED, PEANUT, POST, _act, _event, _staged, _two_pages, afx, page  # noqa: F401

from diagnoser import allergy_log, brief, brief_agent, events
from diagnoser.errors import UserError
from diagnoser.rebuild import run_rebuild

MAY_BE = "<h3>Allergies: not confirmed. Please ask the patient.</h3>"  # the owner's words, 25 Dec 2026
GONE = ("NKA", "Any allergies?", "No known allergies", "You said on", "This isn't an allergy of mine", "Not an allergy of yours", "Couldn't be read", "been read yet", "names an allergy")


@pytest.fixture
def answered(page, monkeypatch):  # noqa: F811
    """A person who pressed No known allergies while it was on, with everything there that the page would ask about."""
    fx, client = page
    with monkeypatch.context() as m:
        m.setattr(allergy_log, "NKA_PRINTS", True)
        _act(fx, "none")
        assert allergy_log.standing(fx.data_root, "pa").nka
    monkeypatch.setattr(allergy_log, "not_read", lambda *_: pytest.fail("counted"))
    return fx, client


def test_it_is_off():
    assert allergy_log.NKA_PRINTS is False


@pytest.mark.parametrize("mention", [False, True])
def test_no_route_prints_nka_or_asks_for_it(answered, monkeypatch, mention):
    fx, client = answered
    said, agents_said = (MAY_BE if mention else NOT_RECORDED), "not recorded"
    if mention:
        _verified(fx, DOC, notes=[{"page": 1, "text": "Rash with sulfa."}])
        _event(fx, "checkin_logged", issue_id="is-1", severity=3, note="Hives")
        run_rebuild(fx.ctx, fx.cfg)
    for agents in (False, True):
        for view in ("printed", "set"):
            html = brief.render_html(brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY, agents=agents, view=view))
            assert said in html and "NKA" not in html and "sulfa" not in html
    preview, briefs = client.get("/briefs/pa/preview"), client.get("/briefs?profile=pa")
    assert preview.status_code == briefs.status_code == 200 and said in preview.text
    for html in (preview.text, briefs.text):
        box = html[html.index('<section id="allergies">'):].split("</section>")[0]
        assert not [w for w in GONE if w in box] and "Add an allergy" in box
    monkeypatch.setattr(brief, "_printed", lambda _path: _two_pages())
    for view in ("printed", "set"):
        brief.render(fx.cfg, fx.ctx.cache_db, "pa", DAY, view=view)  # as Save as PDF and `brief render` do
        folder = brief.export_dir(fx.data_root, "pa", DAY)
        html = (folder / brief.HTML).read_text(encoding="utf-8")
        assert said in html and "NKA" not in html
        for day in (DAY, None):
            shown = json.loads(brief_agent.show(fx.data_root, fx.ctx.cache_db, "pa", day=day, today=None if day else DAY))["sections"]["allergies"]
            assert shown["none_known"] is None and shown["instead"] == agents_said


def test_a_brief_saved_while_it_was_on_reaches_agents_without_it(answered, monkeypatch):
    fx, _client = answered
    monkeypatch.setattr(brief, "_printed", lambda _path: _two_pages())
    brief.render(fx.cfg, fx.ctx.cache_db, "pa", DAY)
    path = brief.export_dir(fx.data_root, "pa", DAY) / brief.INPUT
    data = json.loads(path.read_text(encoding="utf-8"))
    data["sections"]["allergies"]["none_known"] = DAY
    path.write_text(json.dumps(data), encoding="utf-8")
    shown = json.loads(brief_agent.show(fx.data_root, fx.ctx.cache_db, "pa", day=DAY))["sections"]["allergies"]
    assert shown["none_known"] is None and shown["instead"] == "not recorded"


@pytest.mark.parametrize("action", ["none", "undo_none", "not_mine", "undo_not_mine"])
def test_a_page_left_open_cant_answer(answered, action):
    fx, client = answered
    before = events.read(fx.data_root, allergy_log.KINDS, "pa")
    r = client.post("/briefs/pa/allergies", data={"action": action, "sentence": "0" * 16}, headers=POST)
    assert r.status_code == 422 and "nothing to answer" in r.text
    assert events.read(fx.data_root, allergy_log.KINDS, "pa") == before and len(before) == 1  # the saved answer stays


def test_adding_and_removing_work_as_before_and_the_answer_comes_back_with_the_switch(answered, monkeypatch):
    fx, client = answered
    monkeypatch.undo()
    assert client.post("/briefs/pa/allergies", data={"action": "add", "substance": "Synthetic latex"}, headers=POST).status_code == 303
    assert "Synthetic latex" in client.get("/briefs/pa/preview").text and "Take off" in client.get("/briefs?profile=pa").text
    ident = allergy_log.standing(fx.data_root, "pa").added[0]["id"]
    client.post("/briefs/pa/allergies", data={"action": "remove", "allergy": ident}, headers=POST)
    assert NOT_RECORDED in client.get("/briefs/pa/preview").text and "Put back" in client.get("/briefs?profile=pa").text
    with pytest.raises(UserError, match="leave the list empty"):
        _act(fx, "add", substance="none")
    monkeypatch.setattr(allergy_log, "NKA_PRINTS", True)
    assert allergy_log.standing(fx.data_root, "pa").asks  # adding one ended it, on or off


def test_a_papers_allergy_is_listed(page):  # noqa: F811
    fx, client = page
    _verified(fx, DOC, allergies=[PEANUT])
    run_rebuild(fx.ctx, fx.cfg)
    assert "Synthetic peanut" in client.get("/briefs/pa/preview").text and "From your papers: Synthetic peanut." in client.get("/briefs?profile=pa").text
    assert NKA not in client.get("/briefs/pa/preview").text


@pytest.mark.parametrize("where", ["paper", "own words", "waiting in Review", "nothing", "denial"])
def test_the_brief_says_not_confirmed_only_when_something_may_name_one(answered, where):
    fx, client = answered
    if where == "paper":
        _verified(fx, DOC, notes=[{"page": 1, "text": "Rash with zindol."}])
    elif where == "own words":
        _event(fx, "checkin_logged", issue_id="is-1", severity=3, note="Hives after zindol")
    elif where == "waiting in Review":
        _staged(fx, allergies=[{"substance": "zindol", "page": 1}])
    elif where == "denial":
        _verified(fx, DOC, allergies=[{"substance": "No known allergies", "page": 1}])
    run_rebuild(fx.ctx, fx.cfg)
    want = NOT_RECORDED if where in ("nothing", "denial") else MAY_BE
    html = client.get("/briefs/pa/preview").text
    assert want in html and "zindol" not in html
    said = allergy_log.standing(fx.data_root, "pa")
    assert said.maybe == (want == MAY_BE) and not (said.mentions or said.recorded or said.waiting)
    assert json.loads(brief_agent.show(fx.data_root, fx.ctx.cache_db, "pa", today=DAY))["sections"]["allergies"]["instead"] == "not recorded"
    _act(fx, "add", substance="Synthetic peanut")  # one on the list ends it
    run_rebuild(fx.ctx, fx.cfg)
    assert want not in client.get("/briefs/pa/preview").text
