"""Red flags (PLAN §5.3 Safeguards, §6 M2b): the plumbing for deterministic rules.

A rule runs on every check-in and every medication change (and, in M3, before
every differential). A hit shows a banner on the Issues page, and holds the
differential for that issue until the owner acknowledges it there (§4.5: the
acknowledgement is owner-only, so it has no CLI form).

**Which rules exist, what they test and how their banners read are the
owner's call (medical), so `RULES` is empty.** The rules the owner accepts on the
page (`/safety`) are data in the event files, not code here: `safety_rules.py`
tests them, and `issues.Book` runs them beside this list, with the same hits,
acknowledgements and hold. Each rule the owner supplies is
a `Rule`: an id, the triggers it runs on, a pure test over the context, and the
banner's wording. The contexts:

- `checkin`: `{"profile", "issue", "checkin", "regimen"}`: the issue and the
  check-in as `issues.replay` holds them, and the medication log (a
  `regimen.Log`) as it stands when the check-in is logged. **`issue` is None**
  for a check-in that waits (it named no issue, or a title no issue has yet),
  so a rule must allow for that; its hit has no issue, so it holds every
  differential of the profile. When an issue claims the check-in, the rules
  run again with that issue, against the log as it stands then, and a hit of
  the same rule replaces the one without an issue; it needs its own
  acknowledgement, even when the earlier one had it. Every hit carries the
  check-in's own ts and event id;
- `regimen`: `{"profile", "issue", "event", "regimen"}`: one medication-log
  event (a start, a dose change, a stop or a corrected start date), once for
  each of the profile's issues that was active then, with the log after the event.

A hit is keyed by `<rule_id>:<event id>:<issue_id>`, so an acknowledgement
(`red_flag_acknowledged`, with that `key`) stays attached across rebuilds. An
acknowledgement counts only under the hit's own profile: the same key logged
under the other profile acknowledges nothing.
Nothing here words or interprets anything: the banner text is the rule's own.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

ACK = "red_flag_acknowledged"
TRIGGERS = ("checkin", "regimen")


@dataclass(frozen=True)
class Rule:
    rule_id: str
    triggers: frozenset[str]
    test: Callable[[dict], bool]
    banner: str


# Rules in code (medical; PLAN §5.3 lists examples, not the rules). Empty: drafts are accepted per person on `/safety`.
RULES: tuple[Rule, ...] = ()


def evaluate(trigger: str, ctx: dict, rules: tuple[Rule, ...] | None = None) -> list[Rule]:
    """The rules that fire for this trigger and context, in rule order."""
    if trigger not in TRIGGERS:
        raise ValueError("unknown red-flag trigger")
    return [r for r in (RULES if rules is None else rules) if trigger in r.triggers and r.test(ctx)]


def key(rule_id: str, event_id: str, issue_id: str | None) -> str:
    return f"{rule_id}:{event_id}:{issue_id or ''}"


def banner(rule_id: str, rules: tuple[Rule, ...] | None = None) -> str | None:
    """The rule's own banner text; None for a rule no longer in the list."""
    return next((r.banner for r in (RULES if rules is None else rules) if r.rule_id == rule_id), None)


def held(conn: sqlite3.Connection, profile_id: int, issue_id: str) -> bool:
    """Whether an unacknowledged hit holds this profile's issue's differential (M3 calls this before a run).

    A hit without an issue holds them all, as in `evidence.check_gates`."""
    return conn.execute(
        "SELECT 1 FROM red_flag_hits WHERE profile_id = ? AND (issue_id = ? OR issue_id IS NULL) AND acknowledged_at IS NULL LIMIT 1",
        (profile_id, issue_id),
    ).fetchone() is not None
