"""Family history: which relative, by relation only, and what may be kept of them.

A `family_history` row (records.py) says one relative's one illness. A relative never agreed to be in the store, so a row
keeps who they are by relation alone: `relation` lets through only words that name a relation, whatever a transcriber, an
import or a typed form gives it, so "Mother (Jane)" is stored as "mother". `age` keeps an age and never a date or a year,
since a birth date says who somebody is. `records.check_document` refuses a verified row that holds anything else.

`undated` takes a date or a year out of the illness and the detail, and `check_document` refuses one there too. A name
written into either can't be told from other words: the prompts say to leave it out, the review screen shows both before
anything is saved, and a FHIR import, which has no review, masks the name its own resource gives (fhir.py).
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


# A year, a date, or a year cut short: '45, "in 45" (but not "in her 40s").
_NOT_AN_AGE = re.compile(r"\d{4}|\d\s*[/.]\s*\d|\d-\d+-\d|['\u2019]\d|\bin\s+\d+\b(?!\s*s\b)", re.IGNORECASE)
_SPAN = re.compile(r"(\d+)\s*[-\u2010-\u2015]\s*(\d+)")
_WIDEST = 15  # years between the two ends of an age range; wider is a month and a year: "12-61"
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
    if any(int(n) > 120 for n in re.findall(r"\d+", text)) or any(not 0 <= int(b) - int(a) <= _WIDEST for a, b in _SPAN.findall(text)):
        return None
    words = re.findall(r"[^\W\d_]+", text.casefold())
    return text if (words or re.search(r"\d", text)) and all(w in _AGE_WORDS for w in words) else None


DATE_MASK = "[date]"
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|"
          r"dec(?:ember)?)\b\.?")
_DATES = re.compile(
    r"(?<!\d)(?<!\d\.)(?:(?:1[89]|20)\d\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|(?:1[89]|20)\d\d[-/.]\d{1,2}(?:[-/.]\d{1,2})?(?:T[\d:.+Z-]+)?|\d{1,2}([-/.])\d{1,2}\1(?:\d{4}|\d{2})|\d{1,2}[-/](?:1[89]|20)\d\d)(?!\d)"
    rf"|\b{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?:,?\s*(?:(?:1[89]|20)\d\d|['\u2019]?\d\d)\b)?"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?[\s-]+(?:of\s+)?{_MONTH}(?![a-z])(?:[\s,-]*(?:(?:1[89]|20)\d\d|['\u2019]?\d\d)\b)?"
    r"|\b(?:born|dob|d\.o\.b\.?|birth\s?date|date\s+of\s+birth)\W{0,3}(?:(?:on|in)\s+)?['\u2019]?\d[\d/.-]*"
    r"|(?<!\d)(?:0[1-9]|[12]\d|3[01])(?:0[1-9]|[12]\d|3[01])(?:19|20)\d\d(?!\d)"
    r"|(?:(?<=\bin )|(?<=\bdied )|(?<=\bsince ))\d\d(?=\s*(?:[,.;)]|$))"  # a year cut short; an age has a field of its own
    r"|(?<!\d)(?:1[89]|20)\d\d(?!\d)|(?<!\w)['\u2019]\d\d(?!\d)", re.IGNORECASE)


def undated(text: str | None) -> str | None:
    """A relative's illness or detail with each date and year masked, since a birth date says who somebody is."""
    while text and (masked := _DATES.sub(DATE_MASK, text)) != text:  # until nothing changes: two dates may touch
        text = masked
    return text


# Printed words with a "no" in them that deny no illness.
_NO_DENIAL = re.compile(r"\b(?:triple|her-?2(?:/neu)?|er|pr|rh|rh-?d|receptors?|hormone|gram|lymph|node|margins?)[\s-]*neg(?:ative)?\b"
                        r"|\bnot\s+(?:otherwise|elsewhere)\s+\w+|\bnot\s+stated\s+as\s+\w+", re.IGNORECASE)
_DENIAL = re.compile(r"\b(?:no|not|none|nil|never|negative|neg|denies|denied|deny|neither|nor|absent|absence|unaffected|false|excluded|unlikely|ruled\s+out|"
                     r"free\s+(?:of|from)|clear\s+of|lack\s+of|nobody|zero|n/a|non-?(?:diabetic|smoker|hypertensive|asthmatic|carrier|drinker))\b|[-\s]free\b|[:=]\s*0\s*$|n['\u2019]t\b|^\W*without\b", re.IGNORECASE)
_HISTORY = r"(?:family\s+)?(?:medical\s+|health\s+)?(?:history|hx)"
# The two ways a denial is told from its illness: before all of it, or after all of it. "Not" and "never" may qualify the
# illness ("not controlled diabetes") and a trailing "negative" may be a test's ("BRCA negative"), so each needs more.
_LEADS = re.compile(
    rf"(?:family\s+(?:history|hx)\W+(?:(?:is|was)\s+)?)?(?:(?:no|denies|denied|without)\b\s*(?:(?:any|known|significant|relevant|pertinent)\s+)*"
    rf"(?:(?:{_HISTORY}|evidence|signs?|diagnosis)\s+(?:of|for)\s+)?|negative\s+(?:{_HISTORY}\s+)?(?:for|of)\s+|(?:not|never)\s+(?:had|(?:a\s+)?{_HISTORY}\s+of)\s+"
    r"|(?:free\s+(?:of|from)|absence\s+of|unaffected\s+by)\s+)(?:(?:any|known)\s+)?", re.IGNORECASE)
_TRAILS = re.compile(r"(?:\s*[-\u2010-\u2015:;,(?=]+\s*(?:no|n|none|nil|never|false)|\s*[-\u2010-\u2015:=]+\s*neg(?:ative)?"
                     r"|\W+(?:is\s+|was\s+)?(?:denied|absent|excluded|not\s+(?:present|found|reported)|ruled\s+out))\W*$", re.IGNORECASE)
# What makes the rest more than one plain illness: a second clause, an exception, or a "no" about its care or its spread.
_MORE = re.compile(r"[,;:.!?()]|\s[-\u2010-\u2015]|\b(?:but|except|excluding|besides|although|though|however|only|has|had|have|having|with|other|others|than|further|additional|"
                   r"longer|more|for|apart|brca\w*|ana|rf|her-?2|genes?|genetic|mutations?|test\w*|biops\w+|insulin|medicat\w+|treat\w*|controlled|dependent|recur\w*|metasta\w*|complicat\w*|spread)\b", re.IGNORECASE)
_UNKNOWN = r"(?:unknown|not\s+known|unsure|uncertain|not\s+asked|unavailable|not\s+available|not\s+on\s+file|unremarkable|non-?contributory)"
_UNTOLD = re.compile(rf"^(?:{_HISTORY}\W+(?:is\s+|was\s+)?)?{_UNKNOWN}\b|[-:;,(?\s]\s*(?:is\s+|was\s+)?{_UNKNOWN}\W*$", re.IGNORECASE)
_NO_ILLNESS = re.compile(rf"\W*(?:(?:known|significant|medical|health|chronic)\s+)*(?:{_HISTORY}|problems?|conditions?|illness(?:es)?|diseases?|issues?|concerns?|(?:alive|living)(?:\s+and\s+(?:well|healthy))?|"
                         r"(?:alive\s+|well\s+)?(?:and\s+)?(?:healthy|well)|deceased|dead)?\W*$", re.IGNORECASE)


def illness(text: str) -> tuple[str, str] | None:
    """(the illness, whether the relative has it) of a text that holds both, as an import gives them. None when it names no
    illness, says nothing is known, or has a "no" whose reach can't be told: a guess would give somebody an illness, or
    take one away. So a denial counts only when all the rest is one plain illness."""
    text = re.sub(r"\s*\((?:situation|disorder|finding|disease)\)\s*$", "", text, flags=re.IGNORECASE)  # SNOMED CT's kind of term
    if _UNTOLD.search(text) or _NO_ILLNESS.match(text):
        return None
    plain = _NO_DENIAL.sub(lambda m: "x" * len(m.group()), text)  # the same length, so places in it are places in `text`
    if not _DENIAL.search(plain):
        return text.strip(), PRESENT
    start, end = 0, len(text)
    if m := _LEADS.match(plain):
        start = m.end()
    elif m := _TRAILS.search(plain):
        end = m.start()
    rest = text[start:end].strip()
    if _DENIAL.search(plain[start:end]) or _MORE.search(rest) or _NO_ILLNESS.match(rest) or names_relative(re.sub(_HISTORY, "", rest, flags=re.IGNORECASE)):
        return None
    return rest, ABSENT
