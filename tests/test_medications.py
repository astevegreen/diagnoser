"""The Medications page: the log as events, written only by the owner on the page (PLAN §5.2, §4.5, §6 M2a)."""

import re
import sqlite3
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from diagnoser import brief, cli, events, medications, regimen
from diagnoser.dates import day_words
from diagnoser.errors import UserError
from diagnoser.fixtures import EMAIL, MRN, OWNER, SSN
from diagnoser.rebuild import build
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8775
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _post(c, data, profile="pa"):
    return c.post(f"/medications/{profile}", data=data, headers=POST)


def _log(fx, profile="pa"):
    return medications.load(fx.data_root, profile)


def _item(log, name):
    return next(i for i in log.items.values() if i["name_entered"] == name)


def _add(c, name="Examplestatin", **extra):
    data = {"action": "add", "name": name, "item_kind": "rx"} | extra
    r = _post(c, data)
    assert r.status_code == 303, r.text
    return r


def test_the_page_renders_for_each_profile(fx):
    c = _client(fx)
    r = c.get("/medications")
    assert r.status_code == 200 and "Medications" in r.text and "never been confirmed" in r.text
    assert c.get("/medications?profile=pb").status_code == 200
    assert re.findall(r"<script\b[^>]*>.*?</script>", r.text, re.I | re.S) == [
        '<script src="/static/enhance.js" integrity="' + re.search(r'integrity="(sha256-[^"]+)"', r.text).group(1) + '" defer></script>'
    ]
    home = c.get("/").text
    assert 'href="/medications"' in home or 'href="/medications?' in home


def test_the_page_says_that_it_does_not_check_medicines_together(fx):
    c = _client(fx)
    said = "Diagnoser doesn’t check whether medicines go together. Ask a pharmacist."  # owner, 26 Dec 2026
    page = c.get("/medications?profile=pa").text
    assert page.count(said) == 1 and page.index(said) < page.index('id="current"')
    assert said in c.get("/medications?profile=pb").text  # with an empty list too


def test_add_and_start_in_one_step(fx):
    c = _client(fx)
    r = _add(c, date="2026-01-05", dose_amount="20", dose_unit="mg", frequency="once a day", frequency_text="at night", reason="lipids")
    assert "msg=med_added" in r.headers["location"]
    log = _log(fx)
    it = _item(log, "Examplestatin")
    assert it["rxcui_ingredients"] == [{"name": "Examplestatin", "rxcui": None}]  # a single drug's ingredient is its name
    p = log.open[it["item_id"]]
    assert (p["start_date"], p["start_precision"], p["dose_amount"], p["dose_unit"]) == ("2026-01-05", "day", 20.0, "mg")
    assert p["frequency"] == '{"per_day":1,"text":"at night"}'
    page = c.get(r.headers["location"]).text
    assert "Examplestatin" in page and "20 mg once a day, at night" in page and "since 2026-01-05" in page


def test_add_a_multi_ingredient_supplement_without_starting(fx):
    c = _client(fx)
    _add(c, name="Bone blend", item_kind="supplement", ingredients="Vitamin D3\nVitamin K2, Calcium", form_route="capsule, by mouth")
    log = _log(fx)
    it = _item(log, "Bone blend")
    assert [i["name"] for i in it["rxcui_ingredients"]] == ["Vitamin D3", "Vitamin K2", "Calcium"]
    assert it["form_route"] == "capsule, by mouth" and it["item_id"] not in log.open
    assert "Start again, or for the first time" in _client(fx).get("/medications").text


def test_a_dose_change_keeps_the_history(fx):
    c = _client(fx)
    _add(c, date="2026-01-05", dose_amount="20", dose_unit="mg")
    item_id = _item(_log(fx), "Examplestatin")["item_id"]
    r = _post(c, {"action": "change", "item_id": item_id, "date": "2026-03-01", "dose_amount": "40", "dose_unit": "mg", "notes": "LDL high"})
    assert "msg=med_changed" in r.headers["location"]
    log = _log(fx)
    assert [(p["start_date"], p["stop_date"], p["dose_amount"]) for p in log.periods] == [("2026-01-05", "2026-03-01", 20.0), ("2026-03-01", None, 40.0)]


def test_stop_with_a_side_effect(fx):
    c = _client(fx)
    _add(c, date="2026-01-05", dose_amount="20", dose_unit="mg")
    item_id = _item(_log(fx), "Examplestatin")["item_id"]
    r = _post(c, {"action": "stop", "item_id": item_id, "date": "2026-02", "stop_reason": "muscle aches", "side_effect": "yes"})
    assert "msg=med_stopped" in r.headers["location"]
    log = _log(fx)
    assert not log.open
    p = log.periods[0]
    assert (p["stop_date"], p["stop_precision"], p["stop_reason"], p["stopped_for_side_effect"]) == ("2026-02", "month", "muscle aches", 1)
    page = c.get("/medications").text
    assert "<strong>side effect</strong>: muscle aches" in page


def test_date_precision_follows_the_shape(fx):
    c = _client(fx)
    _add(c, name="Old pill", date="2019", dose_amount="1")
    p = next(iter(_log(fx).open.values()))
    assert (p["start_date"], p["start_precision"]) == ("2019", "year")
    _add(c, name="Unknown start", item_kind="otc", dose_amount="1")  # a dose but no date: started, date unknown
    p = _log(fx).open[_item(_log(fx), "Unknown start")["item_id"]]
    assert (p["start_date"], p["start_precision"]) == (None, "unknown")


@pytest.mark.parametrize(
    "data, reason",
    [
        ({"action": "add", "name": "", "item_kind": "rx"}, "give the item a name"),
        ({"action": "add", "name": "X", "item_kind": "herb"}, "pick what kind"),
        ({"action": "add", "name": "X", "item_kind": "rx", "date": "last year"}, "YYYY-MM-DD"),
        ({"action": "add", "name": "X", "item_kind": "rx", "dose_amount": "lots"}, "dose amount"),
        ({"action": "add", "name": "X", "item_kind": "rx", "dose_amount": "1", "frequency": "hourly"}, "frequency"),
        ({"action": "add", "name": "X", "item_kind": "rx", "date": "2026-02-30"}, "real date"),
        ({"action": "stop", "item_id": "it-0000000000000000"}, "on this profile"),
        ({"action": "explode"}, "unknown action"),
    ],
)
def test_a_bad_entry_is_refused_and_nothing_is_written(fx, data, reason):
    r = _post(_client(fx), data)
    assert r.status_code == 422 and reason in r.text
    assert events.read(fx.data_root, regimen.EVENT_KINDS) == []


@pytest.mark.parametrize("field", ["name", "ingredients", "form_route", "reason", "dose_unit", "frequency_text"])
def test_an_identifier_typed_into_the_add_form_is_refused(fx, field):
    data = {"action": "add", "name": "Examplestatin", "item_kind": "rx", "date": "2026-01-05", "frequency": "once a day"}
    r = _post(_client(fx), data | {field: f"see {SSN}"})
    assert r.status_code == 422 and "an identifier is in what you typed" in r.text and SSN not in r.text
    assert events.read(fx.data_root, regimen.EVENT_KINDS) == []


@pytest.mark.parametrize(
    "data",
    [
        {"action": "start", "reason": f"per {OWNER}"},
        {"action": "start", "dose_amount": "1", "dose_unit": f"{MRN} mg"},
        {"action": "start", "dose_amount": "1", "frequency": "once a day", "frequency_text": f"call {EMAIL}"},
        {"action": "change", "dose_amount": "40", "notes": f"from {OWNER}"},
        {"action": "change", "dose_amount": "40", "dose_unit": f"{SSN}"},
        {"action": "stop", "stop_reason": f"told by {OWNER}"},
    ],
)
def test_an_identifier_typed_into_an_item_form_is_refused(fx, data):
    c = _client(fx)
    _add(c, name="Started", date="2026-01-05", dose_amount="20")
    _add(c, name="Not started")
    log = _log(fx)
    item = _item(log, "Not started" if data["action"] == "start" else "Started")["item_id"]
    before = events.read(fx.data_root, regimen.EVENT_KINDS)
    r = _post(c, data | {"item_id": item, "date": "2026-02-01"})
    assert r.status_code == 422 and "an identifier is in what you typed" in r.text
    assert events.read(fx.data_root, regimen.EVENT_KINDS) == before


def test_the_log_refuses_what_the_replay_would_skip(fx):
    c = _client(fx)
    _add(c, date="2026-03-01", dose_amount="20")
    item_id = _item(_log(fx), "Examplestatin")["item_id"]
    before = len(events.read(fx.data_root, regimen.EVENT_KINDS))
    r = _post(c, {"action": "start", "item_id": item_id, "date": "2026-04-01", "dose_amount": "20"})  # already open
    assert r.status_code == 422 and "already has an open period" in r.text
    r = _post(c, {"action": "stop", "item_id": item_id, "date": "2026-02-01"})  # before it started
    assert r.status_code == 422 and "before the period started" in r.text
    r = _post(c, {"action": "change", "item_id": item_id, "date": "2026-04-01"})
    assert r.status_code == 422 and "give the new dose" in r.text
    assert len(events.read(fx.data_root, regimen.EVENT_KINDS)) == before


def test_an_item_of_another_profile_is_refused(fx):
    c = _client(fx)
    _add(c, date="2026-01-05", dose_amount="20")
    item_id = _item(_log(fx), "Examplestatin")["item_id"]
    r = _post(c, {"action": "stop", "item_id": item_id}, profile="pb")
    assert r.status_code == 422
    assert _log(fx).open  # still running for pa


def _shown(root, profile="pa"):
    """What the page sends back of the current list it showed."""
    return [c["shown"] for c in medications.page_model(root, profile)["current"]]


def test_confirm_takes_only_the_ticked_items(fx):
    c = _client(fx)
    _add(c, name="A drug", date="2026-01-05", dose_amount="1")
    _add(c, name="B drug", date="2026-01-05", dose_amount="1")
    log = _log(fx)
    a = _item(log, "A drug")["item_id"]
    r = _post(c, {"action": "confirm", "items": [a, "it-ffffffffffffffff"], "shown": _shown(fx.data_root)})
    assert "msg=med_confirmed" in r.headers["location"]
    confirmed = _log(fx).confirmed["pa"]
    assert confirmed["items"] == [a]
    page = c.get("/medications").text
    assert "Last confirmed" in page and "(0 days ago)" in page and "never been confirmed" not in page


def test_stale_after_thirty_days(fx):
    events.append(fx.data_root, "pa", "desktop", events.new(regimen.CONFIRMED, "2026-01-01T09:00:00Z", date="2026-01-01", items=[]))
    assert medications.page_model(fx.data_root, "pa", today="2026-01-31")["stale"] is False
    assert medications.page_model(fx.data_root, "pa", today="2026-02-01")["stale"] is True


def test_post_needs_the_origin_and_a_known_profile(fx):
    c = _client(fx)
    r = c.post("/medications/pa", data={"action": "add", "name": "X", "item_kind": "rx"})
    assert r.status_code in (400, 403)
    r = _post(c, {"action": "add", "name": "X", "item_kind": "rx"}, profile="zz")
    assert r.status_code == 303 and r.headers["location"] == "/medications"
    assert events.read(fx.data_root, regimen.EVENT_KINDS) == []


def test_rebuild_matches_the_page(fx):
    c = _client(fx)
    _add(c, date="2026-01-05", dose_amount="20", dose_unit="mg")
    item_id = _item(_log(fx), "Examplestatin")["item_id"]
    _post(c, {"action": "change", "item_id": item_id, "date": "2026-03-01", "dose_amount": "40", "dose_unit": "mg"})
    conn = sqlite3.connect(":memory:")
    counts = build(conn, fx.data_root)
    assert (counts["regimen_items"], counts["regimen_periods"], counts["regimen_events_skipped"]) == (1, 2, 0)
    on = regimen.regimen_on(conn, "pa", "2026-02-01")
    assert [(p["name_entered"], p["dose_amount"]) for p in on] == [("Examplestatin", 20.0)]


def test_no_cli_path_writes_the_log():
    names = set(cli.ALLOWLIST)
    assert not any(re.search(r"med|regimen", n) for n in names - {"regimen"}), names
    for _name, (_milestone, text) in cli.ALLOWLIST.items():
        assert "confirm" not in text.lower() or "page" in text.lower()


def test_an_empty_stop_date_means_today(fx):
    from datetime import date

    c = _client(fx)
    _add(c, date="2026-01-05", dose_amount="20")
    item_id = _item(_log(fx), "Examplestatin")["item_id"]
    r = _post(c, {"action": "stop", "item_id": item_id, "date": ""})
    assert "msg=med_stopped" in r.headers["location"]
    p = _log(fx).periods[0]
    assert (p["stop_date"], p["stop_precision"]) == (date.today().isoformat(), "day")


def test_a_post_after_a_future_stamped_event_still_replays_in_order(fx):
    c = _client(fx)
    item_id = "it-00000000000000aa"
    events.append(fx.data_root, "pa", "laptop", events.new(regimen.ADDED, "2099-01-01T00:00:00Z", item_id=item_id, name="Ahead",
                                                          item_kind="rx", ingredients=["Ahead"], form_route=None))
    r = _post(c, {"action": "start", "item_id": item_id, "date": "2026-01-05", "dose_amount": "1"})
    assert "msg=med_started" in r.headers["location"]
    log = _log(fx)
    assert log.skipped == 0 and item_id in log.open


def test_a_frequency_note_needs_a_frequency(fx):
    r = _post(_client(fx), {"action": "add", "name": "X", "item_kind": "rx", "dose_amount": "1", "frequency_text": "at night"})
    assert r.status_code == 422 and "then add the note" in r.text
    assert events.read(fx.data_root, regimen.EVENT_KINDS) == []


# ---- entries stored for a later day, from before the page refused them ------------------


LATER = "2099-01-01"


def _stored_later(fx, kind, **ev):
    """A started item plus one later-dated event, written as they were before such a date was refused."""
    item_id = "it-00000000000000bb"
    for n, (k, fields) in enumerate([
        (regimen.ADDED, {"name": "Laterol", "item_kind": "rx", "ingredients": ["Laterol"], "form_route": None}),
        (regimen.STARTED, {"date": "2020-01-01", "precision": "day", "dose_amount": 10, "dose_unit": "mg"}),
        (kind, ev),
    ]):
        events.append(fx.data_root, "pa", "laptop", events.new(k, f"2021-01-0{n + 1}T00:00:00Z", item_id=item_id, **fields))
    return item_id


def _brief_doses(fx):
    assert _log(fx).skipped == 0, _log(fx).skipped
    conn = sqlite3.connect(":memory:")
    try:
        build(conn, fx.data_root)
        items = brief._medications(conn, "pa", brief.LIMITS)["rows"]
    finally:
        conn.close()
    return [i["dose"] for i in items if i["name"] == "Laterol"]


def _current_list(page):
    return page.split('id="confirm"', 1)[1].split("</form>", 1)[0]


def _forms(page):
    """The page without the current list and without what takes an entry back, which a later day's entry has too."""
    return re.sub(r'<div id="mistakes">.*?</div>', "", page.replace(_current_list(page), ""), flags=re.S)


def test_a_stop_stored_for_a_later_day_shows_when_it_takes_effect_and_no_forms(fx):
    item_id = _stored_later(fx, regimen.STOPPED, date=LATER, precision="day")
    page = _client(fx).get("/medications").text
    assert f"Its stop takes effect on {day_words(LATER)}" in _current_list(page)
    assert f'name="item_id" value="{item_id}"' not in _forms(page)


def test_a_dose_change_stored_for_a_later_day_counts_from_its_day(fx):
    item_id = _stored_later(fx, regimen.CHANGED, date=LATER, precision="day", dose_amount=40, dose_unit="mg")

    assert _brief_doses(fx) == ["10 mg"]
    page = _client(fx).get("/medications").text
    current = _current_list(page)
    assert "10 mg" in current and "since 1 Jan 2020" in current
    assert f"A dose change takes effect on {day_words(LATER)}" in current
    assert f'name="item_id" value="{item_id}"' not in _forms(page)
    log = _log(fx)
    assert log.state(item_id, LATER)[1]["dose_amount"] == 40.0  # from its day


def test_a_start_stored_for_a_later_day_still_counts_as_now(fx):
    _stored_later(fx, regimen.STOPPED, date="2020-06-01", precision="day")
    events.append(fx.data_root, "pa", "laptop", events.new(regimen.STARTED, "2021-02-01T00:00:00Z", item_id="it-00000000000000bb",
                                                          date=LATER, precision="day", dose_amount=5, dose_unit="mg"))
    assert _brief_doses(fx) == ["5 mg"]


def test_one_phone_answer_on_two_items_is_flagged_until_the_owner_acts_on_one(fx):
    items = {"it-00000000000000c1": "Twinol", "it-00000000000000c2": "Twinex"}
    for n, (item_id, name) in enumerate(items.items()):
        machine = ("desktop", "laptop")[n]
        events.append(fx.data_root, "pa", machine, events.new(regimen.ADDED, f"2021-01-01T00:00:0{n}Z", item_id=item_id, name=name,
                                                              item_kind="rx", ingredients=[name]))
        events.append(fx.data_root, "pa", machine, events.new(regimen.STARTED, "2021-02-01T00:00:00Z", item_id=item_id, date="2021-02-01",
                                                              precision="day", via="phone", response_id="resp-twin-1"))
    c = _client(fx)
    page = c.get("/medications").text
    assert "One phone answer (a start) is logged for both Twinex and Twinol" in page
    assert "One phone answer" not in c.get("/medications?profile=pb").text

    # an ordinary dose change doesn't say the twin was seen: it may have been entered before the other machine's copy synced
    assert _post(c, {"action": "change", "item_id": "it-00000000000000c1", "date": "2021-03-01", "dose_amount": "2"}).status_code == 303
    assert "One phone answer" in c.get("/medications?profile=pa").text

    assert _post(c, {"action": "stop", "item_id": "it-00000000000000c2", "date": "2021-02-01"}).status_code == 303
    after = c.get("/medications?profile=pa").text
    assert "Twinol" in after and "One phone answer" not in after


def test_a_start_and_a_change_both_stored_for_later_days_still_count_as_now(fx):
    item_id = _stored_later(fx, regimen.STOPPED, date="2020-06-01", precision="day")
    for ts, kind, day, dose in (("2021-02-01", regimen.STARTED, LATER, 5), ("2021-02-02", regimen.CHANGED, "2099-02-01", 7)):
        events.append(fx.data_root, "pa", "laptop", events.new(kind, f"{ts}T00:00:00Z", item_id=item_id, date=day, precision="day",
                                                              dose_amount=dose, dose_unit="mg"))
    assert _brief_doses(fx) == ["7 mg"]  # nothing of the course has started, so the open period counts, as a lone start does
    log = _log(fx)
    today = "2026-12-22"
    assert log.state(item_id, today)[0] == "current" and log.waits(item_id, today) is None


def test_a_planned_item_with_a_later_stop_says_when_it_takes_effect(fx):
    item_id = _stored_later(fx, regimen.PLANNED, ranges=[{"from": "2098-01-01", "to": "2098-02-01"}])
    events.append(fx.data_root, "pa", "laptop", events.new(regimen.STOPPED, "2021-03-01T00:00:00Z", item_id=item_id, date=LATER,
                                                          precision="day"))
    planned = _client(fx).get("/medications").text.split('id="planned"', 1)[1].split("</ul>", 1)[0]
    assert "Laterol" in planned and f"Its stop takes effect on {day_words(LATER)}" in planned


def test_an_item_whose_plan_has_ended_can_still_be_stopped(fx):
    c = _client(fx)
    first, last = date.today() - timedelta(days=30), date.today() - timedelta(days=10)
    _add(c, date=first.isoformat(), plan_from_1=first.isoformat(), plan_to_1=last.isoformat())
    item_id = _item(_log(fx), "Examplestatin")["item_id"]
    page = c.get("/medications?profile=pa").text
    (form,) = [f for f in re.findall(r"<form[^>]*>.*?</form>", page, re.S) if 'value="stop"' in f and item_id in f]
    assert f'name="date" value="{(last + timedelta(days=1)).isoformat()}"' in form

    stopped = (date.today() - timedelta(days=20)).isoformat()
    r = _post(c, {"action": "stop", "item_id": item_id, "date": stopped, "stop_reason": "made me queasy", "side_effect": "yes"})
    assert r.status_code == 303 and "med_stopped" in r.headers["location"]
    (piece,) = [p for p in _log(fx).effective() if p["item_id"] == item_id]
    assert (piece["stop_date"], piece["stop_reason"], piece["stopped_for_side_effect"]) == (stopped, "made me queasy", 1)
    page = c.get("/medications?profile=pa").text
    assert "planned dates ended" not in page and "made me queasy" in page


def _real_client(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert c.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return state, c


def test_auto_lookup_setting_default_and_roundtrip(fx):
    from diagnoser.config import ConfigError, MachineConfig

    cfg = MachineConfig()
    assert cfg.auto_lookup_med_names is False
    parsed = MachineConfig.from_toml(cfg.to_toml())
    assert parsed.auto_lookup_med_names is False

    cfg.auto_lookup_med_names = True
    assert MachineConfig.from_toml(cfg.to_toml()).auto_lookup_med_names is True

    with pytest.raises(ConfigError, match="true or false"):
        MachineConfig.from_toml('[medications]\nauto_lookup_names = "yes"\n')


def test_auto_lookup_toggle_and_bg_trigger(fx, monkeypatch):
    from diagnoser import gates, rebuild, rxnorm, setup_actions

    state, c = _real_client(fx)
    r = c.get("/medications?profile=pa")
    assert r.status_code == 200
    assert 'id="med-auto-lookup"' in r.text

    calls = []
    monkeypatch.setattr(setup_actions, "run_refs_action", lambda s, cfg, **kw: calls.append("refs") or "ok")
    monkeypatch.setattr(rebuild, "run_rebuild", lambda ctx, cfg: ({}, 0))
    monkeypatch.setattr(rxnorm, "pending_names", lambda root, profile=None: ["Examplestatin"])

    # Default OFF: saving a medication does not run lookup
    _add(c, name="Examplestatin")
    assert state.bg_refs_thread is None
    assert calls == []

    # Toggle ON via page
    t = c.post("/medications/pa/auto-lookup", data={"auto_lookup_names": "on"}, headers=POST)
    assert t.status_code == 303 and "msg=auto_lookup_on" in t.headers["location"]
    assert fx.ctx.load().auto_lookup_med_names is True

    # Real mode + encrypted: spawns background thread that calls run_refs_action
    _add(c, name="Samplestatin")
    assert state.bg_refs_thread is not None
    state.bg_refs_thread.join(timeout=5)
    assert not state.bg_refs_thread.is_alive()
    assert calls == ["refs"]

    # Unencrypted portable machine (GateRefused): lookup is refused, save still succeeds
    calls.clear()
    state.bg_refs_thread = None

    def _refuse(ctx, cfg, *, what=""):
        if what == "Look up medication names":
            raise gates.GateRefused("BitLocker is off")

    monkeypatch.setattr(gates, "check_encryption", _refuse)
    _add(c, name="Otherstatin")
    assert state.bg_refs_thread is None
    assert calls == []

    # Toggle OFF via page
    t_off = c.post("/medications/pa/auto-lookup", data={}, headers=POST)
    assert t_off.status_code == 303 and "msg=auto_lookup_off" in t_off.headers["location"]
    assert fx.ctx.load().auto_lookup_med_names is False


def test_auto_lookup_refused_in_fixtures_mode(fx, monkeypatch):
    from diagnoser import rxnorm, setup_actions

    cfg = fx.ctx.load()
    cfg.auto_lookup_med_names = True
    fx.ctx.save(cfg)

    calls = []
    monkeypatch.setattr(setup_actions, "run_refs_action", lambda s, c: calls.append("refs") or "ok")
    monkeypatch.setattr(rxnorm, "pending_names", lambda root, profile=None: ["Examplestatin"])

    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    _add(c, name="Examplestatin")
    assert state.bg_refs_thread is None
    assert calls == []


def test_correct_start_date_full_partial_unknown_and_guards(fx):
    c = _client(fx)
    d1 = (date.today() - timedelta(days=90)).isoformat()
    d2 = (date.today() - timedelta(days=60)).isoformat()
    d3 = (date.today() - timedelta(days=40)).isoformat()
    d4 = (date.today() - timedelta(days=20)).isoformat()
    d_change = (date.today() - timedelta(days=10)).isoformat()
    d_future = (date.today() + timedelta(days=10)).isoformat()

    # First course stopped at d2
    _add(c, name="SynthMed", date=d1, dose_amount="10", dose_unit="mg")
    item_id = next(iter(_log(fx).items))
    assert _post(c, {"action": "stop", "item_id": item_id, "date": d2}).status_code == 303

    # Second course started at d3, dose changed at d_change
    assert _post(c, {"action": "start", "item_id": item_id, "date": d3, "dose_amount": "20", "dose_unit": "mg"}).status_code == 303
    assert _post(c, {"action": "change", "item_id": item_id, "date": d_change, "dose_amount": "25", "dose_unit": "mg"}).status_code == 303

    # Reject before previous course stop
    r_before = _post(c, {"action": "fix_start", "item_id": item_id, "date": (date.today() - timedelta(days=70)).isoformat()})
    assert r_before.status_code == 422 and "before the item&#39;s last stop" in r_before.text

    # Reject after first dose change
    r_after = _post(c, {"action": "fix_start", "item_id": item_id, "date": (date.today() - timedelta(days=5)).isoformat()})
    assert r_after.status_code == 422 and "after the item&#39;s first dose change" in r_after.text

    # Reject future date without plan
    r_future = _post(c, {"action": "fix_start", "item_id": item_id, "date": d_future})
    assert r_future.status_code == 422

    # Valid full-day correction updates first period of open course
    r_ok = _post(c, {"action": "fix_start", "item_id": item_id, "date": d4})
    assert r_ok.status_code == 303 and "med_start_corrected" in r_ok.headers["location"]
    open_course = [p for p in _log(fx).effective() if p["item_id"] == item_id][-2]
    assert (open_course["start_date"], open_course["start_precision"]) == (d4, "day")

    # Partial month correction
    partial_month = (date.today() - timedelta(days=45)).strftime("%Y-%m")
    r_month = _post(c, {"action": "fix_start", "item_id": item_id, "date": "", "date_partial": partial_month})
    assert r_month.status_code == 303 and "med_start_corrected" in r_month.headers["location"]
    open_course = [p for p in _log(fx).effective() if p["item_id"] == item_id][-2]
    assert (open_course["start_date"], open_course["start_precision"]) == (partial_month, "month")

    # Unknown date correction
    r_unk = _post(c, {"action": "fix_start", "item_id": item_id, "date": "", "date_partial": ""})
    assert r_unk.status_code == 303 and "med_start_corrected" in r_unk.headers["location"]
    open_course = [p for p in _log(fx).effective() if p["item_id"] == item_id][-2]
    assert (open_course["start_date"], open_course["start_precision"]) == (None, "unknown")

    # Planned dates end guard (ended plan: today - 5 is not in the future, so it reaches Log._apply)
    p_from = (date.today() - timedelta(days=20)).isoformat()
    p_to = (date.today() - timedelta(days=10)).isoformat()
    _add(c, name="PlannedMed", date=p_from, dose_amount="5", dose_unit="mg", plan_from_1=p_from, plan_to_1=p_to)
    planned_id = [k for k, v in _log(fx).items.items() if v["name_entered"] == "PlannedMed"][0]
    r_plan_after = _post(c, {"action": "fix_start", "item_id": planned_id, "date": (date.today() - timedelta(days=5)).isoformat()})
    assert r_plan_after.status_code == 422 and "after the item&#39;s planned dates end" in r_plan_after.text

    # Card renders Correct start date form
    page = c.get("/medications?profile=pa").text
    assert 'value="fix_start"' in page
    assert "Correct start date" in page


def test_a_start_corrected_to_before_the_planned_dates_says_why_the_list_shows_another_day(fx):
    c = _client(fx)
    first = (date.today() - timedelta(days=20)).isoformat()
    last = (date.today() + timedelta(days=20)).isoformat()
    earlier = (date.today() - timedelta(days=30)).isoformat()
    _add(c, name="PlannedMed", date=first, dose_amount="5", dose_unit="mg", plan_from_1=first, plan_to_1=last)
    item_id = next(iter(_log(fx).items))

    r = _post(c, {"action": "fix_start", "item_id": item_id, "date": earlier})
    assert r.status_code == 303 and "msg=med_start_corrected_planned" in r.headers["location"]
    page = c.get(r.headers["location"]).text
    assert f"since {first}" in page and "The page still shows a planned first day" in page
    # A day inside the plan is the day shown, so the plain message stands.
    inside = (date.today() - timedelta(days=15)).isoformat()
    r = _post(c, {"action": "fix_start", "item_id": item_id, "date": inside})
    assert "msg=med_start_corrected_planned" not in r.headers["location"] and f"since {inside}" in c.get(r.headers["location"]).text


def _days_ago(n):
    return (date.today() - timedelta(days=n)).isoformat()


def _tendon_checkin(fx, day):
    """The tendon rule accepted, and a check-in on that day with its box ticked."""
    from diagnoser import issues, safety_drafts, safety_rules

    draft = next(d for d in safety_drafts.DRAFTS if d.draft_id == "sr-fq-tendon")
    safety_rules.accept(fx.data_root, "pa", "desktop", safety_drafts.resolve(draft, {"window": "during", "action": "help"}, {}, False))
    iid = "is-00000000000000a1"
    events.append(fx.data_root, "pa", "desktop", events.new(issues.REPORTED, issue_id=iid, issue="Zindle"))
    events.append(fx.data_root, "pa", "desktop", events.new(issues.CHECKIN, issue_id=iid, local_date=day, signs=["tendon_new"]))


def _logged_earlier(fx, *entries):
    """A medicine whose entries were saved two days ago, before the check-in: a test's own saves are a second apart."""
    item_id = "it-00000000000000c1"
    entries = ((regimen.ADDED, {"name": "Cipro", "item_kind": "rx", "ingredients": []}), *entries)
    for n, (kind, fields) in enumerate(entries):
        events.append(fx.data_root, "pa", "desktop", events.new(kind, f"{_days_ago(2)}T12:{n:02}:00Z", item_id=item_id, **fields))
    return item_id


def _flagged(c, r, msg):
    """The save went through, and its page says both what was saved and that it raised a red flag."""
    from diagnoser.serve.messages import MESSAGES

    assert r.status_code == 303 and r.headers["location"].endswith(f"msg={msg}_flag"), r.headers.get("location")
    page = c.get(r.headers["location"]).text
    return MESSAGES[msg][1] in page and "raises a red flag" in page and 'href="/issues"' in page


def test_every_save_that_can_raise_a_red_flag_has_a_message_for_it():
    from diagnoser.serve.messages import MESSAGES

    assert {k for k in MESSAGES if k.endswith("_flag")} == {f"{k}_flag" for k in medications.FLAGGED}
    for k in medications.FLAGGED:
        assert MESSAGES[k][0] == "ok" and MESSAGES[f"{k}_flag"][0] == "warn"


def test_a_medicine_added_late_says_when_it_raises_a_red_flag(fx):
    c = _client(fx)
    _tendon_checkin(fx, _days_ago(10))
    assert _add(c, name="Amoxicillin", date=_days_ago(20)).headers["location"].endswith("msg=med_added")
    r = _add(c, name="Cipro", date=_days_ago(5))
    assert r.headers["location"].endswith("msg=med_added")
    r = _add(c, name="Cipro XR", date=_days_ago(20), plan_from_1=_days_ago(20), plan_to_1=_days_ago(15))
    assert r.headers["location"].endswith("msg=med_added"), "its planned dates ended before the check-in"
    assert _flagged(c, _add(c, name="Cipro HC", date=_days_ago(20)), "med_added")
    # Stopped in a save of its own, however soon after: the banner stays until it is acknowledged.
    item_id = _item(_log(fx), "Cipro HC")["item_id"]
    _post(c, {"action": "stop", "item_id": item_id, "date": _days_ago(15)})
    from diagnoser import issues

    assert len(issues.load(fx.data_root, "pa").open_hits("pa")) == 1


def test_the_entries_of_one_form_share_an_id_no_other_save_has(fx):
    c = _client(fx)
    _add(c, name="Zindlestat", date=_days_ago(20), plan_from_1=_days_ago(20), plan_to_1=_days_ago(15))
    _add(c, name="Vorplestat")
    ids = [ev["save_id"] for _, ev in events.read(fx.data_root, regimen.EVENT_KINDS, "pa")]
    assert len(ids) == 4 and len(set(ids[:3])) == 1 and ids[3] != ids[0]


def test_starting_again_and_planned_dates_say_when_they_raise_a_red_flag(fx):
    c = _client(fx)
    item_id = _logged_earlier(fx, (regimen.STARTED, {"date": _days_ago(40), "precision": "day"}),
                              (regimen.STOPPED, {"date": _days_ago(30), "precision": "day"}))
    _tendon_checkin(fx, _days_ago(10))
    assert _flagged(c, _post(c, {"action": "start", "item_id": item_id, "date": _days_ago(20)}), "med_started")
    # The banner is there already, so the plan has nothing new to say.
    r = _post(c, {"action": "plan", "item_id": item_id, "plan_from_1": _days_ago(20), "plan_to_1": _days_ago(5)})
    assert r.headers["location"].endswith("msg=med_planned")


@pytest.mark.parametrize("dates,msg", [({"plan_from_1": 20, "plan_to_1": 5}, "med_planned"), ({}, "med_plan_cleared")])
def test_a_changed_plan_says_when_it_raises_a_red_flag(fx, dates, msg):
    c = _client(fx)
    item_id = _logged_earlier(fx, (regimen.STARTED, {"date": _days_ago(20), "precision": "day"}),
                              (regimen.PLANNED, {"ranges": [{"from": _days_ago(20), "to": _days_ago(15)}]}))
    _tendon_checkin(fx, _days_ago(10))
    same = _post(c, {"action": "plan", "item_id": item_id, "plan_from_1": _days_ago(20), "plan_to_1": _days_ago(12)})
    assert same.headers["location"].endswith("msg=med_planned")
    assert _flagged(c, _post(c, {"action": "plan", "item_id": item_id} | {k: _days_ago(n) for k, n in dates.items()}), msg)


def test_a_corrected_start_date_that_raises_a_red_flag_says_so(fx):
    from diagnoser import issues

    c = _client(fx)
    day, first, later = (_days_ago(n) for n in (10, 20, 5))
    _tendon_checkin(fx, day)
    _add(c, name="Cipro", date=later)
    item_id = next(iter(_log(fx).items))
    r = _post(c, {"action": "fix_start", "item_id": item_id, "date": (date.today() - timedelta(days=6)).isoformat()})
    assert "msg=med_start_corrected" in r.headers["location"] and "corrected_flag" not in r.headers["location"]
    r = _post(c, {"action": "fix_start", "item_id": item_id, "date": first})
    assert r.status_code == 303 and "msg=med_start_corrected_flag" in r.headers["location"]
    page = c.get(r.headers["location"]).text
    assert "raises a red flag" in page and 'href="/issues"' in page
    [hit] = issues.load(fx.data_root, "pa").open_hits("pa")
    assert hit["rule_id"] == "sr-fq-tendon.tendon"
    # The banner is there already, so correcting the date again has nothing new to say.
    r = _post(c, {"action": "fix_start", "item_id": item_id, "date": (date.today() - timedelta(days=21)).isoformat()})
    assert "corrected_flag" not in r.headers["location"]


def test_the_auto_lookup_says_which_names_go_where(fx):
    state, c = _real_client(fx)
    page = " ".join(c.get("/medications?profile=pa").text.split())
    assert "the names still waiting for everyone here, not only the new one" in page
    assert "RxNav and openFDA" in page and "DSLD" in page and "genome reports to RxNav" in page and "No person is named." in page
    t = c.post("/medications/pa/auto-lookup", data={"auto_lookup_names": "on"}, headers=POST)
    told = " ".join(c.get(t.headers["location"]).text.split())
    assert "sending only the names" not in told and "the names still waiting for everyone here are looked up" in told


@pytest.mark.parametrize("where", ["gate", "names", "lookup", "rebuild"])
def test_an_auto_lookup_that_is_refused_says_why_on_the_next_page(fx, monkeypatch, where):
    from diagnoser import gates, rebuild, rxnorm, setup_actions
    from diagnoser.errors import UserError

    state, c = _real_client(fx)
    c.post("/medications/pa/auto-lookup", data={"auto_lookup_names": "on"}, headers=POST)

    def refuse(*args, **kwargs):
        raise (gates.GateRefused if where == "gate" else UserError)("a made-up reason")

    monkeypatch.setattr(rxnorm, "pending_names", lambda root, profile=None: ["Examplestatin"])
    monkeypatch.setattr(setup_actions, "run_refs_action", lambda s, cfg, **kw: "ok")
    monkeypatch.setattr(rebuild, "run_rebuild", lambda ctx, cfg: ({}, 0))
    if where == "gate":
        monkeypatch.setattr(gates, "check_encryption", refuse)
    else:
        owner, name = {"names": (rxnorm, "pending_names"), "lookup": (setup_actions, "run_refs_action"),
                       "rebuild": (rebuild, "run_rebuild")}[where]
        monkeypatch.setattr(owner, name, refuse)

    r = _add(c, name="Examplestatin")
    if state.bg_refs_thread is not None:
        state.bg_refs_thread.join(timeout=5)
    page = c.get(r.headers["location"]).text
    said = "Medication names were looked up, but the database" if where == "rebuild" else "Medication names weren&#39;t looked up automatically"
    assert said in page and "a made-up reason" in page
    assert "a made-up reason" not in c.get("/medications?profile=pa").text  # said once


def test_an_auto_lookup_with_no_internet_says_so(fx, monkeypatch):
    import httpx

    from diagnoser import cli, dsld, labels, rebuild, rxnorm

    def offline(request):
        raise httpx.ConnectError("no route")

    for make, client in (("rxnav_client", rxnorm.RxNavClient), ("label_client", labels.OpenFDAClient), ("dsld_client", dsld.DSLDClient)):
        monkeypatch.setattr(cli, make, lambda client=client: client(transport=httpx.MockTransport(offline)))
    monkeypatch.setattr(rebuild, "run_rebuild", lambda ctx, cfg: ({}, 0))
    state, c = _real_client(fx)
    c.post("/medications/pa/auto-lookup", data={"auto_lookup_names": "on"}, headers=POST)
    r = _add(c, name="Examplestatin")
    state.bg_refs_thread.join(timeout=60)
    page = c.get(r.headers["location"]).text.replace("&#39;", "'")
    assert "Medication names weren't all looked up automatically" in page and "lookup(s) failed; check the internet connection" in page


@pytest.mark.parametrize(("where", "reason"), [("names", "a file couldn't be read"), ("lookup", "something went wrong"),
                                               ("rebuild", "something went wrong")])
def test_an_auto_lookup_that_breaks_says_so_without_the_error_text(fx, monkeypatch, where, reason):
    from diagnoser import rebuild, rxnorm, setup_actions

    state, c = _real_client(fx)
    c.post("/medications/pa/auto-lookup", data={"auto_lookup_names": "on"}, headers=POST)

    def broken(*args, **kwargs):
        raise (OSError if where == "names" else RuntimeError)("made-up path text")

    monkeypatch.setattr(rxnorm, "pending_names", lambda root, profile=None: ["Examplestatin"])
    monkeypatch.setattr(setup_actions, "run_refs_action", lambda s, cfg, **kw: "ok")
    monkeypatch.setattr(rebuild, "run_rebuild", lambda ctx, cfg: ({}, 0))
    owner, name = {"names": (rxnorm, "pending_names"), "lookup": (setup_actions, "run_refs_action"), "rebuild": (rebuild, "run_rebuild")}[where]
    monkeypatch.setattr(owner, name, broken)

    r = _add(c, name="Examplestatin")
    if state.bg_refs_thread is not None:
        state.bg_refs_thread.join(timeout=5)
    page = c.get(r.headers["location"]).text.replace("&#39;", "'")
    said = "Medication names were looked up, but the database" if where == "rebuild" else "Medication names weren't looked up automatically"
    assert said in page and f"({reason})" in page and "made-up path text" not in page


# ---- an item that has already ended, added in one save --------------------------------------------------------------


def _stopped_periods(log, item_id):
    return [(p["start_date"], p["start_precision"], p["stop_date"], p["stop_precision"], p["stop_reason"], p["stopped_for_side_effect"])
            for p in log.periods if p["item_id"] == item_id]


def test_an_item_that_already_ended_is_added_with_its_stop(fx):
    c = _client(fx)
    r = _add(c, date="2025-03-01", dose_amount="20", dose_unit="mg", stop_date="", stop_date_partial="2025-06", stop_reason="made me queasy", side_effect="yes")
    assert r.headers["location"].endswith("msg=med_added")
    log = _log(fx)
    item_id = _item(log, "Examplestatin")["item_id"]
    assert _stopped_periods(log, item_id) == [("2025-03-01", "day", "2025-06", "month", "made me queasy", 1)]
    assert log.state(item_id, date.today().isoformat()) == (None, None)
    saved = [ev for _, ev in events.read(fx.data_root, regimen.EVENT_KINDS, "pa") if ev["item_id"] == item_id]
    assert [ev["kind"] for ev in saved] == [regimen.ADDED, regimen.STARTED, regimen.STOPPED] and len({ev["save_id"] for ev in saved}) == 1
    past = c.get("/medications").text.split('id="past"')[1]
    assert "Examplestatin" in past and "made me queasy" in past


def test_a_stop_with_no_start_date_leaves_the_start_unknown(fx):
    c = _client(fx)
    _add(c, stop_date="2025-06-10")
    log = _log(fx)
    assert _stopped_periods(log, _item(log, "Examplestatin")["item_id"]) == [(None, "unknown", "2025-06-10", "day", None, 0)]


@pytest.mark.parametrize("last,ends", [(12, 11), (5, 8)])
def test_a_planned_course_can_be_added_with_an_earlier_stop(fx, last, ends):
    """Its last planned day `last` days ago, its stop 8 days ago: it counts until the earlier of the two."""
    c = _client(fx)
    _add(c, plan_from_1=_days_ago(20), plan_to_1=_days_ago(last), stop_date=_days_ago(8))
    log = _log(fx)
    [piece] = [p for p in log.effective() if p["item_id"] == _item(log, "Examplestatin")["item_id"]]
    assert (piece["start_date"], piece["stop_date"]) == (_days_ago(20), _days_ago(ends))


@pytest.mark.parametrize("extra,says", [
    ({"date": "2025-06-10", "stop_date": "2025-06-09"}, "the stop date is before the start"),
    ({"date": "2025-06-10", "stop_date": "2025-05"}, "the stop date is before the start"),
    ({"plan_from_1": "2025-06-10", "plan_to_1": "2025-06-20", "stop_date": "2025-06-01"}, "the stop date is before the start"),
    ({"date": "2025-06-10", "stop_date": (date.today() + timedelta(days=2)).isoformat()}, "hasn&#39;t come yet"),
    ({"date": "2025-06-10", "stop_date_partial": "June"}, "type the date as YYYY-MM-DD"),
    ({"date": "2025-06-10", "stop_reason": "finished"}, "not when; give the stop date too"),
    ({"side_effect": "yes"}, "not when; give the stop date too"),
    ({"stop_date": "2025-06-10", "stop_reason": "call 212-555-0177"}, "an identifier is in what you typed"),
])
def test_a_stop_that_cannot_be_saved_saves_nothing(fx, extra, says):
    c = _client(fx)
    r = _post(c, {"action": "add", "name": "Examplestatin", "item_kind": "rx"} | extra)
    assert r.status_code == 422 and says in r.text
    assert "Examplestatin" not in {i["name_entered"] for i in _log(fx).items.values()}


def test_empty_stop_fields_still_add_an_item_without_a_start(fx):
    c = _client(fx)
    _add(c, date="", stop_date="", stop_date_partial="", stop_date_was_partial="", stop_reason="  ")
    log = _log(fx)
    assert _stopped_periods(log, _item(log, "Examplestatin")["item_id"]) == []


@pytest.mark.parametrize("stopped,msg", [(15, "med_added"), (5, "med_added_flag")])
def test_an_ended_item_raises_a_red_flag_only_for_the_days_it_was_taken(fx, stopped, msg):
    """The check-in was 10 days ago; the antibiotic, begun 20 days ago, had ended before it or not."""
    from diagnoser import issues

    c = _client(fx)
    _tendon_checkin(fx, _days_ago(10))
    r = _add(c, name="Cipro", date=_days_ago(20), stop_date=_days_ago(stopped))
    assert r.headers["location"].endswith(f"msg={msg}")
    assert len(issues.load(fx.data_root, "pa").open_hits("pa")) == (msg != "med_added")


def test_the_add_form_asks_for_the_stop_in_a_closed_section(fx):
    form = _client(fx).get("/medications").text.split('id="add"')[1].split("</form>")[0]
    section = form.split("Already stopped?")[1].split("</details>")[0]
    for name in ("stop_date", "stop_date_partial", "stop_reason", "side_effect"):
        assert f'name="{name}"' in section and form.count(f'name="{name}"') == 1
    assert "The first day you no longer took it." in section and "<details open" not in form
    assert "its start is saved as unknown" in section


def test_a_confirmation_is_refused_when_the_list_changed_since_the_page_was_shown(fx):
    c = _client(fx)
    _add(c, name="A drug", date="2026-01-05", dose_amount="1")
    _add(c, name="B drug", date="2026-01-05", dose_amount="1")
    a, b = (_item(_log(fx), n)["item_id"] for n in ("A drug", "B drug"))

    def refused(items, shown):
        r = _post(c, {"action": "confirm", "items": items, "shown": shown})
        assert r.status_code == 422 and "check the list, then confirm it again" in r.text
        assert "pa" not in _log(fx).confirmed

    seen = re.findall(r'name="shown" value="([^"]+)"', c.get("/medications").text)
    assert seen == _shown(fx.data_root) and len(seen) == 2
    refused([a], seen[:1])  # one more is taken than the page showed
    _post(c, {"action": "change", "item_id": a, "date": "2026-02-01", "dose_amount": "2"})
    refused([a, b], seen)  # another dose
    seen = _shown(fx.data_root)
    _post(c, {"action": "stop", "item_id": b, "date": "2026-03-01"})
    refused([a, b], seen)  # one is no longer taken
    assert _post(c, {"action": "confirm", "items": [a], "shown": _shown(fx.data_root)}).status_code == 303
    assert _log(fx).confirmed["pa"]["items"] == [a]


def test_the_medications_page_says_when_its_list_cant_be_read(fx, monkeypatch):
    c = _client(fx)
    _add(c, name="A drug", date="2026-01-05")

    def cant_read(*args, **kwargs):
        raise PermissionError(13, "Access is denied")

    def refused(*args, **kwargs):
        raise UserError("the log can't be read")

    for failure in (cant_read, refused):
        monkeypatch.setattr(medications, "page_model", failure)
        r = c.get("/medications?profile=pa")
        assert r.status_code == 200 and "The medication list couldn't be read" in r.text
        assert "Nothing is being taken" not in r.text and 'id="confirm"' not in r.text and "Access is denied" not in r.text
        r = _post(c, {"action": "confirm"})
        assert r.status_code == 422 and "Not saved:" in r.text and "The medication list couldn't be read" in r.text
    assert "pa" not in _log(fx).confirmed


def test_a_past_medications_start_date_can_be_corrected(fx):
    c = _client(fx)
    _add(c, name="SynthMed", date=_days_ago(90), dose_amount="10")
    item_id = next(iter(_log(fx).items))
    _post(c, {"action": "stop", "item_id": item_id, "date": _days_ago(80)})
    _post(c, {"action": "start", "item_id": item_id, "date": _days_ago(60), "dose_amount": "10"})
    _post(c, {"action": "change", "item_id": item_id, "date": _days_ago(40), "dose_amount": "20"})
    _post(c, {"action": "stop", "item_id": item_id, "date": _days_ago(20)})

    page = c.get("/medications").text
    form = page.split('value="fix_start"', 1)[1].split("</form>", 1)[0]
    assert 'name="past" value="yes"' in form and f'value="{_days_ago(60)}"' in form

    def fix(n, **more):
        return _post(c, {"action": "fix_start", "item_id": item_id, "date": _days_ago(n), "past": "yes"} | more)

    for n, why in ((85, "before the item&#39;s last stop"), (30, "after the item&#39;s first dose change"), (-3, "hasn&#39;t come yet")):
        r = fix(n)
        assert r.status_code == 422 and why in r.text
    # A page that showed it as being taken: the stop came since.
    assert fix(50, past="").status_code == 422
    r = fix(50)
    assert r.status_code == 303 and r.headers["location"].endswith("msg=med_start_corrected")
    log = _log(fx)
    assert log.skipped == 0 and [(p["start_date"], p["stop_date"]) for p in log.periods] == [
        (_days_ago(90), _days_ago(80)), (_days_ago(50), _days_ago(40)), (_days_ago(40), _days_ago(20))]
    # Started again since the page was shown: the form was about the course before.
    _post(c, {"action": "start", "item_id": item_id, "date": _days_ago(5)})
    r = fix(45)
    assert r.status_code == 422 and "started again" in r.text


def test_a_past_start_corrected_to_before_its_plan_says_what_the_history_shows(fx):
    c = _client(fx)
    _add(c, name="SynthMed", date=_days_ago(30), plan_from_1=_days_ago(30), plan_to_1=_days_ago(10), stop_date=_days_ago(20))
    item_id = next(iter(_log(fx).items))
    r = _post(c, {"action": "fix_start", "item_id": item_id, "date": _days_ago(40), "past": "yes"})
    assert r.headers["location"].endswith("msg=med_start_corrected_past")
    page = c.get(r.headers["location"]).text
    assert "The history still shows a planned first day" in page and "change its planned dates" not in page


def test_a_past_start_may_not_come_after_its_own_stop(fx):
    c = _client(fx)
    _add(c, name="SynthMed", date=_days_ago(30), stop_date=_days_ago(20))
    item_id = next(iter(_log(fx).items))
    r = _post(c, {"action": "fix_start", "item_id": item_id, "date": _days_ago(10), "past": "yes"})
    assert r.status_code == 422 and "after the item&#39;s stop" in r.text


def test_correcting_a_past_start_date_reads_the_checkins_again(fx):
    from diagnoser import issues

    c = _client(fx)
    _tendon_checkin(fx, _days_ago(10))
    _add(c, name="Cipro", date=_days_ago(5), stop_date=_days_ago(2))
    item_id = next(iter(_log(fx).items))
    assert issues.load(fx.data_root, "pa").open_hits("pa") == []
    r = _post(c, {"action": "fix_start", "item_id": item_id, "date": _days_ago(20), "past": "yes"})
    assert r.headers["location"].endswith("msg=med_start_corrected_flag")
    [hit] = issues.load(fx.data_root, "pa").open_hits("pa")
    assert hit["rule_id"] == "sr-fq-tendon.tendon"


def test_the_medicine_list_comes_before_what_is_said_about_looking_names_up(fx, monkeypatch):
    from diagnoser import rxnorm

    monkeypatch.setattr(rxnorm, "pending_names", lambda root, profile=None: ["Examplestatin"])
    _state, c = _real_client(fx)
    _add(c, name="Examplestatin", date="2025-03-01")
    page = c.get("/medications?profile=pa").text
    listed, notice, form = (page.index(part) for part in ('id="confirm"', "1 name to look up for this profile", 'id="med-auto-lookup"'))
    assert listed < page.index('class="med-card"') < notice < form < page.index('id="paper-medicines"')
