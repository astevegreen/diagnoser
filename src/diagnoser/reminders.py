"""The days a check-in reminder falls due, for the phone Form's script (PLAN §6.1).

The owner's rule (23 Dec 2026): one generic mail, "Time for a quick check-in", 14 days after a medicine is
started. The Google script (`phone/Reminders.gs`) sends it; this module only works out the days, and
`phone.write_choices` puts them in `inbox/form_choices.json` under `reminders`: per profile token, a plain list of
days. No start date, name, kind, item id or count goes with them, so two starts due on one day are one day there.

What counts as a start: every item on the medication log, supplements and vitamins too. The script can't tell a
phone entry's kind before it is imported, so the two sides use the one rule.

- **A course has one reminder,** 14 days after its first day. A dose change is the same course; starting again after
  a stop is a new one. The first day is the start as logged: planned dates added or replaced later never move it, or one
  start could send two mails. (An item added with planned dates and no start date is logged as starting on the first.)
- **Only an exact day counts.** A start known by month or year, or not known, has no reminder.
- **Only today and later is listed,** so an old start typed in today sends nothing.
- **A course that is over by then has none:** stopped, or its planned dates ended, on or before the day. So has one
  whose stop has no exact day but could be that early.
- **A phone start waiting on the Phone queue counts too** (`phone_unmatched`): it has left the inbox, where the script
  could see it. It doesn't when the queue holds a stop of the same name by then, or when its name is an item already
  being taken, which is no new start.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

from diagnoser import events, regimen

DAYS_AFTER = 14  # phone/Reminders.gs holds the same number; a test keeps them equal
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _due(start) -> str | None:
    """The reminder's day for an exact start day; None for anything else."""
    if not isinstance(start, str) or not _DAY.fullmatch(start):
        return None
    try:
        return (date.fromisoformat(start) + timedelta(days=DAYS_AFTER)).isoformat()
    except (ValueError, OverflowError):
        return None


def _logged(log: regimen.Log, profile: str) -> set[str]:
    """The reminder days of the profile's courses on the log, past ones included."""
    first: dict[int, dict] = {}  # course -> its first period, as logged
    for p in log.periods:
        if log.items[p["item_id"]]["profile"] == profile:
            first.setdefault(p["course"], p)
    ends = {piece["course"]: piece for piece in log.effective()}  # course -> its last period, cut to its planned dates
    out = set()
    for course, start in first.items():
        last = ends.get(course)
        if last is None:
            continue
        due = _due(start["start_date"]) if start["start_precision"] == "day" else None
        over = last["stop_precision"] is not None and due is not None and regimen.bounds(last["stop_date"], last["stop_precision"])[0] <= due
        if due and not over:
            out.add(due)
    return out


def _queued(root: Path, log: regimen.Log, profile: str) -> set[str]:
    """The reminder days of the profile's phone starts that wait on the Phone queue."""
    from diagnoser import phone, phone_queue

    entries = [ev for ev in phone_queue._open_entries(root, profile) if isinstance(ev.get("item_name"), str)]
    items = phone._Items(root)
    out = set()
    for ev in entries:
        due = _due(ev.get("date")) if ev.get("change") == "start" else None
        if due is None or items.resolve(profile, ev["item_name"], "start", ev.get("date"), ev.get("ts")) in log.open:
            continue
        name = phone.fold(ev["item_name"])
        stopped = any(o.get("change") == "stop" and phone.fold(o["item_name"]) == name and ev["date"] <= str(o.get("date")) <= due
                      for o in entries)
        if not stopped:
            out.add(due)
    return out


def due_days(root: Path, tokens: list[str], today: str | None = None) -> dict[str, list[str]]:
    """Each profile's reminder days from `today` on, in order; a profile with none is left out."""
    today = today or date.today().isoformat()
    log = regimen.replay(events.read(root, regimen.EVENT_KINDS))
    days = {p: sorted(d for d in _logged(log, p) | _queued(root, log, p) if d >= today) for p in tokens}
    return {p: v for p, v in days.items() if v}
