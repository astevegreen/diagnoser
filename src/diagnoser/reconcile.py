"""The reconciliation queue (PLAN §5.2, §6 M2a): where the records and the medication log disagree.

`rebuild` computes it into `reconciliation_items` after the log and the
record tables are loaded (`apply`). Each row has a stable `key`, so an answer
(an event) still finds it after the next rebuild renumbers the ids:

- **`unlogged_mention`** (`unlogged_mention:<profile>:<folded name>`): a
  record names a medication that matches no log item. One row per name and
  profile, pointing at the latest mention, so ten letters naming the same
  drug make one question;
- **`rx_without_record`** (`rx_without_record:<item_id>`): a prescription in
  the log that no record names. OTC drugs, vitamins and supplements are fine
  without records;
- **`dose_mismatch`** (`dose_mismatch:<doc_id>:<n>:<item_id>`, n the
  mention's place in its document): a record gives a dose on a date when the
  log's periods that may have been active all hold another amount (or unit).
  A dose said two ways ("1 tablet (20 mg)", "10-20 mg") may match by either;
- **`date_conflict`** (same shape): a record lists the medication as taken
  (`med_list`, `started`, `prescribed`) on a date when no period of the item
  may have been active, or as stopped on a date when one certainly was;
- **`proposed`** rows come from `regimen propose` (another module). This one
  only gives them a key, `proposed:<proposal_id>`, and never deletes or
  renumbers them.

A mention matches an item when its folded name was linked to the item by an
answer, or it shares an RxCUI with one of the item's ingredients, or the
item's name or one of its ingredients appears in it as whole words
("Examplestatin 20 mg tablet" matches the item "Examplestatin"). When several
items match, the one whose own name appears wins, then a single-ingredient
item, so a combination product doesn't take a plain drug's mentions. Mentions in
an allergy context are left out.

**Answers** are `reconciliation_answered` events from the Medications page
(owner actions, §4.5): `{key, action, item_id?, reason?}`, the action one of
`add` (a new log item made from the mention, its start marked
`source=reconciled`), `link` (the mention is that item: an alias),
`dismiss` (with a reason), or, for a `proposed` row only, `confirm` (the
owner saved the proposal, as proposed or edited, as log entries marked
`source=reconciled`; `item_id` the item they went on). The latest answer
for a key resolves its row: `status` resolved, `resolution` the action and
reason, `resolved_at` the event's time. The page also hides rows answered
since the last rebuild. An answer to a `dose_mismatch` or `date_conflict` also
carries the mention's `row_key` (rowkey.py): `rebuild` finds the mention by it
and reads the position in the answer's `key` only in events from before row
keys.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from diagnoser import events, regimen, rowkey
from diagnoser.errors import UserError
from diagnoser.rxnorm import fold

ANSWERED = "reconciliation_answered"
ACTIONS = ("add", "link", "dismiss", "confirm")
TAKEN = ("med_list", "started", "prescribed")
# "1/2 tablet", "1 1/2 tablets", "1-1/2 tablets", "1 and 1/2 tablets"
_FRACTION = re.compile(r"(?<![\d./])(?:(\d)(?:\s+(?:and\s+)?|[-–]))?([123])/([234])(?![\d./])", re.IGNORECASE)
_THOUSANDS = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?"
# An amount (".5" is a decimal unless a word runs into it, as in "Tab.20 mg"), its unit, and a dash or slash to the next amount.
_DOSE = re.compile(rf"({_THOUSANDS}|\d+(?:[.,]\d+)?|(?<![\w.])\.\d+)(?:(?:\s*|-)([A-Za-zµμ]+|%))?(\s*[/–-]\s*(?=\.?\d))?")
# A unit and its synonyms -> (base unit, factor), so "0.5 mg" equals "500 mcg"; other units compare as text.
_UNITS = {
    "mg": ("mg", 1.0), "milligram": ("mg", 1.0), "milligrams": ("mg", 1.0),
    "mcg": ("mg", 0.001), "µg": ("mg", 0.001), "μg": ("mg", 0.001), "ug": ("mg", 0.001), "microgram": ("mg", 0.001),
    "micrograms": ("mg", 0.001), "g": ("mg", 1000.0), "gram": ("mg", 1000.0), "grams": ("mg", 1000.0),
    "ml": ("ml", 1.0), "milliliter": ("ml", 1.0), "milliliters": ("ml", 1.0), "millilitre": ("ml", 1.0), "millilitres": ("ml", 1.0),
}


def _mention(key) -> tuple[str, str, int, str] | None:
    """(kind, doc_id, position, item_id) of a key that names a mention by its place, else None."""
    parts = key.split(":", 3) if isinstance(key, str) else []
    if len(parts) != 4 or parts[0] not in regimen.POSITIONAL_KEYS or not parts[2].isdecimal():
        return None
    return parts[0], parts[1], int(parts[2]), parts[3]


def _answers(conn: sqlite3.Connection) -> dict[tuple[int | None, str], dict]:
    """(profile_id, key) -> the latest answer in that profile's events (with its ts), from the cache. The key of an
    answer with a row key is the one its mention has now; an answer whose mention is gone is left out."""
    out: dict[tuple[int | None, str], dict] = {}
    mentions = rowkey.Resolver(conn, "med_mentions")
    for pid, ts, payload in conn.execute(
        "SELECT profile_id, ts, payload FROM events WHERE kind = ? ORDER BY ts, day, machine, seq, id", (ANSWERED,)
    ):
        ev = json.loads(payload)
        if isinstance(ev.get("key"), str) and ev.get("action") in ACTIONS:
            key = ev["key"]
            if "row_key" in ev:
                at = _mention(key)
                n = mentions.position({"doc_id": at[1], "row_key": ev["row_key"]}, pid) if at else None
                if n is None:
                    continue
                key = f"{at[0]}:{at[1]}:{n}:{at[3]}"
            out[pid, key] = ev | {"ts": ts}
    return out


def _words(text: str) -> str:
    return " " + re.sub(r"[^\w]+", " ", fold(text)).strip() + " "


def _doses(text: str | None) -> list[tuple[float, str | None]]:
    """The dose in printed text as (amount, unit), the unit in its base when known: "1,000 mg" is 1000 mg, "500 mcg" 0.5 mg.

    The first amount, and any later one that says the same dose another way: in another unit, as in "1 tablet (20 mg)",
    or joined by a dash or slash, as in "10-20 mg" and "20/12.5 mg", where both are mg. So the 20 in "40 mg #20" and in
    "10 mg (was 20 mg)" isn't the dose."""
    text = _FRACTION.sub(lambda m: str(int(m[1] or 0) + int(m[2]) / int(m[3])) if m[2] < m[3] else m[0], text or "")
    found = list(_DOSE.finditer(text))
    units: list[str | None] = []
    for m in reversed(found):  # "10-20 mg": a joined amount takes the unit after it, when that is a known one ("1-2 puffs" is 1)
        units.append(m[2] or (units[-1] if m[3] and units and (units[-1] or "").casefold() in _UNITS else None))
    out: list[tuple[float, str | None]] = []
    joined = True  # to an amount that counts
    for m, unit in zip(found, reversed(units)):
        dose = _base(float(m[1].replace(",", "") if re.fullmatch(_THOUSANDS, m[1]) else m[1].replace(",", ".")), unit)
        counts = joined or (dose[1] is not None and dose[1] not in [u for _, u in out])
        if counts:
            out.append(dose)
        joined = counts and bool(m[3])
    return out


def _base(amount: float, unit: str | None) -> tuple[float, str | None]:
    unit = (unit or "").casefold() or None
    if unit in _UNITS:
        base, factor = _UNITS[unit]
        return amount * factor, base
    return amount, unit


class _Profile:
    """One profile's log items and periods, for matching."""

    def __init__(self, conn: sqlite3.Connection, token: str, aliases: dict[str, str]):
        self.token = token
        self.aliases = aliases  # folded mention name -> item_id
        self.items: dict[str, dict] = {}
        for item_id, name, kind, raw in conn.execute(
            "SELECT i.item_id, i.name_entered, i.kind, i.rxcui_ingredients FROM regimen_items i JOIN profiles p USING (profile_id) "
            "WHERE p.token = ? ORDER BY i.item_id", (token,),
        ):
            ings = json.loads(raw)
            self.items[item_id] = {
                "kind": kind, "name": _words(name), "ingredients": len(ings),
                "terms": [_words(t) for t in {name, *(i["name"] for i in ings)} if _words(t).strip()],
                "rxcuis": {i["rxcui"] for i in ings if i.get("rxcui")},
                "periods": [],
            }
        for p in regimen._periods(conn, token):
            self.items[p["item_id"]]["periods"].append(p)

    def match(self, name: str, rxcui: str | None) -> str | None:
        """The item a mention names: a link first, then the item's own name, then a single-ingredient item, then any."""
        linked = self.aliases.get(fold(name))
        if linked in self.items:
            return linked
        words = _words(name)
        hits = [(item_id, it) for item_id, it in self.items.items()
                if (rxcui and rxcui in it["rxcuis"]) or any(t in words for t in it["terms"])]
        if not hits:
            return None
        hits.sort(key=lambda h: (h[1]["name"] not in words, h[1]["ingredients"] > 1, h[0]))
        return hits[0][0]


def _same(a: tuple[float, str | None], b: tuple[float, str | None]) -> bool:
    """Equal amounts, and the same unit when both give one."""
    return abs(a[0] - b[0]) < 1e-9 * max(1.0, abs(a[0])) and (not a[1] or not b[1] or a[1] == b[1])


def _conflicts(item: dict, m: dict) -> tuple[str, int | None] | None:
    """(kind, period_id) when the mention disagrees with the item's periods, else None."""
    day = m["doc_date"]
    if not day or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return None
    periods = item["periods"]
    may = [p for p in periods if regimen._may_overlap(p, day, day)]
    if m["context"] in TAKEN:
        if not may:
            return "date_conflict", (periods[-1]["period_id"] if periods else None)
        got = _doses(m["dose_raw"])
        dosed = [p for p in may if p["dose_amount"] is not None]
        # Any amount would match a log entry without a unit, so there only the first is compared.
        if got and dosed and not any(_same(g, _base(p["dose_amount"], p["dose_unit"])) for p in dosed for g in (got if p["dose_unit"] else got[:1])):
            return "dose_mismatch", dosed[0]["period_id"]
    elif m["context"] == "stopped":
        sure = [p for p in may if p["start_bounds"][1] < day and (p["stop_bounds"] is None or p["stop_bounds"][0] > day)]
        if sure:
            return "date_conflict", sure[0]["period_id"]
    return None


def apply(conn: sqlite3.Connection) -> dict[str, int]:
    """Compute the queue into reconciliation_items (after the log, the records and any proposals are loaded)."""
    answers = _answers(conn)
    profiles = dict(conn.execute("SELECT profile_id, token FROM profiles ORDER BY profile_id").fetchall())
    aliases: dict[str, dict[str, str]] = {}
    for (pid, key), a in answers.items():
        parts = key.split(":", 2)
        if (parts[0] == "unlogged_mention" and len(parts) == 3 and parts[1] == profiles.get(pid)
                and a["action"] in ("add", "link") and isinstance(a.get("item_id"), str)):
            aliases.setdefault(parts[1], {})[parts[2]] = a["item_id"]
    logs = {pid: _Profile(conn, token, aliases.get(token, {})) for pid, token in profiles.items()}

    rows: list[tuple] = []  # (kind, key, profile_id, mention_id, period_id)
    unlogged: dict[str, tuple] = {}
    named: set[str] = set()
    mentions = conn.execute(
        """SELECT m.id, m.doc_id, m.doc_date, m.name_raw, m.rxcui, m.dose_raw, m.context, d.profile_id,
                  ROW_NUMBER() OVER (PARTITION BY m.doc_id ORDER BY m.id) - 1
           FROM record_med_mentions m JOIN documents d USING (doc_id) ORDER BY m.doc_date, m.id"""
    ).fetchall()
    for mid, doc_id, doc_date, name, rxcui, dose_raw, context, pid, n in mentions:
        log = logs.get(pid)
        if log is None or context == "allergy":
            continue
        item_id = log.match(name, rxcui)
        if item_id is None:
            key = f"unlogged_mention:{log.token}:{fold(name)}"
            unlogged[key] = ("unlogged_mention", key, pid, mid, None)  # the latest mention wins (ordered by date)
            continue
        named.add(item_id)
        hit = _conflicts(log.items[item_id], {"doc_date": doc_date, "dose_raw": dose_raw, "context": context})
        if hit:
            kind, period_id = hit
            rows.append((kind, f"{kind}:{doc_id}:{n}:{item_id}", pid, mid, period_id))
    rows += unlogged.values()
    for pid, log in logs.items():
        for item_id, it in log.items.items():
            if it["kind"] == "rx" and item_id not in named:
                rows.append(("rx_without_record", f"rx_without_record:{item_id}", pid, None,
                             it["periods"][-1]["period_id"] if it["periods"] else None))
    order = {k: i for i, k in enumerate(regimen.RECONCILE_KINDS)}
    for kind, key, pid, mid, period_id in sorted(rows, key=lambda r: (order[r[0]], r[1])):
        conn.execute(
            "INSERT INTO reconciliation_items (profile_id, kind, mention_id, period_id, key, status) VALUES (?, ?, ?, ?, ?, 'open')",
            (pid, kind, mid, period_id, key),
        )
    conn.execute(
        "UPDATE reconciliation_items SET key = 'proposed:' || json_extract(proposal, '$.proposal_id') "
        "WHERE kind = 'proposed' AND key IS NULL AND json_valid(proposal) AND json_extract(proposal, '$.proposal_id') IS NOT NULL"
    )
    for rid, pid, key in conn.execute("SELECT id, profile_id, key FROM reconciliation_items WHERE key IS NOT NULL").fetchall():
        a = answers.get((pid, key))
        if a:
            note = a["action"] + (f": {a['reason']}" if isinstance(a.get("reason"), str) and a["reason"] else "")
            conn.execute("UPDATE reconciliation_items SET status = 'resolved', resolution = ?, resolved_at = ? WHERE id = ?",
                         (note, a["ts"], rid))
    n_open, n_done = conn.execute(
        "SELECT COALESCE(SUM(status = 'open'), 0), COALESCE(SUM(status = 'resolved'), 0) FROM reconciliation_items"
    ).fetchone()
    return {"reconcile_open": n_open, "reconcile_resolved": n_done}


# ---- the page ----------------------------------------------------------------------


_LABELS = {
    "unlogged_mention": "A record names a medication that isn't on the log",
    "rx_without_record": "A prescription on the log that no record names",
    "dose_mismatch": "The record's dose differs from the log's on that date",
    "date_conflict": "The record's date doesn't fit the log's periods",
    "proposed": "An agent proposed an entry",
}


def open_rows(cache_db: Path | None, root: Path, profile: str) -> list[dict]:
    """The profile's open rows as of the last rebuild, less any answered since (read from the event files)."""
    from diagnoser.trends import open_cache

    conn = open_cache(cache_db) if cache_db else None
    if conn is None:
        return []
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(reconciliation_items)")}
        if "key" not in cols:
            return []  # a cache from before the queue: the next rebuild makes it
        rows = conn.execute(
            """SELECT r.kind, r.key, r.proposal, m.name_raw, m.dose_raw, m.doc_date, m.context, m.doc_id, i.name_entered, i.item_id
               FROM reconciliation_items r JOIN profiles p USING (profile_id)
               LEFT JOIN record_med_mentions m ON m.id = r.mention_id
               LEFT JOIN regimen_periods per ON per.period_id = r.period_id
               LEFT JOIN regimen_items i ON i.item_id = COALESCE(per.item_id, substr(r.key, length(r.kind) + 2))
               WHERE p.token = ? AND r.status = 'open' AND r.key IS NOT NULL ORDER BY r.id""",
            (profile,),
        ).fetchall()
        keys = rowkey.by_position(conn, "med_mentions")
    finally:
        conn.close()

    def names(key, row_key) -> tuple:
        """What an answer is about: a mention by its row key, where there is one, else the key as it stands."""
        at = _mention(key) if row_key else None
        return (at[0], at[1], row_key, at[3]) if at else (key,)

    answered = {names(ev.get("key"), ev.get("row_key")) for _, ev in events.read(root, (ANSWERED,), profile)}
    out = []
    for r in rows:
        row = dict(r)
        at = _mention(row["key"])
        row["row_key"] = keys.get(at[1:3]) if at else None
        if (row["key"],) in answered or names(row["key"], row["row_key"]) in answered:
            continue
        if row["kind"] in ("dose_mismatch", "date_conflict") and not row["item_id"]:
            row["item_id"] = row["key"].rsplit(":", 1)[-1]
        if row["kind"] == "proposed":
            try:
                row["entry"] = json.loads(row["proposal"])["entry"]
            except (TypeError, ValueError, KeyError):
                continue  # rebuild writes only valid proposals; a row without one isn't offered
            if not isinstance(row["entry"], dict):
                continue
        row["label"] = _LABELS.get(row["kind"], row["kind"])
        out.append(row)
    return out


def match_item(items: dict[str, dict], entry: dict) -> str | None:
    """The log item a proposal names, by whole words, or None. An item of exactly the same name matches, unless that
    name is just one of several ingredients the proposal lists and the item lists others or fewer. Otherwise:

    - a proposal that lists several ingredients matches an item that holds the same ones: each of the item's is in
      the proposal's words, and each of the proposal's names one of the item's. So a combination and a plain drug
      it holds don't match, either way round, nor do a brand and its "Plus". An item added with no ingredients of
      its own is read by its name: the proposal's brand (its "Plus" can't be told apart then), or the listed ingredients joined;
    - a proposal that lists one ingredient, or none, matches an item whose name, or whose every ingredient, is in its words.

    The same name comes first. Then, for a proposal with several ingredients, the item's own name before its
    ingredients; for any other, the item that accounts for the most of its words."""
    own = _words(entry.get("name") or "")
    parts = [w for w in map(_words, entry.get("ingredients") or []) if w.strip()]
    words = own + "".join(parts)
    several = len(parts) > 1
    hits = []
    for item_id, it in items.items():
        name = _words(it["name_entered"])
        if not name.strip():
            continue
        held = [w for w in (_words(i["name"]) for i in it["rxcui_ingredients"]) if w.strip()] or [name]
        same_parts = all(h in words for h in held)
        by_name = name in words
        if several:
            same_parts = same_parts and all(any(h in p for h in held) for p in parts)
            one_part = any(name in p for p in parts)
            by_name = not one_part and (name == own or held == [name] and (name in own or all(p in name for p in parts) and set(name.split()) <= {"and", *"".join(parts).split()}))
        if by_name or same_parts:
            count = max(len(held) if same_parts else 0, 1)
            hits.append((name != own, *((not by_name, -count) if several else (-count, not by_name)), item_id))
    return min(hits)[-1] if hits else None


def answer(root: Path, profile: str, machine: str, key: str, action: str, item_id: str | None = None,
           reason: str | None = None, ts: str | None = None, row_key: str | None = None) -> dict:
    if _mention(key) and row_key is None:
        raise UserError(rowkey.STALE)  # the cache is from before row keys
    ev = events.new(ANSWERED, ts, key=key, action=action, item_id=item_id, reason=reason, row_key=row_key)
    events.append(root, profile, machine, ev)
    return ev
