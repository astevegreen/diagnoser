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

`standing` leaves out two more kinds of event, in `rebuild` and in `read` alike, so no reader needs to know of them: what
the person took back (`UNDONE`), and the second copy of an answer that two machines wrote alike. The files keep them all.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from collections.abc import Iterable, Iterator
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


UNDONE = "reconciliation_undone"  # an answer to a question about a medicine, taken back: `{answer, log}`
_ANSWERED = "reconciliation_answered"


def _may_undo(ev: dict) -> bool:
    return str(ev.get("kind")).startswith("regimen_") or ev.get("kind") == _ANSWERED


def weighed(ev: dict) -> bool:
    """Whether `standing` needs to see an event."""
    return ev.get("kind") == UNDONE or _may_undo(ev) or bool(ev.get("item_id"))


def _names_item(ev: dict) -> set[str]:
    items = ev.get("items") if isinstance(ev.get("items"), list) else []
    return {str(i) for i in (ev.get("item_id"), *items) if i}


def standing(keyed: list[tuple[tuple, str, dict]]) -> set[tuple[str, str]]:
    """(profile, id) of each event that doesn't count, from every event of the profile that names a medicine or answers a
    question about one, in rebuild's order:

    - what an `UNDONE` event names: `answer`, the id of an answer, with any other answer to the same question made before
      it, and `log`, the ids of the medicine entries that answer wrote. The log and the red flags are then as if the answer
      had never been given. The same answer given on another machine that hadn't seen the undo goes with it, whichever clock
      was ahead and however many there are; one given since, by a machine that had, says so (`again`, the ids of the answers
      taken back before it) and counts. An undo that would take away an item that another entry still names (made on another
      machine before the undo reached it) is void as a whole: nothing the person logged is lost to it;
    - the same change written twice for one question, by two machines that hadn't seen each other's: the first stands."""
    out: set[tuple[str, str]] = set()
    if not any(ev.get("kind") == UNDONE or ev.get("reconciles") for _k, _who, ev in keyed):
        return out
    may = [(n, who, ev) for n, (_key, who, ev) in enumerate(keyed) if ev.get("id") and _may_undo(ev)]
    new = {(who, ev.get("item_id")) for _n, who, ev in may if ev["kind"] == "regimen_item_added" and ev.get("reconciles")}

    def said(who: str, ev: dict, item: bool = True) -> tuple | None:
        """What an event answers a question with; None for one that answers none. Two machines give one new medicine two ids."""
        its = ev.get("item_id") if item or (who, ev.get("item_id")) not in new else "new"
        if ev["kind"] == _ANSWERED:
            return who, json.dumps([ev.get("key"), ev.get("row_key"), ev.get("action"), its])
        fields = ("reconciles", "kind", "name", "date", "precision", "dose_amount", "dose_unit", "frequency")
        return (who, json.dumps([its, *(ev.get(f) for f in fields)], sort_keys=True)) if ev.get("reconciles") else None

    for at, (_key, who, undo) in enumerate(keyed):
        if undo.get("kind") != UNDONE:
            continue
        ids = {str(i) for i in (undo.get("answer"), *(undo["log"] if isinstance(undo.get("log"), list) else ())) if i}
        mine = [(n, ev) for n, w, ev in may if w == who]
        named = [ev for _n, ev in mine if str(ev["id"]) in ids]
        asked = {(ev.get("key"), ev.get("row_key")) for ev in named if ev["kind"] == _ANSWERED}
        alike = {said(who, ev, item=False) for ev in named} - {None}
        since = [ev for _n, ev in mine if undo.get("answer") in (ev.get("again") or ())]
        gone = {str(ev["id"]) for n, ev in mine if str(ev["id"]) in ids or not any(ev is s for s in since) and (
            said(who, ev, item=False) in alike or n < at and ev["kind"] == _ANSWERED and (ev.get("key"), ev.get("row_key")) in asked)}
        added = {str(ev.get("item_id")) for _n, ev in mine if str(ev["id"]) in gone and ev["kind"] == "regimen_item_added"}
        held = {i for _k, w, ev in keyed if w == who and str(ev.get("id")) not in gone and (w, str(ev.get("id"))) not in out for i in added & _names_item(ev)}
        if held & {str(ev.get("item_id")) for ev in named}:
            continue
        # a copy of the item that something else names stays, with what was written of it
        out |= {(who, str(ev["id"])) for _n, ev in mine if str(ev["id"]) in gone and str(ev.get("item_id")) not in held}
    live = set()
    for _n, who, ev in may:
        what = said(who, ev)
        if (who, str(ev["id"])) in out or what is None or ev["kind"] in ("regimen_item_added", _ANSWERED):
            continue
        if what in live:
            out.add((who, str(ev["id"])))
        live.add(what)
    return out


def _issue_of(ev: dict) -> str:
    """The id of the issue a report makes: its own, or (a phone report has none) its event's."""
    return str(ev.get("issue_id") or "is-" + str(ev.get("id", "")).removeprefix("ev-"))


def _renamed(ev: dict, profile: str, renamed: dict[tuple[str, str], str]) -> dict:
    """`ev`, or a copy of it that names the kept ids: in the fields that name an event or an issue (`note` and
    `entries` are a dismissal's), and in the parts of an acknowledged red flag's key (`rule:event:issue`)."""
    new: dict = {f: renamed[(profile, ev[f])] for f in ("issue_id", "checkin_id", "resolves", "note")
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
    """(profile, event) for each event of these kinds (None: of every kind, answers taken back included, as a search
    for what the person ever wrote needs) in the files, in rebuild's order. Unreadable lines are skipped, as in `scan`.

    The order is the cache's `ORDER BY ts, day, machine, seq` (the file's day and machine, the line number),
    so the page and the cache agree on which of two same-second events came last.
    """
    return [(who, ev) for _key, who, ev in read_keyed(root, kinds, profile)]


def read_counted(root: Path, kinds: tuple[str, ...], profile: str | None = None) -> tuple[list[tuple[str, dict]], int]:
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


def read_about(root: Path, profile: str) -> list[tuple[str, dict]]:
    """Every event of a profile that names a medicine or answers a question about one, whatever its kind, less what `standing` leaves out."""
    return [(who, ev) for _key, who, ev in _read(root, (), profile, about_medicines=True)[0]]


def _read(root: Path, kinds: tuple[str, ...] | None, profile: str | None, about_medicines: bool = False) -> tuple[list[tuple[tuple, str, dict]], int]:
    """(`read_keyed`'s events, how many files or folders couldn't be opened)."""
    out = []
    about = []  # what `standing` weighs, whatever kinds were asked for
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
            if not isinstance(ev, dict):
                continue
            place = ((str(ev.get("ts") or ""), day, machine, seq, who), who, ev)
            if kinds is None or ev.get("kind") in kinds or ev.get("via") == "phone":
                out.append(place)
            if weighed(ev):
                about.append(place)
    if about_medicines:
        about.sort(key=lambda o: o[0])
        gone = standing(about)
        return [o for o in once_per_answer(about)[0] if (o[1], str(o[2].get("id"))) not in gone], skipped
    out.sort(key=lambda o: o[0])
    if wanted := {k for k in kinds or () if _may_undo({"kind": k})}:
        gone = standing(sorted(about, key=lambda o: o[0]))
        out = [o for o in out if o[2].get("kind") not in wanted or (o[1], str(o[2].get("id"))) not in gone]
    kept = once_per_answer(out)[0]  # each key holds its kind and profile, so reading fewer of either keeps the same copy
    return [o for o in kept if kinds is None or o[2].get("kind") in kinds], skipped
