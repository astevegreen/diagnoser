# Follow-ups

Owner decisions and the backlog. Tick an item off, or delete it, once it is resolved. Decision lists hold only what needs the owner (scope, money, identity, accounts, deleting data, anything medical), each with a recommendation; a technical default an agent picks is recorded in its commit.

## Owner decisions open

- [x] **Merging M0 and M1.0 into `main`.** M0 and M1.0 up to `c48ec25` reached `main` without a PR, before #1. Decided 29 Nov 2026: the owner accepted `main` as it is, with one review by the `reviewer` agent of M0 (`a2f2688..67d4f32`) and of M1.0 (`67d4f32..c48ec25`). Its fixes land as ordinary PRs. The rest of `m1-inventory` (the inventory excludes and the OCR engine pick) lands by its own PR, which waits for the owner.
- [x] **A GitHub remote.** Decided 29 Nov 2026: a private repo, `astevegreen/diagnoser`, with a "Protect main" ruleset that requires the `test` check. It holds code only, never data. Changes land by pull request (AGENTS.md, Git).
- [ ] **A Remote Control server for Diagnoser** (root holds it back). `.worktreeinclude` copies the guard files into worktrees made by the desktop app, `claude --worktree` and subagent `isolation: "worktree"` (documented, code.claude.com/docs/en/worktrees: "every worktree Claude Code creates with git"). For Remote Control's worktree spawn mode it isn't documented. Recommend testing it once before turning the server on: start a Remote Control worktree session, check that `.claude/settings.local.json` and `.agents/hooks.json` are there, and that the guard refuses a command naming `.local`.
- [ ] **FHIR imports skip the review screen** (`feat/fhir-import`, 30 Nov 2026). PLAN §6 M1.1 says the Google Health records are "spot-checked". For now `import` writes each bundle straight to `verified/` (with `verified_at` empty), because the values are already structured. Options: 1. keep that, and spot-check FHIR documents on the review page once it exists, by sampling (recommended: no transcription to verify, and the de-duplication against the vendor PDFs surfaces disagreements); 2. send every FHIR document through `staging/` and the full review screen; 3. keep it as is with no spot check.
- [ ] **Which Gemini model extracts** (money; `feat/extraction-contract`, 30 Nov 2026). The default is `gemini-2.5-flash` (`transcribe.DEFAULT_MODEL`); the cache keys on the model, so changing it re-extracts. Options: 1. keep Flash, and use a Pro model only for the second pass of poor scan pages (recommended: the cheapest, and the same-row and local-OCR checks catch misreads); 2. Pro for every page (better on hard scans, several times the cost); 3. Flash only, with no Pro at all.
  - On the first owner-run `extract`, check one document goes through: the schema forbids extra keys (`additionalProperties: false`), which google-genai 3.6.1 lets through to the Developer API, but no test can prove the real API accepts it without a real call.
- [ ] **How a Genome sample links to a profile** (`feat/genome-pgx-import`, 30 Nov 2026). The Genome repo names each sample folder after a first name, so the link can't live in code. For now each profile in `private/profiles.toml` takes a `genome_sample = "<folder>"` key, edited by hand (the default taken; it is one line to change). Options: 1. keep the key in profiles.toml, and later set it on the page beside the other profile settings (recommended: one place for profile data, already private, and `import` reads it); 2. copy the card into `inbox/` by hand and assign it on the page like any other document (no link to keep, but a manual step per Genome run); 3. a mapping kept only on the page, in its own private file.
- [ ] **The collection date when a report prints none per row** (`feat/review-page`, 30 Nov 2026). Most reports print one date for the whole document, so a staged row's "Collected" field is often empty. De-duplication and the trend charts group by the collection day, so a row without one is never matched against its FHIR copy. For now the field is left empty for the owner to fill (the default taken: nothing is assumed). Options: 1. prefill "Collected" with the document date on the review screen, so the owner sees it and can change it before verifying (recommended: one keystroke less per row, and nothing is saved that the owner didn't see); 2. fall back to the document date in `rebuild` when a row has none, without showing it; 3. keep it empty and type it by hand.
- [ ] **Clearing `query`, `doc`, `map propose` and `regimen propose` for agents on real data** (`feat/query-doc`, 30 Nov 2026; `map propose` added by `feat/map-confirm`, `regimen propose` by `feat/regimen-propose`). `map propose` reads the cache to check the test name is there, and appends a proposal event that changes nothing until you confirm it on the Mappings page. `regimen propose` appends a proposed medication-log entry (a name, kind, ingredients, dose, dates and the `doc_id` it was read from; no free text) that `rebuild` lists as an open reconciliation item; the log and `regimen_on` stay unchanged until you confirm it on the Medications page. `query` and `doc` now run, behind the settings gate and the encryption check. They read the cache through a read-only connection and a column allowlist (no facility, clinician or file hash), and scrub every cell. AGENTS.md still clears only `doctor` and `inventory`, so no agent runs them on real data yet. Options: 1. clear all four once you have run `rebuild` on real data and looked at `query "SELECT * FROM documents LIMIT 5"` yourself (recommended: you see exactly what an agent would see first); 2. clear them now; 3. keep them fixtures-only until M2.
- [x] **Which label paragraphs an agent reads for an issue's body system** (medical; `feat/label-cache`, 30 Nov 2026). Decided 30 Nov 2026: leave `labels.BODY_SYSTEM_TERMS` empty. The excerpt of `diagnoser label <item>` keeps the boxed warning and the `drug_interactions` paragraphs that name another active or recent drug of the profile or a CYP enzyme among its PGx genes; adverse reactions and warnings stay out of it, and `--full` shows them. Revisit only if the owner asks.

### From the 1 Dec 2026 overnight run

Decided 1 Dec 2026, the owner: "I approve all the recommendations from the decisions for owner." That covered the newest ten of this list, as summarised for the owner (the usage-push summary, question 13). Four of them still need the owner's own input: the out-of-range marker's wording, the red-flag rules, the flare threshold N, and the drift band with the `character` vocabulary. The other items here weren't in that summary and stay open.

- [x] **Which profile owns Garmin exports** (#43). Decided 1 Dec 2026 (approved recommendation): `garmin = true` on the owner's profile only. `garmin.run_import` already works that way (none or two such profiles leave the zip in `inbox/`); the `profiles.toml` template and `garmin.py` say so. The owner sets `garmin = true` in their own `private/profiles.toml` if it isn't there.
- [ ] **What goes in `followups.TERMS`** (#42). It maps a panel's printed terms to LOINC codes for the follow-up scanner; empty, the scanner matches by code and printed name only. Options: 1. leave it empty for now (recommended); 2. the owner fills it.
- [ ] **Preselecting the scanner's first suggestion** (#42). The trends page preselects the first suggested document in "answered by" (a dismissal never records it). Options: 1. keep the preselection, marked as a suggestion (recommended); 2. mark the suggestion only, with nothing preselected.
- [x] **Name and date of birth on the brief** (#47). Decided 1 Dec 2026 (approved recommendation): filled in at export from `private/profiles.toml` (`brief_name` or `display_name`, and `birth_date`), into `brief.html` and `brief.pdf` only (#59). The owner adds `birth_date` to their profile. Where `render` runs, CLI or page, is the separate item below.
- [ ] **The brief's drift band and baseline** (medical; #47). How wide the "drifting" band around a person's baseline is, and how the baseline is computed. `brief.BASELINE_BAND` stays `None` until the owner decides, so drifting values within range aren't listed. Options: 1. the owner sets the band and the baseline rule; 2. leave it off, as now. No recommendation: it is medical.
- [x] **The brief's label** (#47). Decided 1 Dec 2026 (approved recommendation): the header reads "Prepared by the patient · not medical advice" (#59).
- [ ] **`brief render` in the CLI or on the page** (#47). PLAN §4.5 lists only `brief show` and `brief questions` for agents. Options: 1. add `render` to the §4.5 write list, or move it to the page (recommended; agents aren't cleared to run it on real data either way); 2. leave it in the CLI, off the list.
- [ ] **"out of range" in the brief's Flag column** (#47). Approved 1 Dec 2026 (option 1), waiting on the owner's wording for the marker. When the lab printed no flag, the column shows the computed text "out of range", which a reader could take for the lab's own flag. Options: 1. a separate marker for computed values, worded by the owner (recommended); 2. keep the computed text in the Flag column.
- [ ] **Keeping the `query` allowlist strict** (#45). Text functions such as `substr`, `lower` and `upper` are denied by name. Options: 1. keep it strict (recommended); 2. allow `substr` on dates; 3. allow `lower` and `upper` once the detectors are case-insensitive.
- [ ] **A malformed Genome card blocks a backup** (#50), as it blocks `import`. Options: 1. keep it (recommended: it matches "backup runs import"); 2. warn only.
- [ ] **An unmatched FHIR bundle blocks every backup** until the owner assigns it on the page (#50). Options: 1. keep it, per PLAN 12a (recommended); 2. archive anyway, which means rewording PLAN §4.4 and §7.
- [x] **A known identity in `analyte_raw` still blocks staging** (#53). Decided 1 Dec 2026 (approved recommendation): `extract` stages the document with that lab row's unscrubbed fields blanked and the row flagged `identity_in_row`; the review screen asks the owner to tick Drop, and verify refuses the row until then (#60). An identifier anywhere else still stages nothing.
- [ ] **The red-flag rules and banner wording** (medical; #55). Approved 1 Dec 2026 (option 1), waiting on the owner's table of rules and wording. `redflags.RULES` is empty. Options: 1. the owner supplies a table of rules and wording, coded with a test per case (recommended); 2. leave it empty until M3.
- [ ] **What counts as a "flare"** for `regimen_near` (medical; #55). Approved 1 Dec 2026 (option 1), waiting on the owner's N. Not wired. Options: 1. severity N points above the baseline, with N picked by the owner (recommended); 2. a flare the owner marks by hand.
- [x] **Stiffness in minutes** (#55). Decided 1 Dec 2026 (approved recommendation): `setup()` makes the Form's "Stiffness (minutes)" question required, a whole number of minutes; import quarantines any other answer, and an older response without one keeps it unknown (#58).
- [ ] **A fixed vocabulary for `character`** (medical; #55). It is free text for now. Options: 1. a fixed list the owner supplies; 2. keep free text. No recommendation: it is medical.
- [x] **The Form's Issue and Item dropdowns merge both profiles' titles** (#55). Decided 1 Dec 2026 (approved recommendation): one Form per profile, served by one script through the `FORMS` script property; the Form a response came from names its profile (#58).
- [ ] **Owner: redeploy the phone Forms.** `phone/Code.gs` changed in #55 (the Issue dropdown) and #58 (one Form per profile, stiffness in minutes). Follow `docs/phone-form.md`, "Moving from the single Form", and run `uv run diagnoser import` before switching.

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
- [x] **A known identity in a test name refuses the whole document.** Done 1 Dec 2026 (#60): the row is blanked and flagged instead, so the document reaches the review screen. `extract` scrubs free text, the facility and the clinician, but not `analyte_raw` or units, which the checks match against the page. If a known name or ID lands there, the survivor check refuses to stage the document, and the log names only the kind, so the document never reaches the pages where "drop this row" works. Waits on the owner decision "A known identity in `analyte_raw` still blocks staging".

## From M1 normalize (30 Nov 2026)

- [x] **The de-dup override needs its control on the page.** Done 30 Nov 2026 (`feat/dedup-override`): a Duplicates page lists each group `rebuild` joined and each near miss (same code and day, different documents, counted twice). "Keep this one", "Not the same result" and "Same, keep the first/second" append `dedup_override` events, which `rebuild` applies.
- [ ] **The unit table covers only the fixtures' tests.** `normalize.UNITS` has four LOINC codes (A1c, LDL, TSH, CRP). Each real test the owner maps on the page needs its standard unit and factors added in a PR, or it stays "not in the table" and out of the trend's standard series. The Mappings page (`feat/map-confirm`) shows "no standard unit yet" beside each confirmed code the table lacks, so that list is the to-do for this item.

## From M1 review page (30 Nov 2026)

- [x] **Reopen a verified document** for a correction (revision 2). Done in `feat/reopen-verified`: a Correct button on the trends timeline reopens it with its values prefilled, and Verify writes the next revision with a `document_revised` event. `verified/` holds one file per document (PLAN §4.4), so the earlier revisions are kept in full in the staging file under `revisions`.
- [ ] **The FHIR spot-check on the page**, once the owner picks an option in "FHIR imports skip the review screen".
- [x] **The de-dup override control.** Done 30 Nov 2026 on its own Duplicates page (`feat/dedup-override`), linked from the home page.
- [x] **Confirm conditions, allergies, imaging and notes on the screen.** Each table (conditions, allergies, imaging studies, notes, follow-ups) has editable rows with a Drop box on the review screen, checked against its required field, the due date format and the allergy basis; extract checks on any table are shown on its row.
- [x] **The advisory `locks/verify.lock`** (PLAN §4.4): warn when verification is running on the other machine. Done in `feat/verify-lock`: the review screen writes the machine and time, and warns when another machine's lock is under 15 minutes old. It never blocks; the second verify of one document is still refused as already verified.
- [ ] **The stale-cache window after a drop or correction** (#53). Until the next `rebuild`, a decision on a later row is recorded in the old numbering. Options: the pages refuse decisions on a document not rebuilt since, or decisions carry file positions.

## From M1 query and doc (30 Nov 2026)

- [x] **Free text in `events.payload`.** Done 1 Dec 2026 (#53): `payload` and `follow_ups.reason` are out of `READABLE`, since no agent reader needs them. They were scrubbed for known identifiers and patterns on the way out, but an owner-typed note could name someone the identities file doesn't list (a clinician, a relative).

## From M1 trends (30 Nov 2026)

- [x] **Closing a follow-up.** Done 30 Nov 2026 (`feat/follow-up-close`): each open follow-up on the trends page has Close and Dismiss, an optional "answered by" picked from the profile's later documents, and a short reason (checked by the scrubber). The page appends a `follow_up_closed` event and drops the follow-up at once; `rebuild` sets `status`, `closed_by_doc` and `reason`, the last event winning.
- [x] **Chart size:** the chart page loads `plotly.min.js` once from `/static/plotly-<hash>.min.js`, cached as immutable, with its SRI hash in the chart's CSP; still local, so it opens offline.
- [x] **Dark theme for the chart page:** the chart follows the system theme by CSS alone (transparent backgrounds, dark text and grid overrides).

## From M2a phone import (30 Nov 2026)

- [x] **A page for queued phone entries and aliases.** Done 1 Dec 2026 (#54): a page lists the `phone_unmatched` events `import` queues (an item name that matches no log entry or alias, or a ticked "current list" name that no longer matches), and maps each to an item, saving the alias in `mappings/aliases.json`, or dismisses it. Before it, nothing showed them and nothing wrote the aliases file.
- [ ] **"Add a new item" from the phone queue** (#54). Not built: the page points to Medications to add the item, then map it.
- [ ] **No page to view, change or remove a saved alias** (#54).
- [ ] **Alias versus log-name precedence** (#54). Log names win over aliases: if the owner maps a name to item X while it matches item Y by name, the queued entry goes to X but later imports go to Y.
- [x] **`backup` doesn't run the phone import first.** Done 1 Dec 2026 (#50): `backup` imports the inbox before it archives. `backup.import_inbox` was still the M0 stub (PLAN §4.4 says backup imports first), so phone JSON left in `inbox/phone/` wasn't imported before the archive was taken.

## From M2a RxNav (30 Nov 2026)

- [x] **RxNorm for regimen items.** Done in the same PR once `feat/regimen-schema` merged: `pending_names` includes each item's ingredients, and `rebuild` fills their `rxcui` in `rxcui_ingredients` from the cache.
- [ ] **The first real `import --refs`** sends drug names to RxNav (PLAN §5.2 allows names only). The tests replay hand-written responses in RxNav's documented shape. Check the first real lookups resolve as expected (an ingredient to itself, a product to its ingredients) before relying on the codes.

## From M2a labels (30 Nov 2026)

- [ ] **The first real `import --refs`** also fetches openFDA labels for each regimen ingredient (names only). The tests replay hand-written responses in openFDA's shape. Check that a real label splits into numbered paragraphs (`7.1`, `7.2`, ...) as the filter expects, and that a 404 for an unknown name is cached as "no label".

## From M2a medication strip (30 Nov 2026)

- [ ] **Highlight signal-table pairs on the strip** (PLAN §5.2, M2b). `trends.SIGNALS` (LOINC to ingredient names) colours an item's bars on that test's chart; it is empty because the curated signal table, with a source cited per entry, is medical and the owner's. Fill it from that table when M2b builds it.

## From M2a regimen propose (30 Nov 2026)

- [x] **Confirm an agent's proposal on the Medications page.** Done 1 Dec 2026 (#52): confirming a `regimen propose` row in the Reconcile section prefills the add-item and start forms from the proposal, writes the regimen events with `source = "reconciled"`, and answers the row (`reconciliation_answered`, action `confirm`, key `proposed:<proposal_id>`). Before it, those rows had Dismiss only.
- [ ] **`match_item` and combination products** (#52). It matches a two-ingredient proposal to a single-ingredient item, and hides the start form when that item is open; ranking or refusing such a match would tighten it. `reconcile_add` has the same two-append gap that confirm now closes.

## From the review of #9 to #41 (1 Dec 2026)

- [ ] **A content fingerprint for row identity** (#44). Owner decisions (`dedup_override`, `follow_up_closed`, reconcile keys) name a row by its position. Keying them on a fingerprint of the row's content, matched in `rebuild`, would let a correction that drops rows go through.
- [x] **Small hardening.** Done 1 Dec 2026 (#56): a reopen takes the verify lock only once it succeeds; the chart route turns a `ValueError` into a 422; the collection-time message is clearer; the Medications page's add, start, change, stop, `reconcile_add` and dismiss-reason forms run the `Scrubber.survivors` check; `query` masks an integer cell that matches a known identifier's leading digits (4 or more), with the oracle docstring and upper-case query tests.
- [ ] **Row-drop lock order** (#53). The drop-a-row path should take the verify lock as reopen now does, only after the change succeeds. Not done in #56.
- [ ] **Leading zeros in `scrub.masks_number`** (defence in depth). A known identifier with leading zeros (`CAST('0041…' AS INTEGER)` gives 41…), or one cast to REAL with a decimal point, slips past it. Strip leading zeros both when the set is built and when a number is checked, with tests.

## From M2b Garmin (1 Dec 2026)

- [x] **The Garmin import** (#43): weekly activity volume, HRV and training load from the archived exports. `rebuild` loads the Garmin tables (#51).
- [ ] **Check the assumed export shape** (paths, fields, units) against the first real export (PLAN §9). The archived zips can be extracted again if they differ.
- [ ] **The Garmin page and the issue timeline** that use `garmin_weekly` and `biometrics_daily`.
- [ ] **Losing `private/import_key.txt`**, or both machines making one before Drive syncs it, counts activities twice. It is backed up with `private/`.
- [ ] **`biometrics_daily` has a single CREATE**, in `garmin.SCHEMA`: a later Google Health or phone loader must reuse it. PLAN §5.1's `v_biometrics_daily_unified` (the per-metric preferred-source view) isn't built; it matters once a second source exists.

## From M5 follow-up scanner (1 Dec 2026)

- [x] **The follow-up scanner** (#42): suggested answers on the trends page and the open-loops list, which the brief uses (#47).
- [ ] **The "US" modality** (ultrasound) can match the word "us". It only produces a suggestion.

## From M4 brief (1 Dec 2026)

- [x] **The doctor-brief skeleton** (#47): a one-page PDF through Edge, with an appendix of the cited pages.
- [ ] **Long cells are cut with an ellipsis**, so a long dose can be cut off. The full text is in `brief.json` and the appendix.
- [ ] **The one-page Edge test runs only locally.** It skips where Edge is absent, which may include CI.
- [ ] **A page route for the brief** (`serve/app.py`).

## From M2b issues and check-ins (#55, 1 Dec 2026)

- [x] **Issues and check-ins** (#55): issue and check-in events, an Issues page, and the red-flag plumbing with an empty rule list.

- [ ] **The issue timeline chart** isn't built.
- [ ] **`query.READABLE` has no issue or regimen tables.** Decide which of their columns are safe for agents.
- [ ] **The owner redeploys `phone/Code.gs`** for the Issue dropdown and its "Other (type it)" choice.
