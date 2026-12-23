"""Body scan and bone density trends: the `measurements` rows (measurements.py) that a chart can draw.

`body_scans` matches printed names to a small table (`METRICS`) and puts one measure, at one site, in one series per
printed method. Methods and sites are never joined: DXA and air displacement read body fat differently, and so do two
scanners. Only plain unit factors are applied. A row that can't be charted is listed with the reason, and a missing
method is said, never guessed.

Nothing here says what a value means: no built-in ranges, no labels for a score. A chart draws only the range the
report printed. Everything is read from the cache, for the owner's own page.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field

from diagnoser.checks import _MINUS

_LB = 0.45359237
_MASS_KG = {"kg": 1.0, "g": 0.001, "lb": _LB}
_MASS_G = {"g": 1.0, "kg": 1000.0, "lb": _LB * 1000}


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    unit: str  # the chart's unit; "" for a score
    names: frozenset[str]  # printed names, as `_words` folds them
    factors: dict[str, float] = field(hash=False)  # printed unit -> factor to `unit`


def _metric(key: str, label: str, unit: str, factors: dict[str, float], *names: str) -> Metric:
    return Metric(key, label, unit, frozenset(names), factors)


# A name listed under two measures (visceral fat, body fat) is told apart by its unit. Names that scanners use for
# different things stay apart: "tissue % fat" leaves bone out and "region % fat" doesn't; fat-free mass holds bone and
# lean mass doesn't; a scan's total mass isn't the weight typed in from a scale.
METRICS: tuple[Metric, ...] = (
    _metric("body-fat-pct", "Body fat %", "%", {"%": 1.0},
            "body fat", "% body fat", "body fat %", "body fat percentage", "body fat percent", "percent body fat", "percentage body fat",
            "percentage of body fat", "% fat", "fat %", "percent fat", "fat percentage", "fat percent", "fat", "total body fat", "total % fat",
            "total body % fat", "total fat %", "total percent fat", "total body fat %", "region % fat", "region fat %", "pbf", "% bf", "bf %"),
    _metric("tissue-fat-pct", "Tissue fat %", "%", {"%": 1.0},
            "tissue % fat", "tissue fat %", "tissue percent fat", "tissue fat percent", "tissue fat percentage"),
    _metric("fat-mass", "Fat mass", "kg", _MASS_KG,
            "fat mass", "body fat mass", "total fat mass", "total body fat mass", "fat", "body fat", "total fat", "total body fat", "fat tissue",
            "fat tissue mass", "fat weight", "mass of body fat"),
    _metric("lean-mass", "Lean mass", "kg", _MASS_KG,
            "lean mass", "lean", "total lean mass", "total lean", "lean tissue", "lean tissue mass", "lean soft tissue", "lean soft tissue mass",
            "soft lean mass"),
    _metric("lean-body-mass", "Lean body mass", "kg", _MASS_KG, "lean body mass", "lbm", "total lean body mass"),
    _metric("fat-free-mass", "Fat-free mass (lean and bone)", "kg", _MASS_KG,
            "fat free mass", "fat free", "ffm", "fat free weight", "lean bmc", "lean mass bmc", "lean plus bmc", "lean and bmc", "lean mass including bmc"),
    _metric("bmc", "Bone mineral content", "g", _MASS_G,
            "bmc", "bone mineral content", "total bmc", "total bone mineral content", "bone mineral content bmc", "bmc bone mineral content"),
    _metric("bmd", "Bone mineral density", "g/cm²", {"g/cm2": 1.0},
            "bmd", "bone mineral density", "bone density", "areal bmd", "total bmd", "bone mineral density bmd", "bmd bone mineral density"),
    _metric("t-score", "T-score", "", {"": 1.0, "sd": 1.0},
            "t score", "tscore", "bmd t score", "t score young adult", "young adult t score", "ya t score", "t"),
    _metric("z-score", "Z-score", "", {"": 1.0, "sd": 1.0},
            "z score", "zscore", "bmd z score", "z score age matched", "age matched z score", "am z score", "z"),
    _metric("visceral-fat-mass", "Visceral fat mass", "g", _MASS_G,
            *(_VAT := ("vat", "visceral fat", "visceral adipose tissue", "visceral fat tissue", "vat visceral adipose tissue", "visceral adipose tissue vat",
                       "est vat", "estimated vat", "estimated visceral adipose tissue", "estimated visceral fat")),
            "vat mass", "visceral fat mass", "visceral adipose tissue mass", "est vat mass", "estimated vat mass"),
    _metric("visceral-fat-volume", "Visceral fat volume", "cm³", {"cm3": 1.0, "in3": 16.387064, "l": 1000.0},
            *_VAT, "vat volume", "visceral fat volume", "visceral adipose tissue volume", "est vat volume", "estimated vat volume"),
    _metric("visceral-fat-area", "Visceral fat area", "cm²", {"cm2": 1.0},
            *_VAT, "vat area", "visceral fat area", "visceral adipose tissue area", "est vat area", "estimated vat area", "vfa"),
    _metric("weight", "Weight", "kg", _MASS_KG, "weight", "body weight", "scan weight", "total weight", "total body weight", "scale weight"),
    _metric("total-mass", "Total mass", "kg", _MASS_KG, "total mass", "total body mass", "body mass", "mass", "total tissue mass"),
    _metric("rmr", "Resting metabolic rate", "kcal/day", {"kcal/day": 1.0},
            "rmr", "resting metabolic rate", "resting metabolic rate rmr", "rmr resting metabolic rate", "estimated rmr", "estimated resting metabolic rate",
            "ree", "resting energy expenditure"),
    _metric("bmr", "Basal metabolic rate", "kcal/day", {"kcal/day": 1.0},
            "bmr", "basal metabolic rate", "basal metabolic rate bmr", "bmr basal metabolic rate", "estimated bmr", "estimated basal metabolic rate"),
)
BY_KEY = {m.key: m for m in METRICS}
_COMPOSITION = frozenset(METRICS) - {BY_KEY["bmd"], BY_KEY["t-score"], BY_KEY["z-score"]}
CHARTED_KINDS = ("body_composition", "bone_density", "other")  # a size on an image or a gut bacterium is never "weight" or "fat"

_UNITS = {
    "pct": "%", "percent": "%", "lbs": "lb", "pound": "lb", "pounds": "lb", "kgs": "kg", "kilogram": "kg", "kilograms": "kg",
    "gm": "g", "gms": "g", "gram": "g", "grams": "g", "gm/cm2": "g/cm2", "gms/cm2": "g/cm2", "g/sqcm": "g/cm2", "g/cmsq": "g/cm2", "gcm2": "g/cm2",
    "cc": "cm3", "ml": "cm3", "cucm": "cm3", "cuin": "in3", "cubicinches": "in3", "sqcm": "cm2", "liters": "l", "litres": "l",
    "kcal": "kcal/day", "kcal/d": "kcal/day", "kcals/day": "kcal/day", "kcal/24h": "kcal/day", "kcalperday": "kcal/day", "kcal/24hr": "kcal/day",
    "cal/day": "kcal/day", "calories/day": "kcal/day", "calories": "kcal/day", "sds": "sd", "standarddeviations": "sd",
}


def _unit(text: str | None) -> str:
    """A printed unit under one spelling: `g/cm²` and `g/cm^2` are `g/cm2`, `lbs` is `lb`."""
    u = re.sub(r"[\s()\[\]^]|\.$", "", str(text or "").casefold()).replace("²", "2").replace("³", "3")
    return _UNITS.get(u, u)


_KNOWN_UNITS = frozenset(u for m in METRICS for u in m.factors if u)


def _words(name: str | None) -> tuple[str, str]:
    """A printed name folded for `METRICS`, and the unit printed inside it: `Fat Mass (lb)` is ("fat mass", "lb")."""
    unit = ""

    def bracket(m: re.Match) -> str:
        nonlocal unit
        if _unit(m.group(1)) in _KNOWN_UNITS:
            unit = unit or _unit(m.group(1))
            return " "
        return f" {m.group(1)} "

    text = re.sub(r"[(\[]([^()\[\]]*)[)\]]", bracket, str(name or "").casefold())
    m = re.fullmatch(r"(.*\S),?\s+(\S+)", text.strip())
    if m and not unit and _unit(m.group(2)) in _KNOWN_UNITS - {"%", "l"}:  # "Fat Mass, lb"
        text, unit = m.group(1), _unit(m.group(2))
    words = " ".join(re.sub(r"[^\w%]", " ", text.replace("%", " % ")).replace("_", " ").split())
    if not unit and ("%" in words.split() or re.search(r"\bpercent(?:age)?\b", words)):
        unit = "%"
    return words, unit


_ALL_OF_THE_BODY = {"total body", "whole body", "body total", "whole body total", "total body total", "full body", "body"}


def _site_key(site: str | None, metric: Metric) -> str:
    """A site under one spelling: case, spacing and hyphens fold, and `whole body` is `total body`. On a body
    composition table the row headed `Total` is the body; on a bone density table it can be a hip, so it stays."""
    key = " ".join(re.sub(r"[^\w]", " ", str(site or "").casefold()).split())
    return "total body" if key in _ALL_OF_THE_BODY or (key == "total" and metric in _COMPOSITION) else key


_METHOD_WORDS = (
    (re.compile(r"\bdual[\s-]*(?:energy[\s-]*)?x[\s-]*ray[\s-]*absorptiometry\b|\bdexa\b"), " dxa "),
    (re.compile(r"\bair[\s-]*displacement(?:[\s-]*plethysmograph\w*)?\b|\badp\b|\bbod[\s-]*pod\b"), " adp "),
    (re.compile(r"\bbio[\s-]*(?:electrical[\s-]*)?impedance(?:[\s-]*analysis)?\b"), " bia "),
)
_METHOD_FILLER = {"scan", "scanner", "by", "via", "using", "with", "the", "method", "technique", "system", "analysis"}


def _method_key(method: str | None) -> str:
    """A method under one spelling: `DEXA scan` and `Dual-energy X-ray absorptiometry` are `dxa`. The device's name
    stays in it, so two scanners are two methods, and so are a named scanner and a bare `DXA`."""
    text = str(method or "").casefold()
    for pattern, word in _METHOD_WORDS:
        text = pattern.sub(word, text)
    words = [w for w in re.sub(r"[^\w]", " ", text).split() if w not in _METHOD_FILLER]
    return " ".join(dict.fromkeys(words))


def study(kind: str | None, name: str | None, method: str | None) -> str | None:
    """The study a measurement comes from, in the words a letter uses: "DXA", "Bod Pod", or None when the row doesn't say.
    Bone density with no method printed is a DXA here, since only the suggestion that a report is in uses this."""
    how = _method_key(method).split()
    if any(w.endswith("dxa") for w in how) or (not how and is_bone_density(kind, name)):
        return "DXA"
    return "Bod Pod" if "adp" in how else None


def is_bone_density(kind: str | None, name: str | None) -> bool:
    return kind == "bone_density" or any(_words(name)[0] in BY_KEY[k].names for k in ("bmd", "t-score", "z-score"))


@dataclass
class Point:
    day: str
    value: float  # in the metric's unit
    comparator: str | None
    printed: str  # the value and unit as the report prints them
    name: str
    method: str | None
    low: float | None
    high: float | None
    doc_id: str
    source_kind: str | None
    unit: str = ""  # the printed unit, as `_unit` folds it
    slack: float = 0.0  # half the last printed digit, in the metric's unit
    also_in: list[str] = field(default_factory=list)  # other documents printing this same reading


@dataclass
class Chart:
    """One measure at one site: a series per method, never joined to another."""

    key: str
    metric: Metric
    site: str | None
    series: list[tuple[str | None, list[Point]]]  # (the method as printed, or None; its points, oldest first)

    @property
    def title(self) -> str:
        return f"{self.metric.label} · {self.site or 'site not printed'}"

    @property
    def points(self) -> list[Point]:
        return sorted((p for _, ps in self.series for p in ps), key=lambda p: p.day)


_ROWS = """
SELECT m.id, m.doc_id, m.kind, m.name, m.site, m.method, substr(m.measured_at, 1, 10) AS day, m.comparator, m.value_raw,
       m.value_num, m.unit_raw, m.ref_low, m.ref_high, d.source_kind, d.doc_type, d.doc_date
FROM measurements m JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ? AND m.kind IN ({}) ORDER BY m.id
""".format(", ".join("?" * len(CHARTED_KINDS)))
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
# `1,012` is a thousand and twelve everywhere else, and 1.012 on a report printed with decimal commas.
_ONE_COMMA = re.compile(rf"\s*[<>≤≥=]*\s*[{_MINUS}+]?\s?[1-9],\d{{3}}\s*")


def _place(row) -> tuple[Metric, float] | str:
    """The measure a row is, with the factor to its chart's unit, or why it isn't charted."""
    name, inside = _words(row["name"])
    unit = _unit(row["unit_raw"]) or inside
    named = [m for m in METRICS if name in m.names]
    if not named:
        return "no chart for this name"
    metric = next((m for m in named if unit in m.factors), None)
    if metric is None:
        return "no unit printed" if not unit else "no chart for this unit"
    if row["value_num"] is None:
        return "the value isn't a number"
    if not _DAY.fullmatch(row["day"] or ""):
        return "no full date"
    if metric.key == "bmd" and _ONE_COMMA.fullmatch(row["value_raw"] or ""):
        return "the value's comma can be read two ways"
    return metric, metric.factors[unit]


def _slack(value: str | None, factor: float) -> float:
    """Half the last digit a value is printed to, in the chart's unit: 0.05 lb for `46.2 lb`, in kg."""
    m = re.search(r"[.,](\d+)\D*$", value or "")
    return 0.5 * 10 ** -(len(m.group(1)) if m else 0) * factor


def _in_another_unit(points, day: str, comparator: str | None, value: float, unit: str, slack: float) -> Point | None:
    """The point that is this reading printed in another unit: `46.2 lb` and `21.0 kg` agree to their printed digits."""
    return next((p for p in points if p.day == day and p.comparator == comparator and p.unit != unit
                 and abs(p.value - value) <= p.slack + slack), None)


def body_scans(conn: sqlite3.Connection, profile: str) -> dict:
    """The profile's body scan charts, by measure then site, and the rows that aren't charted, each with the reason.

    One reading printed in several reports (a later scan's report repeats the earlier ones), or in two units, is one point. Two
    different values for one day are both shown. Empty in a cache from before the table."""
    try:
        rows = conn.execute(_ROWS, (profile, *CHARTED_KINDS)).fetchall()
    except sqlite3.OperationalError:
        return {"charts": [], "left_out": []}
    groups: dict[tuple[str, str], dict[str, dict]] = {}
    sites: dict[tuple[str, str], Counter] = {}
    methods: dict[str, Counter] = {}
    left_out = []
    for r in rows:
        placed = _place(r)
        if isinstance(placed, str):
            left_out.append(dict(r) | {"why": placed})
            continue
        metric, factor = placed
        at, how = (metric.key, _site_key(r["site"], metric)), _method_key(r["method"])
        if r["site"]:
            sites.setdefault(at, Counter())[r["site"]] += 1
        if r["method"]:
            methods.setdefault(how, Counter())[r["method"]] += 1
        value = r["value_num"] * factor
        same = groups.setdefault(at, {}).setdefault(how, {})
        printed = " ".join(p for p in (r["value_raw"] or f"{r['value_num']:g}", r["unit_raw"]) if p)
        unit, slack = _unit(r["unit_raw"]) or _words(r["name"])[1], _slack(r["value_raw"], factor)
        point = same.get((r["day"], r["comparator"], round(value, 6))) or _in_another_unit(same.values(), r["day"], r["comparator"], value, unit, slack)
        if point is not None:
            if unit != point.unit and printed not in point.printed:
                point.printed += f", {printed}"
            if r["doc_id"] != point.doc_id and r["doc_id"] not in point.also_in:
                point.also_in.append(r["doc_id"])
            continue
        same[r["day"], r["comparator"], round(value, 6)] = Point(
            r["day"], value, r["comparator"], printed, r["name"], r["method"],
            *(b * factor if b is not None else None for b in (r["ref_low"], r["ref_high"])), r["doc_id"], r["source_kind"], unit, slack,
        )
    order = {m.key: n for n, m in enumerate(METRICS)}
    charts = []
    for at in sorted(groups, key=lambda k: (order[k[0]], k[1])):
        key, site_key = at
        printed_site = sites[at].most_common(1)[0][0] if at in sites else None
        series = [(methods[how].most_common(1)[0][0] if how else None, sorted(ps.values(), key=lambda p: p.day))
                  for how, ps in sorted(groups[at].items(), key=lambda kv: (not kv[0], kv[0]))]
        digest = hashlib.sha256(site_key.encode("utf-8")).hexdigest()[:8]
        charts.append(Chart(f"{key}-{digest}", BY_KEY[key], printed_site, series))
    return {"charts": charts, "left_out": left_out}


CHART_PATTERN = r"[a-z][a-z-]{0,30}-[0-9a-f]{8}"
NO_METHOD = "method not printed"
_COLOURS = ("#636efa", "#1b9e77", "#d9822b", "#b0538f", "#7d8fa8", "#a6761d")  # 3:1 on the light and the dark canvas
_SYMBOLS = {"<": "triangle-down", "<=": "triangle-down", ">": "triangle-up", ">=": "triangle-up"}


def shown(p: Point, metric: Metric) -> str:
    """A point's value as the chart draws it: `22.4 %`."""
    number = f"{p.value:.4g}" if abs(p.value) < 10000 else f"{p.value:.0f}"
    return f"{p.comparator or ''}{number} {metric.unit}".strip()


def figure(chart: Chart):
    """The chart's Plotly figure: a line per method, and for readings whose report printed no method, points with no
    line, since nothing says they belong together. Dashed lines are the ranges the reports printed."""
    import plotly.graph_objects as go

    from diagnoser.trends import plain

    fig = go.Figure()
    unit = plain(chart.metric.unit)
    for n, (method, points) in enumerate(chart.series):
        colour, label = _COLOURS[n % len(_COLOURS)], plain(method or NO_METHOD)
        days = [p.day for p in points]
        for word, bounds in (("low", [p.low for p in points]), ("high", [p.high for p in points])):
            if any(b is not None for b in bounds):
                fig.add_trace(go.Scatter(
                    x=days, y=bounds, name=f"printed range, {word} · {label}", mode="lines+markers", connectgaps=False, hoverinfo="skip",
                    line={"dash": "dash", "width": 1, "shape": "hv", "color": colour},
                    marker={"symbol": "line-ew", "size": 12, "line": {"width": 1.5, "color": colour}},
                ))
        text = []
        for p in points:
            also = f"<br>also printed in {', '.join(p.also_in)}" if p.also_in else ""
            text.append(f"{plain(shown(p, chart.metric))} · {label if method is None else plain(p.method or NO_METHOD)}"
                        f"<br>printed as {plain(p.name)} {plain(p.printed)} · {p.doc_id}{also}")
        fig.add_trace(go.Scatter(
            x=days, y=[p.value for p in points], name=label, mode="lines+markers" if method else "markers", text=text,
            marker={"size": 9, "color": colour, "symbol": [_SYMBOLS.get(p.comparator or "", "circle") + ("" if method else "-open") for p in points]},
            line={"color": colour}, hovertemplate="%{x}<br>%{text}<extra></extra>", showlegend=True,
        ))
    title = plain(chart.title) + (f" ({unit})" if unit else "")
    fig.update_layout(
        title=title, xaxis_title="scan day", yaxis_title=unit or plain(chart.metric.label),
        template="plotly_white", hovermode="closest", margin={"l": 60, "r": 20, "t": 60, "b": 50},
        legend={"orientation": "h", "y": -0.2}, paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
    )
    return fig
