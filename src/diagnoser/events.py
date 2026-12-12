"""Reading and writing the hand-typed events (PLAN §4.4 `events/`).

Each machine appends only to its own `events/<profile>/<yyyy-mm>/<machine>-<yyyy-mm-dd>.jsonl`,
so the two machines never write one file. `rebuild` loads every event into the
cache; the page also reads the files directly, so an action shows as soon as it
is made, before the next `rebuild`.

A write cut short (a crash, a power cut, a full disk) can leave a last line with no newline, or only NUL bytes.
`append` starts the next event on a new line, and `scan` reads such a line as `INTERRUPTED`, so it neither
blocks `rebuild` nor hides the events after it.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from diagnoser.layout import PROFILE, iter_files


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new(kind: str, ts: str | None = None, **fields) -> dict:
    """A new event: a random id, the time, the kind and its fields (None values left out)."""
    return {"id": f"ev-{secrets.token_hex(8)}", "ts": ts or now(), "kind": kind, **{k: v for k, v in fields.items() if v is not None}}


def append(root: Path, profile: str, machine: str, event: dict) -> Path:
    """Add one event as a line of this machine's file for its day, and wait for the disk.

    A file that doesn't end in a newline holds a write cut short: a newline goes first, so this event
    gets its own line instead of being glued onto the broken one."""
    day = event["ts"][:10]
    path = root / "events" / profile / day[:7] / f"{machine}-{day}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(event, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    with path.open("a+b") as f:
        end = f.seek(0, os.SEEK_END)
        if end:
            f.seek(end - 1)
            if f.read(1) != b"\n":
                data = b"\n" + data
        f.write(data)  # append mode: always at the end, whatever was read
        f.flush()
        os.fsync(f.fileno())
    return path


OK, INTERRUPTED, NOT_JSON, NOT_UTF8 = "ok", "interrupted", "not JSON", "not UTF-8"


def scan(data: bytes) -> Iterator[tuple[int, str, object]]:
    """(line number, status, value) for each non-blank line of an event file. `rebuild` and `read` both use it.

    - `OK`: the line's JSON value, of any type (the caller checks its shape).
    - `INTERRUPTED`: a write cut short: only NUL bytes, or the start of an event (`{"`) that doesn't parse.
      The value is the event an older `append` glued onto its end, if one parses, else None.
    - `NOT_JSON`, `NOT_UTF8`: anything else; the value is None.

    Lines are split on `\n` alone, not `splitlines()`: that also splits inside a text holding U+2028, U+2029 or
    U+0085, which JSON leaves as they are. Each line is decoded alone, so a cut inside a character spoils only its own line.
    """
    for seq, raw in enumerate(data.split(b"\n"), 1):
        try:
            line, decoded = raw.decode("utf-8"), True
        except UnicodeDecodeError:
            line, decoded = raw.decode("utf-8", "replace"), False
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            if _cut_short(line):
                yield seq, INTERRUPTED, _glued(line)
            else:
                yield seq, NOT_JSON, None
            continue
        yield (seq, OK, value) if decoded else (seq, NOT_UTF8, None)


def _cut_short(line: str) -> bool:
    """A line that isn't JSON and looks like a write cut short: NUL bytes (a power cut can leave them), or
    the start of an event as `append` writes it, possibly ending in part of a character."""
    s = line.strip().strip("\x00\ufffd")
    return not s or s.startswith('{"')


def _glued(line: str) -> dict | None:
    """The event that an older `append` wrote straight after a write cut short, on the same line, if it parses."""
    for m in re.finditer(r'\{"', line):
        if m.start() == 0:
            continue
        try:
            ev = json.loads(line[m.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict):
            return ev
    return None


def read(root: Path, kinds: tuple[str, ...], profile: str | None = None) -> list[tuple[str, dict]]:
    """(profile, event) for each event of these kinds in the files, in rebuild's order. Unreadable lines are skipped, as in `scan`.

    The order is the cache's `ORDER BY ts, day, machine, seq` (the file's day and machine, the line number),
    so the page and the cache agree on which of two same-second events came last.
    """
    return [(who, ev) for _key, who, ev in read_keyed(root, kinds, profile)]


def read_keyed(root: Path, kinds: tuple[str, ...], profile: str | None = None) -> list[tuple[tuple, str, dict]]:
    """As `read`, with each event's sort key `(ts, day, machine, seq, profile)`, so a caller can place new events among them."""
    out = []
    base = root / "events"
    for rel, path in iter_files(base / profile if profile else base):
        rel = f"{profile}/{rel}" if profile else rel
        if not rel.endswith(".jsonl") or rel.count("/") != 2:
            continue
        who, _month, name = rel.split("/")
        if not re.fullmatch(PROFILE, who):
            continue
        machine, day = name[:-6].rsplit("-", 3)[0], name[:-6][-10:]  # as rebuild reads them
        try:
            data = path.read_bytes()
        except OSError:
            continue  # a file Drive holds or hasn't fetched yet; rebuild reads it later
        for seq, _status, ev in scan(data):  # as rebuild reads them; a line it refuses is skipped here
            if isinstance(ev, dict) and ev.get("kind") in kinds:
                out.append(((str(ev.get("ts") or ""), day, machine, seq, who), who, ev))
    out.sort(key=lambda o: o[0])
    return out
