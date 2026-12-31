"""Safety rules: the drafts, the owner's decisions, and what an accepted red flag or signal does (safety_rules.py, safety_drafts.py).

Synthetic people and entries only. The drafts are the repo's own, unconfirmed until the owner accepts them."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from contextlib import closing

import pytest

from diagnoser import cli, events, evidence, issues, redflags, regimen, safety_drafts, signals, trends
from diagnoser import safety_rules as sf
from diagnoser.errors import UserError
from diagnoser.rebuild import build
from diagnoser.safety_drafts import DRAFTS, draft_hash, resolve, shown_messages

FLAGS = [d for d in DRAFTS if d.kind == sf.FLAG]
BY_ID = {d.draft_id: d for d in DRAFTS}
ISSUE, OTHER = "is-00000000000000a1", "is-00000000000000b1"
# One full set of answers per draft, for tests that don't look at the choice. Not a suggestion: the first of each.
FIRST = {d.draft_id: ({c.choice_id: c.options[0].option_id for c in d.choices}, {}) for d in DRAFTS}


def ev(kind, day, **fields):
    return events.new(kind, f"{day}T12:00:00Z", **fields)


def rule(rule_id, picks=None, numbers=None, earlier=False):
    return resolve(BY_ID[rule_id], picks or FIRST[rule_id][0], numbers or {}, earlier)


def accepted(r, day="2026-01-01"):
    return ev(sf.ACCEPTED, day, **r)


def issue(issue_id=ISSUE, title="Zindle", day="2025-12-01"):
    return ev(issues.REPORTED, day, issue_id=issue_id, issue=title)


def checkin(day, *signs, issue_id=ISSUE, **fields):
    return ev(issues.CHECKIN, day, issue_id=issue_id, local_date=day, signs=list(signs), **fields)


def drug(name, start, stop=None, item="it-00000000000000d1", ingredients=(), logged=None, precision="day", **dose):
    out = [ev(regimen.ADDED, logged or start, item_id=item, name=name, item_kind="rx", ingredients=list(ingredients)),
           ev(regimen.STARTED, logged or start, item_id=item, date=start, precision=precision, **dose)]
    return out + ([ev(regimen.STOPPED, logged or stop, item_id=item, date=stop, precision="day")] if stop else [])


def run(*evs, profile="pa"):
    flat = [e for x in evs for e in (x if isinstance(x, list) else [x])]
    return issues.replay([(profile, e) for e in sorted(flat, key=lambda e: e["ts"])])


def fired(book, profile="pa"):
    return [h["rule_id"] for h in book.open_hits(profile)]


# ---- the table ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("draft", DRAFTS, ids=lambda d: d.draft_id)
def test_every_draft_has_its_sources_and_a_message(draft):
    options = [o for c in draft.choices for o in c.options]
    for s in [*draft.sources, *(s for o in options for s in o.sources)]:
        assert s.url.startswith(("https://", "http://")) and 1990 < s.year <= 2026 and s.body and s.document
    assert draft.sources and draft.title and draft.condition and draft.limits
    texts = [c.message for c in draft.clauses] + ([draft.signal.effect] if draft.signal else [])
    texts += [draft.flare.unusual, draft.flare.change] if draft.flare else []
    assert texts and all(t.strip() for t in texts)
    assert all(o.sources for o in options), "an answer shows what stands behind it"


def test_ids_are_unique_and_the_boxes_are_all_read_by_a_rule():
    assert len(BY_ID) == len(DRAFTS)
    read = {k for d in DRAFTS for c in d.clauses for k in (*c.signs, *c.also, *c.unless)}
    assert read == set(sf.SIGNS)


def test_every_combination_of_answers_makes_a_rule_that_fits():
    for d in DRAFTS:
        combos = [{}]
        for c in d.choices:
            combos = [p | {c.choice_id: o.option_id} for p in combos for o in c.options]
        for picks in combos:
            r = resolve(d, picks, {c.choice_id: 3 for c in d.choices}, False)
            assert sf.check_rule(r) == r
            for text in [c["message"] for c in r["clauses"]] + ([r["signal"]["effect"]] if r["signal"] else []):
                assert text.strip() and "{" not in text and "[" not in text


def test_a_choice_left_open_or_a_number_not_given_is_refused():
    for d in DRAFTS:
        if d.choices:
            with pytest.raises(UserError, match="pick one answer"):
                resolve(d, {}, {}, False)
    d = BY_ID["sr-fq-tendon"]
    for n in ({}, {"window": 0}, {"window": 100}, {"window": True}):
        with pytest.raises(UserError, match="whole number from 1 to 99"):
            resolve(d, {"window": "weeks", "action": "help"}, n, False)


def test_a_question_that_does_not_apply_is_neither_needed_nor_kept():
    r = rule("sr-hot-joint", {"scope": "fever", "soon_fever": "now", "soon_nofever": "urgent"})
    assert r["picks"] == {"scope": "fever", "soon_fever": "now"} and [c["clause_id"] for c in r["clauses"]] == ["fever"]
    with pytest.raises(UserError, match="With no fever"):
        rule("sr-hot-joint", {"scope": "any", "soon_fever": "now"})


def test_what_the_page_shows_is_what_an_accepted_rule_says():
    d = BY_ID["sr-achilles"]
    for o in d.choices[0].options:
        [shown] = shown_messages(d, d.choices[0], o)
        assert shown["message"] == rule(d.draft_id, {"soon": o.option_id})["clauses"][0]["message"]
    assert shown_messages(d) == []
    assert [m["message"] for m in shown_messages(BY_ID["sr-calf-clot"])] == [rule("sr-calf-clot")["clauses"][0]["message"]]


def _texts(rule_id):
    """Every message a draft can end up showing, over all its picks."""
    d = BY_ID[rule_id]
    combos = [{}]
    for c in d.choices:
        combos = [p | {c.choice_id: o.option_id} for p in combos for o in c.options]
    return [c["message"] for p in combos for c in resolve(d, p, {c.choice_id: 3 for c in d.choices}, False)["clauses"]]


def test_no_message_is_less_urgent_than_its_sources():
    """The corrections of the 21 Dec 2026 source check (safety_drafts.READ_NOTE)."""
    neuro = {c["clause_id"]: c["message"] for c in rule("sr-neuro", {"scope": "softer"})["clauses"]}
    assert "Call 911 or go to a hospital" in neuro["numb_weak"] and "clinician" not in neuro["numb_weak"]
    for k in ("numb", "weak"):
        for sign in ("head, neck or back injury", "confusion", "loss of consciousness", "slurred speech", "a vision change", "trouble walking", "bladder"):
            assert sign in neuro[k].split("Otherwise")[0]
    assert "see a doctor immediately" in neuro["spine"] and "injury" not in neuro["spine"]
    assert "lost control of both bladder and bowel" in neuro["spine"].split("Call 911")[1]
    assert not any("happening now" in t or "is new" in t for t in _texts("sr-chest-pain"))
    for rule_id in ("sr-hot-joint", "sr-fq-tendon", "sr-fq-start", "sr-chest-pain", "sr-neuro"):
        assert not any("today" in t for t in _texts(rule_id)), rule_id


def test_wording_of_ours_is_shown_with_the_message_and_kept_on_acceptance():
    d = BY_ID["sr-fq-start"]
    for o in d.choices[0].options:
        [shown] = shown_messages(d, d.choices[0], o)
        assert shown["ours"] and shown["ours"] == rule(d.draft_id, {"ask": o.option_id})["clauses"][0]["ours"]
    assert "no page that was read says it" in rule("sr-signal-biotin")["signal"]["ours"]


def test_a_source_that_is_unconfirmed_keeps_its_mark():
    every = {s.url: s for d in DRAFTS for s in (*d.sources, *(x for c in d.choices for o in c.options for x in o.sources))}
    by_tool = {u for u, s in every.items() if "tool that summarises" in s.mark}
    assert len(by_tool) == 8  # CDC and the American Heart Association twice each, the 2006 guideline, Cleveland Clinic; Hui and NHSRplotthedots
    assert any(s["mark"] for s in rule("sr-calf-clot")["sources"])


# ---- off until accepted -----------------------------------------------------------------------------------------------


def test_nothing_runs_until_it_is_accepted():
    assert redflags.RULES == () and signals.TABLE == ()
    book = run(issue(), drug("Ciprofloxacin", "2026-02-01"), checkin("2026-02-02", *sf.SIGNS))
    assert book.hits == [] and issues.safety_model(book, "pa")["in_force"] == 0


def test_no_cli_command_writes_a_decision():
    text = open(cli.__file__, encoding="utf-8").read()
    assert "safety" not in text


# ---- each trigger: one that fires, one just short ---------------------------------------------------------------------------

BOTH = {"scope": "any", "soon_fever": "now", "soon_nofever": "urgent"}
CASES = [
    ("sr-achilles", {"soon": "today"}, ("achilles_pop",), ["rupture"]),
    ("sr-achilles", {"soon": "now"}, ("achilles_push",), ["rupture"]),
    ("sr-achilles", {"soon": "now"}, ("tendon_new",), []),
    ("sr-calf-clot", None, ("calf_swollen",), ["clot"]),
    ("sr-calf-clot", None, ("achilles_pop", "fever"), []),
    ("sr-chest-pain", {"scope": "any", "returns": "call"}, ("chest_pain",), ["any"]),
    ("sr-chest-pain", {"scope": "any", "returns": "call"}, ("chest_spread",), ["any"]),
    ("sr-chest-pain", {"scope": "any", "returns": "call"}, ("fever",), []),
    ("sr-chest-pain", {"scope": "features"}, ("chest_pain",), []),
    *[("sr-chest-pain", {"scope": "features"}, (k,), ["features"]) for k in ("chest_crushing", "chest_spread", "chest_with", "chest_sudden")],
    ("sr-chest-pain", {"scope": "both", "returns": "clinician"}, ("chest_pain",), ["plain"]),
    ("sr-chest-pain", {"scope": "both", "returns": "clinician"}, ("chest_pain", "chest_with"), ["features"]),
    *[("sr-neuro", {"scope": "urgent"}, (k,), ["stroke"])
      for k in ("sudden_numb", "sudden_speech", "sudden_vision", "sudden_balance", "sudden_headache")],
    ("sr-neuro", {"scope": "urgent"}, ("bladder_bowel",), ["spine"]),
    ("sr-neuro", {"scope": "urgent"}, ("numb_new",), []),
    ("sr-neuro", {"scope": "urgent"}, ("saddle_numb",), ["spine"]),
    ("sr-neuro", {"scope": "urgent"}, ("numb_new", "weak_new"), []),
    ("sr-neuro", {"scope": "softer"}, ("numb_new",), ["numb"]),
    ("sr-neuro", {"scope": "softer"}, ("weak_new",), ["weak"]),
    ("sr-neuro", {"scope": "softer"}, ("numb_new", "weak_new"), ["numb_weak"]),
    ("sr-neuro", {"scope": "softer"}, ("numb_new", "weak_new", "saddle_numb"), ["spine"]),
    ("sr-neuro", {"scope": "softer"}, ("numb_new", "sudden_numb"), ["stroke"]),
    ("sr-hot-joint", {"scope": "fever", "soon_fever": "now"}, ("joint_hot", "fever"), ["fever"]),
    ("sr-hot-joint", {"scope": "fever", "soon_fever": "now"}, ("joint_hot",), []),
    ("sr-hot-joint", BOTH, ("joint_hot",), ["nofever"]),
    ("sr-hot-joint", BOTH, ("joint_hot", "fever"), ["fever"]),
    ("sr-hot-joint", BOTH, ("fever",), []),
]


@pytest.mark.parametrize("rule_id,picks,signs,clauses", CASES)
def test_the_boxes_that_trip_a_rule(rule_id, picks, signs, clauses):
    r = rule(rule_id, picks)
    book = run(issue(), accepted(r), checkin("2026-02-02", *signs))
    assert fired(book) == [f"{rule_id}.{c}" for c in clauses]
    by_id = {c["clause_id"]: c["message"] for c in r["clauses"]}
    assert [h["banner"] for h in book.hits] == [by_id[c] for c in clauses]
    assert all(h["issue_id"] == ISSUE for h in book.hits)


def test_two_urgencies_for_a_hot_joint():
    r = {c["clause_id"]: c["message"] for c in rule("sr-hot-joint", BOTH)["clauses"]}
    assert "care right away." in r["fever"] and "urgent doctor's appointment." in r["nofever"]


def test_typed_words_never_trip_a_rule():
    rules = [accepted(rule(d.draft_id)) for d in FLAGS]
    words = "no chest pain, sudden numb left arm, popped my achilles, knee hot and swollen, fever 103"
    book = run(issue(title="Chest pain"), *rules, drug("Cipro", "2026-02-01"),
               checkin("2026-02-02", severity=9, character=words, notes=words, triggers=words))
    assert book.hits == []


@pytest.mark.parametrize("picks,numbers,day,fires", [
    ({"window": "during"}, {}, "2026-02-09", True),
    ({"window": "during"}, {}, "2026-02-10", False),  # the stop date is the first day no longer taken
    ({"window": "weeks"}, {"window": 2}, "2026-02-24", True),
    ({"window": "weeks"}, {"window": 2}, "2026-02-25", False),
    ({"window": "months"}, {"window": 3}, "2026-05-10", True),
    ({"window": "months"}, {"window": 3}, "2026-05-11", False),
    ({"window": "months"}, {"window": 3}, "2026-01-31", False),  # before the course
])
def test_the_antibiotic_window(picks, numbers, day, fires):
    r = rule("sr-fq-tendon", picks | {"action": "help"}, numbers)
    book = run(issue(), accepted(r), drug("Ciprofloxacin 500 mg tablet", "2026-02-01", "2026-02-10"), checkin(day, "tendon_new"))
    assert fired(book) == (["sr-fq-tendon.tendon"] if fires else [])


@pytest.mark.parametrize("name,ingredients,fires", [
    ("Levaquin", (), True), ("Eardrops", ("ofloxacin",), True), ("CIPRO", (), True),
    ("Amoxicillin", ("amoxicillin",), False), ("Ciprofibrate", (), False),
])
def test_which_medicines_count_as_a_fluoroquinolone(name, ingredients, fires):
    r = rule("sr-fq-tendon", {"window": "during", "action": "prescriber"})
    book = run(issue(), accepted(r), drug(name, "2026-02-01", ingredients=ingredients), checkin("2026-02-03", "tendon_new"))
    assert bool(book.hits) is fires
    assert not run(issue(), accepted(r), drug(name, "2026-02-01", ingredients=ingredients), checkin("2026-02-03", "fever")).hits


def test_a_stop_known_to_the_month_counts_to_its_end():
    log = regimen.Log()
    for e in drug("Cipro", "2026-02", precision="month"):
        log.apply("pa", e)
    log.apply("pa", ev(regimen.STOPPED, "2026-04-01", item_id="it-00000000000000d1", date="2026-03", precision="month"))
    near = [sf.taken_near(log, "pa", ("Cipro",), d, None) for d in ("2026-01-31", "2026-02-01", "2026-03-30", "2026-03-31")]
    assert near == [False, True, True, False]


def test_starting_the_antibiotic_on_an_open_tendon_issue():
    r = accepted(rule("sr-fq-start"))
    tendon = checkin("2026-02-01", "tendon_new")
    assert fired(run(issue(), r, tendon, drug("Cipro", "2026-02-05"))) == ["sr-fq-start.start"]
    assert fired(run(issue(), r, checkin("2026-02-01", "fever"), drug("Cipro", "2026-02-05"))) == []
    assert fired(run(issue(), r, tendon, drug("Amoxicillin", "2026-02-05"))) == []
    closed = ev(issues.CLOSED, "2026-02-03", issue_id=ISSUE)
    assert fired(run(issue(), r, tendon, closed, drug("Cipro", "2026-02-05"))) == []
    two = run(issue(), issue(OTHER, "Vorple"), r, tendon, drug("Cipro", "2026-02-05"))
    assert [h["issue_id"] for h in two.hits] == [ISSUE]


def start_fixed(start, day, precision="day", item="it-00000000000000d1"):
    return ev(regimen.START_CORRECTED, day, item_id=item, date=start, precision=precision)


TENDON = {"window": "during", "action": "help"}


@pytest.mark.parametrize("start,precision,fires", [
    ("2026-02-05", "day", True), ("2026-02-06", "day", False), ("2026-02", "month", True), (None, "unknown", True),
])
def test_a_corrected_start_date_reads_the_checkins_again(start, precision, fires):
    """The antibiotic was logged with a first day after the check-in; what counts is whether the corrected one covers it."""
    evs = (issue(), accepted(rule("sr-fq-tendon", TENDON)), checkin("2026-02-05", "tendon_new"), drug("Cipro", "2026-02-10"))
    assert fired(run(*evs)) == []
    book = run(*evs, start_fixed(start, "2026-02-20", precision))
    assert fired(book) == (["sr-fq-tendon.tendon"] if fires else [])
    assert [(h["trigger"], h["ts"][:10], h["issue_id"]) for h in book.hits] == ([("checkin", "2026-02-05", ISSUE)] if fires else [])


def test_a_corrected_start_date_raises_only_what_asks_about_that_medicine():
    fq, calf = accepted(rule("sr-fq-tendon", TENDON)), accepted(rule("sr-calf-clot"))
    other = "it-00000000000000d2"
    evs = (issue(), checkin("2025-12-20", "tendon_new"), fq, calf, checkin("2026-02-05", "tendon_new"), drug("Cipro", "2026-02-10"),
           drug("Amoxicillin", "2026-02-10", item=other))
    assert fired(run(*evs, start_fixed("2026-02-01", "2026-02-20", item=other))) == []
    book = run(*evs, start_fixed("2025-12-01", "2026-02-20"))
    assert [h["ts"][:10] for h in book.hits] == ["2026-02-05"], "the check-in before the rule was accepted stays unread"
    earlier = accepted(rule("sr-fq-tendon", TENDON, earlier=True))
    book = run(issue(), checkin("2025-12-20", "tendon_new"), earlier, drug("Cipro", "2026-02-10"), start_fixed("2025-12-01", "2026-02-20"))
    assert [h["ts"][:10] for h in book.hits] == ["2025-12-20"]


def test_a_corrected_start_date_never_takes_a_banner_away_or_brings_an_acknowledged_one_back():
    evs = [issue(), accepted(rule("sr-fq-tendon", TENDON)), drug("Cipro", "2026-02-01"), checkin("2026-02-05", "tendon_new")]
    [hit] = run(*evs).open_hits("pa")
    later = start_fixed("2026-02-10", "2026-02-20")
    assert [h["key"] for h in run(*evs, later).open_hits("pa")] == [hit["key"]]
    ack = ev(redflags.ACK, "2026-02-06", key=hit["key"])
    book = run(*evs, ack, later, start_fixed("2026-02-02", "2026-02-21"))
    assert len(book.hits) == 1 and book.open_hits("pa") == []


def test_a_corrected_start_date_reads_waiting_checkins_and_leaves_other_people_and_removed_ones_alone():
    r = accepted(rule("sr-fq-tendon", TENDON))
    waiting = ev(issues.CHECKIN, "2026-02-05", issue_id=None, issue="Vorple", local_date="2026-02-05", signs=["tendon_new"])
    fix = start_fixed("2026-02-01", "2026-02-20")
    assert fired(run(r, waiting, drug("Cipro", "2026-02-10"), fix)) == ["sr-fq-tendon.tendon"]
    tick = checkin("2026-02-05", "tendon_new")
    gone = ev(issues.CHECKIN_RETRACTED, "2026-02-12", checkin_id=tick["id"])
    evs = (issue(), r, tick, drug("Cipro", "2026-02-10"), gone, fix)
    assert fired(run(*evs)) == []
    assert fired(run(*evs, ev(issues.CHECKIN_RESTORED, "2026-02-21", checkin_id=tick["id"]))) == ["sr-fq-tendon.tendon"]
    mine = [issue(), r, tick]
    pairs = [("pa", e) for e in mine] + [("pb", e) for e in [*drug("Cipro", "2026-02-10"), fix]]
    assert issues.replay(sorted(pairs, key=lambda x: x[1]["ts"])).hits == []


def test_a_corrected_start_date_moves_the_course_being_taken_now():
    """Stopped and started again: only the second course's first day is corrected, and never to before the first one's end."""
    again = ev(regimen.STARTED, "2026-02-20", item_id="it-00000000000000d1", date="2026-02-20", precision="day")
    evs = (issue(), accepted(rule("sr-fq-tendon", TENDON)), drug("Cipro", "2026-01-10", "2026-01-20"), checkin("2026-02-05", "tendon_new"), again)
    assert fired(run(*evs)) == []
    assert fired(run(*evs, start_fixed("2026-02-01", "2026-02-25"))) == ["sr-fq-tendon.tendon"]
    assert fired(run(*evs, start_fixed("2026-01-15", "2026-02-25"))) == []


CIPRO = "it-00000000000000d1"


def at(kind, ts, **fields):
    return events.new(kind, ts, item_id=CIPRO, **fields)


def plan(ts, *ranges):
    return at(regimen.PLANNED, ts, ranges=[{"from": a, "to": b} for a, b in ranges])


@pytest.mark.parametrize("start,precision,fires", [
    ("2026-02-05", "day", True), ("2026-02-06", "day", False), ("2026-02", "month", True), (None, "unknown", True),
])
def test_a_medicine_added_late_reads_the_checkins_made_while_it_was_taken(start, precision, fires):
    evs = (issue(), accepted(rule("sr-fq-tendon", TENDON)), checkin("2026-02-05", "tendon_new"))
    book = run(*evs, drug("Cipro", start, logged="2026-02-20", precision=precision))
    assert [(h["trigger"], h["ts"][:10], h["issue_id"]) for h in book.hits] == ([("checkin", "2026-02-05", ISSUE)] if fires else [])
    assert run(*evs, drug("Amoxicillin", "2026-02-01", logged="2026-02-20")).hits == []


def test_a_medicine_started_again_with_a_past_date_reads_the_checkins_again():
    evs = (issue(), accepted(rule("sr-fq-tendon", TENDON)), drug("Cipro", "2026-01-10", "2026-01-20"), checkin("2026-02-05", "tendon_new"))
    assert fired(run(*evs)) == []
    for start, fires in (("2026-02-01", True), ("2026-02-06", False)):
        again = at(regimen.STARTED, "2026-02-20T12:00:00Z", date=start, precision="day")
        assert fired(run(*evs, again)) == (["sr-fq-tendon.tendon"] if fires else [])


def test_changed_and_cleared_planned_dates_read_the_checkins_again():
    evs = (issue(), accepted(rule("sr-fq-tendon", TENDON)), drug("Cipro", "2026-01-10"), plan("2026-01-10T12:00:01Z", ("2026-01-10", "2026-01-20")),
           checkin("2026-02-05", "tendon_new"))
    assert fired(run(*evs)) == []
    assert fired(run(*evs, plan("2026-02-20T12:00:00Z", ("2026-01-10", "2026-02-04")))) == []
    assert fired(run(*evs, plan("2026-02-20T12:00:00Z", ("2026-01-10", "2026-01-20"), ("2026-02-05", "2026-02-10")))) == ["sr-fq-tendon.tendon"]
    assert fired(run(*evs, plan("2026-02-20T12:00:00Z"))) == ["sr-fq-tendon.tendon"]


def cipro_saved(how, last, **save):
    """The start and its stop, or its planned dates, as one form saves them: separate entries, a second apart."""
    end = "2026-02-20T12:01:01Z"
    return [at(regimen.ADDED, "2026-02-20T12:00:59Z", name="Cipro", item_kind="rx", ingredients=[], **save),
            at(regimen.STARTED, "2026-02-20T12:01:00Z", date="2026-01-10", precision="day", **save),
            (at(regimen.STOPPED, end, date=last, precision="day") if how == "stop" else plan(end, ("2026-01-10", last))) | save]


@pytest.mark.parametrize("save", [{"save_id": "sv-1"}, {}], ids=["marked", "from before saves were marked"])
@pytest.mark.parametrize("last,fires", [("2026-01-20", False), ("2026-02-10", True)])
@pytest.mark.parametrize("how", ["stop", "plan"])
def test_a_course_saved_with_its_end_is_never_read_as_still_being_taken(how, last, fires, save):
    evs = [issue(), accepted(rule("sr-fq-tendon", TENDON)), checkin("2026-02-05", "tendon_new")]
    saved, want = cipro_saved(how, last, **save), ["sr-fq-tendon.tendon"] if fires else []
    assert fired(run(*evs, saved)) == want
    # Whatever sorts between the start and its end, or comes right after, doesn't change what the save is read as: a
    # check-in from another machine, and another person's entries.
    between = checkin("2026-02-20", "tendon_new") | {"ts": "2026-02-20T12:01:00Z"}
    after = checkin("2026-02-20", "fever") | {"ts": "2026-02-20T12:01:01Z"}
    assert fired(run(*evs, saved[:2], between, saved[2], after)) == want
    theirs = [("pb", issue(OTHER, "Vorple") | {"ts": e["ts"]}) for e in saved] + [("pb", e) for e in cipro_saved(how, "2026-02-10", **save)]
    both = [("pa", e) for e in evs] + [x for pair in zip([("pa", e) for e in saved], theirs, strict=False) for x in pair] + theirs[3:]
    book = issues.replay(sorted(both, key=lambda x: x[1]["ts"]))
    assert fired(book) == want and fired(book, "pb") == []


@pytest.mark.parametrize("second", [
    at(regimen.STOPPED, "2026-02-20T12:01:01Z", date="2026-01-20", precision="day", save_id="sv-2"),
    plan("2026-02-20T12:01:01Z", ("2026-01-10", "2026-01-20")) | {"save_id": "sv-2"},
    start_fixed("2026-02-06", "2026-02-20") | {"ts": "2026-02-20T12:01:01Z", "save_id": "sv-2"},
], ids=["stop", "plan", "corrected start"])
def test_another_save_a_second_later_never_takes_the_banner_away(second):
    """A clock ahead of this machine's makes every save one second later than the last, however long there was between them."""
    evs = (issue(), accepted(rule("sr-fq-tendon", TENDON)), checkin("2026-02-05", "tendon_new"))
    first = cipro_saved("stop", "2026-01-20", save_id="sv-1")[:2]
    assert fired(run(*evs, first)) == fired(run(*evs, first, second)) == ["sr-fq-tendon.tendon"]


def test_a_restart_with_no_date_may_have_been_taken_on_any_earlier_day():
    """The cautious reading, before the last course too: a limit at the last stop hid days a vague or later entry logged."""
    evs = (issue(), accepted(rule("sr-fq-tendon", TENDON)), checkin("2026-01-10", "tendon_new"), drug("Cipro", "2026-01-20", "2026-01-30"))
    assert run(*evs).hits == []
    again = at(regimen.STARTED, "2026-02-20T12:00:00Z", precision="unknown")
    assert [h["ts"][:10] for h in run(*evs, again).hits] == ["2026-01-10"]


@pytest.mark.parametrize("earlier", [
    [at(regimen.CHANGED, "2026-04-01T12:00:00Z", date="2026-03-10", precision="day", dose_amount=5)],
    [at(regimen.STOPPED, "2026-04-01T12:00:00Z", date="2026-03-10", precision="day"),
     at(regimen.STARTED, "2026-04-02T12:00:00Z", precision="unknown")],
], ids=["dose change", "another course"])
def test_a_vague_stop_never_hides_a_restart_with_an_exact_date(earlier):
    """The log takes the restart, as "2026" can mean 1 January; a later exact day before that stop doesn't rule it out."""
    evs = (issue(), accepted(rule("sr-fq-tendon", TENDON)), checkin("2026-01-07", "tendon_new"), drug("Cipro", "2026-03-01", logged="2026-03-15"),
           earlier, at(regimen.STOPPED, "2026-05-01T12:00:00Z", date="2026", precision="year"))
    again = at(regimen.STARTED, "2026-05-02T12:00:00Z", date="2026-01-05", precision="day")
    assert [h["ts"][:10] for h in run(*evs, again).hits] == ["2026-01-07"]


def test_a_stop_saved_later_leaves_the_banner_until_it_is_acknowledged():
    evs = [issue(), accepted(rule("sr-fq-tendon", TENDON)), checkin("2026-02-05", "tendon_new"), *drug("Cipro", "2026-01-10", logged="2026-02-20")]
    stop = at(regimen.STOPPED, "2026-02-20T12:00:30Z", date="2026-01-20", precision="day")
    [hit] = run(*evs, stop).open_hits("pa")
    ack = ev(redflags.ACK, "2026-02-21", key=hit["key"])
    again = run(*evs, stop, ack, at(regimen.STARTED, "2026-02-22T12:00:00Z", date="2026-02-01", precision="day"))
    assert len(again.hits) == 1 and again.open_hits("pa") == [], "an acknowledged banner stays acknowledged"


def test_a_late_medicine_reads_only_its_own_persons_checkins_that_are_still_there():
    r, tick = accepted(rule("sr-fq-tendon", TENDON)), checkin("2026-02-05", "tendon_new")
    late = drug("Cipro", "2026-02-01", logged="2026-02-20")
    gone = ev(issues.CHECKIN_RETRACTED, "2026-02-12", checkin_id=tick["id"])
    assert fired(run(issue(), r, tick, gone, late)) == []
    assert fired(run(issue(), r, tick, late, ev(issues.CHECKIN_RETRACTED, "2026-02-21", checkin_id=tick["id"]))) == []
    pairs = [("pa", e) for e in (issue(), r, tick)] + [("pb", e) for e in late]
    assert issues.replay(sorted(pairs, key=lambda x: x[1]["ts"])).hits == []


def test_an_entry_with_a_time_that_cannot_be_read_still_reads_the_checkins():
    evs = (issue(), accepted(rule("sr-fq-tendon", TENDON)), checkin("2026-02-05", "tendon_new"))
    late = [e | {"ts": "zindle"} for e in drug("Cipro", "2026-02-01", logged="2026-02-20")]
    assert fired(run(*evs, late)) == ["sr-fq-tendon.tendon"]


# ---- which entries, and what stays --------------------------------------------------------------------------------------


@pytest.mark.parametrize("earlier,days", [(False, ["2026-02-02"]), (True, ["2025-12-20", "2026-02-02"])])
def test_the_owner_says_whether_earlier_entries_count(earlier, days):
    book = run(issue(), checkin("2025-12-20", "calf_swollen"), accepted(rule("sr-calf-clot", earlier=earlier)), checkin("2026-02-02", "calf_swollen"))
    assert [h["ts"][:10] for h in book.hits] == days


def test_an_earlier_medicine_start_counts_only_when_asked():
    old = [issue(), checkin("2025-12-10", "tendon_new"), *drug("Cipro", "2025-12-20")]
    assert fired(run(*old, accepted(rule("sr-fq-start")))) == []
    assert fired(run(*old, accepted(rule("sr-fq-start", earlier=True)))) == ["sr-fq-start.start"]


def test_a_withdrawn_rule_raises_nothing_new_and_keeps_its_open_banner():
    book = run(issue(), accepted(rule("sr-calf-clot")), checkin("2026-02-02", "calf_swollen"), ev(sf.WITHDRAWN, "2026-02-03", rule_id="sr-calf-clot"),
               checkin("2026-02-04", "calf_swollen"))
    [hit] = book.open_hits("pa")
    assert hit["ts"][:10] == "2026-02-02" and hit["banner"] == rule("sr-calf-clot")["clauses"][0]["message"]


def test_a_replaced_rule_keeps_what_was_acknowledged_and_words_new_banners():
    first, second = rule("sr-achilles", {"soon": "today"}), rule("sr-achilles", {"soon": "now"}, earlier=True)
    evs = [issue(), accepted(first), checkin("2026-02-02", "achilles_pop")]
    [hit] = run(*evs).hits
    ack = ev(redflags.ACK, "2026-02-03", key=hit["key"])
    book = run(*evs, ack, accepted(second, "2026-02-04"), checkin("2026-02-05", "achilles_pop"))
    assert len(book.hits) == 2 and book.acknowledged(book.hits[0])
    [now] = book.open_hits("pa")
    assert "right away" in now["banner"] and "today" in book.hits[0]["banner"]


def test_a_removed_checkin_takes_its_banner_along_and_brings_it_back():
    c = checkin("2026-02-02", "calf_swollen")
    evs = [issue(), accepted(rule("sr-calf-clot")), c, ev(issues.CHECKIN_RETRACTED, "2026-02-03", checkin_id=c["id"])]
    assert run(*evs).hits == []
    assert fired(run(*evs, ev(issues.CHECKIN_RESTORED, "2026-02-04", checkin_id=c["id"]))) == ["sr-calf-clot.clot"]


def test_a_medicine_start_follows_the_checkins_it_was_raised_for():
    """Live and on a later "earlier entries too", removed boxes raise nothing and restored ones count again."""
    tick, again = checkin("2026-02-01", "tendon_new"), checkin("2026-02-02", "achilles_pop")
    start = drug("Cipro", "2026-02-05")
    live, late = accepted(rule("sr-fq-start")), accepted(rule("sr-fq-start", earlier=True), "2026-03-01")

    def out(c, day):
        return ev(issues.CHECKIN_RETRACTED, day, checkin_id=c["id"])

    def back(c, day):
        return ev(issues.CHECKIN_RESTORED, day, checkin_id=c["id"])

    hit = ["sr-fq-start.start"]
    for r in (live, late):
        base = (issue(), r, tick)
        assert fired(run(*base, start)) == hit
        assert fired(run(*base, start, out(tick, "2026-02-06"))) == []
        assert fired(run(*base, start, out(tick, "2026-02-06"), back(tick, "2026-02-07"))) == hit
        assert fired(run(*base, out(tick, "2026-02-03"), start)) == []
        assert fired(run(*base, out(tick, "2026-02-03"), start, back(tick, "2026-02-07"))) == hit
        assert fired(run(*base, again, start, out(tick, "2026-02-06"))) == hit  # another check-in still has a tendon box
        both = (*base, again, start, out(tick, "2026-02-06"), out(again, "2026-02-07"))
        assert fired(run(*both)) == []
        assert fired(run(*both, back(tick, "2026-02-08"), back(again, "2026-02-09"))) == hit
    assert fired(run(issue(), live, start, checkin("2026-02-06", "tendon_new"))) == []  # ticked after the start


def test_a_start_that_was_taken_back_raises_nothing_more():
    tick = checkin("2025-12-10", "tendon_new")
    start = drug("Zorplex", "2025-12-20")
    mistake = ev(regimen.ENTRY_UNDONE, "2025-12-21", item_id=start[1]["item_id"], entry_id=start[1]["id"])
    late = accepted(rule("sr-fq-start", earlier=True), "2026-01-05")
    named = ev(regimen.RENAMED, "2026-01-06", item_id=start[1]["item_id"], name="Cipro", ingredients=["Ciprofloxacin"])
    called = drug("Cipro", "2025-12-20", item="it-00000000000000d2")
    gone = ev(regimen.ENTRY_UNDONE, "2025-12-21", item_id=called[1]["item_id"], entry_id=called[1]["id"])
    hit = ["sr-fq-start.start"]

    # a rule accepted later that reads earlier entries too
    assert fired(run(issue(), tick, called, late)) == hit and fired(run(issue(), tick, called, gone, late)) == []
    # a check-in made before the start and put back after it was taken back
    live = accepted(rule("sr-fq-start"), "2025-12-02")
    out, back = ev(issues.CHECKIN_RETRACTED, "2025-12-15", checkin_id=tick["id"]), ev(issues.CHECKIN_RESTORED, "2025-12-25", checkin_id=tick["id"])
    assert fired(run(issue(), live, tick, out, called, back)) == hit and fired(run(issue(), live, tick, out, called, gone, back)) == []
    # a corrected name that a rule knows
    assert fired(run(issue(), live, tick, start, named)) == hit and fired(run(issue(), live, tick, start, mistake, named)) == []


def test_what_a_start_raised_before_it_was_taken_back_stays_and_a_new_start_counts():
    start = drug("Cipro", "2025-12-20")
    evs = [issue(), accepted(rule("sr-fq-start"), "2025-12-02"), checkin("2025-12-10", "tendon_new"), start,
           ev(regimen.ENTRY_UNDONE, "2025-12-21", item_id=start[1]["item_id"], entry_id=start[1]["id"])]
    assert fired(run(*evs)) == ["sr-fq-start.start"]
    again = ev(regimen.STARTED, "2025-12-22", item_id=start[1]["item_id"], date="2025-12-22", precision="day")
    assert [h["event_id"] for h in run(*evs, again).hits] == [start[1]["id"], again["id"]]


def test_an_open_start_banner_of_a_withdrawn_rule_still_follows_its_checkin():
    tick = checkin("2026-02-01", "tendon_new")
    evs = (issue(), accepted(rule("sr-fq-start")), tick, drug("Cipro", "2026-02-05"), ev(sf.WITHDRAWN, "2026-02-06", rule_id="sr-fq-start"))
    assert fired(run(*evs)) == ["sr-fq-start.start"]
    assert fired(run(*evs, ev(issues.CHECKIN_RETRACTED, "2026-02-07", checkin_id=tick["id"]))) == []


def test_a_trigger_without_a_window_key_reads_as_while_taking_it():
    r = rule("sr-fq-tendon", {"window": "during", "action": "help"})
    r = r | {"clauses": [{k: v for k, v in c.items() if k != "window"} for c in r["clauses"]]}
    assert fired(run(issue(), accepted(r), drug("Cipro", "2026-02-01"), checkin("2026-02-02", "tendon_new"))) == ["sr-fq-tendon.tendon"]


def test_a_waiting_checkin_moves_its_banner_to_the_issue_that_claims_it():
    c = ev(issues.CHECKIN, "2026-02-02", issue="Zindle", signs=["calf_swollen"])
    before = run(accepted(rule("sr-calf-clot")), c)
    assert [h["issue_id"] for h in before.hits] == [None]
    assert [h["issue_id"] for h in run(accepted(rule("sr-calf-clot")), c, issue(day="2026-02-03")).hits] == [ISSUE]


def test_two_people_are_kept_apart():
    r = accepted(rule("sr-calf-clot"))
    evs = [("pa", issue()), ("pb", issue()), ("pa", r), ("pa", checkin("2026-02-02", "calf_swollen")), ("pb", checkin("2026-02-02", "calf_swollen"))]
    book = issues.replay(evs)
    assert [h["profile"] for h in book.hits] == ["pa"]
    fq = rule("sr-fq-tendon", {"window": "during", "action": "help"})
    mixed = [("pa", issue()), ("pa", accepted(fq)), *(("pb", e) for e in drug("Cipro", "2026-02-01")), ("pa", checkin("2026-02-02", "tendon_new"))]
    assert issues.replay(mixed).hits == []  # the other person's antibiotic
    assert issues.replay([*evs, ("pb", ev(sf.WITHDRAWN, "2026-02-03", rule_id="sr-calf-clot"))]).safety["pa"].rules


def test_a_rule_in_code_runs_beside_an_accepted_one():
    own = redflags.Rule("own", frozenset({"checkin"}), lambda ctx: "fever" in ctx["checkin"]["signs"], "Own words")
    book = issues.replay([("pa", e) for e in (issue(), accepted(rule("sr-calf-clot")), checkin("2026-02-02", "calf_swollen", "fever"))], (own,))
    assert fired(book) == ["own", "sr-calf-clot.clot"]


# ---- the decisions --------------------------------------------------------------------------------------------------------


def test_accept_decline_withdraw_are_events_of_one_person(fx):
    root, rid, h = fx.data_root, "sr-calf-clot", draft_hash(BY_ID["sr-calf-clot"])
    sf.decline(root, "pa", "desktop", rid, h)
    assert sf.decisions_now(root, "pa").declined[rid]["draft_hash"] == h and sf.decisions_now(root, "pa").rules == {}
    sf.accept(root, "pa", "desktop", rule(rid))
    d = sf.decisions_now(root, "pa")
    assert list(d.rules) == [rid] and d.declined == {} and sf.decisions_now(root, "pb").rules == {}
    with pytest.raises(UserError, match="withdraw it first"):
        sf.decline(root, "pa", "desktop", rid, h)
    sf.withdraw(root, "pa", "desktop", rid)
    d = sf.decisions_now(root, "pa")
    assert d.rules == {} and rid in d.withdrawn
    with pytest.raises(UserError, match="isn't in force"):
        sf.withdraw(root, "pa", "desktop", rid)


def test_a_stray_decline_never_switches_a_rule_off():
    d = sf.replay([accepted(rule("sr-calf-clot")), ev(sf.DECLINED, "2026-01-02", rule_id="sr-calf-clot", draft_hash="0" * 16)])
    assert "sr-calf-clot" in d.rules and d.declined == {}


def test_a_changed_draft_leaves_the_accepted_copy_in_force(monkeypatch):
    draft = BY_ID["sr-calf-clot"]
    r = rule("sr-calf-clot")
    changed = dataclasses.replace(draft, clauses=(dataclasses.replace(draft.clauses[0], signs=("fever",), message="Other words."),))
    monkeypatch.setattr(safety_drafts, "DRAFTS", (changed,))
    assert draft_hash(changed) != r["draft_hash"]
    book = run(issue(), accepted(r), checkin("2026-02-02", "fever"), checkin("2026-02-03", "calf_swollen"))
    [hit] = book.hits
    assert hit["ts"][:10] == "2026-02-03" and hit["banner"] == draft.clauses[0].message


@pytest.mark.parametrize("broken", [
    {"rule_id": "x"}, {"draft_hash": "z"}, {"rule_kind": "other"}, {"title": " "}, {"earlier": "yes"}, {"sources": []}, {"clauses": []},
    {"sources": [{"body": "b", "document": "d", "year": 2020, "url": "javascript:x"}]}, {"signal": {}}, {"numbers": {"window": -1}},
])
def test_a_malformed_acceptance_is_counted_not_run(broken):
    book = run(issue(), accepted(rule("sr-calf-clot") | broken), checkin("2026-02-02", "calf_swollen"))
    assert book.hits == [] and book.skipped == 1


def test_a_malformed_replacement_leaves_the_rule_in_force():
    good = rule("sr-calf-clot")
    book = run(issue(), accepted(good), accepted(good | {"clauses": []}, "2026-01-02"), checkin("2026-02-02", "calf_swollen"))
    assert len(book.hits) == 1 and book.skipped == 1


def test_boxes_from_a_form():
    assert sf.form_signs({"sign:fever": "1", "sign:chest_pain": "1", "notes": "x"}) == ["chest_pain", "fever"]
    with pytest.raises(UserError, match="reload"):
        sf.form_signs({"sign:nope": "1"})
    assert run(issue(), ev(issues.CHECKIN, "2026-02-02", issue_id=ISSUE, signs="fever")).skipped == 1


# ---- the cache, agents and signals --------------------------------------------------------------------------------------


def _cache(fx, *evs, profile="pa"):
    for e in evs:
        events.append(fx.data_root, profile, "desktop", e)
    conn = sqlite3.connect(":memory:")
    build(conn, fx.data_root)
    return conn


def _pid(conn, token="pa"):
    return conn.execute("SELECT profile_id FROM profiles WHERE token = ?", (token,)).fetchone()[0]


def test_rebuild_stores_the_hit_and_holds_the_issue_the_same_way_twice(fx):
    evs = (issue(), accepted(rule("sr-calf-clot")), checkin("2026-02-02", "calf_swollen"))
    with closing(_cache(fx, *evs)) as conn, closing(_cache(fx)) as again:
        assert conn.execute("SELECT rule_id, trigger, issue_id FROM red_flag_hits").fetchall() == [("sr-calf-clot.clot", "checkin", ISSUE)]
        assert redflags.held(conn, _pid(conn), ISSUE) and not redflags.held(conn, _pid(conn, "pb"), ISSUE)
        assert list(conn.iterdump()) == list(again.iterdump())


@pytest.mark.parametrize("late", [
    [*drug("Cipro", "2026-02-10"), start_fixed("2026-02-01", "2026-02-20")], drug("Cipro", "2026-02-01", logged="2026-02-20"),
], ids=["corrected", "added late"])
def test_rebuild_stores_the_hit_of_a_start_date_logged_after_the_checkin(fx, late):
    with closing(_cache(fx, issue(), accepted(rule("sr-fq-tendon", TENDON)), checkin("2026-02-05", "tendon_new"), *late)) as conn:
        [hit] = issues.load(fx.data_root, "pa").open_hits("pa")
        assert conn.execute("SELECT issue_id, rule_id, key FROM red_flag_hits").fetchall() == [(ISSUE, "sr-fq-tendon.tendon", hit["key"])]
        assert redflags.held(conn, _pid(conn), ISSUE)


def test_a_bundle_says_which_boxes_were_ticked_in_fixed_words_only(fx):
    c = checkin("2026-02-02", "fever")
    c["signs"].append("not_on_the_list")
    with closing(_cache(fx, issue(), c, checkin("2026-02-03", severity=2))) as conn:
        bundle = evidence.build(conn, fx.data_root, _pid(conn), "pa", ISSUE, "2026-03-01")
    first, second = bundle["checkins"]
    assert first["ticked"] == ["Fever or chills"] and "ticked" not in second
    assert "not_on_the_list" not in json.dumps(bundle) and "event_id" not in first


STATIN = [ev(regimen.ADDED, "2026-01-05", item_id="it-00000000000000e1", name="Zindlestat", item_kind="rx", ingredients=["Atorvastatin"]),
          ev(regimen.STARTED, "2026-01-05", item_id="it-00000000000000e1", date="2026-01-05", precision="day")]


def test_an_accepted_signal_reaches_the_bundle_with_its_source(fx):
    with closing(_cache(fx, issue(), *STATIN)) as conn:
        assert evidence.build(conn, fx.data_root, _pid(conn), "pa", ISSUE, "2026-03-01")["signals"] == []
    r = rule("sr-signal-statin-muscle")
    with closing(_cache(fx, accepted(r))) as conn:
        [hit] = evidence.build(conn, fx.data_root, _pid(conn), "pa", ISSUE, "2026-03-01")["signals"]
        other = trends.med_periods(conn, "pb", "2026-01-01", "2026-12-31")
        [mine] = [p for p in trends.med_periods(conn, "pa", "2026-01-01", "2026-12-31") if p["name_entered"] == "Zindlestat"]
    assert hit["ref"] == "signals/sr-signal-statin-muscle:it-00000000000000e1"
    assert hit["effect"] == r["signal"]["effect"] and BY_ID["sr-signal-statin-muscle"].sources[0].url in hit["source"]
    assert mine["signal_loincs"] == {"2157-6"} and all(p["signal_loincs"] == set() for p in other)


def test_the_strip_marks_the_bar_only_on_a_test_the_signal_names(monkeypatch):
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    period = {"name_entered": "Zindle", "dose_amount": None, "dose_unit": None, "start_date": "2026-01-01", "start_precision": "day",
              "stop_date": None, "stop_precision": None, "start_bounds": ("2026-01-01", "2026-01-01"), "stop_bounds": None,
              "rxcui_ingredients": '[{"name": "biotin", "rxcui": null}]', "signal_loincs": {"3016-3"}}
    colours = []
    for loinc in ("3016-3", "4548-4"):
        fig = make_subplots(rows=2, cols=1)
        trends._add_strip(fig, loinc, [period], "2026-01-01", "2026-02-01")
        assert isinstance(fig.data[0], go.Scatter)
        colours.append(fig.data[0].line.color)
    assert colours == [trends._BAR_SIGNAL, trends._BAR]


def _item(*names, **dose):
    return {"item_id": "it-1", "ingredients": [{"name": n, "rxcui": None} for n in names], "periods": [dose]}


@pytest.mark.parametrize("item,counts", [
    (_item("Biotin", dose_amount=1001, dose_unit="mcg", frequency={"per_day": 1}), True),
    (_item("Biotin", dose_amount=1000, dose_unit="mcg", frequency={"per_day": 1}), False),
    (_item("Biotin", dose_amount=1, dose_unit="mg", frequency={"per_day": 2}), True),
    (_item("Biotin", dose_amount=5, dose_unit="mg", frequency='{"every_days": 7}'), True),
    (_item("Biotin", dose_amount=30, dose_unit="mcg"), True),  # how often isn't known, so it counts
    (_item("Biotin", dose_amount=1, dose_unit="tablet", frequency={"per_day": 1}), True),
    (_item("Biotin", "Zinc", dose_amount=30, dose_unit="mcg", frequency={"per_day": 1}), True),  # one dose for two ingredients
    (_item("Zinc", dose_amount=5000, dose_unit="mcg", frequency={"per_day": 1}), False),
])
def test_a_dose_limit_leaves_out_only_a_dose_known_to_be_low(item, counts):
    r = rule("sr-signal-biotin", {"dose": "above", "pause": "no"}, {"dose": 1000})
    assert bool(sf.signal_hits([item], [r])) is counts
    assert bool(sf.signal_hits([item], [rule("sr-signal-biotin", {"dose": "any", "pause": "no"})])) is (item["ingredients"][0]["name"] == "Biotin")


@pytest.mark.parametrize("rule_id,name", [("sr-signal-fq-tendon", "Norfloxacin"), ("sr-signal-statin-muscle", "Pitavastatin"),
                                          ("sr-signal-statin-tendon", "Pravastatin")])
def test_each_signal_matches_its_ingredients_only(rule_id, name):
    r = rule(rule_id)
    assert sf.signal_hits([_item(name)], [r]) and not sf.signal_hits([_item("Zindlol")], [r])


def test_the_pause_note_is_in_the_message_only_when_picked():
    with_it, without = (rule("sr-signal-biotin", {"dose": "any", "pause": p})["signal"]["effect"] for p in ("yes", "no"))
    assert "2 days" in with_it and "2 days" not in without
