"""A paper's medicine lines beside the person's list (paper_medicines.py): the app shows them, the person says what each one is."""

import html
import json
import re
import sqlite3
from datetime import date, timedelta

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import events, medications, paper_medicines, rebuild, reconcile, regimen
from diagnoser.fixtures import OWNER
from diagnoser.serve.app import ServeState, create_app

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
    assert c.get(f"/review/pa/{PAPER}/medicines").headers["location"] == "/medications"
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
    assert "You left out how often you take it" in page and "also read as saying “with breakfast and dinner”" in page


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
    data = {"do": do, "seen": line.seen}
    if do == "listed":
        page = c.get(f"{_url(line)}?do=listed").text
        assert "It is Metformin, 500 mg" in page
        data |= {"item_id": MET, "shown": re.search(r'name="shown" value="(\w+)"', page).group(1)}
    assert _post(c, _url(line), **data).status_code == 303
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
    assert r.status_code == 422 and "after today" in r.text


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
    assert r.status_code == 422 and "your list has changed since this page was shown" in r.text
    fields = _hidden(_check(c, line, do="stop", item_id=MET, day="today"), _url(line))
    _post(c, _url(line), do="leave", seen="")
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
    assert r.status_code == 422 and "couldn&#39;t be written" in r.text
    monkeypatch.setattr(events, "append", real)
    line = _step(home).paper.lines[0]
    form = {"do": "now", "name": "Metformin", "item_kind": "rx", "frequency": "once a day", "day": "today"}
    if n == 1:  # its name was saved and its start wasn't, so it stands on the list as not taken, and is offered
        (_, (e,)), = _step(home).pick(line, "now")
        form["item_id"] = e["item_id"]
    _answer(c, line, **form)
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
    _post(c, _url(line), do="leave")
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
        assert crop in c.get(f"{_url(line)}?do={do}").text
    checked = _check(c, line, do="change", item_id=MET, dose_amount="1000", dose_unit="mg", frequency="not sure", day="today")
    assert checked.index(crop) < checked.index("Compare the two first.") < checked.index('value="save"')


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


def test_a_marked_line_the_same_as_the_list_isnt_folded_away(home):
    _item(home, MET, "Metformin", often="twice a day")
    row = {"page": 1, "name_raw": "Metformin", "dose_raw": "500 mg", "sig_raw": "twice a day", "context": "med_list"}
    _write(home, PAPER, row)
    _mark(home, "name_not_on_page", row)
    page = _client(_build(home)).get(f"/review/pa/{PAPER}/medicines").text
    assert '<details class="more-fields" id="same-lines" open>' in page and '<details class="sub" open>' in page


def test_one_letter_that_changes_five_medicines(home):
    """Two stopped, one halved, one more often, one for when the pharmacy has it: each answer is kept, and the page says what changed."""
    ids = [f"it-00000000000000b{n}" for n in range(1, 5)]
    for item_id, name in zip(ids, ("Aaa", "Bbb", "Ccc", "Ddd")):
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
    assert "Go back and leave this line for later" in c.get(f"{_url(five)}?do=now").text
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
    _post(c, _url(line), do="leave")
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
    _post(c, _url(dose), do="leave")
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
    from diagnoser import review

    monkeypatch.setattr(review, "verify", lambda *a, **k: {"revision": 1})
    monkeypatch.setattr(review, "check_page", lambda *a, **k: None)
    line, c = _one(home), _client(home)
    r = _post(c, f"/review/pa/{PAPER}", action="verify")
    assert r.headers["location"] == f"/review/pa/{PAPER}/medicines?msg=paper_verified"
    page = c.get(r.headers["location"]).text
    assert "Do this later" in page
    _post(c, _url(line), do="leave")
    assert _post(c, f"/review/pa/{PAPER}", action="verify").headers["location"] == "/review?msg=verified"
