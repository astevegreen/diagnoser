"""The medicine list by hand: correcting a name, "Are you taking this now?" and "Date you stopped". Every person, medicine list
and rule here is made up."""

from __future__ import annotations

import html
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient
from steady_clock import TODAY

from diagnoser import events, issues, medications, rebuild, reconcile, regimen, safety_drafts
from diagnoser import safety_rules as sf
from diagnoser.fixtures import SSN
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8779
ORIGIN = f"http://127.0.0.1:{PORT}"
MET, FAM = "it-00000000000000a1", "it-00000000000000a2"
ISSUE = "is-00000000000000a1"

pytestmark = pytest.mark.usefixtures("steady_day")


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _put(fx, kind, ts, **f):
    events.append(fx.data_root, "pa", "desktop", events.new(kind, ts, **f))


def _item(fx, item_id, name, start="2026-01-05", dose=500, freq=None, stop=None):
    n = int(item_id[-2:], 16) % 60
    _put(fx, regimen.ADDED, f"2026-01-01T09:{n:02d}:00Z", item_id=item_id, name=name, item_kind="rx", ingredients=[name])
    if start:
        _put(fx, regimen.STARTED, f"2026-01-01T09:{n:02d}:01Z", item_id=item_id, date=start, precision="day", dose_amount=dose,
             dose_unit="mg" if dose else None, frequency=freq)
    if stop:
        _put(fx, regimen.STOPPED, f"2026-01-01T09:{n:02d}:02Z", item_id=item_id, date=stop, precision="day")


@pytest.fixture
def page(fx):
    return _client(fx)


def _send(page, form):
    return page.post("/medications/pa", data=form, headers={"Origin": ORIGIN})


def _log(fx):
    return medications.load(fx.data_root, "pa")


def _text(page):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())


def _rule(fx, rule_id="sr-fq-start"):
    d = next(d for d in safety_drafts.DRAFTS if d.draft_id == rule_id)
    r = safety_drafts.resolve(d, {c.choice_id: c.options[0].option_id for c in d.choices}, {}, False)
    _put(fx, issues.REPORTED, "2025-12-01T12:00:00Z", issue_id=ISSUE, issue="Zindle")
    _put(fx, sf.ACCEPTED, "2026-01-01T12:00:00Z", **r)
    _put(fx, issues.CHECKIN, "2026-01-05T12:00:00Z", issue_id=ISSUE, local_date="2026-01-05", signs=["tendon_new"])


def _hits(fx):
    return [h["rule_id"] for h in issues.load(fx.data_root, "pa").open_hits("pa")]


def _rename(page, item, name):
    return _send(page, {"action": "rename", "item_id": item, "name": name, "which": "same"})


def test_a_corrected_name_keeps_the_red_flag_it_raised(fx, page):
    _rule(fx)
    _put(fx, regimen.ADDED, "2026-01-06T09:00:00Z", item_id=MET, name="Ciprofloxacin 250 mg", item_kind="rx", ingredients=["Ciprofloxacin 250 mg"])
    _put(fx, regimen.STARTED, "2026-01-06T09:00:01Z", item_id=MET, date="2026-01-06", precision="day")
    assert _hits(fx) == ["sr-fq-start.start"]
    assert "msg=med_renamed" in _rename(page, MET, "Zindlefloxin").headers["location"]
    assert _hits(fx) == ["sr-fq-start.start"]
    item = _log(fx).items[MET]
    assert item["former_names"] == ["Ciprofloxacin 250 mg"] and item["rxcui_ingredients"][0]["aka"] == ["Ciprofloxacin 250 mg"]


def test_a_corrected_name_raises_what_the_wrong_one_hid(fx, page):
    _rule(fx)
    _put(fx, regimen.ADDED, "2026-01-06T09:00:00Z", item_id=MET, name="Ciproflxacin", item_kind="rx", ingredients=["Ciproflxacin"])
    _put(fx, regimen.STARTED, "2026-01-06T09:00:01Z", item_id=MET, date="2026-01-06", precision="day")
    assert _hits(fx) == []
    assert "msg=med_renamed_flag" in _rename(page, MET, "Ciprofloxacin").headers["location"]
    assert _hits(fx) == ["sr-fq-start.start"]


def test_another_medicines_corrected_name_raises_nothing(fx, page):
    _rule(fx)
    _item(fx, MET, "Metformin 500 mg", start="2026-01-06")
    assert "_flag" not in _rename(page, MET, "Metformin").headers["location"]
    assert _hits(fx) == []


@pytest.mark.parametrize("name,why", [("", "give the item a name"), ("Metformin", "already its name"), ("famotidine", "already has that name"),
                                      (f"Metformin {SSN}", "an identifier is in what you typed")])
def test_a_name_that_cant_be_used_is_refused(fx, page, name, why):
    _item(fx, MET, "Metformin")
    _item(fx, FAM, "Famotidine", dose=20)
    r = _rename(page, MET, name)
    assert r.status_code == 422 and why in r.text and SSN not in r.text
    assert _log(fx).items[MET]["name_entered"] == "Metformin"


def _add(page, **form):
    return _send(page, {"action": "add", "item_kind": "rx"} | form)


def test_the_add_form_asks_whether_it_is_taken_now(fx, page):
    shown = page.get("/medications?profile=pa").text
    form = shown.split('id="add"')[1]
    assert "Are you taking this now?" in form and re.search(r'name="taking_now" value="yes" required', form)
    assert "dose not given" in form.split('name="dose_amount"')[0]  # what leaving it empty costs


def test_one_taken_now_is_on_the_current_list_even_with_no_date_or_dose(fx, page):
    assert _add(page, name="Atorvastatin", taking_now="yes").status_code == 303
    (p,) = _log(fx).open.values()
    assert (p["start_date"], p["start_precision"], p["dose_amount"]) == (None, "unknown", None)
    shown = page.get("/medications?profile=pa").text
    assert "Nothing is being taken" not in shown and "not marked as taken" not in shown


def test_one_taken_before_is_past_and_one_not_begun_is_named_as_not_taken(fx, page):
    assert _add(page, name="Atorvastatin", taking_now="past").status_code == 303
    log = _log(fx)
    assert not log.open and [(p["stop_date"], p["stop_precision"]) for p in log.periods] == [(None, "unknown")]
    assert _add(page, name="Famotidine", taking_now="no").status_code == 303
    assert "On your list, but not marked as taken: Famotidine" in _text(page.get("/medications?profile=pa").text)


@pytest.mark.parametrize("form,why", [
    ({"taking_now": "yes", "stop_date": "2026-02-01"}, "you take it now, but also"),
    ({"taking_now": "yes", "plan_from_1": "2020-01-01", "plan_to_1": "2020-01-05"}, "have ended"),
    ({"taking_now": "no", "date": "2026-02-01"}, "started it, but gave"),
    ({"taking_now": "no", "dose_amount": "5", "dose_unit": "mg"}, "a dose is saved with its start"),
    ({"taking_now": "past", "plan_from_1": "2020-01-01", "plan_to_1": "9999-01-01"}, "the planned dates include today"),
    ({"taking_now": "no", "plan_from_1": "2020-01-01", "plan_to_1": "9999-01-01"}, "the planned dates include today"),
    ({"taking_now": "no", "plan_from_1": TODAY, "plan_to_1": TODAY}, "the planned dates include today"),
])
def test_answers_that_dont_fit_together_are_refused_and_kept_on_the_form(fx, page, form, why):
    r = _add(page, name="Atorvastatin", **form)
    assert r.status_code == 422 and why in _text(r.text) and 'value="Atorvastatin"' in r.text
    assert not _log(fx).items


def test_one_taken_before_may_have_stopped_inside_its_planned_dates(fx, page):
    plan = {"plan_from_1": "2020-01-01", "plan_to_1": "9999-01-01"}
    assert _add(page, name="Famotidine", taking_now="past", stop_date=TODAY, **plan).status_code == 422  # not before today
    assert _add(page, name="Atorvastatin", taking_now="past", stop_date="2020-02-01", **plan).status_code == 303
    log = _log(fx)
    assert [log.state(i, TODAY)[0] for i in log.items] == [None] and not log.open


def test_one_not_begun_may_be_planned_from_a_later_day(fx, page):
    assert _add(page, name="Atorvastatin", taking_now="no", plan_from_1="9998-01-01", plan_to_1="9999-01-01").status_code == 303
    log = _log(fx)
    assert [log.state(i, TODAY)[0] for i in log.items] == ["planned"]


def test_the_stop_date_says_what_it_means(fx, page):
    _item(fx, MET, "Metformin")
    shown = page.get("/medications?profile=pa").text
    assert "Last taken before" not in shown
    stop = shown.split('value="stop"')[1].split("</form>")[0]
    assert "Date you stopped" in stop and "The first day you no longer took it" in stop


def test_a_corrected_name_keeps_the_earlier_one_even_with_no_ingredient_listed():
    log = regimen.Log()
    log.apply("pa", {"kind": regimen.ADDED, "item_id": MET, "name": "Metfromin", "item_kind": "rx"})
    log.apply("pa", {"kind": regimen.RENAMED, "item_id": MET, "name": "Metformin", "ingredients": ["Metformin"]})
    item = log.items[MET]
    assert item["former_names"] == ["Metfromin"]
    assert item["rxcui_ingredients"] == [{"name": "Metformin", "rxcui": None, "aka": ["Metfromin"]}]


def test_a_start_after_the_name_was_corrected_still_raises_the_earlier_names_red_flag(fx, page):
    _rule(fx)
    _item(fx, MET, "Ciprofloxacin", start=None)
    _put(fx, regimen.RENAMED, "2026-01-06T09:00:00Z", item_id=MET, name="Zindlefloxin", ingredients=["Zindlefloxin"])
    assert _hits(fx) == []
    _put(fx, regimen.STARTED, "2026-01-07T09:00:00Z", item_id=MET, date="2026-01-07", precision="day")
    assert _hits(fx) == ["sr-fq-start.start"]


def test_a_corrected_name_keeps_the_history_and_the_earlier_name_is_shown(fx, page):
    _item(fx, MET, "Metformin 500 mg")
    before = _log(fx).periods
    assert _rename(page, MET, "Glucoform").status_code == 303
    log = _log(fx)
    assert log.items[MET]["name_entered"] == "Glucoform" and log.periods == before
    assert "Earlier name: Metformin 500 mg." in page.get("/medications?profile=pa").text


def test_a_strength_typed_in_the_name_is_saved_as_typed_with_no_dose_worked_out(fx, page):
    assert _add(page, name="Famotidine 20 mg", taking_now="yes").status_code == 303
    (item,), (p,) = _log(fx).items.values(), _log(fx).open.values()
    assert (item["name_entered"], p["dose_amount"]) == ("Famotidine 20 mg", None)


def test_entries_of_the_build_with_questions_still_load(fx, page):
    """`feat/medicine-questions` (never handed out) wrote answers and an undo that this build doesn't know. They are passed
    over, so what was undone there counts again here, a known limit."""
    _item(fx, MET, "Metformin")
    key = "dose_mismatch:0123456789abcdef:0:" + MET
    _put(fx, regimen.CHANGED, "2026-03-01T09:00:00Z", id="ev-00000000000000c1", item_id=MET, date="2026-02-20", precision="day", dose_amount=1000, dose_unit="mg",
         source="reconciled", reconciles=f"{key}#r1", save_id="s1")
    for action, more in (("update", {}), ("dismiss", {"claim": "c1", "about": [MET], "again": ["ev-0000000000000001"]}), ("choose", {"choice": "stop"})):
        _put(fx, reconcile.ANSWERED, "2026-03-01T09:00:01Z", id=f"ev-answer-{action}", key=key, action=action, item_id=MET, row_key="r1", **more)
    _put(fx, "reconciliation_undone", "2026-03-01T09:00:02Z", answer="ev-answer-update", log=["ev-00000000000000c1"])
    _put(fx, regimen.RENAMED, "2026-03-01T09:00:03Z", item_id=MET, name="Metformin XR", ingredients=["Metformin XR"])
    log = _log(fx)
    assert log.skipped == 0 and log.items[MET]["name_entered"] == "Metformin XR" and log.open[MET]["dose_amount"] == 1000  # the undone dose
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    with sqlite3.connect(fx.ctx.cache_db) as conn:  # as that build left the database
        conn.execute("ALTER TABLE reconciliation_items ADD COLUMN detail TEXT")
        conn.execute("UPDATE reconciliation_items SET detail = '{}'")
    conn.close()
    assert page.get("/medications?profile=pa").status_code == page.get("/?profile=pa").status_code == 200
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    assert reconcile.open_rows(fx.ctx.cache_db, fx.data_root, "pa") is not None
