"""The M1 output on the page (PLAN §6 M1 Output): a trend chart per test, a timeline, and the open follow-ups.

Everything is read from the cache (`rebuild` makes it), read-only, for one
profile at a time. A test's series is its canonical lab rows (`duplicate_of`
empty) that have a LOINC code, a value in the standard unit and a collection
day, so a draw reported by the vendor and by FHIR is one point.

The chart is Plotly HTML that loads the library once from this page's own
`/static/plotly-<hash>.min.js` (bundled with the plotly package, so it opens
with no network), cached by the browser because its name changes with its
content. The page's CSP allows no scripts, so the chart's route sends its own
policy, allowing exactly the library and Plotly's one inline script by their
hashes (`script_hashes`, which refuses a chart with any other script); the
library's tag carries the same hash as `integrity`. The chart's CSS takes the page's light or dark colours, as
the owner's Appearance pick says (`chart_css`).

Under the chart, a medication strip draws the profile's medication periods
(the medication log, PLAN §5.2) that may touch the chart's days, one bar per
period on a row per item. A date known only to the month or year draws its
uncertain span as a thin dotted line; a period still running ends at the last
result. `signals.TABLE` would highlight the items a test is known to be affected
by: that table is medical, so it is the owner's, and it is empty.

Nothing here says what a value means. The chart shows the values and the range
printed with each result; reading them is the owner's and the clinician's.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
from collections import Counter
from datetime import date
from functools import lru_cache
from html import escape
from pathlib import Path

from diagnoser import signals

LOINC_PATTERN = r"\d{1,7}-\d"

# The owner's curated signal table lives in signals.TABLE (empty until supplied).
_BAR, _BAR_SIGNAL = "#7d8fa8", "#d9822b"
_SCRIPT = re.compile(r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.S)

# The chart's colours are the page's own tokens (static/app.css: --canvas, --ink-2, --ink, --line), so a chart
# opened in its own tab looks like the page it came from. CSS alone (no script) sets them over Plotly's own:
# transparent backgrounds, then the page, text and grid lines in the light set, or the dark set on top.
_FONT = '"Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif'
_LIGHT = {"canvas": "#f5f3ee", "text": "#565c64", "title": "#1b1f24", "grid": "#e2ded6"}
_DARK = {"canvas": "#111214", "text": "#a9a7a1", "title": "#eceae5", "grid": "#2a2b30"}


def themed(light: str, dark: str, theme: str) -> str:
    """The light rules, then the dark ones: always for Dark, never for Light, and for Auto (theme "") when
    Windows is dark. `theme` is the owner's Appearance pick, as `serve.app._theme` reads it."""
    if theme == "light":
        return light
    if theme == "dark":
        return light + dark
    return f"{light}@media (prefers-color-scheme: dark) {{ {dark} }}"


def chart_css(theme: str = "", panels: int = 2) -> str:
    """The chart page's CSS for `panels` stacked plots (each axis past the second is named for its number)."""
    axes = ["", *map(str, range(2, max(panels, 2) + 1))]
    text = ", ".join([f".{a}{n}tick text, .g-{a}{n}title text" for n in axes for a in "xy"] + [".legend text", ".annotation text"])

    def colours(c: dict) -> str:
        return (f"body {{ background: {c['canvas']}; }} {text} {{ fill: {c['text']} !important; }} "
                f".g-gtitle text {{ fill: {c['title']} !important; }} "
                f".gridlayer path, .zerolinelayer path {{ stroke: {c['grid']} !important; }} ")

    dark = colours(_DARK) + ".legend .bg { fill: transparent !important; } .modebar-btn path { fill: #8d8b86 !important; }"
    return f"body {{ margin: 0; font-family: {_FONT}; }} " + themed(colours(_LIGHT), dark, theme)


@lru_cache(maxsize=1)
def plotly_js() -> tuple[bytes, str, str]:
    """The bundled plotly.min.js: its bytes, its route, and its CSP hash source."""
    from plotly.offline import get_plotlyjs

    body = get_plotlyjs().encode("utf-8")
    digest = hashlib.sha256(body)
    return body, f"/static/plotly-{digest.hexdigest()[:16]}.min.js", f"sha256-{base64.b64encode(digest.digest()).decode('ascii')}"

_SERIES = """
SELECT substr(r.collected_at, 1, 10) AS day, r.value_std, r.comparator, r.ref_low_std, r.ref_high_std,
       r.analyte_raw, r.unit_std, r.doc_id, d.source_kind, d.doc_type, d.authored_by
FROM lab_results r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ? AND r.loinc = ? AND r.duplicate_of IS NULL AND r.value_std IS NOT NULL
  AND r.collected_at IS NOT NULL AND r.collected_at != ''
ORDER BY day, r.id
"""


def open_cache(db: Path) -> sqlite3.Connection | None:
    if not db.exists():
        return None
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only = ON")
    conn.row_factory = sqlite3.Row
    return conn


def profiles(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT token FROM profiles ORDER BY token")]


def tests(conn: sqlite3.Connection, profile: str) -> list[dict]:
    """One entry per LOINC code with a series: its most common printed name, standard unit, count and latest point."""
    rows = conn.execute(
        """
        SELECT r.loinc, r.analyte_raw, r.unit_std, substr(r.collected_at, 1, 10) AS day, r.value_std, r.comparator
        FROM lab_results r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
        WHERE p.token = ? AND r.loinc IS NOT NULL AND r.duplicate_of IS NULL AND r.value_std IS NOT NULL
          AND r.collected_at IS NOT NULL AND r.collected_at != ''
        ORDER BY r.loinc, day, r.id
        """,
        (profile,),
    ).fetchall()
    by_code: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        by_code.setdefault(r["loinc"], []).append(r)
    out = []
    for code, rs in by_code.items():
        last = rs[-1]
        out.append({
            "loinc": code, "name": _name(rs), "unit": last["unit_std"], "points": len(rs),
            "first": rs[0]["day"], "last": last["day"], "latest": _shown(last["comparator"], last["value_std"]),
        })
    return sorted(out, key=lambda t: t["name"].casefold())


def _name(rows) -> str:
    return Counter(r["analyte_raw"] for r in rows).most_common(1)[0][0]


def _shown(comparator: str | None, value: float) -> str:
    return f"{comparator or ''}{value:g}"


def series(conn: sqlite3.Connection, profile: str, loinc: str) -> list[sqlite3.Row]:
    return conn.execute(_SERIES, (profile, loinc)).fetchall()


def med_periods(conn: sqlite3.Connection, profile: str, first: str, last: str) -> list[dict]:
    """The profile's medication periods that may touch [first, last], or none in a cache from before the log."""
    from diagnoser import regimen

    try:
        periods = regimen._periods(conn, profile)
    except sqlite3.OperationalError:
        return []
    return [p for p in periods if regimen._may_overlap(p, first, last)]


def _ingredients(period: dict) -> set[str]:
    """The item's ingredient names, casefolded (`rxcui_ingredients` holds {name, rxcui} per ingredient)."""
    try:
        items = json.loads(period.get("rxcui_ingredients") or "[]")
    except ValueError:
        return set()
    if not isinstance(items, list):
        return set()
    return {i["name"].casefold() for i in items if isinstance(i, dict) and isinstance(i.get("name"), str)}


def _when(date: str | None, precision: str | None) -> str:
    return "unknown" if not date or precision == "unknown" else date


def _strip_segments(p: dict, first: str, last: str) -> list[tuple[str, str, bool]]:
    """(from, to, certain) spans of one period, clipped to [first, last]: dotted where a date's precision leaves it open."""
    (s_lo, s_hi), stop = p["start_bounds"], p["stop_bounds"]
    e_lo, e_hi = stop if stop is not None else (last, last)
    s_hi, e_lo = min(s_hi, e_hi), max(e_lo, s_lo)  # neither uncertain span reaches past the other end
    dotted = []
    for a, b in ((s_lo, s_hi), (e_lo, e_hi)):
        a, b = max(a, first), min(b, last)
        if a < b and (a, b, False) not in dotted:  # a start and stop in one month draw one span
            dotted.append((a, b, False))
    a, b = max(s_hi, first), min(e_lo, last)
    if a < b or (a == b and s_hi <= e_lo and not any(x <= a <= y for x, y, _ in dotted)):
        # A bar; or a point for a dose given once, or a bar the chart's range cuts down to one day.
        dotted.append((a, b, True))
    return sorted(dotted)


def plain(text: str) -> str:
    """Text from the owner or a document, so that Plotly draws it as typed: it reads a few HTML tags, links among them."""
    return escape(text, quote=False)


def _add_strip(fig, loinc: str, periods: list[dict], first: str, last: str, row: int = 2) -> None:
    import plotly.graph_objects as go

    signal = {signals.fold(i) for s in signals.TABLE if loinc in s.loincs for i in s.ingredients}
    for p in periods:
        dose = plain(f" {p['dose_amount']:g} {p['dose_unit'] or ''}".rstrip()) if p["dose_amount"] is not None else ""
        name = plain(p["name_entered"])
        hover = (f"{name}{dose}<br>from {_when(p['start_date'], p['start_precision'])} to "
                 f"{_when(p['stop_date'], p['stop_precision']) if p['stop_precision'] else 'now (still taken)'}"
                 f"{' (as planned)' if p.get('planned_ranges') else ''}")
        colour = _BAR_SIGNAL if signal & _ingredients(p) else _BAR
        for a, b, certain in _strip_segments(p, first, last):
            fig.add_trace(go.Scatter(
                x=[a, b], y=[name, name], mode="lines" if a < b else "markers", showlegend=False, text=[hover, hover],
                marker={"color": colour, "size": 10, "symbol": "diamond"},
                line={"color": colour, "width": 10 if certain else 3, "dash": "solid" if certain else "dot"},
                hovertemplate="%{text}<extra></extra>",
            ), row=row, col=1)


def chart_html(loinc: str, rows: list[sqlite3.Row], periods: list[dict] = (), theme: str = "") -> str:
    """A standalone HTML page with one Plotly chart: the values, dashed lines for the printed range, and the
    medication strip under it when `periods` has any. `theme` is the Appearance pick (`chart_css`)."""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    name, unit = _name(rows), rows[-1]["unit_std"] or ""
    shown, shown_unit = plain(name), plain(unit)  # a printed name is the document's text: Plotly would read tags in it
    days = [r["day"] for r in rows]
    symbols = {"<": "triangle-down", "<=": "triangle-down", ">": "triangle-up", ">=": "triangle-up"}
    strip = bool(periods)
    if strip:
        fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.06,
                            row_heights=[0.7, 0.3], subplot_titles=("", "medications (from the medication log)"))
        on_chart = {"row": 1, "col": 1}
    else:
        fig, on_chart = go.Figure(), {}
    for label, key in (("printed range, low", "ref_low_std"), ("printed range, high", "ref_high_std")):
        ys = [r[key] for r in rows]
        if any(y is not None for y in ys):
            fig.add_trace(go.Scatter(x=days, y=ys, name=label, mode="lines", line={"dash": "dash", "width": 1, "shape": "hv"},
                                     connectgaps=False, hoverinfo="skip"), **on_chart)
    def _is_self(r) -> bool:
        try:
            return r["authored_by"] == "self"
        except (KeyError, IndexError):
            return False

    def _marker_symbol(r) -> str:
        base = symbols.get(r["comparator"] or "", "circle")
        return f"{base}-open" if _is_self(r) else base

    def _point_text(r) -> str:
        tail = " · your note" if _is_self(r) else ""
        return f"{_shown(r['comparator'], r['value_std'])} {shown_unit} · {r['source_kind']} · {r['doc_id']}{tail}"

    fig.add_trace(go.Scatter(
        x=days, y=[r["value_std"] for r in rows], name=shown, mode="lines+markers",
        marker={"size": 9, "symbol": [_marker_symbol(r) for r in rows]},
        text=[_point_text(r) for r in rows],
        hovertemplate="%{x}<br>%{text}<extra></extra>",
    ), **on_chart)
    fig.update_layout(
        title=f"{shown} ({shown_unit}) · LOINC {loinc}",
        template="plotly_white", hovermode="closest", margin={"l": 60, "r": 20, "t": 60, "b": 50},
        legend={"orientation": "h", "y": -0.2}, paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
    )
    if strip:
        _add_strip(fig, loinc, list(periods), min(days), max(days))
        fig.update_yaxes(title_text=shown_unit, row=1, col=1)
        fig.update_yaxes(type="category", autorange="reversed", row=2, col=1)
        fig.update_xaxes(title_text="collection day", row=2, col=1)
    else:
        fig.update_layout(xaxis_title="collection day", yaxis_title=shown_unit)
    return page_html(fig, name, theme=theme)


def page_html(fig, title: str, *, theme: str = "", panels: int = 2) -> str:
    """The figure as a standalone page: the library from this page's own route, and the page's colours for the
    Appearance pick by CSS alone (`chart_css`)."""
    page = fig.to_html(full_html=True, include_plotlyjs=False, include_mathjax=False,
                       config={"displaylogo": False, "responsive": True}, div_id="chart")
    _, src, sri = plotly_js()
    theme = theme if theme in ("light", "dark") else ""
    head = (f'<head><title>{escape(title)} · Diagnoser</title><meta name="color-scheme" content="{theme or "light dark"}">'
            f'<style>{chart_css(theme, panels)}</style><script src="{src}" integrity="{sri}"></script>')
    return page.replace("<head>", head, 1)


def script_hashes(html: str) -> list[str]:
    """The CSP hash sources for the chart's two scripts: the bundled library by its integrity hash, and the one
    inline script Plotly writes (`Plotly.newPlot`) by its body.

    Anything else is refused rather than hashed: another script with a `src`, a second inline script, or an
    inline script holding a `<`. Plotly writes the figure JSON with `<`, `>` and `/` escaped (`\\u003c`...), so
    a printed name such as `</script><script>...` stays a string inside that one script; if that escaping ever
    failed, the injected markup would split it into more scripts, and this check refuses the chart instead of
    allowing each piece by its hash."""
    _, src, sri = plotly_js()
    found = list(_SCRIPT.finditer(html))
    if len(re.findall(r"<script\b", html, re.I)) != len(found):
        raise ValueError("the chart has a script tag that isn't one of its own")
    library = [m for m in found if "src=" in m.group("attrs")]
    inline = [m for m in found if "src=" not in m.group("attrs")]
    for m in library:
        if m.group("attrs").strip() != f'src="{src}" integrity="{sri}"' or m.group("body").strip():
            raise ValueError("the chart has an external script")
    if len(library) != 1 or len(inline) != 1 or "<" in inline[0].group("body"):
        raise ValueError(f"the chart has {len(library)} library and {len(inline)} inline scripts, not 1 and 1")
    out = []
    for m in found:
        if m in library:
            out.append(f"'{sri}'")
            continue
        digest = base64.b64encode(hashlib.sha256(m.group("body").encode("utf-8")).digest()).decode("ascii")
        out.append(f"'sha256-{digest}'")
    return out


def chart_csp(html: str) -> str:
    return (
        f"default-src 'none'; script-src {' '.join(script_hashes(html))}; style-src 'unsafe-inline'; "
        "img-src data:; font-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )


def timeline(conn: sqlite3.Connection, profile: str) -> list[dict]:
    """Each document with a date, newest first: its type, source, status and how many results and follow-ups it holds."""
    rows = conn.execute(
        """
        SELECT d.doc_id, d.doc_date, d.doc_type, d.source_kind, d.status,
               (SELECT COUNT(*) FROM lab_results r WHERE r.doc_id = d.doc_id AND r.duplicate_of IS NULL) AS labs,
               (SELECT COUNT(*) FROM lab_results r WHERE r.doc_id = d.doc_id AND r.duplicate_of IS NOT NULL) AS dups,
               (SELECT COUNT(*) FROM follow_ups f WHERE f.doc_id = d.doc_id) AS follow_ups
        FROM documents d JOIN profiles p USING (profile_id)
        WHERE p.token = ? AND d.doc_date IS NOT NULL AND d.doc_date != ''
        ORDER BY d.doc_date DESC, d.doc_id
        """,
        (profile,),
    ).fetchall()
    return [dict(r) for r in rows]


def open_follow_ups(conn: sqlite3.Connection, profile: str, closed: set[tuple[str, int]] = frozenset(),
                    today: date | str | None = None) -> list[dict]:
    """The profile's open follow-ups, soonest due first, each with its position in its document (`row`).
    `closed` names follow-ups closed in the event files since the last rebuild; they are left out too.

    Each also carries the scanner's view (`followups.open_loops`): `due` and `days` from `today`
    (the machine's date unless given), and `suggested`, the later documents that may answer it,
    best first. The page marks them and preselects the first in the "answered by" picker; the
    owner still closes or dismisses."""
    from diagnoser import followups, rowkey

    keys = rowkey.by_position(conn, "follow_ups")
    loops = {(f["doc_id"], f["row"]): f for f in followups.open_loops(conn, profile, today or date.today(), closed)}
    rows = conn.execute(
        """
        SELECT f.text, f.due_by, f.doc_id, d.doc_date, f.row
        FROM (SELECT f.*, ROW_NUMBER() OVER (PARTITION BY f.doc_id ORDER BY f.id) - 1 AS row FROM follow_ups f) f
        JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
        WHERE p.token = ? AND f.status = 'open'
        ORDER BY COALESCE(f.due_by, '9999'), d.doc_date, f.id
        """,
        (profile,),
    ).fetchall()
    out = []
    for r in rows:
        loop = loops.get((r["doc_id"], r["row"]))
        if loop is not None:
            out.append(dict(r) | {"due": loop["due"], "days": loop["days"], "suggested": loop["suggested"],
                                   "row_key": keys.get((r["doc_id"], r["row"]))})
    return out
