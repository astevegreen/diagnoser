"""The issue timeline chart (PLAN §6 M2b): one issue's severity, with what else was going on under it.

Panels that share one time axis, each drawn only when it has something:

- **severity** (0-10) of each check-in, joined by a line; a check-in without a
  severity is an open marker in the records panel, so it isn't lost;
- **training load** per ISO week, Garmin's own per-activity load summed over
  the week's activities (`garmin_weekly`), one bar from Monday to Sunday. A week
  whose activities carry no load has no bar, which isn't the same as zero;
- **records**: a marker per document and collection day with lab results, and
  one per imaging study, on its document's date; one per document and day with
  body scan, bone density, gut microbiome or vital sign values, naming the kind
  and the count (a value measured at home with no date of its own isn't of the
  visit's day: the chart says how many there are); one per vaccination given and per procedure done, on its own
  day (one dated only to a year or a month, or undated, has no day to stand on:
  the chart says how many there are); and one per save of the
  issue's history answers, at the time it was saved, listing the answers from
  that save still current (an answer changed later moves to that later save)
  under their clinical terms, "not sure" included, as the Issues page asks
  them (`history_form.answered`); and one per day on which the owner chose the
  labs a differential sees, saying each choice (`issues.labs_said`). Every marker sits on its local day: a check-in
  on its `local_date` (else the local day of its time), a save on the day its time falls on in
  the machine's zone, so an evening save west of UTC stays on that evening;
- **home readings typed on Trends** have a row of their own in that panel, with an open marker, so they never pass
  for a document's vital signs: one per day, naming each sign and the count. A removed reading has none;
- **a diary the person keeps with this issue** (diaries.py) has a row of its own there too, with one marker per day that has an entry;
- **medications**: the strip the lab charts have (`trends._add_strip`).

The window starts 12 months before the onset (its earliest day), the first
check-in or the day a closed issue ended, whichever came first: PLAN §5.2's
window for `regimen_near`. It ends today, or, for a closed issue, at its last
closing or the day it ended, if earlier, or at a later check-in.

The issue, its check-ins and its history answers come from the event files, as on the Issues page,
and the typed home readings too, as on Trends, so a new one shows at once. The rest comes from the cache, as of the last
`rebuild`; the chart says so. Days are each check-in's `local_date` when stored,
falling back to the local day of its time (`issues.day_of`).

No flare is marked, and nothing here interprets: the flare check the owner may
accept shows on the Issues page (`flare.py`). The markers name the document, the number of results, and
the modality and region as printed; never an impression or a measured value.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta

from diagnoser import dates, diaries, history_form, issue_timeline_phone, measurements, regimen, trends, trust
from diagnoser.home_readings import Log
from diagnoser.issues import Book, day_of, labs_said, onset_shape
from diagnoser.records import HAPPENED

_LINE, _LOAD, _MARK = "#4a82bd", "#7d8fa8", "#4a82bd"
LAB_ROW, IMAGING_ROW, CHECKIN_ROW, HISTORY_ROW = "lab results", "imaging", "check-in, no severity", "history answers"
MEASURED_ROW = "scans and measures"
TYPED_ROW = "home readings you typed"
LABS_CHOSEN_ROW = "labs you chose"
DIARY_ROW = "{} diary"  # one row for each diary the person keeps with this issue
VACCINE_ROW, PROCEDURE_ROW = "vaccinations", "procedures"


_LABS = """
SELECT substr(r.collected_at, 1, 10) AS day, r.doc_id, COUNT(*) AS n, SUM(r.trust = 'auto_read') AS auto_read, SUM(r.trust = 'not_checked') AS not_checked, SUM(r.trust = 'imported') AS imported
FROM lab_results r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ? AND r.duplicate_of IS NULL AND substr(r.collected_at, 1, 10) BETWEEN ? AND ?
GROUP BY day, r.doc_id ORDER BY day, r.doc_id
"""
_IMAGING = """
SELECT d.doc_date AS day, i.doc_id, i.modality, i.region
FROM imaging_studies i JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ? AND d.doc_date BETWEEN ? AND ?
ORDER BY day, i.id
"""
# A size on an image is left to its study's own marker. An undated home reading was taken some other day than the
# visit, so it has no day ({at_home} is false in a cache from before the column).
_MEASURED = """
SELECT substr(COALESCE(NULLIF(m.measured_at, ''), CASE WHEN {at_home} THEN NULL ELSE d.doc_date END), 1, 10) AS day, m.doc_id, m.kind, COUNT(*) AS n,
       SUM(m.trust = 'auto_read') AS auto_read, SUM(m.trust = 'not_checked') AS not_checked, SUM(m.trust = 'imported') AS imported
FROM measurements m JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ? AND m.kind != 'imaging'
GROUP BY day, m.doc_id, m.kind ORDER BY day, m.doc_id, m.kind
"""
_HOME_NO_DAY = """
SELECT COUNT(*) AS n FROM measurements m JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ? AND m.setting = 'home' AND COALESCE(m.measured_at, '') = ''
"""
# Only what happened: a refused dose or a planned procedure has no marker.
_HAPPENED = {
    table: f"""
SELECT r.{when} AS day, r.doc_id, r.{name} AS name
FROM {table} r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
WHERE p.token = ? AND r.status = '{HAPPENED[table][1]}' ORDER BY day, r.id
""" for table, name, when in (("immunizations", "vaccine", HAPPENED["immunizations"][0]), ("procedures", "name", HAPPENED["procedures"][0]))
}
_LOAD_SQL = """
SELECT w.iso_week, SUM(w.training_load) AS load, SUM(w.activities) AS activities
FROM garmin_weekly w JOIN profiles p USING (profile_id)
WHERE p.token = ? GROUP BY w.iso_week HAVING SUM(w.training_load) IS NOT NULL ORDER BY w.iso_week
"""


def _is_day(value) -> bool:
    try:
        return len(value) == 10 and date.fromisoformat(value) is not None
    except (TypeError, ValueError):
        return False


def monday(iso_week: str) -> date:
    year, week = iso_week.split("-W")
    return date.fromisocalendar(int(year), int(week), 1)


def _day(c: dict) -> str:
    """The check-in's local day when stored, else the local day of its `ts` (`issues.day_of`)."""
    return day_of(c if _is_day(c.get("local_date")) else {"ts": c["ts"]})


def window(issue: dict, checkins: list[dict], history: list[dict], today: str) -> tuple[str, str]:
    """The chart's first and last day (YYYY-MM-DD)."""
    seen = [_day(c) for c in checkins if _is_day(_day(c))]
    changes = [(h["change"], _when(h["ts"])) for h in history if _is_day(_when(h["ts"]))]
    starts = seen + [d for change, d in changes if change == "reported"]
    if issue["onset"] and (shape := onset_shape(issue["onset"])):
        starts.append(regimen.bounds(issue["onset"], shape)[0])
    closings = [d for change, d in changes if change == "closed"]
    last = closings[-1] if issue["status"] == "closed" and closings else today
    if issue.get("ended"):  # when it was over, which can be years before it was closed here
        over = regimen.bounds(issue["ended"], onset_shape(issue["ended"]))
        starts.append(over[0])
        last = min(last, over[1])
    first = regimen.year_before(min(starts, default=today))
    return first, max([last, first, *seen])


def _answers(book: Book, profile: str, issue: dict) -> list[dict]:
    """The issue's current history answers, one entry per save: `{"ts", "answers"}` in time order, each answer as
    `history_form.answered` gives it."""
    mine = book.answers.get((profile, issue["issue_id"]), {})
    saves: dict[str, list[dict]] = {}
    for a in history_form.answered(issue.get("body_system"), mine):
        ts = str(mine[a["key"]].get("answered_at") or "")
        if _is_day(ts[:10]):
            saves.setdefault(ts, []).append(a)
    return [{"ts": ts, "answers": saves[ts]} for ts in sorted(saves)]


def _rows(conn: sqlite3.Connection, sql: str, *args) -> list[dict]:
    """The query's rows, or none when the cache is from before its tables."""
    try:
        return [dict(r) for r in conn.execute(sql, args)]
    except sqlite3.OperationalError:
        return []


def model(book: Book, conn: sqlite3.Connection | None, profile: str, issue_id: str, today: str, typed: Log | None = None,
          kept: diaries.Book | None = None) -> dict | None:
    """Everything the chart draws for one issue of this profile, or None when it isn't on the profile's list. `typed` holds the
    profile's typed home readings (`home_readings.load`), `kept` their diaries (`diaries.load`)."""
    issue = book.issues.get((profile, issue_id))
    if issue is None:
        return None
    checkins, history = ([r for r in rows if (r["profile"], r["issue_id"]) == (profile, issue_id)]
                         for rows in (book.ordered_checkins(), book.history))
    first, last = window(issue, checkins, history, today)
    out = {"issue": issue, "checkins": [c for c in checkins if _is_day(_day(c))], "first": first, "last": last,
           "answers": _answers(book, profile, issue), "labs_chosen": [h for h in history if h["labs"] and first <= _when(h["ts"]) <= last], "labs": [], "imaging": [], "measured": [], "immunizations": [], "procedures": [], "typed": [], "typed_unread": typed.unread if typed else 0, "no_day": 0, "home_no_day": 0, "load": [], "periods": [], "cache": conn is not None}
    counted = Counter((r.taken_at[:10], r.sign.label) for r in typed.readings.values()) if typed else {}
    out["typed"] = [{"day": day, "sign": sign, "n": n} for (day, sign), n in sorted(counted.items()) if first <= day <= last]
    out["diaries"] = [(DIARY_ROW.format(d.label.lower()), days) for d in diaries.linked(kept, issue_id) if (days := _diary_days(kept, d, first, last))] if kept else []
    out["diary_unread"] = kept.unread if kept and out["diaries"] else 0
    if conn is not None:
        out["labs"] = _rows(conn, _LABS, profile, first, last)
        out["imaging"] = _rows(conn, _IMAGING, profile, first, last)
        at_home = "m.setting IS 'home'" if any(r[1] == "setting" for r in conn.execute("PRAGMA table_info(measurements)")) else "0"
        for r in _rows(conn, _MEASURED.format(at_home=at_home), profile):
            if r["day"] and first <= r["day"] <= last:
                out["measured"].append(r)
        out["home_no_day"] = sum(r["n"] for r in _rows(conn, _HOME_NO_DAY, profile))
        for table, sql in _HAPPENED.items():
            for r in _rows(conn, sql, profile):
                if not _is_day(r["day"]):
                    out["no_day"] += 1
                elif first <= r["day"] <= last:
                    out[table].append(r)
        weeks = [w | {"monday": monday(w["iso_week"])} for w in _rows(conn, _LOAD_SQL, profile)]
        out["load"] = [w for w in weeks if w["monday"].isoformat() <= last and (w["monday"] + timedelta(days=6)).isoformat() >= first]
        out["periods"] = trends.med_periods(conn, profile, first, last)
    return out


def _diary_days(kept: diaries.Book, diary: diaries.Diary, first: str, last: str) -> list[tuple[str, str]]:
    """(day, hover text) for each day with an entry. A day said to have none has no marker, as a marker would read as one."""
    held, _none = diaries.by_day(kept.of(diary), first, last)
    return [(day, trends.plain(f"{len(es)} {diary.one if len(es) == 1 else diary.many} you noted")) for day, es in held.items()]


def _severity_hover(c: dict) -> str:
    text = f"{_clock(c['ts'])}severity {c['severity_0_10']:g} of 10" if c["severity_0_10"] is not None else "check-in without a severity"
    return text + (f"<br>stiffness {c['stiffness_min']:g} min" if c["stiffness_min"] is not None else "")


def _said(a: dict) -> str:
    """One history answer as the hover lists it: its clinical term, the answer, and the owner's detail."""
    return trends.plain(f"{a['label']}: {a['answer']}" + (f" ({a['detail']})" if a["detail"] else ""))


def _answers_hover(save: dict) -> str:
    n = len(save["answers"])
    return f"{_clock(save['ts'])}{n} history answer{'' if n == 1 else 's'}<br>" + "<br>".join(_said(a) for a in save["answers"])


def _when(ts: str) -> str:
    """An event time's place on the axis: its local day (`dates.local_day`, in `dates.LOCAL_ZONE`, the machine's own
    unless a test pins one), as the check-in `local_date` does; its first ten characters when it carries no zone."""
    return dates.local_day(ts)


def _at(c: dict) -> str:
    """A check-in's place on the axis: its day (`_day`), so same-day check-ins
    keep the order they were logged in."""
    return _day(c)


def _clock(ts: str) -> str:
    """The local time of day of an event time as `HH:MM · `, or nothing when it has none (or isn't readable)."""
    try:
        parsed = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return ""
    return f"{parsed.astimezone(dates.LOCAL_ZONE):%H:%M} · " if parsed.tzinfo is not None and "T" in str(ts) else ""


def _by_day(points: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """One point per day, in day order, its hover holding every hover of that day in the order given."""
    days: dict[str, list[str]] = {}
    for day, hover in points:
        days.setdefault(day, []).append(hover)
    return [(day, "<br><br>".join(days[day])) for day in sorted(days)]


def _how_checked(r: dict) -> str:
    """How many of a marker's values no person checked, and how they arrived: ", 2 Auto-read"."""
    return "".join(f", {r[tier]} {trust.mark(tier)}" for tier in trust.MARKS if r[tier])


def chart_html(m: dict, theme: str = "", text: str = "") -> str:
    """A standalone page with one Plotly figure; the route gives it the policy `trends.chart_csp` computes.
    `theme` is the Appearance pick (`trends.chart_css`). A narrow window gets its own layout of the same figure
    (`issue_timeline_phone`)."""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    rated = [c for c in m["checkins"] if c["severity_0_10"] is not None]
    unrated = [c for c in m["checkins"] if c["severity_0_10"] is None]
    records = [
        (LAB_ROW, "circle", [(r["day"], f"{r['n']} result{'' if r['n'] == 1 else 's'}{_how_checked(r)} · {r['doc_id']}") for r in m["labs"]]),
        (IMAGING_ROW, "square", [(r["day"], trends.plain(" ".join(x for x in (r["modality"], r["region"]) if x)) + f" · {r['doc_id']}") for r in m["imaging"]]),
        (MEASURED_ROW, "triangle-up", [(r["day"], f"{measurements.KIND_LABELS[r['kind']]}: {r['n']} value(s){_how_checked(r)} · {r['doc_id']}") for r in m["measured"]]),
        (TYPED_ROW, "triangle-up-open", _by_day([(r["day"], f"{r['sign']}: {r['n']} reading{'' if r['n'] == 1 else 's'} you typed") for r in m["typed"]])),
        *((label, symbol, _by_day([(r["day"], trends.plain(r["name"]) + f" · {r['doc_id']}") for r in m[table]]))
          for label, symbol, table in ((VACCINE_ROW, "cross", "immunizations"), (PROCEDURE_ROW, "star", "procedures"))),
        (CHECKIN_ROW, "circle-open", _by_day([(_at(c), _severity_hover(c)) for c in unrated])),
        (HISTORY_ROW, "diamond", _by_day([(_when(s["ts"]), _answers_hover(s)) for s in m["answers"]])),
        (LABS_CHOSEN_ROW, "square-open", _by_day([(_when(h["ts"]), f"{_clock(h['ts'])}a differential sees {labs_said(h['labs'])}") for h in m["labs_chosen"]])),
        *((label, "circle-open", days) for label, days in m["diaries"]),
    ]
    records = [r for r in records if r[2]]
    meds = len({p["name_entered"] for p in m["periods"]})
    panels = [("severity", "severity of each check-in (0-10)", 260)]
    if m["load"]:
        panels.append(("load", "training load per week (Garmin)", 130))
    if records:
        panels.append(("records", "records", 40 + 26 * len(records)))
    if meds:
        panels.append(("meds", "medications (from the medication log)", 40 + 26 * meds))
    heights = [h for _, _, h in panels]
    gap = 46
    total = sum(heights) + gap * (len(panels) - 1)
    fig = make_subplots(rows=len(panels), cols=1, shared_xaxes=True, vertical_spacing=gap / total if len(panels) > 1 else 0,
                        row_heights=heights, subplot_titles=[t for _, t, _ in panels])
    at = {name: n for n, (name, _, _) in enumerate(panels, 1)}

    fig.add_trace(go.Scatter(
        x=[_at(c) for c in rated], y=[c["severity_0_10"] for c in rated], mode="lines+markers", showlegend=False,
        line={"color": _LINE, "width": 2}, marker={"size": 9, "color": _LINE}, text=[_severity_hover(c) for c in rated],
        hovertemplate="%{x}<br>%{text}<extra></extra>",
    ), row=1, col=1)
    fig.update_yaxes(range=[-0.4, 10.4], dtick=2, row=1, col=1)
    if m["load"]:
        fig.add_trace(go.Bar(
            # A bar is centred on its x, and spans its Monday to Sunday less a gap.
            x=[f"{w['monday'] + timedelta(days=3)}T12:00" for w in m["load"]], y=[w["load"] for w in m["load"]],
            width=[6 * 86_400_000] * len(m["load"]), marker={"color": _LOAD, "line": {"width": 0}}, showlegend=False,
            text=[f"{w['iso_week']} (from {w['monday']}): load {w['load']:g}, {w['activities']} activit{'y' if w['activities'] == 1 else 'ies'}"
                  for w in m["load"]],
            textposition="none", hovertemplate="%{text}<extra></extra>",
        ), row=at["load"], col=1)
        fig.update_yaxes(rangemode="tozero", row=at["load"], col=1)
    for label, symbol, points in records:
        fig.add_trace(go.Scatter(
            x=[p[0] for p in points], y=[label] * len(points), mode="markers", showlegend=False,
            marker={"size": 11, "symbol": symbol, "color": _MARK}, text=[p[1] for p in points],
            hovertemplate="%{x}<br>%{text}<extra></extra>",
        ), row=at["records"], col=1)
    if records:
        fig.update_yaxes(type="category", autorange="reversed", row=at["records"], col=1)
    if meds:
        trends._add_strip(fig, "", m["periods"], m["first"], m["last"], row=at["meds"])
        fig.update_yaxes(type="category", autorange="reversed", row=at["meds"], col=1)

    notes = [f"{m['first']} to {m['last']}"]
    if not rated:
        notes.append("no check-in with a severity yet")
    notes.append("load, medications and records from documents are as of the last rebuild" if m["cache"] else "press Update database on Setup for the rest")
    if m["no_day"]:
        notes.append(f"{m['no_day']} vaccination(s) or procedure(s) without a full date not shown")
    if m["home_no_day"]:
        notes.append(f"{m['home_no_day']} value(s) measured at home without a date not shown")
    if m["typed_unread"]:
        notes.append(f"{m['typed_unread']} typed home reading(s) this version can't read not shown")
    if m["diary_unread"]:
        notes.append(f"{m['diary_unread']} diary entr{'y' if m['diary_unread'] == 1 else 'ies'} this version can't read not shown")
    title = m["issue"]["title"]
    fig.update_xaxes(type="date", range=[m["first"], (date.fromisoformat(m["last"]) + timedelta(days=2)).isoformat()], automargin=True)
    fig.update_yaxes(automargin=True)
    fig.update_layout(
        title={"text": f"{trends.plain(title)}<br><sup>{' · '.join(notes)}</sup>"}, height=total + 150, template="plotly_white", hovermode="closest",
        margin={"l": 60, "r": 20, "t": 100, "b": 50}, paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
    )
    return trends.page_html(fig, theme=theme, text=text, panels=len(panels),
                            narrow_script=issue_timeline_phone.script(fig, panels, trends.plain(title), notes))
