"""Genome reports beyond PGx (PLAN §6 M2c): the other tabular reports, imported, cached and listed as written."""

import json
import sqlite3

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import genome, genome_reports, query
from diagnoser.errors import UserError
from diagnoser.fixtures import (
    GENOME_CROSSCHECK_COLUMNS,
    GENOME_ENRICHED_COLUMNS,
    GENOME_MARKER_COLUMNS,
    GENOME_PRS_COLUMNS,
    GENOME_VARIANT_COLUMNS,
    SPOUSE_FIRST,
)
from diagnoser.rebuild import build, run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, ServeState

PORT = 8773
ORIGIN = f"http://127.0.0.1:{PORT}"
FILES = ["carrier_screening_plp_enriched.tsv", "pharmcat_crosscheck.tsv", "polygenic_risk_scores.tsv", "snp_indel_risk_or_drug.tsv", "targeted_markers.tsv"]


def _sample(fx):
    return fx.cfg.genome_reports / SPOUSE_FIRST


def _import(fx, today="2026-11-30"):
    return genome.run_import(fx.data_root, fx.cfg.genome_reports, today=today)


def _folders(fx):
    return genome_reports.import_dirs(fx.data_root / "imports" / "pb" / genome_reports.FOLDER)


def _cache(fx):
    conn = sqlite3.connect(":memory:")
    return conn, build(conn, fx.data_root)


def _edit(fx, name, old, new):
    path = _sample(fx) / name
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def test_the_fixture_columns_are_the_documented_ones():
    by_file = {r.file: r for r in genome_reports.REPORTS}
    assert list(by_file["pharmcat_crosscheck.tsv"].columns) == GENOME_CROSSCHECK_COLUMNS
    assert list(by_file["snp_indel_risk_or_drug.tsv"].columns) == GENOME_VARIANT_COLUMNS
    assert list(by_file["carrier_screening_plp_enriched.tsv"].columns) == GENOME_ENRICHED_COLUMNS
    assert list(by_file["targeted_markers.tsv"].columns) == GENOME_MARKER_COLUMNS
    assert list(by_file["polygenic_risk_scores.tsv"].columns) == [c for c in GENOME_PRS_COLUMNS if not c.startswith("pct_")]
    assert {r.file for r in genome_reports.REPORTS if r.bucket} == {f"snp_indel_{b}.tsv" for b in genome_reports.BUCKETS}


def test_import_copies_the_reports_once_per_version(fx):
    rep = _import(fx)
    assert (rep.reports_imported, rep.reports_unchanged, rep.skipped) == (1, 0, {})
    (folder,) = _folders(fx)
    assert sorted(p.name for p in folder.iterdir() if p.name != "import_order") == FILES
    for name in FILES:
        assert (folder / name).read_bytes() == (_sample(fx) / name).read_bytes()

    rep = _import(fx, "2026-12-01")
    assert (rep.reports_imported, rep.reports_unchanged) == (0, 1)
    assert "Other reports: 0 version(s) imported, 1 unchanged." in genome.summary(rep)

    _edit(fx, "targeted_markers.tsv", "rs0000002", "rs0000003")
    assert _import(fx, "2026-12-02").reports_imported == 1
    assert len(_folders(fx)) == 2 and _folders(fx)[-1].name.startswith("2026-12-02-")


def test_reports_import_without_a_medication_card(fx):
    (_sample(fx) / "pgx_medication_card.tsv").unlink()
    rep = _import(fx)
    assert (rep.imported, rep.reports_imported) == (0, 1)
    assert rep.skipped == {"no medication card in the sample folder": 1}


def test_rebuild_loads_the_newest_reports_as_written(fx):
    _import(fx)
    _edit(fx, "pharmcat_crosscheck.tsv", "MATCH", "MISMATCH")
    _import(fx, "2026-12-02")
    conn, counts = _cache(fx)
    assert {t: counts[t] for t in genome_reports.TABLES} == {
        "genome_pharmcat_crosscheck": 1, "genome_variants": 1, "genome_carrier_enriched": 1,
        "genome_targeted_markers": 1, "genome_polygenic_scores": 1,
    }
    assert conn.execute("SELECT gene, card_diplotype, pharmcat_phenotype, pharmcat_activity_score, status FROM genome_pharmcat_crosscheck").fetchall() == [
        ("CYP2C19", "*1/*2", "Intermediate Metabolizer", None, "MISMATCH")]
    assert conn.execute('SELECT bucket, line, rsid, "filter", genes, clndn FROM genome_variants').fetchall() == [
        ("risk_or_drug", 2, "rs0000001", "PASS", "['CYP2C19']", "Clopidogrel_response")]
    assert conn.execute("SELECT primary_bucket, gnomad_af, pLI, LOEUF FROM genome_carrier_enriched").fetchall() == [("risk_or_drug", "0.012", "0.0", "1.4")]
    assert conn.execute("SELECT category, locus, description FROM genome_targeted_markers").fetchall() == [("pgx", "chr10:9001", "Invented marker")]
    pgs_id, risk_tier, pct, note = conn.execute("SELECT pgs_id, risk_tier, pct, note FROM genome_polygenic_scores").fetchone()
    assert (pgs_id, risk_tier, note) == ("PGS000000", "average", None)
    assert list(json.loads(pct).items()) == [("pct_EUR", "60"), ("pct_AFR", "64")]
    (folder,) = _folders(fx)[-1:]
    on, report_set, order, held = conn.execute("SELECT imported_on, report_set, import_order, reports FROM genome_report_sets").fetchone()
    assert (on, report_set, order) == ("2026-12-02", folder.name[11:], 2)
    assert sorted(json.loads(held)) == sorted(["genome_pharmcat_crosscheck", "genome_variants/risk_or_drug", "genome_carrier_enriched",
                                               "genome_targeted_markers", "genome_polygenic_scores"])


def test_rebuild_is_deterministic_with_reports(fx):
    _import(fx)
    a, _ = _cache(fx)
    b, _ = _cache(fx)
    assert list(a.iterdump()) == list(b.iterdump())


def test_the_columns_may_come_in_another_order(fx):
    report = next(r for r in genome_reports.REPORTS if r.file == "targeted_markers.tsv")
    cols = list(reversed(GENOME_MARKER_COLUMNS))
    text = "\t".join(cols) + "\n" + "\t".join(c.upper() for c in cols) + "\n"
    (row,) = genome_reports.read_report(report, text)
    assert row["gene"] == "GENE" and row["description"] == "DESCRIPTION"


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("targeted_markers.tsv", "description", "detail"),  # a renamed column
        ("targeted_markers.tsv", "\tdescription", ""),  # a column missing from the header
        ("pharmcat_crosscheck.tsv", "\tMATCH", ""),  # a short row
        ("snp_indel_risk_or_drug.tsv", "\tqc_notes", "\tqc_notes\tgene"),  # a column twice
        ("polygenic_risk_scores.tsv", "pct_AFR", "percent_AFR"),  # outside the pct_ run
    ],
)
def test_a_report_off_the_format_is_skipped_without_its_values(fx, name, old, new):
    _edit(fx, name, old, new)
    report = next(r for r in genome_reports.REPORTS if r.file == name)
    with pytest.raises(UserError) as exc:
        genome_reports.read_report(report, (_sample(fx) / name).read_text(encoding="utf-8"))
    assert "CYP2C19" not in str(exc.value) and "rs000000" not in str(exc.value)
    rep = _import(fx)
    assert rep.reports_imported == 1 and rep.skipped == {genome_reports.SKIP_FORMAT: 1}
    (folder,) = _folders(fx)
    assert not (folder / name).exists() and len([p for p in folder.iterdir() if p.suffix == ".tsv"]) == len(FILES) - 1
    assert "Skipped: 1 (a Genome report doesn't match the documented format)." in genome.summary(rep)


def test_a_broken_report_keeps_its_last_good_copy(fx):
    _import(fx)
    _edit(fx, "targeted_markers.tsv", "description", "detail")
    _edit(fx, "pharmcat_crosscheck.tsv", "MATCH", "MISMATCH")
    rep = _import(fx, "2026-12-02")
    assert rep.reports_imported == 1 and rep.skipped == {genome_reports.SKIP_FORMAT: 1}
    conn, counts = _cache(fx)
    assert counts["genome_targeted_markers"] == 1  # the copy from 30 Nov, carried into the new folder
    assert conn.execute("SELECT status FROM genome_pharmcat_crosscheck").fetchone() == ("MISMATCH",)
    assert _import(fx, "2026-12-03").reports_unchanged == 1  # still broken, nothing new to copy


def test_reports_for_an_unknown_profile_refuse_rebuild(fx):
    _import(fx)
    (fx.data_root / "imports" / "pb").rename(fx.data_root / "imports" / "pz")
    with pytest.raises(UserError, match="profile pz"):
        _cache(fx)


def test_the_imported_reports_pass_the_layout_check(fx):
    from diagnoser.layout import check_layout

    _import(fx)
    assert check_layout(fx.data_root).ok


def test_the_name_is_reserved_for_source_mappings(fx):
    from diagnoser import sources

    with pytest.raises(UserError, match="built-in importer"):
        sources.mapping_path(fx.data_root, "pb", genome_reports.FOLDER)


def test_agents_read_only_the_curated_columns_of_the_report_tables():
    """The owner decided on 9 Dec 2026 that agents see them (tests/test_genome_findings.py): the curated columns, never `*`."""
    for table in genome_reports.TABLES:
        cols = set(query.READABLE[table])
        assert "*" not in cols and cols <= {"profile_id", "bucket", "line", *genome_reports.AGENT_COLUMNS[table]}, table
        assert not cols & {"chrom", "pos", "qual", "dp", "gq", "ad_ref", "ad_alt", "clinvar_id", "ensembl_id", "pct", "raw_score"}, table


def test_cli_import_prints_counts_only(fx, run):
    confirm_settings(fx)
    code, out, err = run(fx.ctx, "import")
    assert code == 0, err
    assert "Other reports: 1 version(s) imported, 0 unchanged." in out
    low = (out + err).lower()
    for s in [*fx.planted, "CYP2C19", "rs0000001", "PGS000000", "LDL", SPOUSE_FIRST]:
        assert s.lower() not in low, s


# ---- the page -------------------------------------------------------------------------------


def test_the_page_lists_each_report_under_its_own_columns(fx):
    _import(fx)
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    r = c.get("/genome?profile=pb")
    assert r.status_code == 200 and r.headers["content-security-policy"] == CSP and "<script" not in r.text
    text = r.text
    for name in ["pgx_medication_card.tsv", *FILES]:
        assert f"<code>{name}</code>" in text, name
    for col in ["pharmcat_activity_score", "clnsig", "gnomad_popmax_af", "LOEUF", "description", "risk_tier", "pct_EUR", "pct_AFR"]:
        assert f"<th><code>{col}</code></th>" in text, col
    for value in ["Intermediate Metabolizer", "Clopidogrel_response", "ENSG00000000001", "Invented marker", "PGS000000", "Consider an alternative antiplatelet."]:
        assert value in text, value
    # the PRS run sits where the report prints it, between risk_tier and note
    assert text.index("<code>risk_tier</code>") < text.index("<code>pct_EUR</code>") < text.index("<code>pct_AFR</code>") < text.index("<code>note</code>", text.index("pct_AFR"))
    assert 'href="/genome' in c.get("/").text


def test_another_profile_sees_none_of_it(fx):
    _import(fx)
    run_rebuild(fx.ctx, fx.cfg)
    text = _client(fx).get("/genome?profile=pa").text
    assert "No Genome reports for this profile" in text and "PGS000000" not in text


def test_without_a_cache_or_with_an_older_one(fx):
    c = _client(fx)
    assert "Update database on Setup" in c.get("/genome").text
    _import(fx)
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    for t in genome_reports.TABLES:
        conn.execute(f"DROP TABLE {t}")
    conn.commit()
    conn.close()
    r = c.get("/genome?profile=pb")
    assert r.status_code == 200 and "<code>pgx_medication_card.tsv</code>" in r.text and "PGS000000" not in r.text
