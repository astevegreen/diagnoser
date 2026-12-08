"""`diagnoser import`, the general wearable and tracker importer (PLAN §6.3, M2c).

A CSV or TSV dropped in `inbox/` (Google Fit's daily summary out of a Takeout zip, say) is matched to a
`wide` or `long` table of a confirmed source mapping, `mappings/sources/<profile>/<source>.toml`, by its header
row, never by its file name. There is no code per platform: the mapping names the columns.

- **Matching.** The header row is the first of the file's first 20 lines that holds every column one table names.
  A file that matches exactly one table is imported with it. A file that matches none, or more than one (both
  profiles mapping the same platform, say), stays in `inbox/`; the Source map page lists it with its header row.
- **Reading.** Only the date column and the columns the mapping names are read; the rest of the row (an
  account name, a location) is never parsed. The date is taken as printed and cut to its day, with no time-zone
  conversion. An empty cell is no reading. Units are converted through `biometrics.METRICS`; a vendor score is
  kept as printed, as `<source>:<name>`.
- **Refusing.** An unreadable date, a value that isn't a number, an unknown metric or unit, a row of the wrong
  width, or two readings of one metric on one day without `per_day` refuses the whole file, with counts only;
  nothing is half-imported, and the file stays in `inbox/`.
- **Archiving.** An imported file moves to `imports/<profile>/<source>/<yyyy-mm-dd>-<sha8>/` beside
  `daily.json` (the readings, in standard units, and the mapping's hash) and an `import_order` counter, so the
  same file twice adds nothing. Where two imports of one source hold the same day and metric, the later import
  wins, so `rebuild` stays deterministic.

`load` fills `biometrics_daily` from the `daily.json` files only. Output is counts only; file names go to the
import log.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from diagnoser import biometrics
from diagnoser.errors import UserError
from diagnoser.layout import PROFILE, SLUG, is_junk
from diagnoser.paths import atomic_write_text, nfc
from diagnoser.scrub import Scrubber
from diagnoser.sources import (
    DAILY_LAYOUTS,
    RESERVED_SOURCES,
    SourceTable,
    _decode_file,
    _delimiter_for,
    _find_header,
    _parse_date,
    _parse_number,
    _split_lines,
    header_for_file,
    load_all_tables,
    matches_file,
)

EXTRACT = "daily.json"
ORDER = "import_order"
EXTRACT_VERSION = 1
_IMPORT_DIR = re.compile(r"\d{4}-\d{2}-\d{2}-[0-9a-f]{8}")
_SUFFIXES = (".csv", ".tsv")

# what refuses a file, in the order the message lists them
_REFUSALS = {
    "width": "row(s) of the wrong width",
    "date": "unreadable or blank date(s)",
    "number": "value(s) that aren't a number",
    "metric": "unknown metric name(s)",
    "unit": "unknown unit(s)",
    "twice": "metric-day(s) with two readings and no `per_day`",
}


@dataclass
class WearableReport:
    imported: int = 0
    readings: int = 0
    already: int = 0
    unmatched: int = 0
    ambiguous: int = 0
    refused: int = 0
    problems: list[str] = field(default_factory=list)  # inbox names and reasons, for the log only


def _aggregate(values: list[float], how: str) -> float:
    if how == "first":
        return values[0]
    if how == "last":
        return values[-1]
    if how == "min":
        return min(values)
    if how == "max":
        return max(values)
    return round(sum(values) / len(values), 6)


def parse_file(path: Path, table: SourceTable) -> list[dict]:
    """The file's readings as `{date, metric, value, unit}` in standard units, or UserError with counts only."""
    spec = table.spec
    text, _ = _decode_file(path, spec["encoding"])
    lines = _split_lines(text)
    delim = _delimiter_for(spec, path.suffix)
    found = _find_header(lines, delim, table.required_columns)
    if found is None:
        raise UserError("header columns not found in the first 20 lines")
    header_line, header = found
    col = {name: i for i, name in enumerate(header)}
    end = len(lines) - spec["footer_lines"] if spec["footer_lines"] else len(lines)
    bad = dict.fromkeys(_REFUSALS, 0)
    readings: dict[tuple[str, str], list[float]] = {}
    units: dict[str, str] = {}

    def put(day: str, metric: str, value: float, unit: str) -> None:
        readings.setdefault((day, metric), []).append(value)
        units[metric] = unit

    for line_no in range(header_line + 1, end + 1):
        raw = lines[line_no - 1]
        if not raw.strip():
            continue
        cells = [c.strip() for c in next(csv.reader([raw], delimiter=delim))]
        if len(cells) != len(header):
            bad["width"] += 1
            continue
        try:
            day = _parse_date(cells[col[spec["date"]]], spec["date_format"])
        except UserError:
            bad["date"] += 1
            continue
        if table.layout == "wide":
            for column, m in spec["metrics"].items():
                cell = cells[col[column]]
                if not cell:
                    continue
                value, comp, wrong = _parse_number(cell, spec["decimal"])
                if value is None or comp or wrong:
                    bad["number"] += 1
                    continue
                if m.get("vendor"):
                    put(day, biometrics.vendor_metric(table.source, m["metric"]), value, m["unit"])
                else:
                    put(day, m["metric"], biometrics.convert(m["metric"], value, m["unit"]), biometrics.METRICS[m["metric"]].unit)
        else:
            cell = cells[col[spec["value"]]]
            if not cell:
                continue
            given = cells[col[spec["metric"]]]
            metric = (spec.get("metric_names") or {}).get(given, given)
            if metric not in biometrics.METRICS:
                bad["metric"] += 1
                continue
            value, comp, wrong = _parse_number(cell, spec["decimal"])
            if value is None or comp or wrong:
                bad["number"] += 1
                continue
            std = biometrics.convert(metric, value, cells[col[spec["unit"]]])
            if std is None:
                bad["unit"] += 1
                continue
            put(day, metric, std, biometrics.METRICS[metric].unit)

    how = spec.get("per_day")
    rows = []
    for (day, metric), values in sorted(readings.items()):
        if len(values) > 1 and not how:
            bad["twice"] += 1
            continue
        rows.append({"date": day, "metric": metric, "value": _aggregate(values, how or "first"), "unit": units[metric]})
    if any(bad.values()):
        raise UserError("refused: " + ", ".join(f"{n} {_REFUSALS[k]}" for k, n in bad.items() if n))
    if not rows:
        raise UserError("no readings in the file")
    return rows


# ---- import -----------------------------------------------------------------------


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _order(folder: Path) -> int:
    try:
        return int((folder / ORDER).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def import_dirs(base: Path) -> list[Path]:
    """A source's import folders holding an extract, oldest first (by `import_order`, then name)."""
    if not base.is_dir():
        return []
    dirs = [d for d in base.iterdir() if d.is_dir() and _IMPORT_DIR.fullmatch(d.name) and (d / EXTRACT).is_file()]
    return sorted(dirs, key=lambda d: (_order(d), d.name))


def _archived(folder: Path, sha: str) -> bool:
    return (folder / EXTRACT).is_file() and any(f.is_file() and f.name not in (EXTRACT, ORDER) and _sha256(f) == sha for f in folder.iterdir())


def daily_tables(root: Path) -> list[SourceTable]:
    return [t for t in load_all_tables(root) if t.layout in DAILY_LAYOUTS]


def inbox_files(root: Path) -> list[Path]:
    inbox = root / "inbox"
    if not inbox.is_dir():
        return []
    return [p for p in sorted(inbox.iterdir(), key=lambda p: p.name)
            if p.is_file() and not is_junk(nfc(p.name)) and p.suffix.lower() in _SUFFIXES]


def run_import(root: Path, today: str | None = None) -> WearableReport:
    """Import every CSV/TSV in inbox/ that matches exactly one wide or long table."""
    today = today or date.today().isoformat()
    rep = WearableReport()
    files = inbox_files(root)
    if not files:
        return rep
    try:
        every = load_all_tables(root)
    except UserError as exc:  # a mapping file that no longer reads stops this importer only, not the others in the run
        rep.problems.append(f"wearable files left in inbox/: {exc}")
        rep.unmatched += len(files)
        return rep
    tables = [t for t in every if t.layout in DAILY_LAYOUTS]
    labs = [t for t in every if t.layout == "labs"]
    for path in files:
        name = nfc(path.name)
        hits = [t for t in tables if matches_file(path, t)]
        if not hits:
            if not any(matches_file(path, t) for t in labs):  # a lab table is the Source map page's to flag
                rep.unmatched += 1
                rep.problems.append(f"{name}: matches no wearable mapping; left in inbox/ (see the Source map page)")
            continue
        if len(hits) > 1:
            rep.ambiguous += 1
            rep.problems.append(f"{name}: matches {len(hits)} mappings ({', '.join(f'{t.profile}/{t.mapping_id}' for t in hits)}); left in inbox/")
            continue
        table = hits[0]
        try:
            sha = _sha256(path)
        except OSError:
            rep.problems.append(f"{name}: not readable yet; left in inbox/ for the next run")
            continue
        base = root / "imports" / table.profile / table.source
        existing = next((d for d in sorted(base.glob(f"*-{sha[:8]}")) if d.is_dir()), None) if base.is_dir() else None
        if existing is not None and _archived(existing, sha):
            rep.already += 1
            path.unlink()  # an identical copy is already archived: nothing is lost
            continue
        try:
            rows = parse_file(path, table)
        except UserError as exc:
            rep.refused += 1
            rep.problems.append(f"{name}: {table.profile}/{table.mapping_id}: {exc}; left in inbox/")
            continue
        except OSError:
            rep.problems.append(f"{name}: not readable yet; left in inbox/ for the next run")
            continue
        dest = existing or base / f"{today}-{sha[:8]}"
        dest.mkdir(parents=True, exist_ok=True)
        others = [d for d in import_dirs(base) if d != dest]
        extract = {"version": EXTRACT_VERSION, "source": table.source, "table": table.name, "mapping_hash": table.mapping_hash, "rows": rows}
        atomic_write_text(dest / EXTRACT, json.dumps(extract, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        if _order(dest) == 0:  # a folder an interrupted run left keeps its place among the imports
            atomic_write_text(dest / ORDER, f"{max((_order(d) for d in others), default=0) + 1}\n")
        target, n = dest / name, 1
        while target.exists():
            target = dest / f"{path.stem} ({n}){path.suffix}"
            n += 1
        shutil.move(path, target)
        rep.imported += 1
        rep.readings += len(rows)
    return rep


def summary(rep: WearableReport) -> str:
    return (
        f"Wearables: {rep.imported} file(s) imported, {rep.readings} daily reading(s); {rep.already} already imported, "
        f"{rep.unmatched} not matched to a mapping, {rep.ambiguous} matching more than one, {rep.refused} refused."
    )


# ---- cache ------------------------------------------------------------------------


def _read_extract(folder: Path, profile: str, source: str) -> dict:
    try:
        data = json.loads((folder / EXTRACT).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise UserError(f"a {source} import for profile {profile} ({folder.name}) has an unreadable {EXTRACT}") from None
    if not isinstance(data, dict) or data.get("version") != EXTRACT_VERSION or not isinstance(data.get("rows"), list):
        raise UserError(f"a {source} import for profile {profile} ({folder.name}) has an {EXTRACT} of an unknown version")
    return data


def load(conn: sqlite3.Connection, root: Path, ids: dict[str, int]) -> dict[str, int]:
    """Load every mapped source's extracts into `biometrics_daily`, the later import winning a day and metric."""
    daily: dict[tuple[str, str, str, str], tuple[dict, str]] = {}
    imports = root / "imports"
    profiles = sorted(p for p in imports.iterdir() if p.is_dir() and re.fullmatch(PROFILE, p.name) and p.name != "phone") if imports.is_dir() else []
    for profile_dir in profiles:
        for source_dir in sorted(d for d in profile_dir.iterdir() if d.is_dir() and re.fullmatch(SLUG, d.name) and d.name not in RESERVED_SOURCES):
            dirs = import_dirs(source_dir)
            if dirs and profile_dir.name not in ids:
                raise UserError(f"imports/ holds a {source_dir.name} import for profile {profile_dir.name}, which profiles.toml doesn't list")
            for d in dirs:
                for r in _read_extract(d, profile_dir.name, source_dir.name)["rows"]:
                    daily[(profile_dir.name, r["date"], source_dir.name, r["metric"])] = (r, d.name)
    conn.executemany(
        "INSERT INTO biometrics_daily (profile_id, date, source, metric, value, unit, source_file) VALUES (?,?,?,?,?,?,?)",
        [(ids[p], day, source, metric, r["value"], r.get("unit"), f"{source}/{folder}")
         for (p, day, source, metric), (r, folder) in sorted(daily.items())],
    )
    return {"biometrics_mapped": len(daily)}


# ---- the Source map page ------------------------------------------------------------


def inbox_status(root: Path) -> list[dict]:
    """Each CSV/TSV in inbox/ that isn't a lab table: its header row (owner's page) and how many wearable tables it matches."""
    tables = daily_tables(root)
    labs = [t for t in load_all_tables(root) if t.layout == "labs"]
    scrub = Scrubber.from_identities(root / "private" / "identities.json")
    out = []
    for idx, path in enumerate(inbox_files(root), 1):
        if any(matches_file(path, t) for t in labs):
            continue
        out.append({"label": f"inbox #{idx}", "headers": header_for_file(path, scrub),
                    "matches": [f"{t.profile}/{t.mapping_id}" for t in tables if matches_file(path, t)]})
    return out


def preview(root: Path, tables: list[SourceTable], limit: int = 10) -> dict | None:
    """The first readings of the first inbox file a proposed wide or long table matches, or why it would be refused."""
    for table in tables:
        if table.layout not in DAILY_LAYOUTS:
            continue
        for path in inbox_files(root):
            if matches_file(path, table):
                try:
                    rows = parse_file(path, table)
                except (UserError, OSError) as exc:
                    return {"error": str(exc) if isinstance(exc, UserError) else "the file can't be read"}
                return {"rows": rows[:limit], "total": len(rows)}
    return None
