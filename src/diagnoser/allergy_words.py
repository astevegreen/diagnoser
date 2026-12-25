"""May this name an allergy? One answer, over the whole of a record and over any sentence.

`named_in` reads every list of a document's record and returns what may name an allergy of the person's (`Found`). It
errs one way: a doubted, past or relative's allergy counts, because all it does is hold back the brief's "NKA"
(`allergy_log.py`), and a wrong "NKA" is the worse mistake. Each find is one of two sorts:

- `hard`: the record says so in a place of its own. An allergy row, a medicine marked as an allergy, a condition whose
  label or ICD-10 code is an allergy's, an idea of an allergy that a person raised. It is settled where that row lives;
- a sentence of free text, or a test result that wasn't negative. The person can say it isn't an allergy of theirs.

What doesn't count: a sentence that plainly denies one ("no known drug allergies", "NKDA", "Allergies: none"), a
relative's illness in the family history list, and an idea that only an AI raised or that was ruled out. It goes by
words, so an allergy told without any of them ("penicillin made me collapse") is not seen.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass

from diagnoser import ideas, measurements
from diagnoser.records import DOCUMENT_KEYS, RECORD_COLUMNS

SENTENCE_MAX = 300
_ALLERG = r"(?:al+[eé]rg(?!an\b)\w*|anaphyla\w*|anafila\w*)"
_ALLERGY = re.compile(_ALLERG, re.IGNORECASE)
# Words of a reaction that is often, but not always, an allergy's.
_REACTION = re.compile(
    r"\bhypersensitiv\w*|\bangio-?o?edema\w*|\bhives\b|\burticaria\w*|\bepi-?pens?\b|\badverse\s+(?:drug\s+)?reactions?\b|"
    r"\breact(?:s|ed|ing|ions?)?\s+(?:\w+ly\s+)?(?:to|with)\b|"
    r"\b(?:throat|tongue|lips?|face)\s+(?:\w+\s+)?(?:swell\w*|swollen|clos\w+|tighten\w*)|\b(?:swollen|swelling\s+of\s+(?:the|my|his|her))\s+(?:throat|tongue|lips?|face)\b", re.IGNORECASE)
_KIND = r"(?:known|any|drug|food|medicine|medication|environmental|seasonal|contact|latex|current|reported|documented)s?"
_FILL = rf"(?:(?:{_KIND}|and|or|&|a|an|history\s+of|evidence\s+of|signs?\s+of)(?:\s*[,/]\s*|\s+))*"
# What may follow the word for the denial to be of the allergy itself: "no allergy shots" denies no allergy.
_ENDS = r"(?=\s*(?:$|[.,;:)\]/|])|\s+(?:to|or|and|nor|at|on|in|known|reported|recorded|noted|listed|documented|identified|currently)\b)"
_NO = r"\b(?:no|nil|den(?:y|ies|ied|ying)|without|(?:not|n't)\s+have|never\s+had|negative\s+for)\s+"
_ALONE = r"(?=\s*(?:$|[.,;)\]|]))"
_DENIALS = tuple(re.compile(p, re.IGNORECASE) for p in (
    rf"(?:\b{_KIND}(?:\s+|\s*[/,&]\s*|\s+and\s+|\s+or\s+))*\ballerg(?:y|ies)(?:\(s\)|\s+(?:list|history|status))?(?:\s+to\s+(?:drugs?|medicines?|medications?|foods?))?\s*[:=\-\u2013\u2014|?]*\s*"
    rf"(?:none(?:\s+(?:known|reported|recorded|noted|listed|documented|on\s+file))?|nil|nkd?a|n/a|no|denie[sd]|no\s+known|no\s+{_FILL}allerg(?:y|ies)|not\s+(?:recorded|documented|on\s+file)){_ALONE}",
    rf"{_NO}{_FILL}(?:allerg(?:y|ies)(?:\(s\))?|hives|urticaria|angio-?o?edema|anaphylaxis)(?:(?:\s*,\s*(?:or\s+|and\s+)?|\s+or\s+|\s+and\s+)(?:hives|urticaria|angio-?o?edema|anaphylaxis){_ENDS})*{_ENDS}",
    rf"\b(?:no|den(?:y|ies|ied)|never\s+had)\s+(?:a\s+|any\s+)?(?:known\s+|(?:known\s+)?history\s+of\s+|any\s+)(?:any\s+|an\s+)?allergic\s+reactions?{_ENDS}",
    r"(?:\bnot|n't|\bnever(?:\s+been)?)\s+(?:known\s+to\s+be\s+)?allergic\b",
    r"\bnon-?\s?allerg\w*|\bhypo-?allergenic\b",
    r"\bnkd?a\b",
))
_BUT = re.compile(r"\b(?:except\w*|but|other\s+than|apart|aside|besides|though|although|however|only|unless|until|now|previous\w*|used\s+to|likely|unsure|\?)", re.IGNORECASE)
# A name that says there is none, where an allergy's name goes.
_NONE = re.compile(r"(?:none|no|nil|n/?a|nkd?a|(?:no|none)\s+(?:known\s+)?(?:(?:drug|food|medicine|medication|environmental)\s+)?(?:allerg(?:y|ies)|known))\W*", re.IGNORECASE)
_ALLERGY_CODE = re.compile(r"Z88|Z910|T78[0-4]|T805|T886|J30[1-9]|L23|L500|K522|H101", re.IGNORECASE)
_SPLIT = re.compile(r"(?<=[.!?;])\s+")
_HEADING = re.compile(rf"\W*(?:{_KIND}\s+(?:and\s+|/\s*)?)*(?:allergies|allergy(?:\s+(?:list|history))?)(?:\s+(?:and|or|/|&)\s+[\w ]{{1,30}})?\s*[:\-?]?\W*", re.IGNORECASE)
_ANSWER_NO = re.compile(r"\W*(?:no|none|nope|nil|nkd?a|n/a)\b(?!\s+longer)", re.IGNORECASE)
_NOT_WORDS = frozenset({"kind", "context", "basis", "certainty", "setting", "raised_by", "ruled_out_by"})  # one of a fixed list
_TESTS = ("lab_results", "measurements")
_NEGATIVE = re.compile(r"\W*(?:neg\w*|none|not\s+detected|absent|non-?reactive|no\s+reaction|normal|class\s+0|n|0+(?:\.0+)?)?\W*", re.IGNORECASE)


@dataclass(frozen=True)
class Found:
    text: str  # the sentence, or the row's own name
    table: str
    row: int
    hard: bool = False


def says_none(name) -> bool:
    """Whether an allergy's name says there is none ("No known allergies")."""
    return isinstance(name, str) and _NONE.fullmatch(name.strip()) is not None


def is_allergy_code(code) -> bool:
    """Whether an ICD-10 code is an allergy's: its history (Z88, Z91.0), an allergic reaction, hay fever, contact allergy."""
    return isinstance(code, str) and _ALLERGY_CODE.match(re.sub(r"[\s.]", "", code)) is not None


def may_name(sentence: str) -> bool:
    """Whether one sentence may say that the person has an allergy: it has the words, and doesn't plainly deny it."""
    text = " ".join(sentence.replace("\u2019", "'").split())
    left = text
    for denial in _DENIALS:
        left = denial.sub(" ", left)
    return bool(_ALLERGY.search(left) or _REACTION.search(left)) or (left != text and _BUT.search(left) is not None)


def sentences(text: str, heading: str = "") -> list[str]:
    """The sentences of a text that may name an allergy. The lines under an allergies heading are read with it, and so is
    the answer to a question; `heading` is the text's own (a note's section)."""
    out: list[str] = []
    under = heading.strip(" :") if _HEADING.fullmatch(heading or "") else ""
    fixed, opened = bool(under), False  # `opened`: the heading's first line is still to come
    for line in str(text).splitlines():
        if not line.strip():
            if not fixed and not opened:
                under = ""
            continue
        if _HEADING.fullmatch(line):
            under, opened = line.strip(" :?-\t"), True
            continue
        if not fixed and not opened and under and re.match(r"\s*[A-Z][\w /&]{2,40}:\s*(?:$|\S)", line):
            under = ""  # the next heading
        parts = [p.strip() for p in _SPLIT.split(line) if p.strip()]
        n = 0
        while n < len(parts):
            part = parts[n]
            n += 1
            if part.endswith("?") and n < len(parts):  # "Any allergies? No."
                answer, n = parts[n], n + 1
                if _ANSWER_NO.match(answer) and not _BUT.search(answer) and not may_name(answer):
                    continue
                part = f"{part} {answer}"
            said = f"{under}: {part}" if under and not _ALLERGY.search(part) else part
            if may_name(said):
                out.append(said[:SENTENCE_MAX])
        opened = False
    if opened and under:  # a heading with nothing below it says nothing is there to read
        out.append(under)
    return list(dict.fromkeys(out))


def _words(row: dict) -> Iterator[str]:
    for key, value in row.items():
        if key not in _NOT_WORDS and isinstance(value, str) and value.strip():
            yield value


def _positive(table: str, row: dict) -> str | None:
    """A test for an allergy, in words, unless its result was negative or it is the test's own control."""
    name = str(row.get("analyte_raw") or row.get("name") or "")
    skin = row.get("kind") == measurements.SKIN
    about = " ".join(str(row.get(k) or "") for k in ("analyte_raw", "name", "section", "method"))
    if not (skin or _ALLERGY.search(about) or re.search(r"\bIgE\b", about)) or measurements.is_control(row.get("kind"), name, row.get("section")):
        return None
    value, shown = row.get("value_num"), str(row.get("value_text") or row.get("value_raw") or "")
    high, flag = row.get("ref_high"), str(row.get("flag") or "")
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if _NEGATIVE.fullmatch(flag) and (_NEGATIVE.fullmatch(shown) or str(row.get("comparator") or "").startswith("<") or shown.lstrip().startswith("<")
                                      or (number and (value == 0 or (not skin and isinstance(high, (int, float)) and value <= high)))):
        return None
    return f"{name}: {' '.join(x for x in (shown, str(row.get('unit_raw') or ''), flag) if x)}"[:SENTENCE_MAX]


def _in_row(table: str, n: int, row: dict) -> Iterator[Found]:
    if table in _TESTS:
        if said := _positive(table, row):
            yield Found(said, table, n)
        for text in (row.get("value_text"), row.get("ref_text")):
            if isinstance(text, str) and re.search(r"\s", text.strip()):
                yield from (Found(s, table, n) for s in sentences(text))
        return
    if table == "ideas" and (row.get("raised_by") == ideas.AI or row.get("ruled_out_by") in ideas.RULES_OUT):
        return
    name = next((row[k] for k in ("substance", "name_raw", "label") if isinstance(row.get(k), str)), "")
    if (table == "allergies" or (table == "med_mentions" and row.get("context") == "allergy")
            or (table == "ideas" and row.get("kind") == ideas.ALLERGY)):
        if any(row.values()) and not says_none(name):
            yield Found(name, table, n, hard=True)
            return
    elif table == "conditions" and (is_allergy_code(row.get("icd10")) or (may_name(name) and _ALLERGY.search(name))):
        yield Found(name, table, n, hard=True)
        return
    heading = str(row.get("section") or "") if table == "notes" else ""
    for text in _words(row):
        if text is not row.get("section"):
            yield from (Found(s, table, n) for s in sentences(text, heading))


def _strings(value) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def named_in(record: dict) -> list[Found]:
    """What in a document's record may name an allergy of the person's. Raises ValueError on a list it can't read."""
    out: list[Found] = []
    for table, rows in record.items():
        if table in RECORD_COLUMNS:
            if rows is not None and (not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows)):
                raise ValueError(table)
            if table != "family_history":
                for n, row in enumerate(rows or []):
                    out += _in_row(table, n, row)
        elif table not in DOCUMENT_KEYS:  # from a newer version: read as text
            out += [Found(s, table, 0) for text in _strings(rows) for s in sentences(text)]
    return out


def key(source: str, text: str) -> str:
    """Names one sentence of one document (or of the person's log) in an event, without quoting it."""
    return hashlib.sha256(f"{source}\n{' '.join(text.split()).casefold()}".encode()).hexdigest()[:16]
