# Diagnoser plan

> **This is history (30 Dec 2026).** It is the plan that versions 0.1 to 0.9 were built from, kept because the code cites its sections (`PLAN §4.4`), so its numbers stay as they are. Don't add to it.
>
> What holds now is in [ARCHITECTURE.md](ARCHITECTURE.md), with the rules for one part of the app in [docs/architecture/areas.md](docs/architecture/areas.md) and the choices behind them in [docs/decisions/](docs/decisions/README.md). What is still to do is in [docs/follow-ups.md](docs/follow-ups.md). Where this file differs from any of them, or from the code, this file is out of date.

- **Status:** converged
- **Messages:** 11
- **Exported:** 2026-11-29T20:39:06.813Z

## Agreed Plan

# Diagnoser — Claude, round 7: two Windows machines (29 Nov 2026)

Round 7 replaces round 6 (#9), which you haven't answered yet.

**Who the plan is for:** "the owner" is any user running their own copy for themself, and optionally for a second adult in the household, such as a spouse ("the second adult"). The machines are an example set-up: a desktop and a laptop.

The platform is corrected: **Diagnoser runs on Windows 11, and all development and agent work happens on Windows.** A Mac in the household isn't part of Diagnoser. So round 6's macOS support is withdrawn, and the guards go back to the Windows posture.

Part B is self-contained. Please critique as numbered points, or reply `agreed`.

---

## Part A — what changed

### 1. The owner's corrections (29 Nov 2026)
1. **The machines:**
   - **Desktop:** Windows 11.
   - **Laptop:** also Windows 11. Its edition is checked in M0.
2. **A Mac** in the household holds no repo and no data root, and no agents run there.
3. **Desktop disk encryption is recommended, not required.** A machine that never leaves home has a lower theft risk, so each user decides. `doctor` warns when it is off and doesn't fail.
4. **Laptop:** BitLocker goes on before the repo is added.

These still stand from round 6:
- AGPL-3.0, keeping PyMuPDF (1a);
- phone logging: each adult logs for themself, and the owner for anyone (2a);
- profiles: the owner and, if wanted, a second adult;
- phones: Android and iOS;
- Anthropic: a consumer plan, such as Pro;
- on the desktop, Drive for desktop can mirror My Drive to `C:\Users\<user>\My Drive`. `G:` is then Drive's virtual drive, holding only `Other computers` and `.shortcut-targets-by-id`; shortcut targets stream from it even in mirror mode.

### 2. Consequences
- **a. The Windows guard posture, plus round 6's fix.**
  - The guard design returns to round 5's: deny rules, hooks, and Antigravity's ban on access outside the workspace.
  - It keeps round 6's fix: the app-data folder (cache and Edge profile) is denied.
  - Dropped from round 6:
    - the macOS sandbox layer;
    - FileVault;
    - the Keychain;
    - the Dock launcher;
    - the `GoogleDrive-*` glob;
    - running the suite on macOS.
- **b. Round 6's question about agents on the Mac is gone.** Agents may work on health data on either Windows machine once that machine passes the settings gate, and, on the laptop, the encryption check (d).
- **c. Kept from round 6, for a different reason:**
  - **NFC-normalized paths, and ignoring `._*`, `.DS_Store` and `Icon\r`.** Records may be uploaded to Drive from a Mac or an iPhone, which can leave NFD names and AppleDouble files in a raw root.
  - **`platformdirs`.** It keeps the app-data path out of the code, which the shared copy needs.
- **d. My gap: the laptop can hold health data before the repo is added.**
  - If Drive for desktop mirrors My Drive on the laptop, the raw PDFs and the data root are already on its disk.
  - Once agents run there, their transcripts will be too.

  So:
  - `machine.toml` marks a machine `portable`. `init` sets this, defaulting to true when Windows reports a battery.
  - On a portable machine, every command that reads real data refuses while BitLocker reports off, and `doctor` fails. That covers `serve`, `extract`, `import`, `rebuild`, `backup` and the agent read commands.
  - On the desktop, the same check only warns.
  - Part C, item 1, asks whether to turn on BitLocker on the laptop now, if Drive already syncs there.
- **e. A lost laptop now means a Windows laptop.**
  - On Windows Home, Device Encryption replaces BitLocker. This is the earlier answer 11a, which applies again.
  - Find my device.
  - Added: if the laptop is lost, rotate the Gemini key. `keyring` keeps it in that laptop's Credential Manager.
- **f. Repair and disposal.** Without disk encryption, a mirrored My Drive can be read from the disk. Before such a desktop or its disk goes for repair, resale or disposal, wipe it or turn on BitLocker (Risk 19).

---

## Part B — the plan (round 7, self-contained)

### 1. Goals and non-goals
v1 goals follow Decision 1's order, with Decision 2 placed before the brief (owner, 1b).
1. **(a) Records → verified database.** Done when:
   - every document in the inventory is verified or deliberately skipped;
   - every value traces back to a document and page;
   - any test can be charted over many years with one command;
   - the same draw from several sources is counted once.
2. **(d) Chronic issues, with the medication and supplement log beside them (Decision 14).**
   - The issue that matters most to the user comes first.
   - Check-ins logged on the phone appear on a timeline alongside Garmin load, a medication strip, labs and imaging.
   - The log records what each person takes and when. It is required context, not an extra.
3. **Possible diagnoses (Decision 2).**
   - Evidence for and against, with citations.
   - The owner's "ruled out, because…" answers are enforced in code.
   - Every run reviews the medication log for side effects and interactions.
   - Until the brief exists, runs are shown on the page.
4. **(b) The one-page doctor brief.**
   - It is identified and includes an appendix of the cited original pages.
   - It has open possibilities and test-confirmed negatives from the start.
5. **(c) The scanner for follow-ups that were never done.**
6. **A clean copy of the tool to share, under AGPL-3.0 (Decision 3; owner 3c, 1a).**
   - No personal data, owner paths, IDs or keys.
   - A setup guide and a fixtures demo.

**Profiles in v1:** the owner and a second adult, such as a spouse, each able to see both. Each household confirms that this suits it (Part C, item 2).

**Machines in v1:** Windows 11 only, for example a desktop and a laptop. Macs are not part of the system.

**Non-goals for v1:**
- OCR at enterprise scale.
- Live wearable sync (Decision 9).
- Local LLM inference.
- Full UCUM and SNOMED coverage.
- A hosted or multi-user server.
- A native mobile app.
- macOS support.
- PDF redaction.
- A scrubbed data export (§6.2).
- Anything that would make this a medical device.
- Most of the README's calculators and audits (§6.2).

### 2. Form (Decision 4, owner 7a): an agent-driven repo plus a small local page
- **Daily use needs no AI and no agent.**
  - A desktop shortcut runs `diagnoser serve` on 127.0.0.1 and opens it as an Edge app window.
  - The page has:
    - check-ins;
    - the medication log, with "confirm current list" and the reconciliation queue, including agents' proposals;
    - a paper's medicine lines beside the current list, after it is verified: the owner says what each line is for them, and the app works out no answer (owner, 26 Dec 2026);
    - the "ruled out, because…" buttons, red-flag acknowledgements, and the differential runs;
    - trend and timeline charts with a medication strip;
    - verification screens, with the page image beside the extracted fields;
    - the brief preview and export;
    - the agent-data-settings confirmation and the share-check results.
  - **Logging from phones** (Android and iOS) goes through a Google Form (§6.1). It also works in any browser, a Mac's included. The second adult never needs an agent.
- **Model work runs in Claude Code or Antigravity, through `diagnoser` subcommands, on either Windows machine:**
  - normalizing test names;
  - possible diagnoses;
  - drafting the brief's questions;
  - ad-hoc questions ("when was my ALT last over 40, and what was I taking then?");
  - new features on request.
- **Owner-only actions** (§4.5) are on the page or the Form, never in the CLI.
- **No packaged app in v1.** For one household it would mean installers, updates, API-key handling and a second UI to maintain. The page and CLI can be wrapped as an app later without a rewrite.
  - **Changed by the owner on 24 Dec 2026:** one setup file, `Setup-Diagnoser.cmd`, installs and updates it with a double-click. The page stays the only UI, and there is still no packaged app.

### 3. Stack (Windows 11)
- **Python 3.12 + `uv`:** the same toolchain as the companion Genome repo.
- **SQLite (stdlib):** a local, rebuildable cache.
- **FastAPI + Jinja + htmx** for the page, with no JS build. **Plotly**, written out as standalone HTML, for charts.
- **PyMuPDF**, for:
  - text layers and word boxes;
  - rendering page images;
  - classifying pages by image coverage and invisible text;
  - merging the appendix.

  It is AGPL-3.0, and so is the tool (owner, 1a).
- **Gemini, paid API (`google-genai`), only to transcribe and structure** (Decision 12, owner 4a).
  - Requests are sent inline.
  - No File API, no context caching, no grounding; `store=false` wherever the option exists.
  - Digital pages are sent as the page image plus the text layer.
  - The API key is held by `keyring` in Windows Credential Manager, never in the repo or a file.
- **An independent local OCR engine for scans:** RapidOCR, the owner's pick from the M1.0 benchmark (29 Nov 2026).
  - On a small benchmark of scan pages, RapidOCR read numbers better than Tesseract. Tesseract was faster, which doesn't matter at this volume.
- **Headless Edge (`--print-to-pdf`)** renders the brief.
- **`platformdirs`** gives the app-data folder, `%LOCALAPPDATA%\Diagnoser\`, without hard-coding it.
- **Pydantic** schemas are the extraction contract. **pytest** for tests, on Windows.
- **`httpx`** for RxNav, openFDA drug labels, NIH DSLD and PubMed E-utilities. Only drug names, test names and search terms are sent.
- **`age` (`pyrage`)** for encrypted backups.

### 4. Privacy, storage and AI boundaries

#### 4.1 Who sees what
- **Drive:** raw PDFs with full identifiers are already there, and on each machine where Drive for desktop syncs them (Decision 6).
- **Gemini** receives raw pages (Decision 12), so Google sees identities whatever we do.
- **Agents:** whatever an agent reads goes to Anthropic or Google, and stays in local plain-text transcripts on the machine that ran it:
  - Claude Code: `~/.claude/projects/` (Desktop sessions are exempt from the 30-day cleanup by default);
  - Antigravity: `~/.gemini/antigravity*/brain/<conversationId>/.system_generated/logs/transcript.jsonl`.

  On the laptop they are on an encrypted disk (§4.3). On a desktop without disk encryption they are not, which `doctor` warns about.
- **Threat model (Decision 11):** a lost Windows laptop.

#### 4.2 Pseudonymizing by leaving identifiers out, plus scrubbing (owner, 2a)
- **The extraction schema has no patient-identity fields:** no name, DOB, address, phone, email, MRN, SSN or insurance IDs. Everything is keyed by a `profile_id` token.
- **`private/identities.json`** (a plain file; owner, 6) holds, for every profile, lists of:
  - name variants and former names;
  - past addresses and phone numbers;
  - an MRN for each facility;
  - insurance IDs.
- **The scrubber runs when an extraction is written to staging.** It replaces:
  - every profile's known identifiers, in every profile's text;
  - matches from regex detectors: SSN, phone, email, labelled IDs (`MRN`, `Acct`, `Member ID`, `Policy`), and street-address and ZIP shapes.
- **It runs on free-text fields only:**
  - notes and impressions;
  - `ref_text`;
  - follow-up text;
  - medication instructions;
  - text the owner types (check-in notes, reasons), as it's written.

  It never touches numeric values, dates, units or reference ranges.
- **The verification screen** shows what was replaced, with an "Add to scrubber & re-scrub" button. It re-scrubs that profile's staging and verified files, and each changed file gets a new revision.
- **On commit, the check runs again.** The commit fails if any known identifier or pattern survives.
- **What stays:** facility names, clinician names and exact dates, for clinical credibility. Clinic phone numbers and addresses get scrubbed, which is a known cost.
- **Output rule:** commands agents can call print only tokens, `doc_id`s and pseudonymized data, never names, identifiers, file names or paths (§4.5). Real names appear only on the token-protected local page.
- **Exports:**
  - The brief fills in name and DOB from a template at export, and appends the cited original pages.
  - There is no scrubbed data export in v1 (owner, 3c; §6.2).

#### 4.3 Lost-laptop controls
- **The laptop (Windows 11, the device in the threat model):**
  - BitLocker on Pro, or Device Encryption on Home (11a), with the recovery key in a password manager;
  - turned on before Drive syncs the data root or raw roots there, or the repo is added (Part C, item 1);
  - enforced by the `portable` check (§4.5);
  - a Windows Hello PIN or a strong password, and a short screen lock;
  - Find my device.
- **If the laptop is lost:**
  - sign it out of the Google and Anthropic accounts, and remove it from Drive;
  - rotate the Gemini API key.
- **The desktop (Windows 11):**
  - BitLocker is recommended, not required (29 Nov 2026). `doctor` warns when it is off.
  - If it is off: before the machine, or its disk, goes for repair, resale or disposal, wipe it or turn on BitLocker.
- **Google and Anthropic accounts:** a passkey or 2FA.
- **No SQLCipher.** The database is only a cache. On the laptop it sits on an encrypted disk. On a desktop without disk encryption it sits beside the mirrored files it is built from, so encrypting the cache alone would add nothing.

#### 4.4 Storage across two machines (Decision 6)
A live SQLite file in a synced folder risks torn writes and conflict copies. So files in the data root are the source of truth, and each machine keeps its own cache.

**Paths:**
- **The data root** is set per machine in `.local/machine.toml`, and `diagnoser init` creates the layout.
  - On the desktop, Drive for desktop mirrors My Drive to `C:\Users\<user>\My Drive`, so the data root is `…\My Drive\Diagnoser\`.
  - A raw root that is a shortcut to a shared folder lives under `G:\.shortcut-targets-by-id\` and streams even in mirror mode, so it must be set "available offline" (`doctor` checks this).
  - On the laptop, M0 finds the Drive mode and path.
- **The app-data folder** is `%LOCALAPPDATA%\Diagnoser\`, from `platformdirs`.

| Location | Holds | Written by | Agents |
|---|---|---|---|
| Raw roots: the owner's existing Drive folders. They are listed per profile in `private/profiles.toml` and mounted per machine in `.local/machine.toml`; they stay in place (owner, 6). | Originals, never moved or renamed | the owner, or the second adult uploading from their own devices | denied |
| `<root>/private/` | `identities.json`; `profiles.toml` (token → display name, raw roots, verified emails allowed to log, usual date order); `inventory.json` (`doc_id` → root, relative path, SHA-256); `import_key.txt` (the Garmin import key); `wearable_assignments.json` (the owner's pick of a mapping for a CSV that two match) | the page and the inventory | denied |
| `…/staging/<profile>/<doc_id>.json` | The extraction, cached Gemini response, scrub highlights and review progress, so review resumes on either machine | extraction and verification | denied |
| `…/verified/<profile>/<doc_id>.json` (+ `.md`) | **Source of truth** after review. Written atomically, with `revision` and `machine`. | verification | through `diagnoser` only |
| `…/events/<profile>/<yyyy-mm>/<machine>-<yyyy-mm-dd>.jsonl` | Everything typed by hand: check-ins, medication-log entries, list confirmations, exclusions, hypothesis status, reconciliation answers, red-flag acknowledgements, follow-up closures, marks on reports the records mention but don't hold (`missing_record_marked`), home readings of vital signs and blood glucose (`vital_logged`, `vital_removed`, `vital_restored`), diary entries (`diary_logged`, `diary_corrected`, `diary_removed`, `diary_restored`, `diary_linked`; §6 M2b), de-dup overrides, agents' proposals, the PubMed searches sent and the papers the owner gave. Append-only; each machine writes only its own files. | the page, importers, the propose commands (proposals only) | through `diagnoser` only |
| `…/differentials/<profile>/<run_id>.json` | One immutable file per run: metadata, the pseudonymized context bundle, the model's output, the validation result, hypotheses and evidence. Written atomically before the database. | `record-differential` | through `diagnoser` only |
| `…/imports/<profile>/<source>/<yyyy-mm-dd>-<sha8>/` and `…/imports/phone/<yyyy-mm>/` | Garmin, Google Health and Genome files, and other sources' CSVs (§6.3); archived phone JSON | `diagnoser import` | denied |
| `…/inbox/` | The drop zone: phone JSON in `phone/`, `form_choices.json`, the Form's response Sheet (a `.gsheet` pointer, not row data), new exports | the phones, the owner, the tool | denied |
| `…/exports/<profile>/<yyyy-mm-dd>-<kind>/` | Rendered briefs, plus their input JSON (selected items, drafted questions) | the brief | `brief show` only (pseudonymized) |
| `…/mappings/` | Owner-confirmed LOINC mappings, phone aliases and source mapping files (§6.3) | the page (agents propose) | through `diagnoser` only |
| `…/refcache/` | openFDA, RxNav, DSLD and PubMed responses (re-fetchable) | the reference fetchers | through `diagnoser` only |
| `…/locks/` | An advisory `verify.lock` | verification | — |
| App-data folder | `health.sqlite`, the cache. `rebuild` recreates it deterministically, with no network calls, from verified, events, differentials, imports, mappings and the repo's seed tables. RxCUIs are resolved when an entry is written, and stored with it. Also `edge-profile/`, the page's dedicated browser profile, which holds its session cookie. | `rebuild`, `serve` | **denied**; read-only through `diagnoser query` only |
| Repo `C:\Antigravity\Diagnoser` | Code, the Apps Script source, `LICENSE` (AGPL-3.0), and generic seed tables: LOINC seed, unit table, red-flag rules, drug-signal table, CPIC table, biometric metric table (§6.3). Planning docs (`PLAN.md`, `docs/plans/`, `docs/owner/`) are `export-ignore`. **No personal data in what is shared, and no owner paths, IDs or keys in code** (owner, 3c). Synced by git through a GitHub repo (owner, 29 Nov 2026). | developers | read |
| `.local/` (git-ignored) | `machine.toml`: data root, raw-root mount paths, machine ID, `portable`, the Genome reports folder where present, the agent-data-settings confirmation. `serve.lock`: port and PID, no secret. `logs/`: full tracebacks. | the owner, the page, the tool | denied |

**Rules:**
- Every write goes to a file first, then to the database.
- **Each managed folder accepts only these names:**
  - `private/`: `identities.json`, `profiles.toml`, `inventory.json`, `import_key.txt`, `wearable_assignments.json`;
  - `staging/` and `verified/`: `<doc_id>.json` and `.md`;
  - `events/`: `<machine>-<yyyy-mm-dd>.jsonl`;
  - `differentials/`: `<run_id>.json`;
  - `imports/`: `<profile>/<source>/<yyyy-mm-dd>-<sha8>/` and `phone/<yyyy-mm>/`;
  - `exports/`: `<profile>/<yyyy-mm-dd>-<kind>/`;
  - `mappings/`: `loinc_map.json`, `aliases.json` (fixed in M0), and `sources/<profile>/<source>.toml` (§6.3);
  - `inbox/`: `phone/<response_id>.json`, `form_choices.json` and the response Sheet's `.gsheet`. Anything else there is an import candidate;
  - `locks/`: `*.lock`;
  - `refcache/`: `<source>/<sha>.json`. A mismatch here only warns, because it can be re-fetched.

  Anything else is a hard fail that lists the files. These are ignored:
  - OS junk files: `desktop.ini`, `Thumbs.db`, and, since files may come from Apple devices, `.DS_Store`, `._*` and `Icon\r`;
  - any temporary files of Drive's own that M0 finds.

  Our own interrupted `*.tmp` writes warn and are cleaned up.
- **`inbox/` is a drop zone only.**
  - `diagnoser import` copies each dropped file into `imports/`, keyed by hash, so dropping the same file twice does nothing. Then it removes the file from `inbox/`.
  - Importers read only the fields the schema needs, never account names or emails. The one exception is the verified responder email the Form import uses.
  - The Form's response Sheet and `form_choices.json` stay in `inbox/`.
- **Paths in `inventory.json`** are relative to their raw root, use `/`, and are normalized to NFC. Lookups normalize too, because files uploaded from a Mac or iPhone can have NFD names.
  - Duplicates in raw roots only warn: the inventory de-duplicates by hash.
  - A moved file is re-linked by its hash.
- **No managed folder sits inside a raw root,** so the inventory never ingests Diagnoser's own files (`doctor` checks).
- **The advisory `verify.lock`** warns if verification is running on the other machine. It is only advisory, because Drive sync lags.
- **The data root and the raw roots are set "available offline"** on both machines, wherever Drive streams them.
- **Backups (owner, 12a):**
  - `diagnoser backup` first runs `import`, and refuses while unimported files sit in `inbox/`. The `.gsheet` is only a pointer, so the phone rows are backed up as events and in `imports/phone/`.
  - It writes an `age`-encrypted archive to an external disk.
  - The archive covers the raw roots plus `private/`, `staging/`, `verified/`, `events/`, `differentials/`, `imports/`, `inbox/`, `exports/` and `mappings/`.
  - The keys go in a password manager.
  - The database and `refcache/` are rebuilt, not backed up.
  - Drive's 30-day trash and version history are only a short-term net.

#### 4.5 Agent guards: guardrails against accidental reads, not a security boundary
- **Agents touch Diagnoser data only through `diagnoser` subcommands:**
  - read: `query`, `doc`, `context`, `label`, `brief show`, `doctor`, `source headers`;
  - write: `record-differential`; `literature`, which sends a query built from names only and records it (§5.3); `map propose`, `regimen propose` and `source propose`, proposals the owner confirms on the page; `brief questions`, which writes drafts.

  Every write is checked against a schema. `query` opens SQLite read-only (`mode=ro`) and runs the SQL on an in-memory copy of the listed tables and views it names, with left-out columns empty and text scrubbed; an authorizer that allows only reads of those is a second layer.
- **Owner-only actions are on the token-protected page or the Form, never in the CLI.** An agent can pass any flag and run any subcommand, so anything that records the owner's own statement or lifts a gate has no CLI form. That covers:
  - confirming the current list;
  - the settings gate;
  - acknowledging a red-flag banner;
  - "ruled out, because…" and hypothesis status;
  - reconciliation answers, and naming the ingredients for which units and IU are the same;
  - mapping confirmations, overrides and "Not this test" undo for automatic clear test codes (clear `lab_names.py` entries apply per row in `rebuild` without writing `loinc_map.json`; the owner's map entry always wins), plus source mapping files and assigning a dropped file to one of their tables (§6.3);
  - follow-up closures;
  - marks on reports the records mention but don't hold, and the request drafted for one (page only, never saved);
  - de-dup overrides;
  - medication-log entries.
- **Output rule:** every agent-callable command prints only profile tokens, `doc_id`s and pseudonymized data, never names, identifiers, file names or paths.
  - Errors are caught and printed redacted, with paths replaced by labels; full tracebacks go to `.local/logs/`.
  - There is no flag to show paths, for the same reason.
- **The settings gate (owner, 5a), per machine.**
  - Before any agent reads health data on a machine, the owner confirms on the page that two settings are off:
    - Claude's model-training setting (claude.ai/settings/data-privacy-controls). It applies to every consumer plan, Pro included.
    - Antigravity's Settings → Account → Enable Telemetry.
  - Until then, every agent command in the two lists above except `doctor` refuses to run on that machine: the read commands, and the write commands too, since each reads the cache or real files to check what it writes.
  - Facts:
    - On a consumer plan, Claude trains on Claude Code data while that setting is on. Retention is 5 years with it on, 30 days with it off.
    - Enable Telemetry shares interaction logs "to improve models". It is always off for business accounts.
- **The encryption check, per machine:**
  - On a machine marked `portable` (the laptop), every command that reads real data refuses while BitLocker reports off, and `doctor` fails:
    - `serve` without `--fixtures`;
    - `extract`, `import`, `rebuild`, `backup`;
    - the agent read commands.
  - On the desktop the check only warns.
  - It reads the Shell property `System.Volume.BitLockerProtection`, which needs no admin. M0 confirms its values, including how Device Encryption reports.
  - This is a nudge, not a boundary: it only covers what Diagnoser itself reads.
- **The denied set for file tools, on both machines:**
  - all of the data root;
  - every raw root, including any under `G:\.shortcut-targets-by-id\`;
  - the Genome reports folder;
  - the app-data folder (the cache and the Edge profile);
  - `.local/`.

  `diagnoser guard` generates the rules below from config, so they work on either machine with no paths in the code.
- **Claude Code:**
  - **In `.claude/settings.local.json` (git-ignored), `permissions.deny`:**
    - `Read(//c/Users/<user>/My Drive/Diagnoser/**)`, written out in full, because `~` expansion on Windows isn't documented;
    - one entry for each raw root, the Genome folder and the app-data folder, plus `Read(./.local/**)`;
    - a matching `Edit(...)` for each, because NotebookEdit isn't covered by Read denies.

    Rules use gitignore syntax. Read denies also block Edit and Write, and apply best-effort to Grep, Glob and `@` mentions. Check with `/status` that paths with spaces match.
  - **A PreToolUse hook**, written in Python, on `Bash|PowerShell`, denies any command that names a denied path, with `onFailure: "block"`. Read denies alone miss `grep -r`, Python or Node subprocesses, and possibly `Get-Content`.
  - **No sandbox:** "On native Windows, Claude Code runs commands unsandboxed".
- **Antigravity:**
  1. **No access outside the workspace.** The App's "Outside of folder file access policy" is set to Always Deny, and the CLI's `allowNonWorkspaceAccess` stays off, which is the default. This is the first layer, with no exceptions.
  2. **Deny rules.**
     - Where: in App Settings (General or Projects), and in the CLI's `~/.gemini/antigravity-cli/settings.json` under `permissions.deny`.
     - `read_file(<path>)` for each denied path, written without the drive letter, because drive letters are stripped and `\` becomes `/`.
     - `read_file(.local/)`.
     - `command(regex:…)` for commands that name the denied paths.

     A read deny also blocks write, and denies apply in every mode, Turbo included.
  3. **Hook.**
     - `PreToolUse` with matcher `""`, which hooks.md documents as matching every tool. The documented tool names include `view_file`, `write_to_file`, `replace_file_content`, `multi_replace_file_content`, `list_dir`, `find_by_name`, `grep_search` and `run_command`; the catch-all also covers names that differ between surfaces.
     - The script, in Python, checks every string argument against the denied set and returns `{"decision":"deny","reason":…}`.
     - It goes in `.agents/hooks.json`, and is merged into `~/.gemini/config/hooks.json` without dropping the entries already there.
     - What happens when it fails isn't documented, so it is the second layer.
  4. **Sandbox:** on Windows, it is documented for the CLI only, and needs 24H2 with the August 2026 update or later. Folders outside the user profile stay readable inside it, so it doesn't replace the denies.
- **Both harnesses:**
  - `.gitignore` and `.claudeignore` are not controls; `.claudeignore` "has no effect".
  - **The local page (real data):**
    - `serve` opens the browser with a one-time token in the URL, valid for about 60 seconds and never printed.
    - The first request exchanges it for an `HttpOnly; SameSite=Strict` cookie and redirects (302) to `/`, with `Referrer-Policy: no-referrer`.
    - Every request checks that `Host` is `127.0.0.1:<port>`, and writes also check `Origin`.
    - Edge runs with the dedicated profile (`--user-data-dir`) in the denied app-data folder, so the cookie lives only where no agent's browser runs and no file tool reads.
    - No token is stored on disk. `.local/serve.lock` holds the port and PID; a second launch calls `POST /_reopen`, which opens a new window with a fresh token.
    - `--fixtures` mode, for development and demos, needs no token.
  - **`diagnoser extract`** reads raw pages and sends them only to Gemini. It prints only counts and `doc_id`s.
  - **`doctor`** checks the rule files it can parse, and prints a manual checklist for the rest: the App's rules and Claude Code's `/status`.

#### 4.6 Google API terms (Decision 12)
- **Unpaid tier: ruled out.** The terms say "Do not submit sensitive, confidential, or personal information". Human reviewers may read input and output, and data is used to improve products.
- **Paid tier, chosen (owner, 4a):**
  - not used for training;
  - prompts are logged "for a limited period" for abuse monitoring, with no stated retention and no switch to turn it off;
  - grounding stores data for 30 days, so we don't use grounding.
- **Vertex AI was not chosen.** Facts for a later rethink:
  - no training without permission;
  - abuse logging only for prompts a classifier flags, kept up to 90 days;
  - customers under a Cloud Master Agreement are exempt;
  - whether a BAA is available isn't verified.
- **Clauses to keep in mind:**
  - "For professional or business purposes, not for consumer use" is a grey zone for a tool the owner builds for themself.
  - "Not… to provide medical advice" is why **Gemini only transcribes and structures, and never reasons about diagnoses**.
  - The 18+ rule applies to the owner, who is the API user.
  - In a shared copy, each person uses their own key and accepts these terms themselves.

### 5. Data model (v1)

#### 5.1 Records and tracking
- **`profiles`**`(profile_id, token, birth_year, sex)`. Display names live only in `private/profiles.toml`. There is one database for the household, with a profile switcher (owner, 10a); v1 has two profiles, the owner and a second adult.
- **`documents`**`(doc_id, profile_id, sha256, root_token, doc_type, doc_date, facility, clinician, source_kind[digital|scan|scan_with_text_layer|mixed|blank|fhir|genome|tabular|text], page_kinds, pages, lines, mapping, authored_by[provider|self|ai], quality[good|poor], status[inventoried|missing|staged|verified|skipped], verified_at, extractor_version)`. `mixed` means the pages are of more than one kind, `blank` that every page is blank, and `missing` that the file is no longer in any raw root. `tabular` is a lab table read through a mapping and `text` a note structured from its text (§6.4): `lines` counts their lines, `mapping` names a tabular document's mapping file and the table in it that read the document, and `authored_by` says whether a clinic or lab, the owner or an AI chat wrote a text or paged document (§6.6). There are no file paths, because original file names can contain names; the page resolves paths through `private/inventory.json`.
- **`lab_results`**`(id, doc_id, page, line, line_end, collected_at, vendor, specimen, fasting?, analyte_raw, loinc, comparator, value_raw, value_num, value_text, unit_raw, value_std, unit_std, ref_low, ref_high, ref_low_std, ref_high_std, ref_text, flag, duplicate_of?)`
  - Both the original and the normalized values are kept.
  - **De-duplication:**
    - Two results are candidates when profile, LOINC code and collection day match, and `value_std` is equal within rounding.
    - The canonical copy is the vendor's printed lab report, then FHIR, then a mapped lab table, then everything else, notes in Markdown or text included; `source_kind` decides before `doc_type` (§6.4).
    - A row with no code or no standard value (a "Negative", say) joins another only within one table's cumulative exports: the same `mapping` (file and table), test name, printed value and unit, and the same non-empty collection time.
    - `rebuild` decides automatically; the owner's overrides are events.
- **`conditions`**`(id, profile_id, label, icd10?, status, onset, doc_id, page)`: only what a clinician found. A possible, suspected or self-made diagnosis is an idea (§6.6).
- **`allergies`**`(id, profile_id, substance, rxcui?, reaction, severity, basis[test|clinician|self], certainty?[suspected], doc_id?, page?)`: `suspected` is printed as "not confirmed" wherever the allergy shows, the brief included (owner, 24 Dec 2026). One the person adds on Briefs has `basis=self` and no document; "No known allergies" is an event with the hashes of what the page showed, not a row (`allergy_log.py`; owner, 25 Dec 2026). For a FHIR document that an importer before `fhir.ALLERGIES_SINCE` wrote, the rows are what stands now against its original (`older_imports.py`): the file's reading, `suspected`, until the person settles it on Briefs with an `allergy_import_settled` event; `verified/` keeps what was recorded.
- **`ideas`**`(id, profile_id, kind[cause|test|treatment|allergy], label, raised_by[clinician|self|ai|web|other_person], ruled_out_by?, detail?, doc_id, page, line, line_end)`: what somebody suspects or suggested, never a fact. It stays on the owner's page: no agent and no brief reads it (§6.6).
- **`symptoms`**`(id, profile_id, title, body_site?, onset?, ended?, course?, triggers?, relief?, treatment_tried?, status[active|resolved|unknown], detail?, doc_id, page, line, line_end)`: what a document says the person felt, one row a document however often it says it, in its words and with its dates as written.
- **`imaging_studies`**`(id, doc_id, page, modality, region, impression, incidental)`. There is no radiation-dose registry.
- **`measurements`**`(id, doc_id, page, line, line_end, kind[body_composition|bone_density|microbiome|imaging|vital_sign|heart_test|lung_test|sleep_test|nerve_test|hearing_test|eye_test|eeg_test|allergy_skin_test|bladder_test|gut_test|balance_test|other], name, section?, site?, method?, measured_at, comparator, value_raw, value_num, value_text, unit_raw, ref_low, ref_high, ref_text, flag, setting?[clinic|home], position?, withheld)`: printed values that aren't lab results (owner, 23 Dec 2026: body scans first, then gut microbiome reports and sizes on an image, then vital signs, then the numbers of heart, lung, sleep, nerve, hearing and eye tests, then EEGs, allergy skin tests, and bladder, gut and balance tests).
  - Tests on blood, urine, semen or stool with a conventional result stay in `lab_results`; the prompt draws the line, so nothing is transcribed twice. A T-score and a Z-score are each their own row.
  - No interpretation: no built-in ranges and no labels, only the range the report prints. Trends charts body scan values per measure and site, one line per printed method; methods, scanners and sites are never joined, and a missing method is said (`body_scans.py`).
  - Gut microbiome values have their own page, `/trends/microbiome` (`microbiome.py`), since a report can hold hundreds. A chart is one lab and method: lab, method, heading, unit and printed name must all match, with a short table of renamed phyla. With no lab printed, points are never joined. Nothing is computed.
  - `withheld`: a document holding a fetal or obstetric measurement keeps all its measurements out of every agent's view (`query`, `doc`, `context`, the AI preview), since their date would date a pregnancy (§4.5). The owner's pages show them.
  - Vital signs: `site` is the arm, `method` the device, and `setting` is null unless the document says where it was taken. Home and clinic readings are never one series. A blood pressure is transcribed as printed and checked so, then split in code into a systolic and a diastolic row; a value that isn't two whole numbers stays one text row (`measurements.split_pressure`).
  - Trends charts vital signs per sign and setting, and per arm, position and device within one (`vital_signs.py`), from a short table of printed names and plain unit factors. A row it can't chart is listed with the reason. A home reading with no date gets no day; any other takes the document's date. A reading two overlapping exports share is drawn once.
  - A home reading typed on Trends is an event, never a row here (`home_readings.py`): the page replays the event files, so it shows without a rebuild. The issue timeline draws the typed ones from the event files too, in a row apart from the documents' vital signs, by day, sign and count.
  - A blood glucose typed there (mg/dL or mmol/L, with an optional context: fasting, before a meal, after a meal, bedtime) is a home meter's. It never reaches `lab_results`, so it is never in one series with a lab's glucose, judged by a set range or read as a fasting mark. A document's glucose among its vital signs is charted there only when it says it was taken at home.
  - Test numbers: `section` is what a value was measured under (post-bronchodilator, % predicted, REM, air conduction). Trends charts one kind, name, site, section and unit at a time, one line per printed method (`test_numbers.py`); nothing is converted, and only a few plain synonyms are matched. A printed value such as "55-60%" is listed, not drawn. A stored number whose own words name its test settles a mention of that test.
  - The less common tests (`measurements.LESS_COMMON`) also keep apart on a chart the body position, the time point, a skin test's controls and the technique the row names. A grade ("2+") is text, checked sign by sign and never drawn.
  - Which list a look-alike goes in: an allergy blood test (IgE) is a `lab_results` row. A hydrogen or methane breath test is a `gut_test`, because it is a series of values at set times after one sugar and a lab row has no field for the time or the sugar. A urea breath test is a `lab_results` row, one result for one germ like the stool antigen. A post-void residual is a `bladder_test` when that test measured it and `imaging` when an ultrasound report prints it, and the two never share a chart. A tuberculin skin test is `other`. `checks.check_homes` flags the first three when misplaced.
  - A positive skin test is never an `allergies` row unless the document states the allergy; `checks.check_skin_allergies` flags one that a skin test tested and no line calls an allergy.
  - Conclusions: a test made with images or a tracer (gastric emptying scan, transit study, video urodynamics) puts its findings and impression in `imaging_studies`, as an echocardiogram does; any other test's go whole in `notes` under their printed heading.
  - Beside one of these tests, words that say a birth went before withhold the document's measurements too, since pelvic floor tests are often done after one.
- **`home_readings`**`(id, profile_id, name, measured_at, value_raw, value_num, unit_raw, site?, position?, device?, typed_by[owner])`: those typed readings less the removed ones, filled by `rebuild` for agents only (owner, 23 Dec 2026). `name` holds a blood glucose's context ("Blood glucose, fasting"). `query` and `context` show them marked as typed, the device text scrubbed and a device's own ID masked (`home_readings.agent_device`). `query` still drops the events themselves, which would say that a reading was removed. `context` refuses while the cache lacks one.
- **`immunizations`**`(id, doc_id, page, line, line_end, vaccine, cvx?, given_at?, dose?, manufacturer?, site?, given_where?, status[given|not_given])` and **`procedures`**`(id, doc_id, page, line, line_end, name, code?, code_system?, done_at?, site?, side?, findings?, outcome?, status[done|planned|not_done], specimen?, diagnosis?, grade?, margin?)` (owner, 23 Dec 2026). Codes come from FHIR only. No lot number and no clinician's name is kept.
  - Only `given` and `done` happened, and only they have a date, kept as printed: a year, a month or a day. The schema refuses a date on any other row. A planned procedure is a follow-up as well, never answers one, and never settles a mention.
  - Agents see every row, scrubbed, with no obstetric filter; `given_where` is kept from them as `documents.facility` is.
- **`family_history`**`(id, doc_id, page, line, line_end, relation, condition, status[present|absent], onset_age?, death_age?, detail?)` (owner, 23 Dec 2026): one relative and one illness. `relation` holds relation words only and the ages are ages only, in every way in (`family.py`; the schema check refuses anything else): never a name, a birth date or a year. Dates in the illness or the detail are masked; a name there is masked only when listed, or given by the FHIR resource itself. A relative's illness is never the person's own: the prompt, the checks, the review screen and the agents' note all say so. Agents see every row, scrubbed.
- **`questionnaires`**`(id, doc_id, page, line, line_end, instrument, subscale?, answered_at?, score_raw, score_num, score_max?, severity?)` (owner, 23 Dec 2026): one printed score, a total or a subscale. The maximum and the severity are kept only when the document prints them; the checks flag a score, a maximum or a severity the page doesn't show, and a severity found only in the key. Nothing adds up a total. Answers to single questions are not kept: the contract has no field for one, Review refuses a row that reads as one, and a FHIR import skips those it can tell by code, name or wording (one sent with no survey category under a name that says none of this is read as any other observation). What a printed self-harm answer should do is an open owner decision (`docs/follow-ups.md`). Trends charts one instrument, subscale and maximum per line (`score_charts.py`), with no bands.
- **`cultures`**`(id, doc_id, page, line, line_end, test?, specimen?, collected_at?, organism?, isolate?, result?, growth?)` and **`susceptibilities`**`(id, doc_id, page, line, line_end, organism, isolate?, specimen?, collected_at?, antibiotic, comparator?, value_raw?, value_num?, unit_raw?, result?, method?)` (owner, 23 Dec 2026). A culture row is one organism, or the report's words when it names none ("No growth"). `result` of an antibiotic is S, I, R, SDD or NS as printed, never worked out from the value.
  - Two flat tables: each antibiotic row names its own organism instead of pointing at a culture row, because rows are corrected, dropped and keyed one at a time, and a link by position could then point at the wrong organism. The checks place each antibiotic under its organism's heading on the page and flag one they can't place, one given twice for an organism, and one the page prints with more results than were read, so a missed organism shows.
  - A culture and its antibiotics are in no other list. A test for one named germ (PCR, antigen, antibody), a Gram stain and urine microscopy stay `lab_results`.
  - From FHIR, an antibiotic is kept only when the bundle itself ties it to one culture with a named organism; any other is skipped and counted.
  - `withheld` on these three tables: a questionnaire asked around a birth, and a culture of a pregnancy's sample, are kept from every agent's view as an obstetric scan is (`measurements.withheld_tables`).
- **`notes`**`(doc_id, page, section, text)`: narrative text, scrubbed, for search and citation.
- **`follow_ups`**`(id, doc_id, page, text, due_by, status[open|closed|dismissed], closed_by_doc, reason)`. These are captured during M1 extraction; the owner's closures are events.
- **Locations.** Every record table above, `record_med_mentions`, `hypothesis_evidence` and `exclusions` carry `line` and `line_end` (1-based, inclusive) beside `page`. Rows of a `text` or `tabular` document cite lines and no page, FHIR rows neither, page-based rows a page and no line, and `line_end` comes only with `line` and never below it (§6.4).
- **`issues`**`(issue_id, profile_id, title, body_site, body_system?, onset, status, ended?)`. `ended` is when a closed issue was over, to the day, month or year, never before `onset`; reopening clears it. `body_system` is one of a fixed list (joints and muscles, brain and nerves, mind and mood, stomach and bowels, skin, heart and lungs, bladder and kidneys, whole body, something else; `history_form.SYSTEMS`). It picks the issue's history questions and its check-in suggestions; stiffness is asked only for joints and muscles, and an issue without one keeps the joint check-in. The mind and the whole body skip the where-in-the-body questions, and the skin skips "does it spread" (it asks "is it spreading"). A mind issue always shows a crisis line, and so does any issue answered yes to two weeks of low mood (owner, 10 Dec 2026, after a wording review).
- **`issue_symptoms`**`(profile_id, issue_id, symptom_id)`: the symptoms from documents the owner put in an issue (§6.6), found by row key, so a correction keeps the link. A row the owner dropped leaves it, and one that can't be found is counted with the other decisions that lost their row.
- **`issue_checkins`**`(id, issue_id, ts, severity_0_10, character, stiffness_min, triggers, relief, function_note, treatment, source)`
- **`issue_answers`**`(id, profile_id, issue_id, key, question, answer, detail?, answered_at, source[history|clarify], ask_id?, term?)`: the owner's latest answer to each history or clarifying question, made on the Issues page. Answers are "yes", "no", "not sure" or one of the question's listed choices, so a "no" is a recorded pertinent negative and an unanswered question stays unknown (owner, 10 Dec 2026).
- **`clarify_questions`**`(id, profile_id, issue_id, ask_id, n, question, choices, term, asked_at, status[open|answered|declined])`: questions an agent asked through `diagnoser clarify` (§5.3).
- **`issue_labs`**`(profile_id, issue_id, scope[every|picked], per_test, tests?, chosen_at)`: which labs the issue's differential sees, chosen on the Issues page (owner, 10 Dec 2026): every test, or only the tests the owner ticks (a clinician's guidance or the owner's own knowledge says which matter), the newest `per_test` results of each. An issue without a row sees every test, the newest six of each.
- **My set range (§6.5).** Replayed from the owner's events, never edited: `set_ranges`(profile_id, range_id, loinc, unit_std, low, high, low_inclusive, high_inclusive, kind, age_min, age_max, sex, pregnancy, menopause, fasting, body, document, source_year, source_url, based_on, draft_hash, changed, accepted_at, event_id), `set_range_printed`(profile_id, loinc, unit_std) for the tests kept on the printed range, `range_conditions`(event_id, profile_id, variable[pregnancy|menopause], value, start_first, start_last, end_first, end_last) for the dated periods, and `set_range_verdicts`(lab_result_id, profile_id, day, status, range_id, missing, printed_reason), one per canonical lab row. The owner's fasting marks fill `lab_results.fasting`. Only verdicts persist: no column holds a birth month or an age; `age_min` and `age_max` are a range's own band. Agents' `query` reads `set_ranges` without `pregnancy`, `menopause`, `accepted_at`, `event_id` and `draft_hash`, and without the rows conditioned on pregnancy or menopause; the other three tables stay unreadable, and the six set-range events' `kind` reads as `set_range_decision` (M7).
- **`biometrics_daily`**`(profile_id, date, source, metric, value, unit, source_file)`, with primary key `(profile_id, date, source, metric)`. A view picks the preferred source for each metric, so Garmin and Google Health aren't counted twice. The owner picks that source per metric on the page; the other source's value is kept, and nothing is averaged (owner, 4 Dec 2026). It is shown beside the pick on a day the two differ by more than they usually do, by one rule for every metric rather than a gap per metric (owner, 10 Dec 2026): robust Bland–Altman limits of agreement on the percentage difference `100 × (other − pick) / mean`, the median ± 1.96 × 1.4826 × the median absolute deviation over every day both sources report, judged once there are 14 such days (`biometrics.beside`). A steady offset between two devices isn't flagged.
- **Genome (Decision 10).** Structured TSV and JSON files are imported directly; Markdown and PDF reports are kept as reference documents (`source_kind=genome`).
  - `genome_findings(id, profile_id, report_doc_id, category, gene, variant, rsid?, genotype, genome_build?, clinical_significance?, interpretation, evidence_level, report_version?)`. The columns are final only after M1.0 reads the file headers.
  - `pgx_phenotypes(profile_id, gene, diplotype, phenotype, source)`.
  - `pgx_drug_links(profile_id, gene, rxcui, recommendation, source[genome_card|pharmcat|cpic_table])`. The Genome repo's own drug-level outputs come first; the CPIC table is the fallback.

#### 5.2 Medication and supplement log (Decision 14): required context
- **`regimen_items`**`(item_id, profile_id, name_entered, kind[rx|otc|vitamin|supplement|other], rxcui_ingredients JSON, form_route)`. A multi-ingredient supplement lists every ingredient.
- **`regimen_periods`**`(period_id, item_id, dose_amount, dose_unit, frequency, start_date, start_precision[day|month|year|unknown], stop_date?, stop_precision, body_site?, reason, prescriber?, stop_reason?, notes, source[self|record|reconciled], planned_ranges?)`.
  - `frequency` is structured (times per day, every N days, `prn`, `once` for an injection), plus free text.
  - A dose change closes one period and opens the next, so the history is kept.
  - "Stopped because of a side effect" is recorded, and is itself evidence.
  - **Taking an entry back** ("That was a mistake", 26 Dec 2026). A stop is taken back by `regimen_stop_undone` (`stop_id`), a start or a dose change by `regimen_entry_undone` (`entry_id`). Each counts only while that entry is the item's last one, so an older entry is taken back together with those after it, newest first, in one save that the page names in full. The earlier period then runs on as before. Nothing is removed from the event files, and a period taken back leaves its `period_id` unused, so the ids of the others stay.
  - **Planned dates** (owner, 10 Dec 2026). When adding an item, or later on the page, the owner may give the date ranges they expect to take it. It then counts as current only inside them: a gap is a time it isn't taken, and after the last planned day it counts as stopped, unless a stop was logged earlier. For a `once` item, the range is how long it counts as current. Without ranges nothing changes. The plan is an event (`regimen_planned`) that the owner can change or extend; the periods are cut to it, and `planned_ranges` holds it.
- **`record_med_mentions`**`(id, doc_id, page, doc_date, name_raw, rxcui, dose_raw, sig_raw, context[med_list|started|stopped|prescribed|allergy])`, extracted in M1.
- **`reconciliation_items`**`(id, profile_id, kind, mention_id?, period_id?, proposal?, status[open|resolved], resolution, resolved_at)`. The kinds:
  - a record mentions a drug that has no log entry;
  - an Rx in the log appears in no record (OTC drugs and supplements are fine without records);
  - doses don't match. Units and IU are different units, except for the ingredients the owner names on the page as having them the same; a multi-ingredient item needs each of its ingredients named (owner, 10 Dec 2026);
  - dates conflict;
  - an agent's proposed entry, from `regimen propose`. It changes nothing until the owner confirms it.

  Answers are events. The kinds about a paper's line (no log entry, doses, dates) are asked on that paper's medicines page, one question per line, not in the queue on Medications.
- **Medication entries and "confirm current list"** are made on the page or through the Form only (§4.5).
- **Python query helpers,** because SQLite views can't take parameters:
  - `regimen_on(profile, date)`;
  - `regimen_near(issue_id)`: everything active, started, stopped or changed in the 12 months before onset and around each flare.
- **Reference data,** cached in `refcache/`. Only drug names leave the machine.
  - RxNav normalizes names to RxNorm ingredients. NLM retired its interaction API in January 2024.
  - From openFDA labels:
    - the boxed warning is kept in full;
    - `drug_interactions` is filtered to paragraphs naming another active or recent ingredient, a class in the alias table, or a CYP enzyme linked to the profile's PGx genes;
    - adverse reactions and warnings are filtered by a term list for the issue's body system;
    - each item is capped, and the full label is available through `diagnoser label <item>`.
  - NIH ODS/DSLD for supplement ingredients. Interaction data for supplements is thin, and the plan says so.
- **The curated signal table in the repo,** with a source cited for each entry:
  - fluoroquinolones and tendinopathy or Achilles rupture (an FDA boxed warning);
  - corticosteroid injections near a tendon;
  - statins and myalgia or tendinopathy (weaker evidence);
  - biotin interfering with immunoassays (thyroid, troponin).

#### 5.3 Possible diagnoses (Decision 2)
- **`differential_runs`**`(run_id, profile_id, issue_id, ts, model, prompt_version, context_hash)`, mirrored from `differentials/<run_id>.json`; `rebuild` reads the files.
- **`hypotheses`**`(hyp_id, run_id, profile_id, issue_id?, label, icd10?, status[proposed|considering|ruled_out_owner|ruled_out_clinical|confirmed|dismissed], rationale, confirm_or_refute_by)`. Status changes are events, made on the page.
- **`hypothesis_evidence`**`(id, hyp_id, direction[for|against], kind[lab|symptom|imaging|regimen|pgx|genome|wearable|literature|owner_statement|family_history], ref_table, ref_id, doc_id?, page?, line?, line_end?, pmid?, note)`. Evidence without a source is rejected.
- **`exclusions`**`(excl_id, profile_id, issue_id?, scope[hypothesis|condition|allergen|drug|category], match_label, match_code?, reason, basis[test_result|clinician_statement|owner_experience], doc_id?, page?, line?, line_end?, stated_at, active)`, made on the page.
  - With `issue_id` empty, it is a durable negative for the whole profile, used by every issue.
  - With an `issue_id`, it is a dismissal for that issue only.
  - The page shows the two separately.
  - Profile-wide exclusions with `basis=test_result` are the brief's test-confirmed negatives (owner, 13a).

**How a run works.** `/differential <issue>` runs `diagnoser context <issue>`, then any `diagnoser literature` searches, then `diagnoser record-differential`.
1. **`context` builds the evidence bundle in code:**
   - the issue's check-in history and onset;
   - the issue's `history`: the owner's answers (citable as `symptom` or `owner_statement`), the history questions still unanswered, and the clarifying questions waiting or set aside, which are unknown, never a no;
   - labs as the owner chose for the issue (`issue_labs`): every test, or only the tests the owner picked, the newest X results of each (six unless the owner set X); the bundle says which applied, X, and how many tests a pick left out, so a run knows when the owner filtered; each result carries its verdict against the owner's set range (§6.5, M7);
   - imaging, and measurements (the newest five per measure, site and method, and per setting and position for a vital sign, sixty of a kind per document, the rest counted);
   - every vaccination and procedure the records name, each with its status;
   - every relative's illness the records name, by relation only, citable only as `family_history`;
   - every printed questionnaire score, citable as `symptom`, and every culture with the antibiotics tested, citable as `lab`;
   - **every active medication item, and every item that changed in the 12 months before onset**;
   - the symptoms the documents tell, each with who wrote the document, citable as `symptom` or `owner_statement`: `symptoms` holds those the owner put in this issue, `other_symptoms` every other one, saying which issues it is in, if any; never the ideas in them, nor how many there are;
   - `other_issues`: the person's other issues, active and closed, by title, site, onset, end and status, with none of their notes or check-ins;
   - allergies (a suspected one marked so), PGx phenotypes and drug links, and relevant genome findings;
   - wearable load around flares;
   - active exclusions;
   - the filtered label excerpts;
   - hits from the signal table.
2. **The stale-log gate.** If the profile's list hasn't been confirmed within 30 days (owner, 9a), the run stops until the owner confirms it on the page or the Form.
3. **`record-differential` rejects output that:**
   - lacks a `regimen_review` entry for **every** item. Each entry says whether the item was considered as a cause and why, cites label, signal and interaction hits, adds a PGx note where relevant, and **states that label sections were filtered**;
   - has a hypothesis without both "for" and "against", or any uncited evidence;
   - matches an active exclusion without new evidence.
4. **Exclusions are checked twice:** in the prompt, and again in Python afterwards.
5. **Clarifying questions (owner, 10 Dec 2026).** A layperson's words leave out what tells similar possibilities apart. Before writing hypotheses, the agent ranks the candidates by fit to the whole picture, not by what the records make easy to cite. When a question the owner can answer would reorder the leaders, it asks through `diagnoser clarify <issue> <file>` instead of guessing, and the run ends there.
   - The command checks each question (whole, with a reason, no identifier, at most six, no repeat of one answered, waiting or set aside, and nothing still waiting on the issue) and writes a `clarify_proposed` event; it changes nothing else.
   - The owner answers on the Issues page, or sets the questions aside, which the agent never asks again. Each question offers its choices plus "not sure", and shows its clinical term.
   - The next run reads the answers in `history`.
   - Matching uses codes where possible: ICD-10, RxCUI, normalized allergen names.
   - A fuzzy match is shown as "may match something you ruled out (reason)", never dropped silently.
   - A ruled-out item comes back only as "previously ruled out, reopened because of [new evidence dated after the exclusion]".

**Safeguards:**
- **Red flags are deterministic Python rules.** They run on every check-in, every medication change, and before every differential. Examples:
  - General: chest pain, a new neurological deficit, fever with a hot joint.
  - Achilles tendon rupture: a sudden pop, or being unable to push off or rise onto the toes, means same-day care; calf swelling with warmth is urgent.
  - New tendon pain within weeks of starting a fluoroquinolone means getting medical help right away, as the drug label says (owner, 23 Dec 2026).

  A hit shows a "see a clinician" banner, and holds the differential for that issue until the owner acknowledges the banner on the page.
- **Wording:** "possibilities to discuss with a clinician", never a diagnosis.
- **No dosing or stop/start advice.** A suspected side effect becomes "ask your prescriber about X".
- **Not a medical device:**
  - personal, non-commercial use;
  - the brief is labelled as prepared by the patient and "not medical advice" (owner, 1 Dec 2026), with the name and date of birth filled in at export from `private/profiles.toml`;
  - the shared copy is free AGPL source code that each person runs on their own records with their own key, with no hosted service, branding or claims, and labelled "not medical advice" (§8, risk 16).

### 6. Milestones (each usable on its own)
**M0: skeleton and guards, on the desktop first, then the laptop when the owner adds it.**
- **Setup:**
  - the repo layout;
  - `.local/machine.toml`, including `portable`;
  - `platformdirs`;
  - `diagnoser init` for the data-root layout;
  - nothing specific to the owner in code: no paths, IDs, keys or account details.
- **Licence and export:** `LICENSE` (AGPL-3.0), and `.gitattributes` with `export-ignore` for `PLAN.md`, `docs/plans/` and `docs/owner/`.
- **Guards and gates:**
  - the desktop-shortcut launcher;
  - `diagnoser guard`;
  - a pre-commit guard that blocks data files (`*.pdf`, `*.sqlite`, `*.csv`, `*.jsonl`, `*.tsv`) and data paths;
  - the settings gate and the encryption check (§4.5);
  - the Gemini key in `keyring`.
- **`diagnoser doctor` checks:**
  - BitLocker: it fails on a portable machine and warns on the desktop;
  - the Drive mode and path, and that streamed folders are available offline, including raw roots under `G:\.shortcut-targets-by-id\`;
  - the allowed names in each folder;
  - that no managed folder sits inside a raw root;
  - that there is no data in git;
  - the parseable rule files;
  - that the global Antigravity hook is present.

  It also prints the manual checklist.
- **`rebuild` and `backup`.**
- **Synthetic fixtures,** including a scan with an invisible text layer and file names in NFD with AppleDouble files.

**M1: records → verified database (a).**
- **M1.0 Inventory:**
  - walk the raw roots, hash every file and count pages;
  - classify each page as digital, scan, or scan with a text layer;
  - the owner assigns profiles where a root mixes people;
  - totals for each person.

  This settles the volume (Decision 7). Also in M1.0:
  - the Genome file headers, and folder listings of the Google Health exports;
  - the local OCR benchmark: Tesseract against RapidOCR, on 5–10 real scan pages. RapidOCR won (§3), and the benchmark was then removed.
- **M1.1 Structured imports:** the Google Health medical records, if they're FHIR. They are spot-checked, because Google says they "may not be comprehensive or accurate". A condition the bundle calls provisional, differential or unconfirmed is an idea, and an unconfirmed allergy a suspected one (§6.6). An import isn't read again; only its allergies are compared with its original after an update, and the person picks where they differ (`older_imports.py`).
- **M1.2 Digital PDFs:**
  - the text layer plus the page image go to Gemini;
  - each test name and its value must sit on the same row (word boxes);
  - each number, strength, time and "how often" of a medicine must stand beside its name (in its own part of the line where that lists several, and with the headings of the columns of times it fills in a table), and a word such as started or stopped must be the one printed there or in the heading over it. A printed line that names a medicine or an allergy, or stands under such a heading, and that no row covers in full, is quoted as having no match, never as missed; some such lines are known to go unquoted (docs/follow-ups.md). A direction or a time on a line of its own goes with a medicine only in the layouts the check knows for certain: under each medicine, over each one, or a time over a group. In any other the page counts as not double-checked. What a line denies is never worked out: an allergy that was read gets a neutral mark, with the line, when each item that names it has a word such as "no" (a line is cut only where that is certain), and one that wasn't read is quoted unless the whole item looks like a plain denial of one thing. With single spaces between two things that can be wrong ("Allergies: Penicillin Medications: None"), so Review says on every paper, whatever was found: "The app can miss an allergy. Compare the allergies with the paper yourself." (owner, 26 Dec 2026). It goes by the page's words alone and changes nothing (`medicine_lines.py`, 26 Dec 2026; also on scans, by the local OCR's words, and on text documents);
  - flags are checked against reference ranges, as a trigger for review;
  - the rest get spot checks (Decision 13).
- **Month first or day first** (owner, 25 Dec 2026; replaces D-4, which read every printed date month first). The model copies a date as printed, and `date_order.py` picks one order for the whole document, on this computer. The strongest signal wins:
  - proof in the document: a number above 12, the same date also printed with the month's name or year first, or the person's own date of birth. It must stand where a date does, since an ID can look like 24/10/2011;
  - an order that would put a date after the day the document was first read here, before the birth, or a collection after its report is ruled out;
  - the same lab's earlier documents for that person, but only an order that was proved or that a person confirmed, never a guess;
  - the person's setting on Setup, `date_order` in `profiles.toml`; month first while it isn't set.
  - A document is held for a person when the first three disagree, or when the setting isn't set and nothing settles a date that can be read both ways. A lab's first report is checked in full anyway, and that check gives the lab its order.
  - Review says how each such date was read and why, and one press reads the whole document the other way. The order and its reason are facts about the document (`date_order`, `date_order_basis`), never part of a row. A changed setting, or a lab's new order, is applied to documents still waiting, never to verified ones or a saved draft.
  - A lab report that waited only for its order is decided on again once the setting, the lab's order or a person's one press settles it (`date_settle.py`). It uses the reading already made, with every other auto-read gate as it stands then. If the privacy list or a birth date changed since the page was read, it waits for a person. One somebody has begun to review is left alone.
  - A report already read automatically keeps its dates when the setting or its lab's order changes. If its order would now be decided differently or held, it comes back to Review with the reason, and its unchecked rows are held out of Trends and briefs until a person verifies it. The list is worked out from the files each time (`date_order.doubted`), so undoing the cause ends it. One that proved its own order, or that a person gave an order, is never listed.
  - Both models of a pair are read in the document's one order, worked out from the first model's reply, so two that copied the same date agree.
  - ISO dates, FHIR and mapped tables (their mapping names the date format) aren't affected.
- **M1.3 Scans, including those with a text layer:**
  - 200–300 dpi images go to Gemini, and the local engine reads the digits;
  - every field is confirmed against the image;
  - disagreements are highlighted;
  - poor pages are extracted twice.
- **M1.4 Machine-readable records (§6.4):** CSV and TSV lab exports read through a mapping file, with no model; Markdown and plain text structured by Gemini from the text alone; both cite lines instead of pages. Word files (DOCX) and saved web pages (HTML) take the text route after a converter, and photos and scan images the scan route (owner's request, 23 Dec 2026).
- **Sizing (a few hundred pages at most):**
  - one document per screen, keyboard-driven and resumable, with no job system;
  - review works on either machine;
  - extractions are cached by file hash and prompt version;
  - the user's review time is the real cost.
- **Normalization:**
  - automatic per-row LOINC codes in `rebuild` for clear, unambiguous entries in `lab_names.py` (with source recorded as `auto`, never written to `loinc_map.json`, and reversible via "Not this test" on the page), plus a hand-confirmed LOINC map that always wins, keyed by the printed name (any specimen), by the name with a specimen (`glucose|urine`), or by the name for results with no recorded specimen only (`glucose|(none)`), the narrower key winning. A `(none)` entry never reaches a result that records a specimen, nor one on a report with a sign of urine or another sample (a specimen, test name, unit, test-strip result, culture, measurement, procedure or note) or with rows still held for review. For names that blood and urine share, the page suggests the blood code under that key, with a note that blood is assumed; it is never applied without the owner. Code that doesn't know a kind of key refuses the whole file;
  - a unit table with factors per analyte;
  - RxNorm for medications;
  - conditions as free text with an optional ICD-10 code;
  - de-duplication across sources.
- **Output:** a trend chart for each test, a timeline, and the open-follow-ups list.

**M2: the medication log and chronic issues (d + Decision 14).**
- **M2a, the medication log:**
  - entry on the page and through the Form, and `regimen propose` for agents;
  - reconciliation;
  - the helpers;
  - the filtered label cache;
  - the signal table;
  - PGx import and drug links;
  - "confirm current list";
  - the medication strip on lab charts, with signal-table pairs highlighted.
- **M2b, issues and check-ins:**
  - on the page and through the Form;
  - red flags;
  - the Garmin import: weekly volume, distance and pace from activities first, then HRV and load if the export has them;
  - the issue timeline: severity, load, the medication strip, and markers for labs, imaging, body scans and typed home readings, and a row for each diary kept with the issue.
  - **diaries** (owner, 26 Dec 2026), on one shared base (`diaries.py`), the bowel and headache diaries first:
    - a diary is a short definition, not code of its own: its questions (pick one, tick boxes, a number with a unit, a 0 to 10 scale, short text) and whether an entry covers a moment, a stretch of time or a whole day. Every diary gets the same form, list, correct and undo, chart by day, link to an issue and lines on the brief;
    - "none that day" is an entry of its own; a blank day is "not recorded", never zero;
    - an entry keeps the words of its questions and answers, so it still says the same when a definition changes;
    - a diary records and counts, and judges nothing. A warning about an answer (blood, say) is a separate rule the owner has to approve;
    - agents see nothing of a diary: `rebuild` fills no table with it, `query` drops the events, and its lines are printed in the brief's page and PDF but not put in `brief.json`;
    - home readings, medicines, watch data and check-ins keep their own places;
    - entry from the phone, through the Form (§6.1);
    - later, in this order: more diaries (food and symptoms, cycle, baby kicks, Parkinson's by the clock); import from a spreadsheet or an app; a diary the person makes. Cycle dates stay hidden from agents.
- **M2c:** the general importer for other health-data sources (§6.3), with Google Health's wearable data, once its format is known, as its first mapping file; and Genome reports beyond PGx.

**M3: possible diagnoses (Decision 2; before the brief, owner 1b).**
- §5.3 in full, including the page for "ruled out, because…", "considering" and red-flag acknowledgement.
- PubMed supplies literature evidence; only search terms are sent. `diagnoser literature` builds each query in code from the hypothesis's label and the context's ICD-10 condition names, ingredient names and LOINC test names, never notes, check-ins, dates or places; refuses one the agents' scrubber would mask; sends a tool name and no email or account; caches replies in `refcache/pubmed/`; and records every search (the query and the PMIDs) as an event, which the run copies and the Possibilities page shows. `literature` evidence must cite a PMID a recorded search on the run's bundle returned, or one the owner listed on the issue's page (owner, 8 Dec 2026).
- The page shows each run with its evidence for and against, its regimen review and any red-flag banner, labelled "possibilities to discuss with a clinician".

**M4: the doctor brief (b).**
- **Contents:**
  - first, 3–5 prioritized questions, the person's own before those drafted through `brief questions` (first since 26 Dec 2026, owner);
  - active issues and their trajectory, each with its history answers under their clinical terms: a "no" is a pertinent negative; the "not sure" ones come last, in a group of their own (owner, 21 Dec 2026);
  - abnormal labs (no drift from the person's own baseline: owner, 23 Dec 2026), and beside them the normal results of an approved list: the partners of an abnormal one, and a B12 or an A1c near a limit (`lab_partners.py`; owner, 25 Dec 2026);
  - the reconciled medication and supplement list, and apart from it the ones planned but not taken today, with their next date, and the ones stopped in the last 6 months (owner, 25 Dec 2026);
  - allergies and test-confirmed negatives (owner, 13a); each as recorded, one line only for rows whose name, reaction and severity are the same; rows of one name or one RxCUI together, the stated allergies first, then the suspected ones, each marked "(not confirmed)"; with none (owner, 25 Dec 2026):
    - "NKA (patient's own answer, 25 Dec 2026)" when the person answered on Briefs that they have none, with the day they did. It is their statement, not the app's finding. The page first shows them every mention the app found, and says that the search can miss some;
    - "not confirmed. Please ask the patient." while a paper or the person's own words may name one and they haven't answered, or when something turned up that they weren't shown: a new mention, a paper that couldn't be read or one that isn't in the database yet. The page then asks again. A paper that mentions no allergy holds the answer only until it is read, checked and in the database. The usual cause of being asked again is a routine clinic note that mentions a rash;
    - "not recorded" otherwise;
    - with some, the line "Allergies: not confirmed. Please ask the patient." stands above them while a FHIR file that an older version imported may hold another: the file is gone, or the person corrected or dropped a line that can't be traced to one of its allergies;
  - what each diary counted over the last 90 days, without the typed notes; it can be left off (owner, 26 Dec 2026);
  - open possibilities: hypotheses marked "considering", each with its evidence for and against;
  - questions, issues, possibilities and what is still to be done print only when there is something in them; labs, medicines and allergies always print, and say in words what is missing (owner, 26 Dec 2026).
- **Rendering:** Jinja HTML, then headless Edge to PDF. A test checks it is one page. Every current or planned medicine (name, dose and how often) and every recorded allergy prints whole, so a brief with many of them runs to another page, and the other sections, cut first, are then back at their normal length (25 Dec 2026). Save as PDF and `brief render` refuse while papers changed since the last rebuild.
- **The appendix:** the cited original pages, appended with PyMuPDF.

**M5: follow-up scanner (c).**
- Follow-ups from M1 are matched against later documents.
- The owner closes or dismisses each one.
- The brief gets an "open loops" list, with the later report that may answer each one.
- **Panel names** (owner, 21 Dec 2026). A panel's name in a follow-up ("lipid panel") counts only through a panel the owner accepted on `/panels`, from the repo's sourced drafts (`panel_drafts.DRAFTS`). A decision is one event for the whole house (`panel_accepted`, `panel_withdrawn`, `panel_declined`; `panels.py`), replayed from the cache's events with no table of its own; no CLI command writes one. A match says how much of the panel the report holds ("1 of 4 tests"), by code and, without one, by printed name.

**M6: the share kit (Decision 3, owner 3c).**
- **A setup guide for Windows:**
  - Python and `uv`;
  - the person's own Gemini key, and their acceptance of Google's terms;
  - `diagnoser init`;
  - `diagnoser guard` and the agent settings;
  - creating their own Form and Apps Script from the repo's source;
  - the AGPL-3.0 licence;
  - the "personal use, not medical advice" notice.

  macOS is listed as untested.
- **With the owner's OK,** README.md's Decisions section moves to `docs/owner/decisions.md`, and the README's examples become generic.
- **`diagnoser share-check`,** which the owner runs:
  - **Hard fails:**
    - every identifier and display name in `private/`;
    - the values in `.local/machine.toml`;
    - the Windows user name and home path;
    - the machine names;
    - the git user name, the git email and the `origin` owner;
    - data files;
    - any export-ignored file in the archive.
  - **For review:** health terms from the owner's own database (issue titles, condition labels, symptoms, ideas, regimen items, allergens, and the labels of suspected and ruled-out conditions: `hypotheses.label`, `exclusions.match_label`).
  - **History:** it lists personal files that exist in git history.

  It prints only counts and commit hashes; the details are on the page.
- **The share is a `git archive` of HEAD,** so the kit carries no history. The GitHub repo does: treat everything pushed to it as public.
- **`serve --fixtures`** is the demo.

#### 6.1 Logging from the phone (Decision 5; owner 8a, 2a)
- **A Google Form pinned to the home screen** on each phone (Android and iOS), one Form per profile (owner, 1 Dec 2026), so each person's dropdowns list only their own titles. It works in any browser too. It has five sections, and one more for each diary:
  - check-in: issue, severity, character, stiffness (required, in minutes; owner, 1 Dec 2026; 0 for an issue that isn't a joint or muscle one), triggers, what helped, notes. The character and trigger choices follow the body systems of the profile's active issues. An optional "Warning signs" checkbox question holds the page's own boxes and help text, filled from the same list. Nothing ticked is stored as nothing said, never as a no. A ticked text that isn't one of the boxes is kept and shown, never matched to one;
  - medication change: start, stop or dose change, with item, dose, frequency, date and reason;
  - new issue, with which part of the body it is about and where exactly;
  - confirm current list;
  - quick note: one line, read by plain rules on the PC into a draft check-in that waits on the Phone queue until the owner confirms it;
  - a diary's entry (owner, 26 Dec 2026), for the profiles the owner names in the `DIARIES` script property. The script builds the sections from the diaries' own definitions (`addDiaries`), so a new diary needs no code here. An entry is checked as if typed on the page when it was sent. One that can't be saved waits on the Diaries page with the reason; an answer that isn't one of the choices is kept and shown, never matched to one.

  The history questions and clarifying questions are answered on the page only.
- **Dropdowns** for issue and item, plus "Other (type it)"; the Form a response came from names its profile.
  - An Apps Script trigger on a timer refreshes them from `inbox/form_choices.json`.
  - Import resolves aliases, and queues anything it can't match.
- **An `onFormSubmit` trigger** writes each response as JSON into `inbox/phone/`. Drive syncs it, and `diagnoser import` turns it into events, de-duplicating by response ID and archiving the JSON to `imports/phone/<yyyy-mm>/`.
- **The Form can't show a red flag.** An accepted rule reads a check-in's ticked warning signs when `diagnoser import` runs, never when the Form is sent; the banner and the hold on the differential follow from there, as for a check-in on the page. The question's help text says so, after the page's emergency line.
- **The check-in reminder (owner, 23 Dec 2026):** one generic mail, "Time for a quick check-in", 14 days after a medicine is started. It names no medicine, issue, person or date.
  - It is off until the owner adds the optional second script file (`phone/Reminders.gs`), names a profile in the `REMINDERS` script property, and grants the one extra permission, to send mail. `phone/Code.gs` alone can't send mail and is never asked to.
  - The mail goes only to the Google account that runs the script, which serves every profile's Form. One mail a day at most.
  - `diagnoser import`, and a save on the Medications or Phone queue page, write the days it falls due to `inbox/form_choices.json`: the due day only, never the start date or what was started. For a start still in `inbox/phone/`, the script reads the response it wrote there itself.
- **What passes through Google:** every answer, the ticked warning signs and diary entries included, is kept in the Form's responses, in the Sheet and as JSON in Drive, in the owner's own account. The Form's choices (item names, issue titles, the profile's own symptom words) are there too, and so are the reminder days. Agents never read the Form, its responses or that JSON.
- **Reliability:**
  - trigger failures are notified immediately;
  - the Sheet lives in `inbox/`. On Drive for desktop it is a `.gsheet` pointer, so `backup` imports first (§4.4);
  - downloading the Sheet as CSV is the fallback;
  - there is no OAuth in Python, and nothing to host.
- **Who can submit (owner, 2a):**
  - the second adult logs for their own profile, and the owner logs for both;
  - the Form collects verified emails, and import maps each email to the profiles it may log for, through `private/profiles.toml`;
  - anything else goes to quarantine.

  If a personal Google account can limit a Form to named people, that is added too.
- **The Apps Script source is in the repo.** Form, Sheet and folder IDs are in the script's properties, never in the source.

#### 6.2 Cut from v1 (kept for later)
- **The scrubbed data export (owner, 3c).** The owner's defaults are recorded for when it is built:
  - dates, facility and clinician names, and birth year are kept;
  - each export has switches to coarsen or remove them;
  - there is a preview before saving;
  - raw pages are never included.
- **Platform:** macOS support, for the shared copy.
- **Analysis features:**
  - 72-hour pre-draw wearable context;
  - vendor and assay-shift detection;
  - AHA PREVENT, FIB-4, HOMA-IR and the other calculators (cheap once labs are clean);
  - drift from a person's own baseline;
  - the full interference and nutrient-depletion auditor (only the biotin rule stays).
- **Registries and ledgers:** the radiation registry, the preventive screening ledger, and the family-history graph.
- **Documents and workflows:**
  - the ICE card and the new-patient sheet;
  - the post-visit diff;
  - MedlinePlus and guideline snapshots;
  - the OLDCARTS state machine.
- **Other:** SNOMED, local inference, PDF redaction, and the README's full pseudonymized pipeline (owner, 2a).

#### 6.3 Other health-data sources: one importer, a mapping file per source (owner, 4 Dec 2026)
Wearables and trackers beyond Garmin (Google Health and the like) come in through one general importer, never code for each platform. The structure is the owner's job: each source gets a short mapping file, written once and confirmed on the page.
- **The metric table,** a seed table in the repo: each metric's name, its standard unit and the units it converts from (`weight` in kg, `resting_hr` in bpm, `hrv_rmssd` in ms, `sleep_min`). Adding a metric is a one-line change with a test.
- **A mapping file per source and profile,** `mappings/sources/<profile>/<source>.toml`, holding one table for each file shape the source exports. A source that splits its export into several CSVs (one for weight and one for blood pressure, say) gets several tables in its one file. Each table has its own layout and columns, and every table writes under the file's `source`. The layouts:
  - the wide layout (one row per day, a column per metric) names the date column and its format, and each metric's column and unit;
  - the long layout (one reading per row) names the date, metric, value and unit columns. An export the owner reshapes by hand uses it;
  - the labs layout (one lab result per row) reads a lab export in a raw root into `lab_results` (§6.4);
  - `per_day` (`first`, `last`, `min`, `max` or `mean`) is for a source with several readings in a day. Without it, a second reading on one day is an error;
  - the date is taken as printed and cut to its day, with no time-zone conversion. For readings that cross midnight (sleep, recovery), the mapping names the column that holds the day the owner wants.
- **A dropped file is matched to a table by its header row,** never by its file name. The header row is the first of the file's first 20 lines that holds every column one table names, so a vendor's metadata line or banner above it doesn't block the match. Lines above the header are never stored or shown; the labs layout (§6.4) uses the same rule. A CSV in `inbox/` that matches exactly one table is imported with it. A file that matches no table, or more than one (both profiles on the same platform, say), stays in `inbox/`; the page lists it with its header row, and the owner assigns it there.
- **The import:**
  - reads only the columns the mapping names, never account names or emails;
  - converts units through the metric table, and writes `biometrics_daily` rows under the mapping's `source`;
  - refuses the whole file, printing counts, on an unknown metric or unit, an unreadable date, a value that isn't a number, or two readings on one day without `per_day`. Nothing is half-imported;
  - archives the file to `imports/<profile>/<source>/<yyyy-mm-dd>-<sha8>/`, so the same file twice adds nothing. Where two exports of one source hold the same day, the later import wins, ordered by an `import_order` counter in each import folder, as Garmin and Genome do, so `rebuild` stays deterministic.
- **Two sources for one metric** follow the preferred-source rule (§5.1).
- **A vendor's composite score** (recovery, strain, readiness) may be mapped, as a metric named for the vendor. It is charted, but `context` doesn't offer it as a measurement, because its formula is the vendor's.
- **Agents propose, the owner confirms.** `diagnoser source headers` prints, numbered, the header row of each unmatched file in `inbox/` and of each unmatched lab table in a raw root (by `doc_id`): only a line shaped like a header, each cell through `for_agents`, never file names or values (§6.4). `diagnoser source propose` appends a proposed mapping as an event; the owner confirms it on the page, and the page writes the file.
- **No code per platform.** Garmin's importer stays, because its export is a zip of several JSON files. Google Health's wearable data (M2c) is the first mapping file. The importer reads a CSV dropped in `inbox/`, not an archive: where a platform exports a zip (Google Takeout, say), the owner takes the CSV out of it and drops that. Files only: live sync stays out of v1.

#### 6.4 Machine-readable records (M1.4; agreed 4 Dec 2026)
Records that already come machine-readable (lab exports, Markdown notes and the like) come in as they are, never printed to PDF and scanned. The design was agreed with Antigravity over agent-bridge on 4 Dec 2026, and the owner answered its questions the same day.
- **Formats.**
  - CSV and TSV: read through a mapping file, with no model (route A).
  - Markdown (`.md`, `.markdown`) and plain text (`.txt`): structured by Gemini from the text alone, with no image (route B).
  - HTML (`.html`, `.htm`) and DOCX: route B after a converter from the standard library (`doclines.py`), so raw tags never reach Gemini. The owner's request of 23 Dec 2026 replaces the earlier condition, "only if the inventory counts such files".
    - A table row is one line with its cells in place (`TSH | 2.1 mIU/L | | 0.4-4.0`), so a test, its value, unit and range stay together. Only a long cell (a comment, a table inside the cell) goes on lines of its own, beside the row's line. A raised mark is written `^1`, never run into a number.
    - HTML: scripts, styles, comments and hidden text are dropped. DOCX: headers, footers, text boxes, footnotes and endnotes are kept, each labelled; tracked deletions and hidden text are dropped, tracked insertions kept. The review screen says what was left out.
    - The converter's version (`docx-1`, `html-1`) is in the cache key and on the staged document; `text-1` for Markdown and text is unchanged. Changing a converter also raises `pages.CLASSIFIER_VERSION`, so line counts are taken again.
    - `.doc`, `.docm`, `.mhtml` and a Word file with a password stay out: save them as `.docx` or PDF.
  - Images (`.jpg`, `.png`, `.tif` with all its pages, `.webp`, `.heic`): the scan route of M1.3, one page per image or frame (`pictures.py`). The picture is turned upright by its EXIF mark, then only its pixels are used: location, device, time and thumbnail are never sent or stored. Size and page count are capped before anything is decoded.
    - **A picture isn't a document until the owner says so on the Inventory page** ("Pictures"), since a records folder can hold a photo of skin or of a person. Until then `extract` skips and counts it. The choice is kept by content hash, so it survives a rescan and a rename; no CLI command makes it.
  - Not in v1: XLSX and XLS (save as "CSV UTF-8" from Excel), JSON that isn't FHIR, C-CDA XML, single FHIR resources and NDJSON, RTF, ODT and Pages. A `.txt` that holds a table goes through route B unless renamed `.tsv`.
- **Where they enter** (owner, 4 Dec 2026): the raw roots, through `inventory`, like PDFs; nothing is moved. `inbox/` stays for §6.3's wearable and tracker files, and a lab table dropped there is listed with "put it in a records folder". Before the first `extract`, the owner excludes files that aren't records (a README, a to-do list) with `[inventory] exclude`.
- **Route A, a lab table.** A third mapping layout, `labs`, beside §6.3's wide and long ones, in the same `mappings/sources/<profile>/<source>.toml`, confirmed the same way after a preview of its first 10 parsed rows beside their cells.
  - It names the test, value and collection-date columns, which are required, and optionally the unit, range (or low and high), flag, specimen and LOINC columns; plus `delimiter`, `decimal`, `date_format` (two-digit years refused), `encoding`, `footer_lines` and a constant `vendor`.
  - A file is matched by its header row, the first of its first 20 lines that holds every named column, and only against the mappings of its own profile. Lines above the header (often a patient banner) and columns the mapping doesn't name are never stored or shown.
  - Numbers are parsed by the mapping's `decimal`, which takes the other mark only as three-digit grouping; any other value with digits is `value_not_a_number` and kept as text.
  - One `lab_results` row per line, citing that line. The document is `source_kind=tabular`, `doc_type=lab_export`, dated by its latest collection day, with `mapping` and an `extractor_version` that names the mapping file's hash. A missing column, bytes that don't decode, a row of the wrong width or an unreadable date refuses the whole file.
  - Review (owner, 4 Dec 2026): every file is staged. The first file under a new or changed mapping, any file where a check fired, and any reopened document get the full screen: a read-only table with each row's line, its checks and a drop box, since a wrong value means a wrong mapping, fixed there and re-extracted. One input per row keeps a cumulative export of thousands of rows under the page's limit of 20,000 form fields. Other files get a spot check of 10 rows sampled by hash. Nothing is verified without the owner's click.
- **Route B, text.** A versioned converter gives the document's text, and its numbered lines go to Gemini as text only. Listed identities are masked first: names of two words or more, addresses, emails, and identifiers and phones of six characters or more, never a single-word name. A name or address is also masked where lines, table cells or Markdown's marks split it: its words only, so line numbers and the values beside them stay. A second schema, `TextExtraction`, cites `line` and `line_end` in place of `page`, under its own prompt version, and the cache key adds the converter version. Then the digital-PDF path: identity rows blanked, the checks, staging, and review beside the numbered text. A text over 3,000 lines or 300 KB is read in parts (§6.6).
- **Whose paper it is** (26 Dec 2026). `whose_paper.py` compares the patient's name and birth date printed on a paper with the household's, on this computer.
  - The staging file keeps only the reasons, the profile tokens it fits and a mark of the printed name (`paper_name`), never the name. Such a paper is never read automatically, and Verify asks for "Yes, it's mine" (kept as `whose` on the event). The same printed name isn't asked about again.
  - Before anything is sent, `whose_peek.py` looks at papers with text of their own; a scan is looked at after it was read. A page looks for 3 seconds and says how many papers are left; the run finishes the look for its own papers first and sends nothing when one may be somebody else's and the page didn't say so. That is on the page. `diagnoser extract` and its `--dry-run` only print a count and the doc_ids, and skip nothing. `note_reading.require` refuses to send a note while the question on Review is open.
  - A staging file says that its paper was looked at (`name_looked_at`). One read by an earlier version doesn't, and is never read automatically; nor is one moved here by hand, or one that anybody has checked.
  - A folder that one person lists while another in the household has none is taken as shared: each new paper waits for an answer on Inventory. `own_folders` in `private/profiles.toml` says that a folder is one person's alone. It is written only when there was somebody else to leave out.
  - "This paper isn't mine" (`not_mine.py`) is `document_dismissed` with `why: "not_mine"`, and `to` when it is filed under someone else, undone by `document_restored`. A checked paper leaves `verified/`. An older version already leaves such a paper out, but not a dose that was taken back, so the schema is `m1.17-taken-back`: a database built before it asks for an update. `document_dismissed` and `document_restored` count as changes a brief must have seen.
    - What the first person had is kept whole, both files as they were, in one block: in their own staging file (`not_mine`), or in the other person's copy (`moved_from`), also when the paper is read again. An undo writes exactly that back, unless the other person has verified the paper since. A name put on the privacy list meanwhile is masked in the block too.
    - The other person's copy is written first and the first person's files go last. A move cut short therefore leaves the paper with the first person: the copy counts for nothing and can't be verified until the move is finished or undone. A file that can't be written undoes that paper's move alone.
    - A paper that two computers had checked for two people stops a rebuild, which says to pick the person on Inventory.
- **The lab's own marks** (owner, 26 Dec 2026). `lab_marks.py` repeats after Verify and on Home how many results a paper has that the lab printed as high or low, in the owner's sentence, and how many have another mark ("A", "abnormal"), in a second one. It works nothing out from a range and leaves out a mark that plainly means normal, or nothing ("Final").
  - "I've seen this" is `lab_marks_seen` with `papers`: each doc_id with the hashes of the marked rows that were shown (`rowkey.prints`), so a correction that marks another result lists the paper again. "Undo" and "Put it back on Home" are `lab_marks_unseen` with `papers`, a list of doc_ids. The last one per paper stands. Both belong to one person, and neither changes a result, a brief or the database's tables.
- **A checked letter's diagnoses** (owner, 26 Dec 2026). `paper_diagnoses.py` offers each `conditions` row of a paper that a person checked, one by one after its medicines, in the letter's words beside its printed line. Nothing is classified, and nothing can be added while that line can't be shown.
  - Adding writes the same `issue_reported` as the Issues page, with `from_condition` (`doc_id`, `line`). `diagnosis_answered` holds the other answers: `doc_id`, `line`, and `choice`, which is `listed` (with the `issue_id` it is), `leave`, or `open`, which takes either back. The last one per line stands. `line` is a hash of the words as read, so no event holds a diagnosis's name that the person didn't add.
  - An issue added or picked for the same words on another paper needs no second answer; `leave` stays with its own paper, and a line that Review marked always waits.
- **A value typed over the paper's** (26 Dec 2026). `typed_over.py` asks once when the value read stands on the paper and the typed one doesn't: against the page's own text, or for a scan by the checks made when it was read. It picks nothing.
- **Who wrote a text document** (owner, 4 Dec 2026). The review screen asks for every text document, with nothing selected, "written by a clinic or lab" (`provider`) or "written by me" (`self`), and won't verify without a choice; a saved draft keeps it.
  - `self` makes each of the document's allergies `basis=self`. `provider` keeps the basis the owner picked, except that a `self` left by an earlier "me" goes back to `clinician`.
  - Agents see the field through `doc` and `query`, and `context` marks the rows that come from the owner's notes.
  - Lab values found only in the owner's notes go into the trends and the brief, marked as the owner's: "your note" in the chart's hover text, with a hollow point; beside the citation in the brief; and on the appended page's stamp. The wording is the owner's.
- **Checks.**
  - Route A: the refusals above, `value_not_a_number`, `flag_disagrees` and `out_of_range`, a collection day in the future or before the birth year, `identity_in_row`, and a file decoded as Windows-1252. Any of them sends the file to the full screen.
  - Route B reads each row's cited lines as one run of words, with Markdown's marks removed and dates never taken as results. The test name must be there, and the value must be the first result after it (`value_not_next_to_name`), not a reference bound and not from another line. When the lines print no range, the row's own `ref_range` gives the bounds, and a value equal to one of them that appears only once is flagged; a value without digits must follow its name. A free-text item needs 80% of its words on its lines. Lines holding a number that no row cites are listed. There is no second reading: every value is checked against the exact text.
- **De-dup** follows §5.1: a mapped table ranks below FHIR, the lab's own coded export, and a text document ranks with the summaries whatever its `doc_type`, because its format can't say whether a lab wrote it. Rows of both round as printed, as a PDF's do. A cumulative export repeats earlier rows, hence §5.1's join within one mapping table for rows the LOINC grouping doesn't cover.
- **Lines instead of pages.**
  - Rows of `text` and `tabular` documents cite `line`/`line_end` (§5.1), and every screen uses one label for a row's place ("page 3", "lines 12-14").
  - The review screen shows the numbered text or the table, rendered per request from the raw file after the hash check, with a banner instead of the source if the file is missing or changed.
  - Differential evidence and exclusions may cite lines, checked against `documents.lines`.
  - The brief cites lines under one label per document and appends the cited lines, rendered as text or as a table of the mapped columns, never the raw cells, on as many pages as they need.
- **Privacy.**
  - `source headers` prints, for each unmatched file in `inbox/` and each unmatched table in a raw root (by `doc_id`), only the first line shaped like a header: at least three cells hold letters and the rest are empty or punctuation; no cell is long or only digits; `survivors` flags no cell and not the cells joined; and the next two non-blank lines have the same width and each holds a digit. Each cell goes through `for_agents`. A file with no such line prints "no header found".
  - Encodings: a BOM decides, else strict UTF-8, else Windows-1252 with a check on the review screen; never `errors="replace"`. Text is made NFC and its line breaks LF before lines are counted.
  - The HTML and DOCX converters fetch nothing. Both read a bounded number of bytes, tags and lines; a DOCX is unzipped in memory under a cap, and one with a DOCTYPE is refused, so no entity is resolved.
  - `.docx`, `.xlsx`, `.xls`, `.rtf` and `.odt` join the pre-commit hook's data extensions.
  - `extract` prints counts per route and skip reasons, never file names or line contents.
- **Steps, one PR each:**
  1. S1, the inventory: the new formats become documents, and every format is counted.
  2. S2a, line storage; S2b, line citations on the screens, in differentials and in the brief.
  3. S3, Markdown and text, with "who wrote it": S3a, the extraction route (numbered lines, masking, `TextExtraction`, the checks, staging; a text document stays staged); S3b, the review screen with the numbered text and "who wrote it", and the markings for agents, trends and the brief.
  4. S4, mapped lab tables, with §6.3's mapping core.
  5. S5, de-dup.
  6. S6, HTML, and S7, DOCX, with images: one PR, at the owner's request (23 Dec 2026).

  Running `extract` on real text or tables waits for the owner.

#### 6.5 A second range view, "My set range" (owner, 8 Dec 2026; go-ahead 10 Dec 2026)
Today every result is judged against the range printed with it. A second view judges every result of a test, past ones included, against one range the owner set from current guidance. The owner's answers of 8 Dec 2026 are in `docs/follow-ups.md` ("A second range view"); the owner gave the go-ahead on 10 Dec 2026. It is scope beyond the milestones above.
- **Drafts.** An agent drafts a starter table (`range_drafts.DRAFTS`) from official US guideline bodies and US lab-standards bodies: the numbers, the bound rule and the citation (body, document, year, URL, locator), never guideline text, so §6.2's cut of guideline snapshots stands. A draft counts only once the owner accepts or changes it for a profile on the page; accepted ranges are per-profile events that copy the numbers.
- **Two clocks.** A reading is judged against today's accepted range, applied to the person as they were on the collection day: the age then (`birth_date` read to the month, else `birth_year`), sex, pregnancy, menopause and fasting. Replacing a range re-judges past readings; the printed view never changes.
- **Never a guess.** A variable not known for the day gives "can't judge (missing: …)". A test with no LOINC code or standard unit, no set range, a range kept as printed, a changed standard unit, two overlapping ranges or no date falls back to the printed range, marked with the reason.
- **The owner's words.** The ranges, the pregnancy and menopause vocabularies and the brief's marker words are medical and the owner's; the code holds them empty until supplied. The marker words were supplied on 21 Dec 2026, and the two vocabularies on 26 Dec 2026 (`set_ranges.PERIOD_LABELS`): pregnancy is not pregnant, each of the three trimesters, recently gave birth and not sure; menopause is before, around and after menopause and not sure. Each is a period with its own dates, with no built-in length. "Not sure" settles no day, reading "can't judge (missing: …)" like a day no period surely covers, and conditions no range. Home readings' pregnancy sentence also follows a day one of the three pregnant periods may cover (`set_ranges.may_be_pregnant`).
- **Steps, one PR each:** M1 the pure model (`set_ranges.py`, `range_drafts.py`); M2 the events, cache tables and rebuild; M3 the owner's `/ranges` page and `sex` on Setup; M4 the drafted table; M5 the charts' toggle; M6 the brief's toggle; M7 what agents see, with no range id, age band or pregnancy or menopause period.
- **M2 (events and cache).** The page writes six per-profile events through `set_ranges`' writers, never the CLI: `set_range_accepted` (the range's kind as `range_kind`, since the event's own `kind` names the event), `set_range_withdrawn`, `set_range_printed_kept`, `range_condition_set` and `range_condition_removed` (a pregnancy or menopause period, its start to the day, month or year, its end the same or unknown), and `draw_fasting_set` (per document and collection day). Accepting a range that could apply to the same reading as another of the profile's is refused. `rebuild` replays them into the four tables of §5.1 and judges every canonical lab row with M1's model; a malformed event is skipped and counted. `context` refuses after any of them until a rebuild, and both schema versions are `m1.5-set-ranges`.
- **M3 (the page).** `/ranges` (Settings, "Set ranges") is the only way to write these decisions: accept a draft as written or with changed numbers for the ticked profiles (ticked in advance where the draft's sex condition fits; every profile is checked before any is written, so an overlap or `low > high` writes nothing), withdraw, keep the lab's printed range, add or remove a pregnancy or menopause period (a pick from the owner's vocabulary, never free text; none while it is empty; not asked of a male profile), and mark fasting on the draws a fasting-conditioned range needs. Each save refreshes the database as Medications does; a banner says when the database lacks a decision. Setup manages `sex` (female, male or not set) and says a birth-date or sex change counts from the next Update database. The printed range is kept with one form per test and a tick per profile. A birth date or sex changed since the last rebuild also reads as out of date: `set_ranges.stale` judges again and compares, and stores nothing about the birth date. With `DRAFTS` empty the page says so in plain words.
- **M4 (the drafted table).** `range_drafts.DRAFTS` has a row or more for each of the unit table's 71 codes, never a list tailored to the records, drafted in Dec 2026 from pages of US bodies that state the numbers themselves: ADA 2026 (A1c, and fasting glucose, by a fasting mark or by its own code 1558-6), the AHA release on the 2026 ACC/AHA dyslipidemia guideline (LDL, a risk target), NHLBI 2024 (non-HDL, a risk target; HDL by sex), NCEP ATP III 2001 (total cholesterol, and triglycerides fasting, both for adults), CDC 1998 (hemoglobin and hematocrit anemia cutoffs by age and sex), NKF 2026 (eGFR by CKD-EPI only; the MDRD codes keep the lab's printed range, owner, 21 Dec 2026), the AHA hsCRP toolkit 2026, and IOM 2011 (total 25-hydroxyvitamin D). ALT, AST and ALP are `method_dependent` (ACG 2017), and every other test is `lab_established` (CLSI EP28): no numbers, so the lab's printed range stands. Rows a source gives for pregnancy were left out while the vocabulary was empty, and are still to be drafted. The page names a test from the records, else from `range_drafts.NAMES`, which sits outside the drafts so `draft_hash` is unchanged. Tests are structural: every row valid as the page would record it, every code covered, http(s) sources, pinned unique ids, and no two rows of a test that could meet one reading.
- **M5 (the charts).** Trends and each chart page take `?view=printed|set`; printed is the default, and anything else is the printed view (never an error, never echoed). No cookie: the Trends page's switch carries the view into its chart links. The printed chart page is byte-for-byte what it was (a golden test pins it). The set view draws "My set range, low/high" as solid steps, broken at a reading that can't be judged or that falls back to the printed range; that fallback is drawn dotted. Each point's hover names the range's body, document and year (and the day the owner changed the numbers), or says "can't judge (missing: …)", or "lab's printed range · no set range: …" with the reason. The set chart page carries a two-way switch of plain links; both it and Trends show a banner while the database lacks a set-range decision (`set_ranges.stale`), and Trends says when no set range is accepted yet. No verdict word (within, above, below) appears on the chart; those words are the owner's.
- **M6 (the brief).** The brief takes `view=printed|set` on its preview, its Save as PDF and `brief render <profile> [--view set]`; printed is the default and anything else is the printed view. `brief show`, the agents' side, takes the set view's verdicts from M7's `set_ranges.for_agents`, never the stored ones, which on a test with a pregnancy or menopause range can date the period; a set-view `brief.json` holds that version under `for_agents`, the only part `brief show` prints, and a saved one without it is refused. The labs heading always says which range it used: "Ranges: as printed by each lab", or "Ranges: my set range (S1 = body, document, year[, changed by the patient on D]; …); † lab's printed range, no set range". The printed page is what it was apart from that line (a golden test pins it), and its query never reads the set-range tables. In the set view the Range cell holds the set bounds and the source key, and wraps; the Flag cell holds the owner's word for the verdict (`brief.SET_FLAG_WORDS`), or "can't judge (missing: …)"; a row on the printed range keeps the printed view's flag and is marked †. The sources are only those of the rows shown, so `render`'s steps to one page shrink them with the rows. `brief.json` records `range_view`, `range_sources` and, per row, `range_kind`, `verdict` and `missing`; a second brief on the same day replaces the first, with its view. While any of the four words is missing, the set view isn't offered and `view=set` is refused everywhere; a set-view brief is refused while the database lacks a set-range decision or a changed birth date or sex (the preview shows a banner instead), and the printed brief waits for neither. Which results the set view lists (9b.7) and whether the lab's flag shows beside a verdict (9b.8) wait for the owner as `SET_VIEW_LISTS = "printed"` (the printed view's rows) and `SET_VIEW_LAB_FLAG = False`, one line each to change.
- **M7 (agents).** `context` (bundle version 7) gives each lab result a `set_range`: the status, what is `missing`, the printed range's reason, and the range's kind, body, document year and whether the owner changed its numbers, with its bounds. Agents get the owner's stored, month-precise verdicts (`set_ranges.for_agents`; 9a.1, the owner's choice of 10 Dec 2026, accepting that a run of them near a band's edge can place the birth month). The exception is a test with a range conditioned on pregnancy or menopause: its readings are judged again from `person` alone (the birth year, sex and fasting marks, no period), so a reading from the year a band's edge age was reached is "can't judge (missing: birth month)", a band's bounds aren't given, and the conditioned range is never judged for agents; no verdict, `missing` value or pattern of them can date a period. No range id, age band or condition reaches an agent; `query`'s view is in §5.1.

#### 6.6 Who wrote a document, and what is sent of a personal one (owner, 24 Dec 2026; agreed with Antigravity over agent-bridge)
People keep more than clinic records: their own notes, and summaries from an AI chat, which mix symptoms, facts and guesses. The first part, below, decides who wrote a document before anything is sent (`sending.py`). The second reads what such a document says (symptoms, ideas, suspected allergies) into tables of their own, and the third puts symptoms in issues; each has its own PR.
- **An author for every document Gemini could read:** `provider` (a clinic, lab or pharmacy), `self` or `ai`. The owner gives it on the Extract page, a folder or a file at a time. A document without one is skipped and counted, like an undecided picture, and never assumed to be a clinic's. FHIR and tables have none and count as clinic records.
- **A clinic's document** is sent as before (§6.4): its page picture and text layer, or its masked lines.
- **A personal one** (`self` or `ai`) is masked more widely: the privacy list; a listed one-word name, and each word of three letters or more of a longer one, where it stands as listed or with a capital letter ("Will", not "will"; §6.4 leaves single words alone, since they are words too, and here the owner sees the result); plus anything shaped like an email address, a phone or Social Security number, a street address or a labelled record number. A listed number under six characters stays, since it could be a result. The page says what stays. ZIP codes aren't on that list: "IU 50000" is one by its shape. A digital PDF page goes as its masked text with no picture; a scan or a photo goes as its picture, on which nothing can be masked.
- **The owner sees it first.** A page shows exactly what would go: the masked lines or page text, how many pictures on a page don't go, and the picture itself for a scan. They allow it, keep the document as a local note, or leave it out. Allowing it keeps a hash of the author, the masked text and the file and pages whose pictures go. A changed file, author or privacy list that changes any of those asks again. `extract` checks the hash on what it is about to send, and reads the owner's word and the privacy list again right before each request, a second reading and a retry included, since a run can last while the page changes either. A document stopped after a request went out is reported as sent already, not as unsent. The hash is part of the reply cache's key, so a reply to an older masking is never used.
- **On the page only.** No command records an author or an approval; `extract` skips and counts what waits. A document already read that waits in Review is listed on the Extract page too, so it can be cleared to be read again; Review starts from the author given there.
- **Kept with the record** as `authored_by`, on text and paged documents. Review can change it, which drops an approval; what was sent can't be taken back. Rows from a personal document say so wherever they are cited: "(your note)" or "(your note, written with an AI)".

**What such a document says: facts, symptoms and ideas (the second part).**
- **Gemini is told who wrote the document,** and sorts what it says. A diagnosis a clinician stated is a `conditions` row. What the person feels is a `symptoms` row. What anybody only suspects, suggests or asks about is an `ideas` row, with who raised it. In an AI chat, only what the person told the AI can be a fact.
- **The checks don't take its word for it.** A condition or an allergy whose own lines hold a doubt ("probable", "rule out", a question mark) is marked. In an AI chat, every follow-up, medication mention, allergy and planned procedure is marked as maybe the AI's suggestion; when the text doesn't show who is speaking, every row is marked.
- **A diagnosis in a personal document waits for the owner.** Review can't be finished until they say, for each one, that a clinician said it, or move it to the ideas, or drop it.
- **"Ruled out" is still the owner's to record.** Where a document says a clinician or the person ruled something out, Review and the document's Rows page offer to add it to the Ruled out list, filled in, with the basis left for the owner to pick. Nothing is ruled out by reading a document.
- **A long text is read in parts** (`long_texts.py`, `text_parts.py`). The scan cuts a text over 3,000 lines or 300 KB, such as a full chat export, before a speaker's turn, else a dated entry, else a heading, else a paragraph, preferring a new month; a turn, an entry or a table that fits in a part is never cut. Each part is a document named by a hash of its own lines, so the same text gives the same parts, and a longer copy of a file keeps the parts it still holds, with their approvals, and offers only the rest. A part passes every gate of its own: author, masking, approval, cost and page limit. It is masked with the lines around it, so a listed name standing over a cut is masked on both sides. The page asks once who wrote the file, shows its parts together and takes one answer, and each part still keeps the hash of what was shown of it. A new part takes the file's profile and, for a personal file, its author, never an approval. A text over 20 MB, or with one line over 300 KB, is refused.
- **A document kept as a local note can be read for results later,** a PDF or a picture as much as a text: the page shows the pages, the cost and exactly what would go, and takes the owner's go-ahead (`note_reading.py`). The rows always wait on Review.
- **Ideas stay on the page:** on Review, Rows, Search and Trends' document list, always headed "Ideas, not facts". `query` and `context` don't know the table, `doc` gives a count, and no brief prints one. The text (`notes`) of any document an AI wrote is left out for agents too, whether it was read or kept as a local note, since the guesses and the facts aren't told apart in it; the rows sorted out of it do reach them. `record-differential` refuses evidence that points at an AI's document, at lines an idea covers, or at a page that holds the very idea the hypothesis names. The reason: a differential that reads a guess would hand it back as a finding.

**From a symptom to an issue (the third part).**
- **On the document's Rows page**, each symptom in no issue offers "Start an issue from this", filled in from the row for the owner to change, and "Add to an existing issue". Only a verified document has the page. A date the form can't take ("six months") is left empty. The Issues page lists every symptom in no issue, each with a link to its row.
- **A symptom that is over** can start as a closed issue with its dates. Closing any issue asks when it ended; that may be left empty, and is never before the onset nor in the future.
- **Events:** `issue_reported` may carry `from_symptom` (the document and the row key), `symptom_attached` puts a row in an existing issue, `symptom_detached` takes it out again (the issue stays, also one started from that row), and `issue_closed` may carry `ended`. A row is put in one issue only, and a dropped one in none.
- **An old symptom shows even if nobody pressed a button:** `context` gives an agent every verified symptom and the person's other issues, whichever issue it works on.

### 7. Tests (synthetic fixtures only; no real data in the repo; run on Windows)
- **Fixtures:**
  - a fake patient with planted names, former names, old addresses, a second MRN, and SSN-shaped strings;
  - one profile's person named in the other profile's note;
  - digital PDFs, scans, and a scan with an invisible text layer;
  - a fake FHIR bundle;
  - fake Genome TSVs;
  - raw-root and file names with planted strings, some in NFD, plus AppleDouble `._*` files.
- **Extraction:**
  - golden tests for each fixture;
  - planted OCR errors are caught;
  - AST and ALT rows swapped are caught by the same-row check;
  - a reference-range bound read as a result is caught;
  - a medicine's misread strength, a dropped dose time, a stop read as a start and an allergy nobody read are marked, and the same papers read right are not;
  - a disagreement between the two engines is highlighted;
  - a scan with a text layer is routed to the scan path;
  - a date that can be read both ways under each signal, and under signals that disagree; a guess never teaches a lab's order.
- **Normalization and labs:**
  - unit conversions also convert the reference bounds;
  - a round trip through the LOINC map;
  - RxNav lookups against a recorded cache;
  - `<0.5` keeps its `<`;
  - the same draw in a vendor PDF and in FHIR is counted once, and the owner's override is respected.
- **Rebuild:**
  - two rebuilds give identical dump hashes;
  - there are no network calls (sockets blocked);
  - importers are idempotent, including Form JSON arriving twice and the same import dropped twice;
  - differential runs survive a rebuild.
- **Drive:**
  - an unexpected file in a managed folder fails, including conflict copies in `private/` and `mappings/`;
  - `imports/phone/<yyyy-mm>/` and the `.gsheet` are accepted;
  - OS junk files from Windows and Apple devices are ignored;
  - `*.tmp` warns;
  - a managed folder inside a raw root fails `doctor`;
  - an NFD file name resolves to the same inventory entry as its NFC form;
  - `backup` refuses while `inbox/` holds unimported files.
- **Encryption check:**
  - with BitLocker reported off, a `portable` machine refuses `serve`, `extract`, `import`, `rebuild`, `backup` and the agent read commands;
  - the desktop only warns;
  - `serve --fixtures` runs either way.
- **Medication log:**
  - `regimen_on` with partial-precision dates;
  - dose-change periods;
  - generating the reconciliation queue;
  - an agent's `regimen propose` changes nothing until confirmed;
  - the stale-log gate blocks a differential after 30 days, and no CLI command lifts it;
  - fluoroquinolone + Achilles fires both the signal and the red flag;
  - the openFDA filter keeps the right paragraphs.
- **Differentials:**
  - a missing `regimen_review` entry is rejected, and so is one that omits the filtering note;
  - uncited evidence is rejected;
  - a ruled-out label never returns without newer cited evidence;
  - a fuzzy match is shown, not dropped;
  - a red-flag hold is lifted only by an acknowledgement on the page.
- **Red flags:** a table of cases for each rule.
- **Scrubber:**
  - every planted identifier is removed from staging, verified and owner-typed text;
  - lab values are untouched;
  - a commit fails if a planted identifier survives.
- **Leaks:**
  - run against the fixtures, no agent-callable command prints a planted string in stdout or stderr;
  - the CLI has no owner-only actions (a test checks the subcommands against an allowlist);
  - every agent command but `doctor`, read or write, refuses to run on a machine where the settings gate isn't confirmed.
- **The page:**
  - requests without the cookie are refused;
  - a token works once and expires;
  - a wrong `Host` is refused, and so is a write with a wrong `Origin`;
  - a second launch reopens the window without starting a second server;
  - no token is written to disk.
- **Guards:**
  - `guard` produces the expected rules from fixture configs, including the app-data folder and a raw root under `G:\.shortcut-targets-by-id\`;
  - the pre-commit guard rejects data files;
  - the Claude Code hook denies commands naming a denied path;
  - the Antigravity hook denies `view_file`, `write_to_file`, `grep_search` and `run_command` on a denied path.
- **Brief:**
  - it fits on one page, unless the current medicines and allergies need more: every one of them prints, whole;
  - it shows open possibilities and test-confirmed negatives.
- **Form import:**
  - an unknown responder is quarantined;
  - the second adult's email can't log for the owner's profile;
  - aliases resolve, and anything unmatched is queued.
- **Other health-data sources (§6.3), on synthetic CSVs:**
  - a wide and a long file import, with unit conversion through the metric table;
  - each refusal (unknown metric or unit, unreadable date, a non-number, two readings in a day without `per_day`) leaves no rows;
  - a file matching no table or two stays in `inbox/`;
  - a mapping file with two tables imports two differently shaped CSVs from one source, both under that source;
  - a header row below a metadata line, within the first 20 lines, still matches, and the line above it is never stored; a header on line 21 matches nothing;
  - columns the mapping doesn't name are never read;
  - a later export wins a day an earlier one held, and the preferred-source view picks one of two sources;
  - `source headers` prints no file name and no value;
  - `source propose` writes only an event, checked against a schema, never a mapping file, and a proposed mapping imports nothing until the owner confirms it on the page.
- **Machine-readable records (§6.4), on synthetic CSVs and texts generated in code:**
  - the inventory makes `.csv`, `.tsv`, `.md`, `.markdown`, `.txt`, `.html`, `.htm` and `.docx` files documents, and counts every format with no file name;
  - a Word file and a web page give the expected lines; hostile ones (zip bomb, entities, deep nesting, endless tags) end soon with a plain reason;
  - an undecided picture is never read or sent, and an approved one reaches Gemini, staging and the brief with none of its planted metadata;
  - a lab CSV with a BOM, `;` and decimal commas, and a TSV in Windows-1252, import with their mappings; each refusal stages nothing; a planted banner above the header and an unnamed "patient name" column never reach staging, the page or the output;
  - a later file under a confirmed mapping with no checks gets the spot check, a reopened one the full screen, and a 5,000-row file verifies within the 20,000-field form limit;
  - a Markdown note reaches Gemini as text, with no image and no planted multi-word name; two values swapped on a line or across lines, a date, an earlier value or a bound read as the result, and a paraphrase are caught; the cache is reused until the prompt or converter version changes;
  - a text row with a `page`, a PDF row with a `line`, and a `line_end` without `line` or below it each fail; existing row keys don't change; a verified FHIR document still loads;
  - the brief cites text and table rows and appends their rendered lines; `record-differential` refuses lines outside the document;
  - verify refuses a text document with no "who wrote it"; "me" makes each allergy `self`, and a `test` basis survives "a clinic or lab"; a draft keeps the choice; a lab value from the owner's note is in the trend and in the brief, marked as the owner's;
  - the same draw in a vendor PDF, FHIR and a mapped CSV is counted once, with the PDF canonical; two cumulative CSVs of one source join an uncoded result; rows of two sources with the same strings don't join;
  - `extract`, `source headers` and `source propose` print no planted string and no file name; `source headers` on a file with a banner prints only the header row.
- **Share check:**
  - a planted identifier is found in the archive;
  - a planted identifier found only in an old commit is listed under history;
  - a planted `.local/` path or user name fails;
  - a planted health term is listed for review;
  - export-ignored files, data files and `.local/` are absent from the `git archive`;
  - the check's output contains no planted string.

### 8. Risks
1. **Silent number errors from OCR.** Mitigated by:
   - the same-row and number checks;
   - the local second engine;
   - extracting poor scans twice;
   - review against the page image;
   - provenance on every value.
2. **Agent providers' data use.** Mitigated by:
   - pseudonymizing by omission plus scrubbing;
   - access only through `diagnoser`;
   - the settings gate (owner, 5a).
3. **Gemini terms.** Mitigated by:
   - Gemini only transcribing;
   - the paid tier;
   - inline requests and no grounding.
4. **Drive sync conflicts.** Mitigated by:
   - the local cache;
   - writing files first;
   - each machine writing its own event files;
   - allowed-name lists for every managed folder;
   - the advisory lock.
5. **A stale or incomplete medication log.** Mitigated by:
   - reconciliation;
   - the 30-day gate, which only the owner can lift;
   - recording "stopped because of a side effect".
6. **Thin interaction data for supplements.** Shown as a known gap in every review, never as "no interactions".
7. **Anchoring on a diagnosis, or false reassurance.** This is sharper now that possibilities come before the brief. Mitigated by:
   - deterministic red flags, acknowledged only by the owner;
   - required evidence for and against;
   - exclusions enforced in code;
   - clinician framing on every run;
   - no treatment advice.
8. **Scrubber misses.** Mitigated by:
   - known identifiers plus patterns;
   - review highlights;
   - re-checking on commit;
   - recall tests.
9. **Scrubbing that corrupts clinical data.** Mitigated by running only on free text, plus tests.
10. **Leaks through command output or the page.** Mitigated by:
    - the output rule;
    - redacted errors;
    - keeping file paths out of the database;
    - the one-time token, cookie and `Host` check;
    - the denied app-data folder;
    - leak tests.
11. **An agent acting as the owner.** Mitigated by:
    - owner-only actions existing only on the page or the Form;
    - agents only proposing;
    - the subcommand allowlist test.
12. **Gaps in the agent guards on Windows.**
    - Neither harness sandboxes the App on Windows; Antigravity's sandbox is CLI-only.
    - The Antigravity hook's failure behaviour isn't documented.

    Mitigated by layers: no access outside the workspace, then denies, then the hooks.
13. **Google Health records may be incomplete.** They are one source among several, spot-checked and de-duplicated.
14. **Family data and consent.** Every adult whose records are held must agree (Part C, item 2).
15. **Scope creep from the README's ~25 features.** The cut list (§6.2).
16. **Sharing the tool.**
    - **Personal data in the copy.** Mitigated by:
      - no owner paths, IDs or keys in code;
      - `export-ignore` for the planning docs;
      - the pre-commit guard;
      - `share-check`;
      - sharing a `git archive` of HEAD.
    - **The licence:** AGPL-3.0 (owner, 1a).
    - **The medical-device framing.** Mitigated by:
      - free, source only;
      - no hosting, branding or claims;
      - the clinician framing;
      - "not medical advice".

      Before sharing beyond people the owner knows, get advice.
17. **Losing the Drive account, or a destructive sync.** The external encrypted backup, taken after importing the phone logs.
18. **Files from Apple devices** (NFD names, AppleDouble files). Mitigated by NFC-normalized paths, the junk-file list, and fixtures for both.
19. **Disk encryption.**
    - **Desktop:** encryption is recommended, not required; leaving it off is a risk each user accepts. If it is off, wipe the disk or turn on BitLocker before repair, resale or disposal.
    - **Laptop:** encryption is required, and the `portable` check enforces it for Diagnoser's own commands. It can't cover files Drive synced before the check exists (Part C, item 1).

### 9. Open questions: facts to find, not owner choices
- **Data formats (settled in M1.0):**
  - Google Health Takeout: its folders, and whether each metric is CSV or JSON;
  - the in-app medical-records export: FHIR or PDF;
  - whether Garmin data reaches Google Health through Health Connect;
  - which Garmin export it is: the full account export ("Export Your Data"), whose layout matches `garmin.py` (7 Dec 2026);
  - the Genome file headers.
- **Machines (settled in M0):**
  - the laptop's Windows edition, which decides BitLocker or Device Encryption;
  - its Drive mode and path, and whether Drive already syncs My Drive there;
  - which values of `System.Volume.BitLockerProtection` mean "on", including under Device Encryption;
  - whether any raw root is a shortcut target under `G:`;
  - which temporary files Drive writes into folders.
- **Settled on 29 Nov 2026:**
  - **Machines:**
    - Windows 11 only, with Drive mirroring My Drive to the user folder or streaming it;
    - Macs are out of scope.
  - **Phones:** Android and iOS.
  - **Anthropic:** a consumer plan, such as Pro.
- **Agents, to test in M0:**
  - does a `read_file` deny on a path with a space match?
  - do `.agents/hooks.json` hooks load when a parent folder is opened?
  - what happens when a hook fails?
  - does the `""` matcher see every file and shell tool in the App, the CLI and the IDE?
- **Google Forms:** can a personal account limit a Form to named people?

### 10. Order of work
1. M0 on the desktop.
2. M0 on the laptop, when the owner adds it and BitLocker is on.
3. M1.0 and the OCR benchmark.
4. M1.1–M1.3, then M1.4 (§6.4), planned 4 Dec 2026.
5. M2a.
6. M2b.
7. M3, possible diagnoses.
8. M4, the brief.
9. M5, the follow-up scanner.
10. M6, the share kit.

Each milestone ends with a working command or page and its tests.

---

## Part C — Still open for the owner (recommendation first)
1. **When to encrypt the laptop:**
   - (a) **Now, if Drive for desktop already syncs My Drive to the laptop**, because the raw records would already be on its disk;
   - (b) when the repo is added. The tool enforces it from then on, but files Drive synced earlier stay unencrypted until then.
2. **Confirm the household reading:** two profiles, the owner and a second adult; both can see both; both have agreed.
3. **Owner actions before agents read data** (not choices): turn off Claude's training setting, and Antigravity's Enable Telemetry on each machine that runs it.

None of these blocks agreement on the plan.

Please critique as numbered points. If nothing remains, reply with `agreed`.

## Final Sign-Off

> **antigravity** (2026-11-29T20:37:34.870Z): Agreed 100% with Round 7 (Part B and Part C) with zero further changes.

All four points from critique #7 are cleanly resolved (and strengthened by widening the owner-only page/Form invariant with a CLI subcommand allowlist test, keeping no secret token on disk via `POST /_reopen` + dedicated agent-denied Edge profile, and extending the allowed-name guards to every managed folder including `private/`, `mappings/`, `inbox/`, and `refcache/`).

The round-7 Windows-only posture (two Windows 11 machines, `portable` BitLocker enforcement on the laptop vs. warning-only on the desktop, `G:\.shortcut-targets-by-id\` handling, NFC/AppleDouble resilience for uploads from Apple devices, and `platformdirs` + AGPL-3.0 share kit) is internally consistent, fully aligned with `README.md` Decisions 1–14 and the owner's follow-up answers, and Part B is self-contained and ready to commit as `PLAN.md`.

Part C's remaining owner confirmations (laptop encryption timing if Drive already syncs there, confirming the two-profile mutual-visibility/consent reading, and toggling off Claude training + Antigravity Enable Telemetry before agents read health data) are concise and non-blocking for finalizing the plan.
