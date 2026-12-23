"""Possible diagnoses: the runs, their hypotheses, and what was ruled out (PLAN §5.3).

A run is one immutable file, `differentials/<profile>/<run_id>.json`, written
by `record-differential`. Everything the owner then says about it (a hypothesis
is being considered, something is ruled out and why, a ruling-out is withdrawn)
is an event typed on the page, never in the CLI (§4.5). `rebuild` loads the
files first, then replays the events over them, in time order.

**The run file** holds the run's metadata (`version`, `run_id`, `profile`,
`issue_id`, `ts`, `model`, `prompt_version`, `context_hash`), the
pseudonymized `context`, the model's `output` as submitted, the `validation`
result, and `hypotheses`: each with `label`, `rationale`,
`confirm_or_refute_by`, an optional `icd10`, and its `evidence`. A run
recorded since the PubMed search also holds `searches` (each search on its
issue and bundle: the query sent and the PMIDs returned, `literature.py`) and
`owner_papers` (the PMIDs the owner had listed for the issue). The tables
come from `hypotheses`; the rest of the file is there for the page and for
audit. A file that doesn't fit stops `rebuild` with its run_id and the key,
never a value.

- **`hyp_id`** is `<run_id>-<n>`, n counting from 1 in the file, so an event
  that names it stays attached across rebuilds.
- **Evidence** always has a source: an item of the run's context
  (`ref_table`, `ref_id`) or a PubMed ID, with `found_by` (`search` or
  `owner`) in runs since the PubMed search. `ref_id` names the item as the
  context did, so it resolves within the run's own file even after the records
  change; `doc_id` and `page` are the cited page. One table is outside the
  context: `documents` names a verified document itself.

**The event kinds**, each under `events/<profile>/`:

- `exclusion_added`: `excl_id` (`ex-<hex>`), `scope`, `label`, `basis`,
  `reason`, and optionally `code`, `issue_id`, `doc_id`, `page` or `line` (with
  `line_end` for a run of lines), and `hyp_id`.
  Without an `issue_id` it is a durable negative for the whole profile; with
  one it is a dismissal for that issue only. With a `hyp_id` the same event
  also marks that hypothesis ruled out (`ruled_out_owner` for
  `basis=owner_experience`, else `ruled_out_clinical`), so the two can't come
  apart. Several may name one hypothesis (two machines, before Drive syncs):
  each stands, and the newest active one gives the status. `stated_at` is the
  event's time;
- `exclusion_withdrawn`: `excl_id`, `reason`. When the last active exclusion on
  a hypothesis is withdrawn, it returns to the status it had before;
- `hypothesis_status`: `hyp_id`, `status` (`proposed`, `considering`,
  `confirmed` or `dismissed`), `reason`. "Ruled out" comes only with an
  exclusion, and a hypothesis under an active one keeps it until the exclusion
  is withdrawn.

A profile's events reach only that profile's hypotheses and exclusions. An
event that doesn't fit is skipped and counted, never guessed at; one exception:
an exclusion naming a hypothesis whose run file isn't here yet (Drive lags)
still stands, because losing a "ruled out" is the worse error.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, PROFILE, RUN_ID, iter_files

VERSION = 1
FOLDER = "differentials"
STATUSES = ("proposed", "considering", "ruled_out_owner", "ruled_out_clinical", "confirmed", "dismissed")
SETTABLE = ("proposed", "considering", "confirmed", "dismissed")  # the rest come with an exclusion
DIRECTIONS = ("for", "against")
EVIDENCE_KINDS = ("lab", "symptom", "imaging", "regimen", "pgx", "genome", "wearable", "literature", "owner_statement", "family_history")
SCOPES = ("hypothesis", "condition", "allergen", "drug", "category")
BASES = ("test_result", "clinician_statement", "owner_experience")
EXCLUDED, WITHDRAWN, STATUS = "exclusion_added", "exclusion_withdrawn", "hypothesis_status"
EVENT_KINDS = (EXCLUDED, WITHDRAWN, STATUS)
COUNTS = ("differential_runs", "hypotheses", "hypothesis_evidence", "exclusions", "differential_events_skipped")
TEXT_MAX = 500

_EXCL_ID = re.compile(r"ex-[0-9a-f]{8,32}")
_ISSUE_ID = re.compile(r"is-[0-9a-f]{8,32}")
_HASH = re.compile(r"[0-9a-f]{64}")
_PMID = re.compile(r"[1-9]\d{0,8}")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


SCHEMA = f"""
CREATE TABLE differential_runs (
    run_id TEXT PRIMARY KEY,
    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),
    issue_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    context_hash TEXT NOT NULL
);
CREATE TABLE hypotheses (
    hyp_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES differential_runs(run_id),
    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),
    issue_id TEXT,
    label TEXT NOT NULL,
    icd10 TEXT,
    status TEXT NOT NULL CHECK (status IN ({_in(STATUSES)})),
    rationale TEXT NOT NULL,
    confirm_or_refute_by TEXT NOT NULL
);
CREATE TABLE hypothesis_evidence (
    id INTEGER PRIMARY KEY,
    hyp_id TEXT NOT NULL REFERENCES hypotheses(hyp_id),
    direction TEXT NOT NULL CHECK (direction IN ({_in(DIRECTIONS)})),
    kind TEXT NOT NULL CHECK (kind IN ({_in(EVIDENCE_KINDS)})),
    ref_table TEXT,
    ref_id TEXT,
    doc_id TEXT,
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    pmid TEXT,
    note TEXT,
    CHECK ((ref_table IS NOT NULL AND ref_id IS NOT NULL) OR pmid IS NOT NULL)
);
CREATE TABLE exclusions (
    excl_id TEXT NOT NULL,
    profile_id INTEGER NOT NULL REFERENCES profiles(profile_id),
    issue_id TEXT,
    scope TEXT NOT NULL CHECK (scope IN ({_in(SCOPES)})),
    match_label TEXT NOT NULL,
    match_code TEXT,
    reason TEXT NOT NULL,
    basis TEXT NOT NULL CHECK (basis IN ({_in(BASES)})),
    doc_id TEXT,
    page INTEGER,
    line INTEGER CHECK (line >= 1),
    line_end INTEGER CHECK (line_end IS NULL OR (line IS NOT NULL AND line_end >= line)),
    stated_at TEXT NOT NULL,
    active INTEGER NOT NULL CHECK (active IN (0, 1)),
    PRIMARY KEY (profile_id, excl_id)
);
"""


# ---- the run files --------------------------------------------------------------------


def _str(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _page(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 1


def _bad_lines(v: dict) -> str | None:
    """Why a `line`/`line_end` pair is malformed, or None: whole numbers from 1, `line_end` only with `line` and
    never below it."""
    line, end = v.get("line"), v.get("line_end")
    if line is not None and not _page(line) or end is not None and not _page(end):
        return "isn't a line number"
    if end is not None and (line is None or end < line):
        return "has a `line_end` without a `line` or below it"
    return None


def check_run(profile: str, run_id: str, v) -> dict:
    """The run, or a UserError naming the run and the key that doesn't fit, never a value."""
    def bad(what: str) -> UserError:
        return UserError(f"differential run {run_id}: {what}")

    if not isinstance(v, dict):
        raise bad("not a JSON object")
    if v.get("version") != VERSION:
        raise bad("`version` isn't one this code reads")
    if v.get("run_id") != run_id or v.get("profile") != profile:
        raise bad("the file names another run or profile inside")
    if not _ISSUE_ID.fullmatch(str(v.get("issue_id"))):
        raise bad("`issue_id` is malformed")
    if not _HASH.fullmatch(str(v.get("context_hash"))):
        raise bad("`context_hash` is malformed")
    for key in ("ts", "model", "prompt_version"):
        if not _str(v.get(key)):
            raise bad(f"`{key}` is missing")
    for key in ("context", "output", "validation"):
        if not isinstance(v.get(key), dict):
            raise bad(f"`{key}` isn't an object")
    if not isinstance(v.get("hypotheses"), list):
        raise bad("`hypotheses` isn't a list")
    for key in ("searches", "owner_papers"):  # absent in runs from before the PubMed search
        if key in v and not isinstance(v[key], list):
            raise bad(f"`{key}` isn't a list")
    for n, s in enumerate(v.get("searches", []), 1):
        if not isinstance(s, dict) or not isinstance(s.get("query"), str) or not isinstance(s.get("pmids"), list):
            raise bad(f"search {n} has no query and PMIDs")
    for n, h in enumerate(v["hypotheses"], 1):
        at = f"hypothesis {n}"
        if not isinstance(h, dict):
            raise bad(f"{at} isn't an object")
        for key in ("label", "rationale", "confirm_or_refute_by"):
            if not _str(h.get(key)):
                raise bad(f"{at} has no `{key}`")
        if h.get("icd10") is not None and not _str(h["icd10"]):
            raise bad(f"{at}: `icd10` isn't text")
        if not isinstance(h.get("evidence"), list):
            raise bad(f"{at}: `evidence` isn't a list")
        for m, e in enumerate(h["evidence"], 1):
            at_e = f"{at}, evidence {m}"
            if not isinstance(e, dict) or e.get("direction") not in DIRECTIONS or e.get("kind") not in EVIDENCE_KINDS:
                raise bad(f"{at_e} has no known direction and kind")
            for key in ("ref_table", "ref_id"):
                if e.get(key) is not None and not _str(e[key]):
                    raise bad(f"{at_e}: `{key}` isn't text")
            if (e.get("ref_table") is None) != (e.get("ref_id") is None):
                raise bad(f"{at_e} has half a source")
            if e.get("pmid") is not None and not (isinstance(e["pmid"], str) and _PMID.fullmatch(e["pmid"])):
                raise bad(f"{at_e}: `pmid` is malformed")
            if e.get("ref_table") is None and e.get("pmid") is None:
                raise bad(f"{at_e} has no source")
            if e.get("doc_id") is not None and not re.fullmatch(DOC_ID, str(e["doc_id"])):
                raise bad(f"{at_e}: `doc_id` is malformed")
            if e.get("page") is not None and not _page(e["page"]):
                raise bad(f"{at_e}: `page` isn't a page number")
            if (why := _bad_lines(e)) is not None:
                raise bad(f"{at_e}: the line {why}")
            if e.get("page") is not None and e.get("line") is not None:
                raise bad(f"{at_e} cites both a page and a line")
            if e.get("note") is not None and not isinstance(e["note"], str):
                raise bad(f"{at_e}: `note` isn't text")
    return v


def read_runs(root: Path, profile: str | None = None) -> list[tuple[str, dict]]:
    """(profile, run) for each run file, oldest run first. A file that doesn't fit is a UserError."""
    out = []
    base = root / FOLDER
    for rel, path in iter_files(base):
        if not rel.endswith(".json") or rel.count("/") != 1:
            continue
        who, name = rel.split("/")
        run_id = name[:-5]
        if not re.fullmatch(PROFILE, who) or not re.fullmatch(RUN_ID, run_id) or (profile and who != profile):
            continue
        try:
            v = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            raise UserError(f"differential run {run_id}: not valid JSON") from None
        out.append((who, check_run(who, run_id, v)))
    out.sort(key=lambda r: (r[1]["run_id"], r[0]))
    return out


def hyp_id(run_id: str, n: int) -> str:
    return f"{run_id}-{n}"


# ---- the owner's events ----------------------------------------------------------------


class Skip(ValueError):
    """An event that doesn't fit the replay; its message never holds a value."""


def _text(ev: dict, key: str, required: bool = False) -> str | None:
    v = ev.get(key)
    if v is None and not required:
        return None
    if not isinstance(v, str) or (required and not v.strip()):
        raise Skip(f"`{key}` is missing or isn't text")
    return " ".join(v.split())[:TEXT_MAX] or None


class Ledger:
    """Each hypothesis's status and every exclusion, replayed from events over the run files."""

    def __init__(self, runs: list[tuple[object, dict]]) -> None:
        self.hypotheses: dict[tuple[object, str], dict] = {}  # (profile, hyp_id)
        self.exclusions: dict[tuple[object, str], dict] = {}  # (profile, excl_id)
        self.skipped = 0
        for profile, run in runs:
            for n in range(1, len(run["hypotheses"]) + 1):
                self.hypotheses[(profile, hyp_id(run["run_id"], n))] = {"status": "proposed", "reason": None, "ts": run["ts"],
                                                                        "by": [], "before": None}  # by: the active exclusions on it

    def apply(self, profile, ev: dict) -> None:
        try:
            self._apply(profile, ev)
        except Skip:
            self.skipped += 1

    def _apply(self, profile, ev: dict) -> None:
        kind, ts = ev.get("kind"), str(ev.get("ts") or "")
        if kind == EXCLUDED:
            self._exclude(profile, ev, ts)
        elif kind == WITHDRAWN:
            x = self.exclusions.get((profile, str(ev.get("excl_id"))))
            if x is None or not x["active"]:
                raise Skip("that exclusion isn't active on this profile")
            x["withdrawn_reason"], x["withdrawn_at"], x["active"] = _text(ev, "reason"), ts, False
            for (who, _), h in self.hypotheses.items():
                if who == profile and x["excl_id"] in h["by"]:
                    h["by"].remove(x["excl_id"])
                    self._settle(profile, h)
        elif kind == STATUS:
            h = self.hypotheses.get((profile, str(ev.get("hyp_id"))))
            if h is None:
                raise Skip("that hypothesis isn't on this profile")
            if ev.get("status") not in SETTABLE:
                raise Skip("the status isn't one that can be set")
            if h["by"]:
                raise Skip("it is ruled out; withdraw that first")
            h.update(status=ev["status"], reason=_text(ev, "reason"), ts=ts)
        else:
            raise Skip("not a differential event")

    def _exclude(self, profile, ev: dict, ts: str) -> None:
        excl_id = str(ev.get("excl_id"))
        if not _EXCL_ID.fullmatch(excl_id) or (profile, excl_id) in self.exclusions:
            raise Skip("the exclusion id is malformed or already used")
        if ev.get("scope") not in SCOPES or ev.get("basis") not in BASES:
            raise Skip("the scope or the basis isn't a known one")
        if not ts:
            raise Skip("the exclusion has no time")
        issue_id, doc_id, page = ev.get("issue_id"), ev.get("doc_id"), ev.get("page")
        if issue_id is not None and not _ISSUE_ID.fullmatch(str(issue_id)):
            raise Skip("the issue id is malformed")
        if doc_id is not None and not re.fullmatch(DOC_ID, str(doc_id)):
            raise Skip("the doc_id is malformed")
        if page is not None and not _page(page):
            raise Skip("the page isn't a page number")
        if _bad_lines(ev) is not None:
            raise Skip("the lines aren't a line or a run of lines")
        if ev.get("line") is not None and doc_id is None:
            raise Skip("a line needs its document")
        if page is not None and ev.get("line") is not None:
            raise Skip("the exclusion cites both a page and a line")
        x = {
            "excl_id": excl_id, "profile": profile, "issue_id": issue_id, "scope": ev["scope"], "match_label": _text(ev, "label", True),
            "match_code": _text(ev, "code"), "reason": _text(ev, "reason", True), "basis": ev["basis"], "doc_id": doc_id, "page": page,
            "line": ev.get("line"), "line_end": ev.get("line_end"), "stated_at": ts, "active": True, "withdrawn_at": None, "withdrawn_reason": None,
        }
        self.exclusions[(profile, excl_id)] = x
        h = self.hypotheses.get((profile, str(ev.get("hyp_id")))) if ev.get("hyp_id") is not None else None
        if h is not None:
            h["before"] = h["before"] or {k: h[k] for k in ("status", "reason", "ts")}
            h["by"].append(excl_id)
            self._settle(profile, h)

    def _settle(self, profile, h: dict) -> None:
        """The status the newest active exclusion gives, or, with none left, the one from before the first."""
        if not h["by"]:
            h.update(h["before"], before=None)
            return
        x = self.exclusions[(profile, h["by"][-1])]
        h.update(status="ruled_out_owner" if x["basis"] == "owner_experience" else "ruled_out_clinical", reason=x["reason"], ts=x["stated_at"])


def replay(runs: list[tuple[object, dict]], evs: list[tuple[object, dict]]) -> Ledger:
    """Replay (profile, event) pairs, already in time order, over the runs."""
    ledger = Ledger(runs)
    for profile, ev in evs:
        if ev.get("kind") in EVENT_KINDS:
            ledger.apply(profile, ev)
    return ledger


# ---- rebuild --------------------------------------------------------------------------


def insert_run(conn: sqlite3.Connection, profile_id: int, run: dict, statuses: dict[str, str] | None = None) -> None:
    """One run's rows. A hypothesis with no status given is `proposed`."""
    conn.execute("INSERT INTO differential_runs VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (run["run_id"], profile_id, run["issue_id"], run["ts"], run["model"], run["prompt_version"], run["context_hash"]))
    for n, h in enumerate(run["hypotheses"], 1):
        hid = hyp_id(run["run_id"], n)
        conn.execute("INSERT INTO hypotheses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (hid, run["run_id"], profile_id, run["issue_id"], h["label"], h.get("icd10"),
                      (statuses or {}).get(hid, "proposed"), h["rationale"], h["confirm_or_refute_by"]))
        for e in h["evidence"]:
            conn.execute(
                "INSERT INTO hypothesis_evidence (hyp_id, direction, kind, ref_table, ref_id, doc_id, page, line, line_end, pmid, note) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (hid, e["direction"], e["kind"],
                 *(e.get(k) for k in ("ref_table", "ref_id", "doc_id", "page", "line", "line_end", "pmid", "note"))),
            )


def apply(conn: sqlite3.Connection, root: Path, ids: dict[str, int]) -> dict[str, int]:
    """Fill the differential tables from `differentials/` and the events in the cache."""
    runs = []
    for profile, run in read_runs(root):
        if profile not in ids:
            raise UserError(f"differentials/ holds a run for profile {profile}, which profiles.toml doesn't list")
        if any(r["run_id"] == run["run_id"] for _, r in runs):
            raise UserError(f"differential run {run['run_id']} is in more than one profile folder")
        runs.append((ids[profile], run))
    rows = conn.execute(
        f"SELECT profile_id, payload FROM events WHERE kind IN ({', '.join('?' * len(EVENT_KINDS))}) AND profile_id IS NOT NULL "
        "ORDER BY ts, day, machine, seq, id",
        EVENT_KINDS,
    ).fetchall()
    ledger = replay(runs, [(pid, json.loads(payload)) for pid, payload in rows])
    statuses = {hid: h["status"] for (_, hid), h in ledger.hypotheses.items()}
    for pid, run in runs:
        insert_run(conn, pid, run, statuses)
    cols = ("excl_id", "profile", "issue_id", "scope", "match_label", "match_code", "reason", "basis", "doc_id", "page", "line", "line_end",
            "stated_at")
    for _, x in sorted(ledger.exclusions.items()):
        conn.execute(
            "INSERT INTO exclusions (excl_id, profile_id, issue_id, scope, match_label, match_code, reason, basis, doc_id, page, line, "
            "line_end, stated_at, active) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*(x[c] for c in cols), int(x["active"])),
        )
    (evidence,) = conn.execute("SELECT COUNT(*) FROM hypothesis_evidence").fetchone()
    return {"differential_runs": len(runs), "hypotheses": len(statuses), "hypothesis_evidence": evidence,
            "exclusions": len(ledger.exclusions), "differential_events_skipped": ledger.skipped}
