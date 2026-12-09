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
- The `/genome` page lists them (`page_model`). The tables are not in `query.READABLE` and not in the `context`
  bundle: what agents see of the genome is the owner's decision.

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
)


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
