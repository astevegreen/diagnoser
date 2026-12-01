"""The advisory `locks/verify.lock` (PLAN §4.4, §5).

The review screen writes it whenever it saves, verifies or reopens a document,
with the machine ID and the time; opening the screen (a GET) only reads it, so
a page load writes nothing. When it opens a document and the lock names
another machine from the last `FRESH` minutes, the screen says verification
may be running there. It is only a warning and never blocks: Drive syncs
with a lag, so the lock can be stale or late, and the real guard is that a
second verify of one document is refused. The lock holds no path, profile or
document, so it gives nothing away.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from diagnoser.paths import atomic_write_text

FRESH = timedelta(minutes=15)


def lock_path(root: Path) -> Path:
    return root / "locks" / "verify.lock"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hold(root: Path, machine: str, now: datetime | None = None) -> None:
    """Mark verification as running on this machine. A failed write is ignored: the lock is advisory."""
    path = lock_path(root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps({"machine": machine, "at": _stamp(now or _now())}) + "\n")
    except OSError:
        pass


def other(root: Path, machine: str, now: datetime | None = None) -> dict | None:
    """The other machine's fresh lock, as {machine, at, minutes}, or None (no lock, ours, stale or unreadable)."""
    try:
        data = json.loads(lock_path(root).read_text(encoding="utf-8"))
        holder, at = data["machine"], datetime.fromisoformat(data["at"])
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if not isinstance(holder, str) or not 0 < len(holder) <= 64 or holder == machine or at.tzinfo is None:
        return None
    age = (now or _now()) - at
    if age > FRESH or age < -FRESH:  # a clock far ahead is as unreliable as an old lock
        return None
    return {"machine": holder, "at": _stamp(at), "minutes": max(0, int(age.total_seconds() // 60))}
