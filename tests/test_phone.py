"""`diagnoser import`, phone side: Form responses into events (PLAN §6.1, §7 Form import)."""

import json
import socket

import pytest

from diagnoser import events, phone
from diagnoser.fixtures import EMAIL, SPOUSE_EMAIL
from diagnoser.layout import check_layout

TS = "2026-11-20T14:30:00Z"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("phone import tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def _drop(fx, rid, section="checkin", profile="pa", email=EMAIL, answers=None, ts=TS, **extra):
    resp = {"version": 1, "response_id": rid, "submitted_at": ts, "email": email, "section": section, "profile": profile, "answers": answers or {}}
    path = fx.data_root / "inbox" / "phone" / f"{rid}.json"
    path.write_text(json.dumps(resp | extra), encoding="utf-8")
    return path


def _item(fx, profile="pa", item="it-0a1b2c3d", name="Vitamin D3"):
    ev = events.new("regimen_item_added", "2026-01-05T09:00:00Z", item_id=item, name=name, item_kind="vitamin", ingredients=[name])
    events.append(fx.data_root, profile, "desktop", ev)


def _phone_events(fx, profile=None):
    return [(p, ev) for p, ev in events.read(fx.data_root, phone.PHONE_KINDS, profile) if ev.get("via") == "phone"]


def test_checkin_becomes_an_event_and_is_archived(fx):
    src = _drop(fx, "r-001", answers={"issue": "left knee", "severity": "4", "notes": "after stairs"})
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.events, rep.quarantined) == (1, 1, 0)
    [(profile, ev)] = _phone_events(fx)
    assert profile == "pa" and ev["kind"] == "checkin_logged" and ev["ts"] == TS
    assert (ev["issue"], ev["severity"], ev["response_id"]) == ("left knee", 4, "r-001")
    assert not src.exists()
    assert (fx.data_root / "imports" / "phone" / "2026-11" / "r-001.json").exists()
    assert check_layout(fx.data_root).ok


def test_same_response_twice_adds_nothing(fx):
    _drop(fx, "r-002", section="new_issue", answers={"issue": "rash"})
    phone.run_import(fx.data_root, "desktop")
    _drop(fx, "r-002", section="new_issue", answers={"issue": "rash"})  # Drive syncs it again
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.already) == (0, 1)
    assert len(_phone_events(fx)) == 1
    assert not list((fx.data_root / "inbox" / "phone").iterdir())


def test_interrupted_import_finishes_without_a_duplicate(fx):
    path = _drop(fx, "r-003")
    phone.run_import(fx.data_root, "desktop")
    archived = fx.data_root / "imports" / "phone" / "2026-11" / "r-003.json"
    archived.replace(path)  # as if the move never happened after the event was written
    rep = phone.run_import(fx.data_root, "desktop")
    assert rep.already == 1 and len(_phone_events(fx)) == 1 and archived.exists()


def test_unknown_responder_is_quarantined(fx):
    _drop(fx, "r-004", email="stranger@example.com")
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.quarantined) == (0, 1)
    assert _phone_events(fx) == []
    assert (fx.data_root / "imports" / "phone" / "quarantine" / "r-004.json").exists()
    assert check_layout(fx.data_root).ok
    assert "stranger" not in "\n".join(rep.problems)


def test_spouse_cannot_log_for_the_owner(fx):
    _drop(fx, "r-005", profile="pa", email=SPOUSE_EMAIL)
    _drop(fx, "r-006", profile="pb", email=SPOUSE_EMAIL.upper())  # emails compare case-blind
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.quarantined) == (1, 1)
    assert [p for p, _ in _phone_events(fx)] == ["pb"]


def test_owner_logs_for_both(fx):
    _drop(fx, "r-007", profile="pa")
    _drop(fx, "r-008", profile="pb")
    assert phone.run_import(fx.data_root, "desktop").imported == 2


@pytest.mark.parametrize(
    "bad",
    [
        {"version": 2},
        {"section": "gossip"},
        {"submitted_at": "yesterday"},
        {"response_id": "other-id"},
    ],
)
def test_malformed_response_is_quarantined(fx, bad):
    path = _drop(fx, "r-009")
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | bad), encoding="utf-8")
    rep = phone.run_import(fx.data_root, "desktop")
    assert rep.quarantined == 1 and _phone_events(fx) == []


def test_not_json_is_quarantined(fx):
    (fx.data_root / "inbox" / "phone" / "r-010.json").write_text("{not json", encoding="utf-8")
    assert phone.run_import(fx.data_root, "desktop").quarantined == 1


def test_med_change_resolves_the_item_name(fx):
    _item(fx)
    _drop(
        fx, "r-011", section="med_change",
        answers={"change": "start", "item": "vitamin d3", "dose_amount": "2000", "dose_unit": "IU", "frequency": "Once a day", "date": "2026-11-18"},
    )
    phone.run_import(fx.data_root, "desktop")
    [(_, ev)] = _phone_events(fx)
    assert ev["kind"] == "regimen_period_started" and ev["item_id"] == "it-0a1b2c3d"
    assert (ev["date"], ev["precision"], ev["dose_amount"], ev["dose_unit"]) == ("2026-11-18", "day", 2000, "IU")
    assert ev["frequency"] == {"per_day": 1, "text": "Once a day"} and ev["source"] == "self"


def test_stop_records_the_reason_and_side_effect(fx):
    _item(fx)
    _drop(fx, "r-012", section="med_change", answers={"change": "stop", "item": "Vitamin D3", "reason": "felt queasy", "side_effect": True})
    phone.run_import(fx.data_root, "desktop")
    [(_, ev)] = _phone_events(fx)
    assert ev["kind"] == "regimen_stopped" and ev["date"] == TS[:10]
    assert (ev["stop_reason"], ev["side_effect"]) == ("felt queasy", True)


def test_alias_resolves(fx):
    _item(fx)
    (fx.data_root / "mappings" / "aliases.json").write_text(json.dumps({"pa": {"D3 drops": "it-0a1b2c3d"}}), encoding="utf-8")
    _drop(fx, "r-013", section="med_change", answers={"change": "dose", "item": "d3 drops", "dose_amount": 1000, "dose_unit": "IU"})
    phone.run_import(fx.data_root, "desktop")
    [(_, ev)] = _phone_events(fx)
    assert ev["kind"] == "regimen_dose_changed" and ev["item_id"] == "it-0a1b2c3d"


def test_aliases_are_per_profile(fx):
    _item(fx, profile="pb")
    _drop(fx, "r-014", section="med_change", answers={"change": "stop", "item": "Vitamin D3"})  # pa has no such item
    rep = phone.run_import(fx.data_root, "desktop")
    assert rep.queued == 1


def test_unmatched_item_is_queued_and_changes_nothing(fx):
    _drop(fx, "r-015", section="med_change", answers={"change": "start", "item": "Other (type it)", "other": "Magnesium glycinate"})
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.queued) == (1, 1)
    [(_, ev)] = _phone_events(fx)
    assert ev["kind"] == "phone_unmatched" and ev["item_name"] == "Magnesium glycinate" and ev["change"] == "start"
    assert "item_id" not in ev


def test_confirm_list_takes_the_items_the_form_showed(fx):
    _item(fx)
    phone.write_choices(fx.data_root)
    _drop(fx, "r-016", section="confirm_list")
    phone.run_import(fx.data_root, "desktop")
    [(_, ev)] = _phone_events(fx)
    assert ev["kind"] == "regimen_list_confirmed" and ev["items"] == ["it-0a1b2c3d"] and ev["date"] == TS[:10]


def test_choices_list_profiles_and_items_not_stopped(fx):
    _item(fx)
    _item(fx, item="it-99aa88bb", name="Ibuprofen")
    events.append(fx.data_root, "pa", "desktop", events.new("regimen_stopped", "2026-02-01T09:00:00Z", item_id="it-99aa88bb", date="2026-02-01", precision="day"))
    data = json.loads(phone.write_choices(fx.data_root).read_text(encoding="utf-8"))
    assert data["profiles"] == ["pa", "pb"]
    assert data["items"] == {"pa": [{"id": "it-0a1b2c3d", "name": "Vitamin D3"}]}
    assert check_layout(fx.data_root).ok


def test_bad_date_is_quarantined(fx):
    _item(fx)
    _drop(fx, "r-017", section="med_change", answers={"change": "start", "item": "Vitamin D3", "date": "last week"})
    rep = phone.run_import(fx.data_root, "desktop")
    assert rep.quarantined == 1 and _phone_events(fx) == []


def test_apps_script_holds_no_ids():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "phone" / "Code.gs").read_text(encoding="utf-8")
    assert "PropertiesService" in src and "onFormSubmit" in src
    import re

    assert not re.search(r"['\"][A-Za-z0-9_-]{25,}['\"]", src), "a Form, Sheet or folder ID belongs in script properties"
    assert "@" not in re.sub(r"@(param|returns?|type)\b", "", src), "no email addresses in the source"
