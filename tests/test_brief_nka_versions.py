"""What each version of the brief says when no allergy is listed: the preview, Save as PDF, both range views and what agents
read. The rules behind it are in `test_brief_allergies.py`."""

import json

import pytest
from test_brief import _verified
from test_brief_allergies import DAY, DOC, NKA, NOT_CONFIRMED, NOT_RECORDED, _act, _event, _staged, _two_pages, afx, page  # noqa: F401

from diagnoser import allergy_log, brief, brief_agent
from diagnoser.rebuild import run_rebuild

WORDS = "NKA (patient's own answer, 30 Nov 2026)"  # the owner's, 25 Dec 2026


@pytest.mark.parametrize("state", ["answered", "a mention since", "waits in Review", "nothing"])
def test_every_version_says_the_same(afx, monkeypatch, state):  # noqa: F811
    if state != "nothing":
        _act(afx, "none")
    if state == "a mention since":
        _verified(afx, DOC, notes=[{"page": 1, "text": "Rash with sulfa."}])
    elif state == "waits in Review":
        _staged(afx, allergies=[{"substance": "sulfa", "page": 1}])
    run_rebuild(afx.ctx, afx.cfg)
    printed = {"answered": NKA, "nothing": NOT_RECORDED}.get(state, NOT_CONFIRMED)
    # An agent isn't told of a mention, because it can come from a paper in Review, which none reads.
    agents = WORDS if state == "answered" else "not recorded"
    monkeypatch.setattr(brief, "_printed", lambda _path: _two_pages())
    for view in ("printed", "set"):
        html = brief.render_html(brief.current(afx.data_root, afx.ctx.cache_db, "pa", DAY, view=view))
        assert printed in html and "sulfa" not in html.split('<section id="allergies">')[1].split("</section>")[0]
        brief.render(afx.cfg, afx.ctx.cache_db, "pa", DAY, view=view)  # as Save as PDF and `brief render` do
        assert printed in (brief.export_dir(afx.data_root, "pa", DAY) / brief.HTML).read_text(encoding="utf-8")
        for more in ({"day": DAY}, {"today": DAY, "view": view}):  # the saved one and the live one
            shown = json.loads(brief_agent.show(afx.data_root, afx.ctx.cache_db, "pa", **more))["sections"]["allergies"]
            assert shown["instead"] == agents and shown["none_known"] == (DAY if state == "answered" else None)


@pytest.mark.parametrize("where", ["paper", "own words", "waiting in Review", "nothing", "denial"])
def test_with_no_answer_it_says_not_confirmed_only_when_something_may_name_one(page, where):  # noqa: F811
    fx, client = page
    if where == "paper":
        _verified(fx, DOC, notes=[{"page": 1, "text": "Rash with zindol."}])
    elif where == "own words":
        _event(fx, "checkin_logged", issue_id="is-1", severity=3, note="Hives after zindol")
    elif where == "waiting in Review":
        _staged(fx, allergies=[{"substance": "zindol", "page": 1}])
    elif where == "denial":
        _verified(fx, DOC, allergies=[{"substance": "No known allergies", "page": 1}])
    run_rebuild(fx.ctx, fx.cfg)
    want = NOT_RECORDED if where in ("nothing", "denial") else NOT_CONFIRMED
    html = client.get("/briefs/pa/preview").text
    assert want in html and "zindol" not in html and "NKA" not in html
    assert allergy_log.standing(fx.data_root, "pa").maybe == (want == NOT_CONFIRMED)
    _act(fx, "add", substance="Synthetic peanut")  # one on the list ends it
    run_rebuild(fx.ctx, fx.cfg)
    assert want not in client.get("/briefs/pa/preview").text
