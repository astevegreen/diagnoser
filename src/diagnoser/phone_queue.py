"""The Phone queue page's logic (PLAN §6.1): phone entries import couldn't put on the log, and the saved aliases.

`import` queues a `phone_unmatched` event when a Form response names an item
that matches neither the profile's log nor its aliases, or ticks a "current
list" name that no longer matches, or sends a change or list the log can't take
as it stands (phone.py). The page lists, for one profile
at a time, each name those queued entries hold and how many hold it. Nothing
else from a response is shown: no response ID, responder or other answer.

The owner answers each name (§4.5: owner-only, so there is no CLI path):

- **map** it to an item on that profile's log. The alias is saved under the
  profile in `mappings/aliases.json` (`phone.save_alias`), so the next import
  matches the name. Each queued entry holding the name that now resolves is
  written as the event import would have written for it (same kind, fields,
  `via`, `response_id`, and time, or just after the item when that went on the
  log later) plus `resolves: <queued event id>`, so
  `rebuild` loads it as any other log event. The batch is checked against the
  log first (`regimen.replay`): if it would make the replay skip an entry,
  nothing is written and the page says why;
- **add** it as a new item, then map it as above. The item is added a second
  before the first entry waiting on the name, so each of them finds it on the
  log; they carry the start, dose or stop themselves. The alias is saved only
  when the item gets another name, or when the name already had one. A name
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
on the log stay as they are. An alias wins over a log item of the same name
(`phone._Items.resolve`, the one rule for queued and later entries), and the
page says where that happens. An alias never settles a name between several log
items that have it now: a pick writes the entries waiting on it and saves none,
so a later answer that fits several waits too, until one of the names is
corrected. A list whose ticks don't each stand for one item
(`phone._Items.unclear_list`) can only be dismissed.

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

import math
from datetime import date, datetime, timedelta
from pathlib import Path

from diagnoser import checkin_form, events, history_form, issues, medications, phone, quick_note, regimen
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
    return items.resolve(profile, name, ev.get("change"), ev.get("date"))


def _names(ev: dict, items: phone._Items, profile: str) -> list[str]:
    """The names an entry waits on: those that don't resolve now (all of them if every one does, so it stays listed)."""
    names = _all_names(ev)
    left = [n for n in names if _means(ev, items, profile, n) is None]
    return left or names


def queue(root: Path, profile: str) -> list[dict]:
    """Each name the profile's open entries wait on: {key (folded), name, count, mappable, shared}, by name.
    `shared`: several items on the log have the name now, so a pick settles these entries and saves no alias."""
    items = phone._Items(root)
    rows: dict[str, dict] = {}
    for ev in _open_entries(root, profile):
        for key, name in {phone.fold(n): n for n in _names(ev, items, profile)}.items():
            row = rows.setdefault(key, {"key": key, "name": " ".join(name.split()), "count": 0, "mappable": key != phone.OTHER,
                                         "shared": len(items.named(profile, name)) > 1})
            row["count"] += 1
    return sorted(rows.values(), key=lambda r: r["key"])


def _resolved(ev: dict, profile: str, items: phone._Items, key: str, item_id: str) -> dict | None:
    """The event import would write for this entry with `key` mapped to `item_id`; None while a name still matches nothing."""
    def pick(name: str) -> str | None:
        return item_id if phone.fold(name) == key else _means(ev, items, profile, name)

    base = {k: v for k, v in ev.items() if k not in ("id", "ts", "kind", "change", "item_name", "item_names")}
    if ev.get("change") == "confirm_list":
        names = _all_names(ev)
        ids = [pick(n) for n in names]
        if None in ids or items.unclear_list(profile, names, ids, ev.get("date")):
            return None
        return events.new(regimen.CONFIRMED, ev.get("ts"), **base, items=sorted(ids), resolves=ev["id"])
    kind = phone.CHANGES.get(str(ev.get("change")))
    names = _all_names(ev)
    item = pick(names[0]) if names else None
    if kind is None or item is None:
        return None
    return events.new(kind, items.after_added(profile, item, str(ev.get("ts"))), **base, item_id=item, resolves=ev["id"])


def _refuse_unclear(holding: list[dict], batch: list[dict], profile: str, items: phone._Items) -> None:
    """Refuse a pick that would put nothing on the log because only unclear lists wait on the name."""
    def unclear(ev: dict) -> bool:
        names = _all_names(ev)
        return ev.get("change") == "confirm_list" and items.unclear_list(profile, names, [_means(ev, items, profile, n) for n in names], ev.get("date"))

    if not batch and holding and all(map(unclear, holding)):
        raise UserError("a name on that list fits more than one item, or two of its names mean the same one, so it can't be confirmed here; "
                        "dismiss it, and confirm the list on the Medications page")


def _fits(root: Path, profile: str, batch: list[dict], machine: str) -> None:
    """Raise UserError when the batch, placed where rebuild will order it, would make the replay skip an entry.

    Rebuild orders by (ts, day, machine, seq): each new event goes at the end of this machine's file for its
    day, so it sorts after every line already there with the same time; the sort is stable for the batch's own order.
    A start, dose change or stop dated after today is refused, as the Medications page refuses one (`regimen.AHEAD`):
    import queues it, and it can be mapped from its day on."""
    today = date.today().isoformat()
    if any(ev.get("kind") in phone.CHANGES.values() and regimen.after_today(ev.get("date"), str(ev.get("precision")), today) for ev in batch):
        raise UserError("that phone entry is dated after today; map it from that day on, or dismiss it and use Planned dates on the Medications page")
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
        why = reason or "a later entry on the log would no longer fit"
        raise UserError(f"that phone entry doesn't fit the log as it stands ({why}); fix the log on the Medications page, or dismiss the name")


def _scrubber(root: Path) -> Scrubber:
    return Scrubber.from_identities(root / "private" / "identities.json")


def _on_log(root: Path, profile: str, item_id: str) -> None:
    item = medications.load(root, profile).items.get(item_id)
    if item is None or item["profile"] != profile:
        raise UserError("pick an item from this profile's log")


def _check_name(root: Path, row: dict) -> None:
    if not row["mappable"]:
        raise UserError("\"Other\" with no name typed can't be an alias; dismiss it")
    if MASK in row["name"] or _scrubber(root).survivors(row["name"], free_text=True):
        raise UserError("that name holds an identifier, so it can't be saved as an alias; dismiss it instead")


def _batch(root: Path, profile: str, key: str, item_id: str) -> tuple[list[dict], list[dict], phone._Items]:
    """The open entries holding `key`, the events they become once it names `item_id`, and the names as they then stand."""
    items = phone._Items(root)
    items.aliases.setdefault(profile, {})[key] = item_id  # as it will be once saved
    holding = [ev for ev in _open_entries(root, profile) if key in {phone.fold(n) for n in _all_names(ev)}]
    return holding, [b for b in (_resolved(ev, profile, items, key, item_id) for ev in holding) if b is not None], items


def map_name(root: Path, profile: str, key: str, item_id: str, machine: str) -> str:
    """Save `key` as an alias of `item_id` and write the entries it resolves; returns the message key."""
    _on_log(root, profile, item_id)
    row = next((r for r in queue(root, profile) if r["key"] == key), None)
    if row is None:
        if phone.load_aliases(root).get(profile, {}).get(key) == item_id:
            return "phone_mapped"  # the same form sent twice: saved the first time, nothing more is written
        raise UserError("that name isn't waiting any more; reload the page")
    _check_name(root, row)
    holding, batch, items = _batch(root, profile, key, item_id)
    _refuse_unclear(holding, batch, profile, items)
    _fits(root, profile, batch, machine)
    if not row["shared"]:  # the pick settles what is waiting only: a later answer may mean the other entry
        phone.save_alias(root, profile, key, item_id)
    for ev in batch:  # each carries `resolves`, so a retry after a failure part-way writes only the rest
        events.append(root, profile, machine, ev)
    return "phone_mapped_once" if row["shared"] else "phone_mapped"


def _second_before(ts: str) -> str:
    try:
        t = datetime.fromisoformat(ts.replace("Z", "+00:00")) - timedelta(seconds=1)
    except (ValueError, OverflowError):
        raise UserError("a waiting entry's time isn't a real one, so the item can't be placed before it; dismiss the name") from None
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
            raise UserError("an item with that name is already on this profile's log; pick it as what the phone name means instead")
        _check_name(root, row)
        medications._refuse_identifiers(root, typed)
        holding, batch, items = _batch(root, profile, key, added["item_id"])
        _refuse_unclear(holding, batch, profile, items)
        added |= {"ts": _second_before(min(ev["ts"] for ev in holding)), "phone_name": key}
        _fits(root, profile, [added, *batch], machine)
        phone._alias_file(root, profile)  # refuses a broken file before anything is written
        events.append(root, profile, machine, added)
        ours = added["item_id"]
    if name != key or key in phone.load_aliases(root).get(profile, {}):  # an alias would win over the item's own name
        map_name(root, profile, key, ours, machine)
        return "phone_added"
    _holding, batch, _items = _batch(root, profile, key, ours)
    _fits(root, profile, batch, machine)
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
        if any(r["key"] == key for r in queue(root, profile)):
            raise UserError("entries are waiting on that name; pick its item in the list of waiting names, which saves the alias too")
    phone._alias_file(root, profile)  # refuses a broken file before anything is written
    # The event goes first: if the file then can't be written, a retry still finds the old alias and does both.
    events.append(root, profile, machine, events.new(ALIAS_CHANGED, alias=key, was=was, item_id=item_id))
    if item_id is None:
        phone.remove_alias(root, profile, key)
    else:
        phone.save_alias(root, profile, key, item_id)
    return "phone_alias_removed" if item_id is None else "phone_alias_changed"


def aliases(root: Path, profile: str) -> list[dict]:
    """The profile's saved aliases, by name: the item each means, the log item of the same name it wins over, if any,
    and whether several items have the name (`shared`), so that an alias of one of them isn't used."""
    log = {k: v["name_entered"] for k, v in medications.load(root, profile).items.items() if v["profile"] == profile}
    items = phone._Items(root)
    out = []
    for key, item_id in sorted(phone.load_aliases(root).get(profile, {}).items()):
        over = next((n for k, n in log.items() if phone.fold(n) == key and k != item_id), None)
        out.append({"key": key, "item_id": item_id, "item_name": log.get(item_id), "over": over if item_id in log else None,
                    "shared": len(now := items.named(profile, key)) > 1 and item_id in now})
    return out


def dismiss(root: Path, profile: str, key: str, reason: str | None, machine: str) -> str:
    """Set aside every open entry waiting on `key`; returns the message key ("unchanged" when none was open)."""
    reason = " ".join(str(reason or "").split())[:_MAX] or None
    if reason:
        left = _scrubber(root).survivors(reason, free_text=True)
        if left:
            raise UserError(f"an identifier is in what you typed ({', '.join(left)}); remove it, then save")
    items = phone._Items(root)
    ids = sorted(ev["id"] for ev in _open_entries(root, profile) if key in {phone.fold(n) for n in _names(ev, items, profile)})
    if not ids:
        return "unchanged"
    events.append(root, profile, machine, events.new(DISMISSED, entries=ids, reason=reason))
    return "phone_dismissed"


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


def _told_apart(log: regimen.Log, item: dict) -> str:
    """An item's name with its dose and dates, for one that shares its name with another."""
    last = next((p for p in reversed(log.periods) if p["item_id"] == item["item_id"]), None)
    if last is None:
        return f"{item['name_entered']} (not started)"
    until = "" if last["stop_precision"] is None else f", stopped {medications._when(last['stop_date'], last['stop_precision'])}"
    return f"{item['name_entered']} ({medications._dose_text(last)}, since {medications._when(last['start_date'], last['start_precision'])}{until})"


def page_model(root: Path, profile: str) -> dict:
    """The quick notes and names waiting for this profile, its saved aliases, and the profile's log items either can mean."""
    log = medications.load(root, profile)
    items = sorted((v for v in log.items.values() if v["profile"] == profile), key=lambda v: (v["name_entered"].casefold(), v["item_id"]))
    names = [phone.fold(v["name_entered"]) for v in items]
    items = [v | {"label": _told_apart(log, v) if names.count(n) > 1 else v["name_entered"]} for n, v in zip(names, items)]
    return {"waiting": queue(root, profile), "aliases": aliases(root, profile), "items": items, "kinds": medications.KIND_LABELS,
            "q": checkin_form.BY_KEY, "severity": issues.SEVERITY, **notes_model(root, profile, log)}
