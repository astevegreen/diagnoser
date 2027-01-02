"""Vital sign charts on Trends: the `measurements` rows of kind `vital_sign` (measurements.py) and the readings typed on
the page (home_readings.py).

One chart is one sign in one setting: readings taken at a clinic, at home, and where the record doesn't say are three
charts, never one line. Inside a chart the site, position and device tell the lines apart; blood pressure has a systolic
and a diastolic line for each. Readings whose setting isn't stated get open markers and no line, since nothing says
they belong together.

A sign is known by its printed name and unit through one small table (`SIGNS`), and only plain unit factors are applied.
A row that can't be charted is listed with the reason. A reading's day is its own; a document's date stands in only for a
reading that isn't a home one, and the chart says so. A reading with its full time that two documents hold (two exports
that overlap) is one point, as in `evidence._measurements`. So is a typed reading that a document holds too (`_join_typed`):
same sign, setting, minute and value. That is the drawing only: both stay stored. Any other two readings of one day are both drawn.

A blood glucose is a home meter's reading and nothing else (`home_only`): one that a document lists among its vital signs is
charted only when the document says it was taken at home. A lab's glucose is a `lab_results` row, which nothing here reads, so
the two are never one series. When it was taken (`context`: fasting, before a meal and so on) keeps its lines apart too.

Nothing here says what a value means: no ranges beyond a printed one, no labels, no targets. For the owner's own page only.
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from diagnoser import dates
from diagnoser.measured_chart import Line, Point, draw
from diagnoser.measurements import HALVES, SETTINGS, VITAL
from diagnoser.trust import mark, surer

_PER_MINUTE = {"/min": (1.0, 0.0), "": (1.0, 0.0)}


@dataclass(frozen=True)
class Sign:
    key: str
    label: str
    unit: str  # the chart's unit
    parts: tuple[tuple[str, frozenset[str]], ...]  # (the part's label, "" for a sign of one value; its printed names, as `_words` folds them)
    units: dict[str, tuple[float, float]] = field(hash=False)  # printed unit -> (factor, offset) to `unit`; "" when no unit is needed to read it
    typed_units: tuple[str, ...] = ()  # what the form offers; none: the form doesn't take this sign
    on_arm: bool = False  # the form asks the arm and the position
    contexts: tuple[str, ...] = ()  # when it was taken, as the form offers it
    home_only: bool = False  # a reading not marked as taken at home isn't charted


def _sign(key: str, label: str, unit: str, units: dict, *names: str, **more) -> Sign:
    return Sign(key, label, unit, (("", frozenset(names)),), units, **more)


def _half(half: str, *short: str) -> frozenset[str]:
    named = ("blood pressure", "blood pressures", "bp", "b p", "nibp", "systolic diastolic", "systolic and diastolic", "systolic over diastolic",
             "blood pressure systolic diastolic", "bp systolic diastolic", "blood pressure bp", "bp blood pressure")
    return frozenset({half, f"{half} blood pressure", f"{half} bp", *short, *(f"{n} {half}" for n in named)})


# A blood pressure, a pulse and a breathing rate are often printed with no unit, and each has one usual unit here, so
# they are read without it (the page says so). A temperature, a weight or a height without its unit isn't guessed.
# "Resting heart rate" and "SaO2" are other measures, and stay out.
SIGNS: tuple[Sign, ...] = (
    Sign("blood-pressure", "Blood pressure", "mmHg", (("Systolic", _half("systolic", "sbp")), ("Diastolic", _half("diastolic", "dbp"))),
         {"mmhg": (1.0, 0.0), "": (1.0, 0.0)}, ("mmHg",), True),
    _sign("pulse", "Pulse", "per minute", _PER_MINUTE, "pulse", "pulse rate", "heart rate", "hr", typed_units=("per minute",), on_arm=True),
    _sign("temperature", "Temperature", "°C", {"c": (1.0, 0.0), "f": (5 / 9, -160 / 9)},
          "temperature", "temp", "body temperature", "body temp", typed_units=("°F", "°C")),
    _sign("oxygen", "Oxygen saturation", "%", {"%": (1.0, 0.0)},
          "oxygen saturation", "oxygen sat", "o2 saturation", "o2 sat", "o2 sats", "spo2", "sp o2", "spo2 oxygen saturation", "oxygen saturation spo2", "pulse ox", "pulse oximetry",
          "oxygen saturation in arterial blood", "oxygen saturation in arterial blood by pulse oximetry", typed_units=("%",)),
    _sign("breathing", "Breathing rate", "per minute", _PER_MINUTE,
          "respiratory rate", "respiration rate", "respirations", "respiration", "resp", "resp rate", "rr", "breathing rate", typed_units=("per minute",)),
    # mmol/L by the molar mass, 180.16 g/mol: the factor of `normalize.UNITS`.
    _sign("glucose", "Blood glucose", "mg/dL", {"mg/dl": (1.0, 0.0), "mmol/l": (18.016, 0.0)},
          "blood glucose", "glucose", "blood sugar", "capillary glucose", "fingerstick glucose", "glucose meter", typed_units=("mg/dL", "mmol/L"),
          contexts=("Fasting", "Before a meal", "After a meal", "Bedtime"), home_only=True),
    _sign("weight", "Weight", "kg", {"kg": (1.0, 0.0), "g": (0.001, 0.0), "lb": (0.45359237, 0.0)}, "weight", "body weight", "wt", typed_units=("lb", "kg")),
    _sign("height", "Height", "cm", {"cm": (1.0, 0.0), "m": (100.0, 0.0), "in": (2.54, 0.0), "ft": (30.48, 0.0)},
          "height", "body height", "ht", typed_units=("in", "cm")),
    _sign("bmi", "Body mass index", "kg/m²", {"kg/m2": (1.0, 0.0)},
          "bmi", "body mass index", "body mass index bmi", "bmi body mass index", "body mass index bmi ratio", "body mass index ratio"),
)
BY_KEY = {s.key: s for s in SIGNS}
_NAMED = {name: (s, n) for s in SIGNS for n, (_label, names) in enumerate(s.parts) for name in names}

_UNITS = {
    **dict.fromkeys(("bpm", "beats/min", "beats/minute", "beatsperminute", "beatspermin", "permin", "perminute", "/minute", "1/min", "min-1", "h.b./min",
                     "breaths/min", "breaths/minute", "breathsperminute", "breathspermin", "br/min", "brpm", "resp/min"), "/min"),
    **dict.fromkeys(("°f", "ºf", "℉", "degf", "deg.f", "degreesf", "fahrenheit", "degreesfahrenheit"), "f"),
    **dict.fromkeys(("°c", "ºc", "℃", "degc", "deg.c", "cel", "degreesc", "celsius", "degreescelsius"), "c"),
    **dict.fromkeys(("percent", "pct"), "%"),
    **dict.fromkeys(("lbs", "lb_av", "pound", "pounds"), "lb"), **dict.fromkeys(("kgs", "kilogram", "kilograms"), "kg"), **dict.fromkeys(("gm", "gram", "grams"), "g"),
    **dict.fromkeys(("inch", "inches", "in_i"), "in"), **dict.fromkeys(("centimeter", "centimeters", "centimetres"), "cm"), **dict.fromkeys(("meter", "meters", "metres"), "m"),
    **dict.fromkeys(("foot", "feet", "ft_i"), "ft"),
}


def unit_key(text: str | None) -> str:
    """A printed unit under one spelling: `mm[Hg]` is `mmhg`, `[degF]` and `°F` are `f`, `{beats}/min` and `bpm` are `/min`."""
    u = re.sub(r"[\s()\[\]{}^]|\.$", "", str(text or "").casefold()).replace("²", "2")
    return _UNITS.get(u, u)


_KNOWN_UNITS = frozenset(u for s in SIGNS for u in s.units if u)


def _words(name: str | None) -> tuple[str, str]:
    """A printed name folded for `SIGNS`, and the unit printed inside it: `Temp (F)` is ("temp", "f")."""
    unit = ""

    def bracket(m: re.Match) -> str:
        nonlocal unit
        if unit_key(m.group(0)) in _KNOWN_UNITS:
            unit = unit or unit_key(m.group(0))
            return " "
        return f" {m.group(1)} "

    text = re.sub(r"[(\[]([^()\[\]]*)[)\]]", bracket, str(name or "").casefold())
    if "%" in text:
        unit, text = unit or "%", text.replace("%", " ")
    return " ".join(re.sub(r"[^\w]", " ", text).replace("_", " ").split()), unit


_SAME_DETAIL = {"sitting": "seated", "lying down": "lying"}  # one position under two names


def _detail_key(text: str | None) -> str:
    """An arm, a position or a device under one spelling. Case, spacing and a closing full stop or comma don't matter; any
    other sign does, since it can be all that tells two devices apart: "Cuff A" and "Cuff A+"."""
    key = re.sub(r"\s*([^\w\s])\s*", r"\1", " ".join(str(text or "").casefold().split())).rstrip(".,;:")
    return _SAME_DETAIL.get(key, key)


def when(measured_at: str | None) -> str | None:
    """Where a reading goes on the chart: its local time to the minute, or its day when it has no time. None without a full date."""
    text = str(measured_at or "").strip()
    if len(text) > 10:
        try:
            at = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if at.tzinfo is not None:
                at = at.astimezone(dates.LOCAL_ZONE)
            return at.strftime("%Y-%m-%dT%H:%M") if at.year >= 1000 else None
        except (ValueError, OSError, OverflowError):
            pass
    return text[:10] if dates.is_iso_day(text[:10]) else None


SETTING_WORDS = {"clinic": "at a clinic", "home": "at home", None: "setting not stated"}
DETAILS = ("site", "position", "method")
APART = ("site", "position", "context", "method")  # what tells a chart's lines apart; only a typed reading has a `context`
NO_DETAILS = "arm, position and device not stated"
NO_CONTEXT = "meal or bedtime, and device not stated"


@dataclass
class Series:
    """The readings of one site, position and device: one list of points for each part of the sign."""

    details: str  # as printed or typed; "" when none is stated
    points: list[list[Point]]


@dataclass
class Chart:
    sign: Sign
    setting: str | None
    series: list[Series]

    @property
    def key(self) -> str:
        return f"{self.sign.key}-{self.setting or 'unstated'}"

    @property
    def title(self) -> str:
        return f"{self.sign.label} · {SETTING_WORDS[self.setting]}"

    def readings(self, s: Series) -> str:
        """How many: one number, or each part's own when a systolic or a diastolic value isn't tied to its other half."""
        counts, tied = [len(ps) for ps in s.points], [Counter(p.reading for p in ps) for ps in s.points]
        return str(counts[0]) if len(counts) == 1 or (tied[0] == tied[1] and None not in tied[0]) else ", ".join(f"{n} {label.lower()}" for n, (label, _names) in zip(counts, self.sign.parts, strict=False))

    def first(self, s: Series) -> str:
        return min(p.day for ps in s.points for p in ps)[:10]

    def last(self, s: Series) -> str:
        return max(p.day for ps in s.points for p in ps)[:10]

    def latest(self, s: Series) -> str:
        """The newest reading: `128/82 mmHg` when both numbers are of one reading (`_tied`), else each part under its name."""
        newest = [ps[-1] if ps else None for ps in s.points]
        if len(newest) == 2:
            a, b = newest
            if a and b and a.reading is not None and a.reading == b.reading:
                return f"{_number(a)}/{_number(b)} {self.sign.unit}"
            return ", ".join(f"{label.lower()} {shown(p, self.sign)}" for (label, _names), p in zip(self.sign.parts, newest, strict=False) if p)
        p = newest[0]
        return shown(p, self.sign) + (f" ({p.printed})" if p.unit and p.unit != unit_key(self.sign.unit) else "")

    def mark(self, s: Series) -> str:
        """`trust.mark` of the newest reading, when nobody checked either of its numbers' rows."""
        return next((ps[-1].mark for ps in s.points if ps and ps[-1].mark), "")


_ROWS = """
SELECT m.id, m.doc_id, m.page, m.line, m.line_end, m.name, m.section, m.site, m.method, m.measured_at, m.comparator, m.value_raw, m.value_num, m.value_text, m.unit_raw,
       m.ref_low, m.ref_high, {new}, d.source_kind, d.doc_type, d.doc_date
FROM measurements m JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ? AND m.kind = ? ORDER BY m.id
"""


def _stored(conn: sqlite3.Connection | None, profile: str) -> list[dict]:
    """The documents' vital signs. None without a cache, or with one from before the table; one from before some columns has them empty."""
    if conn is None:
        return []
    held = {r[1] for r in conn.execute("PRAGMA table_info(measurements)")}
    if not held:
        return []
    new = ", ".join(f"m.{c}" if c in held else f"NULL AS {c}" for c in ("setting", "position", "trust"))
    cur = conn.execute(_ROWS.format(new=new), (profile, VITAL))
    names = [c[0] for c in cur.description]
    return [dict(zip(names, r, strict=False)) for r in cur]


def _tied(rows: list[dict]) -> dict[int, object]:
    """Which systolic and diastolic rows are one reading: a row's place in `rows` -> a token its other half shares.

    Two rows are, when one printed value was split into them (`split_pressure`: next to each other, alike in all but the
    half), when they are one typed reading, or when a document gives one systolic and one diastolic value at the same full
    time, as a FHIR export does. Any other two only happen to share a document or a day, and stay apart."""
    out: dict[int, object] = {}
    loose: dict[tuple, list[tuple[int, int]]] = {}
    before = None
    for n, r in enumerate(rows):
        if r.get("reading"):
            out[n] = r["reading"]
            continue
        base, _, half = str(r["name"] or "").rpartition(", ")
        rest = tuple(r[k] for k in ("doc_id", "page", "line", "line_end", "section", "measured_at", "unit_raw", "setting", *DETAILS))
        if base and half in HALVES:
            if half == HALVES[1] and before == (r["id"] - 1, base, rest):
                out[n - 1] = out[n] = f"rows {r['id'] - 1}, {r['id']}"
            before = (r["id"], base, rest) if half == HALVES[0] else None
            continue
        before = None
        sign, part = _NAMED.get(_words(r["name"])[0], (None, 0))
        if sign and len(sign.parts) == 2 and len(str(r["measured_at"] or "")) > 10:
            loose.setdefault(rest, []).append((part, n))
    for found in loose.values():
        if sorted(part for part, _n in found) == [0, 1]:
            for _part, n in found:
                out[n] = f"rows {rows[found[0][1]]['id']}, {rows[found[1][1]]['id']}"
    return out


def _figures(row: dict) -> str:
    """The number as the record prints it, or as it was typed: `100.25`, `37.0`."""
    raw = str(row["value_raw"] or "").strip()
    return raw if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw) and float(raw) == row["value_num"] else f"{row['value_num']:.15g}"


def _place(row: dict) -> tuple[Sign, int, tuple[float, float], str] | str:
    """(sign, part, factor and offset to the chart's unit, when) of a row, or why it isn't charted."""
    name, inside = _words(row["name"])
    if name not in _NAMED:
        return "no chart for this name"
    sign, part = _NAMED[name]
    if sign.home_only and row["setting"] != "home":
        return "not marked as taken at home"
    unit = unit_key(row["unit_raw"]) or inside
    if unit not in sign.units:
        return "no chart for this unit" if unit else "no unit printed"
    if row["value_num"] is None:
        return "the value isn't a number"
    if row["measured_at"]:
        at = when(row["measured_at"])
    elif row["setting"] == "home":
        return "a home reading with no date"  # never the document's: it wasn't taken that day
    else:
        at = when(str(row["doc_date"] or "")[:10])
    return (sign, part, sign.units[unit], at) if at else "no full date"


def _join_typed(found: dict[tuple, list[list[Point]]]) -> None:
    """Draw a typed reading and the same one in a document as one point, whose hover names both.

    `found` is one chart's lines. Two readings are the same when both have the same minute, every part (systolic and
    diastolic) has the same value in the chart's unit, and no arm, position, context or device that both state differs.
    A document's reading with a day and no time is never matched: any reading of that day could be the one. One typed
    reading takes one document's, so two entries the owner saved as two readings don't both vanish into it. The point
    goes on whichever of the two lines states more, the typed one's when they state as much, and its hover names what
    only the other states."""
    readings: dict[tuple, dict[int, Point]] = {}
    for of, parts in found.items():
        for part, points in enumerate(parts):
            for p in points:
                readings.setdefault((p.typed, of, p.reading if p.reading is not None else id(p)), {})[part] = p
    documents = [(of, ps) for (typed, of, _), ps in readings.items() if not typed]
    for (typed, of, _), mine in list(readings.items()):
        if not typed:
            continue
        same = [(sum(a != b for a, b in zip(of, theirs, strict=False)), n) for n, (theirs, ps) in enumerate(documents)
                if ps.keys() == mine.keys() and all(a == b or not a or not b for a, b in zip(of, theirs, strict=False))
                and all(len(p.day) > 10 and p.day == mine[k].day and p.comparator is None and math.isclose(p.value, mine[k].value) for k, p in ps.items())]
        if not same:
            continue
        theirs, ps = documents.pop(min(same)[1])
        to, other = (of, theirs) if sum(map(bool, of)) >= sum(map(bool, theirs)) else (theirs, of)
        lost = ", ".join(b for a, b in zip(to, other, strict=False) if b and not a)
        for part, p in ps.items():
            own = mine[part]
            p.note = f"also typed on the page as {own.printed}" + (f"; also stated: {lost}" if lost else "")
            p.mark = ""  # the owner typed the value too
            found[of][part].remove(own)
            found[theirs][part].remove(p)
            found[to][part].append(p)
    for of in [of for of, parts in found.items() if not any(parts)]:
        del found[of]


def vital_signs(conn: sqlite3.Connection | None, profile: str, typed: Iterable[dict] = ()) -> dict:
    """The profile's charts, by sign then setting, and the rows that aren't charted, each with the reason. `typed` are the
    rows of the readings typed on the page (`home_readings.rows`)."""
    groups: dict[tuple[str, str | None], dict[tuple, list[list[Point]]]] = {}
    printed: dict[tuple[str, tuple], Counter] = {}  # (which detail, its spelling) -> how it is printed
    timed: dict[tuple, tuple[str, Point]] = {}  # a reading with its time -> the document that gave it first, and its point
    left_out = []
    rows = [*_stored(conn, profile), *typed]
    tied = _tied(rows)
    for n, r in enumerate(rows):
        placed = _place(r)
        if isinstance(placed, str):
            left_out.append(r | {"why": placed, "mark": mark(r.get("trust"))})
            continue
        sign, part, (factor, offset), at = placed
        setting = r["setting"] if r["setting"] in SETTINGS else None
        of = tuple(_detail_key(r.get(k)) for k in APART)
        by_typing = bool(r.get("typed"))
        point = Point(
            at, r["value_num"] * factor + offset, r["comparator"], " ".join(p for p in (r["value_raw"] or f"{r['value_num']:g}", r["unit_raw"]) if p), r["name"], None,
            *(b * factor + offset if b is not None else None for b in (r["ref_low"], r["ref_high"])), r["doc_id"], r["source_kind"],
            unit_key(r["unit_raw"]) or _words(r["name"])[1], typed=by_typing, note="" if r["measured_at"] else "no date of its own: this is the document's date",
            figures=_figures(r) if (factor, offset) == (1.0, 0.0) else "", mark=mark(r.get("trust")), reading=tied.get(n),
        )
        if not by_typing and len(str(r["measured_at"] or "")) > 10:
            words = tuple(" ".join(str(r[k] or "").casefold().split()) for k in ("name", "section", "site", "method", "setting", "position"))
            exact = (words, *(r[k] for k in ("measured_at", "comparator", "value_raw", "value_text", "unit_raw")))
            doc, first = timed.setdefault(exact, (r["doc_id"], point))
            if doc != r["doc_id"]:
                if r["doc_id"] not in first.also_in:
                    first.also_in.append(r["doc_id"])
                first.mark = surer(first.mark, point.mark)
                continue
        for k, key in zip(APART, of, strict=False):
            if key:
                printed.setdefault((k, key), Counter())[r[k]] += 1
        groups.setdefault((sign.key, setting), {}).setdefault(of, [[] for _ in sign.parts])[part].append(point)
    charts = []
    for sign in SIGNS:
        for setting in (*SETTINGS, None):
            found = groups.get((sign.key, setting), {})
            _join_typed(found)
            series = [Series(", ".join(printed[k, key].most_common(1)[0][0] for k, key in zip(APART, of, strict=False) if key),
                             [sorted(ps, key=lambda p: p.day) for ps in parts])
                      for of, parts in sorted(found.items(), key=lambda kv: (not any(kv[0]), kv[0]))]
            if series:
                charts.append(Chart(sign, setting, series))
    return {"charts": charts, "left_out": left_out}




def _number(p: Point) -> str:
    """The value as printed or typed, or rounded to four figures when it was converted (the printed one is beside it, or in the hover text)."""
    return f"{p.comparator or ''}{p.figures or format(p.value, '.4g')}"


def shown(p: Point, sign: Sign) -> str:
    """A point's value as the chart draws it: `64 per minute`."""
    return f"{_number(p)} {sign.unit}"


def figure(chart: Chart):
    """The chart's Plotly figure: a line for each part, site, position and device, or points with no line when the setting isn't stated."""
    lines = []
    for s in chart.series:
        details = s.details or ((NO_CONTEXT if chart.sign.contexts else NO_DETAILS) if len(chart.series) > 1 else "")
        lines += [Line(" · ".join(x for x in (label, details) if x) or chart.sign.label, points, chart.setting is not None)
                  for (label, _names), points in zip(chart.sign.parts, s.points, strict=False) if points]
    return draw(lines, title=chart.title, unit=chart.sign.unit, axis=chart.sign.label, day_title="when it was taken", shown=lambda p: shown(p, chart.sign))
