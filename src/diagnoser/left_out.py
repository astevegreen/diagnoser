"""Printed lines that look like a result and match no row read, and ranges read otherwise than printed.

Only for pages whose own text is known (a digital PDF's text layer): the local engine's words on a scan are too often
wrong to accuse a reader with. `checks.unread_result_rows` stays the coarser count for both.

A printed row is cut into **stretches**, each a name, its value and what follows it, so two tests printed side by side
are two. A stretch is listed when it has

- a name that isn't a heading, a label, a legend band or prose; and
- a value: a number with a unit or a reference range beside it. A number with neither, a lone `<20` or a result in words
  counts only in a table: name and value stand in the columns of results that were read, right beside them.

A row that was read covers every stretch that prints its name and its value. When its value stands beside its name
nowhere (misread: another check marks that) it covers its name alone; when its name isn't printed as it was read, it
covers its value. Text read into any other table (a note, a medicine, a culture) covers a stretch whose words it holds.

This is a prompt to look: it never says a line is a result.

A stretch is cut out of its row, so half of an address or an ID can end up in it, where no mask finds it. The page is
therefore looked over before it is cut: a stretch of a row that may hold any part of one (`_masked_rows`) is kept by its
page number alone.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field

from diagnoser.checks import (
    _BODY,
    _DATE,
    _FLAT_POWER,
    _MEASURED,
    _NEGATORS,
    _PAIR,
    _RESULT,
    _SCORE,
    _SIGNS,
    _SKIP_ROW_START,
    _UNIT_WORD,
    Check,
    _bare,
    _norm,
    _printed_name,
    _spans,
    _value_spots,
    parse_range,
    rows,
    signed_number,
)
from diagnoser.ocr import Word
from diagnoser.scrub import MIN_ID_DIGITS, Scrubber, fold

RANGE_DIFFERS = "range_not_as_printed"
VITAL_UNITS = frozenset({"bpm", "kg", "cm", "lb", "lbs", "kg/m2", "kg/m²", "mmhg", "°f", "°c", "beats/min", "breaths/min"})

_WEAK_UNITS = frozenset({"u", "ai", "ratio", "index", "unit", "units"})  # words that also stand in prose: "10 units"
_FLAGS = frozenset({"h", "l", "hh", "ll", "a", "high", "low", "abnormal", "normal", "critical"})
_AFTER_UNIT = frozenset({"m2", "m²", "creat", "creatinine", "calc", "calculated"})  # "mL/min/1.73 m2", "mg/g creat"
_RANGE_WORDS = frozenset({"ref", "reference", "range", "ranges", "interval", "normal", "nl"})  # "(ref 70-99)" after a result
_IN_WORDS = frozenset({
    "positive", "negative", "reactive", "nonreactive", "non-reactive", "detected", "undetected", "trace", "present", "absent", "seen", "clear",
    "cloudy", "hazy", "yellow", "amber", "straw", "few", "rare", "many", "moderate", "none",
})
# A name that starts with one of these is a label, a letterhead or a band of a legend.
_LABEL = re.compile(
    r"(?:goal|target|previous|prior|prev|last|ages?|years?|order(?:ed|ing)?|account|acct|accession|id|mrn|patient|specimen|sample|clia|npi|lab|"
    r"laboratory|address|suite|street|tel|telephone|time|received|results?|values?|tests?|units?|interpretation|comments|method|"
    r"diabet(?:es|ic)|prediabet(?:es|ic)|deficien(?:t|cy)|insufficien(?:t|cy)|sufficien(?:t|cy)|toxic(?:ity)?|therapeutic|elevated|increased|"
    r"decreased|average|moderate|severe|mild|acceptable|ideal|near|follicular|luteal|ovulatory|midcycle|mid-cycle|(?:post|pre)menopausal|"
    r"(?:non-?)?pregnant|newborns?|child|children|women|men|males|females|adults|(?:non-?)?smokers?|sensitivity|specificity|accuracy|"
    r"confidence|cut-?off|threshold|limit|very (?!low density))\b",
    re.IGNORECASE,
)
_REAL_NAME = re.compile(r"(?:high|low)[\s-](?:sensitivity|density|molecular)\b", re.IGNORECASE)
_PROSE = frozenset(
    "is are was were be been has have had should may can will would than when while because please repeat suggest suggests recommend "
    "recommended consider see based using used indicates indicate guideline guidelines treatment therapy previously performed your you "
    "patients calculation equation phone fax".split())
_NOT_IN_A_NAME = _PROSE | frozenset(
    "above below within less greater patient levels values range ranges reference goal target limit detection detectable reported previous "
    "prior dose mg tablet tablets daily the this that these with not comment note stage trimester".split())
_MAX_NAME = 8  # words
_NUMBERED = {"ca": {"125", "15-3", "19-9", "27.29", "27-29", "72-4"}}  # the number is part of the name


@dataclass
class _Token:
    kind: str  # number, range, unit, flag, date, words (a result in words), word, mark
    text: str
    first: int  # its words in the printed row: first, and one past the last
    end: int
    bounds: tuple[float | None, float | None] = (None, None)


@dataclass
class _Stretch:
    row: int
    start: int
    end: int = 0
    name: list[_Token] = field(default_factory=list)
    value: _Token | None = None
    others: list[str] = field(default_factory=list)  # more numbers that could be the value, as in "Vitamin B 12 : 450"
    limits: bool = False  # a word such as "ref" was printed: a "<200" after it is no value
    unit: str = ""
    ranges: list[tuple[str, tuple[float | None, float | None]]] = field(default_factory=list)


def _range(text: str) -> tuple[float | None, float | None]:
    text = text.strip(".,;:").strip("()[]")
    return parse_range(text if re.match(r"[<>≤≥]", text) or re.search(r"\d\s*[-–]\s*\.?\d", text) else None)


def _kind(raw: str, joined: bool = False) -> tuple[str, tuple[float | None, float | None]]:
    none = (None, None)
    norm = _norm(raw)
    bare = norm.strip("()[]{}").rstrip(".,:;")
    if not any(c.isalnum() or c == "%" for c in bare):
        return "mark", none
    if _DATE.fullmatch(raw.strip()):
        return "date", none
    bounds = _range(norm)
    if bounds != none and (not re.match(r"[<>≤≥]", bare) or norm != bare):  # "4.0-5.6", or "(<100)" in its brackets
        return "range", bounds
    if _UNIT_WORD.fullmatch(bare) or bare in VITAL_UNITS or _FLAT_POWER.fullmatch(bare):
        return "unit", none
    if _PAIR.fullmatch(bare) or re.fullmatch(r"1:\d+", bare):
        return "number", none
    number = bare.replace("<=", "≤").replace(">=", "≥")
    if _RESULT.fullmatch(number):
        stuck = re.sub(rf"^[<>≤≥]?(?:{_BODY})", "", number)
        if norm == bare and (stuck in ("", "*", "l") or (stuck == "h" and not number.startswith("24")) or _UNIT_WORD.fullmatch(stuck) or stuck in VITAL_UNITS):
            return "number", bounds
        return ("mark" if not stuck else "word"), none
    if bare in _FLAGS:
        return "flag", none
    if bare in _IN_WORDS:
        return "words", none
    return ("word" if any(c.isalpha() for c in bare) else "mark"), none


def _tokens(line: list[str]) -> list[_Token]:
    """The words of a printed row by kind, with a range, a comparator, a unit or a result in words printed apart joined."""
    out: list[_Token] = []
    i = 0
    while i < len(line):
        took = 1
        kind, bounds = _kind(line[i])
        for n in (3, 2):
            part = line[i : i + n]
            if len(part) < n:
                continue
            text = "".join(part)
            if n == 3 and part[1].casefold() == "to":
                text = f"{part[0]}-{part[2]}"
            apart = n == 3 or part[0][-1:] in ("-", "–") or part[1][:1] in ("-", "–")  # "19-9 12" is a name's number and a value
            if apart and re.fullmatch(rf"[(\[]?(?:{_BODY})\s*[-–]\s*(?:{_BODY})[)\]]?[.,;]?", text) and kind in ("number", "mark", "word") and _range(text) != (None, None):
                kind, bounds, took = "range", _range(text), n
                break
            if n == 2 and part[0].strip("([") in _SIGNS and re.match(rf"(?:{_BODY})", part[1]):
                (kind, bounds), took = _kind(text), n
                break
            if n == 2 and (part[1].startswith("/") or text.casefold() == "mmhg") and _kind(text)[0] == "unit":
                kind, took = "unit", n
                break
            if n == 2 and _norm(part[0]).rstrip("-") in _NEGATORS and _norm(part[1]) in _IN_WORDS:
                kind, took = "words", n
                break
        out.append(_Token(kind, " ".join(line[i : i + took]), i, i + took, bounds))
        i += took
    return out


def _cell_starts(row: list[Word], token: _Token) -> bool:
    """Whether a wide gap comes before a token, as before the next column of a table."""
    if not token.first:
        return False
    box = row[token.first].box
    return box[0] - row[token.first - 1].box[2] > 0.8 * (box[3] - box[1])


def _another(now: _Stretch, t: _Token) -> bool:
    """Whether a number after the value could be the value as well: one before any unit or range, whatever stands between
    them, or any at all when the name often ends in a number itself, as "Vitamin B" and "Factor" do."""
    if now.value.kind != "number" or (now.limits and t.bounds != (None, None)):
        return False
    last = _norm(now.name[-1].text)
    if len(last) == 1 or last in ("factor", "interleukin", "il"):
        return True
    stuck = re.sub(rf"^[<>≤≥]?(?:{_BODY})", "", _norm(now.value.text))  # "7.1%"
    return not now.unit and not stuck.strip("()[],;*hl") and not any(re.match(r"\W*\d", text) for text, _bounds in now.ranges)


def _stretches(n: int, row: list[Word]) -> list[_Stretch]:
    out: list[_Stretch] = []
    now = _Stretch(n, 0)
    for t in _tokens([w.text for w in row]):
        words = _norm(t.text).strip("()[]")
        if now.value is None:
            starts = t.kind == "words" and _cell_starts(row, t)
            if t.kind in ("number", "words") and now.name and (starts or t.kind == "number"):
                if words in _NUMBERED.get(_norm(now.name[0].text), ()) and len(now.name) == 1:
                    now.name.append(t)
                else:
                    now.value = t
            elif t.kind == "range" and now.name:
                if words in _NUMBERED.get(_norm(now.name[0].text), ()):
                    now.name.append(t)
                else:
                    now.ranges.append((t.text, t.bounds))
            elif t.kind == "unit" and now.ranges:
                now.unit = t.text
            elif t.kind in ("word", "words", "unit", "flag") or (now.name and words in _NUMBERED.get(_norm(now.name[0].text), ())):
                if now.ranges:  # a band of a legend, and another one: "Normal 70-99 Prediabetes 100-125"
                    now = _Stretch(n, t.first)
                now.name.append(t)
            continue
        now.limits = now.limits or words in _RANGE_WORDS
        if t.kind == "number" and _another(now, t):
            now.others.append(t.text)
        if t.kind == "number" and t.bounds != (None, None):
            now.ranges.append((t.text, t.bounds))
        elif t.kind == "range":
            now.ranges.append((t.text, t.bounds))
        elif t.kind == "unit":
            now.unit = now.unit or t.text
        elif t.kind == "word" and words not in _RANGE_WORDS and not (now.unit and words in _AFTER_UNIT):
            if now.value.kind == "number" and not now.unit and not now.ranges and not _cell_starts(row, t):  # "Vitamin D 25 Hydroxy"
                now.name += [now.value, t]
                now.value, now.others = None, []
                continue
            now.end = t.first
            out.append(now)
            now = _Stretch(n, t.first, name=[t])
    now.end = len(row)
    if now.value is not None:
        out.append(now)
    elif out:  # words after the last result, not another test
        out[-1].end = len(row)
        out[-1].ranges += now.ranges
    return out


def _box(row: list[Word], first: int, end: int) -> tuple[float, float]:
    return row[first].box[0], row[end - 1].box[2]


def _in_column(a: tuple[float, float], b: tuple[float, float], slack: float = 4.0) -> bool:
    return abs(a[0] - b[0]) <= slack or abs(a[1] - b[1]) <= slack


class _Row:
    """A printed row as rows that were read are looked for in it. Looking costs time, so what can't be there is ruled out first."""

    def __init__(self, words: list[Word]):
        self.words = words
        self.text = [w.text for w in words]
        self.squeezed = "".join(map(_bare, self.text))
        found = (_MEASURED.fullmatch(_norm(t.strip("()[]"))) for t in self.text)
        self.numbers = {abs(n) for m in found if m and (n := signed_number(m.group(1))) is not None}
        self._spans: dict[str, list[tuple[int, int]]] = {}
        self._spots: dict[tuple[str, bool], list[int]] = {}

    def spans(self, name: str, squeezed: str) -> list[tuple[int, int]]:
        """Where the name stands. `squeezed` is the name as `_squeezed` gives it."""
        if not squeezed or squeezed not in self.squeezed:
            return []
        if name not in self._spans:
            self._spans[name] = _spans(self.text, name)
        return self._spans[name]

    def spots(self, value: str, number: float | None, name: str) -> list[int]:
        """Where the value stands. `number` is the value's when it is a plain one."""
        if number is not None and number not in self.numbers:
            return []
        key = value, _SCORE.search(name) is not None  # all that `_value_spots` asks of the name
        if key not in self._spots:
            self._spots[key] = _value_spots(self.text, value, name)
        return self._spots[key]


def _squeezed(text: str | None) -> str:
    return "".join(map(_bare, (text or "").split()))


class _Page:
    def __init__(self, words: list[Word]):
        self.rows = [_Row(r) for r in rows(words)]
        self.by_row = [_stretches(n, r.words) for n, r in enumerate(self.rows)]
        self.stretches = [s for found in self.by_row for s in found]

    def holding(self, name: str, value: str) -> list[_Stretch]:
        """The stretches a row that was read stands for: see the module's text."""
        squeezed = _squeezed(name)
        number = None if _PAIR.fullmatch(value) else signed_number(value)
        number = None if number is None else abs(number)
        named: list[tuple[int, _Stretch]] = []
        valued: list[_Stretch] = []
        with_value: list[tuple[int, _Stretch]] = []
        for row, stretches in zip(self.rows, self.by_row, strict=False):
            if not stretches:
                continue
            spans = row.spans(name, squeezed)
            spots = row.spots(value, number, name)
            for s in stretches if spans or spots else ():
                mine = [(a, b) for a, b in spans if a < s.end and b > s.start]
                end = max([s.end, *(b for _a, b in mine)])  # a name with a number in it is cut in two
                last = max(x.end for x in stretches if x.start < end)
                printed = any(s.start <= i < last for i in spots)
                if printed:
                    valued.append(s)
                if mine:
                    a, b = mine[0]
                    named.append((sum(1 for t in s.name if t.kind != "mark" and not (a <= t.first < b)), s))
                    if printed:
                        with_value.append(named[-1])
        if found := with_value or named:
            least = min(extra for extra, _s in found)  # "Cholesterol" is on LDL cholesterol's line too
            return [s for extra, s in found if extra == least]
        said = {_norm(w) for w in re.split(r"[\s,/()-]+", name)} - {""}
        alike = [s for s in valued if said & {_norm(w) for t in s.name for w in re.split(r"[\s,/()-]+", t.text)}]
        return alike or valued

    def aligned(self, s: _Stretch, t: _Stretch) -> bool:
        """Whether two stretches, on rows one above the other, stand in the same columns."""
        row, other = self.rows[s.row].words, self.rows[t.row].words
        return (abs(_box(other, t.name[0].first, t.name[0].end)[0] - _box(row, s.name[0].first, s.name[0].end)[0]) <= 4
                and _in_column(_box(row, s.value.first, s.value.end), _box(other, t.value.first, t.value.end)))

    def in_table(self, weak: list[_Stretch], table: list[_Stretch]) -> list[_Stretch]:
        """The `weak` stretches in the columns of the `table`, from one row to the next, each found one carrying on the table."""
        near: dict[int, list[_Stretch]] = {}
        for s in weak:
            near.setdefault(s.row, []).append(s)
        out, todo = [], list(table)
        while todo:
            t = todo.pop()
            for n in (t.row - 1, t.row + 1):
                found = [s for s in near.get(n, ()) if self.aligned(s, t)]
                if found:
                    near[n] = [s for s in near[n] if not any(s is f for f in found)]
                    out += found
                    todo += found
        return out


# The usual short forms of the words of an address: "1428 LARKSPUR LN" is the listed "1428 Larkspur Lane".
_STREET = {
    "st": "street", "str": "street", "ln": "lane", "ave": "avenue", "av": "avenue", "rd": "road", "dr": "drive", "blvd": "boulevard", "ct": "court",
    "crt": "court", "pl": "place", "hwy": "highway", "pkwy": "parkway", "pky": "parkway", "ter": "terrace", "terr": "terrace", "cir": "circle",
    "cres": "crescent", "sq": "square", "trl": "trail", "wy": "way", "cl": "close", "gdns": "gardens", "apt": "apartment", "ste": "suite", "fl": "floor",
    "bldg": "building", "n": "north", "s": "south", "e": "east", "w": "west", "ne": "northeast", "nw": "northwest", "se": "southeast", "sw": "southwest",
}
_NEARBY = 3  # rows up or down in which the rest of a wrapped address or ID is looked for
_CUT_PHONE = 5  # digits a number with a point has at least to be looked for as a piece of a phone number or an ID ("312.555")
_DECIMAL = re.compile(r"\W*\d+[.,]\d+\W*")
_WRAPPED = ("-", "\u00ad", "\u2010", "\u2011")  # what a word cut in two at a cell's edge ends with


def _parts(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", fold(unicodedata.normalize("NFC", text)).casefold())


class _Term:
    """A listed text in parts, as the pieces of it are looked for."""

    def __init__(self, text: str):
        parts = _parts(text)
        self.address = len(parts) > 1 and any(map(str.isdigit, parts))
        parts = self.reads(parts)
        if len(whole := "".join(parts)) == 11 and whole.isdecimal() and whole[0] == "1":  # a phone number, printed with or without the 1
            parts = [p for p in (parts[0][1:], *parts[1:]) if p]
        self.parts, self.whole = parts, "".join(parts)
        self.is_id = sum(map(str.isdigit, self.whole)) >= MIN_ID_DIGITS

    def reads(self, words: Iterable[str]) -> list[str]:
        return [_STREET.get(w, w) for w in words] if self.address else list(words)

    def made_of(self, words: set[str], cut: set[str]) -> set[str]:
        """Those of the words that make up the whole text together, in any order; none when a part is missing. A word in
        `cut` ends in a hyphen, so the rest of its part may be another one. An ID may be cut anywhere, in pieces of three
        characters or more, or in two."""
        steps: list[tuple[int, int, str]] = []
        at = 0
        for part in self.parts:
            if part in words:
                steps.append((at, at + len(part), part))
            for w in cut:
                if 2 <= len(w) < len(part) and part.startswith(w) and part[len(w):] in words:
                    steps += [(at, at + len(w), w), (at + len(w), at + len(part), part[len(w):])]
            at += len(part)
        if self.is_id:
            for w in words:
                if len(w) >= 3:
                    steps += [(m.start(), m.start() + len(w), w) for m in re.finditer(f"(?={re.escape(w)})", self.whole)]
                if len(w) >= 4 and self.whole.startswith(w) and self.whole[len(w):] in words:
                    steps.append((len(w), at, self.whole[len(w):]))
                if len(w) >= 4 and self.whole.endswith(w) and self.whole[: -len(w)] in words:
                    steps.append((0, at - len(w), self.whole[: -len(w)]))
        reached, leads = {0}, {at}
        for a, b, _w in sorted(steps):
            if a in reached:
                reached.add(b)
        for a, b, _w in sorted(steps, key=lambda x: -x[1]):
            if b in leads:
                leads.add(a)
        return {w for a, b, w in steps if a in reached and b in leads} if at and at in reached else set()


def _masked_rows(printed: list[_Row], scrub: Scrubber) -> set[int]:
    """The printed rows that may hold an identifier or a piece of one, by position.

    In each row the mask looks as in any text. A listed text can also be wrapped inside a cell, with other cells between
    its pieces in whatever order the PDF gives its words. So a row with a part of one is hidden when all the other parts
    stand in the rows nearby. One shared word alone, a "High" or a "30", hides nothing; nor do the parts on a row that
    holds the whole text, as a letterhead's address, count for the rows beside it, unless it prints them once more."""
    out, rows_words, rows_cut, rows_points = set(), [], [], []
    for n, r in enumerate(printed):
        text = unicodedata.normalize("NFC", " ".join(r.text))
        if scrub(text) != text or scrub.survivors(text, free_text=True):
            out.add(n)
        rows_words.append([p for w in r.text if not _DECIMAL.fullmatch(w) for p in _parts(w)])
        rows_points.append({"".join(_parts(w)) for w in r.text if _DECIMAL.fullmatch(w)})
        rows_cut.append({p for w in r.text if w.endswith(_WRAPPED) for p in _parts(w)[-1:]})
    for term in map(_Term, scrub.terms):
        printed_words = [term.reads(w) for w in rows_words]
        words, cut = [set(w) for w in printed_words], [set(term.reads(w)) for w in rows_cut]
        for have, points in zip(words, rows_points, strict=False) if term.is_id else ():
            have |= {p for p in points if len(p) >= _CUT_PHONE and p in term.whole}
        used = term.made_of(set().union(*words), set().union(*cut))
        if not used:
            continue
        on = [n for n, w in enumerate(words) if w & used]
        whole = {n for n in on if term.made_of(words[n], cut[n])}
        out |= whole
        for n in whole:
            words[n] = {p for p in term.parts if printed_words[n].count(p) > term.parts.count(p)}
            cut[n] = set()
        for n in on if max(map(len, term.parts)) >= 3 else ():
            near = range(max(0, n - _NEARBY), min(len(words), n + _NEARBY + 1))
            if n not in whole and words[n] & term.made_of(set().union(*(words[m] for m in near)), set().union(*(cut[m] for m in near))):
                out.add(n)
    return out


def _words(tokens: Iterable[_Token]) -> list[str]:
    return [w for t in tokens for w in re.findall(r"[^\W\d_]+", t.text.casefold())]


def _could_be(s: _Stretch, row: list[str]) -> str:
    """`strong` when a stretch reads as a result by itself, `weak` when only its place in a table can say so, "" when it can't be."""
    name = " ".join(t.text for t in s.name).strip(" *•·-–:#")
    words = _words(s.name)
    if sum(map(len, words)) < 2 or not name:
        return ""
    if (_SKIP_ROW_START.match(name) or _LABEL.match(name)) and not _REAL_NAME.match(name):
        return ""
    if set(words) & _NOT_IN_A_NAME or {w.strip(".,;:()").casefold() for w in row} & _PROSE:
        return ""
    if len(row) >= 5 and row[-1].endswith(".") and any(c.isalpha() for c in row[-1]):  # a sentence
        return ""
    value = _norm(s.value.text)
    if s.value.kind == "words" or value.startswith("1:"):
        return "weak"
    stuck = re.sub(rf"^[<>≤≥]?(?:{_BODY})", "", value)
    unit = _norm(s.unit).strip("()[]") or (stuck if stuck not in ("h", "l", "*") else "")
    if s.ranges:
        return "strong"
    if unit and unit not in _WEAK_UNITS and not re.match(r"[<>≤≥]", value) and len(words) <= _MAX_NAME:
        return "strong"
    return "" if name.endswith(":") else "weak"


def _in_text(s: _Stretch, texts: list[set[str]]) -> bool:
    """Whether a text read from the page into another table holds the stretch's words and its value."""
    want = [*(w for t in s.name for w in t.text.split()), *s.value.text.split()]
    return any(all(_norm(w) in have for w in want) for have in texts)


def left_out_lines(
    lab_rows: list[dict], measured_rows: list[dict], words_by_page: dict[int, list[Word]], texts: Iterable[tuple[int, str]] = (),
    scrub: Scrubber | None = None,
) -> list[dict]:
    """The lines to show: `{page, line, name, value, unit, range, vital}`, in the order they are printed; `{page}` alone
    when `scrub` masks anything on the printed row. Without `scrub` they are unmasked: only for invented reports.
    `value` is empty when the line has two numbers that could be it. `texts` is what was read into the other tables, as
    (page, text)."""
    texts, out = list(texts), []
    for n in sorted(words_by_page):
        page = _Page(words_by_page[n])
        covered: list[_Stretch] = []
        for r in lab_rows:
            if r.get("page") == n:
                covered += page.holding(r["analyte"], r["value"])
        for r in measured_rows:
            if r.get("page") == n:
                covered += page.holding(_printed_name(r), r["value"])
        here = [{_norm(w) for w in t.split()} for p, t in texts if p == n]
        read = {id(s) for s in covered}
        waiting = [(s, how) for s in page.stretches if id(s) not in read and (how := _could_be(s, page.rows[s.row].text)) and not _in_text(s, here)]
        found = [s for s, how in waiting if how == "strong"]
        found += page.in_table([s for s, how in waiting if how == "weak"], [*{id(s): s for s in covered}.values(), *found])
        hidden = _masked_rows(page.rows, scrub) if scrub is not None and found else set()
        for s in sorted(found, key=lambda s: (s.row, s.start)):
            if s.row in hidden:
                out.append({"page": n})
                continue
            unit = s.unit.strip("()[],;")
            ranges = [text for text, _bounds in s.ranges if text not in s.others]
            out.append({
                "page": n, "line": " ".join(page.rows[s.row].text[s.start : s.end]),
                "name": " ".join(t.text for t in s.name).strip(" *•·-–:,;#"), "value": "" if s.others else s.value.text.strip("()[],;"), "unit": unit,
                "range": ranges[0].strip(".,;").strip("()[]") if ranges else "",
                "vital": _norm(unit).replace(" ", "") in VITAL_UNITS,
            })
    return out


def _no_floor(bounds: tuple[float | None, float | None]) -> tuple[float | None, float | None]:
    """A range from zero up to a limit is that limit alone."""
    return (None, bounds[1]) if bounds[0] == 0 and bounds[1] is not None else bounds


def check_ranges(table: str, items: list[dict], words_by_page: dict[int, list[Word]]) -> list[Check]:
    """`range_not_as_printed` for each row whose own line prints a range, or several, and none is the one that was read.

    Bounds are compared as numbers, so "4.0 - 5.6" and "(4.0-5.6)" agree, and so do "<100" and "0-100". A row with no range,
    or with one that can't be read as numbers, raises nothing; nor does a line that prints none (it may stand in a heading
    or on the next line)."""
    pages: dict[int, _Page] = {}
    out = []
    for i, r in enumerate(items):
        read = parse_range(r.get("ref_range"))
        words = words_by_page.get(r["page"])
        if read == (None, None) or not words:
            continue
        if r["page"] not in pages:  # taking a page apart costs far more than looking a row up in it
            pages[r["page"]] = _Page(words)
        page = pages[r["page"]]
        name = r["analyte"] if table == "lab_results" else _printed_name(r)
        printed = [bounds for s in page.holding(name, r["value"]) for _text, bounds in s.ranges]
        if printed and _no_floor(read) not in map(_no_floor, printed):
            out.append(Check(table, i, r["page"], RANGE_DIFFERS))
    return out


def _may_hold(text: str, terms: Iterable[_Term]) -> bool:
    """Whether a text cut out of its row may hold a part of a listed one, whose rest was cut off. Rather once too often:
    any word of three letters or number of four digits they share, the start of a word cut with a hyphen, a piece of a longer number, or an end of the text that
    is the other end of the listed one."""
    words = _parts(text)
    cut = [p for w in text.split() if w.endswith(_WRAPPED) for p in _parts(w)[-1:] if len(p) >= 3]
    for term in terms:
        have, parts, whole = term.reads(words), term.parts, term.whole
        if any(part.startswith(p) for p in cut for part in parts):
            return True
        joined = "".join(have)
        if len(joined) >= 2 and any(have == parts[i : i + len(have)] for i in range(len(parts))):
            return True
        if term.is_id and len(joined) >= 4 and joined in whole:
            return True
        for word in have:
            if word in parts and len(word) >= (4 if word.isdigit() else 3):
                return True
            if term.is_id and len(word) >= 4 and any(map(str.isdigit, word)) and word in whole:
                return True
        for n in range(1, min(len(have), len(parts)) + 1):
            if len("".join(have[:n])) >= 2 and have[:n] == parts[-n:] or len("".join(have[-n:])) >= 2 and have[-n:] == parts[:n]:
                return True
        for n in range(1, len(have) + 1) if term.is_id else ():
            first, last = "".join(have[:n]), "".join(have[-n:])
            if len(first) >= 3 and whole.endswith(first) or len(last) >= 3 and whole.startswith(last):
                return True
    return False


def holds_piece(text: str, listed: Scrubber) -> bool:
    """Whether the text of one box may be a piece of a listed text, or holds one whole."""
    return listed(text) != text or _may_hold(text, map(_Term, listed.terms))


WHERE = ("page", "at_line", "about")  # what is kept of a line whose text can't be (medicine_lines.py has the last two)


def masked_again(lines: list[dict], scrub: Scrubber) -> list[dict]:
    """The lines kept, after a text was listed. Their rows are gone, so one the mask changes, or that may hold a part of a
    listed text (`_may_hold`), is kept by its place alone."""
    out, terms = [], [_Term(t) for t in scrub.terms]
    for found in lines:
        texts = [v for v in found.values() if isinstance(v, str)]
        touched = any(scrub(t) != t or scrub.survivors(t, free_text=True) for t in texts) or _may_hold(found.get("line") or "", terms)
        out.append({k: found[k] for k in WHERE if k in found} if touched else found)
    return out
