"""Per-row trust tiers, reading-block validation, qualifications, and event replay (v2 plan §3).

Tiers:
- ``confirmed``: a person checked the document or explicitly confirmed this row.
- ``imported``: structured data from a portal (FHIR) or mapped spreadsheet.
- ``auto_read``: read by a qualified model on a digital provider lab PDF with all §3.2 checks passing.
- ``not_checked``: in a document a person verified, on a row Review had folded away and nobody ticked as checked. Used
  and marked like ``auto_read``, but not held back: the person pressed Verify knowing it.
- ``needs_review``: anything else, an auto-read document whose date order is in doubt now (`date_order.doubted`) included; held out of the record tables until a person decides.

Auto-read ships switched off (``MachineConfig.auto_read_digital_labs = False``). Switching it off
returns every unconfirmed auto-read row to ``needs_review`` on the next rebuild without moving files.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from collections.abc import Container, Iterable
from datetime import datetime, timezone
from pathlib import Path

from diagnoser import normalize, rowkey
from diagnoser.config import same_model
from diagnoser.dates import is_iso_day
from diagnoser.errors import UserError
from diagnoser.paths import atomic_write_text

CONFIRMED = "confirmed"
IMPORTED = "imported"
AUTO_READ = "auto_read"
NOT_CHECKED = "not_checked"  # also the list in a verified document that names these rows (`ROW_LISTS`)
NEEDS_REVIEW = "needs_review"

TIERS = (CONFIRMED, IMPORTED, AUTO_READ, NOT_CHECKED, NEEDS_REVIEW)
LOADED_TIERS = (CONFIRMED, IMPORTED, AUTO_READ, NOT_CHECKED)
# What each page prints beside a loaded value that no person checked line by line (ARCHITECTURE 3.1).
MARKS = {IMPORTED: "Imported", AUTO_READ: "Auto-read", NOT_CHECKED: "Not checked"}
UNCHECKED = (AUTO_READ, NOT_CHECKED)  # never offered as the answer to a follow-up, and the brief prints an abnormal one only once a person confirms it
AUTO_READ_TABLES = frozenset({"lab_results", "measurements"})
LAB_TYPES = ("lab_report", "lab_panel")  # digital lab PDFs only: a clinic letter quoting results isn't one
# The marks on medicines (medicine_lines.py) hold no lab row, only a whole report with a printed medicine or allergy nobody read.
CHECKS_VERSION = "checks-v4"  # raise it when a change alters which rows the checks hold: a reader is tested again (v2: date_order.py; v3: left_out.py; v4: a unit left out)

ROW_CONFIRMED = "row_confirmed"
ROW_REJECTED = "row_rejected"
LAB_ALLOWED = "auto_read_allowed"  # the owner lets a lab and model that a wrong value stopped be read automatically again
EVENT_KINDS = (ROW_CONFIRMED, ROW_REJECTED, LAB_ALLOWED)

# What a second model read otherwise, as checks. `second` holds its own rows (or document fields) in the record's shape, for
# Review to show: never applied by itself, and masked like the record (`review_mask._scrub_seconds`).
SECOND_DIFFERS = "second_model_differs"  # it read this row, and not alike
SECOND_MISSED = "second_model_missed"  # it didn't find this row
SECOND_ALSO = "second_model_also"  # it found a row the first model didn't: on no row of the record
SECOND_DOCUMENT = "second_model_document"  # it read the laboratory, the date or the kind of document otherwise
SECOND_NO_ROW = (SECOND_ALSO, SECOND_DOCUMENT)

QUALIFICATIONS_PATH = ("mappings", "reading_qualifications.json")
MAX_MISTAKES = 50  # how many of a failed test's mistakes are kept beside its verdict
READING_KEYS = frozenset({
    "reader", "model", "prompt_version", "checks_version", "checks",
    "unread_pages", "candidate_dates_count", "lab_key",
    "second_reader", "second_model", "second_reader_agreed",
})
_STR_REQUIRED = ("reader", "model", "prompt_version", "checks_version", "lab_key")
_STR_OPTIONAL = ("second_reader", "second_model")


def _pos_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 1


def mark(tier: str | None) -> str:
    """What a page prints beside a value of this tier: "" when a person checked it. Whether a value may be used is
    `UNCHECKED`'s to say, never the mark's: an imported one has a mark, and is used."""
    return MARKS.get(tier or "", "")


def surer(one: str, other: str) -> str:
    """The mark of a value that two copies give: that of the copy with less doubt about it."""
    if not one or not other:
        return ""
    return MARKS[IMPORTED] if MARKS[IMPORTED] in (one, other) else other


def _nonneg_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def check_reading_block(doc_id: str, reading: object) -> None:
    """Validate a document-level ``reading`` block; raises ``UserError`` without quoting values."""
    at = f"verified document {doc_id}: `reading`"
    if not isinstance(reading, dict):
        raise UserError(f"{at} must be a JSON object")
    unknown = sorted(k for k in reading if k not in READING_KEYS)
    if unknown:
        raise UserError(f"{at} has unknown key `{unknown[0]}`")
    for k in _STR_REQUIRED:
        if k in reading and not isinstance(reading[k], str):
            raise UserError(f"{at}.{k} must be a string")
    for k in _STR_OPTIONAL:
        if reading.get(k) is not None and not isinstance(reading[k], str):
            raise UserError(f"{at}.{k} must be a string or null")
    checks = reading.get("checks", [])
    if not isinstance(checks, list):
        raise UserError(f"{at}.checks must be a list")
    for i, c in enumerate(checks, 1):
        if not isinstance(c, dict) or not isinstance(c.get("kind"), str) or not c["kind"]:
            raise UserError(f"{at}.checks[{i}] must be an object with a string `kind`")
    unread = reading.get("unread_pages", [])
    if not isinstance(unread, list) or not all(_pos_int(p) for p in unread):
        raise UserError(f"{at}.unread_pages must be a list of positive integers")
    if "candidate_dates_count" in reading and not _nonneg_int(reading["candidate_dates_count"]):
        raise UserError(f"{at}.candidate_dates_count must be a non-negative integer")
    agreed = reading.get("second_reader_agreed")
    if agreed is not None:
        if not isinstance(agreed, list):
            raise UserError(f"{at}.second_reader_agreed must be a list of [table, index] pairs")
        for i, pair in enumerate(agreed, 1):
            if (
                not isinstance(pair, (list, tuple))
                or len(pair) != 2
                or not isinstance(pair[0], str)
                or not _nonneg_int(pair[1])
            ):
                raise UserError(f"{at}.second_reader_agreed[{i}] must be [table, index]")


# The document-level lists of row positions Review saves beside the rows, and the tables each may name.
ANSWERED = "answered"  # facts a doubt was raised about, and a person settled: a later document isn't asked again
ROW_LISTS = {NOT_CHECKED: ("lab_results", "measurements"), ANSWERED: ("conditions", "allergies", "ideas")}


def check_row_list(doc_id: str, v: dict, key: str) -> None:
    """Validate one of `ROW_LISTS` in a verified document: table -> rising row positions that exist."""
    at = f"verified document {doc_id}: `{key}`"
    if not isinstance(v[key], dict):
        raise UserError(f"{at} must be a JSON object")
    for table, rows in v[key].items():
        if table not in ROW_LISTS[key]:
            raise UserError(f"{at} names a table it can't hold")
        if not isinstance(rows, list) or not all(_nonneg_int(i) for i in rows) or sorted(set(rows)) != rows:
            raise UserError(f"{at}.{table} must be a rising list of row positions")
        if rows and rows[-1] >= len(v.get(table) or []):
            raise UserError(f"{at}.{table} names a row the document doesn't have")


def listed_rows(rec: dict, key: str, table: str) -> set[int]:
    """The row positions one of `ROW_LISTS` names for a table; empty when there are none or the list can't be read."""
    lists = rec.get(key)
    rows = lists.get(table) if isinstance(lists, dict) else None
    return {i for i in rows if _nonneg_int(i)} if isinstance(rows, list) else set()


def lab_key(rec: dict) -> str:
    """Normalized lab identifier from ``facility``, else single unanimous ``vendor`` across ``lab_results``."""
    fac = rec.get("facility")
    if isinstance(fac, str) and fac.strip():
        return normalize.analyte_key(fac)
    vendors = {
        normalize.analyte_key(str(r.get("vendor")))
        for r in rec.get("lab_results") or []
        if isinstance(r, dict) and isinstance(r.get("vendor"), str) and r.get("vendor").strip()
    }
    return next(iter(vendors)) if len(vendors) == 1 else ""


def is_auto_read_doc(rec: dict) -> bool:
    """True for a document written by auto-read (empty ``verified_at`` and a ``reading`` dict)."""
    return not rec.get("verified_at") and isinstance(rec.get("reading"), dict)


def without_rows(said: dict, drops: dict[str, set[int]]) -> dict:
    """A ``reading`` block or a staging file after rows (table -> positions) were taken out of its document: what its
    ``checks``, ``date_reads`` and ``second_reader_agreed`` say of them goes too, and what they say of the rows behind
    them follows those."""

    def moved(table: object, i: object) -> int | None:
        gone = drops.get(str(table), set())
        return None if not _nonneg_int(i) or i in gone else i - sum(1 for g in gone if g < i)

    out = dict(said)
    for key, place in (("checks", "index"), ("allergy_lines", "index"), ("date_reads", "i")):
        if isinstance(out.get(key), list):
            out[key] = [
                c if c.get(place) is None else c | {place: at}
                for c in out[key] if isinstance(c, dict) and (c.get(place) is None or (at := moved(c.get("table"), c[place])) is not None)
            ]
    if isinstance(out.get("second_reader_agreed"), list):
        out["second_reader_agreed"] = [[t, at] for t, i in out["second_reader_agreed"] if (at := moved(t, i)) is not None]
    return out


def _fully_reviewed(rec: dict) -> bool:
    """Whether a person checked every result of a lab's own paged document: it has some, and none was left unticked."""
    from diagnoser.records import PAGED_KINDS

    return bool(
        rec.get("verified_at")
        and rec.get("source_kind") in PAGED_KINDS
        and rec.get("authored_by") == "provider"
        and rec.get("doc_type") in LAB_TYPES
        and rec.get("lab_results")
        and not any(listed_rows(rec, NOT_CHECKED, t) for t in ROW_LISTS[NOT_CHECKED])
    )


def first_doc_reviewed_labs(records: dict[str, dict]) -> set[str]:
    """Labs that have had at least one document of results fully reviewed by a person."""
    out: set[str] = set()
    for rec in records.values():
        if _fully_reviewed(rec):
            lk = lab_key(rec)
            if lk:
                out.add(lk)
    return out


def _qual_path(root: Path) -> Path:
    return root.joinpath(*QUALIFICATIONS_PATH)


def load_qualifications(root: Path) -> list[dict]:
    """Load model/pair qualification records; empty list if missing or unreadable."""
    path = _qual_path(root)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, dict) and isinstance(data.get("entries"), list):
        return [e for e in data["entries"] if isinstance(e, dict)]
    return []


def _qual_key(
    *,
    reader: str,
    model: str,
    prompt_version: str,
    checks_version: str,
    second_reader: str | None = None,
    second_model: str | None = None,
) -> tuple[str, str, str, str, str | None, str | None]:
    return (reader, model, prompt_version, checks_version, second_reader or None, second_model or None)


def record_qualification(
    root: Path,
    *,
    reader: str,
    model: str,
    prompt_version: str,
    checks_version: str,
    passed: bool,
    second_reader: str | None = None,
    second_model: str | None = None,
    silent_errors: int = 0,
    caught_errors: int = 0,
    false_alarms: int = 0,
    mistakes: Iterable[str] = (),
    test_set: str = "",
) -> None:
    """Persist a qualification result for a reader/model/prompt/checks tuple (or pair); it replaces the last one.

    `mistakes` says what went wrong, for Setup to show, and `test_set` which reports it was tried on. A pass stays one
    when the reports change: an older prompt can't be tried again, and its documents would all go back to Review."""
    entries = load_qualifications(root)
    target = _qual_key(
        reader=reader,
        model=model,
        prompt_version=prompt_version,
        checks_version=checks_version,
        second_reader=second_reader,
        second_model=second_model,
    )
    kept = [
        e for e in entries
        if _qual_key(
            reader=str(e.get("reader") or ""),
            model=str(e.get("model") or ""),
            prompt_version=str(e.get("prompt_version") or ""),
            checks_version=str(e.get("checks_version") or ""),
            second_reader=e.get("second_reader"),
            second_model=e.get("second_model"),
        ) != target
    ]
    entry: dict = {
        "reader": reader,
        "model": model,
        "prompt_version": prompt_version,
        "checks_version": checks_version,
        "passed": bool(passed),
        "silent_errors": int(silent_errors),
        "caught_errors": int(caught_errors),
        "false_alarms": int(false_alarms),
        "mistakes": [str(m)[:300] for m in mistakes][:MAX_MISTAKES],
        "test_set": test_set,
        "recorded_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
    if second_reader or second_model:
        entry["second_reader"] = second_reader or None
        entry["second_model"] = second_model or None
    kept.append(entry)
    path = _qual_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({"version": 1, "entries": kept}, indent=2, sort_keys=True) + "\n")


def is_qualified(
    qualifications: list[dict],
    *,
    reader: str,
    model: str,
    prompt_version: str,
    checks_version: str,
    second_reader: str | None = None,
    second_model: str | None = None,
) -> bool:
    """True only when an exact qualification record exists with ``passed is True``.

    Never for a pair that is one model under two names, whatever the record says: it can't vouch for itself."""
    if same_model(model, second_model):
        return False
    target = _qual_key(
        reader=reader,
        model=model,
        prompt_version=prompt_version,
        checks_version=checks_version,
        second_reader=second_reader,
        second_model=second_model,
    )
    for e in qualifications:
        if not isinstance(e, dict):
            continue
        k = _qual_key(
            reader=str(e.get("reader") or ""),
            model=str(e.get("model") or ""),
            prompt_version=str(e.get("prompt_version") or ""),
            checks_version=str(e.get("checks_version") or ""),
            second_reader=e.get("second_reader"),
            second_model=e.get("second_model"),
        )
        if k == target:
            return e.get("passed") is True
    return False


def _trace_position(records: dict[str, dict], history: dict[str, rowkey.History], doc_id: str, table: str, rk: str) -> int | None:
    rec = records.get(doc_id)
    if rec is None:
        return None
    cur_stamp = rowkey.stamp(rec)
    cur_print = rowkey.trace(rk, table, history.get(doc_id, {}), cur_stamp)
    if cur_print is None:
        return None
    prints = rowkey.prints(rec.get(table))
    try:
        return prints.index(cur_print)
    except ValueError:
        return None


def stopped_pair(ev: dict) -> tuple[str, str] | None:
    """The (lab_key, model) a ``row_rejected`` event stops; None for any other event, or one that names no lab or model."""
    lk, model = ev.get("lab_key"), ev.get("model")
    named = isinstance(lk, str) and lk and isinstance(model, str) and model
    return (lk, model) if ev.get("kind") == ROW_REJECTED and named else None


def lifted(evs: Iterable[dict]) -> set[str]:
    """The ids of the ``row_rejected`` events the owner lifted. Each ``auto_read_allowed`` names the ones it answers, so
    the order the two computers' files are read in doesn't matter, and a wrong value found later stops the lab again."""
    return {i for ev in evs if ev.get("kind") == LAB_ALLOWED and isinstance(ev.get("lifts"), list) for i in ev["lifts"] if isinstance(i, str)}


def still_stops(ev: dict, allowed: set[str]) -> bool:
    """Whether a wrong value still stops its lab and model. One with a damaged id can't be named by a lift, so it does."""
    return stopped_pair(ev) is not None and not (isinstance(ev.get("id"), str) and ev["id"] in allowed)


def from_events(
    evs: Iterable[tuple[int, dict]],
    records: dict[str, dict],
) -> tuple[dict[tuple[int, str, str], set[int]], set[tuple[str, str]], set[str]]:
    """Replay ``row_confirmed`` / ``row_rejected`` / ``auto_read_allowed`` (with ``document_revised`` lineage).

    Returns ``(confirmed_positions, suspended_pairs, wrong_docs)`` where:
    - ``confirmed_positions[(profile_id, doc_id, table)]`` is the set of file row indices confirmed by owner.
    - ``suspended_pairs`` holds ``(lab_key, model)`` pairs with a ``row_rejected`` event the owner hasn't lifted.
    - ``wrong_docs`` holds the documents a wrong value was found in, lifted or not: allowing the lab again says nothing
      about that value, so the document waits until a person has checked it.
    """
    ordered = list(evs)
    history = rowkey.lineage(ev for _pid, ev in ordered)
    allowed = lifted(ev for _pid, ev in ordered)
    confirmed: dict[tuple[int, str, str], set[int]] = {}
    suspended: set[tuple[str, str]] = set()
    wrong_docs: set[str] = set()
    for pid, ev in ordered:
        kind = ev.get("kind")
        if kind == ROW_REJECTED:
            if still_stops(ev, allowed):
                suspended.add(stopped_pair(ev))
            doc_id, table, rk = ev.get("doc_id"), ev.get("table"), ev.get("row_key")
            if isinstance(doc_id, str):
                wrong_docs.add(doc_id)
            if isinstance(doc_id, str) and isinstance(table, str) and isinstance(rk, str):
                pos = _trace_position(records, history, doc_id, table, rk)
                if pos is not None:
                    confirmed.get((pid, doc_id, table), set()).discard(pos)
        elif kind == ROW_CONFIRMED:
            doc_id, table, rk = ev.get("doc_id"), ev.get("table"), ev.get("row_key")
            if isinstance(doc_id, str) and isinstance(table, str) and isinstance(rk, str):
                pos = _trace_position(records, history, doc_id, table, rk)
                if pos is not None:
                    confirmed.setdefault((pid, doc_id, table), set()).add(pos)
    return confirmed, suspended, wrong_docs


def _row_has_blocking_check(checks: list[dict], table: str, index: int, page: object = None) -> bool:
    for c in checks:
        kind = c.get("kind")
        if kind == "out_of_range" or kind in SECOND_NO_ROW:  # those say nothing about the rows both models read alike
            continue
        ctable = c.get("table")
        cidx = c.get("index")
        if ctable is None or cidx is None:
            cpage = c.get("page")
            if cpage is None or (page is not None and cpage == page):
                return True
            continue
        if ctable == table and cidx == index:
            return True
    return False


def _has_printed_range(row: dict) -> bool:
    return (
        row.get("ref_low") is not None
        or row.get("ref_high") is not None
        or bool(str(row.get("ref_text") or "").strip())
    )



_DASHES = str.maketrans("\u2010\u2011\u2012\u2013\u2212", "-----")
_NAMES = {"lab_results": ("analyte_raw", "collected_at"), "measurements": ("name", "measured_at")}


def _as_printed(field: str, value: object) -> object:
    """A field as two readings are compared: spaces, the kind of dash and a letter's case don't count. In a unit case does
    (mU isn't MU)."""
    if not isinstance(value, str):
        return value
    text = "".join(unicodedata.normalize("NFKC", value).split()).translate(_DASHES)
    return text if field == "unit_raw" else text.casefold()


def agreed_rows(first: dict, second: dict) -> list[list]:
    """The rows of ``first`` that a second model's record of the same document gives alike, as ``[table, index]`` pairs.

    Rows are matched by what they say, never by position: every field has to be the same, a date left out being the
    document's. One test's rows on a page stand or fall together, so a row that either reading lacks, adds or gives twice
    holds that test. Readings that name different laboratories agree on nothing."""
    if second.get("doc_type") not in LAB_TYPES or not lab_key(first) or lab_key(first) != lab_key(second):
        return []
    return sorted([table, i] for table, _test, rows, again in _tests(first, second) if _alike(rows, again) for i, _ in rows)


def second_checks(first: dict, second: dict) -> list[dict]:
    """What a second model's record of the same document says otherwise than ``first``, as checks for Review.

    Rows are matched as in ``agreed_rows``. A row both give alike gets none, whatever else the two differ on. A date keeps
    what it was read from (``date_read``, from ``second``'s ``date_reads``), for `date_order.reread`."""
    printed = {(r["table"], r["i"]): r["printed"] for r in second.get("date_reads") or []}

    def dated(row: dict, day: str, at: tuple) -> dict:
        own = at if row.get(day) else ("record", None)
        said = row.get(day) or second.get("doc_date")
        return row | ({day: said} if said else {}) | ({"date_read": printed[own]} if own in printed else {})

    out: list[dict] = []
    other = {} if lab_key(first) == lab_key(second) else {"facility": second.get("facility")}
    if first.get("doc_type") != second.get("doc_type"):
        other["doc_type"] = second.get("doc_type")
    if second.get("doc_date") and _as_printed("doc_date", first.get("doc_date")) != _as_printed("doc_date", second["doc_date"]):
        other |= dated({"doc_date": second["doc_date"]}, "doc_date", ("record", None))
    if other:
        out.append({"kind": SECOND_DOCUMENT, "second": other})
    for table, (page, _name), rows, again in _tests(first, second):
        if _alike(rows, again):
            continue
        day = _NAMES[table][1]
        said = {table: [dated(second[table][i], day, (table, i)) for i, _ in again]}
        if not rows:
            out.append({"kind": SECOND_ALSO, "table": table, "page": page, "second": said})
        for i, _ in rows:
            out.append({"table": table, "index": i, "page": page} | (
                {"kind": SECOND_DIFFERS, "second": said} if again else {"kind": SECOND_MISSED}))
    return out


_Said = list[tuple[int, frozenset]]  # rows of one test: (position, what it says)


def _alike(rows: _Said, again: _Said) -> bool:
    return Counter(said for _, said in rows) == Counter(said for _, said in again)


def _tests(first: dict, second: dict) -> Iterable[tuple[str, tuple, _Said, _Said]]:
    """Each (table, (page, test), its rows in ``first``, its rows in ``second``) of two records."""

    def by_test(rec: dict, table: str) -> dict[tuple, _Said]:
        name, day = _NAMES[table]
        out: dict[tuple, _Said] = {}
        for i, row in enumerate(rec.get(table) or []):
            said = {k: _as_printed(k, v) for k, v in (row | {day: row.get(day) or rec.get("doc_date")}).items() if v not in (None, "")}
            out.setdefault((said.get("page"), said.get(name)), []).append((i, frozenset(said.items())))
        return out

    for table in _NAMES:
        one, two = by_test(first, table), by_test(second, table)
        for test in dict.fromkeys((*one, *two)):
            yield table, test, one.get(test, []), two.get(test, [])


def _settled_day(day) -> bool:
    """Whether a row's date is a real day, with or without a time: "14/03/2025" is left as printed for a person to read."""
    return isinstance(day, str) and is_iso_day(day[:10]) and day[10:11] in ("", "T")


def derive_document_tiers(
    doc_id: str,
    rec: dict,
    *,
    enabled: bool,
    confirmed_rows: dict[str, set[int]],
    qualifications: list[dict],
    reviewed_labs: set[str],
    suspended: set[tuple[str, str]],
    wrong_docs: set[str],
    date_doubts: Container[str] = (),
) -> dict[str, list[str]]:
    """Derive a per-table list of trust tiers for every row in ``rec``. ``date_doubts``: the documents of `date_order.doubted`."""
    from diagnoser.records import RECORD_COLUMNS

    if rec.get("verified_at") and rec.get("source_kind") != "tabular":  # a mapped table is verified from a sample of its rows
        skipped = {t: listed_rows(rec, NOT_CHECKED, t) - confirmed_rows.get(t, set()) for t in RECORD_COLUMNS}
        return {t: [NOT_CHECKED if i in skipped[t] else CONFIRMED for i in range(len(rec.get(t) or []))] for t in RECORD_COLUMNS}
    if not is_auto_read_doc(rec):
        return {t: [IMPORTED] * len(rec.get(t) or []) for t in RECORD_COLUMNS}

    reading = rec["reading"]
    checks = reading.get("checks") or []
    wrong_person = any(c.get("kind") == "wrong_person" for c in checks)
    unread_pages = set(reading.get("unread_pages") or [])
    candidate_dates_count = int(reading.get("candidate_dates_count") or 0)
    date_unsettled_doc = any(c.get("kind") == "multiple_candidate_dates" for c in checks)
    lk = normalize.analyte_key(reading["lab_key"]) if reading.get("lab_key") else lab_key(rec)
    reader = str(reading.get("reader") or "")
    model = str(reading.get("model") or "")
    prompt_ver = str(reading.get("prompt_version") or "")
    checks_ver = str(reading.get("checks_version") or "")
    model_ok = is_qualified(
        qualifications,
        reader=reader,
        model=model,
        prompt_version=prompt_ver,
        checks_version=checks_ver,
    )
    sec_reader = reading.get("second_reader")
    sec_model = reading.get("second_model")
    pair_ok = bool(
        sec_reader
        and sec_model
        and is_qualified(
            qualifications,
            reader=reader,
            model=model,
            prompt_version=prompt_ver,
            checks_version=checks_ver,
            second_reader=sec_reader,
            second_model=sec_model,
        )
    )
    agreed_set = {
        (str(p[0]), int(p[1]))
        for p in (reading.get("second_reader_agreed") or [])
        if isinstance(p, (list, tuple)) and len(p) == 2
    }

    second_said = bool(sec_model) and reading.get("second_reader_agreed") is not None

    doc_ok = (
        enabled
        and rec.get("authored_by") == "provider"
        and rec.get("source_kind") == "digital"
        and rec.get("doc_type") in LAB_TYPES
        and model_ok
        and bool(lk)
        and lk in reviewed_labs
        and (lk, model) not in suspended
        and doc_id not in wrong_docs
        and doc_id not in date_doubts
        and not wrong_person
    )

    out: dict[str, list[str]] = {}
    for table in RECORD_COLUMNS:
        items = rec.get(table) or []
        row_tiers: list[str] = []
        table_confirmed = confirmed_rows.get(table, set())
        date_key = "collected_at" if table == "lab_results" else "measured_at"
        for i, row in enumerate(items):
            if i in table_confirmed:
                row_tiers.append(CONFIRMED)
                continue
            if not doc_ok or table not in AUTO_READ_TABLES or not isinstance(row, dict):
                row_tiers.append(NEEDS_REVIEW)
                continue
            val = row.get("value_num")
            if val is None or isinstance(val, bool):
                row_tiers.append(NEEDS_REVIEW)
                continue
            if row.get("page") in unread_pages:
                row_tiers.append(NEEDS_REVIEW)
                continue
            if date_unsettled_doc or not _settled_day(row.get(date_key) or rec.get("doc_date")):
                row_tiers.append(NEEDS_REVIEW)
                continue
            if _row_has_blocking_check(checks, table, i, row.get("page")):
                row_tiers.append(NEEDS_REVIEW)
                continue
            if second_said and (table, i) not in agreed_set:  # a second model read the page, and not this row alike
                row_tiers.append(NEEDS_REVIEW)
                continue
            # Known-gap guard (§2 & §3.2): missing ref range or multiple candidate dates require a qualified second reader.
            if not _has_printed_range(row) or candidate_dates_count > 1:
                if not (pair_ok and (table, i) in agreed_set):
                    row_tiers.append(NEEDS_REVIEW)
                    continue
            row_tiers.append(AUTO_READ)
        out[table] = row_tiers
    return out


def sample_rows(
    doc_id: str,
    rec: dict,
    tiers: dict[str, list[str]],
    *,
    rate: int = 10,
    max_rows: int = 5,
) -> list[tuple[str, int, str]]:
    """Deterministic 1-in-``rate`` audit sampling: the document's first ``max_rows`` rows used on trust, less those a
    person has confirmed since, as ``(table, index, row_key)``. A confirmed row keeps its place in the sample, so
    confirming one doesn't bring up the next and the sample ends after ``max_rows``."""
    if rate < 1 or max_rows < 1:
        return []
    head = doc_id[:8]
    if not re.fullmatch(r"[0-9a-f]{8}", head) or int(head, 16) % rate != 0:
        return []
    picked: list[tuple[str, int, str]] = []
    seen = 0
    for table in ("lab_results", "measurements"):
        row_tiers = tiers.get(table) or []
        keys = rowkey.keys(rec, table)
        for i, tier in enumerate(row_tiers):
            if tier not in (AUTO_READ, CONFIRMED) or i >= len(keys):
                continue
            if tier == AUTO_READ:
                picked.append((table, i, keys[i]))
            seen += 1
            if seen >= max_rows:
                return picked
    return picked
