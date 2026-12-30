"""Scrubbing free text against `private/identities.json` (PLAN §4.2).

Identifiers are left out where a field can be dropped; free text that is kept
(a condition label, a reaction, a note) passes through `Scrubber`, which
replaces every listed name, identifier, phone, address and email, and each
part of a listed name, with `[redacted]`. Matching ignores case and Unicode
normalization form, and a listed text with four digits or more also matches
in its other spellings (`term_pattern`). Names also match without their
accents, across invisible characters and a hyphen that breaks a word at a
line's end (`fold`), last word first, and glued to digits or `_` (`edges`). Regex detectors then catch what the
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
from collections.abc import Callable
from pathlib import Path

from diagnoser.errors import UserError

MASK = "[redacted]"
_DASH = "\\-\u00ad\u2010-\u2015\u2212\ufe58\ufe63\uff0d"  # every dash, for a character class
_SEP = rf"[\s./(){_DASH}]"  # what people put between the parts of a number
FIELDS = ("names", "identifiers", "phones", "addresses", "emails")
MIN_PART = 3  # name parts shorter than this ("Al", "Jo") would mask ordinary words
EDGE_LETTERS = 4  # a name's end word this long matches with a digit or `_` glued to it (`edges`); "ANA2" stays
_NOT_LETTER_BEFORE, _NOT_LETTER_AFTER = r"(?<![^\W\d_])", r"(?![^\W\d_])"
# A word broken by a hyphen at the end of a line ("Test-\nperson"), and letters that don't decompose into a base letter
# and an accent: both are read the plain way when the list is matched (`fold`).
_BREAK = re.compile(r"(?<=[^\W\d_])[-­‐‑][ \t]*\r?\n[ \t]*(?=[^\W\d_])")
_FOLDS = re.compile(rf"{_BREAK.pattern}|[^\x00-\x7f]")  # all that `fold` can change; a break is always longer than one
_LETTERS = str.maketrans({"ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "ß": "ss", "æ": "ae", "Æ": "AE",
                          "œ": "oe", "Œ": "OE", "ı": "i"})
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


def begins(term: str) -> set[str]:
    """The characters a match of `term_pattern(term)` can start with, before upper and lower case are taken as one."""
    words = [w for w in re.split(r"[\s,]+", term) if w] if _is_name(term) else [term]
    out = {words[0][0], words[-1][0]}
    if sum(map(str.isdigit, term)) >= MIN_ID_DIGITS:
        digits = "".join(_pieces(term)[0])
        out |= {*"+(1", *digits[:2]}  # its second digit too: a phone number's leading 1 may go
    return out


def may_start(chars: set[str]) -> str:
    """A pattern for the places where a listed text may start: at one of these characters, with no letter before it.
    Every pattern for a listed text wants at least that (`edges`). Tried before a long run of them, it leaves the
    matches as they are and makes the search several times faster, since most of a document can't start one."""
    return f"(?=[{''.join(map(re.escape, sorted(chars)))}]){_NOT_LETTER_BEFORE}"


def one_of_terms(terms: set[str]) -> re.Pattern:
    """`term_pattern` of any of the texts, the longest first."""
    patterns = "|".join(map(term_pattern, sorted(terms, key=lambda t: (-len(t), t))))
    return re.compile(f"{may_start({c for t in terms for c in begins(t)})}(?:{patterns})", re.IGNORECASE)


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


def not_sent(n: int) -> str:
    """What a lookup says of the names `sendable` kept back."""
    said = "1 name wasn't sent: it holds" if n == 1 else f"{n} names weren't sent: each holds"
    return f"{said} something on your privacy list, or looks like an ID or a contact detail. If that is a mistake, correct the name on Medications, or the privacy list."


def sendable(root: Path, names: list[str]) -> list[str]:
    """The names a lookup may send to an outside service (ARCHITECTURE 5.2): those with nothing on the privacy list and no
    identifier's shape. Saving a medicine refuses such a name already, but the list can grow after that, and a name from a
    Genome card was never typed. Without a usable list nothing may be sent, so this raises."""
    if not names:
        return []
    scrub = Scrubber.from_identities(root / "private" / "identities.json")
    return [n for n in names if not scrub.survivors(n, free_text=True)]


def _is_name(term: str) -> bool:
    """Whether a listed text reads as a name: no digit, `_` or `@` (an identifier, a phone number or an email)."""
    return not re.search(r"[\d_@]", term)


def name_parts(name: str) -> list[str]:
    """The words of a listed name that are long enough to match on their own."""
    return [p for p in re.split(r"[\s,.-]+", name) if len(p) >= MIN_PART]


def capitalised(names: set[str]) -> list[re.Pattern]:
    """Names of one word where they stand as listed or with a capital letter in them: "Will" and "WILL", listed as either,
    and not "will", which is a word too. Only a letter beside one hides it, so "_Will_" is found. One shorter than
    `EDGE_LETTERS` isn't found beside a digit, or where a `_` joins it to more text: "_Ana_", not "ANA2" or "ANA_IFA"."""
    def one_of(texts):
        return "|".join(map(re.escape, sorted(texts, key=lambda s: (-len(s), s))))

    out = []
    for some, before, after in (
        ({n for n in names if len(n) >= EDGE_LETTERS}, _NOT_LETTER_BEFORE, _NOT_LETTER_AFTER),
        ({n for n in names if len(n) < EDGE_LETTERS}, r"(?<![^\W_])(?<![^\W_]_)", r"(?!_?[^\W_])"),
    ):
        if some:
            words = {n.lower() for n in some} - some
            plain = rf"(?!(?-i:{one_of(words)}){after})" if words else ""
            out.append(re.compile(rf"{before}{plain}(?:{one_of(some | {n.upper() for n in some})}){after}", re.IGNORECASE))
    return out


def edges(first: str, last: str, term: str) -> tuple[str, str]:
    """The boundaries around a listed name whose first and last words (in the order matched) are `first` and `last`.
    A whole name of several words, or an end word of `EDGE_LETTERS` letters or more, needs only a non-letter beside
    it, so a digit or `_` glued to it ("Testperson2024", "TESTPERSON_QUILLON_scan") doesn't hide it. A shorter part
    alone, or a text that isn't a name (`_is_name`), needs a non-word character, so a test name like "ANA2" or
    "ANA_IFA" isn't hit by a listed "Ana"."""
    name, whole = _is_name(term), len(re.findall(r"[^\W\d_]+", term)) > 1
    lead, tail = re.match(r"[^\W\d_]*", first).group(), re.search(r"[^\W\d_]*\Z", last).group()
    return (_NOT_LETTER_BEFORE if name and (whole or len(lead) >= EDGE_LETTERS) else r"(?<!\w)",
            _NOT_LETTER_AFTER if name and (whole or len(tail) >= EDGE_LETTERS) else r"(?!\w)")


def _exact(term: str) -> str:
    """The pattern for one listed text in its own spelling. A name also matches with its last word first ("MUNOZ, JOSE"),
    and with any run of spaces, commas or underscores between its words."""
    if not _is_name(term):
        return rf"(?<!\w){re.escape(term)}(?!\w)"
    words = [w for w in re.split(r"[\s,]+", term) if w]
    out = []
    for order in ([words, [words[-1], *words[:-1]]] if len(words) > 1 else [words]):
        left, right = edges(order[0], order[-1], term)
        out.append(left + r"[\s,_]+".join(map(re.escape, order)) + right)
    return "|".join(out)


_FOLDED: dict[str, str] = {}


def _fold_char(c: str) -> str:
    """One character as the list is matched: nothing for a format character (soft hyphen, zero-width space or joiner),
    the letter without its accents (NFD, combining marks dropped, and a few letters that don't decompose). Never NFKC:
    that would turn "x10⁹/L" into "x109/L"."""
    if c.isascii():
        return c
    if c not in _FOLDED:
        _FOLDED[c] = "" if unicodedata.category(c) == "Cf" else "".join(
            ch for ch in unicodedata.normalize("NFD", c) if unicodedata.category(ch) != "Mn").translate(_LETTERS)
    return _FOLDED[c]


def fold(text: str) -> str:
    """`text` as the list is matched against it (`_fold_char`), with a word broken by a hyphen at a line's end joined."""
    return "".join(map(_fold_char, _BREAK.sub("", text)))


def _folded(text: str) -> tuple[str, list[tuple[int, int, str]]] | None:
    """`fold(text)`, and each change it makes: from and up to where in `text`, and what stands there instead. None when
    it is `text` itself."""
    if text.isascii() and not _BREAK.search(text):
        return None
    changes = []
    for m in _FOLDS.finditer(text):
        f = "" if len(m.group()) > 1 else _fold_char(m.group())
        if f != m.group():
            changes.append((m.start(), m.end(), f))
    out, at = [], 0
    for start, end, f in changes:
        out += [text[at:start], f]
        at = end
    view = "".join([*out, text[at:]])
    return None if view == text else (view, changes)


def _places(text: str, changes: list[tuple[int, int, str]]) -> tuple[list[int], list[int]]:
    """For each character of the folded text, the start and end in `text` of the character it came from."""
    starts, ends, at = [], [], 0
    for start, end, f in [*changes, (len(text), len(text), "")]:
        starts += [*range(at, start), *[start] * len(f)]
        ends += [*range(at + 1, start + 1), *[start + 1] * len(f)]
        at = end
    return starts, ends


def views(text: str) -> list[str]:
    """What the list is matched against: the text, and its folded spelling when that differs (`fold`)."""
    folded = _folded(text)
    return [text] if folded is None else [text, folded[0]]


def _spans(text: str, passes: list[re.Pattern]) -> list[tuple[int, int]]:
    """The parts of `text` that masking with each pattern in turn covers, a later one seeing what an earlier one left."""
    spans, starts, ends = [], range(len(text)), range(1, len(text) + 1)  # of `text`, for each character of `left`
    left = text
    for rx in passes:
        found = list(rx.finditer(left))
        if not found:
            continue
        if rx is passes[-1]:  # nothing looks at what is left
            spans += [(starts[m.start()], ends[m.end() - 1]) for m in found]
            break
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


def mask_spans(text: str, ways: list[list[re.Pattern]]) -> list[tuple[int, int]]:
    """The parts of `text` that any of the `ways` masks (each a run of patterns, `_spans`), in its own spelling or its
    folded one, sorted. A match in the folded spelling is mapped back onto `text`."""
    return in_views(text, lambda view: masked_by(view, ways))


def masked_by(text: str, ways: list[list[re.Pattern]]) -> list[tuple[int, int]]:
    """`mask_spans` for `text` as it is spelled alone, unsorted."""
    return [span for way in ways for span in _spans(text, way)]


def in_views(text: str, find: Callable[[str], list[tuple[int, int]]]) -> list[tuple[int, int]]:
    """What `find` finds in `text` and in its folded spelling, all as parts of `text`, sorted."""
    found = find(text)
    if (folded := _folded(text)) is not None:
        view, changes = folded
        if more := find(view):
            starts, ends = _places(text, changes)
            found = found + [(starts[s], ends[e - 1]) for s, e in more]
    return sorted(found)


def cover(text: str, spans: list[tuple[int, int]]) -> str:
    """`text` with each of the sorted `spans` replaced by `MASK`, overlapping ones by a single one."""
    out, at = [], 0
    for start, end in spans:
        if start >= at:
            out += [text[at:start], MASK]
        at = max(at, end)
    return "".join([*out, text[at:]])


class Scrubber:
    def __init__(self, strings: list[str]):
        terms = {unicodedata.normalize("NFC", s).strip() for s in strings if s and s.strip()}
        terms |= {f for f in (fold(t).strip() for t in terms) if f}  # "Munoz" for a listed "Muñoz", to match folded text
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
                strings += name_parts(name)
        return cls(strings)

    def __call__(self, text):
        if not isinstance(text, str):
            return text
        text = unicodedata.normalize("NFC", text)
        return cover(text, mask_spans(text, self._ways))

    def masks_number(self, n: int | float) -> bool:
        """Whether a number is how SQL reads a known identifier's text: `CAST(x AS INTEGER)`, `CAST(x AS REAL)` or
        `x+0`, with leading zeros gone and a decimal point kept. Only identifiers of at least `MIN_ID_DIGITS`
        digits (leading zeros aside) count: shorter numbers are counts and lab values."""
        return _number_key(n) in self._numbers

    def survivors(self, text: str, free_text: bool = False) -> list[str]:
        """The kinds of identifier left in `text` ("known", "ssn", "email"), never the matches. `free_text` looks for
        every detector's shape: for one typed field, not for a whole record, whose values would trip the others."""
        seen = views(unicodedata.normalize("NFC", text))
        kinds = ["known"] if self._re is not None and any(map(self._re.search, seen)) else []
        return kinds + [k for k in (DETECTORS if free_text else SURVIVOR_SHAPES) if any(map(DETECTORS[k].search, seen))]
