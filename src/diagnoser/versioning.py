"""Version-skew messages: one machine updated, the other not. Tokens and counts only, never paths."""

from __future__ import annotations

import sqlite3
from pathlib import Path

NEWER = "written by newer code; update this machine (git pull, uv sync), then retry"
OLDER = "older or unreadable (damaged or hand-edited?), and this machine's code can't read it"


def unknown_key_message(what: str, key: str) -> str:
    """A verified file with a key this code doesn't know: probably newer code, though a hand edit or a dropped key can do it too."""
    return f"{what} has an unknown key `{key}`; probably written by newer code; if this machine is behind, update it (git pull, uv sync)"


def extract_version_message(what: str, found: object, current: int) -> str:
    """An extract whose `version` isn't this code's: say which side is behind."""
    if isinstance(found, int) and not isinstance(found, bool):
        if found > current:
            return f"{what} has an extract of version {found}, this code reads {current}: it was {NEWER}"
        return f"{what} has an extract of version {found}, this code reads {current}: its extract is {OLDER}"
    return f"{what} has an extract with no readable version (this code reads {current}): it is {OLDER}"


def schema_skew(found: str | None, current: str) -> str:
    """"" when the cache layout matches this code, else "older" or "newer" ("older" also when there is no stamp).

    Layout ids are `mN.N-name`; compared by their numbers, and a different id that can't be ordered counts as older."""
    if found == current:
        return ""
    if not found:
        return "older"

    def key(v: str) -> tuple[int, ...]:
        head = v.split("-", 1)[0].lstrip("m")
        try:
            return tuple(int(p) for p in head.split("."))
        except ValueError:
            return ()

    a, b = key(found), key(current)
    return "newer" if a and b and a > b else "older"


def cache_skew(db: Path, current: str) -> str:
    """`schema_skew` for the cache at `db`; "" when there is no cache or it can't be read (other messages cover those)."""
    if not db.exists():
        return ""
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        return ""
    return schema_skew(row[0] if row else None, current)


def cache_refusal(skew: str) -> str:
    """Why nothing can be read from a cache of another layout, and what to do."""
    if skew == "newer":
        return ("the database on this computer was made by a newer version of Diagnoser than the one that is running, so it can't be read. "
                "Update Diagnoser on this computer (`git pull`, then `uv sync`), start it again, then try again")
    return ("the database was made by an older version of Diagnoser. Press Update database on Setup (or run `uv run diagnoser rebuild`), then try again")


def skew_notice(skew: str) -> str:
    if skew == "older":
        return "The local database is from an older version: click Update database on Setup."
    if skew == "newer":
        return "The local database is from a newer version: update this machine (git pull, uv sync)."
    return ""
