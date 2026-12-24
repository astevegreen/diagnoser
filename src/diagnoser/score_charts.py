"""The printed scores of questionnaires over time: the `questionnaires` rows (questionnaires.py) that a chart can draw.

One chart holds one questionnaire, subscale and printed maximum, as one line: a score out of 27 never shares a line with
one out of 100, with a percent, or with one whose maximum isn't printed. Initials alone don't make two questionnaires one:
"Pain intensity (VAS)" and "Fatigue severity (VAS)" are two charts. A bare "NDI" joins the one full name that the person's
documents print with those initials, and stays apart when they print two. A few well-known names (`_KNOWN`) always join.

Nothing is converted and no severity band is drawn: the severity a document prints is in the hover text and the table. A
score in words, or one with no full date, is listed with the reason. Everything is read from the cache, for the owner's
own page.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass, field

from diagnoser.checks import to_number
from diagnoser.dates import is_iso_day
from diagnoser.measured_chart import Line, Point, draw
from diagnoser.questionnaires import codes, percent, printed

CHART_PATTERN = r"[0-9a-f]{16}"
# Initials, and how a full name printed with them begins.
_KNOWN = {"phq9": "patienthealthquestionnaire", "phq2": "patienthealthquestionnaire", "gad7": "generali", "auditc": "alcoholuse"}
_TOTAL = {"total", "totalscore", "score", "overall", "overallscore"}


@dataclass
class Chart:
    key: str
    instrument: str  # as the latest document prints it, like the subscale
    subscale: str | None
    scale: str  # "out of 27", "%" or "maximum not printed"
    points: list[Point] = field(default_factory=list)  # oldest first
    severity: str | None = None  # the words printed with the last of `points`

    @property
    def title(self) -> str:
        return " · ".join(p for p in (self.instrument, self.subscale) if p)


_ROWS = """
SELECT q.id, q.doc_id, q.instrument, q.subscale, substr(q.answered_at, 1, 10) AS day, q.score_raw, q.score_num, q.score_max, q.severity,
       d.source_kind, d.doc_type, d.doc_date
FROM questionnaires q JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id) WHERE p.token = ? ORDER BY q.id
"""


def _key(text: str | None) -> str:
    return re.sub(r"[\W_]+", "", (text or "").casefold())


def _named(rows) -> dict[str, str]:
    """Each printed instrument name, and the key of the questionnaire it is."""
    said = {r["instrument"]: [_key(n) for n in codes(r["instrument"])] or [""] for r in rows}
    full: dict[str, set[str]] = {}
    for names in said.values():
        if len(names) > 1:
            full.setdefault(names[0], set()).add(names[1])
    out = {}
    for name, names in said.items():
        initials, longs = names[0], full.get(names[0], set())
        if len(names) > 1:
            out[name] = initials if names[1].startswith(_KNOWN.get(initials, "\0")) else f"{initials} {names[1]}"
        else:
            out[name] = f"{initials} {next(iter(longs))}" if len(longs) == 1 and initials not in _KNOWN else initials
    return out


def _measure(r, named: dict[str, str]) -> tuple:
    part = _key(r["subscale"])
    top = to_number(r["score_max"])
    return (named[r["instrument"]], "" if part in _TOTAL else part, "%" if percent(r["score_raw"]) else "", top)


def _scale(at: tuple, r) -> str:
    return "%" if at[2] else f"out of {r['score_max']}" if at[3] is not None else "maximum not printed"


def score_charts(conn: sqlite3.Connection, profile: str) -> dict:
    """The profile's `charts`, and the scores that aren't charted (`left_out`), each with the reason. One score printed in
    several documents is one point. Empty in a cache from before the table."""
    try:
        rows = conn.execute(_ROWS, (profile,)).fetchall()
    except sqlite3.OperationalError:
        return {"charts": [], "left_out": []}
    named = _named(rows)
    held: dict[tuple, list] = {}
    left_out = []
    for r in rows:
        why = "the score isn't one number" if r["score_num"] is None else None if is_iso_day(r["day"]) else "no full date"
        if why:
            left_out.append(dict(r) | {"why": why, "printed": printed(dict(r))})
        else:
            held.setdefault(_measure(r, named), []).append(r)
    charts = []
    for at, own in held.items():
        own.sort(key=lambda r: (r["day"], r["id"]))
        points: dict[tuple, Point] = {}
        severity: dict[tuple, str | None] = {}
        for r in own:
            same = (r["day"], r["score_num"])
            severity[same] = severity.get(same) or r["severity"]
            if same not in points:
                points[same] = Point(r["day"], r["score_num"], None, printed(dict(r)), r["instrument"], None, None, None, r["doc_id"], r["source_kind"],
                                     note=f"printed severity: {r['severity']}" if r["severity"] else "")
            elif r["doc_id"] != points[same].doc_id and r["doc_id"] not in points[same].also_in:
                points[same].also_in.append(r["doc_id"])
        last = own[-1]
        key = hashlib.sha256("\x1f".join(map(str, at)).encode("utf-8")).hexdigest()[:16]
        charts.append(Chart(key, last["instrument"], last["subscale"], _scale(at, last), list(points.values()), severity[list(points)[-1]]))
    return {"charts": sorted(charts, key=lambda c: (_key(c.instrument), _key(c.subscale), c.scale)), "left_out": left_out}


def find(conn: sqlite3.Connection, profile: str, key: str) -> Chart | None:
    return next((c for c in score_charts(conn, profile)["charts"] if c.key == key), None)


def figure(chart: Chart):
    """The chart's Plotly figure. Two scores on one day get open markers and no line: nothing says which it would go through."""
    joined = len({p.day for p in chart.points}) == len(chart.points)
    return draw([Line(chart.title, chart.points, joined)], title=chart.title, unit=chart.scale, axis="score", day_title="date answered",
                shown=lambda p: p.printed)
