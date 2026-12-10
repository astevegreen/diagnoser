"""The brief as an agent reaches it (PLAN §4.5): `brief show` reads it pseudonymized, `brief questions` drafts its questions.

**`show <profile>`** prints, as JSON, the brief as it stands now, before `brief
render` fits it to one page: the assembled sections, never the name or date of birth, which only
`render` reads and only into `brief.html` and `brief.pdf`. With a date it
prints the `brief.json` saved in that day's `exports/` folder instead. Every
text passes a scrubber that knows the identities file and, besides it, each
profile's names and birth date from `private/profiles.toml` (`agent_scrub`), so a
name or birth date typed into an issue title or a follow-up isn't printed. A
name in neither file (a relative, a clinician) that the owner typed into an
issue or a medication does print: no list knows it.

**`questions <profile> --question "..." ...`** saves 3 to 5 questions, in
priority order, as `exports/<profile>/<yyyy-mm-dd>-brief/questions.json`. They
are drafts: the next `render` prints the newest ones, with the day they were
drafted, and the owner reads the brief before anyone else does. A second draft
on one day replaces the first. The check (`check`) is the schema: a short list
of one-line questions, each ending in a question mark, with nothing in them
the scrubber would replace. Its errors never quote a question.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date
from pathlib import Path

from diagnoser import brief
from diagnoser.agent_scrub import for_agents
from diagnoser.errors import UserError
from diagnoser.layout import DATE
from diagnoser.paths import atomic_write_text
from diagnoser.scrub import MASK, Scrubber

DRAFT = "questions.json"
MIN_QUESTIONS, MAX_QUESTIONS = 3, 5
MAX_LENGTH = 200  # characters in one question


def _clean(value, scrub: Scrubber):
    """The value with every text in it scrubbed, but not the keys, which are the assembler's own words; a number
    that is a known identifier's digits is masked, as `query` does."""
    if isinstance(value, dict):
        return {k: _clean(v, scrub) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v, scrub) for v in value]
    if isinstance(value, (int, float)) and not isinstance(value, bool) and scrub.masks_number(value):
        return MASK
    return scrub(value)


# ---- show ------------------------------------------------------------------------------


def _day(value: str) -> str:
    if not re.fullmatch(DATE, value or ""):
        raise UserError("write the brief's date as YYYY-MM-DD")
    return value


def saved(root: Path, profile: str, day: str) -> dict:
    """The `brief.json` rendered for a profile on a day."""
    path = brief.export_dir(root, profile, _day(day)) / brief.INPUT
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise UserError("no brief was rendered for that profile on that day") from None
    except (OSError, ValueError):
        raise UserError("that day's brief.json can't be read") from None
    if not isinstance(data, dict) or data.get("kind") != brief.KIND or data.get("profile") != profile:
        raise UserError("that day's brief.json isn't a brief of that profile")
    return data


AGENTS_NO_SET_VIEW = "the set view isn't available to agents yet"


def show(root: Path, cache_db: Path, profile: str, day: str | None = None, today: str | None = None,
         view: str | None = None) -> str:
    """The brief as pseudonymized JSON: as it stands now, before it is fitted to one page, or the one saved on `day`.

    Only in the printed range view. The set view's stored verdicts would tell an agent what the brief's reader may
    know but an agent may not: "missing: exact age" only in the birth month, verdicts either side of an age-band edge,
    a pregnancy or menopause period's dates. So `view=set`, and a saved brief rendered in it, are refused until the
    agents' own verdicts (worked out again from the birth year, sex and fasting marks only) are wired in."""
    scrub = for_agents(root)
    brief.check_profile(profile)
    if day is not None and view is not None:
        raise UserError("a saved brief keeps the range view it was rendered in (its `range_view`); leave out --view")
    if view == "set":  # whether or not the owner's words are in; any other view is the printed one (`brief.check_view`)
        raise UserError(AGENTS_NO_SET_VIEW)
    data = saved(root, profile, day) if day is not None else brief.current(root, cache_db, profile, today)
    if data.get("range_view", "printed") != "printed":
        raise UserError(f"that day's brief was rendered in the set view, and {AGENTS_NO_SET_VIEW}")
    return json.dumps(_clean(data, scrub), indent=2, ensure_ascii=False)


# ---- questions ---------------------------------------------------------------------------


def check(questions) -> list[str]:
    """The canonical questions, in priority order, or UserError. It names a question by its number only."""
    if not isinstance(questions, list) or not MIN_QUESTIONS <= len(questions) <= MAX_QUESTIONS:
        raise UserError(f"give {MIN_QUESTIONS} to {MAX_QUESTIONS} questions, most important first, each as --question \"...\"")
    out: list[str] = []
    for n, q in enumerate(questions, 1):
        if not isinstance(q, str):
            raise UserError(f"question {n} isn't text")
        text = " ".join(unicodedata.normalize("NFC", q).split())
        if any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co") for c in text):
            raise UserError(f"question {n} holds a control or invisible character")
        if not 2 <= len(text) <= MAX_LENGTH:
            raise UserError(f"question {n} must be 2 to {MAX_LENGTH} characters")
        if not text.endswith("?"):
            raise UserError(f"question {n} must end with a question mark")
        if text.casefold() in (o.casefold() for o in out):
            raise UserError(f"question {n} repeats an earlier one")
        out.append(text)
    return out


def draft(root: Path, cache_db: Path, profile: str, questions: list[str], today: str | None = None) -> int:
    """Check the questions and save them as the profile's draft of the day; returns how many. Nothing else changes."""
    from diagnoser.trends import open_cache

    brief.check_profile(profile)
    texts = check(questions)
    scrub = for_agents(root)
    for n, text in enumerate(texts, 1):
        if scrub(text) != text:
            raise UserError(f"question {n} holds an identifier (a name, an ID, a phone, an address or a birth date); write it without")
    conn = open_cache(cache_db)
    if conn is None:
        raise UserError("there is no cache yet; run `uv run diagnoser rebuild` first")
    try:
        brief.require_profile(conn, profile)
    finally:
        conn.close()
    day = today or date.today().isoformat()
    folder = brief.export_dir(root, profile, day)
    data = {"kind": "brief_questions", "profile": profile, "drafted": day, "by": "agent", "questions": texts}
    atomic_write_text(folder / DRAFT, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return len(texts)


def latest(root: Path, profile: str, today: str) -> dict | None:
    """The newest draft up to `today`, as {"drafted", "questions"}; None when there is none or it doesn't fit the schema."""
    base = root / "exports" / brief.check_profile(profile)
    days = sorted((d.name[:10] for d in base.glob(f"*-{brief.KIND}") if re.fullmatch(rf"{DATE}-{brief.KIND}", d.name)
                   and d.name[:10] <= today and (d / DRAFT).is_file()), reverse=True) if base.is_dir() else []
    if not days:
        return None
    try:
        data = json.loads((brief.export_dir(root, profile, days[0]) / DRAFT).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("profile") != profile:
            return None
        return {"drafted": days[0], "questions": check(data.get("questions"))}
    except (OSError, ValueError, UserError):
        return None
