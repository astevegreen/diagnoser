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
        if q["kind"] == "choose" and "choice" in typed:  # the form of one of its choices
            q = q | {"pre": next(c["pre"] for c in q["choices"] if c["kind"] == typed["choice"]) | ({"item_id": q["item_id"]} if len(q["answer"]["about"] or ()) == 1 else {})}
        pre = {k: v for k, v in q["pre"].items() if k != "often_unsaid"}
        form = pre | {"action": action, "asked": q["kind"], "key": q["key"], "row_key": q["row_key"] or "", "item_kind": "otc"} | typed
        if "past" in (q["kind"], typed.get("choice")):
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
WANTED = {  # "choose" where the paper isn't plain: (what the person says, the open doses after it), said here of the first entry
    "none": {"lists 500": ("new", [500]), "lists 1000": ("new", [1000]), "lists 750": ("new", [750]), "prescribes 1000": ("new", [1000]),
             "stopped": ("past", []), "500 stopped": ("past", []), "500 stopped, 1000 listed": ("new", [1000]),
             "500 listed, 1000 prescribed": ("new", [1000]), "500 listed and stopped": ("past", [])},
    "500": ONE, "unknown start": ONE, "a year": ONE,
    "1000": {"lists 500": ("change", [500]), "lists 1000": None, "lists 750": ("change", [750]), "prescribes 1000": None,
             "stopped": ("stop", []), "500 stopped": ("choose stop", []), "500 stopped, 1000 listed": None,
             "500 listed, 1000 prescribed": None, "500 listed and stopped": ("choose stop", [])},
    "500 and 1000": {"lists 500": None, "lists 1000": None, "lists 750": ("choose change", [750, 1000]), "prescribes 1000": None,
                     "stopped": ("choose stop", [1000]), "500 stopped": ("stop", [1000]), "500 stopped, 1000 listed": ("stop", [1000]),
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
    kind, _, choice = wanted[0].partition(" ")
    assert q["kind"] == kind and not q["pre"].get("item_id")
    assert "500 mg" in q["text"] or "500 mg" not in said and not said.startswith("500")  # the dose the paper stops is said
    answer = desk.say(q, "reconcile_add" if q["kind"] in ("new", "past") else "reconcile_update", **({"item_id": MET, "choice": choice} if choice else {}))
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
    assert "Your list has Levothyroxine (50 mcg) and Levothyroxine sodium (75 mcg). What is right?" in _text(page)
    form = _form(page, "reconcile_update")
    assert (form["choice"], form["item_id"]) == ("stop", "")  # none is picked for the person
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


def test_a_paper_that_says_two_doses_of_one_medicine_is_the_persons_to_settle(desk):
    _item(desk.fx, MET, "Metformin", dose=850)
    _doc(desk.fx, ("med_list", "500 mg"), ("med_list", "1000 mg"))
    (q,) = desk.ask()
    assert q["kind"] == "choose" and "lists Metformin, 500 mg, and lists Metformin, 1000 mg" in q["text"] and "Metformin (850 mg)" in q["text"]


def test_a_paper_that_prescribes_and_stops_the_same_medicine_is_the_persons_to_settle(desk):
    _item(desk.fx, MET, "Metformin")
    _doc(desk.fx, ("prescribed", "500 mg"), ("stopped", None))
    (q,) = desk.ask()
    assert q["kind"] == "choose"
    for wrong in ({"asked": "stop"}, {"choice": "again"}, {"choice": ""}):  # not what was asked, not offered, not said
        with pytest.raises(medications.UserError):
            desk.say(q | {"kind": "choose", "choices": q["choices"] + [{"kind": k, "pre": q["pre"]} for k in ("again", "")]}, "reconcile_update", **wrong)
    _doc(desk.fx, ("prescribed", "20 mg"), ("stopped", None), doc_id="a000000000000002", name="Famotidine")
    q = next(q for q in desk.ask() if q["title"] == "Famotidine")
    assert q["kind"] == "choose" and [c["kind"] for c in q["choices"]] == ["new", "past", "link"]
    desk.say(q, "reconcile_add", choice="new")
    assert _open(desk.fx) == [20, 500] and not [q for q in desk.ask() if q["title"] == "Famotidine"]


def test_a_dose_an_ended_entry_had_is_the_persons_to_settle(desk):
    """Was the old one taken up again, or the other one changed? The paper doesn't say."""
    _item(desk.fx, MET, "Levothyroxine 50 mcg", dose=50, unit="mcg", stop="2026-02-01")
    _item(desk.fx, FAM, "Levothyroxine 75 mcg", dose=75, unit="mcg")
    _doc(desk.fx, ("med_list", "50 mcg"), name="Levothyroxine")
    (q,) = desk.ask()
    assert q["kind"] == "choose"


# ---- a yes only for what is plain, and nothing dropped ----------------------------------------------------------------

LISTS = {
    "tartrate": [(MET, "Metoprolol tartrate", {"dose": 50})], "losartan": [(MET, "Losartan", {"dose": 50})], "bupropion": [(MET, "Bupropion", {"dose": 150})],
    "insulin": [(MET, "Insulin", {"dose": 10, "unit": "units"})], "estradiol": [(MET, "Estradiol", {"dose": 1})], "metformin": [(MET, "Metformin", {})],
    "two levothyroxines": [(MET, "Levothyroxine 50 mcg", {"dose": 50, "unit": "mcg"}), (FAM, "Levothyroxine 75 mcg", {"dose": 75, "unit": "mcg"})],
    "calcium and vitamin D": [(MET, "Calcium", {}), (FAM, "Vitamin D", {"dose": 1000, "unit": "IU"})],
    "humulin 30": [(MET, "Humulin 30", {"dose": 10, "unit": "units"})], "nothing": [],
}
SWAPS = [("tartrate", "Metoprolol tartrate", "50 mg", "Metoprolol succinate", "100 mg"), ("losartan", "Losartan", "50 mg", "Losartan-HCTZ", "100 mg"),
         ("bupropion", "Bupropion", "150 mg", "Bupropion XL", "300 mg"), ("insulin", "Insulin", "10 units", "Insulin lispro", "12 units"),
         ("estradiol", "Estradiol", "1 mg", "Norethindrone-Estradiol", "2 mg"), ("humulin 30", "Humulin 30", "10 units", "Humulin 70", "12 units")]
UNITS = [[("stopped", "1 tablet"), ("med_list", "500 mg")], [("stopped", "500 mg"), ("med_list", "1 tablet")], [("stopped", "500 mg"), ("prescribed", "1 tablet")],
         [("stopped", "1 tablet"), ("prescribed", "1000 mg")], [("med_list", "2 tablets")], [("stopped", "1 tablet")]]
BARE = [[(c, d, "Levothyroxine")] for c, d in (("med_list", None), ("med_list", "50 mcg"), ("med_list", "100 mcg"), ("stopped", "50 mcg"), ("stopped", None), ("prescribed", "75 mcg"))]
CASES = [(state, [paper_]) for state, old, dose, new, more in SWAPS for paper_ in (
    [("stopped", dose, old), ("prescribed", more, new)], [("stopped", None, old), ("prescribed", more, new)], [("prescribed", more, new)], [("stopped", None, new)],
    [("med_list", dose, old), ("med_list", more, new)], [("med_list", dose, new)], [("stopped", None, old), ("med_list", None, new)])]
CASES += [("metformin", [[(c, d, "Metformin") for c, d in p]]) for p in UNITS] + [("nothing", [[(c, d, "Metformin") for c, d in p]]) for p in UNITS]
CASES += [("two levothyroxines", [p]) for p in BARE] + [("two levothyroxines", [a, b]) for a in BARE for b in BARE if a is not b]
CASES += [("tartrate", [[("stopped", None, "Metoprolol tartrate")], [("med_list", "100 mg", "Metoprolol succinate")]]),
          ("tartrate", [[("prescribed", "100 mg", "Metoprolol succinate")], [("med_list", "50 mg", "Metoprolol tartrate")]]),
          ("calcium and vitamin D", [[("med_list", "600 mg", "Calcium"), ("med_list", "2000 IU", "Vitamin D"), ("med_list", None, "Calcium with Vitamin D")]]),
          ("calcium and vitamin D", [[("stopped", None, "Calcium with Vitamin D")]]), ("calcium and vitamin D", [[("stopped", None, "Calcium"), ("med_list", "1000 IU", "Vitamin D")]])]
YES = {**medquestions.EVENTS, "new": regimen.ADDED, "past": regimen.ADDED}


def _agrees(log, line):
    """Whether the list has what a line says, by nothing but the line's own name and dose."""
    context, dose, name = line
    mine = [p for i, p in log.open.items() if reconcile.product(log.items[i]["name_entered"]) == reconcile.product(name)
            and (not dose or p["dose_amount"] is None or dosetext.matches(dosetext.read(dose), p["dose_amount"], p["dose_unit"]))]
    return not mine if context == "stopped" else bool(mine)


@pytest.mark.parametrize("state,papers", CASES, ids=[f"{s}:" + "; then ".join(", ".join(" ".join(x for x in ln if x) for ln in p) for p in ps) for s, ps in CASES])
def test_a_yes_writes_only_what_one_line_says_and_no_difference_goes_unsaid(desk, state, papers):
    fx = desk.fx
    for item_id, name, more in LISTS[state]:
        _item(fx, item_id, name, **more)
    held = {f"a00000000000000{n}": (f"2026-0{n + 1}-20", lines) for n, lines in enumerate(papers, 1)}
    for doc_id, (day, lines) in held.items():
        _doc(fx, *lines, doc_id=doc_id, day=day)
    log, asked = _log(fx), desk.ask()
    said = {d: [q for q in asked if q["doc_id"] == d] for d in held}

    for n, (doc_id, (_day, lines)) in enumerate(held.items()):
        for line in lines:
            if _agrees(log, line):
                continue
            words = medquestions._line_words(dict(zip(("context", "dose_raw", "name_raw"), line)) | {"sig_raw": None})
            alone = f"says {reconcile.plain_name(line[2])} is {line[1]}."  # as a paper's one line on a dose is said
            shown = [q for q in said[doc_id] if words in q["text"] or alone in q["text"]]
            # aside only for a newer paper that says it of the same medicine, in the same strength or where there is only one
            twins = sum(reconcile.product(i["name_entered"]) == reconcile.product(line[2]) for i in log.items.values())
            newer = [x for d in list(held)[n + 1:] for x in held[d][1] if reconcile.product(x[2]) == reconcile.product(line[2]) and (twins < 2 or x[1] == line[1])]
            assert shown or newer, (line, [q["text"] for q in asked])

    for q in asked:
        if q["kind"] not in YES:
            assert q["kind"] == "choose" and not any(c["pre"].get("item_id") for c in q["choices"])
            continue
        before = events.read(fx.data_root, KINDS)
        answer = desk.say(q, "reconcile_add" if q["kind"] in ("new", "past") else "reconcile_update")
        wrote = [e for _, e in events.read(fx.data_root, regimen.EVENT_KINDS, "pa") if e["id"] not in {b["id"] for _, b in before}]
        day, lines = held[q["doc_id"]]
        name = next((e["name"] for e in wrote if "name" in e), None) or log.items[wrote[0]["item_id"]]["name_entered"]
        dose = next(((e["dose_amount"], e.get("dose_unit")) for e in wrote if e.get("dose_amount") is not None), None)
        assert {e["date"] for e in wrote if e.get("date")} <= {day}
        assert any(reconcile.product(x[2]) == reconcile.product(name) and (x[0] == "stopped") == (q["kind"] in ("stop", "past"))
                   and (dose is None or dosetext.matches(dosetext.read(x[1]), *dose)) for x in lines), (name, dose, lines)
        medications.undo(fx.data_root, "pa", answer, "desktop")
        assert events.read(fx.data_root, KINDS) == before


@pytest.mark.parametrize("state,old,dose,new,more", SWAPS)
def test_a_swap_to_another_product_is_a_stop_and_a_start_each_asked(desk, state, old, dose, new, more):
    _item(desk.fx, *LISTS[state][0][:2], **LISTS[state][0][2])
    _doc(desk.fx, ("stopped", dose, old), ("prescribed", more, new))
    stop, start = sorted(desk.ask(), key=lambda q: q["kind"], reverse=True)
    assert (stop["kind"], start["kind"], start["pre"]["name"], start["match"]) == ("stop", "new", new, None)
    desk.say(stop, "reconcile_update")
    (start,) = desk.ask()  # still there once the stop is answered
    desk.say(start, "reconcile_add")
    log = _log(desk.fx)
    assert [(log.items[i]["name_entered"], p["dose_amount"]) for i, p in log.open.items()] == [(new, float(more.split()[0]))]
    assert desk.ask() == []


def test_a_product_near_the_one_listed_is_the_persons_to_place(paper):
    _item(paper.fx, MET, "Losartan", dose=50)
    at = paper({"name": "Losartan-HCTZ", "dose": "100 mg", "context": "prescribed"}).verify()
    page = paper.client.get(at).text
    for said in ("may mean a different medicine", "I stopped Losartan", "I take Losartan, at another dose", "It is a different medicine to add to my list", "No change: keep my list"):
        assert said in _text(page)
    assert "checked" not in page.split('id="medicine-question"')[1].split("</section>")[0] and "<details class=\"more-fields\" open" not in page
    change, add = _form(page.split("at another dose<")[1], "reconcile_update"), _form(page, "reconcile_add")
    assert "100" not in change.values()  # the other product's dose is never this one's
    assert (add["name"], add["dose_amount"], add["dose_unit"], add["date"]) == ("Losartan-HCTZ", "100", "mg", DAY)
    r = _send(paper, at, add)  # what kind it is, the paper doesn't say
    assert r.status_code == 422 and '<details class="more-fields" open' in r.text
    assert _send(paper, at, add, item_kind="rx").status_code == 303
    assert _open(paper.fx) == [50, 100]


@pytest.mark.parametrize("lines", UNITS)
def test_doses_with_no_unit_in_common_are_never_an_old_or_a_new_strength(desk, lines):
    _item(desk.fx, MET, "Metformin")
    _doc(desk.fx, *lines)
    (q,) = desk.ask()
    assert q["kind"] == "choose"
    assert all(c["pre"]["dose_unit"] != "tablet" for c in q["choices"] if c["kind"] == "change")


@pytest.mark.parametrize("newer", [("med_list", None), ("med_list", "100 mcg"), ("stopped", None)])
def test_a_line_that_fits_two_entries_leaves_an_older_question_open(desk, newer):
    for item_id, name, more in LISTS["two levothyroxines"]:
        _item(desk.fx, item_id, name, **more)
    _doc(desk.fx, ("stopped", "50 mcg"), name="Levothyroxine", day="2026-02-01")
    _doc(desk.fx, newer, name="Levothyroxine", doc_id="a000000000000002", day="2026-03-01")
    asked = desk.ask()
    assert ("stop", MET) in [(q["kind"], q["item_id"]) for q in asked]
    for q in asked:
        if q["kind"] == "choose":
            desk.say(q, "reconcile_dismiss")
    assert [(q["kind"], q["item_id"]) for q in desk.ask()] == [("stop", MET)]  # nor does an answer to the newer one settle it


def test_a_paper_with_no_date_is_asked_about_with_no_yes(desk):
    _item(desk.fx, MET, "Metformin")
    _doc(desk.fx, ("stopped", None), day=None)
    (q,) = desk.ask()
    assert q["kind"] == "choose" and q["choices"][0]["pre"]["date"] == ""
    _doc(desk.fx, ("med_list", "500 mg"), day=None)
    assert desk.ask() == []


def test_two_papers_of_one_day_that_disagree_say_so(desk):
    _item(desk.fx, MET, "Metformin")
    _doc(desk.fx, ("stopped", None))
    _doc(desk.fx, ("prescribed", "1000 mg"), doc_id="a000000000000002")
    asked = desk.ask()
    assert {q["kind"] for q in asked} == {"stop", "change"} and all("Another paper of the same day says something else" in q["text"] for q in asked)


@pytest.mark.parametrize("sig", ["every 12 hours", "2x daily", "q12h"])
def test_how_often_that_likely_differs_is_asked_and_not_filled_in(paper, sig):
    _item(paper.fx, MET, "Metformin")
    _put(paper.fx, regimen.CHANGED, "2026-01-02T09:00:00Z", item_id=MET, date="2026-01-06", precision="day", dose_amount=500, dose_unit="mg", frequency={"per_day": 1})
    page = paper.client.get(paper({"name": "Metformin", "dose": "500 mg", "sig": sig}).verify()).text
    assert "What is right?" in page and f"500 mg, {sig}”)" in _text(page) and _form(page.split("at another dose<")[1], "reconcile_update")["frequency"] == ""
    assert "Units and IU" not in paper.client.get("/medications?profile=pa").text


@pytest.mark.parametrize("name", ["Lisinopril 10", "Humulin 30", "Fluzone 2025"])
def test_a_bare_number_in_a_name_is_shown(desk, name):
    _doc(desk.fx, ("med_list", None), name=name)
    (q,) = desk.ask()
    assert name in q["text"] and q["title"] == name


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


@pytest.mark.parametrize("dose", ["500 mg two tablets daily", "500 mg tablet, take 2 tablets", "875-125", "50/1000",
                                  "5/325 mg", "50/1000 mg", "5 mg/325 mg", "800-160 mg", "600 mg/400 IU", "50 mg and 1000 mg"])
def test_what_isnt_printed_as_one_dose_is_never_filled_in(dose):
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
    (q,) = desk.ask()  # one thing at a time: the start is asked next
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


def _other_machine(desk, q, ahead, action="reconcile_update", n=1, **typed):
    """Answers that other machines wrote alike, with clocks this far (seconds) from the desktop's; put where the desktop doesn't see them."""
    from datetime import datetime, timedelta

    root, held = desk.fx.data_root / "events" / "pa", {}
    for k in range(n):
        before = {p: p.read_text(encoding="utf-8") for p in root.rglob("*.jsonl")}
        desk.say(q, action, machine=f"laptop{k}", **typed)
        for p in root.rglob(f"laptop{k}-*.jsonl"):
            evs = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]
            for ev in evs:
                at = datetime.fromisoformat(ev["ts"].replace("Z", "+00:00")) + timedelta(seconds=ahead * (k + 1))
                ev["ts"] = at.strftime("%Y-%m-%dT%H:%M:%SZ")
            held[p] = "".join(json.dumps(ev) + "\n" for ev in evs)
            p.unlink()
        assert before == {p: p.read_text(encoding="utf-8") for p in root.rglob("*.jsonl")}
    return held


@pytest.mark.parametrize("n", [1, 2])
@pytest.mark.parametrize("ahead", [-3000, 3000])
@pytest.mark.parametrize("synced", ["before the undo", "after the undo"])
def test_an_undo_takes_back_every_copy_whichever_clock_is_ahead(desk, n, ahead, synced):
    fx = desk.fx
    _item(fx, MET, "Metformin")
    _doc(fx, ("med_list", "1000 mg"))
    (q,) = desk.ask()
    before, held = events.read(fx.data_root, KINDS), _other_machine(desk, q, ahead, n=n)
    answer = desk.say(q, "reconcile_update")

    def sync():
        for p, text in held.items():
            p.write_text(text, encoding="utf-8")

    if synced == "before the undo":
        sync()
        assert _open(fx) == [1000] and len(_log(fx).periods) == 2
    medications.undo(fx.data_root, "pa", answer, "desktop")
    sync()
    assert events.read(fx.data_root, KINDS) == before and _open(fx) == [500]
    assert desk.ask() == [q]
    again = desk.say(q, "reconcile_update")  # given again, it counts
    assert _open(fx) == [1000] and desk.ask() == [] and _log(fx).skipped == 0
    assert medications.undo(fx.data_root, "pa", answer, "desktop") == "rec_undo_late" and _open(fx) == [1000]  # the first Undo, sent once more
    medications.undo(fx.data_root, "pa", again, "desktop")
    assert _open(fx) == [500] and desk.ask() == [q]


@pytest.mark.parametrize("ahead", [-3000, 3000])
@pytest.mark.parametrize("synced", ["before the undo", "after the undo"])
def test_an_undo_takes_back_a_medicine_added_on_two_machines(desk, ahead, synced):
    fx = desk.fx
    _doc(fx, ("med_list", "20 mg", "Famotidine"))
    (q,) = desk.ask()
    held = _other_machine(desk, q, ahead, "reconcile_add")
    answer = desk.say(q, "reconcile_add")
    for when in ("before the undo", "after the undo"):
        if when == synced:
            for p, text in held.items():
                p.write_text(text, encoding="utf-8")
        if when == "before the undo":
            medications.undo(fx.data_root, "pa", answer, "desktop")
    assert not _log(fx).items and desk.ask() == [q]


def test_an_entry_left_out_after_an_undo_names_the_medicine(paper):
    fx = paper.fx
    _item(fx, MET, "Metformin", stop="2026-02-01")
    _put(fx, regimen.CHANGED, "2027-01-01T09:00:00Z", item_id=MET, date="2026-04-01", precision="day", dose_amount=850, dose_unit="mg")
    assert "is left out: check Metformin." in _text(paper.client.get("/medications?profile=pa").text)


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


def test_an_undo_refused_with_no_question_left_says_so(paper):
    _item(paper.fx, MET, "Metformin")
    at = paper({"name": "Metformin", "dose": "1000 mg"}).verify()
    where, form = _undo_form(_follow(paper, _send(paper, at, _form(paper.client.get(at).text, "reconcile_update"))))
    _put(paper.fx, regimen.CHANGED, "2027-01-01T09:00:00Z", item_id=MET, date="2026-04-01", precision="day", dose_amount=850, dose_unit="mg")
    assert "That answer can't be undone" in _follow(paper, _send(paper, where, form)).replace("&#39;", "'")
    assert _open(paper.fx) == [850]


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
