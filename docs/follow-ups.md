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
- [ ] **Which label paragraphs an agent reads for an issue's body system** (medical; `feat/label-cache`, 30 Nov 2026). `diagnoser label <item>` keeps the boxed warning in full, plus the `drug_interactions` paragraphs that name another active or recent drug of the profile, or a CYP enzyme among its PGx genes. Adverse reactions and warnings would be filtered by a term list per body system (`labels.BODY_SYSTEM_TERMS`). Those lists are medical, so the hook is empty, and until it is filled those sections stay out of the excerpt (`--full` still shows them). Like `query`, `label` runs behind the settings gate and isn't cleared for real data yet. Options:
  1. you write a short term list for each body system you care about (for example the words that mark a skin, gut or joint reaction), and an agent wires the lists in. Recommended: the excerpt stays short, and the choice of words is yours.
  2. show every adverse-reaction and warning paragraph, unfiltered, capped at 8 per section.
  3. keep them out of the excerpt for good, and read them with `--full` when needed.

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

- [ ] **A known identity in a test name refuses the whole document.** `extract` scrubs free text, the facility and the clinician, but not `analyte_raw` or units, which the checks match against the page. If a known name or ID lands there, the survivor check refuses to stage the document, and the log names only the kind. Recommend the review page's "Add to scrubber" action (PLAN §4.2) also offer "drop this row", so the owner can clear it without a CLI step.

## From M1 normalize (30 Nov 2026)

- [x] **The de-dup override needs its control on the page.** Done 30 Nov 2026 (`feat/dedup-override`): a Duplicates page lists each group `rebuild` joined and each near miss (same code and day, different documents, counted twice). "Keep this one", "Not the same result" and "Same, keep the first/second" append `dedup_override` events, which `rebuild` applies.
- [ ] **The unit table covers only the fixtures' tests.** `normalize.UNITS` has four LOINC codes (A1c, LDL, TSH, CRP). Each real test the owner maps on the page needs its standard unit and factors added in a PR, or it stays "not in the table" and out of the trend's standard series. The Mappings page (`feat/map-confirm`) shows "no standard unit yet" beside each confirmed code the table lacks, so that list is the to-do for this item.

## From M1 review page (30 Nov 2026)

- [x] **Reopen a verified document** for a correction (revision 2). Done in `feat/reopen-verified`: a Correct button on the trends timeline reopens it with its values prefilled, and Verify writes the next revision with a `document_revised` event. `verified/` holds one file per document (PLAN §4.4), so the earlier revisions are kept in full in the staging file under `revisions`.
- [ ] **The FHIR spot-check on the page**, once the owner picks an option in "FHIR imports skip the review screen".
- [x] **The de-dup override control.** Done 30 Nov 2026 on its own Duplicates page (`feat/dedup-override`), linked from the home page.
- [x] **Confirm conditions, allergies, imaging and notes on the screen.** Each table (conditions, allergies, imaging studies, notes, follow-ups) has editable rows with a Drop box on the review screen, checked against its required field, the due date format and the allergy basis; extract checks on any table are shown on its row.
- [x] **The advisory `locks/verify.lock`** (PLAN §4.4): warn when verification is running on the other machine. Done in `feat/verify-lock`: the review screen writes the machine and time, and warns when another machine's lock is under 15 minutes old. It never blocks; the second verify of one document is still refused as already verified.

## From M1 query and doc (30 Nov 2026)

- [ ] **Free text in `events.payload`** is scrubbed for known identifiers and patterns on the way out, but an owner-typed note can name someone the identities file doesn't list (a clinician, a relative). If that matters, leave `payload` out of `READABLE` and add the event kinds' structured fields instead.

## From M1 trends (30 Nov 2026)

- [x] **Closing a follow-up.** Done 30 Nov 2026 (`feat/follow-up-close`): each open follow-up on the trends page has Close and Dismiss, an optional "answered by" picked from the profile's later documents, and a short reason (checked by the scrubber). The page appends a `follow_up_closed` event and drops the follow-up at once; `rebuild` sets `status`, `closed_by_doc` and `reason`, the last event winning.
- [x] **Chart size:** the chart page loads `plotly.min.js` once from `/static/plotly-<hash>.min.js`, cached as immutable, with its SRI hash in the chart's CSP; still local, so it opens offline.
- [x] **Dark theme for the chart page:** the chart follows the system theme by CSS alone (transparent backgrounds, dark text and grid overrides).

## From M2a phone import (30 Nov 2026)

- [ ] **A page for queued phone entries and aliases.** `import` queues a `phone_unmatched` event when an item name matches no log entry or alias, or a ticked "current list" name no longer matches. Nothing shows them yet, and nothing writes `mappings/aliases.json`. The Medications page (`feat/regimen-page`, `feat/reconciliation`) should list them, and resolve each one by linking it to an item (saving the alias), adding a new item, or dismissing it.
- [ ] **`backup` doesn't run the phone import first.** `backup.import_inbox` is still the M0 stub (PLAN §4.4 says backup imports first), so phone JSON left in `inbox/phone/` isn't imported before the archive is taken. Wire it to `fhir.run_import` and `phone.run_import`.

## From M2a RxNav (30 Nov 2026)

- [x] **RxNorm for regimen items.** Done in the same PR once `feat/regimen-schema` merged: `pending_names` includes each item's ingredients, and `rebuild` fills their `rxcui` in `rxcui_ingredients` from the cache.
- [ ] **The first real `import --refs`** sends drug names to RxNav (PLAN §5.2 allows names only). The tests replay hand-written responses in RxNav's documented shape. Check the first real lookups resolve as expected (an ingredient to itself, a product to its ingredients) before relying on the codes.

## From M2a labels (30 Nov 2026)

- [ ] **The first real `import --refs`** also fetches openFDA labels for each regimen ingredient (names only). The tests replay hand-written responses in openFDA's shape. Check that a real label splits into numbered paragraphs (`7.1`, `7.2`, ...) as the filter expects, and that a 404 for an unknown name is cached as "no label".

## From M2a medication strip (30 Nov 2026)

- [ ] **Highlight signal-table pairs on the strip** (PLAN §5.2, M2b). `trends.SIGNALS` (LOINC to ingredient names) colours an item's bars on that test's chart; it is empty because the curated signal table, with a source cited per entry, is medical and the owner's. Fill it from that table when M2b builds it.

## From M2a regimen propose (30 Nov 2026)

- [ ] **Confirm an agent's proposal on the Medications page.** `regimen propose` rows show in the Reconcile section (item 11) with Dismiss only. Confirming one should prefill the add-item and start forms from the proposal, write the regimen events with `source = "reconciled"`, and answer the row (`reconciliation_answered`, action `confirm`, key `proposed:<proposal_id>`).
