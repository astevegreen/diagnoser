# Genome report formats

These are the files the companion Genome repo writes, read from its tracked source at commit `0a6070a` (29 Nov 2026), never from its reports. They settle the M2c importer and the `genome_findings` and `pgx_drug_links` columns (PLAN §5.1). `<sample>` stands for a first name.

Every path is under `results/reports/<sample>/` unless noted otherwise. The fixtures in `src/diagnoser/fixtures.py` copy the names and columns, with invented values.

## Pharmacogenomics, the first thing to import

**`pgx_medication_card.tsv`**
- **Written by:** steps 07 and 10. Step 10 rewrites it from the BAM.
- **Columns:** `gene, diplotype, phenotype, tier, drugs, guidance, source`.
- **One row per gene.** `drugs` is free text listing several drugs, so `pgx_drug_links` has to split it, then resolve each drug to an RxCUI.
- **`tier`** is one of `ACTIONABLE`, `MODERATE`, `NORMAL` or `INCOMPLETE`.
- **`source`** is set only on rows that come from the BAM (`BAM_CYRIUS`, `BAM_T1K`, `BAM_TA_REPEAT`).
- **No CPIC level column.** Use the CPIC table as the fallback for levels.

**`pharmcat_crosscheck.tsv`**
- **Written by:** step 11.
- **Columns:** `gene, card_diplotype, card_phenotype, pharmcat_diplotype, pharmcat_phenotype, pharmcat_activity_score, pharmcat_missing_positions, note, status`.
- **Version:** the PharmCAT version is only in the header of `pharmcat_crosscheck.md`.

## Variants: the carrier screen and incidental findings

**`snp_indel_<bucket>.tsv`**
- **Written by:** step 04.
- **Buckets:** `incidental_ad_acmg`, `hom_hemi_comphet`, `carrier_ar_xl`, `plp_unknown_moi`, `conflicting_plp` and `risk_or_drug`.
- **Columns:** `chrom, pos, ref, alt, variant_id, rsid, gene, all_genes, acmg_sf, acmg_sf_version, moi, gencc_diseases, clinvar_id, clinvar_category, clnsig, clnsigconf, clnrevstat, clinvar_stars, genes, gene_primary, clndn, mc, rsid_clinvar, gt, zygosity, filter, qual, dp, gq, ad_ref, ad_alt, ab, mq, qc_tier, qc_notes`.
- **`genes`** is a Python list repr.

**`carrier_screening_plp_enriched.tsv`**
- **Written by:** step 05.
- **Columns:** the step 04 columns, plus:
  - `primary_bucket`;
  - the gnomAD fields: `gnomad_af, gnomad_popmax_af, gnomad_popmax_pop, gnomad_hom, gnomad_source, gnomad_status`;
  - `gene_name, ensembl_id, pLI, LOEUF`;
  - `artifact_flag, artifact_reason`.

**`carrier_screen_raw.json` (04) and `carrier_screen_enriched.json` (05)**
- **Keys:** `{sample, reference_metadata, personal_stats, clinvar_plp_genes, counts, cnv_sv_total, cnv_sv_non_artifact, buckets, cnv_sv_overlaps}`.
- **The enriched file** adds `novel_acmg_lof`.

**`cnv_sv_clinical_overlaps.tsv` (04) and `cnv_sv_exonic_clinical.tsv` (07):** structural variants. These come later.

**`targeted_markers.tsv` (07, 10)**
- **Columns:** `category, gene, rsid, locus, status, gt, dp, gq, ab, filter, description`.

## Polygenic risk scores

**`polygenic_risk_scores.tsv` (09)**
- **Columns:** `pgs_id, trait, category, sex_scope, n_total_pgs, n_matched_1000g, match_pct, personal_nonref_snps, raw_score, ref_superpop, z_score, percentile, risk_tier, pct_<superpop>…, note`.

**`polygenic_risk_scores.json`**
- **Keys:** `{sample, reference_metadata, ancestry, scores}`.
- **`scores`** holds the same rows as the TSV.

## Versions and the genome build
- **No genome build field.** No file has a genome build column or key. GRCh38 shows up only in header text and prose, so `genome_build` stays empty unless the importer is told otherwise.
- **`reference_metadata`** is in the JSON files only: `run_date, clinvar_date, gencc_date, gencode_release, acmg_sf_version`. Import it with the findings as their `report_version`. Until the JSON files are imported, the version the cache records (`genome_report_sets`, which `context` shows) is the import folder's date and hash.
- **Snapshots** live under `data/snapshots/<label>/<run_date>.json`. Git ignores `data/`, so ask the owner before reading them. They carry `meta.git_commit`, `pharmcat_version` and `schema_version`.

## Reference documents
These Markdown files are kept as reference documents (`source_kind=genome`), not imported:
- `carrier_screening_report.md`
- `deep_dive_report.md`
- `pgx_medication_card.md`
- `bam_blind_spots_report.md`
- `polygenic_risk_report.md`
- `plain_language_summary.md`

Each has a PDF beside it (step 12).

## Not settled from source alone
- the structure of `ancestry` in step 09;
- the columns of step 10's TSVs;
- the columns of `partner_rescue`;
- the key format of variants in the snapshots.

`uv run diagnoser inventory` lists the headers of the real files on the page, so compare them there.
