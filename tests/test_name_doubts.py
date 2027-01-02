"""Asking about a medicine name that may be wrong, at entry and on the list (owner, 26 Dec 2026). Every person, medicine and
paper here is made up."""

from __future__ import annotations

import html
import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from diagnoser import events, medications, name_doubts, paper_medicines, regimen, rxnorm
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8787
ORIGIN = f"http://127.0.0.1:{PORT}"


@pytest.fixture
def page(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _send(page, **form):
    return page.post("/medications/pa", data=form, headers={"Origin": ORIGIN})


def _add(page, name, kind="rx"):
    return _send(page, action="add", item_kind=kind, name=name, taking_now="yes")


def _items(fx):
    return {k: v for k, v in medications.load(fx.data_root, "pa").items.items() if v["profile"] == "pa"}


def _id(fx, name):
    return next(k for k, v in _items(fx).items() if v["name_entered"] == name)


def _shown(page):
    text = page.get("/medications?profile=pa").text
    box = text.split('id="name-check"')[1].split("</section>")[0] if 'id="name-check"' in text else ""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", box)).split())


def test_a_name_close_to_a_usual_one_is_asked_about_at_entry_and_on_the_list(fx, page):
    r = _add(page, "Ciproflxacin 250 mg")
    assert r.status_code == 303 and r.headers["location"].endswith("msg=med_added_name")
    box = _shown(page)
    assert "Is this name right?" in box and "Ciproflxacin 250 mg : ciproflxacin is close to ciprofloxacin, a usual medicine's name." in box
    assert "Same medicine: change the name to Ciprofloxacin 250 mg" in box and "The name is right" in box
    assert _items(fx)[_id(fx, "Ciproflxacin 250 mg")]["name_entered"] == "Ciproflxacin 250 mg"  # asked, never changed by itself


@pytest.mark.parametrize("name", ["Ciprofloxacin", "Atorvastatin 20 mg", "Zindlemet"])
def test_a_usual_or_unknown_name_with_nothing_stored_is_not_asked_about(fx, page, name):
    assert _add(page, name).headers["location"].endswith("msg=med_added")
    assert _shown(page) == ""


def test_the_name_is_right_is_said_once_for_that_name(fx, page):
    _add(page, "Aspirn")
    item = _id(fx, "Aspirn")
    assert _send(page, action="name_right", item_id=item, name="Aspirn").headers["location"].endswith("msg=med_name_kept")
    assert _shown(page) == ""
    (ev,) = [ev for _p, ev in events.read(fx.data_root, (name_doubts.KEPT,), "pa")]
    assert (ev["item_id"], ev["name"]) == (item, "Aspirn")
    assert _add(page, "aspirn").headers["location"].endswith("msg=med_added")  # the same name on another entry: not asked again
    _send(page, action="rename", item_id=item, name="Atorvastatn", which="same")
    assert "Atorvastatn" in _shown(page)  # a new name is


def test_the_name_is_right_is_refused_once_the_name_changed(fx, page):
    _add(page, "Aspirn")
    item = _id(fx, "Aspirn")
    _send(page, action="rename", item_id=item, name="Aspirin", which="same")
    r = _send(page, action="name_right", item_id=item, name="Aspirn")
    assert r.status_code == 422 and "its name was changed since the page was shown" in r.text
    assert not events.read(fx.data_root, (name_doubts.KEPT,), "pa")


def test_same_medicine_corrects_the_name_and_keeps_the_earlier_one(fx, page):
    _add(page, "Aspirn")
    item = _id(fx, "Aspirn")
    assert _send(page, action="rename", item_id=item, name="Aspirin", which="same").headers["location"].endswith("msg=med_renamed")
    got = _items(fx)[item]
    assert (got["name_entered"], got["former_names"]) == ("Aspirin", ["Aspirn"])
    assert _shown(page) == ""


def test_the_wrong_medicine_leads_into_the_check_before_anything_is_saved(fx, page):
    _add(page, "Ciproflxacin")
    item = _id(fx, "Ciproflxacin")
    form = page.get("/medications?profile=pa").text.split('id="name-check"')[1].split("</section>")[0]
    assert 'name="which" value="wrong"' in form and "The wrong medicine was entered: see what changes with Ciprofloxacin" in html.unescape(form)
    r = _send(page, action="rename", item_id=item, name="Ciprofloxacin", which="wrong")
    assert r.status_code == 200 and "Nothing is saved yet" in r.text
    assert _items(fx)[item]["name_entered"] == "Ciproflxacin"


def test_a_name_the_stored_lookup_found_nothing_for_is_asked_about_unless_a_supplement(fx, page):
    rxnorm.store(fx.data_root, "Zindlemet", [])
    rxnorm.store(fx.data_root, "Zindle root", [])
    _add(page, "Zindlemet")
    _add(page, "Zindle root", kind="supplement")
    box = _shown(page)
    assert "Zindlemet : The name lookup found nothing for it." in box and "Same medicine" not in box
    assert "Zindle root" not in box


def test_a_name_its_paper_has_in_other_words_is_asked_about(fx):
    item = {"item_id": "it-00000000000000c1", "profile": "pa", "name_entered": "Zindlemet", "former_names": [], "kind": "rx"}
    line = SimpleNamespace(item_id=item["item_id"], waiting=False, status="answered", name="Quorbafen 20 mg")
    same = SimpleNamespace(item_id=item["item_id"], waiting=False, status="answered", name="Zindlemet tablets")
    got = name_doubts.doubts(fx.data_root, "pa", {item["item_id"]: item}, [SimpleNamespace(day="2026-01-02", lines=[line])])
    assert got[item["item_id"]]["why"] == ["Its paper of 2026-01-02 says Quorbafen 20 mg."] and got[item["item_id"]]["suggest"] == "Quorbafen"
    assert name_doubts.doubts(fx.data_root, "pa", {item["item_id"]: item}, [SimpleNamespace(day=None, lines=[same])]) == {}


def test_nothing_is_looked_up_to_ask(fx, page, monkeypatch):
    def no(*_a, **_k):
        raise AssertionError("no lookup is made to ask about a name")

    monkeypatch.setattr(rxnorm, "RxNavClient", no)
    monkeypatch.setattr("httpx.Client.send", no)
    _add(page, "Ciproflxacin")
    assert "ciproflxacin is close to" in _shown(page)


def test_an_older_version_reads_nothing_new(fx, page):
    _add(page, "Aspirn")
    _send(page, action="name_right", item_id=_id(fx, "Aspirn"), name="Aspirn")
    assert name_doubts.KEPT not in regimen.EVENT_KINDS  # the medication log's replay never reads it
    assert medications.load(fx.data_root, "pa").skipped == 0


@pytest.mark.parametrize("word", ["oxcarbazepine", "digitoxin", "gliclazide", "desvenlafaxine", "desloratadine", "estriol", "dydrogesterone",
                                  "prednisolon", "levothyroxin", "ciprofloxacin", "metformin", "zindlemet", "inulin", "mesalazine"])
def test_a_right_name_near_another_medicines_is_not_taken_for_it(word):
    assert name_doubts.close_to(word) is None


@pytest.mark.parametrize("word,usual", [("ciproflxacin", "ciprofloxacin"), ("aspirn", "aspirin"), ("asprin", "aspirin"), ("atorvsatatin", "atorvastatin"),
                                        ("warfrain", "warfarin"), ("ibuprofeen", "ibuprofen")])
def test_one_typing_slip_from_a_usual_name_is(word, usual):
    assert name_doubts.close_to(word) == usual


def test_the_page_asks_about_a_name_its_paper_has_otherwise_and_not_about_lines_still_waiting(fx, page, monkeypatch):
    _add(page, "Zindlemet")
    item = _id(fx, "Zindlemet")
    lines = [SimpleNamespace(item_id=item, waiting=False, status="answered", name="Quorbafen 20 mg"),
             SimpleNamespace(item_id=item, waiting=True, status="waiting", name="Blorvane")]
    paper = SimpleNamespace(day="2026-01-02", lines=lines, to_answer=[], waiting=[], doc_id="d-1")
    monkeypatch.setattr(paper_medicines, "papers", lambda *_a, **_k: [paper])
    box = _shown(page)
    assert "Zindlemet : Its paper of 2 Jan 2026 says Quorbafen 20 mg." in box and "Blorvane" not in box


@pytest.mark.parametrize("printed,name", [("Quorbafen 20 mg", "Quorbafen"), ("Quorbafen 20mg tablets once daily", "Quorbafen"), ("Quorbafen tablets 10 mg", "Quorbafen"),
                                          ("Quorbafen Plus 5/1.25", "Quorbafen Plus"), ("Quorbafen, 1 at night", "Quorbafen"), ("Quorbafen (zindlemet) 40 mg", "Quorbafen"),
                                          ("Quorbafen XL 50 mg", "Quorbafen XL"), ("Vitamin D3 1000 IU", "Vitamin D3"), ("Quorbafen inhaler 2 puffs", "Quorbafen"),
                                          ("20 mg Quorbafen", None), (".5 mg Quorbafen", None), ("tablets", None)])
def test_a_papers_name_is_offered_without_its_strength_or_form(printed, name):
    assert name_doubts._bare(printed) == name


def test_the_page_offers_a_papers_name_with_no_dose_and_no_name_when_none_can_be_told(fx, page, monkeypatch):
    _add(page, "Zindlemet")
    item = _id(fx, "Zindlemet")
    line = SimpleNamespace(item_id=item, waiting=False, status="answered", name="Quorbafen 20 mg")
    paper = SimpleNamespace(day="2026-01-02", lines=[line], to_answer=[], waiting=[], doc_id="d-1")
    monkeypatch.setattr(paper_medicines, "papers", lambda *_a, **_k: [paper])
    box = _shown(page)
    assert "change the name to Quorbafen" in box and "change the name to Quorbafen 20" not in box and "see what changes with Quorbafen" in box
    line.name = "20 mg Quorbafen"
    box = _shown(page)
    assert "Its paper of 2 Jan 2026 says 20 mg Quorbafen." in box and "Same medicine" not in box and "wrong medicine" not in box
    assert "The name is right" in box and "Correct the name on its entry" in box
