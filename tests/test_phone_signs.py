"""The phone Form's "Warning signs" question: the page's own boxes, imported so that the safety rules read them as the page's (PLAN §6.1)."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from contextlib import closing
from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import checkin_form, evidence, events, issues, phone, regimen, safety_drafts, safety_rules
from diagnoser.errors import UserError
from diagnoser.fixtures import MRN, OWNER
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from test_checkin_form import CODE_GS, ORIGIN, PORT, _js_object
from test_phone import _drop, _phone_events
from test_phone_two_machines import _both_import, _sync

KNEE = "is-00000000000000a1"
TITLE = "Left zindle"
DAY, TS = "2026-11-20", "2026-11-20T14:30:00Z"
CALF, FEVER, CHEST = (safety_rules.SIGNS[k] for k in ("calf_swollen", "fever", "chest_pain"))


@pytest.fixture
def client(fx) -> TestClient:
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _issue(root, ts="2026-11-01T09:00:00Z", title=TITLE):
    events.append(root, "pa", "desktop", events.new(issues.REPORTED, ts, issue_id=KNEE, issue=title))


def _accept(root, rule_id="sr-calf-clot", ts="2026-11-02T09:00:00Z", earlier=False):
    draft = next(d for d in safety_drafts.DRAFTS if d.draft_id == rule_id)
    picks = {c.choice_id: c.options[0].option_id for c in draft.choices}
    events.append(root, "pa", "desktop", events.new(safety_rules.ACCEPTED, ts, **safety_drafts.resolve(draft, picks, {}, earlier)))


def _send(fx, signs, rid="r-900", ts=TS, **answers):
    _drop(fx, rid, answers={"issue": TITLE, "severity": "4", "stiffness": "0", **answers} | ({} if signs is ... else {"signs": signs}), ts=ts)


def _import(fx, signs, **more):
    _send(fx, signs, **more)
    return phone.run_import(fx.data_root, "desktop")


def _open(fx):
    return issues.load(fx.data_root, "pa").open_hits("pa")


def _held(fx) -> bool:
    if not events.read(fx.data_root, (regimen.CONFIRMED,), "pa"):  # else the stale medication list refuses first
        events.append(fx.data_root, "pa", "desktop", events.new(regimen.CONFIRMED, "2026-11-19T10:00:00Z", date="2026-11-19", items=[]))
    try:
        evidence.check_gates(fx.data_root, "pa", KNEE, DAY)
    except evidence.GateRefused as exc:
        assert "red flag" in str(exc)
        return True
    return False


# ---- one list of boxes -----------------------------------------------------------------------------------


def test_the_form_and_the_page_have_the_same_boxes_and_the_same_words(fx, client):
    _issue(fx.data_root)
    sent = json.loads(phone.write_choices(fx.data_root).read_text(encoding="utf-8"))["checkin"]["signs"]
    page = unescape(client.get("/issues", params={"profile": "pa"}).text)
    section = page[page.index(f'id="chk-{KNEE}-signs"'):]
    section = section[:section.index("</details>")]
    boxes = re.findall(r'name="sign:(\w+)" value="1"> ([^<]+)</label>', section)
    assert boxes == list(safety_rules.SIGNS.items())
    assert sent["choices"] == [label for _key, label in boxes]
    assert len({safety_rules.signals.fold(c) for c in sent["choices"]}) == len(boxes)  # a label names one box
    assert f"<summary>{sent['label']} " in section
    hint = re.search(r'<p class="muted hint">(.*?never as a no\.)', section).group(1)
    assert hint.startswith("In an emergency, call your local emergency number now;") and sent["help"].startswith(hint)
    assert "only when Diagnoser imports" in sent["help"]


def test_the_script_knows_the_question_by_the_pages_title():
    assert _js_object("KEYS")[safety_rules.SIGNS_TITLE] == "signs"
    assert f"var WARNING_SIGNS = '{safety_rules.SIGNS_TITLE}';" in CODE_GS
    assert not re.search(r"JOINED = \{[^}]*signs", CODE_GS), "some boxes hold a comma"
    assert CHEST not in CODE_GS, "the boxes come from form_choices.json, not a second list"


def test_an_older_script_finds_the_boxes_nowhere_it_looks():
    """It gives every labelled question an Other choice, which the boxes must not have."""
    sent = checkin_form.choices_payload({"pa": [None]})
    assert "signs" not in sent["labels"] and "signs" not in sent["choices"] and "signs" not in sent["profiles"]["pa"]


# ---- the event -------------------------------------------------------------------------------------------


def test_ticked_boxes_are_stored_as_the_page_stores_them(fx):
    _issue(fx.data_root)
    rep = _import(fx, [FEVER, CHEST])
    page = issues.checkin_event(fx.data_root, KNEE, {"sign:fever": "1", "sign:chest_pain": "1"}, DAY)
    [(_p, ev)] = _phone_events(fx)
    assert ev["signs"] == page["signs"] == ["chest_pain", "fever"]
    assert "signs_unread" not in ev and rep.unread_signs == 0 and "warning sign" not in phone.summary(rep)
    [c] = issues.load(fx.data_root, "pa").checkins
    assert c["signs"] == ["chest_pain", "fever"]


@pytest.mark.parametrize("signs", [..., None, [], "", [" "]], ids=["no question", "null", "none ticked", "empty", "blank"])
def test_nothing_ticked_is_nothing_said(fx, signs):
    _issue(fx.data_root)
    assert _import(fx, signs).imported == 1
    [(_p, ev)] = _phone_events(fx)
    page = issues.checkin_event(fx.data_root, KNEE, {"severity": "4"}, DAY)
    assert "signs" not in ev and "signs_unread" not in ev and "signs" not in page


def test_a_box_matches_whole_whatever_the_spacing_and_case(fx):
    _import(fx, f"  {CALF.upper()} ")
    assert _phone_events(fx)[0][1]["signs"] == ["calf_swollen"]


def test_a_text_that_isnt_a_box_is_kept_and_shown_never_guessed(fx, client):
    _issue(fx.data_root)
    _accept(fx.data_root)
    rep = _import(fx, ["calf_swollen", "A swollen calf", CALF[:-1], "Option 1", f"{OWNER} {MRN}", FEVER])
    [(_p, ev)] = _phone_events(fx)
    assert ev["signs"] == ["fever"]
    assert ev["signs_unread"][:4] == ["calf_swollen", "A swollen calf", CALF[:-1], "Option 1"] and len(ev["signs_unread"]) == 5
    assert OWNER not in json.dumps(ev) and MRN not in json.dumps(ev)
    assert _open(fx) == []
    assert rep.unread_signs == 1 and "1 check-in(s) have a ticked warning sign that isn't one of the boxes" in phone.summary(rep)
    assert any(p.startswith("r-900: a ticked warning sign") and "swollen" not in p for p in rep.problems)
    page = unescape(client.get("/issues", params={"profile": "pa"}).text)
    assert f"ticked: {FEVER}" in page and "not one of the warning-sign boxes, so no rule read it: calf_swollen, A swollen calf" in page
    assert "Ticked, but not one of the boxes" in client.post("/search", data={"profile": "pa", "q": "swollen calf"}, headers={"Origin": ORIGIN}).text


def test_a_known_box_still_counts_beside_an_unknown_text(fx):
    _issue(fx.data_root)
    _accept(fx.data_root)
    _import(fx, ["Option 1", CALF])
    assert [h["rule_id"] for h in _open(fx)] == ["sr-calf-clot.clot"]


def test_an_unknown_text_shows_while_the_checkin_waits_for_its_issue(fx, client):
    _import(fx, ["Option 1"])
    page = unescape(client.get("/issues", params={"profile": "pa"}).text)
    waiting = page[page.index('<section id="unmatched">'):]
    assert "so no rule read it: Option 1" in waiting


def test_an_unknown_text_shows_beside_a_closed_issue(fx, client):
    _issue(fx.data_root)
    events.append(fx.data_root, "pa", "desktop", events.new(issues.CLOSED, "2026-11-10T09:00:00Z", issue_id=KNEE))
    _import(fx, ["Option 1"])
    page = unescape(client.get("/issues", params={"profile": "pa"}).text)
    assert "so no rule read it: Option 1" in page[page.index('<section id="closed">'):]


@pytest.mark.parametrize("signs", [{"a": 1}, 3, True, [["fever"]], [1]])
def test_an_answer_of_another_shape_is_quarantined(fx, signs):
    rep = _import(fx, signs)
    assert rep.quarantined == 1 and _phone_events(fx) == []


@pytest.mark.parametrize("raw", ["x", 3, {"a": 1}, [None, 2]])
def test_a_malformed_unread_field_never_breaks_the_page(raw):
    assert safety_rules.event_signs_unread({"signs_unread": raw}) == []


# ---- the rules -------------------------------------------------------------------------------------------


def test_an_imported_tick_raises_the_banner_and_holds_the_differential_as_the_pages_does(fx, client):
    _issue(fx.data_root)
    _accept(fx.data_root)
    _send(fx, [CALF])
    assert _open(fx) == []  # nothing is read before the import
    phone.run_import(fx.data_root, "desktop")
    [hit] = _open(fx)
    clause = next(d for d in safety_drafts.DRAFTS if d.draft_id == "sr-calf-clot").clauses[0]
    assert (hit["issue_id"], hit["ts"], hit["banner"]) == (KNEE, TS, clause.message)
    assert clause.message in unescape(client.get("/issues", params={"profile": "pa"}).text)
    assert _held(fx)
    run_rebuild(fx.ctx, fx.cfg)
    with closing(sqlite3.connect(fx.ctx.cache_db)) as conn:
        assert conn.execute("SELECT rule_id, issue_id FROM red_flag_hits").fetchall() == [("sr-calf-clot.clot", KNEE)]
    issues.act(fx.data_root, "pa", {"action": "ack", "key": hit["key"]}, "desktop")
    assert _open(fx) == [] and not _held(fx)


def test_the_same_response_again_raises_nothing_new(fx):
    _issue(fx.data_root)
    _accept(fx.data_root)
    _import(fx, [CALF])
    issues.act(fx.data_root, "pa", {"action": "ack", "key": _open(fx)[0]["key"]}, "desktop")
    assert _import(fx, [CALF]).already == 1
    assert len(issues.load(fx.data_root, "pa").hits) == 1 and _open(fx) == []


def test_both_machines_importing_it_raise_one_banner_and_either_acknowledgement_stands(fx, tmp_path):
    _issue(fx.data_root)
    _accept(fx.data_root)
    other = _both_import(fx, tmp_path, "r-900", "checkin", {"issue": TITLE, "signs": [CALF]})
    assert len(_open(fx)) == 1
    [theirs] = issues.load(other, "pa").open_hits("pa")  # the laptop's own copy, before Drive syncs
    issues.act(other, "pa", {"action": "ack", "key": theirs["key"]}, "laptop")
    _sync(fx, other)
    assert _open(fx) == [] and len(issues.load(fx.data_root, "pa").hits) == 1


@pytest.mark.parametrize("claimed_by", ["a new issue", "the owner"])
def test_a_checkin_matched_to_its_issue_later_takes_its_banner_along(fx, claimed_by):
    _accept(fx.data_root)
    _import(fx, [CALF], issue="Other (type it)", other_issue=TITLE if claimed_by == "a new issue" else "")
    assert [h["issue_id"] for h in _open(fx)] == [None]
    assert _held(fx)  # it holds every issue until it has one
    _issue(fx.data_root, ts="2026-11-21T09:00:00Z")
    if claimed_by == "the owner":
        [c] = issues.load(fx.data_root, "pa").unmatched
        issues.act(fx.data_root, "pa", {"action": "attach_checkin", "issue_id": KNEE, "checkin_id": c["event_id"]}, "desktop")
    assert [h["issue_id"] for h in _open(fx)] == [KNEE]
    assert issues.load(fx.data_root, "pa").unmatched == []


@pytest.mark.parametrize(("earlier", "hits"), [(False, 0), (True, 1)])
def test_a_late_import_is_read_by_when_it_was_sent(fx, earlier, hits):
    """A rule accepted between the sending and the import reads it only when the owner included earlier entries, as on the page."""
    _issue(fx.data_root)
    _accept(fx.data_root, ts="2026-11-25T09:00:00Z", earlier=earlier)
    _import(fx, [CALF])
    assert len(_open(fx)) == hits


def _medicine(fx, day, since=None):
    item = "it-00000000000000d1"
    events.append(fx.data_root, "pa", "desktop", events.new(regimen.ADDED, f"{day}T08:00:00Z", item_id=item, name="Ciprofloxacin",
                                                            item_kind="rx", ingredients=["Ciprofloxacin"]))
    events.append(fx.data_root, "pa", "desktop", events.new(regimen.STARTED, f"{day}T08:00:01Z", item_id=item, date=since or day,
                                                            precision="day"))


def test_a_late_import_meets_the_medicines_of_its_own_day(fx):
    tendon = [safety_rules.SIGNS["tendon_new"]]
    _issue(fx.data_root)
    _accept(fx.data_root, "sr-fq-tendon")
    _medicine(fx, "2026-11-18")
    _import(fx, tendon, rid="r-901", ts="2026-11-10T09:00:00Z")  # sent before the medicine, imported after it was logged
    assert _open(fx) == []
    _import(fx, tendon, rid="r-902")
    assert [h["ts"] for h in _open(fx)] == [TS]


@pytest.mark.parametrize(("since", "hits"), [("2026-11-18", 1), ("2026-11-21", 0)])
def test_a_medicine_logged_after_the_checkin_was_sent_is_matched_by_the_days_it_was_taken(fx, since, hits):
    """As for a check-in on the page (owner, 25 Dec 2026): what counts is its first day, not when it was logged."""
    _issue(fx.data_root)
    _accept(fx.data_root, "sr-fq-tendon")
    _medicine(fx, "2026-11-22", since=since)
    _import(fx, [safety_rules.SIGNS["tendon_new"]])
    assert [h["ts"] for h in _open(fx)] == [TS] * hits


def test_a_phone_medicine_mapped_from_the_queue_later_still_meets_the_tick(fx):
    """The start waits on the Phone queue when the check-in is imported; once mapped it stands at the time it was sent."""
    from diagnoser import phone_queue

    _issue(fx.data_root)
    _accept(fx.data_root, "sr-fq-tendon")
    _drop(fx, "r-899", section="med_change", ts="2026-11-19T09:00:00Z",
          answers={"change": "start", "item": "Other (type it)", "other": "Ciprofloxacin", "date": "2026-11-19"})
    assert _import(fx, [safety_rules.SIGNS["tendon_new"]]).queued == 1
    assert _open(fx) == []
    form = {"action": "add", "key": "ciprofloxacin", "name": "Ciprofloxacin", "item_kind": "rx", "kind": "rx", "ingredients": "Ciprofloxacin"}
    phone_queue.act(fx.data_root, "pa", form, "desktop")
    assert [h["rule_id"].split(".")[0] for h in _open(fx)] == ["sr-fq-tendon"]


def test_a_response_archived_before_the_question_is_not_read_again(fx):
    _issue(fx.data_root)
    _accept(fx.data_root)
    _import(fx, ...)
    [archived] = (fx.data_root / "imports" / "phone").glob("*/r-900.json")
    shutil.copyfile(archived, fx.data_root / "inbox" / "phone" / "r-900.json")
    rep = phone.run_import(fx.data_root, "desktop")
    assert (rep.already, rep.imported, len(_phone_events(fx))) == (1, 0, 1)
    assert _open(fx) == []


def test_a_refused_box_on_the_page_is_still_refused():
    with pytest.raises(UserError, match="reload"):
        safety_rules.form_signs({"sign:nope": "1"})
