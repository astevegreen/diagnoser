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
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

MASK = "[redacted]"
_DASH = "\\-\u00ad\u2010-\u2015\u2212\ufe58\ufe63\uff0d"  # every dash, for a character class
_SEP = rf"[\s./(){_DASH}]"  # what people put between the parts of a number
FIELDS = ("names", "identifiers", "phones", "addresses", "emails")
MIN_PART = 3  # name parts shorter than this ("Al", "Jo") would mask ordinary words
# The shortest run the labelled-ID detector masks as an identifier ([A-Z0-9][A-Z0-9-]{3,}): a whole number with
# fewer digits is a count or a lab value, never an identifier's leading digits (`masks_number`).
MIN_ID_DIGITS = 4
# A listed text with this many digits, or digits and letters, matches however it is broken up (`term_pattern`).
MIN_LOOSE_DIGITS, MIN_LOOSE_CHARS = 7, 8
# The part of a text that SQL's CAST and arithmetic read as a number: sign, whole part, fraction, exponent.
_NUMBER = re.compile(r"[+-]?([0-9]*)(?:\.([0-9]*))?(?:[eE][+-]?[0-9]+)?")

DETECTORS = {
    "ssn": re.compile(rf"(?<!\d)\d{{3}}[{_DASH}]\d{{2}}[{_DASH}]\d{{4}}(?!\d)"),
    "email": re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    "phone": re.compile(
        rf"(?<!\d)(?:\+?1[\s.{_DASH}]?)?\(?\d{{3}}(?:\)[\s.{_DASH}]?|[\s.{_DASH}])\d{{3}}[\s.{_DASH}]\d{{4}}(?!\d)|\+1\d{{10}}(?!\d)"
    ),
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
    parts, digits = _parts(term)
    if len(digits) >= MIN_LOOSE_DIGITS and "".join(parts).lstrip("+") == digits:  # its other spellings, read whole
        whole = [digits, digits[1:]] if len(digits) == 11 and digits[0] == "1" else [digits, "1" + digits] if len(digits) == 10 else [digits]
        out |= {_number_key(float(d)) for d in whole} | {_number_key(float(f"{d[:i]}.{d[i:]}")) for d in whole for i in range(1, len(d))}
    return out


def _parts(term: str) -> tuple[list[str], str]:
    """A listed text cut at its separators and where letters meet digits, and its digits alone."""
    parts = [p for chunk in re.split(rf"{_SEP}+", term) for p in re.findall(r"\d+|\D+", chunk)]
    return parts, "".join(re.findall(r"\d", term))


def term_pattern(term: str) -> str:
    """The pattern for one listed text. One with at least `MIN_ID_DIGITS` digits also matches with its separators
    dropped or changed; a long one also with separators between any two characters. A short one keeps its own breaks, so that "12345" never matches the lab value 123.45."""
    parts, digits = _parts(term)
    exact = rf"(?<!\w){re.escape(term)}(?!\w)"
    if len(digits) < MIN_ID_DIGITS:
        return exact
    prefix = ""
    if len(digits) >= MIN_LOOSE_DIGITS or sum(map(str.isalnum, term)) >= MIN_LOOSE_CHARS:
        parts = list("".join(parts))
        if "".join(parts).lstrip("+") == digits:  # a phone number, with or without the country's 1
            if len(digits) == 11 and digits[0] == "1":
                parts = list(digits[1:])
            if len(parts) == 10:
                prefix = rf"(?:\+?1{_SEP}{{0,3}})?"
    return rf"{exact}|(?<!\w){prefix}\(?" + rf"{_SEP}{{0,3}}".join(re.escape(p) for p in parts) + r"(?!\w)"


class Scrubber:
    def __init__(self, strings: list[str]):
        terms = {unicodedata.normalize("NFC", s).strip() for s in strings if s and s.strip()}
        self.terms = sorted(terms, key=len, reverse=True)
        self._re = (
            re.compile("|".join(map(term_pattern, self.terms)), re.IGNORECASE) if self.terms else None
        )
        self._numbers = {key for t in self.terms for key in _readings(t)}

    @classmethod
    def from_identities(cls, path: Path) -> "Scrubber":
        if not path.exists():
            return cls([])
        data = json.loads(path.read_text(encoding="utf-8"))
        strings: list[str] = []
        for person in data.get("profiles", {}).values():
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

    def survivors(self, text: str) -> list[str]:
        """The kinds of identifier left in `text` ("known", "ssn", "email"), never the matches."""
        text = unicodedata.normalize("NFC", text)
        kinds = ["known"] if self._re is not None and self._re.search(text) else []
        return kinds + [k for k in SURVIVOR_SHAPES if DETECTORS[k].search(text)]
