"""Whether anybody has been added, for the pages that need a person before they need a database.

`app._profiles` and `ranges._people` give an empty list both when nobody was added and when `profiles.toml` can't be
read. The two aren't the same: only the first may say "add a person first" (ARCHITECTURE 2.2)."""

from __future__ import annotations

import tomllib
from pathlib import Path

SOME, NOBODY, UNREAD = "some", "nobody", "unread"


def state(root: Path) -> str:
    path = root / "private" / "profiles.toml"
    try:
        if not root.is_dir():  # Drive not running: the list isn't here to look at
            return UNREAD
        people = tomllib.loads(path.read_text(encoding="utf-8")).get("profiles") or {}
    except FileNotFoundError:
        return NOBODY
    except (OSError, ValueError):
        return UNREAD
    if not isinstance(people, dict) or not all(isinstance(p, dict) for p in people.values()):
        return UNREAD
    return SOME if people else NOBODY
