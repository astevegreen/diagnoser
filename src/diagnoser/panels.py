"""The panels the owner accepted, and how much of one a report holds (owner, 21 Dec 2026).

The follow-up scanner (`followups.suggest`) reads a panel's name in a follow-up only through a panel the owner
accepted from `panel_drafts.DRAFTS` on the page (`/panels`). No CLI command writes a decision, and no agent does.

**One decision for everyone in the house.** What a panel contains doesn't depend on the person, so a decision
isn't made per profile as a set range is. Events live in a profile's log, so it is written once, in the first
profile's (as the LOINC map's proposals are), and read from every profile's: the latest per panel wins. Whose
documents are looked at stays per profile, in the scanner.

- `panel_accepted` copies the whole panel, so a later edit of the draft never changes it; accepting again replaces it.
- `panel_withdrawn` ends it. `panel_declined` says the owner doesn't want the draft, and ends it too.

`rebuild` loads these events like any other, and the scanner replays them from the cache (`from_cache`), so there
is no table of their own. `stale` says the cache lacks one.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from diagnoser import events, normalize, panel_drafts
from diagnoser.errors import UserError

ACCEPTED, WITHDRAWN, DECLINED = "panel_accepted", "panel_withdrawn", "panel_declined"
KINDS = (ACCEPTED, WITHDRAWN, DECLINED)
FIELDS = ("panel_id", "name", "draft_hash", "tests", "names", "conditional_word", "sources", "changed")
_ID = re.compile(r"pd-[a-z0-9]+(?:-[a-z0-9]+)*")
_HASH = re.compile(r"[0-9a-f]{16}")
_URL = re.compile(r"https?://\S+")
NOT_CODED = "some results have no code yet"
# A result printed under a panel test's name but taken from something other than blood isn't that test.
_NOT_BLOOD = re.compile(r"\b(?:urine|stool|f(?:a)?eces|csf|cerebrospinal|saliva|sputum|semen|sem|smn|seminal|ejaculate|swab|(?:synovial|pleural|body) fluid)\b", re.IGNORECASE)


def words(text: str | None) -> str:
    """Casefolded words joined by single spaces and padded with one, so a phrase matches only whole words."""
    return f" {' '.join(re.sub(r'[^0-9a-z]+', ' ', (text or '').casefold()).split())} "


# ---- the decisions ----------------------------------------------------------------------------------------------


def _line(x: Any) -> bool:
    return isinstance(x, str) and bool(x.strip()) and len(x) <= 300 and x.isprintable()


def check(panel: Mapping[str, Any]) -> dict:
    """The accepted panel's payload, or UserError naming what is wrong. Replay runs it too, so a hand-edited event
    that doesn't fit is left out, never half read."""
    p = {k: panel.get(k) for k in FIELDS}
    if not (isinstance(p["panel_id"], str) and _ID.fullmatch(p["panel_id"])) or not _line(p["name"]):
        raise UserError("a panel needs its id and name")
    if not (isinstance(p["draft_hash"], str) and _HASH.fullmatch(p["draft_hash"])) or not isinstance(p["changed"], bool):
        raise UserError("a panel says which draft it came from and whether it was changed")
    tests, names, sources = p["tests"], p["names"], p["sources"]
    if not (isinstance(tests, list) and all(
        isinstance(t, dict) and _line(t.get("key")) and _line(t.get("label")) and isinstance(t.get("conditional"), bool)
        and isinstance(t.get("codes"), list) and t["codes"] and all(normalize.loinc_ok(c) for c in t["codes"])
        and isinstance(t.get("names"), list) and all(_line(n) for n in t["names"]) for t in tests
    )):
        raise UserError("a panel's tests each need a key, a label and LOINC codes")
    if len({t["key"] for t in tests}) != len(tests):
        raise UserError("a panel lists each test once")
    if all(t["conditional"] for t in tests):
        raise UserError("tick at least one test the panel always has")
    if not (isinstance(names, list) and names and all(_line(n) and words(n).strip() for n in names)):
        raise UserError("tick at least one name for the panel")
    if any(t["conditional"] for t in tests) != bool(p["conditional_word"]) or (p["conditional_word"] and not _line(p["conditional_word"])):
        raise UserError("a panel's conditional tests need a word for them")
    if not (isinstance(sources, list) and sources and all(
        isinstance(s, dict) and _line(s.get("body")) and _line(s.get("document")) and isinstance(s.get("year"), int)
        and isinstance(s.get("url"), str) and _URL.fullmatch(s["url"]) for s in sources
    )):
        raise UserError("a panel needs its sources")
    return p


@dataclass
class Decisions:
    accepted: dict[str, dict] = field(default_factory=dict)  # panel_id -> its payload, with accepted_at
    declined: dict[str, dict] = field(default_factory=dict)  # panel_id -> {draft_hash, declined_at}
    skipped: int = 0  # events that don't fit, left out


def replay(evs: Iterable[Mapping[str, Any]]) -> Decisions:
    """The decisions in event order: the latest per panel wins."""
    d = Decisions()
    for ev in evs:
        try:
            pid, ts = ev.get("panel_id"), ev.get("ts")
            if not (isinstance(pid, str) and _ID.fullmatch(pid) and isinstance(ts, str) and ts):
                raise UserError("a panel decision names its panel and time")
            made = check(ev) | {"accepted_at": ts} if ev.get("kind") == ACCEPTED else None
        except UserError:
            d.skipped += 1
            continue
        d.accepted.pop(pid, None)
        d.declined.pop(pid, None)
        if made is not None:
            d.accepted[pid] = made
        elif ev.get("kind") == DECLINED:
            d.declined[pid] = {"draft_hash": ev.get("draft_hash"), "declined_at": ts}
    return d


def _written(root: Path, tokens: Collection[str]) -> list[dict]:
    return [ev for who, ev in events.read(root, KINDS) if who in tokens]


def decisions_now(root: Path, tokens: Collection[str]) -> Decisions:
    """The decisions in the event files of the profiles in profiles.toml, so one shows before the next rebuild."""
    return replay(_written(root, tokens))


def _cached(conn: sqlite3.Connection) -> list[dict]:
    marks = ", ".join("?" * len(KINDS))
    return [json.loads(p) for (p,) in conn.execute(
        f"SELECT payload FROM events WHERE kind IN ({marks}) ORDER BY ts, day, machine, seq, id", KINDS)]


def from_cache(conn: sqlite3.Connection) -> list[dict]:
    """The accepted panels the cache holds, by id: what the scanner reads."""
    return [p for _, p in sorted(replay(_cached(conn)).accepted.items())]


def stale(conn: sqlite3.Connection, root: Path) -> bool:
    """Whether the event files hold a panel decision the cache lacks, or the other way round."""
    tokens = {t for (t,) in conn.execute("SELECT token FROM profiles")}

    def key(evs: list[dict]) -> list[str]:
        return sorted(json.dumps(ev, sort_keys=True) for ev in evs)

    return key(_cached(conn)) != key(_written(root, tokens))


# The writers. Only the `/panels` page calls them.


def _write(root: Path, tokens: Collection[str], machine: str, ev: dict) -> dict:
    if not tokens:
        raise UserError("add a profile on Setup first")
    events.append(root, min(tokens), machine, ev)
    return ev


def accept(root: Path, tokens: Collection[str], machine: str, panel: Mapping[str, Any], ts: str | None = None) -> dict:
    """Accept, change or accept again a panel (`panel_drafts.accepted` makes one from a draft)."""
    return _write(root, tokens, machine, events.new(ACCEPTED, ts) | check(panel))


def withdraw(root: Path, tokens: Collection[str], machine: str, panel_id: str, ts: str | None = None) -> dict:
    if panel_id not in decisions_now(root, tokens).accepted:
        raise UserError("that panel isn't accepted")
    return _write(root, tokens, machine, events.new(WITHDRAWN, ts, panel_id=panel_id))


def decline(root: Path, tokens: Collection[str], machine: str, draft: panel_drafts.Draft, ts: str | None = None) -> dict:
    return _write(root, tokens, machine, events.new(DECLINED, ts, panel_id=draft.panel_id, draft_hash=panel_drafts.draft_hash(draft)))


# ---- reading a follow-up and a report ---------------------------------------------------------------------------


def _spans(text: str, name: str) -> list[tuple[int, int]]:
    """Where a name stands in the text as whole words, a plural "s" allowed."""
    return [m.span(1) for m in re.finditer(rf"(?= ({re.escape(words(name).strip())}s?) )", words(text))]


def named(text: str | None, accepted: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The accepted panels whose names a follow-up uses. The longest name wins: "comprehensive metabolic panel" names
    that panel, never one that also goes by "metabolic panel". A drafted panel's name counts here even before it is
    accepted, or a follow-up that asks for it would read as another panel; it can only stop a match, never make one."""
    text, accepted = text or "", list(accepted)
    if not accepted:
        return []
    known = {n for p in accepted for n in p["names"]} | {n.text for d in panel_drafts.DRAFTS for n in d.names if n.on}
    every = [span for n in known for span in _spans(text, n)]
    return [p for p in accepted if any(
        not any(a <= start and end <= b and b - a > end - start for a, b in every)
        for n in p["names"] for start, end in _spans(text, n)
    )]


def test_of(panel: Mapping[str, Any], code: str | None, name: str | None, specimen: str | None) -> Mapping[str, Any] | None:
    """The panel's test that a result is: by its code when it has one, else by its whole printed name."""
    for t in panel["tests"]:
        if code in t["codes"] if code else any(words(name) == words(n) for n in t["names"]) and not _NOT_BLOOD.search(specimen or ""):
            return t
    return None


def count(panel: Mapping[str, Any], results: Iterable[tuple[str | None, str | None, str | None]]) -> dict:
    """How much of the panel a report holds, from its results as (code, printed name, specimen). A test counts once
    however often it is printed. `of` leaves out the conditional tests, which a report may rightly not print.
    `not_coded` says a result with no code could be one of the tests not found."""
    held, not_coded = set(), False
    for code, name, specimen in results:
        t = test_of(panel, code, name, specimen)
        if t is not None:
            held.add(t["key"])
        elif not code and not _NOT_BLOOD.search(specimen or ""):
            not_coded = True
    core = {t["key"] for t in panel["tests"] if not t["conditional"]}
    conditional = {t["key"] for t in panel["tests"]} - core
    missing = bool(core - held) or bool(conditional and not conditional & held)
    return {"panel": panel["name"], "held": len(core & held), "of": len(core), "conditional_word": panel["conditional_word"],
            "conditional": len(conditional & held), "not_coded": not_coded and missing}


def count_text(c: Mapping[str, Any]) -> str:
    """ "lipid panel: 1 of 4 tests". With nothing counted and a result that couldn't be, it says only that: never "0 of 4"."""
    if not c["held"] and not c["conditional"]:
        return f"{c['panel']}: {NOT_CODED if c['not_coded'] else 'none of its tests'}"
    out = f"{c['panel']}: {c['held']} of {c['of']} test{'s' if c['of'] != 1 else ''}"
    if c["conditional_word"]:
        out += f", {'with a' if c['conditional'] else 'no'} {c['conditional_word']}"
    return out + (f"; {NOT_CODED}" if c["not_coded"] else "")
