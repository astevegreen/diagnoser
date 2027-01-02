"""The numbers of the tests that aren't a lab's over time: the `measurements` rows of the `TESTS` kinds (measurements.py), from an
ECG to an EEG or a skin test, that a chart can draw.

One chart holds one kind, name, site, section and unit, with one line per printed method. The section is what the value
was measured under (after a bronchodilator, in REM sleep, by air conduction), so two of them never share a chart, and a
percent of predicted never joins the value it was worked out from. Names are matched as printed but for a few plain
synonyms (`_SAME`): a QTc by Bazett and one by Fridericia are two measures, and so is a QTc that doesn't say.

The less common tests (`LESS_COMMON`) hold more that must not meet on one chart, so theirs also keeps apart the body
position, the time point ("at 4 hours" is "4 h"), a skin test's controls, and the technique the row names (`_TECHNIQUES`):
a prick and an intradermal test, a caloric test and a vHIT, two sugars of a breath test.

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
from diagnoser.measurements import BALANCE, BLADDER, EEG, GUT, LESS_COMMON, SKIN, TESTS, is_control, measured_under, title
from diagnoser.microbiome import _DAY, _decimal_marks, _method_key, _printed, _two_ways
from diagnoser.trust import mark, surer

# Printed names of one measure, as `_words` folds them. Only names that can't mean anything else in their kind of test.
_SAME = {
    ("heart_test", "lvef"): "ef", ("heart_test", "ejection fraction"): "ef", ("heart_test", "left ventricular ejection fraction"): "ef",
    ("heart_test", "lv ejection fraction"): "ef", ("heart_test", "lv ef"): "ef",
    ("sleep_test", "apnea hypopnea index"): "ahi", ("sleep_test", "apnoea hypopnoea index"): "ahi", ("sleep_test", "apnea hypopnea index ahi"): "ahi",
    ("eye_test", "intraocular pressure"): "iop", ("eye_test", "intraocular pressure iop"): "iop",
    ("lung_test", "forced expiratory volume in 1 second"): "fev1", ("lung_test", "forced expiratory volume in one second"): "fev1",
    ("lung_test", "fev 1"): "fev1",
}
_SAME |= {(kind, name): names[0] for kind, names in (
    (EEG, ("pdr", "posterior dominant rhythm", "posterior dominant rhythm pdr")),
    (BLADDER, ("qmax", "maximum flow rate", "max flow rate", "peak flow rate", "maximum flow rate qmax", "peak flow rate qmax", "maximum flow", "peak flow")),
    (BLADDER, ("qave", "average flow rate", "mean flow rate", "average flow rate qave", "average flow", "mean flow", "qavg")),
    (BLADDER, ("pvr", "post void residual", "postvoid residual", "post void residual volume", "postvoid residual volume", "post void residual pvr", "postvoid residual pvr", "pvr volume")),
    (BLADDER, ("pdet qmax", "pdet at qmax", "detrusor pressure at qmax", "detrusor pressure at maximum flow", "detrusor pressure at peak flow", "pdetqmax")),
    (BLADDER, ("mcc", "maximum cystometric capacity", "maximum cystometric capacity mcc")),
    (GUT, ("irp", "integrated relaxation pressure", "integrated relaxation pressure irp")),
    (GUT, ("dci", "distal contractile integral", "distal contractile integral dci")),
    (GUT, ("aet", "acid exposure time", "acid exposure time aet")),
    (BALANCE, ("uw", "unilateral weakness", "unilateral weakness uw")),
    (BALANCE, ("dp", "directional preponderance", "directional preponderance dp")),
) for name in names}
_UNITS = {"msec": "ms", "msecs": "ms", "millisecond": "ms", "milliseconds": "ms", "m/sec": "m/s", "events/hour": "/h", "events/hr": "/h", "events/h": "/h",
          "/hr": "/h", "/hour": "/h", "perhour": "/h", "eventsperhour": "/h",
          "ml/sec": "ml/s", "deg/s": "\u00b0/s", "deg/sec": "\u00b0/s", "\u00b0/sec": "\u00b0/s", "\u03bcv": "uv", "\u00b5v": "uv"}
_PREDICTED = re.compile(r"(?:%|\bpercent(?:age)?\b)\s*(?:of\s+)?(?:the\s+)?pred(?:icted)?\b\.?|\bpred(?:icted)?\b\.?\s*%", re.IGNORECASE)
_SIDES = {
    "eye_test": {"od": "right eye", "os": "left eye", "ou": "both eyes", "right": "right eye", "left": "left eye", "both": "both eyes"},
    "hearing_test": {"ad": "right ear", "as": "left ear", "au": "both ears", "right": "right ear", "left": "left ear", "both": "both ears"},
}
# What a less common test's row says it was made with: rows that name different ones never share a chart, whatever else they share.
_TECHNIQUES = {kind: tuple((said, re.compile(rf"(?<![^\W_])(?:{p})(?![^\W_])", re.IGNORECASE)) for said, p in parts) for kind, parts in {
    EEG: (("ambulatory", r"ambulatory"), ("sleep-deprived", r"sleep[ -]depriv\w+"), ("intracranial", r"intracranial|i?eeg depth|subdural")),
    SKIN: (("prick", r"prick|puncture"), ("intradermal", r"intradermal"), ("patch", r"patch"), ("wheal", r"wheal"), ("flare", r"flare")),
    BLADDER: (("uroflow", r"uroflow\w*|free[ -]flow"), ("urodynamics", r"(?:video[ -]?)?urodynamic\w*|cystometr\w+|pressure[ -]flow"), ("catheter", r"catheter\w*"),
              ("scanner", r"(?:bladder )?scan(?:ner)?|ultraso\w+")),
    GUT: (("anorectal", r"anorectal|anal|rectal"), ("manometry", r"manometr\w+"), ("ph", r"ph|bravo"), ("impedance", r"impedance"), ("emptying", r"emptying"),
          ("transit", r"transit"), ("breath", r"breath"), ("solid", r"solids?"), ("liquid", r"liquids?"),
          *((sugar, sugar) for sugar in ("lactulose", "glucose", "lactose", "fructose", "sucrose", "sorbitol", "xylose"))),
    BALANCE: (("vhit", r"vhit|head[ -]impulse"), ("cvemp", r"c-?vemps?|cervical (?:vemps?|vestibular)"), ("ovemp", r"o-?vemps?|ocular (?:vemps?|vestibular)"),
              ("vemp", r"vemps?|vestibular[ -]evoked"), ("rotary", r"rota(?:ry|tional|tory)(?:[ -]chair)?"), ("posturography", r"posturogra\w+|sensory organi[sz]ation"),
              ("caloric", r"calorics?")),
}.items()}
_GASES = re.compile(r"\b(hydrogen|methane|h2|ch4)\b", re.IGNORECASE)
_TIME = re.compile(r"(?<![\w.])(?:at\s+)?(\d+(?:\.\d+)?)[\s-]*(h(?:(?:ou)?rs?)?|min(?:ute)?s?)\b\.?", re.IGNORECASE)  # "at 4 hours" is "4 h"
_CONTROL_WORDS = re.compile(r"\b(?:(?:positive|negative)\s+)?controls?\b", re.IGNORECASE)
_LATERAL = re.compile(r"\bhorizontal(?=\s+(?:semicircular\s+)?canal\b)", re.IGNORECASE)  # one ear canal, two names
_HERTZ = re.compile(r"(\d+(?:\.\d+)?)\s*(k?)\s*(?:hz)?")


def _words(text: str | None) -> str:
    """Printed words under one case, spacing and punctuation. What tells two measures apart stays: a decimal point, a plus, a
    comparison ("SpO2 <90%"), a minus before a number, and a prime after a letter (an echo's E and e')."""
    text = re.sub(r"[\u2018\u2019\u2032\u00b4`]|\s+prime\b", "'", str(text or "").casefold()).replace("\u2212", "-")
    text = re.sub(r"([<>\u2264\u2265])", r" \1 ", text.replace("<=", "\u2264").replace(">=", "\u2265"))
    return " ".join(re.sub(r"(?<!\d)\.|\.(?!\d)|(?<!\w)'|(?<=\S)-|-(?!\d)|[^\w.%+<>\u2264\u2265'-]|_", " ", text).split())


def _apart(row, name: str, section: str) -> tuple[str, str]:
    """A less common test's name, and everything its row was measured under, each part once and in one order."""
    kind, parts = row["kind"], []

    def times(text: str) -> str:
        return _TIME.sub(lambda m: f" {float(m[1]):g} {'h' if m[2][0] in 'hH' else 'min'} ", text)

    if kind == GUT:  # "Percent retained at 4 h" is that name under "4 h"
        parts += [m[0] for m in _TIME.finditer(name)]
        name = _TIME.sub(" ", name)
    if is_control(kind, name, section):
        parts.append("control")
        name, section = (left if re.search(r"\w", left := _CONTROL_WORDS.sub(" ", name)) else name), _CONTROL_WORDS.sub(" ", section)
    if kind == BALANCE:
        name, section = _LATERAL.sub("lateral", name), _LATERAL.sub("lateral", section)
    parts += [p for p in re.split(r",(?!\d)|;", section)]
    said = " | ".join(str(t or "") for t in (name, section, row["method"]))
    made = [f"by {t}" for t, pattern in _TECHNIQUES[kind] if pattern.search(said)]
    if kind == GUT and not _GASES.search(name):
        made += [f"by {'hydrogen' if g.casefold() in ('hydrogen', 'h2') else 'methane'}" for g in _GASES.findall(said)]
    return name, ", ".join(sorted({w for p in (*parts, *made) if (w := _words(times(p)))}))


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
    if kind in LESS_COMMON:
        name, section = _apart(row, name, section)
    else:
        section = _words(section)
    if position := _words(row["position"]):
        section = f"{section} \x1e{position}"
    words = " ".join(_words(name).replace("%", " ").split())
    if kind == "hearing_test" and (m := _HERTZ.fullmatch(words)):
        words = f"{float(m.group(1)) * (1000 if m.group(2) else 1):g} hz"
    site = re.sub(r"^r\b", "right", re.sub(r"^l\b", "left", _words(_LATERAL.sub("lateral", str(row["site"] or "")) if kind == BALANCE else row["site"])))
    return _SAME.get((kind, words), words), _SIDES.get(kind, {}).get(site, site), section, unit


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
SELECT m.id, m.doc_id, m.kind, m.name, m.site, m.section, m.position, m.method, substr(m.measured_at, 1, 10) AS day, m.comparator, m.value_raw, m.value_num,
       m.value_text, m.unit_raw, m.ref_low, m.ref_high, m.trust, d.source_kind, d.doc_type, d.doc_date
FROM measurements m JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ? AND m.kind IN ({}) ORDER BY m.id
""".format(", ".join("?" * len(TESTS)))


def _why_not(row, marks: dict[str, set[str]]) -> str | None:
    if row["value_num"] is None or (row["kind"] == SKIN and "+" in (row["value_raw"] or "")):  # "+1" is a grade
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
            left_out.append(dict(r) | {"section": measured_under(r), "why": why, "printed": _printed(r), "mark": mark(r["trust"])})
        else:
            held.setdefault((r["kind"], *_measure(r)), []).append(r)
    charts: dict[str, list[Chart]] = {k: [] for k in TESTS}
    for at, own in held.items():
        last = max(own, key=lambda r: (r["day"], r["id"]))
        key = hashlib.sha256("\x1f".join(at).encode("utf-8")).hexdigest()[:16]
        charts[at[0]].append(Chart(key, at[0], last["name"], last["site"], measured_under(last), last["unit_raw"] or at[4], _series(own)))
    return {"groups": [(k, title(k), sorted(cs, key=_in_order)) for k, cs in charts.items() if cs], "left_out": left_out}


def _series(rows: list) -> list[tuple[str | None, list[Point]]]:
    points: dict[tuple, dict[tuple, Point]] = defaultdict(dict)
    methods: dict[tuple, str | None] = {}
    for r in sorted(rows, key=lambda r: (r["day"], r["id"])):
        how = _method_key(r["method"])
        methods[how] = r["method"] or None
        same, at = points[how], (r["day"], r["comparator"], r["value_num"])
        if at not in same:
            same[at] = Point(r["day"], r["value_num"], r["comparator"], _printed(r), r["name"], r["method"], r["ref_low"], r["ref_high"],
                             r["doc_id"], r["source_kind"], mark=mark(r["trust"]))
            continue
        same[at].mark = surer(same[at].mark, mark(r["trust"]))
        if r["doc_id"] != same[at].doc_id and r["doc_id"] not in same[at].also_in:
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


def study(kind: str | None, name: str | None, method: str | None, section: str | None = None) -> tuple[str, bool] | None:
    """(the study a test's number is from, in the keys the "Mentioned, not found here" list uses; whether its own words name it), or None. A name
    that several tests print, or a kind that is usually one test, only suggests it. A less common test's section counts as well: a skin
    test says there whether it was a prick or a patch."""
    if kind not in TESTS:
        return None
    said = f"{name or ''} {method or ''}" + (f" {section or ''}" if kind in LESS_COMMON else "")

    def names(pattern: str, text: str) -> bool:
        return re.search(rf"(?<![^\W_])(?:{pattern})(?![^\W_])", text, re.IGNORECASE) is not None

    other = kind == "heart_test" and names(_NOT_ECHO, said)
    elsewhere = kind == GUT and names(_NOT_ESOPHAGEAL, said) and not names(r"o?esophag\w+", said)
    for key, pattern in _STUDIES[kind]:
        if names(pattern, said) and not (other and key == "echo") and not (elsewhere and key == "esophageal_manometry"):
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
    EEG: (("eeg", r"eegs?|electroencephalogra\w+"),),
    SKIN: (("patch_test", r"patch"), ("skin_prick", r"prick|puncture|intradermal")),
    BLADDER: (("urodynamics", r"(?:video[ -]?)?urodynamic\w*|cystometr\w+|pressure[ -]flow(?: \w+)?"), ("uroflow", r"uroflow\w*")),
    GUT: (
        ("gastric_emptying", r"gastric emptying|gastric retention"),
        ("breath_test", r"hydrogen|methane|h2|ch4|(?:lactulose|glucose|lactose|fructose) breath"),
        ("transit_study", r"(?:colon(?:ic)?|whole[ -]gut|small[ -]bowel) transit(?: \w+)?|transit stud(?:y|ies)|sitz ?marks?(?:er)?"),
        ("anorectal_manometry", r"(?:anorectal|anal|rectal)(?: high[ -]resolution)? manometry|rair|recto-?anal inhibitory reflex"),
        ("esophageal_manometry", r"o?esophageal (?:high[ -]resolution )?(?:manometry|motility)|high[ -]resolution (?:o?esophageal |impedance )?manometry|irp|dci|integrated relaxation pressure|distal contractile integral"),
        ("ph_study", r"ph[ -](?:impedance|monitoring|stud(?:y|ies)|probe|testing)|(?:intraluminal )?impedance[ -]ph|intraluminal impedance|bravo|acid exposure(?: time)?|demeester"),
    ),
    BALANCE: (
        ("vemp", r"[co]?-?vemps?|vestibular[ -]evoked"), ("rotary_chair", r"rota(?:ry|tional|tory)[ -]chair"), ("posturography", r"posturogra\w+|sensory organi[sz]ation"),
        ("vhit", r"vhit|video head[ -]impulse"),
        ("vng", r"vng|eng|videonystagmogra\w+|electronystagmogra\w+|calorics?|unilateral weakness"),
    ),
}
# Several tests print these: an ejection fraction is also a cardiac MRI's.
_SUGGESTS = {"heart_test": (("echo", r"lvef|ejection fraction|ef"), ("stress_test", r"mets")), BLADDER: (("uroflow", r"qmax|(?:maximum|peak) flow(?: rate)?"),)}
_NOT_ECHO = r"c?mri?|magnetic resonance|muga|spect|pet|nuclear|ct|cath\w*|angiogra\w+|ventriculogra\w+"
# "High-resolution manometry" alone is the esophagus's, unless the row names another organ.
_NOT_ESOPHAGEAL = r"(?:antro-?|gastro-?)?duodenal|antral|colon(?:ic)?|small[ -]bowel|intestinal|jejunal|oddi|biliary|pharyngeal|ano-?rectal|anal|rectal|recto-?anal"
_USUAL = {"lung_test": "lung_function", "sleep_test": "sleep_study", "nerve_test": "emg", EEG: "eeg"}
