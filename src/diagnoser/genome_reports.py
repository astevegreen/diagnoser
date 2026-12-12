"""Genome reports beyond PGx (PLAN §6 M2c): the Genome repo's other tabular reports, copied and listed as written.

The files and their columns are the ones docs/genome-formats.md documents from the Genome repo's tracked source:
`pharmcat_crosscheck.tsv`, the six `snp_indel_<bucket>.tsv`, `carrier_screening_plp_enriched.tsv`,
`targeted_markers.tsv` and `polygenic_risk_scores.tsv`. The structural-variant TSVs, whose columns aren't
documented, and the JSON files, which repeat the TSVs' rows, are left for later.

- `diagnoser import` (through `genome.run_import`) copies each profile's reports into
  `imports/<profile>/genome-reports/<yyyy-mm-dd>-<sha8>/`, one folder per version of the set, with the card's
  `import_order` counter. A report that doesn't match its documented columns isn't copied and is counted as
  skipped, as the card is; its previous copy, if any, is carried into the new folder, so a broken file never drops
  the rows of the last good one. A report that is no longer in the sample folder drops out of the next version.
- `rebuild` loads the newest folder per profile into one cache table per report kind, every value as the report
  prints it (stripped of surrounding spaces; empty is NULL). Nothing is reworded, ranked or interpreted.
  `genome_report_sets` records which version that is: the folder's date and hash, its `import_order`, and which
  reports it holds.
- The `/genome` page lists them (`page_model`), every column.
- **Agents see them** (the owner, 9 Dec 2026: genomic findings help consider or rule out explanations, and the
  reports don't identify anyone by themselves). `AGENT_COLUMNS` is what they read, a curated subset per table
  without the QC and reference columns. `query` reads every row (`query.READABLE`); the `context` bundle lists
  them under `genome_findings` (`findings`), at most `LISTED` rows per report and per variant bucket in file order,
  each with a `ref` that a differential can cite: `<table>/<line>`, or `genome_variants/<bucket>:<line>`, the line
  being the row's record number in its file. Text passes `agent_text`, the scrubber with one more step: a listed
  name part under four letters joined to other words by underscores would otherwise get past it (the scrubber
  leaves such a part alone, so a test name like "ANA_IFA" stays).

Output is counts only.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from diagnoser.errors import UserError
from diagnoser.inventory import sha256_file
from diagnoser.paths import atomic_write_bytes, atomic_write_text

FOLDER = "genome-reports"  # imports/<profile>/genome-reports/
ORDER = "import_order"
SKIP_FORMAT = "a Genome report doesn't match the documented format"
_IMPORT_DIR = re.compile(r"\d{4}-\d{2}-\d{2}-[0-9a-f]{8}")

CROSSCHECK_COLUMNS = (
    "gene", "card_diplotype", "card_phenotype", "pharmcat_diplotype", "pharmcat_phenotype", "pharmcat_activity_score",
    "pharmcat_missing_positions", "note", "status",
)
VARIANT_COLUMNS = (
    "chrom", "pos", "ref", "alt", "variant_id", "rsid", "gene", "all_genes", "acmg_sf", "acmg_sf_version", "moi",
    "gencc_diseases", "clinvar_id", "clinvar_category", "clnsig", "clnsigconf", "clnrevstat", "clinvar_stars", "genes",
    "gene_primary", "clndn", "mc", "rsid_clinvar", "gt", "zygosity", "filter", "qual", "dp", "gq", "ad_ref", "ad_alt",
    "ab", "mq", "qc_tier", "qc_notes",
)
ENRICHED_COLUMNS = (
    *VARIANT_COLUMNS, "primary_bucket",
    "gnomad_af", "gnomad_popmax_af", "gnomad_popmax_pop", "gnomad_hom", "gnomad_source", "gnomad_status",
    "gene_name", "ensembl_id", "pLI", "LOEUF", "artifact_flag", "artifact_reason",
)
MARKER_COLUMNS = ("category", "gene", "rsid", "locus", "status", "gt", "dp", "gq", "ab", "filter", "description")
PRS_COLUMNS = (
    "pgs_id", "trait", "category", "sex_scope", "n_total_pgs", "n_matched_1000g", "match_pct", "personal_nonref_snps",
    "raw_score", "ref_superpop", "z_score", "percentile", "risk_tier", "note",
)
PRS_PCT = re.compile(r"pct_[A-Za-z0-9_]+")  # the `pct_<superpop>…` run, one column per reference superpopulation
BUCKETS = ("incidental_ad_acmg", "hom_hemi_comphet", "carrier_ar_xl", "plp_unknown_moi", "conflicting_plp", "risk_or_drug")


@dataclass(frozen=True)
class Report:
    file: str
    table: str
    columns: tuple[str, ...]
    bucket: str | None = None  # the snp_indel files share one table, told apart by their bucket
    extra: re.Pattern | None = None  # a variable run of columns, kept together as a JSON object in `pct`


REPORTS = (
    Report("pharmcat_crosscheck.tsv", "genome_pharmcat_crosscheck", CROSSCHECK_COLUMNS),
    *(Report(f"snp_indel_{b}.tsv", "genome_variants", VARIANT_COLUMNS, bucket=b) for b in BUCKETS),
    Report("carrier_screening_plp_enriched.tsv", "genome_carrier_enriched", ENRICHED_COLUMNS),
    Report("targeted_markers.tsv", "genome_targeted_markers", MARKER_COLUMNS),
    Report("polygenic_risk_scores.tsv", "genome_polygenic_scores", PRS_COLUMNS, extra=PRS_PCT),
)
TABLES = tuple(dict.fromkeys(r.table for r in REPORTS))
_BY_FILE = {r.file: r for r in REPORTS}
SETS = "genome_report_sets"  # one row per profile: the version of the set that `rebuild` loaded

# What agents read of each table, besides `profile_id`, `line` and the variants' `bucket`: the findings, without the
# coordinates, read depths, quality scores, reference IDs or the PRS's per-superpopulation run.
AGENT_COLUMNS: dict[str, tuple[str, ...]] = {
    "genome_pharmcat_crosscheck": (
        "gene", "card_diplotype", "card_phenotype", "pharmcat_diplotype", "pharmcat_phenotype", "pharmcat_activity_score", "status", "note",
    ),
    "genome_variants": (
        "gene", "variant_id", "rsid", "zygosity", "gt", "moi", "acmg_sf", "clinvar_category", "clnsig", "clinvar_stars", "clndn",
        "gencc_diseases", "mc", "qc_tier",
    ),
    "genome_carrier_enriched": (
        "primary_bucket", "gene", "variant_id", "gnomad_af", "gnomad_popmax_af", "gnomad_hom", "pLI", "LOEUF", "artifact_flag", "artifact_reason",
    ),
    "genome_targeted_markers": ("category", "gene", "rsid", "status", "gt", "description"),
    "genome_polygenic_scores": (
        "pgs_id", "trait", "category", "sex_scope", "match_pct", "ref_superpop", "z_score", "percentile", "risk_tier", "note",
    ),
}
# The bundle's key for each table.
BUNDLE_KEYS = {
    "genome_pharmcat_crosscheck": "pharmcat_crosscheck", "genome_variants": "variants", "genome_carrier_enriched": "carrier_enriched",
    "genome_targeted_markers": "targeted_markers", "genome_polygenic_scores": "polygenic_scores",
}
# Rows the bundle lists per report, and per variant bucket, in file order: a technical bound on its size (the
# risk-or-drug and conflicting buckets can run to hundreds of rows). `left_out` counts the rest; `query` reads them all.
LISTED = 50


def _q(name: str) -> str:
    return '"' + name + '"'


def _table_columns(table: str) -> list[str]:
    r = next(r for r in REPORTS if r.table == table)
    return [*(["bucket"] if r.bucket else []), "line", *r.columns, *(["pct"] if r.extra else [])]


SCHEMA = "".join(
    f"CREATE TABLE {t} (\n    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),\n"
    + ",\n".join(f"    {_q(c)} {'INTEGER NOT NULL' if c == 'line' else 'TEXT'}" for c in _table_columns(t))
    + "\n);\n"
    for t in TABLES
) + f"""CREATE TABLE {SETS} (
    profile_id INTEGER PRIMARY KEY REFERENCES profiles(profile_id),
    imported_on TEXT NOT NULL,
    report_set TEXT NOT NULL,
    import_order INTEGER NOT NULL,
    reports TEXT NOT NULL
);
"""


def report_key(report: Report) -> str:
    """How `genome_report_sets.reports` names a report: a variant file by its bucket, the others by table."""
    return f"genome_variants/{report.bucket}" if report.bucket else report.table


def read_report(report: Report, text: str) -> list[dict]:
    """The report's rows by column name, refusing a file whose header isn't the documented one.

    The columns may come in any order, since the enriched file's added columns aren't pinned to one; every
    documented column must be there, once, and nothing else (but for the PRS file's `pct_<superpop>` run).
    Each row carries its record number as `line`, and the `pct_` columns as `pct`, a dict in header order.
    """
    text = text.lstrip("﻿")
    reader = csv.reader(io.StringIO(text), delimiter="\t")
    header = [h.strip() for h in next(reader, [])]
    extra = [h for h in header if report.extra is not None and report.extra.fullmatch(h)]
    fixed = [h for h in header if h not in extra]
    if len(set(header)) != len(header) or sorted(fixed) != sorted(report.columns):
        raise UserError(f"{report.file} has columns other than the documented ones; check docs/genome-formats.md")
    rows = []
    for n, cells in enumerate(reader, 2):
        if not any(c.strip() for c in cells):
            continue
        if len(cells) != len(header):
            raise UserError(f"{report.file} line {n} has the wrong number of fields")
        values = dict(zip(header, (c.strip() for c in cells)))
        row: dict = {"line": n, **{c: values[c] or None for c in report.columns}}
        if report.extra is not None:
            row["pct"] = {c: values[c] or None for c in extra}
        rows.append(row)
    return rows


def _order(folder: Path) -> int:
    try:
        return int((folder / ORDER).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def import_dirs(base: Path) -> list[Path]:
    """A profile's report folders, oldest first (by `import_order`, then name)."""
    if not base.is_dir():
        return []
    dirs = [d for d in base.iterdir() if d.is_dir() and _IMPORT_DIR.fullmatch(d.name) and (d / ORDER).is_file()]
    return sorted(dirs, key=lambda d: (_order(d), d.name))


def _manifest(files: dict[str, Path]) -> str:
    return "".join(f"{sha256_file(p)}  {name}\n" for name, p in sorted(files.items()))


def _held(folder: Path) -> dict[str, Path]:
    return {r.file: folder / r.file for r in REPORTS if (folder / r.file).is_file()}


def import_sample(root: Path, profile: str, sample_dir: Path, today: str, rep) -> None:
    """Copy one profile's reports into a new import folder when the set differs from the newest one."""
    base = root / "imports" / profile / FOLDER
    done = import_dirs(base)
    newest = _held(done[-1]) if done else {}
    chosen: dict[str, Path] = {}
    for report in REPORTS:
        src = sample_dir / report.file
        if not src.is_file():
            continue
        try:
            read_report(report, src.read_text(encoding="utf-8"))
        except (UserError, UnicodeDecodeError):
            rep.skip(SKIP_FORMAT)
            if report.file in newest:
                chosen[report.file] = newest[report.file]
            continue
        chosen[report.file] = src
    if not chosen:
        return
    manifest = _manifest(chosen)
    if newest and _manifest(newest) == manifest:
        rep.reports_unchanged += 1
        return
    dest = base / f"{today}-{hashlib.sha256(manifest.encode('utf-8')).hexdigest()[:8]}"
    dest.mkdir(parents=True, exist_ok=True)  # the same set imported twice in a day reuses its folder
    for name, src in chosen.items():
        if src.parent != dest and not ((dest / name).is_file() and sha256_file(dest / name) == sha256_file(src)):
            atomic_write_bytes(dest / name, src.read_bytes())  # flushed before it lands, as backups expect
    atomic_write_text(dest / ORDER, f"{max((_order(d) for d in done), default=0) + 1}\n")
    rep.reports_imported += 1


def latest(root: Path) -> dict[str, Path]:
    """profile token -> its newest report folder."""
    out: dict[str, Path] = {}
    imports = root / "imports"
    if not imports.is_dir():
        return out
    for profile_dir in sorted(p for p in imports.iterdir() if p.is_dir() and p.name != "phone"):
        dirs = import_dirs(profile_dir / FOLDER)
        if dirs:
            out[profile_dir.name] = dirs[-1]
    return out


def load(conn: sqlite3.Connection, root: Path, ids: dict[str, int]) -> dict[str, int]:
    """Load the newest report folder per profile into the cache; returns row counts per table."""
    n = dict.fromkeys(TABLES, 0)
    for profile, folder in latest(root).items():
        if profile not in ids:
            raise UserError(f"imports/ holds Genome reports for profile {profile}, which profiles.toml doesn't list")
        held = [report_key(r) for r in REPORTS if (folder / r.file).is_file()]
        conn.execute(f"INSERT INTO {SETS} VALUES (?, ?, ?, ?, ?)",
                     (ids[profile], folder.name[:10], folder.name[11:], _order(folder), json.dumps(held)))
        for report in REPORTS:
            path = folder / report.file
            if not path.is_file():
                continue
            cols = _table_columns(report.table)
            sql = f"INSERT INTO {report.table} (profile_id, {', '.join(map(_q, cols))}) VALUES ({', '.join('?' * (len(cols) + 1))})"
            for row in read_report(report, path.read_text(encoding="utf-8")):
                values = row | {"bucket": report.bucket} | ({"pct": json.dumps(row["pct"], ensure_ascii=False)} if report.extra else {})
                conn.execute(sql, (ids[profile], *(values[c] for c in cols)))
                n[report.table] += 1
    return n


# ---- what agents read ------------------------------------------------------------------------------


def agent_text(scrub, v):
    """`v` through the scrubber, with its underscores read as spaces when a short listed name hides behind them ("x_Ana_y");
    a longer one, or a whole name, the scrubber masks itself (`scrub.edges`)."""
    if not isinstance(v, str):
        return v
    out = scrub(v)
    if "_" in out and scrub.survivors(out.replace("_", " ")):
        out = scrub(out.replace("_", " "))
    return out


def _listing(conn: sqlite3.Connection, table: str, where: str, args: tuple, ref, scrub) -> dict:
    cols = AGENT_COLUMNS[table]
    rows = conn.execute(f"SELECT line, {', '.join(map(_q, cols))} FROM {table} WHERE {where} ORDER BY line", args).fetchall()
    listed = [{"ref": ref(r[0])} | {c: agent_text(scrub, v) for c, v in zip(cols, tuple(r)[1:]) if v is not None} for r in rows[:LISTED]]
    return {"rows": len(rows), "listed": listed, "left_out": max(0, len(rows) - LISTED)}


def findings(conn: sqlite3.Connection, profile_id: int, scrub) -> dict:
    """The profile's Genome reports for the `context` bundle: `AGENT_COLUMNS`, values as written, `LISTED` rows a report.

    A report the imported set doesn't hold says `not_in_set`; one it holds without rows (an empty bucket) lists none."""
    if not all(_has(conn, t) for t in (*TABLES, SETS)):
        return {"status": "cache_out_of_date", "note": "The cache predates the Genome reports' tables: run `uv run diagnoser rebuild`."}
    got = conn.execute(f"SELECT imported_on, report_set, import_order, reports FROM {SETS} WHERE profile_id = ?", (profile_id,)).fetchone()
    if got is None:
        return {"status": "not_imported", "note": "No Genome reports are imported for this profile."}
    imported_on, report_set, order, reports = tuple(got)
    held = set(json.loads(reports))
    out: dict = {
        "status": "imported", "imported_on": imported_on, "report_set": report_set, "import_order": order, "listed_per_report": LISTED,
        "note": (f"Values as the Genome reports print them. Each report, and each variant bucket, lists at most {LISTED} rows in file "
                 "order; `left_out` counts the rest, and `uv run diagnoser query` reads every row of these tables (a ref's last part "
                 "is the row's `line`). `not_in_set`: the imported set has no such report."),
    }
    for report in REPORTS:
        key, b = BUNDLE_KEYS[report.table], report.bucket
        if report_key(report) not in held:
            section: dict = {"status": "not_in_set"}
        elif b:
            section = _listing(conn, report.table, "profile_id = ? AND bucket = ?", (profile_id, b), lambda n, b=b: f"genome_variants/{b}:{n}", scrub)
        else:
            section = _listing(conn, report.table, "profile_id = ?", (profile_id,), lambda n, t=report.table: f"{t}/{n}", scrub)
        if b:
            out.setdefault(key, {})[b] = section
        else:
            out[key] = section
    return out


# ---- the page ---------------------------------------------------------------------------------------


def _has(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone() is not None


def _section(file: str, columns: list[str], rows: list[list]) -> dict:
    return {"file": file, "columns": columns, "rows": rows}


def page_model(conn: sqlite3.Connection | None, profile: str) -> dict:
    """The profile's card and reports as listings: each file's own column names, its rows in file order."""
    if conn is None:
        return {"cache": False}
    sections: list[dict] = []
    if _has(conn, "pgx_phenotypes"):
        card = conn.execute(
            "SELECT g.gene, g.diplotype, g.phenotype, g.tier, g.caller FROM pgx_phenotypes g JOIN profiles p USING (profile_id) "
            "WHERE p.token = ? ORDER BY g.rowid", (profile,)).fetchall()
        if card:
            sections.append(_section("pgx_medication_card.tsv", ["gene", "diplotype", "phenotype", "tier", "source"], [list(r) for r in card]))
        links = conn.execute(
            "SELECT l.gene, l.drug_raw, l.recommendation FROM pgx_drug_links l JOIN profiles p USING (profile_id) "
            "WHERE p.token = ? ORDER BY l.rowid", (profile,)).fetchall()
        if links:
            sections.append(_section("pgx_medication_card.tsv: drugs, one per row", ["gene", "drug", "guidance"], [list(r) for r in links]))
    for report in REPORTS:
        if not _has(conn, report.table):
            continue
        where = "p.token = ?" + (" AND t.bucket = ?" if report.bucket else "")
        args = (profile, report.bucket) if report.bucket else (profile,)
        cols = [*report.columns, *(["pct"] if report.extra else [])]
        got = conn.execute(
            f"SELECT {', '.join('t.' + _q(c) for c in cols)} FROM {report.table} t JOIN profiles p USING (profile_id) "
            f"WHERE {where} ORDER BY t.line", args).fetchall()
        if not got:
            continue
        got = [tuple(r) for r in got]
        if report.extra is None:
            sections.append(_section(report.file, list(report.columns), [list(r) for r in got]))
            continue
        pcts = [json.loads(r[-1] or "{}") for r in got]
        runs = list(dict.fromkeys(k for p in pcts for k in p))
        at = report.columns.index("risk_tier") + 1  # where the report prints the run (docs/genome-formats.md)
        shown = [*report.columns[:at], *runs, *report.columns[at:]]
        rows = [[*r[:at], *(p.get(k) for k in runs), *r[at:-1]] for r, p in zip(got, pcts)]
        sections.append(_section(report.file, shown, rows))
    return {"cache": True, "sections": sections}
