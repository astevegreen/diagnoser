"""The issue timeline on a narrow window (`issue_timeline`): a second layout of the same figure, for a phone and for
a window narrower than the app's sidebar breakpoint.

The wide chart names each row of its records and medication panels beside the plot, which on a phone leaves the plot a
few dozen pixels. Here each name sits above its row, the titles and the hover text are wrapped, and markers of one row
that would cover each other are set one under the other. The data is the wide figure's: only where it is drawn differs.

`script` is what the chart page runs after drawing: it shows the layout for the window's width, and again when the
width changes (a phone turned on its side). It is part of the page's one inline script, which the page's policy allows
by hash (`trends.script_hashes`), so it holds no `<`.
"""

from __future__ import annotations

import textwrap
from datetime import date
from html import escape, unescape

# The widest window each layout serves, then how many characters fit a line of the title, the notes under it, a
# panel title or row name, and a hover box, and the least width its plot has in pixels.
TIERS = (
    {"max": 500, "title": 30, "notes": 48, "label": 40, "hover": 26, "plot": 270},
    {"max": 1119, "title": 52, "notes": 90, "label": 70, "hover": 44, "plot": 440},
)
_MARKER, _LANE, _LANES, _LINE = 12, 11, 4, 16  # pixels: a marker's width, a lane's step, the most lanes, a text line


def _lines(text: str, width: int) -> list[str]:
    """`text`, as Plotly is given it (escaped, lines parted by `<br>`), wrapped to `width` characters a line."""
    out = []
    for part in text.split("<br>"):
        # Wrapped unescaped, so no line ends inside an entity.
        out += [escape(line, quote=False) for line in textwrap.wrap(unescape(part), width)] or [""]
    return out


def lanes(days: list[str], gap: float) -> list[int]:
    """A lane for each day, so that two days in one lane are at least `gap` days apart. When all `_LANES` are
    taken, the one used longest ago is used again."""
    last: list[int] = []
    out = [0] * len(days)
    for i in sorted(range(len(days)), key=lambda i: days[i]):
        day = date.fromisoformat((days[i][:10] + "-01-01")[:10]).toordinal()  # a month or a year stands on its first day
        lane = next((n for n, d in enumerate(last) if day - d >= gap), None)
        if lane is None:
            lane = len(last) if len(last) < _LANES else last.index(min(last))
        last[lane:lane + 1] = [day]
        out[i] = lane
    return out


def figure(fig, panels: list[tuple[str, str, int]], title: str, notes: list[str], tier: dict):
    """A copy of the wide `fig` laid out for `tier`. `panels` are its `(name, title, height)`, top to bottom;
    `title` is escaped already, as the wide figure has it."""
    import plotly.graph_objects as go

    out = go.Figure(fig)
    first, end = (date.fromisoformat(str(d)[:10]) for d in fig.layout.xaxis.range)
    gap_days = _MARKER * max((end - first).days, 1) / tier["plot"]
    annotations, heads, heights, axes = [], [], [], []
    for n, (name, panel_title, height) in enumerate(panels, 1):
        axis, ref = f"yaxis{n if n > 1 else ''}", f"y{n if n > 1 else ''}"
        heads.append(_lines(panel_title, tier["label"]))
        if name not in ("records", "meds"):
            heights.append(min(height, 220))
            axes.append(axis)
            continue
        traces = [t for t in out.data if (t.yaxis or "y") == ref]
        rows = list(dict.fromkeys(t.y[0] for t in traces))
        cursor, centres = 0, []
        for row in rows:
            mine = [t for t in traces if t.y[0] == row]
            # A medication's bar is one row however long; only a records marker takes a lane.
            used = lanes([str(x) for t in mine for x in t.x], gap_days) if name == "records" else [0] * sum(len(t.x) for t in mine)
            label = _lines(row, tier["label"])
            top = cursor + len(label) * _LINE + _MARKER / 2 + 2
            annotations.append({"text": "<br>".join(label), "xref": "paper", "x": 0, "xanchor": "left", "yref": ref,
                                "y": cursor, "yanchor": "top", "showarrow": False, "align": "left", "font": {"size": 12}})
            for t in mine:
                here, used = used[:len(t.x)], used[len(t.x):]
                t.y = [top + lane * _LANE for lane in here]
                if name == "records":
                    t.cliponaxis = False  # a marker on the last day is wider than the room left of the edge
            deepest = max((max(t.y) for t in mine), default=top)
            centres.append((top + deepest) / 2)
            cursor = deepest + _MARKER
        heights.append(cursor)
        axes.append(axis)
        out.update_layout({axis: {"type": "linear", "autorange": False, "range": [cursor, 0], "tickmode": "array",
                                  "tickvals": centres, "showticklabels": False, "zeroline": False, "showgrid": False}})
    for t in out.data:
        if t.text is not None:
            t.text = ["<br>".join(_lines(str(s), tier["hover"])) for s in t.text]

    gaps = [len(head) * _LINE + 20 for head in heads]
    total = sum(heights) + sum(gaps[1:])
    head_lines = _lines(title, tier["title"])
    note_lines = _lines(" · ".join(notes), tier["notes"])
    # Above the plot: room for the chart's buttons, the title, the notes and the first panel's own title.
    above = 34 + len(head_lines) * 22 + len(note_lines) * _LINE + gaps[0]
    below = 70
    y = total
    for head, gap, height, axis in zip(heads, gaps, heights, axes, strict=False):
        if axis != "yaxis":
            y -= gap
        out.update_layout({axis: {"domain": [max(y - height, 0) / total, min(y / total, 1)]}})
        annotations.append({"text": "<br>".join(head), "xref": "paper", "x": 0, "xanchor": "left", "yref": "paper",
                            "y": min(y / total, 1), "yanchor": "bottom", "showarrow": False, "align": "left",
                            "font": {"size": 14}})
        y -= height
    out.layout.annotations = annotations  # replaced: update_layout would merge them into the wide ones
    out.update_xaxes(nticks=5)
    out.update_layout(
        height=above + total + below, margin={"l": 34, "r": 12, "t": above, "b": below},
        title={"text": "<br>".join(head_lines) + "<br><sup>" + "<br>".join(note_lines) + "</sup>", "x": 0,
               "xref": "container", "xanchor": "left", "y": 1, "yref": "container", "yanchor": "top",
               "pad": {"t": 34, "l": 10}, "font": {"size": 16}},
        hoverlabel={"font": {"size": 12}, "align": "left"},
    )
    return out


_SCRIPT = """
var gd = document.getElementById('{plot_id}');
var tiers = TIERS;
var wide = JSON.stringify({data: gd.data, layout: gd.layout});
var shown = '';
var apply = function () {
  var tier = tiers.find(function (t) { return window.matchMedia(t.query).matches; });
  var query = tier ? tier.query : '';
  if (query === shown) { return; }
  shown = query;
  var next = JSON.parse(tier ? JSON.stringify(tier.figure) : wide);
  gd.style.height = next.layout.height + 'px';
  Plotly.newPlot(gd, next.data, next.layout, {displaylogo: false, responsive: true});
};
tiers.forEach(function (t) { window.matchMedia(t.query).addEventListener('change', apply); });
apply();
"""


def script(fig, panels: list[tuple[str, str, int]], title: str, notes: list[str]) -> str:
    """The script for the chart page (`trends.page_html`): each tier's figure, and the switch between them."""
    tiers = ",".join(f'{{"query": "(max-width: {t["max"]}px)", "figure": {figure(fig, panels, title, notes, t).to_json()}}}'
                     for t in TIERS)
    # A "<" occurs only inside the JSON's strings, where the escape means the same.
    return _SCRIPT.replace("TIERS", f"[{tiers}]".replace("<", "\\u003c"))
