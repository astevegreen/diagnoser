"""The hand-confirmed LOINC map (PLAN §6 M1 Normalization, §4.4 `mappings/`, §4.5).

- **Agents propose:** `diagnoser map propose <test name> <loinc> [--unit <unit>]`
  appends a `map_proposed` event. It changes nothing on its own: `rebuild`
  reads only `mappings/loinc_map.json`. The event goes under the first profile
  (by token) whose cache holds that test name without a code, because events
  are per profile and per machine (append-only, so the two machines never
  write one file), and `mappings/` accepts only its two fixed files.
- **The owner confirms on the page:** the Mappings page lists each test name in
  the cache with no code, with its count, the units and specimens its rows
  print (with counts) and any proposal. Confirming (the proposed code or one
  typed in its place) writes the map through `normalize.dump_map`; rejecting
  appends a `map_rejected` event that hides that proposal. `rebuild` then
  fills `loinc`.
- **Units that won't convert:** the map is keyed by the name alone, so a row
  printed in a unit the unit table has no factor for under the code (by
  `normalize.factor`, the same test `rebuild` uses) gets no standard value and
  stays out of the trend charts. The page says "N rows in <unit> won't convert
  under <code>" beside the proposal and beside each confirmed entry, and after a
  confirm that has such rows. It warns only: the owner can still confirm.

There is no CLI path that writes the map.
"""

from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from diagnoser import events, normalize
from diagnoser.errors import UserError
from diagnoser.paths import atomic_write_text
from diagnoser.review import append_event
from diagnoser.scrub import refuse_proposed

KINDS = ("map_proposed", "map_rejected")
MAX_UNIT = 20


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def read_events(root: Path, kinds: tuple[str, ...]) -> list[tuple[str, dict]]:
    """(profile, event) for each event of these kinds in the files, oldest first (events.read)."""
    return events.read(root, kinds)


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


def _cache_rows(conn: sqlite3.Connection) -> dict[str, list[tuple]]:
    """Each test name (as the map keys it) with its lab rows in the cache: (loinc, unit, specimen, has a number)."""
    out: dict[str, list[tuple]] = {}
    for name, loinc, unit, specimen, value in conn.execute(
        "SELECT analyte_raw, loinc, unit_raw, specimen, value_num FROM lab_results ORDER BY id"
    ):
        key = normalize.analyte_key(name)
        if key:
            out.setdefault(key, []).append((loinc, unit, specimen, value is not None))
    return out


def _tally(labels: list[tuple[str, str]]) -> list[dict]:
    """(grouping key, label as printed) pairs counted by key, most rows first; the label is the first spelling seen."""
    counts: dict[str, dict] = {}
    for k, label in labels:
        entry = counts.setdefault(k, {"label": label, "count": 0})
        entry["count"] += 1
    return sorted(counts.values(), key=lambda e: (-e["count"], e["label"].casefold()))


def _plural(n: int) -> str:
    return f"{n} row" if n == 1 else f"{n} rows"


def usage(rows: list[tuple], code: str | None) -> dict:
    """What a test name's rows print, and which won't convert under `code`.

    `units` and `specimens` count every row (a specimen only where one is printed);
    `wont_convert` counts the rows with a number whose unit `normalize.factor` has no
    factor for under `code`, one line per unit. No code, no warnings.
    """
    units = _tally([(normalize.unit_key(u), (u or "").strip()) for _l, u, _s, _n in rows])
    specimens = _tally([(s.strip().casefold(), s.strip()) for _l, _u, s, _n in rows if s and s.strip()])
    wont: list[str] = []
    if code:
        bad = _tally([(normalize.unit_key(u), (u or "").strip()) for _l, u, _s, has_num in rows
                      if has_num and normalize.factor(code, u) is None])
        for e in bad:
            where = f"in {e['label']}" if e["label"] else "with no unit"
            wont.append(f"{_plural(e['count'])} {where} won't convert under {code}")
    return {"units": units, "specimens": specimens, "wont_convert": wont}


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
    refuse_proposed(root, {"test name": [name, key], "unit": [unit]})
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
    cache = _cache_rows(conn) if conn is not None else {}
    if conn is not None:
        for key, entry in sorted(unmapped(conn).items()):
            if key in confirmed:
                continue  # confirmed since the last rebuild
            prop = props.get(key)
            rows = [r for r in cache.get(key, []) if r[0] is None]
            waiting.append(entry | {"profiles": sorted(entry["profiles"]), "proposal": prop}
                           | usage(rows, prop["loinc"] if prop else None))
    mapped = []
    for k, v in sorted(confirmed.items()):
        # The rows the map gives this code: those without one (before the next rebuild) or with it (after).
        rows = [r for r in cache.get(k, []) if r[0] is None or r[0] == v]
        mapped.append({"key": k, "loinc": v, "unit": (normalize.UNITS.get(v) or (None,))[0]} | usage(rows, v))
    return {"waiting": waiting, "confirmed": mapped, "cache": conn is not None}


def warnings(model: dict, key: str) -> list[str]:
    """The "won't convert" lines a page model shows for one confirmed test name (none when it isn't in the map)."""
    return next((c["wont_convert"] for c in model["confirmed"] if c["key"] == key), [])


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
