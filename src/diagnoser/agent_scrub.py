"""The scrubber for what an agent reads: `query`, `doc`, `label`, `context`, `literature` (the query it would send), `record-differential`, `clarify`, `brief show` and `brief questions`.

It knows the identities file (`scrub.Scrubber`) and, besides it, each profile's
names, birth date and Genome sample folder (a first name) from
`private/profiles.toml`: text the owner typed into an issue, a check-in or a
medication can hold any of them, a Genome report's note the folder name, and
the identities file has no birth date. A name in neither file (a relative, a clinician) isn't caught.
"""

from __future__ import annotations

import re
import tomllib
import unicodedata
from datetime import date, datetime
from pathlib import Path

from diagnoser.errors import UserError
from diagnoser.scrub import DETECTORS, MIN_PART, Scrubber, _exact, _number_key, edges, load_identities, term_pattern, views

NAMES = ("brief_name", "display_name")


def birth_date(entry: dict) -> str | None:
    """A profile's `birth_date` as YYYY-MM-DD, from a TOML date or a string; None when it is missing or malformed."""
    born = entry.get("birth_date")
    if isinstance(born, datetime):
        return None
    if isinstance(born, date):
        return born.isoformat()
    if isinstance(born, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", born.strip()):
        try:
            return date.fromisoformat(born.strip()).isoformat()
        except ValueError:
            return None
    return None


_GAP = r"[\s,./\\_\u2010-\u2015\u2212-]"  # what may stand between the parts of a name or a date, any kind of space or dash
_MONTHS = ("Jan(?:uary)?", "Feb(?:ruary)?", "Mar(?:ch)?", "Apr(?:il)?", "May", "June?", "July?", "Aug(?:ust)?",
           "Sep(?:t(?:ember)?)?", "Oct(?:ober)?", "Nov(?:ember)?", "Dec(?:ember)?")


_DOSE_UNIT_AFTER = r"(?!\s*(?:(?:m?cg|[µu]g|kg|mg|m?l|iu|m?eq|mmol|units?|tab(?:let)?s?|cap(?:sule)?s?)\b|%))"


def _birth_patterns(iso: str) -> list[str]:
    """The birth date in any order of day, month and year, with the month as a number or a name, a two-digit year,
    an ordinal day and any separators: 4/17/1979, 17.04.79, 17-APR-1979, April 17th, 1979, 1979-04-17T00:00, 19790417."""
    d = date.fromisoformat(iso)
    full, two = str(d.year), f"{d.year % 100:02d}"
    year = rf"(?:{full}|['\u2019]{two}|(?<!\d){two}{_DOSE_UNIT_AFTER})"
    num, day, nth = f"0?{d.month}", f"0?{d.day}", rf"0?{d.day}(?:st|nd|rd|th)?"
    name, of = _MONTHS[d.month - 1], rf"{_GAP}*(?:(?:of|the)\s+)?"
    out = []
    m, dd = f"{d.month:02d}", f"{d.day:02d}"
    for order in ((num, day, "y"), (day, num, "y"), ("y", num, day)):
        a, b, c = (full if p == "y" else p for p in order)
        out.append(rf"(?<!\d){a}{_GAP}+{b}{_GAP}+{c}(?!\d)")
        # With two digits for the year the separators must agree, or a reference range like 3.5-80 would match.
        a, b, c = (two if p == "y" else p for p in order)
        tail = _DOSE_UNIT_AFTER if order[2] == "y" else ""
        for sep in ("/", r"\.", r"[-\u2010-\u2015\u2212]"):
            out.append(rf"(?<![\d.]){a}\s*{sep}\s*{b}\s*{sep}\s*{c}(?![\d.]\d|\d){tail}")
        sa, sb, sc = (two if p == "y" else (m if p == num else dd) for p in order)
        out.append(rf"(?<![\d.]){sa} +{sb} +{sc}(?![\d.]\d|\d){tail}")
    out += [rf"(?<!\w){name}{of}{nth}{of}{year}(?!\d)", rf"(?<!\d){nth}{of}{name}{of}{year}(?!\d)", rf"(?<!\d){year}{of}{name}{of}{nth}(?!\d)"]
    return out + [rf"(?<!\d)(?:{full}{m}{dd}|{m}{dd}{full}|{dd}{m}{full})(?!\d)"]


def _term_patterns(term: str) -> list[str]:
    """A listed text of several words with any gaps between them, and its last word first ("Li, Jo" for "Jo Li").
    Straight and curly apostrophes count as one."""
    raw_words = [w for w in re.split(rf"{_GAP}+", unicodedata.normalize("NFC", term)) if w]
    words = [re.sub(r"['\u2019]", lambda _: r"['\u2019]", re.escape(w)) for w in raw_words]
    if not 1 <= len(words) <= 6 or len(words) == 1 and not re.search(r"['\u2019]", term):
        return []
    last = len(words) - 1
    orders = [range(len(words)), [last, *range(last)]]
    if len(words) >= 3 and any(len(w) == 1 for w in raw_words[1:-1]):
        orders += [[0, last], [last, 0]]
    out = []
    for order in orders:  # a whole name needs only a non-letter beside it, so a digit or `_` doesn't hide it (`scrub.edges`)
        left, right = edges(raw_words[order[0]], raw_words[order[-1]], term)
        out.append(left + f"{_GAP}+".join(words[i] for i in order) + right)
    return out


class AgentScrubber(Scrubber):
    """The shared scrubber, which also masks the birth dates, and the names however they are spaced or ordered."""

    def __init__(self, strings: list[str], born: list[str]):
        digits = [b.replace("-", "") for b in born]
        super().__init__([*strings, *digits])
        self._numbers = Scrubber(strings)._numbers | {_number_key(int(d)) for d in digits}  # a birth date's first digits are a common number
        # One alternation, emails and then the listed texts first and whole: a name or date inside a listed email or ID must not cut it short.
        # Then the names, in any order, before their parts; a part alone would leave the short half of "Jo  Testperson".
        whole = [t for t in self.terms if re.search(r"[@\d]", t)]
        email = DETECTORS["email"].pattern
        first = [email, *map(term_pattern, whole)]
        names = [p for t in self.terms for p in _term_patterns(t)] + [p for b in born for p in _birth_patterns(b)]
        more = ([*map(_exact, whole), email, *names], [*first, DETECTORS["phone"].pattern, *names])
        self._ways += [[re.compile("|".join(p), re.IGNORECASE), *way] for p, way in zip(more, self._ways, strict=True)]
        self._listed = re.compile("|".join([*first, *names]), re.IGNORECASE)  # for `survivors`: a run of results has the phone shape too

    def survivors(self, text: str, free_text: bool = False) -> list[str]:
        kinds = super().survivors(text, free_text)
        return kinds or (["known"] if any(map(self._listed.search, views(unicodedata.normalize("NFC", text)))) else [])


def for_agents(root: Path) -> AgentScrubber:
    """The identities file's scrubber, plus every profile's names, birth date and Genome sample from `private/profiles.toml`.

    Refuses when that file can't be read or isn't whole: an empty or cut-off one would mask nothing and look fine.
    So each profile of the identities file needs its table here. A file cut off inside its last table can't be told
    from one without a `birth_date`, and passes."""
    identities = root / "private" / "identities.json"
    terms, born = list(Scrubber.from_identities(identities).terms), []
    try:
        profiles = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8")).get("profiles")
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        # Without the file (Drive may not have synced it) its names and birth dates can't be masked, so nothing is printed.
        raise UserError("private/profiles.toml can't be read, so nothing can be pseudonymized") from None
    if (not isinstance(profiles, dict) or not profiles or not set(load_identities(identities)["profiles"]) <= set(profiles)
            or not all(isinstance(entry, dict) and all(isinstance(entry.get(key, ""), str) for key in NAMES) for entry in profiles.values())):
        raise UserError("private/profiles.toml needs a [profiles.<token>] table, with its names as text, for each profile in "
                        "private/identities.json; without them nothing can be pseudonymized")
    for entry in profiles.values():
        for name in (entry[key] for key in NAMES if key in entry):
            terms += [name, *(p for p in re.split(r"[\s,.-]+", name) if len(p) >= MIN_PART)]
        if isinstance(entry.get("genome_sample"), str):  # the Genome sample folder is named after a first name
            terms.append(entry["genome_sample"])
        if day := birth_date(entry):
            born.append(day)
        elif entry.get("birth_date") not in (None, ""):
            raise UserError("a birth_date in private/profiles.toml isn't a date (YYYY-MM-DD), so it can't be masked; correct it and try again")
    return AgentScrubber(terms, born)
