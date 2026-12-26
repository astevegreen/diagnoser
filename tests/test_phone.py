"""`diagnoser import`, phone side: Form responses into events (PLAN §6.1, §7 Form import)."""

import json
import socket
import sqlite3
from contextlib import closing

import pytest

from diagnoser import cli, events, phone, regimen
from diagnoser.errors import UserError
from diagnoser.fixtures import EMAIL, MRN, OWNER, SPOUSE_EMAIL
from diagnoser.layout import check_layout
from diagnoser.rebuild import run_rebuild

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


def _item(fx, profile="pa", item="it-0a1b2c3d", name="Vitamin D3", started=False):
    ev = events.new("regimen_item_added", "2026-01-05T09:00:00Z", item_id=item, name=name, item_kind="vitamin", ingredients=[name])
    events.append(fx.data_root, profile, "desktop", ev)
    if started:
        ev = events.new("regimen_period_started", "2026-01-05T09:00:01Z", item_id=item, date="2026-01-05", precision="day")
        events.append(fx.data_root, profile, "desktop", ev)


def _phone_events(fx, profile=None):
    return [(p, ev) for p, ev in events.read(fx.data_root, phone.PHONE_KINDS, profile) if ev.get("via") == "phone"]


def test_the_import_message_says_where_quarantined_responses_are(fx):
    _drop(fx, "r-q01", email="stranger@example.com")
    said = []
    log = cli.run_imports(fx.ctx, fx.ctx.load(), said.append)
    (line,) = [s for s in said if log and log in s]
    assert "quarantined" in line and "imports/phone/quarantine/" in line and "Phone queue page" in line
    assert "and the page" not in line  # no page lists a quarantined response


def test_the_item_names_match_whatever_the_spacing(fx):
    _item(fx, name="Vitamin  D3")
    assert phone._Items(fx.data_root).resolve("pa", " vitamin d3") == "it-0a1b2c3d"
    path = fx.data_root / "mappings" / "aliases.json"
    path.write_text(json.dumps({"pa": {"sun  drops": "it-0a1b2c3d"}}), encoding="utf-8")  # a key saved before inner spaces were collapsed
    assert phone._Items(fx.data_root).resolve("pa", "Sun drops") == "it-0a1b2c3d"
    assert phone.remove_alias(fx.data_root, "pa", "sun drops") is True


def test_duplicate_saved_aliases_differing_only_in_inner_spacing_later_wins(fx):
    path = fx.data_root / "mappings" / "aliases.json"
    path.write_text('{"pa": {"sun  drops": "it-11111111", "sun drops": "it-22222222"}}', encoding="utf-8")
    assert phone.load_aliases(fx.data_root)["pa"] == {"sun drops": "it-22222222"}
    assert phone.save_alias(fx.data_root, "pa", "sun drops", "it-22222222") is True
    assert json.loads(path.read_text(encoding="utf-8")) == {"pa": {"sun drops": "it-22222222"}}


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


@pytest.mark.parametrize("mark", ["\u2028", "\u2029", "\x85", "\r\n", "\x0b", "\x1c"], ids=ascii)
def test_a_unicode_line_separator_in_a_note_survives_rebuild(fx, mark):
    note = f"line one{mark}line two"
    _drop(fx, "r-001", answers={"issue": "left knee", "severity": "4", "notes": note})
    phone.run_import(fx.data_root, "desktop")
    [(_profile, ev)] = _phone_events(fx)
    assert ev["notes"] == note
    run_rebuild(fx.ctx, fx.cfg)
    with closing(sqlite3.connect(fx.ctx.cache_db)) as conn:
        [(payload,)] = conn.execute("SELECT payload FROM events WHERE kind = 'checkin_logged' AND payload LIKE '%r-001%'")
    assert json.loads(payload)["notes"] == note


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


def test_a_file_that_cannot_be_moved_is_left_and_the_rest_import(fx, monkeypatch):
    stuck = _drop(fx, "r-010", ts="2026-11-20T14:00:00Z", answers={"issue": "left knee", "severity": "4"})
    other = _drop(fx, "r-011", ts="2026-11-20T15:00:00Z", answers={"issue": "left knee", "severity": "3"})
    real = phone.shutil.move

    def move(src, dest):
        if src == stuck:
            raise PermissionError("held open")
        return real(src, dest)

    monkeypatch.setattr(phone.shutil, "move", move)
    rep = phone.run_import(fx.data_root, "desktop")
    assert rep.imported == 2 and stuck.exists() and not other.exists()
    assert any(p.startswith("r-010: could not be moved") for p in rep.problems)
    monkeypatch.setattr(phone.shutil, "move", real)
    rep = phone.run_import(fx.data_root, "desktop")  # the next run archives it without a second event
    assert rep.already == 1 and not stuck.exists() and len(_phone_events(fx)) == 2


def test_an_unlink_that_fails_is_a_problem_line_not_a_crash(fx, monkeypatch):
    path = _drop(fx, "r-012")
    phone.run_import(fx.data_root, "desktop")
    _drop(fx, "r-012")  # Drive syncs an identical copy again
    monkeypatch.setattr(phone.Path, "unlink", lambda self, missing_ok=False: (_ for _ in ()).throw(PermissionError("held open")))
    rep = phone.run_import(fx.data_root, "desktop")
    assert rep.already == 1 and path.exists()
    assert rep.problems == ["r-012: could not be moved out of inbox/phone/; left there for the next run"]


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
        {"response_id": "has spaces/slash"},
    ],
)
def test_malformed_response_is_quarantined(fx, bad):
    path = _drop(fx, "r-009")
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | bad), encoding="utf-8")
    rep = phone.run_import(fx.data_root, "desktop")
    assert rep.quarantined == 1 and _phone_events(fx) == []


def test_a_file_not_readable_yet_is_left_for_the_next_run(fx):
    path = fx.data_root / "inbox" / "phone" / "r-010.json"
    path.write_text('{"version": 1, "respo', encoding="utf-8")  # Drive hasn't finished syncing it
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.left, rep.quarantined) == (1, 0) and path.exists()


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
    _item(fx, started=True)
    _drop(fx, "r-012", section="med_change", answers={"change": "stop", "item": "Vitamin D3", "reason": "felt queasy", "side_effect": True})
    phone.run_import(fx.data_root, "desktop")
    [(_, ev)] = _phone_events(fx)
    assert ev["kind"] == "regimen_stopped" and ev["date"] == TS[:10]
    assert (ev["stop_reason"], ev["side_effect"]) == ("felt queasy", True)


def test_alias_resolves(fx):
    _item(fx, started=True)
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


def test_confirm_list_confirms_only_what_was_ticked(fx):
    _item(fx)
    _item(fx, item="it-99aa88bb", name="Ibuprofen")
    _drop(fx, "r-016", section="confirm_list", answers={"confirmed_items": ["Vitamin D3"]})
    phone.run_import(fx.data_root, "desktop")
    [(_, ev)] = _phone_events(fx)
    assert ev["kind"] == "regimen_list_confirmed" and ev["items"] == ["it-0a1b2c3d"] and ev["date"] == TS[:10]


def test_confirm_list_with_nothing_on_it(fx):
    run_rebuild(fx.ctx, fx.cfg)  # the database can say that no paper names a medicine
    _drop(fx, "r-018", section="confirm_list", answers={"confirmed_items": ["(nothing on the list)"]})
    phone.run_import(fx.data_root, "desktop", fx.ctx.cache_db)
    [(_, ev)] = _phone_events(fx)
    assert ev["kind"] == "regimen_list_confirmed" and ev["items"] == []


def test_confirm_list_without_a_shown_list_is_quarantined(fx):
    _drop(fx, "r-019", section="confirm_list")
    assert phone.run_import(fx.data_root, "desktop").quarantined == 1
    assert _phone_events(fx) == []


def test_confirm_list_with_a_stale_name_confirms_nothing(fx):
    _item(fx)
    _drop(fx, "r-020", section="confirm_list", answers={"confirmed_items": ["Vitamin D3", "Fish oil"]})
    rep = phone.run_import(fx.data_root, "desktop")
    [(_, ev)] = _phone_events(fx)
    assert rep.queued == 1 and ev["kind"] == "phone_unmatched" and ev["change"] == "confirm_list"


def test_drive_conflict_copy_is_deduplicated_and_layout_stays_valid(fx):
    _drop(fx, "r-021")
    phone.run_import(fx.data_root, "desktop")
    copy = _drop(fx, "r-021")
    copy.rename(copy.with_name("r-021 (1).json"))
    rep = phone.run_import(fx.data_root, "desktop")
    assert rep.already == 1 and len(_phone_events(fx)) == 1
    assert check_layout(fx.data_root).ok


def test_oddly_named_bad_file_is_quarantined_under_a_valid_name(fx):
    (fx.data_root / "inbox" / "phone" / "weird name.v2.json").write_text(json.dumps({"version": 9}), encoding="utf-8")
    rep = phone.run_import(fx.data_root, "desktop")
    assert rep.quarantined == 1
    [q] = list((fx.data_root / "imports" / "phone" / "quarantine").iterdir())
    assert q.name.startswith("q-")
    assert check_layout(fx.data_root).ok


def test_a_long_id_archived_twice_keeps_a_valid_name(fx):
    rid = "r" * 128
    _drop(fx, rid, email="stranger@example.com")
    phone.run_import(fx.data_root, "desktop")
    _drop(fx, rid, email="other-stranger@example.com")  # a different file under the same ID
    phone.run_import(fx.data_root, "desktop")
    assert len(list((fx.data_root / "imports" / "phone" / "quarantine").iterdir())) == 2
    assert check_layout(fx.data_root).ok


@pytest.mark.parametrize("severity", ["nan", "inf", "11", "-1"])
def test_out_of_range_numbers_are_quarantined(fx, severity):
    _drop(fx, "r-022", answers={"severity": severity})
    assert phone.run_import(fx.data_root, "desktop").quarantined == 1


def test_cli_import_prints_counts_only(fx, run):
    from conftest import confirm_settings

    confirm_settings(fx)
    _drop(fx, "r-023", answers={"issue": "left knee"})
    _drop(fx, "r-024", email="stranger@example.com")
    code, out, err = run(fx.ctx, "import")
    assert code == 0, err
    assert "Imported 1 phone response(s) as 1 event(s)" in out and "1 quarantined" in out
    low = (out + err).lower()
    for s in [*fx.planted, EMAIL, SPOUSE_EMAIL, "stranger", "r-023", "r-024", "knee"]:
        assert s.lower() not in low, s


def test_choices_list_profiles_and_items_not_stopped(fx):
    _item(fx)
    _item(fx, item="it-99aa88bb", name="Ibuprofen", started=True)
    events.append(fx.data_root, "pa", "desktop", events.new("regimen_stopped", "2026-02-01T09:00:00Z", item_id="it-99aa88bb", date="2026-02-01", precision="day"))
    data = json.loads(phone.write_choices(fx.data_root).read_text(encoding="utf-8"))
    assert data["profiles"] == ["pa", "pb"]
    assert data["items"] == {"pa": [{"id": "it-0a1b2c3d", "name": "Vitamin D3"}]}
    assert check_layout(fx.data_root).ok


def test_the_form_list_matches_the_log(fx):
    _item(fx)
    _item(fx, item="it-99aa88bb", name="Ibuprofen", started=True)
    for item, day in (("it-0a1b2c3d", "2026-02-01"), ("it-99aa88bb", "2025-12-01")):  # never started; before the start
        ev = events.new("regimen_stopped", "2026-02-01T09:00:00Z", item_id=item, date=day, precision="day")
        events.append(fx.data_root, "pa", "desktop", ev)
    assert regimen.replay(events.read(fx.data_root, regimen.EVENT_KINDS)).skipped == 2
    assert [i["name"] for i in phone.current_items(fx.data_root)["pa"]] == ["Ibuprofen", "Vitamin D3"]


@pytest.mark.parametrize("started, answers", [
    (True, {"change": "start", "date": "2026-11-18"}),  # already being taken
    (False, {"change": "stop"}),
    (False, {"change": "dose", "dose_amount": "5"}),
    (True, {"change": "stop", "date": "2025-12-31"}),  # before it started
])
def test_a_phone_change_that_doesnt_fit_the_log_is_queued(fx, started, answers):
    _item(fx, started=started)
    _drop(fx, "r-040", section="med_change", answers={"item": "Vitamin D3"} | answers)
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.queued) == (1, 1)
    [(_, ev)] = _phone_events(fx)
    assert (ev["kind"], ev["change"], ev["item_name"]) == ("phone_unmatched", answers["change"], "Vitamin D3")
    assert regimen.replay(events.read(fx.data_root, regimen.EVENT_KINDS)).skipped == 0


def test_a_list_that_names_an_item_added_later_is_queued(fx):
    events.append(fx.data_root, "pa", "desktop", events.new("regimen_item_added", "2026-11-25T09:00:00Z", item_id="it-99aa88bb", name="Zinc", item_kind="vitamin"))
    _drop(fx, "r-041", section="confirm_list", answers={"confirmed_items": ["Zinc"]})
    assert phone.run_import(fx.data_root, "desktop").queued == 1
    [(_, ev)] = _phone_events(fx)
    assert (ev["kind"], ev["change"], ev["item_names"]) == ("phone_unmatched", "confirm_list", ["Zinc"])


def test_one_imports_responses_are_taken_in_the_order_sent(fx):
    _item(fx)
    for rid, ts, change in (("r-c", TS, "start"), ("r-b", "2026-11-21T08:00:00Z", "dose"), ("r-a", "2026-11-22T08:00:00Z", "stop")):
        _drop(fx, rid, section="med_change", answers={"change": change, "item": "Vitamin D3"}, ts=ts)
    assert phone.run_import(fx.data_root, "desktop").queued == 0
    log = regimen.replay(events.read(fx.data_root, regimen.EVENT_KINDS))
    assert (len(log.periods), log.open, log.skipped) == (2, {}, 0)


EVENING = "2026-11-21T03:30:00Z"  # still the 20th where the phone is


def test_a_blank_date_is_the_phones_local_day(fx):
    _item(fx)
    _drop(fx, "r-050", section="med_change", answers={"change": "start", "item": "Vitamin D3"}, ts=EVENING, local_date="2026-11-20")
    _drop(fx, "r-051", section="confirm_list", answers={"confirmed_items": ["Vitamin D3"]}, ts=EVENING, local_date="2026-11-20")
    _drop(fx, "r-052", section="med_change", answers={"change": "start", "item": "Zinc"}, ts=EVENING, local_date="2026-11-20")
    _drop(fx, "r-053", section="med_change", answers={"change": "dose", "item": "Vitamin D3", "date": "2026-11-21"}, ts=EVENING, local_date="2026-11-20")
    assert phone.run_import(fx.data_root, "desktop").imported == 4
    got = {ev["response_id"]: (ev["date"], ev["ts"]) for _, ev in _phone_events(fx)}
    assert got == {"r-050": ("2026-11-20", EVENING), "r-051": ("2026-11-20", EVENING), "r-052": ("2026-11-20", EVENING), "r-053": ("2026-11-21", EVENING)}


def test_a_response_from_the_script_before_local_dates_keeps_the_utc_day(fx):
    _item(fx)
    _drop(fx, "r-054", section="med_change", answers={"change": "start", "item": "Vitamin D3"}, ts=EVENING)
    phone.run_import(fx.data_root, "desktop")
    [(_, ev)] = _phone_events(fx)
    assert ev["date"] == "2026-11-21"


@pytest.mark.parametrize("bad", ["2026-11-18", "2026-11-23", "2026-13-01", "yesterday", 20261120, ""])
def test_a_local_date_that_isnt_the_sent_day_is_quarantined(fx, bad):
    _drop(fx, "r-055", ts=EVENING, local_date=bad)
    assert phone.run_import(fx.data_root, "desktop").quarantined == 1 and _phone_events(fx) == []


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


def test_stiffness_is_kept_as_whole_minutes(fx):
    _drop(fx, "r-030", answers={"issue": "left knee", "stiffness": "15"})
    _drop(fx, "r-031", answers={"issue": "left knee"})  # a response from before the question was required
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.quarantined) == (2, 0)
    got = {ev["response_id"]: ev.get("stiffness") for _, ev in _phone_events(fx)}
    assert got == {"r-030": 15, "r-031": None}


@pytest.mark.parametrize("stiffness", ["a while", "15.5", "-3", "12345", True])
def test_stiffness_that_isnt_whole_minutes_is_quarantined(fx, stiffness):
    _drop(fx, "r-032", answers={"issue": "left knee", "stiffness": stiffness})
    rep = phone.run_import(fx.data_root, "desktop")
    assert rep.quarantined == 1 and _phone_events(fx) == []


def test_apps_script_serves_one_form_per_profile():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "phone" / "Code.gs").read_text(encoding="utf-8")
    assert "getProperty(k)" in src and "get('FORMS')" in src and "FORM_ID" not in src
    assert "'Profile'" not in src, "the Form a response came from names its profile; no Form asks for one"
    assert "profileOf_(cfg, e.source.getId())" in src
    assert "local_date: Utilities.formatDate(r.getTimestamp(), Session.getScriptTimeZone(), 'yyyy-MM-dd')" in src
    assert "'Stiffness (minutes)'" in src and "setRequired(true)" in src


# ---- scrubbing (PLAN §4.2) ----------------------------------------------------------------

_LEAK = f"{OWNER}, {MRN}, 212-555-0177"
_LONG = "x" * 1995 + f" {OWNER}"  # cut at 2000 characters, only "Quil" of the name would be left, which nothing masks


@pytest.mark.parametrize(("section", "answers"), [
    ("checkin", {"issue": "left knee", "severity": "4", "character": _LEAK, "triggers": _LEAK, "helped": _LEAK, "notes": _LEAK}),
    ("checkin", {"issue": _LEAK, "severity": "4", "notes": _LONG}),
    ("checkin", {"issue": "Other (type it)", "other_issue": _LEAK, "notes": 2125550177}),
    ("new_issue", {"issue": _LEAK, "onset": _LEAK, "notes": _LEAK}),
    ("med_change", {"change": "start", "item": "Vitamin D3", "dose_amount": "1", "dose_unit": _LEAK, "frequency": _LEAK, "reason": _LEAK, "notes": _LEAK}),
    ("med_change", {"change": "stop", "item": "Vitamin D3", "reason": _LEAK}),
    ("med_change", {"change": "start", "item": f"{_LEAK} pills"}),
    ("med_change", {"change": "start", "item": "Other (type it)", "other": f"{_LEAK} pills", "notes": _LEAK}),
    ("med_change", {"change": "start", "item": _LONG}),
    ("med_change", {"change": "start", "item": "Other (type it)", "other": _LONG}),
    ("confirm_list", {"confirmed_items": ["Vitamin D3", f"{_LEAK} pills"]}),
])
def test_typed_answers_are_scrubbed_as_they_are_written(fx, section, answers):
    identities = fx.data_root / "private" / "identities.json"
    data = json.loads(identities.read_text(encoding="utf-8"))
    data["profiles"]["pa"]["phones"].append("2125550177")
    identities.write_text(json.dumps(data), encoding="utf-8")
    _item(fx, started=answers.get("change") == "stop")
    _drop(fx, "r-001", section, answers=answers)
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.quarantined) == (1, 0)
    text = "".join(p.read_text(encoding="utf-8") for p in (fx.data_root / "events").rglob("*.jsonl"))
    assert "[redacted]" in text or _LONG in answers.values()  # there the mask itself is cut off
    for planted in (*OWNER.split(), OWNER[:4], MRN, "2125550177", "212-555-0177", "555-0177"):
        assert planted not in text


def test_item_names_still_match_before_they_are_scrubbed(fx):
    _item(fx, name=f"{OWNER} blend")  # added before the page refused a name like this
    phone.save_alias(fx.data_root, "pa", f"{MRN} pills", "it-0a1b2c3d")
    _drop(fx, "r-001", "med_change", answers={"change": "start", "item": f"{OWNER} blend", "notes": "ok"})
    _drop(fx, "r-002", "confirm_list", answers={"confirmed_items": [f"{OWNER} blend"]}, ts="2026-11-21T14:30:00Z")
    _drop(fx, "r-003", "med_change", answers={"change": "stop", "item": "Other (type it)", "other": f"{MRN} pills"}, ts="2026-11-22T14:30:00Z")
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.queued) == (3, 0)
    assert [ev["kind"] for _p, ev in _phone_events(fx)] == ["regimen_period_started", "regimen_list_confirmed", "regimen_stopped"]


def test_the_forms_own_choices_are_kept_when_a_name_is_a_word_of_them(fx):
    identities = fx.data_root / "private" / "identities.json"
    data = json.loads(identities.read_text(encoding="utf-8"))
    data["profiles"]["pa"]["names"].append("Other")
    identities.write_text(json.dumps(data), encoding="utf-8")
    _item(fx)
    _drop(fx, "r-001", "med_change", answers={"change": "start", "item": "Vitamin D3", "frequency": "Every other day"})
    phone.run_import(fx.data_root, "desktop")
    assert _phone_events(fx)[0][1]["frequency"] == {"every_days": 2, "text": "Every other day"}
    _drop(fx, "r-002", answers={"issue": "Other (type it)", "other_issue": "left knee"})
    phone.run_import(fx.data_root, "desktop")
    assert [ev["issue"] for _p, ev in _phone_events(fx) if ev["kind"] == "checkin_logged"] == ["left knee"]


def test_without_a_usable_list_the_response_waits_in_the_inbox(fx):
    (fx.data_root / "private" / "identities.json").unlink()
    assert phone.run_import(fx.data_root, "desktop").imported == 0  # nothing to scrub, nothing refused
    src = _drop(fx, "r-001", answers={"issue": "left knee", "severity": "4", "notes": "after stairs"})
    with pytest.raises(UserError, match="identities.json"):
        phone.run_import(fx.data_root, "desktop")
    assert src.exists() and _phone_events(fx) == []
