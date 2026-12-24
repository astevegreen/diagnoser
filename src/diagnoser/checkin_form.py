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

The person's own words come first (owner, 10 Dec 2026): the page offers the words
already used in this issue's check-ins, the phone Form the words used in the
profile's active issues' check-ins, at most `WORDS_SHOWN` each, most used first
(`past_words`). The suggestions follow, less any word already offered
(`with_own_words`). A stored answer splits into words the way the chips and the
phone's ticks join them (`split_words`).

The warning-sign boxes are no free-text question: their one list is `safety_rules.SIGN_GROUPS`, which the page draws and
`choices_payload` hands to the Form under `signs`, a part of its own that a script from before the question passes over.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from diagnoser import history_form, safety_rules
from diagnoser.scrub import MASK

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
WORD_FIELDS = ("character", "triggers")  # the questions with chips on the page and checkboxes on the phone
WORDS_SHOWN = 8  # the person's own words offered ahead of the suggestions, per question


def split_words(text: str | None) -> list[str]:
    """A stored answer's words: split at commas, as enhance.js and Code.gs join them with ", "; spaces tidied."""
    return [w for w in (" ".join(part.split()) for part in (text or "").split(",")) if w]


def past_words(checkins: Iterable[dict], field: str, cap: int = WORDS_SHOWN,
               keep: Callable[[str], bool] | None = None) -> list[str]:
    """The words of `field` in `checkins` (oldest first), the most used first and, among equals, the most recently
    used; a word counts once per check-in, compared case-insensitively, and is spelled as last typed. A word holding
    the scrubber's mask, one longer than a choice may be (`history_form.ANSWER_MAX`), and one `keep` turns down are
    left out."""
    seen: dict[str, list] = {}  # folded word -> [check-ins that used it, the last one's position, its last spelling]
    for n, c in enumerate(checkins):
        for word in {w.casefold(): w for w in split_words(c.get(field))}.values():
            if MASK in word.casefold() or len(word) > history_form.ANSWER_MAX or (keep is not None and not keep(word)):
                continue
            s = seen.setdefault(word.casefold(), [0, n, word])
            s[0], s[1], s[2] = s[0] + 1, n, word
    return [s[2] for s in sorted(seen.values(), key=lambda s: (-s[0], -s[1]))][:cap]


def with_own_words(own: list[str], suggested: Iterable[str]) -> list[str]:
    """The person's own words, then the suggestions not already among them (compared case-insensitively)."""
    have = {w.casefold() for w in own}
    return [*own, *(s for s in suggested if s.casefold() not in have)]


def choices_payload(systems: dict[str, list] | None = None, words: dict[str, dict[str, list[str]]] | None = None) -> dict:
    """The check-in part of `form_choices.json`: each question's label, the joint-and-tendon choices (`choices`, which
    an older script reads), and per profile the choices of its active issues' body systems (`profiles`), after the
    profile's own `words` (profile -> question -> words, already screened), and the warning-sign boxes (`signs`)."""
    words = words or {}
    return {
        "labels": {q.key: q.label for q in QUESTIONS},
        "choices": {q.key: list(q.choices) for q in QUESTIONS if q.choices},
        "profiles": {p: {f: with_own_words(words.get(p, {}).get(f, []), v) for f, v in history_form.checkin_choices(keys).items()}
                     for p, keys in sorted((systems or {}).items())},
        "signs": safety_rules.form_question(),
    }
