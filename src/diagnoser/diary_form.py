"""Diary entries from the phone's Google Form (PLAN §6.1): the questions the Form asks, and what an answer becomes.

Both come from the diary's definition (`diaries.DIARIES`), so a new diary needs nothing here or in `phone/Code.gs`.
`payload` puts each diary's section into `inbox/form_choices.json`; the script's `addDiaries` builds the sections from it,
and sends a diary's answers under the questions' titles. A title starts with the diary's label ("Headache: Notes"), as the
script tells questions apart by title.

**An entry is saved as if it had been typed on the page when the Form was sent**, by the same checks (`diaries.checked`).
What was typed is scrubbed first, as every phone answer is. An entry those checks refuse, such as one on a day said to have
none, isn't dropped and isn't guessed at: it is kept as `diary_held` and waits on the Diaries page with the reason.
An answer that isn't one of the choices is kept beside the entry in its own words (`unread`), never matched to one.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, time, timezone
from pathlib import Path

from diagnoser import dates, diaries, events
from diagnoser.diaries import CHOICE, MOMENT, NUMBER, SCALE, STRETCH, TEXT, TICKS, Diary, Field
from diagnoser.errors import UserError

NONE = "None that day?"
# The words above the page's own form (`_emergency.html`; a test keeps them equal).
EMERGENCY = ("If something is new and sudden, such as chest pressure, severe trouble breathing, weakness or numbness down one side, trouble speaking, "
             "a drooping face, sudden loss of sight, the worst headache of your life, vomiting blood, or black or bloody stool, don't wait for this page: "
             "call your local emergency number now.")
_KEPT = 2000  # characters of an answer kept, as for the Form's other questions


def choice(diary: Diary) -> str:
    """The diary's choice under "What are you logging?", and its section's title."""
    return f"{diary.label} diary"


def by_choice(section: object) -> Diary | None:
    return next((d for d in diaries.DIARIES if choice(d) == section), None)


def _times(diary: Diary) -> list[tuple[str, str, str, str]]:
    """(the form's name, the title, the type, the help) of the questions that say when."""
    if diary.span == MOMENT:
        return [("at_date", "Date", "date", "Leave empty for today."),
                ("at_time", "Time", "time", "Leave the date and the time empty for right now. A date without a time means you don't know the time.")]
    if diary.span == STRETCH:
        return [("at_date", "Started on", "date", "Leave empty for today."), ("at_time", "Started at", "time", "Leave empty if you don't know."),
                ("until_date", "Ended on", "date", "Leave empty if it isn't over, or if it ended the day it started."),
                ("until_time", "Ended at", "time", "Leave empty if it isn't over, or if you don't know.")]
    return [("at_date", "Date", "date", "Leave empty for today.")]


def title(diary: Diary, words: str) -> str:
    return f"{diary.label}: {words}"


def questions(diary: Diary) -> list[dict]:
    """The section's questions in order, as `addDiaries` builds them. None is required: an entry may leave any of them empty."""
    rows = [{"title": title(diary, NONE), "type": TICKS, "help": "Tick only for a day with none, and leave the rest empty but the date.", "choices": [diary.nothing]}]
    rows += [{"title": title(diary, words), "type": kind, "help": hint} for _name, words, kind, hint in _times(diary)]
    for f in diary.fields:
        row = {"title": title(diary, f.label), "type": f.kind, "help": f.hint}
        if f.kind in (CHOICE, TICKS):
            row["choices"] = list(f.words.values())
        elif f.kind in (NUMBER, SCALE):
            row |= {"low": f.low, "high": f.high}
        else:
            row["longest"] = diaries.TEXT_MAX
        rows.append(row)
    return rows


def payload() -> list[dict]:
    """The diaries' part of `form_choices.json`: the same for everyone, so it doesn't say who keeps one."""
    return [{"choice": choice(d), "help": f"{EMERGENCY}\n\n{d.intro}", "questions": questions(d)} for d in diaries.DIARIES]


def _words(value: object) -> list[str]:
    """An answer as the script sends it, as the texts in it: a tick list has several, and an empty answer none."""
    return [str(v).strip() for v in (value if isinstance(value, list) else [value]) if v is not None and not isinstance(v, (bool, dict, list)) and str(v).strip()]


def _picked(f: Field, given: list[str]) -> tuple[list[str], list[str]]:
    """(the values the form takes, the answers that aren't one of the question's)."""
    if f.kind in (CHOICE, TICKS):
        keys = {words: key for key, words in f.options}
        return [keys[w] for w in given if w in keys], [w for w in given if w not in keys]
    if f.kind in (NUMBER, SCALE):
        good = [w for w in given if diaries.takes(f, w)]
        return good, [w for w in given if w not in good]
    return given, []


def read(diary: Diary, answers: dict, day: str, clock: str) -> tuple[dict, list[str]]:
    """(the page's form, what couldn't be read) from the answers by title. `day` and `clock` are when it was sent, there."""
    form: dict[str, list[str]] = {}
    unread: list[str] = []
    names = {title(diary, words): name for name, words, _kind, _hint in _times(diary)}
    fields = {title(diary, f.label): f for f in diary.fields}
    for asked, value in answers.items():
        given = _words(value)
        if not given:
            continue
        if asked == title(diary, NONE):
            form["none"], other = (["1"] if diary.nothing in given else []), [w for w in given if w != diary.nothing]
        elif asked in names:
            form[names[asked]], other = given[:1], []
        elif asked in fields:
            form[f"f:{fields[asked].key}"], other = _picked(fields[asked], given)
        else:
            other = given
        unread += [f"{asked}: {w}" for w in other]
    form = {k: v for k, v in form.items() if v}
    if not form.get("at_date"):
        if diary.span == MOMENT and "at_time" not in form and "none" not in form:
            form["at_time"] = [clock]
        form["at_date"] = [day]
    return form, unread


def _sent(resp: dict) -> datetime:
    """When it was sent, by the clock where it was: the script says so, else this computer's zone does."""
    utc = datetime.fromisoformat(resp["submitted_at"].replace("Z", "+00:00")).astimezone(timezone.utc)
    if (day := resp.get("local_date")) and (clock := resp.get("local_time")):
        return datetime.combine(date.fromisoformat(day), time.fromisoformat(clock), dates.LOCAL_ZONE)
    return utc.astimezone(dates.LOCAL_ZONE)


def to_event(root: Path, resp: dict, diary: Diary, scrub: Callable[[str], str]) -> dict:
    """The one event a diary response becomes: the entry, or `diary_held` with why it can't be saved yet."""
    now = _sent(resp)
    form, unread = read(diary, resp.get("answers", {}), now.date().isoformat(), f"{now:%H:%M}")
    typed = {f"f:{f.key}" for f in diary.fields if f.kind == TEXT}
    form = {k: [scrub(w)[:_KEPT] for w in v] if k in typed else [w[:_KEPT] for w in v] for k, v in form.items()}
    ts, base = resp["submitted_at"], {"via": "phone", "response_id": resp["response_id"], "unread": [scrub(w)[:_KEPT] for w in unread] or None}
    try:
        if "none" in form and any(k.startswith("f:") or k in ("at_time", "until_date", "until_time") for k in form):
            del form["none"]
            raise UserError(f"\"{diary.nothing}\" was ticked and other questions were answered too. Save it if there was one; dismiss it if there was none")
        if "none" not in form and _words(resp.get("answers", {}).get(title(diary, NONE))):
            raise UserError(f"the tick under \"{NONE}\" isn't one this version knows. Save it if there was one; dismiss it if there was none")
        return diaries.checked(root, resp["profile"], diary, form, events.new(diaries.LOGGED, ts, **base), now)
    except UserError as exc:
        # A date or time isn't scrubbed above, and here it may be anything.
        form = {k: v if k == "none" or k.startswith("f:") else [scrub(w) for w in v] for k, v in form.items()}
        return events.new(diaries.HELD, ts, **base, diary=diary.key, form=form, reason=scrub(str(exc)))


def unread_count(ev: dict) -> int:
    return len(ev["unread"]) if isinstance(ev.get("unread"), list) else 0

