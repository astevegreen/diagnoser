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
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from diagnoser.checks import (
    _BODY,
    _DATE,
    _FLAT_POWER,
    _NEGATORS,
    _PAIR,
    _RESULT,
    _SIGNS,
    _SKIP_ROW_START,
    _UNIT_WORD,
    Check,
    _norm,
    _printed_name,
    _spans,
    _value_spots,
    parse_range,
    rows,
)
from diagnoser.ocr import Word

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
        if t.kind == "number" and t.bounds != (None, None):
            now.ranges.append((t.text, t.bounds))
        elif t.kind == "range":
            now.ranges.append((t.text, t.bounds))
        elif t.kind == "unit":
            now.unit = now.unit or t.text
        elif t.kind == "word" and words not in _RANGE_WORDS and not (now.unit and words in _AFTER_UNIT):
            if now.value.kind == "number" and not now.unit and not now.ranges and not _cell_starts(row, t):  # "Vitamin D 25 Hydroxy"
                now.name += [now.value, t]
                now.value = None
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


class _Page:
    def __init__(self, words: list[Word]):
        self.rows = rows(words)
        self.text = [[w.text for w in r] for r in self.rows]
        self.stretches = [s for n, r in enumerate(self.rows) for s in _stretches(n, r)]

    def holding(self, name: str, value: str) -> list[_Stretch]:
        """The stretches a row that was read stands for: see the module's text."""
        named: list[tuple[int, _Stretch]] = []
        for s in self.stretches:
            spans = [(a, b) for a, b in _spans(self.text[s.row], name) if a < s.end and b > s.start]
            if spans:
                a, b = spans[0]
                named.append((sum(1 for t in s.name if t.kind != "mark" and not (a <= t.first < b)), s))
        with_value = [(extra, s) for extra, s in named if self.prints(s, value, name)]
        if found := with_value or named:
            least = min(extra for extra, _s in found)  # "Cholesterol" is on LDL cholesterol's line too
            return [s for extra, s in found if extra == least]
        valued = [s for s in self.stretches if self.prints(s, value, name)]
        said = {_norm(w) for w in re.split(r"[\s,/()-]+", name)} - {""}
        alike = [s for s in valued if said & {_norm(w) for t in s.name for w in re.split(r"[\s,/()-]+", t.text)}]
        return alike or valued

    def prints(self, s: _Stretch, value: str, name: str) -> bool:
        end = max([s.end, *(b for a, b in _spans(self.text[s.row], name) if a < s.end and b > s.start)])
        after = [x for x in self.stretches if x.row == s.row and x.start < end]  # a name with a number in it is cut in two
        return any(s.start <= i < max(x.end for x in after) for i in _value_spots(self.text[s.row], value, name))

    def aligned(self, s: _Stretch, table: Iterable[_Stretch]) -> bool:
        """Whether a stretch stands in the columns of a result that was read, on the row next to it or on its own row's level."""
        row = self.rows[s.row]
        name, value = _box(row, s.name[0].first, s.name[-1].end), _box(row, s.value.first, s.value.end)
        for t in table:
            other = self.rows[t.row]
            if (t is not s and abs(t.row - s.row) == 1 and abs(_box(other, t.name[0].first, t.name[0].end)[0] - name[0]) <= 4
                    and _in_column(value, _box(other, t.value.first, t.value.end))):
                return True
        return False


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


def _in_text(s: _Stretch, texts: list[str]) -> bool:
    """Whether a text read from the page into another table holds the stretch's words and its value."""
    want = [*(w for t in s.name for w in t.text.split()), *s.value.text.split()]
    return any(all(_norm(w) in have for w in want) for have in ({_norm(w) for w in t.split()} for t in texts))


def left_out_lines(
    lab_rows: list[dict], measured_rows: list[dict], words_by_page: dict[int, list[Word]], texts: Iterable[tuple[int, str]] = ()
) -> list[dict]:
    """The lines to show: `{page, line, name, value, unit, range, vital}`, in the order they are printed. Unmasked: whoever
    keeps them masks them first (`masked`). `texts` is what was read into the other tables, as (page, text)."""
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
        here = [t for p, t in texts if p == n]
        read = {id(s) for s in covered}
        waiting = [(s, how) for s in page.stretches if id(s) not in read and (how := _could_be(s, page.text[s.row])) and not _in_text(s, here)]
        found = [s for s, how in waiting if how == "strong"]
        weak = [s for s, how in waiting if how == "weak"]
        while more := [s for s in weak if page.aligned(s, [*covered, *found])]:  # a table's rows, one after the other
            found += more
            weak = [s for s in weak if not any(s is m for m in more)]
        for s in sorted(found, key=lambda s: (s.row, s.start)):
            unit = s.unit.strip("()[],;")
            out.append({
                "page": n, "line": " ".join(page.text[s.row][s.start : s.end]),
                "name": " ".join(t.text for t in s.name).strip(" *•·-–:,;#"), "value": s.value.text.strip("()[],;"), "unit": unit,
                "range": s.ranges[0][0].strip(".,;").strip("()[]") if s.ranges else "",
                "vital": _norm(unit).replace(" ", "") in VITAL_UNITS,
            })
    return out


def check_ranges(table: str, items: list[dict], words_by_page: dict[int, list[Word]]) -> list[Check]:
    """`range_not_as_printed` for each row whose own line prints a range, or several, and none is the one that was read.

    Bounds are compared as numbers, so "4.0 - 5.6" and "(4.0-5.6)" agree. A row with no range, or with one that can't be
    read as numbers, raises nothing; nor does a line that prints none (it may stand in a heading or on the next line)."""
    pages: dict[int, _Page] = {}
    out = []
    for i, r in enumerate(items):
        read = parse_range(r.get("ref_range"))
        words = words_by_page.get(r["page"])
        if read == (None, None) or not words:
            continue
        page = pages.setdefault(r["page"], _Page(words))
        name = r["analyte"] if table == "lab_results" else _printed_name(r)
        printed = [bounds for s in page.holding(name, r["value"]) for _text, bounds in s.ranges]
        if printed and read not in printed:
            out.append(Check(table, i, r["page"], RANGE_DIFFERS))
    return out


def masked(lines: list[dict], scrub) -> list[dict]:
    """The lines as they may be kept and shown: masked like any text of the page, and one an identifier survives in by its page alone."""
    out = []
    for found in lines:
        kept = {k: scrub(v) if isinstance(v, str) else v for k, v in found.items()}
        texts = [v for v in kept.values() if isinstance(v, str)]
        out.append({"page": found["page"]} if any(scrub.survivors(t, free_text=True) for t in texts) else kept)
    return out
