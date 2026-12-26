"""What a page prints about medicines and allergies, set beside what was read from it.

It goes by the words on the page alone and never says what a medicine is, does or should be. Nothing is corrected and no
row is dropped: a row gets a mark (`check_rows`), and a printed line is quoted as not read (`lines_not_read`).

The printed rows are put together into **segments**: one item of a list with the lines it runs on to, or one sentence of a
letter. A segment knows the heading it stands under (medicines, allergies, or a word such as STOPPED).

- A row belongs to the segments that hold the most words of its name. Every number, strength, time and "how often" that was
  read must stand in one of them (`number_not_beside_medicine`), its name on the page (`medicine_not_on_page`), and a word
  such as started or stopped must be the one printed there or over it (`status_not_as_printed`).
- A segment that names a medicine is covered when the rows naming it hold every amount and time it prints and say that it
  was stopped if it prints that. One that names none that was read is quoted when it stands under such a heading, prints a
  strength, or holds a usual medicine's name. An allergy counts as read only when it is among the allergies: a note that
  repeats the line doesn't count.

What a paper prints of the past ("was 40 mg"), a date, a pack size or a laboratory's number isn't asked for. The same amount
written another way (1/2 or half, 0,5 or 0.5, 7 pm or 19:00, BID or twice daily) is the same.

On a scan the words are the local engine's: a name may differ in a letter or two, and a page the engine could hardly read
isn't compared at all (`Found.unchecked`), which Review says once.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache

from diagnoser import allergy_words, family, left_out
from diagnoser.checks import Check, rows
from diagnoser.ocr import Word
from diagnoser.scrub import Scrubber

NUMBER = "number_not_beside_medicine"
NAME = "medicine_not_on_page"
STATUS = "status_not_as_printed"
KINDS = (NUMBER, NAME, STATUS)
MEDICINE, ALLERGY = "medicine", "allergy"  # what a line that wasn't read is about


@lru_cache(maxsize=4096)
def _plain(text: str | None) -> str:
    """Small letters without accents, and one sign for each kind of dash, fraction and micro."""
    text = unicodedata.normalize("NFC", text or "")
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
_HALF = re.compile(rf"\b(?:half|halbe|halber)(?=(?:\s+(?:an?|of|the|one))*\s+{_FORM}\b)|\b(?:quarter|viertel)(?=(?:\s+(?:an?|of|the|one))*\s+{_FORM}\b)")
_AND_A_HALF = re.compile(rf"\b({_NUM}|{'|'.join(_WORD_NUMBERS)})\s+and\s+a\s+half\b|\b(\d{1,3})\s+(1/2|1/4|3/4)(?![\d/])")
_DATE = re.compile(
    r"\b(?:19|20)\d\d-\d\d?-\d\d?\b|\b\d\d?([./-])\d\d?\1(?:\d{4}|\d\d)\b|\b\d\d?/(?:19|20)\d\d\b|\b(?:19|20)\d\d\b(?!\s*(?:mg|mcg|units?|iu))|"
    r"\b\d\d?\.?\s+(?:jan|feb|mar|apr|may|mai|jun|jul|aug|sep|oct|okt|nov|dec|dez)[a-z]*\.?(?:,?\s+\d{4})?\b|"
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d\d?(?:st|nd|rd|th)?(?:,?\s+\d{4})\b")
_PACK = re.compile(
    r"(?:\b(?:qty|quantity|disp(?:ense[d]?)?|refills?|repeats?|supply|ndc|din|pzn|rx|lot|page|seite|phone|tel|fax|ext|no\.|nr\.)|#)\s*[:#.]?\s*\d[\d-]*"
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
_EVERY_HOURS = re.compile(r"\bq\.?\s?(\d+(?:\s*-\s*\d+)?)\s*h(?:rs?|ours?)?\b")  # q8h
_X_FIRST = re.compile(r"\bx\s?(\d)(?=\s*(?:(?:a|per|each|every|/)\s*(?:day|week)|daily|weekly)\b)")  # x2 daily
_WHEN = (
    ("morning", re.compile(r"\bmornings?\b|\bmorgens?\b|\bmane\b|\bq\.?a\.?m\b")), ("noon", re.compile(r"\bnoon\b|\bmidday\b|\bmittags?\b")),
    ("afternoon", re.compile(r"\bafternoons?\b|\bnachmittags?\b")), ("evening", re.compile(r"\bevenings?\b|\babends?\b")),
    ("night", re.compile(r"\bnight(?:s|ly|time)?\b|\bbed ?time\b|\b(?:before|to) (?:bed|sleep)\b|\bq?\.?h\.?s\b|\bnocte\b|\bnachts?\b")),
    ("if needed", re.compile(r"\b(?:as|when|if|where)\s+(?:needed|required|necessary)\b|\bp\.?r\.?n\b|\bbei bedarf\b|\bb\.? ?bed\b")),
    ("extra", re.compile(r"\bextra\b|\badditional\b|\bzusatzlich\w*")),
)
_BEFORE_PAST = re.compile(r"\b(?:was|were|previous(?:ly)?|formerly|before|instead of|replaces|(?:down |up |changed )?from|old dose|vorher|bisher|statt|von)\s*:?\s*(?:about |at )?$")
_BEFORE_SPAN = re.compile(r"\b(?:for|fur|x|every|each|alle|after|before|vor|nach)\s*(?:the (?:next|first) )?$")
_NOT_A_DOSE = re.compile(r"\b(?:bp|pressure|inr|ratio|score|stage|grade|aged?|weight|of the)\s*(?:of |is |was |:)?\s*$")
_DOSE_UNITS = ("mg", "mcg", "g", "iu", "meq", "ml", "form")


@dataclass(frozen=True)
class Fact:
    kind: str  # amount, pair, clock, often, when, schedule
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
        return [Fact(f.kind, f.value, f.unit, h) for f, h in zip(found, re.findall(r"\d+", m.group(1))) if f]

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
        dose = _NOT_A_DOSE.search(t[: m.start()]) is None and not re.match(_LAB, t[m.end():]) and (bool(unit) or len(parts) == 2 and _number(parts[0]) >= 5)
        return [Fact("pair", tuple(map(_number, parts)), unit, needed=dose)]

    def amount(m: re.Match) -> list[Fact]:
        value, unit = _number(m.group(1)), unit_of(m)
        before = t[: m.start()].replace("\0", " ")
        if unit in _DOSE_UNITS:
            needed = not re.match(_LAB, t[m.end():]) and _NOT_A_DOSE.search(before) is None and not (unit == "form" and (value == 1 or value >= 14))  # 28 tablets: the pack
        else:
            needed = unit == "hour" or (unit in ("day", "week") and _BEFORE_SPAN.search(before) is not None and not re.search(r"\b(?:after|before|vor|nach)\s*$", before))
        return [Fact("amount", value, unit, needed=needed)]

    take(_DATE, lambda m: [])
    take(_PACK, lambda m: [Fact("amount", _number(n), needed=False) for n in re.findall(r"\d+", m.group(0))[:1]])
    take(_CLOCK_LIST, clocks)
    take(_CLOCK, one_clock)
    take(_SCHEDULE, lambda m: [Fact("schedule", re.sub(r"\s", "", m.group(0)).replace(",", "."))])
    for pattern, value in _OFTEN:
        take(pattern, lambda m, value=value: [Fact("often", value, needed=value != (1, "day")),
                                              *(Fact("when", name) for name, words in _WHEN if words.search(m.group(0)))])  # "nightly" says both
    take(_TIMES, often)
    take(_PERIOD, lambda m: [Fact("often", (1, m.lastgroup), needed=m.lastgroup != "day")])
    take(_AND_A_HALF, lambda m: [Fact("amount", (_WORD_NUMBERS.get(m.group(1)) or _number(m.group(1))) + 0.5, "form")] if m.group(1)
         else [Fact("amount", int(m.group(2)) + _FRACTIONS[tuple(m.group(3).split("/"))], "form")])
    take(_HALF, lambda m: [Fact("amount", 0.5 if m.group(0).startswith("hal") else 0.25, "form")])
    take(_PAIR, pair)
    take(_IN_LETTERS, lambda m: [Fact("amount", float(_WORD_NUMBERS[m.group(1)]), "", needed=m.group(1) not in ("one", "eine") and _dosed(t[m.end():]))])
    take(_QUANTITY, amount)
    for name, pattern in _WHEN:
        take(pattern, lambda m, name=name: [Fact("when", name)])
    return list({(f.kind, f.value, f.unit, f.needed): f for f in out}.values())


def _dosed(after: str) -> bool:
    return re.match(rf"\s*(?:{_FORM}|hours?|mg|mcg|units?)\b", after) is not None


def _agrees(a: Fact, b: Fact) -> bool:
    if a.kind == b.kind == "amount":
        return abs(a.value - b.value) < 0.002 and (a.unit == b.unit or not a.unit or not b.unit)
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
        return not n.unit and n.value == times.value[0]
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
        return want.value == 1 and want.unit in ("form", "")  # "a tablet"
    if want.kind == "often" and want.value == (1, "day"):  # said by "at bedtime", but not where another "how often" is printed
        return any(f.kind in ("when", "clock", "schedule") for f in have) and not any(f.kind == "often" for f in have)
    return False


# ---- names -----------------------------------------------------------------------------------

# Words beside a medicine's name that don't name it.
_BESIDE_NAME = frozenset(
    "lozenge lozenges chew chews gummy gummies supplement supplements powder liquid sachet sachets lotion elixir pen pens human recombinant reducing increasing maximum total about then altogether mg mcg ug gm gram grams unit units ml meq tab tabs tablet tablets cap caps capsule capsules pill pills puff puffs spray sprays drop drops patch patches cream "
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
    r"\w{3,}(?:pril|prilat|sartan|olol|alol|ilol|statin|prazole|tidine|dipine|thiazide|semide|azepam|azolam|zodone|oxetine|ipramine|triptyline|cillin|"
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
            if re.fullmatch(r"[a-z]{4,}", w) and w not in _BESIDE_NAME and w not in _A_SENTENCE and w not in _NO_NAME and (w not in _SALTS or w in ("calcium", "sodium", "potassium")) and not _has(hits, w, loose):
                return True
    return False


# ---- started, stopped, continued -------------------------------------------------------------

STOP, START, KEEP, MORE, LESS, CHANGE = "stop", "start", "keep", "more", "less", "change"
_SAID = re.compile(
    r"(?P<keep>\b(?:do not|don't|never|must not|should not|nicht)\s+(?:suddenly |abruptly )?(?:stop|discontinue|absetzen)\w*|(?<!dis)\bcontinu(?:e|ed|es|ing)\b|\bunchanged\b|"
    r"\b(?:keep|stay|remain|carry)\w*\s+(?:on|taking)\b|\bweiter\w*|\bunverandert\b)"
    r"|(?P<none>\bnot (?:yet )?(?:been )?(?:start|begun|increas|reduc|chang)\w*|\bstop(?: taking)?(?: \w+)? if\b|\b(?:then|and) stop\b(?=[.,;)]|$)|\bstart(?:ing)? (?:date|dose)\b|\bstop date\b)"
    r"|(?P<swap>\b(?:replac(?:e|ed|es|ing)|switch(?:ed)?|swap(?:ped)?|ersetzt)\b|\bchanged? from (?=[a-z]{5,})(?!daily|weekly|twice|three|morning|evening|night|tablet))"
    r"|(?P<stop>\bstop(?:ped|s|ping)?\b|\bdiscontinu\w+|\bd/c\b|\bceas(?:e|ed)\b|\bwith(?:drawn|held)\b|\b(?:on )?hold\b|\bheld\b|\bpaused?\b|\bno longer\b|\b(?:not to be|do not|don't) take?n?\b|\bnot tak(?:ing|en)\b|"
    r"\babgesetzt\b|\babsetzen\b|\bpausier\w+|\bcome off\b|\bcame off\b)"
    r"|(?P<start>\b(?:re-?)?start(?:ed|s|ing)?\b|\bbeg[aiu]n(?:s|ning)?\b|\binitiat\w+|\bcommenc\w+|\badd(?:ed)?\b|\bnew(?:ly)?\b(?! bottle)|\bangesetzt\b|\bneu\b|\bbeginn\w*|\bbegonnen\b)"
    r"|(?P<more>\bincreas\w+|\braised?\b|\bup-?titrat\w+|\berhoht\b)|(?P<less>\breduc(?:e|ed|es|ing)\b|\bdecreas\w+|\blower(?:ed|ing)?\b|\btaper\w*|\bcut (?:back|down)\b|\breduziert\b)"
    r"|(?P<change>\bchang(?:e|ed|es|ing)\b|\badjust\w+|\bgeandert\b)")


def _said(text: str) -> list[tuple[int, str]]:
    """(place, word) of each word of `text` that says what happens with a medicine."""
    return [(m.start(), m.lastgroup) for m in _SAID.finditer(_plain(text)) if m.lastgroup != "none"]


def _swapped(text: str, at: int, name_at: int) -> str:
    """"Ramipril replaced by valsartan", "switched from ramipril to valsartan": what that says of the one at `name_at`."""
    return START if name_at > at and re.search(r"\b(?:by|with|to|durch)\b", text[at:name_at]) else STOP


def _claims(row: dict) -> set[str]:
    text = " ".join(str(row.get(f) or "") for f in ("name_raw", "dose_raw", "sig_raw"))
    said = {STOP if word == "swap" else word for _at, word in _said(text)}
    return said | {{"started": START, "stopped": STOP}.get(row.get("context"), "")} - {""}


# ---- the page put together -------------------------------------------------------------------


@dataclass
class Line:
    """One printed row, or one line of a text. `n` is its place, or its line number."""

    text: str
    n: int
    step: float = 1.0  # how far under the one before it stands, in usual steps


@dataclass
class Segment:
    text: str
    lines: list[int]
    kind: str = ""  # the heading it stands under: MEDICINE, ALLERGY or none
    over: str = ""  # what that heading says of the medicines under it: STOP, START ...
    heading: str = ""
    shown: str = ""  # as it is quoted: with its heading, when that is on the same line
    plain: str = ""
    words: list[str] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)

    def __post_init__(self):
        self.plain = _plain(self.text)
        self.words = _tokens(self.text)
        self.facts = facts(self.text)


_OF_MEDICINES = frozenset(
    "medication medications medicine medicines meds drugs drug prescriptions prescription regimen rx medikation medikamente medikament medikationsplan medicamentos "
    "medicacion medicaments traitement".split())
_OF_ALLERGIES = frozenset(
    "allergy allergies allergen allergens allergien allergie unvertraglichkeiten alergias alergia intolerance intolerances intoleranzen sensitivities".split())
_IN_HEADING = frozenset(
    "current currently home discharge active new your regular outpatient inpatient list at on admission to of the and or known drug food environmental adverse reaction reactions "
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
    "adverse intolerance intolerances patient family mother father drug drugs medication medicine food foods environmental environment class category criticality high low when after with from "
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
_NOT_ALLERGIC = re.compile(r"\b(?:no|not|non|denies|denied|without|never|nicht|keine)\b(?:(?!\b(?:but|and is|and has)\b)[^.;]){0,30}\b(?:allerg|anaphyla|hypersens)")


def _heading(text: str, kind: str) -> tuple[str, str, str] | None:
    """(what it heads, what it says of them, the rest of the line), or None. `kind` is the heading above."""
    title, colon, rest = text.partition(":")
    if not colon and (cells := re.split(r" {2,}", text.strip(), maxsplit=1))[1:] and set(_tokens(cells[0])) & (_OF_ALLERGIES | _OF_MEDICINES):
        title, rest = cells
        if set(_tokens(rest)) <= _IN_HEADING | _OF_MEDICINES | _OF_ALLERGIES:  # the headings of a table
            title, rest = text, ""
    words = _tokens(title)
    if not words or len(words) > 9 or re.search(r"\d", title) or title.rstrip().endswith("."):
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


class Page:
    """The printed lines of one page, or of one text, as segments. `names` are the words of each medicine that was read."""

    def __init__(self, lines: list[Line], names: list[list[str]], loose: bool = False):
        self.loose = loose
        self.names = [n for n in names if n]
        self.all_words = {w for line in lines for w in _tokens(line.text)}
        self.squeezed = re.sub(r"[\W_]+", "", "".join(_plain(line.text) for line in lines))
        self.segments: list[Segment] = []
        self._build(lines)
        self.places = {id(s): n for n, s in enumerate(self.segments)}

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

        for line in lines:
            text = line.text.strip()
            if not re.search(r"\w", text):
                close()
                continue
            found = _heading(text, kind)
            if found:
                close()
                kind, over, heading, steps, inline = found[0], found[1], text, [], bool(found[2].strip())
                if found[2].strip():
                    first = Line(found[2].strip(), line.n)
                    entry, heading = [first], text[: len(text) - len(found[2])].strip()
                    lead = heading
                continue
            apart = line.step > 1.45
            # "Allergy: penicillin, causes hives." is the whole list, unless the next line reads like it.
            whole = (kind == ALLERGY and inline and entry and entry[-1].text.rstrip().endswith(".") and not text.endswith(".")
                     and not _REACTIONS.search(_plain(text)) and not _usual(_tokens(text)))
            if kind and (whole or (steps and apart and line.step > 1.25 * min(steps)) or (_ends_section(text) and not self._names_one(text)) or (inline and self._another_title(text))):
                close()
                kind = over = heading = ""
            steps.append(line.step)
            if entry and len(entry) < 12 and not (apart and len(steps) != 1) and self._goes_on(entry, text, kind):
                entry.append(line)
                continue
            close()
            entry = [line]
        close()

    def _goes_on(self, entry: list[Line], text: str, kind: str) -> bool:
        """Whether a printed line carries on the one above it."""
        above = " ".join(x.text for x in entry).strip()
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

    def _split(self, entry: list[Line], kind: str, over: str, heading: str, shown: str) -> None:
        text, places = "", []
        for line in entry:
            start = len(text) + bool(text)
            text = f"{text} {line.text.strip()}".strip()
            places.append((start, len(text), line.n))
        cuts = [0, *(m.end() for m in re.finditer(r"(?:(?<=[^\W\d_]{3})|(?<=[\d)%])|(?<=\bmg)|(?<=\bml))[.;!?]\s+(?=[A-ZÄÖÜ(])", text)), len(text)]
        pieces = [(a, b) for a, b in zip(cuts, cuts[1:]) if text[a:b].strip()]
        joined: list[tuple[int, int]] = []
        for a, b in pieces:
            if joined and _ON_FROM.match(_plain(text[a:b])) and not self._named(text[a:b]) and self._names_one(text[joined[-1][0]:joined[-1][1]]):
                joined[-1] = (joined[-1][0], b)
            else:
                joined.append((a, b))
        for a, b in joined:
            piece = text[a:b].strip()
            quoted = f"{shown} {piece}" if shown and a == 0 else piece
            self.segments.append(Segment(piece, [n for s, e, n in places if s < b and e > a], kind, over, heading, quoted))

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
        return [*s.facts, *facts(s.heading), *near]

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
            return {word for _place, word in words}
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


@dataclass
class Found:
    checks: list[Check] = field(default_factory=list)
    lines: list[dict] = field(default_factory=list)
    unchecked: list[int] = field(default_factory=list)  # pages with no text to compare with


def _row_facts(row: dict) -> list[Fact]:
    return [f for k in ("name_raw", "dose_raw", "sig_raw") for f in facts(row.get(k))]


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
        missing = [(sum(not _holds(have, f) for f in read) + _strength_of_another(page, s, name, read), s) for s in places for have in (page.beside(s),)]
        least = min(n for n, _s in missing)
        nearest = [s for n, s in missing if n == least]
        if least:
            out.append((i, NUMBER, nearest))
        forms = _forms(_tokens(" ".join(str(row.get(k) or "") for k in ("name_raw", "dose_raw"))), name, anywhere=True)
        if all(page.prints(w) for w in name) and not any(all(_has([_SAME_FORM.get(w, w) for w in s.words], f, page.loose) for f in forms) for s in nearest):  # tartrate, read as succinate
            out.append((i, NAME, nearest))
        if row.get("context") != "allergy" and not any(_status_fits(row, page.said_of(s, name), s) for s in nearest):
            out.append((i, STATUS, nearest))
    return out


def _strength_of_another(page: Page, s: Segment, name: list[str], read: list[Fact]) -> int:
    """1 when a line lists several medicines and the strength that was read for this one stands after another's name."""
    doses = [f for f in read if f.kind == "amount" and f.unit in ("mg", "mcg", "iu", "g", "meq")]
    spots = [(m.start(), m.end(), m.group(0)) for m in re.finditer(r"[^\W_]+", s.plain)]
    mine = [(a, b) for a, b, w in spots if any(_alike(w, x, page.loose) for x in name)]
    others = [a for a, _b, w in spots if not any(_alike(w, x, page.loose) for x in name) and (_usual([w]) or any(_alike(w, x, page.loose) for n in page.names if n != name for x in n if x not in _SHARED))]
    if not doses or not others or not mine:
        return 0
    def strengths(text: str) -> list[Fact]:
        return [f for f in facts(text) if f.kind in ("amount", "pair") and f.unit in ("mg", "mcg", "iu", "g", "meq")]

    first = bool(strengths(s.plain[:min(mine[0][0], *others)]))  # "5 mg of ramipril and 40 mg of atorvastatin"
    for a, b in mine:
        own = strengths(s.plain[max((o for o in others if o < a), default=0):a] if first else s.plain[b:min((o for o in others if o > a), default=len(s.plain))])
        if not own or all(_holds(own, f) for f in doses):
            return 0
    return 1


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
    rows_ = [(i, r, _name_words(r.get("name_raw")), _row_facts(r)) for i, r in read.meds]
    listed = [(_tokens(what), _tokens(rest)) for what, rest in read.allergies]
    allergies = {w for what, _rest in listed for w in what}
    said = [set(_tokens(t)) for t in read.said]
    for s in page.segments:
        if s.kind == ALLERGY:
            if missing := _allergy_left(s, listed, loose):
                out.append((s, ALLERGY, "" if missing is True else missing))
            continue
        if (at := _ALLERGIC_TO.search(s.plain)) and not family.names_relative(s.text) and (s.kind or not headings_only):
            ends = [at.end(), *(m.end() for m in _ALLERGIC_TO.finditer(s.plain, at.end()))]
            each = [] if _NOT_ALLERGIC.search(s.plain) or _ANYONE.search(s.plain) else [
                _allergic_to(s.plain[a:b], listed, read, loose) for a, b in zip(ends, [*(m.start() for m in _ALLERGIC_TO.finditer(s.plain, at.end())), None])]
            missing = True if each and all(m is True for m in each) else ", ".join(
                _CLAUSE.split(s.plain[a:])[0].strip(" ,;") if m is True else m for a, m in zip(ends, each) if m)
            if missing:
                out.append((s, ALLERGY, "" if missing is True else missing))
            if missing or not _strength(s.facts, False):  # "allergic to latex and takes ramipril 5 mg" is asked for both
                continue
        mine = [(i, r, have) for i, r, name, have in rows_ if _is_on(s.words, name, loose)]
        if mine:
            if headings_only and not s.kind:
                continue
            have = [f for _i, _r, fs in mine for f in fs]
            wanted = [f for f in s.facts if f.needed or (f.kind == "often" and f.value == (1, "day") and not any(h.kind in ("often", "when", "clock", "schedule") for h in have))]
            missing = sorted((f.text for f in wanted if not _holds(have, f)), key=s.plain.find)
            names = {w for _i, r, _f in mine for w in _name_words(r.get("name_raw"))}
            known = names.union(allergies, *([] if s.kind else said))
            how = known.union(*(_tokens(r.get("sig_raw") or "") for _i, r, _f in mine))
            others = [w for w in [*_usual(s.words), *_unknown_in_list(s, how, loose)] if not _has(known, w, loose)
                      and not re.search(rf"\b(?:each|every|last|next|first|after|before) (?:\w+ )?{w}\b", s.plain)  # "with each levodopa dose"
                      and not _same_one(s.plain, w, names)]
            stopped = [r for _i, r, _f in mine if STOP in page.said_of(s, _name_words(r.get("name_raw")))]
            unsaid = stopped and not any(STOP in _claims(r) for _i, r, _f in mine) and id(s) not in shown[STATUS]
            dropped = [f for _i, r, _f in mine for f in sorted(_forms(s.words, _name_words(r.get("name_raw"))))
                       if len(mine) == 1 and f not in {_SAME_FORM.get(w, w) for k in ("name_raw", "dose_raw", "sig_raw") for w in _tokens(str(r.get(k) or ""))}]
            if id(s) not in {id(x) for _i, k, places in marked if k == NAME for x in places}:
                others += dropped  # a salt or a kind of release: tartrate, XL
            if others or unsaid or (missing and id(s) not in shown[NUMBER]):
                out.append((s, MEDICINE, ", ".join(dict.fromkeys([*others, *missing]))))
            continue
        if _is_medicine(s, said, allergies, read, headings_only, loose):
            out.append((s, MEDICINE, ""))
    return out


def _same_one(text: str, word: str, names: set[str]) -> bool:
    """Whether a line gives a medicine that was read and `word` as two names of one: "Coumadin (warfarin)"."""
    return any(re.search(rf"\b{a}\b[^,;()\d]{{0,20}}(?:\(|=|\bknown as:?)\s*{b}\b", text) for w in map(re.escape, names) for a, b in ((w, re.escape(word)), (re.escape(word), w)))


def _unknown_in_list(s: Segment, known: set[str], loose: bool) -> list[str]:
    """The names in "Medications: aspirin, Eliquis 5 mg" that nobody read, whatever they are. Elsewhere under the heading only
    one with a strength: the rest may be how to take it."""
    if s.kind != MEDICINE or s.text.rstrip().endswith("."):
        return []
    out, parts = [], re.split(r"[,;](?!\d)", s.text)
    bare = s.shown != s.text or all(len(_tokens(p)) == 1 for p in parts)
    for part in parts:
        words = _tokens(part)
        rest = [w for w in words if re.fullmatch(r"[^\W\d_]{4,}", w) and w not in _BESIDE_NAME and w not in _NO_NAME and w not in _A_SENTENCE]
        if rest and rest[0] == words[0] and not _ON_FROM.match(_plain(part.strip())) and not any(_has(known, w, loose) for w in rest) and (len(words) == 1 and bare or _strength(facts(part), True)):
            out.append(rest[0])
    return out


def _same_substance(printed: list[str], read: list[str], loose: bool) -> bool:
    """Whether the words printed name what was read: all the words of one are among the other's."""
    read = [w for w in read if len(w) > 2 and w not in _NO_NAME] or read
    names = [w for w in printed if not _REACTIONS.fullmatch(w)]
    return bool(read and names) and (all(_has(names, w, loose) for w in read) or all(_has(read, w, loose) for w in names))


def _allergic_to(text: str, listed: list[tuple[list[str], list[str]]], read: Read, loose: bool) -> str | bool:
    """What a sentence says after "allergic to" that wasn't read: True for all of it, "" for nothing. The first thing named
    counts whatever it is; after a comma or an "and", only a few words that say nothing else."""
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
        aside = len(every) > 3 or set(every) & (_A_SENTENCE | _NO_ALLERGY | {"a", "an", "in"}) or any(_REACTIONS.fullmatch(w) or _has(known, w, loose) for w in every)
        if words and not (named and aside):
            named.append((part.strip(), words))
    left = [part for part, words in named if not any(_same_substance(words, what, loose) for what, _rest in listed)]
    if not named:
        return not any(_same_substance(_tokens(text), what, loose) for what, _rest in listed)
    return True if left and len(left) == len(named) else ", ".join(left)


def _allergy_left(s: Segment, listed: list[tuple[list[str], list[str]]], loose: bool) -> str | bool:
    """What a line under an allergies heading names that wasn't read: True for all of it, "" for nothing. A reaction counts as
    read only with the allergy it is printed beside."""
    text = s.text.strip(" .")
    if allergy_words.says_none(text) or _ABOUT_PAPER.match(s.plain) or _ANYONE.search(s.plain):
        return ""
    if len(set(s.words) & _A_SENTENCE) >= 1 and len(s.words) > 6 and not _REACTIONS.search(s.plain) and not _ALLERGIC_TO.search(s.plain)\
            and not _usual(s.words) and "reaction to" not in s.plain and "avoided" not in s.words:
        return ""
    parts = []
    # What stands in brackets explains the name, "Latex (gloves)", unless it is a reaction or a medicine.
    text = re.sub(r"\(([^()]*)\)", lambda m: f",{m[1]}," if _REACTIONS.search(_plain(m[1])) or _usual(_tokens(m[1])) else ",", text)
    for part in re.split(r"[,;•|:()]| {2,}| - |\band\b|\bund\b", text):
        if _NOT_ALLERGIC.search(_plain(part)) and _ALLERGIC_TO.search(_plain(part)):  # "no known allergies to latex, penicillin"
            return ""
        words = [w for w in _tokens(part) if len(w) > 2 and w not in _NO_NAME and not w.isdigit()]
        if words and not _NOT_ALLERGIC.search(_plain(part)) and not allergy_words.says_none(part.strip()):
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
    if not listed and headings_only or _ABOUT_PAPER.match(s.plain) or allergy_words.says_none(s.text):
        return False
    names = [w for w in s.words if re.search(r"[a-z]{3}", w) and w not in _BESIDE_NAME and w not in _NO_NAME and w not in _A_SENTENCE]
    if not names or set(s.words) <= _IN_HEADING | _BESIDE_NAME | _OF_MEDICINES:
        return False
    strength, usual = _strength(s.facts, listed), _usual(s.words)
    if not listed and not usual and _NOT_TAKEN.search(s.plain):
        return False
    if not listed and any(all(_has(row, w, loose) for w in (usual or names[:2])) for row in (*said, allergies)):
        return False
    if strength:
        return True
    if usual:
        return not family.names_relative(s.text) and not any(set(s.words) <= set(_tokens(t)) for t in read.follow_ups)
    if not listed or ":" in s.text or _PLACE.search(s.plain) or set(s.words) & _A_SENTENCE or s.text.rstrip().endswith("."):
        return False
    return len(names) <= 4 and len(s.words) <= 8 and s.text[:1].isalnum() and not s.text[:1].isdigit()


# ---- a document ------------------------------------------------------------------------------


def _printed(words: list[Word]) -> list[Line]:
    """The printed rows, a wide gap between two words kept as two spaces. Lists side by side under two headings are taken
    one after the other."""
    found = rows(words)
    tops = [min(w.box[1] for w in r) for r in found]
    apart = [b - a for a, b in zip(tops, tops[1:]) if b > a]
    usual = statistics.median(apart) if apart else 1.0
    out: list[Line] = []
    columns: list[float] = []
    beside: list[list[Line]] = []

    def flush() -> None:
        nonlocal columns, beside
        for lines in beside:
            out.extend(lines)
        columns, beside = [], []

    for n, row in enumerate(found):
        step = (tops[n] - tops[n - 1]) / usual if n else 1.0
        cells: list[list[Word]] = [[row[0]]]
        for a, b in zip(row, row[1:]):
            wide = b.box[0] - a.box[2] > 0.8 * (b.box[3] - b.box[1])
            cells.append([b]) if wide else cells[-1].append(b)
        texts = [" ".join(w.text for w in c) for c in cells]
        heads = [_heading(t, "") for t in texts]
        if len(cells) > 1 and all(heads) and len({h[0] for h in heads}) > 1 and not any(h[2].strip() for h in heads):
            flush()
            columns = [c[0].box[0] - 3 for c in cells]
            beside = [[Line(t, n, step)] for t in texts]
            continue
        if columns and any(w.box[0] < x < w.box[2] - 3 for w in row for x in columns[1:]):
            flush()
        if columns:
            for k, x in enumerate(columns):
                until = columns[k + 1] if k + 1 < len(columns) else float("inf")
                if part := [w.text for w in row if (w.box[0] >= x or not k) and w.box[0] < until]:
                    last = beside[k][-1]
                    beside[k].append(Line(" ".join(part), n, (tops[n] - tops[last.n]) / usual))
            continue
        out.append(Line("  ".join(texts), n, step))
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
                _texts(ex, "follow_ups", at))


def check_pages(ex: dict, words_by_page: dict[int, list[Word]], *, scans: Iterable[int] = (), hardly_read: Iterable[int] = (),
                headings_only: bool = False, scrub: Scrubber | None = None) -> Found:
    """The pages of a PDF or an image. `ex` is what was read, by table. `hardly_read` are scans the local engine made little of.
    A line is `{page, about, line, missing}`, or `{page, about}` alone when `scrub` masks anything on its rows."""
    out = Found()
    scans, hardly_read = set(scans), set(hardly_read)
    lines: list[dict] = []
    for n in sorted(words_by_page):
        words = words_by_page[n]
        read = _read(ex, lambda r: r.get("page") == n)
        names = [_name_words(r.get("name_raw")) for _i, r in read.meds]
        if not words or n in hardly_read:
            out.unchecked.append(n)
            continue
        page = Page(_printed(words), names, loose=n in scans)
        if n in scans and (unlike := sum(not all(page.prints(w) for w in name) for name in names)) >= 3 and 2 * unlike >= len(names):
            out.unchecked.append(n)  # the engine read the page's names otherwise, so it says nothing of the reader
            continue
        found = check_rows(page, read.meds)
        out.checks += [Check("med_mentions", i, n, kind) for i, kind, _places in found]
        left = lines_not_read(page, read, found, headings_only=headings_only)
        hidden = left_out._masked_rows([left_out._Row(r) for r in rows(words)], scrub) if scrub is not None and left else set()
        for s, about, missing in left:
            if hidden & set(s.lines):
                lines.append({"page": n, "about": about})
            else:
                lines.append({"page": n, "about": about, "line": " ".join(s.shown.split()), "missing": missing})
    out.lines = left_out.masked_again(lines, scrub) if scrub is not None and lines else lines
    return out


def check_text(ex: dict, lines: list[str], *, headings_only: bool = False, scrub: Scrubber | None = None) -> Found:
    """The same for a text document, whose rows cite lines. `lines` are masked already. A line that wasn't read has `at_line`
    and no page."""
    from diagnoser.textdoc import _MARKS

    out = Found()
    read = _read(ex, lambda r: True)
    step, printed = 1.0, []
    for n, text in enumerate(lines, 1):
        text = " ".join(_MARKS.sub("  ", text).split(" ")).strip()
        if not text:
            step += 1
            continue
        printed.append(Line(text, n, step))
        step = 1.0
    page = Page(printed, [_name_words(r.get("name_raw")) for _i, r in read.meds])
    found = check_rows(page, read.meds)
    out.checks = [Check("med_mentions", i, 0, kind, line=ex["med_mentions"][i].get("line")) for i, kind, _places in found]
    for s, about, missing in lines_not_read(page, read, found, headings_only=headings_only):
        out.lines.append({"page": None, "at_line": s.lines[0], "about": about, "line": " ".join(s.shown.split()), "missing": missing})
    out.lines = left_out.masked_again(out.lines, scrub) if scrub is not None and out.lines else out.lines
    return out


def pages_only(lines: list[dict]) -> list[dict]:
    """What stays of the lines once a person verified the document: where each stood and what it was about, not its text."""
    return [{k: found[k] for k in left_out.WHERE if k in found} for found in lines if isinstance(found, dict)]
