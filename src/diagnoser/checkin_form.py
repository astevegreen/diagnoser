"""The check-in's questions, one list for the desktop Check-in screen and the phone Form (Phase 3).

The Issues page labels its check-in fields from `QUESTIONS`, and `phone.write_choices`
puts the same labels and choices in `inbox/form_choices.json`. `phone/Code.gs` maps
each label to its answer key (`KEYS`), and its `setup()` retitles a Form's older
questions to these labels. `tests/test_checkin_form.py` checks that Code.gs and this
list agree, so a label changed here and not there fails the suite.

The choices are tap-to-fill suggestions on the desktop and checkbox choices on the
phone. Either way the answer is free text: the ticked or tapped words, joined by ", ".
The choices below are the joint-and-tendon ones; an issue's body system picks its own
(`history_form.SYSTEMS`): the page shows that system's, and the phone Form each profile's
active issues' systems' together (`history_form.checkin_choices`).
"""

from __future__ import annotations

from dataclasses import dataclass

from diagnoser import history_form

CHARACTER_CHOICES = history_form.BY_KEY[history_form.LEGACY].character
TRIGGER_CHOICES = history_form.BY_KEY[history_form.LEGACY].triggers


@dataclass(frozen=True)
class Question:
    key: str  # the answer key the phone script sends and the check-in event stores
    label: str  # the question's title, the same on the page and the Form
    choices: tuple[str, ...] = ()


QUESTIONS = (
    Question("severity", "How bad is it right now? (0–10)"),
    Question("character", "What does it feel like? (character)", CHARACTER_CHOICES),
    Question("stiffness", "Morning stiffness (minutes)"),
    Question("triggers", "What seemed to trigger or worsen it?", TRIGGER_CHOICES),
    Question("helped", "What helped?"),
    Question("function_note", "What is harder to do?"),
    Question("treatment", "What did you try for it?"),
    Question("notes", "Other notes"),
)
BY_KEY = {q.key: q for q in QUESTIONS}


def choices_payload(systems: dict[str, list] | None = None) -> dict:
    """The check-in part of `form_choices.json`: each question's label, the joint-and-tendon choices (`choices`, which
    an older script reads), and per profile the choices of its active issues' body systems (`profiles`)."""
    return {
        "labels": {q.key: q.label for q in QUESTIONS},
        "choices": {q.key: list(q.choices) for q in QUESTIONS if q.choices},
        "profiles": {p: history_form.checkin_choices(keys) for p, keys in sorted((systems or {}).items())},
    }
