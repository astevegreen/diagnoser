"""Genome PGx import: the medication card into pgx_phenotypes and pgx_drug_links (PLAN §5.1, docs/genome-formats.md)."""

import json
import sqlite3

import pytest
from conftest import confirm_settings

from diagnoser import genome
from diagnoser.errors import UserError
from diagnoser.fixtures import GENOME_PGX_COLUMNS, SPOUSE_FIRST
from diagnoser.rebuild import build


def _cache(fx):
    conn = sqlite3.connect(":memory:")
    counts = build(conn, fx.data_root)
    return conn, counts


def test_the_fixture_columns_are_the_documented_ones():
    assert GENOME_PGX_COLUMNS == genome.CARD_COLUMNS


def test_import_copies_the_card_once_per_version(fx):
    rep = genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-11-30")
    assert (rep.imported, rep.unchanged, rep.skipped) == (1, 0, {})
    (card,) = (fx.data_root / "imports" / "pb" / "genome").glob("2026-11-30-*/pgx_medication_card.tsv")
    assert card.read_bytes() == fx.files["genome_tsv"].read_bytes()

    rep = genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-12-01")
    assert (rep.imported, rep.unchanged) == (0, 1)  # the same file isn't copied again

    fx.files["genome_tsv"].write_text(fx.files["genome_tsv"].read_text(encoding="utf-8").replace("*1/*2", "*2/*2"), encoding="utf-8")
    rep = genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-12-02")
    assert rep.imported == 1
    assert len(list((fx.data_root / "imports" / "pb" / "genome").iterdir())) == 2


def test_rebuild_loads_the_newest_card(fx):
    genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-11-30")
    fx.files["genome_tsv"].write_text(fx.files["genome_tsv"].read_text(encoding="utf-8").replace("*1/*2", "*2/*2"), encoding="utf-8")
    genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-12-02")
    conn, counts = _cache(fx)
    assert (counts["pgx_phenotypes"], counts["pgx_drug_links"]) == (2, 3)
    rows = conn.execute(
        "SELECT p.token, g.gene, g.diplotype, g.phenotype, g.tier, g.source, g.caller "
        "FROM pgx_phenotypes g JOIN profiles p ON p.profile_id = g.profile_id ORDER BY g.gene"
    ).fetchall()
    assert rows == [
        ("pb", "CYP2C19", "*2/*2", "Intermediate metabolizer", "ACTIONABLE", "genome_card", None),
        ("pb", "CYP2D6", "*1/*1", "Normal metabolizer", "NORMAL", "genome_card", "BAM_CYRIUS"),
    ]
    links = conn.execute("SELECT gene, drug_raw, rxcui, recommendation, source FROM pgx_drug_links ORDER BY gene, drug_raw").fetchall()
    assert links == [
        ("CYP2C19", "clopidogrel", None, "Consider an alternative antiplatelet.", "genome_card"),
        ("CYP2D6", "codeine", None, "Standard dosing.", "genome_card"),
        ("CYP2D6", "tramadol", None, "Standard dosing.", "genome_card"),
    ]


def _set_card(fx, diplotype):
    text = fx.files["genome_tsv"].read_text(encoding="utf-8")
    for old in ("*1/*2", "*2/*2", "*1/*17"):
        text = text.replace(f"CYP2C19\t{old}", f"CYP2C19\t{diplotype}")
    fx.files["genome_tsv"].write_text(text, encoding="utf-8")


def _cyp2c19(fx):
    conn, _ = _cache(fx)
    return conn.execute("SELECT diplotype FROM pgx_phenotypes WHERE gene = 'CYP2C19'").fetchone()[0]


@pytest.mark.parametrize("days", [("2026-11-30", "2026-12-01", "2026-12-02"), ("2026-11-30",) * 3])
def test_a_card_back_at_an_earlier_version_is_the_newest(fx, days):
    """Genome steps 07 and 10 both write the card, so it can go A, B, then A again."""
    for diplotype, day in zip(("*1/*2", "*2/*2", "*1/*2"), days, strict=False):
        _set_card(fx, diplotype)
        assert genome.run_import(fx.data_root, fx.cfg.genome_reports, today=day).imported == 1
        assert _cyp2c19(fx) == diplotype
    assert genome.run_import(fx.data_root, fx.cfg.genome_reports, today=days[-1]).unchanged == 1


def test_two_versions_on_one_day_load_in_import_order_not_hash_order(fx):
    for diplotype in ("*1/*2", "*2/*2", "*1/*17", "*2/*2"):
        _set_card(fx, diplotype)
        genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-11-30")
        assert _cyp2c19(fx) == diplotype


def test_rebuild_is_deterministic_with_a_card(fx):
    genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-11-30")
    a, _ = _cache(fx)
    b, _ = _cache(fx)
    dump = lambda c: list(c.iterdump())  # noqa: E731
    assert dump(a) == dump(b)


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("codeine, tramadol", ["codeine", "tramadol"]),
        ("clopidogrel; Clopidogrel,  ", ["clopidogrel"]),
        ("", []),
        ("warfarin (dose by INR), phenytoin", ["warfarin (dose by INR)", "phenytoin"]),
    ],
)
def test_drugs_are_split_not_resolved(text, out):
    assert genome.split_drugs(text) == out


@pytest.mark.parametrize(
    "change",
    [
        lambda t: t.replace("guidance\t", "advice\t", 1),  # a renamed column
        lambda t: t.replace("ACTIONABLE", "URGENT"),  # a tier outside the documented four
        lambda t: t.replace("Standard dosing.\tBAM_CYRIUS", "Standard dosing."),  # a short row
        lambda t: t.replace("CYP2D6", ""),  # no gene
        lambda t: t.replace("CYP2D6", "CYP2C19"),  # a gene twice
    ],
)
def test_a_card_off_the_format_is_refused_without_its_values(fx, change):
    bad = change(fx.files["genome_tsv"].read_text(encoding="utf-8"))
    with pytest.raises(UserError) as exc:
        genome.read_card(bad)
    assert "CYP2C19" not in str(exc.value) and "metabolizer" not in str(exc.value)
    fx.files["genome_tsv"].write_text(bad, encoding="utf-8")
    rep = genome.run_import(fx.data_root, fx.cfg.genome_reports)
    assert rep.imported == 0 and rep.skipped == {"the medication card doesn't match the documented format": 1}


def test_no_sample_folder_or_reports_folder_skips_with_a_count(fx):
    rep = genome.run_import(fx.data_root, None)
    assert rep.skipped == {"the Genome reports folder isn't set or reachable": 1}
    fx.files["genome_tsv"].unlink()
    rep = genome.run_import(fx.data_root, fx.cfg.genome_reports)
    assert rep.skipped == {"no medication card in the sample folder": 1}


def test_a_profile_without_genome_sample_imports_nothing(fx):
    toml = fx.data_root / "private" / "profiles.toml"
    toml.write_text("\n".join(line for line in toml.read_text(encoding="utf-8").splitlines() if "genome_sample" not in line) + "\n", encoding="utf-8")
    rep = genome.run_import(fx.data_root, fx.cfg.genome_reports)
    assert (rep.imported, rep.unchanged, rep.skipped) == (0, 0, {})


@pytest.mark.parametrize("sample", ["..", "../elsewhere", "a\\b", "C:"])
def test_a_sample_that_isnt_one_folder_name_is_skipped(fx, sample):
    toml = fx.data_root / "private" / "profiles.toml"
    text = "\n".join(
        f"genome_sample = {json.dumps(sample)}" if "genome_sample" in line else line
        for line in toml.read_text(encoding="utf-8").splitlines()
    )
    toml.write_text(text + "\n", encoding="utf-8")
    rep = genome.run_import(fx.data_root, fx.cfg.genome_reports)
    assert (rep.imported, rep.skipped) == (0, {"genome_sample isn't a plain folder name": 1})


def test_a_card_for_an_unknown_profile_refuses_rebuild(fx):
    genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-11-30")
    (fx.data_root / "imports" / "pb").rename(fx.data_root / "imports" / "pz")
    with pytest.raises(UserError, match="profile pz"):
        _cache(fx)


def test_cli_import_prints_counts_only(fx, run):
    confirm_settings(fx)
    code, out, err = run(fx.ctx, "import")
    assert code == 0, err
    assert "Genome: 1 medication card(s) imported, 0 unchanged." in out
    low = (out + err).lower()
    for s in [*fx.planted, "CYP2C19", "metabolizer", "clopidogrel"]:
        assert s.lower() not in low, s
    assert SPOUSE_FIRST.lower() not in low


def test_the_imported_card_passes_the_layout_check(fx):
    from diagnoser.layout import check_layout

    genome.run_import(fx.data_root, fx.cfg.genome_reports)
    assert check_layout(fx.data_root).ok
