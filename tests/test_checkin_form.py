"""The check-in's questions are the same on the desktop page and the phone Form (Phase 3)."""

import json
import re
from html import unescape
from pathlib import Path

from fastapi.testclient import TestClient

from diagnoser import checkin_form, phone
from diagnoser.fixtures import MRN, OWNER
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from test_phone import _drop, _phone_events

CODE_GS = (Path(__file__).resolve().parents[1] / "phone" / "Code.gs").read_text(encoding="utf-8")
PORT = 54351
ORIGIN = f"http://127.0.0.1:{PORT}"


def _js_object(name: str) -> dict[str, str]:
    """A `var NAME = { 'title': 'value', ... };` block of Code.gs, as a dict."""
    block = re.search(rf"var {name} = \{{(.*?)\n\}};", CODE_GS, re.S)
    assert block, f"Code.gs has no {name}"
    return dict(re.findall(r"^\s*'([^']+)':\s*'([^']+)'", block.group(1), re.M))


def test_the_phone_script_maps_every_desktop_label_to_its_key():
    keys = _js_object("KEYS")
    for q in checkin_form.QUESTIONS:
        assert keys.get(q.label) == q.key, f"Code.gs KEYS lacks {q.label!r} -> {q.key!r}"


def test_setup_retitles_older_questions_only_to_desktop_labels():
    labels = {q.label for q in checkin_form.QUESTIONS}
    retitle = _js_object("RETITLE")
    assert retitle and set(retitle.values()) <= labels
    assert "Notes" not in retitle, "the New issue section has a Notes question too"
    keys = _js_object("KEYS")
    assert all(old in keys for old in retitle), "a Form not yet retitled still imports"


def test_a_form_with_the_old_body_system_title_still_imports_and_gets_its_choices():
    keys = _js_object("KEYS")
    assert keys.get("What is it about?") == keys.get("Which part of the body is it about?") == "body_system"
    assert "var BODY_SYSTEM = 'What is it about?';" in CODE_GS
    assert "var BODY_SYSTEM_BEFORE = 'Which part of the body is it about?';" in CODE_GS
    assert "item.getTitle() === BODY_SYSTEM || item.getTitle() === BODY_SYSTEM_BEFORE" in CODE_GS


def test_the_stiffness_question_setup_requires_is_the_desktop_one():
    assert f"var STIFFNESS = '{checkin_form.BY_KEY['stiffness'].label}';" in CODE_GS


def test_the_desktop_checkin_shows_the_shared_labels_and_choices(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    c.post("/issues/pa", data={"action": "create", "title": "Left zindle pain"}, headers={"Origin": ORIGIN})
    page = unescape(c.get("/issues", params={"profile": "pa"}).text)
    for q in checkin_form.QUESTIONS:
        assert q.label in page
        for choice in q.choices:
            assert f'data-chip-value="{choice}"' in page


def test_form_choices_carry_the_checkin_labels_and_choices(fx):
    data = json.loads(phone.write_choices(fx.data_root).read_text(encoding="utf-8"))
    assert data["checkin"]["labels"]["triggers"] == checkin_form.BY_KEY["triggers"].label
    assert data["checkin"]["choices"] == {"character": list(checkin_form.CHARACTER_CHOICES),
                                          "triggers": list(checkin_form.TRIGGER_CHOICES)}


def test_a_phone_checkin_imports_ticked_choices_and_the_new_answers(fx):
    _drop(fx, "r-200", answers={
        "issue": "left knee", "stiffness": "10", "character": ["sharp", "burning"], "triggers": ["stairs", "a long drive"],
        "function_note": "kneeling", "treatment": "ice pack",
    })
    assert phone.run_import(fx.data_root, "desktop").imported == 1
    [(_p, ev)] = _phone_events(fx)
    assert (ev["character"], ev["triggers"]) == ("sharp, burning", "stairs, a long drive")
    assert (ev["function_note"], ev["treatment"]) == ("kneeling", "ice pack")


def test_ticked_and_other_answers_are_scrubbed(fx):
    _drop(fx, "r-201", answers={"issue": "left knee", "stiffness": "0", "triggers": ["walking", f"{OWNER} {MRN}"],
                                "treatment": f"from {OWNER}"})
    phone.run_import(fx.data_root, "desktop")
    [(_p, ev)] = _phone_events(fx)
    text = json.dumps(ev)
    assert OWNER not in text and MRN not in text
    assert ev["triggers"].startswith("walking, ")
