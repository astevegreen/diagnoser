"""`diagnoser import`, the general wearable and tracker importer (PLAN §6.3, M2c).

A CSV or TSV dropped in `inbox/` (Google Fit's daily summary out of a Takeout zip, say) is matched to a
`wide` or `long` table of a confirmed source mapping, `mappings/sources/<profile>/<source>.toml`, by its header
row, never by its file name. There is no code per platform: the mapping names the columns.

- **Matching.** The header row is the first of the file's first 20 lines that holds every column one table names.
  A file that matches exactly one table is imported with it. A file that matches none, or more than one (both
  profiles mapping the same platform, say), stays in `inbox/`; the Source map page lists it with its header row.
  For a file two or more tables match, the owner picks one there; the pick is kept by the file's SHA-256 in
  `private/wearable_assignments.json` and the next import uses it (and drops the pick once the file is archived).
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

import hashlib
import json
import re
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from diagnoser import biometrics
from diagnoser import extracts
from diagnoser.errors import UserError
from diagnoser.layout import PROFILE, SLUG, is_junk
from diagnoser.paths import atomic_write_text, nfc
from diagnoser.scrub import Scrubber
from diagnoser.sources import (
    DAILY_LAYOUTS,
    RESERVED_SOURCES,
    SourceTable,
    _data_records,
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
OWN_FILES = (EXTRACT, ORDER)
ASSIGNMENTS = "wearable_assignments.json"
_SHA = re.compile(r"[0-9a-f]{64}")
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
    repaired: int = 0  # import folders whose extract was written again from the archived original
    skipped_folders: list[str] = field(default_factory=list)  # import folders this run couldn't read, and why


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

    for _first, _last, cells in _data_records(lines, delim, header_line, end):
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
    """A source's import folders, with or without their extract, oldest first (by `import_order`, then name)."""
    if not base.is_dir():
        return []
    dirs = [d for d in base.iterdir() if d.is_dir() and _IMPORT_DIR.fullmatch(d.name) and extracts.holds_import(d)]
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


def _assignments_path(root: Path) -> Path:
    return root / "private" / ASSIGNMENTS


def assignments(root: Path) -> dict[str, str]:
    """The owner's picks for files two or more tables match: file SHA-256 to `<profile>/<mapping_id>`."""
    try:
        data = json.loads(_assignments_path(root).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise UserError(f"private/{ASSIGNMENTS} can't be read") from exc
    if not isinstance(data, dict):
        raise UserError(f"private/{ASSIGNMENTS} isn't an object")
    return {k: v for k, v in data.items() if isinstance(k, str) and _SHA.fullmatch(k) and isinstance(v, str)}


def _write_assignments(root: Path, data: dict[str, str]) -> None:
    atomic_write_text(_assignments_path(root), json.dumps(dict(sorted(data.items())), indent=1) + "\n")


def _label(t: SourceTable) -> str:
    return f"{t.profile}/{t.mapping_id}"


def assign(root: Path, sha: str, choice: str) -> str:
    """Record which matching table imports the inbox file with this SHA-256 (an empty choice clears the pick).

    Only a file in inbox/ that two or more tables match, and only one of those tables, can be picked."""
    if not _SHA.fullmatch(sha or ""):
        raise UserError("invalid file reference")
    tables = daily_tables(root)
    path = next((p for p in inbox_files(root) if _sha256(p) == sha), None)
    if path is None:
        raise UserError("that file is no longer in inbox/")
    hits = [_label(t) for t in tables if matches_file(path, t)]
    if len(hits) < 2:
        raise UserError("that file doesn't need a pick: fewer than two mappings match it")
    if choice and choice not in hits:
        raise UserError("that mapping doesn't match the file")
    data = assignments(root)
    if data.get(sha, "") == choice:
        return "unchanged"
    if choice:
        data[sha] = choice
    else:
        data.pop(sha, None)
    _write_assignments(root, data)
    return "assigned" if choice else "cleared"


def _dump(table: SourceTable, rows: list[dict]) -> str:
    extract = {"version": EXTRACT_VERSION, "source": table.source, "table": table.name, "mapping_hash": table.mapping_hash, "rows": rows}
    return extracts.dump(extract)


def _repair(root: Path, rep: WearableReport) -> None:
    """Write each unreadable extract again from the file archived beside it, by the mapping that fits it now; what can't be
    is reported and left as it is. The folder keeps its place among the imports."""
    for profile, folder in _folders(root):
        source = folder.parent.name
        try:
            got = _read_extract(folder, profile, source)
        except extracts.Newer as exc:
            rep.skipped_folders.append(str(exc))
            continue
        if got.state == extracts.OK:
            continue
        where = extracts.place(folder, got.state, OWN_FILES)
        if got.state in (extracts.WAITING, extracts.EMPTY, extracts.MISSING):
            rep.skipped_folders.append(where)
            continue
        try:
            original = extracts.original_of(folder, OWN_FILES, _sha256)
            if original is None:
                rep.skipped_folders.append(f"{where}: no whole original there; put the file in inbox/ again")
                continue
            hits = [t for t in daily_tables(root) if (t.profile, t.source) == (profile, source) and matches_file(original, t)]
            if len(hits) > 1 or got.data.get("table"):
                hits = [t for t in hits if t.name == got.data.get("table")]  # an older extract still names its table
            if len(hits) != 1:
                rep.skipped_folders.append(f"{where}: not exactly one mapping fits its original; check the Source map page, or put the file in inbox/ again")
                continue
            atomic_write_text(folder / EXTRACT, _dump(hits[0], parse_file(original, hits[0])))
        except UserError:  # its text can hold a column name, and this line is printed
            rep.skipped_folders.append(f"{where}: its mapping can't be used or can't read the original; check the Source map page")
            continue
        except OSError:
            rep.skipped_folders.append(f"{where}: its original couldn't be read; try again later")
            continue
        rep.repaired += 1


def run_import(root: Path, today: str | None = None) -> WearableReport:
    """Import every CSV/TSV in inbox/ that matches exactly one wide or long table.

    First, earlier imports whose extract can't be read are written again from their archived originals (`_repair`)."""
    today = today or date.today().isoformat()
    rep = WearableReport()
    _repair(root, rep)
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
    try:
        picks = assignments(root)
    except UserError as exc:  # unreadable picks: the files they name stay in inbox/, the rest import
        rep.problems.append(str(exc))
        picks = {}
    done: list[str] = []
    for path in files:
        name = nfc(path.name)
        hits = [t for t in tables if matches_file(path, t)]
        if not hits:
            if not any(matches_file(path, t) for t in labs):  # a lab table is the Source map page's to flag
                rep.unmatched += 1
                rep.problems.append(f"{name}: matches no wearable mapping; left in inbox/ (see the Source map page)")
            continue
        try:
            sha = _sha256(path)
        except OSError:
            rep.problems.append(f"{name}: not readable yet; left in inbox/ for the next run")
            continue
        if len(hits) > 1:
            hits = [t for t in hits if _label(t) == picks.get(sha)]
            if len(hits) != 1:
                rep.ambiguous += 1
                rep.problems.append(f"{name}: matches more than one mapping and none is picked; left in inbox/ (pick one on the Source map page)")
                continue
        table = hits[0]
        base = root / "imports" / table.profile / table.source
        existing = next((d for d in sorted(base.glob(f"*-{sha[:8]}")) if d.is_dir()), None) if base.is_dir() else None
        state = extracts.OK  # of the folder this same file already has
        archived = existing is not None and _archived(existing, sha)
        if existing is not None and (existing / EXTRACT).is_file():
            try:
                state = _read_extract(existing, table.profile, table.source).state
            except extracts.Newer as exc:
                if not archived:  # only its original is missing, and newer code's extract isn't ours to write over
                    rep.refused += 1
                    rep.problems.append(f"{name}: {exc}; left in inbox/")
                    continue
            if state == extracts.WAITING and not archived:
                rep.problems.append(f"{name}: its import folder isn't readable yet; left in inbox/ for the next run")
                continue
        if archived and state in (extracts.OK, extracts.WAITING):
            rep.already += 1
            try:
                path.unlink()  # an identical copy is already archived: nothing is lost
            except OSError:
                rep.problems.append(f"{name}: could not be removed from inbox/; left there for the next run")
                continue
            done.append(sha)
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
        atomic_write_text(dest / EXTRACT, _dump(table, rows))
        if _order(dest) == 0:  # a folder an interrupted run left keeps its place among the imports
            atomic_write_text(dest / ORDER, f"{max((_order(d) for d in others), default=0) + 1}\n")
        rep.skipped_folders = [s for s in rep.skipped_folders if f"/{table.source}/{dest.name} " not in s]  # readable again
        target, n = dest / name, 1
        while target.exists():
            target = dest / f"{path.stem} ({n}){path.suffix}"
            n += 1
        try:
            if _archived(dest, sha):
                path.unlink()  # only the extract was missing: the original is already there
            else:
                shutil.move(path, target)
        except OSError:
            rep.problems.append(f"{name}: could not be moved out of inbox/; left there for the next run")
            continue
        rep.imported += 1
        rep.readings += len(rows)
        done.append(sha)
    if any(sha in picks for sha in done):
        _write_assignments(root, {k: v for k, v in picks.items() if k not in done})
    return rep


def summary(rep: WearableReport) -> str:
    return (
        f"Wearables: {rep.imported} file(s) imported, {rep.readings} daily reading(s); {rep.already} already imported, "
        f"{rep.unmatched} not matched to a mapping, {rep.ambiguous} matching more than one, {rep.refused} refused."
        + extracts.summary(rep.repaired, rep.skipped_folders)
    )


# ---- cache ------------------------------------------------------------------------


def _sound(data: dict) -> bool:
    """Whether an extract of this version holds what `load` reads."""
    rows = data.get("rows")
    return isinstance(rows, list) and all(
        isinstance(r, dict) and isinstance(r.get("date"), str) and isinstance(r.get("metric"), str) and extracts.number(r.get("value")) for r in rows)


def _read_extract(folder: Path, profile: str, source: str) -> extracts.Extract:
    """The folder's extract, or why it is skipped; one from newer code refuses (`extracts.Newer`)."""
    return extracts.read(folder / EXTRACT, EXTRACT_VERSION, _sound, f"a {source} import for profile {profile} ({folder.name})")


def _folders(root: Path) -> list[tuple[str, Path]]:
    """(profile, import folder) of every mapped source's imports, each source's oldest first."""
    imports = root / "imports"
    profiles = sorted(p for p in imports.iterdir() if p.is_dir() and re.fullmatch(PROFILE, p.name) and p.name != "phone") if imports.is_dir() else []
    return [(p.name, d) for p in profiles
            for s in sorted(d for d in p.iterdir() if d.is_dir() and re.fullmatch(SLUG, d.name) and d.name not in RESERVED_SOURCES)
            for d in import_dirs(s)]


def load(conn: sqlite3.Connection, root: Path, ids: dict[str, int], skipped: list[str] | None = None) -> dict[str, int]:
    """Load every mapped source's extracts into `biometrics_daily`, the later import winning a day and metric.

    A folder whose extract is older or damaged is left out and its place added to `skipped`; one from newer code refuses."""
    daily: dict[tuple[str, str, str, str], tuple[dict, str]] = {}
    for profile, d in _folders(root):
        source = d.parent.name
        if profile not in ids:
            raise UserError(f"imports/ holds a {source} import for profile {profile}, which profiles.toml doesn't list")
        got = _read_extract(d, profile, source)
        if got.state != extracts.OK:
            if skipped is not None:
                skipped.append(extracts.place(d, got.state, OWN_FILES))
            continue
        for r in got.data["rows"]:
            daily[(profile, r["date"], source, r["metric"])] = (r, d.name)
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
    try:
        picks = assignments(root)
    except UserError:
        picks = {}
    for idx, path in enumerate(inbox_files(root), 1):
        if any(matches_file(path, t) for t in labs):
            continue
        row = {"label": f"inbox #{idx}", "headers": header_for_file(path, scrub),
               "matches": [_label(t) for t in tables if matches_file(path, t)]}
        if len(row["matches"]) > 1:
            try:
                row["sha"] = _sha256(path)
            except OSError:
                pass
            else:
                row["picked"] = picks.get(row["sha"], "") if picks.get(row["sha"]) in row["matches"] else ""
        out.append(row)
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
