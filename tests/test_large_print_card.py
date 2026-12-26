"""The large-print card (`/card`) and Home's "Paper for the doctor" (owner, 26 Dec 2026): the card says what the brief says."""

import re
from datetime import date, timedelta
from html import unescape

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape
from test_brief import _ev, _verified
from test_brief_whole_list import _add, _mg, _plan

from diagnoser import allergy_log, brief, issues, medications, regimen
from diagnoser.rebuild import run_rebuild
from diagnoser.serve import app as app_module
from diagnoser.serve.app import CSP, SCRIPT_CSP, ServeState, create_app
from diagnoser.serve.card import card_router

PORT = 54398
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
# Until app.py includes the router (and lets /card keep SCRIPT_CSP), the tests attach it themselves.
REGISTERED = bool(app_module._SCRIPT_PAGE_PATH.fullmatch("/card"))


def _client(fx) -> TestClient:
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    app = create_app(state)
    if not any(getattr(r, "path", "") == "/card" for r in app.routes):
        app.include_router(card_router(state, app_module._render, app_module._load))
    c = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    assert c.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return c


def _text(html: str) -> str:
    """What the page says, in one line, without its tags."""
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _card(c, profile="pa", status=200) -> str:
    r = c.get("/card", params={"profile": profile} if profile else {})
    assert r.status_code == status, r.text
    return r.text


def _section(html: str, name: str) -> str:
    return html.split(f'aria-labelledby="card-{name}">')[1].split("</section>")[0]


def _brief(fx) -> dict:
    return brief.current(fx.data_root, fx.ctx.cache_db, "pa", limits={"issues": None})["sections"]


def _issue(fx, title, **more):
    issues.act(fx.data_root, "pa", {"action": "create", "title": title, **more}, "desktop")


def test_medicines_conditions_and_allergies_are_the_briefs(fx):
    medications.act(fx.data_root, "pa", {"action": "add", "name": "Examplepril", "item_kind": "rx", "date": "2026-02-01",
                                          "dose_amount": "5", "dose_unit": "mg", "frequency": "once a day"}, "desktop")
    for n in range(brief.LIMITS["issues"] + 2):  # more than one page of the brief lists
        _issue(fx, f"Zindle condition {n}")
    allergy_log.act(fx.data_root, "pa", {"action": "add", "substance": "Synthetic peanut", "reaction": "rash"}, "desktop", "2026-11-30")
    run_rebuild(fx.ctx, fx.cfg)
    html, s = _card(_client(fx)), _brief(fx)

    (med,) = s["medications"]["rows"]
    said = _text(_section(html, "medicines"))
    assert f"{med['name']} {med['dose']} Since: 1 Feb 2026" in said
    titles = [r["title"] for r in s["issues"]["rows"]]
    assert len(titles) == brief.LIMITS["issues"] + 2  # none is cut
    assert all(t in _section(html, "conditions") for t in titles)
    (allergy,) = s["allergies"]["rows"]
    said = _text(_section(html, "allergies"))
    assert f"{allergy['substance']} Reaction: rash" in said and "not recorded" not in said
    assert "Abnormal labs" not in html and "large-card" in html


def test_planned_and_stopped_medicines_are_not_listed_as_taken_now(fx):
    soon, later = (date.today() + timedelta(days=30)).isoformat(), (date.today() + timedelta(days=60)).isoformat()
    _add(fx, 1, "Nowmed", "2026-01-01", **_mg(1))
    planned = _add(fx, 2, "Latermed", soon, **_mg(2))
    _plan(fx, 2, planned, (soon, later))
    stopped = _add(fx, 3, "Stoppedmed", "2026-01-01", **_mg(3))
    _ev(fx, regimen.STOPPED, "2026-01-07T09:00:00Z", item_id=stopped, date=(date.today() - timedelta(days=9)).isoformat(), precision="day")
    run_rebuild(fx.ctx, fx.cfg)
    html = _card(_client(fx))
    now, _heading, ahead = _section(html, "medicines").partition("<h3>Planned, not taken today</h3>")
    assert "Nowmed" in now and "Latermed" not in now
    assert "Latermed" in ahead and f"Next from: {brief.day_words(soon)}" in _text(ahead)
    assert "Stoppedmed" not in html


def test_an_empty_card_never_reads_as_no_allergies(fx):
    run_rebuild(fx.ctx, fx.cfg)
    html, s = _card(_client(fx)), _brief(fx)
    assert "Allergies: not recorded" in _text(_section(html, "allergies"))
    assert s["medications"]["nothing"] in _text(_section(html, "medicines"))
    assert "No active issues recorded for this profile." in _section(html, "conditions")
    assert "NKA" not in html


def test_the_persons_own_answer_prints_nka_with_its_day(fx):
    run_rebuild(fx.ctx, fx.cfg)
    seen = allergy_log.standing(fx.data_root, "pa").seen
    allergy_log.act(fx.data_root, "pa", {"action": "none", "seen": seen}, "desktop", "2026-11-30")
    assert "Allergies: NKA (patient's own answer, 30 Nov 2026)" in _text(_card(_client(fx)))


def test_an_allergy_a_paper_may_name_is_said_to_be_unconfirmed(fx):
    _verified(fx, "e000000000000002", allergies=[{"substance": "Synthetic maybe", "certainty": "suspected", "page": 1}])
    run_rebuild(fx.ctx, fx.cfg)
    said = _text(_section(_card(_client(fx)), "allergies"))
    assert "Synthetic maybe (not confirmed)" in said


def test_what_is_typed_is_escaped(fx):
    medications.act(fx.data_root, "pa", {"action": "add", "name": "<b>med</b>", "item_kind": "rx", "date": "2026-02-01"}, "desktop")
    _issue(fx, "<script>x</script>")
    allergy_log.act(fx.data_root, "pa", {"action": "add", "substance": "<i>nut</i>"}, "desktop", "2026-11-30")
    run_rebuild(fx.ctx, fx.cfg)
    html = _card(_client(fx))
    for typed in ("<b>med</b>", "<script>x</script>", "<i>nut</i>"):
        assert typed not in html and str(escape(typed)) in html


def test_a_database_behind_the_files_shows_why_and_no_card(fx):
    run_rebuild(fx.ctx, fx.cfg)
    medications.act(fx.data_root, "pa", {"action": "add", "name": "Latemed", "item_kind": "rx", "date": "2026-02-01"}, "desktop")
    html = _card(_client(fx), status=422)
    assert "doesn&#39;t match" in html and "large-card" not in html and 'href="/setup"' in html


def test_no_database_yet_says_what_to_do(fx):
    html = _card(_client(fx), status=422)
    assert "there is no cache yet" in html and "large-card" not in html and 'href="/setup"' in html


def test_papers_newer_than_the_database_warn_and_take_the_print_button_away(fx):
    run_rebuild(fx.ctx, fx.cfg)
    _verified(fx, "e000000000000003")
    html = _card(_client(fx))
    assert "an allergy or a result may be missing here" in html and "data-print" not in html


def test_no_person_is_not_a_dead_end(fx):
    (fx.data_root / "private" / "profiles.toml").write_text("", encoding="utf-8")
    html = _card(_client(fx), profile="")
    assert 'href="/setup#add-person"' in html and "large-card" not in html


def test_the_card_has_a_print_button_and_the_script_that_shows_it(fx):
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    r = c.get("/card")
    assert "data-print hidden>Print</button>" in r.text and 'src="/static/brief-preview.js"' in r.text
    assert r.headers["content-security-policy"] == (SCRIPT_CSP if REGISTERED else CSP)


def test_home_has_the_paper_for_the_doctor_and_the_card(fx):
    c = _client(fx)  # with no database yet
    html = c.get("/").text
    assert 'href="/briefs?profile=pa#make" class="btn-link big">Paper for the doctor</a>' in html
    assert 'href="/card?profile=pa"' in html
    assert html.index('id="doctor-paper"') < html.index('id="add-papers"')
    assert c.get("/briefs", params={"profile": "pa"}).status_code == 200


def test_home_with_no_person_offers_the_first_one_instead(fx):
    (fx.data_root / "private" / "profiles.toml").write_text("", encoding="utf-8")
    html = _client(fx).get("/").text
    assert "Add the first person" in html and "Paper for the doctor" not in html
