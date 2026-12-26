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
priority order, as `exports/<profile>/<yyyy-mm-dd>-brief/draft-questions.json`.
They are drafts: a brief made that day prints the newest ones, with the day they
were drafted, and the owner reads the brief before anyone else does. A second
draft on one day replaces the first. The check (`check`) is the schema: a short
list of one-line questions, each ending in a question mark, with nothing in
them the scrubber would replace. Its errors never quote a question.

**The owner's own questions** (typed on the Briefs page) are kept apart, in
`owner-questions.json` in such a folder, so a draft never replaces them. The
brief holds `MAX_QUESTIONS`: the owner's newest list first, then the newest
draft while there is room. The page lists the draft and can set it aside (kept
in the owner's file; a different draft prints again). When the owner's list
can't be read, nothing is saved over it, the page says so, and the brief says
its questions are missing.

**Questions from an earlier day never print by themselves** (owner, 25 Dec 2026).
The owner's from a day before today, and a draft's, wait: the page and the
preview ask "Still want to ask these?" and the owner keeps or removes each
(`answer_earlier`). The kept ones print today and are asked about again on a
later day. A list saved meanwhile carries the unanswered ones along (`earlier`,
each with its day), and `draft_kept` holds which of a draft's were kept, when, and the day each was drafted. A newer
draft doesn't take the kept ones off: they print first, then the new draft's while there is room.

**`questions.json`** is what both were saved as before: a draft, or the owner's
list (`"by": "owner"`). It is read and never written, so nothing in it can be
lost. Another computer still on that version may write one on a day that
already has a newer file, so each newer file notes which `questions.json` was
there when it was saved; a different one counts as newer.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import date
from pathlib import Path

from diagnoser import brief, ideas
from diagnoser.agent_scrub import for_agents
from diagnoser.errors import UserError
from diagnoser.layout import DATE
from diagnoser.paths import atomic_write_text
from diagnoser.scrub import MASK, Scrubber

DRAFT = "draft-questions.json"
OWNER = "owner-questions.json"
OLD = "questions.json"  # read, never written
MIN_QUESTIONS, MAX_QUESTIONS = 3, 5
MAX_LENGTH = 200  # characters in one question
NOT_READ = "The saved questions couldn't be read when this brief was made, so none are listed here."


class Unreadable(UserError):
    """A file that holds, or may hold, the owner's questions can't be read."""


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
    listed = (data.get("sections") or {}).get("allergies")
    if isinstance(listed, dict) and listed.get("instead") == brief.MAY_BE_ONE:  # it can come from a paper in Review, which no agent reads
        listed["instead"] = brief.NOT_RECORDED
    if day is not None and isinstance(listed, dict) and "unchecked" not in listed:
        _saved_before_the_check(root, profile, listed)
    return json.dumps(_clean(data, scrub), indent=2, ensure_ascii=False)


def _saved_before_the_check(root: Path, profile: str, listed: dict) -> None:
    """Mark the allergies of a brief that was saved before an older import's were compared with its file, when one of them
    differed or the file is gone: none is confirmed, no severity is told, and one may be missing."""
    from diagnoser import older_imports

    if any(i.items or i.gone for i in older_imports.load(root, profile)):
        listed["rows"] = [r | {"severity": None, "certainty": ideas.SUSPECTED} for r in listed.get("rows") or []]
        listed["unchecked"] = True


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
    _save(root, profile, day, DRAFT, {"kind": "brief_questions", "profile": profile, "drafted": day, "by": "agent", "questions": texts})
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
    _save_owner(root, profile, day, _owner(root, profile, day), texts)
    return texts


def answer_earlier(root: Path, profile: str, answers: dict[str, str], today: str | None = None) -> int:
    """Keep or remove each question from an earlier day (`for_page`'s `waiting`): `answers` maps every one's key to
    "keep" or "remove". Returns how many were kept."""
    brief.check_profile(profile)
    day = today or date.today().isoformat()
    page = for_page(root, profile, day)
    if page["unread"]:
        raise Unreadable(page["unread"])
    waiting = page["waiting"]
    if not waiting or not set(answers) <= {w["key"] for w in waiting}:
        raise UserError("these questions changed since the page was loaded; look at them again below")
    if any(answers.get(w["key"]) not in ("keep", "remove") for w in waiting):
        raise UserError("choose Keep or Remove for each question")
    kept = [w for w in waiting if answers[w["key"]] == "keep"]
    if (over := len(page["own"]) + len(kept) - MAX_QUESTIONS) > 0:
        raise UserError(f"the brief holds {MAX_QUESTIONS} questions, counting the ones you wrote today; remove {over} more")
    own = _owner(root, profile, day)
    changes: dict = {"earlier": []}
    if any(w["ai"] for w in waiting):
        made, before = _draft(root, profile, day), own["draft_kept"] or {}
        theirs = {w["text"]: w["day"] for w in kept if w["ai"]}
        asked = made is not None and any(w["ai"] and w["text"] in made["questions"] and w["day"] == made["drafted"] for w in waiting)
        ident = str(before.get("id") or "")
        if asked and any(q in theirs for q in made["questions"]):
            ident = made["id"]
        elif asked:  # none of the newest draft's was kept
            changes["set_aside"] = made["id"]
            ident = "" if ident == made["id"] else ident
        still = {q: _drafted(before, q) for q in before["questions"]} if before.get("day") == day else {}  # kept earlier today
        theirs = still | theirs
        changes["draft_kept"] = {"id": ident, "day": day, "questions": list(theirs), "drafted": theirs} if theirs else None
    _save_owner(root, profile, day, own, [*own["questions"], *(w["text"] for w in kept if not w["ai"])], **changes)
    return len(kept)


def set_draft_aside(root: Path, profile: str, draft_id: str, today: str | None = None) -> None:
    """Keep the draft the page showed (`draft_id`) off the brief; the owner's own questions stay as they are."""
    brief.check_profile(profile)
    day = today or date.today().isoformat()
    shown, listed = _draft(root, profile, day), for_page(root, profile, day)["draft"]
    if draft_id not in {d["id"] for d in (shown, listed) if d}:
        raise UserError("a newer draft has arrived; read it below, then set it aside if you want to")
    if shown is not None:
        draft_id = shown["id"]  # what is listed with it, kept from an earlier draft, goes too
    own = _owner(root, profile, day)
    path = brief.export_dir(root, profile, day) / OWNER
    saved = _parse(_bytes(root, path), profile)
    if saved is None:
        _save_owner(root, profile, day, own, own["questions"], set_aside=draft_id, draft_kept=None)
    else:  # the rest of the file stays as it is: a list saved later in `questions.json` still counts, beside this one
        _write(path, {k: v for k, v in saved.items() if k != "draft_kept"} | {"set_aside": draft_id})


def _save_owner(root: Path, profile: str, day: str, own: dict, texts: list[str], **changes) -> None:
    """Save the owner's list of the day, with what `own` (`_owner`) keeps beside it unless `changes` says otherwise."""
    data = {"kind": "brief_questions", "profile": profile, "drafted": day, "by": "owner", "questions": texts}
    beside = {k: own[k] for k in ("set_aside", "earlier", "draft_kept")} | changes
    have = {t.casefold() for t in texts}
    beside["earlier"] = [e for e in beside["earlier"] if e["text"].casefold() not in have]
    data |= {k: v for k, v in beside.items() if v}
    _save(root, profile, day, OWNER, data)


def _save(root: Path, profile: str, day: str, name: str, data: dict) -> None:
    """Write a questions file, noting which `questions.json` was there: a different one later is newer."""
    folder = brief.export_dir(root, profile, day)
    there = _bytes(root, folder / OLD)
    if there is not None:
        data = data | {"old": _mark(there)}
    _write(folder / name, data)


def _write(path: Path, data: dict) -> None:
    atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def _unreadable(root: Path, path: Path) -> Unreadable:
    return Unreadable(f"the file {path.relative_to(root).as_posix()} can't be read")


def _bytes(root: Path, path: Path) -> bytes | None:
    """The file's content; None when there is no such file; Unreadable when it is there and can't be read."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise _unreadable(root, path) from None


def _parse(raw: bytes | None, profile: str) -> dict | None:
    """A questions file of this profile; None when there is none, or it is broken or another's."""
    try:
        data = json.loads((raw or b"").decode("utf-8"))
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("profile") == profile else None


def _mark(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:16]


def _newer(old_day: str, raw: bytes, day: str | None, saved: dict | None) -> bool:
    """Whether the `questions.json` of `old_day` came after the newer file of `day`, whose content is `saved`."""
    return day is None or old_day > day or (old_day == day and saved is not None and saved.get("old") != _mark(raw))


def _days(root: Path, profile: str, name: str, today: str) -> list[str]:
    """The days up to `today` with a file of this name, newest first."""
    base = root / "exports" / brief.check_profile(profile)
    return sorted((d.name[:10] for d in base.glob(f"*-{brief.KIND}") if re.fullmatch(rf"{DATE}-{brief.KIND}", d.name)
                   and d.name[:10] <= today and (d / name).is_file()), reverse=True) if base.is_dir() else []


def _list(root: Path, path: Path, data: dict | None, day: str, today: str, beside: dict | None = None) -> dict:
    """The list saved on `day` as `_owner` gives it; `beside` is the file with what is kept beside it (`data` itself)."""
    beside = (data or {}) if beside is None else beside
    try:
        texts = check_owner_questions((data or {}).get("questions"))
        earlier = beside.get("earlier") or []
        if not isinstance(earlier, list) or not all(
                isinstance(e, dict) and isinstance(e.get("text"), str) and re.fullmatch(DATE, str(e.get("day"))) for e in earlier):
            raise UserError("earlier")
    except UserError:
        raise _unreadable(root, path) from None
    if day != today:
        have = {t.casefold() for t in texts}
        earlier, texts = [*(e for e in earlier if e["text"].casefold() not in have), *({"text": t, "day": day} for t in texts)], []
    kept = beside.get("draft_kept")
    return {"questions": texts, "earlier": earlier, "set_aside": beside.get("set_aside"),
            "draft_kept": kept if isinstance(kept, dict) and isinstance(kept.get("questions"), list) else None}


def _drafted(kept: dict, question: str) -> str:
    """The day a kept question was drafted; the day it was kept, in a file from before that was saved."""
    days = kept.get("drafted")
    day = days.get(question) if isinstance(days, dict) else None
    return day if isinstance(day, str) and re.fullmatch(DATE, day) else str(kept.get("day") or "")


def _owner(root: Path, profile: str, today: str) -> dict:
    """What the owner's newest file leaves, as {"questions", "earlier", "set_aside", "draft_kept"}: `questions` are those
    saved today, `earlier` the unanswered ones from before ({"text", "day"}). Empty without a file. Unreadable when the
    newest one, or a file that may be a newer one, can't be read."""
    day = next(iter(_days(root, profile, OWNER, today)), None)
    mine = brief.export_dir(root, profile, day) / OWNER if day else None
    saved = _parse(_bytes(root, mine), profile) if mine else None
    for old_day in _days(root, profile, OLD, today):
        if day and old_day < day:
            break
        path = brief.export_dir(root, profile, old_day) / OLD
        raw = _bytes(root, path)
        if raw is None:
            continue
        old = _parse(raw, profile)
        if old is None or old.get("by") == "owner":  # a broken one may be the owner's
            if not _newer(old_day, raw, day, saved):
                break
            return _list(root, path, old, old_day, today, saved or {})
    return _list(root, mine, saved, day, today) if mine else {"questions": [], "earlier": [], "set_aside": None, "draft_kept": None}


def _draft(root: Path, profile: str, today: str) -> dict | None:
    """The newest draft, as {"drafted", "questions", "id"}; None without one, or when it is broken. An owner's list in
    `questions.json` hides the older drafts in that name, as it did then; it hides none of the newer files."""

    def content(day: str, name: str) -> bytes | None:
        try:
            return (brief.export_dir(root, profile, day) / name).read_bytes()
        except OSError:
            return None

    day = next(iter(_days(root, profile, DRAFT, today)), None)
    data = _parse(content(day, DRAFT), profile) if day else None
    old_day = next(iter(_days(root, profile, OLD, today)), None)
    if old_day:
        raw = content(old_day, OLD)
        old = _parse(raw, profile)
        theirs = bool(old) and old.get("by") == "owner"
        if not theirs and (day is None or old_day > day or (raw is not None and _newer(old_day, raw, day, data))):
            day, data = old_day, old
    if data is None:
        return None
    try:
        texts = check(data.get("questions"))
    except UserError:
        return None
    ident = hashlib.sha256(json.dumps([day, texts]).encode("utf-8")).hexdigest()[:16]
    return {"drafted": day, "questions": texts, "id": ident}


def for_page(root: Path, profile: str, today: str) -> dict:
    """What the Briefs page shows: the owner's list of today (`own`); the questions kept today of earlier drafts, then the
    draft of today, unless set aside (`draft`, or None): its day, its id, and each question the owner doesn't already
    have, with its own day and whether there is room to print it; and the questions from an earlier day the owner hasn't answered for
    today (`waiting`): each one's key, text, day, and whether an AI tool drafted it. `unread` says why when the owner's
    list can't be read; nothing is then listed, as neither their room nor what they set aside is known."""
    try:
        own = _owner(root, profile, today)
    except Unreadable as exc:
        return {"own": [], "draft": None, "waiting": [], "unread": str(exc)}
    waiting = [e | {"ai": False} for e in own["earlier"]]
    mine = {q.casefold() for q in (*own["questions"], *(e["text"] for e in own["earlier"]))}
    made, kept = _draft(root, profile, today), own["draft_kept"]
    if made is not None and made["id"] == own["set_aside"]:
        made = None
    if kept is not None and own["set_aside"] and kept.get("id") == own["set_aside"]:
        kept = None
    same = made is not None and kept is not None and kept.get("id") == made["id"]
    rows: list[dict] = []
    for q in (str(q) for q in (kept["questions"] if kept else ())):
        row = {"text": q, "day": made["drafted"] if same and q in made["questions"] else _drafted(kept, q)}
        if q.casefold() in mine:
            continue
        if kept.get("day") == today:
            rows.append(row)
        else:
            waiting.append(row | {"ai": True})
    if made is not None and not same:
        have = mine | {r["text"].casefold() for r in (*rows, *waiting)}
        new = [{"text": q, "day": made["drafted"]} for q in made["questions"] if q.casefold() not in have]
        if made["drafted"] == today:
            rows += new
        else:
            waiting += [r | {"ai": True} for r in new]
    room = MAX_QUESTIONS - len(own["questions"])
    draft_ = {"drafted": made["drafted"] if made else rows[0]["day"], "id": made["id"] if made else str(kept.get("id") or ""),
              "rows": [r | {"prints": n < room} for n, r in enumerate(rows)]} if rows else None
    for w in waiting:
        w["key"] = hashlib.sha256(json.dumps([w["day"], w["ai"], w["text"]]).encode("utf-8")).hexdigest()[:16]
    return {"own": own["questions"], "draft": draft_, "waiting": waiting, "unread": None}


def latest(root: Path, profile: str, today: str) -> dict | None:
    """What a brief of `today` prints, as {"drafted", "questions"}: the owner's list, then the draft's while there is
    room; None when there is neither. `drafted`, the day after the brief's heading, is the draft's when every question is
    from it, None for the owner's alone, and None for a mix, where each drafted question carries its day. `waiting`, only
    when there are any, is how many from an earlier day are left out until the owner keeps or removes them."""
    made = for_page(root, profile, today)
    if made["unread"]:  # the brief says so, rather than printing fewer questions without a word
        return {"drafted": None, "questions": [NOT_READ]}
    own, draft_ = made["own"], made["draft"]
    printed = [r for r in draft_["rows"] if r["prints"]] if draft_ else []
    alone = not own and len({r["day"] for r in printed}) == 1
    theirs = [r["text"] if alone else f"{r['text']} (drafted {r['day']})" for r in printed]
    waiting = {"waiting": len(made["waiting"])} if made["waiting"] else {}
    if not own and not theirs and not waiting:
        return None
    return {"drafted": printed[0]["day"] if alone else None, "questions": own + theirs} | waiting
