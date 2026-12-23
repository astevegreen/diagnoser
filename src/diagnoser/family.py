"""Family history: which relative, by relation only, and what may be kept of them.

A `family_history` row (records.py) says one relative's one illness. A relative never agreed to be in the store, so a row
keeps who they are by relation alone: `relation` lets through only words that name a relation, whatever a transcriber, an
import or a typed form gives it, so "Mother (Jane)" is stored as "mother". `age` keeps an age and never a date or a year,
since a birth date says who somebody is. `records.check_document` refuses a verified row that holds anything else.

A name written into the illness or the detail can't be told from other words: the prompts say to leave it out, and the
review screen shows both before anything is saved.
"""

from __future__ import annotations

import re

PRESENT, ABSENT = "present", "absent"
STATUSES = (PRESENT, ABSENT)
STATUS_LABELS = {PRESENT: "Has or had it", ABSENT: "Doesn't have it"}
RELATIVE = "relative"  # stands in for a relation that couldn't be read
AGES = ("onset_age", "death_age")

_ONE = ("mother mom mum mama father dad papa parent sister brother sibling son daughter child aunt uncle niece nephew cousin grandmother grandma "
        "grandfather grandpa grandparent grandson granddaughter grandchild stepmother stepfather stepsister stepbrother stepson stepdaughter "
        "relative relation spouse husband wife partner twin triplet").split()
_NOUNS = {*_ONE, *(f"{w}s" for w in _ONE), "children", "grandchildren", "wives", "family", "families"}
_QUALIFIERS = {
    "maternal", "paternal", "half", "step", "adoptive", "adopted", "foster", "biological", "natural", "identical", "fraternal", "great", "grand",
    "older", "younger", "oldest", "eldest", "youngest", "elder", "full", "first", "second", "third", "degree", "once", "twice", "removed", "in-law",
    "member", "members", "immediate", "extended", "side", "one", "two", "three", "four", "five", "six", "both", "several", "all", "multiple",
}
_SHORT = {"mgm": "maternal grandmother", "mgf": "maternal grandfather", "pgm": "paternal grandmother", "pgf": "paternal grandfather"}
# For telling whose illness a line speaks of. Left out: the words that also mean something else ("Child-Pugh", "relative risk", "FH").
_ELSEWHERE = {"child", "children", "partner", "partners", "relation", "relations", "relative", "family", "families"}
_KIN = re.compile(r"\b(?:" + "|".join(sorted((_NOUNS | set(_SHORT)) - _ELSEWHERE, key=len, reverse=True))
                  + r"|family\s+(?:medical\s+|health\s+)?(?:history|hx)|fhx)\b", re.IGNORECASE)


def relation(text: str | None) -> str | None:
    """The words of `text` that name a relation, in their order and in lower case; None when none names a relative."""
    text = (text or "").casefold().replace("\u2019", "'")
    text = re.sub(r"\bin[\s-]+laws?\b", "in-law", text)
    text = re.sub(r"\b(mother|father)'?s\s+side\b", lambda m: "maternal" if m.group(1) == "mother" else "paternal", text)
    named, parts = False, []
    for part in re.split(r"[,;/&()\[\]:]|\band\b|\bor\b", text):
        words = []
        for w in re.findall(r"in-law|[^\W\d_]+(?:'s)?", part):
            w = w.removesuffix("'s")
            if w in _NOUNS or w in _SHORT:
                named = True
                words.append(_SHORT.get(w, w))
            elif w in _QUALIFIERS:
                words.append(w)
        if words:
            parts.append(" ".join(words))
    return ", ".join(parts) if named else None


def names_relative(text: str) -> bool:
    """Whether a printed line speaks of a relative or of the family's history."""
    return bool(_KIN.search(text))


_NOT_AN_AGE = re.compile(r"\d{4}|\d\s*[/.]\s*\d|\d-\d+-\d|['\u2019]\d")  # a year, a date, or a year cut short: '45
_AGE_WORDS = {
    "age", "aged", "at", "years", "year", "yrs", "yr", "y", "yo", "o", "old", "of", "in", "her", "his", "their", "the", "early", "mid", "middle", "late",
    "before", "after", "under", "over", "about", "around", "approximately", "approx", "to", "s", "teens", "twenties", "thirties", "forties", "fifties",
    "sixties", "seventies", "eighties", "nineties", "childhood", "infancy", "infant", "birth", "adulthood", "adolescence", "young", "adult", "child",
    "months", "month", "weeks", "week", "days", "day", "or", "and", "less", "than", "elderly", "teenage", "teenager", "between", "th", "decade",
}


def age(text: str | None) -> str | None:
    """An age as printed ("52", "early 50s", "in childhood"); None for a date, a year, or anything else."""
    text = " ".join((text or "").split())
    if not text or len(text) > 40 or _NOT_AN_AGE.search(text):
        return None
    if any(int(n) > 120 for n in re.findall(r"\d+", text)):
        return None
    words = re.findall(r"[^\W\d_]+", text.casefold())
    return text if (words or re.search(r"\d", text)) and all(w in _AGE_WORDS for w in words) else None
