"""The Phone queue page's logic (PLAN §6.1): phone entries import couldn't put on the log, and the saved aliases.

`import` queues a `phone_unmatched` event when a Form response names an item
that matches neither the profile's log nor its aliases, or ticks a "current
list" name that no longer matches, or sends a change or list the log can't take
as it stands (phone.py). The page lists, for one profile
at a time, each name those queued entries hold and how many hold it. No response
ID or responder is shown.

The owner answers each name (§4.5: owner-only, so there is no CLI path):

- **map** it to an item on that profile's log. The alias is saved under the
  profile in `mappings/aliases.json` (`phone.save_alias`), so the next import
  matches the name; when an item on the log has the name itself, the pick
  settles what is waiting and saves none, since that item's name wins
  (`phone._Items.resolve`). Each queued entry holding the name that now resolves is
  written as the event import would have written for it (same kind, fields,
  `via`, `response_id`, and time, or just after the item when that went on the
  log later) plus `resolves: <queued event id>`, so
  `rebuild` loads it as any other log event. The batch is checked against the
  log first (`regimen.replay`): if it would make the replay skip an entry,
  nothing is written and the page says why;
- **add** it as a new item, then map it as above. The item is added a second
  before the first entry waiting on the name, so each of them finds it on the
  log; they carry the start, dose or stop themselves. The alias is saved only
  when the item gets another name. A name
  already on the log is refused (map to that item instead), and so is a name
  that is an alias of another item. A retry after a write that failed part-way
  finds the item it added (`phone_name`) and writes only the rest;
- **dismiss** it: one `phone_dismissed` event (`entries`: the queued event
  ids, and an optional `reason` the scrubber has checked; never the typed
  name) sets those entries aside. Aliases are left
  alone, so the same name sent again later is queued again. A confirm-list
  entry is one answer, so dismissing any of its names sets the whole entry
  aside.

The page also lists the profile's saved aliases, each to be pointed at another
item or removed (`phone_alias_changed`: the alias, the item it named, and the
new one if any; written before the file, so a retry after a failed write
records the change twice). Either changes what a name means from then on; entries already
on the log stay as they are. The page says which aliases aren't used, because an
item has the name itself.

An answer whose name several items share, or a list that ticks one item twice, is
never picked for (`_by_hand`). The page shows each on a row of its own, with what
it says and the items it fits. A list with nothing on it that import didn't take, as the
person's papers may name a medicine, is shown so too, with the Medications page's own reason. The person makes the change on the Medications
page, then removes the row (`done`: a `phone_dismissed` for that answer alone).

A queued entry is open until an event `resolves` it or a `phone_dismissed`
lists it, or its response is on the log already (both machines imported it), so a second submit of the same form finds nothing open and writes
nothing. Profiles never mix: only the profile's own event files are read, the
item must be on its log, and the alias is saved under it. The typed reason,
and a name before it is saved as an alias, pass `Scrubber.survivors`.

The page also lists the profile's quick notes (`phone_note`, the Form's one-line choice), each as a draft check-in
that `quick_note.read` fills by plain rules, with the whole note as written. The draft is worked out when the page is
drawn and never stored. The owner:

- **confirms** it, with any edits: one ordinary `checkin_logged` event under the picked issue, carrying `via`,
  `response_id` and `resolves` (the note's event id). Its `local_date` is the phone's day unless the owner picks
  another. It is written through `issues`, so it is checked, timed and tested for red flags as any other check-in.
  Nothing else is written: a medicine it names never touches the medication log;
- **dismisses** it: one `phone_note_dismissed` event (`note`, the event id, and `response_id`).

A note is settled by its response ID, not its event id: both machines may have imported it, each with its own id. An
unconfirmed note raises no red flag, so the page says how many are waiting.
"""

from __future__ import annotations

import calendar
import math
from datetime import date, datetime, timedelta
from pathlib import Path

from diagnoser import checkin_form, diaries, events, history_form, issues, medications, phone, quick_note, regimen
from diagnoser.errors import UserError
from diagnoser.scrub import MASK, Scrubber

UNMATCHED = "phone_unmatched"
DISMISSED = "phone_dismissed"
ALIAS_CHANGED = "phone_alias_changed"
NOTE_DISMISSED = "phone_note_dismissed"
RESOLVING = (*phone.CHANGES.values(), regimen.CONFIRMED)
_MAX = 200


def _open_entries(root: Path, profile: str) -> list[dict]:
    """The profile's queued entries that nothing has resolved or dismissed yet, oldest first.

    An entry isn't open either when a medication event from the phone with its response ID is in the files: the
    other machine imported the same response and wrote it straight away, or the owner mapped that machine's copy
    of the entry before Drive synced. That holds even when `regimen.replay` later skips that event: one answer
    can't be applied twice, so the twin entry is closed, not offered again."""
    done: set[str] = set()
    answered: set[str] = set()
    for _p, ev in events.read(root, RESOLVING, profile):
        if isinstance(ev.get("resolves"), str):
            done.add(ev["resolves"])
        if ev.get("via") == "phone" and isinstance(ev.get("response_id"), str):
            answered.add(ev["response_id"])
    for _p, ev in events.read(root, (DISMISSED,), profile):
        done.update(e for e in ev.get("entries") or [] if isinstance(e, str))
    return [ev for _p, ev in events.read(root, (UNMATCHED,), profile)
            if isinstance(ev.get("id"), str) and ev["id"] not in done and ev.get("response_id") not in answered]


def _all_names(ev: dict) -> list[str]:
    raw = ev.get("item_names") if ev.get("change") == "confirm_list" else [ev.get("item_name")]
    return [n for n in raw or [] if isinstance(n, str) and n.strip()]


def _means(ev: dict, items: phone._Items, profile: str, name: str) -> str | None:
    """The item a name on this entry means now, as import would find it."""
    return items.resolve(profile, name, ev.get("change"), ev.get("date"), ev.get("ts"))


def _by_hand(ev: dict, items: phone._Items, profile: str) -> bool:
    """Whether the page can't settle this answer with a pick: a name on it is shared by several items, or was when it
    was sent or shortly before (`sharing`), or two ticks of a list mean one item. It stays so whatever the person then changes on the log, so that a
    pick never follows what they did by hand. A list with nothing on it has no name to pick for."""
    if ev.get("change") == "confirm_list" and not _all_names(ev):
        return True
    ids = [i for n in _all_names(ev) if (i := _means(ev, items, profile, n))]
    return any(len(items.sharing(profile, n, ev.get("ts"))) > 1 for n in _all_names(ev)) or len(set(ids)) < len(ids)


def _names(ev: dict, items: phone._Items, profile: str) -> list[str]:
    """The names an entry waits on: those that don't resolve now (all of them if every one does, so it stays listed)."""
    names = _all_names(ev)
    left = [n for n in names if _means(ev, items, profile, n) is None]
    return left or names


def queue(root: Path, profile: str) -> list[dict]:
    """Each name the profile's open entries wait on: {key (folded), name, count, mappable}, by name.
    Those that `answers` lists aren't among them."""
    items = phone._Items(root)
    rows: dict[str, dict] = {}
    for ev in _open_entries(root, profile):
        if _by_hand(ev, items, profile):
            continue
        for key, name in {phone.fold(n): n for n in _names(ev, items, profile)}.items():
            row = rows.setdefault(key, {"key": key, "name": " ".join(name.split()), "count": 0, "mappable": key != phone.OTHER})
            row["count"] += 1
    return sorted(rows.values(), key=lambda r: r["key"])


def _plain_day(value: str | None) -> str:
    """A logged date in words, "20 Nov 2026", with only the parts it has."""
    if not value:
        return "a day not known"
    parts = str(value).split("-")
    return " ".join([*([str(int(parts[2]))] if len(parts) > 2 else []), *([calendar.month_abbr[int(parts[1])]] if len(parts) > 1 else []), parts[0]])


def _told_apart(log: regimen.Log, item: dict) -> str:
    """An item's name with its dose and dates, for one that shares its name with another."""
    last = next((p for p in reversed(log.periods) if p["item_id"] == item["item_id"]), None)
    if last is None:
        return f"{item['name_entered']} (not started)"
    until = "" if last["stop_precision"] is None else f", stopped {_plain_day(last['stop_date'])}"
    return f"{item['name_entered']} ({medications._dose_text(last)}, since {_plain_day(last['start_date'])}{until})"


def _said(ev: dict) -> str:
    """What an answer says, in plain words with its date: "Dose 400 mg, once a day, 21 Nov 2026"."""
    day = _plain_day(ev.get("date"))
    if ev.get("change") == "confirm_list":
        return f"The list of what you take, {day}"
    freq = (ev.get("frequency") or {}).get("text")
    amount, unit = ev.get("dose_amount"), ev.get("dose_unit")
    dose = " ".join(x for x in (regimen.number_text(amount) if amount is not None else "", unit or "") if x)
    parts = [dose, freq.casefold() if freq and freq.casefold() in regimen.FREQUENCIES else freq, day]
    return " ".join([str(ev.get("change")).capitalize(), ", ".join(p for p in parts if p)]) if dose else ", ".join(
        p for p in (str(ev.get("change")).capitalize(), *parts[1:]) if p)


def answers(root: Path, profile: str, log: regimen.Log, cache_db: Path | None = None) -> list[dict]:
    """Each open answer the person settles by hand (`_by_hand`), oldest first: {id, said, names, list, more, entries, since, why}.
    `since` is for a list with nothing on it: the person has confirmed their list after sending it, so nothing is left to do.
    `why` is for a list with nothing on it: the reason it can't be confirmed now, or "" when it can.
    `entries` are the items its shared names fit, `more` the rest of what was typed. An answer that both machines
    imported is listed once."""
    items = phone._Items(root)
    out: dict[str, dict] = {}
    for ev in _open_entries(root, profile):
        if not _by_hand(ev, items, profile):
            continue
        fits: dict[str, str] = {}
        ids = [_means(ev, items, profile, n) for n in _all_names(ev)]
        for name, one in zip(_all_names(ev), ids, strict=False):
            found = items.sharing(profile, name, ev.get("ts"))
            for i in found if len(found) > 1 else [one] if one and ids.count(one) > 1 else []:
                now = log.items[i]["name_entered"]
                fits[i] = _told_apart(log, log.items[i]) + ("" if phone.fold(now) == phone.fold(name) else f", {' '.join(name.split())} before its name was corrected")
        more = [f"{label}: {ev[k]}" for k, label in (("reason", "Reason"), ("stop_reason", "Reason"), ("notes", "Notes")) if ev.get(k)]
        since = not ids and str((log.confirmed.get(profile) or {}).get("ts") or "") > str(ev.get("ts") or "")
        out.setdefault(str(ev.get("response_id") or ev["id"]), {
            "id": ev["id"], "said": _said(ev), "names": list(dict.fromkeys(" ".join(n.split()) for n in _all_names(ev))),
            "list": ev.get("change") == "confirm_list", "more": more + (["It was a side effect"] if ev.get("side_effect") else []),
            "entries": [fits[i] for i in sorted(fits)], "since": since,
            "why": medications.nothing_taken_refused(root, profile, cache_db) if not ids and not since else ""})
    return list(out.values())


def _resolved(ev: dict, profile: str, items: phone._Items, key: str, item_id: str) -> dict | None:
    """The event import would write for this entry with `key` mapped to `item_id`; None while a name still matches nothing."""
    def pick(name: str) -> str | None:
        return item_id if phone.fold(name) == key else _means(ev, items, profile, name)

    base = {k: v for k, v in ev.items() if k not in ("id", "ts", "kind", "change", "item_name", "item_names")}
    if ev.get("change") == "confirm_list":
        names = _all_names(ev)
        ids = [pick(n) for n in names]
        if None in ids or len(set(ids)) < len(ids):
            return None
        return events.new(regimen.CONFIRMED, ev.get("ts"), **base, items=sorted(ids), resolves=ev["id"])
    kind = phone.CHANGES.get(str(ev.get("change")))
    names = _all_names(ev)
    item = pick(names[0]) if names else None
    if kind is None or item is None:
        return None
    return events.new(kind, items.after_added(profile, item, str(ev.get("ts"))), **base, item_id=item, resolves=ev["id"])


def _fits(root: Path, profile: str, batch: list[dict], machine: str) -> None:
    """Raise UserError when the batch, placed where rebuild will order it, would make the replay skip an entry.

    Rebuild orders by (ts, day, machine, seq): each new event goes at the end of this machine's file for its
    day, so it sorts after every line already there with the same time; the sort is stable for the batch's own order.
    A start, dose change or stop dated after today is refused, as the Medications page refuses one (`regimen.AHEAD`):
    import queues it, and it can be mapped from its day on."""
    today = date.today().isoformat()
    if any(ev.get("kind") in phone.CHANGES.values() and regimen.after_today(ev.get("date"), str(ev.get("precision")), today) for ev in batch):
        raise UserError("what the phone sent is dated after today; settle it from that day on, or dismiss it and use Planned dates on the Medications page")
    existing = events.read_keyed(root, regimen.EVENT_KINDS, profile)
    before = regimen.replay([(who, ev) for _k, who, ev in existing]).skipped
    added = [((str(ev.get("ts", "")), str(ev.get("ts", ""))[:10], machine, math.inf, profile), profile, ev) for ev in batch]
    trial = [(who, ev) for _k, who, ev in sorted([*existing, *added], key=lambda o: o[0])]
    log, reason = regimen.Log(), None
    for p, ev in trial:
        if reason is None and any(ev is b for b in batch):
            try:
                log.check(p, ev)
            except regimen.Skip as exc:
                reason = str(exc)
        log.apply(p, ev)
    if log.skipped > before:
        why = reason or "something saved later would no longer fit"
        raise UserError(f"what the phone sent doesn't fit the medication list as it stands ({why}); correct the list on the Medications page, or dismiss the name")


def _scrubber(root: Path) -> Scrubber:
    return Scrubber.from_identities(root / "private" / "identities.json")


def _on_log(root: Path, profile: str, item_id: str) -> None:
    item = medications.load(root, profile).items.get(item_id)
    if item is None or item["profile"] != profile:
        raise UserError("pick a medicine from this person's list")


def _check_name(root: Path, row: dict) -> None:
    if not row["mappable"]:
        raise UserError("\"Other\" with no name typed can't stand for a medicine; dismiss it")
    if MASK in row["name"] or _scrubber(root).survivors(row["name"], free_text=True):
        raise UserError("that name holds an identifier, so it can't be saved; dismiss it instead")


def _batch(root: Path, profile: str, key: str, item_id: str) -> tuple[list[dict], list[dict]]:
    """The open entries holding `key`, but for those settled by hand, and the events they become once it names `item_id`."""
    items = phone._Items(root)
    holding = [ev for ev in _open_entries(root, profile) if key in {phone.fold(n) for n in _all_names(ev)} and not _by_hand(ev, items, profile)]
    return holding, [b for b in (_resolved(ev, profile, items, key, item_id) for ev in holding) if b is not None]


def map_name(root: Path, profile: str, key: str, item_id: str, machine: str) -> str:
    """Write the entries that `key` resolves once it means `item_id`, and save it as an alias, unless an item has the
    name itself; returns the message key."""
    _on_log(root, profile, item_id)
    row = next((r for r in queue(root, profile) if r["key"] == key), None)
    if row is None:
        if phone.load_aliases(root).get(profile, {}).get(key) == item_id:
            return "phone_mapped"  # the same form sent twice: saved the first time, nothing more is written
        raise UserError("that name isn't waiting any more; reload the page")
    _check_name(root, row)
    taken = bool(phone._Items(root).named(profile, key))  # the item's own name wins, so an alias would only mislead
    _holding, batch = _batch(root, profile, key, item_id)
    if taken and not batch:
        raise UserError("that pick doesn't settle the list the phone sent; confirm the list on the Medications page, then dismiss this name")
    _fits(root, profile, batch, machine)
    if not taken:
        phone.save_alias(root, profile, key, item_id)
    for ev in batch:  # each carries `resolves`, so a retry after a failure part-way writes only the rest
        events.append(root, profile, machine, ev)
    return "phone_mapped_once" if taken else "phone_mapped"


def _second_before(ts: str) -> str:
    try:
        t = datetime.fromisoformat(ts.replace("Z", "+00:00")) - timedelta(seconds=1)
    except (ValueError, OverflowError):
        raise UserError("a waiting entry's time isn't a real one, so a new medicine can't be placed before it; dismiss the name") from None
    return t.isoformat(timespec="seconds").replace("+00:00", "Z")


def add_item(root: Path, profile: str, key: str, form: dict, machine: str) -> str:
    """Put a new item on the log for `key`, then write the entries it resolves; returns the message key."""
    added, typed = medications.new_item(root, profile, form, own_alias=key)
    name = phone.fold(added["name"])
    same = [ev for _p, ev in events.read(root, (regimen.ADDED,), profile) if phone.fold(str(ev.get("name") or "")) == name]
    ours = next((ev["item_id"] for ev in same if phone.fold(str(ev.get("phone_name") or "")) == key), None)  # an earlier submit of this form got this far
    row = next((r for r in queue(root, profile) if r["key"] == key), None)
    if row is None:
        if ours is not None:
            return "phone_added"  # the same form sent twice: saved the first time, nothing more is written
        raise UserError("that name isn't waiting any more; reload the page")
    if ours is None:
        half = [ev for _p, ev in events.read(root, (regimen.ADDED,), profile) if phone.fold(str(ev.get("phone_name") or "")) == key]
        if half and half[-1]["item_id"] not in {p["item_id"] for p in medications.load(root, profile).periods}:
            raise UserError(f"that phone name already added {half[-1]['name']}; pick it as what the name means instead")
        if phone._Items(root).named(profile, name):  # a name an item only had before a correction is free
            raise UserError("a medicine with that name is already on this person's list; pick it as what the phone name means instead")
        _check_name(root, row)
        medications._refuse_identifiers(root, typed)
        holding, batch = _batch(root, profile, key, added["item_id"])
        added |= {"ts": _second_before(min(ev["ts"] for ev in holding)), "phone_name": key}
        _fits(root, profile, [added, *batch], machine)
        phone._alias_file(root, profile)  # refuses a broken file before anything is written
        events.append(root, profile, machine, added)
        ours = added["item_id"]
    else:
        _holding, batch = _batch(root, profile, key, ours)
        _fits(root, profile, batch, machine)
    if name != key:
        map_name(root, profile, key, ours, machine)
        return "phone_added"
    for ev in batch:
        events.append(root, profile, machine, ev)
    return "phone_added"


def change_alias(root: Path, profile: str, key: str, item_id: str | None, machine: str) -> str:
    """Point a saved alias at another item, or remove it (`item_id` None); returns the message key."""
    was = phone.load_aliases(root).get(profile, {}).get(key)
    if was is None or was == item_id:
        return "unchanged"  # the same form sent twice
    if item_id is not None:
        _on_log(root, profile, item_id)
        if (now := phone._Items(root).named(profile, key)) and item_id not in now:
            raise UserError("a medicine on the list has that name itself, so the name can't mean another one; correct that medicine's name first")
        if any(r["key"] == key for r in queue(root, profile)):
            raise UserError("something from the phone is waiting on that name; settle it among the waiting names first")
    phone._alias_file(root, profile)  # refuses a broken file before anything is written
    # The event goes first: if the file then can't be written, a retry still finds the old alias and does both.
    events.append(root, profile, machine, events.new(ALIAS_CHANGED, alias=key, was=was, item_id=item_id))
    if item_id is None:
        phone.remove_alias(root, profile, key)
    else:
        phone.save_alias(root, profile, key, item_id)
    return "phone_alias_removed" if item_id is None else "phone_alias_changed"


def aliases(root: Path, profile: str) -> list[dict]:
    """The profile's saved aliases, by name: the item each means, and whether it is `unused`, as an item has the name itself."""
    log = {k: v["name_entered"] for k, v in medications.load(root, profile).items.items() if v["profile"] == profile}
    items = phone._Items(root)
    out = []
    for key, item_id in sorted(phone.load_aliases(root).get(profile, {}).items()):
        out.append({"key": key, "item_id": item_id, "item_name": log.get(item_id), "unused": items.named(profile, key) not in ([], [item_id])})
    return out


def dismiss(root: Path, profile: str, key: str, reason: str | None, machine: str) -> str:
    """Set aside every open entry waiting on `key`; returns the message key ("unchanged" when none was open)."""
    reason = " ".join(str(reason or "").split())[:_MAX] or None
    if reason:
        left = _scrubber(root).survivors(reason, free_text=True)
        if left:
            raise UserError(f"an identifier is in what you typed ({', '.join(left)}); remove it, then save")
    items = phone._Items(root)
    ids = sorted(ev["id"] for ev in _open_entries(root, profile) if not _by_hand(ev, items, profile) and key in {phone.fold(n) for n in _names(ev, items, profile)})
    if not ids:
        return "unchanged"
    events.append(root, profile, machine, events.new(DISMISSED, entries=ids, reason=reason))
    return "phone_dismissed"


def done(root: Path, profile: str, entry: str, machine: str) -> str:
    """Set aside one answer the person settled by hand (`answers`), with its twin from the other machine if any."""
    items = phone._Items(root)
    waiting = [ev for ev in _open_entries(root, profile) if _by_hand(ev, items, profile)]
    one = next((ev for ev in waiting if ev["id"] == entry), None)
    if one is None:
        return "unchanged"
    ids = sorted(ev["id"] for ev in waiting if ev is one or (one.get("response_id") and ev.get("response_id") == one["response_id"]))
    events.append(root, profile, machine, events.new(DISMISSED, entries=ids))
    return "phone_done"


def _notes(root: Path, profile: str) -> tuple[list[dict], dict[str, str]]:
    """(the profile's quick notes that nothing settled, oldest first; note event id -> "confirmed" or "dismissed" for the others)."""
    settled: dict[str, str] = {}
    for _p, ev in events.read(root, (issues.CHECKIN, NOTE_DISMISSED), profile):
        if ev.get("via") == "phone" and isinstance(ev.get("response_id"), str):
            if ev["kind"] == issues.CHECKIN or ev["response_id"] not in settled:  # a check-in outweighs a dismissal on the other machine
                settled[ev["response_id"]] = "confirmed" if ev["kind"] == issues.CHECKIN else "dismissed"
    waiting, done = [], {}
    for _p, ev in events.read(root, (phone.NOTE,), profile):
        if not isinstance(ev.get("id"), str) or not isinstance(ev.get("note"), str):
            continue
        if ev.get("response_id") in settled:
            done[ev["id"]] = settled[ev["response_id"]]
        else:
            waiting.append(ev)
    return waiting, done


def draft_quick_note(root: Path, profile: str, text: str) -> dict:
    """Draft a single quick note into check-in fields using plain local rules (no AI, no network, nothing saved)."""
    book = issues.load(root, profile)
    log = medications.load(root, profile)
    mine = sorted((i for (p, _id), i in book.issues.items() if p == profile), key=lambda i: (i["status"] != "active", i["title"].casefold()))
    active = {i["issue_id"] for i in mine if i["status"] == "active"}
    own = checkin_form.past_words((c for c in book.ordered_checkins() if c["issue_id"] in active), "triggers")
    known = checkin_form.with_own_words(own, dict.fromkeys(t for s in history_form.SYSTEMS for t in s.triggers))
    titles = [quick_note.Issue(i["issue_id"], i["title"], i["issue_id"] in active) for i in mine]
    medicines = [v["name_entered"] for v in log.items.values() if v["profile"] == profile]
    return {
        "text": text,
        "day": date.today().isoformat(),
        "too_long": len(" ".join(text.split())) > issues.NOTE_MAX,
        "draft": quick_note.read(text, titles, known, medicines),
        "note_issues": mine,
        "safety": issues.safety_model(book, profile),
        "q": checkin_form.BY_KEY,
        "severity": issues.SEVERITY,
    }


def notes_model(root: Path, profile: str, log: regimen.Log) -> dict:
    """The waiting quick notes, each with its draft, and the issues a note can be put on (active ones first)."""
    waiting, _done = _notes(root, profile)
    if not waiting:
        return {"notes": [], "note_issues": [], "safety": None}
    book = issues.load(root, profile)
    mine = sorted((i for (p, _id), i in book.issues.items() if p == profile), key=lambda i: (i["status"] != "active", i["title"].casefold()))
    active = {i["issue_id"] for i in mine if i["status"] == "active"}
    own = checkin_form.past_words((c for c in book.ordered_checkins() if c["issue_id"] in active), "triggers")
    known = checkin_form.with_own_words(own, dict.fromkeys(t for s in history_form.SYSTEMS for t in s.triggers))
    titles = [quick_note.Issue(i["issue_id"], i["title"], i["issue_id"] in active) for i in mine]
    medicines = [v["name_entered"] for v in log.items.values() if v["profile"] == profile]
    notes = [{"id": ev["id"], "text": ev["note"], "day": _note_day(ev), "too_long": len(" ".join(ev["note"].split())) > issues.NOTE_MAX,
              "draft": quick_note.read(ev["note"], titles, known, medicines)} for ev in waiting]
    return {"notes": notes, "note_issues": mine, "safety": issues.safety_model(book, profile)}


def _note_day(ev: dict) -> str:
    return issues.day_of({"local_date": ev.get("local_date"), "ts": ev.get("ts")})


def _pick_note(root: Path, profile: str, form: dict, wanted: str) -> dict | None:
    """The waiting note a post names; None when it was already settled as `wanted` (the same form sent twice)."""
    note_id = str(form.get("note") or "")
    waiting, done = _notes(root, profile)
    ev = next((n for n in waiting if n["id"] == note_id), None)
    if ev is None and done.get(note_id) != wanted:
        raise UserError("that note isn't waiting any more; reload the page")
    return ev


def confirm_note(root: Path, profile: str, form: dict, machine: str) -> str:
    """Log a quick note as a check-in, as the owner edited it; returns the message key."""
    ev = _pick_note(root, profile, form, "confirmed")
    if ev is None:
        return "phone_note_logged"
    book = issues.load(root, profile)
    issue_id = str(form.get("issue_id") or "")
    if (profile, issue_id) not in book.issues:
        raise UserError("pick the issue this note is about")
    day = _note_day(ev)
    typed = str(form.get("checkin_date") or "").strip()
    same = typed in ("", day)  # the phone's own day stands however long the note waited
    checkin = issues.checkin_event(root, issue_id, form, day if same else None, via="phone", response_id=ev.get("response_id"), resolves=ev["id"])
    issues._write(root, book, profile, machine, [], checkin)
    return "phone_note_logged"


def dismiss_note(root: Path, profile: str, form: dict, machine: str) -> str:
    """Set a quick note aside for good; returns the message key."""
    ev = _pick_note(root, profile, form, "dismissed")
    if ev is not None:
        events.append(root, profile, machine, events.new(NOTE_DISMISSED, via="phone", response_id=ev.get("response_id"), note=ev["id"]))
    return "phone_note_dismissed"


def act(root: Path, profile: str, form: dict, machine: str) -> str:
    if form.get("action") == "note_confirm":
        return confirm_note(root, profile, form, machine)
    if form.get("action") == "note_dismiss":
        return dismiss_note(root, profile, form, machine)
    if form.get("action") == "done":
        return done(root, profile, str(form.get("entry") or ""), machine)
    key = phone.fold(str(form.get("key") or ""))
    if not key:
        raise UserError("pick a name from the list")
    action = form.get("action")
    if action == "map":
        return medications.say_flag(root, profile, lambda: map_name(root, profile, key, str(form.get("item_id") or ""), machine))
    if action == "add":
        return medications.say_flag(root, profile, lambda: add_item(root, profile, key, form, machine))
    if action == "alias_change":
        return change_alias(root, profile, key, str(form.get("item_id") or ""), machine)
    if action == "alias_remove":
        return change_alias(root, profile, key, None, machine)
    if action == "dismiss":
        return dismiss(root, profile, key, form.get("reason"), machine)
    raise UserError("unknown action")


def page_model(root: Path, profile: str, cache_db: Path | None = None) -> dict:
    """The quick notes and names waiting for this profile, its saved aliases, and the profile's log items either can mean."""
    log = medications.load(root, profile)
    items = sorted((v for v in log.items.values() if v["profile"] == profile), key=lambda v: (v["name_entered"].casefold(), v["item_id"]))
    names = [phone.fold(v["name_entered"]) for v in items]
    items = [v | {"label": _told_apart(log, v) if names.count(n) > 1 else v["name_entered"]} for n, v in zip(names, items, strict=False)]
    return {"answers": answers(root, profile, log, cache_db), "waiting": queue(root, profile), "aliases": aliases(root, profile), "items": items, "kinds": medications.KIND_LABELS,
            "q": checkin_form.BY_KEY, "severity": issues.SEVERITY, **notes_model(root, profile, log),
            "diary": [h.diary for h in diaries.load(root, profile).held.values()]}  # a diary's waiting entries, settled on its own page
