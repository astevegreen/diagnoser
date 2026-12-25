"""Safety rules the owner accepted: red flags, drug and lab signals, and the flare check (PLAN §5.2, §5.3; owner, 21 Dec 2026).

An agent drafts them (`safety_drafts.DRAFTS`); **a draft does nothing until the owner accepts it on the page**
(`/safety`), for one person at a time. No CLI command writes any of these events:

- `safety_rule_accepted`: the whole rule as `safety_drafts.resolve` made it from the owner's picks (`RULE_KEYS`), so a
  later edit of the draft never changes or stops a rule in force; `earlier` says whether it also reads the entries made
  before it was accepted. Accepting the same rule again replaces it from then on;
- `safety_rule_declined`: the owner said no to the draft as it reads now (`draft_hash`). It only marks the page;
- `safety_rule_withdrawn`: the rule raises nothing new. A banner it already raised stays until it is acknowledged.

**What a rule reads.** The boxes ticked in a check-in (`SIGNS`), and the medication log's names and dates. Never typed
text: nothing here can tell "no chest pain" from "chest pain". An empty box is not a "no", and no banner is not an
all-clear. A sign's key is stored in events, so a key is never reused for another meaning.

When a medicine is started, or its start date or planned dates change, the rules that ask about it read the check-ins
again with the new dates (owner, 25 Dec 2026), so one logged late still meets the check-ins made while it was taken. A
banner the old dates raised stays until it is acknowledged.

`issues.Book` replays the decisions among the entries in time order and calls `Rule` tests here; these rules run beside
`redflags.RULES`, never instead of it. An accepted signal is matched beside `signals.TABLE` (`signal_hits`).
An accepted flare check raises no banner: `flare` works it out for the Issues page from the severity scores.
"""

from __future__ import annotations

import calendar
import json
import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from diagnoser import events, flare, regimen, signals
from diagnoser.errors import UserError
from diagnoser.layout import PROFILE

ACCEPTED, DECLINED, WITHDRAWN = "safety_rule_accepted", "safety_rule_declined", "safety_rule_withdrawn"
EVENT_KINDS = (ACCEPTED, DECLINED, WITHDRAWN)
REPLAY_KINDS = (ACCEPTED, WITHDRAWN)  # what changes a banner or a signal: `issues.Book` and the cache read these

# The check-in's boxes, by group. Each label stands on its own, so one tick is enough to say it.
SIGN_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("Chest", (
        ("chest_pain", "Chest pain, tightness or discomfort"),
        ("chest_crushing", "Chest pain that feels crushing, squeezing or like pressure"),
        ("chest_spread", "Chest pain that spreads to an arm, the shoulder, back, neck, jaw or stomach"),
        ("chest_with", "Chest pain with breathlessness, sweating, nausea, dizziness, faintness or a racing heart"),
        ("chest_sudden", "Chest pain that came on suddenly or at rest"),
    )),
    ("Nerves", (
        ("sudden_numb", "Sudden numbness or weakness in the face, an arm or a leg"),
        ("sudden_speech", "Sudden confusion or trouble speaking"),
        ("sudden_vision", "Sudden trouble seeing"),
        ("sudden_balance", "Sudden trouble walking or loss of balance"),
        ("sudden_headache", "Sudden severe headache"),
        ("bladder_bowel", "New loss of bladder or bowel control"),
        ("saddle_numb", "New numbness around the genitals or anus"),
        ("numb_new", "New numbness or tingling that didn't come on suddenly"),
        ("weak_new", "New weakness that didn't come on suddenly"),
    )),
    ("Tendons, joints and legs", (
        ("achilles_pop", "A pop or snap felt at the back of the heel or in the calf"),
        ("achilles_push", "Pain at the back of the heel or in the calf, and can't push off or rise onto the toes"),
        ("tendon_new", "New pain, swelling or inflammation in a tendon"),
        ("joint_hot", "A joint that is hot, or is swollen and also warm or red"),
        ("calf_swollen", "A calf or leg that is swollen and also warm or red"),
    )),
    ("Whole body", (
        ("fever", "Fever or chills"),
    )),
)
SIGNS: dict[str, str] = {k: label for _g, items in SIGN_GROUPS for k, label in items}
SIGN_FIELD = "sign:"  # a box's form field is `sign:<key>`
SIGNS_TITLE = "Warning signs"  # the boxes' heading on the page and the phone Form's question; Code.gs maps it to `signs`
SIGNS_HINT = ("In an emergency, call your local emergency number now; don't wait for this page. Tick what is new or happening now. "
              "An empty box is stored as nothing said, never as a no.")
# The Form can't raise a banner, so its help text says when the ticks are read.
SIGNS_FORM_HINT = SIGNS_HINT + " This Form can't show a warning: your ticks are read only when Diagnoser imports the answer, which can be much later."
_BY_LABEL = {signals.fold(label): k for k, label in SIGNS.items()}

FLAG, SIGNAL, FLARE = "flag", "signal", "flare"
WINDOW_UNITS = ("weeks", "months")
RULE_KEYS = ("rule_id", "draft_hash", "rule_kind", "title", "condition", "picks", "picked", "numbers", "earlier", "clauses", "signal", "flare", "sources")

_RULE_ID = re.compile(r"sr-[a-z0-9]+(?:-[a-z0-9]+)*")
_KEY = re.compile(r"[a-z][a-z0-9_]{0,40}")
_HASH = re.compile(r"[0-9a-f]{16}")
_URL = re.compile(r"https?://\S+")
_TEXT_MAX = 2000
_LAST = "9999-12-31"
_MCG = {"mcg": 1, "ug": 1, "µg": 1, "μg": 1, "microgram": 1, "micrograms": 1, "mg": 1000, "milligram": 1000, "milligrams": 1000,
        "g": 1_000_000, "gram": 1_000_000, "grams": 1_000_000}


# ---- the shape of an accepted rule ----------------------------------------------------------------------------


def _need(ok: bool, what: str) -> None:
    if not ok:
        raise UserError(f"an accepted safety rule doesn't fit: {what}")


def _is_text(x: Any) -> bool:
    return isinstance(x, str) and bool(x.strip()) and len(x) <= _TEXT_MAX


def _texts(x: Any) -> bool:
    return isinstance(x, list) and all(_is_text(t) for t in x)


def _keys(x: Any) -> bool:
    return isinstance(x, list) and all(isinstance(k, str) and _KEY.fullmatch(k) for k in x)


def _count(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and x > 0


def _sources(x: Any) -> bool:
    return isinstance(x, list) and bool(x) and all(
        isinstance(s, dict) and _is_text(s.get("body")) and _is_text(s.get("document")) and _count(s.get("year"))
        and isinstance(s.get("url"), str) and bool(_URL.fullmatch(s["url"]))
        and isinstance(s.get("mark", ""), str) for s in x)


def check_rule(ev: Mapping[str, Any]) -> dict:
    """The accepted rule an event holds, as `RULE_KEYS`, or UserError naming what is wrong. Only the shape is checked, so
    a rule accepted under an older table of drafts or signs stays in force."""
    r = {k: ev.get(k) for k in RULE_KEYS}
    _need(isinstance(r["rule_id"], str) and bool(_RULE_ID.fullmatch(r["rule_id"])), "its id")
    _need(isinstance(r["draft_hash"], str) and bool(_HASH.fullmatch(r["draft_hash"])), "its draft's hash")
    _need(r["rule_kind"] in (FLAG, SIGNAL, FLARE), "its kind")
    _need(r["rule_kind"] == FLARE or r["flare"] is None, "its scores")
    _need(_is_text(r["title"]) and _is_text(r["condition"]), "its title or condition")
    _need(isinstance(r["picks"], dict) and all(isinstance(v, str) for v in r["picks"].values()), "its picks")
    _need(isinstance(r["numbers"], dict) and all(_count(v) for v in r["numbers"].values()), "its numbers")
    _need(_texts(r["picked"]), "its picks' wording")
    _need(isinstance(r["earlier"], bool), "whether it reads earlier entries")
    _need(_sources(r["sources"]), "its sources")
    if r["rule_kind"] == FLAG:
        _need(r["signal"] is None and isinstance(r["clauses"], list) and bool(r["clauses"]), "its triggers")
        for c in r["clauses"]:
            _need(isinstance(c, dict) and isinstance(c.get("clause_id"), str) and bool(_KEY.fullmatch(c["clause_id"])), "a trigger's id")
            _need(c.get("on") in ("checkin", "regimen") and _is_text(c.get("message")), "a trigger's entry or message")
            _need(isinstance(c.get("ours", ""), str), "a trigger's note on its wording")
            _need(_keys(c.get("signs")) and bool(c["signs"]) and _keys(c.get("also")) and _keys(c.get("unless")), "a trigger's boxes")
            _need(_texts(c.get("drugs")) and (c["on"] == "checkin" or bool(c["drugs"])), "a trigger's medicines")
            w = c.get("window")
            _need(w is None or (isinstance(w, dict) and _count(w.get("n")) and w.get("unit") in WINDOW_UNITS), "a trigger's window")
    elif r["rule_kind"] == FLARE:
        _need(not r["clauses"] and r["signal"] is None and flare.fits(r["flare"]), "its scores")
        for part in (r["flare"][flare.UNUSUAL], r["flare"][flare.CHANGE]):
            _need(isinstance(part, dict) and _is_text(part.get("text")) and isinstance(part.get("ours"), str) and _texts(part.get("picked"))
                  and _sources(part.get("sources")), "a check's text or sources")
    else:
        s = r["signal"]
        _need(not r["clauses"] and isinstance(s, dict) and _texts(s.get("ingredients")) and bool(s["ingredients"]), "its ingredients")
        _need(_texts(s.get("rxcuis")) and _texts(s.get("loincs")) and _is_text(s.get("effect")), "its codes or effect")
        _need(isinstance(s.get("ours", ""), str), "its note on its wording")
        _need(s.get("above_mcg") is None or _count(s["above_mcg"]), "its dose")
    return r


# ---- the owner's decisions ------------------------------------------------------------------------------------


@dataclass
class Decisions:
    """One person's decisions now. `rules` are in force; `declined` maps a rule id to the draft hash and day declined."""

    rules: dict[str, dict] = field(default_factory=dict)  # rule_id -> the rule, with `accepted_at` and `event_id`
    declined: dict[str, dict] = field(default_factory=dict)
    withdrawn: dict[str, str] = field(default_factory=dict)  # rule_id -> when, until it is accepted or declined again
    skipped: int = 0

    def apply(self, ev: Mapping[str, Any]) -> None:
        kind, ts = ev.get("kind"), str(ev.get("ts") or "")
        try:
            if kind == ACCEPTED:
                r = check_rule(ev)
                self.rules[r["rule_id"]] = r | {"accepted_at": ts, "event_id": str(ev.get("id") or "")}
                self.declined.pop(r["rule_id"], None)
                self.withdrawn.pop(r["rule_id"], None)
            elif kind in (DECLINED, WITHDRAWN):
                rid = ev.get("rule_id")
                _need(isinstance(rid, str) and bool(_RULE_ID.fullmatch(rid)), "its id")
                if kind == WITHDRAWN:
                    if self.rules.pop(rid, None):
                        self.withdrawn[rid] = ts
                elif rid not in self.rules:  # a rule in force is only ever switched off by withdrawing it
                    self.declined[rid] = {"draft_hash": str(ev.get("draft_hash") or ""), "at": ts}
                    self.withdrawn.pop(rid, None)
        except UserError:
            self.skipped += 1

    @property
    def flags(self) -> list[dict]:
        return [r for _i, r in sorted(self.rules.items()) if r["rule_kind"] == FLAG]

    @property
    def signals(self) -> list[dict]:
        return [r for _i, r in sorted(self.rules.items()) if r["rule_kind"] == SIGNAL]


def flare_rule(d: Decisions | None) -> dict | None:
    """The flare check in force, if there is one."""
    return next((r for _i, r in sorted(d.rules.items()) if r["rule_kind"] == FLARE), None) if d else None


def replay(evs: Iterable[Mapping[str, Any]]) -> Decisions:
    d = Decisions()
    for ev in evs:
        d.apply(ev)
    return d


def _profile(token: str) -> str:
    if not isinstance(token, str) or not re.fullmatch(PROFILE, token):
        raise UserError("that isn't a profile token")
    return token


def decisions_now(root: Path, profile: str) -> Decisions:
    """A profile's decisions from its event files, so one shows before the next rebuild."""
    return replay(ev for _, ev in events.read(root, EVENT_KINDS, _profile(profile)))


def cached(conn: sqlite3.Connection, profile_id: int) -> Decisions:
    """A profile's decisions as the cache holds them."""
    marks = ", ".join("?" * len(EVENT_KINDS))
    return replay(json.loads(p) for (p,) in conn.execute(
        f"SELECT payload FROM events WHERE profile_id = ? AND kind IN ({marks}) ORDER BY ts, day, machine, seq, id",
        (profile_id, *EVENT_KINDS)))


def _write(root: Path, profile: str, machine: str, kind: str, **fields) -> dict:
    """Append one decision, stamped after everything the issues' replay reads, so it takes its place after them."""
    from diagnoser import issues
    from diagnoser.medications import _stamps

    ts = _stamps(root, _profile(profile), 1, tuple(dict.fromkeys((*issues.REPLAY_KINDS, *EVENT_KINDS))))[0]
    ev = events.new(kind, ts, **fields)
    events.append(root, profile, machine, ev)
    return ev


def accept(root: Path, profile: str, machine: str, rule: Mapping[str, Any]) -> dict:
    """The page's Accept: put a resolved rule (`safety_drafts.resolve`) in force for one person."""
    if extra := set(rule) - set(RULE_KEYS):
        raise UserError(f"a safety rule has no {', '.join(sorted(map(str, extra)))}")
    return _write(root, profile, machine, ACCEPTED, **check_rule(rule))


def decline(root: Path, profile: str, machine: str, rule_id: str, draft_hash: str) -> dict:
    if rule_id in decisions_now(root, profile).rules:
        raise UserError("that rule is in force for this person; withdraw it first")
    return _write(root, profile, machine, DECLINED, rule_id=rule_id, draft_hash=draft_hash)


def withdraw(root: Path, profile: str, machine: str, rule_id: str) -> dict:
    if rule_id not in decisions_now(root, profile).rules:
        raise UserError("that rule isn't in force for this person")
    return _write(root, profile, machine, WITHDRAWN, rule_id=rule_id)


# ---- what a check-in's boxes say --------------------------------------------------------------------------------


def form_signs(form: Mapping[str, Any]) -> list[str]:
    """The boxes a check-in form ticked, in the list's order. An unknown box is refused, never dropped silently."""
    ticked = {k[len(SIGN_FIELD):] for k, v in form.items() if isinstance(k, str) and k.startswith(SIGN_FIELD) and v}
    if ticked - set(SIGNS):
        raise UserError("a warning-sign box isn't on the list; reload the page")
    return [k for k in SIGNS if k in ticked]


def label_signs(ticked: Iterable[str]) -> tuple[list[str], list[str]]:
    """(the boxes the phone's ticked labels name, in the list's order; the ticked texts that aren't a box's label). A label
    matches whole, spacing and case aside, so nothing is guessed into a box, and what isn't one is handed back."""
    texts = dict.fromkeys(t.strip() for t in ticked if t.strip())
    named = {_BY_LABEL.get(signals.fold(t)) for t in texts}
    return [k for k in SIGNS if k in named], [t for t in texts if signals.fold(t) not in _BY_LABEL]


def event_signs_unread(ev: Mapping[str, Any]) -> list[str]:
    """The texts a phone check-in ticked that aren't one of the boxes. No rule reads them; the page shows them."""
    raw = ev.get("signs_unread")
    return [t for t in raw if isinstance(t, str) and t.strip()] if isinstance(raw, list) else []


def form_question() -> dict:
    """The boxes for `form_choices.json`: the phone Form's question, its help text and its choices, the page's own labels."""
    return {"label": SIGNS_TITLE, "help": SIGNS_FORM_HINT, "choices": list(SIGNS.values())}


def event_signs(ev: Mapping[str, Any]) -> list[str] | None:
    """A check-in event's ticked boxes; None when they aren't a list of keys. A key the list no longer has is kept."""
    raw = ev.get("signs")
    if raw is None:
        return []
    return list(dict.fromkeys(raw)) if _keys(raw) else None


def labels(signs: Iterable[str]) -> list[str]:
    return [SIGNS.get(k, k) for k in signs]


# ---- the tests a rule runs ----------------------------------------------------------------------------------------


def boxes_fit(clause: Mapping[str, Any], signs: Iterable[str]) -> bool:
    """One of `signs`, one of `also` when it names any, and none of `unless`."""
    have = set(signs)
    return bool(have & set(clause["signs"])) and (not clause["also"] or bool(have & set(clause["also"]))) and not have & set(clause["unless"])


def item_matches(item: Mapping[str, Any], drugs: Iterable[str]) -> bool:
    """Whether a log item is one of these medicines: a name standing as whole words in the item's name or one of its
    ingredients ("ciprofloxacin" in "Ciprofloxacin 500 mg tablet"; "ofloxacin" isn't in "levofloxacin")."""
    names = [item["name_entered"], *(i["name"] for i in item["rxcui_ingredients"])]
    words = [f" {' '.join(re.findall(r'[^\W_]+', signals.fold(n)))} " for n in names]
    return any(f" {' '.join(re.findall(r'[^\W_]+', signals.fold(d)))} " in w for d in drugs for w in words)


def window_end(stop: str, window: Mapping[str, Any]) -> str:
    """The last day still inside a window that starts on `stop` (the first day no longer taken)."""
    d = date.fromisoformat(stop)
    try:
        if window["unit"] == "weeks":
            return (d + timedelta(weeks=window["n"])).isoformat()
        months = d.year * 12 + d.month - 1 + window["n"]
        y, m = divmod(months, 12)
        return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1])).isoformat()
    except (OverflowError, ValueError):
        return _LAST


def taken_near(log: regimen.Log, profile: object, drugs: Iterable[str], day: str, window: Mapping[str, Any] | None) -> bool:
    """Whether the log may have one of `drugs` taken on `day`, or ended no longer before it than `window`. A date known
    only to the month or year, or not at all, counts as the day that keeps the rule on, but never a day before the
    stop of the item's course before it. The log checks a start against that same day, so no start it took is ruled out."""
    mine = {i for i, item in log.items.items() if item["profile"] == profile and item_matches(item, drugs)}
    since: dict[int, str] = {}  # course -> the earliest day the stop of the item's course before it can mean
    last: dict[str, dict] = {}  # item id -> its period before this one
    for p in log.periods:
        prev = last.get(p["item_id"])
        if p["course"] not in since:
            since[p["course"]] = regimen.bounds(prev["stop_date"], prev["stop_precision"])[0] if prev else ""
        last[p["item_id"]] = p
    for p in log.effective():
        if p["item_id"] not in mine or max(regimen.bounds(p["start_date"], p["start_precision"])[0], since[p["course"]]) > day:
            continue
        if not p["stop_precision"]:
            return True
        stop = regimen.bounds(p["stop_date"], p["stop_precision"])[1]
        if day < stop or (window and day <= window_end(stop, window)):
            return True
    return False


def checkin_day(c: Mapping[str, Any]) -> str:
    """The check-in's day for a rule: its own, else the UTC day of its time, so any machine's rebuild gives the same."""
    return c.get("local_date") or str(c.get("ts") or "")[:10]


def checkin_clauses(rule: Mapping[str, Any], profile: object, checkin: Mapping[str, Any], log: regimen.Log) -> list[dict]:
    """The rule's clauses that a check-in trips."""
    return [c for c in rule["clauses"] if c["on"] == "checkin" and boxes_fit(c, checkin.get("signs") or ())
            and (not c["drugs"] or taken_near(log, profile, c["drugs"], checkin_day(checkin), c.get("window")))]


def start_clauses(rule: Mapping[str, Any], item: Mapping[str, Any], signs: Iterable[str]) -> list[dict]:
    """The rule's clauses that starting `item` trips, given the boxes ticked so far on one open issue."""
    return [c for c in rule["clauses"] if c["on"] == "regimen" and item_matches(item, c["drugs"]) and boxes_fit(c, signs)]


# ---- signals --------------------------------------------------------------------------------------------------------


def citation(sources: Iterable[Mapping[str, Any]]) -> str:
    return "; ".join(f"{s['body']}, {s['document']}, {s['year']}, {s['url']}" for s in sources)


def as_signal(rule: Mapping[str, Any]) -> signals.Signal:
    s = rule["signal"]
    return signals.Signal(rule["rule_id"], frozenset(s["ingredients"]), s["effect"], citation(rule["sources"]),
                          frozenset(s["rxcuis"]), frozenset(s["loincs"]))


def daily_mcg(period: Mapping[str, Any]) -> float | None:
    """A period's dose in micrograms a day, or None when the amount, the unit or how often isn't known."""
    freq = period.get("frequency")
    if isinstance(freq, str):
        try:
            freq = json.loads(freq)
        except ValueError:
            return None
    amount, unit = period.get("dose_amount"), _MCG.get(signals.fold(period.get("dose_unit") or ""))
    if amount is None or unit is None or not isinstance(freq, dict):
        return None
    if freq.get("per_day"):
        return amount * unit * freq["per_day"]
    return amount * unit if freq.get("every_days") else None  # the dose on a day it is taken


def dose_counts(rule: Mapping[str, Any], ingredients: list[dict], period: Mapping[str, Any]) -> bool:
    """Whether a period counts for a signal with a dose limit. Only a dose known to be at or below it is left out: a dose
    not known, or one of a product with several ingredients (the log holds one dose for all of them), still counts."""
    limit = rule["signal"].get("above_mcg")
    if limit is None or len(ingredients) != 1:
        return True
    dose = daily_mcg(period)
    return dose is None or dose > limit


def signal_hits(items: list[dict], rules: Iterable[Mapping[str, Any]]) -> list[dict]:
    """`signals.hits` for accepted signals. An item may carry its `periods`; one whose every dose is known to be at or
    below a signal's limit doesn't match it."""
    out = []
    for r in rules:
        counted = [i for i in items if not i.get("periods") or any(dose_counts(r, i["ingredients"], p) for p in i["periods"])]
        out += signals.hits(counted, (as_signal(r),))
    return out
