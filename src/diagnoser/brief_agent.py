"""The brief as an agent reaches it (PLAN §4.5): `brief show` reads it pseudonymized, `brief questions` drafts its questions.

**`show <profile>`** prints, as JSON, the brief as it stands now, before `brief
render` fits it to one page: the assembled sections, never the name or date of birth, which only
`render` reads and only into `brief.html` and `brief.pdf`. With a date it
prints the `brief.json` saved in that day's `exports/` folder instead. Every
text passes a scrubber that knows the identities file and, besides it, each
profile's names and birth date from `private/profiles.toml` (`scrubber`), so a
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
import tomllib
import unicodedata
from datetime import date
from pathlib import Path

from diagnoser import brief
from diagnoser.errors import UserError
from diagnoser.layout import DATE, PROFILE
from diagnoser.paths import atomic_write_text
from diagnoser.scrub import DETECTORS, MASK, MIN_PART, Scrubber, term_pattern

DRAFT = "questions.json"
MIN_QUESTIONS, MAX_QUESTIONS = 3, 5
MAX_LENGTH = 200  # characters in one question


# ---- the scrubber ----------------------------------------------------------------------


_GAP = r"[\s,./\\_\u2010-\u2015\u2212-]"  # what may stand between the parts of a name or a date, any kind of space or dash
_MONTHS = ("Jan(?:uary)?", "Feb(?:ruary)?", "Mar(?:ch)?", "Apr(?:il)?", "May", "June?", "July?", "Aug(?:ust)?",
           "Sep(?:t(?:ember)?)?", "Oct(?:ober)?", "Nov(?:ember)?", "Dec(?:ember)?")


def _birth_patterns(iso: str) -> list[str]:
    """The birth date in any order of day, month and year, with the month as a number or a name, a two-digit year,
    an ordinal day and any separators: 4/17/1979, 17.04.79, 17-APR-1979, April 17th, 1979, 1979-04-17T00:00, 19790417."""
    d = date.fromisoformat(iso)
    full, year = str(d.year), rf"(?:{d.year}|['\u2019]?{d.year % 100:02d})"
    num, day, nth = f"0?{d.month}", f"0?{d.day}", rf"0?{d.day}(?:st|nd|rd|th)?"
    name, of = _MONTHS[d.month - 1], rf"{_GAP}*(?:(?:of|the)\s+)?"
    out = []
    for order in ((num, day, "y"), (day, num, "y"), ("y", num, day)):
        a, b, c = (full if p == "y" else p for p in order)
        out.append(rf"(?<!\d){a}{_GAP}+{b}{_GAP}+{c}(?!\d)")
        # With two digits for the year the separators must agree, or a reference range like 3.5-80 would match.
        a, b, c = (f"{d.year % 100:02d}" if p == "y" else p for p in order)
        out += [rf"(?<![\d.]){a}\s*{sep}\s*{b}\s*{sep}\s*{c}(?![\d.]\d|\d)" for sep in ("/", r"\.", r"[-\u2010-\u2015\u2212]")]
    out += [rf"(?<!\w){name}{of}{nth}{of}{year}(?!\d)", rf"(?<!\d){nth}{of}{name}{of}{year}(?!\d)", rf"(?<!\d){year}{of}{name}{of}{nth}(?!\d)"]
    m, dd = f"{d.month:02d}", f"{d.day:02d}"
    return out + [rf"(?<!\d)(?:{full}{m}{dd}|{m}{dd}{full}|{dd}{m}{full})(?!\d)"]


def _term_patterns(term: str) -> list[str]:
    """A listed text of several words with any gaps between them, and its last word first ("Li, Jo" for "Jo Li").
    Straight and curly apostrophes count as one."""
    words = [re.sub(r"['\u2019]", lambda _: r"['\u2019]", re.escape(w))
             for w in re.split(rf"{_GAP}+", unicodedata.normalize("NFC", term)) if w]
    if not 1 <= len(words) <= 6 or len(words) == 1 and not re.search(r"['\u2019]", term):
        return []
    return [rf"(?<!\w){f'{_GAP}+'.join(order)}(?!\w)" for order in (words, [words[-1], *words[:-1]])]


class BriefScrubber(Scrubber):
    """The shared scrubber, which also masks the birth dates, and the names however they are spaced or ordered."""

    def __init__(self, strings: list[str], born: list[str]):
        super().__init__([*strings, *(b.replace("-", "") for b in born)])
        # One alternation, emails and then the listed texts first and whole: a name or date inside a listed email or ID must not cut it short.
        # Then the names, in any order, before their parts; a part alone would leave the short half of "Jo  Testperson".
        whole = [t for t in self.terms if re.search(r"[@\d]", t)]
        patterns = [DETECTORS["email"].pattern, *map(term_pattern, whole), DETECTORS["phone"].pattern]
        patterns += [p for t in self.terms for p in _term_patterns(t)] + [p for b in born for p in _birth_patterns(b)]
        self._more = re.compile("|".join(patterns), re.IGNORECASE)

    def __call__(self, text):
        if isinstance(text, str):
            text = self._more.sub(MASK, unicodedata.normalize("NFC", text))
        return super().__call__(text)


def scrubber(root: Path) -> BriefScrubber:
    """The identities file's scrubber, plus every profile's names and birth date from `private/profiles.toml`."""
    terms, born = list(Scrubber.from_identities(root / "private" / "identities.json").terms), []
    try:
        profiles = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8")).get("profiles", {})
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        # Without the file (Drive may not have synced it) its names and birth dates can't be masked, so nothing is printed.
        raise UserError("private/profiles.toml can't be read, so the brief can't be pseudonymized") from None
    for token, entry in profiles.items() if isinstance(profiles, dict) else ():
        if not isinstance(entry, dict):
            continue
        names = [n for key in ("brief_name", "display_name") if isinstance(n := entry.get(key), str)]
        for name in names:
            terms += [name, *(p for p in re.split(r"[\s,.-]+", name) if len(p) >= MIN_PART)]
        if re.fullmatch(PROFILE, token) and (day := brief.identity(root, token).get("birth_date")):
            born.append(day)
    return BriefScrubber(terms, born)


def _clean(value, scrub: Scrubber):
    """The value with every text in it scrubbed, but not the keys, which are the assembler's own words; a whole
    number that is a known identifier's leading digits is masked, as `query` does."""
    if isinstance(value, dict):
        return {k: _clean(v, scrub) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v, scrub) for v in value]
    if isinstance(value, int) and not isinstance(value, bool) and scrub.masks_number(value):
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


def show(root: Path, cache_db: Path, profile: str, day: str | None = None, today: str | None = None) -> str:
    """The brief as pseudonymized JSON: as it stands now, before it is fitted to one page, or the one saved on `day`."""
    scrub = scrubber(root)
    brief.check_profile(profile)
    data = saved(root, profile, day) if day is not None else brief.current(root, cache_db, profile, today)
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
    scrub = scrubber(root)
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
