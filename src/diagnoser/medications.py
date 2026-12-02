"""The Medications page's logic (PLAN §5.2, §6 M2a): the log, read and written as events.

Every entry is an owner action (§4.5), so it exists only here and on the phone
Form, never in the CLI. The page reads the event files directly and replays
them with `regimen.replay`, so an entry shows at once, before the next
`rebuild`. Each POST is checked with `Log.check` before it is written, so the
log never holds an event the replay would skip.

The forms:

- **add:** name, kind, ingredients (one per line or comma; the name itself when
  left empty), form and route. If a start date or dose is given too, the item
  is started in the same step;
- **start, change dose, stop:** per item. A date is typed as `YYYY-MM-DD`,
  `YYYY-MM` or `YYYY`, and its precision follows from the shape; left empty
  it is "unknown" for a start and today for a change or stop. A dose change
  carries the whole new dose. A stop takes a reason, and "stopped because of
  a side effect" as a choice;
- **confirm:** the current list, as ticked boxes; only ticked items are
  confirmed (an unticked item stays on the log until it is stopped);
- **reconcile:** each open row of the reconciliation queue (`reconcile.py`,
  as of the last `rebuild`) is answered here: add the mentioned medication to
  the log, link the mention to a log item, or dismiss the row with a reason.
  Each answer is a `reconciliation_answered` event; the row leaves the page
  at once and is marked resolved by the next `rebuild`;
- **confirm a proposal:** an agent's `regimen propose` row carries the add
  and start forms, filled in from the proposal (name, kind, ingredients,
  dose, start and stop). Nothing is written until the owner submits; what
  they submit, edited or not, is written as the add and start forms write it
  (and a stop when a stop date is given), the start marked
  `source=reconciled`, then the `confirm` answer. When the proposal names an
  item already on the log, the start form on that item comes first, as a
  record's mention offers a link before a new item. A second submit of the
  same form writes nothing; a retry after a write that failed part-way writes
  only the missing answer (each event it wrote carries `reconciles: <key>`),
  never a second item.

On every form, each typed free-text field (a name, ingredient, form, unit,
frequency note, reason or note) is checked against `private/identities.json`
(`Scrubber.survivors`) before anything is written.
"""

from __future__ import annotations

import re
import secrets
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from diagnoser import events, regimen
from diagnoser.errors import UserError

STALE_DAYS = 30  # the stale-log gate (owner, 9a)
FREQUENCIES = {
    "": None,
    "once a day": {"per_day": 1},
    "twice a day": {"per_day": 2},
    "three times a day": {"per_day": 3},
    "four times a day": {"per_day": 4},
    "every other day": {"every_days": 2},
    "once a week": {"every_days": 7},
    "as needed": {"prn": True},
    "once": {"once": True},
}
KIND_LABELS = {"rx": "Prescription", "otc": "Over the counter", "vitamin": "Vitamin", "supplement": "Supplement", "other": "Other"}
_MAX = 200
_SHAPES = (("day", re.compile(r"\d{4}-\d{2}-\d{2}")), ("month", re.compile(r"\d{4}-\d{2}")), ("year", re.compile(r"\d{4}")))


def load(root: Path, profile: str) -> regimen.Log:
    return regimen.replay(events.read(root, regimen.EVENT_KINDS, profile))


def _stamps(root: Path, profile: str, n: int, kinds: tuple[str, ...] = regimen.EVENT_KINDS) -> list[str]:
    """n timestamps, each after the profile's last event of these kinds (the regimen's by default) and the one before.

    Events replay by time, then the file's day, machine and line. Two entries
    in the same second from two machines replay by machine name, not by when
    they were made, and the other machine's clock may run ahead of ours. Moving
    a stamp a second past the last one keeps them in the order made.
    """
    last = max((str(ev.get("ts", "")) for _, ev in events.read(root, kinds, profile)), default="")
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


def _date(form: dict, key: str, empty: str) -> tuple[str | None, str]:
    """(date, precision) from a typed date; `empty` is "unknown" or "today"."""
    v = (form.get(key) or "").strip()
    if not v:
        return (None, "unknown") if empty == "unknown" else (date.today().isoformat(), "day")
    for precision, shape in _SHAPES:
        if shape.fullmatch(v):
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
    """Refuse a form whose typed text holds a known identifier or an SSN or email shape, before anything is written."""
    from diagnoser.scrub import Scrubber

    left = Scrubber.from_identities(root / "private" / "identities.json").survivors("\n".join(t for t in typed if t))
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
    """Check each event against the log (in order), then append them all, then `after` (non-log events, such as an answer)."""
    trial = regimen.replay([])
    trial.items = {k: dict(v) for k, v in log.items.items()}
    trial.open = {k: dict(v) for k, v in log.open.items()}
    trial.periods = [dict(p) for p in log.periods]
    for ev in evs:
        try:
            trial.check(profile, ev)
        except regimen.Skip as exc:
            raise UserError(str(exc)) from None
        trial.apply(profile, ev)
    batch = [*evs, *after]
    for ev, ts in zip(batch, _stamps(root, profile, len(batch))):
        ev["ts"] = ts
        events.append(root, profile, machine, ev)


def act(root: Path, profile: str, form: dict, machine: str, cache_db: Path | None = None, source: str = "self") -> str:
    """Apply one form post; returns the message key. Raises UserError with a reason the page shows."""
    log = load(root, profile)
    action = form.get("action")
    if action in ("reconcile_add", "reconcile_link", "reconcile_dismiss", "reconcile_confirm"):
        return _reconcile(root, profile, form, machine, log, cache_db)
    if action == "add":
        added, typed = new_item(root, profile, form)
        item_id, evs = added["item_id"], [added]
        dose = _dose(form)
        if (form.get("date") or "").strip() or any(v is not None for v in dose.values()):
            day, precision = _date(form, "date", "unknown")
            reason = _text(form, "reason")
            evs.append(events.new(regimen.STARTED, item_id=item_id, date=day, precision=precision, reason=reason, source=source, **dose))
            typed += [reason, *_dose_typed(dose)]
        _refuse_identifiers(root, typed)
        _write(root, log, profile, machine, evs)
        return "med_added"
    item_id = str(form.get("item_id") or "")
    if action in ("start", "change", "stop") and item_id not in log.items:
        raise UserError("that item isn't on this profile's log")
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
        ticked = sorted({i for i in form.get("items", []) if i in log.open})
        ev = events.new(regimen.CONFIRMED, date=date.today().isoformat(), items=ticked)
        _write(root, log, profile, machine, [ev])
        return "med_confirmed"
    raise UserError("unknown action")


def _reconcile(root: Path, profile: str, form: dict, machine: str, log: regimen.Log, cache_db: Path | None) -> str:
    from diagnoser import reconcile

    key = str(form.get("key") or "")
    row = next((r for r in reconcile.open_rows(cache_db, root, profile) if r["key"] == key), None)
    action = form["action"]
    if row is None:
        if action == "reconcile_confirm" and any(
            ev.get("key") == key and ev.get("action") == "confirm" for _, ev in events.read(root, (reconcile.ANSWERED,), profile)
        ):
            return "rec_confirmed"  # the same form sent twice: saved the first time, nothing more is written
        raise UserError("that question is no longer open; reload the page")
    if form.get("row_key") and form["row_key"] != row["row_key"]:  # rebuilt since the page was shown: another mention has its key
        raise UserError("that question is no longer open; reload the page")
    if action == "reconcile_dismiss":
        reason = _text(form, "reason", "give a reason to dismiss it")
        _refuse_identifiers(root, [reason])
        reconcile.answer(root, profile, machine, key, "dismiss", reason=reason, ts=_stamps(root, profile, 1)[0], row_key=row["row_key"])
        return "rec_dismissed"
    if action == "reconcile_confirm":
        if row["kind"] != "proposed":
            raise UserError("only an agent's proposal can be confirmed; answer the others with their own forms")
        return _confirm(root, profile, form, machine, log, key)
    if row["kind"] != "unlogged_mention":
        raise UserError("only a medication a record names can be added or linked; confirm a proposal, dismiss the others, or fix the log")
    if action == "reconcile_link":
        item_id = str(form.get("item_id") or "")
        if item_id not in log.items:
            raise UserError("pick an item from this profile's log")
        reconcile.answer(root, profile, machine, key, "link", item_id=item_id, ts=_stamps(root, profile, 1)[0])
        return "rec_linked"
    act(root, profile, {**form, "action": "add"}, machine, source="reconciled")  # checks and writes the item (and its start)
    added = load(root, profile)
    item_id = max((k for k in added.items if k not in log.items), default=None)
    reconcile.answer(root, profile, machine, key, "add", item_id=item_id, ts=_stamps(root, profile, 1)[0])
    return "rec_added"


def _confirm(root: Path, profile: str, form: dict, machine: str, log: regimen.Log, key: str) -> str:
    """Write what the owner submitted from a proposal's forms (mode `add` or `start`), then the `confirm` answer."""
    from diagnoser import reconcile

    # A retry after a write that failed part-way: an event already written for this key names the item, so only the answer is
    # left to write, never a second item. (Each event is its own append, so the batch below can't be one atomic write.)
    done = next((ev for _, ev in events.read(root, regimen.EVENT_KINDS, profile) if ev.get("reconciles") == key), None)
    if done is not None:
        reconcile.answer(root, profile, machine, key, "confirm", item_id=done.get("item_id"), ts=_stamps(root, profile, 1)[0])
        return "rec_confirmed"
    mode = form.get("mode")
    evs, typed = [], []
    if mode == "start":
        item_id = str(form.get("item_id") or "")
        if item_id not in log.items or log.items[item_id]["profile"] != profile:
            raise UserError("pick an item from this profile's log")
        if item_id in log.open:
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
    if (form.get("stop_date") or "").strip():
        stop_day, stop_precision = _date(form, "stop_date", "today")
        stop_reason = _text(form, "stop_reason")
        evs.append(events.new(regimen.STOPPED, item_id=item_id, date=stop_day, precision=stop_precision,
                              stop_reason=stop_reason, side_effect=form.get("side_effect") == "yes"))
        typed.append(stop_reason)
    _refuse_identifiers(root, typed)
    for ev in evs:
        ev["reconciles"] = key  # the replay ignores it; a retry finds the item by it
    answer = events.new(reconcile.ANSWERED, key=key, action="confirm", item_id=item_id)
    _write(root, log, profile, machine, evs, after=(answer,))  # checks every event before writing any, the answer last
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


def page_model(root: Path, profile: str, today: str | None = None, cache_db: Path | None = None) -> dict:
    from diagnoser import reconcile

    log = load(root, profile)
    today = today or date.today().isoformat()
    items = {k: v for k, v in log.items.items() if v["profile"] == profile}
    current = []
    for item_id, period in sorted(log.open.items(), key=lambda kv: items.get(kv[0], {}).get("name_entered", "").casefold()):
        if item_id in items:
            current.append({"item": items[item_id], "since": _when(period["start_date"], period["start_precision"]), "dose": _dose_text(period)})
    history = []
    newest_first = sorted(log.periods, key=lambda p: regimen.bounds(p["start_date"], p["start_precision"])[0], reverse=True)
    for p in newest_first:
        if p["item_id"] not in items:
            continue
        history.append({
            "name": items[p["item_id"]]["name_entered"], "dose": _dose_text(p),
            "start": _when(p["start_date"], p["start_precision"]),
            "stop": _when(p["stop_date"], p["stop_precision"]) if p["stop_precision"] else None,
            "stop_reason": p["stop_reason"], "side_effect": bool(p["stopped_for_side_effect"]),
        })
    with_periods = {p["item_id"] for p in log.periods}
    not_started = sorted((v for k, v in items.items() if k not in with_periods), key=lambda v: v["name_entered"].casefold())
    stopped = sorted((v for k, v in items.items() if k in with_periods and k not in log.open), key=lambda v: v["name_entered"].casefold())
    confirmed = log.confirmed.get(profile)
    age = (date.fromisoformat(today) - date.fromisoformat(confirmed["date"])).days if confirmed else None
    return {
        "current": current, "history": history, "not_started": not_started, "stopped": stopped,
        "confirmed": confirmed, "confirmed_age": age, "stale": age is None or age > STALE_DAYS,
        "skipped": log.skipped, "kinds": KIND_LABELS, "frequencies": [k for k in FREQUENCIES if k], "today": today,
        "reconcile": [_row(r, items, log) for r in reconcile.open_rows(cache_db, root, profile)],
        "all_items": sorted(items.values(), key=lambda v: v["name_entered"].casefold()),
        "startable": not_started + stopped,
    }


def _row(r: dict, items: dict, log: regimen.Log) -> dict:
    from diagnoser import reconcile

    row = r | {"item_name": items.get(r["item_id"] or "", {}).get("name_entered") or r["name_entered"]}
    if r["kind"] == "proposed":
        match = reconcile.match_item(items, r["entry"])
        row |= {"prefill": prefill(r["entry"]), "match": match, "match_name": items[match]["name_entered"] if match else None,
                "match_open": match in log.open}
    return row
