"""Scrubbing free text against `private/identities.json` (PLAN §4.2).

Identifiers are left out where a field can be dropped; free text that is kept
(a condition label, a reaction, a note) passes through `Scrubber`, which
replaces every listed name, identifier, phone, address and email, and each
part of a listed name, with `[redacted]`. Matching ignores case and Unicode
normalization form. Regex detectors then catch what the list misses: SSN,
phone and email shapes, labelled IDs (MRN, Acct, Member ID, Policy), street
addresses and a state-plus-ZIP. Numbers in lab values are never scrubbed:
callers pass only free-text fields (PLAN §4.2).

`survivors` is the check after writing: it lists the kinds of known
identifier or SSN or email shape left in a whole document, without the text.
Text the owner types gets every detector (`free_text`).

Without a usable list nothing can be scrubbed, so `load_identities` refuses a
file that is missing, isn't JSON or has the wrong shape. An empty list, as
`init` writes it, loads; `doctor` warns about it.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from diagnoser.errors import UserError

MASK = "[redacted]"
FIELDS = ("names", "identifiers", "phones", "addresses", "emails")
MIN_PART = 3  # name parts shorter than this ("Al", "Jo") would mask ordinary words
# The shortest run the labelled-ID detector masks as an identifier ([A-Z0-9][A-Z0-9-]{3,}): a whole number with
# fewer digits is a count or a lab value, never an identifier's leading digits (`masks_number`).
MIN_ID_DIGITS = 4
# The part of a text that SQL's CAST and arithmetic read as a number: sign, whole part, fraction, exponent.
_NUMBER = re.compile(r"[+-]?([0-9]*)(?:\.([0-9]*))?(?:[eE][+-]?[0-9]+)?")

DETECTORS = {
    "ssn": re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"),
    "email": re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    "phone": re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)"),
    "labelled_id": re.compile(r"\b(?:MRN|Acct|Account|Member\s+ID|Policy)(?:\s*(?:No\.?|number|#))?\s*[:#]?\s*(?=[A-Z-]*\d)[A-Z0-9][A-Z0-9-]{3,}", re.IGNORECASE),
    "street": re.compile(
        r"\b\d{1,6}\s+(?:[A-Z][a-z]+\s+){1,3}(?:Street|St|Lane|Ln|Avenue|Ave|Road|Rd|Drive|Dr|Boulevard|Blvd|Court|Ct|Way|Place|Pl)\b\.?"
    ),
    "zip": re.compile(r"\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\b"),
}
# Shapes the after-write check looks for in a whole document; the others would trip on lab values.
SURVIVOR_SHAPES = ("ssn", "email")


def _number_key(n: int | float) -> str:
    """One spelling per number, an integer and its REAL alike, to the 15 digits a REAL keeps exactly."""
    return format(abs(float(n)), ".15g")


def _readings(term: str) -> set[str]:
    """The numbers (as `_number_key` spells them) SQL makes of a text starting with `term`: as INTEGER and as REAL."""
    m = _NUMBER.match(term)
    whole, frac = (m.group(1) or "").lstrip("0"), (m.group(2) or "").rstrip("0")
    out = set()
    if len(whole) >= MIN_ID_DIGITS:
        out |= {_number_key(float(whole)), _number_key(float(m.group()))}
    elif len((whole + frac).lstrip("0")) >= MIN_ID_DIGITS:
        out.add(_number_key(float(m.group())))
    return out


def load_identities(path: Path) -> dict:
    """`private/identities.json`, checked: {"profiles": {token: {field: [text, ...]}}}. Raises UserError, never quoting it."""
    refuse = "so nothing can be scrubbed; restore it, then run `uv run diagnoser doctor`"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))  # some editors write a BOM
    except FileNotFoundError:
        raise UserError(f"private/identities.json is missing, {refuse}") from None
    except (OSError, ValueError):  # JSON and UTF-8 errors are ValueErrors
        raise UserError(f"private/identities.json can't be read, {refuse}") from None
    people = data.get("profiles") if isinstance(data, dict) else None
    if not isinstance(people, dict) or not all(
        isinstance(person, dict) and all(
            isinstance(person.get(f, []), list) and all(isinstance(s, str) for s in person.get(f, [])) for f in FIELDS)
        for person in people.values()
    ):
        raise UserError(f"private/identities.json doesn't have the expected shape, {refuse}")
    return data


def refuse_proposed(root: Path, fields: dict[str, list[str | None]]) -> None:
    """Refuse an agent's proposal when one of its texts holds an identifier or the shape of one, before it is written."""
    scrub = Scrubber.from_identities(root / "private" / "identities.json")
    for name, texts in fields.items():
        left = dict.fromkeys(kind for t in texts if t for kind in scrub.survivors(t, free_text=True))
        if left:
            raise UserError(f"not proposed: an identifier is in the {name} ({', '.join(left)}); leave it out")


class Scrubber:
    def __init__(self, strings: list[str]):
        terms = {unicodedata.normalize("NFC", s).strip() for s in strings if s and s.strip()}
        self.terms = sorted(terms, key=len, reverse=True)
        self._re = (
            re.compile("|".join(rf"(?<!\w){re.escape(t)}(?!\w)" for t in self.terms), re.IGNORECASE) if self.terms else None
        )
        self._numbers = {key for t in self.terms for key in _readings(t)}

    @classmethod
    def from_identities(cls, path: Path) -> "Scrubber":
        """The scrubber for the owner's list; UserError when the list can't be used (`load_identities`)."""
        data = load_identities(path)
        strings: list[str] = []
        for person in data["profiles"].values():
            for field in FIELDS:
                strings += person.get(field, [])
            for name in person.get("names", []):
                strings += [p for p in re.split(r"[\s,.-]+", name) if len(p) >= MIN_PART]
        return cls(strings)

    def __call__(self, text):
        if not isinstance(text, str):
            return text
        out = unicodedata.normalize("NFC", text)
        if self._re is not None:
            out = self._re.sub(MASK, out)
        for rx in DETECTORS.values():
            out = rx.sub(MASK, out)
        return out

    def masks_number(self, n: int | float) -> bool:
        """Whether a number is how SQL reads a known identifier's text: `CAST(x AS INTEGER)`, `CAST(x AS REAL)` or
        `x+0`, with leading zeros gone and a decimal point kept. Only identifiers of at least `MIN_ID_DIGITS`
        digits (leading zeros aside) count: shorter numbers are counts and lab values."""
        return _number_key(n) in self._numbers

    def survivors(self, text: str, free_text: bool = False) -> list[str]:
        """The kinds of identifier left in `text` ("known", "ssn", "email"), never the matches. `free_text` looks for
        every detector's shape: for one typed field, not for a whole record, whose values would trip the others."""
        text = unicodedata.normalize("NFC", text)
        kinds = ["known"] if self._re is not None and self._re.search(text) else []
        return kinds + [k for k in (DETECTORS if free_text else SURVIVOR_SHAPES) if DETECTORS[k].search(text)]
