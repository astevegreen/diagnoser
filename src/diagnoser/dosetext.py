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
  a second number over four times the first ("5-325 mg"), is a combination
  product: the first strength counts. "From 10 mg to 20 mg" after a word such
  as "increase" is 20 mg. A stated total wins, unless it may be the day's.
- **How often and how long** ("2x daily", "for 10 days", "#30") is left out:
  only the amount is compared.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# A unit's base and factor, and its spellings. Other units compare as text. IU and units stay apart: the owner's call.
_STRENGTHS = {
    ("mg", 1.0): "mg mgs milligram milligrams", ("mg", 0.001): "mcg mcgs µg μg ug microgram micrograms",
    ("mg", 1000.0): "g gm gms gram grams", ("ml", 1.0): "ml mls cc milliliter milliliters millilitre millilitres",
    ("%", 1.0): "%", ("iu", 1.0): "iu", ("unit", 1.0): "unit units", ("meq", 1.0): "meq", ("mmol", 1.0): "mmol",
}
_FORMS = {
    "tablet": "tab tabs tablet tablets", "capsule": "cap caps capsule capsules", "pill": "pill pills", "caplet": "caplet caplets",
    "softgel": "softgel softgels", "lozenge": "lozenge lozenges", "puff": "puff puffs", "inhalation": "inhalation inhalations",
    "actuation": "actuation actuations", "spray": "spray sprays", "drop": "drop drops", "patch": "patch patches",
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
_TIME = r"(?:times?|min(?:ute)?s?|h(?:(?:ou)?rs?)?|d(?:ays?)?|w(?:ee)?ks?|mos?|months?|y(?:ea)?rs?|nights?|[ap]\.?m|refills?)(?![^\W\d_])"
_OFTEN = r"(?:(?:/|\b(?:an?|per|each|every)\b)\s*(?:d|day|night|wk|week|month)|daily|nightly|weekly|monthly|bid|tid|qid)(?![^\W\d_])"
_NOISE = [re.compile(p) for p in (
    rf"{_SPAN}\s*x\s*(?:{_OFTEN}|day\b|week\b)",  # "2x daily"
    rf"(?:/|\bper\b)\s*(?:{_N}\s*)?(?:dose\b|{_TIME})",  # "mcg/24 h"
    rf"(?:\b(?:x|for|in|at|after|over)\s+)*{_SPAN}\s*-?\s*{_TIME}",  # "x 10 days", "every 4-6 hours"
    rf"(?:#|\b(?:disp|dispense|qty|quantity|refills?)\b)[\s:.#]*{_N}(?![\d.])(?!\s*-?\s*{_STRENGTH})(?:\s*{_FORM})?",  # "#30"
    rf"\bin\s+{_SPAN}\s*(?:oz|ounces?|cups?|glass(?:es)?)\b",  # "17 g in 8 oz of water"
)]
_TWICE = re.compile(rf"\bx\s*(?!1\b){_N}\s*{_OFTEN}")  # "20 mg x2 daily": twice, or two together
_MANY = re.compile(r"\b(?:twice|thrice|[btq]\.?i\.?d|[2-9]\s*(?:x|times)|(?:every|q)\s*\d+(?:\s*-\s*\d+)?\s*h)")
_AMOUNT = rf"{_N}(?:\s*-?\s*(?:{_STRENGTH}|{_FORM}))?"
_TOTAL = re.compile(rf"({_AMOUNT})\s*(?:in\s+)?total\b|\btotal\b(?:\s+(?:daily\s+)?dose)?(?:\s+of)?[\s:=]*({_AMOUNT})")
_ONE_DOSE = re.compile(rf"{_FORM}\s*\($")  # "2 tablets (40 mg total) twice daily": the total of one dose
_CHANGE = r"(?:increas|decreas|reduc|rais|lower|chang|adjust|switch|titrat|taper)\w*"
_FROM_TO = re.compile(rf"\b{_CHANGE}[^\d;]*?\bfrom\s+{_AMOUNT}\s+to\s+(?=\d)")
_LATER = re.compile(r"\b(?:after|next|if|may|can|consider|plan|will)\b")
# Not the dose taken now, or not one dose; and, with several amounts, doses that may differ.
_NOT_A_DOSE = re.compile(rf"\b(?:from\s+\d|was\b|were\b|previous|former|max|exceed|divided\b|split\b|{_CHANGE}\s+by\b)|"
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
    t = re.sub(r"[‐‑‒–—−]", "-", text.casefold()).replace("×", "x")
    for sign, fraction in (("½", "1/2"), ("¼", "1/4"), ("¾", "3/4"), ("⅓", "1/3"), ("⅔", "2/3")):
        t = t.replace(sign, f" {fraction} ")
    t = re.sub(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?!\d)", lambda m: m[0].replace(",", ""), t)  # 1,000
    t = re.sub(r"(?<=\d),(?=\d)", ".", t)  # 20,5
    t = re.sub(r"(?<![\w.])\.(?=\d)", "0.", t)  # .5
    t = re.sub(r"(?<=[^\W\d_])\.(?=\d)", " ", t)  # Tab.20
    t = re.sub(r"\b(?:(?:one|a)[\s-]+)?(half|quarter)\b(?:\s+an?\b)?", lambda m: " 1/2 " if m[1] == "half" else " 1/4 ", t)
    t = re.sub(rf"(?<!-)\b({'|'.join(_DIGITS)})\b", lambda m: _DIGITS[m[1]], t)
    t = re.sub(r"\b(\d+)\s*\(\s*\1\s*\)", r"\1", t)  # two (2) tablets
    t = re.sub(r"(?<![\d./])(?:(\d)(?:\s+(?:and\s+)?|-))?([1-7])/([2-8])(?![\d./])" + rf"(?!\s*-?\s*{_STRENGTH})",
               lambda m: str(int(m[1] or 0) + int(m[2]) / int(m[3])) if m[2] < m[3] else m[0], t)  # 1 1/2 tablets
    t = re.sub(r"\b(?:[bdkt]-?\d{1,2}|(?:co-?)?q-?10|omega[\s-]?[369](?:-[369])*)\b" + rf"(?!\s*-?\s*{_STRENGTH})", " ", t)  # a name: vitamin B12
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
    is_range = gap != "/" and not a.joined and low < high <= 4 * low and (bare or a.kind == "form")
    if is_range:
        a.numbers = (a.numbers[0], high / factor)
    elif gap in ("to", "or") or a.kind == "form" or len(a.numbers) > 1 or (a.joined and gap == "-" and not b.unit):
        raise _Unclear  # "1-0-1": morning, noon and night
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
    if not tallies or tallies == {(1.0,)} or s.unit == "%":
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
    t = _plain(text or "")
    unclear = bool(_TWICE.search(t))
    total = _TOTAL.search(t)
    if total:
        daily = "daily" in total[0] or re.match(rf"\s*(?:dose\s*)?{_OFTEN}", t[total.end():]) or t[:total.start()].rstrip().endswith("daily")
        day_total = bool(daily or (_MANY.search(t) and not _ONE_DOSE.search(t[:total.start()])))
        t = t[:total.start()] + " ; " + t[total.end():]
    moved = _FROM_TO.sub(" ", t)
    unclear |= moved != t and bool(_LATER.search(moved))
    for noise in _NOISE:
        moved = noise.sub(" ; ", moved)
    t = moved
    tokens = _tokens(t)
    if unclear or _NOT_A_DOSE.search(t) or (len(tokens) > 1 and _VARIES.search(t)):
        return []
    if not tokens and not total:
        return None
    try:
        out = _doses(t, _multiply(t, _join(t, tokens)))
    except _Unclear:
        return []
    if total:
        (whole,) = _tokens(total[1] or total[2])
        said = (whole.values, whole.unit)
        if said in out or (day_total and out):  # the day's total, not one dose's: it can only agree
            return [d for d in out if d == said or d[1] != whole.unit]
        out = [said, *(d for d in out if d[1] != whole.unit)]
    return out


def matches(stated: list[tuple[tuple[float, ...], str | None]], amount: float, unit: str | None) -> bool:
    """A stated dose is the log's: an equal amount, and the same unit when both give one. Any amount would match a log
    entry without a unit, so there only the first is compared."""
    unit = (unit or "").casefold().strip(" .") or None
    base, factor, _ = _UNITS.get(unit, (unit, 1.0, ""))
    return any(abs(v - amount * factor) < 1e-9 * max(1.0, abs(v)) and (not u or not base or u == base)
               for values, u in (stated if base else stated[:1]) for v in values)
