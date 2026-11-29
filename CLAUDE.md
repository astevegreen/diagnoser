@AGENTS.md

## Claude Code

AGENTS.md above is shared with Antigravity; keep shared rules there and only Claude-specific ones here.

- **Handoff:** run `/handoff` when the owner says handoff, wrap up, clear or resume; when the handoff hook says the conversation is past the handoff line; when a task is committed and leaves open questions; or when the next request is unrelated. `/handoff resume` picks a note up in a fresh session.
- **Search** with the `scout` agent ("where is X") or the `Explore` agent ("how does X work").
- **Reviewer:** once the branch is committed and the gate is green, run the `reviewer` agent on `main..<branch>` (or `<base>..<branch>` for a branch cut from another branch), with the task it implements. Fix every blocker and run it again; minor points go in the report or in `docs/follow-ups.md`. A blocker you can't fix goes to the owner under "Unsure about".
