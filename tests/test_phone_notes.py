"""Quick notes from the phone: imported as a waiting note, drafted, and logged only when the owner confirms (phone_queue.py)."""

import re
import socket
import sqlite3
from contextlib import closing
from html import unescape

import pytest

from diagnoser import cli, events, issues, phone, phone_queue, redflags, regimen
from diagnoser.fixtures import EMAIL, MRN, OWNER, SPOUSE_EMAIL
from diagnoser.fixtures_tracking import NOTES
from diagnoser.rebuild import dump_hash, run_rebuild
from test_checkin_form import CODE_GS, _js_object
from test_phone import _drop as _drop_any
from test_phone import _item
from test_phone_queue import _client, _post
from test_phone_two_machines import _both_import, _sync

TS = "2026-11-21T02:30:00Z"  # the evening of the 20th on the phone
DAY = "2026-11-20"
LINE = "Knee 5/10 after stairs, took ibuprofen"
KNEE, SHOULDER = "is-0000000000000011", "is-0000000000000022"


def _issue(fx, title="Left knee pain", issue_id=KNEE, profile="pa"):
    events.append(fx.data_root, profile, "desktop", events.new(issues.REPORTED, "2026-11-01T09:00:00Z", issue_id=issue_id, issue=title))


def _note(fx, note=LINE, rid="r-900", profile="pa", email=EMAIL, ts=TS, day=DAY):
    _drop_any(fx, rid, "quick_note", profile=profile, email=email, answers={"note": note}, ts=ts, local_date=day)
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.quarantined) == (1, 0)
    return rep


def _waiting(fx, profile="pa"):
    return phone_queue.page_model(fx.data_root, profile)["notes"]


def _form(fx, profile="pa", **edits):
    """The confirm form as the page sends it unedited, with `edits`."""
    [n] = _waiting(fx, profile)
    d = n["draft"]
    return {"action": "note_confirm", "note": n["id"], "issue_id": d.issue_id or "", "severity": "" if d.severity is None else str(d.severity),
            "triggers": d.triggers or "", "treatment": d.treatment or "", "notes": n["text"], "checkin_date": n["day"]} | edits


def _checkins(fx, profile="pa"):
    return issues.load(fx.data_root, profile).checkins


def test_the_form_script_sends_the_section_import_reads():
    assert _js_object("SECTIONS")["Quick note"] == "quick_note" in phone.SECTIONS
    assert _js_object("KEYS")["Your quick note"] == "note"
    assert "MailApp" not in CODE_GS and "GmailApp" not in CODE_GS


def test_a_note_waits_as_a_draft_and_puts_nothing_on_the_log(fx, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a quick note tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    _issue(fx)
    rep = _note(fx)
    assert (rep.notes, rep.queued) == (1, 0) and "1 quick note(s) wait on the Phone queue page" in phone.summary(rep)
    [n] = _waiting(fx)
    assert (n["text"], n["day"]) == (LINE, DAY)
    d = n["draft"]
    assert (d.issue_id, d.severity, d.triggers, d.treatment) == (KNEE, 5, "stairs", "ibuprofen")
    book = issues.load(fx.data_root, "pa")
    assert book.checkins == [] and book.unmatched == []
    counts, _removed = run_rebuild(fx.ctx, fx.cfg)
    assert (counts["issue_checkins"], counts["issue_checkins_unmatched"], counts["issue_events_skipped"]) == (0, 0, 0)


def test_the_page_shows_the_count_and_an_editable_draft(fx):
    _issue(fx)
    _note(fx)
    _note(fx, "nothing the rules know", rid="r-901")
    page = unescape(_client(fx).get("/phone?profile=pa").text)
    assert "Quick notes: 2 waiting" in page and LINE in page and "nothing the rules know" in page
    assert f'<option value="{KNEE}" selected>' in page
    for field, value in (("severity", "5"), ("triggers", "stairs"), ("treatment", "ibuprofen"), ("checkin_date", DAY)):
        assert re.search(rf'<input [^>]*name="{field}"[^>]* value="{value}"', page), field
    assert re.search(rf'<textarea [^>]*name="notes"[^>]*>{re.escape(LINE)}</textarea>', page)
    assert "r-900" not in page and EMAIL not in page


def test_confirming_logs_an_ordinary_checkin_on_the_phones_day(fx):
    _issue(fx)
    _note(fx)
    form = _form(fx)
    r = _post(_client(fx), form)
    assert r.status_code == 303 and r.headers["location"] == "/phone?profile=pa&msg=phone_note_logged"
    with closing(sqlite3.connect(fx.ctx.cache_db)) as conn:  # the database is brought up to date straight away
        assert conn.execute("SELECT COUNT(*) FROM issue_checkins").fetchone() == (1,)
    assert "Logged as a check-in" in _client(fx).get(r.headers["location"]).text
    [c] = _checkins(fx)
    assert (c["issue_id"], c["severity_0_10"], c["triggers"], c["treatment"], c["notes"], c["source"]) == (KNEE, 5, "stairs", "ibuprofen", LINE, "phone")
    assert issues.day_of(c) == DAY and _waiting(fx) == []
    assert _post(_client(fx), form).status_code == 303  # the same form sent twice
    assert len(_checkins(fx)) == 1
    assert phone.run_import(fx.data_root, "desktop").imported == 0
    counts, _removed = run_rebuild(fx.ctx, fx.cfg)
    assert (counts["issue_checkins"], counts["issue_events_skipped"]) == (1, 0)
    before = dump_hash(fx.ctx.cache_db)
    run_rebuild(fx.ctx, fx.cfg)
    assert dump_hash(fx.ctx.cache_db) == before


def test_the_owners_edits_are_what_is_logged(fx, monkeypatch):
    from datetime import date

    class Today(date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 25)

    monkeypatch.setattr(issues, "date", Today)
    _issue(fx)
    _issue(fx, "Stiff shoulder", SHOULDER)
    _note(fx)
    form = _form(fx, issue_id=SHOULDER, severity="", triggers="lifting", treatment="", notes="shorter", checkin_date="2026-11-18")
    assert _post(_client(fx), form).status_code == 303
    [c] = _checkins(fx)
    assert (c["issue_id"], c["severity_0_10"], c["triggers"], c["treatment"], c["notes"]) == (SHOULDER, None, "lifting", None, "shorter")
    assert issues.day_of(c) == "2026-11-18"


def test_a_note_that_waited_months_still_takes_the_phones_day(fx):
    _issue(fx, title="Knee pain")
    _note(fx, ts="2026-01-05T14:30:00Z", day="2026-01-05")
    assert _post(_client(fx), _form(fx)).status_code == 303
    assert [issues.day_of(c) for c in _checkins(fx)] == ["2026-01-05"]


@pytest.mark.parametrize("edits, why", [
    ({"issue_id": ""}, "pick the issue"), ({"issue_id": SHOULDER}, "pick the issue"), ({"severity": "11"}, "whole number from 0 to 10"),
    ({"notes": f"saw {OWNER}"}, "an identifier is in the notes"), ({"treatment": "call 212-555-0177"}, "an identifier is in the treatment"),
    ({"checkin_date": "2999-01-01"}, "1 Jan 2999 hasn't come yet"), ({"notes": "x" * 1001}, "longer than 1000"),
    ({"note": "ev-0000000000000000"}, "isn't waiting any more"),
])
def test_a_form_that_isnt_right_logs_nothing_and_the_note_still_waits(fx, edits, why):
    _issue(fx)
    _issue(fx, "Shoulder pain", SHOULDER, profile="pb")  # the other profile's issue can't be picked
    _note(fx)
    r = _post(_client(fx), _form(fx, **edits))
    assert r.status_code == 422 and why in unescape(r.text)
    assert _checkins(fx) == [] and len(_waiting(fx)) == 1


def test_a_refused_form_keeps_what_was_typed(fx):
    _issue(fx)
    _issue(fx, "Stiff shoulder", SHOULDER)
    _note(fx)
    _note(fx, "hip 2/10", rid="r-901")
    [n, _other] = _waiting(fx)
    typed = {"action": "note_confirm", "note": n["id"], "issue_id": SHOULDER, "severity": "44", "triggers": "lifting <b>",
             "treatment": "a sling", "notes": "my words", "checkin_date": "2026-11-19"}
    r = _post(_client(fx), typed)
    page = unescape(r.text)
    assert r.status_code == 422 and page.count(f'value="{SHOULDER}" selected') == 1
    for value in ("44", "lifting <b>", "a sling", "2026-11-19"):
        assert page.count(f'value="{value}"') == 1, value
    assert "lifting <b>" not in r.text and ">my words</textarea>" in page and ">hip 2/10</textarea>" in page


def test_a_dismissal_that_cant_be_written_keeps_the_draft_on_the_page(fx, monkeypatch):
    _issue(fx)
    _note(fx)

    def full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(events, "append", full)
    r = _post(_client(fx), {"action": "note_dismiss", "note": _waiting(fx)[0]["id"]})
    assert r.status_code == 422 and f'<option value="{KNEE}" selected>' in r.text and 'value="ibuprofen"' in r.text


def test_a_dismissed_note_stays_dismissed(fx):
    _issue(fx)
    _note(fx)
    form = _form(fx)
    for _ in range(2):
        r = _post(_client(fx), {"action": "note_dismiss", "note": form["note"]})
        assert r.headers["location"] == "/phone?profile=pa&msg=phone_note_dismissed"
    assert "That note is set aside" in _client(fx).get(r.headers["location"]).text
    assert len(events.read(fx.data_root, (phone_queue.NOTE_DISMISSED,))) == 1
    assert _post(_client(fx), form).status_code == 422
    _drop_any(fx, "r-900", "quick_note", answers={"note": LINE}, ts=TS)
    assert phone.run_import(fx.data_root, "desktop").already == 1
    run_rebuild(fx.ctx, fx.cfg)
    assert _waiting(fx) == [] and _checkins(fx) == []


def test_a_note_both_machines_imported_waits_once_and_is_settled_on_either(fx, tmp_path):
    _issue(fx)
    other = _both_import(fx, tmp_path, "r-900", "quick_note", {"note": LINE})
    assert len(_waiting(fx)) == 1
    counts, _removed = run_rebuild(fx.ctx, fx.cfg)
    assert counts["phone_answers_twice"] == 1
    [theirs] = phone_queue.page_model(other, "pa")["notes"]  # the laptop's copy, with its own id
    assert theirs["id"] != _waiting(fx)[0]["id"]
    phone_queue.act(other, "pa", {"action": "note_dismiss", "note": theirs["id"]}, "laptop")
    _sync(fx, other)
    assert _waiting(fx) == []


def test_a_note_confirmed_on_both_machines_is_one_checkin(fx, tmp_path):
    _issue(fx)
    other = _both_import(fx, tmp_path, "r-900", "quick_note", {"note": LINE})
    form = _form(fx)
    assert _post(_client(fx), form).status_code == 303
    [theirs] = phone_queue.page_model(other, "pa")["notes"]
    phone_queue.act(other, "pa", form | {"note": theirs["id"]}, "laptop")
    _sync(fx, other)
    assert len(_checkins(fx)) == 1
    counts, _removed = run_rebuild(fx.ctx, fx.cfg)
    assert (counts["issue_checkins"], counts["issue_events_skipped"]) == (1, 0)


def test_a_listed_identifier_in_the_note_is_masked_before_it_is_written(fx):
    _issue(fx)
    _note(fx, f"Knee 5/10 after stairs, {OWNER} {MRN} 212-555-0177, took {OWNER} pills")
    text = "".join(p.read_text(encoding="utf-8") for p in (fx.data_root / "events").rglob("*.jsonl"))
    for planted in (*OWNER.split(), MRN, "212-555-0177"):
        assert planted not in text
    [n] = _waiting(fx)
    assert "[redacted]" in n["text"] and n["draft"].severity == 5 and n["draft"].treatment is None
    assert _post(_client(fx), _form(fx)).status_code == 303
    assert "[redacted]" in _checkins(fx)[0]["notes"]


def test_the_profiles_are_kept_apart(fx):
    _issue(fx)
    _issue(fx, "Knee pain", SHOULDER, profile="pb")
    _note(fx, rid="r-900")
    _note(fx, "knee 2/10", rid="r-901", profile="pb", email=SPOUSE_EMAIL)
    [mine], [theirs] = _waiting(fx), _waiting(fx, "pb")
    assert (mine["draft"].issue_id, theirs["draft"].issue_id) == (KNEE, SHOULDER)
    assert _post(_client(fx), _form(fx, "pb"), profile="pa").status_code == 422  # the spouse's note under the owner's page
    assert _post(_client(fx), _form(fx, "pb"), profile="pb").status_code == 303
    assert _checkins(fx) == [] and len(_checkins(fx, "pb")) == 1 and len(_waiting(fx)) == 1
    _drop_any(fx, "r-902", "quick_note", profile="pa", email=SPOUSE_EMAIL, answers={"note": LINE})
    assert phone.run_import(fx.data_root, "desktop").quarantined == 1  # who may log for whom holds for notes too


def test_a_medicine_in_a_note_never_touches_the_medication_log(fx):
    _issue(fx)
    _item(fx, name="Ibuprofen")
    before = events.read(fx.data_root, regimen.EVENT_KINDS)
    _note(fx)
    assert _post(_client(fx), _form(fx)).status_code == 303
    assert events.read(fx.data_root, regimen.EVENT_KINDS) == before
    assert phone_queue.queue(fx.data_root, "pa") == []


def test_red_flags_run_when_the_note_is_confirmed_not_before(fx, monkeypatch):
    rule = redflags.Rule("r", frozenset({"checkin"}), lambda ctx: (ctx["checkin"]["severity_0_10"] or 0) >= 5, "b")
    monkeypatch.setattr(redflags, "RULES", (rule,))
    _issue(fx)
    _note(fx)
    assert issues.load(fx.data_root, "pa").open_hits("pa") == []
    assert "no red-flag rule has seen it" in _client(fx).get("/phone").text
    assert _post(_client(fx), _form(fx)).status_code == 303
    [hit] = issues.load(fx.data_root, "pa").open_hits("pa")
    assert (hit["rule_id"], hit["issue_id"]) == ("r", KNEE)
    run_rebuild(fx.ctx, fx.cfg)
    with closing(sqlite3.connect(fx.ctx.cache_db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM red_flag_hits").fetchone() == (1,)


def test_a_profile_without_an_issue_is_told_where_to_add_one(fx):
    _note(fx)
    page = _client(fx).get("/phone?profile=pa").text
    assert "Quick notes: 1 waiting" in page and "/issues?profile=pa" in page and 'value="note_confirm"' not in page


def test_an_empty_note_is_quarantined(fx):
    _drop_any(fx, "r-900", "quick_note", answers={"note": "  "})
    assert phone.run_import(fx.data_root, "desktop").quarantined == 1


def test_an_old_forms_response_still_imports(fx):
    _issue(fx)
    _drop_any(fx, "r-900", answers={"issue": "Left knee pain", "severity": "4", "notes": LINE})  # an older script sends no local_date
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.imported, rep.notes) == (1, 0) and "quick note" not in phone.summary(rep)
    assert len(_checkins(fx)) == 1 and _waiting(fx) == []


def test_no_cli_command_confirms_a_note():
    source = open(cli.__file__, encoding="utf-8").read()
    assert "phone_queue" not in source and "note_confirm" not in source


def test_the_demo_shows_a_note_for_each_person(fx):
    from diagnoser.fixtures_tracking import write_demo_tracking

    write_demo_tracking(fx)
    [mine], [theirs] = _waiting(fx), _waiting(fx, "pb")
    assert (mine["text"], mine["draft"].severity, mine["draft"].triggers, mine["draft"].treatment) == (NOTES["pa"], 5, "stairs", "ibuprofen")
    assert mine["draft"].issue_id and theirs["draft"].issue_id and theirs["draft"].severity is None


def test_a_confirmed_note_goes_through_the_safety_rules_by_its_boxes_not_its_words(fx):
    from diagnoser import safety_drafts, safety_rules

    draft = next(d for d in safety_drafts.DRAFTS if d.draft_id == "sr-calf-clot")
    safety_rules.accept(fx.data_root, "pa", "desktop", safety_drafts.resolve(draft, {}, {}, False))
    _issue(fx)
    _note(fx, "calf swollen and red, zindle 5/10", rid="r-900")
    page = _client(fx).get("/phone").text
    assert 'name="sign:calf_swollen"' in page and " checked" not in page
    data = _form(fx) | {"issue_id": KNEE}
    refused = _post(_client(fx), data | {"sign:calf_swollen": "1", "issue_id": ""})
    assert refused.status_code == 422 and refused.text.count(" checked") == 1  # the tick comes back
    assert _post(_client(fx), data | {"sign:calf_swollen": "1"}).status_code == 303
    [hit] = issues.load(fx.data_root, "pa").open_hits("pa")
    assert hit["rule_id"] == "sr-calf-clot.clot" and hit["banner"] == draft.clauses[0].message
    _note(fx, "calf swollen and red", rid="r-901")
    assert _post(_client(fx), _form(fx) | {"issue_id": KNEE}).status_code == 303
    assert len(issues.load(fx.data_root, "pa").hits) == 1  # the words alone raise nothing
