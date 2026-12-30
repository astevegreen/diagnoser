"""The chart that body scans (body_scans.py), gut microbiome reports (microbiome.py), vital signs (vital_signs.py) and tests' numbers (test_numbers.py) share: printed values over time,
a line only through the readings the caller says belong together, and dashed lines for the ranges the reports printed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass
class Point:
    day: str
    value: float  # in the chart's unit
    comparator: str | None
    printed: str  # the value and unit as the report prints them
    name: str
    method: str | None
    low: float | None
    high: float | None
    doc_id: str
    source_kind: str | None
    unit: str = ""  # the printed unit, folded to one spelling
    slack: float = 0.0  # half the last printed digit, in the chart's unit
    also_in: list[str] = field(default_factory=list)  # other documents printing this same reading
    typed: bool = False  # typed on the page: no document, and `printed` is as typed
    note: str = ""  # what else the hover text says
    figures: str = ""  # the number as printed or typed, when it is in the chart's unit already; "" when converted
    mark: str = ""  # `trust.mark`: how the value arrived when nobody checked it; "" once any report of it was checked
    reading: object = None  # the same for the two numbers of one blood pressure; None when nothing ties this one to another


@dataclass
class Line:
    label: str
    points: list[Point]  # oldest first
    joined: bool  # False: open markers and no line, since nothing says the readings belong together
    range_line: bool = True  # False: a printed range is a mark at its own reading, not a line to the next one


_COLOURS = ("#636efa", "#1b9e77", "#d9822b", "#b0538f", "#7d8fa8", "#a6761d")  # 3:1 on the light and the dark canvas
_SHAPES = ("circle", "square", "diamond", "cross")  # the next one once the colours have all been used
_SYMBOLS = {"<": "triangle-down", "<=": "triangle-down", ">": "triangle-up", ">=": "triangle-up"}


def draw(lines: list[Line], *, title: str, unit: str, axis: str, day_title: str, shown: Callable[[Point], str]):
    """The Plotly figure. `shown` gives a point's value as its hover text says it; `axis` names the values when there is no unit."""
    import plotly.graph_objects as go

    from diagnoser.trends import plain

    fig = go.Figure()
    unit = plain(unit)
    for n, line in enumerate(lines):
        colour, label, points = _COLOURS[n % len(_COLOURS)], plain(line.label), line.points
        shape = _SHAPES[n // len(_COLOURS) % len(_SHAPES)]
        days = [p.day for p in points]
        for word, bounds in (("low", [p.low for p in points]), ("high", [p.high for p in points])):
            if any(b is not None for b in bounds):
                fig.add_trace(go.Scatter(
                    x=days, y=bounds, name=f"printed range, {word} · {label}", mode="lines+markers" if line.range_line else "markers", connectgaps=False, hoverinfo="skip",
                    line={"dash": "dash", "width": 1, "shape": "hv", "color": colour},
                    marker={"symbol": "line-ew", "size": 12, "line": {"width": 1.5, "color": colour}},
                ))
        text = []
        for p in points:
            also = f"<br>also printed in {', '.join(p.also_in)}" if p.also_in else ""
            source = "typed on the page" if p.typed else p.doc_id
            text.append(f"{plain(shown(p))} · {plain(p.method or line.label) if line.joined else label}"
                        f"<br>{'typed' if p.typed else 'printed'} as {plain(p.name)} {plain(p.printed)} · {source}{also}" + (f"<br>{plain(p.note)}" if p.note else "") + (f"<br>{p.mark}" if p.mark else ""))
        fig.add_trace(go.Scatter(
            x=days, y=[p.value for p in points], name=label, mode="lines+markers" if line.joined else "markers", text=text,
            marker={"size": 9, "color": colour, "symbol": [_SYMBOLS.get(p.comparator or "", shape) + ("" if line.joined else "-open") for p in points]},
            line={"color": colour}, hovertemplate="%{x}<br>%{text}<extra></extra>", showlegend=True,
        ))
    fig.update_layout(
        title=plain(title) + (f" ({unit})" if unit else ""), xaxis_title=day_title, yaxis_title=unit or plain(axis),
        template="plotly_white", hovermode="closest", margin={"l": 60, "r": 20, "t": 60, "b": 50},
        legend={"orientation": "h", "y": -0.2}, paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
    )
    return fig
