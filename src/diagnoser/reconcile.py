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
  without records. Asked only once one of the person's records names a
  medication at all (an allergy isn't one): before that nothing was compared,
  so nothing is missing;
- **`dose_mismatch`** (`dose_mismatch:<doc_id>:<n>:<item_id>`, n the
  mention's place in its document): a record gives a dose on a date when the
  log's periods that may have been active all hold another amount (or unit).
  A dose said two ways ("1 tablet (20 mg)", "10-20 mg") may match by either,
  and one that can be read two ways ("2 tablets (20 mg)") is listed
  (dosetext.py). Units and IU are different units, except for an item whose
  every ingredient the owner has named as having them the same (below);
- **`date_conflict`** (same shape): a record lists the medication as taken
  (`med_list`, `started`, `prescribed`) on a date when no period of the item
  may have been active, or as stopped on a date when one certainly was;
- **`proposed`** rows come from `regimen propose` (another module). This one
  only gives them a key, `proposed:<proposal_id>`, and never deletes or
  renumbers them.

A mention matches an item when its folded name was linked to the item by an
answer, or the item's own name appears in it as whole words ("Examplestatin
20 mg tablet" matches the item "Examplestatin"), or each of the item's
ingredients does (as whole words less any salt or form word typed with it, so
"Examplezole potassium" is in "Examplezole 10 mg", or by a shared RxCUI). So a combination
product matches a mention by its own name or by all of its ingredients
("Examplezole-Sampletide 10-12.5 mg"), never by one of them alone: a mention of
a plain ingredient that is logged only inside a combination is an
`unlogged_mention`. When several items match, the one that accounts for the most
of the mention's terms (its own name and its ingredients) wins, so the
combination takes "Examplezole-Sampletide" and plain Examplezole takes
"Examplezole"; then the one whose own name appears. Mentions in an allergy
context are left out.

Changing which item a mention matches changes its row keys: an answer on a row
the old matching made stays in the events but resolves no row.

The person sees the first and the two dose and date kinds on their paper's own
page, line by line (`paper_medicines.py`), not as questions of this queue. An
answer there answers the row here too, and a row whose line waits for no answer
is left out (`open_rows_conn`).

**Answers** are `reconciliation_answered` events from the Medications page and
a paper's medicine lines (owner actions, §4.5): `{key, action, item_id?, reason?}`,
the action one of `add` (a new log item made from the mention, its start marked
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

**Units against IU** (owner, 10 Dec 2026): the owner names, per profile, the
ingredients for which units and IU are the same, from a `dose_mismatch` row
that differs by them alone. Each is a `reconciliation_units_iu` event,
`{ingredient, same}`; `same: false` is the undo, and the latest event for an
ingredient (by its folded name) wins. An item compares the two as one unit
only when each of its ingredients is named (an item that lists none goes by
its own name), so a multi-ingredient item, whose one dose doesn't say which
ingredient the IU belong to, keeps its questions until every ingredient is
named. Naming changes no answer: at the next `rebuild` the doses simply
match, and after an undo they differ again. The page hides such a row as
soon as it is named, as it hides an answered one.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from diagnoser import dosetext, events, regimen, rowkey
from diagnoser.errors import UserError
from diagnoser.rxnorm import fold

ANSWERED = "reconciliation_answered"
UNITS_IU = "reconciliation_units_iu"
ACTIONS = ("add", "link", "dismiss", "confirm")
TAKEN = ("med_list", "started", "prescribed")
MENTION_KINDS = ("unlogged_mention", *regimen.POSITIONAL_KEYS)  # the kinds about one line of a paper


def units_iu_named(evs) -> dict[str, str]:
    """Folded ingredient name -> its name, for each ingredient named as having units and IU the same, from
    `reconciliation_units_iu` events in time order. A malformed event is left out."""
    out: dict[str, str] = {}
    for ev in evs:
        name, same = ev.get("ingredient"), ev.get("same")
        if ev.get("kind") != UNITS_IU or not isinstance(name, str) or not name.strip() or not isinstance(same, bool):
            continue
        if same:
            out[fold(name)] = " ".join(name.split())
        else:
            out.pop(fold(name), None)
    return out


def units_iu_undone(evs, ingredient: str) -> bool:
    """Whether `ingredient`'s latest well-formed naming is an undo, so the same Undo sent twice writes nothing."""
    state = None
    for ev in evs:
        name, same = ev.get("ingredient"), ev.get("same")
        if ev.get("kind") == UNITS_IU and isinstance(name, str) and isinstance(same, bool) and fold(name) == fold(ingredient):
            state = same
    return state is False


def units_iu_now(root: Path, profile: str) -> dict[str, str]:
    """`units_iu_named` for a profile, read from the event files, so a naming shows before the next rebuild."""
    return units_iu_named(ev for _, ev in events.read(root, (UNITS_IU,), profile))


def _iu_names(name: str, ingredients: list[dict]) -> list[str]:
    """The names an item's units are named by: its ingredients, or its own name when it lists none."""
    return [i["name"] for i in ingredients if isinstance(i.get("name"), str) and i["name"].strip()] or [name]


def _iu_same(names: list[str], named) -> bool:
    return all(fold(n) in named for n in names)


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


# Salt and release-form words an ingredient may be typed with ("Examplezole potassium") that a record's name leaves out.
SALT_FORM_WORDS = frozenset({"potassium", "sodium", "calcium", "magnesium", "hydrochloride", "hcl", "besylate", "maleate",
                             "succinate", "tartrate", "citrate", "sulfate", "er", "xr", "sr"})


def _core(text: str) -> str:
    """An ingredient's words without its salt or form words (all of them, when that would leave none)."""
    words = _words(text).split()
    core = [w for w in words if w not in SALT_FORM_WORDS] or words
    return " " + " ".join(core) + " "


class _Profile:
    """One profile's log items and periods, for matching."""

    def __init__(self, conn: sqlite3.Connection, token: str, aliases: dict[str, str], units_iu: dict[str, str] | None = None):
        self.token = token
        self.aliases = aliases  # folded mention name -> item_id
        self.items: dict[str, dict] = {}
        for item_id, name, kind, raw in conn.execute(
            "SELECT i.item_id, i.name_entered, i.kind, i.rxcui_ingredients FROM regimen_items i JOIN profiles p USING (profile_id) "
            "WHERE p.token = ? ORDER BY i.item_id", (token,),
        ):
            ings = json.loads(raw)
            held = [(_core(i["name"]), i.get("rxcui")) for i in ings if isinstance(i.get("name"), str) and _words(i["name"]).strip()]
            self.items[item_id] = {
                "kind": kind, "name": _words(name),
                "held": held or [(_words(name), None)],
                "periods": [], "iu_same": _iu_same(_iu_names(name, ings), units_iu or {}),
            }
        for p in regimen._periods(conn, token):
            self.items[p["item_id"]]["periods"].append(p)

    def match(self, name: str, rxcui: str | None) -> str | None:
        """The item a mention names: a link first, then the item that accounts for the most of the mention's terms
        (its own name and its ingredients), then the one whose own name appears. An item matches by its own name, or
        when each of its ingredients is in the mention (by whole words or a shared RxCUI)."""
        linked = self.aliases.get(fold(name))
        if linked in self.items:
            return linked
        words = _words(name)
        hits = []
        for item_id, it in self.items.items():
            name_hit = bool(it["name"].strip()) and it["name"] in words
            found = [w for w, cui in it["held"] if w in words or (rxcui and cui == rxcui)]
            if name_hit or len(found) == len(it["held"]):
                count = len({*found, *([it["name"]] if name_hit else [])})
                hits.append((-count, not name_hit, item_id))
        return min(hits)[-1] if hits else None


def _conflicts(item: dict, m: dict) -> tuple[str, int | None] | None:
    """(kind, period_id) when the mention disagrees with the item's periods, else None. Units and IU count as one unit
    when the item's `iu_same` is true."""
    day = m["doc_date"]
    if not day or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return None
    periods = item["periods"]
    may = [p for p in periods if regimen._may_overlap(p, day, day)]
    if m["context"] in TAKEN:
        if not may:
            return "date_conflict", (periods[-1]["period_id"] if periods else None)
        got = dosetext.read(m["dose_raw"])
        dosed = [p for p in may if p["dose_amount"] is not None]
        same = item.get("iu_same", False)
        if got is not None and dosed and not any(dosetext.matches(got, p["dose_amount"], p["dose_unit"], same) for p in dosed):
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
    named: dict[int | None, list[dict]] = {}
    for pid, payload in conn.execute("SELECT profile_id, payload FROM events WHERE kind = ? ORDER BY ts, day, machine, seq, id", (UNITS_IU,)):
        named.setdefault(pid, []).append(json.loads(payload))
    logs = {pid: _Profile(conn, token, aliases.get(token, {}), units_iu_named(named.get(pid, []))) for pid, token in profiles.items()}

    rows: list[tuple] = []  # (kind, key, profile_id, mention_id, period_id)
    unlogged: dict[str, tuple] = {}
    named: set[str] = set()
    compared: set[int] = set()  # the people with a record that names a medication
    mentions = conn.execute(
        """SELECT m.id, m.doc_id, m.doc_date, m.name_raw, m.rxcui, m.dose_raw, m.context, d.profile_id,
                  ROW_NUMBER() OVER (PARTITION BY m.doc_id ORDER BY m.id) - 1
           FROM record_med_mentions m JOIN documents d USING (doc_id) ORDER BY m.doc_date, m.id"""
    ).fetchall()
    for mid, doc_id, doc_date, name, rxcui, dose_raw, context, pid, n in mentions:
        log = logs.get(pid)
        if log is None or context == "allergy":
            continue
        compared.add(pid)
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
        if pid not in compared:
            continue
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


def open_rows_conn(conn: sqlite3.Connection, root: Path, profile: str) -> list[dict]:
    """`queue_rows`, less the rows about a paper's medicine line that waits for no answer (`paper_medicines.py`): one word for
    word the same as the list, or settled there."""
    from diagnoser import paper_medicines

    rows = queue_rows(conn, root, profile)
    if not any(r["kind"] in MENTION_KINDS for r in rows):
        return rows
    waiting = paper_medicines.waiting_mentions(conn, root, profile)
    return [r for r in rows if r["kind"] not in MENTION_KINDS or r["mention_id"] in waiting]


def open_count(conn: sqlite3.Connection, root: Path, profile: str) -> int:
    """How many differences Medications asks about: the medicine lines that its papers have waiting, and the questions about anything else.
    The naming of units against IU is one more way to settle a line that waits, so it isn't counted again."""
    from diagnoser import paper_medicines

    return paper_medicines.waiting_count(conn, root, profile) + sum(r["kind"] not in MENTION_KINDS for r in queue_rows(conn, root, profile))


def queue_rows(conn: sqlite3.Connection, root: Path, profile: str) -> list[dict]:
    """The profile's open rows on an open cache connection, less any answered since (read from the event files).

    A `dose_mismatch` row that differs by units against IU alone carries `units_iu`, the item's ingredients not yet
    named as having them the same; once each is named (in the event files), the row is left out until the next
    rebuild drops it."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(reconciliation_items)")}
    if "key" not in cols:
        return []  # a cache from before the queue: the next rebuild makes it
    before = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """SELECT r.kind, r.key, r.mention_id, r.proposal, m.name_raw, m.dose_raw, m.doc_date, m.context, m.doc_id, i.name_entered, i.item_id,
                      i.rxcui_ingredients
               FROM reconciliation_items r JOIN profiles p USING (profile_id)
               LEFT JOIN record_med_mentions m ON m.id = r.mention_id
               LEFT JOIN regimen_periods per ON per.period_id = r.period_id
               LEFT JOIN regimen_items i ON i.item_id = COALESCE(per.item_id, substr(r.key, length(r.kind) + 2))
               WHERE p.token = ? AND r.status = 'open' AND r.key IS NOT NULL ORDER BY r.id""",
            (profile,),
        ).fetchall()
        keys = rowkey.by_position(conn, "med_mentions")
    finally:
        conn.row_factory = before

    def names(key, row_key) -> tuple:
        """What an answer is about: a mention by its row key, where there is one, else the key as it stands."""
        at = _mention(key) if row_key else None
        return (at[0], at[1], row_key, at[3]) if at else (key,)

    answered = {names(ev.get("key"), ev.get("row_key")) for _, ev in events.read(root, (ANSWERED,), profile)}
    named = units_iu_now(root, profile)
    periods: dict[str, list[dict]] | None = None
    out = []
    for r in rows:
        row = dict(r)
        at = _mention(row["key"])
        row["row_key"] = keys.get(at[1:3]) if at else None
        if (row["key"],) in answered or names(row["key"], row["row_key"]) in answered:
            continue
        if row["kind"] in ("dose_mismatch", "date_conflict") and not row["item_id"]:
            row["item_id"] = row["key"].rsplit(":", 1)[-1]
        if row["kind"] == "dose_mismatch" and row["name_entered"]:
            if periods is None:
                periods = {}
                for p in regimen._periods(conn, profile):
                    periods.setdefault(p["item_id"], []).append(p)
            item = {"periods": periods.get(row["item_id"], []), "iu_same": True}
            if _conflicts(item, {"doc_date": row["doc_date"], "dose_raw": row["dose_raw"], "context": row["context"]}) is None:
                iu_names = _iu_names(row["name_entered"], json.loads(row["rxcui_ingredients"] or "[]"))
                row["units_iu"] = [n for n in iu_names if fold(n) not in named]
                row["units_iu_several"] = len(iu_names) > 1
                if not row["units_iu"]:
                    continue  # every ingredient named since the last rebuild: the doses match now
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


def open_rows(cache_db: Path | None, root: Path, profile: str) -> list[dict]:
    """The profile's open rows as of the last rebuild, less any answered since (read from the event files)."""
    from diagnoser.trends import open_cache

    conn = open_cache(cache_db) if cache_db else None
    if conn is None:
        return []
    try:
        return open_rows_conn(conn, root, profile)
    finally:
        conn.close()


def match_item(items: dict[str, dict], entry: dict) -> str | None:
    """The log item a proposal names, by whole words, or None. An item of exactly the same name matches, unless that
    name is just one of several ingredients the proposal lists and the item lists others or fewer. Otherwise:

    - a proposal that lists several ingredients matches an item that holds the same ones: each of the item's is in
      the proposal's words, and each of the proposal's names one of the item's. So a combination and a plain drug
      it holds don't match, either way round, nor do a brand and its "Plus". An item added with no ingredients of
      its own is read by its name: the proposal's brand (without matching a `"Plus"` proposal), or the listed ingredients joined;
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
            plus_mismatch = "plus" in own.split() and "plus" not in name.split()
            by_name = not one_part and (
                name == own
                or held == [name] and ((name in own and not plus_mismatch) or all(p in name for p in parts) and set(name.split()) <= {"and", *"".join(parts).split()})
            )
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


def name_units_iu(root: Path, profile: str, machine: str, ingredient: str, same: bool, ts: str | None = None) -> dict:
    """Record that units and IU are the same for an ingredient (`same=False`: the undo)."""
    ev = events.new(UNITS_IU, ts, ingredient=ingredient, same=same)
    events.append(root, profile, machine, ev)
    return ev
