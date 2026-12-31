"""Route B of PLAN §6.4: a Markdown, plain-text, Word or web-page document read as numbered lines.

- **Converter.** `read_document` decodes a text file (textfile.py: a BOM decides, else
  strict UTF-8, else Windows-1252), makes it NFC with LF line breaks and splits
  it into lines, numbered from 1 as `inventory` counted them. A Word file or a
  web page goes through doclines.py instead. `converter_version` names the step
  and is part of the extraction cache key.
- **Masking.** Before anything leaves the machine, `Masker` replaces the listed
  identities of every profile with `[redacted]`: names of two
  words or more, addresses, emails, and identifiers and phones of six
  characters or more. A single-word name is never masked, since it would mask
  ordinary words. Matching also ignores accents and invisible characters, as
  the scrubber does, and `Masker.lines` masks a listed text that a hyphen
  breaks at a line's end on both lines, so the line numbers stay. The marks
  doclines.py writes inside a word ("^", "[struck out: ") don't hide one.
  A listed name or address is also found where only blanks, a line's end, a
  cell separator or Markdown's marks stand between its words, or marks inside
  one (`_split_patterns`); its words are masked and what stands between stays,
  so the lines, the cells and any value beside them do too.
  A document the owner or an AI chat wrote (sending.py) gets more: what looks
  like an email, a phone number, an SSN, a street address or a labelled ID is
  masked too, a listed text of several words also where a line breaks it, and a
  listed name of one word, or one word of three letters or more of a longer
  name: as listed or with a capital letter in it, so "Will" is masked and "will"
  is not (`scrub.capitalised`). The owner sees the result before it goes.
- **Checks.** Each row's cited lines are read as one run of words with
  Markdown's marks removed, and dates are never taken as results:
  - a lab row's test name must be there (`test_name_not_on_lines`), and its
    value must be the first result after the name (`value_not_next_to_name`),
    not a reference bound on those lines (`value_is_ref_bound`) and not a
    result from another line (`value_from_other_line`). When the lines print
    no range, the row's own `ref_range` gives the bounds, and a value equal to
    one of them that appears only once on the lines is `value_is_ref_bound`.
    A comparator printed apart ("< 0.5") belongs to the number after it. A
    value without digits must follow its name, and not inside a negated
    phrase ("Detected" in "Not Detected");
  - a measurement's name and its value, sign included, must be on its lines
    (`test_name_not_on_lines`, `value_not_next_to_name`);
  - a free-text item needs 80% of its words on its lines (`text_not_on_lines`);
  - a vaccination or a procedure said to have happened is marked when its
    lines say it didn't (`may_not_have_happened`) or don't print its date
    with that precision (`date_not_printed`);
  - a condition or an allergy whose lines say it may not be so ("probable",
    "rule out", a question mark) is marked (ideas.py);
  - a questionnaire's score must be on its lines, and an antibiotic must stand
    under the organism its row names (questionnaires.py, cultures.py);
  - a row citing a line the document doesn't have is `line_not_in_document`;
  - `uncited_lines` lists the lines holding a number that no row cites.

The checks compare against the masked lines, the text the transcriber saw.
A check names a row by table, index and line, never by its text.
"""

from __future__ import annotations

import bisect
import hashlib
import itertools
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from diagnoser import cultures, doclines, family, ideas, questionnaires, text_parts
from diagnoser.checks import (_DATE, EVENTS, Check, _bare, _has_phrase, _join_spaced, _next_name, _norm, _same_value, _value_spots, check_event_lines,
                              check_event_rows, check_family_line, check_family_rows, check_flags,
                              check_homes, check_measurement_flags, check_skin_allergies, parse_range, same_result, signed_number, to_number)
from diagnoser.errors import UserError
from diagnoser.scrub import DETECTORS, _is_name, capitalised, cover, edges, fold, in_views, load_identities, mask_spans, masked_by, may_start, name_parts, one_of_terms
from diagnoser.textfile import decode, normalize

CONVERTER_VERSION = "text-1"  # of Markdown and plain text; doclines.VERSIONS has the others
MAX_LINES = 3000  # a longer text is read in parts (long_texts.py, PLAN §6.6)
MAX_BYTES = 300_000
MAX_WHOLE = 20_000_000  # bytes of a text that is read to be split into parts (long_texts.py); a longer one is refused
AROUND = 30  # lines with words, before and after a part, that are masked with it: a listed name can stand over the cut
MIN_MASKED = 6  # identifiers and phones shorter than this would mask lab values
FREE_TEXT_SHARE = 0.8  # of a free-text item's words that must be on its lines
# The shapes masked in a personal or AI document besides the list. Not `zip`: it reads the dose in "Vitamin D3 IU 50000".
PERSONAL_SHAPES = ("email", "phone", "ssn", "street", "labelled_id")
_IN_EVERY_SHAPE = re.compile(r"[\d@]")  # a line without one holds none of them; keep it true of any shape added

# The free-text fields of each table, checked against their lines.
FREE_TEXT = {
    "conditions": ("label",),
    "allergies": ("substance", "reaction"),
    "imaging_studies": ("impression", "incidental"),
    "notes": ("text",),
    "follow_ups": ("text",),
    "med_mentions": ("name_raw", "dose_raw", "sig_raw"),
    "immunizations": ("vaccine", "manufacturer", "site"),
    "procedures": ("name", "findings", "outcome", "specimen", "diagnosis", "grade", "margin"),
    "family_history": ("condition", "detail"),
    "questionnaires": ("severity",),
    "cultures": ("result",),
    "susceptibilities": ("antibiotic",),
    "ideas": ideas.IDEA_TEXT,
    "symptoms": ideas.SYMPTOM_TEXT,
}
TABLES = ("lab_results", "measurements", *FREE_TEXT)

# A whole token that is a result: a number, maybe with a flag or a unit stuck on ("112h", "5.4%"), not a digit in a
# name; or a titer ("1:40").
_RESULT = re.compile(
    r"[<>≤≥]?(?:1:\d+|(?:[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?|\.\d+)(?:[hl*]|[a-zµ%/][a-zµ%/0-9.^]*)?)"
)
_MARKS = re.compile(r"[*_`#|~]+|^\s*>+|^\s*[-+]\s+(?:\[[ xX]\]\s+)?|^\s*\d+[.)]\s+")


def converter_version(fmt: str | None) -> str:
    """The version of the step that turns a file of this format (`pages.sniff`) into lines."""
    return doclines.VERSIONS.get(fmt or "", CONVERTER_VERSION)


def read_lines(path: Path, fmt: str | None = None) -> tuple[list[str], str | None]:
    """The document's lines and the encoding that decoded it (None for a Word file)."""
    out = read_document(path, fmt)
    return out.lines, out.encoding


def read_document(path: Path, fmt: str | None = None, *, whole: bool = False) -> doclines.Converted:
    """The document's lines, how it was decoded and what was left out. `fmt` is the inventory's format; plain text
    without one. Raises UserError for a file too large, empty or unreadable. With `whole`, a text too long for one
    document is read all the same, up to MAX_WHOLE, for its parts."""
    try:
        size = path.stat().st_size
    except OSError:
        raise UserError("the file can't be read; run the inventory again") from None
    too_long = f"over {MAX_LINES:,} lines or {MAX_BYTES // 1000} KB; scan the record folders again to split it into parts"
    max_bytes, max_lines = (MAX_WHOLE, MAX_WHOLE) if whole else (MAX_BYTES, MAX_LINES)
    if whole:
        too_long = f"over {MAX_WHOLE // 1_000_000} MB of text; split it"
    if fmt in doclines.VERSIONS:
        out = doclines.convert(path, fmt, max_bytes, too_long.replace("KB", "KB of text"))
        if len(out.lines) > max_lines:
            raise doclines.TooLong(too_long.replace("KB", "KB of text"))
        if not out.lines:
            raise UserError("the text is empty")
        return out
    if size > max_bytes:
        raise doclines.TooLong(too_long)
    try:
        text, encoding = decode(path.read_bytes())
    except UnicodeDecodeError:
        raise UserError("its bytes don't decode as UTF-8, UTF-16 or Windows-1252") from None
    t = normalize(text)
    lines = (t[:-1] if t.endswith("\n") else t).split("\n") if t else []
    if len(lines) > max_lines:
        raise doclines.TooLong(too_long)
    if not any(line.strip() for line in lines):
        raise UserError("the text is empty")
    return doclines.Converted(lines, encoding)


FILE_CHANGED = "file changed since the inventory; run the inventory again"
_last_whole: tuple[tuple, doclines.Converted] | None = None  # the parts of one long file are read one after another


def _whole(path: Path, entry) -> doclines.Converted:
    """All the lines of the long file a part is from, which must be the very file it was cut from."""
    global _last_whole
    from diagnoser.inventory import sha256_file

    def check() -> None:
        try:
            if sha256_file(path) != entry.part.sha256:
                raise UserError(FILE_CHANGED)
        except OSError:
            raise UserError("the file can't be read; run the inventory again") from None

    key = (entry.part.sha256, entry.format)
    check()
    held = _last_whole
    if held is None or held[0] != key:
        held = key, read_document(path, entry.format, whole=True)
        check()  # one saved again while it was read may have given the new lines
        _last_whole = held
    return held[1]


def _part_lines(whole: doclines.Converted, entry) -> list[str]:
    lines = whole.lines[entry.part.line - 1 : entry.part.line_end]
    if text_parts.digest(lines) != entry.sha256:
        raise UserError(FILE_CHANGED)
    return lines


def read_entry(path: Path, entry) -> doclines.Converted:
    """The lines of an inventory entry's document: the file's, or for a part of a long text its own, numbered from 1.
    What a converter left out isn't placed, so it is said for each part as for the whole file."""
    if entry.part is None:
        return read_document(path, entry.format)
    whole = _whole(path, entry)
    return doclines.Converted(_part_lines(whole, entry), whole.encoding, whole.left_out)


def masked_entry(path: Path, entry, masker: "Masker") -> list[str]:
    """The lines of an inventory entry's document as they may leave this computer. A part is masked with the lines
    around it, so that a listed name or address standing over a cut is masked on both sides of it."""
    if entry.part is None:
        return masker.lines(read_document(path, entry.format).lines)
    whole = _whole(path, entry)
    _part_lines(whole, entry)
    first, end = entry.part.line - 1, entry.part.line_end
    before, after = first, end
    for step, seen in ((-1, 0), (1, 0)):
        at = first - 1 if step < 0 else end
        while 0 <= at < len(whole.lines) and seen < AROUND:
            seen += bool(re.search(r"\w", whole.lines[at]))
            before, after = (at, after) if step < 0 else (before, at + 1)
            at += step
    return masker.lines(whole.lines[before:after])[first - before : end - before]


# A line ending in a word cut by a hyphen (a soft one too), as `scrub.fold` joins it to the next line.
_CUT_WORD = re.compile(r"[^\W\d_][-\u00ad\u2010\u2011]\Z")


# What doclines.py writes into a line; a listed text is looked for with and without them.
_WRITTEN = re.compile(r"\[struck out: |\^")
_WRITTEN_STRUCK = re.compile(r"\[struck out: |\^|\]")


def _unmarked(line: str) -> tuple[str, list[int]] | None:
    """The line without the converters' marks, and where each character left of it stood; None when it holds none."""
    if not _WRITTEN.search(line):
        return None
    marks = _WRITTEN_STRUCK if "[struck out: " in line else _WRITTEN
    kept, at = [], 0
    for m in marks.finditer(line):
        kept += range(at, m.start())
        at = m.end()
    kept += range(at, len(line))
    return "".join(line[i] for i in kept), kept


def _over_lines(terms: set[str]) -> re.Pattern | None:
    """The listed texts of several words, a letter among them, with any break between their words: a line's end too."""
    out, first = [], set()
    for term in sorted(terms, key=lambda t: (-len(t), t)):
        words = [w for w in re.split(r"[\s,]+", term) if w]
        if len(words) < 2 or not any(c.isalpha() for c in term):
            continue
        orders = [words] if any(c.isdigit() for c in term) else [words, [words[-1], *words[:-1]]]
        out += [rf"(?<!\w){r'[\s,>]+'.join(map(re.escape, order))}(?!\w)" for order in orders]
        first |= {order[0][0] for order in orders}
    return re.compile(f"{may_start(first)}(?:{'|'.join(out)})", re.IGNORECASE) if out else None


# Marks that can stand inside a word: Markdown's, a tag, and what doclines.py writes.
_INLINE = r"[*~`^_\\]|\[struck out: |\]|</?[A-Za-z][^<>\n]*>"
# What can stand between two words besides blanks and commas and is no text itself: those marks, a cell's separator, a
# line's end, and what Markdown writes where a line starts (a list's mark, a quote, a heading, a table's dividing row).
_STRUCTURE = (
    r"(?<=\n)(?=[^\n]*[|:])[|: \t]*-[-:| \t]*(?=\n)|(?<=\n)[ \t]*[-=]{3,}[ \t]*(?=\n)"  # "|:-:|" has one dash
    r"|(?:(?<=\n)|(?<=>)|(?<=> ))[ \t]*(?:[-+*]|\d{1,3}[.)])(?=[ \t])"
    r"|\n|\[text box\] |\]\([^()\n]*\)|\]\[[^\[\]\n]*\]|" + _INLINE + r"|[|>#\[•◦▪●○■‣·]|==|&(?:nbsp|#160|#xa0);"
)
_STRUCTURE_RE = re.compile(_STRUCTURE)


def _split_patterns(terms: set[str]) -> dict[re.Pattern, str]:
    """For each listed name or address of several words, the patterns that find it with only blanks, commas and
    `_STRUCTURE` between its words and only `_INLINE` marks inside them; a name also last word first. One pattern each,
    so that a match of one never uses up a word of another. All the words must be there: a number is masked only as
    part of the whole address, and never one that a decimal goes on from. Each comes with the character it starts with."""
    out = {}
    for term in sorted(terms):
        words = [w for w in (w.strip("*_`~^|>#[]\\") for w in re.split(r"[\s,]+", term)) if w]
        if len(words) < 2 or not any(c.isalpha() for c in term):
            continue
        name = _is_name(term)
        for order in ([words, [words[-1], *words[:-1]]] if name else [words]):
            before, after = edges(order[0], order[-1], term) if name else (r"(?<!\w)(?<!\d[.,])", r"(?!\w)(?![.,]\d)")
            # A hyphen of the name's own may end a line.
            inside = [rf"(?:{_INLINE})*+".join(re.escape(c) + (r"(?:[ \t]*\n[ \t>]*)?" if c == "-" else "") for c in w) for w in order]
            out[re.compile(before + rf"(?:{_STRUCTURE}|[\s,])++".join(inside) + after, re.IGNORECASE)] = order[0][0]
    return out


class Masker:
    """Masks the listed identities a text document may hold before it is sent (PLAN §6.4). `split` are the listed texts
    also looked for across lines, cells and marks: the names and addresses, or every text when not given. With
    `personal`, for a document the owner or an AI chat wrote, also the `PERSONAL_SHAPES`, a listed text of any kind that
    a line break splits, and the `single` names, those of one word and the words of the longer ones."""

    def __init__(self, terms: list[str], personal: bool = False, single: list[str] | None = None, split: list[str] | None = None):
        self.terms = sorted({t.strip() for t in terms if t and t.strip()}, key=len, reverse=True)
        listed = {unicodedata.normalize("NFC", t) for t in self.terms}
        plain = listed | {f for f in (fold(t).strip() for t in listed) if f}  # "Munoz" for a listed "Muñoz"
        # The list as written and the list with its plain spellings, each on its own: what either masks is masked.
        # Each way comes with a pattern that is found wherever the way finds anything, when there is a quicker one to try
        # first: the longer list holds all of the shorter one, so a line without it needs one pass.
        self._ways: list[tuple[re.Pattern | None, list[re.Pattern]]] = []
        if self.terms:
            both = one_of_terms(plain)
            self._ways = [(None, [both])] if plain == listed else [(both, [one_of_terms(listed)]), (None, [both])]
        apart = plain if split is None else {unicodedata.normalize("NFC", t.strip()) for t in split if t and t.strip()}
        apart |= {f for f in (fold(t).strip() for t in apart) if f}
        self._split = _split_patterns(apart)
        # Every place where one of them matches, found in one pass over the text instead of one for each.
        self._split_starts = re.compile(
            f"{may_start(set(self._split.values()))}(?={'|'.join(rx.pattern for rx in self._split)})", re.IGNORECASE) if self._split else None
        self._over_lines = _over_lines(plain) if personal else None
        if personal:
            self._ways.append((_IN_EVERY_SHAPE, [DETECTORS[k] for k in PERSONAL_SHAPES]))
            names = {unicodedata.normalize("NFC", n.strip()) for n in single or []}
            names |= {fold(n).strip() for n in names}
            self._ways += [(None, [rx]) for rx in capitalised({n for n in names if len(n) > 1})]
        used = [rx for first, way in self._ways for rx in (first, *way)] + [*self._split, self._split_starts, self._over_lines]
        # A hash of every pattern it masks with: two maskers with the same one mask any text alike.
        self.version = hashlib.sha256(repr([(rx.pattern, rx.flags) if rx else None for rx in used]).encode()).hexdigest()

    @classmethod
    def from_identities(cls, path: Path, personal: bool = False) -> "Masker":
        terms: list[str] = []
        split: list[str] = []
        single: list[str] = []
        for person in load_identities(path)["profiles"].values():
            split += [n for n in person.get("names", []) if len(n.split()) >= 2] + person.get("addresses", [])
            single += [p for n in person.get("names", []) for p in ([n] if len(n.split()) == 1 else []) + name_parts(n)]
            terms += person.get("emails", [])
            terms += [t for f in ("identifiers", "phones") for t in person.get(f, []) if len(t.strip()) >= MIN_MASKED]
        return cls(terms + split, personal, single, split)

    def _listed(self, text: str) -> list[tuple[int, int]]:
        """The parts of `text` that any of the ways masks, in its own spelling or its folded one."""
        return in_views(text, lambda view: masked_by(view, [way for first, way in self._ways if first is None or first.search(view)]))

    def _spans(self, line: str) -> list[tuple[int, int]]:
        found = self._listed(line)
        if (view := _unmarked(line)) is not None:
            text, kept = view
            for s, e in self._listed(text):
                start = s
                for i in range(s + 1, e + 1):  # around a strike mark, which stays: it says which value is crossed out
                    if i == e or line[kept[i - 1] + 1:kept[i]].strip("^"):
                        found.append((kept[start], kept[i - 1] + 1))
                        start = i
        return sorted(found)

    def _split_matches(self, text: str) -> list[tuple[int, int]]:
        """What each of the `_split` patterns finds in `text`, as its own `finditer` would."""
        places = [m.start() for m in self._split_starts.finditer(text)] if self._split_starts else []
        out = []
        for rx in self._split if places else []:
            at = 0
            for place in places:
                if place >= at and (m := rx.match(text, place)):
                    out.append(m.span())
                    at = m.end()
        return out

    def _split_spans(self, text: str) -> list[tuple[int, int]]:
        """The words of each listed name or address that lines, cells or marks split, without what stands between."""
        out = []
        for start, end in in_views(text, self._split_matches):
            at = start
            for s, e in [*(m.span() for m in _STRUCTURE_RE.finditer(text, start, end)), (end, end)]:
                part = text[at:s]
                if bare := part.strip(" \t\r\f\v\u00a0,"):
                    first = at + part.index(bare)
                    out.append((first, first + len(bare)))
                at = e
        return out

    def __call__(self, line: str) -> str:
        line = unicodedata.normalize("NFC", line)
        return cover(line, sorted(self._spans(line) + self._split_spans(line)))

    def lines(self, lines: list[str]) -> list[str]:
        """Every line masked, still one for one. A listed text broken by a hyphen at a line's end is masked on both
        lines, whether the hyphen is its own ("Fern-Hollow") or only marks the break ("Fern-hollow" for "Fernhollow").
        A listed name or address is masked on every line and in every cell it is split over. A `personal` masker also
        masks a listed text of any kind of several words, a letter among them, where a line ends between two of them.
        Nothing else is matched across lines: a run of values down a column could read as a listed number."""
        lines = [unicodedata.normalize("NFC", line) for line in lines]
        spans = [self._spans(line) for line in lines]
        for n, (line, after) in enumerate(zip(lines, lines[1:], strict=False)):
            head, tail = line.rstrip(), after.lstrip()
            if not (_CUT_WORD.search(head) and tail[:1].isalpha()):
                continue
            indent = len(after) - len(tail)
            for left in (head, head[:-1]):
                for start, end in self._listed(left + tail):
                    if start < len(left) < end:
                        spans[n].append((start, len(head)))
                        spans[n + 1].append((indent, indent + end - len(left)))
        if self._split or self._over_lines is not None:
            text = "\n".join(lines)
            starts = list(itertools.accumulate((len(line) + 1 for line in lines), initial=0))
            found = self._split_spans(text)
            if self._over_lines is not None:
                found += mask_spans(text, [[self._over_lines]])
            for start, end in found:
                for n in range(bisect.bisect_right(starts, start) - 1, bisect.bisect_left(starts, end)):
                    first, last = max(start - starts[n], 0), min(end - starts[n], len(lines[n]))
                    if first < last:
                        spans[n].append((first, last))
        return [cover(line, sorted(found)) for line, found in zip(lines, spans, strict=False)]


def numbered(lines: list[str]) -> str:
    """The lines as the transcriber reads them: `<n>: <line>`."""
    return "\n".join(f"{n}: {line}" for n, line in enumerate(lines, 1))


# ---- the checks ---------------------------------------------------------------------


@dataclass
class _Token:
    word: str  # normalized
    kind: str  # result, range, date or word
    bounds: tuple[float, ...] = ()


def _tokens(text: str) -> list[_Token]:
    bare = " ".join(_MARKS.sub(" ", part) for part in text.split("\n"))
    out = []
    for t in _join_spaced([_norm(w) for w in bare.split()]):
        if not t:
            continue
        if _DATE.fullmatch(t):
            out.append(_Token(t, "date"))
        elif t.startswith("(") or t.endswith(")") or re.search(r"\d[-–]\.?\d", t):
            lo, hi = parse_range(t)
            found = tuple(b for b in (lo, hi) if b is not None)
            out.append(_Token(t, "range", found) if found else _Token(t.strip("()[]"), "result" if _RESULT.fullmatch(t.strip("()[]")) else "word"))
        elif _RESULT.fullmatch(t):
            out.append(_Token(t, "result"))
        else:
            out.append(_Token(t, "word"))
    return out


def _run(lines: list[str], row: dict) -> str | None:
    """The text of a row's lines, or None when they aren't in the document."""
    first, last = row["line"], row.get("line_end") or row["line"]
    if first > len(lines) or last > len(lines) or last < first:
        return None
    return "\n".join(lines[first - 1 : last])


def _find(seq: list[str], want: list[str]) -> int | None:
    """Where `want` starts in `seq`, or None."""
    for j in range(len(seq) - len(want) + 1):
        if seq[j : j + len(want)] == want:
            return j
    return None


def _lab_check(row: dict, run: str, elsewhere: list[_Token], names: list[list[str]]) -> str | None:
    toks = _tokens(run)
    words = [t.word for t in toks]
    want = [t.word for t in _tokens(row["analyte"])]
    at = _find(words, want) if want else None
    if at is None:
        return "test_name_not_on_lines"
    after = toks[at + len(want):]
    value = row["value"]
    if not re.search(r"\d", value):
        said = [t.word for t in _tokens(value)]
        stop = _next_name(words, at + len(want), [n for n in names if n != want], said)
        return None if _has_phrase(words, said, at + len(want), stop) else "value_not_next_to_name"  # not inside "Not Detected"
    first = next((t for t in after if t.kind == "result"), None)
    num = to_number(value)
    printed = [b for t in toks if t.kind == "range" for b in t.bounds]
    if first is not None and _same_value(value, first.word):
        if not printed and num is not None:
            low, high = parse_range(row.get("ref_range"))
            seen = sum(1 for t in toks if t.kind == "result" and _same_value(value, t.word))
            if num in (low, high) and seen == 1:
                return "value_is_ref_bound"
        return None
    if num is not None and num in printed:
        return "value_is_ref_bound"
    if any(t.kind == "result" and _same_value(value, t.word) for t in elsewhere):
        return "value_from_other_line"
    return "value_not_next_to_name"


def _measurement_check(row: dict, run: str) -> str | None:
    """The name's words and the value with its sign must be on the cited lines; a table's heading may name the measure,
    so the lines may span it."""
    words = " ".join(_MARKS.sub(" ", part) for part in run.split("\n")).split()
    have = {_bare(w) for w in words}
    if not all(_bare(t) in have for t in row["name"].split() if _bare(t)):
        return "test_name_not_on_lines"
    return None if _value_spots(words, row["value"], row["name"]) else "value_not_next_to_name"


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", _MARKS.sub(" ", text).casefold())


# The page checks' names for what a text document says of its lines.
_ON_LINES = {"name_not_on_page": "text_not_on_lines", "value_not_on_row": "value_not_on_lines"}


def check_text(rows: dict[str, list[dict]], lines: list[str], *, day_first: bool = False) -> tuple[list[Check], list[int]]:
    """The checks on every row against its lines, and the lines holding a number that no row cites."""
    found: list[Check] = []
    cited: set[int] = set()
    per_line = [_tokens(line) for line in lines]
    for table in TABLES:
        for i, row in enumerate(rows.get(table, [])):
            run = _run(lines, row)
            if run is None:
                found.append(Check(table, i, 0, "line_not_in_document", line=row["line"]))
                continue
            span = range(row["line"], (row.get("line_end") or row["line"]) + 1)
            cited.update(span)
            if table == "lab_results":
                elsewhere = [t for n, toks in enumerate(per_line, 1) if n not in span for t in toks]
                names = [[t.word for t in _tokens(r["analyte"])] for r in rows[table]]
                kind = _lab_check(row, run, elsewhere, names)
            elif table == "measurements":
                kind = _measurement_check(row, run)
                if any(r["line"] in span and _bare(r["analyte"]) == _bare(row["name"]) and signed_number(r["value"]) == signed_number(row["value"])
                       and same_result(row, r) for r in rows.get("lab_results", [])):
                    found.append(Check(table, i, 0, "also_a_lab_result", line=row["line"]))
            else:
                said = [w for f in FREE_TEXT[table] for w in _words(row.get(f) or "")]
                have = set(_words(run))
                kind = "text_not_on_lines" if said and sum(w in have for w in said) < FREE_TEXT_SHARE * len(said) else None
            if kind:
                found.append(Check(table, i, 0, kind, line=row["line"]))
            if table == "family_history":
                found += [Check(table, i, 0, k, line=row["line"]) for k in check_family_line(row, run)]
            if table == "conditions" and family.names_relative(run):
                found.append(Check(table, i, 0, "may_be_relatives", line=row["line"]))
            if in_doubt := ideas.doubt(table, row, run.split("\n"), cited=True):
                found.append(Check(table, i, 0, in_doubt, line=row["line"]))
            if table in EVENTS:
                found += [Check(table, i, 0, k, line=row["line"]) for k in check_event_lines(table, row, run, day_first=day_first)]
    for table in EVENTS:
        items = rows.get(table, [])
        found += [Check(table, i, 0, k, line=items[i]["line"]) for i, k in check_event_rows(table, items, day_first=day_first)]
    placed = {t: [(i, r) for i, r in enumerate(rows.get(t, [])) if _run(lines, r) is not None] for t in (questionnaires.TABLE, cultures.CULTURES, cultures.SUSCEPTIBILITIES)}
    for i, r in placed[questionnaires.TABLE]:
        cited_lines = lines[r["line"] - 1 : r.get("line_end") or r["line"]]
        found += [Check(questionnaires.TABLE, i, 0, _ON_LINES.get(k, k), line=r["line"]) for k in questionnaires.doubts(r, lines, cited_lines)]
    grown, tested = ([r for _, r in placed[t]] for t in (cultures.CULTURES, cultures.SUSCEPTIBILITIES))
    for c in cultures.check_text(grown, tested, lines, rows.get("lab_results", [])):
        found.append(Check(c.table, placed[c.table][c.index][0], 0, _ON_LINES.get(c.kind, c.kind), line=c.line))
    relatives = rows.get("family_history", [])
    found += [Check("family_history", i, 0, k, line=relatives[i]["line"]) for i, k in check_family_rows(relatives)]
    labs = rows.get("lab_results", [])
    found += [Check(c.table, c.index, 0, c.kind, line=labs[c.index]["line"]) for c in check_flags([r | {"page": 0} for r in labs])]
    measured = rows.get("measurements", [])
    found += [Check(c.table, c.index, 0, c.kind, line=measured[c.index]["line"]) for c in check_measurement_flags([r | {"page": 0} for r in measured])]
    found += [Check(table, i, 0, kind, line=rows[table][i]["line"]) for table, i, kind in check_homes(measured, labs)]
    printed = [_MARKS.sub(" ", line).split() for line in lines]
    found += [Check(table, i, 0, "allergy_only_tested", line=rows[table][i]["line"])
              for table, i in check_skin_allergies(rows.get("allergies", []), rows.get("med_mentions", []), measured, printed)]
    uncited = [n for n, toks in enumerate(per_line, 1) if n not in cited and any(t.kind in ("result", "range") for t in toks)]
    return found, uncited
