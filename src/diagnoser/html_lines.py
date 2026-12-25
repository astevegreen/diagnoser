"""A saved web page (`.html`, `.htm`) as lines: the text a reader sees, by the standard library's HTML parser.

- **Nothing is fetched or run.** Links, pictures, frames and stylesheets are never followed; a link's address is
  dropped, since a portal's can hold an account.
- **Left out:** scripts, styles, comments, templates, what a browser without scripts would show, and text hidden in
  the page's own markup (`hidden`, or a `style` that hides it). A class that a separate stylesheet hides can't be
  seen here and stays in. Review says how many hidden passages were left out: a portal can hide a folded section.
- **Kept as printed:** a form's typed values, `[x]` and `[ ]` for its boxes, and the chosen entry of a list, so an
  unticked condition doesn't read as a present one.
- **Encoding:** a BOM decides, else strict UTF-8, else the charset the page declares when it is a known one, else
  Windows-1252, which Review marks as a guess.

A page's tags are often left open. An element is closed when a browser would close it, so a hidden paragraph doesn't
hide the ones after it.
"""

from __future__ import annotations

import codecs
import re
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path

from diagnoser.doclines import HIDDEN, MAX_DEPTH, NOT_READABLE, PICTURES, Converted, ConvertError, Lines, symbol_font, symbols
from diagnoser.textfile import CP1252, Binary, decode, has_utf16_bom

MAX_FILE = 10_000_000  # bytes of markup; a longer page is mostly pictures written into it
MAX_TAGS = 300_000

_VOID = frozenset("area base basefont bgsound br col embed frame hr img input keygen link meta param source track wbr".split())
_BLOCK = frozenset(
    "address article aside blockquote body caption center dd details dialog dir div dl dt fieldset figcaption figure footer form "
    "h1 h2 h3 h4 h5 h6 header hgroup html legend li listing main menu nav ol optgroup p plaintext pre search section summary table "
    "tbody td tfoot th thead title tr ul xmp".split()
)
_DROPPED = frozenset("script style template noscript svg canvas audio video object embed iframe datalist noframes noembed applet".split())
_PICTURES = frozenset("img canvas object embed iframe".split())
_RAW = frozenset(("pre", "textarea", "xmp", "listing", "plaintext"))
_STRUCK = frozenset(("s", "strike", "del"))
_CELL = frozenset(("td", "th", "caption"))
_CELL_SCOPE = _CELL | {"table"}
_TABLE_PARTS = _CELL | {"tr", "tbody", "thead", "tfoot"}
_LISTS = frozenset(("ul", "ol", "menu", "dir"))
_TYPED = frozenset(("", "text", "number", "date", "datetime-local", "month", "week", "time", "email", "tel", "url", "search"))

_HIDING = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|mso-hide\s*:\s*all"
    r"|opacity\s*:\s*0*\.?0+\s*(?:!|;|$)|font-size\s*:\s*0*\.?0+\s*(?:[a-z%]+\s*)?(?:!|;|$))", re.IGNORECASE)
_FONT = re.compile(r"(?:^|;)\s*font(?:-family)?\s*:\s*([^;]+)", re.IGNORECASE)
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_DECLARED = re.compile(rb"<meta[^>]{0,300}?charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:-]{1,40})", re.IGNORECASE)
_CHARSETS = re.compile(r"windows-?125[0-8]|cp125[0-8]|iso-?8859-?\d{1,2}|latin-?\d|us-ascii|koi8-[ru]|gb2312|gbk|gb18030|big5(?:-hkscs)?"
                       r"|shift_jis|euc-jp|euc-kr", re.IGNORECASE)
_AS_1252 = re.compile(r"iso-?8859-?1|latin-?1|us-ascii|windows-?1252|cp1252", re.IGNORECASE)  # as every browser reads these


def page_text(data: bytes) -> tuple[str, str]:
    """(markup, encoding). "cp1252" is a guess; a charset the page declares is named as declared."""
    if not has_utf16_bom(data) and b"\x00" in data:
        raise Binary("a NUL byte")
    try:
        text, encoding = decode(data)
    except UnicodeDecodeError:
        text, encoding = None, CP1252
    if encoding == CP1252 and (m := _DECLARED.search(data[:8192])):
        name = m.group(1).decode("ascii")
        if _CHARSETS.fullmatch(name):
            try:
                text = data.decode("cp1252" if _AS_1252.fullmatch(name) else codecs.lookup(name).name)
                encoding = f"{name.lower()}, as the page declares"
            except (UnicodeDecodeError, LookupError):
                pass
    if text is None:
        raise ConvertError("its bytes don't decode as UTF-8, UTF-16, Windows-1252 or the charset it declares", NOT_READABLE)
    return text.replace("\r\n", "\n").replace("\r", "\n"), encoding


def _hides(tag: str, attrs: dict[str, str]) -> bool:
    if "hidden" in attrs or (tag == "dialog" and "open" not in attrs):
        return True
    style = attrs.get("style")
    return bool(style and _HIDING.search(_CSS_COMMENT.sub("", style[:5000])))


def _font(tag: str, attrs: dict[str, str]) -> str | None:
    """The font the element names, "" when it names none. A `font:` shorthand is only ever an ordinary font here."""
    named = _FONT.findall(attrs.get("style", ""))
    return named[-1] if named else attrs.get("face", "") if tag == "font" else ""


def _whole(value: str | None) -> int:
    m = re.match(r"\s*(\d{1,4})", value or "")
    return int(m.group(1)) if m else 1


class _Open:
    __slots__ = ("tag", "hidden", "close")

    def __init__(self, tag: str, hidden: bool, close: Callable[[], None] | None = None):
        self.tag, self.hidden, self.close = tag, hidden, close


_HEADINGS = frozenset("h1 h2 h3 h4 h5 h6".split())


class _Page(HTMLParser):
    def __init__(self, lines: Lines):
        super().__init__(convert_charrefs=True)
        self.lines = lines
        self.stack: list[_Open] = []
        self.open: dict[str, int] = {}  # tag -> how many are open, so a stray end tag costs nothing
        self.tags = 0
        self.hidden = 0  # open elements that hide what they hold
        self.uncounted = False  # inside text the page hides, not yet counted as left out
        self.raw = self.struck = self.raised = 0
        self.fonts: list[str | None] = [None]  # what `symbol_font` says of the open elements that name a font
        self.options: list[list] | None = None  # the open list's entries: [chosen, text]
        self.drop_down = True  # the open list shows its first entry when none is chosen

    # ---- the open elements

    def _find(self, tags, stops=frozenset()) -> int | None:
        """The innermost open element among `tags`, looking no further out than one of `stops`."""
        if not any(self.open.get(t) for t in tags):
            return None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i].tag in tags:
                return i
            if self.stack[i].tag in stops:
                return None
        return None

    def _close_to(self, i: int | None) -> None:
        while i is not None and len(self.stack) > i:
            top = self.stack.pop()
            self.open[top.tag] -= 1
            self.hidden -= top.hidden
            if top.close is not None:
                top.close()

    def _push(self, tag: str, hidden: bool, close: Callable[[], None] | None = None) -> None:
        if len(self.stack) >= MAX_DEPTH:
            raise ConvertError("its elements are nested too deeply; save it as PDF", NOT_READABLE)
        self.stack.append(_Open(tag, hidden, close))
        self.open[tag] = self.open.get(tag, 0) + 1
        self.hidden += hidden

    def _close_implied(self, tag: str) -> None:
        """Close what a browser closes when `tag` starts."""
        if tag in ("td", "th", "caption"):
            self._close_to(self._find(_CELL, {"table"}))
        elif tag == "tr":
            self._close_to(self._find({"tr", "caption"}, {"table"}))
        elif tag in ("tbody", "thead", "tfoot"):
            self._close_to(self._find({"tbody", "thead", "tfoot", "tr", "caption"}, {"table"}))
        elif tag in _BLOCK:
            self._close_to(self._find({"p"}, _CELL_SCOPE))
            if tag == "li":
                self._close_to(self._find({"li"}, _CELL_SCOPE | _LISTS))
            elif tag in ("dt", "dd"):
                self._close_to(self._find({"dt", "dd"}, _CELL_SCOPE | {"dl"}))
            elif tag == "table" and self.stack and self.stack[-1].tag in ("table", "tbody", "thead", "tfoot", "tr"):
                self._close_to(self._find({"table"}))
        elif tag in ("option", "optgroup"):
            self._close_to(self._find({"option"}, {"select"}))

    # ---- the parser's calls

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags += 1
        if self.tags > MAX_TAGS:
            raise ConvertError(f"the page has over {MAX_TAGS:,} tags; save it as PDF", NOT_READABLE)
        a: dict[str, str] = {}
        for name, value in attrs:
            a.setdefault(name, value or "")  # a browser keeps the first of two attributes with one name
        self._close_implied(tag)
        hides = _hides(tag, a)
        if tag in _PICTURES and not self.hidden and not hides and not (tag == "img" and _is_dot(a)):
            self.lines.leave_out(PICTURES)
        if tag in _VOID:
            if not self.hidden and not hides:
                self._void(tag, a)
            return
        if self.hidden or hides or tag in _DROPPED:
            if not self.hidden:
                self.uncounted = hides and tag not in _DROPPED
            elif tag in _DROPPED:
                self._push(tag, True, self._resume(self.uncounted))
                self.uncounted = False
                return
            self._push(tag, hides or tag in _DROPPED)
            return
        self._visible(tag, a)

    def _resume(self, uncounted: bool) -> Callable[[], None]:
        """A script inside a hidden passage isn't the passage's text, so it leaves the count as it was."""
        def close() -> None:
            self.uncounted = uncounted
        return close

    def _visible(self, tag: str, a: dict[str, str]) -> None:
        out = self.lines
        if tag in ("td", "th") and self._find({"table"}) is not None and self._find({"tr"}, {"table"}) is None:
            self._visible("tr", {})
        in_table = self._find({"table"}) is not None
        close: Callable[[], None] | None = None
        if tag == "table":
            out.begin_table()
            close = out.end_table
        elif tag == "tr" and in_table:
            out.begin_row()
            close = out.end_row
        elif tag in ("td", "th") and in_table:
            out.begin_cell(_whole(a.get("colspan")), _whole(a.get("rowspan")))
            close = out.end_cell
        elif tag == "select":
            self.options = []
            self.drop_down = "multiple" not in a and _whole(a.get("size")) <= 1
            close = self._end_select
        elif tag == "option" and self.options is not None:
            self.options.append(["selected" in a, a.get("label", "") if not a.get("label", "").isspace() else ""])
        elif tag in _BLOCK or tag in _RAW:
            if tag != "textarea":
                out.end_line()
            if tag == "li":
                out.bullet()
            if tag in _HEADINGS:
                out.heading(int(tag[1]))
            if tag in _RAW:
                self.raw += 1
            close = self._end_raw if tag in _RAW else self._end_heading if tag in _HEADINGS else out.end_line
        elif tag == "sup":
            self.raised += 1
            close = self._end_raised
        elif tag in _STRUCK:
            self.struck += 1
            close = self._end_struck
        if font := _font(tag, a):
            self.fonts.append(symbol_font(font))
            close = self._end_font(close)
        self._push(tag, False, close)

    def _end_font(self, close: Callable[[], None] | None) -> Callable[[], None]:
        def end() -> None:
            self.fonts.pop()
            if close is not None:
                close()
        return end

    def _end_raw(self) -> None:
        self.raw -= 1
        self.lines.end_line()

    def _end_heading(self) -> None:
        self.lines.end_line()
        self.lines.heading(0)

    def _end_raised(self) -> None:
        self.raised -= 1

    def _end_struck(self) -> None:
        self.struck -= 1

    def _end_select(self) -> None:
        options, self.options = self.options or [], None
        chosen = [text for picked, text in options if picked] or [text for _, text in options[:1] if self.drop_down]
        self._say(" " + "; ".join(" ".join(t.split()) for t in chosen) + " ")

    def _void(self, tag: str, a: dict[str, str]) -> None:
        if tag in ("br", "hr"):
            self.lines.end_line()
        elif tag == "input":
            kind = a.get("type", "").strip().lower()
            if kind in ("checkbox", "radio"):
                self._say(" [x] " if "checked" in a else " [ ] ")
            elif kind in _TYPED and a.get("value", "").strip():
                self._say(" " + a["value"] + " ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("body", "html"):  # text after them still shows
            return
        if tag in _VOID or (tag == "p" and self._find({"p"}, _CELL_SCOPE) is None):
            if tag in ("br", "p") and not self.hidden:
                self.lines.end_line()
            return
        stops = frozenset() if tag == "table" else {"table"} if tag in _TABLE_PARTS else _CELL_SCOPE
        self._close_to(self._find({tag}, stops))

    def handle_data(self, data: str) -> None:
        if self.hidden:
            if self.uncounted and data.strip():
                self.lines.leave_out(HIDDEN)
                self.uncounted = False
        elif self.options is not None:
            if self.options and self._find({"option"}, {"select"}) is not None:
                self.options[-1][1] += data
        else:
            self._say(symbols(data, self.fonts[-1]))

    def _say(self, text: str) -> None:
        if not self.raw:
            text = text.replace("\t", " ")
        for n, part in enumerate(text.split("\n") if self.raw else [text]):
            if n:
                self.lines.end_line()
            self.lines.text(part, raw=bool(self.raw), struck=bool(self.struck), raised=bool(self.raised))


def _is_dot(a: dict[str, str]) -> bool:
    """A picture of a pixel or two, put there to count visits."""
    return any(a.get(k, "").strip().removesuffix("px") in ("0", "1", "2") for k in ("width", "height"))


def read(path: Path, limit: int, too_long: str) -> Converted:
    if path.stat().st_size > MAX_FILE:
        raise ConvertError(f"the page is over {MAX_FILE // 1_000_000} MB; save it as PDF")
    text, encoding = page_text(path.read_bytes())
    lines = Lines(limit, too_long)
    page = _Page(lines)
    page.feed(text)
    page.close()
    page._close_to(0)
    return Converted(lines.take(), encoding, lines.left_out, lines.headings)
