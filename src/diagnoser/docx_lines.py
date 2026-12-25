"""A Word file (`.docx`) as lines, by the standard library's zip and XML readers.

- **Nothing outside the file is read.** Linked pictures, templates and files are never opened. A part with a DOCTYPE
  is refused, so no entity is ever declared; the bytes unpacked are capped across the whole file, whatever the sizes
  its directory claims.
- **As the finished page reads:** tracked insertions stay and tracked deletions go, hidden text goes, comments go.
  Each is counted, and Review says so. Struck-out text that isn't a tracked change stays, marked.
- **Around the text:** headers come first, marked `[header]`; a text box follows the paragraph it hangs on, marked
  `[text box]`; footers, footnotes and endnotes come last, marked, and a note's mark in the text is `^1` (`^e1` for an
  endnote), so "5.4" with a footnote never reads as 5.41.
- **Not text:** pictures, charts and embedded files are counted and left out.
"""

from __future__ import annotations

import posixpath
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path
from xml.parsers import expat

from diagnoser.doclines import (
    COMMENTS, DELETED, EMBEDDED, HIDDEN, IS_ENCRYPTED, MAX_DEPTH, NOT_READABLE, PICTURES, Converted, ConvertError, Lines,
    symbol_font, symbols,
)

MAX_FILE = 100_000_000  # bytes on disk; what is unpacked has its own limit
MAX_UNPACKED = 20_000_000  # bytes of XML, over every part that is read
MAX_ENTRIES, MAX_DIRECTORY = 10_000, 2_000_000
_CHUNK = 65_536
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

_BAD = "the Word file can't be opened; open it in Word and save it again, or save it as PDF"
_LOCKED = "the Word file is locked with a password; save a copy without one, or save it as PDF"
_BIG = "the Word file unpacks to more than this app reads; save it as PDF"

_PREFIX = {
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main": "w",
    "http://purl.oclc.org/ooxml/wordprocessingml/main": "w",
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships": "r",
    "http://purl.oclc.org/ooxml/officeDocument/relationships": "r",
    "http://schemas.openxmlformats.org/officeDocument/2006/math": "m",
    "http://purl.oclc.org/ooxml/officeDocument/math": "m",
    "http://schemas.openxmlformats.org/markup-compatibility/2006": "mc",
    "http://schemas.openxmlformats.org/package/2006/relationships": "rel",
    "http://schemas.openxmlformats.org/drawingml/2006/picture": "pic",
    "http://purl.oclc.org/ooxml/drawingml/picture": "pic",
    "http://schemas.openxmlformats.org/drawingml/2006/chart": "c",
    "http://purl.oclc.org/ooxml/drawingml/chart": "c",
    "http://schemas.openxmlformats.org/drawingml/2006/diagram": "dgm",
    "http://purl.oclc.org/ooxml/drawingml/diagram": "dgm",
    "urn:schemas-microsoft-com:vml": "v",
}
# Subtrees that are not the document's text: what a property was before a tracked change, a field's settings, the
# second copy of a drawing for older programs, the pronunciation above a word.
_SKIPPED = frozenset((
    "w:rPrChange", "w:pPrChange", "w:tblPrChange", "w:tblPrExChange", "w:trPrChange", "w:tcPrChange", "w:sectPrChange",
    "w:tblGridChange", "w:numberingChange", "w:sdtPr", "w:rt", "w:moveFrom",
))
_PICTURES = frozenset(("pic:pic", "v:imagedata", "c:chart", "dgm:relIds", "w:contentPart"))
_EMBEDDED = frozenset(("w:object", "w:altChunk", "w:subDoc"))
_BOXES = str.maketrans({"\u2611": "[x]", "\u2612": "[x]", "\u2610": "[ ]"})


def _bad(message: str = _BAD, problem: str = NOT_READABLE) -> ConvertError:
    return ConvertError(message, problem)


# ---- the zip package


class _Package:
    def __init__(self, archive: zipfile.ZipFile):
        self.archive = archive
        self.left = MAX_UNPACKED
        self.parts: dict[str, zipfile.ZipInfo | None] = {}  # None: two entries share the name
        for info in archive.infolist():
            key = info.filename.lower()
            self.parts[key] = None if key in self.parts else info

    def has(self, name: str) -> bool:
        return name.lower() in self.parts

    def feed(self, name: str, parser) -> None:
        info = self.parts.get(name.lower())
        if info is None or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise _bad()
        if info.flag_bits & 0x1:
            raise _bad(_LOCKED, IS_ENCRYPTED)
        with self.archive.open(info) as part:
            while data := part.read(_CHUNK):
                self.left -= len(data)
                if self.left < 0:
                    raise _bad(_BIG)
                parser.Parse(data, False)
        parser.Parse(b"", True)

    def relations(self, part: str) -> dict[str, tuple[str, str]]:
        """id -> (the last word of its type, the part it names); links out of the file are left out."""
        folder, name = posixpath.split(part)
        path = posixpath.join(folder, "_rels", name + ".rels")
        out: dict[str, tuple[str, str]] = {}
        if not self.has(path):
            return out

        def start(q: str, attrs: dict[str, str]) -> None:
            if q == "rel:Relationship" and attrs.get("TargetMode") != "External":
                target = posixpath.normpath(posixpath.join("/" + folder, attrs.get("Target", ""))).lstrip("/")
                out[attrs.get("Id", "")] = (attrs.get("Type", "").rsplit("/", 1)[-1], target)

        self.feed(path, _parser(start))
        return out


def _directory_ok(path: Path) -> bool:
    """The zip's list of files is of an ordinary size: Python reads all of it before anything can be checked."""
    size = path.stat().st_size
    with path.open("rb") as f:
        f.seek(max(0, size - 65_557))
        tail = f.read()
    at = len(tail) - 22
    if at < 0 or tail[at:at + 4] != b"PK\x05\x06" or tail[-2:] != b"\0\0":
        at = tail.rfind(b"PK\x05\x06")
    if at < 0 or len(tail) - at < 22 or (at >= 20 and tail[at - 20:at - 16] == b"PK\x06\x07"):
        return False
    entries, length = int.from_bytes(tail[at + 10:at + 12], "little"), int.from_bytes(tail[at + 12:at + 16], "little")
    return entries <= MAX_ENTRIES and length <= MAX_DIRECTORY


# ---- the XML


def _short(name: str) -> str:
    uri, _, local = name.rpartition(" ")
    return f"{_PREFIX.get(uri, '?')}:{local}" if uri else local


def _parser(start, end=None, chars=None):
    parser = expat.ParserCreate(namespace_separator=" ")
    parser.buffer_text = True

    def refuse(*_) -> None:
        raise _bad()

    parser.StartDoctypeDeclHandler = refuse
    parser.StartElementHandler = lambda name, attrs: start(_short(name), {_short(k): v for k, v in attrs.items()})
    if end is not None:
        parser.EndElementHandler = lambda name: end()
    if chars is not None:
        parser.CharacterDataHandler = chars
    return parser


def _on(attrs: dict[str, str]) -> bool:
    return attrs.get("w:val", "true").strip().lower() not in ("0", "false", "off", "none")


def _number(attrs: dict[str, str], key: str = "w:val") -> int:
    value = attrs.get(key, "").strip()
    return int(value) if value.isascii() and value.isdigit() and len(value) < 6 else 1


class _Look:
    """How a run or a style shows its text. None: it doesn't say."""

    __slots__ = ("hidden", "struck", "raised", "font", "listed", "outline", "based")

    def __init__(self) -> None:
        self.hidden: bool | None = None
        self.struck: bool | None = None
        self.raised: bool | None = None
        self.font: str | None = None
        self.listed: bool | None = None
        self.outline: int | None = None  # a heading's level, from 1; 10 is ordinary text
        self.based = ""

    def read(self, q: str, attrs: dict[str, str]) -> None:
        if q == "w:vanish":
            self.hidden = _on(attrs)
        elif q in ("w:strike", "w:dstrike"):
            self.struck = _on(attrs) or bool(self.struck)
        elif q == "w:vertAlign":
            self.raised = attrs.get("w:val") == "superscript"
        elif q == "w:rFonts":
            self.font = attrs.get("w:ascii", self.font)
        elif q == "w:numId":
            self.listed = attrs.get("w:val") != "0"
        elif q == "w:outlineLvl":
            self.outline = _number(attrs) + 1

    def under(self, other: "_Look | None") -> None:
        """Take from `other` what this one doesn't say."""
        for name in ("hidden", "struck", "raised", "font", "listed", "outline"):
            if other is not None and getattr(self, name) is None:
                setattr(self, name, getattr(other, name))


def _styles(package: _Package, part: str) -> dict[str, _Look]:
    styles: dict[str, _Look] = {}
    stack: list[str] = []
    current: list[_Look] = []

    def start(q: str, attrs: dict[str, str]) -> None:
        if len(stack) >= MAX_DEPTH:
            raise _bad()
        stack.append(q)
        if q == "w:style":
            current[:] = [styles.setdefault(attrs.get("w:styleId", ""), _Look())]
        elif current and not any(s in _SKIPPED or s == "w:tblStylePr" for s in stack):
            if q == "w:basedOn":
                current[0].based = attrs.get("w:val", "")
            else:
                current[0].read(q, attrs)

    def end() -> None:
        if stack.pop() == "w:style":
            current.clear()

    package.feed(part, _parser(start, end))
    for look in styles.values():
        seen, base = {id(look)}, styles.get(look.based)
        while base is not None and id(base) not in seen and len(seen) < 20:
            look.under(base)
            seen.add(id(base))
            base = styles.get(base.based)
    return styles


class _Text:
    """Reads one part's text into `lines`; one object serves every part, so the notes are numbered across them."""

    def __init__(self, package: _Package, lines: Lines, styles: dict[str, _Look]):
        self.package, self.lines, self.styles = package, lines, styles
        self.headers: list[str] = []  # relation ids, in the order the sections name them
        self.footers: list[str] = []
        self.marks: dict[str, dict[str, str]] = {"footnote": {}, "endnote": {}}  # note id -> its mark in the text
        self.notes: dict[str, list[str]] = {}
        self._start_part("")

    def _start_part(self, root: str) -> None:
        self.root = root
        self.stack: list[tuple[str, Callable[[], None] | None]] = []
        self.within: list[str] = []  # the open tables, rows, cells and boxes
        self.runs: list[_Look] = [_Look()]
        self.paragraphs: list[_Look] = []
        self.joined: list[bool] = []  # the paragraph's end was deleted, so the next one runs on
        self.choices: list[bool] = []  # an AlternateContent's first Choice was read
        self.form: dict | None = None
        self.skip = 0  # open elements inside a skipped one
        self.skipping: str | None = None  # what the skipped text counts as
        self.last_out: str | None = None  # so text left out in pieces counts once
        self.raised = 0

    def read(self, part: str, root: str) -> list[str]:
        self._start_part(root)
        self.package.feed(part, _parser(self._start, self._end, self._chars))
        return self.lines.take()

    # ---- text

    def _leave_out(self, what: str) -> None:
        if self.last_out != what:
            self.lines.leave_out(what)
            self.last_out = what

    def _say(self, text: str) -> None:
        look = self.runs[-1]
        if look.hidden or (self.within and self.within[-1] == "covered"):
            if text.strip():
                self._leave_out(HIDDEN)
            return
        if text.strip():
            self.last_out = None
        self.lines.text(text, struck=bool(look.struck), raised=bool(look.raised or self.raised))

    def _chars(self, data: str) -> None:
        if self.skip:
            if self.skipping and data.strip():
                self._leave_out(self.skipping)
            return
        if self.stack and self.stack[-1][0] in ("w:t", "m:t"):
            self._say(symbols(data, symbol_font(self.runs[-1].font)).translate(_BOXES))

    # ---- elements

    def _skip(self, counted_as: str | None = None) -> None:
        self.skip, self.skipping = 1, counted_as

    def _end(self) -> None:
        if self.skip:
            self.skip -= 1
            return
        _, close = self.stack.pop()
        if close is not None:
            close()

    def _start(self, q: str, attrs: dict[str, str]) -> None:
        if self.skip:
            self.skip += 1
            return
        if not self.stack and q != self.root:
            raise _bad()
        if len(self.stack) >= MAX_DEPTH:
            raise ConvertError("its parts are nested too deeply; save it as PDF", NOT_READABLE)
        parent = self.stack[-1][0] if self.stack else ""
        close: Callable[[], None] | None = None
        if q in _SKIPPED and not (q == "w:moveFrom" and parent == "w:rPr"):
            return self._skip()
        if q == "w:del" and parent not in ("w:rPr", "w:trPr"):
            return self._skip(DELETED)
        if q in _EMBEDDED:
            self.lines.leave_out(EMBEDDED)
            return self._skip()
        if q in _PICTURES:
            self.lines.leave_out(PICTURES)
            return self._skip()
        if parent == "w:rPr":
            self._run_property(q, attrs)
        elif q == "w:p":
            self.paragraphs.append(_Look())
            self.joined.append(False)
            close = self._end_paragraph
        elif q in ("w:r", "m:r"):
            look = _Look()
            self.runs.append(look)
            close = self._end_run
        elif q == "w:rPr":
            if parent in ("w:r", "m:r"):
                close = self._styled
        elif q == "w:t" or q == "m:t":
            if parent == "w:r":
                self._styled()
        elif q == "mc:AlternateContent":
            self.choices.append(False)
            close = self._end_choices
        elif q in ("mc:Choice", "mc:Fallback") and self.choices:
            if self.choices[-1]:
                return self._skip()
            self.choices[-1] = True
        elif parent == "w:r":
            self._styled()
            self._in_run(q, attrs)
        elif parent == "w:pPr" or parent == "w:numPr":
            self._paragraph_property(q, attrs)
        elif q in ("w:tbl", "w:tr", "w:tc"):
            close = self._table_part(q)
        elif parent in ("w:trPr", "w:tcPr"):
            self._table_property(q, attrs)
        elif q == "w:txbxContent":
            self.lines.begin_box()
            self.within.append("box")
            self.runs.append(_Look())
            close = self._end_box
        elif q in ("w:headerReference", "w:footerReference"):
            (self.headers if q == "w:headerReference" else self.footers).append(attrs.get("r:id", ""))
        elif q in ("w:footnote", "w:endnote"):
            kind, note = q[2:], attrs.get("w:id", "")
            if note not in self.marks[kind] or attrs.get("w:type", "normal") != "normal":
                return self._skip()
            close = lambda: self.notes.__setitem__(note, self.lines.take())  # noqa: E731
        elif q == "m:sup":
            self.raised += 1
            close = self._end_raised
        elif q == "m:den":
            self._say("/")
        elif self.form is not None:
            self._form_field(q, attrs)
        elif q == "w:ffData":
            self.form = {"entries": []}
            close = self._end_form
        self.stack.append((q, close))

    def _grandparent(self) -> str:
        return self.stack[-2][0] if len(self.stack) > 1 else ""

    def _run_property(self, q: str, attrs: dict[str, str]) -> None:
        holder = self._grandparent()
        if holder in ("w:r", "m:r"):
            look = self.runs[-1]
            if q == "w:rStyle":
                look.based = attrs.get("w:val", "")
            else:
                look.read(q, attrs)
        elif holder == "w:pPr" and q in ("w:del", "w:moveFrom") and self.joined:
            self.joined[-1] = True

    def _styled(self) -> None:
        """Before a run's first text: what it doesn't say itself, its style says, then its paragraph's."""
        look = self.runs[-1]
        look.under(self.styles.get(look.based))
        look.under(self.paragraphs[-1] if self.paragraphs else None)

    def _in_run(self, q: str, attrs: dict[str, str]) -> None:
        if q in ("w:tab", "w:ptab"):
            self._say("\t")
        elif q in ("w:br", "w:cr"):
            self.lines.end_line()
        elif q == "w:noBreakHyphen":
            self._say("-")
        elif q == "w:sym":
            code = attrs.get("w:char", "")
            try:
                char = chr(int(code, 16))
            except (ValueError, OverflowError):
                char = "\uf000"
            self._say(symbols(char, symbol_font(attrs.get("w:font"))).translate(_BOXES))
        elif q in ("w:footnoteReference", "w:endnoteReference"):
            marks = self.marks[q[2:-9]]
            note = attrs.get("w:id", "")
            if "w:customMarkFollows" in attrs and _on({"w:val": attrs["w:customMarkFollows"]}):
                marks.setdefault(note, "")  # the author's own mark is ordinary text here and in the note
            elif not self.runs[-1].hidden:
                marks.setdefault(note, f"^{'e' if q == 'w:endnoteReference' else ''}{len(marks) + 1}")
                self.lines.text(marks[note])
        elif q == "w:commentReference":
            self.lines.leave_out(COMMENTS)

    def _paragraph_property(self, q: str, attrs: dict[str, str]) -> None:
        if not self.paragraphs:
            return
        look = self.paragraphs[-1]
        if q == "w:pStyle":
            look.under(self.styles.get(attrs.get("w:val", "")))
            if look.listed:
                self.lines.bullet()
        elif q == "w:numId":
            look.read(q, attrs)
            self.lines.bullet(bool(look.listed))
        elif q == "w:outlineLvl":
            look.read(q, attrs)
        if look.outline is not None:
            self.lines.heading(look.outline if look.outline < 10 else 0)

    # ---- closing

    def _end_paragraph(self) -> None:
        self.paragraphs.pop()
        if not self.joined.pop():
            self.lines.end_line()
            self.lines.heading(0)

    def _end_run(self) -> None:
        self.runs.pop()

    def _end_box(self) -> None:
        self.runs.pop()
        self.within.pop()
        self.lines.end_box("[text box] ")

    def _end_choices(self) -> None:
        self.choices.pop()

    def _end_raised(self) -> None:
        self.raised -= 1

    # ---- tables

    def _table_part(self, q: str) -> Callable[[], None]:
        inside = self.within[-1] if self.within else ""
        lines = self.lines
        if q == "w:tbl" and inside not in ("table", "row"):
            lines.begin_table()
            self.within.append("table")
            return lambda: (self.within.pop(), lines.end_table())
        if q == "w:tr" and inside == "table":
            lines.begin_row()
            self.within.append("row")
            return lambda: (self.within.pop(), lines.end_row())
        if q == "w:tc" and inside == "row":
            lines.begin_cell()
            self.within.append("cell")
            return lambda: (self.within.pop(), lines.end_cell())
        raise _bad()

    def _table_property(self, q: str, attrs: dict[str, str]) -> None:
        inside = self.within[-1] if self.within else ""
        if inside == "row" and q == "w:del":
            self.lines.drop_row()
            self._leave_out(DELETED)
        elif inside == "row" and q == "w:hidden" and _on(attrs):
            self.lines.drop_row()
            self._leave_out(HIDDEN)
        elif inside == "row" and q == "w:gridBefore" and (n := _number(attrs)):
            self.lines.begin_cell(n)
            self.lines.end_cell()
        elif inside == "cell" and q == "w:gridSpan":
            self.lines.cell_span(_number(attrs))
        elif inside == "cell" and q == "w:vMerge" and attrs.get("w:val", "continue") != "restart":
            self.within[-1] = "covered"  # Word shows only the first of the merged cells

    # ---- the older form fields, whose state is not text

    def _form_field(self, q: str, attrs: dict[str, str]) -> None:
        if q == "w:checkBox":
            self.form["box"] = False
        elif q in ("w:default", "w:checked") and "box" in self.form:
            if q == "w:checked" or "checked" not in self.form:
                self.form["box"] = _on(attrs)
            if q == "w:checked":
                self.form["checked"] = True
        elif q in ("w:default", "w:result") and "list" in self.form:
            if q == "w:result" or not self.form["list"]:
                self.form["list"] = _number(attrs)
        elif q == "w:ddList":
            self.form["list"] = 0
        elif q == "w:listEntry":
            self.form["entries"].append(attrs.get("w:val", ""))

    def _end_form(self) -> None:
        form, self.form = self.form or {}, None
        if "box" in form:
            self._say("[x] " if form["box"] else "[ ] ")
        elif "list" in form and form["list"] < len(form["entries"]):
            self._say(form["entries"][form["list"]])


def _marked(label: str, blocks: list[list[str]]) -> list[str]:
    """Each line with its label; a header repeated for the first or the even pages comes out once."""
    out: list[str] = []
    seen: set[tuple[str, ...]] = set()
    for block in blocks:
        if tuple(block) not in seen:
            seen.add(tuple(block))
            out += [label + line for line in block]
    return out


def _document(package: _Package, lines: Lines) -> tuple[list[str], dict[int, int]]:
    main = next((t for kind, t in package.relations("").values() if kind == "officeDocument"), None)
    if main is None:
        raise _bad()
    related = package.relations(main)
    of_kind = {kind: target for kind, target in reversed(related.values())}
    styles = _styles(package, of_kind["styles"]) if package.has(of_kind.get("styles", "")) else {}
    text = _Text(package, lines, styles)
    body = text.read(main, "w:document")
    headings, lines.headings = lines.headings, {}

    def around(ids: list[str], root: str) -> list[list[str]]:
        targets = dict.fromkeys(related[i][1] for i in ids if i in related and package.has(related[i][1]))
        return [text.read(t, root) for t in targets]

    out = _marked("[header] ", around(text.headers, "w:hdr"))
    headings = {len(out) + i: level for i, level in headings.items()}
    out += body
    out += _marked("[footer] ", around(text.footers, "w:ftr"))
    for kind in ("footnote", "endnote"):
        marks, part = text.marks[kind], of_kind.get(kind + "s", "")
        if not marks or not package.has(part):
            continue
        text.notes = {}
        text.read(part, f"w:{kind}s")
        for note, mark in marks.items():
            label = f"[{kind}] {mark} " if mark else f"[{kind}] "
            out += [label + line for line in text.notes.get(note, [])]
    return out, headings


def read(path: Path, limit: int, too_long: str) -> Converted:
    if path.stat().st_size > MAX_FILE:
        raise ConvertError(f"the Word file is over {MAX_FILE // 1_000_000} MB; save it as PDF")
    with path.open("rb") as f:
        if f.read(8) == _OLE:
            locked = "EncryptedPackage".encode("utf-16-le") in f.read()
            raise _bad(_LOCKED, IS_ENCRYPTED) if locked else _bad()
    lines = Lines(limit, too_long)
    try:
        if not _directory_ok(path):
            raise _bad()
        with zipfile.ZipFile(path) as archive:
            out, headings = _document(_Package(archive), lines)
    except (zipfile.BadZipFile, zlib.error, expat.ExpatError, EOFError, KeyError, ValueError, LookupError,
            NotImplementedError, RuntimeError):
        raise _bad() from None
    return Converted(out, left_out=lines.left_out, headings=headings)
