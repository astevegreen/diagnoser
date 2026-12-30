@AGENTS.md

## Claude Code

AGENTS.md above is shared with Antigravity; keep shared rules there and only Claude-specific ones here.

- **Handoff:** run `/handoff` when the owner says handoff, wrap up, clear or resume; when the handoff hook says the conversation is past the handoff line; when a task is committed and leaves open questions; or when the next request is unrelated. `/handoff resume` picks a note up in a fresh session.
- **Search** with the `scout` agent ("where is X") or the `Explore` agent ("how does X work").
- **`Explore` and `Plan` agents don't see this file or AGENTS.md.** When one plans or judges a change, tell it to read `ARCHITECTURE.md` first, and the matching list in `docs/architecture/checklists.md`.

## Finishing a pull request

Nothing waits for the owner's code review: CI's `test` check and the `reviewer` agent decide, and `git revert` is the net. There is no Antigravity second look (AGENTS.md, Review).

1. Before the PR: with the branch committed and the gate green, run the `reviewer` agent on `origin/main..<branch>` with the task it implements, and fix its blockers. Then push and open the PR.
2. CI green and no reviewer blocker left: `gh pr merge <n> --auto --squash`, unless the PR is labelled `held`; that waits for the owner (AGENTS.md, What waits on the owner). Minor concerns go in a PR comment, or in `docs/follow-ups.md` when they are real work.
3. A blocker left after the fix pass: comment the blockers, label the PR `held` and leave auto-merge off, for the owner.
