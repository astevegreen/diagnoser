"""`diagnoser import`, the phone side: Google Form responses into events (PLAN §6.1).

The Form's `onFormSubmit` trigger (Apps Script in `phone/`) writes each response
as `inbox/phone/<response_id>.json`:

    {"version": 1, "response_id": "...", "submitted_at": "2026-11-30T12:00:00Z",
     "local_date": "2026-11-30", "local_time": "07:00", "email": "<the verified responder email>", "section": "...",
     "profile": "<profile token>", "answers": {...}}

`local_date` is the day in the script's time zone: what a date left empty means.
`local_time` is the time there, what a diary entry with no date and time means.
A response from an older script has none, and takes the UTC day.

`section` is one of the Form's five sections, or a diary's choice ("Bowel diary"), whose
answers are keyed by their questions' titles (diary_form.py). Each becomes events under
`events/<profile>/`, timed at `submitted_at`, carrying `via: "phone"` and the
`response_id`:

- `checkin`: one `checkin_logged` event (issue, severity, character, stiffness,
  triggers, helped, function_note, treatment, notes), the desktop check-in's own
  fields (`checkin_form.py`). M2b reads it. Character and triggers may come as a
  list (checkbox questions), joined by ", " as the page's chips write them. An issue of "Other (type it)" takes
  the title typed in `answers.other_issue`. Stiffness is a whole number of
  minutes, which the Form requires (owner, 1 Dec 2026); any other answer is
  quarantined, and an older response without one keeps it unknown. The Form's optional "Warning signs" question
  (`answers.signs`, a list of ticked labels) is stored as the page stores its boxes: `signs`, their keys
  (`safety_rules.label_signs`). Nothing ticked and no such question are both left out, never a no. A ticked text that
  isn't a box's label is never made into one: it is kept, scrubbed, in `signs_unread`, which the page shows and the
  import counts, and the boxes that were read still count;
- `new_issue`: one `issue_reported` event (issue, onset, notes, and the body system and
  site, "What is it about?" and "Where exactly?"). The body
  system comes as its label, a Form choice (`history_form.SYSTEMS`); one that
  isn't on the list leaves the issue without one. M2b reads it;
- `med_change`: `answers.change` is `start`, `dose` or `stop`, and becomes
  `regimen_period_started`, `regimen_dose_changed` or `regimen_stopped` (the
  medication log's event kinds, `regimen.py`) for the item it names;
- `confirm_list`: the Form shows its profile's current list as a checkbox
  question ("Current list"), and `answers.confirmed_items` holds the
  names the responder ticked. That becomes one `regimen_list_confirmed` event
  whose `items` are exactly those, so only what was shown and ticked is
  confirmed. If a ticked name no longer matches the log, nothing is confirmed:
  it is queued instead;
- `quick_note`: one `phone_note` event holding the typed line (`answers.note`), scrubbed.
  It is no check-in: the Phone queue page shows it as a draft (`quick_note.py` reads
  it), and only the owner's confirmation there logs one. A Form without the question
  never sends it.

Who may log for whom (owner, 2a): each profile in `private/profiles.toml` lists
its verified `emails` and the profiles it `can_log_for`. A response whose email
isn't listed, or whose profile that email may not log for, is quarantined in
`imports/phone/quarantine/` and writes nothing. So is a response that isn't
shaped as above. A file that can't be read yet (Drive still syncing it) stays
in the inbox for the next run.

Items are named by their label on the Form. The name resolves to an item id
through `mappings/aliases.json` (`{"<profile>": {"<alias>": "<item_id>"}}`) and
the profile's own items. An item's own name always wins over an alias, whose item
must be on the profile's log. A name that no item has now or had when the answer
was sent is an alias, or finds the one item that ever had it. Of several items
that share the name (now, or up to two hours before the answer was sent), a stop, a dose change or
a list means the one that was on the list on the answer's date, and none when
several or none were; a start means none, as it may be a restart of the old one.
A name typed under "Other (type it)" resolves the same way. A name that matches nothing or
several items, a list whose ticks don't each mean an item of their own, or
"Other" with none typed, is queued as a
`phone_unmatched` event with the response's fields; it changes nothing on its
own. The Phone queue page (`phone_queue.py`) resolves
the queue, and saves and removes aliases with `save_alias` and `remove_alias`,
the only writers of `aliases.json`.

What was typed is scrubbed before it is written (PLAN §4.2). Item names are
matched as they were sent and scrubbed only when queued.

A medication change or list whose names all match is checked against the log
first, the responses taken in the order they were sent: one the replay would
skip (a stop of something never started, a start of something already taken),
or a start, dose change or stop dated after today, is queued too, so the owner
sees it. So is a list with nothing on it while the person's papers may name a
medicine it lacks: the Medications page refuses that confirmation as well. A change for an item that went on the log
after the phone sent it is timed just after the item, or the replay would never
take it; its `date` still holds the real day.

De-duplication is by the response ID inside the file, not the file name, so
Drive's conflict copies (`<id> (1).json`) are de-duplicated too. A response
whose ID already has an event, or is already archived, writes nothing again.
Each handled response then moves to `imports/phone/<yyyy-mm>/<id>.json` (the
month it was submitted); an identical archived copy just drops the inbox file.
When both machines archive one response, Drive leaves a conflict copy in the
archive too (`<id> (1).json`): the next import removes it when its bytes are the
same, and otherwise keeps and reports it, as `rebuild`, `doctor` and the page do.
Archive and quarantine names are always valid response IDs, or such a copy's name, so the data root
stays valid. Events are written before the move, so an interrupted import is
finished by the next run without a duplicate.

That check sees only this machine's view. When both machines import the same
response before Drive syncs, each writes the answer to its own event file;
`events.once_per_answer` keeps the first copy of each (profile, response ID,
kind, item), and rebuild and the page both read through it, so the answer
counts once.

There is one Form per profile (owner, 1 Dec 2026), so each person's dropdowns
list only their own profile's titles. The script sets `profile` from the Form
the response came from; the email check above still decides whether the
responder may log for it.

`write_choices` refreshes `inbox/form_choices.json`, which the Apps Script reads
on a timer to fill each Form's dropdowns: the profile tokens, each profile's
items that aren't stopped, and each profile's active issue titles
(`issues.py`), so a check-in names its issue the way the replay matches it.
It also holds the warning-sign boxes, the page's own list (`safety_rules.form_question`),
and the questions of every diary (diary_form.py), the same for everyone.
Its check-in choices start with the profile's own most used words
(`issues.active_words`), screened like text typed on the page: a word with a
listed identifier or the shape of one is left out, a masked one too, and every
word when `identities.json` can't be used (`_own_words`). Last, `reminders` holds the
days a check-in reminder falls due, per profile, and nothing about what was started
(`reminders.py`). An import writes the file, and so does a save on the Medications
and Phone queue pages once an import has made it (`refresh_choices`), unless an
event file can't be opened: then the file stays as it was.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from diagnoser import checkin_form, diaries, diary_form, events, history_form, regimen, reminders, safety_rules
from diagnoser.errors import UserError
from diagnoser.layout import PROFILE, RESPONSE_ID, phone_copies, phone_id
from diagnoser.paths import atomic_write_text, nfc
from diagnoser.scrub import Scrubber

VERSION = 1
_STALE = timedelta(hours=2)  # how long the Form may still show a name after it was corrected
ALIASES = ("mappings", "aliases.json")
SECTIONS = ("checkin", "new_issue", "med_change", "confirm_list", "quick_note")
NOTE = "phone_note"  # a quick note waiting on the Phone queue page
CHANGES = {"start": "regimen_period_started", "dose": "regimen_dose_changed", "stop": "regimen_stopped"}
PHONE_KINDS = ("checkin_logged", "issue_reported", "phone_unmatched", NOTE, *CHANGES.values(), "regimen_list_confirmed", diaries.LOGGED, diaries.HELD)
OTHER = "other (type it)"
EMPTY_LIST = "(nothing on the list)"
QUARANTINE = "quarantine"
# The answers that aren't scrubbed as they come in: names that must still match the log, and choices, dates and numbers.
# A name is scrubbed when it is queued.
UNSCRUBBED = ("item", "other", "confirmed_items", "change", "date", "severity", "stiffness", "dose_amount", "side_effect",
              "body_system", "signs")  # body_system: a Form choice, mapped to a key or dropped; signs: `_signs` scrubs what isn't a box
JOINED = ("character", "triggers")  # checkbox questions on a Form set up after Phase 3; an older Form sends text

_TS = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z")
_CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d", re.ASCII)
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_TEXT_MAX = 2000


@dataclass
class PhoneReport:
    imported: int = 0
    already: int = 0
    queued: int = 0
    notes: int = 0  # quick notes waiting for the owner on the Phone queue page
    quarantined: int = 0
    diaries_held: int = 0  # diary entries that can't be saved as they were sent, waiting on the Diaries page
    unread_diary: int = 0  # diary entries with an answer that isn't one of the choices
    unread_signs: int = 0  # check-ins with a ticked warning sign that isn't one of the boxes
    left: int = 0
    events: int = 0
    problems: list[str] = field(default_factory=list)  # response IDs and reasons, for the log only
    folded: int = 0  # Drive's identical copies removed from the archive
    copies_differ: list[str] = field(default_factory=list)  # second copies with other contents, for the log and the page
    choices_kept: bool = False  # the Form's lists were left as they were (`write_choices`)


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


def _number(answers: dict, key: str, bounds: tuple[float, float] | None = None) -> float | int | None:
    v = answers.get(key)
    if v is None or v == "":
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        raise _Bad(f"answer {key} isn't a number") from None
    if not math.isfinite(n) or n < 0 or (bounds and not bounds[0] <= n <= bounds[1]):
        raise _Bad(f"answer {key} is out of range")
    return int(n) if n.is_integer() else n


def _minutes(answers: dict, key: str) -> int | None:
    """A whole number of minutes, as the Form's stiffness question requires (owner, 1 Dec 2026); None when unanswered.

    A response from before the question was required may leave it out, so a missing answer is kept as unknown;
    an answer that isn't a whole number of minutes (up to four digits) is quarantined, never kept as text."""
    v = answers.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool) or not re.fullmatch(r"\d{1,4}", str(v).strip()):
        raise _Bad(f"answer {key} isn't a whole number of minutes")
    return int(str(v).strip())


def _signs(answers: dict, scrub: Scrubber) -> dict:
    """The check-in's warning-sign fields, None for one with nothing to say (`events.new` leaves it out)."""
    raw = answers.get("signs")
    ticked = [raw] if isinstance(raw, str) else [] if raw is None else raw
    if not isinstance(ticked, list) or not all(isinstance(t, str) for t in ticked):
        raise _Bad("answer signs isn't a list of ticked boxes")
    keys, unread = safety_rules.label_signs(ticked)
    return {"signs": keys or None, "signs_unread": [scrub(t)[:_TEXT_MAX] for t in unread] or None}


def _frequency(answers: dict) -> dict | None:
    raw = _text(answers, "frequency")
    if raw is None:
        return None
    return dict(regimen.FREQUENCIES.get(raw.casefold(), {}), text=raw)


def _near(local, utc_day: str) -> bool:
    """Whether `local` is a date within a day of the UTC one, as any time zone's is."""
    try:
        return bool(_DAY.fullmatch(local)) and abs(date.fromisoformat(local) - date.fromisoformat(utc_day)) <= timedelta(days=1)
    except (TypeError, ValueError):
        return False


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
    if obj["section"] not in SECTIONS and diary_form.by_choice(obj["section"]) is None:
        raise _Bad("unknown section")
    if not isinstance(obj.get("answers", {}), dict):
        raise _Bad("answers isn't an object")
    if "local_date" in obj and not _near(obj["local_date"], obj["submitted_at"][:10]):
        raise _Bad("local_date isn't the day it was submitted")
    if "local_time" in obj and not (isinstance(obj["local_time"], str) and _CLOCK.fullmatch(obj["local_time"])):
        raise _Bad("local_time isn't a time")
    return obj


class _Items:
    """Each profile's item names and aliases, and what the Form showed (form_choices.json)."""

    def __init__(self, root: Path):
        self.names: dict[str, dict[str, list[tuple[str, str]]]] = {}  # profile -> item -> (since when, folded name), the last one its name now
        self.on_log: dict[str, set[str]] = {}
        self.added: dict[tuple[str, str], str] = {}  # (profile, item) -> when it went on the log
        for profile, ev in events.read(root, (regimen.ADDED, regimen.RENAMED)):
            name, item = ev.get("name"), ev.get("item_id")
            if isinstance(name, str) and name.strip() and isinstance(item, str):
                if (item in self.on_log.get(profile, ())) != (ev["kind"] == regimen.RENAMED):
                    continue  # as the replay: a correction needs its item first, and an item goes on the log once
                self.names.setdefault(profile, {}).setdefault(item, []).append((str(ev.get("ts", "")), fold(name)))
                if ev["kind"] == regimen.RENAMED:
                    continue
                self.on_log.setdefault(profile, set()).add(item)
                self.added.setdefault((profile, item), str(ev.get("ts", "")))
        self.aliases = load_aliases(root)
        self.root = root

    def resolve(self, profile: str, name: str, change: str | None = None, day: str | None = None, sent: str | None = None) -> str | None:
        """The one item an answer's name means, or None: an answer is never given to one of several.

        Of several items that share the name (`sharing`), only the one that `_listed` finds for the answer (its `change`,
        `day` and when it was `sent`) is meant, and only when no other item has the name now. A start of a shared name
        means none: only the person knows whether they restart the old one. No alias decides any of this: an item's own
        name always wins over it. A name that no item has or had then is an alias, or finds the only item that ever had
        it: a phone may still show the Form from before a correction."""
        key = fold(name)
        if key == OTHER:
            return None
        found, now = self.sharing(profile, name, sent), self.named(profile, name)
        if len(found) > 1:
            found = self._listed(found, day, change, sent) if change in ("stop", "dose", "confirm_list") and isinstance(day, str) else []
            return found[0] if len(found) == 1 and (found[0] in now or not now) else None
        if found:
            return found[0]
        ever = [i for i, names in self.names.get(profile, {}).items() if key in {n for _ts, n in names}]
        return self.alias(profile, name) or (ever[0] if len(ever) == 1 else None)

    def named(self, profile: str, name: str) -> list[str]:
        """The items that have this name now."""
        return [i for i, names in self.names.get(profile, {}).items() if names[-1][1] == fold(name)]

    def sharing(self, profile: str, name: str, sent: str | None) -> list[str]:
        """The items that have this name now, then those that had it when the answer was `sent` or in the two hours before:
        the Form shows a name until its hourly refresh, and this computer's clock may be slow."""
        key, sent = fold(name), sent or ""
        try:
            since = (datetime.fromisoformat(sent) - _STALE).strftime("%Y-%m-%dT%H:%M:%S")
        except (ValueError, OverflowError):  # no time, or one no clock shows: just the names it had then
            since = sent
        then = [i for i, names in self.names.get(profile, {}).items()
                if any(n == key and ts <= sent and (until is None or until >= since)
                       for (ts, n), until in zip(names, [*(ts for ts, _n in names[1:]), None], strict=False))]
        return list(dict.fromkeys([*self.named(profile, name), *then]))

    def _listed(self, items: list[str], day: str, change: str | None, sent: str | None) -> list[str]:
        """Those that may have been taken on `day`, a planned one on its planned days only. One stopped on a day nobody
        knows wasn't, when the stop was on the log before the answer was `sent`. A list may also mean one that was never
        started: the Form shows it. The log is read afresh, as an import adds to it."""
        evs = events.read(self.root, regimen.EVENT_KINDS)
        log = regimen.replay(evs)
        before = regimen.replay([(p, ev) for p, ev in evs if str(ev.get("ts", "")) <= (sent or "")])
        over = {p["course"] for p in before.periods if p["stop_precision"] == "unknown"}
        started = {p["item_id"] for p in log.periods}
        taken = {p["item_id"] for p in log.effective() if regimen.bounds(p["start_date"], p["start_precision"])[0] <= day
                 and (p["stop_precision"] is None or regimen.bounds(p["stop_date"], p["stop_precision"])[1] > day)
                 and not (p["stop_precision"] == "unknown" and p["course"] in over)}
        return [i for i in items if i in taken or (change == "confirm_list" and i not in started)]

    def alias(self, profile: str, name: str) -> str | None:
        """The item on the profile's log that the name is a saved alias of, if any."""
        saved = self.aliases.get(profile, {}).get(fold(name))
        return saved if saved in self.on_log.get(profile, ()) else None


    def after_added(self, profile: str, item: str, ts: str) -> str:
        """`ts`, or a second past the item's own `regimen_item_added` when that came later: the replay needs the item first."""
        added = self.added.get((profile, item), "")
        if ts > added:
            return ts
        try:
            t = datetime.fromisoformat(added.replace("Z", "+00:00")).astimezone(timezone.utc).replace(microsecond=0) + timedelta(seconds=1)
        except (ValueError, OverflowError):
            return ts
        return t.isoformat().replace("+00:00", "Z")


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def fold(name: str) -> str:
    """An item name as names and aliases are matched: trimmed, single spaces, case set aside."""
    return " ".join(name.split()).casefold()


def load_aliases(root: Path) -> dict[str, dict[str, str]]:
    """profile -> {folded alias: item_id}, from mappings/aliases.json; empty when it is missing or unreadable."""
    raw = _load_json(root.joinpath(*ALIASES))
    out: dict[str, dict[str, str]] = {}
    for profile, table in (raw.items() if isinstance(raw, dict) else []):
        if isinstance(table, dict):
            out[profile] = {fold(str(k)): v for k, v in table.items() if isinstance(v, str)}
    return out


def _alias_file(root: Path, profile: str) -> tuple[dict, dict[str, str]]:
    """aliases.json as it is, and the profile's table with folded keys; a file that isn't an object of objects is refused."""
    if not re.fullmatch(PROFILE, profile):
        raise UserError("unknown profile")
    path = root.joinpath(*ALIASES)
    raw: dict = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise UserError("mappings/aliases.json isn't valid JSON, so nothing was saved") from None
    if not isinstance(raw, dict) or not all(isinstance(t, dict) for t in raw.values()):
        raise UserError("mappings/aliases.json isn't shaped as profile -> {alias: item}, so nothing was saved")
    return raw, {fold(str(k)): v for k, v in raw.get(profile, {}).items()}


def _write_aliases(root: Path, raw: dict, profile: str, table: dict[str, str]) -> None:
    raw[profile] = dict(sorted(table.items()))
    atomic_write_text(root.joinpath(*ALIASES), json.dumps(raw, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def save_alias(root: Path, profile: str, name: str, item_id: str) -> bool:
    """Save one alias under its profile (the owner's action, from the page only); False when it was already saved.

    The file is rewritten whole and atomically, keys folded and sorted, so a second save of the same alias
    changes nothing. A file that isn't a JSON object of objects is refused rather than overwritten."""
    key = fold(name)
    if not key or key == OTHER:
        raise UserError("that name can't be an alias")
    raw, table = _alias_file(root, profile)
    if table.get(key) == item_id and len(table) == len(raw.get(profile, {})):
        return False
    table[key] = item_id
    _write_aliases(root, raw, profile, table)
    return True


def remove_alias(root: Path, profile: str, name: str) -> bool:
    """Remove one of the profile's aliases (the owner's action, from the page only); False when it wasn't saved."""
    raw, table = _alias_file(root, profile)
    if table.pop(fold(name), None) is None:
        return False
    _write_aliases(root, raw, profile, table)
    return True


def _scrubbed(answers: dict, scrub: Scrubber) -> dict:
    """The answers with what was typed scrubbed (PLAN §4.2), before `_text` cuts a long one short."""
    out = {}
    for k, v in answers.items():
        if k in JOINED and isinstance(v, list):  # a checkbox question: the ticked choices, as the page writes them
            v = ", ".join(str(x).strip() for x in v if str(x).strip())
        if k not in UNSCRUBBED and fold(str(v)) not in (OTHER, *regimen.FREQUENCIES):  # the Form's own choices
            v = scrub(str(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
        out[k] = v
    return out


def to_events(resp: dict, items: _Items, scrub: Scrubber, hold: bool = False, not_empty=lambda: "") -> list[dict]:
    """The events one response becomes; raises _Bad. With `hold`, a medication change or list is queued whatever its names match.
    `not_empty()` is why a list with nothing on it can't be confirmed, or "": such an answer is queued too."""
    if diary := diary_form.by_choice(resp["section"]):
        return [diary_form.to_event(items.root, resp, diary, scrub)]
    a, ts, section = _scrubbed(resp.get("answers", {}), scrub), resp["submitted_at"], resp["section"]
    day = resp.get("local_date") or ts[:10]  # a response from before the script sent the local day has the UTC one
    base = {"via": "phone", "response_id": resp["response_id"]}
    if section == "checkin":
        fields = {k: _text(a, k) for k in ("issue", "character", "triggers", "helped", "function_note", "treatment", "notes")}
        if (fields["issue"] or "").casefold() == OTHER:  # "Other (type it)": the title is the typed one
            fields["issue"] = _text(a, "other_issue")
        return [events.new("checkin_logged", ts, **base, local_date=day, severity=_number(a, "severity", (0, 10)),
                           stiffness=_minutes(a, "stiffness"), **_signs(a, scrub), **fields)]
    if section == "quick_note":
        return [events.new(NOTE, ts, **base, local_date=day, note=_text(a, "note", True))]
    if section == "new_issue":
        return [events.new("issue_reported", ts, **base, issue=_text(a, "issue", True), onset=_text(a, "onset"), notes=_text(a, "notes"),
                           body_site=_text(a, "body_site"), body_system=history_form.key_of_label(a.get("body_system")))]
    if section == "confirm_list":
        ticked = a.get("confirmed_items")
        if not isinstance(ticked, list) or not all(isinstance(t, str) for t in ticked):
            raise _Bad("the Form showed no current list for this profile")
        ticked = [t.strip() for t in ticked if t.strip() and t.strip().casefold() != EMPTY_LIST]
        ids = [items.resolve(resp["profile"], t, "confirm_list", day, ts) for t in ticked]
        # The list the responder saw no longer matches the log, or their papers may name a medicine it lacks: the owner sorts it out.
        if hold or None in ids or len(set(ids)) < len(ids) or (not ids and not_empty()):
            return [events.new("phone_unmatched", ts, **base, change="confirm_list", date=day, item_names=[scrub(t) for t in ticked])]
        return [events.new("regimen_list_confirmed", ts, **base, date=day, items=sorted(ids))]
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
    key = "item"
    if fold(name) == OTHER and (typed := _text(a, "other")):
        key, name = "other", typed
    item = None if hold else items.resolve(resp["profile"], name, change, when, ts)
    if item is None:
        shown = _text(_scrubbed({"name": a[key]}, scrub), "name")  # from the whole answer: `name` may be cut inside an identifier
        return [events.new("phone_unmatched", ts, **base, change=change, item_name=shown, **fields)]
    return [events.new(CHANGES[change], items.after_added(resp["profile"], item, ts), **base, item_id=item, **fields)]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _archive(src: Path, dest_dir: Path, stem: str) -> bool:
    """Move src into dest_dir as <stem>.json (stem is a valid response ID); drop it if an identical copy is
    there, and number it as Drive numbers a conflict copy if a different one is (then True), so `phone_copies` keeps
    reporting it. The name always passes the layout check, whatever src was called."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{stem}.json"
    n = 1
    while dest.exists():
        if _sha(dest) == _sha(src):
            src.unlink()  # an identical copy is already archived: nothing is lost
            return False
        dest = dest_dir / f"{stem} ({n}).json"
        n += 1
    shutil.move(src, dest)
    return n > 1


def _put(rep: PhoneReport, path: Path, dest_dir: Path, stem: str | None, label: str, raw=None) -> None:
    """Archive one response file (stem None: its quarantine stem, from `raw`); a failed move or unlink is a
    problem for the log and the file stays in inbox/phone/, the run goes on, as in the other importers.
    One kept beside a different file of the same name is reported."""
    try:
        stem = stem if stem is not None else _quarantine_stem(path, raw)
        if _archive(path, dest_dir, stem):
            rep.copies_differ.append(f"{stem} in inbox/phone/, now kept beside the first in imports/phone/{dest_dir.name}/")
    except OSError:
        rep.problems.append(f"{label}: could not be moved out of inbox/phone/; left there for the next run")


def _quarantine_stem(path: Path, resp: dict | None) -> str:
    rid = resp.get("response_id") if isinstance(resp, dict) else None
    if isinstance(rid, str) and re.fullmatch(RESPONSE_ID, rid):
        return rid
    return f"q-{_sha(path)[:16]}"


def _seen(root: Path) -> set[str]:
    """Response IDs that already have an event or an archived copy."""
    ids = {str(ev["response_id"]) for _, ev in events.read(root, PHONE_KINDS) if ev.get("via") == "phone" and ev.get("response_id")}
    base = root / "imports" / "phone"
    if base.is_dir():
        ids |= {phone_id(nfc(p.name)) for p in base.glob("*/*.json") if p.parent.name != QUARANTINE}
    return ids


def _fits(root: Path, profile: str, evs: list[dict], machine: str) -> bool:
    """Whether the replay would take these events and still take every later one."""
    from diagnoser import phone_queue

    try:
        phone_queue._fits(root, profile, evs, machine)
    except UserError:
        return False
    return True


def _sent(path: Path) -> tuple[str, str]:
    """A response file's place in the import: when it was sent, then its name. One that can't be read goes first."""
    raw = _load_json(path)
    sent = raw.get("submitted_at") if isinstance(raw, dict) else None
    return (sent if isinstance(sent, str) else "", path.name)


def fold_archive(root: Path, rep: PhoneReport) -> None:
    """Remove Drive's conflict copies from the archive when the same bytes are kept beside them, and report the others."""
    same, rep.copies_differ = phone_copies(root)
    for path in same:
        try:
            path.unlink()
            rep.folded += 1
        except OSError:
            pass  # the other machine's import removed it, or Drive holds it: the next run tries again


def run_import(root: Path, machine: str, cache_db: Path | None = None) -> PhoneReport:
    """`cache_db` is the records database: without it, no list with nothing on it is confirmed (`medications.nothing_taken_refused`)."""
    from diagnoser import medications

    rep = PhoneReport()
    fold_archive(root, rep)
    inbox = root / "inbox" / "phone"
    if not inbox.is_dir():
        return rep
    allowed = responders(root)
    items = _Items(root)
    scrub = None  # loaded at the first new response, so nothing else waits on the list
    seen = _seen(root)
    quarantine = root / "imports" / "phone" / QUARANTINE
    for path in sorted(inbox.glob("*.json"), key=_sent):
        label = path.stem if re.fullmatch(RESPONSE_ID, path.stem) else "a response file"
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            # Drive may still be syncing it or hold it open: leave it for the next run, as events.read does
            rep.left += 1
            rep.problems.append(f"{label}: not readable yet; left in inbox/phone/ for the next run")
            continue
        try:
            resp = parse(raw)
        except _Bad as exc:
            rep.quarantined += 1
            rep.problems.append(f"{label}: quarantined, {exc}")
            _put(rep, path, quarantine, None, label, raw)
            continue
        rid, month = resp["response_id"], resp["submitted_at"][:7]
        if rid in seen:  # includes Drive's conflict copies, such as "<id> (1).json"
            rep.already += 1
            _put(rep, path, root / "imports" / "phone" / month, rid, rid)
            continue
        if resp["profile"] not in allowed.get(resp["email"].strip().casefold(), set()):
            rep.quarantined += 1
            rep.problems.append(f"{rid}: quarantined, the responder may not log for that profile")
            _put(rep, path, quarantine, rid, rid)
            continue
        if scrub is None:
            scrub = Scrubber.from_identities(root / "private" / "identities.json")
        try:
            with events.WRITE:  # the page may be saving a change to the same list
                evs = to_events(resp, items, scrub, not_empty=lambda: medications.nothing_taken_refused(root, resp["profile"], cache_db))  # noqa: B023 - called before the loop moves on
                if evs[0]["kind"] in regimen.EVENT_KINDS and not _fits(root, resp["profile"], evs, machine):
                    evs = to_events(resp, items, scrub, hold=True)
                for ev in evs:
                    events.append(root, resp["profile"], machine, ev)
        except _Bad as exc:
            rep.quarantined += 1
            rep.problems.append(f"{rid}: quarantined, {exc}")
            _put(rep, path, quarantine, rid, rid)
            continue
        rep.events += len(evs)
        if any(ev["kind"] == "phone_unmatched" for ev in evs):
            rep.queued += 1
            rep.problems.append(f"{rid}: a list with nothing on it can't be confirmed yet; queued" if evs[0].get("item_names") == []
                                else f"{rid}: an item matched no log entry or alias, or the entry doesn't fit the log; queued")
        if any(ev["kind"] == NOTE for ev in evs):
            rep.notes += 1
            rep.problems.append(f"{rid}: a quick note, waiting on the Phone queue page")
        if any(ev["kind"] == diaries.HELD for ev in evs):
            rep.diaries_held += 1
            rep.problems.append(f"{rid}: a diary entry can't be saved as it was sent; waiting on the Diaries page")
        elif any(diary_form.unread_count(ev) for ev in evs):
            rep.unread_diary += 1
            rep.problems.append(f"{rid}: an answer in a diary entry isn't one of the choices; shown with the entry")
        if any(ev.get("signs_unread") for ev in evs):
            rep.unread_signs += 1
            rep.problems.append(f"{rid}: a ticked warning sign isn't one of the boxes, so no rule read it; shown with the check-in")
        rep.imported += 1
        seen.add(rid)
        _put(rep, path, root / "imports" / "phone" / month, rid, rid)
    return rep


def current_items(root: Path) -> dict[str, list[dict]]:
    """Each profile's items on the log that aren't stopped: [{"id", "name"}], by name. An item whose planned dates
    have ended counts as stopped; one planned for later doesn't; one whose every start was taken back does (`Log.withdrawn`)."""
    log = regimen.replay(events.read(root, regimen.EVENT_KINDS))
    started = {p["item_id"] for p in log.periods}
    today = date.today().isoformat()
    out: dict[str, list[dict]] = {}
    for item_id, it in log.items.items():
        if log.state(item_id, today)[0] in ("current", "planned") or (item_id not in started and item_id not in log.withdrawn):
            out.setdefault(it["profile"], []).append({"id": item_id, "name": it["name_entered"]})
    return {p: sorted(v, key=lambda i: (i["name"].casefold(), i["id"])) for p, v in sorted(out.items())}


def _own_words(root: Path, tokens: list[str]) -> dict[str, dict[str, list[str]]]:
    """Each profile's own check-in words for its Form, screened as text typed on the page is (`issues._clean`, #102): a
    word with a listed identifier or the shape of one is left out (`past_words` leaves out a masked one), and every
    word when the identities list can't be used."""
    try:
        scrub = Scrubber.from_identities(root / "private" / "identities.json")
    except UserError:
        return {}
    from diagnoser.issues import active_words

    return {p: v for p, v in active_words(root, keep=lambda w: not scrub.survivors(w, free_text=True)).items() if p in tokens}


def _once(rows: list, name=lambda r: r) -> list:
    """The rows with each name once, as `fold` matches them, and none that is the Form's own "Other (type it)": Google
    refuses a question that holds a choice twice, and then no list on the Form is refreshed."""
    seen = {OTHER}
    return [r for r in rows if (key := fold(name(r))) not in seen and not seen.add(key)]


def write_choices(root: Path) -> Path | None:
    """Refresh inbox/form_choices.json for the Form's dropdowns. None, with the file left as it was, while an event file
    can't be opened: the Form's medication list is confirmed from it, and must not lack an item without a word."""
    if events.read_counted(root, ())[1]:
        return None
    path = root / "private" / "profiles.toml"
    profiles = tomllib.loads(path.read_text(encoding="utf-8")).get("profiles", {}) if path.exists() else {}
    tokens = sorted(t for t in profiles if re.fullmatch(PROFILE, t))
    from diagnoser.issues import active_systems, active_titles

    data = {"version": VERSION, "profiles": tokens, "items": {p: _once(v, lambda i: i["name"]) for p, v in current_items(root).items()},
            "issues": {p: _once(v) for p, v in active_titles(root).items() if p in tokens},
            "checkin": checkin_form.choices_payload({p: v for p, v in active_systems(root).items() if p in tokens},
                                                    _own_words(root, tokens)),
            "body_systems": [s.label for s in history_form.SYSTEMS],  # the New issue section's choices
            "diaries": diary_form.payload(),  # the sections `addDiaries` builds
            "reminders": reminders.due_days(root, tokens)}
    target = root / "inbox" / "form_choices.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return target


def refresh_choices(root: Path) -> None:
    """`write_choices` after a save on the page, so a start or a stop reaches the reminders before the next import. It
    does nothing where no import has written the file yet: that copy may have no phone Form."""
    if (root / "inbox" / "form_choices.json").is_file():
        write_choices(root)


def summary(rep: PhoneReport) -> str:
    line = (
        f"Imported {rep.imported} phone response(s) as {rep.events} event(s); {rep.queued} with an unmatched item "
        f"queued, {rep.already} already imported, {rep.quarantined} quarantined, {rep.left} not readable yet."
    )
    if rep.notes:
        line += f" {rep.notes} quick note(s) wait on the Phone queue page; none is on the log until you confirm it there."
    if rep.diaries_held:
        line += f" {rep.diaries_held} diary entry(ies) can't be saved as sent and wait on the Diaries page."
    if rep.unread_diary:
        line += f" {rep.unread_diary} diary entry(ies) have an answer that isn't one of the choices; the Diaries page shows it with the entry."
    if rep.unread_signs:
        line += (f" {rep.unread_signs} check-in(s) have a ticked warning sign that isn't one of the boxes, so no safety rule read it; "
                 "the Issues page shows it with the check-in.")
    if rep.folded:
        line += f" Removed {rep.folded} identical copy(ies) Google Drive had made in the archive."
    if rep.copies_differ:
        line += f" {len(rep.copies_differ)} second copy(ies) of a response differ from the first; both are kept and at most one is counted."
    if rep.choices_kept:
        line += " The Form's lists weren't updated: some saved entries couldn't be opened. The next import tries again."
    return line
