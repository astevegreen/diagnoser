"""The hand-confirmed LOINC map (PLAN §6 M1 Normalization, §4.4 `mappings/`, §4.5).

- **Agents propose:** `diagnoser map propose <test name> <loinc> [--specimen <specimen> | --no-specimen]
  [--unit <unit>]` appends a `map_proposed` event. It changes nothing on its
  own: `rebuild` reads only `mappings/loinc_map.json`. The event goes under the
  first profile (by token) whose cache holds a row the code would reach, because
  events are per profile and per machine (append-only, so the two machines never
  write one file), and `mappings/` accepts only its two fixed files.
- **An entry is a test name, or a name with a specimen** (`normalize.map_key`:
  `glucose|urine`), which wins for the rows with that specimen. The page lists
  the rows of one name apart by specimen, and says when one code covers, or
  would cover, several. A row with no recorded specimen takes the name's own code,
  or one saved for such rows only (`glucose|(none)`, `normalize.blank_key`), which no
  row that records a specimen ever takes. That one also leaves out the rows of a report
  that shows a test on urine or another sample, or has rows held for review (`lab_names.other_samples`).
- **Some names come with a suggestion** (`semen.suggest`, and `lab_names.suggest` for hormones, urine, clotting and
  other tests, both built in): the page fills in the code for the owner to save or change. A live proposal wins, and a suggestion writes nothing.
- **The owner confirms on the page:** the Mappings page lists each test name in
  the cache with rows that have no code, with their count, the units and
  specimens they print (with counts) and any proposal. Confirming (the proposed
  code or one typed in its place) writes the map through `normalize.dump_map`;
  rejecting appends a `map_rejected` event that hides that proposal. `rebuild`
  then fills `loinc`; until it does, the page says the map has changed
  (`normalize.map_behind`). A saved entry can be changed or taken out again.
- **The suggestions can be saved together** (owner, 25 Dec 2026): the page lists them
  with their notes, each ticked, and one button saves the ticked ones
  (`accept_suggested`). A name with a live proposal, and a code the owner turned
  down for that name before (taking it out of the map is one way), stay out of the list (`_suggested`).
- **Units that won't convert:** a row printed in a unit the unit table has no
  factor for under the code (by `normalize.factor`, the same test `rebuild` uses)
  gets no standard value and stays out of the trend charts. The page says "N rows
  in <unit> won't convert under <code>" beside the proposal and beside each
  confirmed entry, and after a confirm that has such rows. It warns only: the
  owner can still confirm.

There is no CLI path that writes the map.
"""

from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from diagnoser import events, lab_names, normalize, semen
from diagnoser.errors import UserError
from diagnoser.paths import atomic_write_text
from diagnoser.events import append as append_event
from diagnoser.scrub import refuse_proposed

KINDS = ("map_proposed", "map_rejected")
REMOVED = "map_removed"  # the owner took a code out of the map: it isn't suggested with the rest again
MAX_UNIT = 20
MAX_SPECIMEN = 60


class Row(NamedTuple):
    """One lab row of the cache, as the page counts it."""

    name: str
    loinc: str | None
    unit: str | None
    specimen: str | None
    has_num: bool
    profile: str | None
    loinc_source: str | None = None
    blank_ok: bool = False  # records no specimen, and its report shows no other sample: a `(none)` entry reaches it


class Proposed(NamedTuple):
    """What `propose` wrote: the profile it went under, and counts of the rows the code would reach."""

    profile: str
    rows: int
    specimens: int  # how many different specimens those rows record
    unrecorded: int  # rows that record none


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def read_events(root: Path, kinds: tuple[str, ...]) -> list[tuple[str, dict]]:
    """(profile, event) for each event of these kinds in the files, oldest first (events.read)."""
    return events.read(root, kinds)


def _cache_rows(conn: sqlite3.Connection) -> dict[str, list[Row]]:
    """Each test name (as the map keys it) with its lab rows in the cache."""
    out: dict[str, list[Row]] = {}
    others = lab_names.other_samples(conn)
    for name, loinc, loinc_source, unit, specimen, value, token, doc_id in conn.execute(
        """
        SELECT r.analyte_raw, r.loinc, r.loinc_source, r.unit_raw, r.specimen, r.value_num, p.token, r.doc_id FROM lab_results r
        JOIN documents d USING (doc_id) LEFT JOIN profiles p USING (profile_id) ORDER BY r.id
        """
    ):
        key = normalize.analyte_key(name)
        if key:
            out.setdefault(key, []).append(Row(name, loinc, unit, specimen, value is not None, token, loinc_source,
                                                 lab_names.blank_ok(name, specimen, unit, doc_id, others)))
    return out


def _entry(confirmed: dict[str, str], r: Row) -> str | None:
    """The key of the map entry that covers this row."""
    return normalize.map_entry(confirmed, r.name, r.specimen, blank_ok=r.blank_ok)


def _uncoded(cache: dict[str, list[Row]], confirmed: dict[str, str], undone: set[tuple[str, str]] = frozenset()) -> dict[str, list[Row]]:
    """Each test name with its rows that have no code (or had an auto code undone) and no map entry. A row still carrying the
    code of an entry taken out since the last rebuild is one of them: the next rebuild takes that code off."""
    def _needs_code(r: Row) -> bool:
        if _entry(confirmed, r) is not None:
            return False
        if r.loinc is None or r.loinc_source == "map":
            return True
        if r.loinc_source == "auto":
            return (normalize.map_key(r.name, r.specimen), r.loinc) in undone or (normalize.analyte_key(r.name), r.loinc) in undone
        return False

    out = {k: [r for r in rows if _needs_code(r)] for k, rows in cache.items()}
    return {k: out[k] for k in sorted(out) if out[k]}


def waiting_names(conn: sqlite3.Connection, confirmed: dict[str, str]) -> list[str]:
    """The test names with rows still waiting for a code."""
    return list(_uncoded(_cache_rows(conn), confirmed))


def _by_specimen(rows: list[Row]) -> list[tuple[str, str, list[Row]]]:
    """(specimen as the map keys it, label, rows) per specimen, most rows first; "" is no recorded specimen, always last."""
    groups: dict[str, list[Row]] = {}
    for r in rows:
        groups.setdefault(normalize.specimen_key(r.specimen), []).append(r)
    out = []
    for sp, rs in groups.items():
        label = sp[:1].upper() + sp[1:] if sp in normalize.SPECIMENS else (rs[0].specimen or "").strip()
        out.append((sp, label if sp else "", rs))
    return sorted(out, key=lambda g: (not g[0], -len(g[2]), g[0]))


def _mix(rows: list[Row]) -> list[str]:
    """`["Serum or plasma (2)", "Urine (1)", "no specimen recorded (3)"]` when the rows record two specimens or more, else []."""
    groups = _by_specimen(rows)
    if sum(1 for sp, _label, _rs in groups if sp) < 2:
        return []
    return [f"{label or 'no specimen recorded'} ({len(rs)})" for _sp, label, rs in groups]


def _tally(labels: list[tuple[str, str]]) -> list[dict]:
    """(grouping key, label as printed) pairs counted by key, most rows first; the label is the first spelling seen."""
    counts: dict[str, dict] = {}
    for k, label in labels:
        entry = counts.setdefault(k, {"label": label, "count": 0})
        entry["count"] += 1
    return sorted(counts.values(), key=lambda e: (-e["count"], e["label"].casefold()))


def _plural(n: int) -> str:
    return f"{n} row" if n == 1 else f"{n} rows"


def usage(rows: list[Row], code: str | None) -> dict:
    """What a test name's rows print, and which won't convert under `code`.

    `units` and `specimens` count every row (a specimen only where one is printed);
    `wont_convert` counts the rows with a number whose unit `normalize.factor` has no
    factor for under `code`, one line per unit. No code, no warnings.
    """
    units = _tally([(normalize.unit_key(u), (u or "").strip()) for u in (r.unit for r in rows)])
    specimens = _tally([(s.strip().casefold(), s.strip()) for s in (r.specimen for r in rows) if normalize.specimen_key(s)])
    wont: list[str] = []
    if code:
        bad = _tally([(normalize.unit_key(r.unit), (r.unit or "").strip()) for r in rows
                      if r.has_num and normalize.factor(code, r.unit) is None])
        for e in bad:
            where = f"in {e['label']}" if e["label"] else "with no unit"
            wont.append(f"{_plural(e['count'])} {where} won't convert under {code}")
    return {"units": units, "specimens": specimens, "unrecorded": len(rows) - sum(e["count"] for e in specimens), "wont_convert": wont}


def proposals(root: Path) -> dict[str, dict]:
    """The live proposal for each map key (a test name, or a name with a specimen): the latest `map_proposed` that no `map_rejected` names."""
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


def propose(root: Path, conn: sqlite3.Connection, name: str, loinc: str, unit: str | None, machine: str, now: str | None = None,
            specimen: str | None = None, no_specimen: bool = False) -> Proposed:
    """Append a `map_proposed` event for the name, for its rows with one specimen, or for those with none recorded. Changes no map entry."""
    if no_specimen and specimen is not None:
        raise UserError("give --specimen or --no-specimen, not both")
    bare = normalize.analyte_key(name)
    if not bare:
        raise UserError("give the test name as printed")
    if not normalize.loinc_ok(loinc):
        raise UserError("that isn't a valid LOINC code (digits, a dash and the check digit, as 4548-4)")
    if unit is not None and (not unit.strip() or len(unit) > MAX_UNIT):
        raise UserError(f"the unit must be 1 to {MAX_UNIT} characters")
    if specimen is not None and (not normalize.specimen_key(specimen) or len(specimen) > MAX_SPECIMEN):
        raise UserError(f"the specimen must be 1 to {MAX_SPECIMEN} characters, as printed; use --no-specimen for rows that record none")
    key = normalize.blank_key(name) if no_specimen else normalize.map_key(name, specimen)
    refuse_proposed(root, {"test name": [name, bare], "unit": [unit], "specimen": [specimen, normalize.specimen_key(specimen)]})
    confirmed = normalize.load_map(root)
    if key in confirmed:
        raise UserError("the map already has a code for that; the owner confirmed it")
    rows = _cache_rows(conn).get(bare, [])
    if no_specimen:
        rows = [r for r in rows if r.blank_ok and r.loinc in (None, confirmed.get(bare))]
    elif specimen is None:
        rows = [r for r in rows if r.loinc is None and _entry(confirmed, r) is None]
    else:
        # A row the name's own code reaches counts too: a code for its specimen takes over. The cache can't tell it from a
        # row that came with that same code printed, which keeps it, so the count can include such a row.
        rows = [r for r in rows if normalize.map_key(name, r.specimen) == key and r.loinc in (None, confirmed.get(bare))]
    tokens = sorted({r.profile for r in rows if r.profile})
    if not tokens:
        if no_specimen:
            raise UserError("no lab row in the cache has that test name, no code and no recorded specimen, on a report with no test on urine or "
                            "another sample; run `uv run diagnoser rebuild` if it is new")
        what = "that test name" if specimen is None else "that test name and specimen"
        raise UserError(f"no lab row in the cache has {what} without a code; run `uv run diagnoser rebuild` if it is new")
    event = {"id": f"ev-{secrets.token_hex(8)}", "ts": now or _now(), "kind": "map_proposed", "key": key, "loinc": loinc,
             "by": "agent"}
    if unit:
        event["unit"] = unit.strip()
    append_event(root, tokens[0], machine, event)
    groups = [sp for sp, _label, _rs in _by_specimen(rows)]
    return Proposed(tokens[0], len(rows), len([sp for sp in groups if sp]), sum(1 for r in rows if not normalize.specimen_key(r.specimen)))


def _turned_down(root: Path, undone: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """(test name, code) pairs the owner said no to, for any specimen of the name: an automatic match undone, a proposal
    rejected, or a code taken out of the map."""
    evs = [ev for _p, ev in read_events(root, (*KINDS, REMOVED))]
    rejected = {ev.get("proposal") for ev in evs if ev["kind"] == "map_rejected"}
    proposed = {(ev["key"], ev.get("loinc")) for ev in evs if ev["kind"] == "map_proposed" and isinstance(ev.get("key"), str) and ev.get("id") in rejected}
    removed = {(ev["key"], ev.get("loinc")) for ev in evs if ev["kind"] == REMOVED and isinstance(ev.get("key"), str)}
    return {(key.partition("|")[0], code) for key, code in undone | proposed | removed}


def _suggested(waiting: list[dict], refused: set[tuple[str, str]]) -> list[dict]:
    """The suggestions the page offers to save together: one per name when it has rows with no recorded specimen and the name
    is enough by itself, else one per specimen and one for the rows that record none."""
    out = []
    for w in waiting:
        blank = [w["blank"]] if w["blank"] else []
        if any(c["proposal"] for c in (w["every"], *w["choices"], *blank)):
            continue  # an agent's proposal is answered on its own
        for c in [w["every"]] if w["unrecorded"] and w["every"]["suggestion"] else [*w["choices"], *blank]:
            hint = c["suggestion"]
            if hint and (w["key"], hint["loinc"]) not in refused:
                out.append({"key": c["key"], "name": w["name"], "label": c["label"], "count": c["count"], "units": c["units"],
                            "mix": w["mix"] if c is w["every"] else []} | hint)
    return out


def _choice(key: str, label: str, rows: list[Row], props: dict[str, dict]) -> dict:
    """One form of the page: the map key it saves, the rows it reaches, and the live proposal for it."""
    prop = props.get(key)
    about = (rows[0].name, [r.specimen for r in rows], [r.unit for r in rows if r.has_num])
    if prop:
        hint = None
    elif key.endswith(f"|{normalize.NO_SPECIMEN}"):
        hint = lab_names.suggest(*about, any_specimen=True, unrecorded=True)
    else:
        hint = next((h for m in (semen, lab_names) if (h := m.suggest(*about, any_specimen="|" not in key))), None)
    return {"key": key, "label": label, "count": len(rows), "proposal": prop, "suggestion": hint} | usage(rows, prop["loinc"] if prop else None)


def page_model(root: Path, conn: sqlite3.Connection | None) -> dict:
    """What the Mappings page shows: test names waiting for a code, and the confirmed map.

    A waiting name has one choice per recorded specimen (`choices`) and one for the name itself (`every`),
    which reaches all its waiting rows; `every_first` says the second is needed (rows with no recorded specimen,
    or a proposal for it), else the page folds it away. `blank` is the choice for the rows with no recorded specimen that a
    `(none)` entry would reach, None when there are none; `blank_first` says to show it open, and then the name's own is
    folded. A confirmed name lists the specimens it covers
    (`choices`), each of which can be given its own code."""
    confirmed = normalize.load_map(root)
    undone = normalize.auto_undone(root)
    props = proposals(root)
    cache = _cache_rows(conn) if conn is not None else {}

    def choices(name: str, rows: list[Row]) -> list[dict]:
        return [_choice(normalize.map_key(name, sp), label, rs, props) for sp, label, rs in _by_specimen(rows) if sp]

    waiting = []
    for key, rows in _uncoded(cache, confirmed, undone).items():
        by = choices(key, rows)
        every = _choice(key, "", rows, props)
        unrecorded = len(rows) - sum(c["count"] for c in by)
        bare_rows = [r for r in rows if r.blank_ok]
        blank = _choice(normalize.blank_key(key), "not recorded", bare_rows, props) if bare_rows else None
        if blank and every["suggestion"]:
            blank["suggestion"] = None  # the name is enough by itself
        blank_first = bool(blank and (blank["proposal"] or blank["suggestion"]))
        waiting.append({"key": key, "name": rows[0].name, "count": len(rows), "profiles": sorted({r.profile for r in rows if r.profile}),
                        "choices": by, "every": every, "unrecorded": unrecorded, "mix": _mix(rows),
                        "blank": blank, "blank_first": blank_first,
                        "every_first": bool(every["proposal"] or (unrecorded and not blank_first))})
    auto_groups: dict[tuple[str, str], list[Row]] = {}
    for rows in cache.values():
        for r in rows:
            if r.loinc_source != "auto" or not r.loinc:
                continue
            if _entry(confirmed, r) is not None:
                continue
            mk = normalize.map_key(r.name, r.specimen)
            if (mk, r.loinc) in undone or (normalize.analyte_key(r.name), r.loinc) in undone:
                continue
            auto_groups.setdefault((mk, r.loinc), []).append(r)
    auto_matched = []
    for (mk, code), rows in sorted(auto_groups.items()):
        _name, _, specimen = mk.partition("|")
        lab = lab_names.CODES.get(code)
        auto_matched.append({
            "key": mk,
            "name": rows[0].name,
            "specimen": specimen,
            "loinc": code,
            "long_name": lab.long_name if lab else "",
            "count": len(rows),
            "unit": (normalize.UNITS.get(code) or (None,))[0],
        } | usage(rows, code))
    mapped = []
    for k, v in sorted(confirmed.items()):
        name, _, specimen = k.partition("|")
        # The rows the map gives this code: those with it, and those the next rebuild gives it to. A row that came with another code keeps that.
        rows = [r for r in cache.get(name, []) if (r.loinc in (None, v) or r.loinc_source in ("map", "auto"))
                and _entry(confirmed, r) == k]
        own = [] if specimen else choices(name, rows)
        for c in own:  # its code already covers them
            if c["suggestion"] and c["suggestion"]["loinc"] == v:
                c["suggestion"] = None
        if not specimen and (bare_rows := [r for r in rows if r.blank_ok]):
            own.append(_choice(normalize.blank_key(name), "not recorded", bare_rows, props) | {"suggestion": None})  # the owner picked the name's code
        mapped.append({"key": k, "name": name, "specimen": "not recorded" if specimen == normalize.NO_SPECIMEN else specimen, "loinc": v, "unit": (normalize.UNITS.get(v) or (None,))[0],
                       "mix": _mix(rows), "choices": own} | usage(rows, v))
    return {"waiting": waiting, "suggested": _suggested(waiting, _turned_down(root, undone)), "auto": auto_matched, "confirmed": mapped, "cache": conn is not None,
            "behind": conn is not None and normalize.map_behind(conn, confirmed, undone)}


def warnings(model: dict, key: str) -> list[str]:
    """The "won't convert" lines a page model shows for one confirmed entry (none when it isn't in the map)."""
    return next((c["wont_convert"] for c in model["confirmed"] if c["key"] == key), [])


def listed(model: dict) -> set[str]:
    """The map keys a page model shows, waiting, auto-matched, or already in the map."""
    keys = {w["key"] for w in model["waiting"]} | {a["key"] for a in model.get("auto", [])} | {c["key"] for c in model["confirmed"]}
    keys |= {w["blank"]["key"] for w in model["waiting"] if w["blank"]}
    return keys | {c["key"] for e in (*model["waiting"], *model["confirmed"]) for c in e["choices"]}


def _record_no(root: Path, kind: str, key: str, loinc: str, machine: str, now: str | None) -> None:
    """Append the owner's "not this code" under the first profile: the map is the household's, and events are per profile."""
    import tomllib

    profile = None
    try:
        data = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8"))
        tokens = sorted((data.get("profiles") or {}).keys())
        profile = tokens[0] if tokens else None
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        profile = None
    if not profile:
        raise UserError("no profile found to record this change under")
    append_event(root, profile, machine, {"id": f"ev-{secrets.token_hex(8)}", "ts": now or _now(), "kind": kind, "key": key, "loinc": loinc})


def undo_auto(root: Path, key: str, loinc: str, machine: str, now: str | None = None) -> bool:
    """Undo an automatic clear `lab_names.py` match with a `loinc_auto_undone` event (page only)."""
    key, loinc = (key or "").strip(), (loinc or "").strip()
    if not key or not normalize.loinc_ok(loinc):
        raise UserError("pick an automatic match to undo")
    if (key, loinc) in normalize.auto_undone(root):
        return False
    _record_no(root, "loinc_auto_undone", key, loinc, machine, now)
    return True


def confirm(root: Path, key: str, loinc: str, listed: set[str]) -> None:
    """Write one entry into the map (the owner's action, from the page only). `listed` is the keys the page shows."""
    loinc = loinc.strip()
    if not normalize.loinc_ok(loinc):
        raise UserError("that isn't a valid LOINC code (digits, a dash and the check digit, as 4548-4)")
    if key not in listed:
        raise UserError("that test name isn't one the page listed")
    entries = normalize.load_map(root)
    entries[key] = loinc
    atomic_write_text(root.joinpath(*normalize.MAP_PATH), normalize.dump_map(entries))


def accept_suggested(root: Path, picks: list[str], model: dict) -> bool:
    """Write the ticked suggestions into the map together (the owner's action, from the page only). `picks` are "<code> <map key>".

    A pick counts only while `model` still suggests that code for that key, or when the map already holds it (the button
    pressed twice). False when some of them do neither."""
    now = {f"{s['loinc']} {s['key']}": s for s in model["suggested"]}
    asked = set(picks)
    if not asked:
        raise UserError("tick at least one suggested code")
    entries = normalize.load_map(root)
    held = asked & {f"{code} {key}" for key, code in entries.items()}
    new = {s["key"]: s["loinc"] for pick, s in now.items() if pick in asked - held}
    if not held and not new:
        raise UserError("the suggestions have changed since this page was loaded; look at them again below")
    if new:
        atomic_write_text(root.joinpath(*normalize.MAP_PATH), normalize.dump_map(new | entries))
    return len(held) + len(new) == len(asked)


def remove(root: Path, key: str, loinc: str, machine: str, now: str | None = None) -> bool:
    """Take one entry out of the map (the owner's action, from the page only). False when the map no longer holds this code for it."""
    entries = normalize.load_map(root)
    if key not in entries or entries[key] != loinc:
        return False
    del entries[key]
    _record_no(root, REMOVED, key, loinc, machine, now)  # first: else a failure here would leave the code to come back ticked
    atomic_write_text(root.joinpath(*normalize.MAP_PATH), normalize.dump_map(entries))
    return True


def reject(root: Path, key: str, machine: str, now: str | None = None) -> bool:
    """Hide the live proposal for this key with a `map_rejected` event. False when there was none."""
    live = proposals(root).get(key)
    if live is None:
        return False
    profile = next((p for p, ev in read_events(root, ("map_proposed",)) if ev.get("id") == live["id"]), None)
    if profile is None:
        return False
    append_event(root, profile, machine, {"id": f"ev-{secrets.token_hex(8)}", "ts": now or _now(), "kind": "map_rejected",
                                          "key": key, "proposal": live["id"]})
    return True
