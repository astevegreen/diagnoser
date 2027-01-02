"""Finding an entry by a name: two entries of one name, a corrected name, and a phone Form that still shows the old one.
Every medicine here is made up or generic."""

from __future__ import annotations

import json
import re
import sqlite3
import types
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from test_medicine_entries import FAM, MET, _client, _item, _log, _put, _rename, _text
from test_phone import _drop

from diagnoser import dsld, events, issues, labels, phone, phone_queue, rebuild, reconcile, regimen, rxnorm, share_check, signals, trends

ZINC = "it-00000000000000a3"
ASKED = {"stop": {}, "dose": {"dose_amount": "20", "dose_unit": "mg"}, "start": {"dose_amount": "20", "dose_unit": "mg"}}


@pytest.fixture
def page(fx) -> TestClient:
    return _client(fx)


def _answer(fx, change, name, rid="r-900", day=None, sent="2026-11-20"):
    _drop(fx, rid, section="med_change", answers={"change": change, "item": name} | ASKED[change] | ({"date": day} if day else {}),
          ts=f"{sent}T14:30:00Z")
    return phone.run_import(fx.data_root, "desktop")


def _list(fx, *names, rid="r-901", day="2026-11-20"):
    _drop(fx, rid, section="confirm_list", answers={"confirmed_items": list(names)}, ts=f"{day}T14:30:00Z")
    return phone.run_import(fx.data_root, "desktop")


def _from_phone(fx):
    """(kind, item) of each medication entry the phone's answers became."""
    return [(ev["kind"], ev["item_id"]) for _p, ev in events.read(fx.data_root, tuple(phone.CHANGES.values())) if ev.get("via") == "phone"]


def _confirmed(fx):
    return [ev["items"] for _p, ev in events.read(fx.data_root, (regimen.CONFIRMED,))]


def _waiting(fx):
    """The names the page offers a pick for."""
    return [r["name"] for r in phone_queue.queue(fx.data_root, "pa")]


def _own_rows(fx):
    """(what it says, its names, the entries it fits) of each answer the person settles by hand."""
    return [(r["said"], r["names"], r["entries"]) for r in phone_queue.page_model(fx.data_root, "pa")["answers"]]


def _correct(fx, item, name, ts="2026-06-01T09:00:00Z"):
    """A correction made before the answers of November were sent (`_rename` makes one now, after them)."""
    _put(fx, regimen.RENAMED, ts, item_id=item, name=name, ingredients=[name])


def _post(page, **form):
    return page.post("/phone/pa", data=form, headers={"Origin": str(page.base_url)})


@pytest.mark.parametrize("change", list(ASKED))
def test_an_answer_about_a_name_two_entries_have_waits_for_the_person(fx, change):
    for item in (MET, FAM):
        _item(fx, item, "Lisinopril", start=None if change == "start" else "2026-01-05")
    assert _answer(fx, change, "lisinopril").queued == 1
    assert _from_phone(fx) == [] and _waiting(fx) == [] and len(_own_rows(fx)) == 1


@pytest.mark.parametrize("change", list(ASKED))
@pytest.mark.parametrize("corrected,kept", [(FAM, MET), (MET, FAM)])
def test_an_answer_goes_to_the_entry_that_has_the_name_now(fx, change, corrected, kept):
    for item in (MET, FAM):
        _item(fx, item, "Lisinopril", start=None if change == "start" else "2026-01-05")
    _correct(fx, corrected, "Losartan")
    assert _answer(fx, change, "Lisinopril").queued == 0
    assert _answer(fx, change, "Losartan", rid="r-902").queued == 0
    assert _from_phone(fx) == [(phone.CHANGES[change], kept), (phone.CHANGES[change], corrected)]


@pytest.mark.parametrize("change", list(ASKED))
def test_a_form_that_still_shows_the_old_name_finds_the_one_entry_that_had_it(fx, page, change):
    _item(fx, MET, "Lisinopril", start=None if change == "start" else "2026-01-05")
    _rename(page, MET, "Losartan")
    assert _answer(fx, change, "Lisinopril").queued == 0
    assert _from_phone(fx) == [(phone.CHANGES[change], MET)]


def test_an_old_name_that_two_entries_had_waits_for_the_person(fx):
    _item(fx, MET, "Lisinopril")
    _item(fx, FAM, "Lisinopril")
    _correct(fx, MET, "Losartan")
    _correct(fx, FAM, "Valsartan")
    assert _answer(fx, "stop", "Lisinopril").queued == 1
    assert _from_phone(fx) == [] and _waiting(fx) == ["Lisinopril"]


def test_a_name_corrected_and_put_back_is_the_entrys_name_again(fx, page):
    _item(fx, MET, "Lisinopril")
    _rename(page, MET, "Losartan")
    _rename(page, MET, "Lisinopril")
    _item(fx, FAM, "Valsartan")
    _rename(page, FAM, "Losartan")
    items = phone._Items(fx.data_root)
    assert [items.resolve("pa", n) for n in ("Lisinopril", "Losartan", "Valsartan")] == [MET, FAM, FAM]


def test_a_correction_the_log_passes_over_names_nothing(fx):
    _put(fx, regimen.RENAMED, "2025-12-01T09:00:00Z", item_id=MET, name="Losartan", ingredients=["Losartan"])  # before its item
    _item(fx, MET, "Lisinopril")
    items = phone._Items(fx.data_root)
    assert (items.resolve("pa", "Losartan"), items.resolve("pa", "Lisinopril")) == (None, MET)


def test_a_list_with_a_name_two_entries_have_is_never_recorded_as_one(fx, page):
    _item(fx, MET, "Magnesium")
    _item(fx, FAM, "Magnesium")
    assert _list(fx, "Magnesium", "Magnesium").queued == 1
    r = _post(page, action="map", key="magnesium", item_id=MET)
    assert r.status_code == 422
    assert _confirmed(fx) == [] and phone.load_aliases(fx.data_root) == {}
    r = _post(page, action="add", key="magnesium", name="Zinc", item_kind="vitamin")
    assert r.status_code == 422 and len(_log(fx).items) == 2  # nothing is added for it either
    assert _post(page, action="dismiss", key="magnesium").headers["location"].endswith("msg=unchanged") and len(_own_rows(fx)) == 1


def test_a_list_from_an_old_form_ticks_one_name_twice_and_waits(fx, page):
    _item(fx, MET, "Magnesium")
    _item(fx, FAM, "Magnesium")
    _correct(fx, FAM, "Magnesium glycinate")
    assert _list(fx, "Magnesium", "Magnesium").queued == 1  # the Form showed both by the old name
    assert _post(page, action="map", key="magnesium", item_id=MET).status_code == 422
    assert _confirmed(fx) == []
    assert _list(fx, "Magnesium", "Magnesium glycinate", rid="r-903").queued == 0
    assert _confirmed(fx) == [[MET, FAM]]


def test_a_list_whose_old_and_new_name_mean_one_entry_waits(fx, page):
    _item(fx, MET, "Lisinopril")
    _rename(page, MET, "Losartan")
    assert _list(fx, "Lisinopril", "Losartan").queued == 1 and _confirmed(fx) == []


def test_each_answer_about_a_shared_name_has_its_own_row_and_its_own_done(fx, page):
    _item(fx, MET, "Lisinopril", dose=10)
    _item(fx, FAM, "Lisinopril", dose=50, stop="2026-02-01")
    _item(fx, ZINC, "Zinc")
    _drop(fx, "r-a1", section="med_change", answers={"change": "stop", "item": "Lisinopril", "date": "2026-01-20", "reason": "a dry cough", "side_effect": True})
    _drop(fx, "r-a2", section="med_change", ts="2026-11-21T14:30:00Z", answers={"change": "dose", "item": "Lisinopril", "date": "2026-01-21",
                                                                             "dose_amount": "400", "dose_unit": "mg", "frequency": "Once a day"})
    _drop(fx, "r-a3", section="med_change", ts="2026-11-22T14:30:00Z", answers={"change": "start", "item": "Lisinopril"})
    _drop(fx, "r-a4", section="confirm_list", ts="2026-01-22T14:30:00Z", answers={"confirmed_items": ["Lisinopril", "Zinc"]})
    assert phone.run_import(fx.data_root, "desktop").queued == 4
    both = ["Lisinopril (10 mg, since 5 Jan 2026)", "Lisinopril (50 mg, since 5 Jan 2026, stopped 1 Feb 2026)"]
    assert sorted(_own_rows(fx)) == sorted([
        ("Stop, 20 Jan 2026", ["Lisinopril"], both), ("Dose 400 mg, once a day, 21 Jan 2026", ["Lisinopril"], both),
        ("Start, 22 Nov 2026", ["Lisinopril"], both), ("The list of what you take, 22 Jan 2026", ["Lisinopril", "Zinc"], both)])
    shown = page.get("/phone?profile=pa").text
    section = shown.split('<section id="answers">')[1].split("</section>")[0]
    text = _text(section)
    for words in (*both, "Stop, 20 Jan 2026", "Reason: a dry cough", "It was a side effect", "Ticked: Lisinopril, Zinc", "Answers to settle yourself: 4"):
        assert words in text
    assert "<select" not in section and section.count('href="/medications?profile=pa"') == 5 and section.count("Done, remove this</button>") == 4
    assert _waiting(fx) == [] and "No name from the phone is waiting" in text + _text(shown)
    (stop,) = [r["id"] for r in phone_queue.page_model(fx.data_root, "pa")["answers"] if r["said"].startswith("Stop")]
    r = _post(page, action="done", entry=stop)
    assert r.headers["location"].endswith("msg=phone_done") and "changed nothing on your medication list" in page.get(r.headers["location"]).text
    assert len(_own_rows(fx)) == 3 and "Stop, 20 Jan 2026" not in str(_own_rows(fx))
    assert [ev["entries"] for _p, ev in events.read(fx.data_root, (phone_queue.DISMISSED,))] == [[stop]]
    assert _post(page, action="done", entry=stop).headers["location"].endswith("msg=unchanged")
    assert _from_phone(fx) == [] and _confirmed(fx) == [] and phone.load_aliases(fx.data_root) == {}


def test_the_page_speaks_plainly(fx, page):
    """In its introduction and wherever it shows medicines, with something in every section."""
    _item(fx, MET, "Lisinopril", freq={"text": "Once a day", "per_day": 1})
    _item(fx, FAM, "Lisinopril")
    _item(fx, ZINC, "Zinc")
    phone.save_alias(fx.data_root, "pa", "Lisinopril", ZINC)
    phone.save_alias(fx.data_root, "pa", "Zn", ZINC)
    _answer(fx, "stop", "Lisinopril")
    _answer(fx, "stop", "Zindle", rid="r-z1")
    shown = page.get("/phone?profile=pa").text
    assert "Lisinopril (500 mg once a day, since 5 Jan 2026)" in _text(shown)  # the frequency once
    parts = [shown.split("<h1")[1].split("<section")[0], *(shown.split(f'<section id="{s}">')[1].split("</section>")[0] for s in ("answers", "waiting", "aliases"))]
    from diagnoser.serve import messages

    parts += [messages.MESSAGES[k][1] for k in ("phone_mapped", "phone_mapped_once", "phone_added", "phone_done", "phone_dismissed",
                                           "phone_alias_changed", "phone_alias_removed")]
    for part in parts:
        assert not re.search(r"\b(alias(es)?|log|logged|imports?|imported)\b", _text(part), re.I), _text(part)


def test_correcting_one_name_never_turns_the_other_entrys_answers_around(fx, page):
    """Two "Lisinopril", an answer waits, one is corrected to "Losartan": there is no pick that could save a wrong name."""
    _item(fx, MET, "Lisinopril", dose=10)
    _item(fx, FAM, "Lisinopril", dose=50)
    _answer(fx, "dose", "Lisinopril")
    assert _rename(page, FAM, "Losartan").status_code == 303
    assert _own_rows(fx) == [("Dose 20 mg, 20 Nov 2026", ["Lisinopril"],
                              ["Lisinopril (10 mg, since 5 Jan 2026)", "Losartan (50 mg, since 5 Jan 2026), Lisinopril before its name was corrected"])]
    assert _post(page, action="map", key="lisinopril", item_id=FAM).status_code == 422
    assert _post(page, action="add", key="lisinopril", name="Candesartan", item_kind="rx").status_code == 422
    assert phone.load_aliases(fx.data_root) == {} and len(_log(fx).items) == 2 and len(_own_rows(fx)) == 1
    assert phone._Items(fx.data_root).resolve("pa", "Lisinopril", "stop", "2099-01-01", "2099-01-01T09:00:00Z") == MET  # a later answer: after the correction stamped now


@pytest.mark.parametrize("change", ["stop", "dose"])
def test_an_answer_sent_while_two_had_the_name_waits_after_a_correction(fx, page, change):
    _item(fx, MET, "Lisinopril")
    _item(fx, FAM, "Lisinopril")
    _rename(page, FAM, "Losartan")  # before the import, after the phone sent it
    assert _answer(fx, change, "Lisinopril").queued == 1 and _from_phone(fx) == [] and len(_own_rows(fx)) == 1


CORRECTED = "2026-11-20T12:00:00Z"
SENT = {-10: "11:50", 0: "12:00", 30: "12:30", 119: "13:59", 121: "14:01"}  # minutes after the correction


def _send_at(fx, change, name, clock, rid="r-900"):
    answers = {"confirmed_items": [name]} if change == "list" else {"change": change, "item": name} | ASKED[change]
    _drop(fx, rid, section="confirm_list" if change == "list" else "med_change", answers=answers, ts=f"2026-11-20T{clock}:00Z")
    return phone.run_import(fx.data_root, "desktop").queued


@pytest.mark.parametrize("minutes", SENT)
@pytest.mark.parametrize("change", ["stop", "dose", "list"])
def test_an_answer_sent_soon_after_a_correction_waits(fx, page, change, minutes):
    """The phone Form may still have shown one name for both."""
    _item(fx, MET, "Lisinopril")
    _item(fx, FAM, "Lisinopril")
    _correct(fx, FAM, "Losartan", CORRECTED)
    waits = minutes < 120
    assert _send_at(fx, change, "Lisinopril", SENT[minutes]) == waits
    assert _waiting(fx) == [] and len(_own_rows(fx)) == waits and page.get("/phone?profile=pa").text.count("Done, remove this</button>") == waits
    if change == "list":
        assert _confirmed(fx) == ([] if waits else [[MET]])
    else:
        assert [item for _kind, item in _from_phone(fx)] == ([] if waits else [MET])


@pytest.mark.parametrize("minutes", SENT)
@pytest.mark.parametrize("name", ["Lisinopril", "Losartan"])
@pytest.mark.parametrize("change", ["stop", "dose", "list"])
def test_correcting_the_only_entry_of_a_name_holds_nothing(fx, change, name, minutes):
    _item(fx, MET, "Lisinopril")
    _item(fx, ZINC, "Zinc")
    _correct(fx, MET, "Losartan", CORRECTED)
    assert _send_at(fx, change, name, SENT[minutes]) == 0 and _own_rows(fx) == [] and _waiting(fx) == []
    assert _confirmed(fx) == [[MET]] if change == "list" else [item for _kind, item in _from_phone(fx)] == [MET]


def test_a_time_no_clock_shows_stops_nothing(fx):
    _item(fx, MET, "Lisinopril")
    items = phone._Items(fx.data_root)
    assert [items.sharing("pa", "Lisinopril", sent) for sent in (None, "2026-13-40T99:00:00Z")] == [[MET], [MET]]


def test_an_answer_settled_by_hand_never_gets_a_pick_afterwards(fx, page):
    _item(fx, MET, "Lisinopril")
    _item(fx, FAM, "Lisinopril")
    _answer(fx, "stop", "Lisinopril")
    r = page.post("/medications/pa", data={"action": "stop", "item_id": FAM, "date": "2026-11-20"}, headers={"Origin": str(page.base_url)})
    assert r.status_code == 303  # now one of them alone was on the list that day
    assert _waiting(fx) == [] and len(_own_rows(fx)) == 1


def test_a_correction_doesnt_hold_a_list_sent_after_it(fx):
    _item(fx, MET, "Magnesium")
    _item(fx, FAM, "Magnesium")
    _correct(fx, FAM, "Magnesium glycinate")
    assert _list(fx, "Magnesium").queued == 0 and _confirmed(fx) == [[MET]]  # the other was left unticked


def test_an_entry_stopped_on_an_unknown_day_before_the_answer_counts_as_stopped(fx):
    _item(fx, MET, "Magnesium")
    _put(fx, regimen.STOPPED, "2026-03-01T09:00:00Z", item_id=MET, date=None, precision="unknown")
    _item(fx, FAM, "Magnesium", start="2026-03-10")
    items = phone._Items(fx.data_root)
    assert items.resolve("pa", "Magnesium", "stop", "2026-02-20", "2026-02-20T09:00:00Z") == MET  # sent before the stop was saved
    assert _list(fx, "Magnesium").queued == 0 and _confirmed(fx) == [[FAM]]
    assert _answer(fx, "stop", "Magnesium").queued == 0 and _from_phone(fx) == [(regimen.STOPPED, FAM)]


def test_an_answer_both_computers_imported_is_one_row_and_one_done(fx, page):
    _item(fx, MET, "Magnesium")
    _item(fx, FAM, "Magnesium")
    _answer(fx, "stop", "Magnesium")
    ((_p, ev),) = events.read(fx.data_root, (phone_queue.UNMATCHED,))
    events.append(fx.data_root, "pa", "laptop", ev | {"id": "ev-00000000000000f1"})
    ((row,),) = (phone_queue.page_model(fx.data_root, "pa")["answers"],)
    assert _post(page, action="done", entry=row["id"]).status_code == 303 and _own_rows(fx) == [] and _waiting(fx) == []


def test_the_page_counts_the_answers_wherever_it_counts_what_waits(fx, page):
    from diagnoser.serve import upkeep

    _item(fx, MET, "Magnesium")
    _item(fx, FAM, "Magnesium")
    _answer(fx, "stop", "Magnesium")
    found = page.post("/search", data={"q": "zindle", "profile": "pa"}, headers={"Origin": str(page.base_url)})
    assert "1 phone entry waits for you" in _text(found.text)
    status = upkeep._phone(None, fx.cfg)
    assert status.level == upkeep.WAITING and "1 for" in status.text


def test_one_entry_per_name_never_waits(fx):
    """Two entries of their own names, one of them corrected and one with a name from the phone."""
    _item(fx, MET, "Lisinopril")
    _item(fx, FAM, "Magnesiun")
    _correct(fx, FAM, "Magnesium")
    phone.save_alias(fx.data_root, "pa", "Mag", FAM)
    for n, name in enumerate(("Lisinopril", "magnesium", "Mag", "Magnesiun")):
        assert _answer(fx, "dose", name, rid=f"r-b{n}", day=f"2026-11-{10 + n}", sent=f"2026-11-{10 + n}").queued == 0
        assert _list(fx, *dict.fromkeys(["Lisinopril", name if n else "Magnesium"]), rid=f"r-c{n}").queued == 0
    assert _own_rows(fx) == [] and _waiting(fx) == [] and len(_from_phone(fx)) == 4 and _confirmed(fx) == [[MET, FAM]] * 4


@pytest.mark.parametrize("change", [*ASKED, "list"])
def test_no_answer_disappears(fx, page, change):
    """Whatever the names were and became, an answer is on the medication list or on the page."""
    for n, (first, second, later) in enumerate((("A", "A", None), ("A", "A", "B"), ("A", "B", "A2"), ("A", "B", None))):
        one, two = f"it-00000000000001{n}1", f"it-00000000000001{n}2"
        for item, name in ((one, first), (two, second)):
            _item(fx, item, f"{name}{n}zin", start=None if change == "start" else "2026-01-05")
        if later:
            _rename(page, two, f"{later}{n}zin")
        for name in ("A", "B", "C"):
            rid = f"r-{n}{name}"
            if change == "list":
                _list(fx, f"{name}{n}zin", rid=rid)
            else:
                _answer(fx, change, f"{name}{n}zin", rid=rid)
            saved = [ev for _p, ev in events.read(fx.data_root, (*phone.CHANGES.values(), regimen.CONFIRMED)) if ev.get("response_id") == rid]
            waits = f"{name}{n}zin" in _waiting(fx) or any(f"{name}{n}zin" in names for _said, names, _fits in _own_rows(fx))
            assert (len(saved) == 1) != waits, (n, name)


def _stopped_and_current(fx):
    """The ordinary case: stopped on 1 March, and added again on 10 March as an entry of its own."""
    _item(fx, MET, "Magnesium")
    _put(fx, regimen.STOPPED, "2026-03-01T09:00:00Z", item_id=MET, date="2026-03-01", precision="day")
    _put(fx, regimen.ADDED, "2026-03-10T09:00:00Z", item_id=FAM, name="Magnesium", item_kind="rx", ingredients=["Magnesium"])
    _put(fx, regimen.STARTED, "2026-03-10T09:00:01Z", item_id=FAM, date="2026-03-10", precision="day", dose_amount=500, dose_unit="mg")


@pytest.mark.parametrize("alias", [None, MET, FAM])  # an alias of one of them changes nothing
@pytest.mark.parametrize("change,day,item", [
    ("stop", "2026-11-20", FAM), ("dose", "2026-11-20", FAM), ("dose", "2026-02-28", MET), ("dose", "2026-03-11", FAM),
])
def test_an_answer_goes_to_the_one_on_the_list_on_its_date(fx, change, day, item, alias):
    """The answer of 28 February was still in the inbox when the stop and the new entry were logged."""
    _stopped_and_current(fx)
    if alias:
        phone.save_alias(fx.data_root, "pa", "Magnesium", alias)
    assert _answer(fx, change, "Magnesium", day=day, sent=day).queued == 0
    assert _from_phone(fx) == [(phone.CHANGES[change], item)]


@pytest.mark.parametrize("day", ["2026-03-01", "2026-03-05"])  # the stop is the first day it wasn't taken
@pytest.mark.parametrize("change", ["stop", "dose"])
def test_an_answer_dated_when_none_was_on_the_list_waits(fx, change, day):
    _stopped_and_current(fx)
    assert _answer(fx, change, "Magnesium", day=day).queued == 1 and _from_phone(fx) == []


def test_a_start_waits_when_a_stopped_entry_has_the_name_too(fx):
    _stopped_and_current(fx)
    assert _answer(fx, "start", "Magnesium").queued == 1 and _from_phone(fx) == []


def test_a_start_of_the_only_entry_of_a_name_restarts_it(fx):
    _item(fx, MET, "Magnesium", stop="2026-03-01")
    assert _answer(fx, "start", "Magnesium").queued == 0 and _from_phone(fx) == [(regimen.STARTED, MET)]


@pytest.mark.parametrize("day,item", [("2026-02-01", MET), ("2026-11-20", FAM)])
def test_a_list_means_the_one_on_it_on_its_date(fx, day, item):
    _stopped_and_current(fx)
    assert _list(fx, "Magnesium", day=day).queued == 0 and _confirmed(fx) == [[item]]


def test_a_stop_date_known_to_the_month_fits_both(fx):
    _item(fx, MET, "Magnesium")
    _put(fx, regimen.STOPPED, "2026-01-02T09:00:00Z", item_id=MET, date="2026-03", precision="month")
    _item(fx, FAM, "Magnesium", start="2026-03-10")
    assert _list(fx, "Magnesium", day="2026-03-20").queued == 1 and _confirmed(fx) == []


@pytest.mark.parametrize("day,item", [("2026-11-20", MET), ("2026-12-05", None)])
def test_a_planned_entry_counts_on_its_planned_days(fx, day, item):
    _item(fx, MET, "Magnesium")
    _item(fx, FAM, "Magnesium", start="2026-12-01")
    _put(fx, regimen.PLANNED, "2026-01-02T09:00:00Z", item_id=FAM, ranges=[{"from": "2026-12-01", "to": "2026-12-10"}])
    assert phone._Items(fx.data_root).resolve("pa", "Magnesium", "stop", day) == item


def test_a_list_waits_when_one_of_the_name_was_never_started(fx):
    _item(fx, MET, "Magnesium")
    _item(fx, FAM, "Magnesium", start=None)  # the Form shows it as well
    assert _list(fx, "Magnesium").queued == 1 and _confirmed(fx) == []


def test_one_tick_for_two_waits_even_after_one_name_was_corrected(fx, page):
    """The Form showed the name once for both; the correction came before the import."""
    _item(fx, MET, "Magnesium")
    _item(fx, FAM, "Magnesium")
    _rename(page, FAM, "Zinc")
    assert _list(fx, "Magnesium").queued == 1 and _confirmed(fx) == []
    assert _post(page, action="map", key="magnesium", item_id=MET).status_code == 422 and len(_own_rows(fx)) == 1


def test_the_form_gets_each_choice_once(fx):
    """Google refuses a question that holds a choice twice."""
    for item, name in ((MET, "Magnesium"), (FAM, " magnesium "), (ZINC, "Zinc"), ("it-00000000000000a4", "Other (type it)")):
        _put(fx, regimen.ADDED, "2026-01-01T09:00:00Z", item_id=item, name=name, item_kind="rx", ingredients=[name])
    for n, title in enumerate(("Sore zindle", "sore  Zindle", "Other (type it)")):
        _put(fx, issues.REPORTED, "2026-01-01T09:00:00Z", issue_id=f"is-00000000000000b{n}", issue=title)
    data = json.loads(phone.write_choices(fx.data_root).read_text(encoding="utf-8"))
    assert [phone.fold(i["name"]) for i in data["items"]["pa"]] == ["magnesium", "zinc"]
    assert [phone.fold(t) for t in data["issues"]["pa"]] == ["sore zindle"]
    lists = [data["body_systems"], data["checkin"]["signs"]["choices"], *data["checkin"]["choices"].values(),
             *(v for p in data["checkin"]["profiles"].values() for v in p.values())]
    for v in lists:
        assert len({phone.fold(x) for x in v}) == len(v)


def test_a_saved_alias_doesnt_settle_a_name_two_entries_have(fx, page):
    _item(fx, MET, "Lisinopril")
    _item(fx, FAM, "Lisinopril")
    phone.save_alias(fx.data_root, "pa", "Lisinopril", ZINC)
    _item(fx, ZINC, "Zinc")
    assert _answer(fx, "stop", "Lisinopril").queued == 1 and _from_phone(fx) == []
    assert "not used: a medicine on your list has this name itself" in page.get("/phone?profile=pa").text


def test_a_waiting_name_that_entries_only_had_before_may_be_added(fx, page):
    _item(fx, MET, "Lisinopril")
    _item(fx, FAM, "Lisinopril")
    _correct(fx, MET, "Losartan")
    _correct(fx, FAM, "Valsartan")
    _answer(fx, "start", "Lisinopril")
    assert _post(page, action="add", key="lisinopril", name="Lisinopril", item_kind="rx").status_code == 303
    log = _log(fx)
    (new,) = set(log.items) - {MET, FAM}
    assert _from_phone(fx) == [(regimen.STARTED, new)] and log.items[new]["name_entered"] == "Lisinopril"


def test_a_reminder_waits_for_a_start_of_a_shared_name(fx):
    """A start that waits still has its reminder day, though an entry of that name is being taken."""
    from diagnoser import reminders

    _item(fx, MET, "Lisinopril")
    _item(fx, FAM, "Lisinopril", start=None)
    _answer(fx, "start", "Lisinopril")
    assert reminders._queued(fx.data_root, _log(fx), "pa") == {"2026-12-04"}


# What else reads an entry's names, after a correction.


def _corrected(fx, page, was, now, kind="rx"):
    _put(fx, regimen.ADDED, "2026-01-01T09:00:00Z", item_id=MET, name=was, item_kind=kind, ingredients=[was])
    _put(fx, regimen.STARTED, "2026-01-01T09:00:01Z", item_id=MET, date="2026-01-05", precision="day", dose_amount=20, dose_unit="mg")
    assert _rename(page, MET, now).status_code == 303


def test_the_lookups_ask_for_the_corrected_name_too(fx, page):
    _corrected(fx, page, "Zincolat", "Zincolate", kind="supplement")
    for lookup in (dsld, labels):
        assert lookup.pending_names(fx.data_root) == ["Zincolat", "Zincolate"]
    assert rxnorm.pending_names(fx.data_root, "pa") == ["Zincolat", "Zincolate"]


def test_the_corrected_names_code_wins_over_the_earlier_ones(fx, page):
    _corrected(fx, page, "Lisinopril", "Losartan")

    def code():
        with closing(sqlite3.connect(":memory:")) as conn:
            rebuild.build(conn, fx.data_root)
            return json.loads(conn.execute("SELECT rxcui_ingredients FROM regimen_items").fetchone()[0])[0]["rxcui"]

    rxnorm.store(fx.data_root, "Lisinopril", [{"rxcui": "111", "name": "lisinopril"}])
    assert code() == "111"  # until the corrected name has been looked up
    rxnorm.store(fx.data_root, "Losartan", [{"rxcui": "222", "name": "losartan"}])
    assert code() == "222"


def test_signals_and_the_trend_strip_know_both_names(fx, page, monkeypatch):
    table = tuple(signals.Signal(signal_id=f"s-{n}", ingredients=(n,), rxcuis=(), effect="made up", source="made up", loincs=("4548-4",))
                  for n in ("zindlefloxin", "examplestatin", "otherol"))
    _corrected(fx, page, "Zindlefloxin", "Examplestatin")
    (item,) = _log(fx).items.values()
    rows = [{"item_id": MET, "ingredients": item["rxcui_ingredients"]}]
    assert [h["signal_id"] for h in signals.hits(rows, table)] == ["s-zindlefloxin", "s-examplestatin"]
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    with closing(trends.open_cache(fx.ctx.cache_db)) as conn:
        (p,) = trends.med_periods(conn, "pa", "2026-01-01", "2026-03-01")
    assert p["name_entered"] == "Examplestatin" and trends._ingredients(p) == {"zindlefloxin", "examplestatin"}


def test_the_share_check_looks_for_both_names(fx, page):
    _corrected(fx, page, "Fenwidol", "Quandrine")
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    found = str(share_check._health(fx.ctx, types.SimpleNamespace(not_checked=[]))).casefold()
    assert "fenwidol" in found and "quandrine" in found


def test_the_comparison_with_the_papers_uses_the_corrected_name(fx, page):
    _corrected(fx, page, "Lisinopril", "Losartan")
    _item(fx, FAM, "Lisinopril")
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        rebuild.build(conn, fx.data_root)
        items = reconcile._Profile(conn, "pa", {})
    assert [items.match(n, None) for n in ("Losartan 20 mg", "Lisinopril 20 mg")] == [MET, FAM]
