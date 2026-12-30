"""Gut microbiome reports: each report's printed values under its own headings, and what two reports of one lab share.

`microbiome` reads the `measurements` rows of kind `microbiome` (measurements.py). Two readings share a trend only when
the lab, the method, the heading or taxon rank, the unit and the printed name all match. Labs count bacteria in
different ways (16S, shotgun, qPCR) against different databases, so numbers from two labs, or two methods, never share
a chart. A report that names no lab gets points and no line, even when it names a method: "16S" is many labs' method.

A phylum's old and new name match (`RENAMED`), for finding a trend only: the page always shows the printed name. No
other name is translated, so a genus a lab renames starts a new trend rather than a wrong one.

Only printed values are shown. No ratio, total or diversity is worked out, nothing is converted, and nothing here says
what a value means. A score or a label the report prints is shown as its own words. Everything is read from the cache,
for the owner's own page.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field

from diagnoser import normalize
from diagnoser.body_scans import _unit
from diagnoser.checks import _MINUS
from diagnoser.measured_chart import Line, Point, draw
from diagnoser.scrub import MASK
from diagnoser.trust import mark, surer

# Phylum names replaced by validly published ones (2021 on), and the interim names SILVA and GTDB used: old -> new.
# Only pairs that name the same phylum are here. A split one (Desulfobacterota, out of Proteobacteria) is not a synonym.
RENAMED = {
    "firmicutes": "bacillota", "bacteroidetes": "bacteroidota", "proteobacteria": "pseudomonadota",
    "actinobacteria": "actinomycetota", "actinobacteriota": "actinomycetota", "verrucomicrobia": "verrucomicrobiota",
    "fusobacteria": "fusobacteriota", "tenericutes": "mycoplasmatota", "cyanobacteria": "cyanobacteriota",
    "spirochaetes": "spirochaetota", "synergistetes": "synergistota", "lentisphaerae": "lentisphaerota",
}
# The class Actinobacteria has the phylum's old name, so that one is read as the phylum only under a phylum heading.
_ALSO_A_CLASS = {"actinobacteria"}
_RENAMED = re.compile(rf"\b(?:{'|'.join(RENAMED)})\b")
_RANKS = {
    "phylum": "phylum", "phyla": "phylum", "class": "class", "classes": "class", "order": "order", "orders": "order",
    "family": "family", "families": "family", "genus": "genus", "genera": "genus", "species": "species",
}
LONG_GROUP = 15  # a group with more rows than this starts closed


def _text(text: str | None) -> str:
    """Printed words under one case, spacing and hyphen. Other punctuation stays: `[Ruminococcus]` and `Ruminococcus`
    are two genera, and `A + B` isn't `A/B`."""
    return " ".join(re.sub(rf"[{_MINUS}]", "-", str(text or "").casefold()).split())


def _taxa(text: str, rank: str | None) -> str:
    """The text with each old phylum name replaced by its new one, unless it stands under a lower rank."""
    if rank not in (None, "phylum"):
        return text
    return _RENAMED.sub(lambda m: m.group() if m.group() in _ALSO_A_CLASS and rank != "phylum" else RENAMED[m.group()], text)


def _heading(section: str | None) -> tuple[str, str | None]:
    """A heading for matching, and the one taxon rank it names: `Phyla`, `Phylum` and `Phylum level` are one heading."""
    text = _text(section).rstrip(":").rstrip()
    ranks = {_RANKS[w] for w in re.findall(r"[a-z]+", text) if w in _RANKS}
    rank = ranks.pop() if len(ranks) == 1 else None
    if rank and re.sub(r"[ -]levels?$", "", text) in _RANKS:
        return rank, rank
    return _taxa(text, rank), rank


def _measure(name: str, unit: str | None, rank: str | None) -> tuple[str, str]:
    """(the printed name, the unit) for matching. `Bacillota (%)` with no unit of its own is in %."""
    words, printed = _text(name), _unit(unit)
    if printed in ("", "%") and "%" in words:
        words, printed = " ".join(re.sub(r"[(\[]\s*%\s*[)\]]|%", " ", words).split()), "%"
    return _taxa(words, rank), printed


_METHOD_FILLER = {"gene", "rrna", "sequencing", "analysis", "method", "technique", "test", "by", "via", "using", "with", "the"}


def _method_key(method: str | None) -> tuple[str, ...]:
    """A method's words, whatever their order: `16S rRNA gene sequencing (V4)` is `16S V4 sequencing`. The region, the
    platform and the database stay in it, so a report that names another one doesn't match."""
    words = {"metagenomic" if w == "metagenomics" else w for w in re.findall(r"\w+", _text(method))}
    return tuple(sorted(words - _METHOD_FILLER or words))


@dataclass
class Row:
    name: str
    value: str  # as printed, with its unit, and `trust.mark` when nobody checked it
    range: str | None
    flag: str | None
    day: str | None  # its own date, when that isn't the report's
    method: str | None  # its own method, when the report names several
    chart: str | None = None  # the key of the chart it is in


@dataclass
class Group:
    heading: str | None  # as printed
    rows: list[Row] = field(default_factory=list)

    @property
    def long(self) -> bool:
        return len(self.rows) > LONG_GROUP

    @property
    def ranges(self) -> bool:
        return any(r.range for r in self.rows)

    @property
    def flags(self) -> bool:
        return any(r.flag for r in self.rows)


@dataclass
class Report:
    doc_id: str
    doc_type: str | None
    doc_date: str | None
    lab: str | None
    methods: list[str]
    groups: list[Group]
    labs: Group  # the same report's lab results, such as calprotectin

    @property
    def total(self) -> int:
        return sum(len(g.rows) for g in self.groups)


@dataclass
class Trend:
    """One measure from one lab and method, on two days or more."""

    key: str
    heading: str | None  # as the latest report prints it, like the name
    name: str
    other_names: list[str]  # what its other reports call it
    unit: str
    lab: str | None  # None too when part of the name is masked: two labs can be masked to one text
    method: str | None
    points: list[Point]  # the readings a chart can draw, oldest first
    not_drawn: list[tuple[str, str]]  # (day, the value as printed)
    readings: list[tuple[str, str]]  # both, oldest first
    twice: bool  # two values printed for one day, so nothing says which one the line goes through

    @property
    def source(self) -> str:
        return f"{self.lab or 'lab not known'} · {self.method or 'method not printed'}"

    @property
    def joined(self) -> bool:
        return bool(self.lab) and not self.twice

    @property
    def charted(self) -> bool:
        return len({p.day for p in self.points}) > 1

    @property
    def title(self) -> str:
        return f"{self.name} · {self.heading or 'no heading printed'}"

    @property
    def first(self) -> tuple[str, str]:
        return self._on(self.readings[0][0])

    @property
    def latest(self) -> tuple[str, str]:
        return self._on(self.readings[-1][0])

    def _on(self, day: str) -> tuple[str, str]:
        return day, ", ".join(dict.fromkeys(v for d, v in self.readings if d == day))


@dataclass
class Source:
    """One lab and method, with its trends under their printed headings."""

    label: str
    lab: str | None
    groups: list[tuple[str | None, list[Trend]]]


_ROWS = """
SELECT m.id, m.doc_id, m.name, m.section, m.method, substr(m.measured_at, 1, 10) AS day, m.comparator, m.value_raw, m.value_num,
       m.value_text, m.unit_raw, m.ref_low, m.ref_high, m.ref_text, m.flag, m.trust, d.source_kind, d.doc_type, d.doc_date, d.facility
FROM measurements m JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ? AND m.kind = 'microbiome' ORDER BY m.id
"""
_LABS = """
SELECT r.doc_id, r.analyte_raw, r.value_raw, r.value_num, r.value_text, r.unit_raw, r.ref_text, r.flag, r.trust, substr(r.collected_at, 1, 10) AS day, d.doc_date
FROM lab_results r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ? AND r.doc_id IN (SELECT doc_id FROM measurements WHERE kind = 'microbiome') ORDER BY r.id
"""
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_SIGNS = rf"\s*[<>≤≥=]*\s*[{_MINUS}+]?\s?"
_COMMA_THREE = re.compile(rf"{_SIGNS}[1-9]\d{{0,2}},\d{{3}}\s*")  # 1,214: a count, or 1.214 with a decimal comma
_POINT_THREE = re.compile(rf"{_SIGNS}[1-9]\d{{0,2}}\.\d{{3}}\s*")


def _printed(r) -> str:
    """The value and its unit as printed; a value in words ("not detected") has no use for the column's unit."""
    value = r["value_raw"] or r["value_text"] or ("" if r["value_num"] is None else normalize.number_words(r['value_num']))
    return f"{value} {r['unit_raw']}" if r["unit_raw"] and re.search(r"\d", value) else value


def _marked(printed: str, said: str) -> str:
    return f"{printed} · {said}" if said else printed


def _two_ways(value: str, marks: set[str]) -> bool:
    """Whether a value's comma or point can be a decimal mark or part of a thousand, given the marks the rest of its
    report uses for decimals. It is then shown, and not drawn."""
    if _COMMA_THREE.fullmatch(value):
        return marks != {"."}
    return bool(_POINT_THREE.fullmatch(value)) and "," in marks


def _decimal_marks(rows) -> dict[str, set[str]]:
    """The decimal marks each document surely uses: a value such as `12,5` or `0.31` shows one, `1,214` doesn't."""
    marks: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        value = r["value_raw"] or ""
        if not _COMMA_THREE.fullmatch(value) and not _POINT_THREE.fullmatch(value) and (m := re.search(r"\d([.,])\d+\D*$", value)):
            marks[r["doc_id"]].add(m.group(1))
    return marks


def _row(r, name: str, *, method: str | None = None) -> Row:
    return Row(name, _marked(_printed(r), mark(r["trust"])), r["ref_text"], r["flag"], r["day"] if r["day"] and r["day"] != (r["doc_date"] or "")[:10] else None, method)


def microbiome(conn: sqlite3.Connection, profile: str) -> dict:
    """The profile's gut microbiome reports, newest first, and the trends their values make. Both empty in a cache from
    before the table."""
    try:
        rows = conn.execute(_ROWS, (profile,)).fetchall()
        labs = conn.execute(_LABS, (profile,)).fetchall()
    except sqlite3.OperationalError:
        return {"reports": [], "trends": []}
    by_doc: dict[str, list] = {}
    for r in rows:
        by_doc.setdefault(r["doc_id"], []).append(r)
    marks = _decimal_marks(rows)
    series: dict[tuple, list] = {}
    shown: dict[tuple, list[Row]] = defaultdict(list)
    reports = []
    for doc_id, own in by_doc.items():
        methods: dict[tuple, str] = {}
        for r in own:
            if r["method"]:
                methods.setdefault(_method_key(r["method"]), r["method"])
        groups: dict[str, Group] = {}
        for r in own:
            heading, rank = _heading(r["section"])
            row = _row(r, r["name"], method=r["method"] if len(methods) > 1 else None)
            groups.setdefault(heading, Group(r["section"])).rows.append(row)
            if _DAY.fullmatch(r["day"] or ""):
                at = (heading, *_measure(r["name"], r["unit_raw"], rank), _text(r["facility"]), _method_key(r["method"]))
                series.setdefault(at, []).append(r)
                shown[at].append(row)
        first = own[0]
        reports.append(Report(doc_id, first["doc_type"], first["doc_date"], first["facility"], list(methods.values()), list(groups.values()),
                              Group(None, [_row(r, r["analyte_raw"]) for r in labs if r["doc_id"] == doc_id])))
    trends = []
    for at, readings in series.items():
        trend = _trend(at, readings, marks)
        if trend is not None:
            trends.append(trend)
            for row in shown[at] if trend.charted else []:
                row.chart = trend.key
    reports.sort(key=lambda r: r.doc_id)
    reports.sort(key=lambda r: r.doc_date or "", reverse=True)
    return {"reports": reports, "trends": _sources(trends)}


def _trend(at: tuple, rows: list, marks: dict[str, set[str]]) -> Trend | None:
    """The trend of one lab's readings of one measure, or None when they are all of one day. A reading that a later report
    repeats is one point."""
    if len({r["day"] for r in rows}) < 2:
        return None
    points: dict[tuple, Point] = {}
    words: dict[tuple[str, str], None] = {}
    for r in sorted(rows, key=lambda r: (r["day"], r["id"])):
        value, printed = r["value_num"], _printed(r)
        if value is None or _two_ways(r["value_raw"] or "", marks[r["doc_id"]]):
            words[r["day"], _marked(printed, mark(r["trust"]))] = None
            continue
        held = points.get((r["day"], r["comparator"], value))
        if held is None:
            points[r["day"], r["comparator"], value] = Point(r["day"], value, r["comparator"], printed, r["name"], None,
                                                             r["ref_low"], r["ref_high"], r["doc_id"], r["source_kind"], mark=mark(r["trust"]))
            continue
        held.mark = surer(held.mark, mark(r["trust"]))
        if r["doc_id"] != held.doc_id and r["doc_id"] not in held.also_in:
            held.also_in.append(r["doc_id"])
    drawn, days = list(points.values()), [p.day for p in points.values()] + [day for day, _ in words]
    last = max(rows, key=lambda r: (r["day"], r["doc_date"] or "", r["id"]))
    names = {_text(r["name"]): r["name"] for r in rows if _text(r["name"]) != _text(last["name"])}
    digest = hashlib.sha256("\x1f".join(str(part) for part in at).encode("utf-8")).hexdigest()[:16]
    return Trend(digest, last["section"], last["name"], list(names.values()), last["unit_raw"] or at[2], None if MASK in (last["facility"] or "") else last["facility"], last["method"],
                 drawn, list(words), sorted([(p.day, _marked(p.printed, p.mark)) for p in drawn] + list(words), key=lambda x: x[0]), len(days) != len(set(days)))


def _sources(trends: list[Trend]) -> list[Source]:
    """The trends by lab and method, then by heading, in the order the reports print them."""
    sources: dict[tuple, tuple[Trend, dict[str, tuple[str | None, list[Trend]]]]] = {}
    for t in trends:
        _first, groups = sources.setdefault((_text(t.lab), _method_key(t.method)), (t, {}))
        groups.setdefault(_heading(t.heading)[0], (t.heading, []))[1].append(t)
    return [Source(first.source, first.lab, list(groups.values())) for first, groups in sources.values()]


CHART_PATTERN = r"[0-9a-f]{16}"


def find(conn: sqlite3.Connection, profile: str, key: str) -> Trend | None:
    return next((t for s in microbiome(conn, profile)["trends"] for _heading, ts in s.groups for t in ts if t.key == key and t.charted), None)


def figure(trend: Trend):
    """The trend's Plotly figure: one lab and method, and no line when the lab isn't printed or one day has two values."""
    line = Line(trend.source, trend.points, trend.joined, range_line=trend.joined)
    return draw([line], title=trend.title, unit=trend.unit, axis="value as printed", day_title="sample day", shown=lambda p: p.printed)


def chart_notes(trend: Trend) -> list[str]:
    """What the chart leaves out, in plain sentences for the top of its page."""
    notes = []
    if not trend.lab:
        notes.append("These reports don't give the lab's full name, so nothing says the readings can be compared, and no line joins them.")
    if trend.twice:
        notes.append("One day has two different values, so no line joins the readings.")
    if trend.not_drawn:
        notes.append("Not drawn: " + "; ".join(f"{day}, {printed or 'no value'}" for day, printed in trend.not_drawn) + ".")
    return notes
