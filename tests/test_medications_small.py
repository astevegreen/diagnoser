"""Small things on Medications, Home and the phone Form (follow-ups, 26 Dec 2026). Synthetic entries only."""

import html
from datetime import date, timedelta

from fastapi.testclient import TestClient

from diagnoser import events, medications, phone, regimen
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8781
ORIGIN = f"http://127.0.0.1:{PORT}"


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _post(c, data):
    r = c.post("/medications/pa", data=data, headers={"Origin": ORIGIN})
    assert r.status_code == 303, r.text
    return r


def _item_id(fx, name):
    return next(k for k, v in medications.load(fx.data_root, "pa").items.items() if v["name_entered"] == name)


def test_medications_and_home_say_since_when_it_is_taken_beside_the_present_dose(fx):
    c = _client(fx)
    _post(c, {"action": "add", "name": "Examplestatin", "item_kind": "rx", "date": "2025-03-01", "dose_amount": "10", "dose_unit": "mg"})
    item = _item_id(fx, "Examplestatin")
    _post(c, {"action": "change", "item_id": item, "date": "2026-06-01", "dose_amount": "20", "dose_unit": "mg"})
    (row,) = [r for r in medications.page_model(fx.data_root, "pa")["current"] if r["item"]["item_id"] == item]
    assert (row["since"], row["taking_since"]) == ("2026-06-01", "2025-03-01")
    assert "20 mg</span>, since 1 Jun 2026; taking it since 1 Mar 2025" in c.get("/medications?profile=pa").text
    assert "since 1 Jun 2026; taking it since 1 Mar 2025" in c.get("/?profile=pa").text


def test_since_when_isnt_said_twice_or_when_nobody_gave_the_first_day(fx):
    c = _client(fx)
    _post(c, {"action": "add", "name": "Onlyone", "item_kind": "rx", "date": "2025-03-01", "dose_amount": "10", "dose_unit": "mg"})
    _post(c, {"action": "add", "name": "Nodate", "item_kind": "rx", "dose_amount": "10", "dose_unit": "mg", "taking_now": "yes"})
    _post(c, {"action": "change", "item_id": _item_id(fx, "Nodate"), "date": "2026-06-01", "dose_amount": "5", "dose_unit": "mg"})
    assert {r["item"]["name_entered"]: r["taking_since"] for r in medications.page_model(fx.data_root, "pa")["current"]
            if r["item"]["name_entered"] in ("Onlyone", "Nodate")} == {"Onlyone": None, "Nodate": None}


def test_a_planned_medicine_started_on_its_first_planned_day_can_be_cancelled_today(fx):
    c = _client(fx)
    today = date.today()
    first, last = (today + timedelta(days=5)).isoformat(), (today + timedelta(days=20)).isoformat()
    _post(c, {"action": "add", "name": "Examplecillin", "item_kind": "rx", "dose_amount": "5", "dose_unit": "mg",
              "plan_from_1": first, "plan_to_1": last})
    item = _item_id(fx, "Examplecillin")
    assert medications.load(fx.data_root, "pa").open[item]["start_date"] == first
    _post(c, {"action": "stop", "item_id": item, "stop_reason": "not needed"})  # an empty date is today
    (stop,) = [ev for _, ev in events.read(fx.data_root, (regimen.STOPPED,), "pa") if ev["item_id"] == item]
    assert (stop.get("date"), stop["precision"], stop["local_date"]) == (None, "unknown", today.isoformat())
    later = (today + timedelta(days=10)).isoformat()
    model = medications.page_model(fx.data_root, "pa", later)
    assert item in model["never_taken"] and not [r for r in model["current"] + model["planned"] if r["item"]["item_id"] == item]
    (h,) = [h for h in model["history"] if h["name"] == "Examplecillin"]
    assert h["never_taken"] and h["stop"] == "before the first planned day" and h["stop_reason"] == "not needed"


def test_a_typed_stop_date_before_the_first_planned_day_isnt_lost_without_a_word(fx):
    c = _client(fx)
    today = date.today()
    first = (today + timedelta(days=5)).isoformat()
    _post(c, {"action": "add", "name": "Examplecillin", "item_kind": "rx", "dose_amount": "5", "dose_unit": "mg",
              "plan_from_1": first, "plan_to_1": (today + timedelta(days=20)).isoformat()})
    item = _item_id(fx, "Examplecillin")
    for typed in ((today - timedelta(days=3)).isoformat(), str(today.year - 1)):
        r = c.post("/medications/pa", data={"action": "stop", "item_id": item, "date": typed}, headers={"Origin": ORIGIN})
        assert r.status_code == 422 and "can't keep its own date" in html.unescape(r.text) and first in r.text, typed
    assert not [ev for _, ev in events.read(fx.data_root, (regimen.STOPPED,), "pa") if ev["item_id"] == item]
    _post(c, {"action": "stop", "item_id": item, "date": today.isoformat()})  # today's date, as the form fills it in
    (stop,) = [ev for _, ev in events.read(fx.data_root, (regimen.STOPPED,), "pa") if ev["item_id"] == item]
    assert (stop.get("date"), stop["precision"]) == (None, "unknown")


def test_a_stop_before_the_start_is_still_refused_when_it_isnt_a_plan_that_never_began(fx):
    c = _client(fx)
    today = date.today()
    first = (today + timedelta(days=5)).isoformat()
    _post(c, {"action": "add", "name": "Examplecillin", "item_kind": "rx", "dose_amount": "5", "dose_unit": "mg",
              "plan_from_1": first, "plan_to_1": (today + timedelta(days=20)).isoformat()})
    item = _item_id(fx, "Examplecillin")
    r = c.post("/medications/pa", data={"action": "stop", "item_id": item, "side_effect": "yes"}, headers={"Origin": ORIGIN})
    assert r.status_code == 422 and "before the period started" in r.text  # a side effect came from a dose


def test_past_medications_leaves_out_a_dose_put_right_the_same_day(fx):
    c = _client(fx)
    _post(c, {"action": "add", "name": "Examplepril", "item_kind": "rx", "date": "2026-01-05", "dose_amount": "50", "dose_unit": "mg"})
    item = _item_id(fx, "Examplepril")
    _post(c, {"action": "change", "item_id": item, "date": "2026-01-05", "dose_amount": "5", "dose_unit": "mg"})
    _post(c, {"action": "stop", "item_id": item, "date": "2026-03-01"})
    rows = [(h["dose"], h["start"], h["stop"]) for h in medications.page_model(fx.data_root, "pa")["history"] if h["name"] == "Examplepril"]
    assert rows == [("5 mg", "2026-01-05", "2026-03-01")]


def test_the_phone_form_leaves_out_a_medicine_whose_only_start_was_taken_back(fx):
    c = _client(fx)
    _post(c, {"action": "add", "name": "Takenback", "item_kind": "rx", "date": "2026-01-05", "dose_amount": "5", "dose_unit": "mg"})
    _post(c, {"action": "add", "name": "Notstarted", "item_kind": "rx"})
    item = _item_id(fx, "Takenback")
    assert "Takenback" in [i["name"] for i in phone.current_items(fx.data_root)["pa"]]
    (start,) = medications.load(fx.data_root, "pa").entries[item]
    _post(c, {"action": "take_back", "item_id": item, "entry_id": start["id"], "newest": start["id"]})
    names = [i["name"] for i in phone.current_items(fx.data_root)["pa"]]
    assert "Takenback" not in names and "Notstarted" in names
