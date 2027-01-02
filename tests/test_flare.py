"""The flare check: its draft, its arithmetic, and what the Issues page says (flare.py, safety_drafts.py).

Synthetic people and scores only. `CASES` is the table PLAN §7 asks for."""

from __future__ import annotations

import dataclasses
import json
import re
import sqlite3
from contextlib import closing
from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import cli, events, evidence, flare, issues, query, safety_drafts
from diagnoser import safety_rules as sf
from diagnoser.errors import UserError
from diagnoser.flare import CANT, CHANGE, FEW, MET, NOT_MET, UNUSUAL
from diagnoser.rebuild import build
from diagnoser.safety_drafts import DRAFTS, draft_hash, resolve
from diagnoser.serve import issues_phone, page_base
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, SCRIPT_CSP, ServeState

PORT = 54396
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
DRAFT = next(d for d in DRAFTS if d.draft_id == "sr-flare")
PICKS = {c.choice_id: next(o.option_id for o in c.options if o.recommended) for c in DRAFT.choices}
ISSUE, OTHER = "is-00000000000000a1", "is-00000000000000b1"


def rule(numbers=None, **picks):
    return resolve(DRAFT, PICKS | picks, numbers or {}, False)


def spec(numbers=None, **picks):
    return rule(numbers, **picks)["flare"]


def daily(*scores, first=1):
    return flare.points((f"2026-01-{n:02d}", s) for n, s in enumerate(scores, first))


def last(scores, numbers=None, **picks):
    return flare.readings(spec(numbers, **picks), daily(*scores))[-1]


# ---- the table of cases (PLAN §7) ----------------------------------------------------------------------------------

DAYS = {"reach": "days"}
CASES = [
    # what it shows, the scores in day order (the last is tested), picks, the owner's numbers, unusual, change
    ("first score ever", (7,), {}, {}, FEW, FEW),
    ("four earlier days, needs five", (2, 2, 2, 2, 9), {}, {}, FEW, FEW),
    ("five earlier days, a clear rise", (2, 3, 2, 3, 2, 7), {}, {}, MET, MET),
    ("five earlier days, the same as usual", (2, 3, 2, 3, 2, 3), {}, {}, NOT_MET, NOT_MET),
    ("a fall is no rise", (6, 7, 6, 7, 6, 1), {}, {}, NOT_MET, NOT_MET),
    ("eleven earlier days, needs twelve", (2,) * 11 + (9,), {"minimum": "twelve"}, {}, FEW, FEW),
    ("twelve earlier days", (2,) * 12 + (9,), {"minimum": "twelve"}, {}, MET, MET),
    ("nineteen earlier days, needs twenty", (2,) * 19 + (9,), {"minimum": "twenty"}, {}, FEW, FEW),
    ("no spread, up by one", (3, 3, 3, 3, 3, 4), {}, {}, NOT_MET, NOT_MET),
    ("no spread, up by two: the least rise isn't passed", (3, 3, 3, 3, 3, 5), {}, {}, NOT_MET, MET),
    ("no spread, up by three", (3, 3, 3, 3, 3, 6), {}, {}, MET, MET),
    ("no spread at zero", (0, 0, 0, 0, 0, 3), {}, {}, MET, MET),
    ("important, though usual for scores that jump about", (1, 5, 2, 6, 1, 5), {}, {}, CANT, MET),
    ("unusual, but the rise is under the figure", (0, 0, 0, 0, 0, 2.5), {}, {}, MET, NOT_MET),
    ("the usual score is near the top, so no rise fits", (9, 9, 9, 9, 9, 10), {}, {}, CANT, CANT),
    ("limit at the very top can't be passed", (8, 8, 8, 8, 8, 10), {}, {}, CANT, MET),
    # the published sizes, from a usual score with no spread
    ("combined: 1 to 3 is under 4", (1, 1, 1, 1, 1, 3), {}, {}, NOT_MET, NOT_MET),
    ("combined: 1 to 4", (1, 1, 1, 1, 1, 4), {}, {}, MET, MET),
    ("combined: 2 to 4", (2, 2, 2, 2, 2, 4), {}, {}, NOT_MET, MET),
    ("combined: 0 to 3", (0, 0, 0, 0, 0, 3), {}, {}, MET, MET),
    ("two points: 1 to 3", (1, 1, 1, 1, 1, 3), {"size": "two"}, {}, NOT_MET, MET),
    ("two points: 1 to 2", (1, 1, 1, 1, 1, 2), {"size": "two"}, {}, NOT_MET, NOT_MET),
    ("one point", (1, 1, 1, 1, 1, 2), {"size": "one"}, {}, NOT_MET, MET),
    ("30%: 1 to 2 is under the least points", (1, 1, 1, 1, 1, 2), {"size": "percent"}, {"size": 2}, NOT_MET, NOT_MET),
    ("30%: 5 to 7 passes both", (5, 5, 5, 5, 5, 7), {"size": "percent"}, {"size": 2}, NOT_MET, MET),
    ("30%: 8 to 10 is under 30%", (8, 8, 8, 8, 8, 10), {"size": "percent"}, {"size": 2}, CANT, CANT),
    # the other way to find the usual range
    ("median: one odd day hardly counts", (2, 3, 9, 2, 3, 2, 8), {"method": "median"}, {}, MET, MET),
    ("median: over half the scores alike", (4, 4, 4, 4, 5, 6.5), {"method": "median"}, {}, MET, MET),
    ("median: a spread of 2 puts the limit out of reach", (1, 3, 5, 1, 5, 9), {"method": "median"}, {}, CANT, MET),
    # how far back
    ("only the last 3 days, too few left", (2, 2, 2, 2, 2, 9), DAYS, {"reach": 3}, FEW, FEW),
    ("the last 5 days hold five", (2, 2, 2, 2, 2, 9), DAYS, {"reach": 5}, MET, MET),
]


@pytest.mark.parametrize("what, scores, picks, numbers, unusual, change", CASES, ids=[c[0] for c in CASES])
def test_the_cases(what, scores, picks, numbers, unusual, change):
    got = last(scores, numbers, **picks)
    assert (got.state[UNUSUAL], got.state[CHANGE]) == (unusual, change), got


def test_the_limits_are_the_published_formulas():
    chart, mad = spec(), spec(method="median")
    assert flare.limit(chart, [2, 4, 3, 5, 3]) == pytest.approx(3.4 + 3 * (7 / 4) / 1.128)
    assert flare.limit(mad, [1, 2, 3, 4, 5]) == pytest.approx(3 + 3.5 * 1 / 0.6745)
    assert flare.limit(chart, [3, 3, 3]) == flare.limit(mad, [3, 3, 3]) == 5


# ---- which scores count --------------------------------------------------------------------------------------------


def test_a_day_is_never_in_its_own_baseline():
    got = last((2, 2, 2, 2, 2, 9))
    assert [p.score for p in got.base] == [2] * 5 and got.usual == 2


def test_the_order_of_entry_and_the_gaps_do_not_matter():
    rows = [("2026-03-01", 7), ("2024-05-01", 2), ("2026-02-27", 3), ("2025-01-09", 2), ("2025-11-30", 2), ("2026-02-28", 3)]
    got = flare.readings(spec(), flare.points(rows))[-1]
    assert got.point.day == "2026-03-01" and got.base[0].day == "2024-05-01" and got.state == {UNUSUAL: MET, CHANGE: MET}


def test_several_scores_on_one_day_are_one_point_the_highest():
    [p] = flare.points([("2026-01-01", 3), ("2026-01-01", 6), ("2026-01-01", None), ("2026-01-01", 1)])
    assert (p.score, p.ratings) == (6, 3)
    assert flare.readings(spec(), flare.points([("2026-01-01", s) for s in (1, 2, 3, 4, 5, 6)] + [("2026-01-02", 9)]))[-1].state[UNUSUAL] == FEW


def test_a_missing_score_is_no_point_and_a_zero_is():
    assert flare.points([("2026-01-01", None), ("2026-01-02", 0)]) == [flare.Point("2026-01-02", 0)]


def test_a_long_rise_stays_out_of_the_baseline_until_it_ends():
    all_ = flare.readings(spec(), daily(2, 3, 2, 3, 2, *(8,) * 12, 3))
    assert all(r.state[UNUSUAL] == MET and r.limit == all_[5].limit for r in all_[5:17])
    assert all_[-1].state[UNUSUAL] == NOT_MET and all_[-1].left_out == 12


def test_with_a_day_limit_a_lasting_new_level_becomes_too_few_then_the_usual():
    states = [r.state[UNUSUAL] for r in flare.readings(spec({"reach": 10}, reach="days"), daily(2, 2, 2, 2, 2, *(8,) * 20))]
    assert states[5] == MET and FEW in states[6:] and states[-1] != MET


# ---- the draft and the accepted rule ----------------------------------------------------------------------------------


def test_every_combination_of_picks_gives_numbers_that_run():
    combos = [{}]
    for c in DRAFT.choices:
        combos = [p | {c.choice_id: o.option_id} for p in combos for o in c.options]
    assert len(combos) == 2 * 3 * 2 * 4
    for p in combos:
        r = resolve(DRAFT, p, {"reach": 90, "size": 2}, False)
        assert sf.check_rule(json.loads(json.dumps(r))) == r and flare.fits(r["flare"])
        assert len(r["flare"][UNUSUAL]["picked"]) == 3 and len(r["flare"][CHANGE]["picked"]) == 1


def test_one_answer_is_recommended_per_question_with_its_reason_and_each_has_a_source():
    for c in DRAFT.choices:
        assert sum(bool(o.recommended) for o in c.options) == 1 and all(o.sources and o.note for o in c.options)
    assert all(not o.recommended for d in DRAFTS if d is not DRAFT for c in d.choices for o in c.options)


# Each draft's hash before the flare check was added; change one only with that draft's own text.
HASHES = {
    "sr-achilles": "ab832c5a482e5fae",
    "sr-calf-clot": "eb76a9bb6eb76cf4",
    "sr-fq-tendon": "44cd53d4eec6c80c",
    "sr-fq-start": "6d4b22325e117a0a",
    "sr-chest-pain": "bb01700390d6f88a",
    "sr-neuro": "6a65609974387f56",
    "sr-hot-joint": "d6ef027f1b731972",
    "sr-signal-fq-tendon": "57a7d31d9c5806e9",
    "sr-signal-statin-muscle": "1a1333092939961d",
    "sr-signal-statin-tendon": "05b3366391b3dc10",
    "sr-signal-biotin": "f909cee4fddb0e8a",
}


def test_a_new_field_does_not_mark_rules_accepted_before_it_as_changed():
    assert {d.draft_id: draft_hash(d) for d in DRAFTS if d is not DRAFT} == HASHES


def test_the_draft_says_what_no_source_settles():
    text = json.dumps(dataclasses.asdict(DRAFT), ensure_ascii=False)
    for words in ("No source gives a time span", "No source gives a number of days", "No source that was read says when a flare is over",
                  "Doctors judged written cases, not patients", "numbness, breathlessness", "highest score of a day"):
        assert words in text


def test_the_owners_own_numbers_are_asked_for():
    with pytest.raises(UserError, match="whole number from 1 to 3650"):
        rule(reach="days")
    with pytest.raises(UserError, match="whole number from 1 to 9"):
        rule(size="percent")


def broken(**change):
    r = rule()
    return r | {"flare": r["flare"] | change}


@pytest.mark.parametrize("bad", [
    broken(method="other"), broken(cut=0), broken(minimum=1), broken(minimum=5.5), broken(reach_days=-1), broken(points=None), broken(now=4, else_points=None),
    broken(floor=True), broken(percent="30"), broken(unusual=None), broken(change={"text": " "}), broken(extra=1), rule() | {"flare": None},
    rule() | {"signal": {}}, rule() | {"clauses": [{}]},
    resolve(next(d for d in DRAFTS if d.draft_id == "sr-calf-clot"), {}, {}, False) | {"flare": rule()["flare"]},
])
def test_a_malformed_acceptance_is_refused(bad):
    with pytest.raises(UserError):
        sf.check_rule(bad)


def test_a_rule_accepted_before_the_flare_check_existed_still_fits():
    old = resolve(next(d for d in DRAFTS if d.draft_id == "sr-calf-clot"), {}, {}, False)
    del old["flare"]
    assert sf.check_rule(old)["flare"] is None


# ---- the Issues page --------------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_rebuild(monkeypatch):
    for module in (page_base, issues_phone):  # the second took the name when it was imported
        monkeypatch.setattr(module, "_auto_rebuild", lambda state, cfg: None)


def client(fx) -> TestClient:
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def put(fx, kind, ts, profile="pa", **fields):
    e = events.new(kind, ts, **fields)
    events.append(fx.data_root, profile, "desktop", e)
    return e["id"]


def add_issue(fx, issue_id=ISSUE, title="Zindle"):
    put(fx, issues.REPORTED, "2025-12-01T12:00:00Z", issue_id=issue_id, issue=title)


def scores(fx, *values, issue_id=ISSUE, first=1):
    return [put(fx, issues.CHECKIN, f"2026-01-{n:02d}T12:00:00Z", issue_id=issue_id, local_date=f"2026-01-{n:02d}", severity=v)
            for n, v in enumerate(values, first)]


def accept(fx, **picks):
    return sf.accept(fx.data_root, "pa", "desktop", rule(**picks))


def model(fx, issue_id=ISSUE):
    m = issues.page_model(fx.data_root, "pa")
    return next(a["flare"] for a in m["active"] if a["issue"]["issue_id"] == issue_id)


def outcomes(fx, issue_id=ISSUE):
    return [c["outcome"] for c in model(fx, issue_id)["checks"]]


def shown(fx, issue_id=ISSUE):
    r = client(fx).get("/issues?profile=pa")
    assert r.status_code == 200 and r.headers["content-security-policy"] == SCRIPT_CSP
    m = re.search(rf'<section class="flare-check" id="flare-{issue_id}">.*?</section>', r.text, re.S)
    return r.text, " ".join(unescape(re.sub(r"<[^>]+>", " ", m.group(0))).split()) if m else ""


FEW_WORDS, UNSURE = "Not enough check-ins yet", flare.UNSURE


def test_nothing_shows_and_nothing_is_called_a_flare_until_it_is_accepted(fx):
    add_issue(fx)
    scores(fx, 2, 2, 2, 2, 2, 9)
    text, block = shown(fx)
    assert block == "" and "flare" not in text.lower() and model(fx) is None
    sf.decline(fx.data_root, "pa", "desktop", "sr-flare", draft_hash(DRAFT))
    assert "flare" not in shown(fx)[0].lower()


def test_both_checks_show_on_their_own_with_numbers_and_basis(fx):
    add_issue(fx)
    scores(fx, 2, 3, 2, 3, 2, 7)
    accept(fx)
    text, block = shown(fx)
    assert "Score 7 on 6 Jan 2026." in block and "flare check met" in text
    assert re.search(r"the rule you accepted on \d{1,2} [A-Z][a-z]{2} \d{4}\.", block)
    assert "Is it unusual for this person? Above the usual range of the earlier scores" in block
    assert "Is it an important change? The rise reaches the figure you picked" in block
    assert "Baseline: 5 earlier days with a score, 1 Jan 2026 to 5 Jan 2026, from 2 to 3." in block
    assert "Their average is 2.4 and the limit is 5.06" in block and "The usual score is 2, the middle one; from 4 up the rise counts." in block
    for s in ("Gossec et al.", "NIST", "Childs et al.", "Technical choice, not a published figure", "neither one is an all-clear"):
        assert s in block
    sf.withdraw(fx.data_root, "pa", "desktop", "sr-flare")
    assert shown(fx)[1] == ""


def test_too_few_check_ins_is_never_no(fx):
    add_issue(fx)
    accept(fx)
    assert outcomes(fx) == [FEW_WORDS] * 2 and "No check-in has a score yet" in shown(fx)[1]
    scores(fx, 1, 9)
    _text, block = shown(fx)
    assert outcomes(fx) == [FEW_WORDS] * 2 and "It has 1 earlier day with a score to compare with and needs 5" in block
    assert "Not above" not in block and "doesn't reach" not in block


def test_a_limit_no_score_can_pass_is_said(fx):
    add_issue(fx)
    scores(fx, 9, 9, 9, 9, 9, 10)
    accept(fx)
    assert outcomes(fx) == ["Can't tell from these scores"] * 2 and "can't show a rise here" in shown(fx)[1]


def test_a_calm_answer_says_what_it_can_miss(fx):
    add_issue(fx)
    scores(fx, 7, 8, 7, 8, 7, 7)
    accept(fx)
    assert outcomes(fx)[1].startswith("The rise doesn't reach") and flare.HIDDEN in shown(fx)[1]


def test_one_issue_never_counts_for_another_and_nor_does_another_person(fx):
    add_issue(fx)
    add_issue(fx, OTHER, "Quorble")
    scores(fx, 2, 2, 2, 2, 2, 9)
    scores(fx, 9, issue_id=OTHER, first=7)
    put(fx, issues.REPORTED, "2025-12-01T12:00:00Z", profile="pb", issue_id=ISSUE, issue="Zindle")
    accept(fx)
    assert outcomes(fx, OTHER) == [FEW_WORDS] * 2 and model(fx)["met"]
    assert issues.page_model(fx.data_root, "pb")["active"][0]["flare"] is None


def test_a_removed_check_in_stops_counting_and_comes_back(fx):
    add_issue(fx)
    ids = scores(fx, 2, 2, 2, 2, 2, 9)
    accept(fx)
    put(fx, issues.CHECKIN_RETRACTED, "2026-02-01T12:00:00Z", checkin_id=ids[-1])
    assert model(fx)["tested"] == "Score 2 on 2026-01-05" and outcomes(fx) == [FEW_WORDS] * 2
    put(fx, issues.CHECKIN_RESTORED, "2026-02-02T12:00:00Z", checkin_id=ids[-1])
    assert model(fx)["met"]
    put(fx, issues.CHECKIN_RETRACTED, "2026-02-03T12:00:00Z", checkin_id=ids[0])
    assert outcomes(fx) == [FEW_WORDS] * 2


def test_the_newest_check_in_without_a_score_is_said(fx):
    add_issue(fx)
    scores(fx, 2, 2, 2, 2, 2, 2, None)
    accept(fx)
    assert "The newest check-in, 7 Jan 2026, has no score, so this is about 6 Jan 2026." in shown(fx)[1]


def test_several_scores_on_the_tested_day_are_said(fx):
    add_issue(fx)
    scores(fx, 2, 2, 2, 2, 2, 7)
    put(fx, issues.CHECKIN, "2026-01-06T20:00:00Z", issue_id=ISSUE, local_date="2026-01-06", severity=3)
    accept(fx)
    assert "Score 7 on 6 Jan 2026, the highest of 2 that day." in shown(fx)[1]


def test_after_a_rise_the_page_says_when_it_was_last_met_and_not_that_it_is_over(fx):
    add_issue(fx)
    scores(fx, 2, 3, 2, 3, 2, 8, 9)
    accept(fx)
    assert "Every day with a score since 6 Jan 2026 says the same." in shown(fx)[1]
    scores(fx, 3, first=8)
    _text, block = shown(fx)
    assert "This check was last met on 7 Jan 2026, with a score of 9. That doesn't mean a flare is over" in block
    assert "2 earlier days are left out of the baseline" in block


def test_a_check_that_stops_because_the_usual_moved_says_the_score_did_not_fall(fx):
    add_issue(fx)
    scores(fx, *[2, 7] * 3, *[7] * 5)
    accept(fx)
    change = model(fx)["checks"][1]
    assert change["state"] != MET and "The score hasn't fallen since" in change["course"]


def damage(fx, data=b'{"id": "ev-1", "ts": "2026-01-0', profile="pa"):
    path = next((fx.data_root / "events" / profile).rglob("*.jsonl"))
    path.write_bytes(path.read_bytes() + data)


@pytest.mark.parametrize("data", [b'{"id": "ev-1", "ts": "2026-01-0', b"rubbish\n", b"\xff\xfe\n"])
def test_unreadable_entries_are_never_shown_as_calm(fx, data):
    add_issue(fx)
    scores(fx, 2, 3, 2, 3, 2, 3)
    accept(fx)
    assert UNSURE not in outcomes(fx)
    damage(fx, data)
    text, block = shown(fx)
    assert outcomes(fx) == [UNSURE] * 2 and "Not above" not in block
    assert "These numbers use only the entries that could be read." in block and "Some saved entries couldn't be read, so a rule" in text


def test_an_event_file_that_cannot_be_opened_is_said(fx, monkeypatch):
    add_issue(fx)
    scores(fx, 2, 3, 2, 3, 2, 3)
    accept(fx)
    monkeypatch.setattr(events, "problem", lambda root, profile=None: "an event file couldn't be opened")
    assert outcomes(fx) == [UNSURE] * 2


def test_another_persons_damaged_file_does_not_count(fx):
    add_issue(fx)
    scores(fx, 2, 3, 2, 3, 2, 3)
    accept(fx)
    put(fx, issues.REPORTED, "2025-12-01T12:00:00Z", profile="pb", issue_id=OTHER, issue="Quorble")
    damage(fx, profile="pb")
    assert events.problem(fx.data_root) and events.problem(fx.data_root, "pa") == "" and UNSURE not in outcomes(fx)


def test_a_check_in_the_replay_skips_makes_a_calm_answer_unsure_and_keeps_a_met_one(fx):
    add_issue(fx)
    scores(fx, 2, 3, 2, 3, 2, 3, 99)
    accept(fx)
    assert outcomes(fx) == [UNSURE] * 2
    scores(fx, 9, first=8)
    checks = model(fx)["checks"]
    assert all(c["state"] == MET and c["outcome"] != UNSURE and "could be read" in c["numbers"][0] for c in checks)


def test_a_check_in_whose_day_cannot_be_read_makes_a_calm_answer_unsure():
    good = [{"ts": "", "local_date": f"2026-01-0{n}", "severity_0_10": s} for n, s in enumerate((2, 3, 2, 3, 2, 3), 1)]
    r = rule() | {"accepted_at": "2026-02-01T12:00:00Z"}
    calm, unsure = (flare.view(r, cs, issues.day_of, False) for cs in (good, [*good, {"ts": "not a time", "local_date": None, "severity_0_10": 9}]))
    assert UNSURE not in [c["outcome"] for c in calm["checks"]] and [c["outcome"] for c in unsure["checks"]] == [UNSURE] * 2


def test_a_check_in_removed_twice_leaves_the_answer_alone(fx):
    add_issue(fx)
    ids = scores(fx, 2, 3, 2, 3, 2, 3, 3)
    accept(fx)
    for day in ("01", "02"):
        put(fx, issues.CHECKIN_RETRACTED, f"2026-02-{day}T12:00:00Z", checkin_id=ids[-1])
    assert issues.load(fx.data_root, "pa").skipped == 1 and UNSURE not in outcomes(fx)


def test_the_owners_own_numbers_are_called_theirs_beside_the_check(fx):
    r = resolve(DRAFT, PICKS | {"reach": "days", "size": "percent"}, {"reach": 90, "size": 2}, False)["flare"]
    assert "The number of days is yours" in r[UNUSUAL]["ours"] and "The least number of points is yours" in r[CHANGE]["ours"]
    assert "yours" not in spec()[UNUSUAL]["ours"] + spec()[CHANGE]["ours"]


def test_a_damaged_acceptance_is_said_on_the_issues_page(fx):
    add_issue(fx)
    put(fx, sf.ACCEPTED, "2026-01-01T12:00:00Z", rule_id="sr-flare")
    text = shown(fx)[0]
    assert "Some saved entries couldn't be read, so a rule" in text and "flare" not in text.lower()


def test_a_scored_check_in_waiting_for_an_issue_is_said(fx):
    add_issue(fx)
    scores(fx, 2, 2, 2, 2, 2, 2)
    put(fx, issues.CHECKIN, "2026-01-07T12:00:00Z", via="phone", severity=9)
    accept(fx)
    assert "1 check-in with a score names no issue yet and is not counted here." in shown(fx)[1]


# ---- the Safety rules page, agents and the CLI ---------------------------------------------------------------------------


def form(**extra):
    return {"draft_id": "sr-flare", "draft_hash": draft_hash(DRAFT), "profiles": ["pa"]} | {f"pick:{k}": v for k, v in PICKS.items()} | extra


def test_the_owner_accepts_it_on_the_page_with_nothing_preselected(fx):
    c = client(fx)
    r = c.get("/safety")
    text = unescape(r.text)
    section = text[text.index('id="flare"'):]
    assert r.headers["content-security-policy"] == CSP and " checked" not in section and "Trigger:" not in section
    assert section.count(">Recommended<") == len(DRAFT.choices) and "Technical choice, not a published figure" in section
    assert c.post("/safety/accept", data=form(**{"pick:size": ""}), headers=POST).status_code == 422
    assert sf.decisions_now(fx.data_root, "pa").rules == {}
    assert c.post("/safety/accept", data=form(), headers=POST).status_code == 303
    assert list(sf.decisions_now(fx.data_root, "pa").rules) == ["sr-flare"] and sf.decisions_now(fx.data_root, "pb").rules == {}
    assert "above each issue's list of check-ins" in unescape(c.get("/safety").text)
    add_issue(fx)
    assert "No red-flag rule is in force for this person" in shown(fx)[0], "a flare check is no red flag"


def test_a_changed_draft_leaves_the_accepted_numbers_in_force_and_says_so(fx, monkeypatch):
    add_issue(fx)
    scores(fx, 2, 2, 2, 2, 2, 5)
    accept(fx)
    before = model(fx)
    changed = dataclasses.replace(DRAFT, flare=dataclasses.replace(DRAFT.flare, floor=9, unusual="Other words."))
    monkeypatch.setattr(safety_drafts, "DRAFTS", (changed,))
    assert model(fx) == before
    assert "the draft has changed since; your accepted copy stays in force" in client(fx).get("/safety").text


def test_no_agent_and_no_cli_command_sees_it(fx):
    add_issue(fx)
    scores(fx, 2, 2, 2, 2, 2, 9)
    accept(fx)
    with closing(sqlite3.connect(":memory:")) as conn:
        build(conn, fx.data_root)
        pid = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pa'").fetchone()[0]
        bundle = evidence.build(conn, fx.data_root, pid, "pa", ISSUE, "2026-03-01")
        assert conn.execute("SELECT COUNT(*) FROM red_flag_hits").fetchone() == (0,)
    text = json.dumps(bundle).lower()
    assert "sr-flare" not in text and "usual range" not in text and text.count("flare") == text.count("flares aren't marked in this bundle")
    assert "flare" not in open(cli.__file__, encoding="utf-8").read() and "flare" not in open(query.__file__, encoding="utf-8").read()
