# AGENTS.md

Diagnoser turns the owner's and the spouse's medical records into a pseudonymized SQLite store with a small local page. Python 3.12 + uv, Windows 11. The plan is `PLAN.md` (milestones §6, tests §7, guards §4.5); open owner decisions and the backlog are in `docs/follow-ups.md`. These rules bind Claude Code and Antigravity alike.

## Commands
- Run Python only through `uv run` (`uv run pytest`, `uv run diagnoser --help`). The system Python on PATH is a different version.
- The full suite is `uv run pytest -n auto` (parallel, several times faster); a few test files run quicker without `-n`.
- A fresh worktree makes its own `.venv` on the first `uv run`.
- Tool and hook tests: `node --test tools/` (Windows `node`).
- Handoff notes: `node tools/handoff-notes.mjs`.
- The guided tour follows the page: after changing a template or the sidebar, run `uv run pytest tests/test_tour.py`; `docs/tour.md` says how to fix what it names.

## Privacy (hard rules)
- **Reach real data only through `diagnoser` subcommands**, and only the ones the owner has cleared: `doctor` and `inventory` (counts only), plus the scrubbed read/proposal commands (`query`, `doc`, `context`, `label`, `brief show`, `map propose`, `regimen propose`; cleared 6 Dec 2026 after owner preview). The file tools and the shell never open:
  - `.local/` (machine config, logs, guard previews);
  - the data root (`My Drive\Diagnoser`), the raw roots, and anything else under My Drive or `G:\`;
  - the app-data folder (`%LOCALAPPDATA%\Diagnoser`);
  - Genome's `results/reports`.
- **The guard enforces this:** deny rules and a PreToolUse hook in `.claude/settings.local.json`, an Antigravity hook in `.agents/hooks.json` (both generated per machine by `uv run diagnoser guard --apply`), and the data `pre-commit` hook in `.git/hooks`. A refusal from any of them is the rule working: change the command, never the guard. Keep `core.hooksPath` unset, or the `pre-commit` hook stops running.
- **Code, tests, commits and notes are synthetic:** no names, home paths, user names, IDs, keys, account details, file names from the real roots, or report contents. `tests/test_repo.py` and the `pre-commit` hook check for some of these.
- **Command output** carries only profile tokens, `doc_id`s and counts, through `redact()`.
- **Set ranges reach agents through `set_ranges.for_agents`:** the owner's own verdicts (owner, 10 Dec 2026, accepting that they can place the birth month), with no range id or age band; a test with a range conditioned on pregnancy or menopause is judged from `birth_year` alone and with no period, so no verdict dates a period. Any new agent-facing view of set ranges goes through it. `query` reads `set_ranges` minus the pregnancy- or menopause-conditioned rows, and never the verdicts, periods or kept tests. `brief show` gives the printed-range view only: `--view set`, and a saved brief rendered in the set view, are refused until it uses `for_agents`.
- **Owner-only actions** (confirming lists, the settings gate, red flags, mappings) live on the page or the Form, never in the CLI.

## Git
- The remote is a private GitHub repo, `astevegreen/diagnoser`: code only, never data.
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
- A PR labelled `held`, and the merge of M0 and M1.0 (`m0-skeleton`, `m1-inventory`) into `main`. Other PRs merge by the flow in CLAUDE.md.
- Running any write/ingest command on real data (`extract`, `import`, `rebuild`, `backup`, `record-differential`); only `doctor`, `inventory`, and the scrubbed read/proposal commands listed under Privacy are cleared.
- Anything medical or interpretive: what a result, diagnosis or brief means and how it is worded.
- System and security settings (BitLocker, the global Antigravity config, the App's deny rules): say how, and let the owner do it.
- Scope beyond `PLAN.md`, money, identity and accounts, and deleting data or history.

Ask with numbered options, recommendation first; the owner is often on the phone. Decide technical questions yourself and give the reason in the PR.
