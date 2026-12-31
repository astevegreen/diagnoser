"""The Medications page's logic (PLAN §5.2, §6 M2a): the log, read and written as events.

Every entry is an owner action (§4.5), so it exists only here and on the phone
Form, never in the CLI. The page reads the event files directly and replays
them with `regimen.replay`, so an entry shows at once, before the next
`rebuild`. Each POST is checked with `Log.check` before it is written, so the
log never holds an event the replay would skip.

The forms:

- **add:** name, kind, ingredients (one per line or comma; the name itself when
  left empty), form and route. If a start date or dose is given too, the item
  is started in the same step; so it is with planned dates (from–to rows,
  days only), which start it on the first planned day when no start date is
  given, then write the plan (`regimen_planned`). One that has already ended
  takes its stop date, reason and side effect too, saved with the start (an
  unknown one when no date is given). A reason or side effect without a stop
  date is refused, here and when confirming a proposal. The form asks whether
  it is taken now (`taking_now`): a yes always writes a start, of unknown date
  when none is given, so the item is on the current list, and a "took it
  before" always writes a stop;
- **plan:** per item being taken (current, planned for later, or whose plan
  has ended): its planned dates, replaced as a whole; empty rows take them
  away. Inside them it counts as current, in a gap or before them it is
  listed as planned, and after the last day it counts as stopped and can be
  started again (`Log.state`);
- **start, change dose, stop:** per item. A date is typed as `YYYY-MM-DD`,
  `YYYY-MM` or `YYYY`, and its precision follows from the shape; left empty
  it is "unknown" for a start and today for a change or stop. A date after
  today is refused, pointing to planned dates (a start on the add form that
  gives planned dates may be later, up to their first day). A dose change
  carries the whole new dose. A stop takes a reason, and "stopped because of
  a side effect" as a choice;
- **correct a start date:** the first start of the course being taken, or of
  the last one that has stopped (`past`), between the stop before it and its
  first dose change or stop;
- **correct a name:** the page asks which it is (`which`). The same medicine under another name: its history, start date
  and links stay, and the earlier name still counts for the red flags (`regimen_item_renamed`). The wrong medicine
  entered (owner, 26 Dec 2026): the page first shows the old and the new name side by side, with the warnings and the
  marks beside lab charts that came from the old name and stop, and those the new name brings (`rename_check`); saved
  with `confirmed` and the check it showed (`seen`), the old names and their code stop counting (`wrong_medicine`). The
  item's last such fix can be taken back (`undo_rename`);
- **confirm:** the current list, as ticked boxes; only ticked items are
  confirmed (an unticked item stays on the log until it is stopped). The page
  sends what it showed of each item (`shown`: the item, dose and start), and
  a list that has changed since is refused;
- **a paper's medicine lines** are compared with the list on their own page
  (`paper_medicines.py`), which this one leads to;
- **reconcile:** the other open rows of the reconciliation queue
  (`reconcile.py`, as of the last `rebuild`) are answered here: a dose that
  differs by units against IU alone, a prescription no record names, and an
  agent's proposal. Each can be dismissed with a reason, a
  `reconciliation_answered` event; the row leaves the page at once and is
  marked resolved by the next `rebuild`;
- **confirm a proposal:** an agent's `regimen propose` row carries the add
  and start forms, filled in from the proposal (name, kind, ingredients,
  dose, start and stop). Nothing is written until the owner submits; what
  they submit, edited or not, is written as the add and start forms write it
  (and a stop when a stop date is given), the start marked
  `source=reconciled`, then the `confirm` answer. When the proposal names an
  item already on the log, the start form on that item comes first. A second
  submit of the same form writes nothing;
- **units against IU:** a dose question that differs by units against IU
  alone offers "Units and IU are the same for <ingredient>", one per
  ingredient of the item not yet named. Each is a `reconciliation_units_iu`
  event (reconcile.py); the list of names below the questions has an undo
  for each. A second submit of the same naming writes nothing.

Confirming a proposal writes one batch, the answer last, each log event
carrying `reconciles: <key>`. A retry after a write that failed part-way finds
them and writes only the rest, never a second item: what the first try wrote
stands, whatever the retry's fields say. A retry that names another item is
refused, and says which item the first try went to.

On every form, each typed free-text field (a name, ingredient, form, unit,
frequency note, reason or note) is checked against `private/identities.json`
(`Scrubber.survivors`) before anything is written.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from diagnoser import events, name_doubts, regimen
from diagnoser.dates import day_words, local_day, normalize_compact_date, resolve_date_form
from diagnoser.errors import UserError

STALE_DAYS = 30  # the stale-log gate (owner, 9a)
FREQUENCIES = {"": None, **regimen.FREQUENCIES}
KIND_LABELS = {"rx": "Prescription", "otc": "Over the counter", "vitamin": "Vitamin", "supplement": "Supplement", "other": "Other"}
_MAX = 200
_SHAPES = (("day", re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")), ("month", re.compile(r"[0-9]{4}-[0-9]{2}")), ("year", re.compile(r"[0-9]{4}")))
_RANGE_KEY = re.compile(r"plan_(?:from|to)_([1-9][0-9]{0,3})")  # a planned range's row on the add and plan forms
PLAN_BLANK_ROWS = 2  # empty range rows a plan form offers after the saved ones (3 on the add form)


def load(root: Path, profile: str) -> regimen.Log:
    evs, files_skipped = events.read_counted(root, regimen.EVENT_KINDS, profile)
    log = regimen.replay(evs)
    log.files_skipped = files_skipped
    return log


_ENTRY_LABELS = {regimen.STARTED: "start", regimen.CHANGED: "dose change", regimen.STOPPED: "stop"}


def _taken_back(log: regimen.Log, item_id: str, entry_id: str, newest: str) -> list[dict]:
    """The events that take back one entry of an item, and those made after it, newest first: each was made on what the one
    before it left. `newest` is the last entry the page showed, so that nothing entered since goes along unseen."""
    mine = log.entries.get(item_id) or []
    at = next((n for n, e in enumerate(mine) if entry_id and e["id"] == entry_id), None)
    if at is None or mine[-1]["id"] != newest or any(e["id"] is None for e in mine[at:]):
        raise UserError("that entry was taken back already, or something was entered for the medicine since. Reload the page")
    return [events.new(regimen.STOP_UNDONE, item_id=item_id, stop_id=e["id"]) if e["kind"] == regimen.STOPPED
            else events.new(regimen.ENTRY_UNDONE, item_id=item_id, entry_id=e["id"]) for e in reversed(mine[at:])]


def _can_take_back(log: regimen.Log, items: dict) -> list[dict]:
    """Each item's entries that "That was a mistake" can take back, newest first, for the page."""
    out = []
    for item_id in sorted((k for k in items if log.entries.get(k)), key=lambda k: (items[k]["name_entered"].casefold(), k)):
        mine, rows = log.entries[item_id], []
        said = [f"{_ENTRY_LABELS[e['kind']]}, {day_words(_when(e['date'], e['precision']))}" for e in mine]
        for n in reversed(range(len(mine))):
            if mine[n]["id"] is None:
                break
            rows.append({"id": mine[n]["id"], "said": said[n], "with": said[:n:-1], "kind": _ENTRY_LABELS[mine[n]["kind"]],
                         "plan": [{"first": a, "last": b} for e in mine[n:] if e["kind"] == regimen.STARTED for a, b in log.plans.get(e["course"], ())]})
        if rows:
            out.append({"item_id": item_id, "name": items[item_id]["name_entered"], "newest": mine[-1]["id"], "rows": rows})
    return out


def last_stop(root: Path, profile: str, item_id: str) -> str:
    """The id of the stop that ended the item's last course, for its Undo; "" when there is none."""
    return load(root, profile).stops.get(item_id, "")


def _stamps(root: Path, profile: str, n: int, kinds: tuple[str, ...] | None = None) -> list[str]:
    """n timestamps, each after the profile's last event of these kinds (by default the regimen's, and the answers to
    questions about it) and the one before.

    Events replay by time, then the file's day, machine and line. Two entries
    in the same second from two machines replay by machine name, not by when
    they were made, and the other machine's clock may run ahead of ours. Moving
    a stamp a second past the last one keeps them in the order made.
    """
    from diagnoser import reconcile

    last = max((str(ev.get("ts", "")) for _, ev in events.read(root, kinds or (reconcile.ANSWERED, *regimen.EVENT_KINDS), profile)), default="")
    t = datetime.now(timezone.utc).replace(microsecond=0)
    if _iso(t) <= last:  # a stamp from a clock ahead of ours: go one second past it
        try:
            t = datetime.fromisoformat(last.replace("Z", "+00:00")).astimezone(timezone.utc).replace(microsecond=0) + timedelta(seconds=1)
        except ValueError:
            pass  # an unparsable stamp sorts as text; keep now
    return [_iso(t + timedelta(seconds=i)) for i in range(n)]


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def _text(form: dict, key: str, required: str | None = None) -> str | None:
    v = " ".join(str(form.get(key) or "").split())[:_MAX]
    if not v and required:
        raise UserError(required)
    return v or None


def _date(form: dict, key: str, empty: str, ahead: str | None = None) -> tuple[str | None, str]:
    """(date, precision) from a typed or picker date; `empty` is "unknown" or "today". A date surely after today is
    refused (`regimen.AHEAD`), except one surely no later than `ahead`: a start on the add form that gives planned
    dates, up to their first day, from which they count."""
    raw = resolve_date_form(form, key)
    if not raw:
        return (None, "unknown") if empty == "unknown" else (date.today().isoformat(), "day")
    v = normalize_compact_date(raw) or ""
    for precision, shape in _SHAPES:
        if shape.fullmatch(v):
            try:
                regimen.check_date(v, precision)
            except regimen.Skip:
                raise UserError("the date isn't a real date") from None
            later_ok = ahead is not None and regimen.bounds(v, precision)[1] <= ahead
            today = date.today().isoformat()
            if not later_ok and regimen.after_today(v, precision, today):
                raise UserError(regimen.ahead(v, today))
            return v, precision
    raise UserError("type the date as YYYY-MM-DD, YYYY-MM or YYYY")


def _dose(form: dict) -> dict:
    raw = (form.get("dose_amount") or "").strip()
    amount = None
    if raw:
        try:
            amount = float(raw)
        except ValueError:
            raise UserError("the dose amount isn't a number") from None
        if not (amount >= 0 and amount < 1e9):
            raise UserError("the dose amount isn't a number")
        amount = int(amount) if amount.is_integer() else amount
    choice = (form.get("frequency") or "").strip().casefold()
    if choice not in FREQUENCIES:
        raise UserError("pick a frequency from the list")
    freq = FREQUENCIES[choice]
    note = _text(form, "frequency_text")
    if freq is not None:
        freq = dict(freq, **({"text": note} if note else {}))
    elif note:
        raise UserError("pick a frequency from the list, then add the note")
    return {"dose_amount": amount, "dose_unit": _text(form, "dose_unit"), "frequency": freq}


def _dose_typed(dose: dict) -> list[str | None]:
    """The free text a dose carries: its unit and the frequency note."""
    return [dose["dose_unit"], (dose["frequency"] or {}).get("text")]


def _refuse_identifiers(root: Path, typed: list[str | None]) -> None:
    """Refuse a form whose typed text holds a known identifier or the shape of one, before anything is written."""
    from diagnoser.scrub import Scrubber

    scrub = Scrubber.from_identities(root / "private" / "identities.json")
    left = dict.fromkeys(kind for t in typed if t for kind in scrub.survivors(t, free_text=True))
    if left:
        raise UserError(f"an identifier is in what you typed ({', '.join(left)}); remove it, then save")


def _ingredients(form: dict, name: str) -> list[str]:
    raw = str(form.get("ingredients") or "")
    parts = [" ".join(p.split())[:_MAX] for p in re.split(r"[,\n;]", raw)]
    parts = [p for p in parts if p]
    return parts or [name]


def new_item(root: Path, profile: str, form: dict, own_alias: str | None = None) -> tuple[dict, list[str | None]]:
    """The `regimen_item_added` event of an add form, and the text typed in it (for `_refuse_identifiers`).

    A name that is a saved phone alias is refused: the person said that the phone means another item by it. `own_alias` is the alias the caller is about to point at the new item."""
    from diagnoser import phone

    name = _text(form, "name", "give the item a name")
    if phone.fold(name) != own_alias and phone._Items(root).alias(profile, name):
        raise UserError("the phone already uses that name for another medicine; change or remove it on the Phone queue page first")
    kind = form.get("item_kind")
    if kind not in regimen.KINDS:
        raise UserError("pick what kind of item it is")
    ingredients, form_route = _ingredients(form, name), _text(form, "form_route")
    ev = events.new(regimen.ADDED, item_id=f"it-{secrets.token_hex(8)}", name=name, item_kind=kind, ingredients=ingredients, form_route=form_route)
    return ev, [name, *ingredients, form_route]


def _write(root: Path, log: regimen.Log, profile: str, machine: str, evs: list[dict], after: tuple[dict, ...] = ()) -> None:
    """Check each event against the log (in order), then append them all, then `after` (non-log events, such as an answer).
    The log events share a `save_id`: they are one save, which the red flags read as a whole (`issues.replay`). One that
    already has an id keeps it: the rest of a save that was cut short."""
    trial = log.copy()
    for ev in evs:
        try:
            trial.check(profile, ev)
        except regimen.Skip as exc:
            raise UserError(str(exc)) from None
        trial.apply(profile, ev)
    save_id = f"sv-{secrets.token_hex(8)}"
    for ev in evs:
        ev.setdefault("save_id", save_id)
    batch = [*evs, *after]
    for ev, ts in zip(batch, _stamps(root, profile, len(batch)), strict=False):
        ev["ts"] = ts
        if ev["kind"] in (regimen.CHANGED, regimen.STOPPED):
            ev["local_date"] = local_day(ts)  # so that every computer reads it as saved on the same day (`regimen.no_later`)
        events.append(root, profile, machine, ev)


def _ranges(form: dict) -> list[dict]:
    """The planned ranges a form gives (`plan_from_<n>`, `plan_to_<n>`; the filled rows, in date order), as
    `regimen_planned` stores them. An empty list when none is filled."""
    rows = sorted({int(m[1]) for k, v in form.items() if (m := _RANGE_KEY.fullmatch(k)) and isinstance(v, str) and v.strip()})
    if len(rows) > regimen.MAX_RANGES:
        raise UserError(f"give at most {regimen.MAX_RANGES} planned ranges")
    out = []
    for n in rows:
        pair = [normalize_compact_date(str(form.get(f"plan_{end}_{n}") or "")) for end in ("from", "to")]
        if not all(pair):
            raise UserError("give each planned range its first and its last day")
        for v in pair:
            try:
                regimen.check_date(v, "day")
            except regimen.Skip:
                raise UserError("type each planned day as YYYY-MM-DD") from None
        out.append({"from": pair[0], "to": pair[1]})
    out.sort(key=lambda r: (r["from"], r["to"]))
    try:
        regimen.check_ranges(out)
    except regimen.Skip as exc:
        raise UserError(str(exc)) from None
    return out


def _stop_events(form: dict, start: dict) -> tuple[list[dict], list[str | None]]:
    """The stop that a form gives along with the start (none when its date is empty: still taken), and the text typed
    in it. Saved with the start, so the item never counts as still being taken in between."""
    reason, side_effect = _text(form, "stop_reason"), form.get("side_effect") == "yes"
    if form.get("stop_unknown") == "yes":  # taken before, and they don't know until when
        ev = events.new(regimen.STOPPED, item_id=start["item_id"], date=None, precision="unknown", stop_reason=reason, side_effect=side_effect)
        return [ev], [reason]
    if not resolve_date_form(form, "stop_date"):
        if reason or side_effect:
            raise UserError("you said why it stopped but not when; give the stop date too (a month or a year is enough)")
        return [], []
    day, precision = _date(form, "stop_date", "today")
    if regimen.bounds(day, precision)[1] < regimen.bounds(start.get("date"), start["precision"])[0]:
        raise UserError("the stop date is before the start")
    ev = events.new(regimen.STOPPED, item_id=start["item_id"], date=day, precision=precision, stop_reason=reason, side_effect=side_effect)
    return [ev], [reason]


def shown_again(root: Path, form: dict) -> dict:
    """A refused form as the page may fill it in again: nothing of it when any of it holds an identifier."""
    try:
        _refuse_identifiers(root, [v for k, v in form.items() if isinstance(v, str) and k not in ("action", "item_id")])
    except (UserError, OSError):
        return {}
    return form


def _taking_now(form: dict) -> dict:
    """The add form with its answer to "Are you taking this now?" checked against the rest. A form without the question
    (sent by an older page) is read as it was."""
    now = form.get("taking_now")
    gave_stop = resolve_date_form(form, "stop_date") or _text(form, "stop_reason") or form.get("side_effect") == "yes"
    if now == "yes" and gave_stop:
        raise UserError("you said you take it now, but also when or why you stopped; change one of the two")
    if now == "no" and (gave_stop or resolve_date_form(form, "date")):
        raise UserError("you said you haven't started it, but gave a start or a stop; change one of the two")
    if now not in (None, "yes", "past", "no"):
        raise UserError("say whether you are taking it now")
    today = date.today().isoformat()
    stopped = resolve_date_form(form, "stop_date") and regimen.bounds(*_date(form, "stop_date", "today"))[1] < today
    if now in ("past", "no") and not stopped and any(r["from"] <= today <= r["to"] for r in _ranges(form)):
        raise UserError("you said you don't take it now, but the planned dates include today; change one of the two")
    if now == "past" and not resolve_date_form(form, "stop_date"):
        return form | {"stop_unknown": "yes"}
    return form


def _add_events(root: Path, profile: str, form: dict) -> tuple[list[dict], list[str | None]]:
    """An add form's events (the item; its start when a date, dose, planned range or stop is given; its planned
    ranges; its stop), and the text typed in it. With planned ranges and no start date, it starts on the first
    planned day; with only a stop, its start is unknown."""
    added, typed = new_item(root, profile, form)
    evs = [added]
    dose, ranges = _dose(form), _ranges(form)
    now = form.get("taking_now")
    if now == "no" and not ranges:
        if any(v is not None for v in dose.values()) or _text(form, "reason"):
            raise UserError("a dose is saved with its start; add it without one, or give the dates you plan to take it")
        return evs, typed
    stopping = now in ("yes", "past") or resolve_date_form(form, "stop_date") or _text(form, "stop_reason") or form.get("side_effect") == "yes"
    if resolve_date_form(form, "date") or any(v is not None for v in dose.values()) or ranges or stopping:
        day, precision = _date(form, "date", "unknown", ahead=ranges[0]["from"] if ranges else None)
        if precision == "unknown" and ranges:
            day, precision = ranges[0]["from"], "day"
        reason = _text(form, "reason")
        evs.append(events.new(regimen.STARTED, item_id=added["item_id"], date=day, precision=precision, reason=reason, source="self", **dose))
        typed += [reason, *_dose_typed(dose)]
        stop, why = _stop_events(form, evs[-1])
        if ranges:
            evs.append(events.new(regimen.PLANNED, item_id=added["item_id"], ranges=ranges))
        evs += stop
        typed += why
    return evs, typed


def _write_answer(root: Path, log: regimen.Log, profile: str, machine: str, key: str, action: str, evs: list[dict]) -> None:
    """Write the log events that answer `key`, then the answer, as one checked batch.

    Each event is its own append, so a failure can leave only some of them: the ones already written for this key
    name the item, and the retry adds the rest to it. What the owner has logged on the item since stands: then only
    the answer is left to write. A retry whose fields differ from what the first try wrote is refused, as a paper's
    medicine line refuses one: the first try's dose and dates would stand while the page said the new ones were saved.
    An entry taken back on the page since doesn't count as written (`paper_medicines._standing`)."""
    from diagnoser import paper_medicines, reconcile
    from diagnoser.phone import fold

    written = [ev for _, ev in events.read(root, regimen.EVENT_KINDS, profile)]
    done = paper_medicines._standing([ev for ev in written if ev.get("reconciles") == key], log)
    item_id = (done or evs)[0]["item_id"]
    if done:
        begun = log.items[item_id]["name_entered"] if item_id in log.items else "another medicine"
        new = evs[0]["kind"] == regimen.ADDED
        same = fold(evs[0]["name"]) == fold(begun) and any(ev["kind"] == regimen.ADDED for ev in done) if new else evs[0]["item_id"] == item_id
        if not same:
            raise UserError(f"an earlier try at this question already went to {begun}; send it again for that item, "
                            "or dismiss the question and log the rest with the forms above")
        first = {ev["kind"]: ev for ev in done}
        if any(ev["kind"] in first and _said_in(ev) != _said_in(first[ev["kind"]]) for ev in evs):
            raise UserError(f"an earlier try at this question was cut short after it saved part of it on {begun}, with what that form said then; "
                            f"look at {begun} on the list, correct it with the forms above if it needs it, then dismiss the question")
        last = [ev for ev in written if ev.get("item_id") == item_id][-1]
        kinds = {regimen.ADDED, *(ev["kind"] for ev in done)}
        evs = [ev | {"item_id": item_id} for ev in evs if ev["kind"] not in kinds] if last in done else []
    for ev in evs:
        ev["reconciles"] = key  # the replay ignores it; a retry finds the item by it
        if done and done[-1].get("save_id"):
            ev["save_id"] = done[-1]["save_id"]
    _write(root, log, profile, machine, evs, after=(events.new(reconcile.ANSWERED, key=key, action=action, item_id=item_id),))


_OWN_FIELDS = ("id", "ts", "save_id", "reconciles", "item_id", "local_date", "name")


def _said_in(ev: dict) -> dict:
    """What a form said in one entry, less what each save makes up for itself; a name as the phone matches it."""
    from diagnoser.phone import fold

    return {k: v for k, v in ev.items() if k not in _OWN_FIELDS} | ({"name": fold(ev["name"])} if "name" in ev else {})


def _open_flags(root: Path, profile: str) -> set[str]:
    """The keys of the profile's red flags that wait for an acknowledgement."""
    from diagnoser import issues

    return {h["key"] for h in issues.load(root, profile).open_hits(profile)}


# The saves that can raise a red flag: a start, or a change of the days an item was taken. `<key>_flag` is the message then.
FLAGGED = ("med_added", "med_added_name", "med_started", "med_start_corrected", "med_start_corrected_planned", "med_start_corrected_past", "med_planned", "med_plan_cleared",
           "med_renamed", "med_name_fixed", "med_name_fix_undone", "med_stop_undone", "med_entry_undone", "rec_confirmed", "paper_added",
           "phone_mapped", "phone_mapped_once", "phone_added")
_MAY_FLAG = ("add", "start", "fix_start", "plan", "rename", "undo_rename", "undo_stop", "take_back", "reconcile_confirm")


def say_flag(root: Path, profile: str, save: Callable[[], str]) -> str:
    """Run a save and return its message key, or its `_flag` one when it raised a red flag."""
    before = _open_flags(root, profile)
    msg = save()
    return f"{msg}_flag" if msg in FLAGGED and _open_flags(root, profile) - before else msg


def act(root: Path, profile: str, form: dict, machine: str, cache_db: Path | None = None) -> str:
    """Apply one form post; returns the message key. Raises UserError with a reason the page shows."""
    with events.WRITE:
        if form.get("action") not in _MAY_FLAG:
            return _act(root, profile, form, machine, cache_db)
        return say_flag(root, profile, lambda: _act(root, profile, form, machine, cache_db))


def _act(root: Path, profile: str, form: dict, machine: str, cache_db: Path | None) -> str:
    log = load(root, profile)
    action = form.get("action")
    if action == "papers_leave":
        from diagnoser import paper_medicines

        shown = {tuple(x.split(":", 1)) for x in str(form.get("lines") or "").split()}
        return paper_medicines.leave_all(cache_db, root, profile, machine, shown)
    if action in ("reconcile_dismiss", "reconcile_confirm"):
        if log.files_skipped:  # the question may be answered, or the medicine added, in an entry that can't be seen
            raise UserError(f"{events.files_said(log.files_skipped)} just now, so this may be answered already; "
                            "reload the page in a moment, then try again")
        return _reconcile(root, profile, form, machine, log, cache_db)
    if action in ("units_iu_same", "units_iu_undo"):
        return _units_iu(root, profile, form, machine, cache_db)
    if action == "add":
        form = _taking_now(form)
        evs, typed = _add_events(root, profile, form)
        _refuse_identifiers(root, typed)
        if form.get("taking_now") == "yes":
            trial = log.copy()
            for ev in evs:
                trial.apply(profile, ev)
            if trial.state(evs[0]["item_id"], date.today().isoformat())[0] == "planned":
                raise UserError("you said you take it now, but its planned dates leave today out; change one of the two")
            if trial.state(evs[0]["item_id"], date.today().isoformat())[0] == "ended":
                raise UserError("you said you take it now, but its planned dates have ended; change one of the two")
        _write(root, log, profile, machine, evs)
        first = evs[0]
        added = {"item_id": first["item_id"], "profile": profile, "name_entered": first["name"], "former_names": [], "kind": first["item_kind"]}
        return "med_added_name" if name_doubts.doubts(root, profile, {first["item_id"]: added}) else "med_added"
    if action == "name_right":
        return _name_right(root, profile, form, machine, log)
    item_id = str(form.get("item_id") or "")
    if action in ("start", "change", "stop", "undo_stop", "take_back", "plan", "fix_start", "rename", "undo_rename") and item_id not in log.items:
        raise UserError("that item isn't on this profile's log")
    if action == "rename":
        return _rename(root, profile, form, machine, log, log.items[item_id])
    if action == "undo_rename":
        return _undo_rename(root, profile, form, machine, log, log.items[item_id])
    if action == "fix_start":
        past = form.get("past") == "yes"
        if past and item_id in log.open:
            raise UserError("that item was started again since the page was shown; reload the page, then correct the date")
        if not past and item_id not in log.open:
            raise UserError("that item isn't being taken; start it first, or correct its last start under Past medications")
        course = log.course(item_id, past)
        plan = log.plans.get(course[0]["course"], ()) if course else ()
        day, precision = _date(form, "date", "unknown", ahead=plan[0][0] if plan else None)
        ev = events.new(regimen.START_CORRECTED, item_id=item_id, date=day, precision=precision, **({"past": True} if past else {}))
        _write(root, log, profile, machine, [ev])
        log.apply(profile, ev)
        shown = log.state(item_id, date.today().isoformat())[1]
        if shown is None:  # a past course: the history shows its first piece
            shown = next((p for p in log.effective() if p["course"] == course[0]["course"]), None)
        # with planned dates the page may show a planned first day in place of the start just saved: say so
        if shown and not shown.get("start_unsaid") and shown["start_date"] != day and shown["start_date"] in {first for first, _ in plan}:
            return "med_start_corrected_past" if past else "med_start_corrected_planned"
        return "med_start_corrected"
    if action == "plan":
        if item_id not in log.open:
            raise UserError("that item isn't being taken; start it, with its planned dates, first")
        ranges = _ranges(form)
        _write(root, log, profile, machine, [events.new(regimen.PLANNED, item_id=item_id, ranges=ranges)])
        return "med_planned" if ranges else "med_plan_cleared"
    if action == "start":
        day, precision = _date(form, "date", "unknown")
        dose, reason = _dose(form), _text(form, "reason")
        _refuse_identifiers(root, [reason, *_dose_typed(dose)])
        ev = events.new(regimen.STARTED, item_id=item_id, date=day, precision=precision, reason=reason, source="self", **dose)
        _write(root, log, profile, machine, [ev])
        return "med_started"
    if action == "change":
        day, precision = _date(form, "date", "unknown")  # never the day it was typed in, which the brief would print as "since"
        dose = _dose(form)
        if all(v is None for v in dose.values()):
            raise UserError("give the new dose")
        notes = _text(form, "notes")
        _refuse_identifiers(root, [notes, *_dose_typed(dose)])
        ev = events.new(regimen.CHANGED, item_id=item_id, date=day, precision=precision, notes=notes, **dose)
        _write(root, log, profile, machine, [ev])
        return "med_changed"
    if action == "stop":
        day, precision = _date(form, "date", "today")
        stop_reason = _text(form, "stop_reason")
        _refuse_identifiers(root, [stop_reason])
        side_effect = form.get("side_effect") == "yes"
        if not side_effect and _cancels_plan(log, item_id, day, precision):
            if (day, precision) != (date.today().isoformat(), "day"):  # a date the person typed would be lost, so it isn't saved
                raise UserError(f"this medicine's first planned day is {day_words(log.open[item_id]['start_date'])}, so a stop dated before it "
                                "can't keep its own date: it is saved without one, as a plan stopped before it began. "
                                "To stop it that way, leave the date as today's and save again")
            day, precision = None, "unknown"  # the day it was saved (`local_date`) says that it came before the first planned day
        ev = events.new(regimen.STOPPED, item_id=item_id, date=day, precision=precision,
                        stop_reason=stop_reason, side_effect=side_effect)
        _write(root, log, profile, machine, [ev])
        return "med_stopped"
    if action == "undo_stop":
        _write(root, log, profile, machine, [events.new(regimen.STOP_UNDONE, item_id=item_id, stop_id=str(form.get("stop_id") or ""))])
        return "med_stop_undone"
    if action == "take_back":
        _write(root, log, profile, machine, _taken_back(log, item_id, str(form.get("entry_id") or ""), str(form.get("newest") or "")))
        return "med_entry_undone"
    if action == "confirm":
        today = date.today().isoformat()
        try:
            seen = page_model(root, profile, today, cache_db)
        except sqlite3.DatabaseError:  # damaged: the list itself is in the saved entries
            seen = page_model(root, profile, today)
        if seen["files_skipped"]:
            raise UserError(f"{seen['files_said']} just now, so the list may lack something and can't be confirmed; "
                            "reload the page in a moment, then confirm it")
        now = seen["current"]  # a confirmation is saved only about the list the owner saw
        if set(form.get("shown", [])) != {c["shown"] for c in now}:
            raise UserError("the list isn't the one the page you confirmed from showed; check the list, then confirm it again")
        if not now and (why := _not_empty_yet(seen["from_papers"], seen["unsure"], seen["unlisted"])):
            raise UserError(why)
        ticked = sorted({c["item"]["item_id"] for c in now} & set(form.get("items", [])))
        ev = events.new(regimen.CONFIRMED, date=today, items=ticked)
        _write(root, log, profile, machine, [ev])
        return "med_confirmed"
    raise UserError("unknown action")


def _cancels_plan(log: regimen.Log, item_id: str, day: str | None, precision: str) -> bool:
    """Whether a stop dated before the item's start cancels a plan that never began: the start is the first planned day, as the add
    form saves it when no start date is given, and nothing was entered on the course since. The log refuses a stop dated before its
    start, on every version, so such a stop is saved undated: its saving day (`regimen.no_later`) tells that no planned day was reached.
    """
    current, course = log.open.get(item_id), log.course(item_id)
    plan = log.plans.get(current["course"], ()) if current else ()
    return bool(plan) and len(course) == 1 and current["start_precision"] == "day" and current["start_date"] == plan[0][0] \
        and regimen.bounds(day, precision)[1] < current["start_date"]


WHICH = {"same": "The same medicine: misspelled, or written another way", "wrong": "The wrong medicine was entered"}


def _new_name(root: Path, profile: str, form: dict, log: regimen.Log, item: dict) -> str:
    """The corrected name, refused when it is the name already, another item's, or one the phone uses for another medicine."""
    from diagnoser import phone

    name = _text(form, "name", "give the item a name")
    if item["profile"] != profile:
        raise UserError("that item isn't on this profile's log")
    if name == item["name_entered"]:
        raise UserError("that is already its name")
    if any(phone.fold(o["name_entered"]) == phone.fold(name) for o in log.items.values() if o["profile"] == profile and o is not item):
        raise UserError("another item on the list already has that name")
    alias = phone._Items(root).alias(profile, name)
    if alias and alias != item["item_id"]:
        raise UserError("the phone already uses that name for another medicine; change or remove it on the Phone queue page first")
    _refuse_identifiers(root, [name])
    return name


def _which(form: dict) -> str:
    which = str(form.get("which") or "")
    if which not in WHICH:
        raise UserError("say which it is: the same medicine written another way, or the wrong medicine entered")
    return which


def _rename(root: Path, profile: str, form: dict, machine: str, log: regimen.Log, item: dict) -> str:
    """Correct an item's name. For the same medicine, an item with no ingredients of its own, or only its name, takes the new
    name as its ingredient, so lookups ask for the corrected one; listed ingredients stay as they are. For the wrong medicine,
    only after the check before saving (`rename_check`), unchanged since it was shown."""
    from diagnoser import phone

    name = _new_name(root, profile, form, log, item)
    which = _which(form)
    if which == "wrong":
        if form.get("confirmed") != "yes" or str(form.get("seen") or "") != rename_check(root, profile, item["item_id"], name)["seen"]:
            raise UserError("the list or its warnings changed since the check was shown; correct the name again to see it as it is now")
        _write(root, log, profile, machine, [events.new(regimen.RENAMED, item_id=item["item_id"], name=name, ingredients=[name], wrong_medicine=True)])
        return "med_name_fixed"
    own = [phone.fold(i["name"]) for i in item["rxcui_ingredients"]] in ([], [phone.fold(item["name_entered"])])
    _write(root, log, profile, machine, [events.new(regimen.RENAMED, item_id=item["item_id"], name=name, **({"ingredients": [name]} if own else {}))])
    return "med_renamed"


def _name_right(root: Path, profile: str, form: dict, machine: str, log: regimen.Log) -> str:
    """"The name is right": that name isn't asked about again on this profile (`name_doubts`)."""
    item = log.items.get(str(form.get("item_id") or ""))
    if item is None or item["profile"] != profile:
        raise UserError("that item isn't on this profile's log")
    if str(form.get("name") or "") != item["name_entered"]:
        raise UserError("its name was changed since the page was shown; reload the page to see the question as it is now")
    events.append(root, profile, machine, events.new(name_doubts.KEPT, item_id=item["item_id"], name=item["name_entered"]))
    return "med_name_kept"


def last_fix(item: dict) -> dict | None:
    """The item's last correction when it was a wrong-medicine fix not taken back: the one that can be taken back."""
    last = item["renames"][-1] if item.get("renames") else None
    return last if last and last.get("wrong") and not last.get("undone") else None


def _undo_rename(root: Path, profile: str, form: dict, machine: str, log: regimen.Log, item: dict) -> str:
    """Take back the item's last wrong-medicine fix: it has the names it had before. The event names the old name too, so an
    older version reads it as one more correction and keeps both names counting."""
    from diagnoser import phone

    fix = last_fix(item)
    if item["profile"] != profile or not fix or fix["id"] != str(form.get("rename_id") or ""):
        raise UserError("that correction can't be taken back now; reload the page to see the list as it is")
    before = log.name_fixes[fix["id"]]
    if any(phone.fold(o["name_entered"]) == phone.fold(before["name_entered"]) for o in log.items.values()
           if o["profile"] == profile and o is not item):
        raise UserError("another item on the list has the earlier name now, so the correction can't be taken back")
    alias = phone._Items(root).alias(profile, before["name_entered"])
    if alias and alias != item["item_id"]:
        raise UserError("the phone uses the earlier name for another medicine now; change or remove it on the Phone queue page first")
    ingredients = [i["name"] for i in before["rxcui_ingredients"]] or None
    _write(root, log, profile, machine, [events.new(regimen.RENAMED, item_id=item["item_id"], name=before["name_entered"],
                                                    ingredients=ingredients, undoes=fix["id"])])
    return "med_name_fix_undone"


def rename_check(root: Path, profile: str, item_id: str, name: str) -> dict:
    """What saving `name` as a wrong-medicine fix changes, for the page to show before it is saved: the old and new name and
    ingredients, the open warnings (red flags) that came from the old name and stop and those the new name raises, and the
    same for the accepted signals that mark lab charts. `seen` sums it up, so a save from a check that no longer holds is
    refused."""
    import hashlib
    import json

    from diagnoser import issues, rxnorm, safety_rules

    log = load(root, profile)
    item = log.items[item_id]
    ev = events.new(regimen.RENAMED, item_id=item_id, name=name, ingredients=[name], wrong_medicine=True)
    evs, _ = events.read_counted(root, issues.REPLAY_KINDS, profile)
    banners = lambda book: {h["key"]: h.get("banner") or h["rule_id"] for h in book.open_hits(profile)}  # noqa: E731
    now, then = banners(issues.replay(evs)), banners(issues.replay([*evs, (profile, ev)]))
    after = log.copy()
    after.apply(profile, ev)
    rules = safety_rules.decisions_now(root, profile).signals

    def marks(it: dict) -> dict[str, str]:
        rows = [{"name": i["name"], "aka": i.get("aka", []),
                 "rxcui": next((x for n in (i["name"], *i.get("aka", ())) if (x := rxnorm._one(root, n))), None)}
                for i in it["rxcui_ingredients"] or [{"name": it["name_entered"]}]]
        return {h["signal_id"]: h["effect"] for h in safety_rules.signal_hits([{"item_id": item_id, "ingredients": rows}], rules)}

    was, will = marks(item), marks(after.items[item_id])
    out = {
        "item_id": item_id, "old": item["name_entered"], "new": name,
        "old_names": [n for n in dict.fromkeys([item["name_entered"], *item["former_names"], *(i["name"] for i in item["rxcui_ingredients"])])],
        "flags_stop": sorted(v for k, v in now.items() if k not in then), "flags_start": sorted(v for k, v in then.items() if k not in now),
        "marks_stop": sorted(v for k, v in was.items() if k not in will), "marks_start": sorted(v for k, v in will.items() if k not in was),
    }
    out["seen"] = hashlib.sha256(json.dumps(out, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    return out


def _reconcile(root: Path, profile: str, form: dict, machine: str, log: regimen.Log, cache_db: Path | None) -> str:
    from diagnoser import reconcile

    key = str(form.get("key") or "")
    row = next((r for r in reconcile.open_rows(cache_db, root, profile) if r["key"] == key), None)
    action = form["action"]
    if row is None:
        if action == "reconcile_confirm" and any(ev.get("key") == key and ev.get("action") == "confirm"
                                                  for _, ev in events.read(root, (reconcile.ANSWERED,), profile)):
            return "rec_confirmed"  # the same form sent twice: saved the first time, nothing more is written
        raise UserError("that question is no longer open; reload the page")
    if (form.get("row_key") or None) != row["row_key"]:  # rebuilt since the page was shown: another mention has its key
        raise UserError("that question is no longer open; reload the page")
    if action == "reconcile_dismiss":
        reason = _text(form, "reason", "give a reason to dismiss it")
        _refuse_identifiers(root, [reason])
        reconcile.answer(root, profile, machine, key, "dismiss", reason=reason, ts=_stamps(root, profile, 1)[0], row_key=row["row_key"])
        return "rec_dismissed"
    if row["kind"] != "proposed":
        raise UserError("only an agent's proposal can be confirmed; answer the others with their own forms")
    return _confirm(root, profile, form, machine, log, key)


def _units_iu(root: Path, profile: str, form: dict, machine: str, cache_db: Path | None) -> str:
    """Name an ingredient for which units and IU are the same, from a dose question that differs by them alone; or undo
    a naming from the page's list."""
    from diagnoser import reconcile
    from diagnoser.rxnorm import fold

    ingredient = " ".join(str(form.get("ingredient") or "").split())
    named = reconcile.units_iu_now(root, profile)
    if form["action"] == "units_iu_undo":
        if fold(ingredient) not in named:
            evs = (ev for _, ev in events.read(root, (reconcile.UNITS_IU,), profile))
            if ingredient and reconcile.units_iu_undone(evs, ingredient):
                return "units_iu_undone"  # the same Undo sent twice: undone the first time, nothing more is written
            raise UserError("that ingredient isn't on the list of names; reload the page")
        name, same, msg = named[fold(ingredient)], False, "units_iu_undone"
    else:
        if fold(ingredient) in named:
            return "units_iu_named"  # the same form sent twice: saved the first time, nothing more is written
        key = str(form.get("key") or "")
        row = next((r for r in reconcile.open_rows(cache_db, root, profile) if r["key"] == key), None)
        if row is None or (form.get("row_key") or None) != row["row_key"]:
            raise UserError("that question is no longer open; reload the page")
        offered = {fold(n): n for n in row.get("units_iu") or []}
        if fold(ingredient) not in offered:
            raise UserError("units and IU can be named the same only from a dose question that differs by them alone, for one of its item's ingredients")
        name, same, msg = offered[fold(ingredient)], True, "units_iu_named"
    reconcile.name_units_iu(root, profile, machine, name, same, ts=_stamps(root, profile, 1, (reconcile.UNITS_IU,))[0])
    return msg


def _confirm(root: Path, profile: str, form: dict, machine: str, log: regimen.Log, key: str) -> str:
    """Write what the owner submitted from a proposal's forms (mode `add` or `start`), then the `confirm` answer."""
    begun = {ev["item_id"] for _, ev in events.read(root, regimen.EVENT_KINDS, profile) if ev.get("reconciles") == key}
    mode = form.get("mode")
    evs, typed = [], []
    if mode == "start":
        item_id = str(form.get("item_id") or "")
        if item_id not in log.items or log.items[item_id]["profile"] != profile:
            raise UserError("pick an item from this profile's log")
        if log.state(item_id, date.today().isoformat())[0] in ("current", "planned") and item_id not in begun:
            raise UserError("that item is already being taken; change its dose or stop it above, or dismiss the proposal")
    elif mode == "add":
        added, typed = new_item(root, profile, form)
        item_id = added["item_id"]
        evs.append(added)
    else:
        raise UserError("unknown action")
    day, precision = _date(form, "date", "unknown")
    dose, reason = _dose(form), _text(form, "reason")
    evs.append(events.new(regimen.STARTED, item_id=item_id, date=day, precision=precision, reason=reason, source="reconciled", **dose))
    typed += [*_dose_typed(dose), reason]
    stop, why = _stop_events(form, evs[-1])
    evs += stop
    typed += why
    _refuse_identifiers(root, typed)
    _write_answer(root, log, profile, machine, key, "confirm", evs)
    return "rec_confirmed"


def prefill(entry: dict) -> dict:
    """A proposal's entry as the confirm forms' starting values (text), for the owner to check and edit."""
    start, stop = entry.get("start") or {}, entry.get("stop") or {}
    amount = entry.get("dose_amount")
    if isinstance(amount, (int, float)) and not isinstance(amount, bool):
        amount = str(int(amount) if float(amount).is_integer() else amount)
    else:
        amount = ""
    return {
        "name": entry.get("name") or "", "item_kind": entry.get("item_kind") or "",
        "ingredients": "\n".join(i for i in entry.get("ingredients") or [] if isinstance(i, str)),
        "dose_amount": amount, "dose_unit": entry.get("dose_unit") or "",
        "date": start.get("date") or "", "stop_date": stop.get("date") or "", "doc_id": entry.get("doc_id") or "",
    }


def _dose_text(p: dict) -> str:
    import json

    parts = []
    if p.get("dose_amount") is not None:
        parts.append(regimen.number_text(p["dose_amount"]))
    if p.get("dose_unit"):
        parts.append(p["dose_unit"])
    freq = p.get("frequency")
    if freq:
        f = json.loads(freq) if isinstance(freq, str) else freq
        label = _often(f)
        parts.append(", ".join(x for x in (label, "" if str(f.get("text") or "").casefold() == label else f.get("text")) if x))
    return " ".join(parts) or "dose not given"


def _often(f: dict) -> str:
    """How often, in the words of the form where it has them."""
    timing = {k: v for k, v in f.items() if k != "text"}
    label = next((k for k, v in FREQUENCIES.items() if v and timing == v), "")
    if not label and "per_day" in f:
        label = f"{regimen.number_text(f['per_day'])} times a day"
    elif not label and "every_days" in f:
        label = f"every {regimen.number_text(f['every_days'])} days"
    return label


def _same_dose(a: dict, b: dict) -> bool:
    """Whether two doses say the same, field by field; a frequency's text that only repeats it doesn't count."""
    import json

    def fields(p: dict) -> tuple:
        f = p.get("frequency") or {}
        f = json.loads(f) if isinstance(f, str) else f
        text = " ".join(str(f.get("text") or "").split())
        amount = p.get("dose_amount")
        return (None if amount is None else float(amount), (p.get("dose_unit") or "").casefold(), {k: v for k, v in f.items() if k != "text"},
                "" if text.casefold() == _often(f) else text)

    return fields(a) == fields(b)


def _when(d: str | None, precision: str | None) -> str:
    return d if d else "date unknown"  # "2019" or "2019-03" already shows its precision


def _shown(item_id: str, dose: str, since: str) -> str:
    """What a page showed of an item on the current list, as its confirmation sends it back: any change to it since
    makes the two differ."""
    return f"{item_id} {dose}, since {since}"



def unlisted_said(n: int, listed: int = 0) -> str:
    """Why an empty list isn't offered as "nothing is being taken": the person's papers name medicines it lacks, or, `listed` of
    them, that it has only as planned or stopped."""
    def many(k: int) -> str:
        return f"{k} medicine{'' if k == 1 else 's'} that {'is' if k == 1 else 'are'}"

    listed = min(listed, n)
    said = [f"{many(n - listed)} not on this list yet" if n > listed else "", f"{many(listed)} on this list only as planned or stopped" if listed else ""]
    return "your papers name " + ", and ".join(x for x in said if x)


def _not_empty_yet(from_papers: int, unsure: str, unlisted: str = "") -> str:
    return (f"{unlisted or unlisted_said(from_papers)}. Answer each one on Medications, under Medicines your papers name or Differences to sort out, "
            "then confirm the list" if from_papers else unsure)


def nothing_taken_refused(root: Path, profile: str, cache_db: Path | None) -> str:
    """Why "nothing is being taken" can't be saved for this person now, in the page's words, or "": for what the phone sent."""
    try:
        seen = page_model(root, profile, cache_db=cache_db)
    except sqlite3.DatabaseError:  # damaged, so `papers_unsure` says it
        seen = {"from_papers": 0, "unlisted": ""}
    return _not_empty_yet(seen["from_papers"], papers_unsure(root, profile, cache_db), seen["unlisted"])


UNSURE = ("the app can't tell yet whether your papers name a medicine that isn't on this list. Press Update database on Setup, "
          "then confirm the list")


def papers_unsure(root: Path, profile: str, cache_db: Path | None) -> str:
    """Why an empty list can't be called empty yet, or "": the papers are known from the database alone, so with none, a damaged
    one, one of another version, or papers checked since it was made, a medicine they name would go unsaid."""
    from diagnoser import brief, evidence, versioning
    from diagnoser.trends import open_cache

    try:
        conn = open_cache(cache_db) if cache_db else None
        if conn is None:
            return UNSURE
        try:
            if skew := versioning.cache_skew(cache_db, evidence.SCHEMA_VERSION):
                return versioning.cache_refusal(skew) if skew == "newer" else UNSURE
            return UNSURE if brief.papers_behind(conn, root, cache_db, profile) else ""
        finally:
            conn.close()
    except (sqlite3.DatabaseError, OSError):
        return UNSURE


def papers_said(cfg, profile: str, cache_db: Path | None) -> list[str]:
    """What Medications says when no medicine line waits for an answer: what the papers were compared on, and how many papers
    that doesn't cover. It lists the folders, so only that page asks for it."""
    from diagnoser import paper_medicines, papers_left

    root = cfg.data_root
    some = any((root / "verified" / profile).glob("*.json"))
    if not some:
        out = ["None of your papers has been read and checked yet, so nothing could be compared with your list."]
    elif unsure := papers_unsure(root, profile, cache_db):
        out = ["Your papers couldn't all be compared with your list yet. "
               + ("Press Update database on Setup first." if unsure == UNSURE else f"{unsure[0].upper()}{unsure[1:]}.")]
    elif not paper_medicines.compared(cache_db, profile):
        out = ["The papers read and checked so far name no medicine, so nothing could be compared with your list."]
    else:
        out = ["Nothing is waiting: every medicine line in the papers read and checked so far is the same as your list, or answered."]
    left = papers_left.waiting(cfg, profile)
    if not left["known"]:
        return [*out, "Whether other papers still wait to be read isn't known here."]
    def rest(n: int) -> str:
        return f", so this doesn't cover {'it' if n == 1 else 'them'}." if some else "."

    if n := left["unread"] + left["unchecked"]:
        out.append(f"{n} {'other ' if some else ''}paper{' still waits' if n == 1 else 's still wait'} to be read and checked{rest(n)}")
    if n := left["unsorted"] + left["new_files"]:
        out.append(f"{n} file{'' if n == 1 else 's'} in your folders {'is' if n == 1 else 'are'} new, changed or waiting for an answer from you{rest(n)}")
    if left["unreachable"]:
        out.append("A papers folder, or part of it, couldn't be opened, so more papers may be waiting.")
    return out


def page_model(root: Path, profile: str, today: str | None = None, cache_db: Path | None = None) -> dict:
    from diagnoser import paper_medicines, reconcile
    from diagnoser.rxnorm import fold

    log = load(root, profile)
    today = today or date.today().isoformat()
    items = {k: v for k, v in log.items.items() if v["profile"] == profile}
    # open courses, and one stopped from a day after today (logged before such a date was refused): `Log.state`
    by_name = sorted((k for k in items if k in log.open or log.state(k, today)[0]), key=lambda k: (items[k]["name_entered"].casefold(), k))
    states = {k: log.state(k, today) for k in by_name}
    current, planned, ended = [], [], {}
    for item_id, (state, piece) in states.items():
        plan = _plan(log, item_id)
        course = log.course(item_id)
        course_start = (course[0]["start_date"] or "") if course else ""
        if state == "current":
            since, dose = _when(*regimen.said_start(piece)), _dose_text(piece)
            current.append({"item": items[item_id], "since": since, "taking_since": _taking_since(log, item_id, piece), "dose": dose, "shown": _shown(item_id, dose, since),
                            "until": regimen.planned_last_day(piece), "plan": plan, "waits": log.waits(item_id, today), "course_start": course_start})
        elif state == "planned":
            planned.append({"item": items[item_id], "next": piece and piece["start_date"], "dose": _dose_text(piece or log.open.get(item_id) or {}),
                            "plan": plan, "waits": log.waits(item_id, today), "course_start": course_start})
        else:
            ended[item_id] = {"last": plan[-1]["last"], "end": regimen.next_day(plan[-1]["last"]), "plan": plan}
    history = []
    never = log.never_taken(today)  # shown in the history as never taken; it has no piece among `effective`
    never_courses = {p["course"] for p in never}
    newest_first = sorted(_put_right_left_out(log.effective(today)) + never, key=lambda p: regimen.bounds(p["start_date"], p["start_precision"])[0], reverse=True)
    for p in newest_first:
        if p["item_id"] not in items:
            continue
        history.append({
            "name": items[p["item_id"]]["name_entered"], "dose": _dose_text(p),
            "start": _when(*regimen.said_start(p)),
            "stop": ("before the first planned day" if p["course"] in never_courses and p["stop_precision"] == "unknown"
                     else _when(p["stop_date"], p["stop_precision"]) if p["stop_precision"] else None),
            "stop_reason": p["stop_reason"], "side_effect": bool(p["stopped_for_side_effect"]),
            "planned": regimen.planned_last_day(p) is not None, "never_taken": p["course"] in never_courses,
        })
    with_periods = {p["item_id"] for p in log.periods}
    not_started = sorted((v for k, v in items.items() if k not in with_periods and k not in log.withdrawn), key=lambda v: v["name_entered"].casefold())
    withdrawn = sorted((v for k, v in items.items() if k in log.withdrawn), key=lambda v: v["name_entered"].casefold())
    stopped = sorted((v for k, v in items.items() if k in with_periods and (k not in states or k in ended)),
                     key=lambda v: v["name_entered"].casefold())
    # What Past medications offers to correct: the first start of each item's last course (one whose plan has ended is still open).
    past_starts = {}
    for v in stopped:
        k = v["item_id"]
        course = log.course(k, past=k not in log.open)
        past_starts[k] = {"start": course[0]["start_date"] or "", "past": k not in log.open}
    taken = {p["item_id"] for p in log.periods if p["course"] not in never_courses}
    named = paper_medicines.papers(cache_db, root, profile, log, today)
    confirmed = log.confirmed.get(profile)
    age = (date.fromisoformat(today) - date.fromisoformat(confirmed["date"])).days if confirmed else None
    open_rows = reconcile.open_rows(cache_db, root, profile)
    # One answer closes a name's question for good, but each paper's line waits for its own answer, so the lines count too.
    # A line answered "I haven't started it yet" waits under its own heading and isn't one still to answer.
    waiting = {fold(x.name): x.name for p in named for x in p.to_answer}
    kinds = [r["kind"] for r in open_rows]
    from_papers = max(len(waiting), kinds.count("unlogged_mention")) + kinds.count("proposed")
    # With nothing taken now, a line about a medicine that the list has as planned or stopped isn't one that it lacks.
    on_log = {k: items[k] for k in items if k in with_periods}
    known = paper_medicines._known_names(named)
    listed = 0 if current else sum(1 for n in waiting.values() if paper_medicines._namesakes(n, on_log, known))
    return {
        "from_papers": from_papers, "unlisted": unlisted_said(from_papers, listed),
        "unsure": "" if current else papers_unsure(root, profile, cache_db),
        "current": current, "planned": planned, "ended": ended, "history": history, "not_started": not_started, "stopped": stopped,
        "withdrawn": withdrawn, "take_back": _can_take_back(log, items),
        "past_starts": past_starts, "never_taken": {p["item_id"] for p in never} - taken,
        "confirmed": confirmed, "confirmed_age": age, "stale": age is None or age > STALE_DAYS,
        "twins": _phone_twins(root, profile, items, log),
        "files_skipped": log.files_skipped, "files_said": events.files_said(log.files_skipped),
        "skipped": log.skipped, "kinds": KIND_LABELS, "frequencies": [k for k in FREQUENCIES if k], "today": today,
        # a question about a paper's medicine line is asked on that paper's page, but for the naming of units that only this page has
        "reconcile": [_row(r, items, log, today) for r in open_rows
                      if r["kind"] not in reconcile.MENTION_KINDS or r.get("units_iu")],
        "compared": paper_medicines.compared(cache_db, profile),
        "papers": [p for p in named if p.to_answer], "papers_settled": [p for p in named if not p.waiting],
        "papers_not_started": [p for p in named if p.waiting and not p.to_answer],
        "units_iu": sorted(reconcile.units_iu_now(root, profile).values(), key=str.casefold),
        "undo_stops": {stop: {"item_id": k, "name": items[k]["name_entered"]} for k, stop in log.stops.items() if k in items},
        "typed": {},  # what a refused add form held
        "startable": not_started + stopped + withdrawn, "plan_blank_rows": PLAN_BLANK_ROWS,
        "last_fix": last_fix, "which": WHICH,
        "name_doubts": list(name_doubts.doubts(root, profile, items, named).values()),
    }


# what each kind of twin is called, and the entries on the page that settle it; taking one of the twins back always does
_TWIN_CHANGES = {
    regimen.STARTED: ("a start", (regimen.STOPPED,), "stop one of them"),
    regimen.CHANGED: ("a dose change", (regimen.CHANGED, regimen.STOPPED), "change the dose of one of them or stop it"),
    regimen.STOPPED: ("a stop", (regimen.STARTED,), "start one of them again"),
}


def _phone_twins(root: Path, profile: str, items: dict, log: regimen.Log) -> list[dict]:
    """Phone answers logged against two items: each machine imported the answer before Drive synced and the owner
    mapped its two copies differently, so `events.once_per_answer` keeps both. Which is right is the owner's; a
    flag goes once an entry that undoes one of the twins is made here (not just any: an everyday dose change may
    have been entered before the other machine's copy synced)."""
    evs = [ev for _, ev in events.read(root, regimen.EVENT_KINDS, profile)]
    answers: dict[tuple[str, str], list[dict]] = {}
    for ev in evs:
        if ev.get("via") == "phone" and ev.get("response_id") and ev.get("kind") in _TWIN_CHANGES and ev.get("item_id") in items:
            answers.setdefault((str(ev["response_id"]), ev["kind"]), []).append(ev)
    out = []
    for (_rid, kind), twins in answers.items():
        what, settles, how = _TWIN_CHANGES[kind]
        ids = {ev["item_id"] for ev in twins}
        last = max(str(ev.get("ts")) for ev in twins)
        if len(ids) > 1 and not any(ev.get("id") in log.undone for ev in twins) and not any(
                ev.get("item_id") in ids and ev.get("via") != "phone" and ev.get("kind") in settles and str(ev.get("ts")) > last for ev in evs):
            out.append({"what": what, "how": how, "names": sorted((items[i]["name_entered"] for i in ids), key=str.casefold)})
    return out


def _taking_since(log: regimen.Log, item_id: str, piece: dict) -> str | None:
    """Since when a medicine taken now has been taken without a break, when that is before its present dose began and the day is
    known, as the brief says it (`brief._since`); a dose put right the same day doesn't count. None otherwise."""
    from diagnoser import brief

    run = [p for p in log.unbroken(item_id, piece) if not brief._never_taken(p)]
    first = regimen.said_start(run[0]) if run else (None, "unknown")
    return first[0] if first[0] and first != regimen.said_start(piece) else None


def _put_right_left_out(pieces: list[dict]) -> list[dict]:
    """The pieces less a dose that was put right the same day (`brief._never_taken`), as the brief leaves it out; a course keeps at
    least one piece, so that none goes missing from the history."""
    from diagnoser import brief

    kept = {p["course"] for p in pieces if not brief._never_taken(p)}
    return [p for p in pieces if not brief._never_taken(p) or p["course"] not in kept]


def _plan(log: regimen.Log, item_id: str) -> list[dict]:
    """The open course's planned ranges, as the page shows them: [{"first", "last"}] (empty without a plan)."""
    return [{"first": a, "last": b} for a, b in log.plan(item_id)]


def _row(r: dict, items: dict, log: regimen.Log, today: str) -> dict:
    from diagnoser import reconcile

    row = r | {"item_name": items.get(r["item_id"] or "", {}).get("name_entered") or r["name_entered"]}
    if r["kind"] == "proposed":
        match = reconcile.match_item(items, r["entry"])
        row |= {"prefill": prefill(r["entry"]), "match": match, "match_name": items[match]["name_entered"] if match else None,
                "match_open": match is not None and log.state(match, today)[0] in ("current", "planned"),
                "match_waits": match is not None and log.waits(match, today)}
    return row
