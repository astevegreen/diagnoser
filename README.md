# Diagnoser: Personal Health Intelligence Engine

A local-first, multi-profile personal health intelligence workspace that consolidates years of medical records, wearable telemetry (Garmin and Google Health ecosystems), and longitudinal symptom tracking into a verified, queryable SQLite database—powered by AI agent harnesses, deterministic Python analytics, and authoritative medical reference sources.

**Set it up on Windows:** download [Setup-Diagnoser.cmd](https://github.com/astevegreen/diagnoser/releases/download/windows-setup/Setup-Diagnoser.cmd) and double-click it. [docs/setup-windows.md](docs/setup-windows.md) says how, and what to know first. For personal use; not medical advice.

## Status

Version 0.9.0 is a release candidate (see [CHANGELOG.md](CHANGELOG.md)). Working today: inventory and import of records, FHIR import, extraction of digital and scanned PDFs, photos, Word files and saved web pages with a review screen, normalized lab trends, a medication log, a phone Form, Garmin and wearable CSV import, issue tracking, possible-diagnosis support with guarded literature search, a doctor brief, a follow-up scanner, backup, and a share check. The Genome export's pharmacogenomic card and other tabular reports are listed as written. 1.0.0 follows the first end-to-end run on real records. Setup: [docs/setup-windows.md](docs/setup-windows.md).

The rest of this page is the original proposal. What is built differs in places; the setup guide describes what is there.

---

## Why This Exists

Longitudinal medical histories are typically fragmented across dozens of PDF portals, disconnected wearable apps, and forgotten visit notes. Standard patient portals only flag single-visit lab values after they cross broad population thresholds, miss cross-system correlations (such as training load affecting lab values or symptom flares), and leave patients unprepared for 15-minute specialist visits.

**Health Insights Engine** turns raw clinical archives and ongoing daily logs into a structured, high-provenance research system designed for two audiences:
1. **You** — to track multi-year personal baselines, manage chronic issues, catch dropped clinical follow-ups, and explore evidence-grounded questions.
2. **Your Clinicians** — to provide concise, source-backed medical history dossiers that earn immediate clinical trust when onboarding with a new doctor or preparing for a specialist visit.

---

## Core Capabilities

### 1. Pluggable Ingestion & Human-in-the-Loop Verification
* **Swappable OCR Pipeline (`pipeline/ocr/`):** Converts raw digital and scanned PDFs (lab panels, visit summaries, radiology reports, medical profiles) into a strict, human-verifiable Markdown contract before any data touches SQL. Supports local OCR/vision backends or user-selected models.
* **Local Split-Pane Verification UI (`ui/`):** Displays original PDF pages side-by-side with extracted Markdown tables, imaging metadata, and detected follow-up items for rapid 100% accuracy review and one-click commit to SQLite.
* **Multi-Decade Normalization:** Maps lab tests to canonical **LOINC** codes, standardizes units across changing vendors using **UCUM** conversion factors, maps medications to **RxNorm** and conditions to **ICD-10 / SNOMED CT**, and stores both original and canonical values with exact PDF page provenance.

### 2. Privacy Architecture Built for Doctor Buy-In
* **Pseudonymized Analytical Core:** Replaces direct personal identifiers (names, SSNs, MRNs, street addresses, phone numbers, emails) with profile tokens (`Patient A`, `Patient B`) across `staging/`, `verified/`, `db/`, and `analyses/`.
* **Preserved Clinical Credibility:** Keeps exact collection dates, birth year, biological sex, lab vendors, facility names, and ordering clinicians intact so longitudinal records remain clinically valid.
* **Hard Context Boundaries:** `.claudeignore` strictly blocks `raw/` originals and `.local/identity_map.json` from ever entering LLM context. Supports both **100% local inference** (LM Studio / Ollama via Anthropic-compatible endpoints) and **hybrid de-identified cloud inference**.
* **Deterministic Local Re-Hydration:** Physician handover packets are drafted against pseudonymized IDs and deterministically re-hydrated with real demographics offline via `pipeline/export_packet.py` strictly at print/export time.

### 3. Multi-Profile Isolation & Family Context
* Isolates raw vaults, staging directories, verified notes, and database queries by `patient_id`.
* Includes a **Linked Family History Graph** (`family_history`) connecting first- and second-degree relatives' conditions and ages of onset so preventive screening audits adjust automatically per profile.

### 4. Unified Clinical + Wearable Telemetry
* **Garmin & Google Health Integration:** Normalizes daily resting HR, HRV, sleep architecture, steps, active calories, vigorous minutes, training load, VO2 max, weight, and blood pressure into `biometrics_daily` and reconciles overlapping sources via `v_biometrics_daily_unified`.
* **72-Hour Pre-Draw Wearable Context (`v_lab_draw_wearable_context`):** Automatically pairs every blood draw with the preceding 72 hours of sleep, HRV, resting HR, exertion, and active illnesses compared against a 30-day rolling baseline—flagging benign confounders (heavy training, sleep debt, acute stress/illness) that distort labs like AST/ALT, creatinine, glucose, or lipids.

### 5. Interactive Symptom & Chronic Issue Management
* **Longitudinal Issue Threads (`health_issues` + `issue_checkins`):** Log acute illnesses or ongoing complaints (e.g., recurring joint pain) ad hoc and track severity, pain character, morning stiffness, triggers, relieving factors, functional impact, and treatment response over time.
* **Stateful Clinical Questioning (`issue_intake_qa`):** Persists OLDCARTS history and red-flag screening questions so the agent progressively narrows differential possibilities without repeating prior questions.
* **Cross-Domain Correlation:** Automatically marries logged flare patterns with Garmin/Google Health workload spikes, active or historical medications (screening for drug-induced side effects), prior imaging, and relevant bloodwork.

### 6. Deterministic Analytics & "Dropped Ball" Safety Audits
All calculations run in repeatable Python scripts (`analyses/`), never in LLM mental math:
* **Assay & Vendor-Shift Detection:** Flags apparent jumps that coincide with lab vendor switches, instrument changes, or shifted reference intervals.
* **Derived Ratios & Clinical Calculators:** Computes longitudinal Triglyceride/HDL, non-HDL cholesterol, BUN/Creatinine, Neutrophil-to-Lymphocyte ratio, eGFR slope, **AHA PREVENT**, **FIB-4**, and **HOMA-IR**.
* **Unclosed Follow-Up Scanner (`v_open_follow_ups`):** Extracts action items from years of reports (*"repeat imaging in 12 months," "recheck in 6 weeks"*) and tracks whether a subsequent document ever closed the loop.
* **Lab-Interference & Nutrient-Depletion Auditor:** Screens active meds and supplements for assay interference (e.g., biotin skewing thyroid/troponin panels) and medication-induced micronutrient depletions.
* **Imaging & Radiation Registry (`imaging_studies`):** Logs modalities, body regions, contrast agents, radiologist impressions, incidental findings, and estimated effective ionizing radiation doses.
* **Body Scans (`measurements`):** Keeps the printed values of DXA, bone density and Bod Pod reports, and charts each measure per site and per method, never joining two methods.
* **Gut Microbiome Reports (`measurements`):** Lists each report's printed values under its own headings, and charts a value over time only within one lab and method.
* **Vital Signs (`measurements`):** Keeps blood pressure, pulse, temperature, oxygen, height and weight as printed, with the clinic or home setting when the document says it. Trends charts each sign per setting, never joining clinic and home, and has a form for typing a home reading, blood glucose from a home meter included.
* **Vaccinations and Procedures (`immunizations`, `procedures`):** Lists each one with its status, so a refused dose or a planned procedure never reads as done, and with its date only as precisely as it is printed.
* **Test Numbers (`measurements`):** Keeps the printed numbers of ECGs, echocardiograms, lung function, sleep, nerve, hearing and eye tests, EEGs, allergy skin tests, and bladder, gut and balance tests, and charts each one per site, condition and method. A positive skin test never becomes an allergy on its own.
* **Family History (`family_history`):** Lists relatives' illnesses by relation only ("mother"), never by name, and never as the person's own.
* **Questionnaire Scores (`questionnaires`):** Keeps the printed score of a PHQ-9, GAD-7, disability index and the like, with its maximum and severity only when printed, and charts each one over time. Answers to single questions aren't kept.
* **Cultures (`cultures`, `susceptibilities`):** Lists what each culture grew and every antibiotic tested, each tied by name to its own organism, with the report's own S/I/R.
* **Preventive Screening Ledger:** Audits age-, sex-, and family-history-adjusted screening and vaccination cadences against local clinical guidelines.

### 7. Evidence-Grounded Synthesis & Doctor-Ready Outputs
* **Authoritative Medical Grounding:** Connects agent harnesses via MCP and API wrappers to **PubMed / NCBI E-utilities**, **NIH MedlinePlus Connect** (keyed to LOINC/ICD-10/RxNorm), **openFDA / DailyMed**, and local snapshots of **USPSTF, ACC/AHA, ADA, and KDIGO** guidelines.
* **Adversarial Guardrails:** Enforces evidence tiering (Tier 1 guideline, Tier 2 meta-analysis/RCT with PMID, Tier 3 observational), mandatory provenance citations (`doc_id` + `source_page`), and explicit counter-evidence alongside every hypothesis.
* **Source-Bundled Physician Dossier:** Exports a 1-page appointment brief (longitudinal anomalies, active chief complaints with OLDCARTS trajectory, medication/supplement list, and 3–5 prioritized clinical questions) bundled with an **auto-compiled PDF appendix** containing only the cited original lab/imaging pages.
* **Operational Handouts & Continuity:** One-click generators for a **New-Patient Intake Cheat Sheet**, an offline **Emergency (ICE) Card**, a `/post-visit` closure workflow to diff After-Visit Summaries and close open follow-ups, and one-command **encrypted local backups** (`pipeline/backup.py`).

---

## Proposed System Architecture & Data Pipeline

```text
raw/<patient_id>/          [Immutable Vault: PDFs, Garmin & Google Health exports — LLM-blocked]
        │
        ▼  (Pluggable OCR + Deterministic PII Scrubber)
staging/<patient_id>/      [Pseudonymized Markdown Contract awaiting human review]
        │
        ▼  (Local Split-Pane Verification UI — Approve & Commit)
verified/<patient_id>/     [Human-Verified Markdown Narratives]
        │
        ▼  (Deterministic Python Ingestion — LOINC / UCUM / RxNorm Normalization)
db/health.sqlite           [Multi-Profile Relational Database + Analytical Views]
        │
        ├──▶ analyses/     [Repeatable Python Stats, Risk Calculators, Confounder & Follow-Up Audits]
        ├──▶ Agent Harness [Claude Code / Antigravity + SQLite, PubMed, MedlinePlus, openFDA MCPs]
        └──▶ export_packet [Offline Re-Hydration via .local/identity_map.json → Doctor PDF Dossiers]
```
