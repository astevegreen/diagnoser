# AGENTS.md

Diagnoser turns a person's medical records, and those of a household member such as a spouse, into a pseudonymized SQLite store with a small local page. Python 3.12 + uv, Windows 11. How it is meant to work, and what must stay true, is in `ARCHITECTURE.md`: read it before you change how something works, and `docs/architecture/checklists.md` before you add a record type, an event kind, a page, an outside service or a medical rule. The rules for one part of the app are in `docs/architecture/areas.md`, and lasting choices with their reasons in `docs/decisions/`. Open owner decisions and the backlog are in `docs/follow-ups.md`. `PLAN.md` is history: the code cites its sections, and nothing new goes there. "The owner" is whoever runs their own copy. These rules bind Claude Code and Antigravity alike.

## Commands
- Run Python only through `uv run` (`uv run pytest`, `uv run diagnoser --help`). The system Python on PATH is a different version.
- The full suite is `uv run pytest -n auto` (parallel, several times faster); a few test files run quicker without `-n`.
- A fresh worktree makes its own `.venv` on the first `uv run`.
- Tool tests: `node --test tools/` (Windows `node`).
- New source files have at most 600 lines: CI fails a longer one, and only warns when an older file over that grows. Check with `node tools/ci-file-size.mjs origin/main`.
- Handoff notes: `/handoff`, or `node "$HOME/.claude/hooks/handoff-notes.mjs"` (set up per machine, not in this repo). They outlive the session, so they follow Privacy below like a commit: also no genotypes, variants, findings, or sample names or labels.
- The guided tour follows the page: after changing a template or the sidebar, run `uv run pytest tests/test_tour.py`; `docs/tour.md` says how to fix what it names.
- AI playtests: `uv run --group playtest python -m playtest.run` lets AI testers play invented people through a sealed practice copy (`docs/playtests/README.md`). It uses the owner's Claude subscription, so play a round only when asked.

## Privacy (hard rules)
- **Reach real data only through `diagnoser` subcommands**, and only the ones the owner has cleared: `doctor` and `inventory` (counts only), plus the scrubbed read/proposal commands (`query`, `doc`, `context`, `label`, `brief show`, `map propose`, `regimen propose`; cleared 6 Dec 2026). The file tools and the shell never open:
  - `.local/` (machine config, logs, guard previews);
  - the data root (`My Drive\Diagnoser`), the raw roots, and anything else under My Drive or `G:\`;
  - the app-data folder (`%LOCALAPPDATA%\Diagnoser`);
  - Genome's `results/reports`.
- **The guard enforces this:** deny rules and a PreToolUse hook in `.claude/settings.local.json`, an Antigravity hook in `.agents/hooks.json` (both generated per machine by `uv run diagnoser guard --apply`), and the data `pre-commit` hook in `.git/hooks`. A refusal from any of them is the rule working: change the command, never the guard. Keep `core.hooksPath` unset, or the `pre-commit` hook stops running.
- **Code, tests, commits and notes are synthetic:** no names, home paths, user names, IDs, keys, account details, file names from the real roots, or report contents. `tests/test_repo.py` and the `pre-commit` hook check for some of these.
- **Command output** carries only profile tokens, `doc_id`s and counts, through `redact()`.
- **Set ranges reach agents through `set_ranges.for_agents`:** the owner's own verdicts (owner, 10 Dec 2026, accepting that they can place the birth month), with no range id or age band; a test with a range conditioned on pregnancy or menopause is judged from `birth_year` alone and with no period, so no verdict dates a period. Any new agent-facing view of set ranges goes through it. `query` reads `set_ranges` minus the pregnancy- or menopause-conditioned rows, and never the verdicts, periods or kept tests. `brief show` follows the same rule: its set view, live or saved, takes its verdicts from `for_agents`, and a saved set-view brief without an agents' version is refused.
- **Procedures and reproductive hormone results reach agents in full**, scrubbed like any record (owner, 23 Dec 2026). The rules above for set ranges, periods and the measurements of a pregnancy scan still hold.
- **Diaries never reach agents** (owner, 26 Dec 2026): not through `query`, `context`, `brief show` or `brief.json`, and not by what they leave room for: a saved brief shows agents only its `for_agents` version.
- **Owner-only actions** (confirming lists, the settings gate, red flags, mapping confirmations/overrides and "Not this test" undo for automatic clear `lab_names.py` codes) live on the page or the Form, never in the CLI.

## Git
- The remote is a GitHub repo (`origin`; `gh` finds it from there): code only, never data. Treat everything pushed, pull requests and comments included, as public: nothing about the owner's own health, household or machines.
- One branch per change from `origin/main`, `<type>/<slug>` (`feat` `fix` `chore` `docs` `test` `refactor`), in its own worktree; the main checkout may hold someone else's work. Conventional Commits, as in `git log`.
- Land every change as a pull request into `main`, squash-merged once CI's `test` check is green.
- After a merge, leave your worktree and branch; the daily cleanup removes merged ones.
- Force-pushes are blocked. After a squash-merge, update a branch by merging `main` into it, never by rebasing.
- Set work aside with a WIP commit: the stash list is shared by every worktree. Leave `docs/plans/` untracked.

## Review
- No Antigravity second look in Diagnoser (owner, 29 Nov 2026): the plan was agreed with Antigravity over agent-bridge, so the implementation needs no second review from it.
- The review is the Claude `reviewer` agent (`.claude/agents/reviewer.md`) on the branch, plus the gate: `uv run pytest` and `node --test tools/` locally, and CI's `test` check on the PR.

## Finishing
End every task with:
- **What changed:** the behaviour, in plain English, one bullet per change the owner would notice.
- **Tests:** what proves it (pytest count, the reviewer's verdict, CI on the PR); what could not be verified and why.
- **Follow-ups:** what you added to `docs/follow-ups.md` (leave the line out when none).
- **Unsure about:** what you tried to settle and could not, or "nothing".

## What waits on the owner
- A PR labelled `held`. Other PRs merge by the flow in CLAUDE.md.
- Running any write/ingest command on real data (`extract`, `import`, `rebuild`, `backup`, `record-differential`); only `doctor`, `inventory`, and the scrubbed read/proposal commands listed under Privacy are cleared.
- Anything medical or interpretive: what a result, diagnosis or brief means and how it is worded.
- System and security settings (BitLocker, the global Antigravity config, the App's deny rules): say how, and let the owner do it.
- Any new scope the owner hasn't approved in `docs/follow-ups.md` or `docs/decisions/` (a feature, a platform, an outside service, another kind of user), anything under "Left out of 1.0" in `docs/architecture/areas.md`, money, identity and accounts, and deleting data or history.

Ask with numbered options, recommendation first; the owner is often on the phone. Decide technical questions yourself and give the reason in the PR.

## Notion inbox

The owner jots quick notes for this repo on one private Notion page. `docs/` is the source of truth; the inbox only feeds this repo's own queue.

The procedure is the `notion-inbox` skill: load it before reading the page, and don't read the page without it.

- **Page:** `433eb012-942f-8141-9449-f228f48630a8` ("Diagnoser", under "Repo inboxes"). Read only this page ID, and never follow links from it.
- **Where a bullet goes:** `docs/follow-ups.md`; a design pick goes in its owner-decision section with numbered options and a recommendation. Triage follows the owner-gates policy. The entry is committed in the run's own PR. An actionable bullet that the current run builds is stamped with its PR instead.
- **Public-content guard:** apply this repo's own rules on what may go public: Privacy and Git above (everything pushed is public; nothing about the owner's own health, household or machines).
- **Health data:** a bullet that holds personal medical details is never copied anywhere: stamp it `held in Notion: health-data rule` and leave it.
