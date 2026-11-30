"""The M1 output on the page (PLAN §6 M1 Output): a trend chart per test, a timeline, and the open follow-ups.

Everything is read from the cache (`rebuild` makes it), read-only, for one
profile at a time. A test's series is its canonical lab rows (`duplicate_of`
empty) that have a LOINC code, a value in the standard unit and a collection
day, so a draw reported by the vendor and by FHIR is one point.

The chart is Plotly HTML that loads the library once from this page's own
`/static/plotly-<hash>.min.js` (bundled with the plotly package, so it opens
with no network), cached by the browser because its name changes with its
content. The page's CSP allows no scripts, so the chart's route sends its own
policy, allowing exactly the library and the inline scripts in that document by
their hashes (`script_hashes`); the library's tag carries the same hash as
`integrity`. When the system is dark, the chart's CSS turns the chart dark.

Nothing here says what a value means. The chart shows the values and the range
printed with each result; reading them is the owner's and the clinician's.
"""

from __future__ import annotations

import base64
import hashlib
import re
import sqlite3
from collections import Counter
from functools import lru_cache
from html import escape
from pathlib import Path

LOINC_PATTERN = r"\d{1,7}-\d"
_SCRIPT = re.compile(r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.S)

# The chart follows the system theme with CSS alone (no script): transparent backgrounds,
# and in dark mode the page, text and grid lines take the page's dark colours.
CHART_CSS = """
body { margin: 0; background: #f7f7f5; }
@media (prefers-color-scheme: dark) {
  body { background: #1b1c1e; }
  .xtick text, .ytick text, .g-gtitle text, .g-xtitle text, .g-ytitle text, .legend text, .annotation text { fill: #e9e9e4 !important; }
  .gridlayer path, .zerolinelayer path { stroke: #3a3b3e !important; }
  .legend .bg { fill: transparent !important; }
  .modebar-btn path { fill: #a2a29a !important; }
}
"""


@lru_cache(maxsize=1)
def plotly_js() -> tuple[bytes, str, str]:
    """The bundled plotly.min.js: its bytes, its route, and its CSP hash source."""
    from plotly.offline import get_plotlyjs

    body = get_plotlyjs().encode("utf-8")
    digest = hashlib.sha256(body)
    return body, f"/static/plotly-{digest.hexdigest()[:16]}.min.js", f"sha256-{base64.b64encode(digest.digest()).decode('ascii')}"

_SERIES = """
SELECT substr(r.collected_at, 1, 10) AS day, r.value_std, r.comparator, r.ref_low_std, r.ref_high_std,
       r.analyte_raw, r.unit_std, r.doc_id, d.source_kind, d.doc_type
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


def chart_html(loinc: str, rows: list[sqlite3.Row]) -> str:
    """A standalone HTML page with one Plotly chart: the values, and dashed lines for the printed range."""
    import plotly.graph_objects as go

    name, unit = _name(rows), rows[-1]["unit_std"] or ""
    days = [r["day"] for r in rows]
    symbols = {"<": "triangle-down", "<=": "triangle-down", ">": "triangle-up", ">=": "triangle-up"}
    fig = go.Figure()
    for label, key in (("printed range, low", "ref_low_std"), ("printed range, high", "ref_high_std")):
        ys = [r[key] for r in rows]
        if any(y is not None for y in ys):
            fig.add_trace(go.Scatter(x=days, y=ys, name=label, mode="lines", line={"dash": "dash", "width": 1, "shape": "hv"},
                                     connectgaps=False, hoverinfo="skip"))
    fig.add_trace(go.Scatter(
        x=days, y=[r["value_std"] for r in rows], name=name, mode="lines+markers",
        marker={"size": 9, "symbol": [symbols.get(r["comparator"] or "", "circle") for r in rows]},
        text=[f"{_shown(r['comparator'], r['value_std'])} {unit} · {r['source_kind']} · {r['doc_id']}" for r in rows],
        hovertemplate="%{x}<br>%{text}<extra></extra>",
    ))
    fig.update_layout(
        title=f"{name} ({unit}) · LOINC {loinc}", xaxis_title="collection day", yaxis_title=unit,
        template="plotly_white", hovermode="closest", margin={"l": 60, "r": 20, "t": 60, "b": 50},
        legend={"orientation": "h", "y": -0.2}, paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
    )
    page = fig.to_html(full_html=True, include_plotlyjs=False, include_mathjax=False,
                       config={"displaylogo": False, "responsive": True}, div_id="chart")
    _, src, sri = plotly_js()
    head = (f'<head><title>{escape(name)} · Diagnoser</title><meta name="color-scheme" content="light dark">'
            f'<style>{CHART_CSS}</style><script src="{src}" integrity="{sri}"></script>')
    return page.replace("<head>", head, 1)


def script_hashes(html: str) -> list[str]:
    """The CSP hash source of each script in `html`: the bundled library by its integrity hash, each inline
    script by its body. Any other script with a `src` is refused."""
    _, src, sri = plotly_js()
    out = []
    for m in _SCRIPT.finditer(html):
        if "src=" in m.group("attrs"):
            if m.group("attrs").strip() != f'src="{src}" integrity="{sri}"' or m.group("body").strip():
                raise ValueError("the chart has an external script")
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


def open_follow_ups(conn: sqlite3.Connection, profile: str, closed: set[tuple[str, int]] = frozenset()) -> list[dict]:
    """The profile's open follow-ups, soonest due first, each with its position in its document (`row`).
    `closed` names follow-ups closed in the event files since the last rebuild; they are left out too."""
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
    return [dict(r) for r in rows if (r["doc_id"], r["row"]) not in closed]
