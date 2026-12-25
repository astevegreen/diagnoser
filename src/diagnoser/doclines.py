"""Word files and saved web pages as plain lines, for route B of PLAN §6.4.

`convert` turns a `.docx`, `.html` or `.htm` file into the lines the rest of route B reads: they are numbered, masked,
sent, checked and shown on Review as a text file's are. Both readers (docx_lines.py, html_lines.py) use the standard
library only, read the one file and nothing it points to, and build their lines with `Lines` here, which holds the
rules that keep a result readable:

- **A table row is one line**, its cells split by " | ", so a test's name, value, unit and range stay together. An
  empty cell keeps its place. A long cell (a lab's comment, a table inside the cell) comes out on lines of its own
  beside the row's line; a row with fewer than two short cells is layout, and all of it comes out line by line;
- **A raised number is marked**: `10^9/L`, and `5.4^1` for a value with a footnote mark, never `109/L` or `5.41`;
- **Struck-out text is marked** `[struck out: 5.4]`, so a crossed-out value is never read as the result;
- **What was left out is counted** (`left_out`): hidden text, tracked deletions, comments, pictures. Review says so.

Everything is bounded: the bytes read, the nesting, the number of tags and the text that comes out. Each converter's
version is part of the extraction cache key, and a row cites its lines: bump the version whenever a change could move
or alter a line, and bump `pages.CLASSIFIER_VERSION` with it, which holds the line counts.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from diagnoser.errors import UserError

VERSIONS = {"docx": "docx-1", "html": "html-1", "htm": "html-1"}  # format -> its converter's version

MAX_DEPTH = 500  # elements inside one another; a browser stops at 512
MAX_TABLES = 40  # tables inside one another
MAX_SPAN = 50  # columns or rows one cell is taken to cover
LONG_CELL = 12  # a cell with more lines than this stands apart from its row's line
SHORT_CELL = 3  # and beside one that does, a cell stays on the row's line only up to this many lines
CELL = " | "

NOT_READABLE = "unreadable"
IS_ENCRYPTED = "encrypted"

HIDDEN, DELETED, COMMENTS, PICTURES, EMBEDDED = "hidden", "deleted", "comments", "pictures", "embedded"
_LEFT_OUT = {  # one, more than one
    HIDDEN: ("hidden passage", "hidden passages"),
    DELETED: ("tracked deletion", "tracked deletions"),
    COMMENTS: ("reviewer's comment", "reviewers' comments"),
    PICTURES: ("picture", "pictures"),
    EMBEDDED: ("embedded document", "embedded documents"),
}

# Invisible marks that reorder text on screen: the lines must read as they are sent.
_BIDI = dict.fromkeys([*range(0x202A, 0x202F), *range(0x2066, 0x206A), 0x200E, 0x200F, 0x061C])
_CONTROL = {c: " " for c in [*range(0x20), *range(0x7F, 0xA0), 0x2028, 0x2029] if c not in (0x09, 0x0A)}
_CLEAN = _BIDI | _CONTROL

# A raised number, sign or letter is a power or a footnote's mark; "1st" and "TM" are only typography.
_RAISED = re.compile(r"[\d+\-\u2212]|(?!(?:st|nd|rd|th|tm|sm)\b)[A-Za-z]", re.IGNORECASE)

# The Symbol font shows other characters than the ones stored: "m" in it is a micro sign, and "mg" for micrograms is a
# thousandfold error. Word also stores them in the private range from U+F000 on.
_SYMBOL = dict(zip(
    range(0x20, 0x7F),
    " !\u2200#\u2203%&\u220b()\u2217+,\u2212./0123456789:;<=>?"
    "\u2245\u0391\u0392\u03a7\u0394\u0395\u03a6\u0393\u0397\u0399\u03d1\u039a\u039b\u039c\u039d\u039f"
    "\u03a0\u0398\u03a1\u03a3\u03a4\u03a5\u03c2\u03a9\u039e\u03a8\u0396[\u2234]\u22a5_"
    "\u203e\u03b1\u03b2\u03c7\u03b4\u03b5\u03c6\u03b3\u03b7\u03b9\u03d5\u03ba\u03bb\u03bc\u03bd\u03bf"
    "\u03c0\u03b8\u03c1\u03c3\u03c4\u03c5\u03d6\u03c9\u03be\u03c8\u03b6{|}\u223c", strict=True)) | {
    0xA0: " ", 0xA2: "\u2032", 0xA3: "\u2264", 0xA4: "/", 0xA5: "\u221e", 0xAB: "\u2194", 0xAC: "\u2190", 0xAD: "\u2191",
    0xAE: "\u2192", 0xAF: "\u2193", 0xB0: "\u00b0", 0xB1: "\u00b1", 0xB2: "\u2033", 0xB3: "\u2265", 0xB4: "\u00d7",
    0xB7: "\u2022", 0xB8: "\u00f7", 0xB9: "\u2260", 0xBA: "\u2261", 0xBB: "\u2248", 0xBC: "\u2026", 0xC6: "\u2205",
    0xD2: "\u00ae", 0xD3: "\u00a9", 0xD4: "\u2122", 0xD6: "\u221a", 0xD7: "\u22c5", 0xE5: "\u2211",
}
_WINGDINGS = {
    0x20: " ", 0x6C: "\u2022", 0x6E: "\u2022", 0x6F: "[ ]", 0x71: "[ ]", 0x72: "[ ]", 0x9F: "\u2022", 0xA0: " ", 0xA7: "\u2022",
    0xA8: "[ ]", 0xD8: "\u2022", 0xDF: "\u2190", 0xE0: "\u2192", 0xE1: "\u2191", 0xE2: "\u2193", 0xE8: "\u2192",
    0xFB: "[x]", 0xFC: "\u2713", 0xFD: "[x]", 0xFE: "[x]",
}
UNKNOWN_SYMBOL = "[symbol]"


def symbol_font(name: str | None) -> str | None:
    """"symbol" or "wingdings" when the font shows other characters than the ones stored, "other" for a picture font
    whose characters aren't known here, None for an ordinary font."""
    first = (name or "").split(",")[0].strip().strip("\"'").lower()
    if first in ("symbol", "wingdings"):
        return first
    return "other" if first in ("wingdings 2", "wingdings 3", "webdings", "zapfdingbats", "marlett") else None


def symbols(text: str, font: str | None) -> str:
    """The text as its font shows it. A character that can't be told is `[symbol]`, never a guess."""
    if font is None and not any("\ue000" <= c <= "\uf8ff" for c in text):
        return text
    known = {"symbol": _SYMBOL, "wingdings": _WINGDINGS}.get(font or "", {})
    out = []
    for c in text:
        code = ord(c)
        private = 0xE000 <= code <= 0xF8FF
        if private and 0xF000 <= code <= 0xF0FF:
            code -= 0xF000
        if c in "\t\n" or (code > 0xFF and not private) or (font is None and not private):
            out.append(c)
        else:
            out.append(known.get(code, " " if c.isspace() else UNKNOWN_SYMBOL))
    return "".join(out)


class ConvertError(UserError):
    """The file can't become lines; the words are fixed. `problem` is the inventory's label, or None when the file is
    sound and only too long or empty."""

    def __init__(self, message: str, problem: str | None = None):
        super().__init__(message)
        self.problem = problem


class TooLong(ConvertError):
    pass


@dataclass
class Converted:
    lines: list[str]
    encoding: str | None = None  # of an HTML file
    left_out: dict[str, int] = field(default_factory=dict)
    headings: dict[int, int] = field(default_factory=dict)  # index of a line that was a heading -> its level, for text_parts.py


def left_out_words(left_out: dict[str, int]) -> str:
    """"2 pictures and 1 tracked deletion": what a converter counted and left out, or "" when nothing."""
    parts = [f"{n} {_LEFT_OUT[k][n != 1]}" for k in _LEFT_OUT if (n := left_out.get(k))]
    return " and ".join(parts) if len(parts) < 3 else ", ".join(parts[:-1]) + " and " + parts[-1]


class _Sink:
    """One flow of lines: the document, a table cell or a text box."""

    __slots__ = ("lines", "cur", "raw", "bullet", "struck", "raised", "nested", "after", "heading")

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.cur: list[str] = []
        self.raw = False  # the line being built keeps its spaces (<pre>)
        self.bullet = False
        self.struck = False
        self.raised = False
        self.nested = False  # it holds a table
        self.after: list[str] = []  # a text box's lines, waiting for the end of the line it hangs on
        self.heading = 0  # the level of the heading being built


@dataclass
class _Table:
    row: list[list[str]] | None = None
    apart: set[int] = field(default_factory=set)  # the row's long cells
    dropped: bool = False
    number: int = 0
    column: int = 0
    span: int = 1  # columns and rows the open cell covers
    down: int = 1
    covered: dict[int, int] = field(default_factory=dict)  # column -> the last row a cell above covers


class Lines:
    """Builds the lines. Text goes in with `text`; blocks, cells and boxes open and close around it."""

    def __init__(self, limit: int, too_long: str):
        self.limit, self.too_long = limit, too_long
        self.size = 0
        self.left_out: dict[str, int] = {}
        self.headings: dict[int, int] = {}  # of the part being read, outside its tables and boxes; no line shows them
        self._sinks = [_Sink()]
        self._tables: list[_Table] = []

    def leave_out(self, what: str) -> None:
        self.left_out[what] = self.left_out.get(what, 0) + 1

    def _grow(self, n: int) -> None:
        self.size += n
        if self.size > self.limit:
            raise TooLong(self.too_long)

    # ---- text

    def text(self, s: str, *, raw: bool = False, struck: bool = False, raised: bool = False) -> None:
        if not s:
            return
        sink = self._sinks[-1]
        solid = bool(s.strip())
        if solid:
            self._grow(len(s))
            if sink.bullet:
                sink.cur.insert(0, "- ")
                sink.bullet = False
            if sink.struck and not struck:
                sink.cur.append("]")
                sink.struck = False
            elif struck and not sink.struck:
                sink.cur.append("[struck out: ")
                sink.struck = True
            if raised and not sink.raised and _RAISED.match(s.lstrip()):
                sink.cur.append("^")
                s = s.lstrip()
            sink.raised = raised
        elif sum(map(len, sink.cur[-1:])) > 1000:
            return  # a run of blanks as long as this says nothing more
        sink.raw = sink.raw or raw
        sink.cur.append(s)

    def bullet(self, on: bool = True) -> None:
        """The line about to start is a list's entry."""
        sink = self._sinks[-1]
        sink.bullet = on and not any(s.strip() for s in sink.cur)

    def heading(self, level: int) -> None:
        """The next line is a heading of this level; 0 for none."""
        self._sinks[-1].heading = level

    def end_line(self) -> None:
        sink = self._sinks[-1]
        if sink.struck:
            sink.cur.append("]")
        line = unicodedata.normalize("NFC", "".join(sink.cur)).translate(_CLEAN)
        line = line.rstrip() if sink.raw else re.sub(r"[^\S\t]+", " ", line.replace("\n", " ")).strip()
        if line.strip():
            if sink.heading and sink is self._sinks[0]:
                self.headings[len(sink.lines)] = sink.heading
            sink.heading = 0
            sink.lines.append(line)
        sink.cur, sink.raw, sink.struck, sink.raised, sink.bullet = [], False, False, False, False
        if sink.after:
            sink.lines += sink.after
            sink.after = []

    # ---- tables

    def begin_table(self) -> None:
        self.end_line()
        if len(self._tables) >= MAX_TABLES:
            raise ConvertError("its tables are nested too deeply; save it as PDF", NOT_READABLE)
        self._tables.append(_Table())

    def end_table(self) -> None:
        self._tables.pop()
        self._sinks[-1].nested = True

    def begin_row(self) -> None:
        t = self._tables[-1]
        t.row, t.apart, t.dropped, t.column = [], set(), False, 0
        t.number += 1

    def drop_row(self) -> None:
        self._tables[-1].dropped = True

    def _covered(self, t: _Table) -> None:
        """Hold the place of each cell above that reaches down into this row."""
        while t.covered.get(t.column, 0) >= t.number:
            self._grow(len(CELL))
            t.row.append([])
            t.column += 1

    def begin_cell(self, span: int = 1, down: int = 1) -> None:
        t = self._tables[-1]
        self._covered(t)
        t.down = min(max(down, 1), MAX_SPAN)
        self.cell_span(span)
        self._sinks.append(_Sink())

    def cell_span(self, span: int) -> None:
        self._tables[-1].span = min(max(span, 1), MAX_SPAN)

    def end_cell(self) -> None:
        self.end_line()
        sink, t = self._sinks.pop(), self._tables[-1]
        self._grow(len(CELL) * t.span)
        if len(sink.lines) > (1 if sink.nested else LONG_CELL):
            t.apart.add(len(t.row))
        t.row += [sink.lines, *([] for _ in range(t.span - 1))]
        if t.down > 1:
            t.covered.update((c, t.number + t.down - 1) for c in range(t.column, t.column + t.span))
        t.column += t.span

    def end_row(self) -> None:
        t, sink = self._tables[-1], self._sinks[-1]
        self.end_line()
        row, t.row = t.row or [], None
        if t.dropped:
            return
        most = SHORT_CELL if t.apart else LONG_CELL
        joined = [n for n, cell in enumerate(row) if cell and n not in t.apart and len(cell) <= most]
        if len(joined) < 2:
            joined = []
        on = set(joined)
        for n, cell in enumerate(row):
            if n not in on:
                sink.lines += cell
            elif n == joined[0]:
                line = CELL.join(" ".join(c) if i in on else "" for i, c in enumerate(row))
                sink.lines.append(re.sub(" {2,}", " ", line).strip().rstrip(" |"))

    # ---- text boxes

    def begin_box(self) -> None:
        self._sinks.append(_Sink())

    def end_box(self, label: str) -> None:
        self.end_line()
        lines = self._sinks.pop().lines
        self._grow(len(label) * len(lines))
        self._sinks[-1].after += [label + line for line in lines]

    def take(self) -> list[str]:
        """The lines so far; the next part starts afresh, within the same limit."""
        self.end_line()
        sink = self._sinks[0]
        lines, sink.lines = sink.lines, []
        return lines


def convert(path: Path, fmt: str, limit: int, too_long: str) -> Converted:
    """The file's lines. Raises ConvertError, in fixed words that quote nothing of the file."""
    if fmt == "docx":
        from diagnoser import docx_lines

        out = docx_lines.read(path, limit, too_long)
    else:
        from diagnoser import html_lines

        out = html_lines.read(path, limit, too_long)
    if not out.lines and out.left_out.get(PICTURES):
        raise ConvertError("it holds only pictures, so there is no text to read; open it and save it as PDF")
    return out
