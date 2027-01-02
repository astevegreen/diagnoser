"""Diary entries from the phone's Form (PLAN §6.1): the Form's questions, the import, and what waits on the Diaries page."""

import json
from datetime import timedelta, timezone
from html import unescape
from pathlib import Path

import pytest
from addresses import at
from fastapi.testclient import TestClient

from diagnoser import dates, diaries, diary_form, events, phone, query
from diagnoser.fixtures import EMAIL, OWNER
from diagnoser.rebuild import run_rebuild
from diagnoser.scrub import Scrubber
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
BOWEL, HEADACHE = diaries.BOWEL, diaries.HEADACHE
TYPE_4 = "Type 4: like a sausage, smooth and soft"


@pytest.fixture(autouse=True)
def zone(monkeypatch):
    monkeypatch.setattr(dates, "LOCAL_ZONE", timezone(timedelta(hours=-5)))


def _send(fx, rid, section, answers, ts="2026-11-20T14:30:00Z", **extra):
    resp = {"version": 1, "response_id": rid, "submitted_at": ts, "local_date": "2026-11-20", "local_time": "09:30", "email": EMAIL,
            "section": section, "profile": "pa", "answers": answers}
    (fx.data_root / "inbox" / "phone" / f"{rid}.json").write_text(json.dumps(resp | extra), encoding="utf-8")
    return phone.run_import(fx.data_root, "desktop")


def _book(fx):
    return diaries.load(fx.data_root, "pa")


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


# ---- the Form's questions ----


def test_the_forms_questions_come_from_the_definitions_and_no_title_is_shared():
    sent = diary_form.payload()
    titles = [q["title"] for d in sent for q in d["questions"]]
    assert len(set(titles)) == len(titles) and [d["choice"] for d in sent] == ["Bowel diary", "Headache diary"]
    assert not {d["choice"] for d in sent} & set(phone.SECTIONS)
    for diary, made in zip(diaries.DIARIES, sent, strict=False):
        asked = {q["title"]: q for q in made["questions"]}
        for f in diary.fields:
            q = asked[f"{diary.label}: {f.label}"]
            assert q["type"] == f.kind and q.get("choices", []) == list(f.words.values())
            assert len(set(q.get("choices", []))) == len(q.get("choices", []))  # Google refuses a choice twice
            if f.kind == diaries.SCALE:
                assert f.low in (0, 1) and 3 <= f.high <= 10  # the only bounds a Form's scale takes


def test_each_section_opens_with_the_pages_emergency_words():
    page = Path(diaries.__file__).parent / "serve" / "templates" / "_emergency.html"
    assert diary_form.EMERGENCY in page.read_text(encoding="utf-8")
    assert all(d["help"].startswith(diary_form.EMERGENCY) for d in diary_form.payload())


def test_the_choices_file_holds_the_diaries_and_not_who_keeps_one(fx):
    phone.write_choices(fx.data_root)
    path = fx.data_root / "inbox" / "form_choices.json"
    before = json.loads(path.read_text(encoding="utf-8"))["diaries"]
    assert before == json.loads(json.dumps(diary_form.payload()))
    _send(fx, "r-1", "Bowel diary", {"Bowel: Stool type": TYPE_4})
    phone.write_choices(fx.data_root)
    assert json.loads(path.read_text(encoding="utf-8"))["diaries"] == before


# ---- the import ----


def test_an_entry_reads_as_one_typed_on_the_page(fx):
    rep = _send(fx, "r-1", "Bowel diary", {"Bowel: Date": "2026-11-19", "Bowel: Time": "07:30", "Bowel: Stool type": TYPE_4,
                                           "Bowel: What applied": ["Urgent", "Blood seen"], "Bowel: Notes": "after zindle soup"})
    assert (rep.imported, rep.diaries_held, rep.unread_diary, rep.quarantined) == (1, 0, 0, 0)
    [phoned] = _book(fx).of(BOWEL)
    diaries.act(fx.data_root, "pa", BOWEL, {"action": ["save"], "at_date": ["2026-11-19"], "at_time": ["07:30"], "f:type": ["4"], "f:signs": ["urgent", "blood"],
                                            "f:notes": ["after zindle soup"], "again": ["1"]}, "desktop")
    typed = next(e for e in _book(fx).of(BOWEL) if e.id != phoned.id)
    assert phoned.same == typed.same and phoned.said == typed.said and phoned.when == typed.when


@pytest.mark.parametrize("section, answers, at, until", [
    ("Bowel diary", {}, "2026-11-20T09:30", None),  # right now
    ("Bowel diary", {"Bowel: Time": "06:15"}, "2026-11-20T06:15", None),
    ("Bowel diary", {"Bowel: Date": "2026-11-18"}, "2026-11-18", None),
    ("Headache diary", {}, "2026-11-20", None),  # nobody said when it started
    ("Headache diary", {"Headache: Started on": "2026-11-19", "Headache: Started at": "22:00", "Headache: Ended on": "2026-11-20", "Headache: Ended at": "01:00"},
     "2026-11-19T22:00", "2026-11-20T01:00"),
    ("Headache diary", {"Headache: Started at": "06:00", "Headache: Ended at": "08:00"}, "2026-11-20T06:00", "2026-11-20T08:00"),
])
def test_what_an_empty_date_or_time_means(fx, section, answers, at, until):
    _send(fx, "r-1", section, answers)
    [e] = _book(fx).entries.values()
    assert (e.at, e.until) == (at, until)


def test_the_day_and_time_are_those_where_it_was_sent(fx):
    _send(fx, "r-1", "Bowel diary", {}, ts="2026-11-21T02:10:00Z", local_time="21:10")
    _send(fx, "r-2", "Headache diary", {}, ts="2026-11-21T02:10:00Z", local_time="21:10")
    assert sorted(e.at for e in _book(fx).entries.values()) == ["2026-11-20", "2026-11-20T21:10"]


def test_a_day_with_none(fx):
    _send(fx, "r-1", "Bowel diary", {"Bowel: None that day?": ["No bowel movement that day"], "Bowel: Date": "2026-11-19"})
    [e] = _book(fx).of(BOWEL)
    assert e.none and e.at == "2026-11-19"


def test_an_answer_that_is_not_a_choice_is_kept_in_its_own_words_and_never_guessed(fx):
    rep = _send(fx, "r-1", "Headache diary", {"Headache: How bad was it at its worst?": "11", "Headache: Did it help?": "Option 1", "Headache: Where was it?": ["Left side", "Ear"],
                                              "Headache: Old question": f"asked by {OWNER}"})
    [e] = _book(fx).of(HEADACHE)
    assert rep.unread_diary == 1 and "isn't one of the choices" in phone.summary(rep)
    assert e.value("where") == ["left"] and set(e.answers) == {"where"}
    assert len(e.unread) == 4 and "Headache: Did it help?: Option 1" in e.unread and OWNER not in str(e.unread)
    page = unescape(_client(fx).get(at("/diaries?profile=pa&diary=headache")).text)
    assert "not one of the choices" in page and "Headache: Where was it?: Ear" in page


def test_typed_text_is_scrubbed_and_the_entry_still_saved(fx):
    _send(fx, "r-1", "Bowel diary", {"Bowel: Notes": f"told {OWNER} about it"})
    [e] = _book(fx).of(BOWEL)
    assert OWNER not in e.said and "about it" in e.said


def test_the_same_response_again_adds_nothing(fx):
    _send(fx, "r-1", "Bowel diary", {})
    assert _send(fx, "r-1", "Bowel diary", {}).already == 1 and len(_book(fx).entries) == 1
    _send(fx, "r-2", "Headache diary", {"Headache: Ended on": "2026-11-18"})
    assert _send(fx, "r-2", "Headache diary", {"Headache: Ended on": "2026-11-18"}).already == 1 and len(_book(fx).held) == 1


@pytest.mark.parametrize("extra", [{"section": "Zindle diary"}, {"local_time": "25:00"}, {"local_time": 930}])
def test_what_no_diary_or_clock_has_is_quarantined(fx, extra):
    rep = _send(fx, "r-1", **({"section": "Bowel diary", "answers": {}} | extra))
    assert rep.quarantined == 1 and not _book(fx).entries


# ---- what waits ----


@pytest.mark.parametrize("answers, why", [
    ({"Bowel: Date": "2026-11-21"}, "hasn't come yet"),
    ({"Bowel: Time": "23:00"}, "hasn't come yet"),
    ({"Bowel: Date": "soon"}, "isn't a real date"),
    ({"Bowel: None that day?": ["No bowel movement that day"], "Bowel: Stool type": TYPE_4}, "other questions were answered"),
    ({"Bowel: None that day?": ["No bowel movement that day"], "Bowel: Time": "06:00"}, "other questions were answered"),
    ({"Bowel: None that day?": ["Older words"]}, "isn't one this version knows"),
    ({"Bowel: Notes": "z" * (diaries.TEXT_MAX + 1)}, "longer than"),
])
def test_an_entry_that_cannot_be_saved_waits_with_the_reason(fx, answers, why):
    rep = _send(fx, "r-1", "Bowel diary", answers)
    [h] = _book(fx).held.values()
    assert why in h.reason and rep.diaries_held == 1 and not _book(fx).entries and "wait on the Diaries page" in phone.summary(rep)
    page = unescape(_client(fx).get(at("/diaries?profile=pa&diary=bowel")).text)
    assert "From the phone: 1 waiting" in page and h.reason in page


def test_a_clash_waits_and_is_settled_on_the_page(fx):
    _send(fx, "r-1", "Bowel diary", {"Bowel: None that day?": ["No bowel movement that day"]})
    _send(fx, "r-2", "Bowel diary", {"Bowel: Stool type": TYPE_4})
    [none] = _book(fx).of(BOWEL)
    assert "Remove that entry first" in _book(fx).held["r-2"].reason
    c = _client(fx)
    page = unescape(c.get(at("/diaries?profile=pa&diary=bowel&held=r-2")).text)
    assert "Check an entry from the phone" in page and 'name="held" value="r-2"' in page and 'value="4" checked' in page
    form = {"action": "save", "held": "r-2", "at_date": "2026-11-20", "at_time": "09:30", "f:type": "4"}
    again = c.post(at("/diaries/pa/bowel"), data=form, headers={"Origin": ORIGIN})
    assert again.status_code == 422 and 'name="held" value="r-2"' in again.text and "r-2" in _book(fx).held  # still waiting, still being settled
    diaries.act(fx.data_root, "pa", BOWEL, {"action": ["remove"], "entry_id": [none.id]}, "desktop")
    assert c.post(at("/diaries/pa/bowel"), data=form, headers={"Origin": ORIGIN}).status_code == 303
    book = _book(fx)
    assert not book.held and [e.value("type") for e in book.of(BOWEL)] == ["4"]
    assert c.post(at("/diaries/pa/bowel"), data=form, headers={"Origin": ORIGIN}).status_code == 422  # a second press saves nothing
    assert len(_book(fx).entries) == 1


def test_a_waiting_day_with_none_can_be_saved_or_dismissed(fx):
    _send(fx, "r-1", "Bowel diary", {"Bowel: Stool type": TYPE_4})
    _send(fx, "r-2", "Bowel diary", {"Bowel: None that day?": ["No bowel movement that day"]})
    _send(fx, "r-3", "Bowel diary", {"Bowel: None that day?": ["No bowel movement that day"], "Bowel: Date": "2026-11-20"})
    c = _client(fx)
    assert "Save a day with none" in c.get(at("/diaries?profile=pa&diary=bowel")).text
    assert c.post(at("/diaries/pa/bowel"), data={"action": "dismiss", "held": "r-2"}, headers={"Origin": ORIGIN}).status_code == 303
    assert c.post(at("/diaries/pa/headache"), data={"action": "dismiss", "held": "r-3"}, headers={"Origin": ORIGIN}).status_code == 422  # another diary's
    c.post(at("/diaries/pa/bowel"), data={"action": "save", "held": "r-3", "none": "1", "at_date": "2026-11-19"}, headers={"Origin": ORIGIN})
    book = _book(fx)
    assert not book.held and [e.none for e in book.of(BOWEL)] == [False, True]


def test_the_same_entry_sent_twice_waits_and_can_be_saved_as_another(fx):
    _send(fx, "r-1", "Bowel diary", {})
    _send(fx, "r-2", "Bowel diary", {})
    assert "already on your list" in _book(fx).held["r-2"].reason
    form = {"action": ["save"], "held": ["r-2"], "at_date": ["2026-11-20"], "at_time": ["09:30"]}
    with pytest.raises(diaries.AlreadySaved):
        diaries.act(fx.data_root, "pa", BOWEL, form, "desktop")
    diaries.act(fx.data_root, "pa", BOWEL, form | {"again": ["1"]}, "desktop")
    assert len(_book(fx).entries) == 2 and not _book(fx).held


def test_one_computer_holding_what_the_other_saved_shows_it_once(fx):
    """The laptop hadn't synced the day with none yet, so it saved what the desktop holds."""
    _send(fx, "r-1", "Bowel diary", {"Bowel: None that day?": ["No bowel movement that day"]})
    _send(fx, "r-2", "Bowel diary", {})
    assert set(_book(fx).held) == {"r-2"}
    events.append(fx.data_root, "pa", "laptop", events.new(diaries.LOGGED, "2026-11-20T14:30:00Z", via="phone", response_id="r-2", diary="bowel", at="2026-11-20T09:30", answers=[]))
    assert not _book(fx).held


def test_what_was_settled_on_the_page_stands_over_the_other_computers_copy(fx):
    _send(fx, "r-1", "Bowel diary", {"Bowel: None that day?": ["No bowel movement that day"]})
    _send(fx, "r-2", "Bowel diary", {"Bowel: Stool type": "Option 1"})
    _send(fx, "r-3", "Bowel diary", {"Bowel: Time": "05:00"})
    [none] = _book(fx).of(BOWEL)
    diaries.act(fx.data_root, "pa", BOWEL, {"action": ["remove"], "entry_id": [none.id]}, "desktop")
    _, mine = diaries.act(fx.data_root, "pa", BOWEL, {"action": ["save"], "held": ["r-2"], "at_date": ["2026-11-20"], "at_time": ["08:00"], "f:type": ["3"]}, "desktop")
    diaries.act(fx.data_root, "pa", BOWEL, {"action": ["dismiss"], "held": ["r-3"]}, "desktop")
    for rid in ("r-2", "r-3"):  # the laptop's import, from before it had the day with none
        events.append(fx.data_root, "pa", "laptop", events.new(diaries.LOGGED, "2026-11-20T14:30:00Z", via="phone", response_id=rid, diary="bowel", at="2026-11-20T09:30", answers=[]))
    [e] = _book(fx).of(BOWEL)
    assert (e.id, e.at, e.value("type"), e.unread) == (mine, "2026-11-20T08:00", "3", ("Bowel: Stool type: Option 1",)) and not _book(fx).held
    diaries.act(fx.data_root, "pa", BOWEL, {"action": ["remove"], "entry_id": [mine]}, "desktop")
    assert not _book(fx).entries  # and Undo doesn't bring the laptop's back


def test_the_phone_queue_and_the_upkeep_page_point_to_what_waits(fx):
    from diagnoser.serve import upkeep

    _send(fx, "r-1", "Headache diary", {"Headache: Ended on": "2026-11-18"})
    _send(fx, "r-2", "Bowel diary", {"Bowel: Notes": "zindle soup"})
    c = _client(fx)
    found = c.post("/search", data={"q": "zindle soup", "profile": "pa"}, headers={"Origin": ORIGIN}).text
    assert "1 phone entry waits for you" in found and "from the phone" in found
    assert at("/diaries?profile=pa&amp;diary=headache#diary-held") in c.get("/phone?profile=pa").text
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    assert upkeep.read(state, fx.ctx.load())["/phone"].level == upkeep.WAITING


def test_a_waiting_entry_reaches_no_agent_and_no_identifier_is_kept(fx):
    run_rebuild(fx.ctx, fx.cfg)
    ask = "SELECT id, seq, kind FROM events ORDER BY id"
    before = query.run_query(fx.ctx.cache_db, ask, Scrubber([]))
    _send(fx, "r-1", "Bowel diary", {"Bowel: Date": OWNER, "Bowel: Notes": f"saw {OWNER}"})
    _send(fx, "r-2", "Bowel diary", {})
    diaries.act(fx.data_root, "pa", BOWEL, {"action": ["dismiss"], "held": ["r-1"]}, "desktop")
    files = "".join(p.read_text(encoding="utf-8") for p in (fx.data_root / "events").rglob("*.jsonl"))
    assert OWNER not in files
    run_rebuild(fx.ctx, fx.cfg)
    assert query.run_query(fx.ctx.cache_db, ask, Scrubber([])) == before
