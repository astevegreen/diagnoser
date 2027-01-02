"""Putting right a medicine entered under the wrong name (owner, 26 Dec 2026): the page asks which it is, shows what changes
before it saves, the earlier name stops counting, and the fix can be taken back. Every person, medicine and rule here is
made up."""

from __future__ import annotations

import html
import json
import re
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from diagnoser import events, issues, medications, rebuild, redflags, regimen, rxnorm, safety_drafts
from diagnoser import safety_rules as sf
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8783
ORIGIN = f"http://127.0.0.1:{PORT}"
MED = "it-00000000000000b1"
ISSUE = "is-00000000000000b1"


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _put(fx, kind, ts, **f):
    events.append(fx.data_root, "pa", "desktop", events.new(kind, ts, **f))


def _send(c, **form):
    return c.post("/medications/pa", data=form, headers={"Origin": ORIGIN})


def _text(page):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())


def _rule(fx):
    d = next(d for d in safety_drafts.DRAFTS if d.draft_id == "sr-fq-start")
    r = safety_drafts.resolve(d, {c.choice_id: c.options[0].option_id for c in d.choices}, {}, False)
    _put(fx, issues.REPORTED, "2025-12-01T12:00:00Z", issue_id=ISSUE, issue="Zindle")
    _put(fx, sf.ACCEPTED, "2026-01-01T12:00:00Z", **r)
    _put(fx, issues.CHECKIN, "2026-01-05T12:00:00Z", issue_id=ISSUE, local_date="2026-01-05", signs=["tendon_new"])


def _entry(fx, name):
    _put(fx, regimen.ADDED, "2026-01-06T09:00:00Z", item_id=MED, name=name, item_kind="rx", ingredients=[name])
    _put(fx, regimen.STARTED, "2026-01-06T09:00:01Z", item_id=MED, date="2026-01-06", precision="day")


def _hits(fx):
    return [h["rule_id"] for h in issues.load(fx.data_root, "pa").open_hits("pa")]


def _check(c, name):
    r = _send(c, action="rename", item_id=MED, name=name, which="wrong")
    assert r.status_code == 200, r.text
    fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', r.text))
    return _text(r.text), {k: html.unescape(v) for k, v in fields.items()}


def _fix(c, name):
    page, fields = _check(c, name)
    return page, _send(c, **fields)


def test_correcting_a_name_asks_which_it_is(fx):
    _entry(fx, "Zindlemet")
    c = _client(fx)
    shown = _text(c.get("/medications?profile=pa").text)
    assert "Which is it?" in shown and "The same medicine: misspelled, or written another way" in shown and "The wrong medicine was entered" in shown
    r = _send(c, action="rename", item_id=MED, name="Zindlemin")
    assert r.status_code == 422 and "say which it is" in html.unescape(r.text)
    assert medications.load(fx.data_root, "pa").items[MED]["name_entered"] == "Zindlemet"


def test_the_wrong_medicine_shows_what_changes_then_drops_the_earlier_names_warning(fx):
    _rule(fx)
    _entry(fx, "Ciprofloxacin")
    c = _client(fx)
    assert _hits(fx) == ["sr-fq-start.start"]
    page, fields = _check(c, "Zindlemet")
    assert "Nothing is saved yet" in page and "Ciprofloxacin" in page and "Zindlemet" in page
    assert "These warnings came from the earlier name and stop" in page and "These warnings come with the new name" not in page
    assert _hits(fx) == ["sr-fq-start.start"]
    r = _send(c, **fields)
    assert r.status_code == 303 and r.headers["location"].endswith("msg=med_name_fixed"), r.text
    assert _hits(fx) == []
    item = medications.load(fx.data_root, "pa").items[MED]
    assert (item["name_entered"], item["former_names"], item["rxcui_ingredients"]) == ("Zindlemet", [], [{"name": "Zindlemet", "rxcui": None}])
    assert item["mistaken_names"] == ["Ciprofloxacin"]
    (ev,) = [ev for _, ev in events.read(fx.data_root, (regimen.RENAMED,), "pa")]
    assert ev["wrong_medicine"] is True and ev["ingredients"] == ["Zindlemet"]
    shown = _text(c.get("/medications?profile=pa").text)
    assert "Ciprofloxacin → Zindlemet" in shown and "the wrong medicine was entered" in shown


def test_the_new_names_warning_comes_at_once(fx):
    _rule(fx)
    _entry(fx, "Zindlemet")
    c = _client(fx)
    assert _hits(fx) == []
    page, r = _fix(c, "Ciprofloxacin")
    assert "These warnings come with the new name, as soon as you save" in page
    assert r.headers["location"].endswith("msg=med_name_fixed_flag")
    assert _hits(fx) == ["sr-fq-start.start"]


def test_a_check_that_no_longer_holds_is_refused(fx):
    _rule(fx)
    _entry(fx, "Ciprofloxacin")
    c = _client(fx)
    _page, fields = _check(c, "Zindlemet")
    r = _send(c, **(fields | {"seen": "0" * 16}))
    assert r.status_code == 422 and "changed since the check was shown" in r.text
    r = _send(c, **(fields | {"confirmed": "yes", "name": "Zindlemin"}))
    assert r.status_code == 422
    assert medications.load(fx.data_root, "pa").items[MED]["name_entered"] == "Ciprofloxacin" and _hits(fx) == ["sr-fq-start.start"]


def test_the_fix_can_be_taken_back_and_the_warning_returns_with_its_acknowledgement(fx):
    _rule(fx)
    _entry(fx, "Ciprofloxacin")
    c = _client(fx)
    (hit,) = issues.load(fx.data_root, "pa").open_hits("pa")
    _fix(c, "Zindlemet")
    item = medications.load(fx.data_root, "pa").items[MED]
    fix = medications.last_fix(item)
    shown = _text(c.get("/medications?profile=pa").text)
    assert "Take this correction back" in shown
    r = _send(c, action="undo_rename", item_id=MED, rename_id=fix["id"])
    assert r.headers["location"].endswith("msg=med_name_fix_undone_flag")
    item = medications.load(fx.data_root, "pa").items[MED]
    assert item["name_entered"] == "Ciprofloxacin" and item["mistaken_names"] == [] and medications.last_fix(item) is None
    assert [h["key"] for h in issues.load(fx.data_root, "pa").open_hits("pa")] == [hit["key"]]  # the same banner, the same key
    assert [(r["from"], r["to"], bool(r.get("wrong")), bool(r.get("undone")), bool(r.get("undo"))) for r in item["renames"]] == [
        ("Ciprofloxacin", "Zindlemet", True, True, False), ("Zindlemet", "Ciprofloxacin", False, False, True)]
    assert _send(c, action="undo_rename", item_id=MED, rename_id=fix["id"]).status_code == 422  # once only


def _as_an_older_version(fx):
    """What an older version replays: it doesn't know `wrong_medicine` or `undoes`, so each reads as an ordinary correction."""
    evs = [(p, {k: v for k, v in ev.items() if k not in ("wrong_medicine", "undoes")}) for p, ev in events.read(fx.data_root, issues.REPLAY_KINDS, "pa")]
    return issues.replay(evs)


def test_an_older_version_keeps_the_earlier_names_warning(fx):
    _rule(fx)
    _entry(fx, "Ciprofloxacin")
    c = _client(fx)
    _fix(c, "Zindlemet")
    assert _hits(fx) == []
    old = _as_an_older_version(fx)
    assert [h["rule_id"] for h in old.open_hits("pa")] == ["sr-fq-start.start"]
    assert old.regimen.items[MED]["former_names"] == ["Ciprofloxacin"]
    _send(c, action="undo_rename", item_id=MED, rename_id=medications.last_fix(medications.load(fx.data_root, "pa").items[MED])["id"])
    old = _as_an_older_version(fx)
    assert old.regimen.items[MED]["name_entered"] == "Ciprofloxacin" and [h["rule_id"] for h in old.open_hits("pa")] == ["sr-fq-start.start"]


def test_the_new_name_gets_no_code_from_the_earlier_one(fx):
    rxnorm.store(fx.data_root, "Ciprofloxacin", [{"rxcui": "2551", "name": "ciprofloxacin"}])
    _entry(fx, "Ciprofloxacin")
    c = _client(fx)
    _fix(c, "Zindlemet")
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    with closing(sqlite3.connect(fx.ctx.cache_db)) as conn:
        (raw,) = conn.execute("SELECT rxcui_ingredients FROM regimen_items WHERE item_id = ?", (MED,)).fetchone()
    assert json.loads(raw) == [{"name": "Zindlemet", "rxcui": None}]
    rxnorm.store(fx.data_root, "Zindlemet", [{"rxcui": "9999", "name": "zindlemet"}])  # once the lookup finds it, its own code
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    with closing(sqlite3.connect(fx.ctx.cache_db)) as conn:
        (raw,) = conn.execute("SELECT rxcui_ingredients FROM regimen_items WHERE item_id = ?", (MED,)).fetchone()
    assert json.loads(raw) == [{"name": "Zindlemet", "rxcui": "9999"}]


def test_the_same_medicine_keeps_counting_its_earlier_name(fx):
    _rule(fx)
    _entry(fx, "Ciprofloxacin 250 mg")
    r = _send(_client(fx), action="rename", item_id=MED, name="Zindlefloxin", which="same")
    assert r.headers["location"].endswith("msg=med_renamed")
    assert _hits(fx) == ["sr-fq-start.start"] and medications.last_fix(medications.load(fx.data_root, "pa").items[MED]) is None


def _accept(fx, rule_id):
    d = next(d for d in safety_drafts.DRAFTS if d.draft_id == rule_id)
    _put(fx, sf.ACCEPTED, "2026-01-01T12:00:00Z", **safety_drafts.resolve(d, {c.choice_id: c.options[0].option_id for c in d.choices}, {}, False))


def _other(fx, item_id, name, start, stop=None):
    _put(fx, regimen.ADDED, "2026-01-02T09:00:00Z", item_id=item_id, name=name, item_kind="rx", ingredients=[name])
    _put(fx, regimen.STARTED, "2026-01-02T09:00:01Z", item_id=item_id, date=start, precision="day")
    if stop:
        _put(fx, regimen.STOPPED, "2026-01-02T09:00:02Z", item_id=item_id, date=stop, precision="day")


@pytest.mark.parametrize("other,stays", [(None, False), (("Levofloxacin", "2026-01-06", None), True), (("Levofloxacin", "2024-01-06", "2024-02-01"), False)])
def test_a_check_in_warning_goes_with_the_earlier_name_unless_another_medicine_taken_then_trips_it(fx, other, stays):
    _put(fx, issues.REPORTED, "2025-12-01T12:00:00Z", issue_id=ISSUE, issue="Zindle")
    _accept(fx, "sr-fq-tendon")
    if other:
        _other(fx, "it-00000000000000b2", *other)
    _entry(fx, "Ciprofloxacin")
    _put(fx, issues.CHECKIN, "2026-01-08T12:00:00Z", issue_id=ISSUE, local_date="2026-01-08", signs=["tendon_new"])
    assert _hits(fx) == ["sr-fq-tendon.tendon"]
    page, r = _fix(_client(fx), "Zindlemet")
    assert ("These warnings came from the earlier name and stop" in page) is not stays
    assert r.status_code == 303
    assert _hits(fx) == (["sr-fq-tendon.tendon"] if stays else [])


def test_the_check_shows_the_marks_beside_lab_charts_that_stop_and_start(fx):
    _accept(fx, "sr-signal-statin-muscle")
    effect = next(d for d in safety_drafts.DRAFTS if d.draft_id == "sr-signal-statin-muscle")
    _entry(fx, "Atorvastatin")
    c = _client(fx)
    page, _fields = _check(c, "Zindlemet")
    assert "These marks came from the earlier name and stop" in page and "These marks come with the new name" not in page
    shown = medications.rename_check(fx.data_root, "pa", MED, "Zindlemet")
    assert len(shown["marks_stop"]) == 1 and shown["marks_start"] == [] and shown["marks_stop"][0] in page, effect.draft_id
    back = medications.rename_check(fx.data_root, "pa", MED, "Pravastatin")
    assert back["marks_stop"] == [] and back["marks_start"] == []  # the same signal both ways: nothing changes
    _fix(c, "Zindlemet")
    then = medications.rename_check(fx.data_root, "pa", MED, "Simvastatin")
    assert then["marks_start"] and then["marks_stop"] == []


def _undo(c, fx):
    fix = medications.last_fix(medications.load(fx.data_root, "pa").items[MED])
    return _send(c, action="undo_rename", item_id=MED, rename_id=fix["id"])


def test_taking_a_fix_back_drops_the_warning_only_the_corrected_name_raised(fx):
    _rule(fx)
    _entry(fx, "Zindlemet")
    c = _client(fx)
    _fix(c, "Ciprofloxacin")
    assert _hits(fx) == ["sr-fq-start.start"]
    assert _undo(c, fx).headers["location"].endswith("msg=med_name_fix_undone")
    assert _hits(fx) == []


@pytest.mark.parametrize("other,stays", [(None, False), (("Levofloxacin", "2026-01-06", None), True), (("Levofloxacin", "2024-01-06", "2024-02-01"), False)])
def test_taking_a_fix_back_drops_a_check_in_warning_unless_another_medicine_taken_then_trips_it(fx, other, stays):
    _put(fx, issues.REPORTED, "2025-12-01T12:00:00Z", issue_id=ISSUE, issue="Zindle")
    _accept(fx, "sr-fq-tendon")
    if other:
        _other(fx, "it-00000000000000b2", *other)
    _entry(fx, "Zindlemet")
    _put(fx, issues.CHECKIN, "2026-01-08T12:00:00Z", issue_id=ISSUE, local_date="2026-01-08", signs=["tendon_new"])
    c = _client(fx)
    assert _hits(fx) == (["sr-fq-tendon.tendon"] if stays else [])
    _fix(c, "Ciprofloxacin")
    assert _hits(fx) == ["sr-fq-tendon.tendon"]
    _undo(c, fx)
    assert _hits(fx) == (["sr-fq-tendon.tendon"] if stays else [])


def test_a_warning_both_names_raise_keeps_its_key_and_acknowledgement_through_fix_and_undo(fx):
    _rule(fx)
    _entry(fx, "Ciprofloxacin")
    c = _client(fx)
    (hit,) = issues.load(fx.data_root, "pa").open_hits("pa")
    _put(fx, redflags.ACK, "2026-01-07T12:00:00Z", key=hit["key"])
    book = issues.load(fx.data_root, "pa")
    assert book.open_hits("pa") == [] and [h["key"] for h in book.hits] == [hit["key"]]
    page, _r = _fix(c, "Levofloxacin")
    assert "These warnings came from the earlier name and stop" not in page
    book = issues.load(fx.data_root, "pa")
    assert book.open_hits("pa") == [] and [h["key"] for h in book.hits] == [hit["key"]]
    _undo(c, fx)
    book = issues.load(fx.data_root, "pa")
    assert book.open_hits("pa") == [] and [h["key"] for h in book.hits] == [hit["key"]]
