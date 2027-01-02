"""A paper's medicine lines beside the person's list (paper_medicines.py): the app shows them, the person says what each one is."""

import html
import json
import os
import random
import re
import sqlite3
from collections import Counter
from datetime import date, timedelta

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import brief, events, medications, paper_medicines, papers_left, rebuild, reconcile, regimen
from diagnoser.fixtures import OWNER
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8779
ORIGIN = f"http://127.0.0.1:{PORT}"
PAPER, OTHER, THIRD = "a000000000000001", "a000000000000002", "a000000000000003"
MET, MET2, LIS, ATO = "it-00000000000000a1", "it-00000000000000a2", "it-00000000000000a3", "it-00000000000000a4"
DAY = "2026-02-28"


def _write(fx, doc_id, *mentions, day=DAY, profile="pa", kind="digital", at="2026-03-01T00:00:00Z"):
    folder = fx.data_root / "verified" / profile
    folder.mkdir(parents=True, exist_ok=True)
    rec = {"doc_id": doc_id, "source_kind": kind, "doc_type": "visit_note", "doc_date": day, "pages": 1, "revision": 1,
           "machine": "desktop", "verified_at": at, "med_mentions": [{"page": 1, **m} for m in mentions]}
    (folder / f"{doc_id}.json").write_text(json.dumps(rec), encoding="utf-8")


def _put(fx, kind, ts, profile="pa", **fields):
    events.append(fx.data_root, profile, "desktop", events.new(kind, ts, **fields))


def _item(fx, item_id, name, dose=500, unit="mg", often=None, start="2026-01-05", form=None, profile="pa", item_kind="rx"):
    n = int(item_id[-2:], 16) % 60
    _put(fx, regimen.ADDED, f"2026-01-01T09:{n:02d}:00Z", profile, item_id=item_id, name=name, item_kind=item_kind, ingredients=[name], form_route=form)
    if start:
        _put(fx, regimen.STARTED, f"2026-01-01T09:{n:02d}:01Z", profile, item_id=item_id, date=start, precision="day", dose_amount=dose,
             dose_unit=unit, frequency=regimen.FREQUENCIES[often] if often else None)


def _build(fx):
    rebuild.run_rebuild(fx.ctx, fx.ctx.load())
    return fx


def _papers(fx, profile="pa"):
    return paper_medicines.papers(fx.ctx.cache_db, fx.data_root, profile)


def _step(fx, doc_id=PAPER, profile="pa"):
    return paper_medicines.step(fx.ctx.cache_db, fx.data_root, profile, doc_id)


def _status(fx, doc_id=PAPER, profile="pa"):
    return [x.status for x in _step(fx, doc_id, profile).paper.lines]


@pytest.fixture
def home(fx):
    confirm_settings(fx)
    return fx


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _url(line, profile="pa"):
    return f"/review/{profile}/{line.doc_id}/medicines/{line.id}"


def _post(c, url, **data):
    return c.post(url, data=data, headers={"Origin": ORIGIN})


def _hidden(page: str, action: str) -> dict:
    """The hidden fields of the form that posts to `action` with a save button."""
    form = next(f for f in re.findall(r"<form.*?</form>", page, re.S) if f'action="{action}"' in f and 'value="save"' in f)
    return {k: html.unescape(v) for k, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', form)}


def _button(page: str) -> str:
    return html.unescape(re.search(r'<button type="submit" name="step" value="save"[^>]*>(.*?)</button>', page, re.S).group(1))


def _check(c, line, **form):
    r = _post(c, _url(line), step="check", seen=line.seen, **form)
    assert r.status_code == 200, r.text
    return r.text


def _answer(c, line, **form):
    """Fill a form, check it and save it, as a person does; returns what the button said."""
    page = _check(c, line, **form)
    r = _post(c, _url(line), step="save", **_hidden(page, _url(line)))
    assert r.status_code == 303, r.text
    return _button(page), r.headers["location"]


def _one_press(c, line, do, item_id="", profile="pa") -> dict:
    """The fields of a button that saves at once: "Leave my list as it is", or an entry under "It's already on my list"."""
    page = c.get(f"/review/{profile}/{line.doc_id}/medicines" if do == "leave" else f"{_url(line, profile)}?do=listed").text
    for form in re.findall(r"<form.*?</form>", page, re.S):
        fields = {k: html.unescape(v) for k, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', form)}
        if f'action="{_url(line, profile)}"' in form and fields.get("do") == do and fields.get("item_id", "") == item_id:
            return fields
    raise AssertionError(f"no button for {do}")


def _press(c, line, do, item_id="", profile="pa"):
    r = _post(c, _url(line, profile), **_one_press(c, line, do, item_id, profile))
    assert r.status_code == 303, r.text


def _text(page: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<style.*?</style>", " ", page, flags=re.S))).split())


def _events(fx, *kinds, profile="pa"):
    return [ev for _, ev in events.read(fx.data_root, kinds or None, profile)]


def _list(fx, profile="pa"):
    return {c["item"]["name_entered"]: c["dose"] for c in medications.page_model(fx.data_root, profile)["current"]}


# ---- what is shown, and what is the same ----------------------------------------------------------


def test_every_line_is_shown_as_read_beside_the_list(home):
    _item(home, MET, "Metformin", often="once a day")
    _write(home, PAPER, {"name_raw": "metFORMIN (GLUCOPHAGE) 500 MG tablet", "sig_raw": "Take 2 tablets twice daily with meals", "context": "med_list"},
           {"name_raw": "Lisinopril", "sig_raw": "stop, cough", "context": "stopped"}, {"name_raw": "Penicillin", "context": "allergy"})
    page = _text(_client(_build(home)).get(f"/review/pa/{PAPER}/medicines").text)
    assert "metFORMIN (GLUCOPHAGE) 500 MG tablet, Take 2 tablets twice daily with meals" in page
    assert "Lisinopril, stop, cough" in page and "Read as a medicine stopped." in page
    assert "Penicillin" not in page
    assert "Metformin , 500 mg once a day , since 5 Jan 2026" in page
    assert "2 lines to answer" in page and page.count("As read from the paper") == 2
    assert "own words" not in page and "The paper says" not in page  # what was read isn't what is printed


@pytest.mark.parametrize("mention", [
    {"name_raw": "Metformin", "dose_raw": "500 mg", "sig_raw": "twice a day"},
    {"name_raw": "METFORMIN  500 mg", "sig_raw": "Twice a day"},
    {"name_raw": "Metformin 500 mg", "dose_raw": "500 mg", "sig_raw": "twice a day"},
])
def test_a_line_word_for_word_the_same_needs_no_answer(home, mention):
    _item(home, MET, "Metformin", often="twice a day")
    _write(home, PAPER, mention | {"context": "med_list"})
    _build(home)
    assert _status(home) == ["same"]
    page = _text(_client(home).get(f"/review/pa/{PAPER}/medicines").text)
    assert "1 line, as read, word for word the same as your list" in page and "Does the paper say something else?" in page and "to answer" not in page.split("Your list now")[0].replace("nothing more to answer", "")


@pytest.mark.parametrize("item, mention", [
    # the four ways an earlier build worked out a wrong answer, and near misses: the app says nothing of any of them
    pytest.param({"often": "once a day"}, {"name_raw": "Metformin", "dose_raw": "500 mg", "sig_raw": "take 2 tablets once a day"}, id="directions"),
    pytest.param({"often": "once a day"}, {"name_raw": "Metformin patch", "dose_raw": "500 mg", "sig_raw": "once a day"}, id="patch"),
    pytest.param({"often": "once a day", "form": "tablet"}, {"name_raw": "Metformin", "dose_raw": "500 mg", "sig_raw": "injection once a day"}, id="injection"),
    pytest.param({"often": "once a day", "form": "tablet"}, {"name_raw": "Metformin", "dose_raw": "500 mg", "sig_raw": "once a day"}, id="form left out"),
    pytest.param({"often": "once a day"}, {"name_raw": "Metformin hydrochloride", "dose_raw": "500 mg", "sig_raw": "once a day"}, id="salt"),
    pytest.param({"often": "twice a day"}, {"name_raw": "Metformin", "dose_raw": "500 mg", "sig_raw": "once a day"}, id="how often"),
    pytest.param({"often": "twice a day"}, {"name_raw": "Metformin", "dose_raw": "500 mg"}, id="no directions"),
    pytest.param({"often": None}, {"name_raw": "Metformin", "dose_raw": "500 mg", "sig_raw": "twice a day"}, id="the list has none"),
    pytest.param({"often": "twice a day"}, {"name_raw": "Metformin", "dose_raw": "500 mg", "sig_raw": "twice a day", "context": "stopped"}, id="stopped"),
])
def test_anything_less_waits_for_the_person_with_no_answer_offered(home, item, mention):
    _item(home, MET, "Metformin", **item)
    _write(home, PAPER, {"context": "med_list"} | mention)
    _build(home)
    assert _status(home) == ["waiting"]
    c = _client(home)
    page = c.get(f"/review/pa/{PAPER}/medicines").text
    buttons = re.findall(r'class="btn-link secondary big" href="[^"]+\?do=(\w+)"', page)
    assert buttons == ["now", "change", "stop", "listed"]  # the same answers whatever the line says, none in front
    (line,) = _step(home).paper.waiting
    for do in ("now", "change", "stop", "listed"):
        form = c.get(f"{_url(line)}?do={do}").text
        assert not re.search(r'type="radio"[^>]*checked', form)
        assert "Change Metformin" not in form and "off my list" not in form


def test_a_line_that_was_the_same_on_the_papers_date_doesnt_come_back_after_a_change(home):
    _item(home, MET, "Metformin", often="once a day")
    _put(home, regimen.CHANGED, "2026-04-01T09:00:00Z", item_id=MET, date="2026-04-01", precision="day", dose_amount=1000, dose_unit="mg",
         frequency={"per_day": 1})
    same = {"name_raw": "Metformin", "dose_raw": "500 mg", "sig_raw": "once a day", "context": "med_list"}
    _write(home, PAPER, same)
    _write(home, OTHER, same, day="2026-05-01")  # after the change: the list says another dose then
    _build(home)
    assert (_status(home), _status(home, OTHER)) == (["same"], ["waiting"])
    assert "Your list said this on the paper’s date." in _client(home).get(f"/review/pa/{PAPER}/medicines").text


def test_lines_word_for_word_the_same_are_folded_together(home):
    line = {"name_raw": "Aspirin 81 mg", "sig_raw": "daily", "context": "med_list"}
    _write(home, PAPER, line, line | {"name_raw": "ASPIRIN  81 mg", "page": 2}, line | {"context": "stopped"},
           *({"name_raw": f"Example{n}", "context": "med_list"} for n in range(12)))
    _build(home)
    assert len(_step(home).paper.waiting) == 14
    page = _client(home).get(f"/review/pa/{PAPER}/medicines").text
    assert "Read from a list of medicines, 2 times." in page
    assert len(re.findall(r'<details class="issue"[^>]* open>', page)) == 1  # a long list shows one line at a time
    assert "for these 14 lines" in page


def test_a_paper_with_no_medicine_line_shows_no_step(home):
    _write(home, PAPER, {"name_raw": "Penicillin", "context": "allergy"})
    c = _client(_build(home))
    assert c.get(f"/review/pa/{PAPER}/medicines").headers["location"] == "/medications?profile=pa"
    assert _papers(home) == []


@pytest.mark.parametrize("name, first", [
    ("metFORMIN (GLUCOPHAGE) 500 MG tablet", ["Metformin"]), ("Metformin hydrochloride", ["Metformin"]), ("Lisinopril", ["Lisinopril 10 mg"]),
    ("Zocor", []),
])
def test_entries_with_the_same_name_come_first_and_none_is_picked(home, name, first):
    _item(home, ATO, "Atorvastatin")
    _item(home, LIS, "Lisinopril 10 mg")
    _item(home, MET, "Metformin")
    _write(home, PAPER, {"name_raw": name, "context": "med_list"})
    _build(home)
    step = _step(home)
    (line,) = step.paper.waiting
    assert [e["name"] for e in step.alike(line)] == first
    offered = [e["name"] for _, es in step.pick(line, "change") for e in es]
    assert offered[: len(first)] == first and sorted(offered) == ["Atorvastatin", "Lisinopril 10 mg", "Metformin"]
    form = _client(home).get(f"{_url(line)}?do=change").text
    assert form.count('name="item_id"') == 3 and "checked" not in form


# ---- the answers -----------------------------------------------------------------------------------


def _one(fx, **mention):
    _write(fx, PAPER, {"name_raw": "Metformin", "dose_raw": "1000 mg", "sig_raw": "twice a day", "context": "med_list"} | mention)
    (line,) = _step(_build(fx)).paper.waiting
    return line


def test_a_dose_change_says_exactly_what_changes_and_keeps_the_first_start(home):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    form = c.get(f"{_url(line)}?do=change").text
    assert 'name="dose_amount" inputmode="decimal" size="8" value="1000"' in form and 'value="twice a day" selected' in form
    assert "28 Feb 2026, the date on the paper" in form
    before = len(_events(home))
    page = _check(c, line, do="change", item_id=MET, dose_amount="1000", dose_unit="mg", frequency="twice a day", day="paper")
    assert _button(page) == "Change Metformin from 500 mg to 1000 mg twice a day from 28 Feb 2026"
    assert len(_events(home)) == before  # nothing is saved yet
    assert _answer(c, line, do="change", item_id=MET, dose_amount="1000", dose_unit="mg", frequency="twice a day", day="paper")[1].endswith("msg=paper_changed")
    assert _list(home) == {"Metformin": "1000 mg twice a day"}
    (first, second) = medications.load(home.data_root, "pa").periods
    assert first["course"] == second["course"] and first["start_date"] == "2026-01-05" and second["start_date"] == "2026-02-28"
    assert _status(home) == ["answered"] and not [p for p in _papers(home) if p.waiting]


def test_an_amount_is_filled_in_only_from_a_field_of_its_own(home):
    _item(home, MET, "Metformin")
    line = _one(home, name_raw="Metformin 1000 mg", dose_raw=None, sig_raw="1 tab bid")
    form = _client(home).get(f"{_url(line)}?do=change").text
    assert 'name="dose_amount" inputmode="decimal" size="8" value=""' in form and "selected" not in form
    assert "Metformin 1000 mg, 1 tab bid" in _text(form)
    assert paper_medicines.first_fill(line, "now")["name"] == "Metformin 1000 mg"


@pytest.mark.parametrize("dose_raw", ["500 mg x 2", "1 tablet (500 mg)", "5-10 mg", "1,000 mg"])
def test_a_dose_that_isnt_one_amount_leaves_the_boxes_empty(home, dose_raw):
    line = _one(home, dose_raw=dose_raw)
    assert (paper_medicines.first_fill(line, "change")["dose_amount"], paper_medicines.first_fill(line, "change")["dose_unit"]) == ("", "")


def test_what_the_list_would_lose_is_said_before_saving(home):
    _item(home, MET, "Metformin", often="once a day")
    line = _one(home, sig_raw="with breakfast and dinner")
    page = _text(_check(_client(home), line, do="change", item_id=MET, dose_amount="1000", dose_unit="mg", frequency="not sure", day="today"))
    assert "You left out how often you take it" in page and "read as saying “with breakfast and dinner”. Your list will say “1000 mg”. Check that nothing is missing." in page


@pytest.mark.parametrize("sig, often, more, amount", [
    ("once daily", "once a day", "", "1000"), ("Twice daily.", "twice a day", "", "1000"), ("3 times a day", "three times a day", "", "1000"),
    ("once daily in the morning", "once a day", "in the morning", "1000"), ("Once a day, at Bedtime", "once a day", "at Bedtime", "1000"),
    ("twice daily in the morning and in the evening", "twice a day", "in the morning and in the evening", "1000"),
    ("once weekly", "once a week", "", "1000"), ("once", "once", "", "1000"),
    # more than how often and a time of day, or a way that isn't on the short list: nothing is filled in
    ("once in the morning", "", "", ""), ("once daily in the morning and at night", "", "", ""), ("2 tablets once daily", "", "", ""),
    ("once daily with food", "", "", ""), ("not once daily", "", "", ""), ("daily", "", "", ""), ("bid", "", "", ""), ("in the morning", "", "", ""),
])
def test_how_often_is_filled_in_from_a_short_list_of_plain_ways_to_say_it(home, sig, often, more, amount):
    line = _one(home, sig_raw=sig)
    fill = paper_medicines.first_fill(line, "now")
    assert (fill["frequency"], fill["frequency_text"], fill["dose_amount"]) == (often, more, amount)
    page = _client(home).get(f"{_url(line)}?do=now").text
    assert f'name="frequency_text" size="28" value="{more}"' in page and (f'value="{often}" selected' in page if often else "selected" not in page)


def test_every_plain_way_to_say_how_often_is_one_of_the_lists_own():
    assert set(paper_medicines._ALSO.values()) <= set(regimen.FREQUENCIES) and not set(paper_medicines._ALSO) & set(regimen.FREQUENCIES)


@pytest.mark.parametrize("sig, often, more, quiet", [
    ("once daily in the morning", "once a day", "in the morning", True), ("once daily", "once a day", "", True),
    ("once daily", "once a day", "with food", True), ("once a day", "once a day", "", True), ("once daily, with food", "once a day", "with food", True),
    ("once daily in the morning", "once a day", "", False), ("once daily", "twice a day", "", False), ("once", "once a day", "", False),
    ("once daily, not with food", "once a day", "with food", False), ("one in the morning", "once a day", "in the morning", False),
    ("2 tablets once daily", "once a day", "", False), ("daily", "once a day", "", False), ("once daily or twice daily", "once a day", "", False),
])
def test_the_papers_words_are_compared_and_never_judged(home, sig, often, more, quiet):
    line = _one(home, sig_raw=sig)
    page = _text(_check(_client(home), line, do="now", name="Metformin", item_kind="rx", dose_amount="1000", dose_unit="mg", frequency=often,
                        frequency_text=more, day="unknown"))
    will = f"1000 mg {often}, {more}" if more else f"1000 mg {often}"
    note = f"The paper was read as saying “{sig}”. Your list will say “{will}”. Check that nothing is missing."
    assert (note in page) is not quiet and ("Check that nothing is missing" in page) is not quiet and "won't have those words" not in page


@pytest.mark.parametrize("sig, amount, unit, often, more, quiet", [
    (".5 mg once a day", "5", "mg", "once a day", "", False), (".5 mg once a day", "0.5", "mg", "once a day", "", True),
    (".5 tablet once daily", "5", "tablet", "once a day", "", False), (".5 tablet once daily", "0.5", "tablet", "once a day", "", True),
    ("(.5 tablet) once daily", "5", "tablet", "once a day", "", False), (",5 mg once a day", "5", "mg", "once a day", "", False),
    ("(,5 mg) once a day", "5", "mg", "once a day", "", False), ("..5 mg once a day", "5", "mg", "once a day", "", False),
    (". 5 mg once a day", "5", "mg", "once a day", "", False), ("once a day. 5 mg", "5", "mg", "once a day", "5 mg", True),
    ("1 tablet once", "1", "tablet", "once a day", "", False), ("1 tablet once.", "1", "tablet", "once a week", "", False),
    ("1 tablet once", "1", "tablet", "once", "", True), ("once daily once", "1", "tablet", "once a day", "", False),
    ("1 tablet twice", "1", "tablet", "twice a day", "", False), ("1 tablet once a day with food", "1", "tablet", "once a day", "with food", True),
    ("1 tablet", "1", "tablet", "once a day", "", True),
])
def test_a_tenfold_amount_or_a_single_dose_is_never_taken_for_the_papers(sig, amount, unit, often, more, quiet):
    new = medications._dose({"dose_amount": amount, "dose_unit": unit, "frequency": often, "frequency_text": more})
    assert paper_medicines._has_words(new, sig) is quiet


def test_not_sure_beside_words_the_form_filled_in_says_which_box_to_empty(home):
    line = _one(home, sig_raw="once daily in the morning")
    r = _post(_client(home), _url(line), step="check", seen=line.seen, do="now", name="Metformin", item_kind="rx", dose_amount="1000", dose_unit="mg",
              frequency="not sure", frequency_text="in the morning", day="unknown")
    page = html.unescape(r.text)
    assert r.status_code == 422 and "empty “Anything more for your list” too, or pick how often" in page


def test_a_stop_is_of_the_medicine_the_person_names(home):
    _item(home, LIS, "Lisinopril", dose=10)
    _item(home, ATO, "Atorvastatin", dose=20)
    line, c = _one(home, name_raw="Lisinopril", dose_raw=None, sig_raw="stop", context="stopped"), _client(home)
    said, went = _answer(c, line, do="stop", item_id=LIS, day="other", date="2026-03-02", stop_reason="cough", side_effect="yes")
    assert said == "Take Lisinopril, 10 mg off my list, stopped 2 Mar 2026" and went.endswith("msg=paper_stopped")
    assert _list(home) == {"Atorvastatin": "20 mg"}
    (stop,) = _events(home, regimen.STOPPED)
    assert (stop["item_id"], stop["date"], stop["stop_reason"], stop["side_effect"]) == (LIS, "2026-03-02", "cough", True)


def test_a_line_is_added_as_what_is_taken_now(home):
    line, c = _one(home, name_raw="metFORMIN (GLUCOPHAGE) 500 MG tablet", dose_raw=None), _client(home)
    page = c.get(f"/review/pa/{PAPER}/medicines").text
    assert "?do=change" not in page and "?do=listed" not in page  # nothing is on the list yet
    said, went = _answer(c, line, do="now", name="Metformin", item_kind="rx", form_route="tablet", dose_amount="500", dose_unit="mg",
                         frequency="twice a day", day="unknown")
    assert said == "Add to my list: Metformin, tablet, 500 mg twice a day, start date not known" and "msg=paper_added" in went
    assert _list(home) == {"Metformin": "500 mg twice a day"}
    (start,) = _events(home, regimen.STARTED)
    assert (start["source"], start["precision"]) == ("reconciled", "unknown")


def test_one_taken_before_is_started_again_when_the_person_says_so(home):
    _item(home, MET, "Metformin")
    _put(home, regimen.STOPPED, "2026-01-02T09:00:00Z", item_id=MET, date="2026-02-01", precision="day")
    line, c = _one(home), _client(home)
    form = {"do": "now", "name": "Metformin", "dose_amount": "1000", "dose_unit": "mg", "frequency": "twice a day", "day": "paper"}
    r = _post(c, _url(line), step="check", **form)
    assert r.status_code == 422 and "say whether it is new on your list, or one you took before" in r.text
    said, _ = _answer(c, line, item_id=MET, **form)
    assert said == "Put back on my list: Metformin, 1000 mg twice a day, since 28 Feb 2026"
    assert len(_events(home, regimen.ADDED)) == 1 and _list(home) == {"Metformin": "1000 mg twice a day"}


def test_a_second_entry_of_one_name_is_said_before_it_is_added(home):
    _item(home, MET, "Metformin")
    page = _text(_check(_client(home), _one(home), do="now", name="Metformin", item_kind="rx", frequency="once a day", day="today"))
    assert "Your list already has Metformin, 500 mg. This adds a second entry beside it." in page


@pytest.mark.parametrize("do", ["listed", "leave"])
def test_an_answer_that_changes_nothing_is_one_press(home, do):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    was = _events(home, *regimen.EVENT_KINDS)
    if do == "listed":
        assert "It is Metformin, 500 mg" in c.get(f"{_url(line)}?do=listed").text
    _press(c, line, do, MET if do == "listed" else "")
    assert _events(home, *regimen.EVENT_KINDS) == was and _status(home) == ["answered"]
    again = _step(home).paper.lines[0]  # and it can be answered again
    assert again.again and "Answer it again" in c.get(f"/review/pa/{PAPER}/medicines").text
    _answer(c, again, do="change", item_id=MET, dose_amount="1000", dose_unit="mg", frequency="twice a day", day="today")
    assert _list(home) == {"Metformin": "1000 mg twice a day"} and not _step(home).paper.lines[0].again


def test_the_whole_paper_can_be_left_at_once(home):
    _item(home, MET, "Metformin")
    _write(home, PAPER, *({"name_raw": f"Example{n}", "context": "med_list"} for n in range(30)))
    c = _client(_build(home))
    sent = " ".join(x.id for x in _step(home).paper.waiting[:29])
    assert _post(c, f"/review/pa/{PAPER}/medicines", lines=sent).status_code == 303
    assert len(_step(home).paper.waiting) == 1  # only what the page showed
    assert max(ev["ts"] for ev in _events(home, reconcile.ANSWERED)) <= events.now()[:16] + ":99"
    assert _list(home) == {"Metformin": "500 mg"}


# ---- refusals ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("form, reason", [
    ({"do": "change", "dose_amount": "5", "dose_unit": "mg", "frequency": "once a day", "day": "today"}, "pick which medicine on your list"),
    ({"do": "change", "item_id": MET, "dose_amount": "5", "dose_unit": "mg", "day": "today"}, "say how often you take it"),
    ({"do": "change", "item_id": MET, "dose_unit": "mg", "frequency": "once a day", "day": "today"}, "you gave a unit but no amount"),
    ({"do": "change", "item_id": MET, "dose_amount": "5", "frequency": "once a day", "day": "today"}, "say what the amount is in"),
    ({"do": "change", "item_id": MET, "frequency": "not sure", "day": "today"}, "give the new dose"),
    ({"do": "change", "item_id": MET, "dose_amount": "5", "dose_unit": "mg", "frequency": "once a day"}, "say from which day"),
    ({"do": "change", "item_id": MET, "dose_amount": "5", "dose_unit": "mg", "frequency": "once a day", "day": "other"}, "type the date"),
    ({"do": "change", "item_id": MET, "dose_amount": "5", "dose_unit": "mg", "frequency": "once a day", "day": "paper", "date": "2026-02-01"}, "keep one of the two"),
    ({"do": "change", "item_id": MET, "dose_amount": "5", "dose_unit": "mg", "frequency": "once a day", "date": "2025-12-01"}, "is before 5 Jan 2026"),
    ({"do": "change", "item_id": MET, "dose_amount": "500", "dose_unit": "mg", "frequency": "not sure", "day": "today"}, "already says 500 mg"),
    ({"do": "stop", "day": "today"}, "pick which medicine on your list"),
    ({"do": "stop", "item_id": MET, "day": "unknown"}, "say which was the first day without it"),
    ({"do": "now", "name": "X", "frequency": "once a day", "day": "today"}, "pick what kind of medicine it is"),
    ({"do": "now", "name": f"For {OWNER}", "item_kind": "rx", "frequency": "once a day", "day": "today"}, "an identifier is in what you typed"),
])
def test_a_form_that_says_too_little_is_refused_in_plain_words_and_saves_nothing(home, form, reason):
    _item(home, MET, "Metformin")
    line, before = _one(home), len(_events(home))
    r = _post(_client(home), _url(line), step="check", **form)
    said = html.unescape(re.search(r'<p class="banner fail" role="alert">(.*?)</p>', r.text, re.S).group(1))
    assert r.status_code == 422 and reason in said and f'value="For {OWNER}' not in r.text
    assert len(_events(home)) == before


def test_a_name_kept_for_the_phones_list_isnt_added_twice(home):
    from diagnoser import phone

    _item(home, MET, "Existing")
    phone.save_alias(home.data_root, "pa", "Omeprazole", MET)
    line = _one(home, name_raw="Omeprazole")
    r = _post(_client(home), _url(line), step="check", do="now", name="Omeprazole", item_kind="otc", frequency="once a day", day="today")
    assert r.status_code == 422 and "already uses that name" in r.text


def test_a_paper_dated_after_today_isnt_offered_as_the_day(home):
    _item(home, MET, "Metformin")
    ahead = (date.today() + timedelta(days=9)).isoformat()
    _write(home, PAPER, {"name_raw": "Metformin", "dose_raw": "1000 mg", "context": "prescribed"}, day=ahead)
    (line,) = _step(_build(home)).paper.waiting
    c = _client(home)
    assert "the date on the paper" not in c.get(f"{_url(line)}?do=change").text
    r = _post(c, _url(line), step="check", do="change", item_id=MET, dose_amount="1000", dose_unit="mg", frequency="once a day", date=ahead)
    assert r.status_code == 422 and "hasn't come yet" in html.unescape(r.text)


def test_the_same_form_sent_twice_saves_once(home):
    line, c = _one(home), _client(home)
    fields = _hidden(_check(c, line, do="now", name="Metformin", item_kind="rx", frequency="once a day", day="today"), _url(line))
    for _ in range(2):
        assert _post(c, _url(line), step="save", **fields).status_code == 303
    assert len(_events(home, regimen.ADDED)) == 1 and _list(home) == {"Metformin": "once a day"}


def test_a_save_is_refused_when_the_list_or_the_answer_changed_since(home):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    fields = _hidden(_check(c, line, do="stop", item_id=MET, day="today"), _url(line))
    _put(home, regimen.CHANGED, "2026-05-01T09:00:00Z", item_id=MET, date="2026-05-01", precision="day", dose_amount=850, dose_unit="mg")
    r = _post(c, _url(line), step="save", **fields)
    assert r.status_code == 422 and "has changed since that page was shown" in r.text
    assert "Metformin, 850 mg" in _button(r.text)  # the page now says what the button would do
    fields = _hidden(r.text, _url(line))
    _press(c, line, "leave")
    r = _post(c, _url(line), step="save", **fields)
    assert r.status_code == 409 and "answered since the page was shown" in r.text
    assert _list(home) == {"Metformin": "850 mg"}


@pytest.mark.parametrize("n", [1, 2])
def test_a_save_cut_short_is_finished_by_the_next_try(home, monkeypatch, n):
    line, c = _one(home), _client(home)
    fields = _hidden(_check(c, line, do="now", name="Metformin", item_kind="rx", frequency="once a day", day="today"), _url(line))
    real, calls = events.append, []

    def cut(*a, **k):
        calls.append(1)
        if len(calls) > n:
            raise OSError("disk")
        return real(*a, **k)

    monkeypatch.setattr(events, "append", cut)
    r = _post(c, _url(line), step="save", **fields)
    assert r.status_code == 422 and "part of it may be on your list already; press the same button again" in r.text
    assert _hidden(r.text, _url(line)) == fields  # the same page, so its button finishes it
    monkeypatch.setattr(events, "append", real)
    page = c.get(f"/review/pa/{PAPER}/medicines").text
    assert "An earlier try at this line was cut short" in page and "Metformin" in _text(page) and _status(home) == ["waiting"]
    assert _post(c, _url(line), step="save", **fields).status_code == 303
    assert len(_events(home, regimen.ADDED)) == 1 and _list(home) == {"Metformin": "once a day"} and _status(home) == ["answered"]


def test_nothing_can_be_answered_while_saved_entries_cant_be_opened(home, monkeypatch):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    real = medications.load

    def short(*a, **k):
        log = real(*a, **k)
        log.files_skipped = 1
        return log

    monkeypatch.setattr(medications, "load", short)
    page = c.get(f"/review/pa/{PAPER}/medicines").text
    assert "couldn&#39;t be opened just now" in page and "?do=" not in page and 'value="leave"' not in page
    assert _post(c, _url(line), do="leave").status_code == 422
    assert not _events(home, reconcile.ANSWERED)


def test_a_line_that_was_corrected_since_leads_back_to_the_paper(home):
    line, c = _one(home), _client(home)
    _press(c, line, "leave")
    _write(home, PAPER, {"name_raw": "Metformin", "dose_raw": "850 mg", "sig_raw": "twice a day", "context": "med_list"})
    _build(home)
    assert _status(home) == ["waiting"]  # other words, so it is asked again
    r = c.get(f"{_url(line)}?do=now")
    assert r.status_code == 404 and "isn&#39;t on this paper any more" in r.text


# ---- planned dates, two entries of one name, other people and papers -------------------------------


def _plan(fx, item_id, *ranges):
    _put(fx, regimen.PLANNED, "2026-01-01T10:00:00Z", item_id=item_id, ranges=[{"from": a, "to": b} for a, b in ranges])


def test_an_entry_with_planned_dates_keeps_them(home):
    today = date.today()
    ahead = [(today + timedelta(days=n)).isoformat() for n in (5, 20)]
    _item(home, MET, "Metformin")
    _plan(home, MET, ("2026-01-05", "2026-01-20"), tuple(ahead))
    line, c = _one(home), _client(home)
    page = _text(c.get(f"/review/pa/{PAPER}/medicines").text)
    assert "planned, not taken today" in page and "Planned: 5 Jan 2026 to 20 Jan 2026" in page
    checked = _text(_check(c, line, do="change", item_id=MET, dose_amount="1000", dose_unit="mg", frequency="once a day", day="today"))
    assert "Its planned dates stay as they are." in checked
    _answer(c, line, do="change", item_id=MET, dose_amount="1000", dose_unit="mg", frequency="once a day", day="today")
    assert medications.load(home.data_root, "pa").plan(MET)[-1] == tuple(ahead)


def test_two_entries_of_one_name_are_told_apart_and_only_the_named_one_changes(home):
    _item(home, MET, "Metformin", often="once a day")
    _item(home, MET2, "Metformin", dose=850)
    line, c = _one(home), _client(home)
    form = _text(c.get(f"{_url(line)}?do=change").text)
    assert "Metformin , 500 mg once a day" in form and "Metformin , 850 mg" in form
    said, _ = _answer(c, line, do="stop", item_id=MET2, day="today")
    assert said.startswith("Take Metformin, 850 mg off my list")
    assert set(medications.load(home.data_root, "pa").open) == {MET}
    assert not [ev for ev in _events(home, reconcile.ANSWERED) if ev["key"].startswith("unlogged_mention")]  # the name goes on naming either


def test_each_person_has_their_own_papers_and_list(home):
    _item(home, MET, "Metformin", often="once a day")
    mention = {"name_raw": "Metformin", "dose_raw": "500 mg", "sig_raw": "once a day", "context": "med_list"}
    _write(home, PAPER, mention)
    _write(home, OTHER, mention, profile="pb")
    c = _client(_build(home))
    assert (_status(home), _status(home, OTHER, "pb")) == (["same"], ["waiting"])
    (line,) = _step(home, OTHER, "pb").paper.waiting
    assert "Nothing is on your list" in c.get(f"/review/pb/{OTHER}/medicines").text
    r = _post(c, _url(line, "pb"), step="check", do="stop", item_id=MET, day="today")
    assert r.status_code == 422 and "pick which medicine" in r.text
    assert c.get(f"/review/pb/{PAPER}/medicines").status_code == 303  # not that person's paper


@pytest.mark.parametrize("kind", ["fhir", "text"])
def test_a_note_and_a_health_record_file_go_the_same_way(home, kind):
    place = {"page": None, "line": 2} if kind == "text" else {}
    _write(home, PAPER, {"name_raw": "Metformin", "dose_raw": "500 mg", "context": "prescribed", **place}, kind=kind)
    page = _client(_build(home)).get(f"/review/pa/{PAPER}/medicines").text
    assert "Read as a medicine prescribed" in page and "I take this now" in page and "/page/1.png" not in page
    assert ("came from a health record file" in page) == (kind == "fhir") and ("Correct it on Review" in page) == (kind == "text")


# ---- what was read is compared with the paper ---------------------------------------------------------


def _pdf(fx, doc_id, *lines):
    """A page that prints `lines`, where the inventory saw it."""
    import pymupdf

    from diagnoser.inventory import Entry, Inventory, sha256_file

    at = fx.data_root / "private" / "inventory.json"
    inv = Inventory.load_or_empty(at)
    root, folder = next(iter(fx.ctx.load().raw_roots.items()))
    path = folder / f"{doc_id}.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        for n, text in enumerate(lines):
            page.insert_text((60, 90 + 60 * n), text)
        doc.save(path)
    inv.entries[doc_id] = Entry(doc_id=doc_id, root=root, path=path.name, sha256=sha256_file(path), kind="pdf", pages=1, profile="pa")
    at.write_text(inv.to_json(), encoding="utf-8")


def test_each_line_stands_beside_its_picture_on_every_page_with_a_button(home):
    _item(home, MET, "Metformin")
    _pdf(home, PAPER, "Metformin 1000 mg twice a day", "Lisinopril 10 mg: stop")
    _write(home, PAPER, {"name_raw": "Metformin", "dose_raw": "1000 mg", "context": "med_list"}, {"name_raw": "Zzyx", "context": "med_list"})
    c = _client(_build(home))
    line, lost = _step(home).paper.waiting
    crop = f"{_url(line)}/page/1.png"
    page = c.get(f"/review/pa/{PAPER}/medicines").text
    assert f'<img src="{crop}"' in page and f'<img src="/review/pa/{PAPER}/page/1.png"' in page  # the row's crop, or the whole page
    assert page.count("Compare the two first.") == 2 and "go by the picture" in page
    r = c.get(crop)
    assert r.status_code == 200 and r.content.startswith(b"\x89PNG")
    assert c.get(f"{_url(lost)}/page/1.png").status_code == 404 and c.get(f"{_url(line)}/page/2.png").status_code == 404
    for do in ("now", "change", "stop", "listed"):
        form = c.get(f"{_url(line)}?do={do}").text
        assert form.index(crop) < form.index("Compare the two first.") < form.index('id="answer"')
    checked = _check(c, line, do="change", item_id=MET, dose_amount="1000", dose_unit="mg", frequency="not sure", day="today")
    assert checked.index('value="save"') < checked.index(crop) < checked.index("Compare the two.")  # compared twice by now: the button comes first


def test_with_no_picture_the_person_is_sent_to_the_paper_itself(home):
    page = _client(home)
    _one(home)
    text = _text(page.get(f"/review/pa/{PAPER}/medicines").text)
    assert "No picture can be shown here. Compare this with the paper itself first." in text


def _mark(fx, kind, *rows, index=0):
    folder = fx.data_root / "staging" / "pa"
    folder.mkdir(parents=True, exist_ok=True)
    kept = {"status": "verified", "record": {"med_mentions": list(rows)}, "checks": [{"table": "med_mentions", "index": index, "kind": kind}]}
    (folder / f"{PAPER}.json").write_text(json.dumps(kept), encoding="utf-8")


def test_a_mark_that_says_tick_drop_leads_to_review_as_this_page_has_no_drop_box(home):
    row = {"page": 1, "name_raw": "Metformin", "dose_raw": "1000 mg", "sig_raw": "twice a day", "context": "med_list"}
    _mark(home, "says_nothing", row)
    _line, c = _one(home), _client(home)
    page = _text(c.get(f"/review/pa/{PAPER}/medicines").text)
    assert "open the paper on Review and tick its Drop box there" in page and "or tick Drop" not in page


def test_a_mark_from_review_is_shown_here_and_fills_no_dose(home):
    row = {"page": 1, "name_raw": "Metformin", "dose_raw": "1000 mg", "sig_raw": "twice a day", "context": "med_list"}
    _mark(home, "name_not_on_page", {"name_raw": "Dropped"}, row, index=1)  # rows dropped on Review leave the places as they were read
    line, c = _one(home), _client(home)
    page = _text(c.get(f"/review/pa/{PAPER}/medicines").text)
    assert "Marked on Review" in page and "the name isn't on the page" in page
    form = c.get(f"{_url(line)}?do=now").text
    assert "the name isn" in form and 'name="dose_amount" inputmode="decimal" size="8" value=""' in form and "selected" not in form
    _mark(home, "a_kind_added_later", row)
    assert "a kind added later" in c.get(f"/review/pa/{PAPER}/medicines").text
    _mark(home, "name_not_on_page", row | {"dose_raw": "100 mg"})  # other words: the person put them right
    assert "Marked on Review" not in c.get(f"/review/pa/{PAPER}/medicines").text


def test_a_marked_line_the_same_as_the_list_waits_so_the_mark_is_seen(home):
    _item(home, MET, "Metformin", often="twice a day")
    row = {"page": 1, "name_raw": "Metformin", "dose_raw": "500 mg", "sig_raw": "twice a day", "context": "med_list"}
    _write(home, PAPER, row)
    _mark(home, "name_not_on_page", row)
    c = _client(_build(home))
    (line,) = _step(home).paper.waiting
    page = _text(c.get(f"/review/pa/{PAPER}/medicines").text)
    assert "1 line to answer" in page and "the name isn't on the page" in page and "As read, this is the same as your list." in page
    assert "1 line to answer" in _text(c.get("/medications").text)
    _press(c, line, "leave")
    assert _status(home) == ["answered"]


def test_one_letter_that_changes_five_medicines(home):
    """Two stopped, one halved, one more often, one for when the pharmacy has it: each answer is kept, and the page says what changed."""
    ids = [f"it-00000000000000b{n}" for n in range(1, 5)]
    for item_id, name in zip(ids, ("Aaa", "Bbb", "Ccc", "Ddd"), strict=False):
        _item(home, item_id, name, dose=100, often="three times a day")
    _write(home, PAPER, *({"name_raw": n, "sig_raw": s, "context": x} for n, s, x in (
        ("Aaa", "stop", "stopped"), ("Bbb", "stop", "stopped"), ("Ccc", "half", "med_list"), ("Ddd", "one more", "med_list"), ("Eee", "when in stock", "started"))))
    c = _client(_build(home))
    one, two, three, four, five = _step(home).paper.waiting
    _answer(c, one, do="stop", item_id=ids[0], day="paper")
    _answer(c, three, do="change", item_id=ids[2], dose_amount="50", dose_unit="mg", frequency="three times a day", day="paper")
    page = _text(c.get(f"/review/pa/{PAPER}/medicines").text)  # left here, and opened again
    assert "3 lines to answer" in page and "2 answered and saved." in page and "What you have changed so far" in page
    assert "Aaa: off your list, stopped 28 Feb 2026" in page
    assert "Ccc: 50 mg three times a day from 28 Feb 2026. Before that, 100 mg three times a day" in page
    assert "Go back and pick “I haven’t started it yet”" in c.get(f"{_url(five)}?do=now").text
    _answer(c, two, do="stop", item_id=ids[1], day="paper")
    _answer(c, four, do="change", item_id=ids[3], dose_amount="100", dose_unit="mg", frequency="four times a day", day="paper")
    _answer(c, five, do="now", name="Eee", item_kind="rx", frequency="once a day", day="today")
    page = _text(c.get(f"/review/pa/{PAPER}/medicines").text)
    assert "What changed on your list" in page and len(_step(home).paper.changed) == 5
    assert "Eee, once a day: added to your list, since" in page
    assert _list(home) == {"Ccc": "50 mg three times a day", "Ddd": "100 mg four times a day", "Eee": "once a day"}


# ---- not asked twice --------------------------------------------------------------------------------


def _same_words(fx):
    m = {"name_raw": "Metformin", "dose_raw": "1000 mg", "sig_raw": "2x daily", "context": "med_list"}
    _write(fx, PAPER, m)
    _write(fx, OTHER, m, day="2026-04-01")
    (line,) = _step(_build(fx)).paper.waiting
    return line


def test_the_same_words_on_another_paper_arent_asked_again_until_the_entry_changes(home):
    _item(home, MET, "Metformin")
    line, c = _same_words(home), _client(home)
    _answer(c, line, do="change", item_id=MET, dose_amount="1000", dose_unit="mg", frequency="twice a day", day="paper")
    assert _status(home, OTHER) == ["carried"]
    assert "You answered the same words on another paper" in c.get(f"/review/pa/{OTHER}/medicines").text
    _put(home, regimen.CHANGED, "2099-01-01T00:00:00Z", item_id=MET, date="2026-05-01", precision="day", dose_amount=850, dose_unit="mg")
    assert _status(home, OTHER) == ["waiting"]


def test_leaving_the_list_is_about_one_paper(home):
    _item(home, MET, "Metformin")
    line, c = _same_words(home), _client(home)
    _press(c, line, "leave")
    assert (_status(home), _status(home, OTHER)) == (["answered"], ["waiting"])


def test_an_answer_an_older_version_took_settles_its_line(home):
    _item(home, MET, "Metformin")
    _write(home, PAPER, {"name_raw": "Metformin", "dose_raw": "1000 mg", "context": "med_list"}, {"name_raw": "Omeprazole", "context": "med_list"})
    _write(home, OTHER, {"name_raw": "Omeprazole", "context": "med_list"}, at="2026-06-01T00:00:00Z")
    _build(home)
    row = next(r for r in reconcile.open_rows(home.ctx.cache_db, home.data_root, "pa") if r["kind"] == "dose_mismatch")
    _put(home, reconcile.ANSWERED, "2026-05-01T00:00:00Z", key=row["key"], action="dismiss", reason="synthetic", row_key=row["row_key"])
    _put(home, reconcile.ANSWERED, "2026-05-01T00:00:01Z", key="unlogged_mention:pa:omeprazole", action="dismiss", reason="synthetic")
    assert (_status(home), _status(home, OTHER)) == (["before", "before"], ["waiting"])  # the later paper came after that answer
    _build(home)
    assert (_status(home), _status(home, OTHER)) == (["before", "before"], ["waiting"])


# ---- beside the reconciliation queue ----------------------------------------------------------------


def test_an_answer_here_answers_the_queues_question_too(home):
    """So the counts made from the queue agree, and an older version doesn't ask it."""
    _item(home, MET, "Metformin")
    _write(home, PAPER, {"name_raw": "Glucophage", "context": "med_list"}, {"name_raw": "Metformin", "dose_raw": "850 mg", "context": "med_list"})
    c = _client(_build(home))
    assert {r["kind"] for r in reconcile.open_rows(home.ctx.cache_db, home.data_root, "pa")} == {"unlogged_mention", "dose_mismatch"}
    brand, dose = _step(home).paper.waiting
    _answer(c, brand, do="change", item_id=MET, dose_amount="850", dose_unit="mg", frequency="not sure", day="today")
    _press(c, dose, "leave")
    old = [ev for ev in _events(home, reconcile.ANSWERED) if not ev["key"].startswith("paper_line")]
    assert {(ev["key"].split(":")[0], ev["action"]) for ev in old} == {("unlogged_mention", "link"), ("dose_mismatch", "dismiss")}
    assert reconcile.open_rows(home.ctx.cache_db, home.data_root, "pa") == []
    conn = sqlite3.connect(home.ctx.cache_db)
    assert conn.execute("SELECT COUNT(*) FROM reconciliation_items WHERE status = 'open'").fetchone() == (0,)
    conn.close()


def test_every_event_is_one_an_older_version_reads(home):
    _item(home, MET, "Metformin")
    _answer(_client(home), _one(home), do="change", item_id=MET, dose_amount="850", dose_unit="mg", frequency="not sure", day="today")
    assert [ev["kind"] for ev in _events(home) if ev["ts"] >= "2026-06"] == [regimen.CHANGED, reconcile.ANSWERED, reconcile.ANSWERED]
    (own,) = [ev for ev in _events(home, reconcile.ANSWERED) if ev["key"].startswith("paper_line")]
    assert own["action"] in reconcile.ACTIONS and own["key"] == f"paper_line:{PAPER}:{own['key'].split(':')[2]}"
    assert reconcile._mention(own["key"]) is None and "etformin" not in json.dumps(own)


CLAIM = "every medicine line in the papers read and checked so far is the same as your list, or answered"
NOT_COMPARED = "Your list couldn’t be compared with your papers yet"


def _left(monkeypatch, **counts):
    monkeypatch.setattr(papers_left, "waiting", lambda cfg, profile: papers_left.UNKNOWN | {"known": True} | counts)


def _clear(fx):
    for p in (fx.data_root / "verified" / "pa").glob("*.json"):
        p.unlink()


def _differences(fx):
    """What the brief counts beside the medicines."""
    return brief.current(fx.data_root, fx.ctx.cache_db, "pa", "2026-06-01")["sections"]["medications"]["open_reconciliation"]


def _medications(fx):
    return html.unescape(re.sub(r"<[^>]+>", "", _client(fx).get("/medications?profile=pa").text))


def test_medications_claims_a_match_only_for_papers_that_were_read(home, monkeypatch):
    _item(home, MET, "Metformin")
    _clear(home)
    _left(monkeypatch, unread=2)
    page = _medications(_build(home))
    assert "None of your papers has been read and checked yet, so nothing could be compared" in page
    assert "2 papers still wait to be read and checked." in page and NOT_COMPARED in page
    assert CLAIM not in page and "No differences to sort out" not in page and "that no record names" not in page

    _write(home, OTHER, {"name_raw": "Penicillin", "context": "allergy"})
    page = _medications(_build(home))
    assert "The papers read and checked so far name no medicine" in page and NOT_COMPARED in page
    assert CLAIM not in page and "No differences to sort out" not in page and "that no record names" not in page
    assert _differences(home) == 0

    _write(home, PAPER, {"name_raw": "Metformin", "dose_raw": "500 mg", "context": "med_list"})
    page = _medications(home)  # checked since the database was made
    assert "Press Update database on Setup first" in page and CLAIM not in page
    _left(monkeypatch, unread=1, unchecked=2, new_files=1)
    page = _medications(_build(home))
    assert CLAIM in page and "No differences to sort out" in page and NOT_COMPARED not in page
    assert "3 other papers still wait to be read and checked, so this doesn't cover them." in page
    assert "1 file in your folders is new, changed or waiting for an answer from you, so this doesn't cover it." in page


def test_a_medicine_line_that_doesnt_say_how_it_was_taken_is_compared_too(home, monkeypatch):
    _item(home, MET, "Metformin")
    _item(home, LIS, "Lisinopril")
    _clear(home)
    _left(monkeypatch)
    _write(home, PAPER, {"name_raw": "Metformin", "dose_raw": "500 mg"})
    page = _medications(_build(home))
    assert "that no record names: Lisinopril" in " ".join(page.split()) and _differences(home) >= 1
    assert NOT_COMPARED not in page and "name no medicine" not in page


def test_medications_says_when_the_unread_papers_arent_known(home, monkeypatch):
    _write(home, PAPER, {"name_raw": "Penicillin", "context": "allergy"})
    _left(monkeypatch, known=False)
    assert "Whether other papers still wait to be read isn't known here." in _medications(_build(home))
    _left(monkeypatch, unreachable=True)
    assert "couldn't be opened, so more papers may be waiting" in _medications(home)
    _left(monkeypatch)
    page = _medications(home)
    assert "to be read and checked" not in page and "in your folders" not in page


def test_medications_leads_to_the_step_and_doesnt_ask_about_a_line_itself(home):
    _item(home, MET, "Metformin", item_kind="otc")
    for doc_id, day in ((PAPER, "2026-02-28"), (OTHER, "2025-02-28"), (THIRD, None)):
        _write(home, doc_id, {"name_raw": "Metformin", "dose_raw": "850 mg", "context": "med_list"}, {"name_raw": "Omeprazole", "context": "stopped"}, day=day)
    c = _client(_build(home))
    page = c.get("/medications").text
    links = re.findall(r'/review/pa/(\w+)/medicines"', page)
    assert links == [PAPER, OTHER, THIRD]  # newest first
    assert "date doesn" not in page and "dose differs" not in page and "Link</button>" not in page
    assert "No differences to sort out" in page
    lines = re.search(r'name="lines" value="([^"]+)"', page).group(1)
    r = _post(c, "/medications/pa", action="papers_leave", lines=lines)
    assert r.headers["location"].endswith("msg=papers_left") and not [p for p in _papers(home) if p.waiting]
    assert "Nothing is waiting" in c.get("/medications").text
    assert _post(c, "/medications/pa", action="papers_leave", lines=lines).headers["location"].endswith("msg=papers_none")


def test_home_has_a_calm_line_that_leads_there(home):
    _one(home)
    page = _client(home).get("/?profile=pa").text
    assert "A paper names medicines you can compare with your list, when you like." in page
    line = next(x for x in re.findall(r'<p class="dash-note[^"]*">.*?</p>', page, re.S) if "when you like" in x)
    assert 'class="dash-note info"' in line and "/medications?profile=pa#paper-medicines" in line
    assert "medication difference" not in page


def test_verify_leads_to_the_step_only_when_a_line_waits(home, monkeypatch):
    from diagnoser import review_files, review_save

    monkeypatch.setattr(review_save, "verify", lambda *a, **k: {"revision": 1})
    monkeypatch.setattr(review_files, "check_page", lambda *a, **k: None)
    line, c = _one(home), _client(home)
    r = _post(c, f"/review/pa/{PAPER}", action="verify")
    assert r.headers["location"] == f"/review/pa/{PAPER}/medicines?msg=paper_verified"
    page = c.get(r.headers["location"]).text
    assert "Do this later" in page
    _press(c, line, "leave")
    assert _post(c, f"/review/pa/{PAPER}", action="verify").headers["location"] == "/review?msg=verified"


# ---- what is saved is what was confirmed, or nothing --------------------------------------------------


def _fields(c, line, **form) -> dict:
    """What the page with "what will change" sends when its button is pressed."""
    return _hidden(_check(c, line, **form), _url(line))


def _save(c, line, fields):
    return _post(c, _url(line), step="save", **fields)


def _dose(amount, day="today", item_id=MET, often="twice a day", **more):
    return {"do": "change", "item_id": item_id, "dose_amount": amount, "dose_unit": "mg", "frequency": often, "day": day} | more


def _log(fx, kind, profile="pa", **fields):
    """An entry made on Medications while the paper's page is open."""
    medications._write(fx.data_root, medications.load(fx.data_root, profile), profile, "desktop", [events.new(kind, **fields)])


def _cut(monkeypatch, after):
    """Let that many events be written, then fail as a full disk does. Returns what puts it right."""
    real, calls = events.append, []

    def cut(*a, **k):
        calls.append(1)
        if len(calls) > after:
            raise OSError("disk")
        return real(*a, **k)

    monkeypatch.setattr(events, "append", cut)
    return lambda: monkeypatch.setattr(events, "append", real)


def _page(c, doc_id=PAPER):
    return c.get(f"/review/pa/{doc_id}/medicines").text


def _corrected(fx, *mentions, build=True, **kw):
    """The paper as a correction on Review leaves it, before or after the database is updated."""
    _write(fx, PAPER, *({"context": "med_list"} | m for m in mentions), at="2026-06-01T00:00:00Z", **kw)
    path = fx.data_root / "verified" / "pa" / f"{PAPER}.json"
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"revision": 2}), encoding="utf-8")
    if build:
        _build(fx)


def test_going_back_after_a_save_to_change_the_dose_is_never_called_saved(home):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    first, other = _fields(c, line, **_dose("1000")), _fields(c, line, **_dose("850"))
    assert _save(c, line, first).status_code == 303
    said = _events(home)
    assert _save(c, line, first).status_code == 303 and _events(home) == said  # the very same page again
    for fields in (first | {"dose_amount": "850"}, other):
        r = _save(c, line, fields)
        assert r.status_code == 409 and "Not saved" in r.text and "Metformin: 1000 mg twice a day from" in _text(r.text)
    for step in ("check", "edit"):
        assert _post(c, _url(line), step=step, **other).status_code == 409
    assert _events(home) == said and _list(home) == {"Metformin": "1000 mg twice a day"}


def test_a_page_sent_again_isnt_called_saved_once_the_list_says_something_else(home):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    fields = _fields(c, line, **_dose("1000"))
    _save(c, line, fields)
    _log(home, regimen.CHANGED, item_id=MET, date=date.today().isoformat(), precision="day", dose_amount=850, dose_unit="mg")
    assert _save(c, line, fields).status_code == 409 and _list(home) == {"Metformin": "850 mg"}


def test_another_dose_after_a_save_cut_short_is_refused_and_the_same_one_finishes_it(home, monkeypatch):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    first, other = _fields(c, line, **_dose("1000")), _fields(c, line, **_dose("850"))
    mend = _cut(monkeypatch, 1)  # the new dose is written, its answer isn't
    assert _save(c, line, first).status_code == 422
    mend()
    now = _step(home).paper.lines[0]
    for fields in (other, _fields(c, now, **_dose("850"))):
        r = _save(c, line, fields)
        assert r.status_code == 422 and "an earlier try at this line was cut short after it changed Metformin" in html.unescape(r.text)
    assert _list(home) == {"Metformin": "1000 mg twice a day"} and _status(home) == ["waiting"]
    assert "Metformin: 1000 mg twice a day from" in _text(_page(c))
    assert _save(c, line, first).status_code == 303
    assert len(_events(home, regimen.CHANGED)) == 1 and _status(home) == ["answered"]


@pytest.mark.parametrize("do", ["listed", "leave"])
def test_a_save_cut_short_can_be_settled_as_it_stands_and_is_still_mentioned(home, monkeypatch, do):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    fields = _fields(c, line, **_dose("1000"))
    mend = _cut(monkeypatch, 1)
    _save(c, line, fields)
    mend()
    _press(c, line, do, MET if do == "listed" else "")
    page = _text(_page(c))
    assert "Metformin: 1000 mg twice a day from" in page and "Your list stays as it was" not in page
    assert _save(c, line, fields).status_code == 409  # the first page isn't the answer that stands


def test_a_line_that_changed_two_entries_mentions_both(home, monkeypatch):
    _item(home, MET, "Metformin")
    _item(home, LIS, "Lisinopril", dose=10)
    line, c = _one(home), _client(home)
    fields = _fields(c, line, **_dose("1000", item_id=LIS))  # the wrong one
    mend = _cut(monkeypatch, 1)
    _save(c, line, fields)
    mend()
    _press(c, line, "leave")
    _answer(c, _step(home).paper.lines[0], **_dose("1000"))
    page = _text(_page(c))
    assert "Lisinopril: 1000 mg twice a day from" in page and "Metformin: 1000 mg twice a day from" in page


def test_a_cut_short_save_isnt_finished_over_a_later_entry(home, monkeypatch):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    fields = _fields(c, line, **_dose("1000"))
    mend = _cut(monkeypatch, 1)
    _save(c, line, fields)
    mend()
    _log(home, regimen.CHANGED, item_id=MET, date=date.today().isoformat(), precision="day", dose_amount=850, dose_unit="mg")
    assert _save(c, line, fields).status_code == 422 and _status(home) == ["waiting"] and _list(home) == {"Metformin": "850 mg"}


class _Clock(date):
    """`date.today()` for the step, moved by the test."""

    now = date.today()

    @classmethod
    def today(cls):
        return cls.now


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(paper_medicines, "date", _Clock)
    monkeypatch.setattr(_Clock, "now", date.today())
    return _Clock


def test_a_page_from_before_midnight_doesnt_save_another_day(home, clock):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    clock.now = date.today() - timedelta(days=1)
    page = _check(c, line, **_dose("1000"))
    clock.now = date.today()
    was = _events(home)
    r = _save(c, line, _hidden(page, _url(line)))
    assert r.status_code == 422 and _events(home) == was
    assert _button(page).endswith(paper_medicines.plain_day((date.today() - timedelta(days=1)).isoformat()))
    assert _button(r.text).endswith(paper_medicines.plain_day(date.today().isoformat()))  # what it would save now
    assert _save(c, line, _hidden(r.text, _url(line))).status_code == 303
    assert medications.load(home.data_root, "pa").periods[-1]["start_date"] == date.today().isoformat()


def test_a_paper_whose_date_was_corrected_doesnt_save_another_date_than_the_button_said(home):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    page = _check(c, line, **_dose("1000", day="paper"))
    _corrected(home, {"name_raw": "Metformin", "dose_raw": "1000 mg", "sig_raw": "twice a day"}, day="2026-03-28")
    was = _events(home)
    r = _save(c, line, _hidden(page, _url(line)))
    assert _button(page).endswith("28 Feb 2026") and r.status_code == 422 and _button(r.text).endswith("28 Mar 2026") and _events(home) == was


def test_two_tabs_dont_add_a_second_entry_without_the_notice(home):
    _write(home, PAPER, {"name_raw": "Metformin", "context": "med_list"}, {"name_raw": "Metformin 500 mg", "context": "started"})
    c = _client(_build(home))
    one, two = _step(home).paper.waiting
    form = {"do": "now", "name": "Metformin", "item_kind": "rx", "frequency": "once a day", "day": "today"}
    first, second = _check(c, one, **form), _check(c, two, **form)
    assert "Your list already has" not in second
    assert _save(c, one, _hidden(first, _url(one))).status_code == 303
    r = _save(c, two, _hidden(second, _url(two)))
    assert r.status_code == 422 and "Your list already has Metformin" in r.text and len(_events(home, regimen.ADDED)) == 1


def test_a_change_from_words_a_correction_took_away_is_still_mentioned(home):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    _answer(c, line, **_dose("1000"))
    _corrected(home, {"name_raw": "Metformin", "dose_raw": "500 mg"})  # what the list said all along, but for the change
    _press(c, _step(home).paper.lines[0], "leave")
    page = _text(_page(c))
    assert "Your list stays as it was" not in page and "Metformin: 1000 mg twice a day from" in page
    assert "words that this paper doesn’t have now" in page and "Put it right on Medications" in page


@pytest.mark.parametrize("put_right", [False, True])
def test_verify_leads_to_a_change_whose_line_is_gone_until_it_is_looked_at(home, monkeypatch, put_right):
    from diagnoser import review_files, review_save

    monkeypatch.setattr(review_save, "verify", lambda *a, **k: {"revision": 2})
    monkeypatch.setattr(review_files, "check_page", lambda *a, **k: None)
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    _answer(c, line, **_dose("1000"))
    _corrected(home)  # its only medicine line was dropped
    if put_right:
        _log(home, regimen.CHANGED, item_id=MET, date=date.today().isoformat(), precision="day", dose_amount=500, dose_unit="mg")
    page = _text(_page(c))
    assert "Metformin: 1000 mg twice a day from" in page and "This paper has no medicine line now." in page
    assert ("Check that your list is still right" in page) is not put_right
    at = _post(c, f"/review/pa/{PAPER}", action="verify").headers["location"]
    assert at == ("/review?msg=revised" if put_right else f"/review/pa/{PAPER}/medicines?msg=revised")
    assert f"/review/pa/{PAPER}/medicines" in c.get("/medications").text


@pytest.mark.parametrize("mention, amount", [
    ({"dose_raw": "500 mg", "sig_raw": "Take 2 tablets twice a day"}, ""),  # half of what is taken
    ({"dose_raw": "500 mg", "sig_raw": "2 tablets"}, ""), ({"dose_raw": "500 mg", "sig_raw": "twice a day with food"}, ""),
    ({"name_raw": "Metformin 1000 mg", "dose_raw": "500 mg"}, ""),
    ({"dose_raw": "500 mg", "sig_raw": "Twice a day"}, "500"), ({"dose_raw": "500 mg", "sig_raw": None}, "500"),
])
def test_an_amount_is_filled_in_only_when_the_directions_say_no_more_than_how_often(home, mention, amount):
    line = _one(home, **mention)
    assert paper_medicines.first_fill(line, "change")["dose_amount"] == amount
    assert f'name="dose_amount" inputmode="decimal" size="8" value="{amount}"' in _client(home).get(f"{_url(line)}?do=now").text


def test_a_paper_newer_than_the_database_takes_no_answer(home):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    fields, leave = _fields(c, line, **_dose("1000")), _one_press(c, line, "leave")
    _corrected(home, {"name_raw": "Metformin", "dose_raw": "100 mg"}, build=False)
    was, page = _events(home), _page(c)
    assert "?do=" not in page and 'value="leave"' not in page and "Leave my list as it is" not in page and "are settled" not in page
    assert "This paper was changed on Review, and the lines below are from before that. Press Update database on Setup , then open this page again." in _text(page)
    assert c.get(f"{_url(line)}?do=change").status_code == 303
    assert _save(c, line, fields).status_code == 409 and _post(c, _url(line), **leave).status_code == 409
    assert _post(c, _url(line), step="check", **_dose("1000"), seen="").status_code == 409
    assert _post(c, f"/review/pa/{PAPER}/medicines", lines=line.id).status_code == 422
    r = _post(c, "/medications/pa", action="papers_leave", lines=f"{PAPER}:{line.id}")
    assert r.headers["location"].endswith("msg=papers_none") and _events(home) == was
    _build(home)
    assert _step(home).paper.waiting[0].dose == "100 mg" and "?do=change" in _page(c)


def test_a_row_dropped_since_the_database_was_made_takes_no_answer_either(home):
    from diagnoser import rowdrop

    line, c = _one(home), _client(home)
    leave = _one_press(c, line, "leave")
    _put(home, rowdrop.KIND, None, doc_id=PAPER, table="med_mentions", row=0, status="dropped")
    assert _post(c, _url(line), **leave).status_code == 409
    _build(home)
    assert _step(home) is None


def test_correcting_a_paper_keeps_the_marks_on_the_lines_nobody_touched(home):
    from diagnoser import review_save

    row = {"page": 1, "name_raw": "Metformin", "dose_raw": "1000 mg", "sig_raw": "twice a day", "context": "med_list"}
    _mark(home, "name_not_on_page", {"name_raw": "Dropped"}, row, index=1)
    _line, c = _one(home), _client(home)
    review_save.reopen(home.data_root, "pa", PAPER, "desktop")
    for _ in range(2):  # and after a second correction
        assert "the name isn't on the page" in _text(_page(c))
        staged = home.data_root / "staging" / "pa" / f"{PAPER}.json"
        staged.write_text(json.dumps(json.loads(staged.read_text(encoding="utf-8")) | {"status": "verified"}), encoding="utf-8")
        review_save.reopen(home.data_root, "pa", PAPER, "desktop")
    assert "etformin" not in json.dumps(json.loads(staged.read_text(encoding="utf-8"))["medicine_marks"])
    _corrected(home, row | {"dose_raw": "100 mg"})
    assert "Marked on Review" not in _page(c)  # these words were put right


def test_medications_leads_back_to_a_settled_paper(home):
    line, c = _one(home), _client(home)
    assert "Papers already settled" not in c.get("/medications").text
    _press(c, line, "leave")
    page = c.get("/medications").text
    fold = re.search(r'<details class="more-fields" id="settled-papers">.*?</details>', page, re.S).group(0)
    assert "Papers already settled (1)" in fold and f'href="/review/pa/{PAPER}/medicines"' in fold


def test_a_stopped_line_with_nothing_like_it_on_the_list_says_how_to_record_it(home):
    said = "add it on Medications and pick “No, I took it before”"
    _one(home, context="stopped")
    c = _client(home)
    page = _page(c)
    assert said in _text(page) and "/medications?profile=pa#add" in page
    assert "No, I took it before" in c.get("/medications").text
    _item(home, MET, "Metformin")
    assert said not in _text(_page(c))


def test_the_brief_counts_what_medications_asks(home):
    from diagnoser import brief

    _write(home, PAPER, {"name_raw": "Omeprazole", "context": "med_list"})
    c = _client(_build(home))
    _press(c, _step(home).paper.lines[0], "leave")
    _write(home, OTHER, {"name_raw": "Omeprazole", "dose_raw": "40 mg", "context": "med_list"}, day="2026-04-01", at="2026-06-01T00:00:00Z")
    _build(home)

    def counts():
        model = medications.page_model(home.data_root, "pa", cache_db=home.ctx.cache_db)
        there = sum(len(p.waiting) for p in model["papers"]) + len([r for r in model["reconcile"] if not r.get("units_iu")])
        return there, brief.current(home.data_root, home.ctx.cache_db, "pa", "2026-06-02")["sections"]["medications"]["open_reconciliation"]

    assert counts() == (1, 1)
    _press(c, _step(home, OTHER).paper.lines[0], "leave")
    assert counts() == (0, 0)


def test_the_list_is_read_after_the_form_has_arrived(home, monkeypatch):
    """A phone sends slowly: another save may finish while its form is on the way."""
    from starlette.requests import Request

    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    fields, real = _fields(c, line, **_dose("1000")), Request.form

    async def slow(self, **k):
        got = await real(self, **k)
        if not _events(home, regimen.STOPPED):
            _log(home, regimen.STOPPED, item_id=MET, date="2026-05-01", precision="day")
        return got

    monkeypatch.setattr(Request, "form", slow)
    r = _save(c, line, fields)
    assert r.status_code == 422 and "isn&#39;t on your list of what you take now" in r.text and not _events(home, regimen.CHANGED)
    assert _list(home) == {}


def test_no_page_says_an_entrys_id(home):
    line, c = _one(home), _client(home)
    fields = _fields(c, line, do="now", name="Metformin", item_kind="rx", frequency="once a day", day="today")
    _put(home, regimen.STARTED, None, item_id="it-d693d693d693d693", date=DAY, precision="day", reconciles=line.key)  # its name's event is lost
    r = _save(c, line, fields)
    assert r.status_code == 422 and "cut short" in r.text and "it-d693" not in r.text and not _events(home, regimen.ADDED)


def test_a_change_is_stamped_after_the_last_answer(home):
    """Two computers' clocks differ: an entry made after an answer stands after it."""
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    _put(home, reconcile.ANSWERED, "2099-01-01T00:00:00Z", key=line.key, action="dismiss", choice="leave")
    _answer(c, _step(home).paper.lines[0], **_dose("1000"))
    assert _events(home, regimen.CHANGED)[-1]["ts"] > "2099-01-01T00:00:00Z" and _step(home).paper.lines[0].choice == "change"


def test_a_start_says_that_the_papers_date_may_not_be_the_day(home):
    line = _one(home)
    assert "The paper’s date may not be the day you started." in _text(_client(home).get(f"{_url(line)}?do=now").text)


def test_leaving_every_line_says_when_some_were_settled_already(home):
    _write(home, PAPER, {"name_raw": "Metformin", "context": "med_list"}, {"name_raw": "Omeprazole", "context": "med_list"})
    c = _client(_build(home))
    one, two = _step(home).paper.waiting
    _press(c, one, "leave")
    r = _post(c, f"/review/pa/{PAPER}/medicines", lines=f"{one.id} {two.id}")
    assert r.headers["location"].endswith("msg=papers_some") and "Saved for some of the lines" in c.get(r.headers["location"]).text


# ---- any order of presses ---------------------------------------------------------------------------


@pytest.mark.parametrize("do", ["listed", "leave"])
def test_one_answer_cut_short_after_its_older_question_says_that_it_isnt_finished(home, monkeypatch, do):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    fields = _one_press(c, line, do, MET if do == "listed" else "")
    mend = _cut(monkeypatch, 1)
    r = _post(c, _url(line), **fields)
    mend()
    assert r.status_code == 422 and "Not finished: the computer couldn't save this just now, so your answer may not be saved yet; your list stays as it is" in _text(r.text)
    assert "Not saved" not in r.text and _status(home) == ["waiting"] and len(_events(home, reconcile.ANSWERED)) == 1
    assert _post(c, _url(line), **fields).status_code == 303 and _status(home) == ["answered"]


GONE = "That press saved nothing, because this paper's medicines can't be found now. Your list below is as it stands."


def _landed(c, r) -> str:
    """The words of the page a press leads to, as a browser follows it."""
    while r.status_code == 303:
        r = c.get(r.headers["location"])
    assert r.status_code == 200, r.text
    return _text(r.text)


def _no_line(fx):
    _corrected(fx)


def _no_paper(fx):
    (fx.data_root / "verified" / "pa" / f"{PAPER}.json").unlink()
    _build(fx)


def _no_database(fx):
    fx.ctx.cache_db.unlink()


@pytest.mark.parametrize("lose", [_no_line, _no_paper, _no_database])
@pytest.mark.parametrize("press", ["save", "check", "edit", "listed", "leave", "all"])
def test_a_press_on_a_paper_that_is_gone_says_that_it_saved_nothing(home, press, lose):
    _item(home, MET, "Metformin")
    _write(home, PAPER, {"name_raw": "Metformin", "dose_raw": "1000 mg", "context": "med_list"}, *([{"name_raw": "Lisinopril", "context": "med_list"}] if press == "all" else []))
    c, waiting = _client(_build(home)), _step(home).paper.waiting
    line = waiting[0]
    if press == "all":
        assert "Leave my list as it is for these 2 lines" in _text(_page(c))
        url, fields = f"/review/pa/{PAPER}/medicines", {"lines": " ".join(x.id for x in waiting)}
    elif press in ("listed", "leave"):
        url, fields = _url(line), _one_press(c, line, press, MET if press == "listed" else "")
    else:
        url, fields = _url(line), _fields(c, line, **_dose("1000")) | {"step": press}
    lose(home)
    was = _events(home)
    r = _post(c, url, **fields)
    assert r.status_code == 303 and GONE in _landed(c, r) and _events(home) == was
    assert GONE not in _landed(c, c.get(f"/review/pa/{PAPER}/medicines"))  # only opening it presses nothing


def test_a_second_press_after_the_first_saved_says_only_what_that_press_did(home):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    fields = _fields(c, line, **_dose("1000"))
    first = _save(c, line, fields)
    home.ctx.cache_db.unlink()
    second = _save(c, line, fields)
    assert GONE in _landed(c, second) and len(_events(home, regimen.CHANGED)) == 1
    assert "Saved. Your list has the new dose" in _landed(c, first)  # what the first one saved is said wherever it lands


@pytest.mark.parametrize("mention", [
    {"name_raw": "Amlodipine 5 mg benazepril 20 mg", "dose_raw": "5 mg"}, {"name_raw": "Metformin 500 mg tablet, take 2 tablets", "dose_raw": "500 mg"},
    {"name_raw": "Metformin 2 tablets", "dose_raw": "500 mg"}, {"name_raw": "Metformin 500 mg 500 mg", "dose_raw": "500 mg"},
    {"name_raw": "Metformin 1500 mg", "dose_raw": "500 mg"}, {"name_raw": "Metformin, take two tablets", "dose_raw": "500 mg"},
    {"name_raw": "Insulin glargine", "dose_raw": "100 units/mL"}, {"name_raw": "Insulin glargine 100 units/mL", "dose_raw": "100 units/mL"},
    {"name_raw": "Insulin glargine", "dose_raw": "100 units/ML"}, {"name_raw": "Insulin 100 units per mL", "dose_raw": "100 units"},
    {"name_raw": "Metformin ½ tablet", "dose_raw": "500 mg"}, {"name_raw": "Metformin, ¼ tablet", "dose_raw": "500 mg"},
    {"name_raw": "Metformin ¾ tablet", "dose_raw": "500 mg"}, {"name_raw": "Prednisone, take eight tablets", "dose_raw": "5 mg"},
    {"name_raw": "Prednisone twenty tablets", "dose_raw": "5 mg"}, {"name_raw": "Metformin", "dose_raw": "500 mg/tablet"},
    {"name_raw": "Metformin", "dose_raw": "500 mg/tab"}, {"name_raw": "Metformin", "dose_raw": "500 mg/Capsule"}, {"name_raw": "Metformin", "dose_raw": "500 mg/cap"},
])
def test_no_amount_is_filled_in_beside_another_number_or_from_a_strength(home, mention):
    fill = paper_medicines.first_fill(_one(home, sig_raw=None, **mention), "change")
    assert (fill["dose_amount"], fill["dose_unit"]) == ("", "")


def test_the_dose_said_once_more_in_the_name_is_still_filled_in(home):
    fill = paper_medicines.first_fill(_one(home, name_raw="Metformin 500 MG tablet", dose_raw="500 mg"), "change")
    assert (fill["dose_amount"], fill["dose_unit"]) == ("500", "mg")


@pytest.mark.parametrize("amount, said", [
    (1234567, "1234567"), (1000000, "1000000"), (0.00005, "0.00005"), (2.50, "2.5"), (100, "100"), (1000.0, "1000"), (1234567.25, "1234567.25")])
def test_a_dose_is_printed_in_full(amount, said):
    assert medications._dose_text({"dose_amount": amount, "dose_unit": "units"}) == f"{said} units"


def test_a_large_dose_is_printed_in_full_and_a_small_change_of_it_is_saved(home):
    from diagnoser import phone_queue

    _item(home, MET, "Bacitracin", dose=1000000, unit="units")
    line, c = _one(home, name_raw="Bacitracin", dose_raw="1000001 units", sig_raw=None), _client(home)
    said, _ = _answer(c, line, do="change", item_id=MET, dose_amount="1000001", dose_unit="units", frequency="not sure", day="paper")
    assert said == "Change Bacitracin from 1000000 units to 1000001 units from 28 Feb 2026" and _list(home) == {"Bacitracin": "1000001 units"}
    assert phone_queue._said({"change": "dose", "date": DAY, "dose_amount": 1234567, "dose_unit": "units"}).startswith("Dose 1234567 units")


@pytest.mark.parametrize("have, typed, same", [
    ({"dose_amount": 500, "dose_unit": "mg", "frequency": {"per_day": 1}}, {"dose_amount": "500.0", "dose_unit": "mg", "frequency": "once a day"}, True),
    ({"dose_amount": 500, "dose_unit": "mg", "frequency": {"per_day": 1, "text": "Once a day"}}, {"dose_amount": "500", "dose_unit": "mg", "frequency": "once a day"}, True),
    ({"dose_amount": 500, "dose_unit": "MG", "frequency": {"per_day": 1}}, {"dose_amount": "500", "dose_unit": "mg", "frequency": "once a day"}, True),
    ({"dose_amount": 500, "dose_unit": "mg", "frequency": {"per_day": 5}}, {"dose_amount": "500", "dose_unit": "mg", "frequency": "not sure"}, False),
    ({"dose_amount": 500, "dose_unit": "mg", "frequency": {"per_day": 1, "text": "with food"}}, {"dose_amount": "500", "dose_unit": "mg", "frequency": "once a day"}, False),
])
def test_a_dose_is_already_on_the_list_when_its_fields_are_the_same(home, have, typed, same):
    _item(home, MET, "Metformin", dose=None)
    _log(home, regimen.CHANGED, item_id=MET, date="2026-01-06", precision="day", **have)
    line = _one(home)
    r = _post(_client(home), _url(line), step="check", seen=line.seen, do="change", item_id=MET, day="paper", **typed)
    assert (r.status_code, "your list already says" in r.text) == ((422, True) if same else (200, False))


def _rows(page: str) -> dict:
    return {_text(k): _text(v) for k, v in re.findall(r"<dt[^>]*>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>", page, re.S)}


def test_the_check_page_names_the_entry_the_list_has_and_all_that_will_be_saved(home):
    _item(home, MET, "Metformin")
    c, line = _client(home), _one(home)
    form = {"do": "now", "name": "Metformin", "item_kind": "supplement", "frequency": "once a day", "day": "today", "reason": "blood sugar"}
    page = _check(c, line, **form)
    rows = _rows(page)
    assert rows["Now"] == "Already on your list: Metformin, 500 mg, since 5 Jan 2026"
    assert "Not on your list" not in _text(page)
    assert rows["After"].endswith(f". Kind: {medications.KIND_LABELS['supplement']}. Why you take it: blood sugar")
    _post(c, _url(line), step="save", **_hidden(page, _url(line)))
    assert _events(home, regimen.ADDED)[-1]["item_kind"] == "supplement" and _events(home, regimen.STARTED)[-1]["reason"] == "blood sugar"


def test_an_entry_still_taken_until_a_later_stop_is_named_as_on_the_list(home):
    _item(home, MET, "Metformin")
    _put(home, regimen.STOPPED, "2026-01-02T09:00:00Z", item_id=MET, date=(date.today() + timedelta(days=30)).isoformat(), precision="day")
    page = _check(_client(home), _one(home), do="now", name="Metformin", item_kind="rx", frequency="not sure", day="today")
    assert _rows(page)["Now"].startswith("Already on your list: Metformin, 500 mg") and "This adds a second entry beside it." in _text(page)


def test_a_refresh_that_failed_is_said_beside_the_pages_own_message(home):
    _one(home)
    state = ServeState(ctx=home.ctx, port=PORT, mode="fixtures")
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    state.set_rebuild_notice("warn", "Not refreshed.")
    page = c.get(f"/review/pa/{PAPER}/medicines?msg=paper_verified").text
    assert "Not refreshed." in page and "Checked and saved." in page


def test_the_check_page_has_its_button_above_the_paper_and_the_form_has_the_paper_first(home):
    line, c = _one(home), _client(home)
    page = _check(c, line, do="now", name="Metformin", item_kind="rx", frequency="not sure", day="today")
    assert 0 < page.index('value="save"') < page.index('id="paper-line"') and page.count('id="paper-line"') == 1
    assert "Compare this with the paper itself." in page  # not "first": the button is above it
    form = c.get(f"{_url(line)}?do=now").text
    assert 0 < form.index('id="paper-line"') < form.index('value="check"') and form.count('id="paper-line"') == 1
    assert "Compare this with the paper itself first." in form


def test_with_no_like_entry_the_check_page_says_that_it_isnt_on_the_list(home):
    _item(home, LIS, "Lisinopril")
    assert _rows(_check(_client(home), _one(home), do="now", name="Metformin", item_kind="rx", frequency="not sure", day="today"))["Now"] == "Not on your list of what you take"


def test_the_name_the_person_typed_is_looked_for_on_the_list_too(home):
    _item(home, MET, "Metformin")
    line = _one(home, name_raw="Glucophage")
    page = _text(_check(_client(home), line, do="now", name="Metformin 500 mg", item_kind="rx", frequency="not sure", day="today"))
    assert "Your list already has Metformin, 500 mg. This adds a second entry beside it." in page and "Already on your list: Metformin, 500 mg" in page


@pytest.mark.parametrize("where", ["paper", "medications"])
def test_leaving_several_lines_cut_short_says_that_some_may_be_saved(home, monkeypatch, where):
    lines = [{"name_raw": "Metformin", "context": "med_list"}, {"name_raw": "Lisinopril", "context": "med_list"}]
    _write(home, PAPER, *(lines if where == "paper" else lines[:1]))
    if where == "medications":
        _write(home, OTHER, *lines[1:])
    c = _client(_build(home))
    page = _page(c) if where == "paper" else c.get("/medications?profile=pa").text
    (form,) = [f for f in re.findall(r"<form.*?</form>", page, re.S) if re.search("Leave my list as it is for (these 2 lines|all 2 papers)", f)]
    fields = {k: html.unescape(v) for k, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', form)}
    mend = _cut(monkeypatch, 2)  # a line's older question, then its answer
    r = _post(c, re.search(r'action="([^"]+)"', form).group(1), **fields)
    mend()
    said = "Not finished: the computer couldn't save this just now, so some of these lines may be saved already; answer the lines that still wait below."
    assert r.status_code == 422 and said in _text(r.text) and "event file" not in r.text and "Not saved" not in r.text
    (left,) = [x for p in _papers(home) for x in p.waiting]
    assert (f'id="line-{left.id}"' if where == "paper" else f"/review/pa/{left.doc_id}/medicines") in r.text  # it waits on that same page
    _press(c, left, "leave")
    keys = [ev["key"] for ev in _events(home, reconcile.ANSWERED)]
    assert [x.status for p in _papers(home) for x in p.lines] == ["answered", "answered"] and len(keys) == len(set(keys)) == 4  # nothing is written twice


class _Wander:
    """A person with several tabs open, the days passing, the paper corrected or removed, Medications used beside it and a disk that sometimes fails.
    After each press, what the button said is compared with what the list holds. The words of the button are the oracle; the digests aren't
    looked at."""

    NAMES, DOSES = ("Metformin", "Lisinopril"), ("250", "850", "1000")

    def __init__(self, fx, monkeypatch, seed):
        self.fx, self.rng, self.patch, self.c = fx, random.Random(seed), monkeypatch, _client(fx)
        self.tabs, self.trail, self.done = [], [], Counter()
        for path in (fx.data_root / "events" / "pa").rglob("*.jsonl"):
            path.unlink()
        _Clock.now = date.today() - timedelta(days=4)
        _item(fx, MET, "Metformin")
        if self.rng.random() < 0.5:
            _item(fx, LIS, "Lisinopril", dose=10)
        self.revision = 0
        self.correct(build=True)

    def correct(self, build=None):
        """Other words, another date, or a line less, the last one too."""
        self.revision += 1
        lines = [{"name_raw": n, "dose_raw": f"{self.rng.choice(self.DOSES)} mg", "context": "med_list"} for n in self.rng.sample(self.NAMES, self.rng.choice((0, 1, 1, 2, 2)))]
        self.day = (date.today() - timedelta(days=self.rng.randint(10, 12))).isoformat()
        _write(self.fx, PAPER, *lines, day=self.day, at=f"2026-06-{self.revision:02d}T00:00:00Z")
        path = self.fx.data_root / "verified" / "pa" / f"{PAPER}.json"
        path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"revision": self.revision}), encoding="utf-8")
        self.words = {f"{x['name_raw']}, {x['dose_raw']}" for x in lines}
        self.behind = True
        if build if build is not None else self.rng.random() < 0.6:
            self.update()

    def remove(self):
        """The whole paper is taken away; a later correction brings it back."""
        (self.fx.data_root / "verified" / "pa" / f"{PAPER}.json").unlink(missing_ok=True)
        self.words, self.behind = set(), True
        if self.rng.random() < 0.6:
            self.update()

    def update(self):
        _build(self.fx)
        self.behind = False

    def midnight(self):
        if _Clock.now < date.today():
            _Clock.now += timedelta(days=1)

    def medications(self):
        """Something logged on Medications meanwhile."""
        log = medications.load(self.fx.data_root, "pa")
        if not log.open:
            return
        item_id, today = self.rng.choice(sorted(log.open)), _Clock.now.isoformat()
        if today < (log.open[item_id]["start_date"] or ""):
            return
        if self.rng.random() < 0.3:
            _log(self.fx, regimen.STOPPED, item_id=item_id, date=today, precision="day")
        else:
            _log(self.fx, regimen.CHANGED, item_id=item_id, date=today, precision="day", dose_amount=self.rng.randint(1, 90), dose_unit="mg")

    def look(self):
        """Open the paper: a line's one-press buttons, or its form filled in and checked."""
        page = self.c.get(f"/review/pa/{PAPER}/medicines")
        if page.status_code != 200:
            assert not self.words or self.behind
            return
        self.truthful(page.text)
        step = _step(self.fx)
        line = self.rng.choice(step.paper.lines) if step.paper.lines else None
        if line is None or not line.again or self.behind:
            return
        do = self.rng.choice(("now", "change", "change", "stop", "listed", "leave"))
        groups = [e for _, es in step.pick(line, do) for e in es] if do != "leave" else []
        if do == "leave":
            self.tabs.append((_url(line), _one_press(self.c, line, do), "leave", page.text))
        elif do == "listed":
            if groups:
                e = self.rng.choice(groups)
                self.tabs.append((_url(line), _one_press(self.c, line, do, e["item_id"]), "listed", page.text))
        elif do == "now" or groups:
            form = {"do": do, "seen": line.seen, "day": self.rng.choice(("today", "paper"))}
            if do == "now":
                form |= {"name": line.name, "item_kind": "rx", "item_id": self.rng.choice([e["item_id"] for e in groups] + ["new"])}
            else:
                form["item_id"] = self.rng.choice(groups)["item_id"]
            if do != "stop":
                form |= {"dose_amount": self.rng.choice(self.DOSES), "dose_unit": "mg", "frequency": "not sure"}
            self.check(_url(line), form)

    def check(self, url, form):
        was = _events(self.fx)
        r = _post(self.c, url, step="check", **{k: v for k, v in form.items() if k != "shown"})
        assert _events(self.fx) == was
        if r.status_code == 200:
            self.tabs.append((url, _hidden(r.text, url), _button(r.text), r.text))

    def back(self):
        """The browser's Back to a form of any age, and another dose or day in it."""
        forms = [t for t in self.tabs if t[1]["do"] in ("now", "change", "stop")]
        if forms:
            url, fields, _says, _page = self.rng.choice(forms)
            r = _post(self.c, url, step="edit", **fields)
            assert r.status_code in (200, 303, 404, 409)
            fields = fields | {"day": self.rng.choice(("today", "paper"))}
            self.check(url, fields | ({"dose_amount": self.rng.choice(self.DOSES)} if "dose_amount" in fields else {}))

    def save(self, fail=None):
        if not self.tabs:
            return
        tab = self.rng.choice(self.tabs[-3:] if self.rng.random() < 0.7 else self.tabs)
        url, fields, says, page = tab
        was, log = _events(self.fx), medications.load(self.fx.data_root, "pa")
        mend = _cut(self.patch, fail) if fail is not None else None
        r = _post(self.c, url, step="save", **fields)
        if mend:
            mend()
        new = _events(self.fx)[len(was):]
        self.trail.append((says, r.status_code, [ev["kind"] for ev in new]))
        if r.status_code != 303:
            assert not new or fail is not None
            assert "Not finished: " in r.text if new else "Not saved: " in r.text or fail is not None and "Not finished: " in r.text
            if new and any(ev["kind"] in regimen.EVENT_KINDS for ev in new):
                assert "part of it may be on your list already" in r.text and _button(r.text) == says
            self.done["refused" if not new else "cut"] += 1
            if new == [] and fields["do"] in ("now", "change", "stop") and 'value="save"' in r.text:  # it shows what it would do now
                self.tabs.append((url, _hidden(r.text, url), _button(r.text), r.text))
            return
        landed = _landed(self.c, r)
        if GONE in landed:
            assert not new
            self.done["gone"] += 1
            return
        assert paper_medicines.MESSAGES[paper_medicines._SAVED[fields["do"]]][1] in landed  # it says that it saved
        self.done[("saved " if new else "again ") + fields["do"]] += 1
        self.holds(url, fields, says, page, new, log)

    def holds(self, url, fields, says, page, new, before):
        """It said "Saved": the list holds what the button said, and nothing else is different."""
        log = medications.load(self.fx.data_root, "pa")
        own = [ev for ev in new if ev["kind"] in regimen.EVENT_KINDS]
        if fields["do"] in ("listed", "leave"):
            assert not own
        else:
            # with nothing of its own it was sent again, or only its answer was missing: the line names the entry
            (item_id,) = {ev["item_id"] for ev in own} or {_step(self.fx).line(url.rsplit("/", 1)[1]).item_id}
            name, piece = log.items[item_id]["name_entered"], [p for p in log.periods if p["item_id"] == item_id][-1]
            on = paper_medicines.plain_day(piece["stop_date"] if fields["do"] == "stop" else piece["start_date"])
            dose = medications._dose_text(piece)
            if fields["do"] == "change":
                old = medications._dose_text([p for p in log.periods if p["item_id"] == item_id][-2])
                assert says == f"Change {name} {f'from {old} ' if old != paper_medicines._NO_DOSE else ''}to {dose} from {on}"
            elif fields["do"] == "stop":
                assert says == f"Take {name}, {dose} off my list, stopped {on}" and item_id not in log.open
            else:
                assert says in (f"Add to my list: {name}, {dose}, since {on}", f"Put back on my list: {name}, {dose}, since {on}")
                twins = [i for i, p in before.open.items() if i != item_id and before.items[i]["name_entered"].casefold() == name.casefold()]
                assert not twins or "Your list already has" in page
            was, now = ([(p["item_id"], p["start_date"], p["stop_date"], p["dose_amount"]) for p in x.periods if p["item_id"] != item_id]
                        for x in (before, log))
            assert was == now
        if any(ev["kind"] == reconcile.ANSWERED for ev in new):
            assert not self.behind and any(w in _text(page) for w in self.words)  # answered from the words the paper has now

    def truthful(self, page):
        """What was changed from this paper is on its page as long as it is the newest thing on the entry."""
        told = re.search(r'<section id="what-changed">.*?</section>', page, re.S)
        said, log = _text(told.group(0)) if told else "", medications.load(self.fx.data_root, "pa")
        for item_id in log.items:
            last = [ev for ev in _events(self.fx, *regimen.EVENT_KINDS) if ev.get("item_id") == item_id][-1]
            if last.get("reconciles") and last["kind"] in (regimen.CHANGED, regimen.STARTED):
                piece = [p for p in log.periods if p["item_id"] == item_id][-1]
                assert log.items[item_id]["name_entered"] in said and medications._dose_text(piece) in said and "Your list stays as it was" not in page

    def go(self, steps=14):
        acts = (self.look, self.look, self.look, self.back, self.save, self.save, self.save, self.midnight, self.medications, self.correct, self.update, self.remove,
                lambda: self.save(fail=self.rng.randint(0, 2)))
        for _ in range(steps):
            (self.correct if not self.words and self.rng.random() < 0.4 else self.rng.choice(acts))()
        return self.done


def test_any_order_of_presses_saves_what_was_confirmed_or_nothing(home, monkeypatch, clock):
    """`WANDER_SEEDS=0-400` runs more of them."""
    from diagnoser.serve import page_base

    monkeypatch.setattr(page_base, "_auto_rebuild", lambda *a: None)  # the answers are read from the event files; `update` makes the database
    first, last = map(int, os.environ.get("WANDER_SEEDS", "0-12").split("-"))
    done = Counter()
    for seed in range(first, last):
        w = _Wander(home, monkeypatch, seed)
        try:
            done += w.go()
        except AssertionError as exc:
            raise AssertionError(f"seed {seed}: {w.trail}") from exc
    if "WANDER_SEEDS" in os.environ:  # one seed run again needn't meet every kind of press
        print(dict(done))
    else:
        assert done["saved change"] and done["refused"] and done["cut"] and done["gone"], done


def _offers_nothing_taken(fx, c) -> list[bool]:
    pages = [c.get(u).text for u in ("/medications?profile=pa", "/?profile=pa")]
    return ["Confirm: nothing is being taken" in p for p in pages] + [medications.nothing_taken_refused(fx.data_root, "pa", fx.ctx.cache_db) == ""]


@pytest.mark.parametrize("later", [False, True])
def test_nothing_taken_isnt_offered_while_another_papers_line_waits(home, later):
    """One answer closes the question about a name; the other paper's line still waits, there already or read later."""
    for kind in ("verified/pa", "events"):
        for p in (home.data_root / kind).rglob("*.json*"):
            p.unlink()
    once = {"name_raw": "Examplol", "dose_raw": "5 mg", "sig_raw": "once a day", "context": "med_list"}
    twice = once | {"sig_raw": "twice a day"}
    first, second = (PAPER, OTHER) if later else (OTHER, PAPER)
    _write(home, first, once if later else twice, day="2026-01-01" if later else "2026-02-01")
    if not later:
        _write(home, second, once, day="2026-01-01")
    _build(home)
    c = _client(home)
    (line,) = _step(home, first).paper.waiting
    _press(c, line, "leave")
    if later:
        assert _offers_nothing_taken(home, c) == [True] * 3
        _write(home, second, twice, day="2026-06-01", at="2026-12-01T00:00:00Z")
        _build(home)
    assert _offers_nothing_taken(home, c) == [False] * 3
    _post(c, "/medications/pa", action="confirm")
    assert not _events(home, "regimen_list_confirmed")
    (line,) = _step(home, second).paper.waiting
    _press(c, line, "leave")
    assert _offers_nothing_taken(home, c) == [True] * 3


# ---- taken back on Medications ("That was a mistake"), and a paper that turns out to be somebody else's ------------


def _take_back(c, fx, item_id):
    (*_, last) = medications.load(fx.data_root, "pa").entries[item_id]
    r = c.post("/medications/pa", data={"action": "take_back", "item_id": item_id, "entry_id": last["id"], "newest": last["id"]}, headers={"Origin": ORIGIN})
    assert r.status_code == 303 and "msg=med_entry_undone" in r.headers["location"], r.text


@pytest.mark.parametrize("answer", [
    {"do": "change", "item_id": MET, "dose_amount": "1000", "dose_unit": "mg", "frequency": "twice a day", "day": "paper"},
    {"do": "stop", "item_id": MET, "day": "paper"},
    {"do": "now", "item_id": "new", "name": "Metformin XR", "item_kind": "rx", "dose_amount": "1000", "dose_unit": "mg", "frequency": "twice a day", "day": "paper"},
])
def test_a_line_waits_again_once_its_change_is_taken_back(home, answer):
    _item(home, MET, "Metformin")
    if answer["do"] == "now":  # the question whether it is new is asked only beside one taken before
        _put(home, regimen.STOPPED, "2026-01-01T10:00:00Z", item_id=MET, date="2026-02-01", precision="day")
    was, line, c = _list(home), _same_words(home), _client(home)
    old = _fields(c, line, **answer)
    _answer(c, line, **answer)
    assert _status(home) == ["answered"] and _status(home, OTHER) == ["carried"] and _list(home) != was
    item_id = _events(home, reconcile.ANSWERED)[-1]["item_id"]
    _take_back(c, home, item_id)
    assert _list(home) == was and _status(home) == ["waiting"] and _status(home, OTHER) == ["waiting"]
    page = _text(_page(c))
    assert "As read from the paper: " not in page and "cut short" not in page and "answered and saved" not in page  # nothing is listed as changed
    assert _save(c, line, old).status_code == 409 and _list(home) == was  # the page from before says nothing new
    (line,) = _step(home).paper.waiting
    _answer(c, line, **(answer | ({"item_id": item_id} if answer["do"] == "now" else {})))  # and the same can be said again
    assert _status(home) == ["answered"] and _list(home) != was


def test_a_save_cut_short_and_taken_back_leaves_the_line_open_to_any_answer(home, monkeypatch):
    _item(home, MET, "Metformin")
    line, c = _one(home), _client(home)
    fields = _fields(c, line, **_dose("1000"))
    mend = _cut(monkeypatch, 1)
    assert _save(c, line, fields).status_code == 422
    mend()
    _take_back(c, home, MET)
    assert "cut short" not in _text(_page(c)) and _list(home) == {"Metformin": "500 mg"}
    _answer(c, _step(home).paper.waiting[0], **_dose("850"))
    assert _list(home) == {"Metformin": "850 mg twice a day"}


def test_a_paper_taken_out_takes_its_lines_along_and_brings_them_back_as_they_were(home):
    from diagnoser import not_mine, review_files

    row = {"page": 1, "name_raw": "Metformin", "dose_raw": "1000 mg", "sig_raw": "twice a day", "context": "med_list"}
    _item(home, MET, "Metformin")
    _mark(home, "name_not_on_page", {"name_raw": "Dropped"}, row, index=1)
    _write(home, PAPER, row, {"name_raw": "Lisinopril", "dose_raw": "10 mg", "context": "med_list"})
    kept = review_files.staging_path(home.data_root, "pa", PAPER)
    kept.write_text(json.dumps(json.loads(kept.read_text(encoding="utf-8")) | {"unread_medicines": [{"page": 1, "about": "medicine"}]}), encoding="utf-8")
    c = _client(_build(home))
    _press(c, _step(home).paper.lines[0], "listed", MET)
    before = _step(home).paper
    assert [x.status for x in before.lines] == ["answered", "waiting"] and before.lines[0].marks

    not_mine.take_out(home.data_root, "pa", PAPER, "desktop", to="pb")
    _build(home)
    assert _step(home) is None and medications.page_model(home.data_root, "pa", cache_db=home.ctx.cache_db)["from_papers"] == 0
    # Whoever it is filed under checks it anew: what was doubted about the words is still said, and no line is said to be hidden there.
    theirs = json.loads(review_files.staging_path(home.data_root, "pb", PAPER).read_text(encoding="utf-8"))
    assert list(paper_medicines.marks(home.data_root, "pb", PAPER)) == [before.lines[0].id] and "unread_medicines" not in theirs

    not_mine.put_back(home.data_root, "pa", PAPER, "desktop")
    _build(home)
    assert _step(home).paper == before


# ---- small things on Medications (follow-ups, 26 Dec 2026) ----------------------------------------


def test_a_failed_leave_for_several_papers_doesnt_say_that_something_typed_is_kept(home, monkeypatch):
    for doc_id, day in ((PAPER, "2026-02-28"), (OTHER, "2025-02-28")):
        _write(home, doc_id, {"name_raw": "Metformin", "dose_raw": "850 mg", "context": "med_list"}, day=day)
    c = _client(_build(home))
    lines = re.search(r'name="lines" value="([^"]+)"', c.get("/medications").text).group(1)
    real, calls = events.append, []

    def failing(root, profile, machine, ev):
        calls.append(ev)
        if len(calls) == 2:
            raise OSError("the disk is full")
        return real(root, profile, machine, ev)

    monkeypatch.setattr(events, "append", failing)
    r = _post(c, "/medications/pa", action="papers_leave", lines=lines)
    assert r.status_code == 422 and "some of these lines may be saved already" in _text(r.text)
    assert "What you typed is still here" not in r.text and "What you typed is still there" not in r.text


def test_an_empty_list_names_a_paper_medicine_that_is_stopped_as_such(home):
    _item(home, MET, "Metformin")
    _put(home, regimen.STOPPED, "2026-01-02T10:00:00Z", item_id=MET, date="2026-01-20", precision="day")
    _write(home, PAPER, {"name_raw": "Metformin", "dose_raw": "850 mg", "context": "med_list"}, {"name_raw": "Lisinopril", "context": "med_list"})
    c = _client(_build(home))
    said = "your papers name 1 medicine that is not on this list yet, and 1 medicine that is on this list only as planned or stopped"
    assert medications.page_model(home.data_root, "pa", cache_db=home.ctx.cache_db)["unlisted"] == said
    assert said in _text(c.get("/medications").text) and said in _text(c.get("/?profile=pa").text)
    assert medications.unlisted_said(2) == "your papers name 2 medicines that are not on this list yet"
    assert medications.unlisted_said(1, 1) == "your papers name 1 medicine that is on this list only as planned or stopped"


def test_a_medicine_whose_start_was_taken_back_isnt_offered_as_one_taken_before(home):
    _item(home, MET, "Metformin")
    c = _client(home)
    _take_back(c, home, MET)
    line = _one(home)
    form = _text(c.get(f"{_url(line)}?do=now").text)
    assert "Is it one you took before?" not in form and "One you took before" not in form
    assert "Is it one already on your list?" in form and "Yes: Metformin" in form
    _item(home, MET2, "Metformin ER", start="2025-01-05")
    _put(home, regimen.STOPPED, "2026-01-02T10:00:00Z", item_id=MET2, date="2025-06-01", precision="day")
    form = _text(c.get(f"{_url(line)}?do=now").text)
    assert "Is it one already on your list?" in form and "Taken before" in form and "Never taken: its start was taken back" in form


def _later(c, line, doc_id=PAPER):
    page = c.get(f"/review/pa/{doc_id}/medicines").text
    form = next(f for f in re.findall(r"<form.*?</form>", page, re.S) if f'action="{_url(line)}"' in f and 'name="do" value="later"' in f)
    fields = {k: html.unescape(v) for k, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', form)}
    r = _post(c, _url(line), **fields)
    assert r.status_code == 303 and r.headers["location"].endswith("msg=paper_later"), r.text
    return fields


def test_a_line_not_started_yet_waits_under_its_own_heading_and_isnt_left_with_the_others(home):
    for doc_id, day in ((PAPER, "2026-02-28"), (OTHER, "2025-02-28")):
        _write(home, doc_id, {"name_raw": "Examplecillin", "dose_raw": "5 mg", "context": "med_list"},
               {"name_raw": "Metformin", "dose_raw": "850 mg", "context": "med_list"}, day=day)
    c, was = _client(_build(home)), _list(home)
    later = next(x for x in _step(home).paper.waiting if x.name == "Examplecillin")
    fields = _later(c, later)
    assert _post(c, _url(later), **fields).headers["location"].endswith("msg=paper_later")  # the same press twice
    (ev,) = [ev for ev in _events(home, reconcile.ANSWERED) if ev.get("choice") == "later"]
    assert ev["action"] in reconcile.ACTIONS and ev["key"] == later.key  # nothing for an older version's question
    assert [ev for ev in _events(home, reconcile.ANSWERED) if ev.get(paper_medicines.KEY)] == []
    step = _step(home)
    assert [(x.name, x.waiting, x.later) for x in step.paper.lines] == [("Examplecillin", True, True), ("Metformin", True, False)]
    page = _text(c.get(f"/review/pa/{PAPER}/medicines").text)
    assert "Not started yet" in page and page.count("I haven’t started it yet") == 1  # offered on the other line only
    assert "Leave my list as it is for these" not in page  # one line is left to answer
    lines = re.search(r'name="lines" value="([^"]+)"', c.get("/medications").text).group(1).split()
    assert f"{PAPER}:{later.id}" not in lines and len(lines) == 3
    r = _post(c, "/medications/pa", action="papers_leave", lines=" ".join([*lines, f"{PAPER}:{later.id}"]))
    assert r.status_code == 303
    assert [(x.name, x.status, x.later) for x in _step(home).paper.lines] == [("Examplecillin", "waiting", True), ("Metformin", "answered", False)]
    assert _list(home) == was
    _press(c, _step(home).paper.waiting[0], "leave")  # its own answer settles it
    assert _step(home).paper.waiting == []


def test_an_older_version_reads_a_line_not_started_yet_as_waiting(home):
    _write(home, PAPER, {"name_raw": "Examplecillin", "dose_raw": "5 mg", "context": "med_list"})
    c = _client(_build(home))
    (line,) = _step(home).paper.waiting
    _later(c, line)
    # an older version knows no `later` choice, so it skips the answer: the line is waiting there, as it is here
    old = dict(paper_medicines.CHOICES)
    del old["later"]
    real = paper_medicines.CHOICES
    try:
        paper_medicines.CHOICES = old
        (x,) = _step(home).paper.lines
        assert x.waiting and not x.later
    finally:
        paper_medicines.CHOICES = real


def test_a_line_not_started_yet_doesnt_hold_back_an_empty_list(home):
    """A paper prescribes something to start later and nothing is taken yet: once the line is answered "I haven't started it
    yet", the empty list can be confirmed, and the line is no longer counted as one to answer."""
    for kind in ("verified/pa", "events"):
        for p in (home.data_root / kind).rglob("*.json*"):
            p.unlink()
    _write(home, PAPER, {"name_raw": "Examplecillin", "dose_raw": "5 mg", "context": "med_list"})
    _build(home)
    c = _client(home)
    assert _offers_nothing_taken(home, c) == [False] * 3
    (line,) = _step(home).paper.waiting
    _later(c, line)
    assert _offers_nothing_taken(home, c) == [True] * 3
    meds = _text(c.get("/medications?profile=pa").text)
    assert "Papers with a medicine not started yet (1)" in meds and "line to answer" not in meds
    with sqlite3.connect(home.ctx.cache_db) as conn:
        assert paper_medicines.waiting_count(conn, home.data_root, "pa") == 0
    _post(c, "/medications/pa", action="confirm")
    assert _events(home, "regimen_list_confirmed")
    (x,) = _step(home).paper.lines
    assert x.waiting and x.later  # still waits for its own answer
