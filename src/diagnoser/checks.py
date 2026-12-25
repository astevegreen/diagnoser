"""Checks on a transcribed lab row against the page's own words (PLAN §6 M1.2, §7 Extraction).

The words come from the PDF's text layer (digital pages) or from the local
OCR engine (scans); both are `ocr.Word`s with boxes. For each lab row the
transcriber returned:

- **same row:** the test name and its value must sit on one printed row. When
  several rows hold the name ("Hemoglobin A1c", then "Hemoglobin"), its row is
  the one with the fewest other words before a result. The value must be the
  first result after the name; one found later on the row is
  `value_not_first_on_row` (a cumulative report's earlier result, or the
  neighbouring test's on a two-column line), unless another transcribed row
  of that name on the page holds the first result: a cumulative table read one
  row per date column then highlights only the columns that match nothing.
  A value found on another test's
  row is `value_from_other_row` (AST and ALT swapped); one found nowhere is
  `value_not_on_row`. A comparator printed as its own word ("< 0.5") belongs
  to the number after it, and a result without digits never matches inside a
  negated phrase ("Detected" in "Not Detected").
- **reference bound:** a value that is one of the row's reference-range
  bounds, not its result, is `value_is_ref_bound`.
- **unit:** a transcribed unit that the test's row doesn't print is
  `unit_not_on_row` (mg/L read as mg/dL). Units match whatever their case,
  µ, μ or u, spacing and brackets, and as synonyms where the unit table
  converts them alike (U/L and IU/L, K/uL and x10^3/uL). A row that prints no
  unit (a cumulative table with the unit in its header) raises nothing.
- **flags against ranges:** the value is compared with the bounds;
  `flag_disagrees` when a printed flag says otherwise, `out_of_range` when
  there is no printed flag but the value falls outside (a trigger for review,
  not a judgement). A printed H on a value equal to a strict `<` bound agrees.
  A value whose unit differs from the one printed in its range isn't compared
  (the bounds are in another scale): `unit_differs_from_range` says so.

`check_measurements` and `check_measurement_flags` do the same for the rows of
`measurements`, whose values carry a sign. `check_events`, at the end, looks for a
vaccination or a procedure read as given or done when the page says otherwise, and
`check_family` for a relative's illness read as there when the page says no.
`check_skin_allergies` looks for an allergy that is only a skin test's result, and
`check_homes` for a result in the wrong one of the two lists. `check_dates` compares each
row's date with the dates the document prints, and doubts them all when it prints days first.

A check names the row by table, index, page and kind, never by value, so
check lists can be printed as counts and shown on the page.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date

from diagnoser import family, ideas, scrub
from diagnoser.dates import _DOB_RE, _LABELLED, date_precision, is_ahead, is_iso_day, read_event_date
from diagnoser.measurements import SKIN, is_control, is_lab_result, is_test_result
from diagnoser.normalize import UNITS, unit_key
from diagnoser.ocr import Word

# A number as labs print it: "250,000" and "1,234.5" group thousands; "0,98" and "0,125" have a decimal comma; ".62" is 0.62.
_THOUSANDS = r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?"
_BODY = rf"{_THOUSANDS}|\d+(?:[.,]\d+)?|\.\d+"
_NUM = re.compile(rf"[<>≤≥]?(?:{_BODY})")
_PUNCT = ".,:;"
# A date or a time, in the shapes notes are written in; never a result. A date's parts share one separator, so a range
# such as "0.0-200" isn't one, and a time never starts "1:", which is a titer ("1:40").
_DATE = re.compile(
    r"\(?(?:\d{4}([-/.])\d{1,2}\1\d{1,2}|\d{1,2}([-/.])\d{1,2}\2\d{2,4}|\d{1,2}/\d{4}|(?!1:)\d{1,2}:\d{2}(?::\d{2})?(?:am|pm)?)\)?[.,;:]?",
    re.IGNORECASE,
)

# The units a range may end in: "%", "mg/dL", "fL", "/HPF", "x10^3/uL". Any other ending ("fasting", "deficient", "M",
# "male/adult") may make the range conditional, and a bare number ("450 103/uL", a flattened 10^3) its scale: not read.
_TIMES = r"(?:[x×]\s*)?10(?:\^|\*|e)\d+"
_OF = (rf"(?:{_TIMES}|(?:mc|[munpfdkµμ])?(?:g|mol|iu|u|eq|osm|l)|k|m|thou(?:s(?:and)?)?|mill(?:ion)?|cells|"
       r"(?:log\s+)?copies|cfu|mm|units?|eu|kua|[wr]bc)")
_PER = r"(?:[dcmunfµμ]?l|mm3|cumm|hpf|lpf|hr?|24\s*h(?:rs?)?|min|sec|d(?:ay)?|[mk]?g|m?mol|1\.73(?:\s*(?:m(?:\^?2|²)|sq\.?\s*m))?)"
_UNIT = (rf"(?:%(?:\s*(?:of\s+)?(?:total\s+)?(?:hgb|hb|hemoglobin))?|fl|pg|sec(?:onds?)?|mm\s?hg|ratio|index|units?|u|ai|[gma]pl|s/co|{_TIMES}|"
         rf"{_OF}?(?:/{_PER})+(?:\s+(?:creat(?:inine)?|cr|feu|ddu))?)")
_WHOLE = rf"((?:{_BODY})(?![.,]?\d))"
_END = rf"(?:[)\]]?(?:\s+|(?!\d))({_UNIT}))?(?:\s*[(\[]?calc(?:ulated)?)?"
_BETWEEN = re.compile(rf"{_WHOLE}\s*[-–]\s*{_WHOLE}{_END}", re.IGNORECASE)
_BEYOND = re.compile(rf"[<>≤≥]\s*(?:(?:/?\s*=|or\s*=|or\s+equal\s+to)\s*)?{_WHOLE}{_END}", re.IGNORECASE)
_SPACED = re.compile(r"(?<![\d.,])\d{1,3}(?:\s(?!10)\d{3})+(?!\d)")  # "150 000", but not "450 103"


@dataclass(frozen=True)
class Check:
    table: str
    index: int
    page: int  # 0 for a row of a text document, which cites `line` instead
    kind: str
    line: int | None = None

    def as_dict(self) -> dict:
        return {"table": self.table, "index": self.index, "page": self.page, "kind": self.kind} | (
            {"line": self.line} if self.line is not None else {}
        )


MAX_SKEW = 10.0  # degrees; a page's skew is corrected up to this much
_SKEW_AGREE = 1.5  # degrees from the median within which a line's angle agrees with it
_SKEW_MIN_WORDS = 3  # words with a known line angle needed before a skew is read


def page_skew(words: list[Word]) -> float:
    """The page's skew in degrees, from the angles of the lines the OCR engine read its words on: their median,
    weighted by words and clamped to ±`MAX_SKEW`. 0.0 when too few words carry an angle (a text layer carries none),
    or when the angles don't agree (half the words or fewer lie within `_SKEW_AGREE` of the median)."""
    angles = sorted(w.angle for w in words if w.angle is not None)
    if len(angles) < _SKEW_MIN_WORDS:
        return 0.0
    n = len(angles)
    median = angles[n // 2] if n % 2 else (angles[n // 2 - 1] + angles[n // 2]) / 2
    if 2 * sum(abs(a - median) <= _SKEW_AGREE for a in angles) <= n:
        return 0.0
    return max(-MAX_SKEW, min(MAX_SKEW, median))


def _deskewed(box: tuple[float, float, float, float], deg: float) -> tuple[float, float, float, float]:
    """The upright box of a word tilted `deg` (around its tilted quad), turned level about the page's origin: its
    centre rotated back, its own width and height recovered from the box."""
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    lx, ly = cx * c + cy * s, cy * c - cx * s
    # A w x h box around a W x H quad tilted by deg: w = W cos + H |sin|, h = W |sin| + H cos.
    d = c * c - s * s
    width = max((w * c - h * abs(s)) / d, w * 0.5)
    height = max((h * c - w * abs(s)) / d, h * 0.25)  # a box too thin for the tilt: keep a sliver of its own height
    return (lx - width / 2, ly - height / 2, lx + width / 2, ly + height / 2)


def rows(words: list[Word]) -> list[list[Word]]:
    """Words grouped into printed rows by vertical overlap, each row left to right, rows top to bottom.

    On a crooked scan (ING-14) the words are first turned level by the page's skew (`page_skew`), so a row that drifts
    down across the page isn't joined to the next one. A page with no skew to read is grouped as it is.
    """
    deg = page_skew(words)
    boxes = {id(w): _deskewed(w.box, deg) for w in words} if deg else {id(w): w.box for w in words}
    out: list[list[Word]] = []
    for w in sorted(words, key=lambda w: ((boxes[id(w)][1] + boxes[id(w)][3]) / 2, boxes[id(w)][0])):
        box = boxes[id(w)]
        mid = (box[1] + box[3]) / 2
        if out:
            last = out[-1]
            top = min(boxes[id(x)][1] for x in last)
            bottom = max(boxes[id(x)][3] for x in last)
            if top <= mid <= bottom:
                last.append(w)
                continue
        out.append([w])
    return [sorted(r, key=lambda w: boxes[id(w)][0]) for r in out]


def _norm(token: str) -> str:
    bare = token.rstrip(_PUNCT)
    return (bare if re.match(r"\.\d+(?![\d.,])", bare) else bare.lstrip(_PUNCT)).casefold()  # ".62" keeps its point


def to_number(text: str | None) -> float | None:
    if not text:
        return None
    # US-format labs: "1,500" is read as thousands, never as a decimal comma (that is "1,5").
    squeezed = text.replace(" ", "")
    m = _NUM.fullmatch(squeezed.lstrip("=")) or _NUM.search(squeezed)  # the whole text first: "12,3456" is 12.3456
    if not m:
        return None
    body = m.group().lstrip("<>≤≥")
    digits = body.replace(",", "") if re.fullmatch(_THOUSANDS, body) else body.replace(",", ".")
    try:
        return float(digits)
    except ValueError:
        return None


def is_number(text: str | None) -> bool:
    """The whole text is one number, with an optional comparator: `5.4`, `<0.5`, `250,000`."""
    return bool(re.fullmatch(rf"\s*(?:<=|>=|[<>≤≥])?\s*(?:{_BODY})\s*", text or ""))


def comparator(text: str | None) -> str | None:
    t = (text or "").strip()
    for sign in ("<=", ">=", "≤", "≥", "<", ">"):
        if t.startswith(sign):
            return {"≤": "<=", "≥": ">="}.get(sign, sign)
    return None


def _clean_range(text: str | None) -> str:
    t = re.sub(r"\s+", " ", text or "").strip().rstrip(".").strip("()[]").strip()
    t = re.sub(r" ?/ ?", "/", t)
    return _SPACED.sub(lambda m: re.sub(r"\s", "", m[0]), t)


def parse_range(text: str | None) -> tuple[float | None, float | None]:
    """`4.0-5.6` and `4.0-5.6 %` -> (4.0, 5.6); `<100` -> (None, 100); `>60` -> (60, None)."""
    t = _clean_range(text)
    if re.search(r"(?<![\d.,])(?:\d+,\d\d?|0,\d+)(?![\d,])", t) and re.search(rf"(?<![\d.,])(?:{_THOUSANDS})(?!\d)", t):
        return None, None  # "0,500-1,000": a decimal comma beside a number that looks like thousands
    if t[:1] and t[0] in "<>≤≥":
        m = _BEYOND.fullmatch(t)
        bound = to_number(m.group(1)) if m else None
        return (None, bound) if t[0] in "<≤" else (bound, None)
    m = _BETWEEN.fullmatch(t)
    low, high = (to_number(m.group(1)), to_number(m.group(2))) if m else (None, None)
    return (low, high) if m and low <= high else (None, None)


def range_unit(text: str | None) -> str | None:
    t = _clean_range(text)
    m = (_BEYOND if t[:1] in "<>≤≥" else _BETWEEN).fullmatch(t)
    return m.group(len(m.groups())) if m else None


def _unit_canon(u: str | None) -> str:
    """One spelling per unit: case, µ/μ/u, mcg/ug, spaces and brackets dropped; `Units/L` is `u/l`, `seconds` is `sec`."""
    s = re.sub(r"[()\[\]{}]", "", unit_key(u)).strip(_PUNCT)
    if s.startswith("%"):
        return "%"  # "% of total Hgb"
    s = re.sub(r"^units?(?=/|$)", "u", s)
    return {"s": "sec", "secs": "sec", "second": "sec", "seconds": "sec"}.get(s, s)


# Each unit-table entry's factors under the one spelling: two units the table converts alike are one unit. Not the IgE tests':
# their kU/L is the international unit, while an antibody's is the assay's own, so the two stay apart on the page check.
_FACTORS = [{_unit_canon(k): f for k, f in factors.items()} for _, factors in UNITS.values() if "ku/l" not in factors]


def same_unit(a: str | None, b: str | None) -> bool:
    """`mg/dL` and `MG/DL`, `uIU/mL` and `µIU/mL`, or two units every unit-table entry holding both converts alike."""
    ka, kb = _unit_canon(a), _unit_canon(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    shared = [t for t in _FACTORS if ka in t and kb in t]
    return bool(shared) and all(t[ka] == t[kb] for t in shared)


_UNIT_WORD = re.compile(_UNIT, re.IGNORECASE)
_LEADING = re.compile(rf"^[<>≤≥]?(?:{_BODY})(?:[-–](?:{_BODY}))?")  # "112mg/dL", "0.0-3.0mg/L": the number before a unit
_FLAT_POWER = re.compile(r"^(x?10)(\d{1,2})(/.+)$", re.IGNORECASE)  # "103/uL", "10 3/uL": 10^3/uL with its superscript flattened


def _unit_spots(words: list[str]) -> tuple[bool, set[str]]:
    """Whether the words print a unit, and each spelling a unit could have there: a word or a run of up to three
    ("mm Hg", "x10^3 /uL"), without its brackets or a number stuck before it; a flattened power ("103/uL") reads as one."""
    bare = [re.sub(r"[()\[\]]", "", w) for w in words]
    printed, spots = False, set()
    for i in range(len(bare)):
        for n in range(1, min(3, len(bare) - i) + 1):
            run = "".join(bare[i : i + n])
            for s in {run, _LEADING.sub("", run), _FLAT_POWER.sub(r"\1^\2\3", run)} - {""}:
                spots.add(s)
                printed = printed or (n == 1 and bool(_UNIT_WORD.fullmatch(s)))
    return printed, spots


def _unit_on_row(unit: str, spots: set[str]) -> bool:
    """The unit is one of the spots; a bare "U" or "Units" printed on the row stands for any unit counted in U (U/L, IU/mL)."""
    counted_in_u = bool(re.match(r"i?u(?:/|$)", _unit_canon(unit)))
    return any(same_unit(unit, s) or (counted_in_u and _unit_canon(s) == "u") for s in spots)


def _on_strict_bound(lab: dict, low: float | None, high: float | None, flag: str) -> bool:
    """The value is the bound itself and the range excludes it: 150 flagged H against `<150`, 60 flagged L against `>60`."""
    sign, bound = ("<", high) if flag == "H" else (">", low)
    strict = re.match(rf"[\s(\[]*{sign}(?!\s*(?:/?\s*=|or\b))", lab.get("ref_range") or "", re.IGNORECASE)
    return bool(strict) and comparator(lab["value"]) is None and to_number(lab["value"]) == bound


@dataclass
class _Row:
    words: list[str]  # normalized tokens
    results: list[str]  # tokens outside parentheses that hold a number
    bounds: list[float]  # numbers inside the row's reference range
    raw: list[str] = ()  # original word texts, aligned with `words`


_SIGNS = {"<": "<", ">": ">", "≤": "≤", "≥": "≥", "<=": "≤", ">=": "≥"}


def _join_spaced(tokens: list[str]) -> list[str]:
    """`4.0 - 5.6` printed as three words becomes one range token, `4.0-5.6`; `< 0.5` becomes `<0.5`."""
    out: list[str] = []
    for t in tokens:
        if out and out[-1] in _SIGNS and re.match(rf"(?:{_BODY})", t):
            out[-1] = _SIGNS[out[-1]] + t
        elif len(out) >= 2 and out[-1] in ("-", "–") and _NUM.search(out[-2]) and _NUM.search(t):
            dash = out.pop()
            out[-1] = out[-1] + dash + t
        else:
            out.append(t)
    return out


# A whole token: a number, maybe with a flag or a unit stuck on ("112h", "5.4%", "112mg/dl"),
# but not a digit inside a name: "a1c" and "b12" start with letters.
_RESULT = re.compile(rf"[<>≤≥]?(?:{_BODY})(?:[hl*]|[a-zµ%/][a-zµ%/0-9.^]*)?")


def _classify(tokens: list[str]) -> tuple[list[str], list[float]]:
    """The result tokens, in order, and the reference-range bounds among normalized tokens."""
    results, bounds = [], []
    for t in _join_spaced(tokens):
        if t.startswith("(") or t.endswith(")") or re.search(r"\d[-–]\.?\d", t):
            lo, hi = parse_range(t)
            bounds += [b for b in (lo, hi) if b is not None]
        elif _RESULT.fullmatch(t):  # not a digit inside a name, as in A1c or B12
            results.append(t)
    return results, bounds


def _split(row: list[Word]) -> _Row:
    tokens = [_norm(w.text) for w in row]
    results, bounds = _classify(tokens)
    return _Row(tokens, results, bounds, [w.text for w in row])


def _find_name(name: str, parsed: list[_Row]) -> tuple[int, int, int] | None:
    """The row the name is printed on, and where on it the name starts and ends: of several rows, one with a result, a
    comma-qualified match before an unqualified longer name, and the fewest other words before it."""
    want = [_norm(t) for t in name.split()]
    if not want:
        return None
    found: list[tuple[bool, bool, int, int, int]] = []
    for i, r in enumerate(parsed):
        for j in range(len(r.words) - len(want) + 1):
            if r.words[j : j + len(want)] == want:
                rest = r.words[:j] + r.words[j + len(want) :]  # a number in the name ("CA 125") isn't the result
                first = next((k for k, t in enumerate(rest) if t in r.results), None)  # None: a heading, or a text result
                comma_after = bool(r.raw) and r.raw[j + len(want) - 1].endswith(",")
                found.append((first is None, not comma_after, sum(any(c.isalpha() for c in t) for t in rest[:first]), i, j))
                break
    if not found:
        return None
    *_, i, j = min(found)
    return i, j, j + len(want)


def _same_value(a: str, b: str) -> bool:
    if _norm(a) == _norm(b):
        return True
    na, nb = to_number(a), to_number(b)
    return na is not None and na == nb and comparator(a) == comparator(b)


_NEGATORS = {"not", "non", "no", "none"}


def _negated(words: list[str], j: int) -> bool:
    """The word before position `j` negates what follows: "Not Detected", "Non Reactive", "None Seen", "Negative for"."""
    return (j >= 1 and words[j - 1].rstrip("-") in _NEGATORS) or (j >= 2 and words[j - 2 : j] == ["negative", "for"])


def _has_phrase(words: list[str], phrase: list[str], start: int = 0, stop: int | None = None) -> bool:
    """`phrase` is in `words` at or after `start` (and begins before `stop`), not where a negator before it turns it around."""
    last = len(words) - len(phrase) + 1
    return bool(phrase) and any(
        words[j : j + len(phrase)] == phrase and not _negated(words, j) for j in range(start, last if stop is None else min(stop, last))
    )


def _next_name(words: list[str], start: int, names: list[list[str]], said: list[str]) -> int:
    """Where another row's test name next starts at or after `start`: a text result is looked for only before it.
    A name that is part of the result itself doesn't end the search. len(words) when there is none."""
    def inside(name: list[str], seq: list[str]) -> bool:
        return any(seq[k : k + len(name)] == name for k in range(len(seq) - len(name) + 1))

    ends = [n for n in names if n and not inside(n, said)]
    return next((j for j in range(start, len(words)) if any(words[j : j + len(n)] == n for n in ends)), len(words))


def _is_separate_bound(row: _Row, num: float, low: float | None, high: float | None, same_num_rows: int) -> bool:
    """Whether `num` is a reference bound printed in its own column (not in `row.bounds`) rather than a result.

    When both bounds are given, both must appear among the row's non-date numeric tokens (a range from a footnote
    or another line isn't a separate bound column). Repeating `num` more times than the transcribed rows claiming it
    shows the value sits in both a result column and a bound column.
    """
    if row.bounds or num not in (low, high):
        return False
    nums = [to_number(t) for t in row.results if not _DATE.fullmatch(t)]
    if low is not None and high is not None and not (low in nums and high in nums):
        return False
    return sum(1 for n in nums if n == num) <= same_num_rows


def check_lab_rows(lab_rows: list[dict], words_by_page: dict[int, list[Word]]) -> list[Check]:
    """Same-row and reference-bound checks for transcribed rows (`analyte`, `value`, `page`).

    On a multi-date cumulative row, a value equal to a reference bound that also sits in a result column is not
    flagged as `value_is_ref_bound` once a transcribed row holds the printed row's first result.
    """
    found: list[Check] = []
    parsed_pages = {p: [_split(r) for r in rows(ws)] for p, ws in words_by_page.items()}
    located: list[tuple[int, int, int] | None] = []
    row_num_counts: dict[tuple[int, int, int, float], int] = {}
    for lab in lab_rows:
        parsed = parsed_pages.get(lab["page"])
        at = _find_name(lab["analyte"], parsed) if parsed else None
        located.append(at)
        if at is not None and re.search(r"\d", lab["value"]):
            num = to_number(lab["value"])
            if num is not None:
                key = (lab["page"], at[0], at[1], num)
                row_num_counts[key] = row_num_counts.get(key, 0) + 1
    # Where a transcribed row holds its name's first result, and the later-on-the-row checks waiting on that:
    # (page, printed row, name's position) for each, so a cumulative table's older columns raise nothing.
    holds_first: set[tuple[int, int, int]] = set()
    later: dict[int, tuple[int, int, int]] = {}
    for i, lab in enumerate(lab_rows):
        page = lab["page"]
        parsed = parsed_pages.get(page)
        if not parsed:
            found.append(Check("lab_results", i, page, "page_has_no_words"))
            continue
        at = located[i]
        if at is None:
            found.append(Check("lab_results", i, page, "test_name_not_on_page"))
            continue
        at, start, end = at
        row = parsed[at]
        unit = (lab.get("unit") or "").strip()
        if unit:
            printed, spots = _unit_spots(row.words[:start] + row.words[end:])
            if printed and not _unit_on_row(unit, spots):
                found.append(Check("lab_results", i, page, "unit_not_on_row"))
        value = lab["value"]
        if not re.search(r"\d", value):
            said = [_norm(w) for w in value.split()]
            names = [[_norm(w) for w in o["analyte"].split()] for o in lab_rows if o["page"] == page]
            own = [_norm(w) for w in lab["analyte"].split()]
            stop = _next_name(row.words, end, [n for n in names if n != own], said)
            if not _has_phrase(row.words, said, end, stop):  # after the name, as on the text route
                found.append(Check("lab_results", i, page, "value_not_on_row"))
            continue
        num = to_number(value)
        same_num_rows = row_num_counts.get((page, at, start, num), 0) if num is not None else 0
        low, high = parse_range(lab.get("ref_range"))
        before, after = _classify(row.words[:start])[0], _classify(row.words[end:])[0]
        row_results = [t for t in before + after if not _DATE.fullmatch(t)]
        # The first result after the name; with none after, the nearest before. A date or time printed there isn't one.
        first = ([t for t in after if not _DATE.fullmatch(t)] or [t for t in before[::-1] if not _DATE.fullmatch(t)] or [None])[0]
        if first is not None and _same_value(value, first):
            holds_first.add((page, at, start))
            if num is not None and _is_separate_bound(row, num, low, high, same_num_rows):
                found.append(Check("lab_results", i, page, "value_is_ref_bound"))
            continue
        if any(_same_value(value, t) for t in row_results):
            # Later on its own row: a bound printed in its own column, or another result (an earlier draw, the next test).
            bound = num is not None and _is_separate_bound(row, num, low, high, same_num_rows)
            if not bound:
                later[len(found)] = (page, at, start)
            found.append(Check("lab_results", i, page, "value_is_ref_bound" if bound else "value_not_first_on_row"))
        elif num is not None and (
            num in row.bounds
            or (num in (low, high) and any(to_number(t) == num and comparator(t) is not None for t in row_results))
        ):
            found.append(Check("lab_results", i, page, "value_is_ref_bound"))
        elif any(any(_same_value(value, t) for t in r.results) for k, r in enumerate(parsed) if k != at):
            found.append(Check("lab_results", i, page, "value_from_other_row"))
        else:
            found.append(Check("lab_results", i, page, "value_not_on_row"))
    return [c for n, c in enumerate(found) if later.get(n) not in holds_first]


def range_flag(value: str | None, low: float | None, high: float | None) -> str | None:
    """H or L when the value falls outside the bounds; None inside, or when it can't tell."""
    return outside(to_number(value), comparator(value), low, high) if is_number(value) else None


def outside(num: float, comp: str | None, low: float | None, high: float | None) -> str | None:
    """H or L when a result of `num`, with its comparator, must be outside the bounds; None inside, or when it can't tell."""
    if comp in (">", ">="):  # the result is at least num: only ever provably high
        return "H" if high is not None and (num > high or (num == high and comp == ">")) else None
    if comp in ("<", "<="):  # the result is at most num: only ever provably low
        return "L" if low is not None and (num <= low if comp == "<" else num < low) else None
    if comp:  # a FHIR comparator this code doesn't know
        return None
    if high is not None and num > high:
        return "H"
    if low is not None and num < low:
        return "L"
    return None


def check_flags(lab_rows: list[dict]) -> list[Check]:
    """Printed flags against the ranges, only where the value and at least one bound could be read."""
    found = []
    for i, lab in enumerate(lab_rows):
        low, high = parse_range(lab.get("ref_range"))
        if not is_number(lab.get("value")) or (low is None and high is None):
            continue
        vu, ru = lab.get("unit") or lab.get("unit_raw"), range_unit(lab.get("ref_range"))
        if _unit_canon(vu) and _unit_canon(ru) and not same_unit(vu, ru):
            found.append(Check("lab_results", i, lab["page"], "unit_differs_from_range"))  # bounds in another scale
            continue
        expect = range_flag(lab.get("value"), low, high)
        printed = (lab.get("flag") or "").strip().upper()[:1] or None
        if printed in ("H", "L") and printed != expect and not _on_strict_bound(lab, low, high, printed):
            found.append(Check("lab_results", i, lab["page"], "flag_disagrees"))
        elif printed is None and expect:
            found.append(Check("lab_results", i, lab["page"], "out_of_range"))
    return found


# ---- measurements (measurements.py) -----------------------------------------------------
#
# A T-score is negative as often as not, and the lab rows' readers above drop a minus sign. These keep it, whether
# it is printed as a hyphen, a dash or a real minus sign.

# Hyphen-minus, minus sign, en dash, hyphen, non-breaking hyphen, figure dash. It goes first in a character class: after
# another character its hyphen would make a range that takes in the digits.
_MINUS = "-\u2212\u2013\u2010\u2011\u2012"
_SIGNED = rf"[{_MINUS}+]?\s?(?:{_BODY})(?![.,]?\d)"
_SIGNED_VALUE = re.compile(rf"\s*(<=|>=|[<>≤≥])?\s*([{_MINUS}+])?\s?({_BODY})\s*")
_SIGNED_BETWEEN = re.compile(rf"({_SIGNED})\s*(?:to|[{_MINUS}])\s*({_SIGNED}){_END}", re.IGNORECASE)
_SIGNED_BEYOND = re.compile(rf"([<>≤≥]=?)\s*({_SIGNED}){_END}", re.IGNORECASE)


def signed_number(text: str | None) -> float | None:
    """`-1.5`, `−1.5` and `<-2.5` with their sign; None when the text isn't one number with an optional comparator."""
    m = _SIGNED_VALUE.fullmatch(text or "")
    if not m:
        return None
    num = to_number(m.group(3))
    return -num if num is not None and m.group(2) and m.group(2) != "+" else num


def signed_range(text: str | None) -> tuple[float | None, float | None]:
    """A printed range's bounds as the lab rows read them (`parse_range`), and also with signs: `> -1.0` is
    (-1.0, None), `-2.5 to -1.0` is (-2.5, -1.0). A range in words gives no bounds; its text is kept."""
    low, high = parse_range(text)
    if low is not None or high is not None:
        return low, high
    t = _clean_range(text)
    m = _SIGNED_BEYOND.fullmatch(t)
    if m:
        bound = signed_number(m.group(2))
        return (None, bound) if m.group(1)[0] in "<≤" else (bound, None)
    m = _SIGNED_BETWEEN.fullmatch(t)
    low, high = (signed_number(m.group(1)), signed_number(m.group(2))) if m else (None, None)
    return (low, high) if low is not None and high is not None and low <= high else (None, None)


def measured_fields(value: str | None, ref_range: str | None) -> dict:
    """The parsed columns of a row's printed value and range: number, comparator or text, and the two bounds."""
    num = signed_number(value)
    low, high = signed_range(ref_range)
    return {
        "comparator": comparator(value) if num is not None else None,
        "value_raw": value,
        "value_num": num,
        "value_text": None if num is not None else value,
        "ref_low": low,
        "ref_high": high,
        "ref_text": ref_range,
    }


# A token holding a measured value: a signed number, maybe with a comparator before it and a flag or a unit stuck on.
_MEASURED = re.compile(rf"((?:<=|>=|[<>≤≥])?[{_MINUS}+]?(?:{_BODY}))(?:[hl*]|[a-zµ%/²³][a-zµ%/0-9.^²³]*)?")
_SCORE = re.compile(r"\b[tz]\b.{0,3}\bscore|\bscore\b", re.IGNORECASE)  # where a lost minus sign changes the result


def _bare(text: str) -> str:
    return re.sub(r"[^\w%.]", "", text.casefold()).strip(".")


def _spans(words: list[str], phrase: str | None) -> list[tuple[int, int]]:
    """Where `phrase` stands in a row, as (start, end): words are joined first, so `L1 - L4` finds `L1–L4`."""
    want = "".join(_bare(w) for w in (phrase or "").split())
    if not want:
        return []
    bare = [_bare(w) for w in words]
    out = []
    for i, first in enumerate(bare):
        if not first:
            continue
        got, j = "", i
        while j < len(bare) and len(got) < len(want):
            got += bare[j]
            j += 1
        if got == want:
            out.append((i, j))
    return out


def _value_spots(words: list[str], value: str, name: str) -> list[int]:
    """The positions in a row that print `value`, its sign included. A dash printed apart from its number may be a minus
    or a dash, so both readings match, except on a score, where it is read as the minus it nearly always is."""
    num, comp, out = signed_number(value), comparator(value), []
    if _PAIR.fullmatch(value):
        return _pair_spots(words, value)
    if num is None and _GRADE.fullmatch(value):
        return _grade_spots(words, value)
    if num is None:
        phrase = _spans(words, value)
        return [i for i, _ in phrase if not _negated([_norm(w) for w in words], i)]
    for i, w in enumerate(words):
        m = _MEASURED.fullmatch(_norm(w.strip("()[]")))
        if not m or _DATE.fullmatch(_norm(w)):
            continue
        got, sign = signed_number(m.group(1)), comparator(m.group(1))
        before = words[i - 1].strip() if i else ""
        if sign is None and before in ("<", ">", "≤", "≥", "<=", ">="):
            sign, before = comparator(before), words[i - 2].strip() if i > 1 else ""
        if sign != comp or got is None:
            continue
        if len(before) == 1 and before in _MINUS and m.group(1)[0] not in "+" + _MINUS:
            if got == -num or (got == num and not _SCORE.search(name)):
                out.append(i)
        elif got == num:
            out.append(i)
    return out


# A grade made of signs, as a skin test's `2+`, `+++`, `+/-` or `?+`. `_bare` drops its signs, so it is compared whole: 2+ isn't 2.
_GRADE_SIGNS = rf"\s\d?()/+±{re.escape(_MINUS)}"
_GRADE = re.compile(rf"(?=.*[+±]|\D*$)[{_GRADE_SIGNS}]*[+±{re.escape(_MINUS)}][{_GRADE_SIGNS}]*")


def _grade_spots(words: list[str], value: str) -> list[int]:
    """The positions in a row that print a grade, every sign of it, and nothing stuck to it."""
    def signs(text: str) -> str:
        return re.sub(rf"[{re.escape(_MINUS)}]", "-", "".join(text.split())).strip(",;:")

    want, got = signs(value), [signs(w) for w in words]
    out = []
    for i, first in enumerate(got):
        run, j = first, i + 1
        while first and j < len(got) and len(run) < len(want):
            run, j = run + got[j], j + 1
        if first and run in (want, f"({want})"):
            out.append(i)
    return out


# A value printed as two numbers with a slash, `128/82`: a blood pressure (measurements.py splits it after this check).
_PAIR = re.compile(r"\s*([0-9]{2,3})\s*/\s*([0-9]{2,3})\s*(?:mm\s*\[?Hg\]?)?\s*", re.IGNORECASE)


def _pair_spots(words: list[str], value: str) -> list[int]:
    """The positions in a row that print both numbers of a pair with their slash and nothing more: a third number after
    another slash, a date or a comparator before it makes it something else."""
    top, bottom = _PAIR.fullmatch(value).groups()
    text = " ".join(words)
    found = re.finditer(rf"(?<![0-9/.,]){top}\s*/\s*{bottom}(?![0-9]|[.,][0-9]|\s*/)", text)
    return [text[: m.start()].count(" ") for m in found if text[: m.start()].rstrip()[-1:] not in {"<", ">", "≤", "≥", "=", "/"}]


def _column(row: list[Word], start: int, end: int) -> float:
    return (row[start].box[0] + row[end - 1].box[2]) / 2


def _printed_name(m: dict) -> str:
    """A measurement's name without the unit a heading prints after it, `BMD (g/cm²)`."""
    return re.sub(r"\s*[(\[][^()\[\]]*[)\]]\s*$", "", m["name"]) or m["name"]


def check_measurements(items: list[dict], words_by_page: dict[int, list[Word]], labs: list[dict] = ()) -> list[Check]:
    """The checks of each measurement (`name`, `site`, `value`, `page`) against its page's words.

    A body scan prints a table whose columns are the measures and whose rows are the sites, or the other way round, or
    one value under or beside its heading. So the value, with its sign, must stand on the printed row that holds the
    name or the site, or right under the name: found elsewhere it is `value_from_other_row`, nowhere
    `value_not_on_row`. In a table with the measures across the top, a value that stands under another transcribed
    measure's heading is `value_from_other_column` (a T-score read as the Z-score). A number that is also a lab result
    of that name is `also_a_lab_result`, so nothing is counted twice."""
    found: list[Check] = []

    def flag(i: int, kind: str) -> None:
        found.append(Check("measurements", i, items[i]["page"], kind))

    pages = {p: rows(ws) for p, ws in words_by_page.items()}
    texts = {p: [[w.text for w in r] for r in rs] for p, rs in pages.items()}
    twice = {(r["page"], _bare(r["analyte"]), signed_number(r["value"])): r for r in labs}
    for i, m in enumerate(items):
        printed, words = pages.get(m["page"]), texts.get(m["page"])
        if not printed:
            flag(i, "page_has_no_words")
            continue
        value, name = m["value"], _printed_name(m)
        if signed_number(value) is not None and same_result(m, twice.get((m["page"], _bare(m["name"]), signed_number(value)))):
            flag(i, "also_a_lab_result")
        named = {n: spans for n, r in enumerate(words) if (spans := _spans(r, name) or _spans(r, m["name"]))}
        sited = {n for n, r in enumerate(words) if _spans(r, m.get("site"))}
        on_page = {_bare(w) for r in words for w in r}
        if not named and not all(_bare(t) in on_page for t in name.split() if _bare(t)):
            flag(i, "test_name_not_on_page")  # a heading broken over two lines still has all its words on the page
            continue
        unit = _bare_unit(m.get("unit"))
        if unit and unit not in _bare_unit("".join(w for r in words for w in r)):
            flag(i, "unit_not_on_row")
        spots = {n: at for n, r in enumerate(words) if (at := _value_spots(r, value, name))}
        beside = {n for n in spots if n in named or n in sited}
        under = {n for n in spots if n - 1 in named and (m.get("kind") == "imaging" or _under(printed, words, n, spots[n], named[n - 1]))}
        if not spots:
            flag(i, "value_not_on_row")
        elif not beside | under and (named or sited):
            flag(i, "value_from_other_row")
        elif not beside & set(named) and not under and _other_column(items, i, name, printed, words, named, beside, spots):
            flag(i, "value_from_other_column")
        elif signed_number(value) is not None:
            low, high = signed_range(m.get("ref_range"))
            best = max((len(spots[n]) for n in beside | under), default=2)
            if signed_number(value) in (low, high) and best == 1 and not _range_apart(words, beside | under, m.get("ref_range")):
                flag(i, "value_is_ref_bound")
    return found


def same_result(m: dict, lab: dict | None) -> bool:
    """Whether a measurement is a lab result of the same name and number given again. A skin test and an IgE of one allergen are
    two tests, which their units tell apart."""
    if lab is None or m.get("kind") != SKIN:
        return lab is not None
    return _bare_unit(m.get("unit")) == _bare_unit(lab.get("unit"))


def check_homes(measured: list[dict], labs: list[dict]) -> list[tuple[str, int, str]]:
    """(table, row, kind) of each result that by its own words belongs in the other list (measurements.py says which goes where)."""
    return [("measurements", i, "belongs_in_labs") for i, m in enumerate(measured) if is_lab_result(m)] + \
        [("lab_results", i, "belongs_in_measurements") for i, r in enumerate(labs) if is_test_result(r)]


# Words that state an allergy, never the name of a test, a clinic or an illness ("allergy skin test", "allergic rhinitis").
_SAYS_ALLERGIC = re.compile(r"\ballergic\s+(?:reactions?\s+)?to\b|\ballerg(?:y|ies)\b(?!\s+(?:results?|reports?|skin|blood|patch|prick|scratch|intradermal|test\w*|panels?|clinic|cent(?:er|re)|extracts?|serum|"
                            r"immunotherapy|evaluation|work|and\s+(?:asthma|immunology)))|\banaphyla\w*", re.IGNORECASE)
# ... unless the clause denies it or only asks: "no history of allergy to", "tested for allergy to".
_NOT_ALLERGIC = re.compile(r"\b(?:no|not|none|never|nor|den(?:y|ies|ied)|without|negative|unlikely|possible|suspect\w*|whether|rule[ds]?\s+out|nkd?a|"
                           r"(?:test\w*|evaluat\w+|assess\w*|screen\w*|refer\w*)\s+for)\b", re.IGNORECASE)
_ALLERGY_WORDS = r"(?:(?:known|drug|food|medication|medicine|environmental|current|patient|reported|other)\s+(?:and\s+|/\s*)?)*"
_ALLERGY_LINE = re.compile(rf"\W*{_ALLERGY_WORDS}allergies\b[^:]{{0,40}}:", re.IGNORECASE)
_ALLERGY_HEADING = re.compile(rf"\W*{_ALLERGY_WORDS}(?:allergies|allergy\s+(?:list|history))(?:\s*(?:and|or|/|&)\s*(?:[\w-]+\s*){{1,3}})?\W*", re.IGNORECASE)
_LIST_ENDS = re.compile(r":\s*$|\b(?:tests?|testing|tested|prick|intradermal|patch|wheal|flare|impression|assessment|results?|controls?)\b", re.IGNORECASE)
_A_RESULT = re.compile(r"\b(?:positive|negative|skin|prick|patch|intradermal|wheal|flare|\d+\s*mm)\b", re.IGNORECASE)
_SKIN_TESTED = re.compile(r"\b(?:skin|prick|patch|intradermal|wheal|sensiti[sz]\w+)\b", re.IGNORECASE)


def _tested_on_skin(substance: str, measured: list[dict]) -> bool:
    """Whether a skin test names this substance: all the words of one are among the other's, so "Cat" is "Cat hair"."""
    want = set(re.findall(r"\w+", substance.casefold()))
    names = [set(re.findall(r"\w+", m["name"].casefold())) for m in measured if m.get("kind") == SKIN and not is_control(SKIN, m["name"], m.get("section"))]
    return bool(want) and any(n and (n <= want or want <= n) for n in names)


def _denied(text: str) -> bool:
    """Whether an allergies line, or a line under that heading, opens with a no: "NKDA", "none known"."""
    return _NOT_ALLERGIC.match(text.lstrip(" :-")) is not None


def _states_allergy(substance: str, lines: list[list[str]]) -> bool:
    """Whether a line says the person is allergic to the substance, or lists it under an allergies heading. An impression such as
    "positive skin tests to cat hair" says neither."""
    listing = False  # below an allergies heading, until the next heading or the test itself
    for n, line in enumerate(lines):
        text = re.sub(r"(?<=\w)-allergic\b", " allergy", " ".join(line), flags=re.IGNORECASE)  # "penicillin-allergic"
        line = text.split()
        if _ALLERGY_HEADING.fullmatch(text):
            listing = True
            continue
        opened = _ALLERGY_LINE.match(text)  # "Allergies: Penicillin, latex,"
        if opened:
            here = not _denied(text[opened.end():])
            listing = here and text.rstrip().endswith(",")
        else:
            here = listing = listing and bool(text.strip()) and not _LIST_ENDS.search(text) and not _denied(text)
        if not _spans(line, substance):
            continue
        if here:
            return True
        if n and re.search(r"\ballerg(?:ic|y|ies)\s+to\s*$", before := " ".join(lines[n - 1]), re.IGNORECASE):  # the sentence runs over two lines
            text = f"{before} {text}"
        for clause in re.split(r"\.(?!\d)|;", text):
            said = _SAYS_ALLERGIC.search(clause)
            if not said or not _spans(clause.split(), substance) or _NOT_ALLERGIC.search(clause) or family.names_relative(clause):
                continue
            if clause[said.end():].lstrip().startswith(":") and _SKIN_TESTED.search(clause):  # "Allergy: positive skin tests to cat hair"
                continue
            # "Seasonal allergies, skin test positive to cat hair": the part naming it speaks of the test alone
            own = [part for part in clause.split(",") if _spans(part.split(), substance)]
            if not own or any(_SAYS_ALLERGIC.search(part) or not _A_RESULT.search(part) for part in own):
                return True
    return False


def printed_lines(words_by_page: dict[int, list[Word]]) -> list[list[str]]:
    return [[w.text for w in line] for ws in words_by_page.values() for line in rows(ws)]


def check_skin_allergies(allergies: list[dict], meds: list[dict], measured: list[dict], lines: list[list[str]]) -> list[tuple[str, int]]:
    """(table, row) of each allergy, and each medication named as one, that a skin test in the document (`lines`, each its
    words) tested and that no line calls an allergy: `allergy_only_tested`. A positive skin test isn't an allergy of the person's unless the document says so."""
    named = [("allergies", i, a["substance"]) for i, a in enumerate(allergies)] + \
        [("med_mentions", i, m["name_raw"]) for i, m in enumerate(meds) if m.get("context") == "allergy"]
    return [(table, i) for table, i, substance in named if _tested_on_skin(substance, measured) and not _states_allergy(substance, lines)]


def _bare_unit(text: str | None) -> str:
    return re.sub(r"[\s()\[\]^.]", "", (text or "").casefold()).replace("²", "2").replace("³", "3").replace("μ", "µ")


def _range_apart(words: list[list[str]], on: set[int], ref_range: str | None) -> bool:
    """The range is printed whole beside the value, so a value equal to its bound was read from its own place."""
    return any(_spans(words[n], ref_range) for n in on)


def _under(printed: list[list[Word]], words: list[list[str]], n: int, at: list[int], spans: list[tuple[int, int]]) -> bool:
    """Whether a value stands under one of the name's places on the row above it."""
    return any(printed[n - 1][a].box[0] - 20 <= _column(printed[n], i, i + 1) <= printed[n - 1][b - 1].box[2] + 20 for i in at for a, b in spans)


def _other_column(items, i, name, printed, words, named, beside, spots) -> bool:
    """Whether every place that prints the value on its site's row stands nearer another transcribed measure's heading."""
    above = [n for n in named if beside and n < min(beside)]
    if not above:
        return False
    head = max(above)
    own = [_column(printed[head], a, b) for a, b in named[head]]
    others = [
        _column(printed[head], a, b)
        for o in items
        if o["page"] == items[i]["page"] and _bare(_printed_name(o)) != _bare(name)
        for a, b in _spans(words[head], _printed_name(o))
    ]
    if not others:
        return False
    at = [_column(printed[n], s, s + 1) for n in beside for s in spots[n]]
    return all(min(abs(x - c) for c in others) < min(abs(x - c) for c in own) for x in at)


def check_measurement_flags(items: list[dict]) -> list[Check]:
    """`check_flags` for measurements: signs kept, and only the range the report prints."""
    found = []
    for i, m in enumerate(items):
        num, comp = signed_number(m.get("value")), comparator(m.get("value"))
        low, high = signed_range(m.get("ref_range"))
        if num is None or (low is None and high is None):
            continue
        expect = outside(num, comp, low, high)
        printed = (m.get("flag") or "").strip().upper()[:1] or None
        if printed in ("H", "L") and printed != expect and not (comp is None and num == (high if printed == "H" else low)):
            found.append(Check("measurements", i, m["page"], "flag_disagrees"))
        elif printed is None and expect:
            found.append(Check("measurements", i, m["page"], "out_of_range"))
    return found


# ---- vaccinations and procedures ---------------------------------------------------------
#
# What can go wrong here is saying that something happened: a refused vaccine read as given, a planned procedure read as
# done, a year read as its first of January. Each check only points the owner at the page.

EVENTS = {"immunizations": ("vaccine", "given_at", "given"), "procedures": ("name", "done_at", "done")}  # name, date, happened
_NOT_HAPPENED = re.compile(
    r"\b(?:declin\w*|refus\w*|defer\w*|postpone\w*|cancel\w*|contraindicat\w*|planned|planning|scheduled?|pending|ordered|recommend\w*|consider\w*|"
    r"discuss\w*|offered|no\s+(?:prior|previous)(?!\s+(?:adverse\s+)?reactions?)|not\s+(?:yet\s+)?(?:been\s+)?(?:done|given|performed|administered|received|indicated|needed)|never\s+(?:had|done|given|received))\b", re.IGNORECASE)

_DUE = re.compile(r"\b(?:over)?due\b(?!\s+to\b)", re.IGNORECASE)  # beside a date it may be the next one's: "2019, due 2029"


def check_event_rows(table: str, items: list[dict]) -> list[tuple[int, str]]:
    """What a transcribed vaccination or procedure says on its own: a date it can't have. (The review
    screen itself marks a date that can't be read.)"""
    _, day, happened = EVENTS[table]
    out = []
    for i, r in enumerate(items):
        if not r.get(day):
            continue
        if r["status"] != happened:
            out.append((i, "date_left_out"))
        elif is_ahead(read_event_date(r[day])[0]):
            out.append((i, "date_ahead"))
    return out


def _date_printed(words: list[str], value: str) -> bool:
    """Whether a run of words prints this date, in any spelling that reads the same, with the same precision."""
    want = read_event_date(value)[0]
    if not date_precision(want):
        return True  # the review screen says it can't be read
    words = [w.strip("()[],;:.") for w in words]
    return any(read_event_date(" ".join(words[i : i + n]))[0] == want for i in range(len(words)) for n in (1, 2, 3))


def _event_doubts(table: str, r: dict, near: list[str], place: list[str]) -> list[str]:
    """The checks of one row that happened: `near` are the lines naming it, `place` every word its date may be among."""
    _, day, happened = EVENTS[table]
    if r["status"] != happened:
        return []
    out = ["may_not_have_happened"] if any(_NOT_HAPPENED.search(line) or (not r.get(day) and _DUE.search(line)) for line in near) else []
    if r.get(day) and not _date_printed(place, r[day]):
        out.append("date_not_printed")
    return out


def check_events(table: str, items: list[dict], words_by_page: dict[int, list[Word]]) -> list[Check]:
    """The checks of each vaccination or procedure against its page: its name, words by it that say it didn't happen,
    and its date with the precision printed."""
    found = [Check(table, i, items[i]["page"], kind) for i, kind in check_event_rows(table, items)]
    pages = {p: [[w.text for w in r] for r in rows(ws)] for p, ws in words_by_page.items()}
    for i, r in enumerate(items):
        printed = pages.get(r["page"])
        if not printed:
            found.append(Check(table, i, r["page"], "page_has_no_words"))
            continue
        name = r[EVENTS[table][0]]
        words = [w for line in printed for w in line]
        have = {_bare(w) for w in words}
        if not all(_bare(t) in have for t in name.split() if _bare(t)):
            found.append(Check(table, i, r["page"], "name_not_on_page"))
        near = [" ".join(line) for line in printed if _spans(line, name)]
        found += [Check(table, i, r["page"], kind) for kind in _event_doubts(table, r, near, words)]
    return found


# ---- family history ---------------------------------------------------------------------
#
# What can go wrong here is whose illness it is, and whether anybody has it at all.

_NO_ILLNESS = r"\b(?:no|not|none|nil|never|denies|denied|deny|negative|neg|without|absent|free\s+of|unremarkable|noncontributory)\b"


def check_family_rows(items: list[dict]) -> list[tuple[int, str]]:
    """What a transcribed row says on its own: a relation that can't be read, a date or a year where an age belongs."""
    out = []
    for i, r in enumerate(items):
        if family.relation(r["relation"]) is None:
            out.append((i, "relation_unread"))
        if any(r.get(k) and family.age(r[k]) is None for k in family.AGES):
            out.append((i, "age_left_out"))
    return out


def _family_doubt(r: dict, near: list[str]) -> list[str]:
    """Whether the lines naming the illness say the opposite of its status: "no" beside one said to be there, or no "no" at all."""
    if r["status"] == family.PRESENT and (family.illness(r["condition"]) or ("", family.ABSENT))[1] == family.ABSENT:
        return ["may_be_absent"]
    if not near:
        return []
    if r["status"] == family.ABSENT:
        return [] if any(re.search(_NO_ILLNESS, line, re.IGNORECASE) for line in near) else ["may_be_present"]
    first, last = (r["condition"].split() or [""])[0], (r["condition"].split() or [""])[-1]
    denied = re.compile(_NO_ILLNESS + r".*" + re.escape(first) + "|" + re.escape(last) + r"\W+(?:no|none|nil|neg|negative|denied|denies|absent|not\s+present)\b", re.IGNORECASE)
    return ["may_be_absent"] if all(denied.search(line) for line in near) else []


def check_family(items: list[dict], words_by_page: dict[int, list[Word]]) -> list[Check]:
    """The checks of each family history row against its page: its illness, and a "no" that its status doesn't match."""
    table = "family_history"
    found = [Check(table, i, items[i]["page"], kind) for i, kind in check_family_rows(items)]
    for i, r in enumerate(items):
        printed = [[w.text for w in line] for line in rows(words_by_page.get(r["page"]) or [])]
        if not printed:
            found.append(Check(table, i, r["page"], "page_has_no_words"))
            continue
        have = {_bare(w) for line in printed for w in line}
        if not all(_bare(t) in have for t in r["condition"].split() if _bare(t)):
            found.append(Check(table, i, r["page"], "name_not_on_page"))
        near = [" ".join(line) for line in printed if _spans(line, r["condition"])]
        found += [Check(table, i, r["page"], kind) for kind in _family_doubt(r, near)]
    return found


def check_own_conditions(items: list[dict], words_by_page: dict[int, list[Word]]) -> list[Check]:
    """A condition of the patient's own that the page names only on lines about a relative: `may_be_relatives`."""
    pages = {p: [[w.text for w in line] for line in rows(ws)] for p, ws in words_by_page.items()}
    out = []
    for i, r in enumerate(items):
        near = [" ".join(line) for line in pages.get(r["page"], []) if _spans(line, r["label"])]
        if near and all(family.names_relative(line) for line in near):
            out.append(Check("conditions", i, r["page"], "may_be_relatives"))
    return out


def check_doubts(table: str, items: list[dict], words_by_page: dict[int, list[Word]]) -> list[Check]:
    """Each condition or allergy that the lines of its page naming it leave in doubt (ideas.py)."""
    pages = {p: [" ".join(w.text for w in line) for line in rows(ws)] for p, ws in words_by_page.items()}
    found = ((i, r, ideas.doubt(table, r, pages.get(r["page"], []))) for i, r in enumerate(items))
    return [Check(table, i, r["page"], kind) for i, r, kind in found if kind]


def check_family_line(r: dict, run: str) -> list[str]:
    """`check_family` for one row of a text document, whose cited lines are `run`."""
    return _family_doubt(r, [run])


def check_event_lines(table: str, r: dict, run: str) -> list[str]:
    """`check_events` for one row of a text document, whose cited lines are `run`. Its words are checked as other text is."""
    return _event_doubts(table, r, [run], re.sub(r"[|*_`#~]+", " ", run).split())


# ---- missing results on PDFs and scans --------------------------------------------------
#
# Lines that begin with one of these labels are headers, metadata, or legend bands rather than an unread result row.
_SKIP_ROW_START = re.compile(
    r"^(?:page|dob|date|collected|reported|printed|phone|fax|ref|reference|range|note|comment|"
    r"normal|desirable|borderline|optimal|high|low|male|female|adult|pediatric|trimester|stage|grade|key|legend)\b",
    re.IGNORECASE,
)


def _has_comparator(token: str) -> bool:
    return bool(re.match(r"^[<>≤≥]", token))


def _unread_on_row(r: _Row) -> bool:
    """Whether an uncovered printed row looks like a results-table row with a printed number and range."""
    if not r.raw:
        return False
    first_alpha = next((w.strip(_PUNCT) for w in r.raw if any(c.isalpha() for c in w)), "")
    if not first_alpha or _SKIP_ROW_START.match(first_alpha):
        return False
    non_date_results = [t for t in r.results if not _DATE.fullmatch(t)]
    comp_tokens = [t for t in non_date_results if _has_comparator(t)]
    # A printed reference range is either a parsed range/parenthesised bound (`r.bounds`)
    # or a comparator token (like `<100`) beside at least one other numeric token on the row.
    if r.bounds:
        candidates = non_date_results
    elif len(non_date_results) >= 2 and comp_tokens:
        candidates = [t for t in non_date_results if t not in comp_tokens]
    else:
        return False
    if not candidates:
        return False
    # Exclude tokens printed immediately before a colon (`Stage 2: 60-89` or `1: 0.4-4.0`).
    colon_after = {
        _norm(raw)
        for raw in r.raw
        if raw.endswith(":")
    }
    return any(t not in colon_after for t in candidates)


def unread_result_rows(
    lab_rows: list[dict],
    measured_rows: list[dict],
    words_by_page: dict[int, list[Word]],
    other_rows: dict[str, list[dict]] | None = None,
) -> list[dict]:
    """Pages where a printed results-table row holds a number and reference range that no extracted row covers.

    Returns `[{"page": p, "count": n}, ...]` sorted by page, counts only — never row text or values.
    """
    other_rows = other_rows or {}
    out: list[dict] = []
    for page in sorted(words_by_page):
        ws = words_by_page[page]
        if not ws:
            continue
        printed = rows(ws)
        parsed = [_split(r) for r in printed]
        word_texts = [[w.text for w in r] for r in printed]
        covered: set[int] = set()
        for lab in lab_rows:
            if lab.get("page") == page:
                at = _find_name(lab["analyte"], parsed)
                if at is not None:
                    covered.add(at[0])
        for m in measured_rows:
            if m.get("page") != page:
                continue
            name = _printed_name(m)
            named = {n for n, r in enumerate(word_texts) if _spans(r, name) or _spans(r, m.get("name"))}
            sited = {n for n, r in enumerate(word_texts) if _spans(r, m.get("site"))}
            covered |= named | sited
            for n, r in enumerate(word_texts):
                if n - 1 in named and _value_spots(r, m["value"], name):
                    covered.add(n)
        for table, items in other_rows.items():
            for row in items:
                if row.get("page") != page:
                    continue
                if table == "questionnaires":
                    label, val = row.get("instrument") or "", str(row.get("score") or "")
                elif table == "susceptibilities":
                    label, val = row.get("antibiotic") or row.get("organism") or "", str(row.get("value") or row.get("result") or "")
                else:
                    label, val = row.get("organism") or row.get("test") or "", ""
                if not label:
                    continue
                for n, r in enumerate(word_texts):
                    if _spans(r, label) and (not val or _spans(r, val) or _value_spots(r, val, label)):
                        covered.add(n)
        count = sum(1 for n, r in enumerate(parsed) if n not in covered and _unread_on_row(r))
        if count:
            out.append({"page": page, "count": count})
    return out


# ---- dates and wrong-person checks ------------------------------------------------------


@dataclass(frozen=True)
class PrintedDate:
    iso: str
    box: tuple[float, float, float, float]
    row: int
    labelled_collected: bool = False


_COMPACT_8 = re.compile(r"^[0-9]{8}$")
_COLLECTED_OR_REPORTED = re.compile(r"(?<![A-Za-z0-9])(?:collected|collection|drawn|draw|reported|printed|report)(?![A-Za-z0-9])", re.IGNORECASE)


def _date_box(words: list[Word], start: int, end: int) -> tuple[float, float, float, float]:
    return (
        min(w.box[0] for w in words[start:end]),
        min(w.box[1] for w in words[start:end]),
        max(w.box[2] for w in words[start:end]),
        max(w.box[3] for w in words[start:end]),
    )


def page_dates(words: list[Word], *, skip_dates: set[str] = frozenset()) -> list[PrintedDate]:
    """Full calendar dates printed on a page, with row index, bounding box, and collected-label flag.

    Skips bare 8-digit tokens (which are often accession numbers), dates labelled DOB, and any ISO day in `skip_dates`.
    """
    out: list[PrintedDate] = []
    for r_idx, line in enumerate(rows(words)):
        raw_tokens = [w.text.strip("()[],;:.") for w in line]
        i = 0
        while i < len(line):
            matched: tuple[str, int] | None = None
            for span in (3, 2, 1):
                if i + span > len(line):
                    continue
                if span == 1 and _COMPACT_8.fullmatch(raw_tokens[i]):
                    continue
                candidate = " ".join(raw_tokens[i : i + span]).strip()
                if not candidate or not any(c.isdigit() for c in candidate):
                    continue
                iso, _ = read_event_date(candidate)
                if iso and date_precision(iso) == "day":
                    matched = (iso, span)
                    break
            if matched is None:
                i += 1
                continue
            iso, span = matched
            if iso in skip_dates:
                i += span
                continue
            prefix = " ".join(w.text for w in line[:i])[-40:]
            if _labelled_birth(prefix):
                i += span
                continue
            labelled_collected = bool(_LABELLED[0].search(prefix))
            out.append(PrintedDate(iso=iso, box=_date_box(line, i, i + span), row=r_idx, labelled_collected=labelled_collected))
            i += span
    return out


def _labelled_birth(before: str) -> bool:
    """Whether a date is a birth date by the words before it on its row."""
    found = list(_DOB_RE.finditer(before[-40:]))
    return bool(found) and not _COLLECTED_OR_REPORTED.search(before[-40:][found[-1].end():])


# A date in numbers, its parts joined alike: 14/03/2025, 14.03.2025, 14-03-2025. A two-digit year with slashes only, as
# `dates.read_printed_date` reads them. Never a piece of a longer number or a version ("1.10.03.2025"), but either end of
# a range is one ("05/03/2025-14/03/2025").
_NUMERIC_DATE = re.compile(r"(?:(?<![\w/.-])|(?<=/\d{4}-))(\d{1,2})(?:(/)(\d{1,2})/(\d{4}|\d{2})|([.-])(\d{1,2})\5(\d{4}))(?:(?=T\d|-\d{1,2}/\d)|(?![\w/-]|\.\d))")
_SPACED_DATE = re.compile(r"\b(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{4}|\d{2})\b")  # "14 / 03 / 2025"


def _on_calendar(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def prints_days_first(words_by_page: dict[int, list[Word]], *, birth_dates: set[str] = frozenset()) -> bool:
    """Whether the document shows that it prints the day first, and has a date that would then be read wrongly.

    Dates are read month first (owner, D-4), so 05/03/2025 becomes 3 May. What shows the day comes first is another date
    in numbers that is a day only that way (14/03/2025, a birth date included), or a labelled birth date that is one of
    `birth_dates` only that way. It counts for the dates written with the same mark, whatever else they show, since a document
    that mixes both orders is unclear. It counts for the other marks too, unless those show the month first (03/14/2025) or
    it is written with dashes, as an accession number can be (24-10-2011).
    A document whose dates all fit both ways shows nothing, and one with no such date has none to misread."""
    shown: dict[str, set[str]] = {}  # the mark between the parts -> which orders its dates show
    unsure: set[str] = set()  # the marks of the dates that fit both ways
    for words in words_by_page.values():
        for line in rows(words):
            text = _SPACED_DATE.sub(r"\1/\2/\3", " ".join(w.text for w in line))
            for m in _NUMERIC_DATE.finditer(text):
                mark = m.group(2) or m.group(5)
                a, b, y = (int(p) for p in (m.group(1), m.group(3) or m.group(6), m.group(4) or m.group(7)))
                if y > 99 and not 1900 <= y <= date.today().year + 1:  # a number, not a date
                    continue
                year = y if y > 99 else 2000 + y
                month_first, day_first = _on_calendar(year, a, b), _on_calendar(year, b, a)
                if month_first and day_first and _labelled_birth(text[: m.start()]):
                    if (month_first in birth_dates) == (day_first in birth_dates):
                        continue
                    month_first = month_first if month_first in birth_dates else None
                    day_first = day_first if day_first in birth_dates else None
                if month_first and day_first:
                    if a != b:
                        unsure.add(mark)
                elif month_first or day_first:
                    shown.setdefault(mark, set()).add("month" if month_first else "day")
    anywhere = any("day" in orders for mark, orders in shown.items() if mark != "-")
    return any("day" in shown.get(mark, ()) or (anywhere and "month" not in shown.get(mark, ())) for mark in unsure)


def _row_day(value: str | None) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    iso, _ = read_event_date(text[:10] if len(text) >= 10 and text[10:11] in ("T", " ") else text)
    return iso if iso and is_iso_day(iso) else None


def _center_x(box: tuple[float, float, float, float]) -> float:
    return (box[0] + box[2]) / 2


def check_dates(
    lab_rows: list[dict],
    measured_rows: list[dict],
    words_by_page: dict[int, list[Word]],
    *,
    skip_dates: set[str] = frozenset(),
) -> tuple[list[Check], list[str]]:
    """Check collection/measured dates against dates printed on the document and multi-date column headers.

    When the document prints days first (`prints_days_first`), every row is doubted: `day_first_dates`. `skip_dates` are
    the household's birth dates.

    Returns `(checks, sorted_candidate_dates)`.
    """
    dates_by_page = {p: page_dates(ws, skip_dates=skip_dates) for p, ws in words_by_page.items()}
    all_days = {d.iso for ds in dates_by_page.values() for d in ds}
    candidates = sorted(all_days)
    pages = {p: rows(ws) for p, ws in words_by_page.items()}
    parsed_pages = {p: [_split(r) for r in rs] for p, rs in pages.items()}
    texts_pages = {p: [[w.text for w in r] for r in rs] for p, rs in pages.items()}
    found: list[Check] = []

    for table, items, date_key in (("lab_results", lab_rows, "collected_at"), ("measurements", measured_rows, "measured_at")):
        for i, item in enumerate(items):
            day = _row_day(item.get(date_key))
            if not day:
                continue
            page = item["page"]
            p_dates = dates_by_page.get(page, [])
            p_days = {d.iso for d in p_dates}
            if (all_days and day not in all_days) or (any(d.labelled_collected for d in p_dates) and day not in p_days):
                found.append(Check(table, i, page, "collection_date_not_printed"))
                continue
            printed = pages.get(page)
            if not printed:
                continue
            if table == "lab_results":
                at_info = _find_name(item["analyte"], parsed_pages[page])
                if at_info is None:
                    continue
                at, _start, end = at_info
                value = item.get("value") or ""
                if not re.search(r"\d", value):
                    continue
                val_xs = [
                    _center_x(printed[at][j].box)
                    for j in range(end, len(printed[at]))
                    if _same_value(value, printed[at][j].text)
                ]
            else:
                name = _printed_name(item)
                wt = texts_pages[page]
                named = [n for n, r in enumerate(wt) if _spans(r, name) or _spans(r, item.get("name"))]
                if not named:
                    continue
                spots = {n: s for n, r in enumerate(wt) if (s := _value_spots(r, item.get("value") or "", name))}
                at = next((n for n in named if n in spots), None)
                if at is None:
                    continue
                val_xs = [_center_x(printed[at][j].box) for j in spots[at]]
            if not val_xs:
                continue
            # Nearest printed header row above `at` holding at least two distinct dates.
            by_row: dict[int, list[PrintedDate]] = {}
            for d in p_dates:
                if d.row < at:
                    by_row.setdefault(d.row, []).append(d)
            headers = [r for r, ds in by_row.items() if len({d.iso for d in ds}) >= 2]
            if not headers:
                continue
            head_ds = by_row[max(headers)]
            own_ds = [d for d in head_ds if d.iso == day]
            other_ds = [d for d in head_ds if d.iso != day]
            if not own_ds or not other_ds:
                continue
            if all(
                min(abs(vx - _center_x(od.box)) for od in other_ds) < min(abs(vx - _center_x(sd.box)) for sd in own_ds)
                for vx in val_xs
            ):
                found.append(Check(table, i, page, "date_from_other_column"))
    if prints_days_first(words_by_page, birth_dates=skip_dates):
        found += [Check(t, i, item["page"], "day_first_dates") for t, items in (("lab_results", lab_rows), ("measurements", measured_rows)) for i, item in enumerate(items)]
    return found, candidates


def _profile_name_matches(folded_text: str, names: list[str], own_words: set[str], is_self: bool) -> bool:
    for raw in names:
        name = scrub.fold(raw).strip()
        if not name:
            continue
        words = [w for w in re.split(r"[\s,]+", name) if w]
        if len(words) >= 2:
            exact = scrub._exact(name)
            first, last = words[0], words[-1]
            # Also match with an optional middle name or initial (`First M. Last` / `Last, First M.`).
            left1, right1 = scrub.edges(first, last, name)
            left2, right2 = scrub.edges(last, first, name)
            mid_fwd = rf"{left1}{re.escape(first)}[\s,_]+[^\W\d_]{{1,20}}\.?[\s,_]+{re.escape(last)}{right1}"
            mid_rev = rf"{left2}{re.escape(last)}[\s,_]+{re.escape(first)}[\s,_]+[^\W\d_]{{1,20}}\.?{right2}"
            if re.search(rf"{exact}|{mid_fwd}|{mid_rev}", folded_text, re.IGNORECASE):
                return True
        else:
            word = words[0]
            if not is_self and word.casefold() in own_words:
                continue
            if any(p.search(folded_text) for p in scrub.capitalised({word})):
                return True
    return False


def check_wrong_person(text: str, profile: str, identities: dict) -> list[str]:
    """Other profile tokens whose listed name appears in `text` when `profile`'s own listed name does not.

    Returns sorted profile tokens only — never names.
    """
    profiles = (identities or {}).get("profiles") or {}
    if not text or not profiles:
        return []
    folded = scrub.fold(text)
    own_names = list((profiles.get(profile) or {}).get("names") or [])
    own_words = {
        w.casefold()
        for raw in own_names
        for w in re.split(r"[\s,.-]+", scrub.fold(raw))
        if w
    }
    if own_names and _profile_name_matches(folded, own_names, own_words, is_self=True):
        return []
    matched = [
        tok
        for tok, info in profiles.items()
        if tok != profile and _profile_name_matches(folded, list((info or {}).get("names") or []), own_words, is_self=False)
    ]
    return sorted(matched)
