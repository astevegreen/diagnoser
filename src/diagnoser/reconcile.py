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
  A dose said two ways ("1 tablet (20 mg)", "10-20 mg") may match by either,
  and one that can be read two ways ("2 tablets (20 mg)") is listed
  (dosetext.py). The same amount taken more or less often is listed too, when
  the record and the log both say how often. So is a dose for an item being
  taken whose log entry holds none, once per item, for its latest mention:
  the log can't agree with a dose it doesn't have. Units and IU are different units, except for an item whose
  every ingredient the owner has named as having them the same (below);
- **`date_conflict`** (same shape): a record lists the medication as taken
  (`med_list`, `started`, `prescribed`) on a date when no period of the item
  may have been active, or as stopped when one may have been (a start of
  unknown date, or known only to the month or year, included);
- **`proposed`** rows come from `regimen propose` (another module). This one
  only gives them a key, `proposed:<proposal_id>`, and never deletes or
  renumbers them.

A strength typed into an item's name is set aside for matching ("Examplestatin
20 mg", "examplestatin 10"), so a record's other dose of it is a question about
that item, never a second one to add. Of several items that match a mention
equally well, its dose tells which is meant; when it can't, the row holds each
of them (`picks`) and the person says which. A name an item had before it was
corrected counts only when no item matches by what it is called now.

**All of a record's lines on one medicine are weighed together** (`_weigh`), so
a record asks one question a medicine at most: a dose stopped beside another
dose listed is a change, and an old strength stopped beside the one on the log
is no question. When its lines don't fit together, or a dose is one the log had
before under an ended item, the row is `unclear` and the page offers no Yes.
Only the newest record that speaks about a thing is asked about; an older one
is history (a start before the log's is asked about whatever its date).
`detail` holds what the row's question is made of.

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
"Examplezole". Mentions in an allergy context are left out.

Changing which item a mention matches changes its row keys: an answer on a row
the old matching made stays in the events but resolves no row.

**Answers** are `reconciliation_answered` events from the Medications page
(owner actions, §4.5): `{key, action, item_id?, reason?}`, the action one of
`add` (a new log item made from the mention, its start marked
`source=reconciled`), `link` (the mention is that item: an alias),
`dismiss` (the log stays as it is; a reason is optional), `update` (the person
took the record's word for it: the change is on the log, on `item_id`), or, for
a `proposed` row only, `confirm` (the
owner saved the proposal, as proposed or edited, as log entries marked
`source=reconciled`; `item_id` the item they went on). The latest answer
for a key resolves its row: `status` resolved, `resolution` the action and
reason, `resolved_at` the event's time. The page also hides rows answered
since the last rebuild. An answer to a `dose_mismatch` or `date_conflict` also
carries the mention's `row_key` (rowkey.py): `rebuild` finds the mention by it
and reads the position in the answer's `key` only in events from before row
keys. It also carries `settles` (every line of the record it was given to, so
none of them asks anything more), and `claim`, `about` and `doc_date`: after a
`dismiss`, the same claim is asked about again only from a newer record. An
answer from before these fields resolves its own key, as it did then. An answer
taken back (`events.UNDONE`) is left out before this module sees it.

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

import hashlib
import json
import re
import sqlite3
from pathlib import Path

from diagnoser import dosetext, events, regimen, rowkey
from diagnoser.errors import UserError
from diagnoser.rxnorm import fold

ANSWERED = "reconciliation_answered"
UNITS_IU = "reconciliation_units_iu"
ACTIONS = ("add", "link", "dismiss", "confirm", "update")
TAKEN = ("med_list", "started", "prescribed")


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


def plain_name(name: str) -> str:
    """A medicine's name without a strength typed into it."""
    return dosetext.split_name(name)[0]


def dose_said(name: str, dose_raw: str | None, sig_raw: str | None = None) -> str | None:
    """A mention's dose: as its dose column gives it, else a strength in its name ("Examplestatin 20 mg") that its
    directions don't make another amount."""
    if dose_raw:
        return dose_raw
    _, amount, unit = dosetext.split_name(name)
    said = f"{amount} {unit}"
    return said if amount and unit and dosetext.stated(said, sig_raw)[0] else None


def _names_given(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """item_id -> every name it was given, when it was added and as it was corrected since."""
    out: dict[str, list[str]] = {}
    for (payload,) in conn.execute("SELECT payload FROM events WHERE kind IN (?, ?) ORDER BY ts, day, machine, seq, id", (regimen.ADDED, regimen.RENAMED)):
        ev = json.loads(payload)
        if isinstance(ev.get("name"), str):
            out.setdefault(str(ev.get("item_id")), []).append(ev["name"])
    return out


def _core(text: str) -> str:
    """An ingredient's words without its strength, salt or form words (all of them, when that would leave none)."""
    words = _words(plain_name(text)).split()
    core = [w for w in words if w not in SALT_FORM_WORDS] or words
    return " " + " ".join(core) + " "


class _Profile:
    """One profile's log items and periods, for matching."""

    def __init__(self, conn: sqlite3.Connection, token: str, aliases: dict[str, str], units_iu: dict[str, str] | None = None):
        self.token = token
        self.aliases = aliases  # folded mention name -> item_id
        # the same name with another strength is the same medicine: an answer about "Brandex 40 mg" is one about Brandex
        self.plain_aliases: dict[str, set[str]] = {}
        for name, item_id in aliases.items():
            self.plain_aliases.setdefault(fold(plain_name(name)), set()).add(item_id)
        self.items: dict[str, dict] = {}
        earlier = _names_given(conn)
        for item_id, name, kind, raw in conn.execute(
            "SELECT i.item_id, i.name_entered, i.kind, i.rxcui_ingredients FROM regimen_items i JOIN profiles p USING (profile_id) "
            "WHERE p.token = ? ORDER BY i.item_id", (token,),
        ):
            ings = json.loads(raw)
            held = [(_core(i["name"]), i.get("rxcui")) for i in ings if isinstance(i.get("name"), str) and _words(i["name"]).strip()]
            names, former = ([w for n in given if (w := _words(plain_name(n))).strip()] for given in ((name,), earlier.get(item_id, ())))
            _, amount, unit = dosetext.split_name(name)
            self.items[item_id] = {
                "id": item_id, "kind": kind, "name": name, "names": names, "former": [w for w in former if w not in names],
                "name_dose": f"{amount} {unit}" if amount and unit else None, "held": held or [(_core(name), None)],
                "periods": [], "iu_same": _iu_same(_iu_names(name, ings), units_iu or {}),
            }
        for p in regimen._periods(conn, token):
            self.items[p["item_id"]]["periods"].append(p)

    def matches(self, name: str, rxcui: str | None) -> list[str]:
        """The items a mention may name, several when its name doesn't tell them apart (one medicine in two strengths): a
        link first, then the items that account for the most of the mention's terms (own name and ingredients). An item matches by its own name, or when each of its ingredients is in the
        mention (by whole words or a shared RxCUI). A name it had before it was corrected counts only when no item
        matches by what it is called now: that name may be another item's by now."""
        linked = self.aliases.get(fold(name))
        if linked in self.items:
            return [linked]
        words = _words(name)
        for called in ("names", "former"):
            hits = []
            for item_id, it in self.items.items():
                name_hit = next((n for n in it[called] if n in words), None)
                found = [w for w, cui in it["held"] if w in words or (rxcui and cui == rxcui)]
                if name_hit or len(found) == len(it["held"]):
                    count = len({*found, *([name_hit] if name_hit else [])})
                    hits.append((-count, item_id))
            if hits:
                return sorted(item_id for rank, item_id in hits if rank == min(hits)[0])
        return sorted(self.plain_aliases.get(fold(plain_name(name)), set()) & set(self.items))


def _often(p: dict) -> dict | None:
    """How often a period says it is taken, without its typed note."""
    freq = json.loads(p["frequency"]) if p.get("frequency") else {}
    return {k: v for k, v in freq.items() if k != "text"} or None


def undosed(item: dict) -> bool:
    """Whether the item is being taken with no dose on the log."""
    return bool(item["periods"]) and item["periods"][-1]["stop_precision"] is None and item["periods"][-1]["dose_amount"] is None


def _conflicts(item: dict, m: dict) -> tuple[str, int | None] | None:
    """(kind, period_id) when the mention disagrees with the item's periods, else None. Units and IU count as one unit
    when the item's `iu_same` is true."""
    # `undosed` (module docstring): `apply` keeps it for an item's latest mention only
    day = m["doc_date"]
    if not day or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return None
    periods = item["periods"]
    may = [p for p in periods if regimen._may_overlap(p, day, day)]
    if m["context"] in TAKEN:
        # a paper of the very day a dose changed, or a medicine stopped, may still tell of the dose before
        until = [p for p in periods if p["stop_bounds"] and p["stop_bounds"][1] == day]
        if not may and not until:
            return "date_conflict", (periods[-1]["period_id"] if periods else None)
        got = dosetext.read(m["dose_raw"])
        dosed = [p for p in may if p["dose_amount"] is not None]
        same = item.get("iu_same", False)
        agree = [p for p in dosed if got is not None and dosetext.matches(got, p["dose_amount"], p["dose_unit"], same)]
        if got and not agree and _bears(until, got, same):
            return None
        if got is not None and dosed and not agree:
            return "dose_mismatch", dosed[0]["period_id"]
        often = dosetext.often(m["dose_raw"], m.get("sig_raw")) if agree else None
        if often and all(_often(p) not in (None, often) for p in agree):
            return "dose_mismatch", agree[0]["period_id"]
        if got and undosed(item) and periods[-1] in may:
            return "dose_mismatch", periods[-1]["period_id"]
    elif m["context"] == "stopped":
        # still open, it is asked about even when its start isn't known to the day; a course that has ended since only
        # when it surely ran on that day
        sure = [p for p in may if (p["start_bounds"][0] < day if p["stop_bounds"] is None else p["start_bounds"][1] < day < p["stop_bounds"][0])]
        if sure:
            return "date_conflict", sure[0]["period_id"]
    return None


def _bears(periods: list[dict], got: list, same: bool = False) -> bool:
    return any(p["dose_amount"] is not None and dosetext.matches(got, p["dose_amount"], p["dose_unit"], same) for p in periods)


def _has_dose(item: dict, line: dict, day: str | None = None) -> bool:
    """Whether an item has a line's dose on the log, on `day` or ever; one with no dose goes by the strength in its name."""
    if not line["got"]:
        return False
    periods = [p for p in item["periods"] if day is None or regimen._may_overlap(p, day, day)]
    if _bears(periods, line["got"], item["iu_same"]):
        return True
    named = dosetext.read(item["name_dose"]) if item["name_dose"] and not any(p["dose_amount"] is not None for p in periods) else None
    return bool(named) and _share(named, line["got"])


def _share(a: list, b: list) -> bool:
    return bool({(tuple(v), u) for v, u in a} & {(tuple(v), u) for v, u in b})


def _told_apart(a: dict, b: dict) -> bool:
    """Whether two lines give the dose, or how often, differently."""
    if a["got"] and b["got"]:
        if not _share(a["got"], b["got"]):
            return True
    elif (a["got"] is None) != (b["got"] is None) or fold(a["dose_raw"] or "") != fold(b["dose_raw"] or ""):
        return True
    return None not in (a["often"], b["often"]) and a["often"] != b["often"]


def _claim_id(kind: str, lead: dict) -> str:
    """What a line says, as an answer keeps it: a digest, so that no text of a paper goes into an event."""
    said = [kind]
    if kind == "dose":
        dose = sorted(repr((tuple(v), u)) for v, u in lead["got"]) if lead["got"] else fold(lead["dose_raw"] or "")
        said += [str(dose), str(lead["often"])]
    return f"{kind}:{hashlib.sha256(chr(0).join(said).encode()).hexdigest()[:16]}"


def _paper(lines: list[dict]) -> tuple[list[dict], list[dict], list[dict], bool]:
    """(the lines that have the medicine as taken, those that have it as stopped, the stops of an old dose beside a new one,
    whether the paper says both of the same thing in a way that can't be settled), from all a paper says about one medicine."""
    stops = [x for x in lines if x["context"] == "stopped"]
    # a list that still names what the same paper says was stopped is the list as it was
    taken = [x for x in lines if x["context"] in TAKEN and not (
        x["context"] == "med_list" and any(s["got"] and x["got"] and _share(s["got"], x["got"]) for s in stops))]
    doses = [x for x in taken if x["got"]]
    old = [s for s in stops if s["got"] and doses and not any(_share(s["got"], x["got"]) for x in doses)]
    live = [s for s in stops if s not in old]
    if taken and live:
        if all(x["context"] == "med_list" for x in taken):
            return [], live, old, False
        return taken, live, old, True
    return taken, live, old, False


def _lead_taken(taken: list[dict]) -> list[dict]:
    """The lines that say what is taken from now on: a prescription or a start with its dose before a list, else those with a dose."""
    dosed = [x for x in taken if x["got"]]
    return [x for x in dosed if x["context"] != "med_list"] or dosed or taken


def _weigh(items: dict[str, dict], lines: list[dict]) -> tuple[list[dict], set[tuple[str, str]]]:
    """(the questions, what it speaks to) of all that one paper says about one medicine on the list, weighed together, so
    that it asks one thing and its answer never makes it ask the opposite.

    A question has a `lead` line, a `kind` with its `period`, and the entry it is about: `item` when the paper points to
    exactly one, else `picks`, the entries the person picks from. `unclear` means that what the paper says isn't one
    change, so there is no yes to give. What the paper speaks to is (item, "dose" or "taken"): an older paper isn't asked about it."""
    day = lines[0]["doc_date"]
    if not day or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return [], set()
    everything = sorted({i for x in lines for i in x["items"]})
    taken, stops, old, both = _paper(lines)
    speaks: set[tuple[str, str]] = set()

    def ask(lead: dict, kind: str, period, item: str | None, picks=(), unclear=False, settles=None) -> dict:
        at = [item] if item else list(picks)
        began = min((p["start_bounds"][0] for p in items[at[0]]["periods"]), default=None)
        what = "stopped" if lead["context"] == "stopped" else "dose" if kind == "dose_mismatch" else "earlier" if began and day < began else "taken"
        return {"lead": lead, "kind": kind, "period": period, "item": at[0], "picks": [] if item else list(picks), "unclear": unclear,
                "about": at, "what": what, "settles": settles or lines, "lines": lines}

    if both:
        speaks |= {(i, topic) for i in everything for topic in ("dose", "taken")}
        for x in (*_lead_taken(taken), *stops):
            hit = {i: c for i in x["items"] if (c := _conflicts(items[i], x))}
            if len(hit) == len(x["items"]) or (x["context"] == "stopped" and hit):
                first = min(hit)
                return [ask(x, *hit[first], first, unclear=True)], speaks
        return [], speaks

    if taken:
        leads = _lead_taken(taken)
        off = []
        for x in leads:
            hits = {i: _conflicts(items[i], x) for i in x["items"]}
            fine = [i for i, c in hits.items() if c is None]
            speaks |= {(i, topic) for i in fine or x["items"] for topic in (("dose", "taken") if x["got"] else ("taken",))}
            if not fine:
                off.append((x, hits))
        if off:
            x, hits = off[0]
            on = [i for i in x["items"] if any(regimen._may_overlap(p, day, day) for p in items[i]["periods"])]
            if any(_told_apart(x, y) for y in leads if y is not x):
                at = (on or x["items"])[0]
                return [ask(x, *hits[at], at, unclear=True)], speaks
            if on and any(_has_dose(items[i], x) for i in x["items"] if i not in on):
                return [ask(x, *hits[on[0]], on[0], unclear=True)], speaks  # an entry that ended had this dose: again, or a change?
            among = on or x["items"]
            has = [i for i in among if _has_dose(items[i], x, day if on else None)]
            one = among[0] if len(among) == 1 else has[0] if len(has) == 1 else None
            return [ask(x, *hits[one or among[0]], one, among)], speaks
        stops = [s for s in old if sum(_has_dose(items[i], s, day) for i in s["items"]) == 1]  # beside the dose that agrees, another entry's own

    out: list[dict] = []
    for s in stops:
        speaks |= {(i, topic) for i in s["items"] for topic in ("dose", "taken")} if not taken else set()
        hits = {i: c for i in s["items"] if (c := _conflicts(items[i], s))}
        if taken:
            hits = {i: c for i, c in hits.items() if _has_dose(items[i], s, day)}
        if not hits:
            continue
        has = [i for i in hits if _has_dose(items[i], s, day)]
        if s["got"] and not has:
            if any(_has_dose(items[i], s) for i in s["items"]):
                continue  # a dose the list has as past: the two agree
            alone = [i for i in hits if len(hits) == 1 and undosed(items[i]) and not items[i]["name_dose"]]
            one, among = (alone[0] if alone else None), sorted(hits)
        else:
            among = has or sorted(hits)
            one = among[0] if len(among) == 1 else None
        if any(set(q["about"]) & set(among) for q in out):
            continue  # one question about an entry at a time
        # another strength's stop is a question of its own; the same one said twice isn't
        mine = [x for x in lines if x is s or x["context"] != "stopped" or not (x["got"] and s["got"]) or _share(x["got"], s["got"])]
        out.append(ask(s, *hits[one or among[0]], one, among, settles=mine))
    return out, speaks


def _by_medicine(lines: list[dict]) -> list[list[dict]]:
    """One paper's lines, those about one medicine together: they may name one item, or have one name that the list lacks."""
    groups: list[tuple[set, list[dict]]] = []
    for x in lines:
        about = set(x["items"]) or {("name", x["plain"])}
        mine = [g for g in groups if g[0] & about]
        for g in mine:
            groups.remove(g)
            about |= g[0]
        groups.append((about, sorted([y for g in mine for y in g[1]] + [x], key=lambda y: y["n"])))
    return [g[1] for g in groups]


def _given(evs: list[dict]) -> tuple[set[tuple[str, str]], list[dict]]:
    """((doc_id, row_key) of each line an answer settled, the "keep my list" answers that say what was kept), from answers in
    time order. A link settles no line: it says what a name means, and the paper may still give another dose."""
    settled, kept = set(), []
    for ev in evs:
        if ev.get("action") not in ACTIONS:
            continue
        if ev["action"] != "link":
            settled |= {(at[0], at[1]) for at in ev.get("settles") or [] if isinstance(at, list) and len(at) == 2 and all(isinstance(v, str) for v in at)}
        if ev["action"] == "dismiss" and isinstance(ev.get("claim"), str) and isinstance(ev.get("doc_date"), str):
            kept.append(ev)
    return settled, kept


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
    said: dict[int | None, list[dict]] = {}
    for pid, payload in conn.execute("SELECT profile_id, payload FROM events WHERE kind = ? ORDER BY ts, day, machine, seq, id", (ANSWERED,)):
        said.setdefault(pid, []).append(json.loads(payload))
    units: dict[int | None, list[dict]] = {}
    for pid, payload in conn.execute("SELECT profile_id, payload FROM events WHERE kind = ? ORDER BY ts, day, machine, seq, id", (UNITS_IU,)):
        units.setdefault(pid, []).append(json.loads(payload))
    logs = {pid: _Profile(conn, token, aliases.get(token, {}), units_iu_named(units.get(pid, []))) for pid, token in profiles.items()}

    rows: list[tuple] = []  # (kind, key, profile_id, mention_id, period_id, detail)
    named: set[str] = set()
    row_keys = rowkey.by_position(conn, "med_mentions")
    papers: dict[tuple, list[dict]] = {}
    for mid, doc_id, doc_date, name, rxcui, dose_raw, sig_raw, context, pid, n in conn.execute(
        """SELECT m.id, m.doc_id, m.doc_date, m.name_raw, m.rxcui, m.dose_raw, m.sig_raw, m.context, d.profile_id,
                  ROW_NUMBER() OVER (PARTITION BY m.doc_id ORDER BY m.id) - 1
           FROM record_med_mentions m JOIN documents d USING (doc_id) ORDER BY m.doc_date, m.id"""
    ).fetchall():
        log = logs.get(pid)
        if log is None or context == "allergy":
            continue
        dose = dose_said(name, dose_raw, sig_raw)
        found = log.matches(name, rxcui)
        named.update(found)
        papers.setdefault((pid, doc_id), []).append({
            "mid": mid, "doc_id": doc_id, "n": n, "doc_date": doc_date, "name": name, "plain": fold(plain_name(name)), "dose_raw": dose, "sig_raw": sig_raw,
            "context": context, "items": found, "got": dosetext.read(dose), "often": dosetext.often(dose_raw, sig_raw), "row_key": row_keys.get((doc_id, n))})

    asked: list[tuple[int, str, dict]] = []  # (profile_id, the paper's date, a question)
    unlogged: dict[tuple, tuple] = {}  # (profile_id, a name that isn't on the list) -> the question its latest paper makes
    latest: dict[tuple, str] = {}  # (item, "dose" or "taken") -> the date of the latest paper that speaks to it
    for (pid, _doc), lines in papers.items():
        for group in _by_medicine(lines):
            if group[0]["items"]:
                questions, speaks = _weigh(logs[pid].items, group)
                asked += [(pid, group[0]["doc_date"], q) for q in questions]
                for at in speaks:
                    latest[at] = max(latest.get(at, ""), group[0]["doc_date"])
                continue
            taken, stops, _old, both = _paper(group)
            leads = _lead_taken(taken) or stops or group
            unlogged[pid, group[0]["plain"]] = (leads[0], group, both or any(_told_apart(leads[0], x) for x in leads))
    given = {pid: _given(evs) for pid, evs in said.items()}

    def detail(lines: list[dict], settles: list[dict], claim: str, about: list[str], **more) -> str:
        return json.dumps({"lines": [x["mid"] for x in lines], "settles": [x["mid"] for x in settles], "claim": claim, "about": about,
                           **{k: v for k, v in more.items() if v}}, sort_keys=True)

    for pid, day, q in asked:
        lead, kind = q["lead"], q["kind"]
        key = f"{kind}:{lead['doc_id']}:{lead['n']}:{q['item']}"
        claim = _claim_id(q["what"], lead)
        settled, kept = given.get(pid, (set(), []))
        newer = False
        if (pid, key) not in answers:
            if (lead["doc_id"], lead["row_key"]) in settled:
                continue
            topic = "dose" if q["what"] == "dose" else "taken"
            if q["what"] != "earlier" and all(latest.get((i, topic), "") > day for i in q["about"]):
                continue  # a newer paper speaks to it: what this one says is about a time before that
            same = [ev["doc_date"] for ev in kept if ev["claim"] == claim and set(ev.get("about") or ()) & set(q["about"])]
            if same and day <= max(same):
                continue
            newer = bool(same)
        rows.append((kind, key, pid, lead["mid"], q["period"],
                     detail(q["lines"], q["settles"], claim, q["about"], picks=q["picks"], unclear=q["unclear"], newer=newer)))
    for (pid, plain), (lead, group, unclear) in unlogged.items():
        token = logs[pid].token
        key = f"unlogged_mention:{token}:{fold(lead['name'])}"
        claim = "unlogged"
        _settled, kept = given.get(pid, (set(), []))
        same = [ev for ev in kept if ev["claim"] == claim and _unlogged_name(ev.get("key"), token) == plain]
        newer = bool(same) and (lead["doc_date"] or "") > max(ev["doc_date"] for ev in same)
        if same and not newer and (pid, key) not in answers:
            answers[pid, key] = same[-1]
        past = answers.get((pid, key))
        seen = []
        if newer and past and past["action"] == "dismiss" and isinstance(past.get("doc_date"), str):
            del answers[pid, key]  # it kept the list as an older paper had it
            seen = [ev["id"] for ev in same]
        rows.append(("unlogged_mention", key, pid, lead["mid"], None, detail(group, group, claim, [], unclear=unclear, newer=newer, seen=seen)))
    for pid, log in logs.items():
        for item_id, it in log.items.items():
            if it["kind"] == "rx" and item_id not in named:
                rows.append(("rx_without_record", f"rx_without_record:{item_id}", pid, None,
                             it["periods"][-1]["period_id"] if it["periods"] else None, None))
    order = {k: i for i, k in enumerate(regimen.RECONCILE_KINDS)}
    for kind, key, pid, mid, period_id, more in sorted(rows, key=lambda r: (order[r[0]], r[1])):
        conn.execute(
            "INSERT INTO reconciliation_items (profile_id, kind, mention_id, period_id, key, status, detail) VALUES (?, ?, ?, ?, ?, 'open', ?)",
            (pid, kind, mid, period_id, key, more),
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


def _unlogged_name(key, token: str) -> str | None:
    parts = key.split(":", 2) if isinstance(key, str) else []
    return fold(plain_name(parts[2])) if len(parts) == 3 and parts[:2] == ["unlogged_mention", token] else None


# ---- the page ----------------------------------------------------------------------


_LABELS = {
    "unlogged_mention": "Not on your list",
    "rx_without_record": "Not in your papers",
    "dose_mismatch": "A different dose",
    "date_conflict": "Taken or stopped",
    "proposed": "Suggested by an AI tool",
}


def _detail(raw: str | None) -> dict:
    """What `apply` kept of a row for its question: the paper's lines, the entries to pick from, and what an answer settles."""
    got = json.loads(raw) if raw else {}
    return {"lines": [], "settles": [], "picks": [], "about": [], "seen": [], "claim": None, "unclear": False, "newer": False} | got


def open_rows_conn(conn: sqlite3.Connection, root: Path, profile: str) -> list[dict]:
    """The profile's open rows on an open cache connection, less any answered since (read from the event files).

    A `dose_mismatch` row that differs by units against IU alone carries `units_iu`, the item's ingredients not yet
    named as having them the same; once each is named (in the event files), the row is left out until the next
    rebuild drops it."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(reconciliation_items)")}
    if "key" not in cols:
        return []  # a cache from before the queue: the next rebuild makes it
    more = "r.detail" if "detail" in cols else "NULL AS detail"  # a cache from before papers were weighed whole
    before = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"""SELECT r.kind, r.key, r.proposal, {more}, m.name_raw, m.dose_raw, m.sig_raw, m.doc_date, m.context, m.doc_id, i.name_entered, i.item_id,
                      i.rxcui_ingredients
               FROM reconciliation_items r JOIN profiles p USING (profile_id)
               LEFT JOIN record_med_mentions m ON m.id = r.mention_id
               LEFT JOIN regimen_periods per ON per.period_id = r.period_id
               LEFT JOIN regimen_items i ON i.item_id = COALESCE(per.item_id, substr(r.key, length(r.kind) + 2))
               WHERE p.token = ? AND r.status = 'open' AND r.key IS NOT NULL ORDER BY r.id""",
            (profile,),
        ).fetchall()
        keys = rowkey.by_position(conn, "med_mentions")
        wanted = {r["key"]: _detail(r["detail"]) for r in rows}
        ids = sorted({m for d in wanted.values() for m in (*d["lines"], *d["settles"])})
        lines = {r["id"]: dict(r) for r in conn.execute(
            f"""SELECT * FROM (SELECT id, doc_id, name_raw, dose_raw, sig_raw, context,
                                      ROW_NUMBER() OVER (PARTITION BY doc_id ORDER BY id) - 1 AS n FROM record_med_mentions)
                WHERE id IN ({", ".join("?" * len(ids))})""", ids)} if ids else {}
    finally:
        conn.row_factory = before

    def names(key, row_key) -> tuple:
        """What an answer is about: a mention by its row key, where there is one, else the key as it stands."""
        at = _mention(key) if row_key else None
        return (at[0], at[1], row_key, at[3]) if at else (key,)

    said = [ev for _, ev in events.read(root, (ANSWERED,), profile)]
    settled = _given(said)[0]
    named = units_iu_now(root, profile)
    periods: dict[str, list[dict]] | None = None
    out = []
    for r in rows:
        row = dict(r)
        at = _mention(row["key"])
        row["row_key"] = keys.get(at[1:3]) if at else None
        about = wanted[row["key"]]
        row |= {k: about[k] for k in ("picks", "unclear", "newer", "claim", "about")}
        row["lines"] = [lines[m] for m in about["lines"] if m in lines]
        row["settles"] = [[x["doc_id"], k] for m in about["settles"] if (x := lines.get(m)) and (k := keys.get((x["doc_id"], x["n"])))]
        answered = {names(ev.get("key"), ev.get("row_key")) for ev in said if ev.get("id") not in about["seen"]}
        if (row["key"],) in answered or names(row["key"], row["row_key"]) in answered or (at and (row["doc_id"], row["row_key"]) in settled):
            continue
        if row["kind"] in ("dose_mismatch", "date_conflict") and not row["item_id"]:
            row["item_id"] = row["key"].rsplit(":", 1)[-1]
        if row["kind"] == "dose_mismatch" and row["name_entered"]:
            if periods is None:
                periods = {}
                for p in regimen._periods(conn, profile):
                    periods.setdefault(p["item_id"], []).append(p)
            item = {"periods": periods.get(row["item_id"], []), "iu_same": True}
            mention = {k: row[k] for k in ("doc_date", "sig_raw", "context")} | {"dose_raw": dose_said(row["name_raw"] or "", row["dose_raw"], row["sig_raw"])}
            if _conflicts(item, mention) is None:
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
    full = _words(entry.get("name") or "")
    own = _words(plain_name(entry.get("name") or ""))  # a strength in either name doesn't make it another medicine
    parts = [w for w in (_words(plain_name(i)) for i in entry.get("ingredients") or []) if w.strip()]
    words = own + "".join(parts)
    several = len(parts) > 1
    if any(it.get("former_names") for it in items.values()):  # an earlier name counts only when no item is called that now
        got = match_item({k: it | {"former_names": ()} for k, it in items.items()}, entry)
        if got is not None:
            return got
    hits = []
    for item_id, it in items.items():
        name = _words(plain_name(it["name_entered"]))
        if not name.strip():
            continue
        held = [w for w in (_words(plain_name(i["name"])) for i in it["rxcui_ingredients"]) if w.strip()] or [name]
        same_parts = all(h in words for h in held)
        by_name = any(w.strip() and w in words for w in (_words(plain_name(n)) for n in (it["name_entered"], *it.get("former_names", ()))))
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
            hits.append((name != own, *((not by_name, -count) if several else (-count, not by_name)), _words(it["name_entered"]) != full, item_id))
    return min(hits)[-1] if hits else None


def answer(root: Path, profile: str, machine: str, key: str, action: str, item_id: str | None = None,
           reason: str | None = None, ts: str | None = None, row_key: str | None = None, **said) -> dict:
    if _mention(key) and row_key is None:
        raise UserError(rowkey.STALE)  # the cache is from before row keys
    ev = events.new(ANSWERED, ts, key=key, action=action, item_id=item_id, reason=reason, row_key=row_key, **said)
    events.append(root, profile, machine, ev)
    return ev


def name_units_iu(root: Path, profile: str, machine: str, ingredient: str, same: bool, ts: str | None = None) -> dict:
    """Record that units and IU are the same for an ingredient (`same=False`: the undo)."""
    ev = events.new(UNITS_IU, ts, ingredient=ingredient, same=same)
    events.append(root, profile, machine, ev)
    return ev
