"""The dose a record's text states, for comparing it with the medication log (reconcile.py).

`read` gives None when the text holds no amount, else one dose per unit the
text gives it in: "1 tablet (20 mg)" is 1 tablet and 20 mg. A text that can be
read two ways states nothing in that unit, so it matches no log entry and the
owner sees it: a question too many is better than a difference accepted.

- **Counts:** "2 x 20 mg", "20 mg x2", "2 tablets (20 mg each)", "1/2 of a
  20 mg tablet" and "20 mg, 2 tablets" are the product. "2 tablets (20 mg)" is
  unclear: each, or together.
- **Strengths per something:** "20 mg/5 mL" and "90 mcg/puff" are a dose only
  with the amount taken: "10 mL (20 mg/5 mL)" is 10 mL and 40 mg.
- **Several amounts:** "10-20 mg" is a range, and both ends match. A slash, or
  a second number over twice the first ("5-325 mg"), is a combination
  product: the first strength counts. "From 10 mg to 20 mg" after a word such
  as "increase" is 20 mg. A stated total wins, unless it may be the day's.
- **Times of day:** "1 AM, 2 PM", "6-6-8 units" and "50/25 mg AM/PM" may be
  several doses, so they are unclear.
- **How often and how long** ("2x daily", "for 10 days", "#30") is left out:
  only the amount is compared.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# A unit's base and factor, and its spellings. Other units compare as text. IU and units stay apart, except for the
# ingredients the owner names (`matches`, units_are_iu).
_STRENGTHS = {
    ("mg", 1.0): "mg mgs milligram milligrams", ("mg", 0.001): "mcg mcgs µg μg ug microgram micrograms",
    ("mg", 1000.0): "g gm gms gram grams", ("ml", 1.0): "ml mls cc milliliter milliliters millilitre millilitres",
    ("%", 1.0): "%", ("iu", 1.0): "iu", ("unit", 1.0): "u unit units", ("meq", 1.0): "meq", ("mmol", 1.0): "mmol",
    ("tsp", 1.0): "tsp tsps teaspoon teaspoons", ("tbsp", 1.0): "tbsp tbsps tablespoon tablespoons",
}
_FORMS = {
    "tablet": "tab tabs tablet tablets", "capsule": "cap caps capsule capsules", "pill": "pill pills", "caplet": "caplet caplets",
    "softgel": "softgel softgels", "lozenge": "lozenge lozenges", "puff": "puff puffs", "inhalation": "inhalation inhalations",
    "actuation": "act actuation actuations", "spray": "spray sprays", "drop": "drop drops", "patch": "patch patches",
    "suppository": "suppository suppositories", "packet": "packet packets", "scoop": "scoop scoops",
    "application": "application applications", "injection": "injection injections", "vial": "vial vials", "pen": "pen pens",
    "syringe": "syringe syringes",
}
# spelling -> (base unit, factor, kind)
_UNITS = {w: (base, f, "strength") for (base, f), words in _STRENGTHS.items() for w in words.split()} | {
    w: (form, 1.0, "form") for form, words in _FORMS.items() for w in words.split()}
_WORD = r"[^\W\d_]+"
_STRENGTH = "(?:%|(?:" + "|".join(w for w, u in _UNITS.items() if u[2] == "strength" and w != "%") + r")(?![^\W\d_]))"
_FORM = "(?:" + "|".join(w for w, u in _UNITS.items() if u[2] == "form") + r")(?![^\W\d_])"

_N = r"\d+(?:\.\d+)?"
_SPAN = rf"{_N}(?:\s*(?:-|to|or)\s*{_N})?"
_TIME = r"(?:times?|min(?:ute)?s?|h(?:(?:ou)?rs?)?|d(?:ays?)?|w(?:ee)?ks?|mos?|months?|y(?:ea)?rs?|refills?)(?![^\W\d_])"
_CLOCK = r"\d{1,2}(?::\d\d)?\s*[ap]\.?m\b"
_OFTEN = r"(?:(?:/|\b(?:an?|per|each|every)\b)\s*(?:d|day|night|wk|week|month)|daily|nightly|weekly|monthly|bid|tid|qid)(?![^\W\d_])"
_NOISE = [re.compile(p) for p in (
    rf"{_SPAN}\s*x\s*(?:{_OFTEN}|day\b|week\b)",  # "2x daily"
    rf"(?:/|\bper\b)\s*(?:{_N}\s*)?(?:dose\b|{_TIME})",  # "mcg/24 h"
    rf"(?:\b(?:x|for|in|at|after|over)\s+)*{_SPAN}\s*-?\s*{_TIME}",  # "x 10 days", "every 4-6 hours"
    r"\b\d{1,2}:\d\d(?:\s*[ap]\.?m\b)?",  # "8:00 am"
    rf"(?:\bat|@)\s*{_CLOCK}(?:[\s,&]*(?:and\s+)?{_CLOCK})*",  # "at 8 am and 8 pm", but "1 am 2 pm" may be tablets
    rf"\b(?:x|for)\s*{_SPAN}\s*nights?\b",
    rf"\b(?:type|stage|grade|class)\s+{_SPAN}\b(?![./-])",  # "for type 2 diabetes", "class 2 to 3"
    rf"(?:#(?!\s*\d\b)|\b(?:disp|dispense|qty|quantity|refills?)\b)[\s:.#]*{_N}(?![\d.])"
    rf"(?:\s*ml\b|(?!\s*-?\s*{_STRENGTH})(?:\s*{_FORM})?)",  # "#30", "disp 100 mL"
    rf"\(\s*{_N}\s*ml\s*\)(?=\s*(?:\w+\s+)?(?:pen|vial|syringe|cartridge|bottle|injector)\b)",  # "100 units/mL (3 mL) pen"
    rf"\bin\s+{_SPAN}\s*(?:oz|ounces?|cups?|glass(?:es)?)\b",  # "17 g in 8 oz of water"
)]
_TWICE = re.compile(rf"\bx\s*(?!1\b){_N}\s*{_OFTEN}")  # "20 mg x2 daily": twice, or two together
_PARTS = re.compile(r"\bq?(?:[ap]\.?m\b|hs\b)|\b(?:morning|breakfast|noon|lunch|midday|afternoon|evening|dinner|supper|night|bedtime|days?\s*/\s*(?=night))")
_WHOLE = rf"{_N}\s*-?\s*{_STRENGTH}"
_TOTAL = re.compile(rf"({_WHOLE})\s*(?:in\s+)?total\b|\btotal\b(?:\s+(?:daily\s+)?dose)?(?:\s+of)?[\s:=]*({_WHOLE})")
_ONE_DOSE = re.compile(rf"{_N}\s*(?:{_FORM}|ml)\s*\($")  # "2 tablets (40 mg total) twice daily": the total of one dose
_BARE = re.compile(rf"(?:[\W\d]|\b(?:take|by|mouth|po|orally|each|of|x|dose|{_STRENGTH}|{_FORM})\b)*")  # no word on how often
_CHANGE = r"(?:increas|decreas|reduc|rais|lower|chang|adjust|switch|titrat|taper)\w*"
_FROM_TO = re.compile(rf"\b{_CHANGE}[^\d;]*?\bfrom\s+{_N}(?:\s*-?\s*(?:{_STRENGTH}|{_FORM}))?\s+to\s+(?=\d)")
_TABLETS = re.compile(rf"(?<![\d.,/-])([1-8])\s*-\s*({_N})\s*-?\s*{_STRENGTH}\s*-?\s*({_FORM})")
_PRODUCT = re.compile(rf"{_WHOLE}[^\d;]*?\b{_FORM}\W*take\s+(?={_WHOLE})")  # "500 mg tablet Take 1000 mg"
_LATER = re.compile(r"\b(?:after|next|if|may|can|consider|plan|will)\b")
# Not the dose taken now, or not one dose; and, with several amounts, doses that may differ.
_NOT_A_DOSE = re.compile(rf"\b(?:from\s+\d|was\b|were\b|previous|former|max|exceed|divided\b|split\b|{_CHANGE}\s+by\b)|"
                         r"\b(?:old\b|stop|discontinu|d/c\b|dc'?d?\b|held\b|hold\b|no\s+longer|times\s+\d)|"
                         r"\b(?:(?:twice|times)\s+the\b(?!\s+day)|tdd\b|tt\b|doubl|quadrupl|tripl|couple|pair|several|few\b|halv|quarters|thirds?\b|eighths?\b|[2-9]\s+half)|"
                         rf"\b(?:ii+|viii?|i?ss)\b|\b(?:iv|vi?|x)\s+{_FORM}|{_FORM}\s+(?:iv|vi?)\b|"  # "ii tabs"
                         r"\b(?:eleven|twelve|\w+teen|(?:twen|thir|for|fif|six|seven|eigh|nine)ty|hundred|thousand)\b")  # "twenty-five"
_VARIES = re.compile(rf"\b(?:{_CHANGE}|alternat\w*|then|instead|up\s+to|plus)\b|\+")
_TOKEN = re.compile(rf"({_N})(?:\s*-?\s*(?!(?:x|to|of|or|and|per|an?|the|total|each)\b)({_WORD}|%))?")
_EACH = re.compile(rf"\W*(?:{_FORM}\W+)?(?:each|apiece)\b(?!\s+(?:day|morn|even|night|week|month|meal|time|nostril|eye|ear|side|dose))")
_DIGITS = {w: str(i) for i, w in enumerate("one two three four five six seven eight nine ten".split(), 1)}


class _Unclear(Exception):
    """The text can be read two ways."""


@dataclass
class _Amount:
    at: int
    end: int
    numbers: tuple[float, ...]  # one, or the two ends of a range
    unit: str | None
    factor: float
    kind: str  # "strength", "form", "other" (a word that isn't a known unit) or "" (no unit)
    joined: bool = False
    per: tuple[float, str] | None = None  # "/5 mL"
    times: tuple[float, ...] | None = None  # "2 x"

    @property
    def values(self) -> tuple[float, ...]:
        return tuple(round(n * self.factor, 9) for n in self.numbers)


def _plain(text: str) -> str:
    """The text in lower case, with every number as plain digits and a decimal point."""
    t = re.sub(r"\s+", " ", re.sub(r"[‐‑‒–—−]", "-", text.casefold()).replace("×", "x").replace("&", " and "))
    t = re.sub(r"[¼½¾⅐-⅞]", lambda m: f" {unicodedata.normalize('NFKC', m[0])} ", t).replace("\u2044", "/").replace("\u2215", "/")
    t = re.sub(r"(?<![\d.,])[1-9]\d{0,2}(?:,\d{3})+(?!\d)", lambda m: m[0].replace(",", ""), t)  # 1,000
    t = re.sub(r"(?<![\w.])[1-9]\d{0,2}(?: \d{3})* 000(?!\d)", lambda m: m[0].replace(" ", ""), t)  # 1 000
    if re.search(rf"(?<![\w.,/-])\d{{1,3}} \d{{3}}(?!\d)(?! ?-? ?{_STRENGTH} ?-? ?{_FORM})", t):
        raise _Unclear  # "1 500 mg": 1500 mg, or 500 mg once
    t = re.sub(r"(?<=\d),(?=\d)", ".", t)  # 20,5
    t = re.sub(r"(?<![\w.])\.(?=\d)", "0.", t)  # .5
    t = re.sub(r"(?<=[^\W\d_])\.(?=\d)", " ", t)  # Tab.20
    t = re.sub(rf"\b(?:{'|'.join(list(_DIGITS)[1:])})(?=\s+half\b)", "2", t)
    if re.search(rf"\b[2-9]\s+half\b|\b(?:{'|'.join(_DIGITS)})\s+[1-7]/[2-8]\b", t):
        raise _Unclear  # "two half tablets"
    if any(int(m[1]) <= float(m[2]) <= 2 * int(m[1]) or (float(m[2]) < int(m[1]) and (m[3].endswith("s") or " - " in m[0]))
           for m in _TABLETS.finditer(t)):
        raise _Unclear  # "4-5 mg tabs", "6 - 2.5 mg tablets": tablet count or range
    t = re.sub(r"\b(?:(?:one|a|1)[\s-]+)?(half|quarter)\b(?:\s+an?\b)?", lambda m: " 1/2 " if m[1] == "half" else " 1/4 ", t)
    t = re.sub(rf"(?<!-)\b({'|'.join(_DIGITS)})\b", lambda m: _DIGITS[m[1]], t)
    t = re.sub(r"\b(\d+)\s*\(\s*\1\s*\)", r"\1", t)  # two (2) tablets
    t = re.sub(r"(?<![\d./])(?:(\d)(?:\s+(?:and\s+)?|-))?([1-7])/([2-8])(?![\d./])" + rf"(?!\s*-?\s*(?!(?:mls?|tsps?|tbsps?|teaspoons?|tablespoons?)\b){_STRENGTH})",
               lambda m: str(int(m[1] or 0) + int(m[2]) / int(m[3])) if m[2] < m[3] else m[0], t)  # 1 1/2 tablets
    t = re.sub(r"\b(?:[bdkt]-?\d{1,2}|(?:co-?)?q-?10|omega[\s-]?[369](?:-[369])*|u[\s-]?[1-5]00|70/30|75/25|50/50)\b"
               rf"(?!\s*-?\s*{_STRENGTH})", " ", t)  # a name: vitamin B12, insulin U-100
    t = re.sub(rf"\(\s*{_N}\s*(?:mc?g\s*)?base\s*\)", " ", t)  # "108 (90 base) mcg"
    t = re.sub(r"(\d\s*(?:mg|mcg|g|ml))x(?=\s*\d)", r"\1 x ", t)  # 20mgx2
    return re.sub(r"(?<=[^\W\d_])(?=\d)", " ", re.sub(r"\*(?=\s*\d)", " x ", t))


def _tokens(t: str) -> list[_Amount]:
    out = []
    for m in _TOKEN.finditer(t):
        unit, factor, kind = _UNITS.get(m[2], (m[2], 1.0, "other" if m[2] else ""))
        out.append(_Amount(m.start(), m.end(), (float(m[1]),), unit, factor, kind))
    return out


def _absorb(a: _Amount, gap: str, b: _Amount) -> bool:
    """Put b into a when the gap joins them: a range, a combination's strengths, or a strength per something."""
    if gap in ("/", "per", "in") and a.kind == "strength" and b.unit and b.unit != a.unit:
        if b.kind == "form" or b.unit == "ml":
            if a.per or a.unit == "ml":
                raise _Unclear
            a.per = (b.values[0], b.unit)
        elif b.kind != "strength" or gap != "/":
            raise _Unclear
        a.end = b.end  # "600 mg/400 IU": a combination
        return True
    if a.unit and b.unit and a.unit != b.unit:
        if gap in ("to", "per", "in"):
            raise _Unclear
        return False  # "1 tablet - 20 mg": two amounts
    bare = a.unit is None
    if gap in ("per", "in") or (not bare and (not b.unit or gap in ("to", "or"))):
        raise _Unclear  # "10 mg to 20 mg": a range, or a change
    factor = b.factor if bare else a.factor
    low, high = a.numbers[0] * factor, b.values[0]
    base = a.unit or b.unit
    is_range = gap != "/" and not a.joined and low < high <= (2 if base in ("mg", "%") else 4) * low and (bare or a.kind == "form")
    if is_range:
        a.numbers = (a.numbers[0], high / factor)
    elif gap in ("to", "or") or a.kind == "form" or len(a.numbers) > 1 or (a.joined and gap == "-" and not b.unit) or (
            b.kind == "strength" and base not in ("mg", "%")):
        raise _Unclear  # "1-1-2", "6-6-8 units": morning, noon and night
    elif bare and b.kind == "form" and not (gap == "-" and high > 4 * low):
        raise _Unclear
    elif bare and not a.joined and gap == "/" and b.kind == "strength" and low < high and b.numbers[0] <= 8 and high / b.factor % 1 == 0:
        raise _Unclear  # "1/2 mg": a half, or two strengths
    if bare and (is_range or b.kind != "form"):  # "5-325 tablet": 5 of an unnamed unit
        a.unit, a.factor, a.kind = b.unit, b.factor, b.kind
    a.end, a.joined = b.end, True
    return True


def _join(t: str, tokens: list[_Amount]) -> list[_Amount]:
    out: list[_Amount] = []
    for b in tokens:
        gap = t[out[-1].end:b.at].strip() if out else ""
        if not (gap in ("-", "/", "to", "or", "per", "in") and _absorb(out[-1], gap, b)):
            out.append(b)
    for i, a in enumerate(out):
        tail = t[a.end:out[i + 1].at if i + 1 < len(out) else len(t)]
        m = re.match(rf"\s*(/|per\b)\s*(?:an?\s+)?({_WORD})", tail)
        if m and a.kind == "strength":
            unit, _, kind = _UNITS.get(m[2], (m[2], 1.0, "other"))
            if (kind == "form" or unit == "ml") and not a.per and a.unit != "ml":
                a.per = (1.0, unit)
            elif m[1] == "/" or m[2] in ("kg", "lb", "m"):
                raise _Unclear
    return out


def _multiply(t: str, found: list[_Amount]) -> list[_Amount]:
    """Resolve "2 x 20 mg", "two 20 mg tablets", "2 tablets of 20 mg" and "20 mg x2" into `times`."""
    out: list[_Amount] = []
    for b in found:
        a = out[-1] if out else None
        gap = re.fullmatch(r"(x|of|)(?:\s+(?:an?|the))?", t[a.end:b.at].strip()) if a else None
        if not gap or (not gap[1] and a.unit):
            out.append(b)
        elif b.kind == "strength" and a.kind != "strength":
            if b.times or a.joined and len(a.numbers) == 1:
                raise _Unclear
            b.times = a.values
            form = re.match(rf"\s*-?\s*({_FORM})", t[b.end:])
            if a.kind:
                out.append(b)
            elif form:  # "two 20 mg tablets" is also 2 tablets
                a.unit, _, a.kind = _UNITS[form[1]]
                out.append(b)
            else:
                out[-1] = b
        elif a.kind == "strength" and gap[1] == "x" and b.kind != "strength" and not a.times and (b.kind != "other" or b.values == (1.0,)):
            a.times = b.values
            if b.kind == "form":
                out.append(b)
            else:
                a.end = b.end
        elif gap[1] == "of" and b.kind == "strength" and (b.per or b.unit == "%"):
            out.append(b)  # "5 mL of 20 mg/5 mL"
        else:
            raise _Unclear  # "3 x 1 tablet": three together, or three times
    return out


def _product(a: tuple[float, ...], b: tuple[float, ...], per: float = 1.0) -> tuple[float, ...]:
    if len(a) > 1 and len(b) > 1:
        raise _Unclear
    return tuple(round(x * y / per, 9) for x in a for y in b)


def _day_total(t: str, total: re.Match, whole: _Amount, tokens: list[_Amount]) -> bool:
    """A total that differs from the doses may be the day's: not when it follows a count, or nothing says how often."""
    if "daily" in total[0]:
        return True
    if _ONE_DOSE.search(t[:total.start()]):
        return any(a.unit == whole.unit for a in tokens)
    return not _BARE.fullmatch(t[:total.start()] + " " + t[total.end():])


def _readings(t: str, s: _Amount, found: list[_Amount], counts: list[_Amount]) -> tuple[tuple | None, set[tuple]] | None:
    """The likely reading of a strength (None: no likely one) and all of them, none when the amount taken isn't given.
    None when it only names a concentration."""
    v, tallies = s.values, {c.values for c in counts}
    if s.times:
        one = _product(v, s.times)
        return one, {one}
    if s.per:
        amount, unit = s.per
        taken = {o.values for o in found if o.unit == unit and not o.per}
        if len(taken) == 1:
            one = _product(v, taken.pop(), amount)
            return one, {one}
        if not taken and any(o.unit == s.unit and not o.per for o in found):
            return None
        alone = not taken and not tallies and (amount, unit) in ((1.0, "tablet"), (1.0, "capsule"))
        return None, {v} if alone else set()
    multiplied = any(o.times and o.unit == s.unit and o.at < s.at for o in found)  # "2 x 5 mg tablets, 10 mg"
    if not tallies or tallies == {(1.0,)} or s.unit == "%" or multiplied:
        return v, {v}
    if len(tallies) > 1:
        return None, set()
    many = _product(v, next(iter(tallies)))
    if _EACH.match(t[s.end:]):
        return many, {many}
    likely = s.at < counts[0].at and counts[0].kind == "form" and not re.search(r"[(\[=]\s*$", t[:counts[0].at])
    return many if likely else None, {v, many}


def _doses(t: str, found: list[_Amount]) -> list[tuple[tuple[float, ...], str | None]]:
    strengths = [a for a in found if a.kind == "strength"]
    forms = [a for a in found if a.kind == "form"]
    bare = [a for a in found if a.kind in ("", "other")]
    if not strengths:
        if len(bare) > 1:
            raise _Unclear
        strengths, bare = bare, []  # "20, take 1 tablet"
    counts = sorted(forms + bare, key=lambda a: a.at)
    read: dict[str | None, list[tuple[tuple | None, set[tuple]]]] = {}
    for a in found:  # in the text's order
        if a in strengths:
            got = _readings(t, a, found, counts)
            if got:
                read.setdefault(a.unit, []).append(got)
        elif a in forms:
            read.setdefault(a.unit, []).append((a.values, {a.values}))
    out = []
    for unit, got in read.items():
        common = set.intersection(*(g[1] for g in got))
        if not common and all(g[1] for g in got):
            raise _Unclear  # two doses
        likely = common & {g[0] for g in got}
        if len(common) == 1 or len(likely) == 1:
            out.append(((common if len(common) == 1 else likely).pop(), unit))
    return out


def read(text: str | None) -> list[tuple[tuple[float, ...], str | None]] | None:
    """One (amounts, unit) per unit the text gives its dose in, the unit in its base; a range has two amounts, either of
    which may match. Empty when the text is unclear, None when it holds no amount."""
    try:
        return _read(text or "")
    except _Unclear:
        return []


def _read(text: str) -> list[tuple[tuple[float, ...], str | None]] | None:
    if len(text) > 500:  # not a dose, and the patterns below get slow
        raise _Unclear
    whole_text = t = _plain(text)
    total = _TOTAL.search(t)
    if total:
        t = t[:total.start()] + " ; " + t[total.end():]
    moved = _FROM_TO.sub(" ", t)
    if _TWICE.search(whole_text) or _NOT_A_DOSE.search(moved) or (moved != t and _LATER.search(moved)):
        raise _Unclear
    parts = len(_PARTS.findall(moved))
    for noise in _NOISE:
        moved = noise.sub(" ; ", moved)
    t, taken = moved, None
    product = _PRODUCT.search(t)
    if product:  # the dose after "take" counts; the strength before it only to check a count: "take 10 mg (2 tablets)"
        t = _PRODUCT.sub(" ", t)
        if _tokens(moved[:product.start()]) or any(a.kind == "form" for a in _tokens(t)):
            t, taken = moved, _tokens(moved[product.end():])[0]
    tokens = _tokens(t)
    if len(tokens) > 1 and _VARIES.search(t):
        raise _Unclear
    if not tokens and not total:
        return None
    if any(0 in a.numbers for a in tokens):
        raise _Unclear  # a misread number, or "1-0-1"
    joined = _join(t, tokens)
    if parts > 1 and any(a.joined for a in joined):
        raise _Unclear  # "50/25 mg am/pm"
    out = _doses(t, _multiply(t, joined))
    if taken and (taken.values, taken.unit) not in out:
        raise _Unclear
    if total:
        (whole,) = _tokens(total[1] or total[2])
        said = (whole.values, whole.unit)
        if said in out or _day_total(whole_text, total, whole, tokens):
            return [d for d in out if d == said or d[1] != whole.unit]
        out = [said, *(d for d in out if d[1] != whole.unit)]
    return out


def matches(stated: list[tuple[tuple[float, ...], str | None]], amount: float, unit: str | None, units_are_iu: bool = False) -> bool:
    """A stated dose is the log's: an equal amount, and the same unit when both give one. Any amount would match a log
    entry without a unit, so there only the first is compared. `units_are_iu` counts units and IU as one unit: the
    owner names the ingredients for which they are (reconcile.py)."""
    unit = (unit or "").casefold().strip(" .") or None
    base, factor, _ = _UNITS.get(unit, (unit, 1.0, ""))

    def same(u):
        return "iu" if units_are_iu and u == "unit" else u

    return any(abs(v - amount * factor) < 1e-9 * max(1.0, abs(v)) and (not u or not base or same(u) == same(base))
               for values, u in (stated if base else stated[:1]) for v in values)


# ---- a strength in a name, and what a text says outright (the page's questions) --------------------------------------

_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?"
_IN_NAME = re.compile(rf"(?<![\w.,/-])(?P<n>{_NUM})(?P<more>(?:\s*[/-]\s*(?:{_NUM}))*)\s*-?\s*(?P<unit>{_STRENGTH})"
                      rf"(?P<per>\s*(?:/|per\b)\s*(?:(?:{_NUM})\s*)?[^\W\d_]+)?", re.IGNORECASE)
_BARE_IN_NAME = re.compile(rf"([^\W\d_]{{5,}})\s+(?P<n>{_NUM})", re.IGNORECASE)
# "Omega 3" and "Prevnar 20" are names, not 3 or 20 of something: products, vaccines above all, told apart by a number.
_NUMBERED = frozenset({
    "omega", "tylenol", "vitamin", "factor", "coenzyme", "ubiquinol", "lactobacillus", "polysorbate",
    "prevnar", "prevenar", "pneumovax", "vaxneuvance", "capvaxive", "synflorix", "pneumococcal", "gardasil", "cervarix", "silgard",
    "humulin", "novolin", "humalog", "novolog", "fluzone", "boostrix", "centrum",
    "papillomavirus", "meningococcal", "vaccine", "valent", "conjugate", "polysaccharide", "strain", "serotype", "interferon", "interleukin",
})


def split_name(name: str) -> tuple[str, str, str]:
    """(the name without its strength, the amount, the unit) of a medicine's name: "Famotidine 20 mg tablet" is
    ("Famotidine", "20", "mg"), "lisinopril 10" ("lisinopril", "10", ""). The amount is empty when the strength can't be
    one dose as it stands (a combination's "5/325 mg", "100 units/mL", "1%"), and the name comes back whole when it holds
    none. What it gives is only ever offered to the person, or used to tell which entry a name means."""
    text = " ".join(name.split())
    found = list(_IN_NAME.finditer(text))
    if found:
        rest = _IN_NAME.sub(" ", text)
        rest = re.sub(rf"(?:[\s,(]+{_FORM})+[\s,)]*$", "", rest, flags=re.IGNORECASE)
        rest = " ".join(re.sub(r"\(\s*\)", " ", rest).split()).strip(" ,-/")
        if not re.search(r"[^\W\d_]", rest):
            return text, "", ""
        m = found[0]
        plain = len(found) == 1 and not m["more"] and not m["per"] and m["unit"] != "%"
        return rest, _number(m["n"]) if plain else "", m["unit"] if plain else ""
    bare = _BARE_IN_NAME.fullmatch(text)
    if bare and bare[1].casefold() not in _NUMBERED:
        return bare[1], _number(bare["n"]), ""
    return text, "", ""


def base_unit(unit: str | None) -> str | None:
    """A log entry's unit as `read` gives one: "mcg" and "g" are both "mg"; None when it has none."""
    unit = (unit or "").casefold().strip(" .") or None
    return _UNITS.get(unit, (unit,))[0]


def _number(text: str) -> str:
    """A printed number as the dose field takes it: "1,000" is 1000, "2,5" is 2.5."""
    return text.replace(",", "") if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", text) else text.replace(",", ".")


# "5/325 mg", "50 mg/1000 mg", "160-800 mg": a combination's strengths, or a range. A strength per volume ("20 mg/5 mL") isn't one.
_SEVERAL = re.compile(rf"(?:{_NUM})\s*-?\s*(?:{_STRENGTH})?\s*(?:[/+-]|\band\b|\bwith\b)\s*(?:{_NUM})\s*-?\s*(?!mls?\b|cc\b){_STRENGTH}", re.IGNORECASE)


def stated(dose: str | None, sig: str | None = None) -> tuple[str, str]:
    """(amount, unit) of the one dose a record states outright, else ("", ""): a range, two amounts, a combination's strengths
    ("5/325 mg"), or directions that make it another amount ("500 mg", "take 2 tablets") are left for the person to fill in."""
    got = read(dose)
    if not got or _SEVERAL.search(re.sub(r"[\u2010-\u2015\u2212]", "-", dose or "").replace("\u2044", "/").replace("\u2215", "/")):
        return "", ""
    both = read(f"{dose}, {sig}") if sig else got
    strengths = [d for d in got if d[1] in {base for base, _f in _STRENGTHS}]
    if len(strengths) > 1 or (not strengths and len(got) > 1):
        return "", ""
    values, unit = strengths[0] if strengths else got[0]
    if len(values) != 1 or not both or (values, unit) not in both:
        return "", ""
    for m in _IN_NAME.finditer(dose or ""):  # as printed: "88 mcg", not 0.088 mg
        base, factor, _kind = _UNITS[m["unit"].casefold()]
        if not m["more"] and base == unit and abs(float(_number(m["n"])) * factor - values[0]) < 1e-9 * max(1.0, values[0]):
            return _number(m["n"]), m["unit"]
    if unit in {base for base, _f in _STRENGTHS} or re.search(rf"(?:{_NUM})\s*[/-]\s*(?:{_NUM})", dose or "") and unit is None:
        return "", ""  # worked out ("500 mg, two tablets"), or one of several ("875-125"): not what it says
    return f"{values[0]:.10g}", unit or ""


_COUNTS = {1: r"once|(?:1|one)\s+times?", 2: r"twice|(?:2|two)\s+times", 3: r"(?:3|three)\s+times|thrice", 4: r"(?:4|four)\s+times"}
_A_DAY = r"\s*(?:a|per|each|every|/)?\s*(?:day|daily)\b"
_SAID = [(re.compile(rf"\b(?:{words}){_A_DAY}"), {"per_day": n}) for n, words in _COUNTS.items()] + [
    (re.compile(p), f) for p, f in (
        (r"\bb\.?i\.?d\b\.?", {"per_day": 2}), (r"\bt\.?i\.?d\b\.?", {"per_day": 3}), (r"\bq\.?i\.?d\b\.?", {"per_day": 4}),
        (r"\bevery\s+other\s+day\b", {"every_days": 2}), (r"\bonce\s+(?:a|per|each|every)?\s*week(?:ly)?\b", {"every_days": 7}),
        (r"\bas\s+needed\b|\bp\.?r\.?n\b\.?", {"prn": True}))]
_RATE = [(re.compile(r"(?<![\w./-])([1-6])\s*(?:x|times)\s*(?:/|a|per|each|every)?\s*(?:day|daily)\b"), int),
         (re.compile(r"\b(?:every|q)\s*(4|6|8|12|24)\s*-?\s*(?:hours?|hrs?|h)\b"), lambda n: 24 // int(n))]


def rate(*texts: str | None) -> int | None:
    """How many times a day a text likely means ("every 12 hours", "2x daily") where `often` leaves it unsaid. Only good for
    asking: never filled in."""
    t = " ; ".join(re.sub(r"[\u2010-\u2015\u2212]", "-", x.casefold()) for x in texts if x)
    found = {to(m[1]) for pattern, to in _RATE for m in pattern.finditer(t)}
    return found.pop() if len(found) == 1 else None


# What may stand beside those words without changing them. Anything else ("not more than", "1-", "or", "for 10 days") leaves
# how often unsaid: a list of what is harmless can't miss a wording nobody thought of, as a list of what isn't would.
_AMOUNT_TAKEN = re.compile(rf"(?<![\w./-]){_SPAN}\s*-?\s*(?:{_STRENGTH}|{_FORM})|\b(?:one|two|three|four|half|an?)\s+(?:an?\s+)?{_FORM}")
_BESIDE = re.compile(r"\b(?:at\s+(?:bedtime|night|mealtimes?)|in\s+the\s+(?:morning|evening|afternoon)|by\s+mouth|with(?:\s+a)?\s+(?:food|meals?|water|breakfast|dinner|lunch)|"
                     r"(?:before|after)\s+(?:food|meals?|breakfast|dinner|lunch|bed)|take|takes|taking|taken|po|oral|orally|tablets?|capsules?|"
                     r"for\s+(?:high\s+)?(?:pain|sleep|nausea|heartburn|anxiety|allergies|cholesterol|diabetes|blood\s+(?:pressure|sugar)|reflux|itching|headaches?|fever))\b"
                     r"|\bw/\s*(?:food|meals?)\b")


def often(*texts: str | None) -> dict | None:
    """How often a record says it is taken, as the log stores it, when it says so outright and only one way; else None.
    A bare "daily", "every 8 hours", "1-2 times a day" or "not more than twice a day" says nothing here: none is guessed at."""
    t = " ; ".join(re.sub(r"[\u2010-\u2015\u2212]", "-", x.casefold()) for x in texts if x)
    found: list[dict] = []
    for pattern, freq in _SAID:
        t, n = pattern.subn(" ", t)
        if n and freq not in found:
            found.append(freq)
    if len(found) != 1:
        return None
    rest = _BESIDE.sub(" ", _AMOUNT_TAKEN.sub(" ", t))
    return None if re.search(r"[^\s.,;:()]", rest) else found[0]
