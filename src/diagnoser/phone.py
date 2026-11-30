"""`diagnoser import`, the phone side: Google Form responses into events (PLAN §6.1).

The Form's `onFormSubmit` trigger (Apps Script in `phone/`) writes each response
as `inbox/phone/<response_id>.json`:

    {"version": 1, "response_id": "...", "submitted_at": "2026-11-30T12:00:00Z",
     "email": "<the verified responder email>", "section": "...",
     "profile": "<profile token>", "answers": {...}}

`section` is one of the Form's four sections, and each becomes events under
`events/<profile>/`, timed at `submitted_at`, carrying `via: "phone"` and the
`response_id`:

- `checkin`: one `checkin_logged` event (issue, severity, character, stiffness,
  triggers, helped, notes). M2b reads it;
- `new_issue`: one `issue_reported` event (issue, onset, notes). M2b reads it;
- `med_change`: `answers.change` is `start`, `dose` or `stop`, and becomes
  `regimen_period_started`, `regimen_dose_changed` or `regimen_stopped` (the
  medication log's event kinds, `regimen.py`) for the item it names;
- `confirm_list`: one `regimen_list_confirmed` event whose `items` are the ones
  the responder saw on the Form, from `inbox/form_choices.json`.

Who may log for whom (owner, 2a): each profile in `private/profiles.toml` lists
its verified `emails` and the profiles it `can_log_for`. A response whose email
isn't listed, or whose profile that email may not log for, is quarantined in
`imports/phone/quarantine/` and writes nothing. So is a response that isn't
shaped as above.

Items are named by their label on the Form. The name resolves to an item id
through the profile's own items (the names in its `regimen_item_added` events)
and then `mappings/aliases.json` (`{"<profile>": {"<alias>": "<item_id>"}}`,
owner-confirmed on the page). A name that matches neither, including "Other
(type it)", is queued as a `phone_unmatched` event with the response's fields,
for the owner to resolve on the page; it changes nothing on its own.

De-duplication is by response ID: a response whose ID already has an event, or
is already archived, writes nothing again. Each handled response then moves to
`imports/phone/<yyyy-mm>/` (the month it was submitted); an identical archived
copy just drops the inbox file. Events are written before the move, so an
interrupted import is finished by the next run without a duplicate.

`write_choices` refreshes `inbox/form_choices.json`, which the Apps Script reads
on a timer to fill the dropdowns: the profile tokens, and each profile's items
that aren't stopped.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from diagnoser import events
from diagnoser.layout import PROFILE, RESPONSE_ID
from diagnoser.paths import atomic_write_text

VERSION = 1
SECTIONS = ("checkin", "new_issue", "med_change", "confirm_list")
CHANGES = {"start": "regimen_period_started", "dose": "regimen_dose_changed", "stop": "regimen_stopped"}
PHONE_KINDS = ("checkin_logged", "issue_reported", "phone_unmatched", *CHANGES.values(), "regimen_list_confirmed")
ITEM_KINDS = ("regimen_item_added", "regimen_stopped", "regimen_period_started")
OTHER = "other (type it)"
QUARANTINE = "quarantine"

# The Form's frequency choices, as the medication log stores them (regimen.py).
FREQUENCIES = {
    "once a day": {"per_day": 1},
    "twice a day": {"per_day": 2},
    "three times a day": {"per_day": 3},
    "four times a day": {"per_day": 4},
    "every other day": {"every_days": 2},
    "once a week": {"every_days": 7},
    "as needed": {"prn": True},
    "once": {"once": True},
}

_TS = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_TEXT_MAX = 2000


@dataclass
class PhoneReport:
    imported: int = 0
    already: int = 0
    queued: int = 0
    quarantined: int = 0
    events: int = 0
    problems: list[str] = field(default_factory=list)  # response IDs and reasons, for the log only


class _Bad(Exception):
    """The response isn't shaped as the Apps Script writes it."""


def responders(root: Path) -> dict[str, set[str]]:
    """Verified email (casefolded) -> the profile tokens it may log for, from private/profiles.toml."""
    path = root / "private" / "profiles.toml"
    profiles = tomllib.loads(path.read_text(encoding="utf-8")).get("profiles", {}) if path.exists() else {}
    out: dict[str, set[str]] = {}
    for token, p in profiles.items():
        if not isinstance(p, dict) or not re.fullmatch(PROFILE, token):
            continue
        allowed = {t for t in p.get("can_log_for", [token]) if isinstance(t, str) and t in profiles}
        for email in p.get("emails", []):
            if isinstance(email, str) and email.strip():
                out.setdefault(email.strip().casefold(), set()).update(allowed)
    return out


def _text(answers: dict, key: str, required: bool = False) -> str | None:
    v = answers.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise _Bad(f"answer {key} is missing")
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        v = str(v)
    if not isinstance(v, str):
        raise _Bad(f"answer {key} isn't text")
    return v.strip()[:_TEXT_MAX]


def _day(answers: dict, key: str, fallback: str) -> str:
    v = _text(answers, key) or fallback
    if not _DAY.fullmatch(v):
        raise _Bad(f"answer {key} isn't a date")
    return v


def _number(answers: dict, key: str) -> float | int | None:
    v = answers.get(key)
    if v is None or v == "":
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        raise _Bad(f"answer {key} isn't a number") from None
    return int(n) if n.is_integer() else n


def _frequency(answers: dict) -> dict | None:
    raw = _text(answers, "frequency")
    if raw is None:
        return None
    return dict(FREQUENCIES.get(raw.casefold(), {}), text=raw)


def parse(obj) -> dict:
    """The response, checked; raises _Bad."""
    if not isinstance(obj, dict) or obj.get("version") != VERSION:
        raise _Bad("not a version-1 phone response")
    for key in ("response_id", "submitted_at", "email", "section", "profile"):
        if not isinstance(obj.get(key), str) or not obj[key].strip():
            raise _Bad(f"{key} is missing")
    if not re.fullmatch(RESPONSE_ID, obj["response_id"]):
        raise _Bad("response_id has characters a file name can't hold")
    if not _TS.fullmatch(obj["submitted_at"]):
        raise _Bad("submitted_at isn't a UTC timestamp")
    if obj["section"] not in SECTIONS:
        raise _Bad("unknown section")
    if not isinstance(obj.get("answers", {}), dict):
        raise _Bad("answers isn't an object")
    return obj


class _Items:
    """Each profile's item names and aliases, and what the Form showed (form_choices.json)."""

    def __init__(self, root: Path):
        self.names: dict[str, dict[str, str]] = {}
        for profile, ev in events.read(root, ("regimen_item_added",)):
            name, item = ev.get("name"), ev.get("item_id")
            if isinstance(name, str) and isinstance(item, str):
                self.names.setdefault(profile, {})[name.strip().casefold()] = item
        self.aliases: dict[str, dict[str, str]] = {}
        raw = _load_json(root / "mappings" / "aliases.json")
        for profile, table in (raw.items() if isinstance(raw, dict) else []):
            if isinstance(table, dict):
                self.aliases[profile] = {str(k).strip().casefold(): v for k, v in table.items() if isinstance(v, str)}
        choices = _load_json(root / "inbox" / "form_choices.json")
        self.shown = choices.get("items", {}) if isinstance(choices, dict) else {}

    def resolve(self, profile: str, name: str) -> str | None:
        key = name.strip().casefold()
        if key == OTHER:
            return None
        return self.names.get(profile, {}).get(key) or self.aliases.get(profile, {}).get(key)

    def confirmed(self, profile: str) -> list[str]:
        shown = self.shown.get(profile, []) if isinstance(self.shown, dict) else []
        return sorted({i["id"] for i in shown if isinstance(i, dict) and isinstance(i.get("id"), str)})


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def to_events(resp: dict, items: _Items) -> list[dict]:
    """The events one response becomes; raises _Bad."""
    a, ts, section = resp.get("answers", {}), resp["submitted_at"], resp["section"]
    day = ts[:10]
    base = {"via": "phone", "response_id": resp["response_id"]}
    if section == "checkin":
        fields = {k: _text(a, k) for k in ("issue", "character", "stiffness", "triggers", "helped", "notes")}
        return [events.new("checkin_logged", ts, **base, severity=_number(a, "severity"), **fields)]
    if section == "new_issue":
        return [events.new("issue_reported", ts, **base, issue=_text(a, "issue", True), onset=_text(a, "onset"), notes=_text(a, "notes"))]
    if section == "confirm_list":
        return [events.new("regimen_list_confirmed", ts, **base, date=day, items=items.confirmed(resp["profile"]))]
    change = _text(a, "change", True)
    if change not in CHANGES:
        raise _Bad("unknown medication change")
    name = _text(a, "item", True)
    when = _day(a, "date", day)
    fields = {"date": when, "precision": "day", "notes": _text(a, "notes")}
    if change in ("start", "dose"):
        fields |= {"dose_amount": _number(a, "dose_amount"), "dose_unit": _text(a, "dose_unit"), "frequency": _frequency(a)}
    if change == "start":
        fields |= {"reason": _text(a, "reason"), "source": "self"}
    if change == "stop":
        fields |= {"stop_reason": _text(a, "reason"), "side_effect": bool(a.get("side_effect"))}
    item = items.resolve(resp["profile"], name)
    if item is None:
        return [events.new("phone_unmatched", ts, **base, change=change, item_name=_text(a, "other") or name, **fields)]
    return [events.new(CHANGES[change], ts, **base, item_id=item, **fields)]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _archive(src: Path, dest_dir: Path) -> None:
    """Move src into dest_dir; drop it if an identical copy is there, number it if a different one is."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    if dest.exists() and _sha(dest) == _sha(src):
        src.unlink()
        return
    n = 1
    while dest.exists():
        dest = dest_dir / f"{src.stem}-{n}{src.suffix}"
        n += 1
    shutil.move(src, dest)


def _seen(root: Path) -> set[str]:
    """Response IDs that already have an event or an archived copy."""
    ids = {str(ev["response_id"]) for _, ev in events.read(root, PHONE_KINDS) if ev.get("via") == "phone" and ev.get("response_id")}
    base = root / "imports" / "phone"
    if base.is_dir():
        ids |= {p.stem for p in base.glob("*/*.json") if p.parent.name != QUARANTINE}
    return ids


def run_import(root: Path, machine: str) -> PhoneReport:
    rep = PhoneReport()
    inbox = root / "inbox" / "phone"
    if not inbox.is_dir():
        return rep
    allowed = responders(root)
    items = _Items(root)
    seen = _seen(root)
    quarantine = root / "imports" / "phone" / QUARANTINE
    for path in sorted(inbox.glob("*.json"), key=lambda p: p.name):
        try:
            resp = parse(json.loads(path.read_text(encoding="utf-8-sig")))
            if resp["response_id"] != path.stem:
                raise _Bad("response_id doesn't match the file name")
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, _Bad) as exc:
            rep.quarantined += 1
            rep.problems.append(f"{path.stem}: quarantined, {exc if isinstance(exc, _Bad) else 'not readable JSON'}")
            _archive(path, quarantine)
            continue
        month = resp["submitted_at"][:7]
        if resp["response_id"] in seen:
            rep.already += 1
            _archive(path, root / "imports" / "phone" / month)
            continue
        if resp["profile"] not in allowed.get(resp["email"].strip().casefold(), set()):
            rep.quarantined += 1
            rep.problems.append(f"{path.stem}: quarantined, the responder may not log for that profile")
            _archive(path, quarantine)
            continue
        try:
            evs = to_events(resp, items)
        except _Bad as exc:
            rep.quarantined += 1
            rep.problems.append(f"{path.stem}: quarantined, {exc}")
            _archive(path, quarantine)
            continue
        for ev in evs:
            events.append(root, resp["profile"], machine, ev)
        rep.events += len(evs)
        if any(ev["kind"] == "phone_unmatched" for ev in evs):
            rep.queued += 1
            rep.problems.append(f"{path.stem}: the item matched no log entry or alias; queued for the page")
        rep.imported += 1
        seen.add(resp["response_id"])
        _archive(path, root / "imports" / "phone" / month)
    return rep


def current_items(root: Path) -> dict[str, list[dict]]:
    """Each profile's items that aren't stopped: [{"id", "name"}], by name."""
    names: dict[tuple[str, str], str] = {}
    active: dict[tuple[str, str], bool] = {}
    for profile, ev in events.read(root, ITEM_KINDS):
        item = ev.get("item_id")
        if not isinstance(item, str):
            continue
        key = (profile, item)
        if ev["kind"] == "regimen_item_added" and isinstance(ev.get("name"), str):
            names[key] = ev["name"]
            active.setdefault(key, True)
        elif ev["kind"] == "regimen_stopped":
            active[key] = False
        elif ev["kind"] == "regimen_period_started":
            active[key] = True
    out: dict[str, list[dict]] = {}
    for (profile, item), name in names.items():
        if active.get((profile, item)):
            out.setdefault(profile, []).append({"id": item, "name": name})
    return {p: sorted(v, key=lambda i: (i["name"].casefold(), i["id"])) for p, v in sorted(out.items())}


def write_choices(root: Path) -> Path:
    """Refresh inbox/form_choices.json for the Form's dropdowns."""
    path = root / "private" / "profiles.toml"
    profiles = tomllib.loads(path.read_text(encoding="utf-8")).get("profiles", {}) if path.exists() else {}
    tokens = sorted(t for t in profiles if re.fullmatch(PROFILE, t))
    data = {"version": VERSION, "profiles": tokens, "items": current_items(root)}
    target = root / "inbox" / "form_choices.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return target


def summary(rep: PhoneReport) -> str:
    return (
        f"Imported {rep.imported} phone response(s) as {rep.events} event(s); {rep.queued} with an unmatched item "
        f"queued for the page, {rep.already} already imported, {rep.quarantined} quarantined."
    )
