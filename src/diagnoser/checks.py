"""Checks on a transcribed lab row against the page's own words (PLAN §6 M1.2, §7 Extraction).

The words come from the PDF's text layer (digital pages) or from the local
OCR engine (scans); both are `ocr.Word`s with boxes. For each lab row the
transcriber returned:

- **same row:** the test name and its value must sit on one printed row.
  A value found on another test's row is `value_from_other_row` (AST and ALT
  swapped); one found nowhere is `value_not_on_row`.
- **reference bound:** a value that is one of the row's reference-range
  bounds, not its result, is `value_is_ref_bound`.
- **flags against ranges:** the value is compared with the bounds;
  `flag_disagrees` when a printed flag says otherwise, `out_of_range` when
  there is no printed flag but the value falls outside (a trigger for review,
  not a judgement).

A check names the row by table, index, page and kind, never by value, so
check lists can be printed as counts and shown on the page.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from diagnoser.ocr import Word

_NUM = re.compile(r"[<>≤≥]?\d+(?:[.,]\d+)?")
_PUNCT = ".,:;"


@dataclass(frozen=True)
class Check:
    table: str
    index: int
    page: int
    kind: str

    def as_dict(self) -> dict:
        return {"table": self.table, "index": self.index, "page": self.page, "kind": self.kind}


def rows(words: list[Word]) -> list[list[Word]]:
    """Words grouped into printed rows by vertical overlap, each row left to right, rows top to bottom."""
    out: list[list[Word]] = []
    for w in sorted(words, key=lambda w: ((w.box[1] + w.box[3]) / 2, w.box[0])):
        mid = (w.box[1] + w.box[3]) / 2
        if out:
            last = out[-1]
            top = min(x.box[1] for x in last)
            bottom = max(x.box[3] for x in last)
            if top <= mid <= bottom:
                last.append(w)
                continue
        out.append([w])
    return [sorted(r, key=lambda w: w.box[0]) for r in out]


def _norm(token: str) -> str:
    return token.strip(_PUNCT).casefold()


def to_number(text: str | None) -> float | None:
    if not text:
        return None
    m = _NUM.search(text.replace(" ", ""))
    if not m:
        return None
    digits = m.group().lstrip("<>≤≥").replace(",", ".")
    try:
        return float(digits)
    except ValueError:
        return None


def comparator(text: str | None) -> str | None:
    t = (text or "").strip()
    for sign in ("<=", ">=", "≤", "≥", "<", ">"):
        if t.startswith(sign):
            return {"≤": "<=", "≥": ">="}.get(sign, sign)
    return None


def parse_range(text: str | None) -> tuple[float | None, float | None]:
    """`4.0-5.6` -> (4.0, 5.6); `<100` -> (None, 100); `>60` -> (60, None)."""
    t = (text or "").strip().strip("()[]").replace(" ", "")
    if not t:
        return None, None
    if t[0] in "<≤":
        return None, to_number(t)
    if t[0] in ">≥":
        return to_number(t), None
    m = re.fullmatch(r"(\d+(?:[.,]\d+)?)[-–](\d+(?:[.,]\d+)?)", t)
    if m:
        return to_number(m.group(1)), to_number(m.group(2))
    return None, None


@dataclass
class _Row:
    words: list[str]  # normalized tokens
    results: list[str]  # tokens outside parentheses that hold a number
    bounds: list[float]  # numbers inside the row's reference range


def _split(row: list[Word]) -> _Row:
    tokens = [_norm(w.text) for w in row]
    results, bounds = [], []
    for t in tokens:
        if t.startswith("(") or t.endswith(")") or re.search(r"\d[-–]\d", t):
            lo, hi = parse_range(t)
            bounds += [b for b in (lo, hi) if b is not None]
        elif _NUM.search(t):
            results.append(t)
    return _Row(tokens, results, bounds)


def _find_name(name: str, parsed: list[_Row]) -> int | None:
    want = [_norm(t) for t in name.split()]
    if not want:
        return None
    for i, r in enumerate(parsed):
        for j in range(len(r.words) - len(want) + 1):
            if r.words[j : j + len(want)] == want:
                return i
    return None


def _same_value(a: str, b: str) -> bool:
    if _norm(a) == _norm(b):
        return True
    na, nb = to_number(a), to_number(b)
    return na is not None and na == nb and comparator(a) == comparator(b)


def check_lab_rows(lab_rows: list[dict], words_by_page: dict[int, list[Word]]) -> list[Check]:
    """Same-row and reference-bound checks for transcribed rows (`analyte`, `value`, `page`)."""
    found: list[Check] = []
    parsed_pages = {p: [_split(r) for r in rows(ws)] for p, ws in words_by_page.items()}
    for i, lab in enumerate(lab_rows):
        page = lab["page"]
        parsed = parsed_pages.get(page)
        if not parsed:
            found.append(Check("lab_results", i, page, "page_has_no_words"))
            continue
        at = _find_name(lab["analyte"], parsed)
        if at is None:
            found.append(Check("lab_results", i, page, "test_name_not_on_page"))
            continue
        row = parsed[at]
        value = lab["value"]
        if any(_same_value(value, t) for t in row.results):
            continue
        num = to_number(value)
        if num is not None and num in row.bounds:
            found.append(Check("lab_results", i, page, "value_is_ref_bound"))
        elif any(any(_same_value(value, t) for t in r.results) for k, r in enumerate(parsed) if k != at):
            found.append(Check("lab_results", i, page, "value_from_other_row"))
        else:
            found.append(Check("lab_results", i, page, "value_not_on_row"))
    return found


def range_flag(value: str | None, low: float | None, high: float | None) -> str | None:
    """H or L when the value falls outside the bounds; None inside, or when it can't tell."""
    num, comp = to_number(value), comparator(value)
    if num is None:
        return None
    if high is not None and (num > high or (num == high and comp == ">")):
        return "H"
    if low is not None and (num < low or (num == low and comp == "<")):
        return None if comp == "<" and num > low else "L"
    if comp in ("<", "<=") and low is not None and num <= low:
        return "L"
    return None


def check_flags(lab_rows: list[dict]) -> list[Check]:
    found = []
    for i, lab in enumerate(lab_rows):
        low, high = parse_range(lab.get("ref_range"))
        expect = range_flag(lab.get("value"), low, high)
        printed = (lab.get("flag") or "").strip().upper()[:1] or None
        if printed in ("H", "L") and printed != expect:
            found.append(Check("lab_results", i, lab["page"], "flag_disagrees"))
        elif printed is None and expect:
            found.append(Check("lab_results", i, lab["page"], "out_of_range"))
    return found
