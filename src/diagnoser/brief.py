"""The doctor brief (PLAN §6 M4): one page from the cache, then the cited original pages.

Three steps, each its own function so tests can run them apart:

1. **`assemble`** reads the rebuilt cache for one profile, read-only, into a
   plain dict with PLAN's sections in PLAN's order (`SECTIONS`):
   - questions: the owner's own, then the newest draft from `brief questions`
     while there is room (`brief_agent.latest`); no rows without any. Those from an earlier day wait
     until the person says to ask them again, and only their number is here (`waiting`);
   - active issues and their trajectory, from `issues` and `issue_checkins`
     (M2b, `issues.py`): each active issue's title, site, onset and status, and
     its latest severities as numbers, oldest first. A cache from before M2b has
     no such tables, and the section is empty. Under each issue, its history
     answers from `issue_answers` (`_history`): the answered questions in the
     order the Issues page asks them, each under its clinical term, with the
     owner's typed detail; the "not sure" ones come last, in a group of their own
     (owner, 21 Dec 2026). The clarifying questions an agent asked are left out. A "no"
     is printed: it is a pertinent negative a clinician wants;
   - abnormal labs: for each test, its latest canonical result
     when the lab flagged it or it falls outside the range printed with it.
     Drift from the person's own baseline within range isn't listed: there is
     no rule for it (`BASELINE_BAND`; owner, 23 Dec 2026);
   - the medication and supplement list: the medication log's open periods
     (`regimen_periods`), with how many reconciliation rows are still open; apart from them, the ones stopped in the
     last `STOPPED_MONTHS` months (`_stopped`);
   - allergies, or, with none recorded, the person's own "no known allergies" with its date
     (`allergy_log.nka_words`), "not confirmed" while something may name one, and "not recorded"
     otherwise; and test-confirmed negatives (profile-wide `exclusions` with
     `basis=test_result`, once that table exists). Apart from them, under their own words, the positive skin
     tests that aren't on the allergy list (`skin_tests.py`; owner, 26 Dec 2026), whatever the person answered of them,
     beside "NKA" too;
   - open possibilities: the hypotheses whose status is "considering" (PLAN M4), newest run first, each with its
     label and the refs its evidence cites for and against (`_possibilities`): a cited page or lines as the brief's
     own label (A1, A2, ...), a paper as "PubMed <PMID>", anything else as its evidence kind. No rationale and no
     evidence note (owner, 12 Dec 2026), so the brief carries citations, never the model's
     reasoning. The status is the one `rebuild` replayed from the owner's events (`differentials.Ledger`), so a
     ruling out or its withdrawal shows here once the cache has it, and `current` refuses a cache behind them;
   - open loops: the open follow-ups, read from `follow_ups`, less those
     closed in the event files since the last rebuild. `render` takes them
     from M5's scanner, `followups.open_loops(conn, profile, today, closed)`,
     through the hook `assemble(..., open_loops=...)`; the scanner's entries
     carry no free text, so the text and page are read from `follow_ups`.
     Without a hook, `assemble` reads the table itself.

   Each section but the current medicines and the allergies is capped (`LIMITS`); what is left out is counted. Every
   current medicine is listed with its whole name, dose and how often (`_dose`), and so is, apart from them, every one with
   planned dates to come and none today. Every recorded allergy is listed, whole:
   its name, reaction and severity as recorded, and how many papers say exactly that (`_merged`). Every row that came from a document page cites it, and the
   cited pages are numbered A1, A2, ... in the order the brief cites them. A row of a text or tabular document cites its
   lines under one label per document ("A3, lines 12-14"), and the label's entry in `cited` lists every run of lines
   the brief cites from it.
2. **`render_html`** fills the Jinja template (autoescape on). The page has a
   CSP allowing no requests, and print CSS for one Letter page whose content
   also fits A4. Every cell wraps, so nothing on the page is cut off.
3. **`html_to_pdf`** prints it with headless Microsoft Edge, in a throwaway
   browser profile, and **`append_pages`** appends the cited original pages
   with PyMuPDF, found the way the review screen finds them (the inventory,
   the raw root, the file's hash). A text document's cited lines are appended
   as text, numbered, on as many pages as they need. A tabular document's lines
   wait for its mapped columns (M1.4 S4), since the raw cells are never shown:
   until then they count as not found.

**One page:** wrapped cells make the page's height depend on the text, so
`render` prints it, counts the pages, and while there are two or more prints
again at the next step of `FITS`: smaller type first, then fewer rows of the
other sections. No step takes away a current or planned medicine or an allergy. When they
need a second page anyway, the last step gives the other sections their normal
rows and type back, and the count in the summary says how many pages it is.

**Normal results that print too** (owner, 25 Dec 2026): the partners of an abnormal result, each after it, and a B12 or an A1c
near a limit (`lab_partners.py`, which holds the owner's list). Only those the abnormal list doesn't have already, and, like
it, none that nobody has checked. They have a cap of their own (`lab_extras`) and are the first rows a full page loses.

**Two range views** (`trends.VIEWS`, PLAN §6.5 M6). `printed`, the default, lists each lab result against the range
printed with it, as the brief always has. `set` shows the owner's set range instead, from the verdicts `rebuild`
stored (`set_ranges.apply`): the Range cell holds the set bounds and the key of their source (S1, S2, ...), the Flag
cell the owner's word for the verdict (`SET_FLAG_WORDS`), or "can't judge (missing: ...)"; where the lab's printed
range stands, the row is marked †. The labs heading always says which range it used (`ranges_line`). The marker words
are the owner's (medical; supplied 21 Dec 2026): were any missing, the set view would be neither offered nor taken
(`check_view`). Only the set view reads the set-range tables, and a set-view brief is refused while the cache lacks a
set-range decision or a changed birth date or sex (`set_ranges.stale`); the printed one never waits for either.
Which results the set view lists (`SET_VIEW_LISTS`: the printed view's, and a line counting the ones outside the set range alone) and
whether the lab's flag shows beside a verdict (`SET_VIEW_LAB_FLAG`: yes) are the owner's (26 Dec 2026). The
stored verdicts are for the owner's page and PDF: `brief show`, the agents' side, gets the set view with the verdicts of
`set_ranges.for_agents` instead (`agents=True`), and `render` saves that version beside the owner's in `brief.json`.

**Diaries** (owner, 26 Dec 2026): what each diary counted over the last 90 days (`diaries.for_brief`), without the typed
notes. Agents see nothing of a diary, so it is in `brief.html` and `brief.pdf` only.

Nothing here interprets a value: the brief shows what the records and the log
hold, and the headings are PLAN's section names. The header says "Prepared by
the patient" and "not medical advice" (owner, 1 Dec 2026).

**Name and date of birth** (owner, 1 Dec 2026) are filled in at export, from
the profile's entry in `private/profiles.toml`: `brief_name` (or, without it,
`display_name`) and `birth_date` (`YYYY-MM-DD`). Only `render` reads them, and
only into `brief.html` and `brief.pdf`; `brief.json`, `assemble` and the
command output never hold them. A key that is missing or malformed leaves its
blank line, to fill by hand.

`render` writes `exports/<profile>/<yyyy-mm-dd>-brief/`: `brief.json` (the
assembled input), `brief.html` and `brief.pdf` (the page plus the appendix).
It returns counts only, for the CLI.
"""

from __future__ import annotations

import calendar
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterable
from datetime import date
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from diagnoser import allergy_log, allergy_words, diaries, history_form, ideas, issues, lab_partners, mark_ways, older_imports, papers_left, regimen, skin_tests
from diagnoser.agent_scrub import birth_date
from diagnoser.checks import outside, range_ends_inside, range_in_another_unit
from diagnoser.dates import day_words, local_day
from diagnoser.errors import UserError
from diagnoser.layout import PROFILE, iter_files
from diagnoser.normalize import analyte_key, number_words, specimen_key
from diagnoser.paths import atomic_write_bytes, atomic_write_text, tmp_name
from diagnoser.place import place
from diagnoser.trends import SET_COLUMNS
from diagnoser.trends import _missing as _verdict_missing
from diagnoser.trust import UNCHECKED, mark

TEMPLATES = Path(__file__).resolve().parent / "templates"
# In the order they print: what the person wants to ask, then their issues (owner, 26 Dec 2026).
SECTIONS = ("questions", "issues", "labs", "medications", "allergies", "possibilities", "open_loops")
# What the person's diaries counted (diaries.py). Not one of `SECTIONS`: agents see nothing of a diary, so it goes from the event files
# straight into the page (`render_html`) and never into the brief `assemble` makes, which `brief.json` keeps and `brief show` prints.
DIARIES = "diaries"
# Printed only with something in them (owner, 26 Dec 2026). The others say in words what is missing. The issues print too when only
# `open_diagnoses` has something to say (owner, 30 Dec 2026).
HIDDEN_WHEN_EMPTY = ("questions", "issues", "possibilities", "open_loops")
TITLES = {
    "questions": "Questions",
    "issues": "Active issues and their trajectory",
    "labs": "Abnormal labs",
    "medications": "Medications and supplements",
    "allergies": "Allergies, and conditions ruled out by a test",
    "possibilities": "Possible causes to discuss",
    "open_loops": "Still to be done",
}
# In the Flag column when the lab printed no abnormal flag (owner's wording, 2 Dec 2026), so it never reads as the lab's own.
COMPUTED_FLAG = "computed: outside printed range"
# Every history answer an issue can have: no body system asks more questions than this.
HISTORY_ALL = max(len(history_form.questions_for(k)) for k in (None, *history_form.BY_KEY))
# Rows shown per section, so the brief stays one page where it can. Current medicines and allergies have no cap, here or
# in `FITS`: a doctor who sees some of them can prescribe what clashes with the rest. `history` is the
# answers shown under each issue, the first ones in the Issues page's order.
# `lab_extras` is the normal results printed beside the `labs` (`lab_partners`).
# `possibility_refs` is the refs shown on each side (for, against) of one open possibility.
LIMITS = {"issues": 4, "history": HISTORY_ALL, "labs": 8, "lab_extras": 10, "stopped": 5, "negatives": 5, "possibilities": 4,
          "possibility_refs": 4, "open_loops": 5}
# What `render` tries in turn until the brief prints on one page: (type size in points, caps that replace `LIMITS`'). The
# last one is for a brief that needs more pages anyway: nothing is gained by cutting it, so it is the normal one again.
_FEWER = {"issues": 3, "history": 12, "labs": 6, "lab_extras": 0, "stopped": 3, "negatives": 4, "possibilities": 3, "possibility_refs": 3,
          "open_loops": 3}
_FEWEST = {"issues": 2, "history": 6, "labs": 4, "lab_extras": 0, "stopped": 0, "negatives": 3, "possibilities": 2, "possibility_refs": 2,
           "open_loops": 2}
FITS: tuple[tuple[float, dict[str, int]], ...] = (
    (8, {}), (7.5, {}), (7, {}), (7, {"lab_extras": 4}), (7, {"lab_extras": 0}),
    (7, _FEWER), (6.5, _FEWER), (6.5, _FEWEST | {"stopped": 2}), (6.5, _FEWEST), (6.5, _FEWEST | {"history": 4}),
    (8, {}),
)
# What follows "Allergies:" on a brief that lists none and has no answer of the person's to print. The second is for when a paper, or a sentence
# of the person's, may name an allergy that isn't confirmed (`Standing.maybe`): the owner's words (25 Dec 2026).
NOT_RECORDED, MAY_BE_ONE = "not recorded", "not confirmed. Please ask the patient."
CHANGED_MONTHS = 6  # how far back a change of dose also prints the dose before it
STOPPED_MONTHS = 6  # how far back a stopped medicine is listed (owner, 25 Dec 2026)
CHECKINS_SHOWN = 5  # the latest severities shown as an issue's trajectory
PRIOR_SHOWN = 2  # earlier values shown beside a lab result
# A band around the person's own baseline, for "drifting" labs. The owner chose no drift rule
# (medical, 23 Dec 2026), so it stays off: only flagged or out-of-range results are listed.
BASELINE_BAND: float | None = None
EDGE_TIMEOUT = 120  # seconds; a cold start on a busy machine has taken over a minute
EDGE_PROFILE = "diagnoser-edge-"  # how a throwaway profile folder's name starts
EDGE_POLL = 0.1  # seconds between looks for the PDF
EDGE_EXIT_WAIT = 10  # seconds for the browser to leave its profile once the PDF is written
# The flags that mark a result abnormal: HL7 v3 ObservationInterpretation's abnormal codes, and the
# words labs print for them. An allowlist, so "N", "NEG", "ND", "Negative" or "Not detected" never count.
# Compared case-folded, with punctuation dropped ("H*" is "h", "Critical-High" is "critical high").
ABNORMAL_FLAGS = frozenset({
    "h", "l", "hh", "ll", "hu", "lu", "a", "aa", "pos",
    "high", "low", "abnormal", "critical", "critical high", "critical low", "positive",
})
# The flags that plainly mean a normal result. Any other is printed as recorded on a result that isn't here for its flag.
NORMAL_FLAGS = frozenset({"", "n", "neg", "nl", "wnl", "nr", "normal", "negative", "in range", "within range", "in normal range", "within normal range",
                          "within normal limits", "within reference range", "non-reactive", "non reactive", "nonreactive", "not detected"})
_NO_FLAG = " .,:;()[]"  # a flag of nothing but these says nothing; "*", "!", "+" and "-" may be a lab's own mark
KIND = "brief"
PDF, HTML, INPUT = "brief.pdf", "brief.html", "brief.json"

# ---- the set-range view (PLAN §6.5 M6) ----
JUDGED = ("within", "above", "below", "not_outside")  # the verdicts against a set range (`set_ranges.STATUSES`)
# The Flag cell's word for each verdict in `JUDGED`, in the set view (9b.6). Medical wording, the owner's (21 Dec 2026),
# never the code's: without a word for every verdict the set view is neither offered nor taken (`set_view_ready`).
SET_FLAG_WORDS: dict[str, str] = {
    "within": "within set range", "above": "above set range", "below": "below set range",
    "not_outside": "can't tell from this result",
}
FOR_AGENTS = "for_agents"  # where a saved `brief.json` holds the version `brief show` prints
# Which latest results the set view lists (9b.7). "printed", the owner, 26 Dec 2026: the results the printed view lists (the lab
# flagged them, or they fall outside the printed range), and a line counting the ones outside the set range alone (`outside_set_line`). "set": those outside the set range (above
# or below it) and, where the lab's printed range stands, those the printed view lists. "either": both.
# Before any but "printed": `brief render` prints its lab count on the command line, which would then follow the owner's
# verdicts, so it would have to count the agents' version there.
SET_VIEW_LISTS = "printed"
LISTS = ("printed", "set", "either")
# Whether the lab's own flag shows beside a set-range verdict (9b.8): on, the owner, 26 Dec 2026, as "word (lab: H)".
SET_VIEW_LAB_FLAG = True
DAGGER = "†"  # marks a set-view row on the lab's printed range: no set range applies to it
SET_STALE = ("the database doesn't hold every set-range decision yet, or a birth date or sex changed since, so a brief in "
             "the set-range view would be out of date; run Update database on Setup (or `uv run diagnoser rebuild`) and try again")

PANELS_STALE = ("the database doesn't hold every panel decision yet, so an open loop could name the wrong report; run Update "
                "database on Setup (or `uv run diagnoser rebuild`) and try again")
PAPERS_STALE = ("papers were added, changed or taken away since the database was last updated, so an allergy or a result could be "
                "missing or out of date; run Update database on Setup (or `uv run diagnoser rebuild`) and try again. If that update "
                "fails, the message it shows there says what to put right first")

# The open-loops source, in the shape of M5's scanner (`followups.open_loops`): (cache connection,
# profile token, today, closed (doc_id, row) pairs) -> [{"doc_id", "row", "due_by", ...}, ...]; an entry's
# "text" and "page", when it has none, come from its follow-up row. The first of its "suggested" documents, if any,
# prints beside the loop as a later report that may answer it.
OpenLoops = Callable[[sqlite3.Connection, str, str, set[tuple[str, int]]], list[dict]]


# ---- assembling ------------------------------------------------------------------------


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def _rows(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> list[dict]:
    cur = conn.execute(sql, args)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r, strict=False)) for r in cur.fetchall()]


def _has_column(conn: sqlite3.Connection, table: str, name: str) -> bool:
    return any(r[1] == name for r in conn.execute(f"PRAGMA table_info({table})"))


def _whole(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 1 else None


# What a citation of a document no clinic wrote says beside it.
_NOTES = {"self": " (your note)", "ai": " (your note, written with an AI)"}


class _Cites:
    """What the brief cites, in the order it first cites it; each gets a label A1, A2, ...: a (doc_id, page) pair, or
    one per text or tabular document with every run of its lines the brief cites."""

    def __init__(self) -> None:
        self.keys: list[tuple[str, int | None]] = []  # (doc_id, page), or (doc_id, None) for a document's lines
        self.runs: dict[str, list[tuple[int, int]]] = {}
        self.authored: dict[str, str] = {}

    def label(self, row: dict) -> str | None:
        doc_id, page, line = row.get("doc_id"), _whole(row.get("page")), _whole(row.get("line"))
        if not doc_id or (page is None and line is None):
            return None
        if row.get("authored_by") in _NOTES:
            self.authored[doc_id] = row["authored_by"]
        key = (doc_id, None if line is not None else page)
        if key not in self.keys:
            self.keys.append(key)
        label = f"A{self.keys.index(key) + 1}"
        note = _NOTES.get(row.get("authored_by"), "")
        if line is None:
            return f"{label}{note}"
        run = (line, max(_whole(row.get("line_end")) or line, line))
        if run not in self.runs.setdefault(doc_id, []):
            self.runs[doc_id].append(run)
        return f"{label}, {place(row)}{note}"

    def cited(self) -> list[dict]:
        out = []
        for i, (d, p) in enumerate(self.keys, 1):
            entry = {"label": f"A{i}", "doc_id": d, "page": p} if p is not None else {
                "label": f"A{i}", "doc_id": d, "lines": [list(r) for r in sorted(self.runs[d])],
            }
            if d in self.authored:
                entry["authored_by"] = self.authored[d]
            out.append(entry)
        return out


def _section(rows: list[dict], limit: int | None, available: bool = True, placeholder: bool = False) -> dict:
    shown = rows if limit is None else rows[:limit]
    return {"rows": shown, "more": len(rows) - len(shown), "available": available, "placeholder": placeholder}


def _history(conn: sqlite3.Connection | None, pid: int, issue_id: str, system: str | None, cap: int) -> dict:
    """An issue's history answers as the brief prints them: the first `cap` known ones in the page's order, grouped into
    the questions with other choices ("laterality: left"), the yeses and the noes; then the ones answered "not sure", in
    what the cap leaves, so they never push out a known answer; and how many more weren't shown. `conn` is None for a
    cache without answers."""
    got = {} if conn is None else {a["key"]: a for a in _rows(
        conn, "SELECT key, question, answer, detail, term FROM issue_answers WHERE profile_id = ? AND issue_id = ? AND source = 'history'",
        (pid, issue_id))}
    answered = history_form.answered(system, got)
    known = [a for a in answered if a["answer"] != history_form.NOT_SURE]
    shown = known[:cap]
    unsure = [a for a in answered if a["answer"] == history_form.NOT_SURE][:cap - len(shown)]
    yes_no = [a for a in shown if a["yes_no"] and a["answer"] in ("yes", "no")]
    return {
        "choices": [{"label": a["label"], "answer": a["answer"], "detail": a["detail"]} for a in shown if a not in yes_no],
        "yes": [{"label": a["label"], "detail": a["detail"]} for a in yes_no if a["answer"] == "yes"],
        "no": [{"label": a["label"], "detail": a["detail"]} for a in yes_no if a["answer"] == "no"],
        "not_sure": [{"label": a["label"], "detail": a["detail"]} for a in unsure],
        "more": len(answered) - len(shown) - len(unsure),
    }


def _issues(conn: sqlite3.Connection, profile: str, limits: dict[str, int], open_diagnoses: int = 0) -> dict:
    """The issues on the person's list. `open_diagnoses` counts those a checked paper names and nobody has answered for: only
    ever the number, as nobody confirmed them."""
    if not _has_table(conn, "issues"):
        return _section([], limits["issues"], available=False) | {"open_diagnoses": open_diagnoses}
    system = "i.body_system" if _has_column(conn, "issues", "body_system") else "NULL"  # a cache from before the history
    rows = _rows(
        conn,
        f"""SELECT i.issue_id, i.profile_id, i.title, i.body_site, i.onset, i.status, {system} AS body_system
           FROM issues i JOIN profiles p USING (profile_id)
           WHERE p.token = ? AND COALESCE(i.status, '') NOT IN ('resolved', 'closed', 'dismissed')
           ORDER BY i.onset, i.issue_id""",
        (profile,),
    )
    checkins = _has_table(conn, "issue_checkins")
    answers = conn if _has_table(conn, "issue_answers") else None
    for r in rows:
        r["severities"] = []
        pid = r.pop("profile_id")
        r["history"] = _history(answers, pid, r["issue_id"], r.pop("body_system"), limits["history"])
        if checkins:
            got = conn.execute(
                "SELECT id, ts, local_date, severity_0_10 FROM issue_checkins "
                "WHERE profile_id = ? AND issue_id = ? AND severity_0_10 IS NOT NULL",
                (pid, r["issue_id"]),
            ).fetchall()
            got = sorted(((issues.day_of({"ts": ts, "local_date": day}), ts, n, severity) for n, ts, day, severity in got))
            r["severities"] = [severity for *_when, severity in got[-CHECKINS_SHOWN:]]
    return _section(rows, limits["issues"]) | {"open_diagnoses": open_diagnoses}


def _flag_words(flag: str | None) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", (flag or "").casefold()).split())


def _flagged(flag: str | None) -> bool:
    """Whether the lab marked the result abnormal: a word of `ABNORMAL_FLAGS`, or any mark that says high or low (`mark_ways`, the
    list the marks on Home use too: "HHH", "↑", "Elevated")."""
    return _flag_words(flag) in ABNORMAL_FLAGS or mark_ways.way(flag) is not None


def _lab_flag(r: dict, added: bool) -> str:
    """The lab's flag as recorded, or "" for one that says nothing abnormal. A result that prints beside the abnormal ones (`added`)
    keeps any flag but a plainly normal one, in words this app doesn't know or a bare sign ("High Risk", "*") too."""
    flag = (r["flag"] or "").strip()
    normal = " ".join(flag.casefold().split()).strip(_NO_FLAG) in NORMAL_FLAGS if added else not _flagged(flag)
    return "" if normal else flag


def _outside(r: dict) -> str | None:
    """"H" or "L" for a result outside the range printed with it (standard units where both are known). A `<` or `>` value counts only
    when every value it allows is outside, the rule the review screen uses (`checks.outside`). A range in another unit tells nothing."""
    if range_in_another_unit(r["unit_raw"], r["ref_text"]):
        return None
    return _beyond(r)


def _beyond(r: dict) -> str | None:
    """`_outside` by the numbers alone, whatever units stand beside them."""
    v, lo, hi = _bounds(r)
    return None if v is None else outside(v, r["comparator"], lo, hi)


def _bounds(r: dict) -> tuple[float | None, float | None, float | None]:
    """A result's value and the low and high of its printed range, in standard units where both are known."""
    if r["value_std"] is not None and (r["ref_low_std"] is not None or r["ref_high_std"] is not None):
        return r["value_std"], r["ref_low_std"], r["ref_high_std"]
    return r["value_num"], r["ref_low"], r["ref_high"]


def _inside(r: dict) -> bool:
    """Whether every value the result allows is inside its printed range: "<10" is inside 0-20, but not surely inside "<5", and
    14 isn't inside "<14". A range printed in another unit than the result's isn't compared."""
    v, lo, hi = _bounds(r)
    if v is None or (lo is None and hi is None) or range_in_another_unit(r["unit_raw"], r["ref_text"]):
        return False
    if v in (lo, hi) and r["comparator"] not in ("<", ">") and (lo is None or hi is None) and not range_ends_inside(r["ref_text"]):
        return False
    if r["comparator"] in ("<", "<="):
        return hi is not None and v <= hi and (lo is None or lo <= 0)
    if r["comparator"] in (">", ">="):
        return hi is None and v >= lo
    return not r["comparator"] and outside(v, None, lo, hi) is None


def _way(r: dict) -> str | None:
    """"high" or "low", as the lab's flag says it, else its printed range; None when neither tells ("Abnormal")."""
    return mark_ways.way(r["flag"]) or {"H": "high", "L": "low"}.get(_outside(r) or "")


def _value(r: dict) -> str:
    if r["value_raw"]:
        return f"{r['comparator'] or ''}{r['value_raw']}" if r["comparator"] and not r["value_raw"].startswith(r["comparator"]) else r["value_raw"]
    if r["value_num"] is not None:
        return f"{r['comparator'] or ''}{number_words(r['value_num'])}"
    return r["value_text"] or ""


def _range(r: dict) -> str:
    if r["ref_text"]:
        return r["ref_text"]
    lo, hi = r["ref_low"], r["ref_high"]
    if lo is not None and hi is not None:
        return f"{number_words(lo)}-{number_words(hi)}"
    if hi is not None:
        return f"<{number_words(hi)}"
    if lo is not None:
        return f">{number_words(lo)}"
    return ""


# A result with no collection date takes its document's date, so it sorts where it belongs. The set view adds each
# result's verdict and the set range it names (`trends.SET_COLUMNS`); the printed view never reads those tables.
_LABS_SQL = """SELECT r.id, r.loinc, r.analyte_raw, substr(COALESCE(NULLIF(r.collected_at, ''), d.doc_date), 1, 10) AS day,
                  r.specimen, r.comparator, r.value_raw, r.value_num, r.value_text, r.unit_raw, r.value_std, r.unit_std,
                  r.ref_low, r.ref_high, r.ref_low_std, r.ref_high_std, r.ref_text, r.flag, r.trust, r.fasting, r.doc_id, r.page, r.line, r.line_end,
                  d.authored_by{columns}
           FROM lab_results r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id){joins}
           WHERE p.token = ? AND r.duplicate_of IS NULL
           ORDER BY COALESCE(NULLIF(r.collected_at, ''), NULLIF(d.doc_date, ''), ''), r.id"""
_LABS = _LABS_SQL.format(columns="", joins="")
_SET_LABS = _LABS_SQL.format(
    columns="".join(f", {expr} AS {name}" for name, expr in SET_COLUMNS),
    joins="""
           LEFT JOIN set_range_verdicts v ON v.lab_result_id = r.id
           LEFT JOIN set_ranges s ON s.profile_id = v.profile_id AND s.range_id = v.range_id""",
)


def _when_how(r: dict) -> str:
    """After an earlier result: its day, and how it arrived when nobody checked it: "(2026-03-14, Imported)"."""
    said = ", ".join(x for x in (r["day"], mark(r.get("trust"))) if x)
    return f"({said})" if said else ""


def _agents_columns(v: dict) -> dict:
    """A verdict of `set_ranges.for_agents` as the set view's columns (`trends.SET_COLUMNS`). What it leaves out (the
    document, the day a range was accepted, an age band's bounds) stays empty."""
    return {
        "set_status": v["status"], "set_missing": json.dumps(v.get("missing", [])), "set_low": v.get("low"), "set_high": v.get("high"),
        "set_low_inclusive": v.get("low_inclusive"), "set_high_inclusive": v.get("high_inclusive"), "set_kind": v.get("kind"),
        "set_body": v.get("body"), "set_document": None, "set_year": v.get("source_year"), "set_changed": v.get("changed"),
        "set_accepted_at": None,
    }


def _labs(conn: sqlite3.Connection, profile: str, cites: _Cites, limits: dict[str, int], view: str = "printed",
          agents: bool = False) -> dict:
    """The latest result of each test that the view lists, and after them, as `extras_more` counts, the normal ones the
    owner wants beside them (`lab_partners.extras`), with the set view's sources as `range_sources` (S1, S2, ...
    in the order the shown rows first cite them, so a shorter list cites fewer). For `agents` the set view's verdicts
    come from `set_ranges.for_agents`, before the rows are picked, and the stored ones are never read here."""
    set_view = view == "set"
    if not set_view:
        rows = _rows(conn, _LABS, (profile,))
    elif not (_has_table(conn, "set_range_verdicts") and _has_table(conn, "set_ranges")):
        raise UserError("the cache was built before the set ranges; run Update database on Setup (or `uv run diagnoser rebuild`) and try again")
    elif agents:
        from diagnoser import set_ranges

        (pid,) = conn.execute("SELECT profile_id FROM profiles WHERE token = ?", (profile,)).fetchone()
        verdicts = set_ranges.for_agents(conn, pid)
        rows = [r | _agents_columns(verdicts[r["id"]]) for r in _rows(conn, _LABS, (profile,))]
    else:
        rows = _rows(conn, _SET_LABS, (profile,))
    # The specimens each printed name was taken from, "" for none recorded: where they differ, a row says which it is.
    specimens: dict[str, set[str]] = {}
    for r in rows:
        specimens.setdefault(analyte_key(r["analyte_raw"]), set()).add(specimen_key(r["specimen"]))
    uncoded: dict[str, set[str]] = {}
    for r in rows:
        if not r["loinc"]:
            uncoded.setdefault(analyte_key(r["analyte_raw"]), set()).add(specimen_key(r["specimen"]))
    series: dict[str, list[dict]] = {}
    for r in rows:
        if r["loinc"]:
            key = r["loinc"]
        else:
            # Results with no code are one test by name, unless the specimens say they may not be: two of them
            # recorded, or one that isn't blood beside results that name none.
            name = analyte_key(r["analyte_raw"])
            key = f"name:{name}"
            if len(uncoded[name]) > 1 and uncoded[name] - {""} not in ({"blood"}, {"serum or plasma"}):
                key += f"|{specimen_key(r['specimen'])}"
        series.setdefault(key, []).append(r)

    def made(r: dict, prior: list[str], shown: str | None = None) -> dict:
        differs = len(specimens[analyte_key(r["analyte_raw"])]) > 1 and specimen_key(r["specimen"])
        row = {
            "specimen": " ".join(r["specimen"].split()) if differs else None,
            "name": r["analyte_raw"], "day": r["day"], "value": _value(r), "unit": r["unit_raw"] or "",
            "range": _range(r), "flag": _lab_flag(r, bool(shown)) or (COMPUTED_FLAG if _outside(r) or not shown else ""),
            "prior": prior, "doc_id": r["doc_id"], "page": r["page"], "line": r["line"], "line_end": r["line_end"],
            "authored_by": r["authored_by"], "range_kind": "printed", "verdict": None, "missing": [], "range_source": None,
            "shown": shown, "mark": mark(r.get("trust")),
        }
        return (row | _set_cells(r, row)) if set_view else row

    listed = []  # (the result, its row, whether the printed view lists it)
    needs_confirmation = []
    for rs in series.values():
        trusted_rs = [r for r in rs if r.get("trust") not in UNCHECKED]
        if trusted_rs:
            last = trusted_rs[-1]
            printed = _flagged(last["flag"]) or bool(_outside(last))
            if _set_listed(printed, last["set_status"]) if set_view else printed:
                prior = [" ".join(x for x in (_value(p), p["unit_raw"], _when_how(p)) if x) for p in trusted_rs[-1 - PRIOR_SHOWN:-1]]
                listed.append((last, made(last, prior), printed))
        if rs[-1].get("trust") in UNCHECKED:
            last_auto = rs[-1]
            a_flagged = _flagged(last_auto["flag"])
            a_printed = a_flagged or bool(_outside(last_auto))
            if _set_listed(a_printed, last_auto["set_status"]) if set_view else a_printed:
                needs_confirmation.append({
                    "doc_id": last_auto["doc_id"],
                    "table": "lab_results",
                    "row_id": last_auto["id"],
                    "name": last_auto["analyte_raw"],
                    "day": last_auto["day"],
                    "value": _value(last_auto),
                    "unit": last_auto["unit_raw"] or "",
                    "range": _range(last_auto),
                    "flag": (last_auto["flag"] or "").strip() if a_flagged else COMPUTED_FLAG,
                    "page": last_auto["page"],
                    "mark": mark(last_auto["trust"]),
                })
    listed.sort(key=lambda x: (x[1]["name"] or "").casefold())
    needs_confirmation.sort(key=lambda x: (x["name"] or "").casefold())
    out = _section(listed, limits["labs"])
    # Beside a result that prints: the partners of one the list left out are only counted. Never by a verdict of the set view.
    trusted, ids = [r for r in rows if r.get("trust") not in UNCHECKED], {r["id"] for r, _row, _printed in listed}
    every, extra = (lab_partners.extras(trusted, [(r, _way(r)) for r, _row, printed in some if printed], ids) for some in (listed, out["rows"]))
    extra, together = extra[:limits["lab_extras"]], []
    for r, row, _printed in out["rows"]:
        together += [row, *(made(e.row, [], e.reason) for e in extra if e.after == r["id"])]
    out["rows"] = together + [made(e.row, [], e.reason) for e in extra if e.after is None]
    out["extras_more"] = len(every) - len(extra)
    sources: list[tuple] = []
    for row in out["rows"]:  # the rows left out are dropped whole, `_source` with them
        row["cite"] = cites.label(row)
        source = row.pop("_source", None)
        if source is not None:
            if source not in sources:
                sources.append(source)
            row["range_source"] = f"S{sources.index(source) + 1}"
            row["range"] = " ".join(x for x in (row["range"], row["range_source"]) if x)
    out["baseline_band"] = BASELINE_BAND
    out["needs_confirmation"] = needs_confirmation
    latest = [mine[-1] for rs in series.values() if (mine := [r for r in rs if r.get("trust") not in UNCHECKED])]
    out["nothing"] = None if listed else _no_abnormal(latest)
    shown = ids | {e.row["id"] for e in extra}
    out["unjudged"] = " ".join(_unjudged([r for r in latest if r["id"] not in shown])) or None if listed else None
    # The set view lists what the printed one does (9b.7), so a result outside the set range alone is only counted. Its verdicts are
    # this call's: the agents' ones (`for_agents`) when `agents`, so no count of theirs follows a pregnancy or menopause period.
    out["outside_set"] = outside_set_line(sum(r["set_status"] in ("above", "below") and not (_flagged(r["flag"]) or _outside(r))
                                              for r in latest)) if set_view and SET_VIEW_LISTS == "printed" else None
    out["range_sources"] = [{"key": f"S{i}", "body": b, "document": d, "year": y, "changed": c}
                            for i, (b, d, y, c) in enumerate(sources, 1)]
    return out


def outside_set_line(n: int) -> str | None:
    """The owner's line for the set view (26 Dec 2026): the results outside the set range that the lab's range doesn't list."""
    if not n:
        return None
    if n == 1:
        return "1 result is outside the set range but not the lab's; it is on Trends."
    return f"{n} results are outside the set range but not the lab's; they are on Trends."


def _no_abnormal(latest: list[dict]) -> str:
    """What an empty "Abnormal labs" says, given each test's latest checked result: never a bare dash, which reads as "all normal".

    Both views list a result by what the lab printed (`SET_VIEW_LISTS`), so both speak of the lab's range, never of a set one."""
    if not latest:
        return "No blood test results have been checked in yet."
    inside = sum(_judged(r) == "inside" for r in latest)
    out = []
    if inside == len(latest):
        out.append("No test's latest checked result is marked outside the lab's range.")
    elif inside:
        out.append(f"Of {len(latest)} tests' latest checked results, {inside} {'is' if inside == 1 else 'are'} inside the lab's range or marked normal by the lab.")
    out += _unjudged(latest)
    newest = max((r["day"] or "" for r in latest), default="")
    out.append("This covers only the papers checked so far" + (f"; the newest result in them is from {newest}." if newest else "; their results carry no date."))
    return " ".join(out)


def _unjudged(latest: list[dict]) -> list[str]:
    """The sentences on the results that the app can't call inside or outside their range. Under a table of abnormal results they
    stand too (`unjudged`), for the ones it doesn't show: else a "High Risk" would be left out without a word."""
    unsure, bare = [r for r in latest if _judged(r) == "unsure"], sum(_judged(r) == "bare" for r in latest)
    out = []
    if unsure:
        many = len(unsure) > UNSURE_NAMED
        named = "; ".join(_as_printed(r) for r in unsure if not many or _beyond(r))  # a number past a range in another unit is always named
        names = f"{', among them' if many else ''}: {named}" if named else ""
        out.append(f"{len(unsure)} result{' has' if len(unsure) == 1 else 's have'} a mark or value that the app can't judge{names}.")
    if bare:
        out.append(f"{bare} test{'' if bare == 1 else 's'} came with no flag and no range to compare with, so this page can't say whether "
                   f"{'its result is' if bare == 1 else 'their results are'} outside one.")
    return out


UNSURE_NAMED = 5  # up to this many results that the app can't judge are named, with what the lab printed; past it they are counted


def _judged(r: dict) -> str:
    """What can be said of a result that isn't listed as abnormal: "inside" its range (its lab's normal flag, or a value surely
    within the bounds), "unsure" (a flag in words this app doesn't know, or a value it can't place), or "bare" (nothing to go by)."""
    if (r["flag"] or "").strip(_NO_FLAG):
        return "unsure" if _lab_flag(r, True) else "inside"
    if _inside(r):
        return "inside"
    ranged = (r["ref_text"] or "").strip() or any(r[k] is not None for k in ("ref_low", "ref_high", "ref_low_std", "ref_high_std"))
    return "unsure" if ranged or r["comparator"] or (r["value_num"] is None and r["value_std"] is None) else "bare"


def _as_printed(r: dict) -> str:
    """A result as its lab printed it: the test, its value, and its flag or range."""
    value = " ".join(x for x in (_value(r), r["unit_raw"]) if x) or "no value"
    flag = (r["flag"] or "").strip() if (r["flag"] or "").strip(_NO_FLAG) else ""
    beside = f', marked "{flag}"' if flag else f", range {_range(r)}" if _range(r) else ""
    return f"{r['analyte_raw']} {value}{beside}"


def _set_listed(printed: bool, status: str | None) -> bool:
    """Whether the set view lists a latest result (`SET_VIEW_LISTS`), given whether the printed view lists it and its
    verdict against the set range."""
    outside_set = status in ("above", "below")
    on_printed = status not in (*JUDGED, "cant_judge")  # the lab's printed range stands, or no verdict yet
    return {"printed": printed, "set": outside_set or (on_printed and printed), "either": printed or outside_set}[SET_VIEW_LISTS]


def _set_cells(r: dict, row: dict) -> dict:
    """A set-view row's Range and Flag cells and its verdict. Against a set range: the bounds (with the standard unit
    when the lab printed another) and, through `_source`, the key of their source; the owner's word for the verdict.
    Can't judge: no range, and what is missing. Otherwise the lab's printed range stands, marked †, and the Flag is the
    printed view's."""
    status = r["set_status"]
    lab = _lab_flag(r, bool(row.get("shown")))
    beside = f" (lab: {lab})" if SET_VIEW_LAB_FLAG and lab else ""
    if status in JUDGED:
        unit, bounds = r["unit_std"] or "", _set_bounds(r)
        if bounds and (r["unit_raw"] or "").strip().casefold() != unit.strip().casefold():
            bounds = f"{bounds} {unit}".strip()
        changed = (local_day(r["set_accepted_at"]) or True) if r["set_changed"] else None  # True: for agents, without the day
        return {"range": bounds, "flag": SET_FLAG_WORDS[status] + beside,
                "range_kind": r["set_kind"], "verdict": status,
                "_source": (r["set_body"], r["set_document"], r["set_year"], changed)}
    if status == "cant_judge":
        missing = _verdict_missing(r["set_missing"])
        return {"range": "", "flag": f"can't judge (missing: {', '.join(missing) or 'not recorded'}){beside}",
                "range_kind": None, "verdict": status, "missing": missing}
    return {"range": " ".join(x for x in (row["range"], DAGGER) if x), "verdict": status}


def _set_bounds(r: dict) -> str:
    """A set range's bounds as the Range cell shows them: "low-high" when both include their bound, else each with its
    rule ("≥4.2, <5.9", "<100")."""
    low, high = r["set_low"], r["set_high"]
    low_in, high_in = bool(r["set_low_inclusive"]), bool(r["set_high_inclusive"])
    if low is not None and high is not None and low_in and high_in:
        return f"{number_words(low)}-{number_words(high)}"
    parts = ([f"{'≥' if low_in else '>'}{number_words(low)}"] if low is not None else []) + (
        [f"{'≤' if high_in else '<'}{number_words(high)}"] if high is not None else [])
    return ", ".join(parts)


def set_view_ready() -> bool:
    """Whether the owner has supplied a word for every verdict (`SET_FLAG_WORDS`), so the set view can be offered."""
    return all(isinstance(SET_FLAG_WORDS.get(s), str) and SET_FLAG_WORDS[s].strip() for s in JUDGED)


def check_view(view: str | None) -> str:
    """The range view asked for: `set`, or `printed` for anything else (the default, never echoed, as on the charts).
    `set` is refused while the owner's words for its verdicts are missing (`set_view_ready`)."""
    if view != "set":
        return "printed"
    if not set_view_ready():
        raise UserError("the brief's set-range view waits for the owner's words for its verdicts; use the lab's printed ranges")
    return view


def _source_text(s: dict) -> str:
    changed = f", changed by the patient on {s['changed']}" if s.get("changed") else ""
    return f"{s['body']}, {s['document']}, {s['year']}{changed}"


def ranges_line(brief: dict) -> str:
    """What the labs heading says about the ranges, in either view: as printed, or the set range with its sources."""
    if brief.get("range_view") != "set":
        return "Ranges: as printed by each lab"
    keys = "; ".join(f"{s['key']} = {_source_text(s)}" for s in brief.get("range_sources") or ())
    return f"Ranges: my set range{f' ({keys})' if keys else ''}; {DAGGER} lab's printed range, no set range"


def _dose(p: dict) -> str:
    """A period's dose and how often, whole: the log takes any number of times a day or of days between."""
    from diagnoser import regimen

    number = regimen.number_text
    freq = json.loads(p["frequency"] or "{}")
    text = freq.pop("text", None)
    often = next((label for label, choice in regimen.FREQUENCIES.items() if choice == freq), None)
    if not often and freq:
        often = f"{number(freq['per_day'])} times a day" if "per_day" in freq else f"every {number(freq['every_days'])} days"
    amount = None if p["dose_amount"] is None else number(p["dose_amount"])
    return " ".join(x for x in (amount, p["dose_unit"], ", ".join(x for x in (often, text) if x)) if x) or NO_DOSE


def _medications(conn: sqlite3.Connection, profile: str, limits: dict[str, int], open_reconciliation: int | None = None,
                 today: str | None = None) -> dict:
    """The current medications, and apart from them, as `planned`, those with planned dates to come and none today: each item
    once, with the dose the Medications page shows (`regimen.standings`). Every one is listed, whatever the `limits`, which
    cut only the stopped ones."""
    if not _has_table(conn, "regimen_periods"):
        return _section([], None, available=False) | {"open_reconciliation": 0, "nothing": NO_MEDICINES}
    today = today or date.today().isoformat()
    items = sorted(regimen.standings(conn, profile, today), key=lambda i: (i["name_entered"] or "").casefold())
    # `until`: a planned course's last day in the range it is in today; None without a plan, or when a logged stop ends it first.
    rows = [{"name": i["name_entered"], "kind": i["kind"], "dose": _dose(p), **_since(p, i["earlier"], today),
             "until": regimen.planned_last_day(p)} for i in items if i["state"] == "current" for p in [i["piece"]]]
    out = _section(rows, None)
    out["nothing"] = None if rows else _no_medicines(conn, profile)
    out["planned"] = _section([{"name": i["name_entered"], "kind": i["kind"], "dose": _dose(i["dose"]) if i["dose"] else "dose not given",
                                "next": i["piece"]["start_date"] if i["piece"] else None} for i in items if i["state"] == "planned"], None)
    n = open_reconciliation or 0
    if open_reconciliation is None and _has_table(conn, "reconciliation_items"):
        (n,) = conn.execute(
            "SELECT COUNT(*) FROM reconciliation_items r JOIN profiles p USING (profile_id) WHERE p.token = ? AND r.status = 'open'",
            (profile,),
        ).fetchone()
    out["open_reconciliation"] = n
    out["stopped"] = _section(_stopped(conn, profile, today), limits["stopped"])
    return out


NO_START, NO_DOSE = "start date not given", "dose not given"
NO_MEDICINES = "No medicine is on the patient's list as taken now, and the patient hasn't confirmed that none is."


def _no_medicines(conn: sqlite3.Connection, profile: str) -> str:
    """What an empty list says: that nothing is taken only when the person confirmed an empty list, with the day they did."""
    found = conn.execute("SELECT profile_id FROM profiles WHERE token = ?", (profile,)).fetchone()
    confirmed = regimen._cached_log(conn).confirmed.get(found[0]) if found else None
    if confirmed and not confirmed["items"]:
        return f"No medicine is on the patient's list as taken now. The patient confirmed on {confirmed['date']} that nothing was."
    return NO_MEDICINES


def _never_taken(p: dict) -> bool:
    """Whether a period surely ended by the day it started: a stop is the first day not taken, so its dose was put right the same day."""
    return bool(p["stop_precision"]) and regimen.bounds(*regimen.said_start(p))[0] >= regimen.bounds(p["stop_date"], p["stop_precision"])[1]


def _surely_taken(run: list[dict], at: int) -> bool:
    """Whether the dose of `run[at]` was surely taken for a day or more, by the last day it can have begun and the first it can have
    ended. A first dose with no start date was taken only if it was saved before that day, and its planned dates had begun by then; a
    change with no date may have been put right at once."""
    ended = regimen.bounds(run[at]["stop_date"], run[at]["stop_precision"])[0]
    while True:
        p = run[at]
        if regimen.typed_start(p)[1] == "unknown":
            sure = not p.get("by_change") and "" < p["saved"] < ended and (p["start_date"] or "") < ended
        else:
            sure = regimen.bounds(*regimen.said_start(p))[1] < ended
        if sure or not at or _dose(run[at - 1]) != _dose(p):
            return sure
        at -= 1


def _since(piece: dict, earlier: list[dict], today: str) -> dict:
    """What the list says of when a dose began, and of the ones before it (`regimen.Log.unbroken`): `since`, when this dose began,
    also when a wrong one was typed and put right the same day; `taking_since`, when the first of an unbroken run of doses began,
    where that says more; `dose_before`, the last other dose, when the change from it was in the last `CHANGED_MONTHS` months, both
    doses and the date are known, and it was surely taken (`_surely_taken`): else it may be a typing mistake put right."""
    run, now = [p for p in earlier if not _never_taken(p)] + [piece], _dose(piece)
    at = len(run) - 1
    while at and now != NO_DOSE and _dose(run[at - 1]) == now:
        at -= 1
    (day, precision), (first, first_precision) = regimen.said_start(run[at]), regimen.said_start(run[0])
    before = run[at - 1] if at else None
    if before is not None:
        if (precision == "unknown" or not _surely_taken(run, at - 1) or NO_DOSE in (now, _dose(before))
                or regimen.bounds(day, precision)[1] < _months_before(today, CHANGED_MONTHS)):
            before = None
    taking = (first or NO_START) if (first, first_precision) != (day, precision) else None
    # "Taken before then too, start date not given" only for a first entry saved before this dose began (owner, 26 Dec 2026): one
    # saved on the day or later may be a slip put right, which nobody confirmed was taken.
    if taking == NO_START and not (day and "" < (run[0].get("saved") or "") < regimen.bounds(day, precision)[0]):
        taking = None
    return {"since": day or NO_START, "taking_since": taking, "dose_before": _dose(before) if before else None}


def _months_before(day: str, months: int) -> str:
    """The same day that many months earlier, or the month's last day when it is shorter."""
    d = date.fromisoformat(day)
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1])).isoformat()


def _stopped(conn: sqlite3.Connection, profile: str, today: str) -> list[dict]:
    """The medicines stopped in the last `STOPPED_MONTHS` months, latest first, each by its last course.

    None that is current again or planned, under its own entry, another of the same name, or one with the same ingredients by their
    RxNorm codes (or typed names) and the same known form: when that isn't sure, both are listed; none between two planned ranges, which
    isn't stopped; and none never taken, which has no period. A stop known to its month or year counts when it may fall in
    those months, and one with no date only when the medicine was started in them. The reason is the log's own."""
    since = _months_before(today, STOPPED_MONTHS)
    items: dict[str, list[dict]] = {}
    for p in regimen._periods(conn, profile):
        items.setdefault(p["item_id"], []).append(p)
    log = regimen._cached_log(conn)
    pieces: dict[str, list[dict]] = {}  # as they stand today: the cache's rows can't know that no stop is dated ahead
    for p in log.effective(today):
        if p["stop_precision"] and p["item_id"] in items:
            ends = {f"{end}_bounds": regimen.bounds(p[f"{end}_date"], p[f"{end}_precision"]) for end in ("start", "stop")}
            pieces.setdefault(p["item_id"], []).append(items[p["item_id"]][0] | p | ends)

    def named(p: dict) -> str:
        return " ".join((p["name_entered"] or "").split()).casefold()

    def made_of(p: dict) -> frozenset[str]:
        listed = json.loads(p["rxcui_ingredients"] or "[]") or [{"name": p["name_entered"]}]
        return frozenset(f"rxcui {i['rxcui']}" if i.get("rxcui") else " ".join(str(i.get("name") or "").split()).casefold() for i in listed)

    states = {i["item_id"]: i["state"] for i in regimen.standings(conn, profile, today)}
    now = [ps[0] for item_id, ps in items.items() if states.get(item_id) == "current"]

    def again(p: dict) -> bool:
        return any(named(p) == named(c) or (made_of(p) == made_of(c) and p["form_route"] and c["form_route"]
                                                and p["form_route"].casefold() == c["form_route"].casefold())
                   for c in now)

    found: dict[str, tuple[str, dict]] = {}
    for item_id, ps in items.items():
        if states.get(item_id) == "planned":
            continue
        ended = [p for p in pieces.get(item_id, ()) if p["stop_bounds"][0] <= today and p["start_bounds"][0] <= today]
        if not ended or again(ps[0]):
            continue
        last = ended[-1]
        dated = last["stop_precision"] != "unknown"
        if (last["stop_bounds"][1] if dated else last["start_bounds"][0]) < since:
            continue
        side = "side effect" if last["stopped_for_side_effect"] else ""
        reason = last["stop_reason"] or ""
        row = {"name": last["name_entered"], "kind": last["kind"], "dose": _dose(log.last_taken(item_id, today, last["course"]) or last),
               "stopped": last["stop_date"], "precision": last["stop_precision"], "last_planned_day": regimen.planned_last_day(last),
               "reason": (f"{reason} (side effect)" if reason and side else reason or side) or None}
        at = min(last["stop_bounds"][1], today)
        if named(last) not in found or at > found[named(last)][0]:
            found[named(last)] = (at, row)
    return [row for _at, row in sorted(sorted(found.values(), key=lambda f: f[1]["name"].casefold()), key=lambda f: f[0], reverse=True)]


def _allergies(conn: sqlite3.Connection, profile: str, cites: _Cites, limits: dict[str, int], said: allergy_log.Standing | None = None,
               agents: bool = False) -> dict:
    """Every recorded allergy, stated or only suspected (`_recorded`), each as recorded; only what says the same is one row (`_merged`).
    One that an older version imported prints as it stands now against its file (`older_imports.py`); `unchecked` says that such
    a file is gone, so an allergy in it may be missing here.

    `said` is what the person says on the page, from the event files, which stands in for the cache's copy of it.
    `none_known` is the day they said there are none, and only while nothing at all is recorded (`Standing.nka`).
    `instead` is what every version prints after "Allergies: " when no row is listed. `skin_tests` is the positive skin tests
    that aren't on the list, each {"name", "day"}: test results, never allergies, whatever the person answered of them, so the
    agents' version (`agents`, without a document's withheld rows) holds no answer but the list itself."""
    rows = _recorded(conn, profile, said is None, said.older if said is not None else ())
    if said is not None:
        rows += _listed([{"substance": a["substance"], "reaction": a["reaction"], "basis": "self"} for a in said.added])
    out = _section(_merged(rows, cites), None)
    out["none_known"] = said.none["date"] if said is not None and said.nka and not rows else None
    out["instead"] = allergy_log.nka_words(out["none_known"]) if out["none_known"] else MAY_BE_ONE if said is not None and said.maybe else NOT_RECORDED
    out["unchecked"] = said is not None and said.unchecked
    out["skin_tests"] = [{"name": i["name"], "day": i["day"]} for i in skin_tests.not_listed(
        skin_tests.from_cache(conn, profile, agents), (r["substance"] for r in out["rows"]))]
    negatives = []
    if _has_table(conn, "exclusions"):
        negatives = _rows(
            conn,
            """SELECT e.match_label, e.stated_at, e.doc_id, e.page, e.line, e.line_end
               FROM exclusions e JOIN profiles p USING (profile_id)
               WHERE p.token = ? AND e.issue_id IS NULL AND e.basis = 'test_result' AND e.active = 1
               ORDER BY e.match_label COLLATE NOCASE, e.excl_id""",
            (profile,),
        )
    neg = _section(negatives, limits["negatives"], available=_has_table(conn, "exclusions"))
    for row in neg["rows"]:
        row["cite"] = cites.label(row)
    out["negatives"] = neg
    return out


_ALLERGY_ROW = ("substance", "certainty", "rxcui", "reaction", "severity", "basis", "doc_id", "page", "line", "line_end", "authored_by")
_BASES = ("test", "clinician", "self")  # the strongest first


def _recorded(conn: sqlite3.Connection, profile: str, own: bool = False, older: Iterable[older_imports.Import] = ()) -> list[dict]:
    """Every allergy the documents in the cache record: their allergy lists, and, as suspected ones, a medicine marked as an
    allergy and a condition that is one ("Allergy to penicillin"). With `own`, also the cache's copy of those the person added.
    An `older` import's list comes from its files, so an answer on Briefs counts at once."""
    certainty = "a.certainty" if _has_column(conn, "allergies", "certainty") else "NULL"  # a cache from before it
    at = "a.doc_id, a.page, a.line, a.line_end, d.authored_by"
    rows = _rows(conn, f"""SELECT a.substance, {certainty} AS certainty, a.rxcui, a.reaction, a.severity, a.basis, {at}
                           FROM allergies a LEFT JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
                           WHERE p.token = ?{"" if own else " AND a.doc_id IS NOT NULL"} ORDER BY a.id""", (profile,))
    live = {i.doc_id: i for i in older}
    rows = [r for r in rows if r["doc_id"] not in live]
    for (doc_id,) in conn.execute("SELECT doc_id FROM documents ORDER BY doc_id").fetchall() if live else ():
        if doc_id in live:
            rows += [{k: v for k, v in line.items() if k in _ALLERGY_ROW} for line in live[doc_id].lines()]
    if _has_table(conn, "record_med_mentions"):
        rows += [r | {"certainty": ideas.SUSPECTED} for r in _rows(
            conn, f"""SELECT a.name_raw AS substance, a.rxcui, a.sig_raw AS reaction, {at} FROM record_med_mentions a
                      JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id) WHERE p.token = ? AND a.context = 'allergy' ORDER BY a.id""", (profile,))]
    rows += [{k: v for k, v in r.items() if k != "icd10"} | {"certainty": ideas.SUSPECTED} for r in _rows(
        conn, f"""SELECT a.label AS substance, a.icd10, {at} FROM conditions a LEFT JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
                  WHERE p.token = ? AND a.doc_id IS NOT NULL ORDER BY a.id""", (profile,))
        if allergy_words.condition_names(r["substance"], r["icd10"])]
    return _listed(rows)


def _listed(rows: list[dict]) -> list[dict]:
    """The rows that record an allergy. A "No known allergies" isn't one, unless a reaction stands beside it: that is an
    allergy without a name, to check."""
    out = []
    for r in rows:
        r = dict.fromkeys(_ALLERGY_ROW) | r
        if not _shows(r["substance"]):
            r |= {"substance": allergy_words.UNNAMED}
        if allergy_words.says_none(r["substance"]):
            if allergy_words.no_reaction(r["reaction"]):
                continue
            r |= {"substance": allergy_words.UNNAMED, "certainty": ideas.SUSPECTED, "rxcui": None}
        out.append(r)
    return out


def _shows(text: str | None) -> bool:
    """Whether anything of it can be seen in print."""
    return any(c.isprintable() and not c.isspace() for c in text or "")


def _same(text: str | None) -> str:
    return " ".join((text or "").split()).casefold()


def _merged(rows: list[dict], cites: _Cites | None = None) -> list[dict]:
    """The rows as recorded, where only those whose name, reaction and severity are all the same, but for case and spaces,
    are one: with the strongest basis and the number of papers. Rows of one name or one RxCUI stand next to each other,
    the confirmed first. Nothing else is combined, so no line ever holds what two different records say."""
    same: dict[tuple, list[dict]] = {}
    for r in rows:
        same.setdefault(tuple(_same(r[k]) for k in ("substance", "reaction", "severity")), []).append(r)
    kin: list[tuple[set[str], list[dict]]] = []  # the lines that stand together, by their names and codes
    for group in same.values():
        group.sort(key=lambda r: r["certainty"] is not None)  # stable: else in the order they were read
        row = {k: group[0][k] for k in _ALLERGY_ROW}
        firm = [r["basis"] for r in group if r["certainty"] == row["certainty"] and r["basis"]]
        row["basis"] = min(firm, key=lambda b: _BASES.index(b) if b in _BASES else len(_BASES), default=None)
        row["papers"] = len({r["doc_id"] for r in group if r["doc_id"]})
        row["from"] = group
        keys = {_same(row["substance"]), *(f"\nrxcui {r['rxcui']}" for r in group if r["rxcui"])}
        found = [k for k in kin if k[0] & keys]
        kin = [k for k in kin if k not in found] + [(keys.union(*(k[0] for k in found)), [*(x for k in found for x in k[1]), row])]
    for _keys, lines in kin:
        lines.sort(key=lambda r: (r["certainty"] is not None, _same(r["substance"])))
    out = [r for _keys, lines in sorted(kin, key=lambda k: (k[1][0]["certainty"] is not None, _same(k[1][0]["substance"]))) for r in lines]
    for row in out:
        group = row.pop("from")
        if cites is not None:
            row["cite"] = next(filter(None, map(cites.label, group)), None)  # one paper that says it; `papers` counts the rest
    return out


def _ref_key(e: dict) -> tuple:
    """What makes two evidence rows one ref on the brief: the same paper, the same cited place, or, with neither, the
    same kind."""
    if e["pmid"]:
        return ("pmid", e["pmid"])
    if e["doc_id"] and (_whole(e["page"]) is not None or _whole(e["line"]) is not None):
        return ("doc", e["kind"], e["doc_id"], e["page"], e["line"], e["line_end"])
    return ("kind", e["kind"])


def _possibility_ref(e: dict, cites: _Cites) -> str:
    """One evidence row as the brief cites it: a paper as "PubMed <PMID>", a cited page or lines as its kind and the
    brief's label ("imaging A2"), anything else as its kind alone, as the Possibilities page names it."""
    if e["pmid"]:
        return f"PubMed {e['pmid']}"
    kind = (e["kind"] or "").replace("_", " ")
    cite = cites.label(e)
    return f"{kind} {cite}" if cite else kind


def _possibilities(conn: sqlite3.Connection, profile: str, cites: _Cites, limits: dict[str, int]) -> dict:
    """The open possibilities: hypotheses marked "considering", newest run first and in the run's order, each with
    its label and the refs for and against it, each ref once per side. Only the rows and refs shown are cited."""
    if not (_has_table(conn, "hypotheses") and _has_table(conn, "hypothesis_evidence")):
        return _section([], limits["possibilities"], available=False)
    rows = _rows(
        conn,
        """SELECT h.hyp_id, h.label FROM hypotheses h JOIN differential_runs r USING (run_id) JOIN profiles p ON p.profile_id = h.profile_id
           WHERE p.token = ? AND h.status = 'considering' ORDER BY r.ts DESC, r.run_id DESC, h.rowid""",
        (profile,),
    )
    out = _section(rows, limits["possibilities"])
    cap = limits["possibility_refs"]
    for row in out["rows"]:
        found = _rows(
            conn,
            """SELECT e.direction, e.kind, e.doc_id, e.page, e.line, e.line_end, e.pmid, d.authored_by
               FROM hypothesis_evidence e LEFT JOIN documents d USING (doc_id) WHERE e.hyp_id = ? ORDER BY e.id""",
            (row["hyp_id"],),
        )
        for side in ("for", "against"):
            distinct: dict[tuple, dict] = {}
            for e in found:
                if e["direction"] == side:
                    distinct.setdefault(_ref_key(e), e)
            refs = [_possibility_ref(e, cites) for e in list(distinct.values())[:cap]]
            row[side] = {"refs": refs, "more": len(distinct) - len(refs)}
    return out


def open_follow_ups(conn: sqlite3.Connection, profile: str, today: str | None = None,
                    closed: set[tuple[str, int]] = frozenset()) -> list[dict]:
    """The profile's open follow-ups, read straight from `follow_ups`, soonest due first, less those in `closed`
    (doc_id, position in its document). `today` is unused: it is there so M5's scanner can take this one's place."""
    rows = _rows(
        conn,
        """SELECT f.text, f.due_by, f.doc_id, f.page, f.line, f.line_end, f.row, d.authored_by
           FROM (SELECT f.*, ROW_NUMBER() OVER (PARTITION BY f.doc_id ORDER BY f.id) - 1 AS row FROM follow_ups f) f
           JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
           WHERE p.token = ? AND f.status = 'open'
           ORDER BY COALESCE(f.due_by, '9999'), d.doc_date, f.id""",
        (profile,),
    )
    return [r for r in rows if (r["doc_id"], r["row"]) not in closed]


def _open_loops(conn: sqlite3.Connection, profile: str, today: str, closed: set[tuple[str, int]], cites: _Cites,
                source: OpenLoops | None, limits: dict[str, int]) -> dict:
    # The scanner's entries are pure data (doc_id, row, due_by, ...); the text and page come from `follow_ups`.
    detail = {(r["doc_id"], r["row"]): r for r in open_follow_ups(conn, profile)}
    rows = []
    for r in (source or open_follow_ups)(conn, profile, today, closed):
        d = detail.get((r.get("doc_id"), r.get("row")), {})
        rows.append({"text": r.get("text") or d.get("text") or "", "due_by": r.get("due_by", d.get("due_by")),
                     "doc_id": r.get("doc_id"), **{k: r.get(k, d.get(k)) for k in ("page", "line", "line_end")},
                     **({"authored_by": r.get("authored_by", d.get("authored_by"))}
                        if r.get("authored_by", d.get("authored_by")) is not None else {})})
        if r.get("suggested"):  # the best one, to check: nothing here closes the follow-up
            best = r["suggested"][0]
            rows[-1]["answer"] = {k: best[k] for k in ("doc_id", "doc_date", "holds")} | {"checked": bool(best["score"])}
    out = _section(rows, limits["open_loops"])
    for row in out["rows"]:
        row["cite"] = cites.label(row)
    return out


def check_profile(profile: str) -> str:
    if not isinstance(profile, str) or not re.fullmatch(PROFILE, profile):
        raise UserError("give a profile token, as pa")
    return profile


def require_profile(conn: sqlite3.Connection, profile: str) -> None:
    check_profile(profile)
    if conn.execute("SELECT 1 FROM profiles WHERE token = ?", (profile,)).fetchone() is None:
        raise UserError("the cache has no profile with that token; if it was added since, run Update database on Setup (or `uv run diagnoser rebuild`)")


def _questions(draft: dict | None) -> dict:
    """The drafted questions (`brief_agent.latest`), in priority order; a placeholder without a draft."""
    if draft is None:
        return _section([], None, placeholder=True)
    return _section([{"text": q} for q in draft["questions"]], None, placeholder=not draft["questions"]) | {
        "drafted": draft["drafted"], "waiting": draft.get("waiting", 0)}


def hidden_sections(values) -> tuple[str, ...]:
    """The sections to leave out, from a form's `hide` values: known names only, in the brief's order."""
    asked = {str(v) for v in (values or ())}
    return tuple(name for name in (*SECTIONS, DIARIES) if name in asked)


def assemble(conn: sqlite3.Connection, profile: str, today: str | None = None, open_loops: OpenLoops | None = None,
             closed: set[tuple[str, int]] = frozenset(), questions: dict | None = None, limits: dict[str, int] | None = None,
             open_reconciliation: int | None = None, hidden: tuple[str, ...] = (), view: str = "printed",
             agents: bool = False, allergies: allergy_log.Standing | None = None, papers: dict | None = None, open_diagnoses: int = 0) -> dict:
    """The brief's content for one profile, from the cache. `open_loops` is the hook for M5's scanner;
    `closed` names follow-ups closed in the event files since the last rebuild; `questions` is the latest draft;
    `limits` replaces some of `LIMITS`; `hidden` names sections the owner left out, which are neither printed nor cited;
    `view` is the range the labs are judged against (`check_view`), recorded as `range_view` with the set view's
    sources as `range_sources`; `agents` gives the set view the verdicts agents may see (`_labs`); `allergies`
    is what the person says of theirs (`allergy_log.standing`), without which the brief never says there are none.
    `papers` counts the papers whose results can't be here yet (`papers_left.waiting`). `open_diagnoses`: see `_issues`."""
    limits = LIMITS | (limits or {})
    view = check_view(view)
    require_profile(conn, profile)
    today = today or date.today().isoformat()
    hidden = tuple(name for name in hidden_sections(hidden) if name in SECTIONS)
    cites = _Cites()
    unused = _Cites()  # a hidden section cites into this one, so its pages are neither labelled nor appended

    def c(name: str) -> _Cites:
        return unused if name in hidden else cites

    sections = {
        "questions": _questions(questions),
        "issues": _issues(conn, profile, limits, open_diagnoses),
        "labs": _labs(conn, profile, c("labs"), limits, view, agents),
        "medications": _medications(conn, profile, limits, open_reconciliation, today),
        "allergies": _allergies(conn, profile, c("allergies"), limits, allergies, agents),
        "possibilities": _possibilities(conn, profile, c("possibilities"), limits),
        "open_loops": _open_loops(conn, profile, today, closed, c("open_loops"), open_loops, limits),
    }
    sources = sections["labs"].pop("range_sources")
    try:
        held_row = conn.execute(
            "SELECT COALESCE(SUM(d.held_rows), 0) FROM documents d JOIN profiles p USING (profile_id) WHERE p.token = ?",
            (profile,),
        ).fetchone()
        held_rows = int(held_row[0] or 0) if held_row else 0
    except sqlite3.OperationalError:
        held_rows = 0
    for name in hidden:  # left out: no rows, so `brief.json` holds no labels pointing at pages that weren't appended
        sections[name] = _emptied(sections[name]) | {"hidden": True}
    return {
        "kind": KIND,
        "profile": profile,
        "generated": today,
        "order": list(SECTIONS),
        "titles": dict(TITLES),
        "sections": sections,
        "hidden": list(hidden),
        "cited": cites.cited(),
        "range_view": view,
        "range_sources": [] if "labs" in hidden else sources,
        "held_rows": held_rows,
        "papers": papers,
    }


def _emptied(section: dict) -> dict:
    """The section with the same keys and no rows, its nested sections (allergies' negatives) too."""
    out = {k: (_emptied(v) if isinstance(v, dict) and "rows" in v else v) for k, v in section.items()}
    if "rows" in out:
        out["rows"] = []
    if "more" in out:
        out["more"] = 0
    if "extras_more" in out:
        out["extras_more"] = 0
    if "needs_confirmation" in out:
        out["needs_confirmation"] = []
    if "skin_tests" in out:
        out["skin_tests"] = []
    if "none_known" in out:  # leaving the allergies out never says there are none
        out["none_known"], out["instead"], out["unchecked"] = None, NOT_RECORDED, False
    for count in ("waiting", "open_diagnoses"):
        if count in out:
            out[count] = 0
    for said in ("nothing", "unjudged", "outside_set"):
        if said in out:
            out[said] = None
    return out


def counts(brief: dict) -> dict[str, int]:
    s = brief["sections"]
    return {
        "issues": len(s["issues"]["rows"]) + s["issues"]["more"],
        "labs": len(s["labs"]["rows"]) + s["labs"]["more"] + s["labs"]["extras_more"],
        "medications": len(s["medications"]["rows"]) + s["medications"]["more"],
        "planned": len(s["medications"].get("planned", {}).get("rows", [])),
        "stopped": len(s["medications"].get("stopped", {}).get("rows", [])) + s["medications"].get("stopped", {}).get("more", 0),
        "allergies": len(s["allergies"]["rows"]) + s["allergies"]["more"],
        "negatives": len(s["allergies"]["negatives"]["rows"]) + s["allergies"]["negatives"]["more"],
        "possibilities": len(s["possibilities"]["rows"]) + s["possibilities"]["more"],
        "questions": len(s["questions"]["rows"]),
        "questions_waiting": s["questions"].get("waiting", 0),
        "open_loops": len(s["open_loops"]["rows"]) + s["open_loops"]["more"],
        "cited": len(brief["cited"]),
    }


# ---- rendering -------------------------------------------------------------------------


def _env() -> Environment:
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True, trim_blocks=True, lstrip_blocks=True)
    env.filters["local_day"] = local_day  # a ruling's UTC stamp, printed as the day it was here
    env.filters["day_words"] = day_words  # "6 Mar 2027": a date in figures is read as another day where the order differs
    env.globals["skin_heading"], env.globals["skin_no_date"] = skin_tests.HEADING, skin_tests.NO_DATE
    return env


_NAME_MAX = 120


def identity(root: Path, profile: str) -> dict[str, str]:
    """The name and date of birth printed on the brief, from private/profiles.toml (owner, 1 Dec 2026).

    `brief_name`, or `display_name` without it, and `birth_date` as YYYY-MM-DD (a TOML date or a string).
    A value that is missing or malformed is left out, so its line stays blank. Never logged or printed."""
    path = root / "private" / "profiles.toml"
    try:
        entry = tomllib.loads(path.read_text(encoding="utf-8")).get("profiles", {}).get(check_profile(profile), {})
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}
    if not isinstance(entry, dict):
        return {}
    out: dict[str, str] = {}
    name = entry.get("brief_name") or entry.get("display_name")
    if isinstance(name, str) and name.strip() and len(name.strip()) <= _NAME_MAX:
        out["name"] = " ".join(name.split())
    if born := birth_date(entry):
        out["birth_date"] = born
    return out


def render_html(brief: dict, who: dict[str, str] | None = None, size: float = FITS[0][0], preview: dict | None = None,
                view: str | None = None, kept: dict | None = None) -> str:
    """The page, in type of `size` points. `kept` is what the diaries counted (`diaries.for_brief`), None when they are left out. `who` (from `identity`) fills the name and date of birth; without it they are blank lines.

    `view` is the range view the page shows: the one the brief was assembled in (`range_view`), which it defaults to.
    `preview` (the page's Briefs preview) adds a toolbar that never prints, and drops the file's own policy for the page's;
    its range switch is offered only once the set view can be taken (`set_view_ready`)."""
    made = brief.get("range_view", "printed")
    if view is not None and check_view(view) != made:
        raise ValueError(f"the brief was assembled in the {made} view, not the {view} view")
    left_empty = [TITLES[n] for n in HIDDEN_WHEN_EMPTY if n not in brief.get("hidden", []) and not brief["sections"][n]["rows"]
                  and not brief["sections"][n].get("open_diagnoses")]
    return _env().get_template("brief.html").render(
        brief=brief, s=brief["sections"], left_empty=left_empty, who=who or {}, size=size, hidden=[*brief.get("hidden", []), *([DIARIES] if kept is None else [])],
        kept=kept or {"rows": [], "unread": 0}, preview=preview,
        view=made, ranges=ranges_line(brief), dagger=DAGGER, offer_set=set_view_ready(), may_be_one=MAY_BE_ONE, papers_said=papers_left.lines(brief.get("papers")),
    )


def find_edge() -> Path | None:
    from diagnoser import winsys

    return winsys.find_edge()


def kill_tree(proc) -> None:
    """End a process and every process it started (on Windows, `taskkill /T /F`), then reap it."""
    if sys.platform == "win32":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
                           capture_output=True, check=False, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        proc.kill()
        proc.wait(timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


def kill_profile(profile_dir: Path) -> None:
    """End the Edge processes whose command line names this throwaway profile (Windows). Once the process that was
    started has exited, `kill_tree` can't reach the one it handed the print to. The owner's own Edge is never matched."""
    name = Path(profile_dir).name  # the folder's random name, as Edge may spell the rest of the path its own way
    if sys.platform != "win32" or not name.startswith(EDGE_PROFILE):
        return
    script = ("Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
              "Where-Object { $_.CommandLine -and $_.CommandLine.Contains($env:DIAGNOSER_EDGE_PROFILE) } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], stdin=subprocess.DEVNULL,
                       capture_output=True, check=False, timeout=30, env=os.environ | {"DIAGNOSER_EDGE_PROFILE": name})
    except (OSError, subprocess.TimeoutExpired):
        pass


def _pdf_complete(path: Path) -> bool:
    """Whether the PDF is there to its end: Edge writes it in one go, but a reader can still see it half written."""
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 1024))
            return b"%%EOF" in f.read()
    except OSError:
        return False


def _await_pdf(pdf_path: Path, profile_dir: Path, deadline: float) -> None:
    """Edge may hand the print to a second process and exit 0 at once, so the first one's exit doesn't mean it is done.

    The browser holds `lockfile` in its profile while it runs (Windows): once that has come and gone, no PDF is coming.
    After the PDF, wait for the browser to leave the profile, so the folder can be removed.
    """
    lock, seen = profile_dir / "lockfile", False
    while not _pdf_complete(pdf_path):
        running = lock.exists()
        if (seen and not running) or time.monotonic() >= deadline:
            break
        seen = seen or running
        time.sleep(EDGE_POLL)
    leave_by = min(deadline, time.monotonic() + EDGE_EXIT_WAIT)
    while lock.exists() and time.monotonic() < leave_by:
        time.sleep(EDGE_POLL)


def html_to_pdf(html_path: Path, pdf_path: Path, edge: Path | None = None, timeout: int = EDGE_TIMEOUT) -> None:
    """Print a local HTML file to PDF with headless Edge, in a throwaway profile. Errors name no path."""
    exe = edge or find_edge()
    if exe is None:
        raise UserError("Microsoft Edge wasn't found, and the brief is printed to PDF with it. The HTML was written; install Edge and run again.")
    with tempfile.TemporaryDirectory(prefix=EDGE_PROFILE, ignore_cleanup_errors=True) as profile_dir:
        cmd = [
            str(exe), "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
            "--disable-sync", "--disable-background-networking", "--disable-component-update", "--no-pings",
            f"--user-data-dir={profile_dir}", "--no-pdf-header-footer", f"--print-to-pdf={pdf_path}", html_path.resolve().as_uri(),
        ]
        deadline = time.monotonic() + timeout
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            raise UserError("Edge couldn't be started to print the brief") from None
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(proc)  # Edge's child processes hold the temporary profile open
            kill_profile(Path(profile_dir))
            raise UserError(f"Edge didn't finish printing the brief within {timeout} seconds") from None
        if proc.returncode == 0:
            _await_pdf(pdf_path, Path(profile_dir), deadline)
            if (Path(profile_dir) / "lockfile").exists():  # still running, and nothing else would end it
                kill_profile(Path(profile_dir))
    if not _pdf_complete(pdf_path):
        raise UserError("Edge didn't write the brief's PDF")


def _source_page(cfg, inventory, doc_id: str, page: int):
    """(an open PDF, the page's index in it) for a page of the raw document, if its file is where the inventory saw it,
    opens without a password and has that page; else None. A photo or scan image gives a PDF of that page alone, made
    from its pixels (pictures.py), so nothing else the file holds reaches the brief. May raise on a file that can't
    be read; the caller counts that as not found."""
    from diagnoser import pictures
    from diagnoser.pdflib import pymupdf

    from diagnoser.extract import locate
    from diagnoser.inventory import sha256_file
    from diagnoser.pages import IMAGE

    entry = inventory.entries.get(doc_id)
    base = cfg.raw_roots.get(entry.root) if entry else None
    path = locate(base, entry.path) if base else None
    if path is None or sha256_file(path) != entry.sha256:
        return None
    if entry.kind == IMAGE:
        return pictures.page_document(path, entry.format, page, small=True), 0
    try:
        doc = pymupdf.open(path)
    except Exception:  # PyMuPDF's errors quote the path
        return None
    if doc.needs_pass:
        doc.close()
        return None
    if not doc.is_pdf:
        converted = pymupdf.open("pdf", doc.convert_to_pdf())
        doc.close()
        doc = converted
    if not 1 <= page <= doc.page_count:
        doc.close()
        return None
    return doc, page - 1


# The appended text pages: A4 in points, Courier, and how many characters and lines one holds.
_TEXT_PAGE, _TEXT_FONT, _TEXT_SIZE, _TEXT_WIDTH, _TEXT_LINES = (595, 842), "cour", 8, 96, 76


def _source_lines(cfg, inventory, doc_id: str) -> list[str] | None:
    """A text document's lines, as the inventory counted them (textdoc.py; a Word file's or a web page's are its
    converter's), if its file is where the inventory saw it with the same hash; else None. A tabular document gives
    None: its raw cells are never shown."""
    from diagnoser import textdoc
    from diagnoser.extract import locate
    from diagnoser.inventory import sha256_file
    from diagnoser.pages import TEXT

    entry = inventory.entries.get(doc_id)
    base = cfg.raw_roots.get(entry.root) if entry else None
    path = locate(base, entry.path) if base else None
    if path is None or entry.kind != TEXT or sha256_file(path) != entry.file_sha256:
        return None
    return textdoc.read_entry(path, entry).lines


def _runs_label(runs: list[list[int]]) -> str:
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def text_pages(label: str, doc_id: str, lines: list[str], runs: list[list[int]], authored_by: str | None = None) -> list[str]:
    """The cited runs of a text document as numbered lines, wrapped and split into pages; each page starts with the
    label's stamp. A run past the end of the file stops at its last line."""
    import textwrap

    body: list[str] = []
    width = len(str(len(lines)))
    for n, (a, b) in enumerate(runs):
        if n:
            body.append("")
        for i in range(a, min(b, len(lines)) + 1):
            prefix = f"{i:>{width}}  "
            parts = textwrap.wrap(lines[i - 1].expandtabs(4), _TEXT_WIDTH - len(prefix), drop_whitespace=False) or [""]
            body += [prefix + parts[0], *(" " * len(prefix) + p for p in parts[1:])]
    note = _NOTES.get(authored_by, "")
    stamp = f"{label}  {doc_id} lines {_runs_label(runs)}{note}"
    per = _TEXT_LINES - 2
    return ["\n".join([stamp, "", *body[k:k + per]]) for k in range(0, max(len(body), 1), per)]


def _tabular_rows(root: Path, doc_id: str) -> list[dict] | None:
    """The mapped lab rows of a verified tabular document, never the raw CSV/TSV cells."""
    for path in sorted((root / "verified").glob(f"*/{doc_id}.json")):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("source_kind") == "tabular":
            return [r for r in rec.get("lab_results", []) if isinstance(r, dict)]
    return None


def tabular_pages(label: str, doc_id: str, rows: list[dict], runs: list[list[int]]) -> list[str]:
    """The cited lines of a mapped lab table, rendered from its mapped columns only. What is wider than its column goes on
    below in it: a value or a range that is cut reads as another one."""
    import textwrap
    from itertools import zip_longest

    cited_rows = [r for r in rows if any(a <= (r.get("line") or 0) <= b for a, b in runs)]
    widths = (4, 20, 10, 8, 13, 4, 10)
    heads = ("Line", "Test", "Value", "Unit", "Range", "Flag", "Collected")
    body: list[str] = ["  ".join(h.ljust(w) for h, w in zip(heads, widths, strict=False)).rstrip()]
    body.append("-" * len(body[0]))
    for r in cited_rows:
        cells = [str(r.get("line", "")).rjust(4), *(str(r.get(k) or "") for k in ("analyte_raw", "value_raw", "unit_raw", "ref_text", "flag")),
                 str(r.get("collected_at") or "")[:10]]
        for parts in zip_longest(*(textwrap.wrap(c, w, drop_whitespace=i > 0) or [""] for i, (c, w) in enumerate(zip(cells, widths, strict=False))), fillvalue=""):
            body.append("  ".join(p.ljust(w) for p, w in zip(parts, widths, strict=False)).rstrip())
    stamp = f"{label}  {doc_id} lines {_runs_label(runs)}"
    per = _TEXT_LINES - 2
    return ["\n".join([stamp, "", *body[k:k + per]]) for k in range(0, max(len(body), 1), per)]


def append_pages(cfg, brief_pdf: bytes, cited: list[dict]) -> tuple[bytes, int, int]:
    """The brief with each cited original page appended and stamped with its label, and each cited text or tabular
    document's lines appended: (pdf, appended, not found)."""
    from diagnoser.pdflib import pymupdf

    from diagnoser.inventory import Inventory

    inventory = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
    out = pymupdf.open("pdf", brief_pdf)
    appended = missing = 0
    try:
        for c in cited:
            before = out.page_count
            src = None
            try:
                if "lines" in c:
                    entry = inventory.entries.get(c["doc_id"])
                    if entry is not None and entry.kind == "tabular":
                        trows = _tabular_rows(cfg.data_root, c["doc_id"])
                        pages_text = tabular_pages(c["label"], c["doc_id"], trows, c["lines"]) if trows is not None else []
                    else:
                        got = _source_lines(cfg, inventory, c["doc_id"])
                        pages_text = text_pages(c["label"], c["doc_id"], got, c["lines"], c.get("authored_by")) if got is not None else []
                    for text in pages_text:
                        page = out.new_page(width=_TEXT_PAGE[0], height=_TEXT_PAGE[1])
                        page.insert_text((36, 40), text, fontname=_TEXT_FONT, fontsize=_TEXT_SIZE)
                else:
                    if found := _source_page(cfg, inventory, c["doc_id"], c["page"]):
                        src, at = found
                if src is not None:
                    out.insert_pdf(src, from_page=at, to_page=at)
                    note = _NOTES.get(c.get("authored_by"), "")
                    out[-1].insert_text((12, 12), f"{c['label']}  {c['doc_id']} p.{c['page']}{note}", fontsize=7)
            except Exception:  # one unreadable original costs its page, not the brief; PyMuPDF's errors quote paths
                while out.page_count > before:  # drop a page half-inserted before the error
                    out.delete_page(-1)
            finally:
                if src is not None:
                    src.close()
            if out.page_count > before:
                appended += 1
            else:
                missing += 1
        return out.tobytes(garbage=3, deflate=True), appended, missing
    finally:
        out.close()


def export_dir(root: Path, profile: str, day: str) -> Path:
    return root / "exports" / check_profile(profile) / f"{day}-{KIND}"


def paper_allergies(conn: sqlite3.Connection, profile: str, older: Iterable[older_imports.Import] = ()) -> list[str]:
    """What the documents in the cache record an allergy to, as the brief lists it."""
    names: dict[str, str] = {}
    for r in _merged(_recorded(conn, profile, older=older)):  # each name once, as confirmed where one row is
        names.setdefault(_same(r["substance"]), r["substance"] + (" (not confirmed)" if r["certainty"] else ""))
    return list(names.values())


def papers_behind(conn: sqlite3.Connection, root: Path, cache_db: Path, profile: str) -> bool:
    """Whether a checked or imported document was added, changed or taken away since the cache was made. By the files' names
    and times alone, so nothing is opened. A time well ahead of this clock (another computer's) tells nothing, as no rebuild would pass it;
    the few seconds allowed are for the file system's clock, which is finer than ours."""
    held = {d for (d,) in conn.execute(
        "SELECT doc_id FROM documents JOIN profiles USING (profile_id) WHERE token = ? AND status = 'verified'", (profile,))}
    files = {p.stem: p.stat().st_mtime for rel, p in iter_files(root / "verified" / profile) if rel.endswith(".json") and "/" not in rel}
    made, now = cache_db.stat().st_mtime, time.time()
    return files.keys() != held or any(made < at <= now + 5 for at in files.values())


# What a rebuild reads besides the log, the checked papers, an AI's runs and profiles.toml, and agents see the result of: what was
# confirmed on Mappings, imported files and looked-up medicine names. Not the phone's answers as they came (`imports/phone`): each is an
# entry of the log too, and one can be a diary's. Not the inventory or the papers that wait on Review, whose results count for nothing yet,
# nor a switch of Auto-read (docs/follow-ups.md).
ALSO_READ = ("mappings", "imports", "refcache/rxnav")


def files_behind(conn: sqlite3.Connection, root: Path, cache_db: Path) -> bool:
    """Whether the cache lacks an AI's run, or a file of `ALSO_READ` was written since it was made, by its time alone, as
    `papers_behind` judges it. One taken away isn't seen."""
    if {p.stem for rel, p in iter_files(root / "differentials") if rel.endswith(".json")} != {r for (r,) in conn.execute("SELECT run_id FROM differential_runs")}:
        return True
    made, now = cache_db.stat().st_mtime, time.time()
    for name in ALSO_READ:
        for rel, path in iter_files(root / name):
            if not (name == "imports" and rel.startswith("phone/")) and made < path.stat().st_mtime <= now + 5:
                return True
    return False


def cache_state(root: Path, cache_db: Path, *, for_agents: bool = False) -> str:
    """"current", "behind" (it doesn't match the event files, or a birth date or sex changed since) or "unchecked" (the check
    itself failed, or an event file can't be opened; nothing is logged, since a message may hold a path).

    `for_agents` asks about everything `query` and `doc` can show: every kind of entry, and the papers, people and other
    files too. It leaves out the entries agents must not learn of, a diary's and an answer to a positive skin test: saying
    "behind" for one would tell that it was made (ARCHITECTURE 5.4). And what was sent to Gemini, which changes no answer."""
    from diagnoser import diaries, evidence, sent_papers
    from diagnoser.trends import open_cache

    conn = open_cache(cache_db)
    if conn is None:
        return "unchecked"
    try:
        cached = conn.execute("SELECT profile_id, token FROM profiles ORDER BY profile_id").fetchall()
        for profile_id, token in cached:
            if for_agents:
                evidence.check_current(conn, root, profile_id, token, None, (*diaries.KINDS, *allergy_log.SKIN_KINDS, *sent_papers.KINDS))
            else:
                evidence.check_current(conn, root, profile_id, token)
            evidence.check_verdicts(conn, root, token)
        if for_agents:
            people = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8")).get("profiles", {})
            if set(people) - {token for _, token in cached} or any(papers_behind(conn, root, cache_db, token) for _, token in cached) or files_behind(conn, root, cache_db):
                return "behind"
        return "current"
    except evidence.FilesHeld:
        return "unchecked"
    except UserError:
        return "behind"
    except Exception:
        return "unchecked"
    finally:
        conn.close()


def allergies_now(root: Path, cache_db: Path, profile: str) -> tuple[allergy_log.Standing, list[str]]:
    """(where the profile's allergies stand, `paper_allergies`), to work out once and hand to `current`."""
    from diagnoser.trends import open_cache

    papers: list[str] = []
    skin: list[dict] = []
    listed: list[str] = []
    older = older_imports.load(root, profile)
    if (conn := open_cache(cache_db)) is not None:
        try:
            papers = paper_allergies(conn, profile, older)
            skin, listed = skin_now(conn, profile, older)
        finally:
            conn.close()
    return allergy_log.standing(root, profile, bool(papers), older, skin, listed), papers


def skin_now(conn: sqlite3.Connection, profile: str, older: Iterable[older_imports.Import] = ()) -> tuple[list[dict], list[str]]:
    """(the positive skin tests, the names on the allergy list the documents make), for `allergy_log.standing`."""
    return skin_tests.from_cache(conn, profile), [r["substance"] for r in _merged(_recorded(conn, profile, older=older))]


def current(root: Path, cache_db: Path, profile: str, today: str | None = None, open_loops: OpenLoops | None = None,
            limits: dict[str, int] | None = None, hidden: tuple[str, ...] = (), view: str = "printed",
            stale_ok: bool = False, agents: bool = False, said: allergy_log.Standing | None = None,
            papers: dict | None = None) -> dict:
    """The brief assembled now: the cache, the closures in the event files and the newest drafted questions.

    Refuses while the cache lacks an entry `evidence.WATCHED` covers, so a medication changed a minute ago is never
    missing from a printed brief. The set-range decisions among them count in the set view only, where
    `set_ranges.stale` watches them: the printed view shows nothing they change. The typed home readings never count: no brief prints them. Nor do the allergies
    typed on the page, which are read from the event files here.
    Open reconciliation rows are counted from the cache plus answered events.
    In the set `view` it refuses first while the cache lacks a set-range decision (`set_ranges.stale`), unless
    `stale_ok` (the preview, which shows a banner instead and is told so by `range_stale`). `agents`: see `assemble`.
    `said` is where the allergies stand (`allergies_now`), when the caller knows it: working it out reads every document.
    `papers` is `papers_left.waiting`, which needs this computer's folders; without it the brief says it doesn't know."""
    from diagnoser import brief_agent, evidence, followups, home_readings, panels, paper_diagnoses, reconcile, set_ranges
    from diagnoser.trends import open_cache

    check_profile(profile)
    view = check_view(view)
    today = today or date.today().isoformat()
    open_loops = open_loops or followups.open_loops  # M5's scanner
    conn = open_cache(cache_db)
    if conn is None:
        raise UserError("there is no cache yet; run Update database on Setup (or `uv run diagnoser rebuild`) first")
    conn.row_factory = None
    try:
        require_profile(conn, profile)
        (pid,) = conn.execute("SELECT profile_id FROM profiles WHERE token = ?", (profile,)).fetchone()
        stale = view == "set" and set_ranges.stale(conn, root, [profile])
        if stale and not stale_ok:
            raise UserError(SET_STALE)
        evidence.check_current(conn, root, pid, profile, tuple(k for k in evidence.WATCHED if k not in (*set_ranges.EVENT_KINDS, *home_readings.KINDS, *allergy_log.KINDS)))
        if panels.stale(conn, root):  # a panel is one decision for everyone, so it may be in another profile's log
            raise UserError(PANELS_STALE)
        closed = followups.closed_in_files(root, profile, conn)
        open_rec = reconcile.open_count(conn, root, profile)
        if said is None:
            older = older_imports.load(root, profile)
            said = allergy_log.standing(root, profile, bool(paper_allergies(conn, profile, older)), older, *skin_now(conn, profile, older))
        listed: list[dict] = []

        def loops(*args) -> list[dict]:
            listed.extend(got := open_loops(*args))
            return got

        made = assemble(conn, profile, today, loops, closed, brief_agent.latest(root, profile, today), limits,
                        open_rec, hidden, view, agents, said, papers or dict(papers_left.UNKNOWN),
                        paper_diagnoses.open_count(root, profile))
        if stale_ok:  # the preview's banner; never saved, as only `render` writes `brief.json` and it never passes this
            made["range_stale"] = stale
            made["loops_at"] = [f"{r.get('doc_id')}-{r.get('row')}" for r in listed]  # each one's own form on Trends, in the section's order
            made["papers_behind"] = papers_behind(conn, root, cache_db, profile)
        return made
    finally:
        conn.close()


def _printed(html_path: Path) -> bytes:
    """The HTML file printed to PDF by Edge, as bytes; the working file is removed."""
    page_pdf = tmp_name(html_path.with_name(PDF))
    try:
        html_to_pdf(html_path, page_pdf)
        return page_pdf.read_bytes()
    finally:
        try:
            page_pdf.unlink(missing_ok=True)
        except OSError:
            pass  # a browser still holds it; our own `*.tmp` leftovers warn and are cleaned up (PLAN §4.4)


def render(cfg, cache_db: Path, profile: str, today: str | None = None, open_loops: OpenLoops | None = None,
           hidden: tuple[str, ...] = (), view: str = "printed") -> tuple[Path, dict[str, int]]:
    """Assemble, render and save the brief with its appendix, less the `hidden` sections, its labs in the range `view`.
    Returns the PDF's path and counts. A second brief on the same day replaces the first, and its `brief.json` records
    the view it was made in (`range_view`) and how many pages come before the appendix (`brief_pages`). It also holds the brief as agents may see it (`FOR_AGENTS`),
    the only part of it `brief show` prints. Refuses, with nothing written, while papers changed since the cache was made
    (`papers_behind`), as `current` does for a late log entry."""
    from diagnoser.pdflib import pymupdf
    from diagnoser.trends import open_cache

    view = check_view(view)
    today = today or date.today().isoformat()
    folder = export_dir(cfg.data_root, profile, today)
    who = identity(cfg.data_root, profile)  # into the HTML only: brief.json stays without it
    if (conn := open_cache(cache_db)) is not None:  # with none, `current` says so
        try:
            if papers_behind(conn, cfg.data_root, cache_db, profile):
                raise UserError(PAPERS_STALE)
        finally:
            conn.close()
    left = papers_left.waiting(cfg, profile)
    said, _papers = allergies_now(cfg.data_root, cache_db, profile)
    # In both views and at the full caps: the step that fits the owner's page follows the owner's verdicts and what the diaries
    # print, so its cuts would tell an agent of either.
    extra = {FOR_AGENTS: current(cfg.data_root, cache_db, profile, today, open_loops, None, hidden, view, agents=True, said=said, papers=left)}
    kept = None if DIARIES in hidden_sections(hidden) else diaries.for_brief(cfg.data_root, profile, today)
    html = None
    for size, limits in FITS:
        brief = current(cfg.data_root, cache_db, profile, today, open_loops, limits, hidden, view, said=said, papers=left)
        if (now := render_html(brief, who, size, view=view, kept=kept)) == html:
            continue  # the step had nothing to cut, so it would print the same pages
        html = now
        folder.mkdir(parents=True, exist_ok=True)
        atomic_write_text(folder / INPUT, json.dumps(brief | extra, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
        atomic_write_text(folder / HTML, html)
        data = _printed(folder / HTML)
        with pymupdf.open("pdf", data) as doc:
            brief_pages = doc.page_count
        if brief_pages == 1:
            break
    data, appended, missing = append_pages(cfg, data, brief["cited"])
    atomic_write_bytes(folder / PDF, data)
    atomic_write_text(folder / INPUT, json.dumps(brief | extra | {"brief_pages": brief_pages}, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return folder / PDF, counts(brief) | {"brief_pages": brief_pages, "appended": appended, "not_found": missing}


def summary(profile: str, n: dict[str, int]) -> str:
    return (
        f"Rendered the brief for profile {profile}: {n['labs']} lab result(s), {n['medications']} medication(s), "
        f"{n['allergies']} allerg(ies), {n['negatives']} negative(s), {n['issues']} issue(s), {n['questions']} question(s), {n['open_loops']} open loop(s); "
        f"{n['brief_pages']} brief page(s) and {n['appended']} cited page(s) or document lines appended"
        + (f", {n['not_found']} cited page(s) or document lines not found where the inventory saw them" if n["not_found"] else "")
        + (f". {n['questions_waiting']} question(s) from an earlier day were left out: the Briefs page asks whether to print them again"
           if n.get("questions_waiting") else "")
        + "."
    )

