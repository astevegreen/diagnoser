"""The numbers of heart, lung, sleep, nerve, hearing and eye tests over time: the `measurements` rows of the `TESTS` kinds
(measurements.py) that a chart can draw.

One chart holds one kind, name, site, section and unit, with one line per printed method. The section is what the value
was measured under (after a bronchodilator, in REM sleep, by air conduction), so two of them never share a chart, and a
percent of predicted never joins the value it was worked out from. Names are matched as printed but for a few plain
synonyms (`_SAME`): a QTc by Bazett and one by Fridericia are two measures, and so is a QTc that doesn't say.

Nothing is converted, and nothing here says what a value means: a chart draws only the range the report printed. A
value in words, a range of values ("55-60%") or a row with no full date is listed with the reason. Everything is read
from the cache, for the owner's own page.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field

from diagnoser.body_scans import NO_METHOD, _unit
from diagnoser.measured_chart import Line, Point, draw
from diagnoser.measurements import KIND_LABELS, TESTS
from diagnoser.microbiome import _DAY, _decimal_marks, _method_key, _printed, _two_ways

# Printed names of one measure, as `_words` folds them. Only names that can't mean anything else in their kind of test.
_SAME = {
    ("heart_test", "lvef"): "ef", ("heart_test", "ejection fraction"): "ef", ("heart_test", "left ventricular ejection fraction"): "ef",
    ("heart_test", "lv ejection fraction"): "ef", ("heart_test", "lv ef"): "ef",
    ("sleep_test", "apnea hypopnea index"): "ahi", ("sleep_test", "apnoea hypopnoea index"): "ahi", ("sleep_test", "apnea hypopnea index ahi"): "ahi",
    ("eye_test", "intraocular pressure"): "iop", ("eye_test", "intraocular pressure iop"): "iop",
    ("lung_test", "forced expiratory volume in 1 second"): "fev1", ("lung_test", "forced expiratory volume in one second"): "fev1",
    ("lung_test", "fev 1"): "fev1",
}
_UNITS = {"msec": "ms", "msecs": "ms", "millisecond": "ms", "milliseconds": "ms", "m/sec": "m/s", "events/hour": "/h", "events/hr": "/h", "events/h": "/h",
          "/hr": "/h", "/hour": "/h", "perhour": "/h", "eventsperhour": "/h"}
_PREDICTED = re.compile(r"(?:%|\bpercent(?:age)?\b)\s*(?:of\s+)?(?:the\s+)?pred(?:icted)?\b\.?|\bpred(?:icted)?\b\.?\s*%", re.IGNORECASE)
_SIDES = {
    "eye_test": {"od": "right eye", "os": "left eye", "ou": "both eyes", "right": "right eye", "left": "left eye", "both": "both eyes"},
    "hearing_test": {"ad": "right ear", "as": "left ear", "au": "both ears", "right": "right ear", "left": "left ear", "both": "both ears"},
}
_HERTZ = re.compile(r"(\d+(?:\.\d+)?)\s*(k?)\s*(?:hz)?")


def _words(text: str | None) -> str:
    """Printed words under one case, spacing and punctuation. What tells two measures apart stays: a decimal point, a plus, a
    comparison ("SpO2 <90%"), a minus before a number, and a prime after a letter (an echo's E and e')."""
    text = re.sub(r"[\u2018\u2019\u2032\u00b4`]|\s+prime\b", "'", str(text or "").casefold()).replace("\u2212", "-")
    text = re.sub(r"([<>\u2264\u2265])", r" \1 ", text.replace("<=", "\u2264").replace(">=", "\u2265"))
    return " ".join(re.sub(r"(?<!\d)\.|\.(?!\d)|(?<!\w)'|(?<=\S)-|-(?!\d)|[^\w.%+<>\u2264\u2265'-]|_", " ", text).split())


def _measure(row) -> tuple[str, str, str, str]:
    """(name, site, section, unit) for matching."""
    kind, name, section, unit = row["kind"], str(row["name"] or ""), str(row["section"] or ""), _unit(row["unit_raw"])
    unit = _UNITS.get(unit, unit)
    if _PREDICTED.search(name):  # "FEV1 % predicted" is FEV1 under "% predicted"
        name, section = _PREDICTED.sub(" ", name), f"{section} % predicted"
    if _PREDICTED.search(section):
        section, unit = _PREDICTED.sub(" ", section) + " % predicted", unit or "%"
    if not unit and "%" in name:
        unit = "%"
    words = " ".join(_words(name).replace("%", " ").split())
    if kind == "hearing_test" and (m := _HERTZ.fullmatch(words)):
        words = f"{float(m.group(1)) * (1000 if m.group(2) else 1):g} hz"
    site = re.sub(r"^r\b", "right", re.sub(r"^l\b", "left", _words(row["site"])))
    return _SAME.get((kind, words), words), _SIDES.get(kind, {}).get(site, site), _words(section), unit


@dataclass
class Chart:
    """One measure of one kind of test, at one site and under one section."""

    key: str
    kind: str
    name: str  # as the latest report prints it, like the site, section and unit
    site: str | None
    section: str | None
    unit: str
    series: list[tuple[str | None, list[Point]]] = field(default_factory=list)  # (the method as printed, or None; its points, oldest first)

    @property
    def title(self) -> str:
        return " · ".join(p for p in (self.name, self.site, self.section) if p)


_ROWS = """
SELECT m.id, m.doc_id, m.kind, m.name, m.site, m.section, m.method, substr(m.measured_at, 1, 10) AS day, m.comparator, m.value_raw, m.value_num,
       m.value_text, m.unit_raw, m.ref_low, m.ref_high, d.source_kind, d.doc_type, d.doc_date
FROM measurements m JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ? AND m.kind IN ({}) ORDER BY m.id
""".format(", ".join("?" * len(TESTS)))


def _why_not(row, marks: dict[str, set[str]]) -> str | None:
    if row["value_num"] is None:
        return "the value isn't one number"
    if not _DAY.fullmatch(row["day"] or ""):
        return "no full date"
    if _two_ways(row["value_raw"] or "", marks[row["doc_id"]]):
        return "the value's comma can be read two ways"
    return None


def _in_order(chart: Chart) -> list:
    """Names as a person would list them: 500 Hz before 1000 Hz."""
    return [[(0, float(p), "") if re.fullmatch(r"\d+(?:\.\d+)?", p) else (1, 0.0, p) for p in re.split(r"(\d+(?:\.\d+)?)", _words(t)) if p]
            for t in (chart.name, chart.section, chart.site)]


def test_numbers(conn: sqlite3.Connection, profile: str) -> dict:
    """The profile's charts by kind of test (`groups`: (kind, its label, charts)), and the rows that aren't charted, each with
    the reason. One reading printed in several reports is one point. Empty in a cache from before the table."""
    try:
        rows = conn.execute(_ROWS, (profile, *TESTS)).fetchall()
    except sqlite3.OperationalError:
        return {"groups": [], "left_out": []}
    marks = _decimal_marks(rows)
    held: dict[tuple, list] = {}
    left_out = []
    for r in rows:
        if why := _why_not(r, marks):
            left_out.append(dict(r) | {"why": why, "printed": _printed(r)})
        else:
            held.setdefault((r["kind"], *_measure(r)), []).append(r)
    charts: dict[str, list[Chart]] = {k: [] for k in TESTS}
    for at, own in held.items():
        last = max(own, key=lambda r: (r["day"], r["id"]))
        key = hashlib.sha256("\x1f".join(at).encode("utf-8")).hexdigest()[:16]
        charts[at[0]].append(Chart(key, at[0], last["name"], last["site"], last["section"], last["unit_raw"] or at[4], _series(own)))
    return {"groups": [(k, KIND_LABELS[k].capitalize(), sorted(cs, key=_in_order)) for k, cs in charts.items() if cs], "left_out": left_out}


def _series(rows: list) -> list[tuple[str | None, list[Point]]]:
    points: dict[tuple, dict[tuple, Point]] = defaultdict(dict)
    methods: dict[tuple, str | None] = {}
    for r in sorted(rows, key=lambda r: (r["day"], r["id"])):
        how = _method_key(r["method"])
        methods[how] = r["method"] or None
        same, at = points[how], (r["day"], r["comparator"], r["value_num"])
        if at not in same:
            same[at] = Point(r["day"], r["value_num"], r["comparator"], _printed(r), r["name"], r["method"], r["ref_low"], r["ref_high"],
                             r["doc_id"], r["source_kind"])
        elif r["doc_id"] != same[at].doc_id and r["doc_id"] not in same[at].also_in:
            same[at].also_in.append(r["doc_id"])
    return [(methods[how], list(points[how].values())) for how in sorted(points, key=lambda h: (not h, h))]


CHART_PATTERN = r"[0-9a-f]{16}"


def find(conn: sqlite3.Connection, profile: str, key: str) -> Chart | None:
    return next((c for _kind, _label, charts in test_numbers(conn, profile)["groups"] for c in charts if c.key == key), None)


def _joined(method: str | None, points: list[Point]) -> bool:
    """A line needs a printed method, and one value a day: nothing says which of two it would go through."""
    return bool(method) and len({p.day for p in points}) == len(points)


def figure(chart: Chart):
    """The chart's Plotly figure: a line per method, and open markers with no line where nothing says the readings belong together."""
    return draw([Line(method or NO_METHOD, points, _joined(method, points)) for method, points in chart.series], title=chart.title,
                unit=chart.unit, axis=chart.name, day_title="test day", shown=lambda p: p.printed)


def study(kind: str | None, name: str | None, method: str | None) -> tuple[str, bool] | None:
    """(the study a test's number is from, in the keys the "Mentioned, not found here" list uses; whether its own words name it), or None. A name
    that several tests print, or a kind that is usually one test, only suggests it."""
    if kind not in TESTS:
        return None
    said = f"{name or ''} {method or ''}"

    def names(pattern: str, text: str) -> bool:
        return re.search(rf"(?<![^\W_])(?:{pattern})(?![^\W_])", text, re.IGNORECASE) is not None

    other = kind == "heart_test" and names(_NOT_ECHO, said)
    for key, pattern in _STUDIES[kind]:
        if names(pattern, said) and not (other and key == "echo"):
            return key, True
    if not method:  # a printed method that names none of them is some other test
        for key, pattern in _SUGGESTS.get(kind, ()):
            if names(pattern, said) and not other:
                return key, False
    usual = _USUAL.get(kind)
    return (usual, False) if usual else None


_STUDIES: dict[str, tuple[tuple[str, str], ...]] = {
    "heart_test": (
        ("stress_test", r"stress tests?|treadmill|bruce protocol"),
        ("holter", r"holter|event monitor|(?:24|48)[ -]?h(?:ou)?r (?:ecg|ekg|monitor)|patch monitor"),
        ("echo", r"echo(?:cardiogra\w+)?|tte|tee"),
        ("ecg", r"e[ck]g|electrocardiogra\w+|12[ -]lead|qtc?\w?|qrs(?: duration)?|pr interval"),
    ),
    "lung_test": (("lung_function", r"spirometry|fev1|fvc|dlco|tlc|(?:pulmonary|lung) function(?: tests?)?"),),
    "sleep_test": (("sleep_study", r"polysomnogra\w+|psg|sleep study"),),
    "nerve_test": (("emg", r"emg|electromyogra\w+|ncs|nerve conduction(?: \w+)?|conduction velocity|distal latency"),),
    "hearing_test": (), "eye_test": (),
}
# Several tests print these: an ejection fraction is also a cardiac MRI's.
_SUGGESTS = {"heart_test": (("echo", r"lvef|ejection fraction|ef"), ("stress_test", r"mets"))}
_NOT_ECHO = r"c?mri?|magnetic resonance|muga|spect|pet|nuclear|ct|cath\w*|angiogra\w+|ventriculogra\w+"
_USUAL = {"lung_test": "lung_function", "sleep_test": "sleep_study", "nerve_test": "emg"}
