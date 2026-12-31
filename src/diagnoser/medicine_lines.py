"""What a page prints about medicines and allergies, set beside what was read from it.

It goes by the words on the page alone and never says what a medicine is, does or should be. Nothing is corrected and no
row is dropped: a row gets a mark (`check_rows`), and a printed line is quoted as not read (`lines_not_read`).

The printed rows are put together into **segments**: one item of a list with the lines it runs on to, or one sentence of a
letter. A segment knows the heading it stands under (medicines, allergies, or a word such as STOPPED).

- A row belongs to the segments that hold the most words of its name. Every number, strength, time and "how often" that was
  read must stand in one of them (`number_not_beside_medicine`), its name on the page (`medicine_not_on_page`), and a word
  such as started or stopped must be the one printed there or over it (`status_not_as_printed`).
- A direction, or a time alone on a line, belongs to a medicine on another line only in the few layouts that `Page._layout`
  knows for certain. In any other the whole page counts as not compared: no mark and no approval is a guess.
- A segment that names a medicine is covered when the rows naming it hold every amount and time it prints and say that it
  was stopped if it prints that. One that names none that was read is quoted when it stands under such a heading, prints a
  strength, or holds a usual medicine's name. An allergy counts as read only when it is among the allergies: a note that
  repeats the line doesn't count.
- What a paper denies isn't worked out. An allergy that was read, where every item that names it holds a word such as "no", gets
  a mark that shows the line and claims nothing (`no_word_near_allergy`). One that wasn't read is quoted, unless the whole item
  looks like a plain denial of one thing ("Penicillin allergy: No"). With single spaces between two things that can be wrong,
  and an unread allergy then shows nowhere ("Allergies: Penicillin Medications: None"; docs/follow-ups.md lists the known ones).
  So Review says on every paper that the app can miss an allergy.

What a paper prints of the past ("was 40 mg"), a date, a pack size or a laboratory's number isn't asked for. The same amount
written another way (1/2 or half, 0,5 or 0.5, 7 pm or 19:00, BID or twice daily) is the same.

On a scan the words are the local engine's: a name may differ in a letter or two, and a page the engine could hardly read
isn't compared at all (`Found.unchecked`), which Review says once.

The lines quoted are only said to have no match: whether one names a medicine or an allergy, and whether it is missing, is for
the person to see on the paper.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache

from diagnoser import allergy_words, family, left_out, trust
from diagnoser.checks import Check, rows
from diagnoser.ocr import Word
from diagnoser.scrub import Scrubber

NUMBER = "number_not_beside_medicine"
NAME = "medicine_not_on_page"
STATUS = "status_not_as_printed"
NO_NEAR = "no_word_near_allergy"
KINDS = (NUMBER, NAME, STATUS, NO_NEAR)
MEDICINE, ALLERGY = "medicine", "allergy"  # what a line that wasn't read is about
NOT_STOPPED = "the word that it was stopped"  # what of a line has no match, when only its stop has none


_AT_NIGHT = re.compile(r"((?i:\d\s*(?:mg|mcg|g|units?|tab\w*|cap\w*|puffs?|drops?)?)\s+)ON\b(?=\s*(?:$|[,;.()]|(?i:prn)\b))")  # "40 mg ON", omni nocte


@lru_cache(maxsize=4096)
def _plain(text: str | None) -> str:
    """Small letters without accents, and one sign for each kind of dash, fraction and micro."""
    text = _AT_NIGHT.sub(r"\1at night", unicodedata.normalize("NFC", text or ""))
    for sign, words in (("½", " 1/2"), ("¼", " 1/4"), ("¾", " 3/4"), ("µ", "mc"), ("μ", "mc"), ("–", "-"), ("—", " - "), ("’", "'"), ("ß", "ss")):
        text = text.replace(sign, words)
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).casefold()
    return re.sub(r"\bvitamin ([a-z])-?(\d{0,2})\b", r"vitamin\1\2", text)  # the letter is the name


# ---- amounts and times ---------------------------------------------------------------------

_NUM = r"\d+(?:[.,]\d+)*"
_FORM = (r"(?:tab(?:let)?s?|tabl|tablett(?:e|en)|cap(?:sule)?s?|kapseln?|pills?|puffs?|sprays?|drops?|tropfen|patch(?:es)?|pflaster|sachets?|lozenges?|"
         r"(?:tea|table)?spoon(?:ful)?s?|suppositor(?:y|ies)|injections?|hube?|stuck)")
_UNITS = (
    (r"mg|milligrams?|milligramm", "mg"), (r"mcg|ug|micrograms?|mikrogramm", "mcg"), (r"g|gm|grams?|gramm", "g"),
    (r"iu|i\.u\.|ie|i\.e\.|units?|einheiten", "iu"), (r"meq", "meq"), (r"ml|milliliters?|millilitres?", "ml"), (r"%", "%"),
    (_FORM, "form"), (r"hours?|hrs?|h|stunden?", "hour"), (r"days?|tagen?|tage", "day"), (r"weeks?|wochen?", "week"), (r"months?|monaten?|monate", "month"),
    (r"years?|yrs?|jahren?|jahre", "year"),
)
_UNIT = "|".join(f"(?P<u{n}>{pattern})" for n, (pattern, _name) in enumerate(_UNITS))
_LAB = r"\s*/\s*(?:d?l|mmol|g|min|24)\b"  # after a unit: mg/dL is a laboratory's
_QUANTITY = re.compile(rf"(?<![^\W\d_])(?<![^\W\d_]-)(?<![\d.,])({_NUM})(?:\s*-?\s*(?:{_UNIT})(?![^\W\d_]))?")
_PAIR = re.compile(rf"(?<![\w.,/-])({_NUM})((?:\s*/\s*{_NUM})+)(?:\s*-?\s*(?:{_UNIT})(?![^\W\d_]))?")
_FRACTIONS = {("1", "2"): 0.5, ("1", "4"): 0.25, ("3", "4"): 0.75, ("1", "3"): 0.333, ("2", "3"): 0.667}
_WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "eine": 1, "zwei": 2, "drei": 3, "vier": 4}
_IN_LETTERS = re.compile(
    rf"\b({'|'.join(_WORD_NUMBERS)})(?=(?: to \w+| or \w+)?\s+(?:{_FORM}|hours?|days?|weeks?|times|mg|mcg|units?|at|in the|and a half|more|with)\b)")
_FORMS_NEXT = re.compile(rf"(?: (?:to|or) \w+)?\s+{_FORM}\b")
_HALF = re.compile(rf"\b(?:half|halbe|halber)(?=(?:\s+(?:an?|of|the|one))*\s+{_FORM}\b)|\b(?:quarter|viertel)(?=(?:\s+(?:an?|of|the|one))*\s+{_FORM}\b)")
# "1 and a half", "one and one-half"; "1 1/2", "1-1/2", "1 & 1/2", "one and 1/2".
_AND_A_HALF = re.compile(rf"(?:\b({_NUM}|{'|'.join(_WORD_NUMBERS)})(?:\s*\(\w+\))?[\s-]+(?:and|&)[\s-]+(?:a|one)[\s-]+half\b|"
                         rf"(?<![\w.,/-])(\d{{1,2}}(?:\s*\([a-z]+\)(?=\s+(?:and|&)\s))?|(?:{'|'.join(_WORD_NUMBERS)})(?:\s*\(\d\))?(?=\s+(?:and|&)\s))(?:\s*-\s*|\s+(?:(?:and|&|\+)\s+)?)(1/2|1/4|3/4)(?![\d/]))"
                         rf"(?:\s*-?\s*(?:{_UNIT})(?![^\W\d_]))?")
_ONE_FORM = re.compile(rf"(?<!half )(?<!quarter )(?<!of )\ban?\s+{_FORM}\b")  # "a tablet"
# "2 daily", "one at night": how many, with no word for what.
_COUNTED = re.compile(
    r"(?<![\d.,/-])(?<!\d )\b([1-9](?:[.,]5)?|one|two|three|four)\s+(?=(?:daily|nightly|weekly|(?:a|per|each|every) day|at (?:night|bedtime|noon)|in the (?:morning|evening|afternoon)|"
    r"(?:every|each) (?:morning|evening|night)|before bed|b\.?i\.?d|t\.?i\.?d|q\.?i\.?d|t\.?d\.?s|q\.?d\.?s|bd|od|nocte|mane|taglich|morgens|mittags|abends)\b)")
_DATE = re.compile(
    r"\b(?:19|20)\d\d-\d\d?-\d\d?\b|\b\d\d?([./-])\d\d?\1(?:\d{4}|\d\d)\b|\b\d\d?/(?:19|20)\d\d\b|\b(?:19|20)\d\d\b(?!\s*(?:mg|mcg|units?|iu))|"
    r"\b\d\d?\.?\s+(?:jan|feb|mar|apr|may|mai|jun|jul|aug|sep|oct|okt|nov|dec|dez)[a-z]*\.?(?:,?\s+\d{4})?\b|"
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d\d?(?:st|nd|rd|th)?(?:,?\s+\d{4})\b")
_PACK = re.compile(
    r"(?:\b(?:qty|quantity|disp(?:ense[d]?)?|refills?|repeats?|supply|ndc|din|pzn|rx|lot|page|seite|phone|tel|fax|ext|no\.|nr\.)|#)\s*[:#.]?\s*\d[\d-]*"
    r"|\b(?:refills?|repeats?)\s*(?:x\s*|(?:[a-z]+\s+){0,2}[a-z]+\s*[:#]\s*)\d+"
    r"|\b\d+\s+(?:refills?|repeats?)\b|\b\d+[\s-]day supply\b")
_CLOCK = re.compile(r"(?<![\d.,:/])(\d\d?)(?::(\d\d))?\s*(a\.?m\b\.?|p\.?m\b\.?|uhr\b|o'clock\b)|(?<![\d.,:/])(\d\d?):(\d\d)(?![\d:])")
_CLOCK_LIST = re.compile(r"(?<![\d.,:/])((?:\d\d?\s*,\s*)*\d\d?)\s*(?:,?\s*(?:and|und|&)|,)\s*(?=\d\d?(?::\d\d)?\s*(a\.?m\b|p\.?m\b|uhr\b|o'clock\b))")
_SCHEDULE = re.compile(r"(?<![\d.,-])\d(?:[.,]5)?(?:\s?-\s?\d(?:[.,]5)?){2,3}(?![\d-])")  # 1-0-1: morning, noon, evening
_PER = {"day": r"(?:a|per|each|every|/)\s*(?:day|24 hours)|daily|taglich|tgl\.?|am tag|pro tag", "week": r"(?:a|per|each|every)\s*week|weekly|wochentlich|pro woche",
        "month": r"(?:a|per|each|every)\s*month|monthly|monatlich"}
_COUNT = {1: r"once|einmal", 2: r"twice|zweimal", 3: r"thrice|dreimal", 4: r"viermal"}
_PERIOD = re.compile("|".join(f"(?P<{k}>{v})" for k, v in _PER.items()))
_TIMES = re.compile(rf"\b(?:(?P<n>{_NUM}|{'|'.join(_WORD_NUMBERS)})(?:\s*\(\w+\))?\s*(?:x|times|-?mal)|(?P<w>once|einmal|twice|zweimal|thrice|dreimal|viermal))"
                    rf"(?![^\W\d_])(?:\s*(?:{_PERIOD.pattern}))?")
_OFTEN = (
    (re.compile(r"\b(?:every other|every second|alternate|jeden zweiten)\s+(?:day|days|night|tag)\b|\bqod\b"), (0.5, "day")),
    (re.compile(r"\bb\.?i\.?d\b\.?|\bbd\b"), (2, "day")), (re.compile(r"\bt\.?[id]\.?[ds]\b\.?"), (3, "day")), (re.compile(r"\bq\.?[id]\.?[ds]\b\.?"), (4, "day")),
    (re.compile(r"\bq\.?d\b\.?|\bnightly\b|\b(?:every|each) (?:morning|evening|night)\b"), (1, "day")),
)
_ONCE_A_DAY = re.compile(r"\bo\.?d\b\.?")
_EYE = re.compile(r"\b(?:eyes?|drops?|gtts?|ophth\w*|ointment)\b")  # there OD is the right eye
_WEEKDAYS = re.compile("|".join(rf"(?P<d{n}>\b(?:{p})\b)" for n, p in enumerate((
    "mon(?:days?)?|montags?", "tues?(?:days?)?|dienstags?", "wed(?:nesdays?)?|mittwochs?", "thu(?:rs?(?:days?)?)?|donnerstags?", "fri(?:days?)?|freitags?",
    "sat(?:urdays?)?|samstags?|sonnabends?", "sun(?:days?)?|sonntags?"))))
_EVERY_HOURS = re.compile(r"\bq\.?\s?(\d+(?:\s*-\s*\d+)?)\s*h(?:rs?|ours?)?\b")  # q8h
_EVERY_SPAN = re.compile(rf"\b(?:every|each|alle)\s+(\d\d?|{'|'.join(_WORD_NUMBERS)})\s+(?:(days|tage)|(weeks|wochen))\b")  # every 3 days
_X_FIRST = re.compile(r"\bx\s?(\d)(?=\s*(?:(?:a|per|each|every|/)\s*(?:day|week)|daily|weekly)\b)")  # x2 daily
_WHEN = (
    ("morning", re.compile(r"\bmornings?\b|\bmorgens?\b|\bmane\b|\bom\b|\bq\.?a\.?m\b")), ("noon", re.compile(r"\bnoon\b|\bmidday\b|\bmittags?\b")),
    ("afternoon", re.compile(r"\bafternoons?\b|\bnachmittags?\b")), ("evening", re.compile(r"\bevenings?\b|\babends?\b")),
    ("night", re.compile(r"\bnight(?:s|ly|time)?\b|\bbed ?time\b|\b(?:before|to) (?:bed|sleep)\b|\bq?\.?h\.?s\b|\bnocte\b|\bnachts?\b")),
    ("if needed", re.compile(r"\b(?:as|when|if|where)\s+(?:needed|required|necessary)\b|\bp\.?r\.?n\b|\bbei bedarf\b|\bb\.? ?bed\b")),
    ("extra", re.compile(r"\bextra\b|\badditional\b|\bzusatzlich\w*")),
    # "am" alone is also English "I am" and German "am Montag".
    ("am", re.compile(r"(?<![\d:])(?<![\d:] )(?<!\bi )\ba\.?m\b\.?(?=\s*(?:$|[,;/&+()]|and\b|dose\b)|.*\bp\.?m\b)|\b(?:in the|every|each) a\.?m\b")),
    ("pm", re.compile(r"(?<![\d:])(?<![\d:] )\bq?\.?p\.?m\b\.?")),
    ("breakfast", re.compile(r"\bbreakfast\b|\bfruhstuck\b")), ("lunch", re.compile(r"\blunch(?:time)?\b|\bmittagessen\b")),
    ("dinner", re.compile(r"\bdinner\b|\bsupper\b|\bevening meal\b|\babendessen\b")),
)
_MEALS = ("breakfast", "lunch", "dinner")
# What one word for a time also stands for.
_SAME_TIME = {"am": {"morning", "breakfast"}, "pm": {"afternoon", "evening", "night", "dinner"}, "breakfast": {"morning"}, "lunch": {"noon"}, "dinner": {"evening"}}
_BEFORE_PAST = re.compile(r"\b(?:was|were|previous(?:ly)?|formerly|before|instead of|replaces|(?:down |up |changed )?from|old dose|vorher|bisher|statt|von)\s*:?\s*(?:about |at )?$")
_BEFORE_SPAN = re.compile(r"\b(?:for|fur|x|every|each|alle|after|before|vor|nach)\s*(?:the (?:next|first) )?$")
_NOT_A_DOSE = re.compile(r"\b(?:bp|pressure|inr|ratio|score|stage|grade|aged?|weight|of the)\s*(?:of |is |was |:)?\s*$")
_A_LIMIT = re.compile(r"(?:\b(?:over|above|below|under|than|exceeds?|reading|target|least)|[<>\u2264\u2265])\s*$")  # "if over 140/90"
_DOSE_UNITS = ("mg", "mcg", "g", "iu", "meq", "ml", "form")


@dataclass(frozen=True)
class Fact:
    kind: str  # amount, pair, clock, often, when, weekday, schedule
    value: object
    unit: str = ""
    text: str = ""  # as printed
    needed: bool = True  # whether a line that prints it isn't covered without it


def _number(text: str) -> float:
    if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+", text):
        return float(text.replace(",", ""))
    head, _, tail = text.replace(",", ".").rpartition(".")
    return float(f"{head.replace('.', '')}.{tail}" if head else tail)


@lru_cache(maxsize=4096)
def facts(text: str | None) -> list[Fact]:
    """The amounts, times and "how often" of a text, each once. What was taken as one isn't looked at again."""
    t = _EVERY_HOURS.sub(r"every \1 hours", _plain(text))
    t = _X_FIRST.sub(r"\1 x", t)
    out: list[Fact] = []

    def take(pattern: re.Pattern, made) -> None:
        nonlocal t
        for m in list(pattern.finditer(t)):
            if "\0" in m.group(0):
                continue
            found = made(m)
            if found is None:
                continue
            past = _BEFORE_PAST.search(t[: m.start()].replace("\0", " ")) is not None
            out.extend(Fact(f.kind, f.value, f.unit, " ".join((f.text or m.group(0)).split()), f.needed and not past) for f in found)
            t = t[: m.start()] + "\0" * (m.end() - m.start()) + t[m.end():]

    def unit_of(m: re.Match) -> str:
        return next((name for n, (_p, name) in enumerate(_UNITS) if m.group(f"u{n}")), "")

    def clock(hour: str, minute: str | None, mark: str | None) -> Fact | None:
        h, m, mark = int(hour), int(minute or 0), (mark or "").replace(".", "")
        if h > 24 or m > 59:
            return None
        if mark in ("am", "pm") and h <= 12:
            return Fact("clock", (h % 12 + (12 if mark == "pm" else 0)) * 60 + m, "set")
        return Fact("clock", h * 60 + m, "set" if mark == "uhr" else "")

    def clocks(m: re.Match) -> list[Fact]:
        found = [clock(h, None, m.group(2)) for h in re.findall(r"\d+", m.group(1))]
        return [Fact(f.kind, f.value, f.unit, h) for f, h in zip(found, re.findall(r"\d+", m.group(1)), strict=False) if f]

    def one_clock(m: re.Match) -> list[Fact] | None:
        found = clock(m.group(1), m.group(2), m.group(3)) if m.group(1) else clock(m.group(4), m.group(5), None)
        return [found] if found else None

    def often(m: re.Match) -> list[Fact] | None:
        n = m.group("n")
        times = (_WORD_NUMBERS.get(n) or _number(n)) if n else next(k for k, v in _COUNT.items() if re.fullmatch(v, m.group("w")))
        per = next((k for k in _PER if m.group(k)), "")
        if not per and m.group("w") in ("once", "einmal"):  # "once the pharmacy has it"
            return None
        return [Fact("often", (times, per or "day"), needed=(times, per) != (1, "day"))]

    def pair(m: re.Match) -> list[Fact]:
        parts = tuple(p.strip() for p in m.group(0)[: m.end(2) - m.start()].split("/"))
        unit = unit_of(m)
        if parts in _FRACTIONS and unit in ("form", ""):
            return [Fact("amount", _FRACTIONS[parts], "form" if unit else "", needed=bool(unit))]
        limit = not unit and _A_LIMIT.search(t[: m.start()]) is not None
        dose = not limit and _NOT_A_DOSE.search(t[: m.start()]) is None and not re.match(_LAB, t[m.end():]) and (bool(unit) or len(parts) == 2 and _number(parts[0]) >= 5)
        return [Fact("pair", tuple(map(_number, parts)), unit, needed=dose)]

    def amount(m: re.Match) -> list[Fact]:
        value, unit = _number(m.group(1)), unit_of(m)
        before = t[: m.start()].replace("\0", " ")
        if unit in _DOSE_UNITS:
            needed = not re.match(_LAB, t[m.end():]) and _NOT_A_DOSE.search(before) is None and not (unit == "form" and (value == 1 or value >= 14))  # 28 tablets: the pack
        else:
            needed = unit == "hour" or (unit in ("day", "week") and _BEFORE_SPAN.search(before) is not None and not re.search(r"\b(?:after|before|vor|nach)\s*$", before))
        return [Fact("amount", value, unit, needed=needed)]

    def and_a_half(m: re.Match) -> list[Fact] | None:
        unit = unit_of(m) or "form"
        said = m.group(1) or re.match(r"\w+", m.group(2))[0]  # "1 (one)"
        whole = _WORD_NUMBERS.get(said) or _number(said)
        if m.group(2) and whole > 9 and unit == "form":  # "Metoprolol 25 1/2 tablet"
            return None
        return [Fact("amount", whole + (_FRACTIONS[tuple(m.group(3).split("/"))] if m.group(3) else 0.5), unit)]

    def counted(m: re.Match) -> list[Fact]:
        value = float(_WORD_NUMBERS.get(m.group(1)) or _number(m.group(1)))
        return [Fact("amount", value, "count", needed=value != 1)]

    take(_DATE, lambda m: [])
    take(_PACK, lambda m: [Fact("amount", _number(n), "pack", needed=False) for n in re.findall(r"\d+", m.group(0))[:1]])
    take(_CLOCK_LIST, clocks)
    take(_CLOCK, one_clock)
    take(_SCHEDULE, lambda m: [Fact("schedule", re.sub(r"\s", "", m.group(0)).replace(",", "."))])
    take(_COUNTED, counted)
    if not _EYE.search(t):
        take(_ONCE_A_DAY, lambda m: [Fact("often", (1, "day"), needed=False)])
    take(_WEEKDAYS, lambda m: [Fact("weekday", m.lastgroup, needed=False)])
    for pattern, value in _OFTEN:
        take(pattern, lambda m, value=value: [Fact("often", value, needed=value != (1, "day")),
                                              *(Fact("when", name) for name, words in _WHEN if words.search(m.group(0)))])  # "nightly" says both
    take(_TIMES, often)
    take(_PERIOD, lambda m: [Fact("often", (1, m.lastgroup), needed=m.lastgroup != "day")])
    take(_EVERY_SPAN, lambda m: [Fact("often", (1 / ((_WORD_NUMBERS.get(m.group(1)) or int(m.group(1)) or 1) * (7 if m.group(3) else 1)), "day"))])
    take(_AND_A_HALF, and_a_half)
    take(_ONE_FORM, lambda m: [Fact("amount", 1.0, "form", needed=False)])
    take(_HALF, lambda m: [Fact("amount", 0.5 if m.group(0).startswith("hal") else 0.25, "form")])
    take(_PAIR, pair)
    take(_IN_LETTERS, lambda m: [Fact("amount", float(_WORD_NUMBERS[m.group(1)]), "form" if _FORMS_NEXT.match(t[m.end():]) else "", needed=m.group(1) not in ("one", "eine") and _dosed(t[m.end():]))])
    take(_QUANTITY, amount)
    for name, pattern in _WHEN:
        take(pattern, lambda m, name=name: [Fact("when", name, needed=name not in _MEALS)])
    return list({(f.kind, f.value, f.unit, f.needed): f for f in out}.values())


def _dosed(after: str) -> bool:
    return re.match(rf"\s*(?:{_FORM}|hours?|mg|mcg|units?)\b", after) is not None


def _a_day(f: Fact) -> float:
    return f.value[0] / {"day": 1, "week": 7, "month": 30.4}[f.value[1]]


def _agrees(a: Fact, b: Fact) -> bool:
    if a.kind == b.kind == "amount":
        return abs(a.value - b.value) < 0.002 and (a.unit == b.unit or bool({a.unit, b.unit} & ({""} if "pack" in (a.unit, b.unit) else {"", "count"})))  # "Refills: 2" is no "2 tablets"
    if a.kind == b.kind == "when":
        return a.value == b.value or b.value in _SAME_TIME.get(a.value, ()) or a.value in _SAME_TIME.get(b.value, ())
    if a.kind == b.kind == "often":  # "weekly" and "every 7 days"
        return a.value == b.value or abs(_a_day(a) - _a_day(b)) < 0.001
    if a.kind == b.kind == "clock":
        if a.value == b.value:
            return True
        loose = [f for f in (a, b) if f.unit != "set"]
        return len(loose) == 1 and loose[0].value < 13 * 60 and (a.value - b.value) % 720 == 0
    if a.kind == b.kind:
        return a.value == b.value and (a.kind != "pair" or a.unit == b.unit or not a.unit or not b.unit)
    if {a.kind, b.kind} == {"amount", "clock"}:  # "7, 11 and 15" in one of them, "7:00" in the other
        n, at = (a, b) if a.kind == "amount" else (b, a)
        return not n.unit and n.value * 60 == at.value
    if {a.kind, b.kind} == {"amount", "often"}:
        n, times = (a, b) if a.kind == "amount" else (b, a)
        return n.unit in ("", "count") and n.value == times.value[0] and (n.unit, n.value) != ("count", 1)
    return False


def _holds(have: list[Fact], want: Fact) -> bool:
    if any(_agrees(want, f) for f in have):
        return True
    if want.kind == "pair":  # "carbidopa 25 mg / levodopa 100 mg", but not the same two the other way round
        pairs = {f.value for f in have if f.kind == "pair"}
        return want.value[::-1] not in pairs and all(any(_agrees(Fact("amount", v, want.unit), f) for f in have if f.kind == "amount") for v in want.value)
    if want.kind == "amount":
        if any(f.kind == "pair" and want.value in f.value and (not want.unit or not f.unit or want.unit == f.unit) for f in have):
            return True
        # "Take 1 tablet" where only the medicine is printed, but not where another count is.
        return want.value == 1 and want.unit in ("form", "count", "") and not any(f.kind == "amount" and f.unit in ("form", "count") and f.value != 1 and f.needed for f in have)
    if want.kind == "weekday":  # a paper may print "M/W/F"
        return not any(f.kind == "weekday" for f in have)
    if want.kind == "often" and want.value == (1, "day"):  # said by "at bedtime", but not where another "how often" is printed
        return any(f.kind in ("when", "clock", "schedule") for f in have) and not any(f.kind == "often" for f in have)
    return False


# ---- names -----------------------------------------------------------------------------------

# Words beside a medicine's name that don't name it.
_BESIDE_NAME = frozenset(
    "monthly months fortnightly breakfast lunch dinner supper monday tuesday wednesday thursday friday saturday sunday mondays tuesdays wednesdays thursdays fridays saturdays sundays montag dienstag mittwoch "
    "donnerstag freitag samstag sonntag lozenge lozenges chew chews gummy gummies supplement supplements powder liquid sachet sachets lotion elixir pen pens human recombinant reducing increasing maximum total about then altogether mg mcg ug gm gram grams unit units ml meq tab tabs tablet tablets cap caps capsule capsules pill pills puff puffs spray sprays drop drops patch patches cream "
    "ointment gel solution suspension syrup inhaler injection oral orally mouth nasal eye ear skin film coated release extended delayed immediate modified "
    "prolonged slow chewable dose doses strength one two three four half quarter extra additional once twice daily day days week weekly month hour hours every each "
    "morning evening night nightly bedtime noon needed necessary required when with without food meals water and the for from per not was until after before take taken takes "
    "taking use used continue continued continues start started starts stop stopped stops increase increased reduce reduced decrease decreased change changed new current "
    "currently please his her your their low high regular generic brand name medicine medicines medication medications drug drugs tablette tabletten kapsel kapseln tropfen "
    "halbe eine einen tag taglich morgens mittags abends nachts und mit bei bedarf zur zu".split())
_SALTS = frozenset(
    "hydrochloride hcl sodium potassium calcium sulfate sulphate succinate tartrate maleate besylate mesylate acetate citrate phosphate fumarate bromide hydrobromide "
    "er xr sr cr la xl ir ec dr odt natrium".split())
# Endings of medicines' usual names, and names that have none of them. Only to see that a line may name a medicine.
_USUAL = re.compile(
    r"\w{3,}(?:pril|prilat|sartan|olol|alol|ilol|statin|prazole|tidine|dipine|thiazide|semide|azepam|azolam|zodone|oxetine|ipramine|triptyline|cillins?|"
    r"mycin|micin|cycline|oxacin|conazole|vudine|ciclovir|cyclovir|gliptin|gliflozin|glutide|glitazone|formin|profen|oxicam|coxib|triptan|setron|"
    r"parin|xaban|gatran|grel|tropium|terol|asone|solone|onide|zosin|dronate|lukast|gabalin|pentin|racetam|triptan|apine|peridol|piprazole|"
    r"capone|giline|pexole|mab|tinib|codone|morphone|caine)\b|cef\w{4,}\b|ceph(?:al(?:exin|othin|osporins?)|radine)\b")
_USUAL_NAMES = frozenset(
    "aspirin ibuprofen naproxen paracetamol acetaminophen warfarin digoxin insulin levothyroxine liothyronine prednisone hydrocortisone methotrexate allopurinol colchicine "
    "amiodarone clonidine spironolactone hydralazine nitroglycerin morphine codeine tramadol fentanyl methadone lithium lamotrigine carbamazepine phenytoin valproate "
    "topiramate quetiapine bupropion venlafaxine mirtazapine sertraline terbutaline trazodone buspirone zolpidem melatonin levodopa carbidopa amantadine donepezil memantine glipizide glyburide "
    "glimepiride tamsulosin finasteride sildenafil tadalafil estradiol progesterone tamoxifen letrozole anastrozole nitrofurantoin trimethoprim sulfamethoxazole "
    "metronidazole hydroxychloroquine azathioprine mycophenolate tacrolimus cyclosporine sulfasalazine mesalamine loperamide metoclopramide ondansetron "
    "diphenhydramine hydroxyzine promethazine cetirizine loratadine benzonatate guaifenesin pseudoephedrine".split())
_USUAL_NOT = frozenset("cholesterol sterol ergosterol".split())


def _tokens(text: str) -> list[str]:
    return re.findall(r"[^\W_]+(?:'s)?", _plain(text))


def _name_words(name: str | None) -> list[str]:
    """The words a medicine's name is known by."""
    name = re.sub(rf"{_NUM}\s*-?\s*(?:mg|mcg|ug|g|ml|iu|units?|meq|%)(?![a-z])", " ", _plain(name))
    words = [w for w in re.findall(r"[^\W_]+", name) if re.search(r"[a-z]", w) and len(w) > 1 and w not in _BESIDE_NAME]
    return [w for n, w in enumerate(words) if not n or w not in _SALTS]  # "Calcium carbonate" is no salt of anything


_SAME_FORM = {"hcl": "hydrochloride", "sulphate": "sulfate", "natrium": "sodium", "xr": "er", "extended": "er", "sr": "sr", "delayed": "dr", "ec": "dr", "enteric": "dr"}
_RELEASE = frozenset("er xr sr cr la xl ir ec dr odt extended delayed enteric".split())


def _forms(words: list[str], name: list[str], *, anywhere: bool = False) -> set[str]:
    """The salt and the kind of release (tartrate, XL) printed right after a medicine's name, one word for the same thing.
    `anywhere`: also further on, in the name and dose of a row."""
    out = set()
    for at in (n for n, w in enumerate(words) if w in name):
        for w in words[at + 1:]:
            if (w in _SALTS or w in _RELEASE) and w not in name:
                out.add(_SAME_FORM.get(w, w))
            elif not anywhere:
                break
    if out & {"xl", "sr", "la", "cr"}:  # "XL (extended release)" is one thing
        out.discard("er")
    return out


_LOOKS_LIKE = str.maketrans("1ij0", "lllo")  # letters an engine takes for each other


def _alike(a: str, b: str, loose: bool) -> bool:
    if a == b:
        return True
    if not loose or min(len(a), len(b)) < 4:
        return False
    if (x := a.translate(_LOOKS_LIKE).replace("rn", "m")) == (y := b.translate(_LOOKS_LIKE).replace("rn", "m")):
        return True
    if _usual([a]) and _usual([b]):  # prednisone and prednisolone
        return False
    return SequenceMatcher(None, x, y, autojunk=False).ratio() >= 0.85  # one letter in seven


def _has(words: Iterable[str], word: str, loose: bool) -> bool:
    words = words if isinstance(words, (set, frozenset, list, tuple)) else list(words)
    return word in words or (loose and any(_alike(word, w, True) or (len(word) > 4 and word in w) for w in words))


def _usual(words: Iterable[str]) -> list[str]:
    return [w for w in words if w in _USUAL_NAMES or (_USUAL.fullmatch(w) and w not in _USUAL_NOT)]


# Words that many medicines share, so one of them alone doesn't say which.
_SHARED = frozenset(
    "insulin acid vitamin calcium magnesium sodium potassium iron zinc ferrous carbonate chloride citrate gluconate sulfate sulphate oxide hydroxide oil extract eye nasal human "
    "recombinant vaccine contrast dye hair complex multi".split())


def _is_on(words: list[str], name: list[str], loose: bool) -> bool:
    """Whether a line is about the medicine called `name`: it has the whole name, or a word of it that only it has."""
    hits = [w for w in name if _has(words, w, loose)]
    if len(name) == 1 and hits and name[0] in _SHARED:  # "Insulin", where glargine is printed
        return not _other_beside(words, hits, loose)
    return bool(hits) and (len(hits) == len(name) or any(w not in _SHARED for w in hits) or not _other_beside(words, hits, loose))


def _other_beside(words: list[str], hits: list[str], loose: bool) -> bool:
    """Whether a word that names something else stands beside a shared one: "Insulin lispro", where glargine was read."""
    for at in (n for n, w in enumerate(words) if _has(hits, w, loose)):
        for w in (*words[max(0, at - 1):at], *words[at + 1:at + 2]):
            if re.fullmatch(r"[a-z]{4,}", w) and w not in _DIRECTING and w not in _A_SENTENCE and w not in _NO_NAME and (w not in _SALTS or w in ("calcium", "sodium", "potassium")) and not _has(hits, w, loose):
                return True
    return False


# ---- started, stopped, continued -------------------------------------------------------------

STOP, START, KEEP, MORE, LESS, CHANGE = "stop", "start", "keep", "more", "less", "change"
_SAID = re.compile(
    r"(?P<keep>\b(?:do not|don't|never|must not|should not|nicht)\s+(?:suddenly |abruptly )?(?:stop|discontinue|absetzen)\w*|(?<!dis)\bcontinu(?:e|ed|es|ing)\b|\bunchanged\b|"
    r"\b(?:keep|stay|remain|carry)\w*\s+(?:on|taking)\b|\bweiter\w*|\bunverandert\b)"
    r"|(?P<none>\bnot (?:yet )?(?:been )?(?:start|begun|increas|reduc|chang)\w*|\b(?:stop|hold)(?: taking)?(?: \w+)? if\b|\bstop(?:ped|s|ping)? (?:smoking|drinking|alcohol|tobacco)\b|\b(?:then|and) stop\b(?=[.,;)]|$)|\bstart(?:ing)? (?:date|dose)\b|\bstop date\b)"
    r"|(?P<swap>\b(?:replac(?:e|ed|es|ing)|switch(?:ed)?|swap(?:ped)?|ersetzt)\b|\bchanged? from (?=[a-z]{5,})(?!daily|weekly|twice|three|morning|evening|night|tablet)|"
    r"\bchang(?:e|ed|ing) (?!the |to )(?=[a-z]{5,}(?: \d[\d.,]* ?(?:mg|mcg))? to (?!daily|weekly|twice|three|morning|every|night|tablet)[a-z]{5,}))"
    r"|(?P<stop>\bstop(?:ped|s|ping)?\b|\bdiscontinu\w+|\bd/c\b|\bceas(?:e|ed)\b|\bwith(?:drawn|held)\b|\b(?:on )?hold\b|\bheld\b|\bpaused?\b|\bno longer\b|\b(?:not to be|do not|don't) take?n?\b|\bnot tak(?:ing|en)\b|"
    r"\babgesetzt\b|\babsetzen\b|\bpausier\w+|\bcome off\b|\bcame off\b)"
    r"|(?P<start>\b(?:re-?)?start(?:ed|s|ing)?\b|\bresum(?:e|ed|ing)\b|\bbeg[aiu]n(?:s|ning)?\b|\binitiat\w+|\bcommenc\w+|\badd(?:ed)?\b|\bnew(?:ly)?\b(?! bottle)|\bangesetzt\b|\bneu\b|\bbeginn\w*|\bbegonnen\b)"
    r"|(?P<more>\bincreas\w+|\braised?\b|\bup-?titrat\w+|\berhoht\b)|(?P<less>\breduc(?:e|ed|es|ing)\b|\bdecreas\w+|\blower(?:ed|ing)?\b|\btaper\w*|\bcut (?:back|down)\b|\breduziert\b)"
    r"|(?P<change>\bchang(?:e|ed|es|ing)\b|\badjust\w+|\bgeandert\b)")


def _said(text: str) -> list[tuple[int, str]]:
    """(place, word) of each word of `text` that says what happens with a medicine."""
    return [(m.start(), m.lastgroup) for m in _SAID.finditer(_plain(text)) if m.lastgroup != "none"]


def _taken_back(said: list[tuple[int, str]], text: str, name: list[str]) -> list[tuple[int, str]]:
    """Without a stop that a later word about the same medicine takes back: "stopped in 2020 and restarted at 25 mg"."""
    def of_it(at: int, word: str) -> bool:
        m = re.match(r"(?:re-?start|resum)\w*", text[at:]) or (re.match(r"\w+", text[at:]) if word == KEEP and re.search(r"\bnow\s+$", text[:at]) else None)
        after = re.findall(r"\w+", text[at + m.end():])[:1] if m else [""]
        return not after or after[0] in ("at", "on", "in", "it", "with", "today", "later", "after", "the", "this") or after[0][:1].isdigit() or after[0] in name

    back = max((at for at, word in said if of_it(at, word)), default=-1)
    return [(at, word) for at, word in said if word != STOP or at > back]


def _swapped(text: str, at: int, name_at: int) -> str:
    """"Ramipril replaced by valsartan", "switched from ramipril to valsartan": what that says of the one at `name_at`."""
    return START if name_at > at and re.search(r"\b(?:by|with|to|durch)\b", text[at:name_at]) else STOP


def _claims(row: dict) -> set[str]:
    text = " ".join(str(row.get(f) or "") for f in ("name_raw", "dose_raw", "sig_raw"))
    said = {STOP if word == "swap" else word for _at, word in _taken_back(_said(text), _plain(text), _name_words(row.get("name_raw")))}
    return said | {{"started": START, "stopped": STOP}.get(row.get("context"), "")} - {""}


# ---- the page put together -------------------------------------------------------------------


@dataclass
class Line:
    """One printed row, or one line of a text. `n` is its place, or its line number."""

    text: str
    n: int
    step: float = 1.0  # how far under the one before it stands, in usual steps
    times: tuple[tuple[str, tuple[Fact, ...]], ...] = ()  # the times of a table's columns that hold something on this row, each as printed
    plan: str = ""  # what those columns hold, as "1-0-1", when each is a number
    full: bool = False  # every column of times holds something


@dataclass
class Segment:
    text: str
    lines: list[int]
    kind: str = ""  # the heading it stands under: MEDICINE, ALLERGY or none
    over: str = ""  # what that heading says of the medicines under it: STOP, START ...
    heading: str = ""
    shown: str = ""  # as it is quoted: with its heading, when that is on the same line
    answers: bool = False  # it is one of several questions with their answers on a line
    times: tuple[tuple[str, tuple[Fact, ...]], ...] = ()
    plan: str = ""
    full: bool = False
    plain: str = ""
    words: list[str] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)

    def __post_init__(self):
        self.plain = _plain(self.text)
        self.words = _tokens(self.text)
        self.facts = facts(self.text)

    def by_column(self) -> list[Fact]:
        """What the columns of a table say of the times on this row."""
        out = [f for _name, fs in self.times for f in fs]
        out += [Fact("schedule", self.plan)] if self.plan else []
        by_the_day = self.times and all(f.kind in ("when", "clock") and f.value not in ("if needed", "extra") for _name, fs in self.times for f in fs)
        return out + ([Fact("often", (len(self.times), "day"))] if by_the_day else [])

    def times_left(self, have: list[Fact], sig: str) -> list[str]:
        """The headings of the columns whose time wasn't read."""
        if self.plan and (any(f.kind == "schedule" and f.value == self.plan for f in have) or "-".join(re.findall(r"[\d.]+", sig.replace(",", "."))) == self.plan):
            return []
        if self.full and any(f.kind == "often" and f.value == (len(self.times), "day") for f in have):  # "twice daily", where morning and evening are all there is
            return []
        return [name for name, fs in self.times if not (any(_holds(have, f) for f in fs) and all(_holds(have, f) for f in fs if f.kind not in ("when", "clock")))]


_OF_MEDICINES = frozenset(
    "medication medications medicine medicines meds drugs drug prescriptions prescription regimen rx medikation medikamente medikament medikationsplan medicamentos "
    "medicacion medicaments traitement".split())
_OF_ALLERGIES = frozenset(
    "allergy allergies allergen allergens allergien allergie unvertraglichkeiten alergias alergia intolerance intolerances intoleranzen sensitivities".split())
_IN_HEADING = frozenset(
    "last given current currently home discharge active new your regular outpatient inpatient list at on admission to of the and or known drug food environmental adverse reaction reactions "
    "other latex patient reported history summary plan schedule taken taking take started start stopped stop changed change changes unchanged continue continued continuing discontinued "
    "increased reduced held paused long term short repeat acute as needed prn over counter supplements vitamins name dose doses strength route frequency how often when severity type status "
    "date noted onset comment comments instructions directions for reason indication last previous before after visit sig dispense dispensed refill refills quantity qty prescriber provider pharmacy filled ordered class form unit units time times aktuelle aktuell bekannte dosis einnahme these you should are".split())
_STATUS_ALONE = {
    STOP: frozenset(("stopped", "stop", "discontinued", "stop taking", "abgesetzt", "held", "on hold", "paused")),
    START: frozenset(("started", "start", "new", "start taking", "newly started", "neu")),
    KEEP: frozenset(("continue", "continued", "unchanged", "continue taking", "no change", "unverandert", "weiter")),
    CHANGE: frozenset(("changed", "change", "changes", "dose changed", "dose changes", "geandert", "increased", "reduced")),
}
_OTHER_TITLES = allergy_words._ORDINARY | frozenset(
    "assessment/plan plan diagnosis diagnoses diagnosen diagnose diagnostics findings recommendation recommendations comment comments vital signs observations investigations "
    "appointments next steps befund beurteilung prozedere procedere therapie epikrise anamnese signature signed social history conditions problems".split())
_ABOUT_PAPER = re.compile(
    r"^(?:name|patient(?:in)?|date|datum|dob|born|birth|geburtsdatum|address|phone|tel|fax|doctor|dr\.?|gp|physician|provider|prescriber|pharmacy|page|seite|printed|reviewed|"
    r"updated|verified|mrn|id|nhs|sex|age|weight|height|signed|signature|clinic|hospital|insurance|visit|location|ward|reported by|collected)\b")
_PLACE = re.compile(r"\b(?:street|road|avenue|lane|strasse|clinic|klinik|hospital|practice|praxis|pharmacy|apotheke|surgery|centre|center|department)\b")
_ON_FROM = re.compile(
    r"^(?:take|taking|use|apply|inhale|inject|give|swallow|chew|place|put|insert|instill|with|without|by mouth|orally|for|to|and|or|then|until|if|as|when|once|twice|every|each|in the|at|"
    r"before|after|on|per|via|half|one|two|three|indications?|reasons?|directions?|instructions?|sig|dose|route|frequency|how|started|start date|last|since|prescribed|refills?|"
    r"commonly known|also known|known as|generic|brand|last filled|last taken|qty|quantity|dispense|comments?|notes?|reactions?|severity|type|status|onset|noted|je|zu|zur|bei|nach|vor|mit|um|\d)\b")
_RUNS_ON = re.compile(r"(?:[,(/&+-]|\b(?:and|or|of|the|a|an|to|with|at|on|in|for|by|from|her|his|your|their|was|is|und|mit|um|zu|von|take|taking|took|every|each|per|"
                      r"started|stopped|continue|increase|increased|reduce|reduced|stop|start))$")
_A_SENTENCE = frozenset("is are was were has have had should may can will would please you we she he they it this that your if there".split())
_NO_NAME = frozenset(
    "none nil no known unknown see above below list attached reviewed updated verified file record records recorded reported noted new this that these visit admission since childhood child adult "
    "year years month months date onset onsets status active confirmed unconfirmed suspected possible likely type severity severe moderate mild reaction reactions allergy allergies allergic "
    "adverse intolerance intolerances patient family mother father drug drugs medication medicine food foods environmental environment class category criticality high medium low when after with from "
    "the and was were has had her his their for not are other others comment comments name substance allergen allergens description first last seen by day days hour hours causes caused gives gave "
    "developed got tablet tablets dose bekannt keine leicht schwer seit reaktion".split())
_REACTIONS = re.compile(
    r"anaph\w+|hives|urticaria\w*|rash\w*|itch\w*|prurit\w*|swell\w*|swollen|angio-?o?edema|wheez\w*|bronchospasm|breath\w*|nausea|vomit\w*|diarrh\w*|throat|dizz\w*|"
    r"fever|cough|stevens|johnson|shock|collapse\w*|faint\w*|blister\w*|ausschlag|atemnot|anaphylaxie|quaddeln|schwellung")
_ALLERGIC_TO = re.compile(r"\ballerg(?:ic|y|ies) to\b|\b(?:anaphyla\w+|hypersensitiv\w+) to\b|\ballergisch (?:auf|gegen)\b|\ballergi(?:e|en) gegen\b")
_NOT_TAKEN = re.compile(r"\b(?:sodium|salt|caffeine|cholesterol|contrast|kontrastmittel|gadolinium|tracer|technique)\b")  # food, and what a scan is made with
_CLAUSE = re.compile(r"[.:(!?]|\b(?:which|that|who|because|but|so|since|causing|with|when|where|after|as|he|she|it|they|takes|took|has|had|is|was|we|used|for|during|therefore|thus|die|der|das|mit|seit)\b")
# What a letter goes on with after an allergy, "and lives alone": never an allergy's name.
_NO_ALLERGY = frozenset("avoids avoid avoided confirmed reported reportedly otherwise well lives live alone uses use carries wears works known suspected documented tested testing childhood asthma eczema hay fever sees comes feels remains denies smokes".split())
_ANYONE = re.compile(r"\b(?:patients|people|persons|anyone|those) (?:with|who)\b|\bif (?:you|the patient)\b")  # advice for all
_ALLERGY_TO = re.compile(r"\b(?:allerg(?:ic|y|ies|isch|ien?)|hypersensitiv\w+|anaphyla\w+|reactions?|reacted) (?:to|gegen|auf)\b")
# "latex allergy" and "a bad reaction to latex", in a sentence. Not a clinic or a test, nor "a good reaction to physiotherapy".
_ALLERGY_OF = re.compile(r"\ballerg(?:y|ies)\b(?!\s*(?:to\b|clinic|test|skin|specialist|season|shot|nurse|service|team|list|status|history|information|relief|medic|tablet|department|unit|"
                         r"doctor|consultant|cent(?:re|er)|(?:and|&) immunology))")
_REACTED_TO = re.compile(
    r"(?:\b(?:(?:allergic|adverse|bad|severe|serious|anaphylactic|mild|skin|nasty|drug|hypersensitivity) reactions?|(?:had|has|have|having|with|of|as) (?:an? |previous |prior |past )*reactions?|"
    r"reacted(?: badly| severely)?|intoleran(?:t|ce)) to|^\W*reactions? to|\bintoleran(?:t|ce) of)\s+(?:an? |the )?((?:[^\W\d][\w'-]*\s*){1,3})")
_NO_SUBSTANCE = frozenset(
    "vaccine vaccines vaccination vaccinations injection jab medicine medicines medication medications drug drugs food foods pain stress news heat cold exercise surgery "
    "a an and or of in on due because about regarding any some many multiple several seasonal spring skin contact nasal documented listed discussed discuss reports report review checked check "
    "cpap activity noise asked updates update possible true immediate it them me being treatment therapy light so such which where also only still during through into over under".split())
# "Latex allergy? No"; "Penicillin: no known allergy"; "Allergic to latex  No".
_ANSWERED_NO = re.compile(
    r"\?\s*(?:no|none|nein|n)\b|^(?=[^:?]{2,60}(?::| -)|[^:?]{0,50}allerg)[^:?]{2,60}(?::| -| {2,})\s*(?:none(?: known)?|denied|nein|n|negative|not allergic|no(?: (?:known|documented|reported|drug|history of))*(?: (?:allerg(?:y|ies)|reactions?))?)\W*$|"
    r"\ballerg\w* to [^.:;?]{2,40}\s(?:no|nein)\W*$")
_YES = re.compile(r"\b(?:yes|ja)\b")
_ONLY_AN_ANSWER = re.compile(r"\W*(?:yes|no|none|ja|nein)\W*")
# An answer on a line: after a question mark, or after a colon, a dash or a gap where the next thing follows or the line ends.
_ANSWER = re.compile(r"(?:(?<=\?)\W*|(?:(?<=:)|(?<= -)|(?<=  )|(?<=\]))\s*(?=\w+\s*(?:$|[,;.:(\[]| - |  |\s[^:?]{2,40}[:?]\s*(?:yes|no|ja|nein)\b)))(yes|no|none|ja|nein|y|n)\b", re.I)


_HEADS_ALLERGIES = re.compile(r"(?:\W*|.*\s(?=(?-i:[A-Z])))(?:(?:any|known|drug|food|medication|medicine|other|do you have|current) )*allerg(?:y|ies)\s*(?:\([^()]*\))?\s*[:?]\W*(?:(?:yes|ja)\W+)?(?=\w)(.+)", re.I | re.S)


_ASKS_FOR_THEM = re.compile(r"\W*(?:(?:any|known|drug|food|medication|medicine|other|do you have|current) )*allerg(?:y|ies)\s*\?\W*(?:(?:yes|ja)\W*)?", re.I)
_ASKING = re.compile(r"\W*(?:are|is|do|does|did|have|has|any|what|which|who|when|where|how|if|allerg\w*)\b", re.I)


def _says_no(plain: str) -> bool:
    """Whether a line holds a question answered "no", and no "yes" beside it."""
    return _ANSWERED_NO.search(plain) is not None and not _YES.search(plain)


def _asks_only(plain: str) -> bool:
    return plain.rstrip().endswith("?")


def _after_answers(text: str) -> tuple[list[int], bool]:
    """Where to cut a line that holds several questions, each with its answer, and whether it does: "Latex allergy? No
    Penicillin allergy? Yes". "Yes" and "No" both printed beside one question are one answer, which says nothing."""
    found: list[re.Match] = []
    for m in _ANSWER.finditer(text):
        if not found or re.search(r"\w", re.sub(r"[\[(]\s*x?\s*[\])]", "", text[found[-1].end():m.start(1)], flags=re.I)):
            found.append(m)
    cuts = []
    for a, b in zip(found, found[1:], strict=False):
        between = text[a.end():b.start(1)]
        starts = [[m.end() for m in re.finditer(sign, between) if re.search(r"\w", between[m.end():])] for sign in (r" {2,}|[.;]\s", r",\s")]
        if any(starts) or a[1].lower() not in ("yes", "ja", "y") or re.match(r"\s*\w", between):  # not in "Yes: latex  Smoker? No" of one gap
            cuts.append(a.end() + next((s[-1] for s in starts if s), 0))
    if found and re.search(r"\?\W*$", text[:found[-1].start(1)]) and found[-1][1].lower() in ("no", "none", "nein", "n") and (m := re.match(r"\s*(?:[.;]| {2,})\s*(?=\w)", text[found[-1].end():])):
        cuts.append(found[-1].end() + m.end())  # "Any other allergies? No. Allergic to latex."
    return cuts, len(found) > 1
_MAYBE = re.compile(r"\b(?:common|may|might|can|could|if|any|risk|signs?|watch)\b")  # a leaflet
_PARTED = re.compile(r"[.;!](?:\s|$)|\b(?:but|however|although)\b|\band (?:is|has|had)\b")
_SPEAKS_OF_ONE = re.compile(r"allerg|intoleran|hypersens|anaphyl|\breact")


# A word that may say there is none. What it is about is never worked out: Review shows the line (`_no_near`).
_NO_WORD = re.compile(
    r"\b(?:no(?!\.? ?\d)|not|none|nil|never|without|negative|den(?:y|ies|ied|ying)|unlikely|excluded|disprove[dn]|removed|ruled out|nein|nicht|keine?)\b|"
    r"\b(?:is|are|was|were|has|have|had|does|do|did)n't\b|(?<=[:?] )n\b")
_AN_ANSWER = r"(?:yes|no|none|ja|nein|y|n)\b"
_A_LABEL = r"[^\W\d_][^:?.,;|]{0,40}"
# Where one thing on a line ends and the next begins: a wide gap, a bar, a semicolon, the end of a sentence; after the answer to a
# question, where the next one follows; and before a label that follows a comma, a bracket or a dash ("Penicillin, Smoker: No").
_ITEM_ENDS = re.compile(
    rf" {{2,}}|\s*[\t|;]\s*|(?!(?<=\b[Nn]o)\.\s*\d)[.!](?=\s|$)\s*|(?<=\?)\W*(?i:{_AN_ANSWER})[\s,/]+(?={_A_LABEL}[:?])|(?<=:)\s*(?i:{_AN_ANSWER})[\s,/]+(?={_A_LABEL}[:?]\s*(?i:{_AN_ANSWER}))|"
    rf"(?<=:)\s*(?i:{_AN_ANSWER})\s+(?=[A-Z][a-z]{_A_LABEL}:)")
_NEXT_LABEL = re.compile(rf"(?:,|\)|\s[-\u2013/])\s*(?!(?i:allerg(?:y|ic|ies)|reactions?|type|severity|status)\s*[:?])(?={_A_LABEL}:)")
_ONLY_NO_OR_YES = re.compile(r"(?:\W*\b(?:yes|no|none(?: known)?|ja|nein|y|n|denied|negative|not allergic)\b)+\W*")
_BOX = re.compile(r"\[\s*[x\u2713\u2714]?\s*\]|\(\s*[x\u2713\u2714]?\s*\)|[\u2610\u2611\u2612]", re.I)


def _ticked(plain: str) -> str:
    """A question's answer without the box that isn't ticked: "[x] No [ ] Yes" is "No". Only where each box stands before its word."""
    boxes = list(_BOX.finditer(plain))
    if not any(re.search(r"[x\u2713\u2714\u2611\u2612]", b[0], re.I) for b in boxes) or re.search(rf"\b{_AN_ANSWER}", plain[: boxes[0].start()]):
        return plain
    return " ".join(_BOX.sub(" ", re.sub(rf"(?:\[\s*\]|\(\s*\)|\u2610)\s*{_AN_ANSWER}", " ", plain)).split())


def _items(text: str) -> list[str]:
    """The things a printed line says one after the other, where it can be cut for sure (`_ITEM_ENDS`). With single spaces alone,
    "Penicillin Smoker: No", it can't. An answer in the next cell goes with its question."""
    out: list[str] = []
    at, gap = 0, False
    cuts = [(m.start() if not re.match(r"\W*\w", m[0]) else m.end(), m.end(), re.match(r" {2,}|\s*[\t|]", m[0]) is not None) for m in _ITEM_ENDS.finditer(text)]
    for m in _NEXT_LABEL.finditer(text):
        before = _plain(text[max((e for _s, e, _g in cuts if e <= m.start()), default=0):m.start()])
        if not re.search(rf"{_ALLERGY_TO.pattern}(?!\s*:)|\?", before):  # not in "Any allergies to penicillin, latex: no"
            cuts.append((m.end(), m.end(), False))
    for a, b, wide in [*sorted(cuts), (len(text), len(text), False)]:
        piece, said = text[at:a].strip(" ,"), _plain(text[at:a]).strip()
        if gap and out and said and (_ONLY_NO_OR_YES.fullmatch(_BOX.sub(" ", said)) or re.fullmatch(rf"allerg(?:y|ic)\s*[:?]\W*{_AN_ANSWER}\W*", said)) and (
                re.search(r"[?:]$|\ballerg\w*$|\breactions?$", _plain(out[-1])) or said.startswith("allerg") or (_BOX.search(said) and _ONLY_NO_OR_YES.search(_plain(out[-1])))):
            out[-1] = f"{out[-1]} {piece}"
        elif re.search(r"\w", piece):
            out.append(piece)
        at, gap = b, wide
    return out


# What looks like a plain denial of one thing: "Penicillin allergy: No", "Allergic to latex? No", "No known penicillin allergy".
_ONE = r"([^\W\d_][\w'-]*(?: [^\W\d_][\w'-]*){0,2}?)"
_ANY = (r"(?:(?:known|any|an?|the|have|had|has|been|be|being|is|to be|to have|true|documented|reported|recorded|previous|prior|past|personal|history of|evidence of|record of|signs? of|currently?|"
        r"found|thought|drug|food) )*")
_NOBODY = (r"(?:(?:there (?:is|are|was)|(?:the )?(?:patient|pt|client)|he|she|i|they|you) )?(?:(?:is|are|am|was|has|have|had|does|do|did) )?"
           r"(?:no|not|never|den(?:y|ies|ied|ying)|without|(?:is|are|was|has|have|had|does|do|did)n't|(?:tested )?negative for|nicht|keine?) ")
_ASKS = rf"(?:(?:are|is|do|does|did|have|has) (?:you|he|she|they|(?:the )?patient|your child) )?{_ANY}"
_AN_ALLERGY = r"(?:allerg(?:y|ies|ic)(?: reactions?)?|(?:bad |adverse )?reactions?|intoleran(?:ce|t)|(?:hyper)?sensitiv(?:e|ity))"
_IS_NO = r"(?:none(?: known)?|no(?: known)?(?: (?:allerg(?:y|ies)|reactions?))?|n|nein|never|denie[sd]|negative|not allergic)"
_THEN = r"(?:\s*[?:]\s*|\s+(?:- )?)"
_AT_THE_END = r"(?: (?:known|reported|documented|recorded|noted|on file|at this time))?"
_PLAIN_NO = [re.compile(p) for p in (
    rf"{_NOBODY}{_ANY}{_ONE} {_AN_ALLERGY}{_AT_THE_END}",
    rf"{_NOBODY}{_ANY}{_AN_ALLERGY} (?:to|of|gegen|auf) {_ANY}{_ONE}{_AT_THE_END}",
    rf"{_ASKS}{_AN_ALLERGY} (?:to|of|gegen|auf):? {_ANY}{_ONE}{_THEN}{_IS_NO}",
    rf"{_ASKS}{_ONE}(?: {_AN_ALLERGY})?{_THEN}{_IS_NO}",
    rf"(?:{_ONE} allerg(?:y|ies)|allerg(?:y|ies) to {_ONE})(?: (?:label|status|has|have|had|was|is|been|now|formally))* (?:ruled out|excluded|disprove[dn]|removed)",
)]
_ASKED_OF_ALL = re.compile(rf"{_ASKS}{_AN_ALLERGY}{_THEN}{_IS_NO}")
_ALLERGIES_LABEL = re.compile(r"^(?:(?:known|drug|food|medication) )*allergies\s*:\s*(?=\w)")
_ONE_LABEL = re.compile(r"\W*[A-Z][a-z]+(?: [a-z][\w'-]*)+\s*[?:]")  # "Fall risk: No"
_TESTED_NEGATIVE = re.compile(r"[^:?]{2,60}(?::| -| {2,}| )\s*negative")
# Names of one thing in more than one word. Most others are quoted, as "Penicillin Smoker: No" holds two. Not all are: "Penicillin
# Medications: None" passes for one thing (docs/follow-ups.md).
_ONE_IN_WORDS = re.compile(
    r"(?:tree|ground|brazil) nuts?|(?:bee|wasp|insect|hornet) (?:stings?|venom|bites?)|(?:contrast|x-?ray|iv|iodine|iodinated) (?:dye|contrast|media|medium|agents?)|"
    r"(?:adhesive|surgical|medical) (?:tape|plasters?|adhesives?)|(?:house )?dust mites?|(?:cat|dog|pet|animal|horse) (?:hair|dander|fur)|cow'?s milk|egg whites?|(?:grass|tree|weed) pollen|"
    r"[^\W\d_]{3,}(?: [a-z])?(?: (?:antibiotics?|drugs?|medicines?|medications?|products?|based))?")


def _plain_no(item: str, tested: bool = False, cut: bool = False) -> bool:
    """Whether the whole of an item looks as if it says that there is no allergy, or none to the one thing it names. `tested`: it stands in a
    laboratory's report, whose "negative" is a result. `cut`: it was cut off what stands before it, so its label is all its own."""
    said = re.sub(r"^\W*(?:\d+[.)]\s*)?|[\s.,;:!-]+$", "", " ".join(_ticked(_plain(item)).split()))
    said = _ALLERGIES_LABEL.sub("", said)
    if allergy_words.says_none(said) or _ASKED_OF_ALL.fullmatch(said) or (tested and _TESTED_NEGATIVE.fullmatch(said)):
        return True
    for pattern in _PLAIN_NO:
        if m := pattern.fullmatch(said):
            one = next(filter(None, m.groups()))
            whole = _ONE_IN_WORDS.fullmatch(one) or ((cut or _ONE_LABEL.match(item)) and not _usual(one.split()) and not _SPEAKS_OF_ONE.search(said))
            if whole and not _NO_WORD.search(one) and not re.search(r"\ballerg", one) and not set(one.split()) & (_A_SENTENCE | {"and", "or"}):
                return True
    parts = [p for p in re.split(r",\s", said) if p]
    return len(parts) > 1 and all(_plain_no(p, tested) for p in parts)  # "No latex allergy, no egg allergy"


# The headings of a table of results, "Allergen  Result  Class", and that no medicine is given, "Medications: none given".
_OF_RESULTS = frozenset("result results flag flags ku reference interval analyte test tests component cutoff".split())
_IN_RESULTS = _OF_RESULTS | frozenset(
    "allergen allergens antibiotic drug drugs name unit units class value values range ref low high normal abnormal status l kua ml ig ige specific interpretation date collected performed level method "
    "specimen lab your current previous in and of".split())
_NONE_GIVEN = re.compile(
    r"(?!\W*not tak(?:ing|en)\W*$)\W*(?:none|no|nil|not|n/?a|unknown|keine?)(?: (?:known|current|currently|given|provided|stated|taken|taking|any|on file|listed|recorded|reported|applicable|available|specified|at this time|medications?|"
    r"medicines?|meds|drugs?|prescribed))*\W*")


def _heads_results(text: str) -> bool:
    words = _tokens(text)
    return len(words) > 1 and bool(set(words) & _OF_RESULTS) and set(words) <= _IN_RESULTS


def _heading(text: str, kind: str) -> tuple[str, str, str] | None:
    """(what it heads, what it says of them, the rest of the line), or None. `kind` is the heading above."""
    if _heads_results(text):
        return None
    title, colon, rest = text.partition(":")
    if not colon and (cells := re.split(r" {2,}", text.strip(), maxsplit=1))[1:] and set(_tokens(cells[0])) & (_OF_ALLERGIES | _OF_MEDICINES):
        title, rest = cells
        if set(_tokens(rest)) <= _IN_HEADING | _OF_MEDICINES | _OF_ALLERGIES:  # the headings of a table
            title, rest = text, ""
    words = _tokens(title)
    if not words or len(words) > 9 or (rest.strip() and words[-1] in ("date", "number", "datum")) or re.search(r"\d", title) or title.rstrip().endswith("."):
        return None
    if _after_answers(text)[1]:  # "Latex allergy: No  Egg allergy: Yes"
        return None
    if "latex" in words and re.fullmatch(r"\W*(?:yes|no|none|denied|ja|nein)\W*", _plain(rest)):  # "Latex allergy: no" is the allergy itself
        return None
    said = " ".join(words)
    alone = next((status for status, titles in _STATUS_ALONE.items() if said in titles), "")
    if alone and not rest.strip():
        return MEDICINE, alone, ""
    known = set(words)
    if not known <= _IN_HEADING | _OF_MEDICINES | _OF_ALLERGIES:
        return None
    if known & _OF_ALLERGIES or {"adverse", "reaction"} <= known or {"adverse", "reactions"} <= known or {"drug", "reactions"} <= known:
        return ALLERGY, "", rest
    if kind == ALLERGY and colon and rest.strip() and known <= {"drug", "drugs", "food", "environmental", "latex", "other", "reaction", "reactions", "severity", "type", "status"}:
        return None  # "Drug: penicillin", under Allergies
    if kind == ALLERGY and {"reaction", "severity"} & known:
        return ALLERGY, "", rest
    if known & _OF_MEDICINES:
        if not colon and not rest and len(words) == 1 and words[0] in ("drug", "prescription", "rx"):
            return None
        says = [w for _at, w in _said(title) if w != "swap"]
        return MEDICINE, says[0] if says else "", rest
    return None


def _ends_section(text: str) -> bool:
    """Whether a line is the next heading."""
    title, colon, rest = text.partition(":")
    said = " ".join(_plain(title).split()).strip(" .")
    return said in _OTHER_TITLES or (bool(colon) and not rest.strip() and len(said.split()) <= 6)


def _strength(found: Iterable[Fact], in_list: bool) -> bool:
    """Whether a line prints the strength of something taken. Out of a list, grams and millilitres are left out: food and fluids."""
    return any(f.needed and ((f.kind == "pair" and f.unit) or (f.kind == "amount" and f.unit in (("mg", "mcg", "iu", "g", "meq", "ml") if in_list else ("mg", "mcg", "iu"))))
               for f in found)


# A direction, whatever stands before its verb: "Sig: take 1 tablet", "You may use".
_LEAD_IN = re.compile(r"(?:\W*\b(?:sig|directions?|instructions?|please|you|may|can|should)\b[\s:.,-]*)+")
_TAKE = re.compile(r"(?:take|use|apply|inhale|inject|give|swallow|chew|dissolve|place|put|insert|instill|by mouth|orally)\b")
_FOR_ALL = re.compile(r"[a-z]+ (?:all|your|these|both|the following|medicines|medications)\b")  # "Take your medicines as listed below"
_HOW = re.compile(r"(?:\d|one|two|three|four|half|once|twice|every|each|daily|nightly|weekly|as|at|in|with|before|after|when|if)\b|1/2")
_ASIDE = re.compile(r"\b(?:with|before|after|avoid|instead|if|for|until|because)\b|\(| - ")
_BETWEEN = re.compile(r"[,;+&]|\s/\s|\s-\s|\.\s|\b(?:and|und|plus|with|mit)\b| {2,}")  # two medicines on one line


def _group(f: Fact) -> str:
    """What a fact is compared as, where a line lists several medicines."""
    if f.kind in ("often", "when", "clock", "schedule", "weekday") or (f.kind == "amount" and f.unit == "hour"):  # every 8 hours
        return "often"
    if f.kind == "pair" or (f.kind == "amount" and f.unit in ("mg", "mcg", "iu", "g", "meq")):
        return "strength"
    return "count" if f.kind == "amount" and f.unit in ("form", "count") else ""


@dataclass
class _Part:
    """Lines that name a medicine, or that say how to take one without naming it."""

    kind: str  # "name", "direction", "time" or "title"
    lines: list[Line]
    first: int  # its place among the page's lines, and the last one's
    top: float  # how far down it stands, in usual steps
    often: bool = False  # a name that says how often itself
    much: bool = False  # or how many
    loose: bool = False  # a direction in words that aren't known

    def __post_init__(self):
        self.until, self.bottom = self.first, self.top

    def add(self, line: Line, n: int) -> None:
        self.lines.append(line)
        self.bottom += line.step
        self.until = n

    @property
    def text(self) -> str:
        return " ".join(x.text.strip() for x in self.lines)

    @property
    def bare(self) -> bool:
        return not self.often and not self.much

    @property
    def says_how_often(self) -> bool:
        return any(_group(f) == "often" for f in facts(self.text))


def _run_up_to(parts: list[_Part], last: _Part) -> list[_Part]:
    """The names that follow one another up to `last`."""
    n = parts.index(last)
    start = max((k for k in range(n) if parts[k].kind != "name"), default=-1) + 1
    return parts[start:n + 1]


class Page:
    """The printed lines of one page, or of one text, as segments. `read` is what was read from it. `report`: it is a
    laboratory's, or a text a person or an AI wrote."""

    def __init__(self, lines: list[Line], read: Read, loose: bool = False, report: bool = False):
        self.loose = loose
        self.names = [n for _i, r in read.meds if (n := _name_words(r.get("name_raw")))]
        self.reads = [(n, _row_facts(r)) for _i, r in read.meds if (n := _name_words(r.get("name_raw")))]
        self.results = read.results if report else []
        self.all_words = {w for line in lines for w in _tokens(line.text)}
        self.squeezed = re.sub(r"[\W_]+", "", "".join(_plain(line.text) for line in lines))
        self.segments: list[Segment] = []
        self.unsure = False  # nobody can tell which medicine a direction belongs to, so nothing on it is compared
        self._build(lines)
        self.places = {id(s): n for n, s in enumerate(self.segments)}
        self._own: dict[int, tuple[list[tuple[set[str], list[Fact]]], list[Fact]]] = {}
        self.unsure = self.unsure or any(_IN_TURN.search(s.plain) and len(self.own(s)[0]) > 1 for s in self.segments)

    def _named(self, text: str) -> bool:
        words = _tokens(text)
        return any(_has(words, w, self.loose) for name in self.names for w in name) or bool(_usual(words))

    def _names_one(self, text: str) -> bool:
        return self._named(text) or _strength(facts(text), True)

    def _another_title(self, text: str) -> bool:
        """Whether a line under "Allergies: none known" is the next of the kind: "Plan: see again in May"."""
        title, colon, rest = text.partition(":")
        return bool(colon) and len(title.split()) <= 4 and not self._named(title) and not _REACTIONS.search(_plain(rest))

    def _build(self, lines: list[Line]) -> None:
        kind = over = heading = ""
        steps: list[float] = []  # between the lines under the heading
        inline = False  # the heading has its first entry on its own line
        entry: list[Line] = []
        lead = ""  # the heading, when the first entry is on its line

        def close() -> None:
            nonlocal entry, lead
            if entry:
                self._split(entry, kind, over, heading, lead)
            entry, lead = [], ""

        lines = self._answered(lines)
        self._layout(lines)
        taken = {id(x) for whole in self.joined.values() for x in whole[1:]}
        for n, line in enumerate(lines):
            text = line.text.strip()
            if id(line) in taken:
                continue
            if not re.search(r"\w", text):
                close()
                continue
            if id(line) in self.used:
                close()
                continue
            if self._heads_results(lines, n):  # what follows are results, whatever the heading above
                close()
                kind, over, heading, steps, inline = "", "", "", [], False
                continue
            found = _heading(text, kind)
            if (found[0] == MEDICINE if found else kind == MEDICINE and not steps) and _NONE_GIVEN.fullmatch(_plain(found[2] if found else text)):  # "Medications: none" is the whole list
                close()
                kind, over, heading, steps, inline = "", "", "", [], False
                continue
            if not found and id(line) not in self.joined and self._directs(text) == "time" and not (entry and self._names_one(entry[-1].text)):  # over nothing that names a medicine
                close()
                continue
            if found:
                close()
                kind, over, heading, steps, inline = found[0], found[1], text, [], bool(found[2].strip())
                if id(line) in self.joined:  # "Medicine: metformin 500 mg", and its direction
                    heading, inline = text.partition(":")[0], False
                    self._split(self.joined[id(line)], kind, over, heading, "", one=True)
                elif found[2].strip():
                    first = Line(found[2].strip(), line.n, times=line.times, plan=line.plan, full=line.full)
                    entry, heading = [first], text[: len(text) - len(found[2])].strip()
                    lead = heading
                continue
            apart = line.step > 1.45
            # "Allergy: penicillin, causes hives." is the whole list, unless the next line reads like it.
            whole = (kind == ALLERGY and inline and entry and entry[-1].text.rstrip().endswith(".") and not text.endswith(".")
                     and not _REACTIONS.search(_plain(text)) and not _usual(_tokens(text)))
            none_known = kind == ALLERGY and inline and apart and allergy_words.says_none(" ".join(x.text for x in entry) or (self.segments[-1].text if self.segments else ""))
            if kind and (whole or none_known or (steps and apart and line.step > 1.25 * min(steps)) or (_ends_section(text) and not self._names_one(text)) or (inline and self._another_title(text))):
                close()
                kind = over = heading = ""
            steps.append(line.step)
            if whole := self.joined.get(id(line)):  # a direction and its medicine
                close()
                if kind == ALLERGY:
                    kind = over = heading = ""
                self._split(whole, kind, over, heading, "", one=True)
                continue
            if entry and len(entry) < 12 and not (apart and len(steps) != 1) and not (line.times and any(x.times for x in entry)) and self._goes_on(entry, text, kind):
                entry.append(line)
                continue
            close()
            entry = [line]
        close()

    def _layout(self, lines: list[Line]) -> None:
        """Which medicine each direction or time printed on a line of its own belongs to, in the layouts that leave no doubt:

        - names and directions by turns, where the last direction has no name under it: each goes with the name over it;
        - the same by turns where the first direction has no name over it: each goes with the name under it (a pharmacy's list);
        - a time over a group of names, "Every morning:", where none of the names says how often itself.

        Where both could be, the gaps between the lines may tell. If they don't, or if what was read fits better with each
        direction moved to the next name, nobody can tell (`unsure`)."""
        self.joined: dict[int, list[Line]] = {}  # by a pair's first line, the lines of both
        self.used: set[int] = set()  # times that stand over a group
        self.starts, self.ends = "", ""  # what the page begins with and what it ends on, when that may belong to another page
        block: list[_Part] = []
        first = True
        at = 0.0
        labels = [" ".join(_tokens(line.text.partition(":")[0])) for line in lines if ":" in line.text]

        def close() -> None:
            nonlocal first
            parts = self._first_that_counts(block)
            if parts:
                self.starts = ("direction" if parts[0].kind in ("direction", "time") else "name" if parts[0].kind == "name" and parts[0].bare else "") if first else self.starts
                self.ends, first = "", False
                if parts[0].kind == "title":
                    self._under(parts[0], parts[1:]) if any(p.kind == "name" for p in parts) else None
                elif not (parts[0].kind == "time" and self._groups(parts)):
                    self._by_turns(parts)
            block.clear()

        before = ""
        for n, line in enumerate(lines):
            at += line.step
            text = line.text.strip()
            if not re.search(r"\w", text):
                continue
            plain, last, before = _plain(text), before, _plain(text)
            runs_on = _RUNS_ON.search(last) is not None or (text[:1].islower() and bool(set(_tokens(last)) & _A_SENTENCE) and not last.endswith((".", ":", "!", "?")))
            if not _LEAD_IN.sub("", plain, count=1).strip(" :"):  # "Directions:" alone
                continue
            what = "" if line.times or runs_on else self._directs(text)
            label, colon, rest = text.partition(":")
            head = None if what or line.times else _heading(text, "")
            if what == "title":
                close()
            elif what:
                pass
            elif colon and not self._named(label) and (labels.count(" ".join(_tokens(label))) > 1 or (block and block[-1].kind == "name" and self._directs(rest.strip()) in ("direction", "time"))):
                # "Medicine: ...", "How to take: ...", for each of them
                if not re.search(r"\w", rest):
                    continue
                text, plain = rest.strip(), _plain(rest).strip()
                what = self._directs(text)
            elif head and head[2].strip() and self._names_one(head[2]):
                close()
                text, plain = head[2].strip(), _plain(head[2]).strip()
            elif line.times or head or self._heads_results(lines, n) or _ends_section(text):
                close()
                continue
            kinds = {_group(f) for f in facts(text)}
            near = block[-1] if block and block[-1].until == n - 1 else None
            if loose := what == "other":  # "Rub on the knee twice daily"
                if near and near.kind != "name":
                    continue
                what = "direction"
            if what:
                next_group = near and what == "time" and block[0].kind == "time" and near.kind == "direction" and not near.says_how_often  # "Morning", its medicine, "Take 2 tablets", "Evening"
                if near and near.kind in ("direction", "time") and what != "title" and not next_group:  # one direction over two lines
                    near.add(line, n)
                    near.kind = what if near.kind == what else "direction"
                    continue
                if what == "time" and block and block[0].kind != "time" and block[-1].kind == "name" and block[-1].often:
                    close()
                block.append(_Part(what, [line], n, at, loose=loose))
            elif near and not self._named(text) and (_strength(facts(text), True) and text[:1].isdigit() if near.kind == "name" else _ON_FROM.match(plain) and not _PACK.search(plain)):
                near.add(line, n)
            elif set(_tokens(text)) & _A_SENTENCE or _SAID.search(plain):  # a letter's sentence, or "Metoprolol 25 mg - CHANGED"
                close()
                if self._names_one(text):
                    block.append(_Part("name", [line], n, at, True, True))
            elif self._names_one(text):
                block.append(_Part("name", [line], n, at, "often" in kinds, any(_group(f) == "count" and f.needed for f in facts(text))))
        close()

    def _directs(self, text: str) -> str:
        """What a line of a list says without a medicine's name: a "title" over a group ("Once daily:"), a "time" that may be one
        or a direction ("At bedtime"), a "direction", an "other" line that says how often, or nothing."""
        plain = re.sub(r"^(?:[^\w\s(]\s*|\(?\d\d?[.)]\s+)+", "", _plain(text))
        plain = _LEAD_IN.sub("", plain, count=1) if _LEAD_IN.match(plain) else plain
        found = facts(plain)
        words = {w for w in _tokens(plain) if not w.isdigit()}
        timed = any(_group(f) == "often" and f.kind != "weekday" for f in found) and all(_group(f) == "often" and (f.kind != "clock" or f.unit == "set" or not words) for f in found)
        if timed and words <= _DIRECTING | _OF_MEDICINES and len(words) <= 8:
            return "title" if text.rstrip().endswith(":") or words & (_OF_MEDICINES | {"these", "following", "all"}) else "time"
        core = _ASIDE.split(plain)[0]
        if self._named(core) or _FOR_ALL.match(plain):
            return ""
        if _TAKE.match(plain):
            return "direction"
        often, count = any(_group(f) == "often" and f.kind != "weekday" for f in found), any(_group(f) == "count" and (f.needed or f.value == 1) for f in found)
        if (often or count) and _HOW.match(plain) and ((often and count) or {w for w in _tokens(core) if not w.isdigit()} <= _DIRECTING):
            return "direction" if not words & _A_SENTENCE - {"if", "your", "may"} else ""
        return "other" if often and len(words) <= 8 and not words & _A_SENTENCE and not self._names_one(text) and not _SAID.search(plain) and not _ABOUT_PAPER.match(plain) and ":" not in text else ""

    def _first_that_counts(self, block: list[_Part]) -> list[_Part]:
        """A block without what it begins with, when that is advice for everything ("Take pain relief every 6 hours") or stands
        over a name that says how often itself."""
        parts = list(block)
        while parts and parts[0].kind in ("direction", "time"):
            following = parts[1] if len(parts) > 1 else None
            right_above = following is not None and following.first == parts[0].until + 1
            if following and following.kind == "name" and not following.bare and parts[0].kind == "direction":
                del parts[0]
            elif right_above or (parts[0].kind == "direction" and any(_group(f) in ("count", "strength") for f in facts(parts[0].text))):
                break
            else:
                del parts[0]
        return parts

    def _groups(self, parts: list[_Part]) -> bool:
        """Whether every time in a block stands over a group of names: "Morning", two medicines, "Evening", one."""
        groups: list[tuple[_Part, list[_Part]]] = []
        for p in parts:
            if p.kind == "time":
                groups.append((p, []))
            else:
                groups[-1][1].append(p)
        for _time, under in groups:
            if not under or under[0].kind != "name" or any(p.kind == "direction" and p.says_how_often for p in under):
                return False
            if any(p.kind == "direction" for p in under) and under[-1].kind == "name":
                return False
        for time, under in groups:
            self._under(time, under)
        self.ends = ""
        return True

    def _under(self, over: _Part, parts: list[_Part]) -> None:
        """Gives a group's names the time that stands over them. After a wider gap the group may have ended."""
        self.used |= {id(x) for x in over.lines}
        if any(p.kind != "name" for p in parts):
            self._by_turns(self._first_that_counts(parts))
        time = (over.text.rstrip(": "), tuple(facts(over.text)))
        steps: list[float] = []
        for p, following in zip(parts, [*parts[1:], None], strict=False):
            if p.kind != "name":
                continue
            step = p.lines[0].step
            if steps and step > 1.45 and step > 1.25 * max(1.0, min(steps)):
                if any(x.kind == "name" and not x.often for x in parts[parts.index(p):]):
                    self.unsure = True
                return
            steps.append(step)
            if not p.often and not (following and following.kind == "direction" and following.says_how_often) and id(p.lines[0]) not in self.used:
                p.lines[0].times = (time,)

    def _by_turns(self, parts: list[_Part]) -> None:
        if not parts:
            return
        self.ends = "direction" if parts[0].kind != "name" and parts[-1].kind != "name" else "name" if parts[-1].kind == "name" and parts[-1].bare else ""
        said = [p for p in parts if p.kind != "name"]
        if not said or len(said) == len(parts):
            return
        below = [(p, before) for before, p in zip([None, *parts], parts, strict=False) if p.kind != "name"]  # each direction with the name over it
        above = [(p, after) for p, after in zip(parts, [*parts[1:], None], strict=False) if p.kind != "name"]
        beside = [name is not None and name.kind == "name" for _p, name in below]
        fits_below = all(beside)
        fits_above = all(name is not None and name.kind == "name" and name.bare for _p, name in above)
        if fits_below and fits_above:
            fits_below, fits_above = self._by_the_gaps(parts)
        elif fits_above:  # "Take one daily", then two names
            fits_above = all(p.kind != after.kind for p, after in zip(parts, parts[1:], strict=False))
        elif not fits_below and all(beside[1:]) and self._by_the_gaps(parts)[0]:  # a line for all of them over names and directions
            parts, below, fits_below = parts[1:], below[1:], True
        runs = [(p, x) for p, name in below if name for x in _run_up_to(parts, name)]  # "Take both once daily", under two names
        pairs = below if fits_below else above
        if fits_above and not fits_below and parts[-1].kind == "name":
            self.ends = ""
        if fits_below == fits_above or self._fits_better_moved(parts, pairs, below if pairs is above else above) or (pairs is below and len(runs) > len(below) and self._fits_better_moved(parts, below, runs)):
            self.unsure = True
            return
        if pairs is above:
            self.joined.update({id(p.lines[0]): [*p.lines, *name.lines] for p, name in pairs})
            return
        for p, name in pairs:
            if p.loose and len(pairs) < max(2, len(parts) - len(said)):  # "Exercise daily", under the last of them
                continue
            if p.first != name.until + 1 or ":" in p.lines[0].text or not _ON_FROM.match(_plain(p.lines[0].text)):  # the others go on from the name by themselves
                self.joined[id(name.lines[0])] = [*self.joined.get(id(name.lines[0]), name.lines), *p.lines]

    def _by_the_gaps(self, parts: list[_Part]) -> tuple[bool, bool]:
        """(each direction stands nearer to the name over it, nearer to the one under it)"""
        over = [b.top - a.bottom for a, b in zip(parts, parts[1:], strict=False) if a.kind == "name" and b.kind != "name"]
        under = [b.top - a.bottom for a, b in zip(parts, parts[1:], strict=False) if a.kind != "name" and b.kind == "name"]
        if not over or not under:
            return False, False
        return min(under) > 1.3 * max(over), min(over) > 1.3 * max(under)

    def _fits_better_moved(self, parts: list[_Part], pairs, others) -> bool:
        """Whether what was read fits better when each direction goes with the next name on its other side."""
        names = [p for p in parts if p.kind == "name"]
        if len(names) < 2:
            return False
        less, left, held = 0, 0, False
        for name in names:
            words = _tokens(name.text)
            read = next((fs for what, fs in self.reads if _is_on(words, what, self.loose)), None)
            if read is None:
                continue
            here, there = ([f for p, x in some if x is name for f in facts(p.text)] for some in (pairs, others))
            asked = lambda fs: [f for f in fs if _group(f) in ("often", "count")]  # noqa: E731
            off = [sum(not _holds([*facts(name.text), *fs], f) for f in asked(read)) + sum(f.needed and not _holds(read, f) for f in asked(fs)) for fs in (here, there)]
            less, left = less + off[0] - off[1], left + off[1]
            held = held or (bool(asked(read)) and bool(there) and not off[1] and off[0] > 0)
        return less > 0 and held and (len(names) > 2 or not left)  # of two, both may be read the wrong way round

    def _heads_results(self, lines: list[Line], n: int) -> bool:
        """Whether a line is the headings of a table of results: by its words or, on a laboratory's report, by a result that was
        read on the next line."""
        text = lines[n].text.strip()
        if _heads_results(text):
            return True
        following = lines[n + 1] if n + 1 < len(lines) else None
        if set(_tokens(re.split(r" {2,}", text)[0])) & {"allergies", "allergy", "medications", "medicines", "meds"}:  # "Allergies  Penicillin" is what a person has
            return False
        return bool(self.results) and "  " in text and ":" not in text and following is not None and _is_result(Segment(following.text, []), self.results, self.loose)

    def _answered(self, lines: list[Line]) -> list[Line]:
        """A question and the answer on the next line as one, where the line before isn't a question too."""
        out: list[Line] = []
        self.some_yes = False  # an answer that stands with no question
        for n, line in enumerate(lines):
            if _ONLY_AN_ANSWER.fullmatch(_plain(line.text)):
                if out and _asks_only(out[-1].text) and lines[n - 1].text is out[-1].text and not (len(out) > 1 and _asks_only(out[-2].text)):
                    out[-1] = Line(f"{out[-1].text} {line.text.strip()}", out[-1].n, out[-1].step)
                    continue
                self.some_yes = self.some_yes or _YES.search(_plain(line.text)) is not None
            out.append(line)
        return out

    def _goes_on(self, entry: list[Line], text: str, kind: str) -> bool:
        """Whether a printed line carries on the one above it."""
        above = " ".join(x.text for x in entry).strip()
        if re.search(r"\?\s*(?:yes|no|none|ja|nein)$", _plain(above)):  # a form's question, answered
            return False
        if _RUNS_ON.search(_plain(above)):
            return True
        if re.search(r"^[•*▪◦·]|^-\s|^\d\d?[.)]\s", text) or above.endswith((".", ";")) and not _ON_FROM.match(_plain(text)):
            return False
        if (not kind and len(above.split()) >= 6 and not above.endswith((".", ":", "!", "?"))
                and (not text[:1].isupper() or (set(_tokens(above)) & _A_SENTENCE and not self._named(text)))):  # a letter's sentence
            return True
        words = _tokens(text)
        names_one = self._names_one(text)
        on_above = _tokens(above)
        for name in self.names:  # "Metoprolol 50 mg" over "succinate", each in its cell
            rest = [w for w in words if w not in _BESIDE_NAME and re.search(r"[a-z]", w)]
            if rest and set(rest) <= set(name) | _SALTS and any(w in on_above for w in name) and not set(rest) <= set(on_above) and not _strength(facts(text), True):
                return True
        if kind == ALLERGY:  # a list of names, which an engine may begin with a small letter ("lodinated contrast")
            rest = [w for w in words if w not in _NO_NAME and not w.isdigit()]
            return bool(rest) and (all(_REACTIONS.fullmatch(w) for w in rest) or _ON_FROM.match(_plain(text)) is not None)
        if text[:1].islower():
            return not names_one or not (kind or self._names_one(above))
        return not self._named(text) and (_ON_FROM.match(_plain(text)) is not None or text[:1].isdigit())  # "Take 1 tablet (5 mg in all)"

    def _split(self, entry: list[Line], kind: str, over: str, heading: str, shown: str, *, one: bool = False) -> None:
        text, places = "", []
        for line in entry:
            start = len(text) + bool(text)
            text = f"{text} {line.text.strip()}".strip()
            places.append((start, len(text), line.n))
        cuts = [0, *(m.end() for m in re.finditer(r"(?:(?<=[^\W\d_]{3})|(?<=[\d)%])|(?<=\bmg)|(?<=\bml))[.;!?]\s+(?=[A-ZÄÖÜ(])", text) if not one), len(text)]
        after, answers = _after_answers(text) if not one and (kind == ALLERGY or "?" in text or re.search(r"allerg|intoler|hypersens|reaction", _plain(text))) else ([], False)
        cuts = sorted({*cuts, *after})
        pieces = [(a, b) for a, b in zip(cuts, cuts[1:], strict=False) if text[a:b].strip()]
        joined: list[tuple[int, int]] = []
        for a, b in pieces:
            asked = joined and text[joined[-1][0]:joined[-1][1]].rstrip().endswith("?") and re.match(r"(?:yes|no|none|not|ja|nein)\b", _plain(text[a:b]))
            if asked:  # "Are you allergic to latex? No"
                joined[-1] = (joined[-1][0], b)
            elif joined and a not in after and _ON_FROM.match(_plain(text[a:b])) and not self._named(text[a:b]) and self._names_one(text[joined[-1][0]:joined[-1][1]]):
                joined[-1] = (joined[-1][0], b)
            else:
                joined.append((a, b))
        asked_before = False  # "Allergies? Yes", and what they are after it
        for a, b in joined:
            piece = text[a:b].strip(" ,;" if after else None)
            if asked_before and kind != ALLERGY and not _ASKING.match(piece):
                here = [n for s, e, n in places if s < b and e > a]
                self.segments.append(Segment(piece, here, ALLERGY, "", heading, piece, answers))
                asked_before = False
                continue
            asked_before = _ASKS_FOR_THEM.fullmatch(piece) is not None
            quoted = f"{shown} {piece}" if shown and a == 0 else piece
            here = [n for s, e, n in places if s < b and e > a]
            table = [x for x in entry if x.n in here and x.times]
            asked = re.match(r"([^?:]*[?:])\W*(?:yes|ja)\W+(?=\w)", piece, re.I) if kind != ALLERGY else None  # "Any allergies? Yes: latex"
            if asked and re.search(r"\ballerg(?:y|ies)\b", _plain(asked[1])) and not _allergies_named(_plain(asked[1])):
                self.segments.append(Segment(piece[asked.end():], here, ALLERGY, "", heading, quoted, answers))
                continue
            self.segments.append(Segment(piece, here, kind, over, heading, quoted, answers, tuple(dict.fromkeys(t for x in table for t in x.times)),
                                         *((table[0].plan, table[0].full) if len(table) == 1 else ())))
            if one and len(joined) == 1:  # words on two lines don't stand beside each other: "... FOR CRAMPS", "MAGNESIUM 400 MG"
                self.segments[-1].words = [w for x in entry for w in ("", *_tokens(x.text))][1:]

    def on(self, name: list[str]) -> list[Segment]:
        """The segments holding the most words of a name."""
        counted = [(sum(_has(s.words, w, self.loose) for w in name), s) for s in self.segments]
        most = max((n for n, _s in counted), default=0)
        return [s for n, s in counted if n == most] if most else []

    def prints(self, word: str) -> bool:
        return word in self.all_words or word in self.squeezed or (self.loose and _has(self.all_words, word, True))

    def beside(self, s: Segment) -> list[Fact]:
        """What stands in a segment, in its heading and in the next one when that names nothing itself."""
        at = self.places[id(s)]
        after = self.segments[at + 1] if at + 1 < len(self.segments) else None
        near = after.facts if after and after.kind == s.kind and after.heading == s.heading and after.lines[0] - s.lines[-1] <= 1 and not self._names_one(after.text) else []
        return [*s.facts, *facts(s.heading), *near, *s.by_column()]

    def own(self, s: Segment) -> tuple[list[tuple[set[str], list[Fact]]], list[Fact]]:
        """For a line that lists several medicines, the words of each with what stands in its own stretch, and what is said of
        them all. Nothing for a line about one."""
        if id(s) not in self._own:
            self._own[id(s)] = self._stretches(s)
        return self._own[id(s)]

    def _stretches(self, s: Segment) -> tuple[list[tuple[set[str], list[Fact]]], list[Fact]]:
        groups: list[set[str]] = []  # the words of each medicine; two readings of one share a word that only it has
        for name in self.names:
            words = {w for w in name if w not in _SHARED} or set(name)
            same = [g for g in groups if g & words]
            groups = [g for g in groups if g not in same] + [words.union(*same)]
        spots: list[tuple[int, int, int]] = []
        for m in re.finditer(r"[^\W_]+", s.plain):
            w = m.group(0)
            at = next((n for n, g in enumerate(groups) if any(_alike(w, x, self.loose) for x in g)), None)
            if at is None and _usual([w]) and not any(_has(name, w, self.loose) for name in self.names):  # one nobody read, unless it is another name of one that was
                at = next((n for n, g in enumerate(groups) if _same_one(s.plain, w, g)), len(groups))
                if at == len(groups):
                    groups.append({w})
            if at is not None:
                spots.append((m.start(), m.end(), at))
        if len({at for _a, _b, at in spots}) < 2:
            return [], []
        kinds = lambda text: {_group(f) for f in facts(text)}  # noqa: E731
        lead = s.plain[:spots[0][0]]
        leads = kinds(lead)
        starts, own_often = [spots[0][0]], False
        for (_a, end, one), (start, _b, other) in zip(spots, spots[1:], strict=False):
            if one == other:
                starts.append(-1)
                continue
            gap = s.plain[end:start]
            cut = max((m.end() for m in _BETWEEN.finditer(gap)), default=0)
            before = kinds(gap[cut:])  # "5 mg of ramipril and 40 mg of atorvastatin"
            often = "often" in before and "often" in leads
            amount = before & {"strength", "count"} and (leads & {"strength", "count"} or gap.rstrip().endswith(" of") or "strength" in kinds(gap[:cut]))
            own_often = own_often or often
            starts.append(end + cut if often or amount else start)
        texts: list[list[str]] = [[] for _g in groups]
        at = 0
        while at < len(spots):
            after = next((n for n in range(at + 1, len(spots)) if starts[n] >= 0), len(spots))
            texts[spots[at][2]].append(s.plain[starts[at]:starts[after] if after < len(spots) else len(s.plain)])
            at = after
        found = [[f for t in ts for f in facts(t)] for ts in texts]
        said = facts(lead)
        found[spots[0][2]] += [f for f in said if own_often or _group(f) != "often"]
        shared = [*([] if own_often else said), *facts(s.heading), *s.by_column()]
        if re.search(r"\bboth\b|\b(?:all|each) (?:at|in|of|with|taken|to be|once|twice|daily|three)\b|\b(?:beide|jeweils)\b", s.plain):
            shared += [f for f in s.facts if _group(f) == "often"]
        return [(g, fs) for g, fs, ts in zip(groups, found, texts, strict=False) if ts], shared

    def said_of(self, s: Segment, name: list[str]) -> set[str]:
        """What a segment, or the heading over it, says happens with the medicine: the words that go with this one."""
        text = s.plain
        said = _said(s.text)
        if not said:
            return {s.over} - {""}
        spots = [(m.start(), w) for m in re.finditer(r"[^\W_]+", text) for w in (m.group(0),)]
        mine = [at for at, w in spots if _has([w], w, False) and any(_alike(w, x, self.loose) for x in name)]
        others = [at for at, w in spots if at not in mine and (w in _usual([w]) or any(_alike(w, x, self.loose) for n in self.names if n != name for x in n))]
        if not mine:
            return {s.over} - {""}
        at = mine[0]
        words = [(place, _swapped(text, place, at) if word == "swap" else word) for place, word in said]
        if not others:
            return {word for _place, word in _taken_back(words, text, name)}
        before = [word for place, word in words if place < at]
        following = min((o for o in others if o > at), default=len(text))
        after = [word for place, word in words if at < place < following]
        found = before[-1:] or after[:1] if words[0][0] < min(at, *others) else after[:1] or before[-1:]
        return set(found) or {s.over} - {""}


@dataclass
class Read:
    """What was read from one page: rows as the reader gave them, medicines with their place among all of the document's."""

    meds: list[tuple[int, dict]] = field(default_factory=list)
    allergies: list[tuple[str, str]] = field(default_factory=list)  # each one's substance, and its reaction and severity
    said: list[str] = field(default_factory=list)  # rows of the other tables, but for notes and follow-ups
    follow_ups: list[str] = field(default_factory=list)
    results: list[tuple[list[str], str, str]] = field(default_factory=list)  # a laboratory's or a test's: the words of its name, its value and its unit


@dataclass
class Found:
    checks: list[Check] = field(default_factory=list)
    lines: list[dict] = field(default_factory=list)
    unchecked: list[int] = field(default_factory=list)  # pages with no text to compare with
    beside: list[dict] = field(default_factory=list)  # for each NO_NEAR check its word and its line: {table, index, word, line}


def _row_facts(row: dict) -> list[Fact]:
    alone = [Fact("when", "night")] if str(row.get("sig_raw") or "").strip() == "ON" else []  # after a strength it is seen to (`_AT_NIGHT`)
    return alone + [f for k in ("name_raw", "dose_raw", "sig_raw") for f in facts(row.get(k))]


def check_rows(page: Page, meds: list[tuple[int, dict]]) -> list[tuple[int, str, list[Segment]]]:
    """(row, mark, the segments it was held against) for each medicine whose name, number or status isn't printed as it was
    read."""
    out = []
    for i, row in meds:
        name = _name_words(row.get("name_raw"))
        if not name:
            continue
        if not all(page.prints(w) for w in name):
            out.append((i, NAME, []))
        places = page.on(name)
        if not places:
            continue
        read = _row_facts(row)
        missing = [(sum(not _holds(have, f) for f in read) + _said_of_another(page, s, name, read), s) for s in places for have in (page.beside(s),)]
        least = min(n for n, _s in missing)
        nearest = [s for n, s in missing if n == least]
        forms = _forms(_tokens(" ".join(str(row.get(k) or "") for k in ("name_raw", "dose_raw"))), name, anywhere=True)
        whole = [s for s in places if all(_has([_SAME_FORM.get(w, w) for w in s.words], f, page.loose) for f in forms)]
        # "Bupropion SR 150 mg" over "Bupropion XL 300 mg", read as XL 150 mg: the name is printed, and the number isn't beside it
        elsewhere = [] if any(s is w for s in nearest for w in whole) else whole
        if least or elsewhere:
            out.append((i, NUMBER, elsewhere or nearest))
        if all(page.prints(w) for w in name) and not whole:  # tartrate, read as succinate
            out.append((i, NAME, nearest))
        if row.get("context") != "allergy" and not any(_status_fits(row, page.said_of(s, name), s) for s in [*nearest, *elsewhere]):
            out.append((i, STATUS, elsewhere or nearest))
    return out


def _said_of_another(page: Page, s: Segment, name: list[str], read: list[Fact]) -> int:
    """1 when a line lists several medicines, and a strength, a count or a "how often" that was read for this one isn't in its
    own stretch, where another of the kind is: "Methotrexate 15 mg weekly, folic acid 5 mg daily"."""
    stretches, shared = page.own(s)
    mine = next((own for words, own in stretches if words & set(name)), [])
    kinds = {_group(f) for f in mine} - {""}
    return int(any(_group(f) in kinds and not _holds([*mine, *shared], f) for f in read))


def _left_of_each(page: Page, s: Segment, mine: list[tuple[int, dict, list[Fact]]]) -> list[str]:
    """Where a line lists several medicines, what stands in the stretch of one that was read and was read only for another."""
    stretches, _shared = page.own(s)
    of = [(own, [f for _i, r, fs in mine if words & set(_name_words(r.get("name_raw"))) for f in fs], any(words & set(_name_words(r.get("name_raw"))) for _i, r, _f in mine))
          for words, own in stretches]
    out = []
    for own, have, was_read in of:
        often = any(_group(f) == "often" for f in have)
        for f in own if was_read else ():
            if f.kind == "often" and f.value == (1, "day") and not often:
                out.append(f.text)
            elif f.needed and _group(f) and not _holds(have, f):
                others = [o for o, theirs, _r in of if o is not own and _holds(theirs, f)]
                if others and all(_group(f) in map(_group, o) for o in others):
                    out.append(f.text)
    return out


def _status_fits(row: dict, printed: set[str], s: Segment) -> bool:
    claims = _claims(row)
    if CHANGE in printed:
        claims -= {CHANGE, MORE, LESS}
    if printed & {MORE, LESS}:
        claims -= {CHANGE}
    if START in claims and not printed and re.search(r"\bprescribed\b|\bverordnet\b", s.plain):
        return True
    return claims <= printed and (STOP in claims or STOP not in printed or bool(printed - {STOP}))


def lines_not_read(page: Page, read: Read, marked: list[tuple[int, str, list[Segment]]], *, headings_only: bool = False) -> list[tuple[Segment, str, str]]:
    """(segment, what it is about, what of it wasn't read) for each printed line that no row covers in full. `marked` is
    what `check_rows` found: a line isn't quoted for a number or a status whose row is marked for it, as that row shows the
    line. `headings_only`: a laboratory's report, or a text a person or an AI wrote, where a medicine in passing is no list of
    the person's."""
    out = []
    loose = page.loose
    shown = {kind: {id(s) for _i, k, places in marked if k == kind and len(places) == 1 for s in places} for kind in KINDS}
    of_results = {id(s) for part in _sections(page.segments) if headings_only and any(_is_result(s, read.results, loose) for s in part) for s in part if s.shown == s.text and not _DOSED.search(s.plain)}
    rows_ = [(i, r, _name_words(r.get("name_raw")), _row_facts(r)) for i, r in read.meds]
    listed = [(_tokens(what), _tokens(rest)) for what, rest in read.allergies]
    allergies = {w for what, _rest in listed for w in what}
    said = [set(_tokens(t)) for t in read.said]
    for s in page.segments:
        if id(s) in of_results or _is_result(s, read.results, loose):
            continue
        # What looks like a plain denial of one thing isn't quoted. Whatever else holds a "no" is taken like any other line.
        items = _items(s.text)
        kept = [i for n, i in enumerate(items) if not _plain_no(i, headings_only, n > 0)] if s.kind != MEDICINE or _SPEAKS_OF_ONE.search(s.plain) else items
        if items and not kept:
            continue
        rest = s if len(kept) == len(items) else Segment("; ".join(kept), s.lines, s.kind, s.over, s.heading, s.shown, s.answers)
        if s.kind == ALLERGY:
            if missing := "" if _asks_only(rest.plain) and not page.some_yes else _allergy_left(rest, listed, loose):
                out.append((s, ALLERGY, "" if missing is True else missing))
            continue
        # "Sex: F   Allergies: Penicillin   Smoker: No"
        heads = [] if headings_only else [Segment(m[1], s.lines, ALLERGY, "", s.heading, i) for i in kept if (m := _HEADS_ALLERGIES.match(i))]
        under = [missing for h in heads if (missing := _allergy_left(h, listed, loose))]
        if under:
            out.append((s, ALLERGY, "" if under == [True] else ", ".join(u for u in under if u is not True)))
            continue
        named = [] if headings_only and not s.kind or family.names_relative(s.text) or _ANYONE.search(s.plain) else [
            n for n in (_allergies_named(rest.plain) if page.some_yes or not _asks_only(rest.plain) else []) if not any(_same_substance(_tokens(n), what, loose) for what, _rest in listed)]
        if named and not _ALLERGIC_TO.search(rest.plain):
            out.append((s, ALLERGY, ", ".join(dict.fromkeys(named))))
            if not _strength(s.facts, False):
                continue
        if (at := _ALLERGIC_TO.search(rest.plain)) and not family.names_relative(s.text) and (s.kind or not headings_only):
            ends = [at.end(), *(m.end() for m in _ALLERGIC_TO.finditer(rest.plain, at.end()))]
            starts = [m.start() for m in _ALLERGIC_TO.finditer(rest.plain)]
            each = [] if _ANYONE.search(s.plain) or _asks_only(rest.plain) and not page.some_yes else [
                _allergic_to(rest.plain[a:b], listed, read, loose, _NO_WORD.search(rest.plain[:start]) is not None) for start, a, b in zip(starts, ends, [*starts[1:], None], strict=False)]
            missing = True if each and all(m is True for m in each) else ", ".join(
                [*(_CLAUSE.split(rest.plain[a:])[0].strip(" ,;") if m is True else m for a, m in zip(ends, each, strict=False) if m), *named])
            if missing:
                out.append((s, ALLERGY, "" if missing is True else missing))
            if missing or not _strength(s.facts, False):  # "allergic to latex and takes ramipril 5 mg" is asked for both
                continue
        each_on = [_tokens(p) for p in re.split(r"[,;+]|\s(?:and|und|/)\s", s.plain)]  # "aspirin, magnesium, zinc"
        mine = [(i, r, have) for i, r, name, have in rows_ if _is_on(s.words, name, loose) or (len(name) == 1 and any(_is_on(p, name, loose) for p in each_on))]
        if mine:
            if headings_only and not s.kind:
                continue
            have = [f for _i, _r, fs in mine for f in fs]
            wanted = [f for f in s.facts if f.needed or (f.kind == "often" and f.value == (1, "day") and not any(h.kind in ("often", "when", "clock", "schedule") for h in have))]
            missing = sorted({*(f.text for f in wanted if not _holds(have, f)), *_left_of_each(page, s, mine)}, key=lambda t: (s.plain.find(t), t))
            missing += s.times_left(have, " ".join(str(r.get("sig_raw") or "") for _i, r, _f in mine))
            names = {w for _i, r, _f in mine for w in _name_words(r.get("name_raw"))}
            known = names.union(allergies, *([] if s.kind else said))
            how = known.union(*(_tokens(r.get("sig_raw") or "") for _i, r, _f in mine))
            others = [w for w in [*_usual(s.words), *_unknown_in_list(s, how, loose)] if not _has(known, w, loose)
                      and not re.search(rf"\b(?:each|every|last|next|first|after|before) (?:\w+ )?{w}\b", s.plain)  # "with each levodopa dose"
                      and not (_has(how, w, loose) and re.search(rf"\bwith {w}\b(?!\s*\d)", s.plain))  # "take with aspirin", read as how to take it
                      and not _same_one(s.plain, w, names)]
            stopped = [r for _i, r, _f in mine if STOP in page.said_of(s, _name_words(r.get("name_raw")))]
            unsaid = stopped and not any(STOP in _claims(r) for _i, r, _f in mine) and id(s) not in shown[STATUS]
            dropped = [f for _i, r, _f in mine for f in sorted(_forms(s.words, _name_words(r.get("name_raw"))))
                       if len(mine) == 1 and f not in {_SAME_FORM.get(w, w) for k in ("name_raw", "dose_raw", "sig_raw") for w in _tokens(str(r.get(k) or ""))}]
            if id(s) not in {id(x) for _i, k, places in marked if k == NAME for x in places}:
                others += dropped  # a salt or a kind of release: tartrate, XL
            if others or unsaid or (missing and id(s) not in shown[NUMBER]):
                out.append((s, MEDICINE, ", ".join(dict.fromkeys([*others, *missing, *([NOT_STOPPED] if unsaid else [])]))))
            continue
        if _is_medicine(s, said, allergies, read, headings_only, loose):
            out.append((s, MEDICINE, ""))
    return out


_DOSED = re.compile(rf"(?<![\w.,]){_NUM}\s*(?:mg|mcg|ug|iu|units?|einheiten)\b(?!\s*/)")


def _sections(segments: list[Segment]) -> list[list[Segment]]:
    """The segments under each heading."""
    out: list[list[Segment]] = []
    for s in segments:
        if s.kind and out and (out[-1][-1].kind, out[-1][-1].heading) == (s.kind, s.heading):
            out[-1].append(s)
        elif s.kind:
            out.append([s])
    return out


def _is_result(s: Segment, results: list[tuple[list[str], str, str]], loose: bool) -> bool:
    """Whether a line is a result that was read, its name and its value: "Peanut IgE <0.10" under "Allergens". Not a line that
    also names a medicine or an allergy."""
    if not results or _ALLERGY_TO.search(s.plain) or _ALLERGY_OF.search(s.plain):
        return False
    text = re.sub(r"(?<=[<>=])\s+", "", s.plain)
    for name, value, unit in results:
        name = [w for w in name if w not in ("ige", "specific", "allergen", "serum", "level")] or name  # said by the heading: "Peanut" under "Allergen IgE"
        if (name and value and all(_has(s.words, w, loose) for w in name) and re.search(rf"(?<![\w.,]){re.escape(value)}(?!\w|[.,]\d)", text)
                and set(_usual(s.words)) <= set(name) and (not _strength(s.facts, False) or (unit and re.search(rf"(?<!\w){re.escape(unit)}(?![\w/])", text)))):
            return True
    return False


def _same_one(text: str, word: str, names: set[str]) -> bool:
    """Whether a line gives a medicine that was read and `word` as two names of one: "Coumadin (warfarin)"."""
    return any(re.search(rf"\b{a}\b[^,;()\d]{{0,20}}(?:\(|=|\bknown as:?)\s*{b}\b", text) for w in map(re.escape, names) for a, b in ((w, re.escape(word)), (re.escape(word), w)))


def _unknown_in_list(s: Segment, known: set[str], loose: bool) -> list[str]:
    """The names in "Medications: aspirin, Eliquis 5 mg" that nobody read, whatever they are. Elsewhere under the heading only
    one with a strength: the rest may be how to take it."""
    listed = s.kind == MEDICINE and not s.text.rstrip().endswith(".")
    # Not within brackets: "lisinopril (PRINIVIL,ZESTRIL) 10 MG" is one medicine.
    pieces = re.split(rf"([,;](?!\d)(?![^()]*\))|\s(?:and|und|[/+&])\s| {{2,}}|\s(?:with|plus|mit|-)\s(?=[^\W\d_]{{4,}}(?:\s[^\W\d_]+)?\s+{_NUM}\s*(?:mg|mcg|µg|units|IU)\b))", s.text)
    parts = list(zip(pieces[::2], ["", *(x.strip() or "gap" for x in pieces[1::2])], strict=False))
    bare = s.shown != s.text or all(len(_tokens(p)) == 1 for p in re.split(r"[,;](?!\d)", s.text))
    dosed = {n for n, (p, _sep) in enumerate(parts) if _strength(facts(p), True)}
    beside = {n for n in dosed if any(_has(known, w, loose) for w in _tokens(parts[n][0]) if len(w) > 3)}  # with a medicine that was read
    out = []
    for n, (part, sep) in enumerate(parts):
        words = _tokens(part)
        rest = [w for w in words if re.fullmatch(r"[^\W\d_]{4,}", w) and w not in _BESIDE_NAME and w not in _NO_NAME and w not in _A_SENTENCE]
        if not rest or rest[0] != words[0] or _ON_FROM.match(_plain(part.strip())) or any(_has(known, w, loose) for w in rest):
            continue
        if not listed or sep in ("gap", "/", "+", "&", "with", "plus", "mit", "-"):  # "Lisinopril  Zestril 10 mg" is a name and its brand, and a sentence says more
            named = n in dosed and beside and (listed or re.match(rf"\s*[A-Z][^\W\d_]{{4,}}(?:\s[^\W\d_]+)?\s+{_NUM}\s*(?:mg|mcg|µg|units|IU)\b", part))
        else:
            named = len(words) == 1 and bare or n in dosed
        if named:
            out.append(rest[0])
    return out


def _same_substance(printed: list[str], read: list[str], loose: bool) -> bool:
    """Whether the words printed name what was read: all the words of one are among the other's."""
    read = [w for w in read if len(w) > 2 and w not in _NO_NAME] or read
    names = [w for w in printed if not _REACTIONS.fullmatch(w)]
    read, names = ([re.sub(r"(?<=[^\W\d_]{2}[^\Ws])s$", "", w) for w in said] for said in (read, names))  # "Nuts" and "nut allergy"
    return bool(read and names) and (all(_has(names, w, loose) for w in read) or all(_has(read, w, loose) for w in names))


def _allergies_named(plain: str) -> list[str]:
    """What a sentence calls an allergy, or a reaction to something, without "allergic to": "latex and peanut allergies"."""
    out = []
    for clause in _PARTED.split(plain):
        for m in _ALLERGY_OF.finditer(clause):
            names: list[list[str]] = [[]]
            for w in reversed(re.findall(r"[^\W\d_][\w'-]*|\S", clause[: m.start()])):
                if names[-1] and m.group(0) == "allergies" and w in ("and", "or", ",", "/"):
                    names.append([])
                elif not re.match(r"[^\W\d_]", w) or w in _NO_NAME or w in _A_SENTENCE or w in _NO_SUBSTANCE or _REACTIONS.fullmatch(w) or _NO_WORD.fullmatch(w) or len(names[-1]) == 3:
                    break
                else:
                    names[-1].insert(0, w)
            out += [" ".join(n) for n in reversed(names) if any(len(w) > 2 for w in n)]
        for m in _REACTED_TO.finditer(clause):
            if _MAYBE.search(clause[: m.start()]):
                continue
            name = []
            for w in m.group(1).split():
                if w in _NO_NAME or w in _A_SENTENCE or w in _NO_SUBSTANCE:
                    break
                name.append(w)
            if any(len(w) > 2 for w in name):
                out.append(" ".join(name))
    return out


def _no_near(page: Page, ex: dict, at) -> list[tuple[str, int, str, Segment]]:
    """(table, row, the word, the line) of each allergy that was read where every item that names it holds a word such as "no".
    Whether the word is about the allergy isn't said."""
    held = [("allergies", i, r.get("substance")) for i, r in enumerate(ex.get("allergies") or []) if at(r)]
    held += [("med_mentions", i, r.get("name_raw")) for i, r in enumerate(ex.get("med_mentions") or []) if at(r) and r.get("context") == "allergy"]
    items = [(s, _tokens(item), _ticked(_plain(item))) for s in page.segments for item in _items(s.text)] if held else []
    whole = [(s, s.words, s.plain) for s in page.segments]
    out = []
    for table, i, substance in held:
        what = [w for w in _tokens(substance or "") if len(w) > 2 and w not in _NO_NAME and not w.startswith("allerg")]
        for those in (items, whole):  # its words may stand in two cells
            named = [(s, plain) for s, words, plain in those if what and all(_has(words, w, page.loose) for w in what)]
            if named:
                break
        named = [(s, plain) for s, plain in named if s.kind == ALLERGY or _SPEAKS_OF_ONE.search(plain)] or named
        words = [_NO_WORD.search(plain) for _s, plain in named]
        if named and all(words):
            out.append((table, i, words[0][0], named[0][0]))
    return out


def _allergic_to(text: str, listed: list[tuple[list[str], list[str]]], read: Read, loose: bool, must_name: bool = False) -> str | bool:
    """What a sentence says after "allergic to" that wasn't read: True for all of it, "" for nothing. The first thing named
    counts whatever it is; after a comma or an "and", only a few words that say nothing else. `must_name`: a line that names
    nothing isn't one, "no allergies to any medicines and feels well"."""
    text = re.sub(r"\bas well as\b|[&+]|\(\d\)", " and ", text)
    text = re.sub(r"\b(?:and|but) (?:also )?to\b", "and to", text)
    # The reaction to the first is no end to the list: "penicillin (hives) and latex", "with hives and to latex".
    text = re.sub(r"\(([^()]*)\)", lambda m: f", {m[1]}, " if _usual(_tokens(m[1])) else ", ", text)
    text = re.sub(r"\b(?:which|that|with|causing|mit)\b(?:(?!\band to\b)[^,;.])*(?=[,;]|\band to\b)", "", text)
    text = re.sub(r"\band to\b", " and ", text)
    text = re.sub(r"^(?:\W|\b\d\b|\bthe following\b)+", "", text)
    meds = {w for _i, r in read.meds for w in _name_words(r.get("name_raw"))}
    known = meds.union(*(rest for _what, rest in listed))
    named, clause = [], _CLAUSE.split(text)[0]
    if re.match(r"(?:is|was|has|had)\b", text[len(clause):]):  # "allergic to pollen, surgery was delayed"
        clause = re.sub(r",(?:(?!\b(?:and|or)\b)[^,])*$", "", clause)
    for part in re.split(r"[,;/]|\b(?:and|or|und|oder)\b", clause):
        every = _tokens(re.sub(r"^\s*(?:an?|the|also|possibly|probably)\b", "", part))
        words = [w for w in every if len(w) > 2 and w not in _NO_NAME and w not in _A_SENTENCE and not _REACTIONS.fullmatch(w)]
        if must_name and set(words) <= _NO_SUBSTANCE | {"any", "anything", "medicines", "medications"}:
            continue
        aside = len(every) > 3 or set(every) & (_A_SENTENCE | _NO_ALLERGY | {"a", "an", "in"}) or any(_REACTIONS.fullmatch(w) or _has(known, w, loose) for w in every)
        if words and not (named and (aside or every[0] == "not")):
            named.append((part.strip(), words))
    left = [part for part, words in named if not any(_same_substance(words, what, loose) for what, _rest in listed)]
    if not named:
        return not must_name and not any(_same_substance(_tokens(text), what, loose) for what, _rest in listed)
    return True if left and len(left) == len(named) else ", ".join(left)


def _allergy_left(s: Segment, listed: list[tuple[list[str], list[str]]], loose: bool) -> str | bool:
    """What a line under an allergies heading names that wasn't read: True for all of it, "" for nothing. A reaction counts as
    read only with the allergy it is printed beside."""
    text = s.text.strip(" .")
    if _ABOUT_PAPER.match(s.plain) or _ANYONE.search(s.plain):
        return ""
    if len(set(s.words) & _A_SENTENCE) >= 1 and len(s.words) > 6 and not _REACTIONS.search(s.plain) and not _ALLERGIC_TO.search(s.plain)\
            and not _usual(s.words) and "reaction to" not in s.plain and "avoided" not in s.words:
        return ""
    text = re.sub(r"(?i)(?:^|(?<=[\s:?\-]))(?:yes|ja)\b", ",", text)  # "Latex - yes"
    parts = []
    # What stands in brackets explains the name, "Latex (gloves)", unless it is a reaction or a medicine.
    text = re.sub(r"\(([^()]*)\)", lambda m: f",{m[1]}," if _REACTIONS.search(_plain(m[1])) or _usual(_tokens(m[1])) else ",", text)
    for part in re.split(r"[,;•|:()]| {2,}| - |\band\b|\bund\b", text):
        words = [w for w in _tokens(part) if len(w) > 2 and w not in _NO_NAME and not w.isdigit()]
        if words and not allergy_words.says_none(part.strip()):
            parts.append((part.strip(" -."), words))
    here = [(what, rest) for what, rest in listed if any(_same_substance(words, what, loose) for _part, words in parts)]
    beside = [w for what, rest in here for w in (*what, *rest)]
    left = []
    for part, words in parts:
        if all(_has(beside, w, loose) for w in words):
            continue
        reactions = [w for w in words if _REACTIONS.fullmatch(w) and not _has(beside, w, loose)]
        if any(_same_substance(words, what, loose) for what, _rest in here) or any(_REACTIONS.fullmatch(w) for w in words):
            left += reactions
        else:
            left.append(part)
    return (", ".join(left) if here else True) if left else ""


def _is_medicine(s: Segment, said: list[set[str]], allergies: set[str], read: Read, headings_only: bool, loose: bool) -> bool:
    """Whether a line that no medicine was read from may name one. `said` are the rows of other tables: one of them may be the
    line, but not under a heading of medicines, where a laboratory's "Potassium" is something else."""
    listed = s.kind == MEDICINE
    if not listed and headings_only or (_ABOUT_PAPER.match(s.plain) and not (s.plain.startswith("name") and _strength(s.facts, False))) or not re.search(r"[^\W\d_]{3}", _PACK.sub(" ", s.plain)) or allergy_words.says_none(s.text):
        return False
    # "Do you take warfarin? No" isn't one that is taken, nor "Penicillin: No" under a question.
    asked = [i for i in _items(s.text) if not _SPEAKS_OF_ONE.search(_plain(i)) and (re.search(r"\?\s*no\b", _plain(i)) or (_says_no(_plain(i)) and not s.kind and not _strength(facts(i), False)))]
    if asked and not (set(_usual(s.words)) - {w for i in asked for w in _tokens(i)}):
        return False
    names = [w for w in s.words if re.search(r"[a-z]{3}", w) and w not in _BESIDE_NAME and w not in _NO_NAME and w not in _A_SENTENCE]
    if not names or set(s.words) <= _IN_HEADING | _BESIDE_NAME | _OF_MEDICINES:
        return False
    strength, usual = _strength(s.facts, listed), _usual(s.words)
    if not listed and not usual and _NOT_TAKEN.search(s.plain):
        return False
    if not listed and any(all(_has(row, w, loose) or _has(row, w.removesuffix("s"), loose) for w in (usual or names[:2])) for row in (*said, allergies)):
        return False
    if strength:
        return True
    if usual:
        return not family.names_relative(s.text) and not any(set(s.words) <= set(_tokens(t)) for t in read.follow_ups)
    if not listed or ":" in s.text or _PLACE.search(s.plain) or set(s.words) & _A_SENTENCE or s.text.rstrip().endswith("."):
        return False
    return len(names) <= 4 and len(s.words) <= 8 and s.text[:1].isalnum() and not s.text[:1].isdigit()


# ---- a document ------------------------------------------------------------------------------


Cell = tuple[str, float, float]  # its text, and where it begins and ends across the page
_ON_A_ROW = r"(?:(?:\d{1,2}\s+)?\d/\d|\d+(?:[.,]\d+)?|x+|yes|ja|one|two|three|half|[\u2713\u2714\u25cf\u2022*])"
_HELD = re.compile(rf"\(?({_ON_A_ROW})\s*(?:mg|mcg|ug|ml|iu|ie|units?|einheiten|{_FORM})?\)?")  # what a column of times may hold
_TIME_WORDS = frozenset("am pm a p m uhr afternoon afternoons nachmittag nachmittags abend morgen mittag nacht hs nocte mane midday time o clock evenings mornings nights lunchtime fruhstuck mittagessen abendessen meal".split())
_NAMES_OF_MEDICINES = _OF_MEDICINES | {"insulin", "wirkstoff", "handelsname", "arzneimittel", "praparat"}


_DIRECTING = _BESIDE_NAME | _TIME_WORDS | frozenset("a an to in as at by be of or po bid tid qid qd od qhs q prn ud sl directed x times time other these following all both or total hold".split())
_IN_TURN = re.compile(r"\brespectively\b|\bresp\b(?!\s*:?\s*\d)")  # "metformin and lisinopril, twice and once daily, resp."


def _time_in(text: str) -> tuple[Fact, ...]:
    """The times a cell says, if it says nothing else: "Morning", "8:00", "Morning (8 am)"."""
    found = facts(text)
    if not found or any(f.kind not in ("when", "clock") or f.value in ("if needed", "extra") for f in found):
        return ()
    return () if [w for w in _tokens(text) if not w.isdigit() and w not in _BESIDE_NAME and w not in _TIME_WORDS] else tuple(found)


def _cells(row: list[Word]) -> list[Cell]:
    """The cells of a printed row, by the wide gaps between its words. Times or numbers alone stand each in its own."""
    cells: list[list[Word]] = [[row[0]]]
    for a, b in zip(row, row[1:], strict=False):
        wide = b.box[0] - a.box[2] > 0.8 * (b.box[3] - b.box[1])
        cells.append([b]) if wide else cells[-1].append(b)
    out: list[Cell] = []
    for cell in cells:
        parts = [[w] for w in cell]
        for n in range(len(parts) - 1, 0, -1):
            if re.fullmatch(r"[ap]\.?m\.?", parts[n][0].text.casefold()) and re.fullmatch(r"\d\d?(?::\d\d)?", parts[n - 1][0].text):
                parts[n - 1] += parts.pop(n)
        texts = [" ".join(w.text for w in p) for p in parts]
        if len(parts) < 2 or not (all(map(_time_in, texts)) or all(re.fullmatch(r"\d", t) for t in texts)):
            parts, texts = [cell], [" ".join(w.text for w in cell)]
        out += [(t, p[0].box[0], p[-1].box[2]) for t, p in zip(texts, parts, strict=False)]
    return out


Head = tuple[str, float, float, tuple[Fact, ...]]


def _time_heads(cells: list[Cell]) -> list[Head]:
    """The headings of a table that has a column for each time of day, or nothing."""
    heads = [(t, a, b, _time_in(t)) for t, a, b in cells]
    others = [t for t, _a, _b, fs in heads if not fs]
    if len(heads) - len(others) < 2 or any(re.search(r"\d", t) or set(_usual(_tokens(t))) - {"insulin"} or len(t.split()) > 5 or set(_tokens(t)) & _A_SENTENCE for t in others):
        return []
    return heads


def _held(heads: list[Head], cells: list[Cell]) -> tuple[tuple[tuple[str, tuple[Fact, ...]], ...], str, bool] | None:
    """The times whose columns hold something on a row, the numbers they hold ("1-0-1") and whether all do, or None where none does."""
    first = min(a for _t, a, _b, fs in heads if fs)
    found: dict[int, str] = {}
    for text, a, b in cells:
        said = _plain(text).strip()
        held = _HELD.fullmatch(said)
        if not held or b < first - 3:
            continue
        near = min(range(len(heads)), key=lambda n: (max(heads[n][1] - b, a - heads[n][2], 0), abs(a + b - heads[n][1] - heads[n][2])))
        if heads[near][3]:
            found[near] = held.group(1)
    if not found:
        return None
    columns = [n for n, h in enumerate(heads) if h[3]]
    amounts = {n: next((f.value for f in facts(t) if f.kind == "amount"), None) for n, t in found.items()}
    plan = "" if any(v is None for v in amounts.values()) or len(columns) < 3 else "-".join(f"{amounts.get(n, 0):g}" for n in columns)
    half = {"am": 0, "pm": 12 * 60}  # "1" under AM, read as "1 AM"
    hours = {n: tuple(Fact("clock", int(amounts[n]) % 12 * 60 + half[f.value], "set") for f in heads[n][3] if f.kind == "when" and f.value in half and amounts[n]) for n in found}
    times = tuple((heads[n][0], heads[n][3] + hours[n]) for n in columns if n in found and amounts[n] != 0)
    return times, plan, len(times) == len(columns)


def _time_tables(rows_: list[list[Cell]]) -> dict[int, tuple[str | None, tuple]]:
    """For each row under columns of times, None and what `_held` says of it; for each row of such headings, the rest of it."""
    out: dict[int, tuple[str | None, tuple]] = {}
    heads: list[Head] = []
    last = -2
    for n, cells in enumerate(rows_):
        new = _time_heads(cells)
        if new and (last == n - 1 or any(_held(new, after) for after in rows_[n + 1:n + 9])):
            if last == n - 1:  # "8:00" under "Morning"
                heads = [(t, a, b, fs + tuple(f for _t, x, y, more in new if x < b and y > a for f in more)) if fs else (t, a, b, fs) for t, a, b, fs in heads]
            else:
                heads = new
            last = n
            others = [t for t, _a, _b, fs in new if not fs]
            named = set(_tokens(" ".join(others))) & _NAMES_OF_MEDICINES
            out[n] = ("Medication" if named else "", ())
        elif heads and any(_heading(t, "") or _ends_section(t) for t, _a, _b in cells[:1]):
            heads = []
        elif heads and (held := _held(heads, cells)):
            out[n] = (None, held)
    return out


_BESIDE_A_LIST = frozenset(("problems", "problem list", "active problems", "conditions", "medical history", "past medical history", "diagnoses", "vitals", "vital signs", "immunizations", "social history"))


def _side_by_side(texts: list[str]) -> bool:
    """Whether a row is the headings of lists that stand side by side: "Medications" and "Allergies", "Stopped" and "New"."""
    heads = [_heading(t, "") for t in texts]
    if len(texts) < 2 or not any(heads) or any(h[2].strip() for h in heads if h) or any(not h and " ".join(_tokens(t)) not in _BESIDE_A_LIST for h, t in zip(heads, texts, strict=False)):
        return False
    return len({h and h[0] for h in heads}) > 1 or (all(h[1] for h in heads) and len({h[1] for h in heads}) > 1)


def _own_line(text: str) -> str:
    """The first word of a cell that holds a medicine with its strength, or ""."""
    words = _tokens(text)
    if not words or not re.fullmatch(r"[^\W\d_]{4,}", words[0]) or words[0] in _BESIDE_NAME or words[0] in _NO_NAME or words[0] in _A_SENTENCE or _ON_FROM.match(_plain(text)):
        return ""
    return words[0] if _strength(facts(text), True) else ""


def _printed(words: list[Word]) -> list[Line]:
    """The printed rows, a wide gap between two words kept as two spaces. Lists side by side, under two headings or each with a
    medicine and its strength, are taken one after the other. A table's columns of times go with its rows."""
    found = rows(words)
    tops = [min(w.box[1] for w in r) for r in found]
    apart = [b - a for a, b in zip(tops, tops[1:], strict=False) if b > a]
    usual = statistics.median(apart) if apart else 1.0
    all_cells = [_cells(row) for row in found]
    tables = _time_tables(all_cells)
    out: list[Line] = []
    columns: list[float] = []
    bare = False  # the lists have no headings of their own
    beside: list[list[Line]] = []

    def flush() -> None:
        nonlocal columns, beside
        for lines in beside:
            out.extend(lines)
        columns, beside = [], []

    for n, row in enumerate(found):
        step = (tops[n] - tops[n - 1]) / usual if n else 1.0
        cells = all_cells[n]
        texts = [t for t, _a, _b in cells]
        rest, held = tables.get(n, (None, ()))
        if rest is not None:
            flush()
            out += [Line(rest, n, step)] if rest else []
            continue
        firsts = [_own_line(t) for t in texts]
        listed = len(texts) > 1 and all(firsts) and len(set(firsts)) == len(firsts)
        if _side_by_side(texts) or (listed and not columns):
            flush()
            bare = listed
            columns = [a - 3 for _t, a, _b in cells]
            beside = [[Line(t, n, step)] for t in texts]
            continue
        if columns and (any(a < x < b - 3 for a, b in ([c[1:] for c in cells] if bare else [(w.box[0], w.box[2]) for w in row]) for x in columns[1:])
                        or (bare and (step > 1.45 or _heading(texts[0], "") or _ends_section(texts[0])))):
            flush()
        if columns:
            for k, x in enumerate(columns):
                until = columns[k + 1] if k + 1 < len(columns) else float("inf")
                if part := [w.text for w in row if (w.box[0] >= x or not k) and w.box[0] < until]:
                    last = beside[k][-1]
                    beside[k].append(Line(" ".join(part), n, (tops[n] - tops[last.n]) / usual))
            continue
        out.append(Line("  ".join(texts), n, step, *held))
    flush()
    return out


def _texts(ex: dict, table: str, at) -> list[str]:
    return [" ".join(str(v) for k, v in r.items() if v is not None and k not in ("page", "line", "line_end")) for r in ex.get(table) or [] if at(r)]


def _read(ex: dict, at) -> Read:
    held = ("notes", "med_mentions", "allergies", "follow_ups")
    meds = [(i, r) for i, r in enumerate(ex.get("med_mentions") or []) if at(r)]
    allergies = [(r.get("substance") or "", f"{r.get('reaction') or ''} {r.get('severity') or ''}") for r in ex.get("allergies") or [] if at(r)]
    allergies += [(r.get("name_raw") or "", r.get("sig_raw") or "") for _i, r in meds if r.get("context") == "allergy"]
    return Read(meds, allergies, [t for table, items in ex.items() if table not in held and isinstance(items, list) for t in _texts(ex, table, at)],
                _texts(ex, "follow_ups", at), [
                    (_tokens(r.get(name)), re.sub(r"(?<=[<>=])\s+", "", _plain(r.get(value) or "").strip()), _plain(r.get("unit") or "").strip())
                    for table, name, value in (("lab_results", "analyte", "value"), ("measurements", "name", "value"), ("susceptibilities", "antibiotic", "result"))
                    for r in ex.get(table) or [] if at(r)])


def check_pages(ex: dict, words_by_page: dict[int, list[Word]], *, scans: Iterable[int] = (), hardly_read: Iterable[int] = (),
                headings_only: bool = False, scrub: Scrubber | None = None) -> Found:
    """The pages of a PDF or an image. `ex` is what was read, by table. `hardly_read` are scans the local engine made little of.
    A line is `{page, about, line, missing}`, or `{page, about}` alone when `scrub` masks anything on its rows."""
    out = Found()
    to_say = _worth_saying(ex)
    scans, hardly_read = set(scans), set(hardly_read)
    lines: list[dict] = []
    pages: dict[int, tuple[Read, Page]] = {}
    for n in sorted(words_by_page):
        read = _read(ex, lambda r: r.get("page") == n)  # noqa: B023 - called before the loop moves on
        if words_by_page[n] and n not in hardly_read:
            pages[n] = read, Page(_printed(words_by_page[n]), read, loose=n in scans, report=headings_only)
        if n - 1 in pages and n in pages and (pages[n - 1][1].ends, pages[n][1].starts) in (("name", "direction"), ("direction", "name")):
            pages[n - 1][1].unsure = pages[n][1].unsure = True  # a medicine on one of them, its direction on the other
    for n in sorted(words_by_page):
        words = words_by_page[n]
        if n not in pages:
            out.unchecked += [n] if to_say(n) else []
            continue
        read, page = pages[n]
        names = [_name_words(r.get("name_raw")) for _i, r in read.meds]
        if page.unsure:
            out.unchecked.append(n)
            continue
        if n in scans and (unlike := sum(not all(page.prints(w) for w in name) for name in names)) >= 3 and 2 * unlike >= len(names):
            out.unchecked.append(n)  # the engine read the page's names otherwise, so it says nothing of the reader
            continue
        found = check_rows(page, read.meds)
        out.checks += [Check("med_mentions", i, n, kind) for i, kind, _places in found]
        near = _no_near(page, ex, lambda r: r.get("page") == n)  # noqa: B023 - called before the loop moves on
        out.checks += [Check(table, i, n, NO_NEAR) for table, i, _word, _s in near]
        left = lines_not_read(page, read, found, headings_only=headings_only)
        hidden = left_out._masked_rows([left_out._Row(r) for r in rows(words)], scrub) if scrub is not None and (left or near) else set()
        out.beside += [{"table": table, "index": i} | ({} if hidden & set(s.lines) else {"word": word, "line": " ".join(s.shown.split())}) for table, i, word, s in near]
        for s, about, missing in left:
            if hidden & set(s.lines):
                lines.append({"page": n, "about": about})
            else:
                lines.append({"page": n, "about": about, "line": " ".join(s.shown.split()), "missing": missing})
    out.lines = left_out.masked_again(lines, scrub) if scrub is not None and lines else lines
    out.beside = beside_again(out.beside, scrub) if scrub is not None else out.beside
    return out


def check_text(ex: dict, lines: list[str], *, headings_only: bool = False, scrub: Scrubber | None = None) -> Found:
    """The same for a text document, whose rows cite lines. `lines` are masked already. A line that wasn't read has `at_line`
    and no page."""
    from diagnoser.textdoc import _MARKS

    out = Found()
    read = _read(ex, lambda r: True)
    step, printed = 1.0, []
    tables = _time_tables([[(c.strip(), k * 100.0, k * 100.0 + 60) for k, c in enumerate(t.strip().strip("|").split("|")) if c.strip()] if "|" in t and re.search(r"\w", t) else []
                           for t in lines if not re.fullmatch(r"[\s|:-]*-[\s|:-]*", t)])
    ruled = [n for n, t in enumerate(lines, 1) if not re.fullmatch(r"[\s|:-]*-[\s|:-]*", t)]  # without the line under a table's headings
    tables = {ruled[n]: held for n, held in tables.items()}
    for n, text in enumerate(lines, 1):
        text = " ".join(_MARKS.sub("  ", text.replace("\t", "  ")).split(" ")).strip()
        if not text:
            step += 1
            continue
        rest, held = tables.get(n, (None, ()))
        if rest != "":
            printed.append(Line(rest or text, n, step, *held))
        step = 1.0
    page = Page(printed, read, report=headings_only)
    if page.unsure:
        return Found(unchecked=[0])
    found = check_rows(page, read.meds)
    out.checks = [Check("med_mentions", i, 0, kind, line=ex["med_mentions"][i].get("line")) for i, kind, _places in found]
    for table, i, word, s in _no_near(page, ex, lambda r: True):
        out.checks.append(Check(table, i, 0, NO_NEAR, line=ex[table][i].get("line")))
        out.beside.append({"table": table, "index": i, "word": word, "line": " ".join(s.shown.split())})
    for s, about, missing in lines_not_read(page, read, found, headings_only=headings_only):
        out.lines.append({"page": None, "at_line": s.lines[0], "about": about, "line": " ".join(s.shown.split()), "missing": missing})
    out.lines = left_out.masked_again(out.lines, scrub) if scrub is not None and out.lines else out.lines
    out.beside = beside_again(out.beside, scrub) if scrub is not None else out.beside
    return out


def beside_again(beside: list[dict], scrub: Scrubber) -> list[dict]:
    """`Found.beside` masked, as `left_out.masked_again` does it: a line the mask changes goes, and its row stays."""
    return [b if left_out.masked_again([b], scrub) == [b] else {k: b[k] for k in ("table", "index") if k in b} for b in beside]


def says_no_near(found: dict) -> str:
    """The sentence of a NO_NEAR check, with its word and its line. It doesn't say what the line means."""
    if not found.get("word") or not found.get("line"):
        return "The paper's line has a word such as \"no\" near this. Compare it with the paper"
    words = "words" if " " in found["word"] else "word"
    return f"The paper's line has the {words} \"{found['word']}\" near this. Compare it with the paper: \"{found['line']}\""


_LISTS_THEM = ("visit_note", "referral", "letter", "personal_note")  # the kinds of document that say what a person takes or can't take


def _worth_saying(ex: dict):
    """Whether a page that couldn't be compared is worth saying: a medicine or an allergy was read from it, or the document is of
    a kind that lists them. A picture of anything else isn't."""
    read = {r.get("page") for table in ("med_mentions", "allergies") for r in ex.get(table) or []}
    return lambda page: page in read or ex.get("doc_type") in _LISTS_THEM


def failed(ex: dict, pages: Iterable[int] | None) -> Found:
    """What is said when the comparison itself went wrong: nothing was double-checked. `pages` is None for a text, whose one
    entry is 0."""
    if pages is None:
        return Found(unchecked=[0] if ex.get("med_mentions") or ex.get("allergies") or ex.get("doc_type") in _LISTS_THEM else [])
    if ex.get("doc_type") in trust.LAB_TYPES:  # it may not be read automatically without this check
        return Found(unchecked=sorted(pages))
    return Found(unchecked=[n for n in sorted(pages) if _worth_saying(ex)(n)])


def pages_only(lines: list[dict]) -> list[dict]:
    """What stays of the lines once a person verified the document: where each stood and what it was about, not its text."""
    return [{k: found[k] for k in left_out.WHERE if k in found} for found in lines if isinstance(found, dict)]
