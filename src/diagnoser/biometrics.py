"""The metric table, the `biometrics_daily` cache table and the preferred source per metric (PLAN §5.1, §6.3).

**The metric table** (`METRICS`) is the seed every mapped wearable or tracker reading goes through: each
metric's name, its standard unit, and the units it converts from, by a factor. Adding a metric is a one-line
change with a test. A reading in a unit the table doesn't list is refused, never guessed.

**A vendor's composite score** (Fit's Heart Points, a recovery or readiness score) isn't in the table: a
mapping marks it `vendor = true`, and it is stored as `<source>:<name>`, in the unit the mapping gives, with no
conversion. It is charted, but `context` doesn't offer it as a measurement, because its formula is the vendor's.

**Two sources for one metric** (owner, 4 Dec 2026). Every source's value stays in `biometrics_daily`. The owner
picks one preferred source per metric on the page, as a `biometric_source_picked` event (`source` empty
clears it). `v_biometrics_daily_unified` keeps, per profile and metric:

- the picked source's rows, when there is a pick;
- otherwise the rows of the only source that has the metric;
- nothing, when two or more sources have it and none is picked: the page lists the metric instead of choosing.

Nothing is averaged.

**The other source beside the pick** (owner, 10 Dec 2026): one rule for every metric, not a gap set per metric.
Per profile, metric and other source (`beside`):

- the *paired days* are the days both the picked source and the other one report the metric;
- each paired day's difference is `100 × (other − pick) / mean(other, pick)` percent, a day whose mean is 0 or
  below skipped;
- the *limits of agreement* are the differences' median ± `LOA_Z` × `MAD_SCALE` × their median absolute
  deviation (robust Bland–Altman limits). The median and the scaled MAD keep a few odd days from widening the
  limits and hiding themselves, and a device that always reads a little higher (a steady offset) moves the
  median, so it isn't flagged: only a day out of line with the two sources' usual difference is;
- on a day outside the limits, the other source's value is shown beside the pick (the Garmin page's table of
  other daily measurements, and `context`);
- under `MIN_PAIRED_DAYS` paired days, nothing is shown beside the pick, and the page says how many there are.

When more than half the paired days share one difference (a source that copies the other), the MAD is 0 and the
limits close on that difference, so a day that differs at all is shown. A difference is rounded to `PCT_DIGITS`
first, so the float noise of a unit conversion doesn't count as one.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from diagnoser.errors import UserError
from diagnoser.events import append as append_event
from diagnoser.layout import PROFILE, SLUG


@dataclass(frozen=True)
class Metric:
    name: str
    unit: str
    units: dict[str, float] = field(default_factory=dict)  # accepted unit (lowercase) -> factor to `unit`
    label: str = ""


def _m(name: str, unit: str, label: str, **extra: float) -> Metric:
    units = {unit.lower(): 1.0} | {k.lower(): v for k, v in extra.items()}
    return Metric(name, unit, units, label)


_BPM = {"beats/min": 1.0, "/min": 1.0}
_KCAL = {"cal": 1.0, "kj": 1 / 4.184}  # "cal" on a tracker means the food calorie, the kcal
_MIN = {"minutes": 1.0, "h": 60.0, "hours": 60.0, "s": 1 / 60, "ms": 1 / 60_000}

# One line per metric: name, standard unit, label, then the units it converts from.
METRICS: dict[str, Metric] = {m.name: m for m in (
    _m("weight", "kg", "weight", lb=0.45359237, lbs=0.45359237, g=0.001),
    _m("body_fat", "%", "body fat"),
    _m("resting_hr", "bpm", "resting heart rate", **_BPM),
    _m("heart_rate_avg", "bpm", "average heart rate", **_BPM),
    _m("heart_rate_min", "bpm", "lowest heart rate", **_BPM),
    _m("heart_rate_max", "bpm", "highest heart rate", **_BPM),
    _m("hrv_rmssd", "ms", "HRV (RMSSD)"),
    _m("sleep_min", "min", "sleep", **_MIN),
    _m("steps", "count", "steps", steps=1.0),
    _m("distance", "km", "distance", m=0.001, mi=1.609344),
    _m("calories_total", "kcal", "calories (total)", **_KCAL),
    _m("calories_active", "kcal", "calories (active)", **_KCAL),
    _m("active_min", "min", "active minutes", **_MIN),
    _m("bp_systolic", "mmHg", "blood pressure (systolic)"),
    _m("bp_diastolic", "mmHg", "blood pressure (diastolic)"),
    _m("spo2", "%", "blood oxygen"),
    _m("respiratory_rate", "/min", "breathing rate", brpm=1.0, **{"breaths/min": 1.0}),
)}

LOA_Z = 1.96  # Bland–Altman's limits of agreement: the normal quantile that holds 95 % of the usual days between them
MAD_SCALE = 1.4826  # turns a median absolute deviation into an estimate of the standard deviation (normal data)
MIN_PAIRED_DAYS = 14  # fewer days both sources report, and nothing is shown beside the pick
PCT_DIGITS = 4  # a difference is rounded to 0.0001 %, so a unit conversion's float noise isn't a difference

PICK_KIND = "biometric_source_picked"
VENDOR_SEP = ":"
METRIC_NAME = r"[a-z][a-z0-9_]{0,47}"
_VENDOR_UNIT = re.compile(r"[A-Za-z%/]{1,16}")

SCHEMA = """
CREATE TABLE biometrics_daily (
    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),
    date TEXT NOT NULL,
    source TEXT NOT NULL,
    metric TEXT NOT NULL,
    value REAL NOT NULL,
    unit TEXT,
    source_file TEXT,
    PRIMARY KEY (profile_id, date, source, metric)
);
CREATE TABLE biometric_source_pick (
    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),
    metric TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (profile_id, metric)
);
CREATE VIEW v_biometrics_daily_unified AS
SELECT b.profile_id, b.date, b.source, b.metric, b.value, b.unit, b.source_file
FROM biometrics_daily b
LEFT JOIN biometric_source_pick k ON k.profile_id = b.profile_id AND k.metric = b.metric
WHERE (k.source IS NOT NULL AND b.source = k.source)
   OR (k.source IS NULL AND (SELECT COUNT(DISTINCT o.source) FROM biometrics_daily o
                             WHERE o.profile_id = b.profile_id AND o.metric = b.metric) = 1);
"""


def is_vendor(metric: str) -> bool:
    return VENDOR_SEP in metric


def vendor_metric(source: str, name: str) -> str:
    return f"{source}{VENDOR_SEP}{name}"


def label(metric: str) -> str:
    if metric in METRICS:
        return METRICS[metric].label
    return metric.replace("_", " ")


def check_metric(name: str, unit: str) -> None:
    """Refuse a metric the table doesn't hold, or a unit it can't convert."""
    if name not in METRICS:
        raise UserError(f"unknown metric {name!r}; the known ones are {', '.join(sorted(METRICS))}")
    if unit.strip().lower() not in METRICS[name].units:
        raise UserError(f"metric {name} can't be read in {unit!r}; it takes {', '.join(sorted(METRICS[name].units))}")


def check_vendor_unit(unit: str) -> None:
    if not _VENDOR_UNIT.fullmatch(unit or ""):
        raise UserError("a vendor score's `unit` must be a short word (letters, % or /)")


def convert(name: str, value: float, unit: str) -> float | None:
    """The value in the metric's standard unit, or None when the metric or unit is unknown."""
    m = METRICS.get(name)
    factor = m.units.get(unit.strip().lower()) if m else None
    if factor is None:
        return None
    out = value * factor
    return round(out, 6)


# ---- the preferred source ----------------------------------------------------------


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def pick(root: Path, profile: str, metric: str, source: str, machine: str, now: str | None = None) -> dict:
    """Record the owner's preferred source for one metric (an empty source clears the pick)."""
    if not re.fullmatch(PROFILE, profile or ""):
        raise UserError("invalid profile token")
    if not re.fullmatch(rf"{METRIC_NAME}|(?:{SLUG}){VENDOR_SEP}{METRIC_NAME}", metric or ""):
        raise UserError("invalid metric name")
    if source and not re.fullmatch(SLUG, source):
        raise UserError("invalid source name")
    ev = {"id": f"ev-{secrets.token_hex(8)}", "ts": now or _now(), "kind": PICK_KIND, "metric": metric, "source": source}
    append_event(root, profile, machine, ev)
    return ev


def apply(conn: sqlite3.Connection) -> dict[str, int]:
    """Fill `biometric_source_pick` from the log, the latest pick per profile and metric winning."""
    picks: dict[tuple[int, str], str] = {}
    for pid, payload in conn.execute(
        "SELECT profile_id, payload FROM events WHERE kind = ? ORDER BY ts, day, machine, seq, id", (PICK_KIND,)
    ):
        ev = json.loads(payload)
        metric, source = ev.get("metric"), ev.get("source")
        if not isinstance(metric, str) or not isinstance(source, str):
            continue
        if source:
            picks[(pid, metric)] = source
        else:
            picks.pop((pid, metric), None)
    conn.executemany("INSERT INTO biometric_source_pick (profile_id, metric, source) VALUES (?,?,?)",
                     [(pid, m, s) for (pid, m), s in sorted(picks.items())])
    return {"biometric_source_picks": len(picks)}


def sources_by_metric(conn: sqlite3.Connection, profile: str) -> list[dict]:
    """Per metric with two or more sources: each source's day count, the days both hold, and the pick.

    None from a cache built before the pick table: the next rebuild makes it.
    """
    try:
        return _sources_by_metric(conn, profile)
    except sqlite3.OperationalError:
        return []


def _sources_by_metric(conn: sqlite3.Connection, profile: str) -> list[dict]:
    rows = conn.execute(
        "SELECT b.metric, b.source, COUNT(*) FROM biometrics_daily b JOIN profiles p USING (profile_id) "
        "WHERE p.token = ? GROUP BY b.metric, b.source ORDER BY b.metric, b.source", (profile,)
    ).fetchall()
    by: dict[str, dict[str, int]] = {}
    for metric, source, n in rows:
        by.setdefault(metric, {})[source] = n
    picks = dict(conn.execute(
        "SELECT k.metric, k.source FROM biometric_source_pick k JOIN profiles p USING (profile_id) WHERE p.token = ?", (profile,)
    ).fetchall())
    out = []
    for metric, counts in sorted(by.items()):
        if len(counts) < 2:
            continue
        shared = conn.execute(
            "SELECT COUNT(*) FROM (SELECT b.date FROM biometrics_daily b JOIN profiles p USING (profile_id) "
            "WHERE p.token = ? AND b.metric = ? GROUP BY b.date HAVING COUNT(DISTINCT b.source) > 1)", (profile, metric)
        ).fetchone()[0]
        out.append({"metric": metric, "label": label(metric), "sources": counts, "shared_days": shared, "pick": picks.get(metric)})
    return out


# ---- the other source beside the pick ------------------------------------------------------


def pct_difference(pick: float, other: float) -> float | None:
    """`100 × (other − pick) / mean(other, pick)`, rounded to `PCT_DIGITS`; None when the mean is 0 or below."""
    mean = (pick + other) / 2
    return round(100 * (other - pick) / mean, PCT_DIGITS) if mean > 0 else None


def agreement_limits(diffs: list[float]) -> tuple[float, float] | None:
    """(low, high), the robust limits of agreement of the percentage differences; None under `MIN_PAIRED_DAYS` of them."""
    if len(diffs) < MIN_PAIRED_DAYS:
        return None
    mid = statistics.median(diffs)
    half = LOA_Z * MAD_SCALE * statistics.median(abs(d - mid) for d in diffs)
    return mid - half, mid + half


def beside(conn: sqlite3.Connection, profile: str) -> list[dict]:
    """Per picked metric and other source: the paired days, the limits, and the days outside them.

    Each entry: `metric`, `label`, `pick` and `source` (the other one), `paired` (the days both report, with a mean
    above 0), `limits` ((low, high) in %, or None under `MIN_PAIRED_DAYS` paired days) and `days`, by date, the
    days outside the limits: `value` (the pick's), `other` (the other source's) and `pct`. Every paired day counts,
    not only the weeks a page or a bundle shows. None from a cache built before the pick table.
    """
    try:
        rows = conn.execute(
            "SELECT b.metric, b.source, b.date, b.value, k.source FROM biometrics_daily b JOIN profiles p USING (profile_id) "
            "JOIN biometric_source_pick k ON k.profile_id = b.profile_id AND k.metric = b.metric "
            "WHERE p.token = ? ORDER BY b.metric, b.source, b.date", (profile,)
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    by: dict[str, dict[str, dict[str, float]]] = {}  # metric -> source -> date -> value
    picks: dict[str, str] = {}
    for metric, source, day, value, picked in rows:
        by.setdefault(metric, {}).setdefault(source, {})[day] = value
        picks[metric] = picked
    out = []
    for metric, sources in sorted(by.items()):
        mine = sources.get(picks[metric])
        if not mine:  # a pick of a source with no rows: the view shows nothing, so nothing is beside it
            continue
        for other, theirs in sorted(sources.items()):
            if other == picks[metric]:
                continue
            diffs = {d: p for d in sorted(mine.keys() & theirs.keys()) if (p := pct_difference(mine[d], theirs[d])) is not None}
            lim = agreement_limits(list(diffs.values()))
            days = {d: {"value": mine[d], "other": theirs[d], "pct": p} for d, p in diffs.items()
                    if lim is not None and not lim[0] <= p <= lim[1]}
            out.append({"metric": metric, "label": label(metric), "pick": picks[metric], "source": other, "paired": len(diffs),
                        "limits": lim, "days": days})
    return out
