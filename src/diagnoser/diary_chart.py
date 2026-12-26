"""A diary's chart (diaries.py), the same for every kind: how many entries touch each day, and under it the question its
definition names (`Diary.chart`), one marker per entry.

A day with no entry has nothing drawn, and the title counts such days as not recorded. A day the person said had none is an
open marker on the zero line. An entry that lasted past midnight counts on each day it touches. The second panel puts an
entry at its start, a day alone at midday. An option with no place on the axis, such as "Not sure", isn't drawn, and neither
is an answer left empty; the title says how many. Nothing is joined by a line, and no range or limit is drawn.
"""

from __future__ import annotations

from datetime import date, timedelta

from diagnoser import dates, trends
from diagnoser.diaries import CHOICE, Entry, Summary, by_day

_BAR, _MARK = "#4a82bd", "#b0538f"  # 3:1 on the light and the dark canvas, as in measured_chart.py


def _hover(e: Entry) -> str:
    return "<br>".join([trends.plain(e.when), *(trends.plain(f"{a.question}: {a.words}") for a in e.answers.values())])


def _place(e: Entry, options: dict[str, int] | None, key: str) -> float | None:
    value = e.value(key)
    if not isinstance(value, str):
        return None
    return options.get(value) if options is not None else float(value)


def figure(s: Summary):
    """The Plotly figure of the summary's period, and how many panels it has."""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    diary, real = s.diary, [e for e in s.entries if not e.none]
    held, none = by_day(s.entries, s.first, s.last)
    f = diary.by_key.get(diary.chart)
    axis = [(k, words) for k, words in f.options if k not in f.off_axis] if f is not None and f.kind == CHOICE else None
    places = {k: n for n, (k, _) in enumerate(axis, 1)} if axis is not None else None
    drawn = [(e, y) for e in real if (y := _place(e, places, f.key)) is not None] if f is not None else []
    panels = 2 if drawn else 1
    fig = make_subplots(rows=panels, cols=1, shared_xaxes=True, vertical_spacing=0.14, row_heights=[0.4, 0.6][:panels],
                        subplot_titles=[f"{diary.many} on each day", trends.plain(f.axis or f.label)][:panels] if f is not None else [f"{diary.many} on each day"])
    fig.add_trace(go.Bar(
        x=[f"{d}T12:00" for d in held], y=[len(es) for es in held.values()], width=[20 * 3_600_000] * len(held), marker={"color": _BAR, "line": {"width": 0}}, showlegend=False,
        text=[f"{dates.day_words(d)}: {len(es)} {diary.one if len(es) == 1 else diary.many}" for d, es in held.items()], textposition="none", hovertemplate="%{text}<extra></extra>",
    ), row=1, col=1)
    if none:
        fig.add_trace(go.Scatter(
            x=[f"{d}T12:00" for d in none], y=[0] * len(none), mode="markers", showlegend=False, cliponaxis=False, marker={"size": 9, "symbol": "circle-open", "color": _BAR, "line": {"width": 2}},
            text=[f"{dates.day_words(d)}: {trends.plain(diary.nothing)}" for d in none], hovertemplate="%{text}<extra></extra>",
        ), row=1, col=1)
    fig.update_yaxes(rangemode="tozero", dtick=1 if s.most <= 10 else None, row=1, col=1)
    if drawn:
        fig.add_trace(go.Scatter(
            x=[e.at if len(e.at) > 10 else f"{e.at}T12:00" for e, _ in drawn], y=[y for _, y in drawn], mode="markers", showlegend=False,
            marker={"size": 10, "color": _MARK, "opacity": 0.8}, text=[_hover(e) for e, _ in drawn], hovertemplate="%{text}<extra></extra>",
        ), row=2, col=1)
        if axis is not None:
            fig.update_yaxes(range=[0.5, len(axis) + 0.5], tickmode="array", tickvals=list(range(1, len(axis) + 1)), ticktext=[trends.plain(w.split(":")[0]) for _, w in axis], row=2, col=1)
        else:
            pad = (f.high - f.low) * 0.04
            fig.update_yaxes(range=[f.low - pad, f.high + pad], row=2, col=1)
    notes = [f"{dates.day_words(s.first)} to {dates.day_words(s.last)}", f"{s.not_recorded} of {s.days} days not recorded"]
    if none:
        notes.append(f"open marker: {diary.nothing[0].lower()}{diary.nothing[1:]}")
    if f is not None and (missing := len(real) - len(drawn)):
        notes.append(f"{missing} without an answer to draw below")
    end = (date.fromisoformat(s.last) + timedelta(days=1)).isoformat()
    fig.update_xaxes(type="date", range=[s.first, end], automargin=True)
    fig.update_yaxes(automargin=True)
    fig.update_layout(
        title={"text": f"{trends.plain(diary.label)} diary<br><sup>{' · '.join(trends.plain(n) for n in notes)}</sup>"}, height=620 if panels == 2 else 360, template="plotly_white", hovermode="closest",
        margin={"l": 60, "r": 20, "t": 110, "b": 50}, paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
    )
    return fig, panels


def chart_html(s: Summary, theme: str = "", text: str = "") -> str:
    fig, panels = figure(s)
    return trends.page_html(fig, f"{s.diary.label} diary", theme=theme, text=text, panels=panels)
