"""Reading and writing the hand-typed events (PLAN §4.4 `events/`).

Each machine appends only to its own `events/<profile>/<yyyy-mm>/<machine>-<yyyy-mm-dd>.jsonl`,
so the two machines never write one file. `rebuild` loads every event into the
cache; the page also reads the files directly, so an action shows as soon as it
is made, before the next `rebuild`.

A write cut short (a crash, a power cut, a full disk) can leave a last line with no newline, or only NUL bytes.
`append` starts the next event on a new line, and `scan` reads such a line as `INTERRUPTED`, so it neither
blocks `rebuild` nor hides the events after it.

A phone answer imported on both machines before Drive syncs is in both machines' files, each copy with its own id.
`once_per_answer` keeps one copy per (profile, `response_id`, kind, item), the first in rebuild's order, so
`rebuild` and `read` (the page) count it once and keep the same copy. An event that names the dropped copy (an
edit made on that machine before the sync) is read as naming the kept one.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from pathlib import Path

from diagnoser.layout import PROFILE, iter_files

# Held from reading the medication log to writing what was decided by it, by the page's saves and the phone's import (which runs beside
# the page). It holds back this process alone; the other computer writes its own files.
WRITE = threading.RLock()
_APPEND = threading.Lock()  # one line at a time: a run writes entries while the page saves, into the same file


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
    with _APPEND, path.open("a+b") as f:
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


def answer_key(profile: str, ev: dict) -> tuple | None:
    """Which phone answer an event records: (profile, response_id, kind, item id), or None for one the phone didn't write.

    One response is one answer, written as one event. A queued entry the owner maps later is written with the
    response's id as well, so it is the same answer as the event the other machine's import may have written."""
    rid = ev.get("response_id")
    if ev.get("via") != "phone" or not isinstance(rid, str) or not rid:
        return None
    item = ev.get("item_id")
    return (profile, rid, str(ev.get("kind")), item if isinstance(item, str) else None)


def once_per_answer(keyed: Iterable[tuple[tuple, str, dict]]) -> tuple[list[tuple[tuple, str, dict]], int]:
    """(the events kept, how many copies were dropped), from (sort key, profile, event) triples in rebuild's order.
    A kept event that names a dropped copy's id, or the issue a dropped copy reported, names the kept copy's instead.

    The first copy of each phone answer stands. The order is the same on both machines, so the page and the cache
    keep the same copy (and its id, which an issue reported from the phone takes); the issues and medication
    replays already kept the first of two alike."""
    first: dict[tuple, dict] = {}
    kept = []
    dropped = 0
    renamed: dict[tuple[str, str], str] = {}  # (profile, a dropped copy's event or issue id) -> the kept copy's
    for triple in keyed:
        _sort, profile, ev = triple
        key = answer_key(profile, ev)
        if key is not None:
            if key in first:
                dropped += 1
                stands = first[key]
                renamed[(profile, str(ev.get("id")))] = str(stands.get("id"))
                if ev.get("kind") == "issue_reported":
                    renamed[(profile, _issue_of(ev))] = _issue_of(stands)
                continue
            first[key] = ev
        kept.append(triple)
    if renamed:
        kept = [(sort, profile, _renamed(ev, profile, renamed)) for sort, profile, ev in kept]
    return kept, dropped


def _issue_of(ev: dict) -> str:
    """The id of the issue a report makes: its own, or (a phone report has none) its event's."""
    return str(ev.get("issue_id") or "is-" + str(ev.get("id", "")).removeprefix("ev-"))


def _renamed(ev: dict, profile: str, renamed: dict[tuple[str, str], str]) -> dict:
    """`ev`, or a copy of it that names the kept ids: in the fields that name an event or an issue (`stop_id` and
    `entry_id` are what a medicine's undo takes back, `note` and `entries` a dismissal's), and in the parts of an acknowledged red flag's key (`rule:event:issue`)."""
    new: dict = {f: renamed[(profile, ev[f])] for f in ("issue_id", "checkin_id", "resolves", "note", "stop_id", "entry_id")
                 if isinstance(ev.get(f), str) and (profile, ev[f]) in renamed}
    if isinstance(ev.get("entries"), list):
        entries = [renamed.get((profile, e), e) if isinstance(e, str) else e for e in ev["entries"]]
        if entries != ev["entries"]:
            new["entries"] = entries
    if ev.get("kind") == "red_flag_acknowledged" and isinstance(ev.get("key"), str):
        key = ":".join(renamed.get((profile, part), part) for part in ev["key"].split(":"))
        if key != ev["key"]:
            new["key"] = key
    return ev | new if new else ev


def problem(root: Path, profile: str | None = None) -> str:
    """"" when every entry in the event files (of one profile, or of all) was read, else why not: `read` leaves out a file
    it can't open and a line it can't use, without saying so. A write cut short counts too: what it was saving is lost."""
    base = root / "events" / profile if profile else root / "events"

    def refuse(exc: OSError) -> None:
        raise exc

    bad = False
    try:
        if base.exists():
            for rel, path in iter_files(base, onerror=refuse):
                if rel.endswith(".jsonl"):
                    bad |= any(status != OK or not isinstance(value, dict) for _seq, status, value in scan(path.read_bytes()))
    except OSError:
        return "an event file couldn't be opened"
    return "some lines in the event files can't be read" if bad else ""


def read(root: Path, kinds: tuple[str, ...] | None, profile: str | None = None) -> list[tuple[str, dict]]:
    """(profile, event) for each event of these kinds (None: of every kind) in the files, in rebuild's order. Unreadable lines are skipped, as in `scan`.

    The order is the cache's `ORDER BY ts, day, machine, seq` (the file's day and machine, the line number),
    so the page and the cache agree on which of two same-second events came last.
    """
    return [(who, ev) for _key, who, ev in read_keyed(root, kinds, profile)]


def read_counted(root: Path, kinds: tuple[str, ...] | None, profile: str | None = None) -> tuple[list[tuple[str, dict]], int]:
    """As `read`, and how many event files (or folders of them) couldn't be opened. Above 0 the events aren't all there, so
    what is made from them must say so, and must not be taken for the whole log. A count only: never which files."""
    kept, skipped = _read(root, kinds, profile)
    return [(who, ev) for _key, who, ev in kept], skipped


def files_said(n: int) -> str:
    """The files that couldn't be opened, in words that name none of them."""
    return f"{n} file{'' if n == 1 else 's'} of saved entries couldn't be opened"


def read_keyed(root: Path, kinds: tuple[str, ...] | None, profile: str | None = None) -> list[tuple[tuple, str, dict]]:
    """As `read`, with each event's sort key `(ts, day, machine, seq, profile)`, so a caller can place new events among them.
    A phone answer in both machines' files comes once (`once_per_answer`), as in the cache."""
    return _read(root, kinds, profile)[0]


def _read(root: Path, kinds: tuple[str, ...] | None, profile: str | None) -> tuple[list[tuple[tuple, str, dict]], int]:
    """(`read_keyed`'s events, how many files or folders couldn't be opened)."""
    out = []
    skipped = 0
    base = root / "events" / profile if profile else root / "events"

    def unlisted(exc: OSError) -> None:
        nonlocal skipped
        if not (isinstance(exc, FileNotFoundError) and exc.filename is not None and Path(exc.filename) == base):
            skipped += 1  # nobody has logged anything when the folder itself isn't there

    for rel, path in iter_files(base, onerror=unlisted):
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
            skipped += 1  # a file Drive holds or hasn't fetched yet; rebuild reads it later
            continue
        for seq, _status, ev in scan(data):  # as rebuild reads them; a line it refuses is skipped here
            # phone answers of every kind: an event read here may name one of their dropped copies
            if isinstance(ev, dict) and (kinds is None or ev.get("kind") in kinds or ev.get("via") == "phone"):
                out.append(((str(ev.get("ts") or ""), day, machine, seq, who), who, ev))
    out.sort(key=lambda o: o[0])
    kept = once_per_answer(out)[0]  # each key holds its kind and profile, so reading fewer of either keeps the same copy
    return [o for o in kept if kinds is None or o[2].get("kind") in kinds], skipped
