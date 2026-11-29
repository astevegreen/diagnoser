# Follow-ups

Owner decisions and the backlog. Tick an item off, or delete it, once it is resolved. Decision lists hold only what needs the owner (scope, money, identity, accounts, deleting data, anything medical), each with a recommendation; a technical default an agent picks is recorded in its commit.

## Owner decisions open

- [ ] **Merging M0 and M1.0 into `main`.** `m0-skeleton` and `m1-inventory` were built before the remote, and the earlier rule was to merge only after the first real inventory. Owner deciding (29 Nov): push `main` fast-forwarded to `m1-inventory`, or as it is with M0 and M1.0 in a `held` PR.
- [x] **A GitHub remote.** Decided 29 Nov 2026: a private repo, `astevegreen/diagnoser`, with a "Protect main" ruleset that requires the `test` check. It holds code only, never data. Changes land by pull request (AGENTS.md, Git).
- [ ] **A Remote Control server for Diagnoser** (root holds it back). `.worktreeinclude` copies the guard files into worktrees made by the desktop app, `claude --worktree` and subagent `isolation: "worktree"` (documented, code.claude.com/docs/en/worktrees: "every worktree Claude Code creates with git"). For Remote Control's worktree spawn mode it isn't documented. Recommend testing it once before turning the server on: start a Remote Control worktree session, check that `.claude/settings.local.json` and `.agents/hooks.json` are there, and that the guard refuses a command naming `.local`.

## Shared tooling (chore/shared-tooling, 29 Nov 2026)

What `.worktreeinclude` and the settings do, from the claude-code-guide answer (code.claude.com/docs/en/worktrees, 29 Nov 2026):
- It uses `.gitignore` syntax and copies only files that are both listed and gitignored. A `WorktreeCreate` hook replaces the default worktree logic and skips `.worktreeinclude`, so a hook added later must copy the two guard files itself.
- A desktop-app worktree session reads settings, hooks and agents from the **main checkout's** root; `CLAUDE.md` loads from the worktree. So `.claude/settings.json` and the agents take effect in desktop worktree sessions only once this branch is in the main checkout, and the guard there comes from the main checkout's `settings.local.json`.

- [ ] **Check after the merge that both hook sets fire in one session.** Verified on 29 Nov: each new hook script gives the right answer on its own (`hookspath-ask.mjs` asks on `git config core.hooksPath …` and passes `git status`; `handoff-nudge.mjs` exits 0), and the guard refused live in this worktree's desktop session. Not verified: `hookspath-ask` firing live beside the guard, because this desktop worktree session takes hooks from the main checkout, and a headless `claude -p` test was refused by auto mode. Claude Code merges hooks from every settings file, so both should run. In the main checkout after the merge, `git config --get "core.hooks""Path"` should ask, and a command naming `.local` should still be refused.
  - A session whose project folder is a worktree cut before this branch has no `tools/hooks/*.mjs`. There `node` exits 1, which Claude Code treats as a non-blocking error, so `hookspath-ask` is silently off. The `core.hooksPath` ask rules in `.claude/settings.json` still apply.

### Left out, and why
- [ ] **GitHub-only pieces, until a remote exists:** CI (Genome's `.github/workflows/ci.yml`, uv + pytest, is the template), Dependabot and its auto-merge workflow, required checks, auto-merge, Sonar, the PR template, `pr-watch.mjs`. The reviewer agent takes a branch range instead of a PR.
- [ ] **No Antigravity second look** (owner, 29 Nov): `agy.mjs`, `gemini-audit.mjs`, `second-look*`, `rails.mjs`, `GEMINI.md` and `.agents/rules` stay out. The plan was agreed with Antigravity over agent-bridge, and its usage is nearly spent.
- [ ] **`quick-check.mjs`** (JS lint on edit): Diagnoser's code is Python, and the `tools/` copies are tracked byte-for-byte from the other repos.
- [ ] **`env-check.mjs`**: `uv run diagnoser doctor` covers the machine checks.
- [ ] **A Stop gate:** flashcards has none, and root decides on one verify command on 5 Dec.
- [ ] **`worktree-guard.mjs`**: not part of this port; revisit if parallel sessions start editing the main checkout by mistake.
- [ ] **A `.githooks` pre-push:** there is no remote to push to, and setting `core.hooksPath` would stop `.git/hooks/pre-commit` (the data guard) from running. `hookspath-ask.mjs` and the ask rules make any `core.hooksPath` change ask first.
- [ ] **`hookspath-ask.mjs`'s note** that the bypassed checks "are still waiting in CI" doesn't hold here: there is no CI, so a bypass found later is caught only by the `pre-commit` hook and the reviewer. The file stays byte-identical with the other repos.
