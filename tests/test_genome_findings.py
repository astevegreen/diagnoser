"""Agents see the Genome reports beyond the PGx card (the owner, 9 Dec 2026): in `context`, in `query`, citable."""

import json
import re
import shutil
import socket
import sqlite3

import pytest
from conftest import confirm_settings
from dx_scenario import ISSUE, TODAY, rebuild, scenario
from test_differential_record import submission

from diagnoser import differential_record as rec
from diagnoser import evidence, genome, genome_reports, query
from diagnoser.errors import UserError
from diagnoser.fixtures import GENOME_VARIANT_COLUMNS, OWNER, SPOUSE_FIRST

SAMPLE = "Quintessa"  # a sample folder named after a first name that no identities file lists
VARIANT = "\t".join(["chr1", "100", "C", "T", "chr1:100:C:T", "rs0000009", "FAKEG", "FAKEG", "False", "3.2", "AR", "Synthetic disease",
                     "900009", "PLP", "Pathogenic", "", "criteria_provided", "2", "['FAKEG']", "FAKEG", "Synthetic_disease",
                     "missense_variant", "rs0000009", "0/1", "het", "PASS", "50", "30", "99", "15", "15", "0.5", "60", "HIGH", ""])


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def _sample(fx):
    return fx.cfg.genome_reports / SAMPLE


def _import(fx, today="2026-11-30"):
    genome.run_import(fx.data_root, fx.cfg.genome_reports, today=today)
    rebuild(fx)


@pytest.fixture
def gx(fx):
    """The differential scenario on profile pa, with pa's own copy of the synthetic Genome reports imported."""
    scenario(fx)
    shutil.copytree(fx.cfg.genome_reports / SPOUSE_FIRST, _sample(fx))
    genome.set_sample(fx.data_root, "pa", SAMPLE)
    _import(fx)
    return fx


def bundle(fx):
    return evidence.context(fx.ctx.cache_db, fx.data_root, ISSUE, today=TODAY)


def _write(fx, name, *rows):
    header = "\t".join(GENOME_VARIANT_COLUMNS)
    (_sample(fx) / name).write_text("".join(f"{r}\n" for r in [header, *rows]), encoding="utf-8")


def _edit(fx, name, old, new):
    path = _sample(fx) / name
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def _query(fx, run, sql):
    code, out, err = run(fx.ctx, "query", sql, "--limit", "500")
    assert code == 0, err
    return [line.split("\t") for line in out.splitlines()]


# ---- context ------------------------------------------------------------------------------------


def test_context_lists_each_report_with_a_ref_and_the_set_it_came_from(gx):
    b = bundle(gx)
    g = b["genome_findings"]
    assert (g["status"], g["imported_on"], g["import_order"], g["listed_per_report"]) == ("imported", "2026-11-30", 1, genome_reports.LISTED)
    assert re.fullmatch(r"[0-9a-f]{8}", g["report_set"])
    assert g["pharmcat_crosscheck"] == {"rows": 1, "left_out": 0, "listed": [{
        "ref": "genome_pharmcat_crosscheck/2", "gene": "CYP2C19", "card_diplotype": "*1/*2", "card_phenotype": "Intermediate metabolizer",
        "pharmcat_diplotype": "*1/*2", "pharmcat_phenotype": "Intermediate Metabolizer", "status": "MATCH"}]}
    (variant,) = g["variants"]["risk_or_drug"]["listed"]
    assert variant == {
        "ref": "genome_variants/risk_or_drug:2", "gene": "CYP2C19", "variant_id": "chr10:8123:G:A", "rsid": "rs0000001", "zygosity": "het",
        "gt": "0/1", "moi": "AR", "acmg_sf": "False", "clinvar_category": "RISK_OR_DRUG", "clnsig": "drug_response", "clinvar_stars": "3",
        "clndn": "Clopidogrel_response", "mc": "missense_variant", "qc_tier": "HIGH"}
    assert {k: g["variants"][k] for k in genome_reports.BUCKETS if k != "risk_or_drug"} == dict.fromkeys(
        set(genome_reports.BUCKETS) - {"risk_or_drug"}, {"status": "not_in_set"})
    assert g["carrier_enriched"]["listed"][0] == {
        "ref": "genome_carrier_enriched/2", "primary_bucket": "risk_or_drug", "gene": "CYP2C19", "variant_id": "chr10:8123:G:A",
        "gnomad_af": "0.012", "gnomad_popmax_af": "0.031", "gnomad_hom": "0", "pLI": "0.0", "LOEUF": "1.4", "artifact_flag": "False"}
    assert g["targeted_markers"]["listed"] == [{"ref": "genome_targeted_markers/2", "category": "pgx", "gene": "CYP2C19", "rsid": "rs0000002",
                                                "status": "called", "gt": "0/0", "description": "Invented marker"}]
    assert g["polygenic_scores"]["listed"] == [{
        "ref": "genome_polygenic_scores/2", "pgs_id": "PGS000000", "trait": "LDL cholesterol", "category": "lipids", "sex_scope": "both",
        "match_pct": "95.0", "ref_superpop": "EUR", "z_score": "0.31", "percentile": "62", "risk_tier": "average"}]
    refs = evidence.refs(b)
    for row in [*g["pharmcat_crosscheck"]["listed"], variant, *g["targeted_markers"]["listed"], *g["polygenic_scores"]["listed"]]:
        assert refs[row["ref"]] is row
    # no QC, coordinates or the PRS's superpopulation run; no line key, which a citation would read as a document's line
    text = json.dumps(g)
    for left_out in ('"qual"', '"dp"', '"chrom"', '"pct', '"line"', '"ensembl_id"', "pharmcat_missing_positions", '"gnomad_source"'):
        assert left_out not in text, left_out


def test_an_empty_bucket_is_told_from_one_the_set_lacks(gx):
    _write(gx, "snp_indel_carrier_ar_xl.tsv")
    _import(gx, "2026-12-01")
    g = bundle(gx)["genome_findings"]
    assert g["variants"]["carrier_ar_xl"] == {"rows": 0, "listed": [], "left_out": 0}
    assert g["variants"]["conflicting_plp"] == {"status": "not_in_set"}
    assert (g["imported_on"], g["import_order"]) == ("2026-12-01", 2)


def test_a_long_report_lists_its_first_rows_and_counts_the_rest(gx, run):
    n = genome_reports.LISTED + 7
    _write(gx, "snp_indel_conflicting_plp.tsv", *(VARIANT.replace("rs0000009", f"rs{k:07d}") for k in range(n)))
    _import(gx, "2026-12-01")
    section = bundle(gx)["genome_findings"]["variants"]["conflicting_plp"]
    assert (section["rows"], len(section["listed"]), section["left_out"]) == (n, genome_reports.LISTED, 7)
    assert [r["ref"] for r in section["listed"]] == [f"genome_variants/conflicting_plp:{k}" for k in range(2, genome_reports.LISTED + 2)]
    confirm_settings(gx)
    rows = _query(gx, run, "SELECT line, rsid FROM genome_variants WHERE bucket = 'conflicting_plp' ORDER BY line")
    assert len(rows) == n + 1 and rows[-1] == [str(n + 1), f"rs{n - 1:07d}"]  # query reads every row


def test_without_reports_the_bundle_says_so(fx):
    scenario(fx)
    rebuild(fx)
    assert bundle(fx)["genome_findings"] == {"status": "not_imported", "note": "No Genome reports are imported for this profile."}
    conn = sqlite3.connect(fx.ctx.cache_db)
    conn.execute(f"DROP TABLE {genome_reports.SETS}")
    conn.commit()
    conn.close()
    assert bundle(fx)["genome_findings"]["status"] == "cache_out_of_date"


def test_another_profiles_reports_never_reach_the_bundle(fx):
    scenario(fx)  # profile pa, without a Genome sample; pb has the fixtures' one
    genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-11-30")
    rebuild(fx)
    assert bundle(fx)["genome_findings"]["status"] == "not_imported"


# ---- query --------------------------------------------------------------------------------------


def test_query_reads_every_genome_table_with_only_the_curated_columns(gx, run):
    confirm_settings(gx)
    for table, cols in genome_reports.AGENT_COLUMNS.items():
        rows = _query(gx, run, f"SELECT * FROM {table}")
        header, rows = rows[0], rows[1:]
        assert len(rows) == 2, table  # pa's copy and pb's
        shown = {c for row in rows for c, v in zip(header, row, strict=False) if v}
        assert shown <= {"profile_id", "bucket", "line", *cols}, table
        assert {"line", "gene" if "gene" in cols else "trait"} <= shown, table
    assert _query(gx, run, "SELECT chrom, pos, qual, dp, genes FROM genome_variants")[1] == ["", "", "", "", ""]
    assert _query(gx, run, "SELECT clndn, gencc_diseases, qc_tier FROM genome_variants")[1] == ["Clopidogrel_response", "", "HIGH"]
    assert _query(gx, run, "SELECT imported_on, import_order FROM genome_report_sets WHERE profile_id = 1")[1] == ["2026-11-30", "1"]


def test_query_columns_are_the_ones_the_bundle_lists():
    for table, cols in genome_reports.AGENT_COLUMNS.items():
        assert query.READABLE[table] == ("profile_id", *(("bucket",) if table == "genome_variants" else ()), "line", *cols)
    assert set(genome_reports.TABLES) == set(genome_reports.AGENT_COLUMNS)


# ---- privacy ------------------------------------------------------------------------------------


def test_a_name_in_a_reports_free_text_is_masked_in_context_and_query(gx, run):
    first, last = OWNER.split()
    _edit(gx, "targeted_markers.tsv", "Invented marker", f"Invented marker, reviewed by {OWNER}")
    # the note, empty in the fixture, joins the sample's name and the owner's to other words by underscores
    _edit(gx, "pharmcat_crosscheck.tsv", "\t0\t\tMATCH", f"\t0\t{SAMPLE.lower()}_{last}_call\tMATCH")
    _edit(gx, "polygenic_risk_scores.tsv", "\t60\t64\t", f"\t60\t64\tresults/reports/{SAMPLE}/scores")
    _import(gx, "2026-12-01")
    conn = sqlite3.connect(gx.ctx.cache_db)
    assert conn.execute("SELECT count(*) FROM genome_targeted_markers WHERE description LIKE ?", (f"%{OWNER}%",)).fetchone() == (1,)
    assert conn.execute("SELECT count(*) FROM genome_pharmcat_crosscheck WHERE note LIKE ?", (f"{SAMPLE}_%",)).fetchone() == (1,)
    assert conn.execute("SELECT count(*) FROM genome_polygenic_scores WHERE note LIKE ?", (f"%{SAMPLE}%",)).fetchone() == (1,)
    conn.close()

    g = bundle(gx)["genome_findings"]
    assert g["targeted_markers"]["listed"][0]["description"] == "Invented marker, reviewed by [redacted]"
    assert "[redacted]" in g["pharmcat_crosscheck"]["listed"][0]["note"]
    assert g["polygenic_scores"]["listed"][0]["note"] == "results/reports/[redacted]/scores"
    confirm_settings(gx)
    out = json.dumps(g) + "".join(
        "\t".join(r) for t in genome_reports.AGENT_COLUMNS for r in _query(gx, run, f"SELECT * FROM {t}")
    )
    assert "[redacted]" in out
    for s in (first, last, SAMPLE, SPOUSE_FIRST):
        assert s.lower() not in out.lower(), s


# ---- citing ---------------------------------------------------------------------------------------


def test_a_differential_cites_a_genome_finding(gx):
    b = bundle(gx)
    g = b["genome_findings"]
    out = submission(b)
    out["hypotheses"][0]["evidence"] += [
        {"direction": "for", "kind": "genome", "ref": g["variants"]["risk_or_drug"]["listed"][0]["ref"]},
        {"direction": "against", "kind": "pgx", "ref": g["pharmcat_crosscheck"]["listed"][0]["ref"]},
        {"direction": "for", "kind": "genome", "ref": g["polygenic_scores"]["listed"][0]["ref"]},
    ]
    rec.record(gx.ctx.cache_db, gx.data_root, ISSUE, out)
    conn = sqlite3.connect(gx.ctx.cache_db)
    got = conn.execute("SELECT kind, ref_table, ref_id, doc_id, page, line FROM hypothesis_evidence WHERE ref_table LIKE 'genome%' ORDER BY id").fetchall()
    conn.close()
    assert got == [("genome", "genome_variants", "risk_or_drug:2", None, None, None),
                   ("pgx", "genome_pharmcat_crosscheck", "2", None, None, None),
                   ("genome", "genome_polygenic_scores", "2", None, None, None)]


@pytest.mark.parametrize(("evidence_row", "match"), [
    ({"kind": "genome", "ref": "genome_variants/risk_or_drug:99"}, "isn't in the context"),
    ({"kind": "genome", "ref": "genome_variants/carrier_ar_xl:2"}, "isn't in the context"),
    ({"kind": "genome", "ref": "genome_report_sets/1"}, "isn't one for its"),
    ({"kind": "lab", "ref": "genome_variants/risk_or_drug:2"}, "isn't one for its"),
    ({"kind": "pgx", "ref": "genome_polygenic_scores/2"}, "isn't one for its"),
])
def test_a_genome_ref_outside_the_bundle_or_its_kind_is_refused(gx, evidence_row, match):
    out = submission(bundle(gx))
    out["hypotheses"][0]["evidence"][0] |= evidence_row
    with pytest.raises(UserError, match=match):
        rec.record(gx.ctx.cache_db, gx.data_root, ISSUE, out)
