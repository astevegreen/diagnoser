"""Genome PGx import: the medication card into `pgx_phenotypes` and `pgx_drug_links` (PLAN §5.1, §6 M2a).

The file is the Genome repo's `pgx_medication_card.tsv`, one row per gene
(docs/genome-formats.md). Each profile names its sample folder in
`private/profiles.toml` (`genome_sample = "<folder>"`); the folder names are
first names, so they live only there.

- `diagnoser import` copies the card from the Genome reports folder into
  `imports/<profile>/genome/<yyyy-mm-dd>-<sha8>/` when it differs from the
  newest import. Each import folder holds an `import_order` file, a counter, so
  the order of imports never depends on dates or hashes: a card that goes back
  to an earlier version (the Genome repo's steps 07 and 10 both write it) is
  imported again and becomes the newest.
- `rebuild` loads the newest import per profile: one `pgx_phenotypes` row per gene,
  and one `pgx_drug_links` row per drug named in `drugs`, split on commas and
  semicolons. `rxcui` is filled from `refcache/rxnav/` (`rxnorm.apply`) when the
  drug resolves to exactly one ingredient, and stays empty otherwise; the
  Genome repo's guidance is stored as written, never reworded.

The other tabular reports are imported in the same pass, by `genome_reports.import_sample`.

Output is counts only.
"""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import sqlite3
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from diagnoser import genome_reports
from diagnoser.errors import UserError
from diagnoser.inventory import sha256_file
from diagnoser.paths import atomic_write_text

CARD = "pgx_medication_card.tsv"
CARD_COLUMNS = ["gene", "diplotype", "phenotype", "tier", "drugs", "guidance", "source"]
TIERS = ("ACTIONABLE", "MODERATE", "NORMAL", "INCOMPLETE")
SOURCE = "genome_card"
ORDER = "import_order"
_IMPORT_DIR = re.compile(r"\d{4}-\d{2}-\d{2}-[0-9a-f]{8}")
_PLAIN = re.compile(r'[^\\/:*?"<>|]+')  # one folder name, no separators

SCHEMA = """
CREATE TABLE pgx_phenotypes (
    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),
    gene TEXT NOT NULL,
    diplotype TEXT,
    phenotype TEXT,
    tier TEXT CHECK (tier IN ('ACTIONABLE','MODERATE','NORMAL','INCOMPLETE')),
    source TEXT NOT NULL CHECK (source IN ('genome_card','pharmcat')),
    caller TEXT,
    PRIMARY KEY (profile_id, gene, source)
);
CREATE TABLE pgx_drug_links (
    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),
    gene TEXT NOT NULL,
    drug_raw TEXT NOT NULL,
    rxcui TEXT,
    recommendation TEXT,
    source TEXT NOT NULL CHECK (source IN ('genome_card','pharmcat','cpic_table'))
);
"""


@dataclass
class GenomeReport:
    imported: int = 0
    unchanged: int = 0
    reports_imported: int = 0  # versions of the other reports (genome_reports)
    reports_unchanged: int = 0
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1


def read_card(text: str) -> list[dict[str, str]]:
    """The card's rows, refusing a file whose header or tiers aren't the documented ones."""
    rows = list(csv.DictReader(io.StringIO(text.lstrip("﻿")), delimiter="\t"))
    header = next(csv.reader(io.StringIO(text.lstrip("﻿")), delimiter="\t"), [])
    if [h.strip() for h in header] != CARD_COLUMNS:
        raise UserError(f"{CARD} has columns other than the documented {len(CARD_COLUMNS)}; check docs/genome-formats.md")
    for n, row in enumerate(rows, 2):
        if None in row or any(v is None for v in row.values()):
            raise UserError(f"{CARD} line {n} has the wrong number of fields")
        if not row["gene"].strip():
            raise UserError(f"{CARD} line {n} has no gene")
        if row["gene"].strip() in (r["gene"].strip() for r in rows[: n - 2]):
            raise UserError(f"{CARD} line {n} repeats a gene; the card has one row per gene")
        if row["tier"].strip() and row["tier"].strip() not in TIERS:
            raise UserError(f"{CARD} line {n} has a tier outside {', '.join(TIERS)}")
    return [{k: v.strip() for k, v in row.items()} for row in rows]


def split_drugs(text: str) -> list[str]:
    """`codeine, tramadol` -> [codeine, tramadol]; duplicates dropped, order kept."""
    out: list[str] = []
    for part in re.split(r"[,;]", text or ""):
        name = part.strip()
        if name and name.casefold() not in (o.casefold() for o in out):
            out.append(name)
    return out


def samples(root: Path) -> dict[str, str]:
    """profile token -> its Genome sample folder, from private/profiles.toml."""
    path = root / "private" / "profiles.toml"
    profiles = tomllib.loads(path.read_text(encoding="utf-8")).get("profiles", {}) if path.exists() else {}
    return {tok: p["genome_sample"] for tok, p in sorted(profiles.items()) if isinstance(p.get("genome_sample"), str) and p["genome_sample"]}


def set_sample(root: Path, profile: str, sample: str) -> None:
    """Set or clear `genome_sample` for `profile` in private/profiles.toml."""
    from diagnoser.layout import PROFILE
    from diagnoser.paths import atomic_write_text

    if not re.fullmatch(PROFILE, profile or ""):
        raise UserError("invalid profile token")
    sample = sample.strip()
    if sample and (not _PLAIN.fullmatch(sample) or sample in (".", "..")):
        raise UserError("genome_sample must be a plain folder name")
    path = root / "private" / "profiles.toml"
    try:
        text = path.read_text(encoding="utf-8")
        data = tomllib.loads(text)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise UserError("private/profiles.toml can't be read") from None
    if profile not in (data.get("profiles") or {}):
        raise UserError(f"profile {profile} isn't in private/profiles.toml")

    lines = text.splitlines(keepends=True)
    header = f"[profiles.{profile}]"
    start = next((i for i, ln in enumerate(lines) if ln.strip() == header), None)
    if start is None:
        raise UserError(f"section {header} isn't in private/profiles.toml")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    body = [ln for ln in lines[start + 1 : end] if not re.match(r"^\s*genome_sample\s*=", ln)]
    if sample:
        eol = "\r\n" if lines[start].endswith("\r\n") else "\n"
        insert = f"genome_sample = {json.dumps(sample, ensure_ascii=False)}{eol}"
        at = len(body)
        while at > 0 and not body[at - 1].strip():
            at -= 1
        body.insert(at, insert)
    new_text = "".join([*lines[: start + 1], *body, *lines[end:]])
    atomic_write_text(path, new_text)


def run_import(root: Path, reports: Path | None, today: str | None = None) -> GenomeReport:
    """Copy each profile's card into imports/, once per version of the file."""
    rep = GenomeReport()
    linked = samples(root)
    if not linked:
        return rep
    if reports is None or not reports.is_dir():
        for _ in linked:
            rep.skip("the Genome reports folder isn't set or reachable")
        return rep
    today = today or date.today().isoformat()
    for profile, sample in linked.items():
        if not _PLAIN.fullmatch(sample) or sample in (".", ".."):
            rep.skip("genome_sample isn't a plain folder name")
            continue
        _import_card(root, profile, reports / sample / CARD, today, rep)
        if (reports / sample).is_dir():
            genome_reports.import_sample(root, profile, reports / sample, today, rep)
    return rep


def _import_card(root: Path, profile: str, src: Path, today: str, rep: GenomeReport) -> None:
    if not src.is_file():
        rep.skip("no medication card in the sample folder")
        return
    try:
        read_card(src.read_text(encoding="utf-8"))
    except (UserError, UnicodeDecodeError):
        rep.skip("the medication card doesn't match the documented format")
        return
    sha = sha256_file(src)
    base = root / "imports" / profile / "genome"
    done = import_dirs(base)
    if done and sha256_file(done[-1] / CARD) == sha:
        rep.unchanged += 1
        return
    dest = base / f"{today}-{sha[:8]}"  # the same version imported twice in a day reuses its folder
    dest.mkdir(parents=True, exist_ok=True)
    if not (dest / CARD).is_file():
        tmp = dest / f"{CARD}.partial"
        shutil.copyfile(src, tmp)
        tmp.replace(dest / CARD)
    atomic_write_text(dest / ORDER, f"{max((_order(d) for d in done), default=0) + 1}\n")
    rep.imported += 1


def _order(folder: Path) -> int:
    try:
        return int((folder / ORDER).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def import_dirs(base: Path) -> list[Path]:
    """A profile's Genome import folders holding a card, oldest first (by `import_order`, then name)."""
    if not base.is_dir():
        return []
    dirs = [d for d in base.iterdir() if d.is_dir() and _IMPORT_DIR.fullmatch(d.name) and (d / CARD).is_file()]
    return sorted(dirs, key=lambda d: (_order(d), d.name))


def latest_cards(root: Path) -> dict[str, Path]:
    """profile token -> its newest imported card."""
    out: dict[str, Path] = {}
    imports = root / "imports"
    if not imports.is_dir():
        return out
    for profile_dir in sorted(p for p in imports.iterdir() if p.is_dir() and p.name != "phone"):
        dirs = import_dirs(profile_dir / "genome")
        if dirs:
            out[profile_dir.name] = dirs[-1] / CARD
    return out


def load(conn: sqlite3.Connection, root: Path, ids: dict[str, int]) -> dict[str, int]:
    """Load the newest card per profile into the cache; returns row counts."""
    n = {"pgx_phenotypes": 0, "pgx_drug_links": 0}
    for profile, card in latest_cards(root).items():
        if profile not in ids:
            raise UserError(f"imports/ holds a Genome card for profile {profile}, which profiles.toml doesn't list")
        for row in read_card(card.read_text(encoding="utf-8")):
            conn.execute(
                "INSERT INTO pgx_phenotypes (profile_id, gene, diplotype, phenotype, tier, source, caller) VALUES (?,?,?,?,?,?,?)",
                (ids[profile], row["gene"], row["diplotype"] or None, row["phenotype"] or None, row["tier"] or None, SOURCE, row["source"] or None),
            )
            n["pgx_phenotypes"] += 1
            for drug in split_drugs(row["drugs"]):
                conn.execute(
                    "INSERT INTO pgx_drug_links (profile_id, gene, drug_raw, rxcui, recommendation, source) VALUES (?,?,?,?,?,?)",
                    (ids[profile], row["gene"], drug, None, row["guidance"] or None, SOURCE),
                )
                n["pgx_drug_links"] += 1
    return n


def summary(rep: GenomeReport) -> str:
    line = f"Genome: {rep.imported} medication card(s) imported, {rep.unchanged} unchanged."
    if rep.reports_imported or rep.reports_unchanged:
        line += f" Other reports: {rep.reports_imported} version(s) imported, {rep.reports_unchanged} unchanged."
    if rep.skipped:
        line += " Skipped: " + ", ".join(f"{n} ({k})" for k, n in sorted(rep.skipped.items())) + "."
    return line
