"""Cultures, and how each organism they grew answered to each antibiotic.

Two record tables (records.py):

- `cultures`: a row per organism, with the amount that grew, or a row with the document's words when none is named
  ("No growth after 5 days").
- `susceptibilities`: a row per antibiotic, per organism and per method, with its MIC or zone and its S, I, R, SDD or NS
  as printed.

**Every susceptibility row names its own organism**, specimen and collection date. Nothing links it to a culture row by
position or by id: rows here are corrected, dropped and restored one at a time and named by their content (rowkey.py),
so a link would be one more thing a correction could leave pointing at the wrong organism. The price is that a corrected
organism name is corrected on each row.

The one mistake that matters is an antibiotic read under the wrong organism, when a report tests two. `check` looks where
each value stands and marks every row it can't place under the organism it names (`organism_not_sure`), so silence means
the page was read and agrees.

A test for one named germ (a PCR, an antigen, a stool pathogen) is a lab result, not a culture (contract.py).
"""

from __future__ import annotations

import re
import sqlite3

from diagnoser.checks import Check, _bare, _spans, comparator, rows, signed_number
from diagnoser.ocr import Word

CULTURES, SUSCEPTIBILITIES = "cultures", "susceptibilities"
_CALLS = {"s", "i", "r", "sdd", "ns", "susceptible", "sensitive", "intermediate", "resistant", "nonsusceptible"}


def is_call(text: str) -> bool:
    """Whether a text is a susceptibility result alone: S, I, R, SDD, NS, or the word."""
    return _bare(re.sub(r"[\s-]", "", text)) in _CALLS


def says_nothing(table: str, row: dict) -> bool:
    """A culture with neither an organism nor a result, or an antibiotic with neither a value nor a result."""
    return not any(row.get(k) for k in (("organism",) if table == CULTURES else ("value", "value_raw")) + ("result",))


def value_fields(value: str | None, scrub=lambda t: t) -> dict:
    """The columns of a printed MIC or zone. A value that isn't one number ("<=2/38") keeps its text alone, scrubbed."""
    num = signed_number(value)
    return {"comparator": comparator(value) if num is not None else None, "value_raw": value if num is not None else scrub(value), "value_num": num}


def _who(row: dict) -> tuple[str, str]:
    return "".join(_bare(w) for w in (row.get("organism") or "").split()), _bare(row.get("isolate") or "")


def _call(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold().replace("\u2264", "<=").replace("\u2265", ">=")


def text_words(lines: list[str]) -> list[list[Word]]:
    """A text document's lines as printed rows. A word's place is its cell in a Markdown table, or its column of characters."""
    out = []
    for n, line in enumerate(lines):
        table, row = line.count("|") >= 2, []
        for m in re.finditer(r"[^\s|]+", re.sub(r"[*_`#~]", " ", line)):
            left = 10_000.0 * line[: m.start()].count("|") if table else 6.0 * m.start()
            row.append(Word(m.group(), 1.0, (left, 12.0 * n, left + 6.0 * len(m.group()), 12.0 * n + 10)))
        out.append(row)
    return out


def _centre(row: list[Word], start: int, end: int) -> float:
    return (row[start].box[0] + row[end - 1].box[2]) / 2


class _Page:
    """Where a page, or a text, names each organism and each antibiotic."""

    def __init__(self, printed: list[list[Word]], who: dict[tuple[str, str], str], antibiotics: set[str]):
        self.printed, self.words = printed, [[w.text for w in r] for r in printed]
        self.named: list[dict[tuple[str, str], list[float]]] = []  # per row, the organisms it names and where
        same = {key: sum(k[0] == key[0] for k in who) > 1 for key in who}  # two isolates of one organism: the number tells them apart
        for row, words in zip(printed, self.words):
            found = {}
            for key, name in who.items():
                spans = _spans(words, name)
                if spans and same[key] and (not key[1] or key[1] not in {_bare(w) for w in words}):
                    continue
                if spans:
                    found[key] = [_centre(row, a, b) for a, b in spans]
            self.named.append(found)
        self.tested = [any(_spans(words, a) for a in antibiotics) for words in self.words]

    def under(self, n: int, key: tuple[str, str], x: float) -> bool:
        """Whether the value at `x` on row `n` stands under the organism `key`, and plainly under no other."""
        here = self.named[n]
        if here:  # the row names its organism itself
            return set(here) == {key}
        head = next((h for h in range(n - 1, -1, -1) if self.named[h]), None)
        if head is None or key not in self.named[head]:
            return False
        heading = self.named[head]
        if len(heading) > 1:  # side by side: the nearest column's
            column = min(heading[key], key=lambda c: abs(x - c))
            return abs(x - column) < min(abs(column - c) for k in heading if k != key for c in heading[k]) / 2
        # One organism over a table. After a list of several ("1. A", "2. B"), the last named isn't the table's heading,
        # unless it had been named before.
        listed: set = set()
        for h in range(head - 1, -1, -1):
            if self.tested[h]:
                break
            listed |= set(self.named[h])
        if listed - {key} and key not in listed:
            return False
        calls = sum(_bare(w) in _CALLS for w in self.words[n])
        return calls <= 1  # two results on the row are two columns, and one heading can't say whose they are


def _value_at(words: list[str], value: str) -> list[int]:
    """The places on a row that print a value or a result; `<= 0.25` printed apart is found at its number."""
    want, num, out = _call(value), signed_number(value), []
    sign = re.match(r"[<>]=?|", want).group()
    for i, w in enumerate(words):
        got = _call(w).strip("()[],;")
        apart = _call(words[i - 1]) if i else ""
        got = apart + got if re.fullmatch(r"[<>]=?|=", apart) else got
        if want == got or (num is not None and signed_number(got) == num and re.match(r"[<>]=?|", got).group() == sign):
            out.append(i)
    return out or [a for a, _ in _spans(words, value)]


def _placed(page: _Page, row: dict, key: tuple[str, str], lines: range | None, several: bool) -> list[str]:
    """The checks of one antibiotic, tested against the organism `key`, against the rows that name it."""
    on = [n for n, words in enumerate(page.words) if _spans(words, row["antibiotic"]) and (lines is None or n in lines)]
    if not on:
        return ["name_not_on_page"]
    whole = []  # the rows printing the value and the result, with the places of each
    for n in on:
        found = [_value_at(page.words[n], row.get(k)) for k in ("value", "result") if row.get(k)]
        if found and all(found):
            whole.append((n, found))
    if not whole:
        return ["value_not_on_row"] if row.get("value") or row.get("result") else []
    if several and not any(
        all(any(page.under(n, key, _centre(page.printed[n], i, i + 1)) for i in spots) for spots in found) for n, found in whole
    ):
        return ["organism_not_sure"]
    return []


def _results_on(page: _Page, name: str, longer: set[str]) -> int:
    """How many results the page prints for an antibiotic: a row's S/I/R calls, or one for a row with a number alone. A row
    naming a longer one that holds this name ("Ampicillin sulbactam") is that one's."""
    count = 0
    for words in page.words:
        spans = _spans(words, name)
        if not spans or any(_spans(words, other) for other in longer):
            continue
        rest = [w for i, w in enumerate(words) if not any(a <= i < b for a, b in spans)]
        count += sum(_bare(w) in _CALLS for w in rest) or int(any(signed_number(w.strip("()[],;")) is not None for w in rest))
    return count


def _misfiled(tests: list[dict], key, page_of) -> list[tuple[int, str]]:
    """Signs that an organism the page prints was missed, and its antibiotics filed under the one that was read: an antibiotic
    given twice for one organism, or printed with more results than were read."""
    def same(r: dict) -> tuple:
        return (*key(r), *(_bare("".join((r.get(k) or "").split())) for k in ("isolate", "antibiotic", "method", "specimen", "collected_at")))

    given: dict[tuple, int] = {}
    read: dict[tuple, int] = {}
    for r in tests:
        given[same(r)] = given.get(same(r), 0) + 1
        at = (id(page_of(r)), _bare("".join(r["antibiotic"].split())))
        read[at] = read.get(at, 0) + 1
    names = {r["antibiotic"] for r in tests}
    out = []
    for i, r in enumerate(tests):
        if given[same(r)] > 1:
            out.append((i, "same_antibiotic_twice"))
        elif page := page_of(r):
            longer = {n for n in names if len(n.split()) > len(r["antibiotic"].split()) and _spans(n.split(), r["antibiotic"])}
            if _results_on(page, r["antibiotic"], longer) > read[(id(page), _bare("".join(r["antibiotic"].split())))]:
                out.append((i, "printed_more_often"))
    return out


def _twice(row: dict, labs: list[dict]) -> bool:
    """An antibiotic, or a culture's organism, also given as a lab result of the same place."""
    at = "page" if "page" in row else "line"
    names = {_bare(row.get(k) or "") for k in ("antibiotic", "test")} - {""}
    said = {_bare(row.get(k) or "") for k in ("value", "result", "organism")} - {""}
    return any(r[at] == row[at] and _bare(r["analyte"]) in names and _bare(r["value"]) in said for r in labs)


def _check(cultures: list[dict], tests: list[dict], labs: list[dict], printed_of, place) -> list[tuple[str, int, str]]:
    """(table, index, kind). `printed_of` gives a row's printed page, `place` the rows of it a text row cites, or None."""
    given = {_who(r) for r in (*cultures, *tests)}

    def key(r: dict) -> tuple[str, str]:
        """The organism, with its isolate number only when the document has two of that organism."""
        name, isolate = _who(r)
        return name, isolate if len({i for n, i in given if n == name and i}) > 1 else ""

    who = {key(r): r["organism"] for r in (*cultures, *tests) if r.get("organism")}
    several, antibiotics = len(who) > 1, {r["antibiotic"] for r in tests}
    pages: dict[int, _Page] = {}

    def page_of(r: dict) -> _Page | None:
        printed = printed_of(r)
        if printed and id(printed) not in pages:
            pages[id(printed)] = _Page(printed, who, antibiotics)
        return pages[id(printed)] if printed else None

    out = [(SUSCEPTIBILITIES, i, kind) for i, kind in _misfiled(tests, key, page_of)]
    for table, items in ((CULTURES, cultures), (SUSCEPTIBILITIES, tests)):
        for i, r in enumerate(items):
            page = page_of(r)
            if page is None:
                out.append((table, i, "page_has_no_words"))
                continue
            have = {_bare(w) for words in page.words for w in words}
            if r.get("organism") and not all(_bare(t) in have for t in r["organism"].split() if _bare(t)):
                out.append((table, i, "organism_not_on_page"))
            if says_nothing(table, r):
                out.append((table, i, "says_nothing"))
            if table == CULTURES:
                said = [_bare(t) for k in ("result", "growth") for t in (r.get(k) or "").split() if _bare(t)]
                if not all(t in have for t in said):
                    out.append((table, i, "value_not_on_row"))
            else:
                out += [(table, i, kind) for kind in _placed(page, r, key(r), place(r), several)]
            if _twice(r, labs):
                out.append((table, i, "also_a_lab_result"))
    return out


def check(cultures: list[dict], tests: list[dict], words_by_page: dict[int, list[Word]], labs: list[dict] = ()) -> list[Check]:
    """The checks of a document's cultures and susceptibilities against its pages."""
    pages = {p: rows(ws) for p, ws in words_by_page.items()}
    found = _check(cultures, tests, list(labs), lambda r: pages.get(r["page"]), lambda r: None)
    items = {CULTURES: cultures, SUSCEPTIBILITIES: tests}
    return [Check(t, i, items[t][i]["page"], kind) for t, i, kind in found]


def check_text(cultures: list[dict], tests: list[dict], lines: list[str], labs: list[dict] = ()) -> list[Check]:
    """`check` for a text document, whose rows cite lines. A row past the document's end is left to the caller's check."""
    printed = text_words(lines)

    def cited(r: dict) -> range:
        return range(r["line"] - 1, r.get("line_end") or r["line"])

    items = {CULTURES: cultures, SUSCEPTIBILITIES: tests}
    return [Check(t, i, 0, kind, line=items[t][i]["line"]) for t, i, kind in _check(cultures, tests, list(labs), lambda r: printed, cited)]


def culture_reading(row: dict) -> tuple:
    """What two readings of a poor page must agree on."""
    return (row["page"], *_who(row), *(_bare("".join((row.get(k) or "").split())) for k in ("result", "growth", "specimen", "collected_at")))


def test_reading(row: dict) -> tuple:
    return (row["page"], *_who(row), *("".join((row.get(k) or "").split()).casefold() for k in ("antibiotic", "value", "unit", "result")))


# ---- the table on Trends -----------------------------------------------------------------------------------------


def _fits(culture: dict, test: dict) -> bool:
    """Whether an antibiotic's row can be this culture's: the same organism, and no sample or day that says otherwise."""
    return _who(culture) == _who(test) and all(
        not culture[k] or not test[k] or _bare(culture[k]) == _bare(test[k]) for k in ("specimen", "collected_at"))


def dated(conn: sqlite3.Connection, profile: str) -> list[dict]:
    """The profile's cultures, newest first, each with the antibiotics tested against its organism. An antibiotic whose
    organism fits no culture of its document, or more than one, is listed under its own organism and never guessed onto another.
    Empty in a cache from before the tables."""
    own = "JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id) WHERE p.token = ? ORDER BY r.id"
    try:
        found, tests = ([dict(r) for r in conn.execute(f"SELECT r.*, d.doc_type, d.doc_date FROM {t} r {own}", (profile,))] for t in (CULTURES, SUSCEPTIBILITIES))
    except sqlite3.OperationalError:
        return []
    for c in found:
        c["antibiotics"] = []
    alone: dict[tuple, dict] = {}
    for t in tests:
        fits = [c for c in found if c["doc_id"] == t["doc_id"] and _fits(c, t)]
        if len(fits) != 1:
            at = (t["doc_id"], *_who(t), _bare(t["specimen"] or ""), t["collected_at"])
            fits = [alone.setdefault(at, {k: t[k] for k in ("doc_id", "doc_type", "doc_date", "organism", "isolate", "specimen", "collected_at")}
                                     | {"test": None, "result": None, "growth": None, "antibiotics": []})]
        fits[0]["antibiotics"].append(t | {"printed": " ".join(x for x in (t["value_raw"], t["unit_raw"] if t["value_raw"] else None) if x)})
    return sorted([*found, *alone.values()], key=lambda c: c["collected_at"] or c["doc_date"] or "", reverse=True)
