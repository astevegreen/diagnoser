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
  before" always writes a stop. A name that holds a strength, with the dose
  left empty, is asked about before anything is saved (`AskStrength`);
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
- **correct a name:** the same medicine under another name; its history, start date and links stay, and the earlier name
  still counts for the red flags and for matching the records (`regimen_item_renamed`);
- **confirm:** the current list, as ticked boxes; only ticked items are
  confirmed (an unticked item stays on the log until it is stopped). The page
  sends what it showed of each item (`shown`: the item, dose and start), and
  a list that has changed since is refused;
- **reconcile:** each open row of the reconciliation queue (`reconcile.py`,
  as of the last `rebuild`) is asked as a plain question, one per medicine
  (`medquestions.py`), here and after Verify: update the log with what the
  record says (`reconcile_update`), add the mentioned medication, link the
  mention to a log item, or keep the log as it is (a reason is optional).
  Each answer is a `reconciliation_answered` event; the row leaves the page
  at once and is marked resolved by the next `rebuild`;
- **undo an answer:** beside the message of an answer just given (`undo`): the
  list, its history and the red flags are as if it had never been given;
- **confirm a proposal:** an agent's `regimen propose` row carries the add
  and start forms, filled in from the proposal (name, kind, ingredients,
  dose, start and stop). Nothing is written until the owner submits; what
  they submit, edited or not, is written as the add and start forms write it
  (and a stop when a stop date is given), the start marked
  `source=reconciled`, then the `confirm` answer. When the proposal names an
  item already on the log, the start form on that item comes first, as a
  record's mention offers a link before a new item. A second submit of the
  same form writes nothing;
- **units against IU:** a dose question that differs by units against IU
  alone offers "Units and IU are the same for <ingredient>", one per
  ingredient of the item not yet named. Each is a `reconciliation_units_iu`
  event (reconcile.py); the list of names below the questions has an undo
  for each. A second submit of the same naming writes nothing.

Adding from a mention and confirming a proposal write one batch, the answer
last, each log event carrying `reconciles: <key>`. A retry after a write that
failed part-way finds them and writes only the rest, never a second item: what
the first try wrote stands, whatever the retry's fields say. A retry that names
another item is refused, and says which item the first try went to.

On every form, each typed free-text field (a name, ingredient, form, unit,
frequency note, reason or note) is checked against `private/identities.json`
(`Scrubber.survivors`) before anything is written.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from diagnoser import dosetext, events, regimen
from diagnoser.dates import normalize_compact_date, resolve_date_form
from diagnoser.errors import UserError

class AskStrength(UserError):
    """The name typed on the add form holds a strength and no dose was given: whether that is the dose is the person's to say."""

    def __init__(self, name: str, amount: str, unit: str) -> None:
        self.name, self.amount, self.unit = name, amount, unit
        super().__init__("the name you typed holds a strength; say below whether that is your dose")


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


def _stamps(root: Path, profile: str, n: int, kinds: tuple[str, ...] = regimen.EVENT_KINDS) -> list[str]:
    """n timestamps, each after the profile's last event of these kinds (the regimen's by default) and the one before.

    Events replay by time, then the file's day, machine and line. Two entries
    in the same second from two machines replay by machine name, not by when
    they were made, and the other machine's clock may run ahead of ours. Moving
    a stamp a second past the last one keeps them in the order made.
    """
    # an answer taken back counts too: what is logged after it comes after it (`events.standing`)
    last = max((str(ev.get("ts", "")) for _, ev in events.read(root, (*kinds, events.UNDONE), profile)), default="")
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
            if not later_ok and regimen.after_today(v, precision, date.today().isoformat()):
                raise UserError(regimen.AHEAD)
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

    A name that is a saved phone alias is refused: the alias wins over an item's name, so what the phone logs for
    the new item would go to the other one. `own_alias` is the alias the caller is about to point at the new item."""
    from diagnoser import phone

    name = _text(form, "name", "give the item a name")
    if phone.fold(name) != own_alias and phone._Items(root).alias(profile, name):
        raise UserError("that name is a saved phone alias of another item; change or remove the alias on the Phone queue page first")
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
    for ev, ts in zip(batch, _stamps(root, profile, len(batch))):
        ev["ts"] = ts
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
        _refuse_identifiers(root, [v for k, v in form.items() if isinstance(v, str) and k not in ("action", "asked", "key", "row_key", "item_id")])
    except (UserError, OSError):
        return {}
    return form


def _dose_from_name(root: Path, form: dict) -> dict:
    """The add form with the strength in its name as the dose, when the person said it is; asked (`AskStrength`) when the
    name holds one, no dose is given and they haven't said."""
    typed = _text(form, "name") or ""
    name, amount, unit = dosetext.split_name(typed)
    if not amount or (form.get("dose_amount") or "").strip() or form.get("name_strength") == "no":
        return form
    if form.get("name_strength") != "yes" or form.get("strength_asked") != typed:
        _refuse_identifiers(root, [typed])
        raise AskStrength(name, amount, unit)
    unit = unit or _text(form, "dose_unit", "type the unit of the dose too, such as mg")
    return form | {"name": name, "dose_amount": amount, "dose_unit": unit}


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
    if now == "past" and not resolve_date_form(form, "stop_date"):
        return form | {"stop_unknown": "yes"}
    return form


def _add_events(root: Path, profile: str, form: dict, source: str) -> tuple[list[dict], list[str | None]]:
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
        evs.append(events.new(regimen.STARTED, item_id=added["item_id"], date=day, precision=precision, reason=reason, source=source, **dose))
        typed += [reason, *_dose_typed(dose)]
        stop, why = _stop_events(form, evs[-1])
        if ranges:
            evs.append(events.new(regimen.PLANNED, item_id=added["item_id"], ranges=ranges))
        evs += stop
        typed += why
    return evs, typed


def _write_answer(root: Path, log: regimen.Log, profile: str, machine: str, key: str, action: str, evs: list[dict],
                  row_key: str | None = None, said: dict | None = None) -> None:
    """Write the log events that answer `key`, then the answer, as one checked batch.

    Each event is its own append, so a failure can leave only some of them: the ones already written for this key
    name the item, and the retry adds the rest to it. What the owner has logged on the item since stands: then only
    the answer is left to write. `said` is what the answer keeps of the question (`medquestions`)."""
    from diagnoser import reconcile
    from diagnoser.phone import fold

    written = [ev for _, ev in events.read(root, regimen.EVENT_KINDS, profile)]
    mark = f"{key}#{row_key}" if row_key else key  # a positional key can come to name another row; its row key tells them apart
    done = [ev for ev in written if ev.get("reconciles") == mark]
    item_id = (done or evs)[0]["item_id"]
    if done:
        begun = log.items[item_id]["name_entered"] if item_id in log.items else item_id
        new = evs[0]["kind"] == regimen.ADDED
        same = fold(evs[0]["name"]) == fold(begun) and any(ev["kind"] == regimen.ADDED for ev in done) if new else (
            evs[0]["item_id"] == item_id and (action == "confirm" or evs[0]["kind"] == done[0]["kind"]))
        if not same:
            raise UserError(f"an earlier try at this question already went to {begun}; send it again for that item, "
                            "or dismiss the question and log the rest with the forms above")
        last = [ev for ev in written if ev.get("item_id") == item_id][-1]
        kinds = {regimen.ADDED, *(ev["kind"] for ev in done)}
        evs = [ev | {"item_id": item_id} for ev in evs if ev["kind"] not in kinds] if last in done else []
    again = _taken_back(root, profile, key, row_key)
    for ev in evs:
        ev["reconciles"] = mark  # the replay ignores it; a retry finds the item by it
        if again:
            ev["again"] = again
        if done and done[-1].get("save_id"):
            ev["save_id"] = done[-1]["save_id"]
    _write(root, log, profile, machine, evs, after=(
        events.new(reconcile.ANSWERED, key=key, action=action, item_id=item_id, row_key=row_key, again=again, **(said or {})),))


def _open_flags(root: Path, profile: str) -> set[str]:
    """The keys of the profile's red flags that wait for an acknowledgement."""
    from diagnoser import issues

    return {h["key"] for h in issues.load(root, profile).open_hits(profile)}


# The saves that can raise a red flag: a start, or a change of the days an item was taken. `<key>_flag` is the message then.
FLAGGED = ("med_added", "med_started", "med_start_corrected", "med_start_corrected_planned", "med_start_corrected_past", "med_planned", "med_plan_cleared",
           "med_renamed", "rec_added", "rec_updated", "rec_confirmed", "rec_undone", "phone_mapped", "phone_added")
_MAY_FLAG = ("add", "start", "fix_start", "plan", "rename", "reconcile_add", "reconcile_update", "reconcile_confirm", "reconcile_undo")


def say_flag(root: Path, profile: str, save: Callable[[], str]) -> str:
    """Run a save and return its message key, or its `_flag` one when it raised a red flag."""
    before = _open_flags(root, profile)
    msg = save()
    return f"{msg}_flag" if msg in FLAGGED and _open_flags(root, profile) - before else msg


def act(root: Path, profile: str, form: dict, machine: str, cache_db: Path | None = None) -> str:
    """Apply one form post; returns the message key. Raises UserError with a reason the page shows."""
    if form.get("action") not in _MAY_FLAG:
        return _act(root, profile, form, machine, cache_db)
    return say_flag(root, profile, lambda: _act(root, profile, form, machine, cache_db))


def _act(root: Path, profile: str, form: dict, machine: str, cache_db: Path | None) -> str:
    log = load(root, profile)
    action = form.get("action")
    if action in ("reconcile_update", "reconcile_add", "reconcile_link", "reconcile_dismiss", "reconcile_confirm"):
        if log.files_skipped:  # the question may be answered, or the medicine added, in an entry that can't be seen
            raise UserError(f"{events.files_said(log.files_skipped)} just now, so this may be answered already; "
                            "reload the page in a moment, then try again")
        return _reconcile(root, profile, form, machine, log, cache_db)
    if action == "reconcile_undo":
        return undo(root, profile, str(form.get("answer") or ""), machine)
    if action in ("units_iu_same", "units_iu_undo"):
        return _units_iu(root, profile, form, machine, cache_db)
    if action == "add":
        form = _taking_now(_dose_from_name(root, form))
        evs, typed = _add_events(root, profile, form, "self")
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
        return "med_added"
    item_id = str(form.get("item_id") or "")
    if action in ("start", "change", "stop", "plan", "fix_start", "rename") and item_id not in log.items:
        raise UserError("that item isn't on this profile's log")
    if action == "rename":
        return _rename(root, profile, form, machine, log, log.items[item_id])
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
        if shown and shown["start_date"] != day and shown["start_date"] in {first for first, _ in plan}:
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
        day, precision = _date(form, "date", "today")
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
        ev = events.new(regimen.STOPPED, item_id=item_id, date=day, precision=precision,
                        stop_reason=stop_reason, side_effect=form.get("side_effect") == "yes")
        _write(root, log, profile, machine, [ev])
        return "med_stopped"
    if action == "confirm":
        today = date.today().isoformat()
        seen = page_model(root, profile, today)
        if seen["files_skipped"]:
            raise UserError(f"{seen['files_said']} just now, so the list may lack something and can't be confirmed; "
                            "reload the page in a moment, then confirm it")
        now = seen["current"]  # a confirmation is saved only about the list the owner saw
        if set(form.get("shown", [])) != {c["shown"] for c in now}:
            raise UserError("the list isn't the one the page you confirmed from showed; check the list, then confirm it again")
        ticked = sorted({c["item"]["item_id"] for c in now} & set(form.get("items", [])))
        ev = events.new(regimen.CONFIRMED, date=today, items=ticked)
        _write(root, log, profile, machine, [ev])
        return "med_confirmed"
    raise UserError("unknown action")


def _rename(root: Path, profile: str, form: dict, machine: str, log: regimen.Log, item: dict) -> str:
    """Correct an item's name. An item with no ingredients of its own, or only its name, takes the new name as its ingredient,
    so lookups ask for the corrected one; listed ingredients stay as they are."""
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
        raise UserError("that name is a saved phone alias of another item; change or remove the alias on the Phone queue page first")
    _refuse_identifiers(root, [name])
    own = [phone.fold(i["name"]) for i in item["rxcui_ingredients"]] in ([], [phone.fold(item["name_entered"])])
    _write(root, log, profile, machine, [events.new(regimen.RENAMED, item_id=item["item_id"], name=name, **({"ingredients": [name]} if own else {}))])
    return "med_renamed"


def _reconcile(root: Path, profile: str, form: dict, machine: str, log: regimen.Log, cache_db: Path | None) -> str:
    from diagnoser import medquestions, reconcile

    key = str(form.get("key") or "")
    rows = reconcile.open_rows(cache_db, root, profile)
    row = next((r for r in rows if r["key"] == key), None)
    action = form["action"]
    if row is None:
        sent = {"reconcile_confirm": ("confirm", "rec_confirmed"), "reconcile_add": ("add", "rec_added"),
                "reconcile_update": ("update", "rec_updated")}.get(action)
        if sent and any(ev.get("key") == key and ev.get("action") == sent[0] and (action != "reconcile_update" or ev.get("row_key") == (form.get("row_key") or None)) for _, ev in events.read(root, (reconcile.ANSWERED,), profile)):
            return sent[1]  # the same form sent twice: saved the first time, nothing more is written
        raise UserError("that question is no longer open; reload the page")
    if (form.get("row_key") or None) != row["row_key"]:  # rebuilt since the page was shown: another mention has its key
        raise UserError("that question is no longer open; reload the page")
    asked = medquestions.one(rows, key, log, date.today().isoformat())  # None for a proposal
    if action == "reconcile_dismiss":
        reason = _text(form, "reason")
        _refuse_identifiers(root, [reason])
        reconcile.answer(root, profile, machine, key, "dismiss", reason=reason, ts=_answer_stamp(root, profile), row_key=row["row_key"],
                         again=_taken_back(root, profile, key, row["row_key"]), **(asked["answer"] if asked else {}))
        return "rec_dismissed"
    if action == "reconcile_update":
        return _update(root, profile, form, machine, log, asked)
    if action == "reconcile_confirm":
        if row["kind"] != "proposed":
            raise UserError("only an agent's proposal can be confirmed; answer the others with their own forms")
        return _confirm(root, profile, form, machine, log, key)
    if asked is None or (action == "reconcile_link" and row["kind"] != "unlogged_mention"):
        raise UserError("only a medication a record names can be added or linked; confirm a proposal, dismiss the others, or fix the log")
    if action == "reconcile_link":
        item_id = str(form.get("item_id") or "")
        if item_id not in log.items:
            raise UserError("pick an item from this profile's log")
        reconcile.answer(root, profile, machine, key, "link", item_id=item_id, ts=_answer_stamp(root, profile), again=_taken_back(root, profile, key, None))
        return "rec_linked"
    if asked["kind"] not in ("new", "past", "choose"):
        raise UserError("that question has changed since the page was shown; reload the page")
    if not (resolve_date_form(form, "stop_date") or form.get("taking_now")):
        form = form | {"taking_now": "yes"}  # it was asked as "Do you take it now?"
    evs, typed = _add_events(root, profile, _taking_now(form), "reconciled")
    _refuse_identifiers(root, typed)
    _write_answer(root, log, profile, machine, key, "add", evs, row_key=row["row_key"], said=asked["answer"])
    return "rec_added"


def _taken_back(root: Path, profile: str, key: str, row_key: str | None) -> list[str] | None:
    """The answers to a question that were taken back so far, which a new one names (`again`): it is no copy of theirs."""
    from diagnoser import reconcile

    evs = [ev for _, ev in events.read(root, None, profile)]
    ids = {ev.get("answer") for ev in evs if ev.get("kind") == events.UNDONE}
    return [ev["id"] for ev in evs if ev.get("kind") == reconcile.ANSWERED and ev.get("id") in ids
            and (ev.get("key"), ev.get("row_key") or None) == (key, row_key or None)] or None


def _answer_stamp(root: Path, profile: str) -> str:
    from diagnoser import reconcile

    return _stamps(root, profile, 1, (*regimen.EVENT_KINDS, reconcile.ANSWERED))[0]


def answer_given(root: Path, profile: str, form: dict) -> str:
    """The id of the answer a form just gave, for its Undo; "" when it gave none."""
    from diagnoser import reconcile

    if form.get("action") not in ("reconcile_update", "reconcile_add", "reconcile_link", "reconcile_dismiss") or str(form.get("key")).startswith("proposed:"):
        return ""
    return next((str(ev["id"]) for _, ev in reversed(events.read(root, (reconcile.ANSWERED,), profile))
                 if ev.get("key") == form.get("key") and (ev.get("row_key") or None) == (form.get("row_key") or None) and ev.get("id")), "")


def undo(root: Path, profile: str, answer_id: str, machine: str) -> str:
    """Take back an answer to a question about a medicine: the list, its history and the red flags are again as if it had
    never been given, and the question is open again from the next rebuild. The files keep what was undone; one event says
    not to count it (`events.standing`). Refused once something later was logged on the same item, or the list was
    confirmed: that was said of the list as the answer left it."""
    from diagnoser import phone, reconcile

    evs = [ev for _, ev in events.read(root, (*regimen.EVENT_KINDS, reconcile.ANSWERED, events.UNDONE), profile)]
    if answer_id and any(ev["kind"] == events.UNDONE and ev.get("answer") == answer_id for ev in evs):
        if any(answer_id in (ev.get("again") or ()) for ev in evs if ev["kind"] == reconcile.ANSWERED):
            return "rec_undo_late"
        return "rec_undone"  # the same Undo sent twice
    answered = next((ev for ev in evs if ev["kind"] == reconcile.ANSWERED and ev.get("id") == answer_id), None)
    if answered is None or answered["key"].startswith("proposed:"):
        raise UserError("that answer can't be found; reload the page")
    mark = f"{answered['key']}#{answered['row_key']}" if answered.get("row_key") else answered["key"]
    mine = [ev for ev in evs if ev["kind"] in regimen.EVENT_KINDS and ev.get("reconciles") == mark and ev.get("id")] if answered["action"] in ("add", "update") else []
    if mine:
        ids = {ev["id"] for ev in mine}
        items = {ev["item_id"] for ev in mine}
        added = {ev["item_id"] for ev in mine if ev["kind"] == regimen.ADDED}
        later = evs[evs.index(mine[0]) + 1:]
        touched = any(ev["kind"] == regimen.CONFIRMED or ev["kind"] in regimen.EVENT_KINDS and ev.get("item_id") in items and ev.get("id") not in ids for ev in later)
        everything = [ev for _, ev in events.read_about(root, profile)] if added else []
        same = {ev.get("id") for ev in evs if ev["kind"] == reconcile.ANSWERED and (ev.get("key"), ev.get("row_key")) == (answered["key"], answered.get("row_key"))}
        named = any(ev.get("item_id") in added and ev.get("id") not in ids | same for ev in everything)  # two machines may have added it
        if touched or named or added & set(phone.load_aliases(root).get(profile, {}).values()):
            raise UserError("something was logged on that medicine, or your list was confirmed, after that answer, so it can't be undone; correct the medicine on Medications")
        before = regimen.replay([(profile, ev) for ev in evs]).skipped
        if regimen.replay([(profile, ev) for ev in evs if ev.get("id") not in ids]).skipped > before:
            raise UserError("other entries rest on that answer, so it can't be undone; correct the medicine on Medications")
    ev = events.new(events.UNDONE, _answer_stamp(root, profile), answer=answer_id, log=[ev["id"] for ev in mine])
    events.append(root, profile, machine, ev)
    return "rec_undone"


def _update(root: Path, profile: str, form: dict, machine: str, log: regimen.Log, asked: dict | None) -> str:
    """Write the one log event a question's Yes stands for, with what the person sent (the paper's dose and date, or as they
    changed them), then the answer. A date left empty is never today's: a change, a stop and an earlier start need one."""
    from diagnoser import medquestions

    if asked is None or form.get("asked") != asked["kind"]:
        raise UserError("that question has changed since the page was shown; reload the page")
    if asked["kind"] == "choose":  # the person said which it is
        asked = next((c for c in asked["choices"] if c["kind"] == form.get("choice")), asked)
    if asked["kind"] not in medquestions.EVENTS:
        raise UserError("say what is right, or keep your list")
    kind, item_id = asked["kind"], asked["item_id"]
    if asked["picks"]:
        item_id = str(form.get("item_id") or "")
        if item_id not in {e["item_id"] for e in asked["picks"]}:
            raise UserError("pick which one on your list the paper means")
    day, precision = _date(form, "date", "unknown")
    if precision == "unknown" and kind in ("change", "stop", "earlier"):
        raise UserError("give the date; a month or a year is enough")
    typed: list[str | None] = []
    fields: dict = {}
    if kind in ("change", "again", "start"):
        fields = _dose(form) | {"source": "reconciled"}
        if kind == "change" and fields["dose_amount"] is None:
            raise UserError("give the new dose")
        typed = _dose_typed(fields)
    elif kind == "stop":
        fields = {"stop_reason": _text(form, "stop_reason"), "side_effect": form.get("side_effect") == "yes"}
        typed = [fields["stop_reason"]]
    _refuse_identifiers(root, typed)
    ev = events.new(medquestions.EVENTS[kind], item_id=item_id, date=day, precision=precision, **fields)
    _write_answer(root, log, profile, machine, asked["key"], "update", [ev], row_key=asked["row_key"], said=asked["answer"])
    return "rec_updated"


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
        parts.append(f"{float(p['dose_amount']):g}")
    if p.get("dose_unit"):
        parts.append(p["dose_unit"])
    freq = p.get("frequency")
    if freq:
        f = json.loads(freq) if isinstance(freq, str) else freq
        label = next((k for k, v in FREQUENCIES.items() if v and {kk: vv for kk, vv in f.items() if kk != "text"} == v), "")
        parts.append(", ".join(x for x in (label, f.get("text")) if x))
    return " ".join(parts) or "dose not given"


def _when(d: str | None, precision: str | None) -> str:
    return d if d else "date unknown"  # "2019" or "2019-03" already shows its precision


def _shown(item_id: str, dose: str, since: str) -> str:
    """What a page showed of an item on the current list, as its confirmation sends it back: any change to it since
    makes the two differ."""
    return f"{item_id} {dose}, since {since}"


def page_model(root: Path, profile: str, today: str | None = None, cache_db: Path | None = None) -> dict:
    from diagnoser import medquestions, reconcile

    log = load(root, profile)
    today = today or date.today().isoformat()
    rows = reconcile.open_rows(cache_db, root, profile)
    questions = medquestions.build(rows, log, today)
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
            since, dose = _when(piece["start_date"], piece["start_precision"]), _dose_text(piece)
            current.append({"item": items[item_id], "since": since, "dose": dose, "shown": _shown(item_id, dose, since),
                            "until": regimen.planned_last_day(piece), "plan": plan, "waits": log.waits(item_id, today), "course_start": course_start})
        elif state == "planned":
            planned.append({"item": items[item_id], "next": piece and piece["start_date"], "dose": _dose_text(piece or log.open.get(item_id) or {}),
                            "plan": plan, "waits": log.waits(item_id, today), "course_start": course_start})
        else:
            ended[item_id] = {"last": plan[-1]["last"], "end": regimen.next_day(plan[-1]["last"]), "plan": plan}
    history = []
    never = log.never_taken()  # shown in the history as never taken; it has no piece among `effective`
    never_courses = {p["course"] for p in never}
    newest_first = sorted(log.effective() + never, key=lambda p: regimen.bounds(p["start_date"], p["start_precision"])[0], reverse=True)
    for p in newest_first:
        if p["item_id"] not in items:
            continue
        history.append({
            "name": items[p["item_id"]]["name_entered"], "dose": _dose_text(p),
            "start": _when(p["start_date"], p["start_precision"]),
            "stop": _when(p["stop_date"], p["stop_precision"]) if p["stop_precision"] else None,
            "stop_reason": p["stop_reason"], "side_effect": bool(p["stopped_for_side_effect"]),
            "planned": regimen.planned_last_day(p) is not None, "never_taken": p["course"] in never_courses,
        })
    with_periods = {p["item_id"] for p in log.periods}
    not_started = sorted((v for k, v in items.items() if k not in with_periods), key=lambda v: v["name_entered"].casefold())
    stopped = sorted((v for k, v in items.items() if k in with_periods and (k not in states or k in ended)),
                     key=lambda v: v["name_entered"].casefold())
    # What Past medications offers to correct: the first start of each item's last course (one whose plan has ended is still open).
    past_starts = {}
    for v in stopped:
        k = v["item_id"]
        course = log.course(k, past=k not in log.open)
        past_starts[k] = {"start": course[0]["start_date"] or "", "past": k not in log.open}
    taken = {p["item_id"] for p in log.periods if p["course"] not in never_courses}
    confirmed = log.confirmed.get(profile)
    age = (date.fromisoformat(today) - date.fromisoformat(confirmed["date"])).days if confirmed else None
    return {
        "current": current, "planned": planned, "ended": ended, "history": history, "not_started": not_started, "stopped": stopped,
        "past_starts": past_starts, "never_taken": {p["item_id"] for p in never} - taken,
        "confirmed": confirmed, "confirmed_age": age, "stale": age is None or age > STALE_DAYS,
        "twins": _phone_twins(root, profile, items),
        "files_skipped": log.files_skipped, "files_said": events.files_said(log.files_skipped),
        "skipped": log.skipped, "left_out": sorted({log.items[i]["name_entered"] for i in log.left_out if i in log.items}, key=str.casefold), "kinds": KIND_LABELS, "frequencies": [k for k in FREQUENCIES if k], "today": today,
        # the questions, one per medicine, and the agents' proposals (each its own, with the forms it fills in)
        "reconcile": [*questions, *(_row(r, items, log, today) for r in rows if r["kind"] == "proposed")],
        "change_dates": {q["item_id"]: q["pre"]["date"] for q in questions if q["kind"] == "change"},
        "units_iu": sorted(reconcile.units_iu_now(root, profile).values(), key=str.casefold),
        "all_items": sorted(items.values(), key=lambda v: v["name_entered"].casefold()),
        "typed": {}, "ask_strength": None,  # what a refused add form held, and the strength its name does
        "startable": not_started + stopped, "plan_blank_rows": PLAN_BLANK_ROWS,
    }


# what each kind of twin is called, and the entries on the page that settle it
_TWIN_CHANGES = {
    regimen.STARTED: ("a start", (regimen.STOPPED,), "stop one of them"),
    regimen.CHANGED: ("a dose change", (regimen.CHANGED, regimen.STOPPED), "change the dose of one of them or stop it"),
    regimen.STOPPED: ("a stop", (regimen.STARTED,), "start one of them again"),
}


def _phone_twins(root: Path, profile: str, items: dict) -> list[dict]:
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
        if len(ids) > 1 and not any(
                ev.get("item_id") in ids and ev.get("via") != "phone" and ev.get("kind") in settles and str(ev.get("ts")) > last for ev in evs):
            out.append({"what": what, "how": how, "names": sorted((items[i]["name_entered"] for i in ids), key=str.casefold)})
    return out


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
