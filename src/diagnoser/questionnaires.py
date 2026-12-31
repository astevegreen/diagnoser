"""Scored questionnaires, such as a PHQ-9, a GAD-7, an AUDIT-C or a disability index: the score a document prints.

One record table, `questionnaires` (records.py), a row per printed score: the total and each subscale apart. The score,
the highest possible score and the severity words are kept only when the document prints them. Nothing here adds up a
total, supplies a maximum, or says what a score means.

**No answer to a single question is kept**, whatever the instrument: the contract has no field for one, and the FHIR
importer skips those it can tell (fhir.py). A row whose own words say it is one (`one_question`) is flagged, and Review
refuses to save it. So the answer to a question about self-harm is in no list and in no agent's view. Whether it should
do anything is the owner's open decision (docs/follow-ups.md).
"""

from __future__ import annotations

import re

from diagnoser.checks import _DATE, Check, _bare, _spans, rows, signed_number, to_number
from diagnoser.ocr import Word

TABLE = "questionnaires"
_OF = re.compile(r"\s*([-+\u2212]?\d+(?:[.,]\d+)?)\s*(?:/|out\s+of|of)\s*(\d+(?:[.,]\d+)?)\s*", re.IGNORECASE)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
# Two numbers with a dash or a word between them, or one with a bound: a key's score band, as "10-14 moderate" or ">= 20 severe".
_BAND = re.compile(r"\d\s*(?:[-\u2013\u2014\u2212]|to)\s*\d|(?:[<>\u2264\u2265]=?|\bover|\babove|\bunder|\bbelow)\s*\d|\d\s*(?:\+|or\s+(?:more|less|higher|above|below))", re.IGNORECASE)
_TOTAL = re.compile(r"\b(?:total|score|sum|overall|result|index)\b", re.IGNORECASE)


def number(text: str | None) -> float | None:
    """A printed score as a number, its % sign aside; None when it is words."""
    return signed_number(re.sub(r"\s*%\s*$", "", text or ""))


def percent(text: str | None) -> bool:
    return (text or "").rstrip().endswith("%")


def maximum(text: str | None) -> str | None:
    """The highest possible score as its digits: `27` from `27` or `/27 points`; None when it isn't one number."""
    found = _NUMBER.findall(text or "")
    return found[0] if len(found) == 1 else None


def score_fields(score: str | None, max_score: str | None) -> dict:
    """The columns of a printed score. `14/27` read whole into the score gives its maximum too, unless another is given."""
    top = maximum(max_score)
    m = _OF.fullmatch(score or "")
    if m and (top is None or to_number(top) == to_number(m.group(2))):
        score, top = m.group(1), m.group(2)
    return {"score_raw": score, "score_num": number(score), "score_max": top}


# Words of a question put to the person, or of its number: "Question 9", "item 3", "how often do you ...".
_QUESTION = re.compile(r"\b(?:question|item)\s*(?:no\.?\s*|number\s*|#\s*)?\d+\b|\byou(?:r|rself)?\b|\bover the (?:last|past) (?:2|two) weeks\b|\bbetter off dead\b"
                       r"|\b(?:be|being|were|was) dead\b|\b(?:hurt|harm|kill)(?:ing)? (?:my|him|her|them|one)sel(?:f|ves)\b|\bself[- ]?harm|\bsuicid", re.IGNORECASE)


# Whole questionnaires whose own name holds one of those words.
_WHOLE = re.compile(r"\bsuicide behaviou?rs questionnaire\b|\bcolumbia[- ]suicide severity rating scale\b|\bbeck scale for suicide ideation\b", re.IGNORECASE)


def one_answer(row: dict) -> bool:
    """Whether a row reads as the answer to one question, by its part or its instrument; a whole questionnaire's own name doesn't count."""
    return one_question(row.get("subscale")) or one_question(_WHOLE.sub(" ", row.get("instrument") or ""))


def one_question(text: str | None) -> bool:
    """Whether a name or a part's name is a single question's, whose answer isn't kept."""
    return bool(_QUESTION.search(text or ""))


def printed(row: dict) -> str:
    """The score with its maximum when the document prints one: `14 out of 27`."""
    return f"{row['score_raw']} out of {row['score_max']}" if row.get("score_max") else str(row["score_raw"])


def codes(instrument: str | None) -> list[str]:
    """The names a document may give a questionnaire: the printed one, and the initials in it: `PHQ-9` of
    "Patient Health Questionnaire-9 (PHQ-9)". A word in brackets that isn't initials ("PHQ-9 (modified)") names a version, not the same thing."""
    text = " ".join((instrument or "").split())
    m = re.fullmatch(r"[^()]*[a-z][^()]*\(([A-Z][A-Za-z]*[A-Z][A-Za-z]*(?:-?[A-Z0-9]+)*)\)", text)
    return [m.group(1), text[: m.start(1) - 1].strip()] if m else [text] if text else []


def over_maximum(row: dict) -> bool:
    top = to_number(row.get("score_max"))
    return top is not None and row.get("score_num") is not None and not percent(row.get("score_raw")) and row["score_num"] > top


# ---- the checks against the page --------------------------------------------------------
#
# What can go wrong here is a number the page doesn't print: a total added up from the answers, a maximum or a severity
# the transcriber knows from elsewhere, or a severity read off the key instead of the patient's result.


def _prints(line: str, value: str) -> bool:
    """Whether a line prints this number on its own: not inside another number, a date or a band of the key."""
    want = to_number(value)
    text = " ".join(w for w in line.split() if not _DATE.fullmatch(w.strip("()[],;:")))
    return any(to_number(m.group()) == want for m in re.finditer(r"(?<![\d.,])\d+(?:[.,]\d+)?(?![\d]|[.,]\d)", _BAND.sub(" ", text)))


def doubts(row: dict, lines: list[str], near: list[str] | None = None) -> list[str]:
    """The checks of one row, `lines` being its page or its cited lines. `near` are the lines it cites, when it cites any."""
    cols = score_fields(row["score"], row.get("max_score"))
    split = [line.split() for line in lines]
    have = {_bare(w) for words in split for w in words}
    out = [] if all(_bare(t) in have for t in row["instrument"].split() if _bare(t)) else ["name_not_on_page"]
    if one_answer(row):
        out.append("one_answer")
    if cols["score_num"] is not None:
        value = _NUMBER.search(cols["score_raw"]).group()
        on = [line for line in (near if near is not None else lines) if _prints(line, value)]
        named = [line for line in on if _TOTAL.search(line) or any(_spans(line.split(), row.get(k)) for k in ("instrument", "subscale"))]
        if not on:
            out.append("value_not_on_row")
        elif not named and near is None:
            out.append("value_from_other_row")
    if cols["score_max"] and not any(_prints(line, cols["score_max"]) or re.search(rf"\b0\s*(?:[-\u2013]|to)\s*{re.escape(cols['score_max'])}\b", line) for line in lines):
        out.append("max_not_printed")
    if over_maximum(cols):
        out.append("score_over_max")
    if row.get("severity"):
        said = [line for line, words in zip(lines, split, strict=False) if _spans(words, row["severity"])]
        if not said:
            out.append("severity_not_printed")
        elif all(_BAND.search(" ".join(w for w in line.split() if not _DATE.fullmatch(w.strip("()[],;:")))) for line in said):
            out.append("severity_from_key")
    return out


def check(items: list[dict], words_by_page: dict[int, list[Word]]) -> list[Check]:
    """The checks of each score against its page."""
    pages = {p: [" ".join(w.text for w in line) for line in rows(ws)] for p, ws in words_by_page.items()}
    return [Check(TABLE, i, r["page"], kind) for i, r in enumerate(items)
            for kind in (doubts(r, pages[r["page"]]) if pages.get(r["page"]) else ["page_has_no_words"])]


def reading(row: dict) -> tuple:
    """What two readings of a poor page must agree on."""
    cols = score_fields(row["score"], row.get("max_score"))
    return (row["page"], _bare(row["instrument"]), _bare(row.get("subscale") or ""), cols["score_num"] if cols["score_num"] is not None else _bare(row["score"]),
            to_number(cols["score_max"]), _bare(row.get("severity") or ""), _bare(row.get("answered_at") or ""))
