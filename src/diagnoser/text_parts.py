"""Where a long text is cut into parts (PLAN §6.6). Pure: lines in, line ranges out.

A text over `textdoc`'s limits is read as several documents, each a run of its lines. `split` picks the runs:

- **Whole units first.** A cut goes before a speaker's turn, else before a dated entry, else before a heading, else
  before a paragraph, else between two lines. A turn, an entry or a table that fits in a part is never cut; one longer
  than a part has to be. Among the places a part could end, a new month and a heading come first, then a blank line.
- **From the top down.** A part's end depends only on the lines up to it, so what is added at a text's end changes no
  part but the last.
- **Parts already known stay.** A later copy of a text (a chat exported again) keeps every known part it still holds,
  wherever it stands, and only the lines between and after them are cut anew. A known part that would now end inside a
  turn or an entry, because the text went on there, is not kept.

`digest` names a part by its lines alone: the same lines are the same document, whichever file they are read from.
"""

from __future__ import annotations

import bisect
import hashlib
import itertools
import re
from collections.abc import Iterable
from dataclasses import dataclass

from diagnoser.ideas import turn_of

HEAD = 10  # lines whose hash says where a known part may start
LATE = 0.4  # a part is at least this much of the limit, where a good place allows it
DENSE = 0.2  # the share of lines that open with a date in a log or a chat export
LONGEST_CODE = 1000  # lines
SHORTEST_KNOWN = 5  # a shorter known part could stand in many places, so it is kept only where it stood
_VERSION = "diagnoser text part 1"

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?"
          r"|Nov(?:ember)?|Dec(?:ember)?)")
_MONTH = rf"(?:{_MONTH}|{_MONTH.upper()})\b\.?"
_DAY = r"(?:Mon|Tues?|Wed(?:nes)?|Thu(?:rs)?|Fri|Sat(?:ur)?|Sun)(?:day)?\b"
_WEEKDAY = rf"(?:{_DAY}\.?,?\s+)?"
_CLOCK = r"\d{1,2}:\d{2}(?::\d{2})?(?:\s?[AaPp]\.?[Mm]\.?)?"
_DATED = re.compile(
    rf"[\s>#*_•\-\[(]*(?:{_CLOCK},?\s+)?{_WEEKDAY}(?:"
    r"(?P<iso_y>(?:19|20)\d\d)[-/.](?P<iso_m>0?[1-9]|1[0-2])(?:[-/.](?:3[01]|[12]\d|0?[1-9]))?(?![\d.,]*\d)"
    r"|(?P<a>\d{1,2})(?P<sep>[-/.])(?P<b>\d{1,2})(?P=sep)(?P<n_y>(?:19|20)?\d\d)(?!\d)"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<dm>{_MONTH})(?:,?\s+(?P<dm_y>(?:19|20)\d\d)\b)?"
    rf"|(?P<md>{_MONTH})\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?!:\d)(?:,?\s+(?P<md_y>(?:19|20)\d\d)\b)?"
    rf"|(?P<my>{_MONTH}),?\s+(?P<my_y>(?:19|20)\d\d)\b"
    r")"
)
_REST_OF_DATE = re.compile(rf"[\s,.:;*_\])–-]*(?:\(?{_DAY}\)?)?[\s,]*(?:{_CLOCK})?[\s.:;*_\])–-]*")
_HEADING = re.compile(r"\s{0,3}(#{1,6})\s+\S")
_FENCE = re.compile(r"\s{0,3}(`{3,}|~{3,})")


def digest(lines: list[str]) -> str:
    """The SHA-256 that names a part: of its lines, never the same as a file's own hash."""
    return hashlib.sha256("\n".join([_VERSION, *lines]).encode("utf-8")).hexdigest()


def head_of(lines: list[str]) -> str:
    return hashlib.sha256("\n".join(lines[:HEAD]).encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class Known:
    """A part seen before."""

    sha256: str
    head: str
    lines: int
    first: int  # 1-based, where it stood


def _code_blocks(lines: list[str], speaker: list[str | None]) -> list[int]:
    """For each line the number of the code block it is in, 0 for none. A block that doesn't end before the next turn,
    or within LONGEST_CODE lines, is no block: an answer cut off inside one mustn't hide all that follows."""
    out, n, i = [0] * len(lines), 0, 0
    searched: dict[str, int] = {}  # an opening mark -> the line up to which no end for it was found
    while i < len(lines):
        if m := _FENCE.match(lines[i]):
            mark, at = m[1], max(i + 1, searched.get(m[1], 0))
            last = min(len(lines), i + LONGEST_CODE)
            while at < last and not speaker[at]:
                if (end := _FENCE.match(lines[at])) and end[1].startswith(mark) and not lines[at].strip().strip(mark[0]):
                    n += 1
                    out[i:at + 1] = [n] * (at + 1 - i)
                    i = at
                    break
                at += 1
            else:
                searched[mark] = at
        i += 1
    return out


class _Text:
    """What each line is, and where a cut before it would fall."""

    def __init__(self, lines: list[str], headings: dict[int, int]):
        self.n = len(lines)
        self.blank = [not line.strip() for line in lines]
        self.fenced: list[bool] = []  # whether a cut before the line is inside a code block
        self.table = [line.count("|") >= 2 or "\t" in line.strip() for line in lines]
        self.level: list[int] = []  # a heading's, 0 for any other line
        turns: dict[str, list[int]] = {"person": [], "assistant": []}
        dated: dict[str, list[tuple[int, tuple | None]]] = {"heading": [], "alone": [], "inline": []}
        speaker = [turn_of(line) for line in lines]
        code = _code_blocks(lines, speaker)
        day_first: bool | None = None  # what the numeric dates so far say of their order
        for i, line in enumerate(lines):
            self.fenced.append(code[i] and i > 0 and code[i - 1] == code[i])
            if code[i] or self.blank[i]:
                self.level.append(0)
                continue
            heading = _HEADING.match(line)
            self.level.append(headings.get(i) or (len(heading[1]) if heading else 0))
            if who := speaker[i]:
                turns[who].append(i)
            if m := _DATED.match(line):
                if m["a"]:
                    a, b = int(m["a"]), int(m["b"])
                    if not (1 <= min(a, b) <= 12 and 1 <= max(a, b) <= 31):
                        continue
                    if max(a, b) > 12:
                        day_first = a > 12
                rest = _REST_OF_DATE.fullmatch(line, m.end())
                dated["heading" if self.level[i] else "alone" if rest else "inline"].append((i, _month(m, day_first)))
        standalone = {i for kind in ("heading", "alone") for i, _ in dated[kind]}
        both = sorted(turns["person"] + turns["assistant"])
        since = max(turns["person"][0], turns["assistant"][0]) if all(turns.values()) else None
        # The kinds of unit, the ones to keep whole first: (cut, rank) in order, the line from which they count, and
        # whether a heading may still be the better place (a few lines that open with a date make no diary).
        self.kinds: list[tuple[list[tuple[int, int]], int, bool]] = []
        if since is not None:
            self.kinds.append((self._starts([(i, None) for i in both], standalone), since, False))
        for kind, found in dated.items():
            if len(found) > 1:
                self.kinds.append((self._starts(found, set()), found[1][0], kind == "inline"))

    def _starts(self, units: list[tuple[int, tuple | None]], over: set[int]) -> list[tuple[int, int]]:
        """Where each unit starts, headings (and the lines `over`) right above it included, with how good a cut it is:
        0 a new month, 1 under a heading or a date, 2 after a blank line, 3 none of these."""
        out: list[tuple[int, int]] = []
        own = {i for i, _ in units}
        before = None
        for i, month in units:
            start, j = i, i - 1
            while j >= 0 and j not in own and (self.blank[j] or self.level[j] or j in over):
                if not self.blank[j]:
                    start = j
                j -= 1
            new_month = month is not None and before is not None and _differ(before, month)
            before = month or before
            if start == 0 or not self.free(start):
                continue
            rank = 0 if new_month else 1 if start < i or self.level[i] else 2 if self.blank[start - 1] else 3
            out.append((start, rank))
        return out

    def free(self, cut: int) -> bool:
        """Whether a cut before the line falls in no table and no code block."""
        return not self.fenced[cut] and not (self.table[cut - 1] and self.table[cut])

    def best(self, start: int, end: int) -> int:
        """Where the part that starts at `start` ends, `end` being the first line that no longer fits."""
        late = start + max(1, int((end - start) * LATE))
        free = [c for c in range(late, end + 1) if self.free(c)]
        headings = [c for c in free if self.level[c]]
        for cuts, since, loose in self.kinds:
            if since > end:
                continue
            here = cuts[bisect.bisect_right(cuts, (start, 9)):bisect.bisect_right(cuts, (end, 9))]
            if loose and headings and len(here) < DENSE * (end - start - sum(self.blank[start:end])):
                continue
            if here:
                good = [c for c in here if c[0] >= late]
                return min(good, key=lambda c: (c[1], -c[0]))[0] if good else here[-1][0]
        if headings:
            return min(headings, key=lambda c: (self.level[c], -c))
        paragraphs = [c for c in free if self.blank[c - 1] and not self.blank[c]]
        if paragraphs:
            return paragraphs[-1]
        early = [c for c in range(start + 1, late) if self.free(c)]
        for some in (free, early):
            if some:
                return some[-1]
        return end

    def clean(self, cut: int) -> bool:
        """Whether a part may end before this line, now that the lines after it are there."""
        while cut < self.n and self.blank[cut]:
            cut += 1
        if cut in (0, self.n):
            return True
        for cuts, since, loose in self.kinds:
            if since <= cut:
                at = bisect.bisect_left(cuts, (cut, 0))
                return (at < len(cuts) and cuts[at][0] == cut) or (loose and bool(self.level[cut]) and self.free(cut))
        return self.free(cut) and (self.blank[cut - 1] or bool(self.level[cut]))


def _month(m: re.Match, day_first: bool | None) -> tuple | None:
    """(year or None, month) of a date, None while a numeric one's order isn't known."""
    if m["iso_y"]:
        return int(m["iso_y"]), int(m["iso_m"])
    if m["a"]:
        if day_first is None:
            return None
        year = int(m["n_y"])
        return year if year > 99 else 2000 + year, int(m["b"] if day_first else m["a"])
    name, year = next((m[k], m[y]) for k, y in (("dm", "dm_y"), ("md", "md_y"), ("my", "my_y")) if m[k])
    return int(year) if year else None, _MONTHS.index(name[:3].lower()) + 1


def _differ(a: tuple, b: tuple) -> bool:
    return a[1] != b[1] or (a[0] is not None and b[0] is not None and a[0] != b[0])


def split(lines: list[str], max_lines: int, max_bytes: int, known: Iterable[Known] = (),
          headings: dict[int, int] | None = None) -> list[tuple[int, int]] | None:
    """The parts as (first, end) line indexes, `end` not included; together they hold every line. None when one line
    alone is over `max_bytes`. `headings` are the ones a converter saw (index -> level), beside those marked with `#`."""
    sizes = [len(line.encode("utf-8")) + 1 for line in lines]
    if max(sizes, default=0) > max_bytes:
        return None
    text = _Text(lines, headings or {})
    total = list(itertools.accumulate(sizes, initial=0))
    out: list[tuple[int, int]] = []
    at = 0
    for first, end in [*_kept(lines, text, known, max_lines, total, max_bytes), (len(lines), len(lines))]:
        while at < first:
            reach = min(first, at + max_lines, bisect.bisect_right(total, total[at] + max_bytes) - 1)
            cut = reach if reach == first else text.best(at, reach)
            out.append((at, cut))
            at = cut
        if first < end:
            out.append((first, end))
            at = end
    return out


def _kept(lines: list[str], text: _Text, known: Iterable[Known], max_lines: int, total: list[int], max_bytes: int) -> list[tuple[int, int]]:
    """Where the known parts stand in this text, in order and apart from each other."""
    known = [k for k in known if 0 < k.lines <= max_lines]
    if not known:
        return []
    places: dict[int, dict[str, list[int]]] = {}
    for size in {min(k.lines, HEAD) for k in known}:
        by_head = places[size] = {}
        for i in range(len(lines) - size + 1):
            by_head.setdefault(head_of(lines[i:i + size]), []).append(i)
    found = []
    for k in sorted(set(known), key=lambda k: (k.first, k.sha256)):
        for i in places[min(k.lines, HEAD)].get(k.head, []):
            if k.lines < SHORTEST_KNOWN and i != k.first - 1:
                continue
            end = i + k.lines
            if end <= len(lines) and total[end] - total[i] <= max_bytes and digest(lines[i:end]) == k.sha256:
                found.append((i, end))
                break
    kept: list[tuple[int, int]] = []
    for first, end in sorted(found, key=lambda s: (s[0], -s[1])):
        if not kept or first >= kept[-1][1]:
            kept.append((first, end))
    while True:  # a part that goes can leave its neighbour's end inside a turn
        starts, ends = {s for s, _ in kept}, {e for _, e in kept}
        good = [(s, e) for s, e in kept if (s in ends or text.clean(s)) and (e in starts or text.clean(e))]
        if good == kept:
            return kept
        kept = good
