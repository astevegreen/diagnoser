# Diagnoser: Personal Health Intelligence Engine

A local-first, multi-profile personal health intelligence workspace that consolidates 15+ years of medical records, wearable telemetry (Garmin and Google Health ecosystems), and longitudinal symptom tracking into a verified, queryable SQLite database—powered by AI agent harnesses, deterministic Python analytics, and authoritative medical reference sources.

**Set it up on Windows:** [docs/setup-windows.md](docs/setup-windows.md). For personal use; not medical advice.

---

## Why This Exists

Longitudinal medical histories are typically fragmented across dozens of PDF portals, disconnected wearable apps, and forgotten visit notes. Standard patient portals only flag single-visit lab values after they cross broad population thresholds, miss cross-system correlations (such as training load affecting liver enzymes or tendon flares), and leave patients unprepared for 15-minute specialist visits.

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
* **Longitudinal Issue Threads (`health_issues` + `issue_checkins`):** Log acute illnesses or ongoing complaints (e.g., chronic Achilles tendon pain) ad hoc and track severity, pain character, morning stiffness, triggers, relieving factors, functional impact, and treatment response over time.
* **Stateful Clinical Questioning (`issue_intake_qa`):** Persists OLDCARTS history and red-flag screening questions so the agent progressively narrows differential possibilities without repeating prior questions.
* **Cross-Domain Correlation:** Automatically marries logged flare patterns with Garmin/Google Health workload spikes, active or historical medications (screening for drug-induced side effects), prior imaging, and relevant bloodwork.

### 6. Deterministic Analytics & "Dropped Ball" Safety Audits
All calculations run in repeatable Python scripts (`analyses/`), never in LLM mental math:
* **Personal Baseline & Sub-Threshold Drift:** Tracks multi-year slopes and flags shifts exceeding 1.5–2 standard deviations from an individual's own baseline even when results remain "in range."
* **Assay & Vendor-Shift Detection:** Flags apparent jumps that coincide with lab vendor switches, instrument changes, or shifted reference intervals.
* **Derived Ratios & Clinical Calculators:** Computes longitudinal Triglyceride/HDL, non-HDL cholesterol, BUN/Creatinine, Neutrophil-to-Lymphocyte ratio, eGFR slope, **AHA PREVENT**, **FIB-4**, and **HOMA-IR**.
* **Unclosed Follow-Up Scanner (`v_open_follow_ups`):** Extracts action items from 15+ years of reports (*"repeat imaging in 12 months," "recheck in 6 weeks"*) and tracks whether a subsequent document ever closed the loop.
* **Lab-Interference & Nutrient-Depletion Auditor:** Screens active meds and supplements for assay interference (e.g., biotin skewing thyroid/troponin panels) and medication-induced micronutrient depletions.
* **Imaging & Radiation Registry (`imaging_studies`):** Logs modalities, body regions, contrast agents, radiologist impressions, incidental findings, and estimated effective ionizing radiation doses.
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

---

## Decisions (29 Nov 2026)

The owner's answers to the scoping questions. Where these differ from the proposal above, these win.

1. **First-version priority, in order:** (a) get 15 years of records into a verified database; (d) chronic-issue tracking (for example the Achilles); (b) the one-page doctor brief; (c) the scanner for follow-ups that were never done.
2. **Possible diagnoses:** it should suggest possible diagnoses, so the patient can use their own experience to rule wrong ones out and feed that back in (for example: "it can't be your first suggestion, I've been tested and confirmed not allergic to…").
3. **Users:** the owner plus family members, with the option of sending a scrubbed version to others.
4. **Form:** whichever is most efficient, effective and easy to use. A standalone app with its own UI would be nice, but a repo worked through Claude Code / Antigravity (Python + SQLite + a small local page) is fine if it is much more capable.
5. **Symptom logging:** phone first. If that's complicated, logging on the phone and importing the logs on a computer later is fine.
6. **Machines:** desktop and laptop. All documents already live in a Google Drive folder shared between them.
7. **Volume:** unknown. More than 50 pages of scanned PDFs, probably a similar amount of digital PDFs, plus Garmin `.csv` files and a Google Health export in an unknown format.
8. **Country:** USA.
9. **Wearables:** one-off exports, not ongoing sync.
10. **Genome:** yes. Reports generated by the owner's Genome repo will be added to Diagnoser as medical history and reference material.
11. **Threat model:** a lost laptop.
12. **OCR:** raw pages will go to a Google model that is good at multimodal scanning.
13. **Checking:** thorough on lower-quality scans; spot checks only for digital PDFs.
14. **Medications, vitamins and supplements:** "I also want to incorporate vitamin, supplement, and medication data. A user should be able to log which vitamins they are taking and which medications they are on so that the analyzer has all the sufficient context they need. Because medications can have side effects, it will not be able to adequately diagnose without that information."
