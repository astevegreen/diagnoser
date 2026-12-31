"""`diagnoser record-differential`: check a differential's output, then write it as a run (PLAN §5.3, steps 3 and 4).

The model submits one JSON object:

    {"context_hash", "as_of", "model", "prompt_version",
     "regimen_review": [{"item_id", "considered_as_cause", "why", "cites", "pgx_note", "filtering_note"}],
     "hypotheses": [{"label", "icd10", "rxcui", "allergen", "rationale", "confirm_or_refute_by",
                     "evidence": [{"direction", "kind", "ref" | "pmid", "page" | "line" (+ "line_end"), "note"}],
                     "reopens": [{"excl_id", "because"}]}]}

**The checks, all in code.** Any failure refuses the whole submission, naming
the place (a position or an id), never a value:

- **It worked from the records as they are.** The bundle is built again for
  `as_of` (at most `MAX_AGE_DAYS` ago) and must have the same `context_hash`.
  The stale-log gate and the red-flag hold are checked again, as of today.
- **`regimen_review` covers every item** of the bundle's `medications`, once
  each: `considered_as_cause` (true or false) and `why`; `cites` with the refs
  it rests on, which must include every signal hit on the item and every one of
  its label excerpts that holds a boxed warning, an interaction or a filtered section; a `pgx_note`
  when a PGx drug link names one of its ingredients; and a `filtering_note`
  that says `FILTERING_NOTE`.
- **Each hypothesis has evidence for and against, and every piece resolves:**
  a `ref` of the bundle, or `documents/<doc_id>` of one of the profile's
  verified documents with a `page` it has, or, for a text or tabular document,
  a `line` (and `line_end`) within its `lines`, or (kind `literature`) a `pmid`. The kind must
  fit the table (`KIND_TABLES`). A PubMed ID must be one that a recorded search
  on this issue and this bundle returned (`uv run diagnoser literature`), or one the owner
  listed for the issue on the Issues page (`literature.py`); nothing here goes online.
- **A guess is never evidence.** `documents/<doc_id>` can't be one an AI wrote, though a row read from it can be cited
  and says who wrote it. Nor can it be lines that a stored idea covers, or a page that holds an idea the hypothesis or
  the evidence's own note names (`ideas.py`; agents don't see ideas, so this is checked here).
- **Nothing ruled out returns unmarked.** Each hypothesis is compared with each
  active exclusion (see `match`): by code (ICD-10, RxCUI), by name (the label,
  the allergen), then by likeness. A match needs a `reopens` entry for that
  exclusion and "for" evidence dated after the day it was stated, up to `as_of`;
  evidence with no date (a label, a signal, a paper) doesn't count. Both sides are
  local days: the ruling's stamp read in the machine's zone, and a check-in by the
  day it is about (`local_date`, owner, 8 Dec 2026), so a back-dated check-in about
  a day before the ruling doesn't reopen it. A fuzzy match is never
  refused or dropped: it is kept in the run as `may_match`, with the reason,
  and the page shows it.
- **No identifier** known to the scrubber is in the output.

The run file is written first, atomically, then the cache gets its rows; if
that second step fails, `rebuild` adds them.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import secrets
import sqlite3
import sys
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from diagnoser import differentials as dx
from diagnoser import dates, evidence, genome_reports, ideas, issues, labels, literature, regimen
from diagnoser.agent_scrub import for_agents
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID
from diagnoser.pages import LINE_KINDS
from diagnoser.paths import atomic_write_text
from diagnoser.signals import fold

FILTERING_NOTE = "label sections were filtered"
MAX_AGE_DAYS = 2
MAX_BYTES = 2_000_000
MAX_DEPTH = 12  # how deep the output's JSON may nest; the form above needs 6
MAX_PAGE = 9999
ICD10 = re.compile(r"[A-Z][0-9][0-9A-Z](?:\.?[0-9A-Z]{1,4})?", re.ASCII)
RXCUI = re.compile(r"[1-9][0-9]{0,8}", re.ASCII)
FUZZY = 0.8  # difflib's ratio from which two labels may name the same thing
_MEDS = {"regimen_items", "regimen_periods", "openfda_labels", "signals"}
KIND_TABLES = {
    "lab": {"lab_results", "measurements", "procedures", "allergies", "cultures", "susceptibilities", "documents"},  # a gut microbiome row or a pathology result is cited as a lab
    "symptom": {"issues", "issue_checkins", "issue_answers", "conditions", "measurements", "home_readings", "procedures",
                "questionnaires", "symptoms", "documents"},
    "imaging": {"imaging_studies", "measurements", "procedures", "documents"},
    "regimen": _MEDS | {"allergies", "immunizations", "documents"},
    "pgx": {"pgx_phenotypes", "pgx_drug_links", "genome_pharmcat_crosscheck", "documents"},
    "genome": {"pgx_phenotypes", *genome_reports.TABLES, "documents"},
    "wearable": {"garmin_weekly", "biometrics_daily"},
    "literature": set(),
    "owner_statement": {"issues", "issue_checkins", "issue_answers", "exclusions", "conditions", "allergies", "home_readings", "regimen_items",
                        "regimen_periods", "symptoms"},
    "family_history": {"family_history", "documents"},  # a relative's illness, never cited as the person's own symptom
}


def _refuse(what: str) -> UserError:
    return UserError(f"the differential was not recorded: {what}")


def _text(v: dict, key: str, at: str, required: bool = True) -> str | None:
    got = v.get(key)
    if got is None and not required:
        return None
    if not isinstance(got, str) or not got.strip():
        raise _refuse(f"{at} has no `{key}`")
    return got.strip()


def _list(v: dict, key: str, at: str) -> list:
    got = v.get(key, [])
    if not isinstance(got, list):
        raise _refuse(f"{at}: `{key}` isn't a list")
    return got


def _keys(v, allowed: tuple[str, ...], at: str) -> None:
    if not isinstance(v, dict):
        raise _refuse(f"{at} isn't an object")
    if set(v) - set(allowed):
        raise _refuse(f"{at} has a key that isn't one of: {', '.join(allowed)}")


# ---- the regimen review ------------------------------------------------------------------


def pgx_linked(item: dict, links: list[dict]) -> bool:
    """Whether one of the profile's PGx drug links names an ingredient of the item, by RxCUI or name."""
    names = {fold(i["name"]) for i in item["ingredients"]} | {fold(item["name"])}
    codes = {i.get("rxcui") for i in item["ingredients"]} - {None}
    return any(link.get("rxcui") in codes or fold(link["drug_raw"]) in names for link in links)


def must_cite(item_id: str, bundle: dict) -> set[str]:
    """The refs an item's review must cite: its signal hits, and its label excerpts that kept anything (a boxed warning, an
    interaction, or a paragraph on the issue's body system)."""
    return {s["ref"] for s in bundle["signals"] if s["item_id"] == item_id} | {
        x["ref"] for x in bundle["labels"] if x["item_id"] == item_id and any(x.get(k) for k in ("boxed_warning", "drug_interactions", *labels.FILTERED_BY_BODY_SYSTEM))
    }


def check_review(output: dict, bundle: dict, refs: dict[str, dict]) -> None:
    items = {i["item_id"]: i for i in bundle["medications"]}
    seen: set[str] = set()
    for n, r in enumerate(_list(output, "regimen_review", "the output"), 1):
        at = f"regimen_review entry {n}"
        _keys(r, ("item_id", "considered_as_cause", "why", "cites", "pgx_note", "filtering_note"), at)
        item_id = r.get("item_id")
        if not isinstance(item_id, str) or item_id not in items:
            raise _refuse(f"{at} names an item that isn't in the context")
        if item_id in seen:
            raise _refuse(f"{at}: {item_id} is reviewed twice")
        seen.add(item_id)
        if not isinstance(r.get("considered_as_cause"), bool):
            raise _refuse(f"{at}: `considered_as_cause` isn't true or false")
        _text(r, "why", at)
        cites = _list(r, "cites", at)
        if not all(isinstance(c, str) and c in refs for c in cites):
            raise _refuse(f"{at} cites something that isn't in the context")
        missing = must_cite(item_id, bundle) - set(cites)
        if missing:
            raise _refuse(f"{at} leaves out {len(missing)} label, interaction or signal hit(s) on {item_id}")
        if pgx_linked(items[item_id], bundle["pgx_drug_links"]):
            _text(r, "pgx_note", at)
        else:
            _text(r, "pgx_note", at, required=False)
        if FILTERING_NOTE not in fold(_text(r, "filtering_note", at, required=False) or ""):
            raise _refuse(f"{at} doesn't state that {FILTERING_NOTE} (`filtering_note`)")
    left = sorted(set(items) - seen)
    if left:
        raise _refuse(f"regimen_review has no entry for {', '.join(left)}")


# ---- the evidence -----------------------------------------------------------------------


def resolve(e: dict, at: str, refs: dict[str, dict], conn: sqlite3.Connection, profile_id: int,
            papers: dict[str, str] | None = None, about: tuple[str | None, ...] = ()) -> tuple[dict, dict | None]:
    """(the evidence as the run stores it, the row it cites). Refuses what doesn't resolve.

    `about` is what the hypothesis is called: its label and allergen (`_only_an_idea`).
    `papers` maps each PMID the run may cite to how it was found: `search` or `owner`."""
    _keys(e, ("direction", "kind", "ref", "pmid", "page", "line", "line_end", "note"), at)
    if e.get("direction") not in dx.DIRECTIONS:
        raise _refuse(f"{at}: `direction` isn't for or against")
    if e.get("kind") not in dx.EVIDENCE_KINDS:
        raise _refuse(f"{at}: `kind` isn't a known one")
    out = {"direction": e["direction"], "kind": e["kind"], "ref_table": None, "ref_id": None, "doc_id": None, "page": None,
           "line": None, "line_end": None, "pmid": None,
           "note": _text(e, "note", at, required=False)}
    if e["kind"] == "literature":
        pmid = str(e.get("pmid") or "")
        if not re.fullmatch(r"[1-9]\d{0,8}", pmid) or e.get("ref") is not None:
            raise _refuse(f"{at} has no PubMed ID")
        found_by = (papers or {}).get(pmid)
        if found_by is None:
            raise _refuse(f"{at} cites a paper that no recorded search for this context returned and the owner didn't give; "
                          "run `uv run diagnoser literature` or leave it out")
        return out | {"pmid": pmid, "found_by": found_by}, None
    ref = e.get("ref")
    if not isinstance(ref, str) or "/" not in ref:
        raise _refuse(f"{at} has no source (`ref`)")
    if e.get("pmid") is not None:
        raise _refuse(f"{at} has a PubMed ID but isn't literature")
    table, ref_id = ref.split("/", 1)
    if table not in KIND_TABLES[e["kind"]]:
        raise _refuse(f"{at}: the source isn't one for its `kind`")
    if table == "documents":
        row = _document(conn, profile_id, ref_id, e, at)
        if _only_an_idea(conn, row, (*about, e.get("note"))):
            raise _refuse(f"{at} cites a place where this is only somebody's idea; cite the row that shows it, or leave it out")
    else:
        row = refs.get(ref)
        if row is None:
            raise _refuse(f"{at} cites something that isn't in the context")
        if table == "openfda_labels" and row["status"] != "filtered":
            raise _refuse(f"{at} cites a label that wasn't read")
    return out | {"ref_table": table, "ref_id": ref_id, **{k: row.get(k) for k in ("doc_id", "page", "line", "line_end")}}, row


def _whole(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 1


def _document(conn: sqlite3.Connection, profile_id: int, doc_id: str, e: dict, at: str) -> dict:
    """A document cited by place: a page it has, or for a text or tabular one a line or run of lines within its lines."""
    got = conn.execute(
        "SELECT doc_date, pages, lines, source_kind, authored_by, verified_at, held_rows, auto_read_rows "
        "FROM documents WHERE doc_id = ? AND profile_id = ? AND status = 'verified'",
        (doc_id, profile_id),
    ).fetchone() if re.fullmatch(DOC_ID, doc_id) else None
    if got is None:
        raise _refuse(f"{at} cites a document that isn't a verified one of this profile")
    doc_date, pages, lines, kind, author, verified_at, held_rows, auto_read_rows = got
    if not verified_at and (held_rows or 0) > 0 and (auto_read_rows or 0) == 0:
        raise _refuse(f"{at} cites a document whose rows are all held for review")
    if author == ideas.AI:
        raise _refuse(f"{at} cites a document an AI wrote; cite a row that was read from it")
    page, line, end = e.get("page"), e.get("line"), e.get("line_end")
    if kind in LINE_KINDS:
        bad_run = end is not None and (not _whole(end) or not _whole(line) or end < line)
        if page is not None or not _whole(line) or bad_run or lines is not None and max(line, end or line) > lines:
            raise _refuse(f"{at} cites lines the document doesn't have")
        return {"doc_id": doc_id, "page": None, "line": line, "line_end": end if end != line else None, "doc_date": doc_date}
    if kind == "fhir":
        if page is not None or line is not None or end is not None:
            raise _refuse(f"{at} cites a page or line in a FHIR document, which has none")
        return {"doc_id": doc_id, "page": None, "line": None, "line_end": None, "doc_date": doc_date}
    if line is not None or end is not None or not _whole(page) or not page <= (pages or MAX_PAGE):
        raise _refuse(f"{at} cites a page the document doesn't have")
    return {"doc_id": doc_id, "page": page, "line": None, "line_end": None, "doc_date": doc_date}


def _only_an_idea(conn: sqlite3.Connection, place: dict, said: tuple[str | None, ...]) -> bool:
    """Whether a cited place holds a stored idea instead of evidence: any idea on the lines cited, or, on a page (or in a
    document with neither), one that `said` names. A page holds more than its ideas, so there only the named one counts."""
    line, end = place["line"], place["line_end"] or place["line"]
    for label, page, first, last in conn.execute("SELECT label, page, line, line_end FROM ideas WHERE doc_id = ?", (place["doc_id"],)):
        if line is not None:
            if first is not None and first <= end and line <= (last or first):
                return True
        elif place["page"] in (None, page) and any(_names(s, label) for s in said):
            return True
    return False


def _names(text: str | None, label: str) -> bool:
    """Whether a text names an idea: its words are among the text's, or the two are nearly the same."""
    want, got = _words(label), _words(text)
    return bool(want) and (set(want) <= set(got) or _alike(want, got))


def evidence_date(table: str | None, row: dict | None) -> str | None:
    """The earliest day the cited row can be from; None when it has no date (a label, a signal, a paper).

    A check-in is from the day it is about, its `local_date` (which may be back-dated; owner, 8 Dec 2026),
    else the local day of its `ts`."""
    if row is None:
        return None
    if table in ("garmin_weekly", "biometrics_daily"):
        return date.fromisocalendar(int(row["iso_week"][:4]), int(row["iso_week"][6:]), 1).isoformat()
    if table == "regimen_periods":
        return regimen.bounds(row.get("start_date"), row["start_precision"])[0]
    checkin = issues.day_of(row) or None
    # An undated home reading was taken some day before the document. A vaccination or a procedure is dated only by its own
    # date, which one that didn't happen never has: the document's says nothing of when, nor that it did. A relative's illness has no date at all.
    measured = row.get("measured_at") or (None if row.get("setting") == "home" else row.get("doc_date"))
    raw = {"lab_results": row.get("collected_at"), "imaging_studies": row.get("doc_date"),
           "measurements": measured, "home_readings": measured, "immunizations": row.get("given_at"), "procedures": row.get("done_at"), "documents": row.get("doc_date"),
           "questionnaires": row.get("answered_at"), "cultures": row.get("collected_at"), "susceptibilities": row.get("collected_at"),
           "symptoms": row.get("onset") or row.get("doc_date"),
           "issue_checkins": checkin, "issue_answers": row.get("answered_at")}.get(table)
    shape = issues.onset_shape(str(raw)[:10]) if raw else None
    return regimen.bounds(str(raw)[:10], shape)[0] if shape else None


# ---- what was ruled out --------------------------------------------------------------------


def codes(text) -> tuple[set[str], set[str]]:
    """(ICD-10 codes without their dots, RxCUIs) in an exclusion's code as the owner typed it: "ICD-10: K99.6", "RxCUI 77"."""
    icds, rxcuis = set(), set()
    plain = re.sub(r"ICD[\s-]?10(?:[\s-]?CM)?", " ", unicodedata.normalize("NFKC", str(text or "")).upper())
    for part in (x.strip(".") for x in re.split(r"[^0-9A-Z.]+", plain)):
        if ICD10.fullmatch(part):
            icds.add(part.replace(".", ""))
        elif re.fullmatch(r"0*[1-9][0-9]{0,8}", part):
            rxcuis.add(part.lstrip("0"))
    return icds, rxcuis


def _words(label) -> list[str]:
    """The words of a label, sorted, without case, accents or punctuation."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", str(label or "")) if not unicodedata.combining(c))
    return sorted(re.findall(r"[^\W_]+", plain.casefold()))


def _alike(a: list[str], b: list[str]) -> bool:
    return bool(a and b) and (
        set(a) <= set(b) or set(b) <= set(a) or difflib.SequenceMatcher(None, " ".join(a), " ".join(b)).ratio() >= FUZZY
    )


def cited_drugs(table: str | None, row: dict | None, bundle: dict) -> list[dict]:
    """The drugs or allergens (`{"name", "rxcui"}`) a cited row is about: the whole item for a period, a label or a signal."""
    if row is None:
        return []
    if table == "allergies":
        return [{"name": row["substance"], "rxcui": row.get("rxcui")}]
    for item in bundle["medications"]:
        if row.get("item_id") == item["item_id"] or any(p["ref"] == row.get("ref") for p in item["periods"]):
            return [{"name": item["name"], "rxcui": None}, *item["ingredients"]]
    return []


def match(h: dict, x: dict, drugs: list[dict]) -> tuple[str, str] | None:
    """How a hypothesis matches an exclusion: ("exact", how), ("fuzzy", how) or None.

    Every exact route comes first. Exact: the ICD-10 code is an excluded one or
    below it; the RxCUI is an excluded one; the label or the allergen is the
    same words, in any order. Fuzzy: the ICD-10 code is above an excluded one;
    a "for" item it cites is about an excluded drug or allergen (`drugs`); the
    label or the allergen shares all the words of one, or nearly all the
    letters (`FUZZY`). The exclusion's scope doesn't narrow this.
    """
    icds, rxcuis = codes(x.get("match_code"))
    icd = str(h.get("icd10") or "").replace(".", "")
    theirs = _words(x["match_label"])
    if icd and any(icd.startswith(c) for c in icds):
        return "exact", "icd10"
    if h.get("rxcui") in rxcuis:
        return "exact", "rxcui"
    for key in ("label", "allergen"):
        if theirs and _words(h.get(key)) == theirs:
            return "exact", key
    if icd and any(c.startswith(icd) for c in icds):
        return "fuzzy", "icd10"
    if x["scope"] in ("drug", "allergen") or rxcuis:
        if any((d.get("rxcui") and str(d["rxcui"]) in rxcuis) or _alike(_words(d["name"]), theirs) for d in drugs):
            return "fuzzy", "cited_drug"
    for key in ("label", "allergen"):
        if _alike(_words(h.get(key)), theirs):
            return "fuzzy", key
    return None


def check_exclusions(h: dict, stored: list[dict], rows: list[dict | None], bundle: dict, at: str) -> tuple[list[dict], list[dict]]:
    """(reopened, may_match) for one hypothesis; refuses a ruled-out one that comes back without newer evidence."""
    exclusions = bundle["exclusions"]
    claimed: dict[str, str] = {}
    for n, r in enumerate(_list(h, "reopens", at), 1):
        _keys(r, ("excl_id", "because"), f"{at}, reopens {n}")
        claimed[str(r.get("excl_id"))] = _text(r, "because", f"{at}, reopens {n}")
    if set(claimed) - {x["excl_id"] for x in exclusions}:
        raise _refuse(f"{at} reopens something that isn't ruled out")
    drugs = [d for e, r in zip(stored, rows, strict=False) if e["direction"] == "for" for d in cited_drugs(e["ref_table"], r, bundle)]
    reopened, may_match = [], []
    for x in exclusions:
        got = match(h, x, drugs)
        if got is None and x["excl_id"] not in claimed:
            continue
        ruled = dates.local_day(x["stated_at"])  # the event's UTC stamp, as the day it was on here
        newer = [
            f"{e['ref_table']}/{e['ref_id']}" for e, r in zip(stored, rows, strict=False)
            if e["direction"] == "for" and ruled < (evidence_date(e["ref_table"], r) or "") <= bundle["as_of"]
        ]
        shown = {"excl_id": x["excl_id"], "label": x["match_label"], "reason": x["reason"], "stated_at": x["stated_at"],
                 "profile_wide": x["profile_wide"], "how": got[1] if got else "stated"}
        if x["excl_id"] in claimed:
            if not newer:
                raise _refuse(f"{at} reopens {x['excl_id']} without evidence dated after it was ruled out")
            reopened.append(shown | {"because": claimed[x["excl_id"]], "new_evidence": newer})
        elif got[0] == "exact":
            raise _refuse(f"{at} was ruled out ({x['excl_id']}); it returns only with a `reopens` entry and evidence dated after that")
        else:
            may_match.append(shown)
    return reopened, may_match


# ---- the command ---------------------------------------------------------------------------


def validate(output: dict, bundle: dict, conn: sqlite3.Connection, profile_id: int, papers: dict[str, str] | None = None) -> list[dict]:
    """The hypotheses as the run stores them, or a UserError naming the first thing that doesn't fit."""
    _keys(output, ("context_hash", "as_of", "model", "prompt_version", "regimen_review", "hypotheses"), "the output")
    for key in ("model", "prompt_version"):
        _text(output, key, "the output")
    refs = evidence.refs(bundle)
    check_review(output, bundle, refs)
    out = []
    if not isinstance(output.get("hypotheses"), list):
        raise _refuse("the output has no `hypotheses` list")
    for n, h in enumerate(output["hypotheses"], 1):
        at = f"hypothesis {n}"
        _keys(h, ("label", "icd10", "rxcui", "allergen", "rationale", "confirm_or_refute_by", "evidence", "reopens"), at)
        kept = {k: _text(h, k, at) for k in ("label", "rationale", "confirm_or_refute_by")}
        kept |= {k: _text(h, k, at, required=False) for k in ("icd10", "rxcui", "allergen")}
        if kept["icd10"] is not None and not ICD10.fullmatch(kept["icd10"]):
            raise _refuse(f"{at}: `icd10` isn't one ICD-10 code, as A00.0")
        if kept["rxcui"] is not None and not RXCUI.fullmatch(kept["rxcui"]):
            raise _refuse(f"{at}: `rxcui` isn't one RxCUI, digits only")
        stored, rows = [], []
        for m, e in enumerate(_list(h, "evidence", at), 1):
            s, row = resolve(e, f"{at}, evidence {m}", refs, conn, profile_id, papers, (kept["label"], kept["allergen"]))
            stored.append(s)
            rows.append(row)
        for direction in dx.DIRECTIONS:
            if not any(s["direction"] == direction for s in stored):
                raise _refuse(f"{at} has no evidence {direction} it")
        reopened, may_match = check_exclusions(kept | {"reopens": h.get("reopens", [])}, stored, rows, bundle, at)
        out.append(kept | {"evidence": stored, "reopened": reopened, "may_match": may_match})
    return out


def _not_json(_name: str):
    raise ValueError("NaN and Infinity aren't JSON")


def _depth(v) -> int:
    deep, level = 0, [v]
    while level:
        deep += 1
        level = [x for y in level if isinstance(y, (dict, list)) for x in (y.values() if isinstance(y, dict) else y)]
    return deep


def read_output(source: str) -> dict:
    """The submission, from a file or (`-`) standard input. Nothing it holds is ever quoted in an error."""
    try:
        if source == "-":
            raw = sys.stdin.buffer.read(MAX_BYTES + 1) if hasattr(sys.stdin, "buffer") else sys.stdin.read(MAX_BYTES + 1).encode("utf-8")
        else:
            with open(source, "rb") as f:
                raw = f.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise UserError("the output is too large")
        v = json.loads(raw.decode("utf-8-sig"), parse_constant=_not_json)
        json.dumps(v, ensure_ascii=False).encode("utf-8")  # half a surrogate pair is valid JSON, but no file can hold it
    except OSError:
        raise UserError("the output file can't be read") from None
    except (ValueError, RecursionError):  # not UTF-8, not JSON, or nested without end
        raise UserError("the output isn't valid JSON") from None
    if not isinstance(v, dict):
        raise UserError("the output isn't a JSON object")
    if _depth(v) > MAX_DEPTH:
        raise UserError("the output nests too deep")
    return v


def _as_of(output: dict, today: str) -> str:
    try:
        d = date.fromisoformat(output.get("as_of"))
    except (TypeError, ValueError):
        raise _refuse("`as_of` isn't a date; copy it from the context") from None
    if not date.fromisoformat(today) - timedelta(days=MAX_AGE_DAYS) <= d <= date.fromisoformat(today):
        raise _refuse(f"the context is more than {MAX_AGE_DAYS} days old (or dated ahead); run `context` again")
    return d.isoformat()


def _strings(v) -> list[str]:
    """Every text in the output, each on its own: in a JSON dump an escaped line break joins the word after it."""
    if isinstance(v, dict):
        return [s for k, x in v.items() for s in (str(k), *_strings(x))]
    if isinstance(v, list):
        return [s for x in v for s in _strings(x)]
    return [str(v)] if v is not None else []


def record(cache_db: Path, root: Path, issue_id: str, output: dict, profile: str | None = None, now: datetime | None = None) -> tuple[dict, bool]:
    """Check the output and write the run. Returns (the run, whether the cache has it too)."""
    from diagnoser import trends

    now = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    conn = trends.open_cache(cache_db)
    if conn is None:
        raise UserError("there is no cache yet; run `uv run diagnoser rebuild` first")
    conn.row_factory = None
    try:
        pid, token = evidence.find_issue(conn, issue_id, profile)
        evidence.check_current(conn, root, pid, token)
        evidence.check_verdicts(conn, root, token)
        evidence.check_gates(root, token, issue_id, now.astimezone(dates.LOCAL_ZONE).date().isoformat())
        run = make_run(conn, root, pid, token, issue_id, output, now)
    finally:
        conn.close()
    write_run(root, run)
    return run, _insert(cache_db, pid, run)


def make_run(conn: sqlite3.Connection, root: Path, profile_id: int, profile: str, issue_id: str, output: dict, now: datetime) -> dict:
    """The run for this output, checked against the records as of `now`. No gate runs here: `record` runs them
    first, and `serve --fixtures` builds its demo run with this on a fixed day (fixtures_differential.py)."""
    now = now.replace(microsecond=0)
    today = now.astimezone(dates.LOCAL_ZONE).date().isoformat()
    bundle = evidence.build(conn, root, profile_id, profile, issue_id, _as_of(output, today))
    if output.get("context_hash") != bundle["context_hash"]:
        raise _refuse("`context_hash` isn't the records' as they are now; run `context` again and work from that")
    searches = literature.searches(root, profile, issue_id, bundle["context_hash"])
    given = literature.owner_papers(root, profile).get(issue_id, [])
    papers = {p: "search" for s in searches for p in s["pmids"]} | {p: "owner" for p in given}
    hypotheses = validate(output, bundle, conn, profile_id, papers)
    scrub = for_agents(root)
    if any(scrub.survivors(text) for text in _strings(output)):
        raise _refuse("it holds a name or an identifier; leave it out")
    run = {
        "version": dx.VERSION, "run_id": f"{now.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}", "profile": profile,
        "issue_id": issue_id, "ts": now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), "model": output["model"].strip(),
        "prompt_version": output["prompt_version"].strip(), "context_hash": bundle["context_hash"], "context": bundle, "output": output,
        "validation": {"passed": True, "regimen_items_reviewed": len(bundle["medications"]),
                       "reopened": sum(len(h["reopened"]) for h in hypotheses), "may_match": sum(len(h["may_match"]) for h in hypotheses)},
        "hypotheses": hypotheses,
        "searches": searches, "owner_papers": given,
    }
    dx.check_run(profile, run["run_id"], run)  # what rebuild will check
    return run


def write_run(root: Path, run: dict) -> Path:
    """Write the run file, atomically."""
    path = root / dx.FOLDER / run["profile"] / f"{run['run_id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(run, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return path


def _insert(cache_db: Path, profile_id: int, run: dict) -> bool:
    """The run's rows in the cache; False when it can't be written now (`rebuild` adds them).

    The file keeps the time it was made: a later one would hide a paper or a mapping changed since then (`brief.files_behind`)."""
    try:
        made = cache_db.stat()
        conn = sqlite3.connect(f"file:{cache_db.as_posix()}?mode=rw", uri=True)
    except (sqlite3.Error, OSError):
        return False
    try:
        with conn:
            dx.insert_run(conn, profile_id, run)
        return True
    except sqlite3.Error:
        return False
    finally:
        conn.close()
        os.utime(cache_db, ns=(made.st_atime_ns, made.st_mtime_ns))
