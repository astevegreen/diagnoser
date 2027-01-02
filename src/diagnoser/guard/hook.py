"""This repo's PreToolUse hook: guard_hook.py on the folders machine.toml names now.

    python -I -m diagnoser.guard.hook claude        (matcher "Bash|PowerShell")
    python -I -m diagnoser.guard.hook antigravity   (matcher "", every tool)
"""

from __future__ import annotations

import sys

from diagnoser.guard import guard_hook


def _matcher() -> guard_hook.Matcher:
    from diagnoser.guard.denyset import load_for_hook  # here, so that a failed import denies the call

    ctx, denied = load_for_hook()
    return guard_hook.Matcher(denied, ctx.repo)


def main(argv: list[str] | None = None) -> int:
    return guard_hook.main(argv, lambda: _matcher())


if __name__ == "__main__":
    sys.exit(main())
