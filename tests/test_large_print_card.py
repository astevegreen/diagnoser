"""The large-print card (`/card`) and Home's "Paper for the doctor" (owner, 26 Dec 2026): the card says what the brief says."""

import re
from datetime import date, timedelta
from html import unescape
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape
from test_brief import _ev, _profiles, _verified
from test_brief_allergies import PEANUT, _staged
from test_brief_whole_list import _add, _mg, _plan

from diagnoser import allergy_log, brief, issues, medications, papers_left, regimen
from diagnoser.fixtures import OWNER, SPOUSE
from diagnoser.rebuild import run_rebuild
from diagnoser.serve import app as app_module, nav
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import SCRIPT_CSP, ServeState

PORT = 54398
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def _client(fx) -> TestClient:
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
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


class _Printed(HTMLParser):
    """The page's words that print: everything outside a `.no-print` element."""

    VOID = {"br", "img", "input", "meta", "link", "hr", "source", "col"}

    def __init__(self, html: str) -> None:
        super().__init__()
        self.open: list[bool] = []
        self.words: list[str] = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag not in self.VOID:
            self.open.append("no-print" in (dict(attrs).get("class") or "").split())

    def handle_endtag(self, tag):
        if tag not in self.VOID and self.open:
            self.open.pop()

    def handle_data(self, data):
        if not any(self.open):
            self.words.append(data)


def _printed(html: str) -> str:
    return " ".join(" ".join(_Printed(html).words).split())


def _brief(fx) -> dict:
    return brief.current(fx.data_root, fx.ctx.cache_db, "pa", limits={"issues": None})["sections"]


def _issue(fx, title, **more):
    issues.act(fx.data_root, "pa", {"action": "create", "title": title, **more}, "desktop")


def test_medicines_issues_and_allergies_are_the_briefs(fx):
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
    assert all(t in _section(html, "issues") for t in titles)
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
    assert "No active issues recorded for this profile." in _section(html, "issues")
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
    assert "there is no records database yet" in html and "large-card" not in html and 'href="/setup"' in html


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
    assert r.headers["content-security-policy"] == SCRIPT_CSP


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


def test_papers_still_waiting_are_said_on_paper(fx, monkeypatch):
    waiting = {"known": True, "unread": 2, "unchecked": 1, "unsorted": 0, "new_files": 0, "unreachable": False}
    monkeypatch.setattr(papers_left, "waiting", lambda cfg, profile: dict(waiting))
    run_rebuild(fx.ctx, fx.cfg)
    said = _printed(_card(_client(fx)))
    assert "2 papers in the folder haven't been read yet, so anything in them, such as a result, a medicine or an allergy, isn't on this page." in said
    assert "1 paper was read but not checked yet, so anything in it, such as a result, a medicine or an allergy, may be missing from this page." in said


def test_unchecked_differences_are_said_on_paper(fx):
    for name in ("Examplepril", "Demostatin"):
        medications.act(fx.data_root, "pa", {"action": "add", "name": name, "item_kind": "rx", "date": "2026-02-01"}, "desktop")
    _verified(fx, "e000000000000004", med_mentions=[{"name_raw": "Sampleformin", "context": "med_list", "page": 1}])
    run_rebuild(fx.ctx, fx.cfg)
    n = _brief(fx)["medications"]["open_reconciliation"]
    assert n > 1
    assert f"{n} differences between this list and the patient's papers are not checked yet" in _printed(_card(_client(fx)))


def test_an_imported_file_that_is_gone_is_said_on_paper_above_the_allergies(fx, monkeypatch):
    monkeypatch.setattr(allergy_log.Standing, "unchecked", property(lambda self: True))
    allergy_log.act(fx.data_root, "pa", {"action": "add", "substance": "Synthetic peanut"}, "desktop", "2026-11-30")
    run_rebuild(fx.ctx, fx.cfg)
    said = _printed(_section(_card(_client(fx)), "allergies"))
    assert said.index(f"Allergies: {brief.MAY_BE_ONE}") < said.index("Synthetic peanut")


def test_no_listed_allergy_but_a_paper_that_may_name_one_is_said_on_paper(fx):
    run_rebuild(fx.ctx, fx.cfg)
    _staged(fx, allergies=[PEANUT])
    assert f"Allergies: {brief.MAY_BE_ONE}" in _printed(_section(_card(_client(fx)), "allergies"))


def test_the_number_of_papers_prints_without_a_basis(fx):
    for doc in ("e000000000000005", "e000000000000006"):
        _verified(fx, doc, allergies=[{"substance": "Synthetic peanut", "page": 1}])
    run_rebuild(fx.ctx, fx.cfg)
    (row,) = _brief(fx)["allergies"]["rows"]
    assert row["papers"] == 2 and not row["basis"]
    assert "Basis: 2 papers" in _printed(_section(_card(_client(fx)), "allergies"))


def _own(fx, profile: str, word: str) -> None:
    medications.act(fx.data_root, profile, {"action": "add", "name": f"{word}med", "item_kind": "rx", "date": "2026-02-01"}, "desktop")
    issues.act(fx.data_root, profile, {"action": "create", "title": f"{word} issue"}, "desktop")
    allergy_log.act(fx.data_root, profile, {"action": "add", "substance": f"{word} nut"}, "desktop", "2026-11-30")


def test_one_persons_card_never_holds_anothers(fx):
    _own(fx, "pa", "Alphaword")
    _own(fx, "pb", "Betaword")
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    for html in (_card(c, profile="pb"), _card(c, profile="")):  # then the choice stays, without an address that names it
        card = html.split('<div class="large-card">')[1].split("</main>")[0]
        assert f"Name: {SPOUSE}" in _text(card) and OWNER not in card
        assert all(f"Betaword{end}" in card for end in ("med", " issue", " nut")) and "Alphaword" not in card


@pytest.mark.parametrize("path, field, value", [("/settings/theme", "theme", "dark"), ("/settings/text-size", "size", "xlarge")])
def test_a_look_picked_on_the_card_comes_back_to_the_same_person(fx, path, field, value):
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    back = re.search(r'name="next" value="([^"]*)"', _card(c, profile="pb"))[1]
    assert back == "/card?profile=pb"
    r = c.post(path, data={field: value, "next": back}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == back


def test_an_unknown_person_changes_no_choice(fx):
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    assert c.get("/card", params={"profile": "pb"}).headers.get("set-cookie")
    assert not c.get("/card", params={"profile": "zz"}).headers.get("set-cookie")


def test_a_broken_machine_config_is_not_said_to_be_nobody_added(fx, monkeypatch):
    for module in (app_module, nav):  # the card reads it from the first, the sidebar from the second
        monkeypatch.setattr(module, "_load", lambda state: None)
    html = _card(_client(fx))
    assert "This computer isn't set up yet." in unescape(html) and 'href="/setup"' in html
    assert "No person has been added" not in html


def test_the_birth_date_prints_on_the_card(fx):
    _profiles(fx, "birth_date = 1979-04-17")
    run_rebuild(fx.ctx, fx.cfg)
    assert "Date of birth: 17 Apr 1979" in _printed(_card(_client(fx)))
