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
result. An item a test is known to be affected by is highlighted, when the owner
accepted that signal for the person (`safety_rules.py`; `signals.TABLE` is empty).

A chart has two views (`VIEWS`, PLAN §6.5 M5), picked by the `view` query parameter and never stored. `printed`,
the default, draws the range printed with each result, as it always has. `set` draws the owner's set range
instead, from the verdicts `rebuild` stored (`set_ranges.apply`): solid steps where a reading was judged against
one, with that range's source and year in the hover text; a gap where it can't be judged, the point saying what
is missing; and, where the lab's printed range stands, that range dotted, the point saying why. Only the set view
reads the set-range tables, and its page carries a two-way switch (`view_header`) and, while the cache lacks a
decision, a banner saying so.

Nothing here says what a value means. The chart shows the values and the ranges;
reading them is the owner's and the clinician's.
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

from diagnoser import address, signals, trust
from diagnoser.dates import local_day


# The signals come from signals.TABLE (empty) and from the ones the owner accepted for the person (safety_rules.py).
_BAR, _BAR_SIGNAL = "#7d8fa8", "#d9822b"
_SCRIPT = re.compile(r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.S)

# The chart's colours are the page's own tokens (static/app.css: --canvas, --ink-2, --ink, --line), so a chart
# opened in its own tab looks like the page it came from. CSS alone (no script) sets them over Plotly's own:
# transparent backgrounds, then the page, text and grid lines in the light set, or the dark set on top.
_FONT = '"Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif'
_LIGHT = {"canvas": "#f5f3ee", "text": "#565c64", "title": "#1b1f24", "grid": "#e2ded6"}
_DARK = {"canvas": "#111214", "text": "#a9a7a1", "title": "#eceae5", "grid": "#2a2b30"}


TEXT_SCALES = {"large": 1.1875, "xlarge": 1.375}  # the owner's Text size pick; static/app.css holds the same two
_CHART_FONT = 12  # Plotly's own text size; its titles follow it


def themed(light: str, dark: str, theme: str) -> str:
    """The light rules, then the dark ones: always for Dark, never for Light, and for Auto (theme "") when
    Windows is dark. `theme` is the owner's Appearance pick, as `serve.page_base._theme` reads it."""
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

VIEWS = ("printed", "set")  # the range a chart draws: the lab's printed range (the default), or the owner's set range
SET_SUFFIX = " · My set range"  # the set view's drawn title ends with it

_SERIES_SQL = """
SELECT substr(r.collected_at, 1, 10) AS day, r.value_std, r.comparator, r.ref_low_std, r.ref_high_std,
       r.loinc, r.unit_raw, r.value_raw, r.value_num,
       r.analyte_raw, r.unit_std, r.doc_id, r.trust, d.source_kind, d.doc_type, d.authored_by{columns}
FROM lab_results r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id){joins}
WHERE p.token = ? AND r.loinc = ? AND r.duplicate_of IS NULL AND r.value_std IS NOT NULL
  AND r.collected_at IS NOT NULL AND r.collected_at != ''
ORDER BY day, r.id
"""
# The set view's columns: each row's verdict (`set_range_verdicts`) and the accepted range it names (`set_ranges`).
SET_COLUMNS = (
    ("set_status", "v.status"), ("set_missing", "v.missing"), ("set_reason", "v.printed_reason"),
    ("set_range_id", "v.range_id"), ("set_low", "s.low"), ("set_high", "s.high"),
    ("set_low_inclusive", "s.low_inclusive"), ("set_high_inclusive", "s.high_inclusive"), ("set_kind", "s.kind"),
    ("set_body", "s.body"), ("set_document", "s.document"), ("set_year", "s.source_year"),
    ("set_changed", "s.changed"), ("set_accepted_at", "s.accepted_at"),
)
_SET_JOINS = """
LEFT JOIN set_range_verdicts v ON v.lab_result_id = r.id
LEFT JOIN set_ranges s ON s.profile_id = v.profile_id AND s.range_id = v.range_id"""
_SERIES = _SERIES_SQL.format(columns="", joins="")  # the printed view's query, as it always was
_SET_SERIES = _SERIES_SQL.format(columns="".join(f", {expr} AS {name}" for name, expr in SET_COLUMNS), joins=_SET_JOINS)
_JUDGED = ("within", "above", "below", "not_outside")  # a verdict against a set range; its words stay off the chart
# Why the lab's printed range stands for a reading (`set_ranges.PRINTED_REASONS`), as its point says it.
_PRINTED_WHY = {
    "no_loinc": "the result has no LOINC code",
    "no_std_unit": "the result has no value in the standard unit",
    "not_numeric": "the result isn't a number",
    "no_set_range": "none accepted for this test",
    "kept_printed": "you kept the lab's printed range for this test",
    "unit_changed": "the test's standard unit changed after the range was accepted",
    "conflict": "two of your accepted ranges apply to this reading",
    "undated": "the result has no date",
}
# The set view's colours, readable (3:1) on the light and the dark canvas: the values, the set range, the fallback.
_VALUES, _SET_LINE, _FALLBACK = "#636efa", "#1b9e77", "#8d8b86"


def open_cache(db: Path) -> sqlite3.Connection | None:
    if not db.exists():
        return None
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only = ON")
    conn.row_factory = sqlite3.Row
    return conn


def profiles(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT token FROM profiles ORDER BY token")]


def held_rows(conn: sqlite3.Connection, profile: str) -> int:
    """Count of extracted rows held for owner review on this profile, a pregnancy's rows included.

    For the owner's pages only: agents read `documents.held_rows`, which leaves those out."""
    total = 0
    for table in ("documents", "held_withheld"):
        try:
            row = conn.execute(
                f"SELECT SUM(h.held_rows) FROM {table} h JOIN documents d USING (doc_id) JOIN profiles p ON p.profile_id = d.profile_id WHERE p.token = ?",
                (profile,),
            ).fetchone()
        except sqlite3.OperationalError:  # a cache built before the column or the table
            continue
        total += int(row[0] or 0)
    return total


def tests(conn: sqlite3.Connection, profile: str) -> list[dict]:
    """One entry per LOINC code with a series: its most common printed name, standard unit, count and latest point."""
    # The set range only settles how many decimals the latest value needs (`_shown`), so that the list and both charts agree.
    judged = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name IN ('set_ranges', 'set_range_verdicts')").fetchone()[0] == 2
    rows = conn.execute(
        f"""
        SELECT r.loinc, r.analyte_raw, r.unit_std, substr(r.collected_at, 1, 10) AS day, r.value_std, r.comparator, r.trust,
               r.unit_raw, r.value_raw, r.value_num, r.ref_low_std, r.ref_high_std{", v.status AS set_status, s.low AS set_low, s.high AS set_high" if judged else ""}
        FROM lab_results r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id){_SET_JOINS if judged else ""}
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
            "first": rs[0]["day"], "last": last["day"], "latest": _shown(last),
            "latest_mark": trust.mark(last["trust"]),
        })
    return sorted(out, key=lambda t: t["name"].casefold())


# Why a result is on no chart, and what there is to do about it (`not_charted`).
CONFIRM, NO_CODE, SAVED, NO_TEST_UNIT, NO_CONVERSION, NO_DATE, WORDS = "confirm", "no_code", "saved", "no_test_unit", "no_conversion", "no_date", "words"
_ONE_RESULT = ("day", "result", "unit", "flag", "mark", "doc_id", "doc_type", "doc_date")  # what `results` keeps of each result in words


def not_charted(conn: sqlite3.Connection, profile: str, suggested: list[dict], confirmed: dict[str, str], doc_id: str | None = None) -> list[dict]:
    """The lab results that `tests` leaves out, one entry per test name, specimen and reasons, each with its latest result:
    {"name", "specimen", "count", "day", "result", "unit", "flag", "mark", "why", "suggestion", "doc_id", "doc_type", "doc_date", "results"}.
    A test whose results are words ("Negative") has every one of them in `results`, oldest first, so a change from one to the next shows.

    `suggested` is what the LOINC map page offers to save (`mappings.page_model`) and `confirmed` the saved map: a name with a
    likely code waits for the person's yes, which this only reports. A copy of a result counts with the one it repeats.
    `doc_id` leaves only that paper's results."""
    from diagnoser import lab_names, normalize

    rows = conn.execute(
        """
        SELECT r.*, substr(r.collected_at, 1, 10) AS day, d.doc_type, d.doc_date, d.doc_id AS doc
        FROM lab_results r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
        WHERE p.token = ? AND r.duplicate_of IS NULL
          AND (r.loinc IS NULL OR r.value_std IS NULL OR r.collected_at IS NULL OR r.collected_at = '')
          AND (? IS NULL OR d.doc_id = ?)
        ORDER BY COALESCE(NULLIF(r.collected_at, ''), d.doc_date, ''), r.id
        """,
        (profile, doc_id, doc_id),
    ).fetchall()
    offers = {s["key"]: s for s in suggested}
    try:
        others = lab_names.other_samples(conn) if any(r["loinc"] is None for r in rows) else set()
    except sqlite3.OperationalError:  # a cache from before one of its tables: until the next rebuild, no `(none)` entry reaches a row
        others = {r["doc_id"] for r in rows}

    def why(r: sqlite3.Row) -> tuple[list[str], dict | None]:
        if r["value_num"] is None:
            return [WORDS], None
        out, offer = [], None
        if r["loinc"] is None:
            about = {"blank_ok": lab_names.blank_ok(r["analyte_raw"], r["specimen"], r["unit_raw"], r["doc"], others)}
            offer = offers.get(normalize.map_entry(offers, r["analyte_raw"], r["specimen"], **about))
            saved = normalize.map_entry(confirmed, r["analyte_raw"], r["specimen"], **about)
            out.append(SAVED if saved else CONFIRM if offer else NO_CODE)
        elif r["value_std"] is None:
            out.append(NO_CONVERSION if r["loinc"] in normalize.UNITS else NO_TEST_UNIT)
        if not r["day"]:
            out.append(NO_DATE)
        return out, offer if CONFIRM in out else None

    found: dict[tuple, dict] = {}
    for r in rows:
        reasons, offer = why(r)
        key = (normalize.map_key(r["analyte_raw"], r["specimen"]), *reasons)
        before = found.pop(key, {"count": 0, "results": []})
        found[key] = latest = {
            "name": r["analyte_raw"], "specimen": r["specimen"], "count": before["count"] + 1, "day": r["day"] or None, "result": _as_printed(r), "unit": r["unit_raw"],
            "flag": r["flag"], "mark": trust.mark(r["trust"]), "why": reasons, "suggestion": offer, "doc_id": r["doc"], "doc_type": r["doc_type"], "doc_date": r["doc_date"],
        }
        latest["results"] = [*before["results"], {k: latest[k] for k in _ONE_RESULT}] if reasons == [WORDS] else []
    return sorted(found.values(), key=lambda e: ((e["name"] or "").casefold(), e["why"]))


def _as_printed(r: sqlite3.Row) -> str:
    """A result as its paper prints it, with a sign such as "<" kept in front once."""
    from diagnoser import normalize

    said = str(r["value_raw"] or r["value_text"] or ("" if r["value_num"] is None else normalize.number_words(r["value_num"]))).strip()
    sign = r["comparator"] or ""
    return said if not sign or said.startswith(sign) else f"{sign}{said}"


def _name(rows) -> str:
    return Counter(r["analyte_raw"] for r in rows).most_common(1)[0][0]


def _shown(r: sqlite3.Row) -> str:
    """A point's value in the standard unit, with no more decimals than its paper's number supports, or than it takes to stand
    on the right side of the lab's limits and of the set range that judged it."""
    from diagnoser import normalize

    limits = [r["ref_low_std"], r["ref_high_std"]]
    if "set_status" in r.keys() and r["set_status"] in _JUDGED:
        limits += [r["set_low"], r["set_high"]]
    return f"{r['comparator'] or ''}{normalize.shown_value(r['loinc'], r['unit_raw'], r['value_raw'], r['value_num'], r['value_std'], limits)}"


def _limit(value: float) -> str:
    """A set range's bound, with every digit it has: the values beside it are rounded to suit it."""
    from diagnoser import normalize

    return normalize.number_words(value)


def check_view(view: str | None) -> str:
    """The view a query asked for: `printed` or `set`. Anything else is the default, `printed`, and is never echoed."""
    return view if view in VIEWS else "printed"


def series(conn: sqlite3.Connection, profile: str, loinc: str, view: str = "printed") -> list:
    """A test's points, oldest first. The set view left-joins each point's verdict and the range it names
    (`SET_COLUMNS`); a cache from before the set ranges has neither, and its points carry None there."""
    if check_view(view) == "printed":
        return conn.execute(_SERIES, (profile, loinc)).fetchall()
    try:
        return conn.execute(_SET_SERIES, (profile, loinc)).fetchall()
    except sqlite3.OperationalError:  # no such table: the cache predates the set ranges (`set_ranges.stale` says so)
        return [dict(r) | dict.fromkeys(name for name, _ in SET_COLUMNS) for r in series(conn, profile, loinc)]


def set_range_count(conn: sqlite3.Connection, profile: str) -> int | None:
    """How many set ranges the cache holds for the profile; None in a cache from before the set ranges."""
    try:
        return conn.execute("SELECT COUNT(*) FROM set_ranges JOIN profiles USING (profile_id) WHERE token = ?",
                            (profile,)).fetchone()[0]
    except sqlite3.OperationalError:
        return None


def med_periods(conn: sqlite3.Connection, profile: str, first: str, last: str) -> list[dict]:
    """The profile's medication periods that may touch [first, last], or none in a cache from before the log. Each has
    `signal_loincs`: the tests the owner's accepted signals say its item can affect, at the period's dose."""
    from diagnoser import regimen, safety_rules

    try:
        periods = regimen._periods(conn, profile)
    except sqlite3.OperationalError:
        return []
    pid = conn.execute("SELECT profile_id FROM profiles WHERE token = ?", (profile,)).fetchone()
    accepted = safety_rules.cached(conn, pid[0]).signals if pid and periods else []
    out = [p for p in periods if regimen._may_overlap(p, first, last)]
    for p in out:
        item = {"item_id": p["item_id"], "ingredients": _ingredient_rows(p), "periods": [p]}
        p["signal_loincs"] = {code for h in safety_rules.signal_hits([item], accepted) for code in h["loincs"]}
    return out


def _ingredients(period: dict) -> set[str]:
    """The item's ingredient names, casefolded."""
    return {n.casefold() for i in _ingredient_rows(period) for n in (i["name"], *i.get("aka", ()))}


def _ingredient_rows(period: dict) -> list[dict]:
    """The item's ingredients (`rxcui_ingredients` holds {name, rxcui} per ingredient)."""
    try:
        items = json.loads(period.get("rxcui_ingredients") or "[]")
    except ValueError:
        return []
    if not isinstance(items, list):
        return []
    return [i for i in items if isinstance(i, dict) and isinstance(i.get("name"), str)]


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

    from diagnoser import regimen

    signal = {signals.fold(i) for s in signals.TABLE if loinc in s.loincs for i in s.ingredients}
    for p in periods:
        dose = plain(f" {regimen.number_text(p['dose_amount'])} {p['dose_unit'] or ''}".rstrip()) if p["dose_amount"] is not None else ""
        name = plain(p["name_entered"])
        hover = (f"{name}{dose}<br>from {_when(p['start_date'], p['start_precision'])} to "
                 f"{_when(p['stop_date'], p['stop_precision']) if p['stop_precision'] else 'now (still taken)'}"
                 f"{' (as planned)' if p.get('planned_ranges') else ''}")
        colour = _BAR_SIGNAL if signal & _ingredients(p) or loinc in p.get("signal_loincs", ()) else _BAR
        for a, b, certain in _strip_segments(p, first, last):
            fig.add_trace(go.Scatter(
                x=[a, b], y=[name, name], mode="lines" if a < b else "markers", showlegend=False, text=[hover, hover],
                marker={"color": colour, "size": 10, "symbol": "diamond"},
                line={"color": colour, "width": 10 if certain else 3, "dash": "solid" if certain else "dot"},
                hovertemplate="%{text}<extra></extra>",
            ), row=row, col=1)


def chart_html(loinc: str, rows: list[sqlite3.Row], periods: list[dict] = (), theme: str = "", *, text: str = "",
               view: str = "printed", header_html: str = "") -> str:
    """A standalone HTML page with one Plotly chart (`figure`): the values, the range of the `view`, and the
    medication strip under it when `periods` has any. `theme` is the Appearance pick (`chart_css`); `header_html`
    goes above the chart (`view_header`). The printed view with no header is the page as it was before the set view."""
    return page_html(figure(loinc, rows, periods, view), theme=theme, text=text, header_html=header_html)


def figure(loinc: str, rows: list, periods: list[dict] = (), view: str = "printed"):
    """The chart's Plotly figure. The printed view draws dashed lines for the range printed with each result; the set
    view (rows from `series(..., "set")`) draws the owner's set range instead (`_add_set_bounds`), and each point's
    hover text says what it was judged against (`_set_note`)."""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    set_view = check_view(view) == "set"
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
    if set_view:
        _add_set_bounds(fig, rows, days, on_chart)
    else:
        for label, key in (("printed range, low", "ref_low_std"), ("printed range, high", "ref_high_std")):
            ys = [r[key] for r in rows]
            if any(y is not None for y in ys):
                fig.add_trace(go.Scatter(x=days, y=ys, name=label, mode="lines", line={"dash": "dash", "width": 1, "shape": "hv"},
                                         connectgaps=False, hoverinfo="skip"), **on_chart)

    def _is_self(r) -> bool:
        """From a document the owner or an AI chat wrote, not a clinic."""
        try:
            return r["authored_by"] in ("self", "ai")
        except (KeyError, IndexError):
            return False

    def _marker_symbol(r) -> str:
        base = symbols.get(r["comparator"] or "", "circle")
        return f"{base}-open" if _is_self(r) else base

    def _point_text(r) -> str:
        tail = " · your note" if _is_self(r) else ""
        try:
            if said := trust.mark(r["trust"]):
                tail += f" · {said}"
        except (KeyError, IndexError):
            pass
        return f"{_shown(r)} {shown_unit} · {r['source_kind']} · {r['doc_id']}{tail}"

    marker = {"size": 9, "symbol": [_marker_symbol(r) for r in rows]}
    text = [_point_text(r) for r in rows]
    line = {}
    if set_view:  # the printed view keeps Plotly's own colours, as it always has
        marker["color"], line = _VALUES, {"line": {"color": _VALUES}}
        text = [f"{t}<br>{_set_note(r)}" for t, r in zip(text, rows, strict=False)]
    fig.add_trace(go.Scatter(
        x=days, y=[r["value_std"] for r in rows], name=shown, mode="lines+markers",
        marker=marker,
        text=text,
        hovertemplate="%{x}<br>%{text}<extra></extra>",
        **line,
    ), **on_chart)
    fig.update_layout(
        title=f"{shown} ({shown_unit}) · LOINC {loinc}{SET_SUFFIX if set_view else ''}",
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
    return fig


def _add_set_bounds(fig, rows: list, days: list[str], on_chart: dict) -> None:
    """The set view's ranges. "My set range, low/high": solid steps through the readings judged against a set range,
    broken at every other reading, a tick at each so a lone reading's range shows too, the hover text naming the
    range's source and year. "lab's printed range, low/high": dotted, through the readings for which the lab's
    printed range stands. A reading that can't be judged gets neither: a gap."""
    import plotly.graph_objects as go

    judged = [r["set_status"] in _JUDGED for r in rows]
    for label, key, rule, sign in (("My set range, low", "set_low", "set_low_inclusive", (">", "≥")),
                                   ("My set range, high", "set_high", "set_high_inclusive", ("<", "≤"))):
        ys = [r[key] if j else None for r, j in zip(rows, judged, strict=False)]
        if any(y is not None for y in ys):
            text = [f"{label}: {sign[bool(r[rule])]} {_limit(y)} · {_cite(r)}" if y is not None else "" for r, y in zip(rows, ys, strict=False)]
            fig.add_trace(go.Scatter(
                x=days, y=ys, name=label, mode="lines+markers", connectgaps=False, text=text,
                line={"width": 1.5, "shape": "hv", "color": _SET_LINE},
                marker={"symbol": "line-ew", "size": 14, "line": {"width": 2, "color": _SET_LINE}},
                hovertemplate="%{x}<br>%{text}<extra></extra>",
            ), **on_chart)
    fallback = [r["set_status"] == "printed" for r in rows]
    for label, key in (("lab's printed range, low", "ref_low_std"), ("lab's printed range, high", "ref_high_std")):
        ys = [r[key] if f else None for r, f in zip(rows, fallback, strict=False)]
        if any(y is not None for y in ys):
            fig.add_trace(go.Scatter(
                x=days, y=ys, name=label, mode="lines+markers", connectgaps=False, hoverinfo="skip",
                line={"dash": "dot", "width": 1, "shape": "hv", "color": _FALLBACK},
                marker={"symbol": "line-ew", "size": 10, "line": {"width": 1.5, "color": _FALLBACK}},
            ), **on_chart)


def _cite(r) -> str:
    """A set range's source and year, as every set figure carries them, and the day the owner changed its numbers."""
    text = f"{plain(str(r['set_body']))}, {plain(str(r['set_document']))}, {r['set_year']}"
    if r["set_changed"]:
        text += f" · changed by you on {plain(local_day(r['set_accepted_at']))}"
    return text


def _set_note(r) -> str:
    """What a point was judged against in the set view: the set range with its source and year; "can't judge"
    with what is missing; or the lab's printed range with the reason it stands. Never whether the value is in or
    out of a range: the chart shows that, and the words for it are the owner's (PLAN §6.5, 9b)."""
    status = r["set_status"]
    if status in _JUDGED:
        bounds = []
        if r["set_low"] is not None:
            bounds.append(f"{'≥' if r['set_low_inclusive'] else '>'} {_limit(r['set_low'])}")
        if r["set_high"] is not None:
            bounds.append(f"{'≤' if r['set_high_inclusive'] else '<'} {_limit(r['set_high'])}")
        return f"my set range: {' and '.join(bounds)} · {_cite(r)}"
    if status == "cant_judge":
        return f"can't judge (missing: {', '.join(plain(m) for m in _missing(r['set_missing'])) or 'not recorded'})"
    if status == "printed":
        why = _PRINTED_WHY.get(r["set_reason"], "no reason recorded")
        if r["set_reason"] == "no_set_range" and r["set_body"] is not None:  # an accepted range with no numbers
            why = f"your accepted range sets no numbers ({plain(str(r['set_kind'])).replace('_', ' ')} · {_cite(r)})"
        return f"lab's printed range · no set range: {why}"
    return "no set-range verdict yet: run Update database on Setup"


def _missing(text) -> list[str]:
    """A verdict's `missing`, a JSON list of the variables that would settle it."""
    try:
        names = json.loads(text or "[]")
    except ValueError:
        return []
    return [str(n) for n in names] if isinstance(names, list) else []


def by_address(conn: sqlite3.Connection, code: str) -> str | None:
    """The LOINC code that a chart's address stands for (`address.py`)."""
    return address.find("lab", code, [r[0] for r in conn.execute("SELECT DISTINCT loinc FROM lab_results WHERE loinc IS NOT NULL")], key=str)


def view_header(profile: str, loinc: str, view: str, *, stale: bool = False) -> str:
    """The set view's head: a two-way switch of plain links (the page runs no script of its own) and, while the cache
    lacks a set-range decision (`set_ranges.stale`), a banner saying the chart may be out of date."""
    href, current = escape(f"/trends/{profile}/{address.code('lab', loinc)}.html"), check_view(view)
    marked = ' aria-current="page"'
    links = "".join(f'<a href="{href}?view={v}"{marked if v == current else ""}>{label}</a>'
                    for v, label in (("printed", "Lab&#x27;s printed range"), ("set", "My set range")))
    banner = ('<p class="view-banner" role="status">The database doesn&#x27;t hold every set-range decision yet, so this '
              'chart may be out of date. Run <a href="/setup#update-database">Update database on Setup</a>, then reload.</p>') if stale else ""
    return (f'<header class="view-head"><nav class="view-switch" aria-label="Range on the chart">'
            f'<span class="view-label">Range</span><span class="view-seg">{links}</span></nav>{banner}</header>')


def notes_header(notes: list[str]) -> str:
    """Plain sentences above a chart, about what it leaves out; "" when there are none."""
    return f'<header class="view-head">{"".join(f"<p>{escape(n)}</p>" for n in notes)}</header>' if notes else ""


# The view head's colours: the page's tokens (static/app.css), as CSS variables in the light set and the dark one.
_HEAD_LIGHT = {"ink": "#1b1f24", "ink-2": "#565c64", "surface": "#fcfbf8", "surface-2": "#efece6", "surface-3": "#e6e2da",
               "line": "rgb(27 31 36 / 0.09)", "accent": "#2f5379", "warn-fg": "#7a4b07", "warn-bg": "#f7ecd6",
               "warn-line": "#e6cc98", "warn-solid": "#b87a12"}
_HEAD_DARK = {"ink": "#eceae5", "ink-2": "#a9a7a1", "surface": "#18191c", "surface-2": "#202125", "surface-3": "#292a2f",
              "line": "rgb(255 255 255 / 0.08)", "accent": "#a6bfdc", "warn-fg": "#e8c07a", "warn-bg": "#271f12",
              "warn-line": "#4f3d1d", "warn-solid": "#d59e45"}


def header_css(theme: str = "") -> str:
    """The CSS of `view_header`: the page becomes a column, the head on top and the chart filling the rest."""
    def tokens(c: dict) -> str:
        return ":root { " + " ".join(f"--{k}: {v};" for k, v in c.items()) + " } "

    return themed(tokens(_HEAD_LIGHT), tokens(_HEAD_DARK), theme) + (
        "body { display: flex; flex-direction: column; } body > div { flex: 1 1 0; min-height: 0; } "
        ".view-head { flex: none; padding: 12px 16px 0; font-size: 13px; line-height: 18px; color: var(--ink-2); } .view-head p { margin: 0 0 4px; } "
        ".view-switch { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; } "
        ".view-label { font-size: 12px; font-weight: 500; } "
        ".view-seg { display: inline-flex; padding: 2px; gap: 2px; border-radius: 8px; background: var(--surface-2); "
        "border: 1px solid var(--line); } "
        ".view-seg a { display: inline-flex; align-items: center; min-height: 26px; padding: 0 10px; border-radius: 6px; "
        "color: var(--ink-2); font-size: 12px; font-weight: 500; text-decoration: none; } "
        ".view-seg a:hover { background: var(--surface-3); color: var(--ink); } "
        ".view-seg a[aria-current] { background: var(--surface); color: var(--ink); box-shadow: 0 0 0 1px var(--line); } "
        ".view-seg a:focus-visible, .view-banner a:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; } "
        ".view-banner { margin: 8px 0 0; padding: 8px 12px; border-radius: 6px; border: 1px solid var(--warn-line); "
        "border-inline-start: 3px solid var(--warn-solid); background: var(--warn-bg); color: var(--warn-fg); } "
        ".view-banner a { color: inherit; font-weight: 600; } "
    )


CHART_TITLE = "Chart · Diagnoser"  # every chart's: a browser keeps titles, so none says what is on it (ARCHITECTURE 5.7); the drawing does


def page_html(fig, *, theme: str = "", text: str = "", panels: int = 2, header_html: str = "",
              narrow_script: str = "") -> str:
    """The figure as a standalone page: the library from this page's own route, and the page's colours for the
    Appearance pick by CSS alone (`chart_css`). `header_html`, markup with no script (`view_header`, `notes_header`), goes above the
    chart with its CSS (`header_css`); with none, the page is as it was before the header existed. `narrow_script` lays
    the chart out again for a narrow window (`issue_timeline_phone`); with it the page takes the device's width."""
    scale = TEXT_SCALES.get(text)  # `text` is the Text size pick ("" is Normal)
    if scale:
        fig.update_layout(font_size=round(_CHART_FONT * scale))
    page = fig.to_html(full_html=True, include_plotlyjs=False, include_mathjax=False,
                       config={"displaylogo": False, "responsive": True}, div_id="chart", post_script=narrow_script or None)
    _, src, sri = plotly_js()
    theme = theme if theme in ("light", "dark") else ""
    css = chart_css(theme, panels) + (header_css(theme) if header_html else "")
    if scale and header_html:
        css += f".view-head {{ zoom: {scale}; }} "
    head = (f'<head><title>{CHART_TITLE}</title><meta name="color-scheme" content="{theme or "light dark"}">'
            f'<style>{css}</style><script src="{src}" integrity="{sri}"></script>')
    if narrow_script:  # without it a phone draws the page 980 px wide and shrinks it
        head += '<meta name="viewport" content="width=device-width, initial-scale=1">'
    page = page.replace("<head>", head, 1)
    return page.replace("<body>", f"<body>{header_html}", 1) if header_html else page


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
    """Each document with a date, newest first: its type, source, status and how many results, measurements, vaccinations given,
    procedures done and follow-ups it holds; `not_done` counts the vaccinations and procedures it names that didn't happen, and `relatives` its family history rows.
    `scores` counts its questionnaire scores, `cultures` what its cultures grew and `antibiotics` those tested;
    `symptoms` and `ideas` what it says the person felt and what somebody only suspects."""
    from diagnoser.records import HAPPENED

    held = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}  # an older cache lacks some

    def count(table: str, where: str = "1") -> str:
        return f"(SELECT COUNT(*) FROM {table} x WHERE x.doc_id = d.doc_id AND {where})" if table in held else "0"

    happened = {t: count(t, f"x.status = '{status}'") for t, (_when, status) in HAPPENED.items()}
    not_done = " + ".join(count(t, f"x.status != '{status}'") for t, (_when, status) in HAPPENED.items())
    rows = conn.execute(
        f"""
        SELECT d.doc_id, d.doc_date, d.doc_type, d.source_kind, d.status,
               COALESCE(d.extractor_version LIKE 'text-note-%' OR d.extractor_version LIKE 'page-note-%', 0) AS local_note,
               (SELECT COUNT(*) FROM lab_results r WHERE r.doc_id = d.doc_id AND r.duplicate_of IS NULL) AS labs,
               (SELECT COUNT(*) FROM lab_results r WHERE r.doc_id = d.doc_id AND r.duplicate_of IS NOT NULL) AS dups,
               {count("measurements")} AS measured, {happened["immunizations"]} AS vaccinations, {happened["procedures"]} AS procedures,
               {not_done} AS not_done, {count("family_history")} AS relatives,
               {count("questionnaires")} AS scores, {count("cultures")} AS cultures, {count("susceptibilities")} AS antibiotics,
               {count("symptoms")} AS symptoms, {count("ideas")} AS ideas,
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
        SELECT f.text, f.due_by, f.doc_id, d.doc_date, d.doc_type, f.row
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
