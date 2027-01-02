"""Whether anybody has been added, for the pages that need a person before they need a database.

`page_base._profiles` and `range_facts._people` give an empty list both when nobody was added and when `profiles.toml` can't be
read. The two aren't the same: only the first may say "add a person first" (ARCHITECTURE 2.2)."""

from __future__ import annotations

import tomllib
from pathlib import Path

SOME, NOBODY, UNREAD = "some", "nobody", "unread"


def any_records(root: Path) -> bool:
    """Whether something was added or checked that a database would hold."""
    from diagnoser.layout import iter_files

    def refuse(exc: OSError) -> None:
        raise exc

    return any((root / top).exists() and next(iter(iter_files(root / top, onerror=refuse)), None) is not None
               for top in ("verified", "staging", "imports", "events"))


def state(root: Path) -> str:
    path = root / "private" / "profiles.toml"
    try:
        if not root.is_dir():  # Drive not running: the list isn't here to look at
            return UNREAD
        if not path.exists():  # `init` writes one, so beside records it is lost, or not here yet
            return UNREAD if any_records(root) else NOBODY
        people = tomllib.loads(path.read_text(encoding="utf-8")).get("profiles") or {}
    except (OSError, ValueError):
        return UNREAD
    if not isinstance(people, dict) or not all(isinstance(p, dict) for p in people.values()):
        return UNREAD
    return SOME if people else NOBODY
