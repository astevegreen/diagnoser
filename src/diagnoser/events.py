"""Reading and writing the hand-typed events (PLAN §4.4 `events/`).

Each machine appends only to its own `events/<profile>/<yyyy-mm>/<machine>-<yyyy-mm-dd>.jsonl`,
so the two machines never write one file. `rebuild` loads every event into the
cache; the page also reads the files directly, so an action shows as soon as it
is made, before the next `rebuild`.
"""

from __future__ import annotations

import json
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path

from diagnoser.layout import PROFILE, iter_files


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new(kind: str, ts: str | None = None, **fields) -> dict:
    """A new event: a random id, the time, the kind and its fields (None values left out)."""
    return {"id": f"ev-{secrets.token_hex(8)}", "ts": ts or now(), "kind": kind, **{k: v for k, v in fields.items() if v is not None}}


def append(root: Path, profile: str, machine: str, event: dict) -> Path:
    day = event["ts"][:10]
    path = root / "events" / profile / day[:7] / f"{machine}-{day}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(event, sort_keys=True, ensure_ascii=False) + "\n")
    return path


def lines(text: str) -> list[str]:
    """An event file's lines. Not `splitlines()`: that also splits inside a text holding U+2028, U+2029 or U+0085,
    which JSON leaves as they are."""
    return text.split("\n")


def read(root: Path, kinds: tuple[str, ...], profile: str | None = None) -> list[tuple[str, dict]]:
    """(profile, event) for each event of these kinds in the files, in rebuild's order. Unreadable lines are skipped.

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
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue  # a file Drive holds or hasn't fetched yet; rebuild reads it later
        for seq, line in enumerate(lines(text), 1):
            try:
                ev = json.loads(line) if line.strip() else None
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict) and ev.get("kind") in kinds:
                out.append(((str(ev.get("ts") or ""), day, machine, seq, who), who, ev))
    out.sort(key=lambda o: o[0])
    return out
