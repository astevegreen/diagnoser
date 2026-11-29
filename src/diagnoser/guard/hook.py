"""PreToolUse hooks for Claude Code and Antigravity.

    python -I -m diagnoser.guard.hook claude        (matcher "Bash|PowerShell")
    python -I -m diagnoser.guard.hook antigravity   (matcher "", every tool)

Both read the hook payload from stdin and deny any call whose arguments name
a denied path. Both fail closed: an unreadable payload or a broken
machine.toml denies the call. The reason names only labels, never paths.

- Claude Code: deny by exit 2, reason on stderr; `onFailure: "block"` covers crashes.
- Antigravity: print {"decision": "deny"|"allow", "reason": ...}; a crash still
  prints a deny, because its failure behaviour isn't documented.
"""

from __future__ import annotations

import json
import sys

ADVICE = "Diagnoser data is reachable only through `diagnoser` subcommands."


def _reason(labels: list[str]) -> str:
    return f"Diagnoser guard: this call names a denied path ({', '.join(labels)}). {ADVICE}"


def decide_claude(payload: dict, matcher) -> list[str]:
    tool_input = payload.get("tool_input") or {}
    from diagnoser.guard.match import iter_strings

    return matcher.hits_any(iter_strings(tool_input), payload.get("cwd"))


def decide_antigravity(payload: dict, matcher) -> list[str]:
    call = payload.get("toolCall") or {}
    args = call.get("args") or {}
    from diagnoser.guard.match import iter_strings

    cwd = args.get("Cwd") if isinstance(args, dict) else None
    if not cwd:
        roots = payload.get("workspacePaths") or []
        cwd = roots[0] if roots and isinstance(roots[0], str) else None
    return matcher.hits_any(iter_strings(args), cwd)


def _matcher():
    from diagnoser.guard.denyset import load_for_hook
    from diagnoser.guard.match import Matcher

    ctx, denied = load_for_hook()
    return Matcher(denied, ctx.repo)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    kind = argv[0] if argv else ""
    if kind not in ("claude", "antigravity"):
        sys.stderr.write("usage: python -m diagnoser.guard.hook claude|antigravity\n")
        return 2
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("payload is not an object")
        matcher = _matcher()
        labels = decide_claude(payload, matcher) if kind == "claude" else decide_antigravity(payload, matcher)
        reason = _reason(labels) if labels else None
    except Exception as exc:  # fail closed
        reason = f"Diagnoser guard couldn't check this call ({type(exc).__name__}), so it is denied. {ADVICE}"

    if kind == "claude":
        if reason:
            sys.stderr.write(reason + "\n")
            return 2
        return 0
    sys.stdout.write(json.dumps({"decision": "deny", "reason": reason} if reason else {"decision": "allow"}))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
