"""The brief as an agent reaches it (PLAN §4.5): `brief show` reads it pseudonymized, `brief questions` drafts its questions.

**`show <profile>`** prints, as JSON, the brief as it stands now, before `brief
render` fits it to one page: the assembled sections, never the name or date of birth, which only
`render` reads and only into `brief.html` and `brief.pdf`. With a date it
prints the `brief.json` saved in that day's `exports/` folder instead. In the
set-range view its verdicts are `set_ranges.for_agents`' (`show`). Every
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

**The owner's own questions** (typed on the Briefs page) are kept apart, in
`owner-questions.json`, so a draft never replaces them. The brief holds
`MAX_QUESTIONS`: the owner's newest list first, then the newest draft while
there is room. The page lists the draft and can set it aside (kept in the
owner's file; a different draft prints again). Before, the owner's list was
saved as `questions.json` with `"by": "owner"`; such a file still counts as the
owner's, and hides the drafts of earlier days as it did then.
"""

from __future__ import annotations

import hashlib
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
OWNER = "owner-questions.json"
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


def show(root: Path, cache_db: Path, profile: str, day: str | None = None, today: str | None = None,
         view: str | None = None) -> str:
    """The brief as pseudonymized JSON: as it stands now, before it is fitted to one page, or the one saved on `day`.

    In the set view the verdicts are `set_ranges.for_agents`', never the stored ones: on a test with a pregnancy or
    menopause range those would tell an agent the period's dates. A saved set-view brief holds the owner's verdicts, so
    only the agents' version `render` saved beside them (`brief.FOR_AGENTS`) is printed; without one it is refused."""
    scrub = for_agents(root)
    brief.check_profile(profile)
    if day is not None and view is not None:
        raise UserError("a saved brief keeps the range view it was rendered in (its `range_view`); leave out --view")
    if day is None:
        data = brief.current(root, cache_db, profile, today, view=brief.check_view(view), agents=True)
    else:
        data = saved(root, profile, day)
        if brief.FOR_AGENTS in data or data.get("range_view", "printed") != "printed":
            data = data.get(brief.FOR_AGENTS)
            if not isinstance(data, dict):
                raise UserError("that day's brief was rendered in the set view without a version for agents; the owner can render it again")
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
    was = _read(folder / DRAFT, profile)
    if was and was.get("by") == "owner" and not (folder / OWNER).is_file():
        _write(folder / OWNER, was)  # the owner's list from before it had its own file
    _write(folder / DRAFT, {"kind": "brief_questions", "profile": profile, "drafted": day, "by": "agent", "questions": texts})
    return len(texts)


def not_printed(root: Path, profile: str, questions: list[str], today: str | None = None) -> int:
    """How many of the questions just drafted the brief won't print: the owner's come first, or set the draft aside."""
    printed = latest(root, profile, today or date.today().isoformat())
    # a printed draft question may carry its day after it (`latest`)
    shown = [q.casefold() for q in printed["questions"]] if printed else []
    return sum(1 for q in check(questions) if not any(s == q.casefold() or s.startswith(q.casefold() + " (") for s in shown))


def check_owner_questions(questions) -> list[str]:
    """0 to MAX_QUESTIONS owner-typed lines for the doctor, no forced question mark."""
    if not isinstance(questions, list) or len(questions) > MAX_QUESTIONS:
        raise UserError(f"write up to {MAX_QUESTIONS} questions or notes, one per line")
    out: list[str] = []
    for n, q in enumerate(questions, 1):
        if not isinstance(q, str):
            raise UserError(f"line {n} isn't text")
        text = " ".join(unicodedata.normalize("NFC", q).split())
        if any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co") for c in text):
            raise UserError(f"line {n} holds a control or invisible character")
        if not 2 <= len(text) <= MAX_LENGTH:
            raise UserError(f"line {n} must be 2 to {MAX_LENGTH} characters")
        if text.casefold() in (o.casefold() for o in out):
            raise UserError(f"line {n} repeats an earlier one")
        out.append(text)
    return out


def save_owner_questions(root: Path, profile: str, lines: list[str], today: str | None = None) -> list[str]:
    """Check and save the owner's own questions for the doctor (an empty list takes them out; a draft stays)."""
    brief.check_profile(profile)
    cleaned = [line for raw in lines if (line := " ".join(unicodedata.normalize("NFC", str(raw)).split()))]
    texts = check_owner_questions(cleaned)
    day = today or date.today().isoformat()
    _save_owner(root, profile, day, texts, _owner(root, profile, day).get("set_aside"))
    return texts


def set_draft_aside(root: Path, profile: str, draft_id: str, today: str | None = None) -> None:
    """Keep the draft the page showed (`draft_id`) off the brief; the owner's own questions stay as they are."""
    brief.check_profile(profile)
    day = today or date.today().isoformat()
    shown = _draft(root, profile, day)
    if shown is None or shown["id"] != draft_id:
        raise UserError("a newer draft has arrived; read it below, then set it aside if you want to")
    _save_owner(root, profile, day, _owner(root, profile, day)["questions"], draft_id)


def _save_owner(root: Path, profile: str, day: str, texts: list[str], set_aside: str | None) -> None:
    data = {"kind": "brief_questions", "profile": profile, "drafted": day, "by": "owner", "questions": texts}
    if set_aside:
        data["set_aside"] = set_aside
    _write(brief.export_dir(root, profile, day) / OWNER, data)


def _write(path: Path, data: dict) -> None:
    atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def _read(path: Path, profile: str) -> dict | None:
    """A questions file of this profile; None when it is missing, broken or another's."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("profile") == profile else None


def _days(root: Path, profile: str, name: str, today: str) -> list[str]:
    """The days up to `today` with a file of this name, newest first."""
    base = root / "exports" / brief.check_profile(profile)
    return sorted((d.name[:10] for d in base.glob(f"*-{brief.KIND}") if re.fullmatch(rf"{DATE}-{brief.KIND}", d.name)
                   and d.name[:10] <= today and (d / name).is_file()), reverse=True) if base.is_dir() else []


def _owner(root: Path, profile: str, today: str) -> dict:
    """The owner's newest list, as {"questions", "set_aside"}: empty without one, or when its file is broken."""
    own = _days(root, profile, OWNER, today)
    data = _read(brief.export_dir(root, profile, own[0]) / OWNER, profile) if own else None
    for day in _days(root, profile, DRAFT, today):  # a newer list from before it had its own file
        if own and day <= own[0]:
            break
        legacy = _read(brief.export_dir(root, profile, day) / DRAFT, profile)
        if legacy and legacy.get("by") == "owner":
            data = legacy
            break
    try:
        return {"questions": check_owner_questions((data or {}).get("questions", [])), "set_aside": (data or {}).get("set_aside")}
    except UserError:
        return {"questions": [], "set_aside": None}


def _draft(root: Path, profile: str, today: str) -> dict | None:
    """The newest draft, as {"drafted", "questions", "id"}; None without one, when it is broken, or when the newest
    `questions.json` is an owner's list from before (which hid the drafts before it)."""
    days = _days(root, profile, DRAFT, today)
    data = _read(brief.export_dir(root, profile, days[0]) / DRAFT, profile) if days else None
    if data is None or data.get("by") == "owner":
        return None
    try:
        texts = check(data.get("questions"))
    except UserError:
        return None
    ident = hashlib.sha256(json.dumps([days[0], texts]).encode("utf-8")).hexdigest()[:16]
    return {"drafted": days[0], "questions": texts, "id": ident}


def for_page(root: Path, profile: str, today: str) -> dict:
    """What the Briefs page shows: the owner's list (`own`), and the draft unless set aside (`draft`, or None): its
    day, its id, and each question the owner doesn't already have, with whether there is room to print it."""
    own = _owner(root, profile, today)
    made = _draft(root, profile, today)
    if made is None or made["id"] == own["set_aside"]:
        return {"own": own["questions"], "draft": None}
    mine = {q.casefold() for q in own["questions"]}
    room = MAX_QUESTIONS - len(own["questions"])
    rows = [{"text": q, "prints": n < room} for n, q in enumerate(q for q in made["questions"] if q.casefold() not in mine)]
    return {"own": own["questions"], "draft": {"drafted": made["drafted"], "id": made["id"], "rows": rows} if rows else None}


def latest(root: Path, profile: str, today: str) -> dict | None:
    """What the brief prints up to `today`, as {"drafted", "questions"}: the owner's list, then the draft's while there
    is room; None when there is neither. `drafted`, the day after the brief's heading, is the draft's when every question
    is from it, None for the owner's alone, and None for a mix, where each drafted question carries its day."""
    made = for_page(root, profile, today)
    own, draft_ = made["own"], made["draft"]
    theirs = [r["text"] for r in draft_["rows"] if r["prints"]] if draft_ else []
    if theirs and own:
        theirs = [f"{q} (drafted {draft_['drafted']})" for q in theirs]
    if not own and not theirs:
        return None
    return {"drafted": draft_["drafted"] if theirs and not own else None, "questions": own + theirs}
