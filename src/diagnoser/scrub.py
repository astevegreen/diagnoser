"""Scrubbing free text against `private/identities.json` (PLAN §4.2).

Identifiers are left out where a field can be dropped; free text that is kept
(a condition label, a reaction, a note) passes through `Scrubber`, which
replaces every listed name, identifier, phone, address and email, and each
part of a listed name, with `[redacted]`. Matching ignores case and Unicode
normalization form, and a listed text with four digits or more also matches
in its other spellings (`term_pattern`). Regex detectors then catch what the
list misses: SSN, phone and email shapes, labelled IDs (MRN, Acct, Member ID,
Policy), street addresses and a state-plus-ZIP. Numbers in lab values are
never scrubbed: callers pass only free-text fields (PLAN §4.2).

`survivors` is the check after writing: it lists the kinds of known
identifier or SSN or email shape left in a whole document, without the text.
Text the owner types gets every detector (`free_text`).

Without a usable list nothing can be scrubbed, so `load_identities` refuses a
file that is missing, isn't JSON or has the wrong shape. An empty list, as
`init` writes it, loads; `doctor` warns about it.
"""

from __future__ import annotations

import itertools
import json
import re
import unicodedata
from pathlib import Path

from diagnoser.errors import UserError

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
# The same with an SSN's and a phone number's plain spellings only: a wider match can stop short of where one of these goes.
_PLAIN = DETECTORS | {
    "ssn": re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"),
    "phone": re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)"),
}
# Shapes the after-write check looks for in a whole document; the others would trip on lab values.
SURVIVOR_SHAPES = ("ssn", "email")


def _number_key(n: int | float) -> str:
    """One spelling per number, an integer and its REAL alike, to the 15 digits a REAL keeps exactly."""
    return format(abs(float(n)), ".15g")


def _pieces(term: str) -> tuple[list[str], bool]:
    """A listed text cut where separators may stand, and whether it is long enough to allow them anywhere. A short one
    is cut only at its own separators and where letters meet digits. A leading + is dropped."""
    parts = [p for chunk in re.split(rf"{_SEP}+", term.lstrip("+")) for p in re.findall(r"\d+|\D+", chunk)]
    loose = sum(map(str.isdigit, term)) >= MIN_LOOSE_DIGITS or sum(map(str.isalnum, term)) >= MIN_LOOSE_CHARS
    return (list("".join(parts)) if loose else parts), loose


def _readings(term: str) -> set[str]:
    """The numbers (as `_number_key` spells them) SQL makes of a text starting with `term`, in its own spelling or
    another one `term_pattern` matches: as INTEGER and as REAL."""
    m = _NUMBER.match(term)
    whole, frac = (m.group(1) or "").lstrip("0"), (m.group(2) or "").rstrip("0")
    out = set()
    if len(whole) >= MIN_ID_DIGITS:
        out |= {_number_key(float(whole)), _number_key(float(m.group()))}
    elif len((whole + frac).lstrip("0")) >= MIN_ID_DIGITS:
        out.add(_number_key(float(m.group())))
    parts, loose = _pieces(term)
    lead = list(itertools.takewhile(str.isdecimal, parts))
    if sum(map(str.isdigit, term)) < MIN_ID_DIGITS or not lead:
        return out
    all_digits = len(lead) == len(parts)
    leads = [lead]
    if loose and all_digits and len(lead) == 10:
        leads.append(["1", *lead])
    elif loose and all_digits and len(lead) == 11 and lead[0] == "1":
        leads.append(lead[1:])
    for pieces in leads:
        digits, cuts = "".join(pieces), list(itertools.accumulate(map(len, pieces)))
        if len(digits.lstrip("0")) >= MIN_ID_DIGITS:
            out.add(_number_key(float(digits)))
        # A separator ends the number early, or (a point) splits it. A long text can be broken anywhere, so a part of it
        # needs one digit more to count, or a year or a lab value would be masked; zeros at either end don't count.
        least = MIN_ID_DIGITS + loose
        for n, cut in enumerate(cuts):
            if len(digits[:cut].strip("0")) >= least:
                out.add(_number_key(float(digits[:cut])))
                if loose:
                    out |= {_number_key(float(f"{digits[:c]}.{digits[c:cut]}")) for c in cuts[:n]}
    return out


def term_pattern(term: str) -> str:
    """The pattern for one listed text. One with at least `MIN_ID_DIGITS` digits also matches with its separators
    dropped or changed; a long one also with separators between any two characters (`_pieces`). In a short one a point
    never stands between digits, so neither "12345" nor "12-345" matches the lab value 12.345."""
    exact = _exact(term)
    if sum(map(str.isdigit, term)) < MIN_ID_DIGITS:
        return exact
    parts, loose = _pieces(term)
    prefix = r"\+?"
    if loose and all(map(str.isdecimal, parts)):  # a phone number, with or without the country's 1
        if len(parts) == 11 and parts[0] == "1":
            parts = parts[1:]
        if len(parts) == 10:
            prefix = rf"(?:\+?1{_SEP}{{0,3}})?"
    out = re.escape(parts[0])
    for left, right in itertools.pairwise(parts):
        sep = _SEP if loose or not (left.isdecimal() and right.isdecimal()) else _SEP.replace(".", "")
        out += rf"{sep}{{0,3}}{re.escape(right)}"
    return rf"{exact}|(?<!\w){prefix}\(?{out}(?!\w)"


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


def _exact(term: str) -> str:
    """The pattern for one listed text in its own spelling."""
    return rf"(?<!\w){re.escape(term)}(?!\w)"


def _spans(text: str, passes: list[re.Pattern]) -> list[tuple[int, int]]:
    """The parts of `text` that masking with each pattern in turn covers, a later one seeing what an earlier one left."""
    spans, starts, ends = [], range(len(text)), range(1, len(text) + 1)  # of `text`, for each character of `left`
    left = text
    for rx in passes:
        found = list(rx.finditer(left))
        if not found:
            continue
        out, s, e, at = [], [], [], 0
        for m in found:
            span = starts[m.start()], ends[m.end() - 1]
            spans.append(span)
            out += [left[at:m.start()], MASK]
            s += [*starts[at:m.start()], *[span[0]] * len(MASK)]
            e += [*ends[at:m.start()], *[span[1]] * len(MASK)]
            at = m.end()
        left, starts, ends = "".join([*out, left[at:]]), [*s, *starts[at:]], [*e, *ends[at:]]
    return spans


class Scrubber:
    def __init__(self, strings: list[str]):
        terms = {unicodedata.normalize("NFC", s).strip() for s in strings if s and s.strip()}
        self.terms = sorted(terms, key=len, reverse=True)
        known = "|".join(map(term_pattern, self.terms))
        self._re = re.compile(known, re.IGNORECASE) if known else None
        # With the email and phone shapes beside the list: a listed number inside an address, or one listed without its
        # area code, would otherwise cut the match short.
        mask = re.compile(f"{DETECTORS['email'].pattern}|{known}|{DETECTORS['phone'].pattern}", re.IGNORECASE) if known else None
        exact = re.compile("|".join(map(_exact, self.terms)), re.IGNORECASE) if known else None
        # What either way round masks is masked: another spelling can cover part of what the listed one or a detector
        # would have covered whole.
        self._ways = [[*([rx] if rx else []), *shapes.values()] for rx, shapes in ((exact, _PLAIN), (mask, DETECTORS))]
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
        text = unicodedata.normalize("NFC", text)
        out, at = [], 0
        for start, end in sorted(span for way in self._ways for span in _spans(text, way)):
            if start >= at:
                out += [text[at:start], MASK]
            at = max(at, end)
        return "".join([*out, text[at:]])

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
