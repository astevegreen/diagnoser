"""All of one paper's lines on a medicine weighed together, and an answer taken back (reconcile.py, medications.undo).
Every medicine list and paper here is made up."""

from __future__ import annotations

import html
import json
import re

import pytest
from conftest import confirm_settings
from test_medicine_questions import (  # noqa: F401
    DAY, FAM, KINDS, MET, _client, _form, _hits, _log, _put, _rename, _rule, _send, _text, paper)

from diagnoser import dosetext, events, issues, medications, medquestions, reconcile, regimen
from diagnoser.phone import save_alias

THIRD = "it-00000000000000a3"
TODAY = "2026-12-25"


def _item(fx, item_id, name, start="2026-01-05", dose=500, unit="mg", stop=None):
    n = int(item_id[-2:], 16) % 60
    precision = {None: "unknown", 4: "year", 7: "month", 10: "day"}[len(start) if start else None]
    _put(fx, regimen.ADDED, f"2026-01-01T09:{n:02d}:00Z", item_id=item_id, name=name, item_kind="otc", ingredients=[name])
    _put(fx, regimen.STARTED, f"2026-01-01T09:{n:02d}:01Z", item_id=item_id, date=start, precision=precision, dose_amount=dose, dose_unit=unit if dose else None)
    if stop:
        _put(fx, regimen.STOPPED, f"2026-01-01T09:{n:02d}:02Z", item_id=item_id, date=stop, precision="day")


def _doc(fx, *lines, doc_id="a000000000000001", day=DAY, name="Metformin"):
    """A checked paper, as Verify leaves it: (context, dose) lines, or (context, dose, name)."""
    folder = fx.data_root / "verified" / "pa"
    folder.mkdir(parents=True, exist_ok=True)
    rows = [{"page": 1, "context": x[0], "name_raw": x[2] if len(x) > 2 else name} | ({"dose_raw": x[1]} if x[1] else {}) for x in lines]
    (folder / f"{doc_id}.json").write_text(json.dumps({
        "doc_id": doc_id, "source_kind": "digital", "doc_type": "visit_note", "doc_date": day, "pages": 1, "med_mentions": rows}), encoding="utf-8")


@pytest.fixture
def desk(fx, run):
    """`desk.ask()` rebuilds and gives the questions open now; `desk.say(q, action, **typed)` answers one as its form would."""
    class Desk:
        pass

    d = Desk()
    d.fx = fx
    confirm_settings(fx)

    def ask(doc_id=None):
        assert run(fx.ctx, "rebuild")[0] == 0
        rows = [r for r in reconcile.open_rows(fx.ctx.cache_db, fx.data_root, "pa") if r["kind"] != "rx_without_record"]
        qs = medquestions.build(rows, _log(fx), TODAY)
        return [q for q in qs if doc_id in (None, q["doc_id"])]

    def say(q, action, machine="desktop", **typed):
        pre = {k: v for k, v in q["pre"].items() if k != "often_unsaid"}
        form = pre | {"action": action, "asked": q["kind"], "key": q["key"], "row_key": q["row_key"] or "", "item_kind": "otc"} | typed
        if q["kind"] == "past":
            form |= {"taking_now": "past", "stop_date": pre["date"], "date": ""}
        medications.act(fx.data_root, "pa", form, machine, cache_db=fx.ctx.cache_db)
        return medications.answer_given(fx.data_root, "pa", form)

    d.ask, d.say = ask, say
    return d


def _open(fx):
    return sorted(p["dose_amount"] or 0 for p in _log(fx).open.values())


# ---- every list against every paper ---------------------------------------------------------------------------------

STATES = {
    "none": [],
    "500": [(MET, "Metformin", {})],
    "1000": [(MET, "Metformin", {"dose": 1000})],
    "500 and 1000": [(MET, "Metformin 500 mg", {}), (FAM, "Metformin 1000 mg", {"dose": 1000})],
    "stopped": [(MET, "Metformin", {"stop": "2026-02-01"})],
    "unknown start": [(MET, "Metformin", {"start": None})],
    "a year": [(MET, "Metformin", {"start": "2026"})],
}
PAPERS = {
    "lists 500": [("med_list", "500 mg")],
    "lists 1000": [("med_list", "1000 mg")],
    "lists 750": [("med_list", "750 mg")],
    "prescribes 1000": [("prescribed", "1000 mg")],
    "stopped": [("stopped", None)],
    "500 stopped": [("stopped", "500 mg")],
    "500 stopped, 1000 listed": [("stopped", "500 mg"), ("med_list", "1000 mg")],
    "500 listed, 1000 prescribed": [("med_list", "500 mg"), ("prescribed", "1000 mg")],
    "500 listed and stopped": [("med_list", "500 mg"), ("stopped", "500 mg")],
}
ONE = {  # what a list that has 500 mg is asked: (the question, the open doses after a yes)
    "lists 500": None, "lists 1000": ("change", [1000]), "lists 750": ("change", [750]), "prescribes 1000": ("change", [1000]),
    "stopped": ("stop", []), "500 stopped": ("stop", []), "500 stopped, 1000 listed": ("change", [1000]),
    "500 listed, 1000 prescribed": ("change", [1000]), "500 listed and stopped": ("stop", []),
}
WANTED = {  # "pick" where the paper doesn't say which entry: the person chooses, here the first one
    "none": {"lists 500": ("new", [500]), "lists 1000": ("new", [1000]), "lists 750": ("new", [750]), "prescribes 1000": ("new", [1000]),
             "stopped": ("past", []), "500 stopped": ("past", []), "500 stopped, 1000 listed": ("new", [1000]),
             "500 listed, 1000 prescribed": ("new", [1000]), "500 listed and stopped": ("past", [])},
    "500": ONE, "unknown start": ONE, "a year": ONE,
    "1000": {"lists 500": ("change", [500]), "lists 1000": None, "lists 750": ("change", [750]), "prescribes 1000": None,
             "stopped": ("stop", []), "500 stopped": ("stop pick", []), "500 stopped, 1000 listed": None,
             "500 listed, 1000 prescribed": None, "500 listed and stopped": ("stop pick", [])},
    "500 and 1000": {"lists 500": None, "lists 1000": None, "lists 750": ("change pick", [750, 1000]), "prescribes 1000": None,
                     "stopped": ("stop pick", [1000]), "500 stopped": ("stop", [1000]), "500 stopped, 1000 listed": ("stop", [1000]),
                     "500 listed, 1000 prescribed": None, "500 listed and stopped": ("stop", [1000])},
    "stopped": {"lists 500": ("again", [500]), "lists 1000": ("again", [1000]), "lists 750": ("again", [750]), "prescribes 1000": ("again", [1000]),
                "stopped": None, "500 stopped": None, "500 stopped, 1000 listed": ("again", [1000]),
                "500 listed, 1000 prescribed": ("again", [1000]), "500 listed and stopped": None},
}


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("said", PAPERS)
def test_what_is_asked_what_a_yes_writes_and_that_the_paper_then_asks_nothing(desk, state, said):
    fx = desk.fx
    for item_id, name, more in STATES[state]:
        _item(fx, item_id, name, **more)
    _doc(fx, *PAPERS[said])
    wanted, before = WANTED[state][said], events.read(fx.data_root, KINDS)
    asked = desk.ask()
    if wanted is None:
        assert asked == []
        return
    (q,) = asked  # one paper, one question
    assert q["kind"] + (" pick" if q["picks"] else "") == wanted[0]
    assert "500 mg" in q["text"] or "500 mg" not in said and not said.startswith("500")  # the dose the paper stops is said
    answer = desk.say(q, "reconcile_add" if q["kind"] in ("new", "past") else "reconcile_update", **({"item_id": MET} if q["picks"] else {}))
    assert _open(fx) == wanted[1]
    assert desk.ask() == []  # nor the opposite, nor anything else
    medications.undo(fx.data_root, "pa", answer, "desktop")
    assert events.read(fx.data_root, KINDS) == before
    assert desk.ask() == asked  # open again, the same question
    answer = desk.say(q, "reconcile_dismiss")
    assert events.read(fx.data_root, regimen.EVENT_KINDS) == [e for e in before if e[1]["kind"] in regimen.EVENT_KINDS] and desk.ask() == []
    medications.undo(fx.data_root, "pa", answer, "desktop")
    assert desk.ask() == asked


# ---- the blockers of the review, each on its own --------------------------------------------------------------------


@pytest.mark.parametrize("start", [None, "2026", "2026-02"])
def test_a_stop_is_asked_when_the_start_isnt_known_to_the_day(paper, start):
    _item(paper.fx, MET, "Metformin", start=start)
    at = paper({"name": "Metformin", "context": "stopped"}).verify()
    page = paper.client.get(at).text
    assert "Have you stopped it?" in _text(page)
    assert _send(paper, at, _form(page, "reconcile_update")).status_code == 303
    assert [p["stop_date"] for p in _log(paper.fx).periods] == [DAY]


@pytest.mark.parametrize("dose,stopped", [("50 mcg", MET), ("75 mcg", FAM)])
def test_of_two_strengths_the_one_the_paper_names_is_the_one_stopped(paper, dose, stopped):
    _item(paper.fx, MET, "Levothyroxine", dose=50, unit="mcg")
    _item(paper.fx, FAM, "Levothyroxine sodium", dose=75, unit="mcg")
    at = paper({"name": "Levothyroxine", "dose": dose, "context": "stopped"}).verify()
    page = paper.client.get(at).text
    assert f"says Levothyroxine {dose} was stopped" in _text(page) and f"({dose})" in _text(page)
    assert _send(paper, at, _form(page, "reconcile_update")).status_code == 303
    assert set(_log(paper.fx).open) == {MET, FAM} - {stopped}


@pytest.mark.parametrize("dose", [None, "100 mcg"])
def test_a_stop_that_fits_neither_strength_is_the_persons_to_place(paper, dose):
    _item(paper.fx, MET, "Levothyroxine", dose=50, unit="mcg")
    _item(paper.fx, FAM, "Levothyroxine sodium", dose=75, unit="mcg")
    at = paper({"name": "Levothyroxine", "dose": dose, "context": "stopped"}).verify()
    page = paper.client.get(at).text
    assert "Your list has Levothyroxine (50 mcg) and Levothyroxine sodium (75 mcg). Have you stopped one of them?" in _text(page)
    form = _form(page, "reconcile_update")
    assert form["item_id"] == ""  # none is picked for the person
    before = events.read(paper.fx.data_root, KINDS)
    for wrong in ("", THIRD):
        r = _send(paper, at, form, item_id=wrong)
        assert r.status_code == 422 and "pick which one on your list" in r.text
    assert events.read(paper.fx.data_root, KINDS) == before
    assert _send(paper, at, form, item_id=FAM).status_code == 303
    assert set(_log(paper.fx).open) == {MET}


def test_an_old_strength_stopped_beside_the_one_on_the_list_asks_nothing(paper):
    _item(paper.fx, MET, "Metformin", dose=1000)
    assert "/medicines" not in paper({"name": "Metformin", "dose": "500 mg", "context": "stopped"}, {"name": "Metformin", "dose": "1000 mg"}).verify()


def test_a_yes_isnt_followed_by_the_opposite_from_the_same_paper(paper):
    _item(paper.fx, MET, "Metformin")
    at = paper({"name": "Metformin", "dose": "500 mg"}, {"name": "Metformin", "dose": "1000 mg", "context": "prescribed"}).verify()
    page = paper.client.get(at).text
    assert "lists Metformin, 500 mg, and says you were prescribed Metformin, 1000 mg. Your list says 500 mg. Is 1000 mg your new dose?" in _text(page)
    r = _send(paper, at, _form(page, "reconcile_update"))
    assert _open(paper.fx) == [1000]
    assert "/medicines" not in paper.client.get(r.headers["location"]).headers["location"]
    assert 'value="reconcile_update"' not in paper.client.get("/medications?profile=pa").text


def test_a_paper_that_says_two_doses_of_one_medicine_offers_no_yes(desk):
    _item(desk.fx, MET, "Metformin", dose=850)
    _doc(desk.fx, ("med_list", "500 mg"), ("med_list", "1000 mg"))
    (q,) = desk.ask()
    assert q["kind"] == "keep" and "lists Metformin, 500 mg, and lists Metformin, 1000 mg" in q["text"] and "Metformin (850 mg)" in q["text"]


def test_a_paper_that_prescribes_and_stops_the_same_medicine_offers_no_yes(desk):
    _item(desk.fx, MET, "Metformin")
    _doc(desk.fx, ("prescribed", "500 mg"), ("stopped", None))
    (q,) = desk.ask()
    assert q["kind"] == "keep"
    with pytest.raises(medications.UserError):
        desk.say(q, "reconcile_update", asked="stop")
    _doc(desk.fx, ("prescribed", "20 mg"), ("stopped", None), doc_id="a000000000000002", name="Famotidine")
    q = next(q for q in desk.ask() if q["title"] == "Famotidine")
    assert q["kind"] == "keep" and q["linkable"]
    with pytest.raises(medications.UserError):
        desk.say(q, "reconcile_add", name="Famotidine", taking_now="yes")


def test_a_dose_an_ended_entry_had_offers_no_yes(desk):
    """Was the old one taken up again, or the other one changed? The paper doesn't say."""
    _item(desk.fx, MET, "Levothyroxine 50 mcg", dose=50, unit="mcg", stop="2026-02-01")
    _item(desk.fx, FAM, "Levothyroxine 75 mcg", dose=75, unit="mcg")
    _doc(desk.fx, ("med_list", "50 mcg"), name="Levothyroxine")
    (q,) = desk.ask()
    assert q["kind"] == "keep"


@pytest.mark.parametrize("sig", [
    "1-2 times a day", "one to two times a day", "2-3 times a day", "2\u20133 times a day", "not more than twice a day", "less than twice a day",
    "no more than 2 times a day", "at least once a day", "once or twice a day", "1 or 2 times a day", "up to twice a day", "every 4-6 hours",
    "every 4 to 6 hours as needed", "twice a day as needed", "twice a day for 10 days", "twice a day, then once a day", "almost twice a day", "2x a day",
])
def test_how_often_is_left_blank_unless_said_outright(sig):
    assert dosetext.often("500 mg", sig) is None


@pytest.mark.parametrize("sig,often", [
    ("twice a day", {"per_day": 2}), ("take 1 tablet by mouth twice daily with meals", {"per_day": 2}), ("1 tab PO BID", {"per_day": 2}),
    ("once a day at bedtime", {"per_day": 1}), ("as needed for pain", {"prn": True}), ("every other day", {"every_days": 2}), ("once a week", {"every_days": 7}),
])
def test_how_often_is_read_when_it_is_said_outright(sig, often):
    assert dosetext.often("500 mg", sig) == often


@pytest.mark.parametrize("dose", ["5/325 mg", "50/1000 mg", "5 mg/325 mg", "800-160 mg", "600 mg/400 IU", "50 mg and 1000 mg"])
def test_a_combinations_strengths_are_never_one_dose(dose):
    assert dosetext.stated(dose) == ("", "")


def test_what_a_paper_leaves_open_is_blank_beside_its_own_words(paper):
    _item(paper.fx, MET, "Janumet", dose=100)
    page = paper.client.get(paper({"name": "Janumet", "dose": "50/1000 mg", "sig": "1-2 times a day"}).verify()).text
    form = _form(page, "reconcile_update")
    assert (form["dose_amount"], form["dose_unit"], form["frequency"]) == ("", "", "")
    assert "50/1000 mg, 1-2 times a day" in _text(page)


@pytest.mark.parametrize("item_id", [THIRD, "it-00000000000000a0"])
def test_a_former_name_never_beats_the_entry_that_is_that_medicine(desk, item_id):
    """An entry added as Metformin was really Famotidine; another entry is Metformin."""
    _item(desk.fx, MET, "Metformin", dose=20)
    _put(desk.fx, regimen.RENAMED, "2026-01-02T09:00:00Z", item_id=MET, name="Famotidine", ingredients=["Famotidine"])
    _item(desk.fx, item_id, "Metformin", dose=500)
    _doc(desk.fx, ("stopped", None))
    (q,) = desk.ask()
    assert (q["item_id"], q["picks"]) == (item_id, [])
    assert reconcile.match_item(_log(desk.fx).items, {"name": "Metformin"}) == item_id


# ---- papers of different days ---------------------------------------------------------------------------------------


def test_an_older_paper_isnt_asked_about_when_a_newer_one_agrees_with_the_list(desk):
    _item(desk.fx, MET, "Metformin", dose=1000)
    _doc(desk.fx, ("med_list", "500 mg"), doc_id="a000000000000001", day="2026-02-01")
    assert [q["kind"] for q in desk.ask()] == ["change"]
    _doc(desk.fx, ("med_list", "1000 mg"), doc_id="a000000000000002", day="2026-03-01")
    assert desk.ask() == []


def test_an_older_stop_isnt_asked_about_when_a_newer_paper_lists_it(desk):
    _item(desk.fx, MET, "Metformin")
    _doc(desk.fx, ("stopped", None), day="2026-02-01")
    _doc(desk.fx, ("med_list", "500 mg"), doc_id="a000000000000002", day="2026-03-01")
    assert desk.ask() == []


def test_a_yes_leaves_another_papers_question_open(desk):
    """An earlier start, from another paper, is a question of its own: a yes to the new dose doesn't answer it unseen."""
    _item(desk.fx, MET, "Metformin")
    _doc(desk.fx, ("started", "500 mg"), day="2025-06-01")
    _doc(desk.fx, ("med_list", "1000 mg"), doc_id="a000000000000002")
    (q,) = desk.ask()
    assert q["kind"] == "change"
    desk.say(q, "reconcile_update")
    (left,) = desk.ask()
    assert (left["kind"], left["doc_date"]) == ("earlier", "2025-06-01")


def test_a_kept_list_is_asked_about_again_only_by_a_newer_paper_that_says_so(desk):
    _item(desk.fx, MET, "Metformin")
    _doc(desk.fx, ("med_list", "1000 mg"))
    (q,) = desk.ask()
    assert "newer" not in q["text"]
    desk.say(q, "reconcile_dismiss")
    _doc(desk.fx, ("med_list", "1000 mg"), doc_id="a000000000000002", day="2026-02-10")
    assert desk.ask() == []  # an older one that says the same
    _doc(desk.fx, ("med_list", "1000 mg"), doc_id="a000000000000003", day="2026-03-10")
    (q,) = desk.ask()
    assert q["text"].endswith("You kept your list when an earlier paper said this. This paper is newer.")


def test_a_name_kept_off_the_list_is_asked_about_again_only_by_a_newer_paper(desk):
    _doc(desk.fx, ("med_list", "20 mg", "Famotidine"))
    desk.say(desk.ask()[0], "reconcile_dismiss")
    _doc(desk.fx, ("med_list", "40 mg", "Famotidine 40 mg"), doc_id="a000000000000002", day="2026-02-10")
    assert desk.ask() == []
    _doc(desk.fx, ("med_list", "20 mg", "Famotidine"), doc_id="a000000000000003", day="2026-03-10")
    (q,) = desk.ask()
    assert "This paper is newer." in q["text"]
    desk.say(q, "reconcile_dismiss")
    assert reconcile.open_rows(desk.fx.ctx.cache_db, desk.fx.data_root, "pa") == []  # at once, before the next rebuild
    assert desk.ask() == []


def test_a_no_before_this_one_kept_what_it_said_still_holds(desk):
    """Answers from before a paper's date was kept with them go on resolving their name for good."""
    _doc(desk.fx, ("med_list", "20 mg", "Famotidine"))
    reconcile.answer(desk.fx.data_root, "pa", "desktop", "unlogged_mention:pa:famotidine", "dismiss", ts="2026-03-01T09:00:00Z")
    _doc(desk.fx, ("med_list", "20 mg", "Famotidine"), doc_id="a000000000000003", day="2026-03-10")
    assert desk.ask() == []


@pytest.mark.parametrize("name,other", [("Prevnar 13", "Prevnar 20"), ("Gardasil 9", "Gardasil 4"), ("Pneumovax 23", "Prevnar 20")])
def test_a_number_that_is_part_of_a_name_is_no_strength(desk, name, other):
    _item(desk.fx, MET, name, dose=None)
    _doc(desk.fx, ("med_list", None), name=other)
    (q,) = desk.ask()
    assert (q["kind"], q["pre"]["name"], q["pre"]["dose_amount"]) == ("new", other, "")
    assert dosetext.split_name(name) == (name, "", "")


def test_a_link_covers_the_same_name_in_another_strength(desk):
    _item(desk.fx, MET, "Metformin")
    _doc(desk.fx, ("med_list", "500 mg", "Brandex 500 mg"))
    desk.say(desk.ask()[0], "reconcile_link", item_id=MET)
    _doc(desk.fx, ("med_list", "850 mg", "Brandex 850 mg"), doc_id="a000000000000002", day="2026-03-10")
    (q,) = desk.ask()
    assert (q["kind"], q["item_id"]) == ("change", MET)


# ---- two machines ---------------------------------------------------------------------------------------------------


def _twice(desk, q, monkeypatch, second="laptop", **typed):
    """The same answer from two machines, neither of which has seen the other's."""
    fx = desk.fx
    desk.say(q, "reconcile_update", **typed)
    folder = fx.data_root / "events" / "pa"
    (mine,) = [p for p in folder.rglob("desktop-*.jsonl") if "reconciles" in p.read_text(encoding="utf-8")]
    kept = mine.read_text(encoding="utf-8")
    mine.write_text("", encoding="utf-8")
    desk.say(q, "reconcile_update", machine=second, **typed)
    mine.write_text(kept, encoding="utf-8")


def test_the_same_yes_from_two_machines_is_one_change(desk, monkeypatch):
    fx = desk.fx
    _item(fx, MET, "Metformin")
    _doc(fx, ("med_list", "1000 mg"))
    (q,) = desk.ask()
    _twice(desk, q, monkeypatch)
    log = _log(fx)
    assert [(p["start_date"], p["stop_date"], p["dose_amount"]) for p in log.periods] == [("2026-01-05", DAY, 500.0), (DAY, None, 1000.0)]
    assert log.skipped == 0 and desk.ask() == []
    answer = [e["id"] for _, e in events.read(fx.data_root, (reconcile.ANSWERED,), "pa")][-1]
    medications.undo(fx.data_root, "pa", answer, "desktop")
    assert _open(fx) == [500] and len(_log(fx).periods) == 1  # both copies are taken back
    assert [x["key"] for x in desk.ask()] == [q["key"]]
    desk.say(q, "reconcile_update")
    assert _open(fx) == [1000]  # and the same yes can be given again


# ---- undo -----------------------------------------------------------------------------------------------------------


def _undo_form(page):
    body = next(f for f in re.findall(r"<form.*?</form>", page, re.S) if 'value="reconcile_undo"' in f)
    return html.unescape(re.search(r'action="([^"]*)"', body)[1]), dict(re.findall(r'name="([^"]*)" value="([^"]*)"', body))


def _follow(paper, r):
    while r.status_code == 303:
        r = paper.client.get(r.headers["location"])
    return r.text


@pytest.mark.parametrize("action", ["reconcile_update", "reconcile_dismiss"])
def test_an_answer_can_be_undone_from_the_page_that_follows(paper, action):
    _item(paper.fx, MET, "Metformin")
    at = paper({"name": "Metformin", "dose": "1000 mg"}).verify()
    before, asked = events.read(paper.fx.data_root, KINDS), paper.client.get(at).text
    page = _follow(paper, _send(paper, at, _form(asked, action)))
    where, form = _undo_form(page)
    r = _send(paper, where, form)
    assert r.status_code == 303 and "msg=rec_undone" in r.headers["location"]
    again = paper.client.get(r.headers["location"]).text
    assert "Answer taken back." in again and "Is that your new dose?" in again
    assert events.read(paper.fx.data_root, KINDS) == before
    n = len(list((paper.fx.data_root / "events" / "pa").rglob("*.jsonl")))
    assert _send(paper, where, form).status_code == 303 and n == len(list((paper.fx.data_root / "events" / "pa").rglob("*.jsonl")))


def test_an_undo_stays_beside_the_next_question_and_on_medications(paper):
    _item(paper.fx, MET, "Metformin")
    _item(paper.fx, FAM, "Famotidine", dose=20)
    at = paper({"name": "Metformin", "dose": "1000 mg"}, {"name": "Famotidine", "dose": "40 mg"}).verify()
    page = _follow(paper, _send(paper, at, _form(paper.client.get(at).text, "reconcile_update")))
    assert "Is that your new dose?" in page
    where, form = _undo_form(page)
    _send(paper, where, form)
    assert _open(paper.fx) == [20, 500]
    r = _send(paper, "/medications/pa", _form(paper.client.get("/medications?profile=pa").text, "reconcile_update"))
    where, form = _undo_form(paper.client.get(r.headers["location"]).text)
    assert where == "/medications/pa" and "msg=rec_undone" in _send(paper, where, form).headers["location"]
    assert _open(paper.fx) == [20, 500]


@pytest.mark.parametrize("took,paper_", [("ev-<script>", "pa/a000000000000001"), ("ev-00000000", "https://example.org")])
def test_an_address_offers_an_undo_only_for_an_answer_on_a_paper(paper, took, paper_):
    r = paper.client.get("/review", params={"msg": "rec_updated", "took": took, "paper": paper_})
    assert "reconcile_undo" not in r.text


def test_an_undone_yes_takes_its_red_flag_with_it_and_leaves_the_others(paper):
    _rule(paper.fx)
    at = paper({"name": "Ciprofloxacin", "dose": "500 mg", "context": "started"}).verify()
    r = _send(paper, at, _form(paper.client.get(at).text, "reconcile_add"), item_kind="rx")
    assert _hits(paper.fx) == ["sr-fq-start.start"]
    where, form = _undo_form(_follow(paper, r))
    _send(paper, where, form)
    assert _hits(paper.fx) == [] and not _log(paper.fx).items
    page = paper.client.get(at).text
    r = _send(paper, at, _form(page, "reconcile_add"), item_kind="rx")  # given again, it raises it again
    assert _hits(paper.fx) == ["sr-fq-start.start"] and "msg=rec_added_flag" in r.headers["location"]


@pytest.mark.parametrize("context,dose", [("stopped", None), ("med_list", "250 mg")])
def test_an_undo_leaves_a_red_flag_raised_before_the_answer(paper, context, dose):
    _rule(paper.fx)
    _put(paper.fx, regimen.ADDED, "2026-01-06T09:00:00Z", item_id=MET, name="Ciprofloxacin", item_kind="rx", ingredients=[])
    _put(paper.fx, regimen.STARTED, "2026-01-06T09:00:01Z", item_id=MET, date="2026-01-06", precision="day", dose_amount=500, dose_unit="mg")
    before = issues.load(paper.fx.data_root, "pa").open_hits("pa")
    at = paper({"name": "Ciprofloxacin", "context": context, "dose": dose}).verify()
    where, form = _undo_form(_follow(paper, _send(paper, at, _form(paper.client.get(at).text, "reconcile_update"))))
    r = _send(paper, where, form)
    assert "_flag" not in r.headers["location"]
    assert issues.load(paper.fx.data_root, "pa").open_hits("pa") == before and len(before) == 1


def _refused(desk, answer):
    before = events.read(desk.fx.data_root, KINDS)
    with pytest.raises(medications.UserError, match="can't be undone"):
        medications.undo(desk.fx.data_root, "pa", answer, "desktop")
    assert events.read(desk.fx.data_root, KINDS) == before


@pytest.mark.parametrize("later", ["change", "confirm"])
def test_an_answer_that_something_was_logged_after_cant_be_undone(desk, later):
    _item(desk.fx, MET, "Metformin")
    _doc(desk.fx, ("med_list", "1000 mg"))
    answer = desk.say(desk.ask()[0], "reconcile_update")
    if later == "change":
        medications.act(desk.fx.data_root, "pa", {"action": "change", "item_id": MET, "dose_amount": "850", "dose_unit": "mg", "date": "2026-03-01"}, "desktop")
    else:
        shown = [c["shown"] for c in medications.page_model(desk.fx.data_root, "pa")["current"]]
        medications.act(desk.fx.data_root, "pa", {"action": "confirm", "shown": shown, "items": [MET]}, "desktop")
    _refused(desk, answer)


def test_an_added_medicine_that_something_names_since_cant_be_undone(desk):
    _doc(desk.fx, ("med_list", "20 mg", "Famotidine"))
    answer = desk.say(desk.ask()[0], "reconcile_add")
    (item_id,) = _log(desk.fx).items
    save_alias(desk.fx.data_root, "pa", "stomach pill", item_id)
    _refused(desk, answer)


def test_an_undo_never_loses_what_another_machine_logged_on_the_item(desk):
    """The laptop changed the new item's dose before the desktop's undo reached it: the undo is void, and nothing is lost."""
    fx = desk.fx
    _doc(fx, ("med_list", "20 mg", "Famotidine"))
    answer = desk.say(desk.ask()[0], "reconcile_add")
    (item_id,) = _log(fx).items
    medications.undo(fx.data_root, "pa", answer, "desktop")
    assert not _log(fx).items
    events.append(fx.data_root, "pa", "laptop", events.new(regimen.CHANGED, ts="2027-01-01T09:00:00Z", item_id=item_id, date="2026-04-01", precision="day", dose_amount=40, dose_unit="mg"))
    assert _open(fx) == [40] and _log(fx).skipped == 0
    assert desk.ask() == []


def test_the_page_and_the_cache_leave_out_the_same_events(desk):
    import sqlite3

    fx = desk.fx
    _item(fx, MET, "Metformin")
    _doc(fx, ("med_list", "1000 mg"))
    medications.undo(fx.data_root, "pa", desk.say(desk.ask()[0], "reconcile_update"), "desktop")
    desk.ask()
    conn = sqlite3.connect(fx.ctx.cache_db)
    held = [json.loads(p)["id"] for (p,) in conn.execute(
        f"SELECT payload FROM events WHERE kind IN ({', '.join('?' * len(KINDS))}) ORDER BY ts, day, machine, seq", KINDS)]
    conn.close()
    assert held == [e["id"] for _, e in events.read(fx.data_root, KINDS, "pa")]


# ---- what Verify said, carried through the questions ----------------------------------------------------------------


def test_a_new_revision_is_said_before_its_questions(paper):
    _item(paper.fx, MET, "Metformin")
    doc = paper({"name": "Metformin", "dose": "1000 mg"})
    page = paper.client.get(doc.verify().replace("was=verified", "was=revised")).text
    assert "Saved as a new revision" in page


# ---- plain words ----------------------------------------------------------------------------------------------------


def test_home_says_it_in_plain_words(paper):
    _item(paper.fx, MET, "Metformin")
    paper({"name": "Metformin", "dose": "1000 mg"}).verify()
    page = _text(paper.client.get("/?profile=pa").text)
    assert "1 question about your medicines: your checked papers and your list say different things." in page and "Answer the questions (1)" in page
    assert "reconcile" not in page and "Sort out differences" not in page
