"""The hand-confirmed LOINC map (PLAN §6 M1 Normalization, §4.4 `mappings/`, §4.5).

- **Agents propose:** `diagnoser map propose <test name> <loinc> [--unit <unit>]`
  appends a `map_proposed` event. It changes nothing on its own: `rebuild`
  reads only `mappings/loinc_map.json`. The event goes under the first profile
  (by token) whose cache holds that test name without a code, because events
  are per profile and per machine (append-only, so the two machines never
  write one file), and `mappings/` accepts only its two fixed files.
- **The owner confirms on the page:** the Mappings page lists each test name in
  the cache with no code, with its count and any proposal. Confirming (the
  proposed code or one typed in its place) writes the map through
  `normalize.dump_map`; rejecting appends a `map_rejected` event that hides
  that proposal. `rebuild` then fills `loinc`.

There is no CLI path that writes the map.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from diagnoser import normalize
from diagnoser.errors import UserError
from diagnoser.layout import PROFILE, iter_files
from diagnoser.paths import atomic_write_text
from diagnoser.review import append_event

KINDS = ("map_proposed", "map_rejected")
MAX_UNIT = 20


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def read_events(root: Path, kinds: tuple[str, ...]) -> list[tuple[str, dict]]:
    """(profile, event) for each event of these kinds in the files, oldest first.

    Read from the files rather than the cache, so the page shows an action as
    soon as it is made, before the next `rebuild`.
    """
    out = []
    for rel, path in iter_files(root / "events"):
        if not rel.endswith(".jsonl") or rel.count("/") != 2:
            continue
        profile = rel.split("/")[0]
        if not re.fullmatch(PROFILE, profile):
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                ev = json.loads(line) if line.strip() else None
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict) and ev.get("kind") in kinds:
                out.append((profile, ev))
    out.sort(key=lambda pe: (str(pe[1].get("ts", "")), str(pe[1].get("id", ""))))
    return out


def unmapped(conn: sqlite3.Connection) -> dict[str, dict]:
    """Each test name (as the map keys it) with lab rows in the cache that have no code: count and profiles."""
    out: dict[str, dict] = {}
    rows = conn.execute(
        """
        SELECT r.analyte_raw, p.token FROM lab_results r
        JOIN documents d USING (doc_id) LEFT JOIN profiles p USING (profile_id)
        WHERE r.loinc IS NULL ORDER BY r.id
        """
    ).fetchall()
    for name, token in rows:
        key = normalize.analyte_key(name)
        if not key:
            continue
        entry = out.setdefault(key, {"key": key, "name": name, "count": 0, "profiles": set()})
        entry["count"] += 1
        if token:
            entry["profiles"].add(token)
    return out


def proposals(root: Path) -> dict[str, dict]:
    """The live proposal for each test name: the latest `map_proposed` that no `map_rejected` names."""
    events = read_events(root, KINDS)
    rejected = {ev.get("proposal") for _p, ev in events if ev["kind"] == "map_rejected"}
    live: dict[str, dict] = {}
    for _profile, ev in events:
        key = ev.get("key")
        if ev["kind"] != "map_proposed" or not isinstance(key, str) or ev.get("id") in rejected:
            continue
        if normalize.loinc_ok(ev.get("loinc", "")):
            live[key] = {"id": ev.get("id"), "loinc": ev["loinc"], "unit": ev.get("unit"), "ts": ev.get("ts")}
    return live


def propose(root: Path, conn: sqlite3.Connection, name: str, loinc: str, unit: str | None, machine: str, now: str | None = None) -> str:
    """Append a `map_proposed` event; returns the profile it was written under. Changes no map entry."""
    key = normalize.analyte_key(name)
    if not key:
        raise UserError("give the test name as printed")
    if not normalize.loinc_ok(loinc):
        raise UserError("that isn't a valid LOINC code (digits, a dash and the check digit, as 4548-4)")
    if unit is not None and (not unit.strip() or len(unit) > MAX_UNIT):
        raise UserError(f"the unit must be 1 to {MAX_UNIT} characters")
    found = unmapped(conn).get(key)
    if not found or not found["profiles"]:
        raise UserError("no lab row in the cache has that test name without a code; run `uv run diagnoser rebuild` if it is new")
    profile = sorted(found["profiles"])[0]
    event = {"id": f"ev-{secrets.token_hex(8)}", "ts": now or _now(), "kind": "map_proposed", "key": key, "loinc": loinc,
             "by": "agent"}
    if unit:
        event["unit"] = unit.strip()
    append_event(root, profile, machine, event)
    return profile


def page_model(root: Path, conn: sqlite3.Connection | None) -> dict:
    """What the Mappings page shows: test names waiting for a code, and the confirmed map."""
    confirmed = normalize.load_map(root)
    props = proposals(root)
    waiting = []
    if conn is not None:
        for key, entry in sorted(unmapped(conn).items()):
            if key in confirmed:
                continue  # confirmed since the last rebuild
            waiting.append(entry | {"profiles": sorted(entry["profiles"]), "proposal": props.get(key)})
    rows = [{"key": k, "loinc": v, "unit": (normalize.UNITS.get(v) or (None,))[0]} for k, v in sorted(confirmed.items())]
    return {"waiting": waiting, "confirmed": rows, "cache": conn is not None}


def listed(model: dict) -> set[str]:
    """The test names a page model shows, waiting or already in the map."""
    return {w["key"] for w in model["waiting"]} | {c["key"] for c in model["confirmed"]}


def confirm(root: Path, key: str, loinc: str, listed: set[str]) -> None:
    """Write one entry into the map (the owner's action, from the page only). `listed` is the test names the page shows."""
    loinc = loinc.strip()
    if not normalize.loinc_ok(loinc):
        raise UserError("that isn't a valid LOINC code (digits, a dash and the check digit, as 4548-4)")
    if key not in listed:
        raise UserError("that test name isn't one the page listed")
    entries = normalize.load_map(root)
    entries[key] = loinc
    atomic_write_text(root.joinpath(*normalize.MAP_PATH), normalize.dump_map(entries))


def reject(root: Path, key: str, machine: str, now: str | None = None) -> bool:
    """Hide the live proposal for this test name with a `map_rejected` event. False when there was none."""
    live = proposals(root).get(key)
    if live is None:
        return False
    profile = next((p for p, ev in read_events(root, ("map_proposed",)) if ev.get("id") == live["id"]), None)
    if profile is None:
        return False
    append_event(root, profile, machine, {"id": f"ev-{secrets.token_hex(8)}", "ts": now or _now(), "kind": "map_rejected",
                                          "key": key, "proposal": live["id"]})
    return True
