"""`diagnoser context <issue>`: the evidence bundle a differential works from (PLAN §5.3, steps 1 and 2).

Code picks the evidence, not the model: the same records give the same bundle,
and `context_hash` names it, so `record-differential` can tell whether the
model worked from the records as they are. Everything comes from the cache.

**Before anything is printed**, in this order:

1. the cache must hold the owner's latest entries: an issue, medication,
   ruling or document event the cache lacks refuses the command until
   `rebuild` has run, so a ruling typed a minute ago is never missed;
2. **the stale-log gate:** the profile's medication list must have been
   confirmed within `medications.STALE_DAYS` days. Only the page and the Form
   confirm it; nothing here does;
3. **the red-flag hold:** the rules run again over the profile's events (as
   they are now, with today's rule list), and an unacknowledged hit on this
   issue refuses the command until the owner acknowledges it on the page.

**What the bundle holds.** Each row a hypothesis may cite has a `ref`
(`<table>/<id>`):

- `issue` and `checkins`: the issue, its onset and body system, and every
  check-in; `checkins_note` says that a field left empty wasn't recorded, which
  is not the same as absent;
- `history`: the owner's answers to the issue's history questions and to the
  clarifying questions agents asked (`history_form.py`), each citable
  (`issue_answers/<id>`); the history questions nobody answered
  (`not_answered`), the clarifying questions still open (`open_questions`) and
  the ones the owner set aside (`declined`), none of them citable: an
  unanswered question is unknown, never a no. A run asks no `declined`
  question again;
- `labs`: for each test, its newest results and how many there are in all, as the
  owner chose for the issue on the Issues page (owner, 10 Dec 2026): every test, or
  only the tests the owner picked, the newest `per_test` of each. An issue with no
  choice gets every test, the newest `LABS_PER_TEST` of each. Which labs matter to
  an issue is a medical call, so code leaves nothing out for relevance; only the
  owner does. `labs_choice` says which applied, `per_test`, and how many tests a
  pick `left_out`, so a run knows when the owner filtered. A pick names a test by
  its key (`lab_tests`) and still matches it by its printed name or LOINC code, so
  a test mapped to a code after the pick stays in. Each result carries its `set_range`, its verdict against the
  range the owner set for the test (PLAN §6.5), as `set_ranges.for_agents` gives it: the owner's own verdict
  (their choice, 10 Dec 2026), except that a test with a range conditioned on pregnancy or menopause is judged
  from `person` alone, so no verdict dates a period; never a range id, age band or condition. `set_range_note`
  says how to read it. `imaging` and `conditions`: all of them;
- `measurements`: the values that aren't lab results (`measurements.py`): body scans, bone density, gut microbiome
  reports, sizes on an image, vital signs, the numbers of heart, lung, sleep, nerve, hearing, eye, EEG, allergy skin, bladder, gut and balance tests. Each measure at one site by one method (a vital sign: in one setting and
  position too) gives its newest `MEASURED_PER_SERIES`, a
  reading printed in several reports once, and each document at most `MEASURED_PER_DOC` of a kind in printed order;
  `not_listed` counts the rest of each, which `doc` shows. The measurements of a document holding a fetal or
  obstetric one are never here, and `note` says so without saying whether there are any;
- `home_readings`: the vital signs and blood glucose the owner typed on Trends (`home_readings.py`), newest first, each marked `typed_by`
  `owner`, the newest `HOME_PER_SERIES` of each `name`, arm, position and device; `not_listed` counts the rest, which
  `query` shows, and `unread` the entries this version can't read. A removed reading is in neither;
- `family_history`: every relative's illness the records name, by relation only (`family.py`), the ones a document says
  a relative doesn't have included; `note` says these are never the person's own;
- `questionnaires`: every printed score (`questionnaires.py`), its maximum and severity only as printed, never an answer
  to a single question. `cultures`, and `susceptibilities`: what each culture grew, and each antibiotic with the
  organism it was tested against (`cultures.py`). Those of a pregnancy are left out as a scan's measurements are;
- `medications`: every item active as of the bundle's day, and every item
  active, started, stopped or changed from 12 months before the onset through
  the onset (PLAN §5.3, with §5.2's `regimen_near` for what "changed" covers),
  with all its periods. Both ends count: a stop on the window's first day or a
  start on the onset day is in. An item that only began or ended after the
  onset and isn't active now is out. An open period dated ahead is active (the
  phone's dates are UTC, and a year can be mistyped). An onset known to a
  month or year counts from its first day to its last; with no onset, every
  item is in. This is the list `regimen_review` must cover. `not_started`
  items (added, no period) are in too. A period of a course the owner gave
  planned dates is cut to them (`regimen` docstring) and carries them as
  `planned_ranges`: a stop on the day after a range's last day is the plan's
  end, not a logged stop, and a piece dated ahead isn't active;
- `labels`: the filtered excerpt for each ingredient, with the note saying
  what was filtered; an ingredient without a cached label says so;
- `symptoms`: what the documents say the person felt, as each tells it, with who wrote the document: the ones the owner
  put in this issue (`issue_symptoms`). `other_symptoms`: every other one the documents tell of, with the issues it is in
  if any (`in_issues`), so an old symptom shows even when nobody made an issue of it (owner, 24 Dec 2026). The `ideas` of
  a document (what somebody suspects or suggested) are never here, nor counted;
- `other_issues`: the profile's other issues, active and closed, with their dates; never their check-ins or notes;
- `allergies` (one with `certainty` `suspected` isn't confirmed; `allergies_unchecked` says that one may be missing), `pgx_phenotypes`, `pgx_drug_links`;
- `genome_findings`: the Genome reports beyond the PGx card, as `genome_reports.findings` lists them (a curated
  set of columns, values as written, at most `genome_reports.LISTED` rows per report and per variant bucket with
  a count of the rest), with the imported set's date and hash; or says that none is imported. Nothing is picked
  for relevance;
- `wearable`: weekly activity totals, and each daily metric's weekly mean, for
  the 12 months before the onset and the last `RECENT_WEEKS` weeks. A week's
  `differs` lists the days another source's value was outside its limits of
  agreement with the preferred source's (`biometrics.beside`), both values
  given: the days only, so the bundle stays small. Flares aren't marked:
  the flare check stays on the page (`flare.py`);
- `exclusions`: the active ones, profile-wide and this issue's;
- `signals`: the hits of the signal table (empty) and of the signals the owner accepted for this person (`safety_rules.py`).
- `checkins`: a check-in with warning-sign boxes ticked lists them as `ticked`, in the boxes' fixed wording.

The check in step 1 covers the issue, check-in, medication, red-flag and ruling
events, the ones that change which document rows count (a document verified or
corrected, one dismissed, taken out as somebody else's or put back, a row dropped
or restored, a de-dup decision), and the set-range
decisions that change how a lab result is judged (`set_ranges.EVENT_KINDS`: a
range accepted, changed or withdrawn, a test kept on its printed range, a
pregnancy or menopause period, a fasting mark), and the home readings typed,
removed or brought back. Anything else (a mapping, a
file written without an event) is in the bundle after the next `rebuild`.

**Left out:** facility, clinician, prescriber, the medication notes, and source
file names. Every text passes the agent scrubber, and a number that is a known
identifier is masked. The owner's notes and reasons on issues, check-ins,
periods and exclusions are in, because they are the history §5.3 asks for: the
scrubber can't catch a name there that neither the identities file nor
`private/profiles.toml` lists.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from diagnoser import (allergy_log, biometrics, differentials, events, genome_reports, history_form, home_readings, issues, labels, medications, older_imports, regimen, rowdrop,
                       rowkey, safety_rules, set_ranges, signals, trust, versioning)
from diagnoser.agent_scrub import for_agents
from diagnoser.errors import GateRefused, UserError
from diagnoser.measurements import VITAL
from diagnoser.scrub import MASK, Scrubber

VERSION = 18  # 2: the issue's body system, `history`, `checkins_note`; 3: a weekly metric's `differs`; 4: `labs_choice`; 5: a period's `planned_ranges`; 6: a lab result's `set_range` and `set_range_note`; 7: `set_range` is the owner's own verdict (both 10 Dec 2026); 8: `measurements`; 9: vital signs in it, `immunizations`, `procedures`; 10: `home_readings`; 11: `family_history`, and the numbers of heart, lung, sleep, nerve, hearing and eye tests in `measurements`; 12: `questionnaires`, `cultures`, `susceptibilities`; 13: EEG, allergy skin, bladder, gut and balance tests in `measurements`; 14: `symptoms`, and an allergy's `certainty`; 15: `other_issues`, `other_symptoms`, an issue's `ended`, and in `symptoms` only this issue's; 16: `reading_trust` and row-level `trust`; 17: a row's `trust` may be `not_checked`, and a mapped table's rows are `imported`; 18: `allergies_unchecked`
SCHEMA_VERSION = "m1.19-papers-compared"  # the cache layout this bundle reads; `rebuild.SCHEMA_VERSION` must equal it
MEASURED_PER_SERIES = 5  # the newest readings of one measure at one site by one method
MEASURED_PER_DOC = 60  # of one kind from one document: a microbiome report can print hundreds of rows
HOME_PER_SERIES = 30  # the newest typed readings of one sign, arm, position and device: about two weeks, morning and evening
MEASUREMENTS_NOTE = (
    "Values that aren't lab results, as the reports print them. `method` is the device or technique: a value from one method, "
    "device or site is never comparable with another's, and a row with no `method` didn't print one. Only a printed range is "
    "given, never a verdict. `not_listed` counts what a report holds beyond the rows here; `uv run diagnoser doc <doc_id>` shows "
    "them, but only a row listed here can be cited. Measurements of a pregnancy scan are never included, whether or not there "
    "are any, so never read their absence as meaning anything. A `vital_sign` was taken in the `setting` its report names: a home "
    "reading and a clinic one are never one series, and with no `setting` the report didn't say. A blood pressure is two rows, "
    "systolic and diastolic. The results of a test (`kind` ending in `_test`) say in `section` "
    "what they were measured under, such as after a bronchodilator, at peak exercise, upright or at 4 h: two of those are never one series. "
    "An `allergy_skin_test` row is one allergen's result in that test, never an allergy: only `allergies` says what the records call "
    "one, so never write a positive skin test as an allergy. A row that says control, histamine or saline is the test's own control, "
    "not an allergen. A grade such as 2+ is as printed: never turn it into a size. The conclusion of a test is in its document's "
    "notes, which `uv run diagnoser doc <doc_id>` shows, or, for one made with images or a tracer, in `imaging`."
)
ALLERGIES_UNCHECKED = (
    "An older version of Diagnoser imported a health-record file that may hold an allergy missing from `allergies`, and nobody has "
    "checked it yet. Never read the list as complete: say so wherever an allergy matters."
)
HOME_READINGS_NOTE = (
    "Vital signs and blood glucose the person took at home and typed in themselves (`typed_by` `owner`): no report prints them and nobody checked "
    "them, so say a reading is home-typed wherever you lean on one. `measured_at` is their local time. A blood pressure is two "
    "rows, systolic then diastolic. `site` is the arm; a row with no `site`, `position` or `device` didn't say. Never join them "
    "with clinic readings or across devices, and give no verdict. A blood glucose is from a home meter, never a lab result: don't "
    "join it with a glucose in `labs`; its `name` says when it was taken if the person did ('Blood glucose, fasting'). A document in `measurements` may hold the same reading: count it "
    "once. `not_listed` counts older ones, which `query` shows (the `home_readings` table), but only a row listed here can be "
    "cited. `unread` counts entries this version can't read. No reading typed doesn't mean none was taken."
)
IMMUNIZATIONS_NOTE = (
    "Every vaccination the records name, as printed. Only `status` `given` was given: `not_given` was refused, deferred or otherwise "
    "not given. `given_at` has the precision printed, a year alone included; with none, the date isn't known. A vaccine missing "
    "here may have been given: never read its absence as not given."
)
PROCEDURES_NOTE = (
    "Every procedure the records name, as printed. Only `status` `done` was done: `planned` was still ahead when the document was "
    "written and `not_done` was refused, cancelled or not done, so neither is evidence of a result. `done_at` has the precision "
    "printed, a year alone included; with none, the date isn't known, and `doc_date` is only the document's. A procedure missing here may "
    "have been done: never read its absence as not done."
)
FAMILY_NOTE = (
    "Illnesses of the person's relatives, never the person's own: say whose it is wherever you lean on one, and never read a row as a "
    "diagnosis or a symptom of the person. `relation` is the relative, and `family` means the document named no one. `status` `present` "
    "says the relative has or had it, `absent` that the document says they don't. `onset_age` and `death_age` are the relative's ages as "
    "printed; `death_age` is given only where this illness was the cause. An illness or a relative missing here wasn't recorded: never "
    "read that as absent. Two documents may give the same illness of the same relative: count it once."
)
SCORES_NOTE = (
    "Scores of questionnaires the person filled in, as printed. `score_max` and `severity` are there only when the document prints "
    "them: a row without one didn't, so never supply a maximum or a severity band. A row with no `subscale` is the total. A score with a "
    "% sign, or out of another maximum, isn't comparable with one without. The answers to single questions aren't stored: never infer "
    "one from a score, and never read its absence as an answer. With no `answered_at` the day isn't known; `doc_date` is only the "
    "document's. Two documents may print the same score: count it once."
)
CULTURES_NOTE = (
    "What each culture grew, a row per organism, or the report's own words in `result` when it names none. A culture that grew nothing "
    "says so only for its sample and its day. `growth` is the amount as printed. A test for one named germ, such as a PCR, is in `labs`. "
    "A culture missing here may have been done."
)
SUSCEPTIBILITIES_NOTE = (
    "One antibiotic against one organism, which the row itself names in `organism` (and `isolate` when the report numbers two): never "
    "carry a result over to another organism. `value_raw` is the MIC or the zone size, by `method` and `unit_raw`; `result` is S, I, R, "
    "SDD or NS as printed. A row with no `result` didn't print one: never supply one from the value."
)
LABS_PER_TEST = issues.LABS_PER_TEST  # the newest results of each test when the owner hasn't chosen
SYMPTOMS_NOTE = (
    "What the documents say the person felt, one row for each symptom of a document, in its words: `onset` and `ended` as written, and an "
    "empty field wasn't told. `authored_by` says who wrote the document: `self` or `ai` means the person's own account, which nobody "
    "examined, so say so wherever you lean on one; in an `ai` document only what the person told the AI is a row, never what the AI said. "
    "The same symptom told in two documents is two rows: count it once. `symptoms` holds the ones the person said are part of this issue; "
    "the rest are in `other_symptoms`. No row doesn't mean the person didn't have it."
)
OTHER_SYMPTOMS_NOTE = (
    "Every other symptom the documents tell of, read as `symptoms` is. None is in this issue now: the person never put it here, or took it "
    "out again. Neither says that it has nothing to do with this issue: one with `in_issues` is part of those issues, the rest are in none. An old one, or one that is over, can still "
    "matter here."
)
OTHER_ISSUES_NOTE = (
    "The person's other issues, each a problem of its own that they follow or followed. `status` `closed` means they closed it: `ended` is when "
    "it was over, if they said, and with no `ended` that isn't known. A date has the precision given, a year alone included. That an issue is "
    "listed says nothing of a link with this one. No other issue doesn't mean the person had no other problem."
)
LABS_NOTE = {
    "every_test": "Every test in the records is in `labs`, each with its newest `per_test` results; `results` counts them all.",
    "owner_picked": ("The owner picked the tests that count for this issue: `labs` holds only those, each with its newest `per_test` "
                     "results, and `left_out` other tests with results in the records aren't shown. A test missing from `labs` may "
                     "have been done: never read its absence as normal or as not done."),
}
SET_RANGE_NOTE = (
    "Each lab result's `set_range` is its verdict against the range the owner set for the test (\"My set range\"), beside the "
    "lab's printed range and flag, never instead of them. `status` is `within`, `above` or `below`; `not_outside` (a value "
    "given as below or above a number, not provably outside); `cant_judge`, with `missing` naming what would settle it; or "
    "`printed`: no set range applies, `printed_reason` says why, and the lab's printed range stands. A verdict that names a "
    "range gives its `kind`, `body` and `source_year`, `changed` when the owner changed its numbers, and its bounds in the "
    "result's `unit_std`. A verdict is the owner's own, judged with the person's age on the collection day: one in the birth "
    "month of the year the person reached a band's edge age is `cant_judge` for the `exact age`. The exception is a "
    "test with a range that depends on pregnancy or menopause: its results are worked out from `person` alone, so one from "
    "the year the person reached a band's edge age is `cant_judge` for the `birth month`, a band's bounds aren't given, and "
    "the conditioned range is never judged, even where the owner's own view judges it. A `cant_judge` is unknown, never normal."
)
CHECKINS_NOTE = ("A check-in field left empty wasn't recorded that day; it doesn't mean the symptom was absent. "
                 "Cite a check-in only for what it says.")
HISTORY_NOTE = ("`answers` are the owner's own statements: an answer of \"no\" is a pertinent negative, \"not sure\" is unknown. "
                "Every question in `not_answered`, `open_questions` and `declined` is unknown: never read it as a no. "
                "Never ask a `declined` question again.")
RECENT_WEEKS = 12
WEARABLE_NOTE = ("Flares aren't marked in this bundle. "
                 "A weekly metric's `differs` lists each day another source's `other_value` was outside its usual agreement "
                 "with the preferred source's `value` (robust limits of agreement on their percentage difference, over every day "
                 f"both reported); a metric with fewer than {biometrics.MIN_PAIRED_DAYS} such days isn't compared, so has no `differs`.")
DOCUMENT_KINDS = ("document_verified", rowkey.REVISED, "document_dismissed", "document_restored", rowdrop.KIND, "dedup_override")  # each changes which rows the cache holds
WATCHED = tuple(dict.fromkeys((*issues.REPLAY_KINDS, *differentials.EVENT_KINDS, *DOCUMENT_KINDS, *set_ranges.EVENT_KINDS, *home_readings.KINDS, *trust.EVENT_KINDS, *allergy_log.KINDS)))


# ---- the gates ------------------------------------------------------------------------


def find_issue(conn: sqlite3.Connection, issue_id: str, profile: str | None = None) -> tuple[int, str]:
    """(profile_id, token) of the issue. The id is unique only within a profile, so an ambiguous one needs `--profile`."""
    if not re.fullmatch(r"is-[0-9a-f]{8,32}", issue_id or ""):
        raise UserError("give an issue id (`is-` and hex characters): the ids are in the Issues page's address or the owner's request")
    rows = conn.execute("SELECT p.profile_id, p.token FROM issues i JOIN profiles p USING (profile_id) WHERE i.issue_id = ? ORDER BY p.token",
                        (issue_id,)).fetchall()
    if profile is not None:
        rows = [r for r in rows if r[1] == profile]
    if not rows:
        raise UserError("no such issue in the cache; run `uv run diagnoser rebuild` if it is new")
    if len(rows) > 1:
        raise UserError("that issue id is in more than one profile; add `--profile <token>`")
    return rows[0][0], rows[0][1]


_HELD_HINT = "try again in a moment, and if this stays, check that Google Drive has finished syncing"


class FilesHeld(UserError):
    """An event file couldn't be opened, so nothing can tell what is missing."""


def check_current(conn: sqlite3.Connection, root: Path, profile_id: int, profile: str, kinds: tuple[str, ...] | None = WATCHED,
                  leave_out: tuple[str, ...] = ()) -> None:
    """Refuse when the cache lacks (or no longer matches) an entry of these `kinds` in the event files. The brief leaves
    out the set-range decisions, which it checks itself, and the typed home readings, which it doesn't print (`brief.current`).
    With `kinds` None it compares every kind but those of `leave_out`.

    Compared without the order: SQLite sorts a hand-typed event's missing, empty or numeric time differently from
    `events.read`, and the mismatch would refuse for ever, whatever `rebuild` does.

    Refuses too (`FilesHeld`) while an event file can't be opened: the cache may have been built without it."""
    try:
        layout = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    except sqlite3.Error:
        layout = None
    if skew := versioning.schema_skew(layout[0] if layout else None, SCHEMA_VERSION):
        raise UserError(versioning.cache_refusal(skew))
    if kinds is None:
        rows = conn.execute("SELECT payload FROM events WHERE profile_id = ?", (profile_id,))
    else:
        rows = conn.execute(f"SELECT payload FROM events WHERE profile_id = ? AND kind IN ({', '.join('?' * len(kinds))})", (profile_id, *kinds))
    cached = [ev for (p,) in rows if (ev := json.loads(p)).get("kind") not in leave_out]
    logged, files_skipped = events.read_counted(root, kinds, profile)
    if files_skipped:
        raise FilesHeld(f"{events.files_said(files_skipped)}, so entries may be missing; {_HELD_HINT}")
    written = [ev for _, ev in logged if ev.get("kind") not in leave_out]
    if sorted(json.dumps(ev, sort_keys=True) for ev in cached) != sorted(json.dumps(ev, sort_keys=True) for ev in written):
        raise UserError("the cache doesn't match the owner's latest entries; run `uv run diagnoser rebuild` and try again")


def check_verdicts(conn: sqlite3.Connection, root: Path, profile: str) -> None:
    """Refuse while the cache's birth year, sex or set-range verdicts may be out of date (`set_ranges.stale`)."""
    if set_ranges.stale(conn, root, [profile]):
        raise UserError("the cache doesn't match the birth date or sex in profiles.toml, or the set-range verdicts; "
                        "run `uv run diagnoser rebuild` and try again")


def stale_log(root: Path, profile: str, today: str) -> str | None:
    """Why the medication list is too old for a run, or None when it isn't."""
    confirmed = medications.load(root, profile).confirmed.get(profile)
    age = (date.fromisoformat(today) - date.fromisoformat(confirmed["date"])).days if confirmed else None
    if age is not None and age <= medications.STALE_DAYS:
        return None
    since = "has never been confirmed" if age is None else f"was last confirmed {age} days ago"
    return f"the medication list of profile {profile} {since} (the limit is {medications.STALE_DAYS} days)"


def check_gates(root: Path, profile: str, issue_id: str, today: str) -> None:
    """The stale-log gate and the red-flag hold. Only the page (or the Form) lifts either one. While an event file can't be
    opened, neither can be told: a red flag or a stop may be in it, so that refuses as well."""
    book = issues.load(root, profile)
    if book.files_skipped:
        raise GateRefused(f"{events.files_said(book.files_skipped)}, so a red flag or a medicine may be missing; {_HELD_HINT}")
    stale = stale_log(root, profile, today)
    if stale:
        raise GateRefused(
            f"{stale}. "
            "The owner confirms it on the Medications page or the phone Form; no command does."
        )
    if any(h["issue_id"] in (issue_id, None) for h in book.open_hits(profile)):
        raise GateRefused("a red flag on this issue, or on a check-in without an issue, waits for the owner, "
                          "who acknowledges it on the Issues page; no command does.")


# ---- the bundle -------------------------------------------------------------------------


def _rows(conn: sqlite3.Connection, sql: str, args: tuple, table: str | None = None, key: str = "id") -> list[dict]:
    """Rows as dicts without empty fields; with `table`, the key column becomes the row's `ref`."""
    cur = conn.execute(sql, args)
    names = [d[0] for d in cur.description]
    out = []
    for r in cur.fetchall():
        d = {k: v for k, v in zip(names, tuple(r), strict=False) if v is not None}
        if table:
            d = {"ref": f"{table}/{d.pop(key) if key == 'id' else d[key]}"} | d
        out.append(d)
    return out


def window(onset: str | None) -> tuple[str, str] | None:
    """(12 months before the onset's earliest possible day, its latest); None (everything) when the onset is unknown."""
    shape = issues.onset_shape(onset) if onset else None
    if not shape:
        return None
    first, last = regimen.bounds(onset, shape)
    return (regimen.year_before(first), last) if first[:4] > "0001" else None


def _touches(p: dict, first: str, last: str) -> bool:
    """Whether the period may have been active, started or stopped on some day in [first, last]: a stop on `first` counts."""
    return p["start_bounds"][0] <= last and (p["stop_bounds"] is None or p["stop_bounds"][1] >= first)


def _medications(conn: sqlite3.Connection, profile_id: int, profile: str, span: tuple[str, str] | None, today: str) -> list[dict]:
    periods: dict[str, list[dict]] = {}
    for p in regimen._periods(conn, profile):
        periods.setdefault(p["item_id"], []).append(p)
    out = []
    for i in _rows(conn, "SELECT item_id, name_entered AS name, kind, rxcui_ingredients, form_route FROM regimen_items WHERE profile_id = ? "
                         "ORDER BY item_id", (profile_id,), "regimen_items", "item_id"):
        mine = periods.get(i["item_id"], [])
        active = any(p["stop_precision"] is None or regimen._may_overlap(p, today, today) for p in mine)
        if mine and span is not None and not active and not any(_touches(p, *span) for p in mine):
            continue
        i["ingredients"] = json.loads(i.pop("rxcui_ingredients")) or [{"name": i["name"], "rxcui": None}]
        i["active"] = active
        i["not_started"] = not mine
        i["periods"] = [
            {"ref": f"regimen_periods/{p['period_id']}"} | {
                k: p[k] for k in ("dose_amount", "dose_unit", "frequency", "start_date", "start_precision", "stop_date", "stop_precision",
                                  "body_site", "reason", "stop_reason", "source") if p[k] is not None
            } | {"stopped_for_side_effect": bool(p["stopped_for_side_effect"])}
            | ({"planned_ranges": json.loads(p["planned_ranges"])} if p["planned_ranges"] else {})
            for p in mine
        ]
        out.append(i)
    return out


def _labels(conn: sqlite3.Connection, root: Path, items: list[dict], today: str) -> list[dict]:
    out = []
    for i in items:
        ctx = labels.item_context(conn, i["item_id"], today)
        for name in ctx["ingredients"]:
            row = {"ref": f"openfda_labels/{i['item_id']}:{signals.fold(name)}", "item_id": i["item_id"], "ingredient": name}
            label = labels.cached(root, name, today)
            if label is None:
                row |= {"status": "not_cached", "note": "The label isn't in the cache, so it wasn't read: run `uv run diagnoser import --refs`."}
            elif not label:
                row |= {"status": "no_label", "note": "openFDA has no label for this ingredient."}
            else:
                row |= {"status": "filtered"} | labels.excerpt(label, ctx["others"], ctx["genes"])
            out.append(row)
    return out


def _lab_groups(conn: sqlite3.Connection, profile_id: int) -> dict[tuple[str, str], list[dict]]:
    """The profile's lab results without copies, newest first, by (test, specimen): the test is the LOINC code, else the printed name casefolded."""
    rows = _rows(
        conn,
        """SELECT l.id, l.doc_id, l.page, l.line, l.line_end, d.authored_by, l.collected_at, l.specimen, l.fasting, l.analyte_raw, l.loinc, l.comparator, l.value_raw,
                  l.unit_raw, l.value_std, l.unit_std, l.ref_low, l.ref_high, l.ref_text, l.flag, l.trust
           FROM lab_results l JOIN documents d USING (doc_id) WHERE d.profile_id = ? AND l.duplicate_of IS NULL
           ORDER BY l.collected_at DESC, l.id""", (profile_id,), "lab_results")
    tests: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        tests.setdefault((r.get("loinc") or signals.fold(r["analyte_raw"]), r.get("specimen") or ""), []).append(r)
    return tests


def _names(test: str, rows: list[dict]) -> set[str]:
    """Every key a pick may name a test by: its own, each printed name, each LOINC code (`issues.lab_key`)."""
    return {issues.lab_key(str(n)) for n in (test, *(r.get("analyte_raw") for r in rows), *(r.get("loinc") for r in rows)) if n}


def lab_choice(conn: sqlite3.Connection, profile_id: int, issue_id: str) -> dict:
    """The owner's choice of labs for the issue (`issues.issue_labs`): `scope`, `per_test`, `tests`; every test when none is set."""
    row = conn.execute("SELECT scope, per_test, tests FROM issue_labs WHERE profile_id = ? AND issue_id = ?", (profile_id, issue_id)).fetchone()
    if row is None:
        return {"scope": "every", "per_test": LABS_PER_TEST, "tests": None}
    return {"scope": row[0], "per_test": row[1], "tests": json.loads(row[2]) if row[2] else None}


def _labs(conn: sqlite3.Connection, profile_id: int, choice: dict) -> tuple[list[dict], dict]:
    """Each test's newest `per_test` results, each with its `set_range`, and how many in all, only the picked tests
    for a pick; and `labs_choice`."""
    picked = set(choice["tests"] or ()) if choice["scope"] == "picked" else None
    verdicts = {f"lab_results/{i}": v for i, v in set_ranges.for_agents(conn, profile_id).items()}
    out, left_out = [], 0
    for k, v in sorted(_lab_groups(conn, profile_id).items()):
        if picked is not None and not picked & _names(k[0], v):
            left_out += 1
            continue
        out.append({"test": k[0], "results": len(v), "newest": [r | {"set_range": verdicts[r["ref"]]} for r in v[:choice["per_test"]]]})
    shown = "every_test" if picked is None else "owner_picked"
    return out, {"tests": shown, "per_test": choice["per_test"], "left_out": left_out, "note": LABS_NOTE[shown]}


def _measurements(conn: sqlite3.Connection, profile_id: int) -> dict:
    """The profile's measurements that agents may see, newest first: `MEASURED_PER_SERIES` readings of each measure, site,
    method, setting and position, a reading repeated in a later report once (a vital sign only when another document gives it the same time), at most `MEASURED_PER_DOC` of a kind from one document."""
    rows = _rows(conn, "SELECT m.id, m.doc_id, m.page, m.line, m.line_end, d.authored_by, d.doc_date, m.kind, m.name, m.section, m.site, "
                       "m.method, m.measured_at, m.comparator, m.value_raw, m.value_num, m.value_text, m.unit_raw, m.ref_low, m.ref_high, "
                       "m.ref_text, m.flag, m.trust, m.setting, m.position FROM measurements m JOIN documents d USING (doc_id) WHERE d.profile_id = ? AND m.withheld = 0 "
                       "ORDER BY substr(COALESCE(m.measured_at, d.doc_date, ''), 1, 10) DESC, m.id", (profile_id,), "measurements")
    listed, seen, per_series, per_doc = [], set(), Counter(), Counter()
    beyond: Counter = Counter()
    timed: dict[tuple, str] = {}  # a vital sign with its time -> the document that gave it first
    for r in rows:
        series = tuple(" ".join(str(r.get(k) or "").casefold().split()) for k in ("kind", "name", "section", "site", "method", "setting", "position"))
        reading = (series, str(r.get("measured_at") or r.get("doc_date") or "")[:10], r.get("value_raw"), r.get("unit_raw"))
        if reading in seen and r["kind"] != VITAL:  # the same pressure twice in a day is two readings
            continue
        if r["kind"] == VITAL and len(str(r.get("measured_at") or "")) > 10:  # overlapping exports hold the same reading
            exact = (series, *(r.get(k) for k in ("measured_at", "comparator", "value_raw", "value_text", "unit_raw")))
            if timed.setdefault(exact, r["doc_id"]) != r["doc_id"]:
                continue
        seen.add(reading)
        doc = r["doc_id"], r["kind"]
        if per_series[series] >= MEASURED_PER_SERIES or per_doc[doc] >= MEASURED_PER_DOC:
            beyond[doc] += 1
            continue
        per_series[series] += 1
        per_doc[doc] += 1
        listed.append(r)
    return {"listed": listed, "not_listed": [{"doc_id": d, "kind": k, "rows": n} for (d, k), n in sorted(beyond.items())],
            "note": MEASUREMENTS_NOTE}


def _home_readings(conn: sqlite3.Connection, profile_id: int, scrub: Scrubber) -> dict:
    """The readings the owner typed, newest first: `HOME_PER_SERIES` of each `name`, arm, position and device."""
    listed, beyond, per_series = [], Counter(), Counter()
    for r in _rows(conn, "SELECT id, name, measured_at, value_raw, value_num, unit_raw, site, position, device, typed_by FROM home_readings "
                         "WHERE profile_id = ? ORDER BY measured_at DESC, id", (profile_id,), "home_readings"):
        series = tuple(signals.fold(str(r.get(k) or "")) for k in ("name", "site", "position", "device"))
        per_series[series] += 1
        if per_series[series] > HOME_PER_SERIES:
            beyond[r["name"]] += 1
            continue
        listed.append(r | ({"device": home_readings.agent_device(scrub, r["device"])} if r.get("device") else {}))
    return {"listed": listed, "not_listed": [{"name": k, "rows": n} for k, n in sorted(beyond.items())],
            "unread": home_readings.cached(conn, profile_id).unread, "note": HOME_READINGS_NOTE}


def lab_tests(conn: sqlite3.Connection, profile_id: int) -> list[dict]:
    """The profile's tests for the owner's pick on the Issues page, one per test as `labs` names it (`test`), with `key`
    (what a pick stores), `name` (its most common printed name), `results`, `last` (its newest day) and `names` (every
    key a pick may name it by). Sorted by name."""
    by: dict[str, list[dict]] = {}
    for (test, _specimen), rows in _lab_groups(conn, profile_id).items():
        by.setdefault(test, []).extend(rows)
    out = [{"test": test, "key": issues.lab_key(str(test)), "name": Counter(str(r.get("analyte_raw") or test) for r in rows).most_common(1)[0][0],
            "results": len(rows), "last": max(str(r.get("collected_at") or "")[:10] for r in rows), "names": _names(test, rows)}
           for test, rows in by.items()]
    return sorted(out, key=lambda t: (t["name"].casefold(), t["key"]))


def cached_lab_tests(cache_db: Path | None, profile: str) -> list[dict] | None:
    """`lab_tests` of a profile from the cache; None when there is no cache, or one this version can't read."""
    from diagnoser import trends

    conn = trends.open_cache(cache_db) if cache_db else None
    if conn is None:
        return None
    conn.row_factory = None
    try:
        row = conn.execute("SELECT profile_id FROM profiles WHERE token = ?", (profile,)).fetchone()
        return lab_tests(conn, row[0]) if row else []
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _week(day: str) -> str:
    y, w, _ = date.fromisoformat(day).isocalendar()
    return f"{y}-W{w:02d}"


def _wearable(conn: sqlite3.Connection, profile_id: int, profile: str, start: str | None, onset: str | None, today: str,
              scrub: Scrubber) -> dict:
    recent = (date.fromisoformat(today) - timedelta(weeks=RECENT_WEEKS)).isoformat()
    spans = [(recent, today)]
    if start is not None:
        spans.append((start, min(today, regimen.bounds(onset, issues.onset_shape(onset))[1])))

    def within(day: str) -> bool:
        return any(a <= day <= b for a, b in spans)

    weeks = {_week(d) for (d,) in conn.execute("SELECT DISTINCT local_date FROM garmin_activities WHERE profile_id = ?", (profile_id,))
             if within(d)}
    activity, withheld = [], 0
    for r in _rows(conn, "SELECT iso_week, activity_type, activities, duration_s, distance_m, pace_s_per_km, training_load FROM garmin_weekly "
                         "WHERE profile_id = ? ORDER BY iso_week, activity_type", (profile_id,)):
        if r["iso_week"] not in weeks:
            continue
        ref = r["activity_type"]
        if scrub.survivors(ref.replace("_", " ")):  # the type is a key with underscores, which would hide a name in it from the scrubber
            withheld += 1
            ref, r["activity_type"] = f"other:withheld-{withheld}", "other"  # its own ref: the week can hold a real "other"
        activity.append({"ref": f"garmin_weekly/{r['iso_week']}:{ref}"} | r)
    means: dict[tuple, list[float]] = {}
    for day, source, metric, value, unit in conn.execute(
        "SELECT date, source, metric, value, unit FROM v_biometrics_daily_unified WHERE profile_id = ? ORDER BY date, source, metric", (profile_id,)
    ):
        if within(day) and not biometrics.is_vendor(metric):  # the preferred source only; a vendor's score isn't a measurement
            means.setdefault((_week(day), metric, source, unit or ""), []).append(value)
    differs: dict[tuple[str, str], list[dict]] = {}  # (week, metric) -> the days another source's value is beside the pick
    for a in biometrics.beside(conn, profile):
        for day, d in a["days"].items():
            if within(day):
                differs.setdefault((_week(day), a["metric"]), []).append(
                    {"date": day, "value": d["value"], "other_source": a["source"], "other_value": d["other"]})
    daily = [
        {"ref": f"biometrics_daily/{w}:{source}:{metric}", "iso_week": w, "metric": metric, "source": source, "unit": unit,
         "mean": round(sum(v) / len(v), 2), "days": len(v)}
        | ({"differs": sorted(f, key=lambda d: (d["date"], d["other_source"]))} if (f := differs.get((w, metric))) else {})
        for (w, metric, source, unit), v in sorted(means.items())
    ]
    return {"activity_by_week": activity, "metrics_by_week": daily, "note": WEARABLE_NOTE}


def build(conn: sqlite3.Connection, root: Path, profile_id: int, profile: str, issue_id: str, today: str,
          table: tuple[signals.Signal, ...] | None = None) -> dict:
    """The scrubbed bundle with its `context_hash`. No gate runs here: `context` runs them first."""
    scrub = for_agents(root)
    pid = (profile_id,)
    both = (profile_id, issue_id)
    (issue,) = _rows(conn, "SELECT issue_id, title, body_system, body_site, onset, ended, status, notes FROM issues WHERE profile_id = ? AND issue_id = ?",
                     both, "issues", "issue_id")
    span = window(issue.get("onset"))
    start = span[0] if span else None
    items = _medications(conn, profile_id, profile, span, today)
    labs, labs_choice = _labs(conn, profile_id, lab_choice(conn, profile_id, issue_id))
    checkins = sorted(_rows(conn, "SELECT id, ts, local_date, severity_0_10, character, stiffness_min, triggers, relief, function_note, treatment, notes, event_id "
                                  "FROM issue_checkins WHERE profile_id = ? AND issue_id = ? "
                                  "ORDER BY id", both, "issue_checkins"), key=lambda c: (issues.day_of(c), c["ts"]))
    mine, others = _symptoms(conn, profile_id, issue_id)
    ticked = _ticked(conn, profile_id)
    for c in checkins:
        if boxes := ticked.get(c.pop("event_id", None)):
            c["ticked"] = boxes
    bundle = {
        "version": VERSION, "profile": profile, "issue_id": issue_id, "as_of": today,
        "person": _rows(conn, "SELECT birth_year, sex FROM profiles WHERE profile_id = ?", pid)[0],
        "issue": issue,
        "checkins": checkins,
        "checkins_note": CHECKINS_NOTE,
        "history": _history(conn, both, issue.get("body_system")),
        "medications": items,
        "medications_from": start,
        "medications_through": span[1] if span else None,
        "labels": _labels(conn, root, items, today),
        "signals": [{"ref": f"signals/{h['signal_id']}:{h['item_id']}"} | h for h in
                    (*signals.hits(items, table), *safety_rules.signal_hits(items, safety_rules.cached(conn, profile_id).signals))],
        "labs": labs,
        "labs_choice": labs_choice,
        "set_range_note": SET_RANGE_NOTE,
        "imaging": _rows(conn, "SELECT i.id, i.doc_id, i.page, i.line, i.line_end, d.authored_by, d.doc_date, i.modality, i.region, i.impression, i.incidental FROM imaging_studies i "
                               "JOIN documents d USING (doc_id) WHERE d.profile_id = ? ORDER BY d.doc_date, i.id", pid, "imaging_studies"),
        "measurements": _measurements(conn, profile_id),
        "home_readings": _home_readings(conn, profile_id, scrub),
        "immunizations": {"listed": _rows(
            conn, "SELECT i.id, i.doc_id, i.page, i.line, i.line_end, d.authored_by, d.doc_date, i.vaccine, i.cvx, i.status, i.given_at, i.dose, i.manufacturer, "
                  "i.site FROM immunizations i JOIN documents d USING (doc_id) WHERE d.profile_id = ? "
                  "ORDER BY COALESCE(i.given_at, ''), i.id", pid, "immunizations"), "note": IMMUNIZATIONS_NOTE},
        "procedures": {"listed": _rows(
            conn, "SELECT r.id, r.doc_id, r.page, r.line, r.line_end, d.authored_by, d.doc_date, r.name, r.code, r.code_system, r.status, r.done_at, r.site, "
                  "r.side, r.findings, r.outcome, r.specimen, r.diagnosis, r.grade, r.margin FROM procedures r JOIN documents d USING (doc_id) "
                  "WHERE d.profile_id = ? ORDER BY COALESCE(r.done_at, ''), r.id", pid, "procedures"), "note": PROCEDURES_NOTE},
        "family_history": {"listed": _rows(
            conn, "SELECT f.id, f.doc_id, f.page, f.line, f.line_end, d.authored_by, d.doc_date, f.relation, f.condition, f.status, f.onset_age, "
                  "f.death_age, f.detail FROM family_history f JOIN documents d USING (doc_id) WHERE d.profile_id = ? ORDER BY f.id",
            pid, "family_history"), "note": FAMILY_NOTE},
        "questionnaires": {"listed": _rows(
            conn, "SELECT q.id, q.doc_id, q.page, q.line, q.line_end, d.authored_by, d.doc_date, q.instrument, q.subscale, q.answered_at, q.score_raw, "
                  "q.score_num, q.score_max, q.severity FROM questionnaires q JOIN documents d USING (doc_id) WHERE d.profile_id = ? AND q.withheld = 0 "
                  "ORDER BY COALESCE(q.answered_at, ''), q.id", pid, "questionnaires"), "note": SCORES_NOTE},
        "cultures": {"listed": _rows(
            conn, "SELECT c.id, c.doc_id, c.page, c.line, c.line_end, d.authored_by, d.doc_date, c.test, c.specimen, c.collected_at, c.organism, "
                  "c.isolate, c.result, c.growth FROM cultures c JOIN documents d USING (doc_id) WHERE d.profile_id = ? AND c.withheld = 0 "
                  "ORDER BY COALESCE(c.collected_at, ''), c.id", pid, "cultures"), "note": CULTURES_NOTE},
        "susceptibilities": {"listed": _rows(
            conn, "SELECT s.id, s.doc_id, s.page, s.line, s.line_end, d.authored_by, d.doc_date, s.organism, s.isolate, s.specimen, s.collected_at, "
                  "s.antibiotic, s.comparator, s.value_raw, s.value_num, s.unit_raw, s.result, s.method FROM susceptibilities s "
                  "JOIN documents d USING (doc_id) WHERE d.profile_id = ? AND s.withheld = 0 ORDER BY COALESCE(s.collected_at, ''), s.id",
            pid, "susceptibilities"), "note": SUSCEPTIBILITIES_NOTE},
        "conditions": _rows(conn, "SELECT c.id, c.label, c.icd10, c.status, c.onset, c.doc_id, c.page, c.line, c.line_end, d.authored_by FROM conditions c "
                                  "LEFT JOIN documents d USING (doc_id) WHERE c.profile_id = ? ORDER BY c.id",
                            pid, "conditions"),
        "symptoms": {"listed": mine, "note": SYMPTOMS_NOTE},
        "other_symptoms": {"listed": others, "note": OTHER_SYMPTOMS_NOTE},
        "other_issues": {"listed": _rows(
            conn, "SELECT issue_id, title, body_site, onset, ended, status FROM issues WHERE profile_id = ? AND issue_id != ? "
                  "ORDER BY status != 'active', onset, issue_id", both, "issues", "issue_id"), "note": OTHER_ISSUES_NOTE},
        "allergies": _rows(conn, "SELECT a.id, a.substance, a.certainty, a.rxcui, a.reaction, a.severity, a.basis, a.doc_id, a.page, a.line, a.line_end, d.authored_by FROM allergies a "
                                 "LEFT JOIN documents d USING (doc_id) WHERE a.profile_id = ? ORDER BY a.id", pid, "allergies"),
        "pgx_phenotypes": [
            {"ref": f"pgx_phenotypes/{r['gene']}:{r['source']}"} | r
            for r in _rows(conn, "SELECT gene, diplotype, phenotype, tier, source FROM pgx_phenotypes WHERE profile_id = ? "
                                 "ORDER BY gene, source", pid)
        ],
        "pgx_drug_links": [
            {"ref": f"pgx_drug_links/{n}"} | r
            for n, r in enumerate(_rows(conn, "SELECT gene, drug_raw, rxcui, recommendation, source FROM pgx_drug_links WHERE profile_id = ? "
                                              "ORDER BY gene, drug_raw, source, rowid", pid), 1)
        ],
        "genome_findings": genome_reports.findings(conn, profile_id, scrub),
        "wearable": _wearable(conn, profile_id, profile, start, issue.get("onset"), today, scrub),
        "exclusions": [
            r | {"profile_wide": "issue_id" not in r}
            for r in _rows(conn, "SELECT e.excl_id, e.issue_id, e.scope, e.match_label, e.match_code, e.reason, e.basis, e.stated_at, e.doc_id, e.page, e.line, e.line_end, d.authored_by "
                                 "FROM exclusions e LEFT JOIN documents d USING (doc_id) "
                                 "WHERE e.profile_id = ? AND e.active = 1 AND (e.issue_id IS NULL OR e.issue_id = ?) ORDER BY e.stated_at, e.excl_id",
                           both, "exclusions", "excl_id")
        ],
    }
    if any(i.may_lack for i in older_imports.load(root, profile)):
        bundle["allergies_unchecked"] = ALLERGIES_UNCHECKED
    held_row = conn.execute(
        "SELECT COALESCE(SUM(held_rows), 0), COALESCE(SUM(auto_read_rows), 0) FROM documents WHERE profile_id = ?",
        pid,
    ).fetchone()
    bundle["reading_trust"] = {
        "held_rows": int(held_row[0] or 0) if held_row else 0,
        "auto_read_rows": int(held_row[1] or 0) if held_row else 0,
        "note": (
            "Each lab and measurement row carries `trust`: 'confirmed' (a person checked it), 'imported' (structured data from a "
            "portal or a mapped table), 'auto_read' (read by a model, not yet checked by a person) or 'not_checked' (in a document a "
            "person verified without checking that row). "
            "Held rows are waiting for owner review and are omitted from this bundle. "
            "Auto-read and not-checked rows may raise safety signals but never provide an all-clear, close a follow-up, or rule out a possibility."
        ),
    }
    bundle = _scrubbed(bundle, scrub)
    return bundle | {"context_hash": context_hash(bundle)}


def _symptoms(conn: sqlite3.Connection, profile_id: int, issue_id: str) -> tuple[list[dict], list[dict]]:
    """The documents' symptoms the owner put in this issue, and all the others, each with the issues it is in."""
    links: dict[str, list[str]] = {}
    for symptom_id, linked in conn.execute("SELECT symptom_id, issue_id FROM issue_symptoms WHERE profile_id = ? ORDER BY issue_id", (profile_id,)):
        links.setdefault(f"symptoms/{symptom_id}", []).append(linked)
    mine, others = [], []
    for s in _rows(conn, "SELECT s.id, s.title, s.body_site, s.onset, s.ended, s.course, s.triggers, s.relief, s.treatment_tried, s.status, s.detail, "
                         "s.doc_id, s.page, s.line, s.line_end, d.doc_date, d.authored_by FROM symptoms s LEFT JOIN documents d USING (doc_id) "
                         "WHERE s.profile_id = ? ORDER BY s.id", (profile_id,), "symptoms"):
        linked = links.get(s["ref"], [])
        if issue_id in linked:
            mine.append(s)
        else:
            others.append(s | ({"in_issues": linked} if linked else {}))
    return mine, others


def _ticked(conn: sqlite3.Connection, profile_id: int) -> dict[str, list[str]]:
    """The warning-sign boxes ticked in each check-in, by its event's id, in the boxes' own fixed wording. An event with a
    key the list doesn't know keeps the key out: only the app's own words reach an agent."""
    out = {}
    for event_id, payload in conn.execute("SELECT event_id, payload FROM events WHERE profile_id = ? AND kind = ?", (profile_id, issues.CHECKIN)):
        boxes = [safety_rules.SIGNS[k] for k in safety_rules.event_signs(json.loads(payload)) or () if k in safety_rules.SIGNS]
        if boxes:
            out[event_id] = boxes
    return out


def _history(conn: sqlite3.Connection, both: tuple[int, str], system: str | None) -> dict:
    """The owner's answers, citable, and what is still unknown: unanswered history questions, open and declined clarifying ones."""
    answers = _rows(conn, "SELECT id, key, question, answer, detail, term, source, answered_at FROM issue_answers "
                          "WHERE profile_id = ? AND issue_id = ? ORDER BY answered_at, id", both, "issue_answers")
    done = {a["key"] for a in answers}
    asked = _rows(conn, "SELECT ask_id, n, question, choices, term, asked_at, status FROM clarify_questions "
                        "WHERE profile_id = ? AND issue_id = ? AND status != 'answered' ORDER BY asked_at, ask_id, n", both)
    for q in asked:
        q["choices"] = json.loads(q["choices"])
    s = history_form.system(system)
    return {
        "note": HISTORY_NOTE,
        "body_system": s.label if s else None,
        "answers": answers,
        "not_answered": [{"key": q.key, "question": q.text} for q in history_form.questions_for(system) if q.key not in done],
        "open_questions": [{k: v for k, v in q.items() if k != "status"} for q in asked if q["status"] == "open"],
        "declined": [{k: v for k, v in q.items() if k != "status"} for q in asked if q["status"] == "declined"],
    }


def _scrubbed(v, scrub: Scrubber):
    if isinstance(v, dict):
        return {k: _scrubbed(x, scrub) for k, x in v.items()}
    if isinstance(v, list):
        return [_scrubbed(x, scrub) for x in v]
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return MASK if scrub.masks_number(v) else v
    return scrub(v) if isinstance(v, str) else v


def context_hash(bundle: dict) -> str:
    body = {k: v for k, v in bundle.items() if k != "context_hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def dump(bundle: dict) -> str:
    return json.dumps(bundle, indent=1, ensure_ascii=False, sort_keys=True)


def refs(bundle: dict) -> dict[str, dict]:
    """Each `ref` in the bundle and the row it names."""
    out: dict[str, dict] = {}

    def walk(v) -> None:
        if isinstance(v, dict):
            if "ref" in v:
                out[v["ref"]] = v
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(bundle)
    return out


def context(cache_db: Path, root: Path, issue_id: str, profile: str | None = None, today: str | None = None) -> dict:
    """The gates, then the bundle."""
    from diagnoser import trends

    conn = trends.open_cache(cache_db)
    if conn is None:
        raise UserError("there is no cache yet; run `uv run diagnoser rebuild` first")
    conn.row_factory = None
    today = today or date.today().isoformat()
    try:
        pid, token = find_issue(conn, issue_id, profile)
        check_current(conn, root, pid, token)
        check_verdicts(conn, root, token)
        check_gates(root, token, issue_id, today)
        return build(conn, root, pid, token, issue_id, today)
    finally:
        conn.close()
