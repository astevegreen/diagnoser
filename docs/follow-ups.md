# Follow-ups

Owner decisions and the backlog. Tick an item off, or delete it, once it is resolved. Decision lists hold only what needs the owner (scope, money, identity, accounts, deleting data, anything medical), each with a recommendation, except that a new medical question carries none; a technical default an agent picks is recorded in its commit.

## Owner decisions open

- [x] **Merging M0 and M1.0 into `main`.** M0 and M1.0 up to `c48ec25` reached `main` without a PR, before #1. Decided 29 Nov 2026: the owner accepted `main` as it is, with one review by the `reviewer` agent of M0 (`a2f2688..67d4f32`) and of M1.0 (`67d4f32..c48ec25`). Its fixes land as ordinary PRs. The rest of `m1-inventory` (the inventory excludes and the OCR engine pick) lands by its own PR, which waits for the owner.
- [x] **A GitHub remote.** Decided 29 Nov 2026: a private repo, `astevegreen/diagnoser`, with a "Protect main" ruleset that requires the `test` check. It holds code only, never data. Changes land by pull request (AGENTS.md, Git).
- [ ] **A Remote Control server for Diagnoser** (root holds it back). `.worktreeinclude` copies the guard files into worktrees made by the desktop app, `claude --worktree` and subagent `isolation: "worktree"` (documented, code.claude.com/docs/en/worktrees: "every worktree Claude Code creates with git"). For Remote Control's worktree spawn mode it isn't documented. Recommend testing it once before turning the server on: start a Remote Control worktree session, check that `.claude/settings.local.json` and `.agents/hooks.json` are there, and that the guard refuses a command naming `.local`.
- [x] **FHIR imports skip the review screen** (`feat/fhir-import`, 30 Nov 2026). Decided 3 Dec 2026 (option 1) and built in `feat/fhir-spot-check`: the Spot check page shows up to 10 lab rows and 3 rows of every other table of each FHIR document, the same sample at every visit; a corrected version waits again. PLAN §6 M1.1 says the Google Health records are "spot-checked". For now `import` writes each bundle straight to `verified/` (with `verified_at` empty), because the values are already structured. Options: 1. keep that, and spot-check FHIR documents on the review page once it exists, by sampling (recommended: no transcription to verify, and the de-duplication against the vendor PDFs surfaces disagreements); 2. send every FHIR document through `staging/` and the full review screen; 3. keep it as is with no spot check.
- [ ] **Which Gemini model extracts** (money; `feat/extraction-contract`, 30 Nov 2026). Option 1 approved 3 Dec 2026, but Google's deprecations page (read 3 Dec) says both 2.5 models were retired on 1 Dec 2026, with requests routed to `gemini-3.5-flash-lite` and `gemini-3.8-flash`, and lists no stable Pro model. So the owner is asked again which models, before the first `extract`. The default is `gemini-2.5-flash` (`transcribe.DEFAULT_MODEL`); the cache keys on the model, so changing it re-extracts. Options: 1. keep Flash, and use a Pro model only for the second pass of poor scan pages (recommended: the cheapest, and the same-row and local-OCR checks catch misreads); 2. Pro for every page (better on hard scans, several times the cost); 3. Flash only, with no Pro at all.
  - On the first owner-run `extract`, check one document goes through: the schema forbids extra keys (`additionalProperties: false`), which google-genai 3.6.1 lets through to the Developer API, but no test can prove the real API accepts it without a real call.
- [x] **How a Genome sample links to a profile** (`feat/genome-pgx-import`, 30 Nov 2026). Decided 3 Dec 2026 (option 1): the key stays in `profiles.toml`; setting it on the page is in the backlog below. The Genome repo names each sample folder after a first name, so the link can't live in code. For now each profile in `private/profiles.toml` takes a `genome_sample = "<folder>"` key, edited by hand (the default taken; it is one line to change). Options: 1. keep the key in profiles.toml, and later set it on the page beside the other profile settings (recommended: one place for profile data, already private, and `import` reads it); 2. copy the card into `inbox/` by hand and assign it on the page like any other document (no link to keep, but a manual step per Genome run); 3. a mapping kept only on the page, in its own private file.
- [x] **The collection date when a report prints none per row** (`feat/review-page`, 30 Nov 2026). Decided 3 Dec 2026 (option 1) and built in `feat/collected-prefill`: the review screen offers the document's date, marked, and saves only what the form sends. A correction isn't prefilled. Most reports print one date for the whole document, so a staged row's "Collected" field is often empty. De-duplication and the trend charts group by the collection day, so a row without one is never matched against its FHIR copy. For now the field is left empty for the owner to fill (the default taken: nothing is assumed). Options: 1. prefill "Collected" with the document date on the review screen, so the owner sees it and can change it before verifying (recommended: one keystroke less per row, and nothing is saved that the owner didn't see); 2. fall back to the document date in `rebuild` when a row has none, without showing it; 3. keep it empty and type it by hand.
- [x] **Clearing `query`, `doc`, `map propose` and `regimen propose` for agents on real data** (`feat/query-doc`, 30 Nov 2026; `map propose` added by `feat/map-confirm`, `regimen propose` by `feat/regimen-propose`). Decided 6 Dec 2026 (option 1): owner verified scrubbed `query` output on real data and cleared `query`, `doc`, `context`, `label`, `brief show`, `map propose`, and `regimen propose` in `AGENTS.md` (`rebuild` and `record-differential` remain owner-run). `map propose` reads the cache to check the test name is there, and appends a proposal event that changes nothing until you confirm it on the Mappings page. `regimen propose` appends a proposed medication-log entry (a name, kind, ingredients, dose, dates and the `doc_id` it was read from; no free text) that `rebuild` lists as an open reconciliation item; the log and `regimen_on` stay unchanged until you confirm it on the Medications page. `query` and `doc` now run, behind the settings gate and the encryption check. They read the cache through a read-only connection and a column allowlist (no facility, clinician or file hash), and scrub every cell. Since #90 `query` also reads the structured part of the issue, medication and Garmin tables, so the decision covers those too. Options: 1. clear all four once you have run `rebuild` on real data and looked at `query "SELECT * FROM documents LIMIT 5"` yourself (recommended: you see exactly what an agent would see first); 2. clear them now; 3. keep them fixtures-only until M2.
- [x] **Which label paragraphs an agent reads for an issue's body system** (medical; `feat/label-cache`, 30 Nov 2026). Decided 30 Nov 2026: leave `labels.BODY_SYSTEM_TERMS` empty. The excerpt of `diagnoser label <item>` keeps the boxed warning and the `drug_interactions` paragraphs that name another active or recent drug of the profile or a CYP enzyme among its PGx genes; adverse reactions and warnings stay out of it, and `--full` shows them. Revisit only if the owner asks.

### From the 1 Dec 2026 overnight run

Decided 1 Dec 2026, the owner: "I approve all the recommendations from the decisions for owner." That covered the newest ten of this list, as summarised for the owner (the usage-push summary, question 13). Four of them needed the owner's own input. The out-of-range marker's wording came on 2 Dec 2026. The owner is researching the other three before answering, so they stay off: the red-flag rules, the flare threshold N, and the drift band with the `character` vocabulary. The other items here weren't in that summary and stay open.

- [x] **Which profile owns Garmin exports** (#43). Decided 1 Dec 2026 (approved recommendation): `garmin = true` on the owner's profile only. `garmin.run_import` already works that way (none or two such profiles leave the zip in `inbox/`); the `profiles.toml` template and `garmin.py` say so. The owner sets `garmin = true` in their own `private/profiles.toml` if it isn't there.
- [ ] **What goes in `followups.TERMS`** (#42). It maps a panel's printed terms to LOINC codes for the follow-up scanner; empty, the scanner matches by code and printed name only. Options: 1. leave it empty for now (recommended); 2. the owner fills it.
- [ ] **Preselecting the scanner's first suggestion** (#42). The trends page preselects the first suggested document in "answered by" (a dismissal never records it). Options: 1. keep the preselection, marked as a suggestion (recommended); 2. mark the suggestion only, with nothing preselected.
- [x] **Name and date of birth on the brief** (#47). Decided 1 Dec 2026 (approved recommendation): filled in at export from `private/profiles.toml` (`brief_name` or `display_name`, and `birth_date`), into `brief.html` and `brief.pdf` only (#59). The owner adds `birth_date` to their profile. Where `render` runs, CLI or page, is the separate item below.
- [ ] **The brief's drift band and baseline** (medical; #47). How wide the "drifting" band around a person's baseline is, and how the baseline is computed. `brief.BASELINE_BAND` stays `None` until the owner decides, so drifting values within range aren't listed. Options: 1. the owner sets the band and the baseline rule; 2. leave it off, as now. No recommendation: it is medical.
- [x] **The brief's label** (#47). Decided 1 Dec 2026 (approved recommendation): the header reads "Prepared by the patient · not medical advice" (#59).
- [ ] **`brief render` in the CLI or on the page** (#47). PLAN §4.5 lists only `brief show` and `brief questions` for agents. Options: 1. add `render` to the §4.5 write list, or move it to the page (recommended; agents aren't cleared to run it on real data either way); 2. leave it in the CLI, off the list. Update (7 Dec 2026): the Briefs page now has Save as PDF, so the page half of option 1 exists; whether to drop the CLI command is still the owner's call.
- [x] **"out of range" in the brief's Flag column** (#47). Decided 2 Dec 2026: the marker reads "computed: outside printed range" (#107). When the lab printed no flag, the column shows the computed text "out of range", which a reader could take for the lab's own flag. Options: 1. a separate marker for computed values, worded by the owner (recommended); 2. keep the computed text in the Flag column.
- [ ] **Keeping the `query` allowlist strict** (#45). Text functions such as `substr`, `lower` and `upper` are denied by name. Options: 1. keep it strict (recommended); 2. allow `substr` on dates; 3. allow `lower` and `upper` once the detectors are case-insensitive.
- [ ] **A malformed Genome card blocks a backup** (#50), as it blocks `import`. Options: 1. keep it (recommended: it matches "backup runs import"); 2. warn only.
- [ ] **An unmatched FHIR bundle blocks every backup** until the owner assigns it on the page (#50). Options: 1. keep it, per PLAN 12a (recommended); 2. archive anyway, which means rewording PLAN §4.4 and §7.
- [x] **A known identity in `analyte_raw` still blocks staging** (#53). Decided 1 Dec 2026 (approved recommendation): `extract` stages the document with that lab row's unscrubbed fields blanked and the row flagged `identity_in_row`; the review screen asks the owner to tick Drop, and verify refuses the row until then (#60). An identifier anywhere else still stages nothing.
- [ ] **The red-flag rules and banner wording** (medical; #55). Approved 1 Dec 2026 (option 1), waiting on the owner's table of rules and wording. `redflags.RULES` is empty. Options: 1. the owner supplies a table of rules and wording, coded with a test per case (recommended); 2. leave it empty until M3.
- [ ] **What counts as a "flare"** for `regimen_near` (medical; #55). Approved 1 Dec 2026 (option 1), waiting on the owner's N. Not wired. Options: 1. severity N points above the baseline, with N picked by the owner (recommended); 2. a flare the owner marks by hand.
- [x] **Stiffness in minutes** (#55). Decided 1 Dec 2026 (approved recommendation): `setup()` makes the Form's "Stiffness (minutes)" question required, a whole number of minutes; import quarantines any other answer, and an older response without one keeps it unknown (#58).
- [ ] **A fixed vocabulary for `character`** (medical; #55). It is free text for now. Options: 1. a fixed list the owner supplies; 2. keep free text. No recommendation: it is medical.
- [x] **The Form's Issue and Item dropdowns merge both profiles' titles** (#55). Decided 1 Dec 2026 (approved recommendation): one Form per profile, served by one script through the `FORMS` script property; the Form a response came from names its profile (#58).
- [ ] **Owner: redeploy the phone Forms.** `phone/Code.gs` changed in #55 (the Issue dropdown), #58 (one Form per profile, stiffness in minutes) and #98 (a date left empty is the phone's day: check the script's time zone; until it is redeployed, an empty date stays the UTC day). Follow `docs/phone-form.md`, "Moving from the single Form", and run `uv run diagnoser import` before switching.

### From the 2 Dec 2026 autonomous run

- [ ] **CI minutes** (money). The repo is private and `test` runs on `windows-latest`, whose minutes GitHub counts double against the plan. Runs added up to about 1,020 minutes from 30 Nov to 2 Dec, 16:10 UTC. An agent can't read the billing page. Approved 2 Dec 2026 (option 1), waiting on the owner's look. Options: 1. the owner looks at github.com/settings/billing first (recommended); 2. drop the run on each push to `main` (about half the minutes; two PRs merged close together would then be tested only apart); 3. leave it as it is. The runs themselves are much shorter since #94 and #99.
- [x] **#100 and #106 merged without the `held` label that CLAUDE.md's step 3 asks for.** In both, the reviewer still found a blocker after the first fix pass; each was fixed and the last pass was clean (#68 passed on its third look, so it may be a third case; the texts of #62 to #99 show no other), so the coordinator read the rule as "no blocker left" and turned auto-merge on. Decided 2 Dec 2026 (approved recommendation): both stay merged, and the owner reads them when convenient. Reverting #106 would unmask the names in `profiles.toml` again.
- [x] **When step 3's `held` applies.** Decided 2 Dec 2026 (approved recommendation): as written: a blocker found after the first fix pass holds the PR, even if a later pass is clean. #108 was held under it until the owner had it merged.
- [x] **Merging #80**: the README's Decisions move to `docs/owner`, and its examples become generic, for a copy that can be shared. Decided 2 Dec 2026 (approved recommendation): merged.
- [x] **Merging #103**: the `/differential` prompt, with PLAN §5.3's wording rules. Merged 2 Dec 2026 on the owner's word ("Merge both", #103 and #108). Running it on real data still waits on the entry below on clearing `context`, `doc`, `label`, `rebuild` and `record-differential`.
- [x] **Merging #108**: a listed identifier is masked in its other spellings too (separators dropped or changed, a phone number with or without the country's 1). Merged 2 Dec 2026 on the owner's word ("Merge both"), after one more review: it found nothing that `main` masked then and #108 shows, one missing test (a phone number listed with the country's 1; added, with no review after it) and one trade-off its text left out (added). The trade-offs are in the backlog below.
- [ ] **Clearing `context`, `doc`, `label`, `rebuild` and `record-differential` for real data** (#103), so `/differential` can run on it. Options: 1. not yet: read the prompt and the Possibilities page (#101) on fixtures first (recommended); 2. clear them in AGENTS.md now.
- [ ] **PubMed searches from `/differential`** (#103). Options: 1. none, only papers the owner gives it (recommended, the default now: a search would carry health terms out); 2. allow them, with words the owner types.
- [ ] **What reopens something ruled out** (medical; #95). Options: 1. anything dated after the ruling, check-ins included (the default now); 2. only a test, imaging or a document. No recommendation: it is medical.
- [ ] **Which labs a differential sees** (medical; #85). Options: 1. the newest six results of every test, unfiltered (the default now); 2. relevance rules the owner supplies. No recommendation: it is medical.
- [ ] **How long a one-time medication counts as current** (medical). An item with the frequency `once` (an injection, say) stays current until a stop is logged. Options: 1. the owner sets a number of days per item; 2. keep it until a stop is logged (the default now). No recommendation: it is medical.
- [ ] **Drafted questions on the brief** (#75). Options: 1. print the newest draft with its date and no expiry (recommended, the default now); 2. the owner confirms a draft on the page first; 3. drop a draft after a set number of days.
- [ ] **Wrapping the brief's other cells** (#71): test names, values, allergies, follow-ups. Options: 1. keep the ellipsis (recommended, the default now); 2. wrap them, with fewer rows on the page.
- [ ] **`docs/follow-ups.md` in the shared copy** (#70). Options: 1. add it to `export-ignore` (recommended: it is a working list about this household's setup); 2. leave it in (the default now).
- [ ] **`share-check` runs only in a terminal or on the page** (#70), so an agent can't use its counts to guess an identity. Options: 1. keep it (recommended, the default now); 2. let agents run it.
- [ ] **`share-check` reads files, not commit messages, authors or branch names** (#70). Options: 1. keep it (recommended: the shared copy is an export without history); 2. check them too.
- [ ] **`share-check`'s review terms leave out `exclusions.match_label` and `hypotheses.label`**, as PLAN's M6 list does. Options: 1. add both (recommended: a ruled-out or suspected condition is health information); 2. leave them out.
- [ ] **The fixtures use the example condition the README had before #80**, which `docs/owner/decisions.md` still names. Options: 1. swap it for an unrelated made-up one (recommended); 2. leave it.
- [ ] **UTC times on imported results** (#100). A result drawn in the evening carries the next day's date in UTC, so it doesn't join its printed copy. Such pairs are listed on the Duplicates page. Options: 1. `import` converts to one time zone per profile, set in the machine config (recommended: de-dup and charts then use the local day); 2. the owner joins such pairs by hand.
- [ ] **`<` and `>` results in the brief** (medical; #106). The brief now lists a result like ">1000" or "<0.01" when every value it allows is outside its printed range, the rule the review screen uses. #47 left such results out unless the lab had flagged them. Options: 1. keep it (the default now); 2. leave them out again (one line in `brief._outside`). No recommendation: it is medical.
- [x] **Units on the Garmin page** (#79). Decided 2 Dec 2026 (approved recommendation): km and min/km, since the files are metric. The page already shows them.
- [ ] **Units against IU** (medical). Reconciliation lists "10 units" against "10 IU" as a mismatch to answer. Options: 1. the owner names the ingredients for which the two are the same; 2. keep listing them (the default now). No recommendation: it is medical.

### From the 4 Dec 2026 design talk

- [x] **Other health-data sources** (Whoop, Mira, Google Health and the like). Decided 4 Dec 2026: one general importer, with a mapping file per source that the owner writes once and confirms on the page, and no code per platform. Written into PLAN §6.3 and M2c; built with M2c, when a second wearable source is first needed.
- [ ] **Which metrics go in the metric table** (PLAN §6.3), and their standard units, when the first mapping file is written. Options: 1. only what the first source's mapping needs, adding more as each source arrives (recommended: no metric nobody imports); 2. a broad list up front.
- [x] **Apple Health: not for now** (owner, 5 Dec 2026). Its `export.xml` isn't a CSV, and its clinical records are single FHIR resources the FHIR import skips. Nothing is built for it: portal records come in as PDFs.
- [x] **Machine-readable records** (lab CSVs and TSVs, Markdown and plain-text notes; HTML and DOCX later). Decided 4 Dec 2026: they come in as they are, never printed to PDF and scanned; the plan was agreed with Antigravity over agent-bridge. The owner's answers: they go in the raw roots; a mapped lab table gets the full review for the first file under a new or changed mapping, for any file where a check fired and for any reopened document, and a 10-row spot check otherwise; each text document is marked written by a clinic or lab, or by the owner; and lab values found only in the owner's notes go into the trends and the brief, marked as the owner's (medical, the owner's call). Written into PLAN §6.4 and M1.4; built in its steps S1 to S7.

### Pipeline speedups (4 Dec 2026)

- [x] **Docs-only fast path in CI** (item H of the merge-latency report; the owner approved "A-F and H"). A pull request that changes only notes (Markdown or text under `docs/`, or Markdown at the root, apart from CLAUDE.md, AGENTS.md and docs that a test reads) skips pytest and the tool tests. The data path guard still runs on every change, and pushes to main run everything. Landed in #118; this entry was the proof PR.

## Shared tooling (chore/shared-tooling, 29 Nov 2026)

What `.worktreeinclude` and the settings do, from the claude-code-guide answer (code.claude.com/docs/en/worktrees, 29 Nov 2026):
- It uses `.gitignore` syntax and copies only files that are both listed and gitignored. A `WorktreeCreate` hook replaces the default worktree logic and skips `.worktreeinclude`, so a hook added later must copy the two guard files itself.
- A desktop-app worktree session reads settings, hooks and agents from the **main checkout's** root; `CLAUDE.md` loads from the worktree. So `.claude/settings.json` and the agents take effect in desktop worktree sessions only once this branch is in the main checkout, and the guard there comes from the main checkout's `settings.local.json`.

- [ ] **Check after the merge that both hook sets fire in one session.** Verified on 29 Nov: each new hook script gives the right answer on its own (`hookspath-ask.mjs` asks on `git config core.hooksPath …` and passes `git status`; `handoff-nudge.mjs` exits 0), and the guard refused live in this worktree's desktop session. Not verified: `hookspath-ask` firing live beside the guard, because this desktop worktree session takes hooks from the main checkout, and a headless `claude -p` test was refused by auto mode. Claude Code merges hooks from every settings file, so both should run. In the main checkout after the merge, `git config --get "core.hooks""Path"` should ask, and a command naming `.local` should still be refused.
  - A session whose project folder is a worktree cut before this branch has no `tools/hooks/*.mjs`. There `node` exits 1, which Claude Code treats as a non-blocking error, so `hookspath-ask` is silently off. The `core.hooksPath` ask rules in `.claude/settings.json` still apply.

### Left out, and why
- [x] **GitHub pieces, added with the private repo (29 Nov):** CI (`test`, on Windows), Dependabot and its auto-merge workflow, the PR template, the `held` label. Still out: Sonar (part of the second look the owner turned off) and a tracked `pr-watch.mjs` (the owner's user-level CLAUDE.md runs it).
- [ ] **No Antigravity second look** (owner, 29 Nov): `agy.mjs`, `gemini-audit.mjs`, `second-look*`, `rails.mjs`, `GEMINI.md` and `.agents/rules` stay out. The plan was agreed with Antigravity over agent-bridge, and its usage is nearly spent.
- [ ] **`quick-check.mjs`** (JS lint on edit): Diagnoser's code is Python, and the `tools/` copies are tracked byte-for-byte from the other repos.
- [ ] **`env-check.mjs`**: `uv run diagnoser doctor` covers the machine checks.
- [ ] **A Stop gate:** flashcards has none, and root decides on one verify command on 5 Dec.
- [ ] **`worktree-guard.mjs`**: not part of this port; revisit if parallel sessions start editing the main checkout by mistake.
- [ ] **A `.githooks` pre-push:** setting `core.hooksPath` would stop `.git/hooks/pre-commit` (the data guard) from running, and CI runs the same tests on every PR. `hookspath-ask.mjs` and the ask rules make any `core.hooksPath` change ask first.
- [x] **CI doesn't run the data guard.** Done 30 Nov 2026 (`chore/ci-path-guard`): CI's `test` job runs the path rule (`python -m diagnoser.guard.precommit --paths`) over each change's files. The content rule still needs this machine's config, so only the hook runs it; a content bypass is caught by the reviewer and the PR's privacy check.

## From the M0 and M1.0 review (29 Nov 2026)

- [x] **Backup holds the whole archive in memory.** Done 30 Nov 2026 (`fix/backup-streaming`): `backup` streams a tar of each file, read in chunks, through an OS pipe into age's stream encryptor (`pyrage.encrypt_io`). The ciphertext goes to a temporary file on the destination, renamed into place only when both sides finish. No plaintext touches a disk, and memory stays at a few chunks whatever the size.

## From M1.2 digital extract (30 Nov 2026)

- [x] **"Drop this row" for a verified document.** Done 1 Dec 2026 (#53): the owner can drop a wrong row from a verified document. It was recommended so a known identity in a test name could be cleared without a CLI step.
- [x] **A known identity in a test name refuses the whole document.** Done 1 Dec 2026 (#60). `extract` scrubs free text, the facility and the clinician, but not `analyte_raw` or units, which the checks match against the page. A known name or ID there used to refuse the whole document; now that row's unscrubbed fields are blanked and the row is flagged, so the document reaches the review screen and the owner drops the row.

## From M1 normalize (30 Nov 2026)

- [x] **The de-dup override needs its control on the page.** Done 30 Nov 2026 (`feat/dedup-override`): a Duplicates page lists each group `rebuild` joined and each near miss (same code and day, different documents, counted twice). "Keep this one", "Not the same result" and "Same, keep the first/second" append `dedup_override` events, which `rebuild` applies.
- [ ] **The unit table covers only the fixtures' tests.** `normalize.UNITS` has four LOINC codes (A1c, LDL, TSH, CRP). Each real test the owner maps on the page needs its standard unit and factors added in a PR, or it stays "not in the table" and out of the trend's standard series. The Mappings page (`feat/map-confirm`) shows "no standard unit yet" beside each confirmed code the table lacks, so that list is the to-do for this item.

## From M1 review page (30 Nov 2026)

- [x] **Reopen a verified document** for a correction (revision 2). Done in `feat/reopen-verified`: a Correct button on the trends timeline reopens it with its values prefilled, and Verify writes the next revision with a `document_revised` event. `verified/` holds one file per document (PLAN §4.4), so the earlier revisions are kept in full in the staging file under `revisions`.
- [x] **The FHIR spot-check on the page.** Done 3 Dec 2026 (`feat/fhir-spot-check`).
- [x] **The de-dup override control.** Done 30 Nov 2026 on its own Duplicates page (`feat/dedup-override`), linked from the home page.
- [x] **Confirm conditions, allergies, imaging and notes on the screen.** Each table (conditions, allergies, imaging studies, notes, follow-ups) has editable rows with a Drop box on the review screen, checked against its required field, the due date format and the allergy basis; extract checks on any table are shown on its row.
- [x] **The advisory `locks/verify.lock`** (PLAN §4.4): warn when verification is running on the other machine. Done in `feat/verify-lock`: the review screen writes the machine and time, and warns when another machine's lock is under 15 minutes old. It never blocks; the second verify of one document is still refused as already verified.
- [x] **The stale-cache window after a drop or correction** (#53). Done 2 Dec 2026 (#72, #90): a decision names its row by the row's content, so the old numbering no longer matters.

## From M1 query and doc (30 Nov 2026)

- [x] **Free text in `events.payload`.** Done 1 Dec 2026 (#53): `payload` and `follow_ups.reason` are out of `READABLE`, since no agent reader needs them. They were scrubbed for known identifiers and patterns on the way out, but an owner-typed note could name someone the identities file doesn't list (a clinician, a relative).

## From M1 trends (30 Nov 2026)

- [x] **Closing a follow-up.** Done 30 Nov 2026 (`feat/follow-up-close`): each open follow-up on the trends page has Close and Dismiss, an optional "answered by" picked from the profile's later documents, and a short reason (checked by the scrubber). The page appends a `follow_up_closed` event and drops the follow-up at once; `rebuild` sets `status`, `closed_by_doc` and `reason`, the last event winning.
- [x] **Chart size:** the chart page loads `plotly.min.js` once from `/static/plotly-<hash>.min.js`, cached as immutable, with its SRI hash in the chart's CSP; still local, so it opens offline.
- [x] **Dark theme for the chart page:** the chart follows the system theme by CSS alone (transparent backgrounds, dark text and grid overrides).

## From M2a phone import (30 Nov 2026)

- [x] **A page for queued phone entries and aliases.** Done 1 Dec 2026 (#54): a page lists the `phone_unmatched` events `import` queues (an item name that matches no log entry or alias, or a ticked "current list" name that no longer matches), and maps each to an item, saving the alias in `mappings/aliases.json`, or dismisses it. Before it, nothing showed them and nothing wrote the aliases file.
- [x] **"Add a new item" from the phone queue.** Done 2 Dec 2026 (#68): the queue adds the item and maps the entry in one step.
- [x] **A page to view, change or remove a saved alias.** Done 2 Dec 2026 (#68).
- [x] **Alias versus log-name precedence.** Done 2 Dec 2026 (#68): an alias the owner saved by hand wins over a log name, for queued and later entries alike.
- [x] **`backup` doesn't run the phone import first.** Done 1 Dec 2026 (#50): `backup` imports the inbox before it archives. `backup.import_inbox` was still the M0 stub (PLAN §4.4 says backup imports first), so phone JSON left in `inbox/phone/` wasn't imported before the archive was taken.

## From M2a RxNav (30 Nov 2026)

- [x] **RxNorm for regimen items.** Done in the same PR once `feat/regimen-schema` merged: `pending_names` includes each item's ingredients, and `rebuild` fills their `rxcui` in `rxcui_ingredients` from the cache.
- [ ] **The first real `import --refs`** sends drug names to RxNav (PLAN §5.2 allows names only). The tests replay hand-written responses in RxNav's documented shape. Check the first real lookups resolve as expected (an ingredient to itself, a product to its ingredients) before relying on the codes.

## From M2a labels (30 Nov 2026)

- [ ] **The first real `import --refs`** also fetches openFDA labels for each regimen ingredient (names only). The tests replay hand-written responses in openFDA's shape. Check that a real label splits into numbered paragraphs (`7.1`, `7.2`, ...) as the filter expects, and that a 404 for an unknown name is cached as "no label".

## From M2a medication strip (30 Nov 2026)

- [ ] **Highlight signal-table pairs on the strip** (PLAN §5.2, M2b). `trends.SIGNALS` (LOINC to ingredient names) colours an item's bars on that test's chart; it is empty because the curated signal table, with a source cited per entry, is medical and the owner's. Which table the owner fills: "Two signal tables", in the 2 Dec 2026 backlog below.

## From M2a regimen propose (30 Nov 2026)

- [x] **Confirm an agent's proposal on the Medications page.** Done 1 Dec 2026 (#52): confirming a `regimen propose` row in the Reconcile section prefills the add-item and start forms from the proposal, writes the regimen events with `source = "reconciled"`, and answers the row (`reconciliation_answered`, action `confirm`, key `proposed:<proposal_id>`). Before it, those rows had Dismiss only.
- [x] **`match_item` and combination products.** Done 2 Dec 2026 (#81): a proposal matches the same product only, and a `reconcile_add` that stopped halfway finishes on retry.
- [x] **A brand logged with its ingredients box empty still matches its "Plus"** (#81): the stored item can't be told from a brand plus a strength. The owner can still use the add form. Done: `reconcile.match_item` refuses matching a brand without `"Plus"` against a `"Plus"` proposal when multiple ingredients are listed.

## From the review of #9 to #41 (1 Dec 2026)

- [x] **A content fingerprint for row identity.** Done 2 Dec 2026 (#72 for follow-up closures and page drops, #90 for de-dup decisions and medication answers).
- [x] **Small hardening.** Done 1 Dec 2026 (#56): a reopen takes the verify lock only once it succeeds; the chart route turns a `ValueError` into a 422; the collection-time message is clearer; the Medications page's add, start, change, stop, `reconcile_add` and dismiss-reason forms run the `Scrubber.survivors` check; `query` masks an integer cell that matches a known identifier's leading digits (4 or more), with the oracle docstring and upper-case query tests.
- [x] **Row-drop lock order.** Done 2 Dec 2026 (#64).
- [x] **Leading zeros in `scrub.masks_number`.** Done 2 Dec 2026 (#64): an identifier read as a number is masked without its leading zeros or with a decimal point.

## From M2b Garmin (1 Dec 2026)

- [x] **The Garmin import** (#43): weekly activity volume, HRV and training load from the archived exports. `rebuild` loads the Garmin tables (#51).
- [x] **Check the assumed export shape** (paths and fields; units below) against the first real export (PLAN §9). Done 7 Dec 2026: the owner's full export imported with the activity count matching Garmin Connect, no malformed records, and HRV and training load found.
- [ ] **Units on a real export:** the owner checks on the Garmin page that weekly distance, time and pace look right (centimetres and milliseconds converted to km and min/km). The archived zip can be extracted again if they don't.
- [x] **The Garmin page and the issue timeline.** Done 2 Dec 2026 (#67, #79).
- [ ] **Losing `private/import_key.txt`**, or both machines making one before Drive syncs it, counts activities twice. It is backed up with `private/`.
- [ ] **`biometrics_daily` has a single CREATE**, in `garmin.SCHEMA`: a later Google Health or phone loader must reuse it. PLAN §5.1's `v_biometrics_daily_unified` (the per-metric preferred-source view) isn't built; it matters once a second source exists.
  - **When two sources disagree on a day's value** (Garmin and Google Health giving different weights, say): decided 4 Dec 2026 (option 1). You pick one preferred source per metric on the page, as an event. The other source's value stays in `biometrics_daily`, and is shown beside it where the two differ by more than a set gap. Nothing is averaged. Build it with the second source (M2c), with a test for a day both sources hold. Proposed defaults, for the owner to confirm at M2c: the pick drives the charts, the issue timeline and `context`; until a metric has a pick, the view uses the only source that has it, and a metric with two sources and no pick is listed on the page rather than one being chosen. Open for the owner at M2c: how large the gap is for each metric. Weight isn't imported from any source yet: the Garmin import reads HRV and training load only.

## From M5 follow-up scanner (1 Dec 2026)

- [x] **The follow-up scanner** (#42): suggested answers on the trends page and the open-loops list, which the brief uses (#47).
- [x] **The "US" modality.** Done 2 Dec 2026 (#65): it no longer matches the word "us".
- [x] **"PET" can match the word "pet"** in the follow-up scanner (#65). It only produces a suggestion. Done: `"pet"` added to `followups.CAPITALS_ONLY`.

## From M4 brief (1 Dec 2026)

- [x] **The doctor-brief skeleton** (#47): a one-page PDF through Edge, with an appendix of the cited pages.
- [x] **Long cells are cut with an ellipsis.** Done 2 Dec 2026 (#71) for a medication's name and dose: they wrap, and the brief still fits one page. The other cells keep the ellipsis (an owner question above).
- [ ] **The one-page Edge test runs only locally.** It skips where Edge is absent, which may include CI.
- [x] **A page route for the brief.** Done 2 Dec 2026 (#76): a Briefs page lists a profile's rendered briefs and shows one.

## From M2b issues and check-ins (#55, 1 Dec 2026)

- [x] **Issues and check-ins** (#55): issue and check-in events, an Issues page, and the red-flag plumbing with an empty rule list.

- [x] **The issue timeline chart.** Done 2 Dec 2026 (#67): severity, training load, the medication strip, and markers for labs and imaging. Flares wait for the owner's N.
- [x] **`query.READABLE` has no issue or regimen tables.** Done 2 Dec 2026 (#90): the structured columns are in; the owner's free text stays out.

## From the 2 Dec 2026 autonomous run

**For the owner, before the next real run**
- [ ] **Update both machines before correcting a document** (#72). A decision names its row by content since #72 and #90; older code on the other machine would break that chain, and the decision would show as undone. Reload any open page after updating.
- [ ] **Check the first DSLD lookups** (#87: DSLD was never called, and its reply fields come from its documentation): at the first real `import --refs`, see that a common vitamin resolves and what an unknown name returns.
- [ ] **Follow the setup guide (#77) on a clean Windows machine.** Nobody has.
- [ ] **`share-check` on real data:** its review list also looks for health terms word by word, so it may be long.
- [ ] **The Briefs page's PDF link under the strict CSP:** the page images work; in the app's browser pane the PDF link opened a blank tab. Try it in Edge.

**Backlog**
- [x] **Set `genome_sample` on the page** (owner, 3 Dec 2026: later), beside the other profile settings. Done: `/settings/profile` on the home page edits `genome_sample` in `private/profiles.toml`.
- [x] **`rebuild` opens many small files slowly:** about 33 ms each on the loaded machine (3,686 files took 123 of 134 s). Done: `rebuild` reads staging, verified, and event files in parallel, batches document/event inserts, and uses `PRAGMA synchronous = OFF` + `journal_mode = MEMORY` on the temporary build database before atomic rename.
- [x] **`/trends` sends 926 KB on a large profile,** because each follow-up's picker lists every later document. Done: each follow-up's `<select>` lists only its suggested documents while a single shared `<datalist id="later-docs">` supplies all dated documents once.
- [x] **A handed-off Edge that never writes the PDF isn't ended** (#62). Done in #102: only the `msedge.exe` processes whose command line holds the throwaway profile's folder name are ended.
- [x] **A linked folder (symlink or junction) inside a raw root is left out of the backup** with no refusal (#84). Done: `backup._members` walks raw roots and refuses symlinks and junctions with `UserError`.
- [x] **A correction whose last write fails stays in the review queue,** with its Rows page closed, until the owner clicks Correct on Trends again (#97). Done: `review.is_reopened_current` is shared by `review.queue`, `rowdrop._reopened`, and `review.reopen`.
- [x] **A failed save goes back to `/review` without the typed values** when the staging file can't be read either (#97). Done: `review.fallback_screen` reconstructs the screen from the submitted form values.
- [x] **With `--fixtures`, the 500 page names the machine's log folder,** but the log is in the temporary demo tree (#97). Done: 500/503 pages name `state.ctx.logs_dir` when `state.mode == "fixtures"`.
- [x] **Attach a check-in without an issue to one.** The Issues page lists it (#98) and the red-flag rules read it (#104); nothing attaches it. Logging it again under its issue fires the same rule again, so two banners need acknowledging. Done: added `checkin_attached` event, `attach_checkin` action/form on `/issues`, and red-flag deduplication on attach.
- [x] **The issue timeline places phone check-ins by the UTC day** (#98): `local_date` isn't stored on check-in events. Done: `checkin_logged` events and `issue_checkins` store `local_date`, and `issue_timeline` uses it when present.
- [x] **A hand-written check-in event without an `id` shows its flag twice** once an issue claims it (#104). Done: `_dedup_claimed_hits` matches no-`id` check-ins by empty `event_id` and `ts`.
- [x] **Two saved aliases that differ only in inner spacing count as one** (#104): the later one in the file wins. Done: verified and tested that `load_aliases` and `save_alias` collapse inner-spacing variants with the later entry winning.
- [ ] **Phone answers from before #102 stay as they were:** events already queued aren't rewritten, and raw responses in `imports/phone/` are kept as sent. A queued name that was masked can only be dismissed, and a check-in whose issue title was saved before an identifier was listed stays unmatched until the issue is renamed.
- [x] **Text still unchecked at verify** (#102): `conditions.onset` and the medication-mention fields are free text, and a proposal's `dose_amount` isn't checked against listed numbers. A kept draft holding an identifier makes a re-extract of that document refuse. Done: `review.verify` checks `conditions.onset` and `med_mentions` fields with `free_text=True`, and `regimen_propose.propose` checks `dose_amount` against `Scrubber.masks_number`.
- [x] **Ruling out a possibility keeps its ICD-10 code, or its RxCUI when it has none, never both** (#101). One with only an allergen is ruled out by its label. Done: `possibilities.act` stores both `icd10` and `rxcui` when both are present.
- [x] **The count of decisions that can't find their row can be too high** (#105): a lost restore counts while any row of its table is dropped, and so does a lost de-dup decision that older code made again by position. It can also stay after the owner decides again, if the lost correction changed that same row; the printed line says so. Done: `untraced.count` resolves positional de-dup re-decisions to their row's current fingerprint so they clear an earlier lost de-dup decision.
- [x] **A decision in a folder whose profile isn't in `private/profiles.toml` applies to nothing** (#90). Done: `rebuild._load_events` skips event folders whose profile is not in `private/profiles.toml`.
- [x] **A follow-up form with no `row_key` is still accepted by position** (#72). Done: `followups.close` now requires `row_key` to match the row's current key.
- [x] **Event times and IDs have no shape check** in `_load_events` (#90). Done: `rebuild._read_events_file` validates event `ts` and `id` shapes and refuses non-scalar values.
- [ ] **A phone entry timed a second after its item can tie with another machine's start** (#91): it is queued, and nothing is lost. A ticked list naming an item added later can only be dismissed.
- [x] **The alias-name refusal has no test of its own** through reconcile add or proposal confirm (#68). Done: added tests in `tests/test_reconcile.py` and `tests/test_regimen_propose.py`.
- [x] **Printed doses still read wrongly** (#100): "6 - 2.5 mg tablets" also reads as 6 mg, and "class 2 to 3 25 mg" as 75 mg. Each matches only if the log holds that very number. Frequency isn't compared. Done: `dosetext` now strips `class 2 to 3` spans as noise and marks `"6 - 2.5 mg tablets"` unclear rather than reading `6 mg`.
- [ ] **More dose texts and ranges are left to the owner, by design** (#100): a strength alone ("40 mg/0.4 mL"), "2 tablets (20 mg)" and "1 tablet every 6 hours, max 4 a day" are listed as mismatches, and "<200 mg/dL (desirable)" gives no bound.
- [ ] **Trade-offs of the identifier spellings** (#108; the numbers are made up): a listed "12-345" leaves 12.345, which could be a lab value (agent commands mask it, as before); 8 digits that match a birth date with odd separators can be masked; part of a longer ID can stay beside a masked respelling ("[redacted]-01"); a respelling SQL reads as an exponent is missed, as before; a run of results whose digits match a listed ID of 7 digits or more can be masked; and a number that equals the first 5 or more digits of a long ID (a phone number also with the country's 1 in front) is masked, with the point in any place (a listed 415-555-0199 masks a step count of 41555 or 14155, and 415.55).
- [x] **`doctor` doesn't check `profiles.toml` as the agent commands do** (#106): with an empty file, or one missing a profile, "Scrubber list" can say ok while `query`, `doc`, `label`, `context` and `brief show` refuse. A group key in `identities.json` that isn't a profile (relatives, say) makes them refuse too. Done: `doctor._check_identities` runs `agent_scrub.for_agents` and fails whenever it refuses.
- [x] **The brief's count of open reconciliation rows can be behind** until `rebuild` (#106). Done: `brief.current` computes the live open count via `reconcile.open_rows_conn`.
- [x] **A dose can look like a birth date** (#106): with a birth date of 6 May 1980, "6 May 80 mg" prints as "[redacted] mg". It needs the exact day, month and two-digit year side by side. Done: `agent_scrub._birth_patterns` avoids matching a two-digit year followed by a dose unit.
- [x] **Printed ranges** (#92): "Hemoglobin, Whole Blood 14.1" beside "Hemoglobin A1c" still gives a false `value_from_other_row`, and a range printed in another unit than its value is compared as printed. Done: `checks._find_name` prefers comma-qualified matches over longer unqualified names, and `checks.check_flags` skips unit-mismatched ranges.
- [ ] **`context` sends every test's newest six results** (#85): which labs matter to an issue is a medical call. Flares aren't marked (the owner's N), genome findings aren't imported, and the owner's typed notes are in the bundle, so a name in neither `identities.json` nor `profiles.toml` isn't caught.
- [ ] **An allowlist of Garmin activity types** in `garmin.py`, at import and at load (#90). `query` leaves `activity_type` out until then; `context` shows one that hides a name as "other".
- [ ] **The `/differential` prompt has never been run with a model** (#103): only its structure and the commands around it are tested, on synthetic data.
- [ ] **`context`'s medication window is wider than PLAN's** (#85): it also takes items changed after the issue began. A context older than two days can't be recorded (#95).
- [x] **Two signal tables:** a differential reads `signals.TABLE`; the strip's highlight reads `trends.SIGNALS`. Done: `trends._add_strip` now reads `signals.TABLE` (still empty until the owner supplies entries).
- [x] **`brief show` can still print** a name in neither file, a short name without its middle initial, and a date like `04 17 79` (#75). Done: `agent_scrub` now matches space-separated two-digit-year dates and names with a dropped middle initial (names in neither file remain an owner-documented boundary).
- [ ] **The slow tests left alone** (#99): real Edge, RapidOCR and BitLocker runs, `test_share_check.py`'s git processes, and the 60 or so small files each fixture build writes.

## From the machine-readable records plan (4 Dec 2026)

Found while planning PLAN §6.4; not part of it.
- [x] **A FHIR document has no page check in evidence:** `record-differential` now refuses page citations on FHIR documents (`differential_record.py`).
- [x] **The PDF check misses a bound printed in its own column.** `check_lab_rows` now checks `ref_range` bounds when a row has no inline range and flags a single-occurrence value equal to a bound (`checks.py`).
- [x] **The PDF check flags a printed result without digits.** `check_lab_rows` now matches non-digit printed results (such as `"Negative"`) on the row (`checks.py`).

## UX Overhaul Roadmap (6 Dec 2026)

Informed by real first-time owner onboarding and trial analysis. Keep the stack light (plain HTML/CSS with minimal progressive enhancement, no heavy JS build).

### Phase 1 — Quick Wins & Everyday Friction
- [x] **Calendar date pickers and fixed-option dropdowns across all forms.** Use `<input type="date">` on every date input (Review, Medications, Issues, Check-ins, Setup), and replace free-text inputs with dropdowns/selectable options wherever only specific values belong (such as `Type` on `/review`).
- [x] **Auto-detect compact `YYYYMMDD` dates.** Recognize compact 8-digit dates (`YYYYMMDD`) in filenames and document headers during extraction (including local-only scrubbed notes) and accept `YYYYMMDD` in date inputs, normalizing to `YYYY-MM-DD`.
- [x] **Plain-English labels, helper text, and fast logging controls on Medications, Issues, and Check-ins.** Design every form for non-medical users: replace or explain medical terms (e.g., explain "Character" as "What does it feel like? e.g., dull ache, sharp, throbbing, burning"), make placeholder examples clearly distinct from prefilled values, add a 0–10 severity slider with plain-English anchors plus clickable sensation/trigger chips on Check-ins, and separate "Currently taking" vs. "Past" with unit chips (`mg`, `mcg`, `IU`) on Medications.
- [x] **Automatic database refresh after saves.** Automatically run `rebuild` (or offer a single "Verify & Save" flow) after verifying a record, confirming/editing medications, or logging an issue/check-in so users never have to remember to return to Setup and click **Update database**.
- [x] **Review queue & bulk workflow improvements.** Add a queue list view before opening record #1 (filename, date, type, PDF vs. Markdown, sort newest-first, spot duplicates), a **"Dismiss / Not a health record"** button on `/review`, a clean rendered Markdown viewer (with a raw-lines toggle), and a calm partial-progress indicator (e.g., *"6 of 45 verified — you can stop anytime"*) so partial review doesn't look broken or unfinished.

### Phase 2 — Guided Setup, Navigation & Privacy Confidence
- [x] **Top navigation bar and persistent profile switcher.** Replace the bare `← Diagnoser` link with grouped top navigation (**Home**, **Records**, **Health**, **Settings**) and an always-visible profile switcher with distinct per-person color accents so household members never log under the wrong profile.
- [x] **Action-oriented Home Dashboard.** Show active issues, a quick "Log a check-in" button, medications due for monthly confirmation, open follow-ups, and backup status instead of a technical link list.
- [x] **Zero hand-edited config files (excludes, missing files, folder summary).**
  - **GUI folder-exclude picker on `/setup`:** list subfolders inside configured raw roots with checkboxes (plus optional custom path entries) so users manage `[inventory] exclude` in the browser without editing TOML.
  - **Extension/glob patterns in `[inventory] exclude`:** support excluding by extension or pattern (e.g., `*.pdf` or `*.md`) when source PDFs and exported Markdown copies live in the same folder.
  - **GUI "Forget missing files" / per-folder dismiss on `/inventory`:** let users clear intentionally deleted files or dismiss a deleted subfolder (and avoid alarming over non-document web assets like `.js`, `.css`, `.map`, fonts).
  - **Grouped folder summary after scan:** show what folders and counts the app sees before extracting anything.
- [x] **Live progress bars, Cancel buttons, and batch/type controls.** Show live per-file progress ("X of Y files done") and a Cancel button for slow tasks (Scan, Extract, Import, Backup) instead of a spinning tab, and let `/setup/run/extract` extract a small test batch (e.g., 3–5 files) or filter by file type (Markdown vs. PDFs).
- [x] **Privacy & redaction confidence on `/review`.** Highlight `[redacted]` pills visually, add a **"Mask this everywhere"** quick-add box right on `/review` so newly spotted identifiers can be added to the Privacy list without leaving the page, and provide a **"See what AI sees"** scrubbed preview on verified records.
- [x] **Detailed inline setup help, progressive disclosure, and plain-English errors.**
  - Answer common questions beside each field on `/setup` and `/setup/run/extract`: name/ID normalization rules (no need for case/word-order variants; 7+ digit IDs and 10-digit US phones ignore punctuation; built-in SSN/email/phone/labelled-ID detectors), Genome sample folder-name-only syntax (e.g., `Alex`), when a Gemini key is optional vs. required, and a "paste only here, never in chat" reminder beside secret inputs.
  - Use progressive disclosure (focused current-step view or collapsible completed/future steps), calm low-alarm status language, and plain-English error messages with direct fix buttons instead of pointing to log files.

### Phase 3 — Visual Polish, Household & Multi-Device Harmony
- [ ] **Cohesive visual design & responsive layout.** Consistent cards, spacing, status color semantics (green/amber/blue/red), polished light/dark mode across every page, and clean half-screen/narrow-window support.
- [x] **Forgiving undo & edit safety net.** Easy undo or soft-delete for accidental clicks (dismissing a record, skipping, or logging a check-in with the wrong date). Done: a dismissal's banner has Undo and the Review page lists recently dismissed records with Restore (`document_restored`, the draft kept); a check-in can be dated up to 31 days back, and Undo or Remove takes one out (`checkin_retracted`) with Bring it back (`checkin_restored`).
  - [ ] A back-dated check-in still sorts by when it was logged (`ts`), so the timeline, the brief and evidence list it as the newest. Order check-ins by `local_date`, then `ts`, once the owner confirms that is how they read the timeline.
- [x] **Doctor Brief preview & one-click export.** Preview the one-page brief directly in the browser with section toggles and one-click PDF download/print. Done: Briefs has "Today's brief" with a box per section, Preview (the brief itself, with a Print button) and Save as PDF (rendered as `brief render` does, the unticked sections neither printed nor cited); a saved brief has Download PDF.
- [x] **Household, Phone Form, and Backup polish.** Align Google Form phone check-in labels and symptom choices 1-to-1 with the desktop Check-in screen, add a guided **"Add another person"** flow for spouse onboarding, and show a **"Last backed up X days ago"** badge with a one-click **Run encrypted backup** button. Done: the desktop Check-in and the phone Form share one list of labels and choices (`checkin_form.py`; Character and Triggers become tick boxes on the Form, two new short answers, and `setup` retitles older questions, see `docs/phone-form.md`); Setup has Add another person (next free token, phone emails, records folders, who may log for them, then the privacy list); the home backup card has Run encrypted backup once a page backup has remembered its folder.
  - [ ] The owner updates the phone Form: paste the new `Code.gs`, run `setup`, turn Character and Triggers into Checkboxes with Other, and add the two new questions (`docs/phone-form.md`, Phase 3 update).

