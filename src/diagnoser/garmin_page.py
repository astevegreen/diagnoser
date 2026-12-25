"""The Garmin page and its chart (PLAN §6 M2b): weekly volume, distance and pace, then HRV and load.

Read from the cache, for one profile: `garmin_weekly` (per ISO week and activity type) and the Garmin rows of
`biometrics_daily`. Nothing is written and nothing is interpreted: a pace is the time over the distance of the
week's activities that have both, and the acute and chronic loads and their ratio are Garmin's own numbers.

- **The page** (script-free) is two tables, each of its own latest `WEEKS_SHOWN` weeks with data, newest first:
  the activities, a row per type; then the HRV (the mean of the nights that have one, and how many) and the load as of the week's last day
  that has one. A missing value is a dash, never a zero. A third table, the other daily measurements, gives each
  metric's weekly mean from its preferred source; under it, a day another source's value is outside its limits of
  agreement with the pick's (`biometrics.beside`) is listed with both values and the difference, and a line per
  metric and other source above the table gives the limits, or says there aren't enough days both reported yet.
- **The chart** holds every week. The three types with the most recorded time keep a colour of their own, the rest
  are "other types"; a tie goes by name, so the colours are the same on every open. Pace is drawn per type and
  not for "other types", whose paces aren't comparable. A week without activities has no bar,
  and no line crosses it.
- **The measurements chart** draws the other daily measurements (mapped wearables, `measured_series`): a panel
  per metric, because their units differ, on one shared date axis, with a line of each day's value from the
  metric's preferred source. A metric two sources hold with no pick isn't in the unified view, so it isn't drawn.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from diagnoser import biometrics, trends
from diagnoser.garmin import METRICS as GARMIN_METRICS
from diagnoser.garmin import SOURCE, iso_week
from diagnoser.issue_timeline import _rows, monday

WEEKS_SHOWN = 26
_COLOURS = ("#338ced", "#e76624", "#00a888")  # distinct in both themes and for colour-blind readers
_OTHER, OTHER = "#7d8fa8", "other types"

_BARS = ("duration_s", "distance_m", "training_load")
_LINES = ("hrv_overnight", "training_load_acute", "training_load_chronic")

_WEEKLY = """
SELECT w.iso_week, w.activity_type, w.activities, w.duration_s, w.distance_m, w.pace_s_per_km, w.training_load
FROM garmin_weekly w JOIN profiles p USING (profile_id)
WHERE p.token = ? ORDER BY w.iso_week DESC, w.activity_type
"""
_DAILY = """
SELECT b.date, b.metric, b.value FROM biometrics_daily b JOIN profiles p USING (profile_id)
WHERE p.token = ? AND b.source = ? ORDER BY b.date, b.metric
"""


_MEASURED = """
SELECT b.date, b.source, b.metric, b.value, b.unit FROM v_biometrics_daily_unified b JOIN profiles p USING (profile_id)
WHERE p.token = ? ORDER BY b.date, b.metric
"""


def measured_series(conn: sqlite3.Connection, profile: str) -> list[dict]:
    """The other daily measurements (mapped wearables), a series per metric from its preferred source, by metric name.

    Garmin's own HRV and load are in the tables and chart above, so they are left out here. A metric two sources
    hold with no pick isn't in the view: it is listed for the Source map page instead.
    """
    series: dict[str, dict] = {}
    for r in _rows(conn, _MEASURED, profile):
        if r["source"] == SOURCE and r["metric"] in GARMIN_METRICS:
            continue
        s = series.setdefault(r["metric"], {"metric": r["metric"], "label": biometrics.label(r["metric"]), "unit": r["unit"] or "",
                                            "source": r["source"], "vendor": biometrics.is_vendor(r["metric"]), "days": {}})
        s["days"][r["date"]] = r["value"]
    return [series[m] for m in sorted(series)]


def measurements(conn: sqlite3.Connection, profile: str) -> dict:
    """Weekly means of the other daily measurements (`measured_series`), and whether there is a chart of them.

    `agreement` is `biometrics.beside` for the metrics in the table; a row's `beside` holds, per column, that
    week's days on which another source's value is outside its limits of agreement with the pick's.
    """
    series = measured_series(conn, profile)
    weeks: dict[str, dict[str, list[float]]] = {}
    for s in series:
        for day, value in s["days"].items():
            weeks.setdefault(iso_week(date.fromisoformat(day)), {}).setdefault(s["metric"], []).append(value)
    columns = [{k: s[k] for k in ("metric", "label", "unit", "source", "vendor")} for s in series]
    agreement = [a for a in biometrics.beside(conn, profile) if a["metric"] in {c["metric"] for c in columns}]
    flagged: dict[str, dict[str, list[dict]]] = {}  # week -> metric -> the days shown beside the pick
    for a in agreement:
        for day, d in a["days"].items():
            flagged.setdefault(iso_week(date.fromisoformat(day)), {}).setdefault(a["metric"], []).append({"date": day, "source": a["source"]} | d)
    rows = [{"iso_week": w, "monday": monday(w),
             "values": [(sum(v) / len(v), len(v)) if (v := by.get(c["metric"])) else None for c in columns],
             "beside": [sorted(flagged.get(w, {}).get(c["metric"], []), key=lambda d: (d["date"], d["source"])) for c in columns]}
            for w, by in sorted(weeks.items(), reverse=True)[:WEEKS_SHOWN]]
    unpicked = [m["label"] for m in biometrics.sources_by_metric(conn, profile) if not m["pick"]]
    return {"columns": columns, "rows": rows, "unpicked": unpicked, "chart": bool(series), "agreement": agreement,
            "min_paired": biometrics.MIN_PAIRED_DAYS, "loa_z": biometrics.LOA_Z}


def type_name(key: str) -> str:
    return key.replace("_", " ")


def clock(seconds: float | None) -> str | None:
    """A time as h:mm (a minute or more is rounded to the minute)."""
    if seconds is None:
        return None
    minutes = round(seconds / 60)
    return f"{minutes // 60}:{minutes % 60:02d}"


def pace_text(seconds: float | None) -> str | None:
    """A pace as m:ss per km."""
    if seconds is None:
        return None
    s = round(seconds)
    return f"{s // 60}:{s % 60:02d}"


def weekly(conn: sqlite3.Connection, profile: str) -> list[dict]:
    return [w | {"monday": monday(w["iso_week"])} for w in _rows(conn, _WEEKLY, profile)]


def daily(conn: sqlite3.Connection, profile: str) -> dict[str, dict[str, float]]:
    """metric -> {date: value}, the Garmin rows only."""
    out: dict[str, dict[str, float]] = {}
    for r in _rows(conn, _DAILY, profile, SOURCE):
        out.setdefault(r["metric"], {})[r["date"]] = r["value"]
    return out


def _wellness(by_metric: dict[str, dict[str, float]]) -> list[dict]:
    """One row per ISO week with any HRV or load, newest first."""
    weeks: dict[str, dict] = {}
    for metric, days in by_metric.items():
        for day, value in days.items():
            week = weeks.setdefault(iso_week(date.fromisoformat(day)), {"hrv": []})
            if metric == "hrv_overnight":
                week["hrv"].append(value)
            elif day >= week.get(f"{metric}_day", ""):  # the week's last day that has one
                week[metric], week[f"{metric}_day"] = value, day
    out = []
    for name, w in sorted(weeks.items(), reverse=True):
        nights = w["hrv"]
        out.append({"iso_week": name, "monday": monday(name), "nights": len(nights), "hrv": sum(nights) / len(nights) if nights else None,
                    "acute": w.get("training_load_acute"), "chronic": w.get("training_load_chronic"), "acwr": w.get("acwr")})
    return out


def page_model(conn: sqlite3.Connection | None, profile: str) -> dict:
    if conn is None:
        return {"cache": False}
    rows, by_metric = weekly(conn, profile), daily(conn, profile)
    wellness = _wellness(by_metric)
    names = sorted({w["iso_week"] for w in rows}, reverse=True)
    shown = set(names[:WEEKS_SHOWN])
    activities = [w | {"type": type_name(w["activity_type"]), "time": clock(w["duration_s"]), "pace": pace_text(w["pace_s_per_km"]),
                       "km": w["distance_m"] / 1000 if w["distance_m"] is not None else None}
                  for w in rows if w["iso_week"] in shown]
    return {"cache": True, "activities": activities, "wellness": wellness[:WEEKS_SHOWN], "weeks_shown": WEEKS_SHOWN,
            "measured": measurements(conn, profile),
            "more": max(len(names), len(wellness)) > WEEKS_SHOWN, "any": bool(rows or wellness),
            "chart": any(w[k] for w in rows for k in _BARS) or any(by_metric.get(m) for m in _LINES)}


def colours(rows: list[dict]) -> dict[str, str]:
    """The types with a colour of their own, the most recorded time first."""
    time: dict[str, float] = {}
    for w in rows:
        time[w["activity_type"]] = time.get(w["activity_type"], 0) + (w["duration_s"] or 0)
    return dict(zip(sorted(time, key=lambda t: (-time[t], t)), _COLOURS))


def _with_gaps(days: dict[str, float]) -> tuple[list[str], list[float | None]]:
    """The days and values, with an empty point after each run of days, so a line never crosses a gap."""
    xs: list[str] = []
    ys: list[float | None] = []
    for day, value in sorted(days.items()):
        if xs and (after := (date.fromisoformat(xs[-1]) + timedelta(days=1)).isoformat()) != day:
            xs.append(after)
            ys.append(None)
        xs.append(day)
        ys.append(value)
    return xs, ys


def _paced(rows: list[dict]) -> list[dict | None]:
    """The weeks in order, with a None where one or more weeks are missing between two."""
    out: list[dict | None] = []
    for w in sorted(rows, key=lambda w: w["iso_week"]):
        if out and w["monday"] - out[-1]["monday"] > timedelta(days=7):
            out.append(None)
        out.append(w)
    return out


def chart_html(conn: sqlite3.Connection, profile: str, theme: str = "", text: str = "") -> str | None:
    """The standalone chart page, or None with nothing to draw; the route gives it the policy `trends.chart_csp` computes.
    `theme` is the Appearance pick (`trends.chart_css`)."""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    rows, by_metric = weekly(conn, profile), daily(conn, profile)
    own = colours(rows)
    chart_name = lambda key: trends.plain(type_name(key))  # Plotly reads a few tags in names and hover text
    panels = []  # (title, traces)

    def mid(w: dict) -> str:
        return f"{w['monday'] + timedelta(days=3)}T12:00"  # a bar is centred on its x

    legend: set[str] = set()

    def first_time(name: str) -> bool:
        new = name not in legend
        legend.add(name)
        return new

    def bars(key: str, scale: float, unit: str) -> list:
        sums: dict[str, dict[str, float]] = {}
        at = {}
        for w in rows:
            if w[key] is not None:
                name = chart_name(w["activity_type"]) if w["activity_type"] in own else OTHER
                week = sums.setdefault(name, {})
                week[w["iso_week"]] = week.get(w["iso_week"], 0) + w[key] * scale
                at[w["iso_week"]] = w
        out = []
        for name, colour in [*((chart_name(t), c) for t, c in own.items()), (OTHER, _OTHER)]:
            if any(sums.get(name, {}).values()):
                weeks = sorted(sums[name])
                out.append(go.Bar(
                    x=[mid(at[w]) for w in weeks], y=[sums[name][w] for w in weeks], width=[6 * 86_400_000] * len(weeks), name=name,
                    legendgroup=name, showlegend=first_time(name), marker={"color": colour, "line": {"width": 0}}, textposition="none",
                    text=[f"{w} (from {at[w]['monday']}): {name} {sums[name][w]:.1f} {unit}" for w in weeks],
                    hovertemplate="%{text}<extra></extra>",
                ))
        return out

    def add(title: str, traces: list) -> None:
        if traces:
            panels.append((title, traces))

    add("time per week (hours)", bars("duration_s", 1 / 3600, "h"))
    add("distance per week (km)", bars("distance_m", 1 / 1000, "km"))
    pace = []
    for t, colour in own.items():
        paced = _paced([w for w in rows if w["activity_type"] == t and w["pace_s_per_km"] is not None])
        if paced:
            name = chart_name(t)
            pace.append(go.Scatter(
                x=[w and mid(w) for w in paced], y=[w and w["pace_s_per_km"] / 60 for w in paced], connectgaps=False, mode="lines+markers", name=name, legendgroup=name,
                showlegend=first_time(name), line={"color": colour, "width": 2}, marker={"size": 8, "color": colour},
                text=[f"{w['iso_week']}: {name} {pace_text(w['pace_s_per_km'])} per km" if w else "" for w in paced],
                hovertemplate="%{text}<extra></extra>",
            ))
    add("pace per week (minutes per km)", pace)
    add("training load per week (Garmin)", bars("training_load", 1, "load"))

    def line(metric: str, name: str, colour: str, unit: str, dash: str, legend_entry: bool):
        xs, ys = _with_gaps(by_metric.get(metric, {}))
        if not xs:
            return []
        return [go.Scatter(x=xs, y=ys, mode="lines+markers" if len(xs) < 60 else "lines", name=name, showlegend=legend_entry,
                           line={"color": colour, "width": 2, "dash": dash}, marker={"size": 6, "color": colour}, connectgaps=False,
                           text=[f"{name} {y:g}{unit}" if y is not None else "" for y in ys],
                           hovertemplate="%{x}<br>%{text}<extra></extra>")]

    add("overnight HRV (ms)", line("hrv_overnight", "HRV", _COLOURS[0], " ms", "solid", False))
    add("acute and chronic load (Garmin)", [*line("training_load_acute", "acute load", _COLOURS[0], "", "solid", True),
                                            *line("training_load_chronic", "chronic load", _OTHER, "", "dash", True)])
    if not panels:
        return None
    gap, height = 46, 170
    total = height * len(panels) + gap * (len(panels) - 1)
    fig = make_subplots(rows=len(panels), cols=1, shared_xaxes=True, vertical_spacing=gap / total if len(panels) > 1 else 0,
                        subplot_titles=[t for t, _ in panels])
    for n, (title, traces) in enumerate(panels, 1):
        for t in traces:
            fig.add_trace(t, row=n, col=1)
        if not title.startswith(("pace", "overnight")):
            fig.update_yaxes(rangemode="tozero", row=n, col=1)
    fig.update_xaxes(type="date")
    fig.update_yaxes(automargin=True)
    fig.update_layout(
        title={"text": "Garmin by week<br><sup>weeks run Monday to Sunday · as of the last rebuild</sup>"}, height=total + 190, barmode="stack",
        template="plotly_white", hovermode="closest", margin={"l": 60, "r": 20, "t": 140, "b": 50},
        legend={"orientation": "h", "y": 1 + 30 / total, "yanchor": "bottom", "yref": "paper", "x": 0, "xanchor": "left"},
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
    )
    return trends.page_html(fig, "Garmin by week", theme=theme, text=text, panels=len(panels))


def measured_chart_html(conn: sqlite3.Connection, profile: str, theme: str = "", text: str = "") -> str | None:
    """The standalone chart of the other daily measurements, one panel per metric, or None with nothing to draw.

    A panel each, because the units differ (kg, bpm, steps): one axis would flatten all but the largest. The
    panels share the date axis, so a change in one lines up with the others. The route gives it the policy
    `trends.chart_csp` computes; `theme` is the Appearance pick (`trends.chart_css`).
    """
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    series = measured_series(conn, profile)
    if not series:
        return None
    titles = []
    for s in series:
        unit = f" ({s['unit']})" if s["unit"] else ""
        titles.append(trends.plain(f"{s['label']}{unit} · {s['source']}{' · vendor score' if s['vendor'] else ''}"))
    gap, height = 46, 150
    total = height * len(series) + gap * (len(series) - 1)
    fig = make_subplots(rows=len(series), cols=1, shared_xaxes=True, vertical_spacing=gap / total if len(series) > 1 else 0,
                        subplot_titles=titles)
    for n, s in enumerate(series, 1):
        xs, ys = _with_gaps(s["days"])
        colour = _COLOURS[(n - 1) % len(_COLOURS)]
        name, unit = trends.plain(s["label"]), f" {s['unit']}" if s["unit"] else ""
        fig.add_trace(go.Scatter(
            x=xs, y=ys, mode="lines+markers" if len(s["days"]) < 60 else "lines", name=name, showlegend=False, connectgaps=False,
            line={"color": colour, "width": 2}, marker={"size": 6, "color": colour},
            text=[f"{name} {y:g}{trends.plain(unit)}" if y is not None else "" for y in ys], hovertemplate="%{x}<br>%{text}<extra></extra>",
        ), row=n, col=1)
    fig.update_xaxes(type="date")
    fig.update_yaxes(automargin=True)
    fig.update_layout(
        title={"text": "Other daily measurements<br><sup>a line per metric, from its preferred source, in standard units · as of the last rebuild</sup>"},
        height=total + 150, template="plotly_white", hovermode="closest", margin={"l": 60, "r": 20, "t": 110, "b": 50},
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
    )
    return trends.page_html(fig, "Other daily measurements", theme=theme, text=text, panels=len(series))
