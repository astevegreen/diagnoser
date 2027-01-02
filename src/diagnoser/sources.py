"""Source mapping files and Route A lab table parsing (PLAN §6.3 and §6.4).

One TOML file per source and profile, `mappings/sources/<profile>/<source>.toml`,
holding one or more named tables (`[tables.<name>]`, or a single top-level table).
Each table names its layout (`labs`, `wide`, or `long`) and its columns.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import secrets
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from diagnoser import biometrics
from diagnoser.agent_scrub import for_agents
from diagnoser.checks import Check, check_flags, parse_range
from diagnoser.errors import UserError
from diagnoser.events import append as append_event
from diagnoser.events import read as read_events
from diagnoser.inventory import Inventory, profile_of, root_owners
from diagnoser.layout import PROFILE, SLUG
from diagnoser.pages import TABULAR
from diagnoser.paths import atomic_write_text
from diagnoser.scrub import Scrubber
from diagnoser.textfile import CP1252, UTF8, UTF16, decode, normalize

PROPOSED_KIND = "source_mapping_proposed"
ANSWERED_KIND = "source_mapping_answered"
HEADER_SCAN_LINES = 20
MAX_HEADER_CELL = 60
PER_DAY = ("first", "last", "min", "max", "mean")
LAYOUTS = ("labs", "wide", "long")
DAILY_LAYOUTS = ("wide", "long")
RESERVED_SOURCES = frozenset({"garmin", "fhir", "genome", "genome-card", "genome-reports", "phone"})  # imports/<profile>/<name>/ of the other importers
_ENCODINGS = ("auto", UTF8, UTF16, CP1252)
_DELIMITERS = (",", "\t", ";", "|")


@dataclass(frozen=True)
class SourceTable:
    profile: str
    source: str
    name: str
    layout: str
    spec: dict
    mapping_id: str
    mapping_hash: str

    @property
    def required_columns(self) -> tuple[str, ...]:
        if self.layout == "labs":
            cols = [self.spec["test"], self.spec["value"], self.spec["collected_at"]]
            for opt in ("unit", "range", "low", "high", "flag", "specimen", "loinc"):
                if self.spec.get(opt):
                    cols.append(self.spec[opt])
            return tuple(cols)
        if self.layout == "wide":
            return (self.spec["date"], *self.spec["metrics"].keys())
        return (self.spec["date"], self.spec["metric"], self.spec["value"], self.spec["unit"])


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def mapping_path(root: Path, profile: str, source: str) -> Path:
    if not re.fullmatch(PROFILE, profile or ""):
        raise UserError("invalid profile token")
    if not re.fullmatch(SLUG, source or ""):
        raise UserError("source name must be a lowercase slug (letters, digits, hyphens)")
    if source in RESERVED_SOURCES:
        raise UserError(f"{source!r} is the name of a built-in importer; pick another source name")
    return root / "mappings" / "sources" / profile / f"{source}.toml"


def _check_date_format(fmt: str) -> None:
    if not isinstance(fmt, str) or not fmt.strip():
        raise UserError("`date_format` is required")
    if "%y" in fmt:
        raise UserError("`date_format` must use a 4-digit year (%Y), never %y")


def _metric_spec(column, m) -> dict:
    """A wide table's column entry: `{metric, unit}`, or `{metric, unit, vendor = true}` for a vendor's score."""
    if not isinstance(column, str) or not column.strip():
        raise UserError("a metric column name must be a non-empty string")
    if not isinstance(m, dict) or not isinstance(m.get("metric"), str) or not isinstance(m.get("unit"), str):
        raise UserError(f"metric column {column!r} needs `metric` and `unit`, as {{ metric = \"weight\", unit = \"kg\" }}")
    extra = set(m) - {"metric", "unit", "vendor"}
    if extra:
        raise UserError(f"metric column {column!r} has unknown key(s): {', '.join(sorted(extra))}")
    vendor = m.get("vendor", False)
    if not isinstance(vendor, bool):
        raise UserError("`vendor` must be true or false")
    name, unit = m["metric"].strip(), m["unit"].strip()
    if vendor:
        if not re.fullmatch(biometrics.METRIC_NAME, name):
            raise UserError("a vendor score's `metric` must be lowercase letters, digits and underscores")
        biometrics.check_vendor_unit(unit)
        return {"metric": name, "unit": unit, "vendor": True}
    biometrics.check_metric(name, unit)
    return {"metric": name, "unit": unit}


def validate_table_spec(spec: dict) -> dict:
    """Validate one table mapping spec and return a normalized copy."""
    if not isinstance(spec, dict):
        raise UserError("table mapping must be a table/dict")
    layout = spec.get("layout")
    if layout not in LAYOUTS:
        raise UserError(f"`layout` must be one of {', '.join(LAYOUTS)}")
    out = dict(spec)
    delim = out.get("delimiter")
    if delim is not None and delim not in _DELIMITERS:
        raise UserError("`delimiter` must be ',', '\\t', ';', or '|'")
    dec = out.get("decimal", ".")
    if dec not in (".", ","):
        raise UserError("`decimal` must be '.' or ','")
    out["decimal"] = dec
    enc = out.get("encoding", "auto")
    if enc not in _ENCODINGS:
        raise UserError(f"`encoding` must be one of {', '.join(_ENCODINGS)}")
    out["encoding"] = enc
    footer = out.get("footer_lines", 0)
    if isinstance(footer, bool) or not isinstance(footer, int) or footer < 0:
        raise UserError("`footer_lines` must be a non-negative integer")
    out["footer_lines"] = footer
    _check_date_format(out.get("date_format", ""))
    if layout == "labs":
        for req in ("test", "value", "collected_at"):
            if not isinstance(out.get(req), str) or not out[req].strip():
                raise UserError(f"labs mapping requires `{req}` column name")
            out[req] = out[req].strip()
        for opt in ("unit", "range", "low", "high", "flag", "specimen", "loinc", "vendor"):
            if out.get(opt) is not None:
                if not isinstance(out[opt], str) or not out[opt].strip():
                    raise UserError(f"`{opt}` must be a non-empty string")
                out[opt] = out[opt].strip()
        if bool(out.get("low")) != bool(out.get("high")):
            raise UserError("`low` and `high` must be given together")
        if out.get("range") and out.get("low"):
            raise UserError("give either `range` or `low`/`high`, not both")
    elif layout == "wide":
        if not isinstance(out.get("date"), str) or not out["date"].strip():
            raise UserError("wide mapping requires `date` column")
        out["date"] = out["date"].strip()
        metrics = out.get("metrics")
        if not isinstance(metrics, dict) or not metrics:
            raise UserError("wide mapping requires `metrics` table")
        out["metrics"] = {col.strip(): _metric_spec(col, m) for col, m in metrics.items()}
        if out["date"] in out["metrics"]:
            raise UserError("the date column can't also be a metric column")
        if out.get("per_day") is not None and out["per_day"] not in PER_DAY:
            raise UserError(f"`per_day` must be one of {', '.join(PER_DAY)}")
    elif layout == "long":
        for req in ("date", "metric", "value", "unit"):
            if not isinstance(out.get(req), str) or not out[req].strip():
                raise UserError(f"long mapping requires `{req}` column")
            out[req] = out[req].strip()
        names = out.get("metric_names")
        if names is not None:
            if not isinstance(names, dict) or not names:
                raise UserError("`metric_names` must be a non-empty table of the file's names to metrics")
            for given, metric in names.items():
                if not isinstance(given, str) or not given.strip() or metric not in biometrics.METRICS:
                    raise UserError(f"`metric_names` maps {given!r} to an unknown metric; the known ones are {', '.join(sorted(biometrics.METRICS))}")
            out["metric_names"] = {k.strip(): v for k, v in names.items()}
        if out.get("per_day") is not None and out["per_day"] not in PER_DAY:
            raise UserError(f"`per_day` must be one of {', '.join(PER_DAY)}")
    return out


def _tables_from_data(profile: str, source: str, data: dict) -> list[SourceTable]:
    if "tables" in data:
        raw_tables = data["tables"]
        if not isinstance(raw_tables, dict) or not raw_tables:
            raise UserError(f"mapping {profile}/{source}: `tables` must be a non-empty table")
        items = list(raw_tables.items())
    elif "layout" in data:
        items = [(source, data)]
    else:
        raise UserError(f"mapping {profile}/{source}: expected `tables` or `layout`")
    out: list[SourceTable] = []
    for name, raw in items:
        spec = validate_table_spec(raw)
        canon = json.dumps({"source": source, "table": name, "spec": spec}, sort_keys=True, ensure_ascii=False)
        h = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:12]
        mid = f"{source}/{name}" if "tables" in data else source
        out.append(SourceTable(profile=profile, source=source, name=name, layout=spec["layout"], spec=spec, mapping_id=mid, mapping_hash=h))
    return out


def load_profile_tables(root: Path, profile: str, layout: str | None = None) -> list[SourceTable]:
    folder = root / "mappings" / "sources" / profile
    if not folder.is_dir():
        return []
    out: list[SourceTable] = []
    for path in sorted(folder.glob("*.toml")):
        source = path.stem
        if not re.fullmatch(SLUG, source):
            continue
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise UserError(f"mapping {profile}/{source}.toml can't be read") from exc
        for tbl in _tables_from_data(profile, source, data):
            if layout is None or tbl.layout == layout:
                out.append(tbl)
    return out


def load_all_tables(root: Path) -> list[SourceTable]:
    base = root / "mappings" / "sources"
    if not base.is_dir():
        return []
    out: list[SourceTable] = []
    for pdir in sorted(base.iterdir()):
        if pdir.is_dir() and re.fullmatch(PROFILE, pdir.name):
            out.extend(load_profile_tables(root, pdir.name))
    return out


def _decode_file(path: Path, encoding: str = "auto") -> tuple[str, str]:
    raw = path.read_bytes()
    if encoding == "auto":
        try:
            text, used = decode(raw)
        except UnicodeDecodeError:
            raise UserError("bytes don't decode as UTF-8, UTF-16 or Windows-1252") from None
    else:
        try:
            text, used = raw.decode(encoding), encoding
        except UnicodeDecodeError:
            raise UserError(f"bytes don't decode as {encoding}") from None
    return normalize(text), used


def _delimiter_for(spec: dict, suffix: str) -> str:
    if spec.get("delimiter"):
        return spec["delimiter"]
    return "\t" if suffix.lower() == ".tsv" else ","


def _split_lines(text: str) -> list[str]:
    if not text:
        return []
    return text[:-1].split("\n") if text.endswith("\n") else text.split("\n")


def _records(lines: list[str], delim: str, offset: int = 0) -> Iterator[tuple[int, int, list[str]]]:
    """`(first line, last line, raw cells)` of each CSV record, 1-based; a quoted cell may run over several lines."""
    reader = csv.reader((ln + "\n" for ln in lines), delimiter=delim)
    done, held = 0, None  # each record is held until the next is read, so the last can be checked before it is used
    try:
        for cells in reader:
            if held:
                yield held
            held = (offset + done + 1, offset + reader.line_num, cells)
            done = reader.line_num
    except csv.Error:
        raise UserError(f"line {offset + done + 1} has a quoted cell that can't be read") from None
    if held:
        first = held[0] - offset - 1
        if _open_at_end(lines[first:done], delim):
            # The lenient reader closes a quote still open at the end (or at the footer cut) and reads the row up to it
            raise UserError(f"line {held[0]} has a quoted cell that isn't closed before the end of the rows")
        yield held


def _open_at_end(lines: list[str], delim: str) -> bool:
    """Whether these lines end inside a quoted cell."""
    try:
        for _ in csv.reader((ln + "\n" for ln in lines), delimiter=delim, strict=True):
            pass
    except csv.Error as exc:
        return "unexpected end of data" in str(exc)
    return False


def _data_records(
    lines: list[str], delim: str, after: int, until: int
) -> Iterator[tuple[int, int, list[str]]]:
    """Non-blank stripped records of lines `after`+1 to `until`; the lines outside that span are never parsed."""
    for first, last, cells in _records(lines[after:until], delim, after):
        if first == last and all(not c.strip() for c in cells):
            continue
        yield first, last, [c.strip() for c in cells]


def _find_header(lines: list[str], delim: str, required: tuple[str, ...]) -> tuple[int, list[str]] | None:
    """1-based line number and stripped header cells for the first line in lines[:20] holding every required column."""
    want = set(required)
    for idx, line in enumerate(lines[:HEADER_SCAN_LINES], 1):
        if not line.strip():
            continue
        cells = [c.strip() for c in next(csv.reader([line], delimiter=delim))]
        if want.issubset(cells):
            return idx, cells
    return None


def matches_file(path: Path, table: SourceTable) -> bool:
    try:
        text, _ = _decode_file(path, table.spec["encoding"])
    except (OSError, UserError):
        return False
    delim = _delimiter_for(table.spec, path.suffix)
    try:
        return _find_header(_split_lines(text), delim, table.required_columns) is not None
    except UserError:
        return False


def _parse_number(raw: str, decimal: str) -> tuple[float | None, str | None, bool]:
    """Parse a number using `decimal` (allowing the other mark only as 3-digit grouping).

    Returns (value_num, comparator, bad_number). Non-digit strings return (None, None, False).
    """
    s = raw.strip()
    if not s:
        return None, None, False
    comp = None
    for prefix in ("<=", ">=", "≤", "≥", "<", ">"):
        if s.startswith(prefix):
            comp = {"≤": "<=", "≥": ">="}.get(prefix, prefix)
            s = s[len(prefix):].strip()
            break
    if not any(ch.isdigit() for ch in s):
        return None, comp, False
    group = "," if decimal == "." else "."
    pat = rf"[+-]?(?:\d{{1,3}}(?:{re.escape(group)}\d{{3}})+|\d+)(?:{re.escape(decimal)}\d+)?"
    if not re.fullmatch(pat, s):
        return None, comp, True
    normed = s.replace(group, "").replace(decimal, ".")
    try:
        val = float(normed)
    except ValueError:
        return None, comp, True
    if not math.isfinite(val):
        return None, comp, True
    return val, comp, False


def _parse_date(raw: str, fmt: str) -> str:
    s = raw.strip()
    if not s:
        raise UserError("blank collection date")
    try:
        return datetime.strptime(s, fmt).date().isoformat()
    except ValueError:
        raise UserError(f"unreadable date for format {fmt}") from None


def parse_labs_file(
    path: Path, table: SourceTable, *, birth_year: int | None = None, today: str | None = None
) -> tuple[list[dict], list[Check], str, int, str]:
    """Parse a raw CSV/TSV with a `labs` table. Returns (lab_results, checks, encoding, total_lines, latest_day)."""
    text, encoding = _decode_file(path, table.spec["encoding"])
    all_lines = _split_lines(text)
    delim = _delimiter_for(table.spec, path.suffix)
    found = _find_header(all_lines, delim, table.required_columns)
    if found is None:
        raise UserError("header columns not found in the first 20 lines")
    header_line, header = found
    col_idx = {name: i for i, name in enumerate(header)}
    footer = table.spec["footer_lines"]
    end_idx = len(all_lines) - footer if footer else len(all_lines)
    if end_idx <= header_line:
        raise UserError("no data rows after header")

    today = today or date.today().isoformat()
    spec = table.spec
    decimal = spec["decimal"]
    rows: list[dict] = []
    checks: list[Check] = []

    for line_no, line_last, cells in _data_records(all_lines, delim, header_line, end_idx):
        if len(cells) != len(header):
            raise UserError(f"line {line_no} has {len(cells)} cell(s), expected {len(header)}")

        def cell(key: str) -> str:
            col = spec.get(key)
            return cells[col_idx[col]] if col else ""  # noqa: B023 - called before the loop moves on

        test_name = cell("test")
        if not test_name:
            raise UserError(f"line {line_no} has no test name")
        collected = _parse_date(cell("collected_at"), spec["date_format"])
        val_raw = cell("value")
        val_num, comp, bad_num = _parse_number(val_raw, decimal)

        item: dict = {
            "line": line_no,
            **({"line_end": line_last} if line_last > line_no else {}),
            "analyte_raw": test_name,
            "value_raw": val_raw,
            "collected_at": collected,
        }
        if comp:
            item["comparator"] = comp
        if val_num is not None:
            item["value_num"] = val_num
        elif val_raw:
            item["value_text"] = val_raw

        if unit := cell("unit"):
            item["unit_raw"] = unit
        if flag := cell("flag"):
            item["flag"] = flag
        if specimen := cell("specimen"):
            item["specimen"] = specimen
        if loinc := cell("loinc"):
            item["loinc"] = loinc
        if spec.get("vendor"):
            item["vendor"] = spec["vendor"]

        if spec.get("low") and spec.get("high"):
            lo_raw, hi_raw = cell("low"), cell("high")
            lo_num, _, lo_bad = _parse_number(lo_raw, decimal) if lo_raw else (None, None, False)
            hi_num, _, hi_bad = _parse_number(hi_raw, decimal) if hi_raw else (None, None, False)
            if lo_bad or hi_bad:
                raise UserError(f"line {line_no} has an unreadable reference bound")
            if lo_num is not None:
                item["ref_low"] = lo_num
            if hi_num is not None:
                item["ref_high"] = hi_num
            if lo_raw and hi_raw:
                item["ref_text"] = f"{lo_raw}-{hi_raw}"
            elif hi_raw:
                item["ref_text"] = f"<{hi_raw}"
            elif lo_raw:
                item["ref_text"] = f">{lo_raw}"
        elif ref_text := cell("range"):
            item["ref_text"] = ref_text
            lo_num, hi_num = parse_range(ref_text)
            if lo_num is not None:
                item["ref_low"] = lo_num
            if hi_num is not None:
                item["ref_high"] = hi_num

        idx = len(rows)
        rows.append(item)
        if bad_num:
            checks.append(Check("lab_results", idx, 0, "value_not_a_number", line=line_no))
        yr = int(collected[:4])
        if collected > today or (birth_year is not None and yr < birth_year):
            checks.append(Check("lab_results", idx, 0, "bad_collection_date", line=line_no))

    if not rows:
        raise UserError("no data rows in table")

    checks.extend(
        Check(c.table, c.index, 0, c.kind, line=rows[c.index]["line"])
        for c in check_flags([
            {
                "analyte": r["analyte_raw"],
                "value": r["value_raw"],
                "ref_range": r.get("ref_text"),
                "ref_low": r.get("ref_low"),
                "ref_high": r.get("ref_high"),
                "flag": r.get("flag"),
                "page": 0,
            }
            for r in rows
        ])
    )
    latest_day = max(r["collected_at"] for r in rows)
    return rows, checks, encoding, len(all_lines), latest_day


def _is_header_candidate(cells: list[str], next_rows: list[list[str]], scrub: Scrubber) -> bool:
    if len(cells) < 3 or len(next_rows) < 2:
        return False
    letter_cells = 0
    for c in cells:
        s = c.strip()
        if len(s) > MAX_HEADER_CELL or s.isdigit():
            return False
        if any(ch.isalpha() for ch in s):
            letter_cells += 1
        elif any(ch.isalnum() for ch in s):
            return False
        if s and scrub.survivors(s):
            return False
    if letter_cells < 3:
        return False
    if scrub.survivors(" ".join(c.strip() for c in cells if c.strip())):
        return False
    for nr in next_rows[:2]:
        if len(nr) != len(cells) or not any(ch.isdigit() for cell in nr for ch in cell):
            return False
    return True


def header_for_file(path: Path, scrub: Scrubber) -> list[str] | None:
    """First line shaped like a header under PLAN §6.4's privacy heuristic, scrubbed; else None."""
    try:
        text, _ = _decode_file(path, "auto")
    except (OSError, UserError):
        return None
    lines = _split_lines(text)[:30]
    delims = ("\t", ",") if path.suffix.lower() == ".tsv" else (",", "\t")
    for delim in delims:
        parsed = [
            [c.strip() for c in next(csv.reader([ln], delimiter=delim))]
            for ln in lines if ln.strip()
        ]
        for i, cells in enumerate(parsed[:HEADER_SCAN_LINES]):
            if _is_header_candidate(cells, parsed[i + 1 : i + 3], scrub):
                return [scrub(c) for c in cells]
    return None


def _inbox_candidates(root: Path) -> list[Path]:
    inbox = root / "inbox"
    if not inbox.is_dir():
        return []
    out = []
    for p in sorted(inbox.iterdir()):
        if p.is_file() and p.suffix.lower() in (".csv", ".tsv"):
            out.append(p)
    return out


def unmatched_headers(cfg, scrub: Scrubber | None = None) -> dict:
    """Headers of unmatched CSV/TSV files in inbox/ and unmatched tabular docs in raw roots."""
    from diagnoser.extract import locate

    scrub = scrub or for_agents(cfg.data_root)
    tables = load_all_tables(cfg.data_root)
    by_profile: dict[str, list[SourceTable]] = {}
    for t in tables:
        by_profile.setdefault(t.profile, []).append(t)

    inbox_out = []
    for idx, path in enumerate(_inbox_candidates(cfg.data_root), 1):
        if any(matches_file(path, t) for t in tables):
            continue
        inbox_out.append({"label": f"inbox #{idx}", "headers": header_for_file(path, scrub)})

    inv = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
    owners = root_owners(cfg.data_root)
    raw_out = []
    for doc_id, entry in sorted(inv.entries.items()):
        prof = profile_of(entry, owners)
        if entry.kind != TABULAR or not prof:
            continue
        base = cfg.raw_roots.get(entry.root)
        path = locate(base, entry.path) if base else None
        if path is None:
            continue
        ptables = [t for t in by_profile.get(prof, []) if t.layout == "labs"]
        if sum(1 for t in ptables if matches_file(path, t)) == 1:
            continue
        raw_out.append({"doc_id": doc_id, "profile": prof, "headers": header_for_file(path, scrub)})

    return {"inbox": inbox_out, "tabular": raw_out}


def propose(root: Path, profile: str, source: str, spec: dict, machine: str, now: str | None = None) -> dict:
    """Append a proposed source mapping event after validating and scrubbing."""
    mapping_path(root, profile, source)
    if "tables" in spec:
        norm = {"tables": {k: validate_table_spec(v) for k, v in spec["tables"].items()}}
    else:
        norm = validate_table_spec(spec)
    scrub = Scrubber.from_identities(root / "private" / "identities.json")
    left = scrub.survivors(json.dumps(norm, ensure_ascii=False))
    if left:
        raise UserError(f"an identifier is in the mapping ({', '.join(left)})")
    ev = {
        "id": f"ev-{secrets.token_hex(8)}",
        "ts": now or _now(),
        "kind": PROPOSED_KIND,
        "source": source,
        "spec": norm,
    }
    append_event(root, profile, machine, ev)
    return ev


def pending_proposals(root: Path) -> list[dict]:
    """Latest unanswered proposal per (profile, source)."""
    proposed: dict[tuple[str, str], dict] = {}
    answered: set[tuple[str, str, str]] = set()
    for profile, ev in read_events(root, (PROPOSED_KIND, ANSWERED_KIND)):
        if ev.get("kind") == PROPOSED_KIND:
            src = ev.get("source")
            if isinstance(src, str) and isinstance(ev.get("spec"), dict):
                proposed[(profile, src)] = {"profile": profile, "source": src, "id": ev.get("id", ""), "ts": ev.get("ts", ""), "spec": ev["spec"]}
        elif ev.get("kind") == ANSWERED_KIND:
            src = ev.get("source")
            pid = ev.get("proposal_id", "")
            if isinstance(src, str):
                answered.add((profile, src, pid))
    return [
        p for key, p in sorted(proposed.items())
        if (key[0], key[1], p["id"]) not in answered
    ]


def _toml_val(v) -> str:
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k} = {_toml_val(x)}" for k, x in sorted(v.items())) + " }"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    return json.dumps(str(v), ensure_ascii=False)


def _dump_toml(source: str, spec: dict) -> str:
    lines = [f"source = {_toml_val(source)}", ""]
    tables = spec["tables"] if "tables" in spec else {source: spec}
    for name, tbl in tables.items():
        lines.append(f"[tables.{name}]")
        for k, v in sorted(tbl.items()):
            if k in ("metrics", "metric_names") and isinstance(v, dict):
                continue
            lines.append(f"{k} = {_toml_val(v)}")
        if isinstance(tbl.get("metrics"), dict):
            lines.append(f"[tables.{name}.metrics]")
            for mk, mv in sorted(tbl["metrics"].items()):
                lines.append(f"{json.dumps(mk, ensure_ascii=False)} = {_toml_val(mv)}")
        if isinstance(tbl.get("metric_names"), dict):
            lines.append(f"[tables.{name}.metric_names]")
            for mk, mv in sorted(tbl["metric_names"].items()):
                lines.append(f"{json.dumps(mk, ensure_ascii=False)} = {_toml_val(mv)}")
        lines.append("")
    return "\n".join(lines)


def confirm_proposal(root: Path, profile: str, source: str, action: str, machine: str, now: str | None = None) -> str:
    """Confirm (writes TOML) or reject a pending source mapping proposal."""
    if action not in ("confirm", "reject"):
        raise UserError("action must be confirm or reject")
    found = next((p for p in pending_proposals(root) if p["profile"] == profile and p["source"] == source), None)
    if found is None:
        raise UserError("that source mapping proposal is no longer waiting")
    if action == "confirm":
        path = mapping_path(root, profile, source)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, _dump_toml(source, found["spec"]))
    append_event(root, profile, machine, {
        "id": f"ev-{secrets.token_hex(8)}",
        "ts": now or _now(),
        "kind": ANSWERED_KIND,
        "source": source,
        "proposal_id": found["id"],
        "action": action,
    })
    return "confirmed" if action == "confirm" else "rejected"


def preview_proposal(cfg, profile: str, source: str, spec: dict, limit: int = 10) -> list[dict]:
    """First `limit` parsed rows of the first matching file in raw roots for previewing on the page."""
    from diagnoser.extract import locate

    tables = _tables_from_data(profile, source, spec)
    inv = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
    owners = root_owners(cfg.data_root)
    for tbl in tables:
        if tbl.layout != "labs":
            continue
        for _doc_id, entry in sorted(inv.entries.items()):
            if entry.kind != TABULAR or profile_of(entry, owners) != profile:
                continue
            base = cfg.raw_roots.get(entry.root)
            path = locate(base, entry.path) if base else None
            if path is not None and matches_file(path, tbl):
                try:
                    rows, _checks, _enc, _n, _day = parse_labs_file(path, tbl)
                    return rows[:limit]
                except UserError:
                    return []
    return []


def inbox_lab_tables(root: Path) -> list[dict]:
    """CSV/TSV files in inbox/ that look like lab tables (unmatched or matching a labs mapping)."""
    tables = [t for t in load_all_tables(root) if t.layout == "labs"]
    out = []
    for idx, p in enumerate(_inbox_candidates(root), 1):
        if any(matches_file(p, t) for t in tables):
            out.append({"label": f"inbox #{idx}", "note": "put it in a records folder"})
    return out
