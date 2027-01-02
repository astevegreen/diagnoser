"""From a document's symptom to an issue (symptom_links.py): the two forms on the Rows page, the links a correction keeps,
an issue's end, and what an agent working on another issue sees (evidence.py). All of it invented."""

import copy
import json
import re
import sqlite3
from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import (
    differential_record, events, evidence, issue_timeline, issues, query, review_files, review_save, rowdrop_page,
    rowkey, symptom_links, untraced,
)
from diagnoser.errors import UserError
from diagnoser.fixtures import SSN
from diagnoser.rebuild import run_rebuild
from diagnoser.scrub import Scrubber
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from ideas_docs import JOURNAL_REPLY, Shelf

PORT = 8776
ORIGIN = f"http://127.0.0.1:{PORT}"
TODAY = "2026-12-01"
OVER = copy.deepcopy(JOURNAL_REPLY)
OVER["symptoms"][0] |= {"status": "resolved", "ended": "January 2025"}


@pytest.fixture
def shelf(fx):
    return Shelf(fx)


@pytest.fixture
def journal(shelf):
    """The invented journal, verified, with its one symptom (tingling in both feet since March 2024)."""
    return _verified(shelf)


def _verified(shelf, name="journal", **changes):
    doc = shelf.put(name, **changes)
    said = {"cond_0_said": "clinician", "cond_1_said": "idea"} if name == "journal" else {}
    shelf.verify(doc, **said)
    return doc


def _client(shelf):
    return TestClient(create_app(ServeState(ctx=shelf.fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _rows(shelf, doc):
    r = _client(shelf).get(f"/review/pa/{doc}/rows")
    assert r.status_code == 200
    return r.text


def _page(shelf):
    return _client(shelf).get("/issues", params={"profile": "pa"}).text


def _form(html, button):
    """What the form behind `button` would send as the page fills it in."""
    form = next(f for f in re.findall(r"<form.*?</form>", html, re.S) if f">{button}</button>" in f)
    out = {}
    for tag in re.findall(r"<input[^>]*>", form):
        name, value = re.search(r'name="([^"]*)"', tag), re.search(r'value="([^"]*)"', tag)
        if name and ('type="checkbox"' not in tag or " checked" in tag):
            out[name[1]] = unescape(value[1]) if value else ""
    return out


def _post(shelf, data, profile="pa"):
    return _client(shelf).post(f"/issues/{profile}", data=data, headers={"Origin": ORIGIN})


def _start(shelf, doc, **changes):
    r = _post(shelf, _form(_rows(shelf, doc), "Start the issue") | changes)
    assert r.status_code == 303, r.text
    return r.headers["location"]


def _attach(shelf, doc, issue_id, **changes):
    return _post(shelf, _form(_rows(shelf, doc), "Add to that issue") | {"issue_id": issue_id} | changes)


def _issue(shelf, title="Zindle ache", profile="pa", **fields):
    assert _post(shelf, {"action": "create", "title": title} | fields, profile).status_code == 303
    return next(i["issue_id"] for i in _book(shelf, profile).issues.values() if i["title"] == title)


def _book(shelf, profile="pa"):
    return issues.load(shelf.root, profile)


def _only(shelf):
    (issue,) = _book(shelf).issues.values()
    return issue


def _events(shelf, profile="pa"):
    return [ev for _who, ev in events.read(shelf.root, issues.ISSUE_KINDS, profile)]


def _cache(shelf, sql, *args):
    conn = sqlite3.connect(shelf.fx.ctx.cache_db)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def _build(shelf, issue_id):
    conn = sqlite3.connect(shelf.fx.ctx.cache_db)
    try:
        (pid,) = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pa'").fetchone()
        return evidence.build(conn, shelf.root, pid, "pa", issue_id, TODAY)
    finally:
        conn.close()


# ---- starting an issue ---------------------------------------------------------------------------------------------


def test_an_issue_starts_from_a_symptom_filled_in_from_its_row(shelf, journal):
    form = _form(_rows(shelf, journal), "Start the issue")
    assert (form["title"], form["body_site"], form["onset"], form["onset_partial"]) == ("tingling in both feet", "feet", "", "2024-03")
    assert "over" not in form and "worse at night" in form["notes"] and "a long walk" in form["notes"]

    assert _start(shelf, journal, title="Tingling feet").endswith("msg=issue_created")
    issue = _only(shelf)
    assert (issue["title"], issue["onset"], issue["status"], issue["ended"]) == ("Tingling feet", "2024-03", "active", None)
    (ev,) = _events(shelf)
    assert ev["from_symptom"] == {"doc_id": journal, "row_key": rowkey.keys(shelf.verified(journal), "symptoms")[0]}


def test_a_symptom_in_an_issue_offers_no_buttons_and_names_the_issue(shelf, journal):
    _start(shelf, journal)
    html = _rows(shelf, journal)
    assert "Start an issue from this" not in html and "Add to an existing issue" not in html
    assert f'<a href="/issues?profile=pa#issue-{_only(shelf)["issue_id"]}">tingling in both feet</a>' in html
    page = _page(shelf)
    assert "From your documents:" in page and f'<a href="/review/pa/{journal}/rows#symptoms-' in page
    assert 'id="symptoms"' not in page  # no loose one left


def test_a_finished_symptom_starts_a_closed_issue_with_its_dates(shelf):
    doc = _verified(shelf, reply=OVER)
    form = _form(_rows(shelf, doc), "Start the issue")
    assert (form["over"], form["ended_partial"]) == ("1", "2025-01")
    assert _start(shelf, doc).endswith("msg=issue_created_closed")
    issue = _only(shelf)
    assert (issue["status"], issue["onset"], issue["ended"]) == ("closed", "2024-03", "2025-01")
    assert [ev["kind"] for ev in _events(shelf)] == [issues.REPORTED, issues.CLOSED]
    assert "since Mar 2024, ended Jan 2025" in _page(shelf)
    assert "tingling in both feet</a> (closed)" in _rows(shelf, doc)


@pytest.mark.parametrize(("changes", "said"), [
    ({"ended_partial": "2025"}, "pick “It's over” as well"),
    ({"ended_partial": "2023", "over": "1"}, "can't end before it started"),
    ({"ended": "2999-01-01", "over": "1"}, "2999 hasn't come yet"),
    ({"ended_partial": "last winter", "over": "1"}, "type the end as"),
    ({"title": " "}, "title"),
    ({"symptom_key": "1-00000000.0000000000000000.0"}, "isn't one the page listed"),
    ({"symptom_key": "nonsense"}, "isn't one the page listed"),
    ({"symptom_doc": "0000000000000000"}, "isn't one the page listed"),
    ({"symptom_doc": "../../etc"}, "isn't one the page listed"),
])
def test_a_refused_start_writes_nothing(shelf, journal, changes, said):
    r = _post(shelf, _form(_rows(shelf, journal), "Start the issue") | changes)
    assert r.status_code == 422 and said in unescape(r.text)
    assert not _events(shelf)


def test_an_identifier_in_the_prefilled_words_is_refused(shelf, journal):
    r = _post(shelf, _form(_rows(shelf, journal), "Start the issue") | {"notes": f"call {SSN}"})
    assert r.status_code == 422 and not _events(shelf)


def test_an_end_beside_still_there_isnt_filled_in_so_the_form_is_taken_as_it_stands(shelf):
    still = copy.deepcopy(OVER)
    still["symptoms"][0]["status"] = "active"
    doc = _verified(shelf, reply=still)
    form = _form(_rows(shelf, doc), "Start the issue")
    assert "over" not in form and (form["ended"], form["ended_partial"]) == ("", "")
    assert _start(shelf, doc).endswith("msg=issue_created")


def test_a_date_the_form_cant_take_is_left_empty(shelf):
    doc = _verified(shelf, "letter")  # "onset": "six months"
    form = _form(_rows(shelf, doc), "Start the issue")
    assert (form["title"], form["onset"], form["onset_partial"]) == ("fatigue", "", "")


def test_a_symptom_is_told_in_one_line_that_says_where_once():
    row = {"title": "Aching left knee", "body_site": "left knee", "onset": "May 2019", "ended": None, "status": "active"}
    assert symptom_links.told(row) == "Aching left knee, began May 2019, still there"
    assert symptom_links.told(row | {"title": "Ache"}) == "Ache, left knee, began May 2019, still there"
    assert symptom_links.told({"title": "Ache"}) == "Ache"


# ---- adding to an issue --------------------------------------------------------------------------------------------


def test_a_symptom_is_added_to_an_existing_issue_active_or_closed(shelf, journal):
    assert "Add to an existing issue" not in _rows(shelf, journal)  # there is none yet
    one, two = _issue(shelf), _issue(shelf, "Quartz itch")
    _post(shelf, {"action": "close", "issue_id": two})
    assert "Quartz itch (closed)</option>" in _rows(shelf, journal)

    assert _attach(shelf, journal, two).headers["location"].endswith("msg=symptom_attached")
    assert [s["issue_id"] for s in _book(shelf).symptoms] == [two]
    assert symptom_links.by_issue(shelf.root, "pa", _book(shelf)).keys() == {two}
    assert one != two


def test_a_linked_symptom_isnt_linked_again(shelf, journal):
    one, two = _issue(shelf), _issue(shelf, "Quartz itch")
    form = _form(_rows(shelf, journal), "Add to that issue")
    start = _form(_rows(shelf, journal), "Start the issue")
    assert _post(shelf, form | {"issue_id": one}).status_code == 303
    n = len(_events(shelf))
    for again in (form | {"issue_id": one}, form | {"issue_id": two}, start):  # from a page shown before
        r = _post(shelf, again)
        assert r.status_code == 422 and "already in an issue" in r.text
    assert len(_events(shelf)) == n


def test_another_persons_symptom_or_issue_is_refused(shelf, journal):
    form = _form(_rows(shelf, journal), "Start the issue")
    theirs = _issue(shelf, "Their ache", profile="pb")
    assert _post(shelf, form, profile="pb").status_code == 422
    assert _post(shelf, {"action": "attach_symptom", "issue_id": theirs} | {k: form[k] for k in ("symptom_doc", "symptom_key")}).status_code == 422
    assert len(_events(shelf)) == 0 and len(_events(shelf, "pb")) == 1


def test_a_dropped_symptom_offers_nothing_and_is_refused(shelf, journal):
    form = _form(_rows(shelf, journal), "Start the issue")
    rowdrop_page.act(shelf.root, "pa", journal, {"action": "drop", "table": "symptoms", "row": "0"}, "desktop")
    assert "Start an issue from this" not in _rows(shelf, journal)
    r = _post(shelf, form)
    assert r.status_code == 422 and "row is dropped" in r.text


# ---- taking one out again ------------------------------------------------------------------------------------------


def _detach(shelf, doc, title, **changes):
    return _post(shelf, _form(_rows(shelf, doc), f"Take it out of {title}") | changes)


def test_a_symptom_taken_out_of_an_issue_can_go_in_another(shelf, journal):
    one, two = _issue(shelf), _issue(shelf, "Quartz itch")
    assert _attach(shelf, journal, one).status_code == 303
    assert _detach(shelf, journal, "Zindle ache").headers["location"].endswith("msg=symptom_detached")
    ev = _events(shelf)[-1]
    assert (ev["kind"], ev["issue_id"], ev["doc_id"]) == (issues.SYMPTOM_DETACHED, one, journal)
    assert not _book(shelf).symptoms and len(shelf.verified(journal)["symptoms"]) == 1  # the row itself stays
    html = _rows(shelf, journal)
    assert "Start an issue from this" in html and "Add to an existing issue" in html and "Take it out of" not in html
    assert "tingling in both feet" in _page(shelf).split('id="symptoms"', 1)[1]  # listed as in no issue

    assert _attach(shelf, journal, two).status_code == 303
    assert [s["issue_id"] for s in _book(shelf).symptoms] == [two]
    assert _detach(shelf, journal, "Quartz itch").status_code == 303
    assert _attach(shelf, journal, one).status_code == 303  # and back where it was
    assert [s["issue_id"] for s in _book(shelf).symptoms] == [one] and _book(shelf).skipped == 0


def test_an_issue_started_from_a_symptom_stays_when_the_symptom_is_taken_out(shelf):
    doc = _verified(shelf, reply=OVER)
    _start(shelf, doc)
    before = _only(shelf)
    assert _detach(shelf, doc, before["title"]).status_code == 303
    assert _only(shelf) == before and before["status"] == "closed" and before["ended"] == "2025-01"
    assert not _book(shelf).symptoms and "Start an issue from this" in _rows(shelf, doc)
    assert _start(shelf, doc, title="Tingling again").endswith("msg=issue_created_closed")
    assert [_book(shelf).issues[("pa", s["issue_id"])]["title"] for s in _book(shelf).symptoms] == ["Tingling again"]


def test_a_symptom_that_isnt_in_the_issue_cant_be_taken_out(shelf, journal):
    one, two = _issue(shelf), _issue(shelf, "Quartz itch")
    _attach(shelf, journal, one)
    form = _form(_rows(shelf, journal), "Take it out of Zindle ache")
    n = len(_events(shelf))
    for changes, said in (({"issue_id": two}, "isn't in this issue"), ({"issue_id": "is-000000ff"}, "isn't on this profile's list"),
                          ({"symptom_key": "nonsense"}, "isn't one the page listed"), ({"symptom_doc": "../../etc"}, "isn't one the page listed")):
        r = _post(shelf, form | changes)
        assert r.status_code == 422 and said in unescape(r.text)
    assert _post(shelf, form, profile="pb").status_code == 422
    assert len(_events(shelf)) == n
    assert _post(shelf, form).status_code == 303
    assert _post(shelf, form).status_code == 422  # a second press, from the page shown before
    assert len(_events(shelf)) == n + 1


def test_a_symptom_is_taken_out_after_a_correction_and_every_link_to_it_goes(shelf, journal):
    one = _issue(shelf)
    _attach(shelf, journal, one)
    review_save.reopen(shelf.root, "pa", journal, "desktop")
    shelf.verify(journal, cond_0_said="clinician", symp_0_title="tingling in the feet and toes")
    # Another machine added the corrected row to the same issue.
    events.append(shelf.root, "pa", "laptop", events.new(issues.SYMPTOM_ATTACHED, issue_id=one, doc_id=journal,
                                                         row_key=rowkey.keys(shelf.verified(journal), "symptoms")[0]))
    assert len(_book(shelf).symptoms) == 2
    assert _detach(shelf, journal, "Zindle ache").status_code == 303
    assert not _book(shelf).symptoms and _book(shelf).skipped == 0
    counts = run_rebuild(shelf.fx.ctx, shelf.fx.cfg)[0]
    assert (counts["issue_symptoms"], counts["decisions_untraced"]) == (0, 0)


def test_a_symptom_taken_out_isnt_counted_lost_when_a_correction_isnt_here(shelf, journal):
    _start(shelf, journal)
    _detach(shelf, journal, "tingling in both feet")
    path = review_files.verified_path(shelf.root, "pa", journal)
    rec = shelf.verified(journal)
    rec["symptoms"][0]["title"], rec["revision"] = "tingling toes", 2  # another machine's correction, its event not synced
    path.write_text(json.dumps(rec), encoding="utf-8")
    assert run_rebuild(shelf.fx.ctx, shelf.fx.cfg)[0]["decisions_untraced"] == 0  # it is in no issue, as asked


def test_a_detach_that_fits_no_link_is_skipped_and_counted():
    book, ok = issues.Book(), {"doc_id": "d0000000000000c1", "row_key": "1-00000000.0000000000000000.0"}
    book.apply("pa", events.new(issues.REPORTED, issue_id="is-00000001", issue="Ache", from_symptom=ok))
    book.apply("pb", events.new(issues.REPORTED, issue_id="is-00000001", issue="Ache"))
    for who, fields in (("pa", {}), ("pa", ok | {"doc_id": "d0000000000000c2"}), ("pb", ok)):
        book.apply(who, events.new(issues.SYMPTOM_DETACHED, issue_id="is-00000001", **fields))
    assert book.skipped == 3 and len(book.symptoms) == 1


def test_taking_a_symptom_out_is_the_pages_alone():
    from pathlib import Path

    cli = (Path(issues.__file__).parent / "cli.py").read_text(encoding="utf-8")
    assert issues.SYMPTOM_DETACHED not in cli and "detach_symptom" not in cli


# ---- a correction, and what a rebuild makes of the links -----------------------------------------------------------


def test_the_link_follows_its_row_through_a_correction(shelf, journal):
    _start(shelf, journal)
    review_save.reopen(shelf.root, "pa", journal, "desktop")
    shelf.verify(journal, cond_0_said="clinician", symp_0_title="tingling in the feet and toes")
    assert "Start an issue from this" not in _rows(shelf, journal)
    counts = run_rebuild(shelf.fx.ctx, shelf.fx.cfg)[0]
    assert counts["issue_symptoms"] == 1 and counts["decisions_untraced"] == 0
    assert _cache(shelf, "SELECT s.title FROM issue_symptoms JOIN symptoms s ON s.id = symptom_id") == [("tingling in the feet and toes",)]
    (link,) = _book(shelf).symptoms
    assert symptom_links.Rows(shelf.root, "pa").find(link) == 0


def test_a_link_whose_correction_isnt_here_is_counted_and_the_symptom_is_offered_again(shelf, journal):
    _start(shelf, journal)
    path = review_files.verified_path(shelf.root, "pa", journal)
    rec = shelf.verified(journal)
    rec["symptoms"][0]["title"], rec["revision"] = "tingling toes", 2  # another machine's correction, its event not synced
    path.write_text(json.dumps(rec), encoding="utf-8")
    counts = run_rebuild(shelf.fx.ctx, shelf.fx.cfg)[0]
    assert (counts["issue_symptoms"], counts["decisions_untraced"], counts["issues"]) == (0, 1, 1)
    assert set(untraced.LINKS) <= set(untraced.KINDS)
    assert _attach(shelf, journal, _only(shelf)["issue_id"]).status_code == 303
    assert run_rebuild(shelf.fx.ctx, shelf.fx.cfg)[0]["issue_symptoms"] == 1


def test_a_dropped_row_leaves_the_issue_and_a_restore_brings_it_back(shelf, journal):
    _start(shelf, journal)
    for action, n in (("drop", 0), ("restore", 1)):
        rowdrop_page.act(shelf.root, "pa", journal, {"action": action, "table": "symptoms", "row": "0"}, "desktop")
        counts = run_rebuild(shelf.fx.ctx, shelf.fx.cfg)[0]
        assert (counts["issue_symptoms"], counts["decisions_untraced"], counts["issues"]) == (n, 0, 1)
        assert len(symptom_links.by_issue(shelf.root, "pa", _book(shelf))) == n


def test_events_this_version_cant_read_lose_no_issue(shelf):
    book = issues.Book()
    ok = {"doc_id": "d0000000000000c1", "row_key": "1-00000000.0000000000000000.0"}
    for n, named in enumerate((None, "x", {}, {"doc_id": 3}, ok | {"row_key": "x"}, ok | {"doc_id": "../x"}, ok)):
        book.apply("pa", events.new(issues.REPORTED, issue_id=f"is-0000000{n}", issue=f"Ache {n}", from_symptom=named))
    assert len(book.issues) == 7 and [s["issue_id"] for s in book.symptoms] == ["is-00000006"]
    before = book.skipped
    book.apply("pa", events.new(issues.SYMPTOM_ATTACHED, issue_id="is-00000006", **ok))  # the same link twice
    book.apply("pa", events.new(issues.SYMPTOM_ATTACHED, issue_id="is-00000001", doc_id="d0000000000000c1"))
    book.apply("pa", events.new(issues.SYMPTOM_ATTACHED, issue_id="is-000000ff", **ok))
    assert book.skipped == before + 3 and len(book.symptoms) == 1


# ---- an issue's end ------------------------------------------------------------------------------------------------


def test_closing_takes_an_end_and_reopening_clears_it(shelf):
    one = _issue(shelf, onset="2020-05")
    page = _page(shelf)
    assert f'id="close-{one}-ended"' in page and f'id="close-{one}-ended_partial"' in page
    r = _post(shelf, {"action": "close", "issue_id": one, "ended_partial": "2019"})
    assert r.status_code == 422 and "can't end before it started" in unescape(r.text)
    assert _post(shelf, {"action": "close", "issue_id": one, "ended_partial": "2020"}).status_code == 303
    assert (_only(shelf)["status"], _only(shelf)["ended"]) == ("closed", "2020")
    run_rebuild(shelf.fx.ctx, shelf.fx.cfg)
    assert _cache(shelf, "SELECT status, onset, ended FROM issues") == [("closed", "2020-05", "2020")]
    assert query.run_query(shelf.fx.ctx.cache_db, "SELECT ended FROM issues", Scrubber([]))[1] == [["2020"]]
    assert _post(shelf, {"action": "reopen", "issue_id": one}).status_code == 303
    assert (_only(shelf)["status"], _only(shelf)["ended"]) == ("active", None)
    assert _post(shelf, {"action": "close", "issue_id": one}).status_code == 303  # the end is optional
    assert (_only(shelf)["status"], _only(shelf)["ended"]) == ("closed", None)


def test_a_closed_issues_onset_never_moves_past_its_end():
    book = issues.Book()
    for ev in (events.new(issues.REPORTED, issue_id="is-00000001", issue="Ache", onset="2018"),
               events.new(issues.CLOSED, issue_id="is-00000001", ended="2019-06"),
               events.new(issues.UPDATED, issue_id="is-00000001", onset="2020")):
        book.apply("pa", ev)
    assert book.issues[("pa", "is-00000001")]["onset"] == "2018" and book.skipped == 1


@pytest.mark.parametrize(("onset", "ended", "want"), [
    ("2015", "2017-06", ("2014-01-01", "2017-06-30")), (None, "2017-06", ("2016-06-01", "2017-06-30")), ("2015", None, ("2014-01-01", "2026-11-20")),
])
def test_the_chart_of_a_finished_issue_stops_at_its_end(onset, ended, want):
    history = [{"change": c, "ts": "2026-11-20T10:00:00Z"} for c in ("reported", "closed")]
    issue = {"onset": onset, "ended": ended, "status": "closed"}
    assert issue_timeline.window(issue, [], history, TODAY) == want


# ---- what an agent sees --------------------------------------------------------------------------------------------


@pytest.fixture
def told(shelf):
    """An issue with a symptom, another closed one with a symptom, and symptoms in no issue."""
    docs = {name: _verified(shelf, name, **({"reply": OVER} if name == "journal" else {})) for name in ("journal", "chat", "letter")}
    _start(shelf, docs["journal"])
    shelf.old = _only(shelf)["issue_id"]
    shelf.now = _issue(shelf, "Knee ache", onset="2021", notes="after the quartz fall")
    assert _attach(shelf, docs["chat"], shelf.now).status_code == 303
    shelf.docs = docs
    shelf.rebuild()
    return shelf


def test_an_agent_sees_the_other_issues_and_every_other_symptom(told):
    b = _build(told, told.now)
    assert b["version"] == evidence.VERSION == 18
    assert [s["title"] for s in b["symptoms"]["listed"]] == ["aching left knee"]
    other = {s["title"]: s for s in b["other_symptoms"]["listed"]}
    assert other.keys() == {"tingling in both feet", "fatigue"}  # one in another issue, one nobody pressed a button for
    assert other["tingling in both feet"]["in_issues"] == [told.old] and "in_issues" not in other["fatigue"]
    assert b["other_issues"]["listed"] == [{"ref": f"issues/{told.old}", "issue_id": told.old, "title": "tingling in both feet", "body_site": "feet",
                                            "onset": "2024-03", "ended": "2025-01", "status": "closed"}]
    refs = evidence.refs(b)
    assert {r for r in refs if r.startswith("symptoms/")} == {s["ref"] for s in (*b["symptoms"]["listed"], *b["other_symptoms"]["listed"])}
    assert f"issues/{told.old}" in refs and "issues" in differential_record.KIND_TABLES["symptom"]


def test_an_agent_sees_a_symptom_taken_out_among_the_others(told):
    assert _detach(told, told.docs["chat"], "Knee ache").status_code == 303  # the save rebuilt the cache
    b = _build(told, told.now)
    other = {s["title"]: s for s in b["other_symptoms"]["listed"]}
    assert b["symptoms"]["listed"] == [] and "in_issues" not in other["aching left knee"]
    assert issues.SYMPTOM_DETACHED in evidence.WATCHED


def test_the_finished_issues_own_bundle_has_its_end_and_never_the_others_notes(told):
    b = _build(told, told.old)
    assert (b["issue"]["ended"], [s["title"] for s in b["symptoms"]["listed"]]) == ("2025-01", ["tingling in both feet"])
    assert [i["title"] for i in b["other_issues"]["listed"]] == ["Knee ache"]
    assert "quartz fall" not in json.dumps(b)


def test_other_issues_and_symptoms_are_scrubbed_and_one_persons(told):
    _issue(told, "Their ache", profile="pb")
    conn = sqlite3.connect(told.fx.ctx.cache_db)
    conn.execute("UPDATE issues SET title = ? WHERE issue_id = ?", (f"ache {SSN}", told.old))
    conn.execute("UPDATE symptoms SET detail = ? WHERE title = 'fatigue'", (f"see {SSN}",))
    conn.commit()
    conn.close()
    text = json.dumps(_build(told, told.now))
    assert SSN not in text and "Their ache" not in text


def test_the_context_refuses_a_cache_without_the_newest_link(told):
    assert issues.SYMPTOM_ATTACHED in evidence.WATCHED
    form = _form(_rows(told, told.docs["letter"]), "Add to that issue") | {"issue_id": told.now}
    assert issues.act(told.root, "pa", form, "laptop") == "symptom_attached"  # written elsewhere: no page rebuilt this cache
    (pid,) = _cache(told, "SELECT profile_id FROM profiles WHERE token = 'pa'")[0]
    conn = sqlite3.connect(told.fx.ctx.cache_db)
    try:
        with pytest.raises(UserError, match="latest entries"):
            evidence.check_current(conn, told.root, pid, "pa")
    finally:
        conn.close()


def test_the_issues_page_lists_the_symptoms_in_no_issue(told):
    page = _page(told)
    listed = page.split('id="symptoms"', 1)[1].split("</section>", 1)[0]
    assert "1 symptom</summary>" in listed and "fatigue" in listed and "aching left knee" not in listed
    (href,) = re.findall(r'<a href="(/review/pa/[^"]+)"', listed)
    anchor = href.split("#", 1)[1]
    assert f'id="{anchor}"' in _rows(told, told.docs["letter"])  # the link lands on the row, which has the two forms
