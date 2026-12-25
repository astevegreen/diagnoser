"""An issue's body system, its history questions, an agent's clarifying questions, and how a differential reads them (owner, 10 Dec 2026)."""

import json
import sqlite3
from html import unescape

import pytest
from conftest import confirm_settings
from dx_scenario import ISSUE, TODAY, put, rebuild, scenario, stamp
from test_differential_record import submission
from test_issues import _client, _phone, _post

from diagnoser import clarify, evidence, events, history_form, issues, phone
from diagnoser import differential_record as rec
from diagnoser.errors import UserError
from diagnoser.fixtures import EMAIL, MRN, OWNER


@pytest.fixture
def dx(fx):
    scenario(fx)
    rebuild(fx)
    return fx


def bundle(fx):
    return evidence.context(fx.ctx.cache_db, fx.data_root, ISSUE, today=TODAY)


def _issue_id(fx, title, profile="pa"):
    return next(i["issue_id"] for i in issues.load(fx.data_root, profile).issues.values() if i["title"] == title)


def _create(c, fx, title="Upper belly ache", system="gut"):
    r = _post(c, {"action": "create", "title": title, "body_system": system})
    assert r.status_code == 303, r.text
    return _issue_id(fx, title)


def _asked(n=2):
    return [{"question": f"Synthetic question number {k}?", "why": f"separates synthetic finding {k} from another"} for k in range(1, n + 1)]


def _ask(fx, b=None, questions=None):
    data = {"context_hash": (b or bundle(fx))["context_hash"], "questions": questions or _asked()}
    return clarify.propose(fx.ctx.cache_db, fx.data_root, ISSUE, data, "desktop", today=TODAY)


# ---- the question sets ---------------------------------------------------------------------------


def test_every_history_question_has_a_unique_key_and_not_sure():
    keys = [q.key for q in history_form.COMMON] + [q.key for s in history_form.SYSTEMS for q in s.questions]
    assert len(keys) == len(set(keys)) == len(history_form.QUESTIONS)
    for q in history_form.QUESTIONS.values():
        assert issues._HISTORY_KEY.fullmatch(q.key) and q.text.endswith(("?", "…"))
        assert q.choices[-1] == history_form.NOT_SURE and len(set(q.choices)) == len(q.choices)
        assert all(len(c) <= history_form.ANSWER_MAX for c in q.choices)


def test_an_issue_without_a_body_system_gets_the_common_questions_and_the_joint_checkin():
    assert history_form.questions_for(None) == history_form.COMMON
    assert history_form.questions_for("gut")[len(history_form.COMMON):] == history_form.BY_KEY["gut"].questions
    assert history_form.checkin_system(None).key == history_form.LEGACY == "msk"
    assert history_form.checkin_system(None).stiffness and not history_form.checkin_system("gut").stiffness


def test_the_mind_and_the_whole_body_skip_where_in_the_body_and_only_skip_common_questions():
    common = {q.key for q in history_form.COMMON}
    for s in history_form.SYSTEMS:
        assert set(s.skip) <= common
    keys = [q.key for q in history_form.questions_for("mind")]
    assert "side" not in keys and "spread" not in keys and "start" in keys and "mind_high" in keys
    assert "side" in [q.key for q in history_form.questions_for("nerves")]
    skin = [q.key for q in history_form.questions_for("skin")]
    assert "spread" not in skin and "skin_spreading" in skin and "side" in skin


def test_the_crisis_line_follows_the_mind_system_or_an_answer_of_low_mood():
    no = {"gen_mood": {"answer": "no"}}
    assert history_form.crisis_for("mind", {}) == history_form.CRISIS == history_form.BY_KEY["mind"].crisis
    assert history_form.crisis_for("general", {}) is None and history_form.crisis_for("general", no) is None
    assert history_form.crisis_for("general", {"gen_mood": {"answer": "yes"}}) == history_form.CRISIS
    assert history_form.crisis_for(None, {"gen_mood": {"answer": "yes"}}) == history_form.CRISIS  # kept after a system change
    assert all(k in history_form.QUESTIONS and v in history_form.QUESTIONS[k].choices for k, v in history_form.CRISIS_ANSWERS.items())


def test_checkin_choices_merge_the_systems_each_once():
    merged = history_form.checkin_choices(["gut", None, "gut"])
    gut, msk = history_form.BY_KEY["gut"], history_form.BY_KEY["msk"]
    assert merged["character"] == [*msk.character, *(c for c in gut.character if c not in msk.character)]
    assert len(merged["triggers"]) == len(set(merged["triggers"]))


def test_a_body_system_label_maps_back_to_its_key():
    assert history_form.key_of_label("  stomach OR bowels ") == "gut"
    assert history_form.key_of_label("Stomach") is None and history_form.key_of_label(None) is None


def test_asked_questions_get_yes_no_and_not_sure_last():
    (a, b) = history_form.check_asked([
        {"question": "Is it worse after a meal?", "why": "meals"},
        {"question": "Where does it spread to?", "why": "spread", "term": "radiation", "choices": ["Not sure", "the back", "the shoulder"]},
    ])
    assert a == {"n": 1, "question": "Is it worse after a meal?", "choices": ["yes", "no", "not sure"], "why": "meals"}
    assert b["choices"] == ["the back", "the shoulder", "not sure"] and b["term"] == "radiation" and b["n"] == 2


@pytest.mark.parametrize("questions,match", [
    ([], "1 to 6"),
    (_asked(7), "1 to 6"),
    ([{"question": "Is it worse after a meal", "why": "x"}], "question mark"),
    ([{"question": "Is it worse after a meal?"}], "`why`"),
    ([{"question": "Is it worse after a meal?", "why": "x", "hint": "y"}], "a key"),
    ([{"question": "Is it worse after a meal?", "why": "x"}, {"question": "is it WORSE after a meal?", "why": "y"}], "repeats"),
    ([{"question": "Is it worse after a meal?", "why": "x", "choices": ["only one"]}], "2 to"),
    ([{"question": "Is it worse after a meal?", "why": "x", "choices": ["only one", "not sure"]}], "2 to"),
    ([{"question": "Is it worse after a meal?", "why": "x", "choices": [f"c{k}" for k in range(9)]}], "2 to 8 choices"),
    ([{"question": "Is it worse after a meal?", "why": "x", "choices": ["a", "A"]}], "repeats"),
    ([{"question": "Is it worse​ after a meal?", "why": "x"}], "control or invisible"),
])
def test_asked_questions_that_dont_fit_are_refused_by_number(questions, match):
    with pytest.raises(ValueError, match=match):
        history_form.check_asked(questions)


# ---- the page ------------------------------------------------------------------------------------


def test_an_issue_keeps_its_body_system_and_the_page_asks_its_questions(fx):
    c = _client(fx)
    iid = _create(c, fx)
    assert issues.load(fx.data_root, "pa").issues[("pa", iid)]["body_system"] == "gut"
    page = unescape(c.get("/issues", params={"profile": "pa"}).text)
    assert "What is it about?" in page and "Stomach or bowels" in page
    for q in history_form.questions_for("gut"):
        assert q.text in page and f'name="a:{q.key}"' in page
    assert "(dysphagia)" in page  # the clinical term beside its question
    assert 'data-chip-value="cramping"' in page and f'id="chk-{iid}-stiffness"' not in page  # a gut check-in: no stiffness


def test_a_mind_issue_shows_the_crisis_line_its_own_questions_and_no_side(fx):
    c = _client(fx)
    iid = _create(c, fx, "Low and on edge", "mind")
    page = unescape(c.get("/issues", params={"profile": "pa"}).text)
    assert history_form.BY_KEY["mind"].crisis in page and "988" in page
    assert 'name="a:mind_panic"' in page and "(hypomanic symptoms)" in page
    assert f'id="h-{iid}-side' not in page and 'data-chip-value="on edge"' in page
    _create(c, fx, "Upper belly ache", "gut")
    # Only on the mind issue. The crisis line, not "988": a random issue or event id can hold those digits.
    assert unescape(c.get("/issues", params={"profile": "pa"}).text).count(history_form.CRISIS) == 1


def test_a_whole_body_issue_answered_yes_to_low_mood_shows_the_crisis_line(fx):
    c = _client(fx)
    iid = _create(c, fx, "Tired all the time", "general")
    page = unescape(c.get("/issues", params={"profile": "pa"}).text)
    assert history_form.CRISIS not in page and "call your local emergency number now" in page  # the urgent-care line, above the history
    assert "msg=answers_saved" in _post(c, {"action": "answer", "issue_id": iid, "a:gen_mood": "yes"}).headers["location"]
    assert history_form.CRISIS in unescape(c.get("/issues", params={"profile": "pa"}).text)
    _post(c, {"action": "answer", "issue_id": iid, "a:gen_mood": "no"})
    assert history_form.CRISIS not in unescape(c.get("/issues", params={"profile": "pa"}).text)


def test_an_issue_without_a_body_system_keeps_the_joint_checkin_and_is_asked_to_pick_one(fx):
    c = _client(fx)
    iid = _create(c, fx, "Sore zindle", "")
    page = c.get("/issues", params={"profile": "pa"}).text
    assert f'id="chk-{iid}-stiffness"' in page and 'data-chip-value="stiff"' in page
    assert "Pick what this is about" in page
    assert 'name="a:msk_swelling"' not in page and 'name="a:side"' in page


def test_the_body_system_is_checked_and_can_be_changed(fx):
    c = _client(fx)
    r = _post(c, {"action": "create", "title": "Odd one", "body_system": "spleen"})
    assert r.status_code == 422 and "pick a body system" in r.text
    iid = _create(c, fx, "Odd one", "")
    assert _post(c, {"action": "update", "issue_id": iid, "title": "Odd one", "body_system": "skin"}).status_code == 303
    assert issues.load(fx.data_root, "pa").issues[("pa", iid)]["body_system"] == "skin"
    assert "msg=unchanged" in _post(c, {"action": "update", "issue_id": iid, "title": "Odd one"}).headers["location"]  # an older page
    assert issues.load(fx.data_root, "pa").issues[("pa", iid)]["body_system"] == "skin"


def test_answers_are_saved_once_changed_and_cleared(fx):
    c = _client(fx)
    iid = _create(c, fx)
    r = _post(c, {"action": "answer", "issue_id": iid, "a:side": "", "a:night": "no", "a:gut_foods": "yes", "d:gut_foods": "fried things"})
    assert "msg=answers_saved" in r.headers["location"]
    mine = issues.load(fx.data_root, "pa").answers[("pa", iid)]
    assert {k: (a["answer"], a["detail"]) for k, a in mine.items()} == {"night": ("no", None), "gut_foods": ("yes", "fried things")}
    assert mine["night"]["question"] == history_form.QUESTIONS["night"].text and mine["night"]["term"] == "nocturnal symptoms"
    again = {"action": "answer", "issue_id": iid, "a:night": "no", "a:gut_foods": "yes", "d:gut_foods": "fried things"}
    assert "msg=unchanged" in _post(c, again).headers["location"]
    assert "msg=answers_saved" in _post(c, again | {"a:night": ""}).headers["location"]
    assert set(issues.load(fx.data_root, "pa").answers[("pa", iid)]) == {"gut_foods"}
    assert len([e for _, e in events.read(fx.data_root, (issues.ANSWERED,), "pa")]) == 2
    page = c.get("/issues", params={"profile": "pa"}).text
    assert "History questions: 1 of" in page and 'value="fried things"' in page


@pytest.mark.parametrize("data,match", [
    ({"a:night": "sometimes"}, "isn't one of its question's choices"),
    ({"a:night": "", "d:gut_foods": "chips", "a:gut_foods": ""}, "pick an answer"),
    ({"a:gut_foods": "yes", "d:gut_foods": f"from {OWNER} {MRN}"}, "identifier"),
])
def test_an_answer_that_doesnt_fit_is_refused(fx, data, match):
    c = _client(fx)
    iid = _create(c, fx)
    r = _post(c, {"action": "answer", "issue_id": iid} | data)
    assert r.status_code == 422 and match in unescape(r.text)
    assert not events.read(fx.data_root, (issues.ANSWERED,), "pa")


def test_the_replay_skips_answers_that_dont_fit(fx):
    iid = "is-00000000000000d1"
    book = issues.replay([("pa", events.new(issues.REPORTED, "2026-01-01T00:00:00Z", issue_id=iid, issue="X", body_system="nope"))])
    assert book.issues[("pa", iid)]["body_system"] is None  # an unknown system is none
    for answers in ({}, {"Bad Key": {"question": "Q?", "answer": "yes"}}, {"night": {"answer": "yes"}},
                    {"ask-00000000000000ff/1": {"answer": "yes"}}, {"night": "yes"}):
        with pytest.raises(issues.Skip):
            book.check("pa", events.new(issues.ANSWERED, issue_id=iid, answers=answers))
    with pytest.raises(issues.Skip):
        book.check("pa", events.new(issues.ASKED, ask_id="ask-00000000000000c1", issue_id=iid, by="owner", questions=_asked(1)))


def test_the_replay_holds_clarify_answers_to_their_choices_and_to_a_set_aside(fx):
    iid, ask = "is-00000000000000d1", "ask-00000000000000c1"
    book = issues.replay([
        ("pa", events.new(issues.REPORTED, "2026-01-01T00:00:00Z", issue_id=iid, issue="X")),
        ("pa", events.new(issues.ASKED, "2026-01-02T00:00:00Z", ask_id=ask, issue_id=iid, by="agent", questions=history_form.check_asked(_asked(2)))),
        ("pa", events.new(issues.ANSWERED, "2026-01-03T00:00:00Z", issue_id=iid, answers={f"{ask}/1": {"answer": "yes"}})),
        ("pa", events.new(issues.ASK_DISMISSED, "2026-01-04T00:00:00Z", ask_id=ask, issue_id=iid)),
    ])
    for answers in ({f"{ask}/1": {"answer": "maybe"}}, {f"{ask}/2": {"answer": "no"}}):
        with pytest.raises(issues.Skip):
            book.check("pa", events.new(issues.ANSWERED, issue_id=iid, answers=answers))
    book.check("pa", events.new(issues.ANSWERED, issue_id=iid, answers={f"{ask}/1": {"answer": "no"}}))  # an answered one can change
    book.check("pa", events.new(issues.ANSWERED, issue_id=iid, answers={f"{ask}/2": {"answer": ""}}))


# ---- the clarifying questions --------------------------------------------------------------------


def test_an_agent_asks_the_owner_answers_on_the_page_and_the_bundle_cites_it(dx):
    token, ask_id, n = _ask(dx)
    assert (token, n) == ("pa", 2) and issues.ASK_ID.fullmatch(ask_id)
    c = _client(dx)
    page = unescape(c.get("/issues", params={"profile": "pa"}).text)
    assert "Questions about possible causes (differential): 2 waiting" in page and "Synthetic question number 1?" in page
    assert "Why the differential asks: separates synthetic finding 1 from another" in page
    r = _post(c, {"action": "answer", "issue_id": ISSUE, f"a:{ask_id}/1": "no", f"a:{ask_id}/2": "not sure", "a:night": "yes"})
    assert "msg=answers_saved" in r.headers["location"]
    rebuild(dx)
    h = bundle(dx)["history"]
    got = {a["key"]: (a["answer"], a["source"]) for a in h["answers"]}
    assert got == {f"{ask_id}/1": ("no", "clarify"), f"{ask_id}/2": ("not sure", "clarify"), "night": ("yes", "history")}
    assert all(a["ref"].startswith("issue_answers/") for a in h["answers"])
    assert h["open_questions"] == [] and "night" not in {q["key"] for q in h["not_answered"]}
    assert "never read it as a no" in h["note"]
    conn = sqlite3.connect(dx.ctx.cache_db)
    assert sorted(conn.execute("SELECT n, status FROM clarify_questions")) == [(1, "answered"), (2, "answered")]


def test_a_cited_answer_is_symptom_or_owner_statement_evidence(dx):
    put(dx, issues.ANSWERED, stamp(1, 7), issue_id=ISSUE, answers={"night": {"question": "Does it wake you at night?", "answer": "no"}})
    rebuild(dx)
    b = bundle(dx)
    ref = b["history"]["answers"][0]["ref"]
    out = submission(b)
    out["hypotheses"][0]["evidence"] += [{"direction": "against", "kind": "symptom", "ref": ref},
                                         {"direction": "against", "kind": "owner_statement", "ref": ref}]
    bad = json.loads(json.dumps(out))
    bad["hypotheses"][0]["evidence"][-1]["kind"] = "lab"
    with pytest.raises(UserError, match="the differential was not recorded"):
        rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, bad)
    run, _ = rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, out)
    conn = sqlite3.connect(dx.ctx.cache_db)
    assert conn.execute("SELECT COUNT(*) FROM hypothesis_evidence WHERE ref_table = 'issue_answers'").fetchone() == (2,)
    assert rec.evidence_date("issue_answers", b["history"]["answers"][0]) == stamp(1, 7)[:10]


def test_questions_waiting_or_set_aside_are_unknown_and_never_asked_again(dx):
    _, ask_id, _ = _ask(dx)
    rebuild(dx)
    b = bundle(dx)
    assert [q["n"] for q in b["history"]["open_questions"]] == [1, 2]
    assert "ref" not in json.dumps(b["history"]["open_questions"])  # not citable
    with pytest.raises(UserError, match="already waiting"):
        _ask(dx, b, [{"question": "Another synthetic question?", "why": "x"}])
    r = _post(_client(dx), {"action": "dismiss_ask", "issue_id": ISSUE, "ask_id": ask_id})
    assert "msg=ask_dismissed" in r.headers["location"]
    rebuild(dx)
    b = bundle(dx)
    assert [q["n"] for q in b["history"]["declined"]] == [1, 2] and not b["history"]["open_questions"]
    with pytest.raises(UserError, match="question 1 was asked before"):
        _ask(dx, b, [{"question": "synthetic question NUMBER 2?", "why": "x"}])
    assert "Questions about possible causes (differential)" not in _client(dx).get("/issues", params={"profile": "pa"}).text


def test_asking_needs_the_current_context_and_no_identifiers(dx):
    b = bundle(dx)
    with pytest.raises(UserError, match="context_hash"):
        _ask(dx, {"context_hash": "0" * 64})
    with pytest.raises(UserError, match="question 2 holds an identifier"):
        _ask(dx, b, [_asked(1)[0], {"question": f"Did {OWNER} see it?", "why": "x"}])
    with pytest.raises(UserError, match="only"):
        clarify.propose(dx.ctx.cache_db, dx.data_root, ISSUE, {"context_hash": b["context_hash"], "questions": _asked(1), "x": 1}, "desktop",
                        today=TODAY)
    _ask(dx, b)
    with pytest.raises(UserError, match="rebuild"):  # the ask is an event the cache lacks
        bundle(dx)


def test_the_cli_asks_once_the_settings_are_confirmed(dx, run, tmp_path):
    path = tmp_path / "questions.json"
    path.write_text(json.dumps({"context_hash": bundle(dx)["context_hash"], "questions": _asked(1)}), encoding="utf-8")
    code, out, err = run(dx.ctx, "clarify", ISSUE, str(path))
    assert code == 3 and not events.read(dx.data_root, (issues.ASKED,), "pa")  # the settings gate
    confirm_settings(dx)
    code, out, err = run(dx.ctx, "clarify", ISSUE, str(path))
    assert code == 0, err
    assert "Asked 1 question(s) under profile pa" in out and "Synthetic question" not in out


def test_an_older_cache_is_refused_until_rebuild(dx):
    conn = sqlite3.connect(dx.ctx.cache_db)
    conn.execute("UPDATE meta SET value = 'm1.4-lines' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    with pytest.raises(UserError, match="older version"):
        bundle(dx)
    rebuild(dx)
    assert bundle(dx)["history"]["answers"] == []


def test_the_bundle_and_cache_agree_on_the_layout():
    from diagnoser import rebuild as rb

    assert evidence.SCHEMA_VERSION == rb.SCHEMA_VERSION


# ---- the phone -----------------------------------------------------------------------------------


def test_a_phone_issue_takes_its_body_system_by_label(fx):
    _phone(fx, "r-700", "pa", "new_issue", {"issue": "Belly ache", "body_system": "Stomach or bowels", "body_site": "upper belly"})
    _phone(fx, "r-701", "pa", "new_issue", {"issue": "Odd thing", "body_system": "Spleen"})
    book = issues.load(fx.data_root, "pa")
    got = {i["title"]: (i["body_system"], i["body_site"]) for i in book.issues.values()}
    assert got == {"Belly ache": ("gut", "upper belly"), "Odd thing": (None, None)}


def test_form_choices_carry_the_body_systems_and_each_profiles_checkin_choices(fx):
    c = _client(fx)
    _create(c, fx)
    data = json.loads(phone.write_choices(fx.data_root).read_text(encoding="utf-8"))
    assert data["body_systems"] == [s.label for s in history_form.SYSTEMS]
    assert data["checkin"]["profiles"]["pa"] == history_form.checkin_choices(["gut"])
    assert EMAIL not in json.dumps(data)
