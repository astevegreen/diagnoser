"""The Possibilities page: each differential run, and the owner's rulings on it (PLAN §5.3, §4.5).

The page reads the run files and the event files themselves, so a new run or a
ruling shows at once, before the next `rebuild`. The rulings are owner-only
(`differentials.py` describes the events): "ruled out, because…" for a
hypothesis or for anything else, withdrawing one, and a hypothesis's status.

Nothing here words a medical finding: the runs show the model's text as it was
recorded, under the plan's label, "possibilities to discuss with a clinician".
"""

from __future__ import annotations

import copy
import json
import re
import secrets
from datetime import date
from pathlib import Path

from diagnoser import differential_record, evidence, events, family, ideas, issues, literature, place, questionnaires
from diagnoser import differentials as dx
from diagnoser.errors import UserError
from diagnoser.inventory import Inventory
from diagnoser.layout import DOC_ID
from diagnoser.pages import LINE_KINDS
from diagnoser.records import HAPPENED

RUNS_SHOWN = 20
SEARCHES_SHOWN = 50
SCOPE_LABELS = {"hypothesis": "a possible diagnosis", "condition": "a condition", "allergen": "an allergen", "drug": "a drug",
                "category": "a category"}
BASIS_LABELS = {"test_result": "a test result", "clinician_statement": "a clinician's statement", "owner_experience": "own experience"}
STATUS_LABELS = {"proposed": "proposed", "considering": "considering", "ruled_out_owner": "ruled out (own experience)",
                 "ruled_out_clinical": "ruled out (test or clinician)", "confirmed": "confirmed", "dismissed": "dismissed"}
# What a cited row shows beside its kind: its own fields, as recorded.
_SHOWN = ("title", "analyte_raw", "value_raw", "unit_raw", "collected_at", "modality", "region", "impression", "doc_date", "label", "substance",
          "reaction", "name", "ingredient", "gene", "variant_id", "trait", "phenotype", "drug_raw", "effect", "source", "iso_week", "activity_type", "metric", "mean", "unit",
          "ts", "severity_0_10", "character", "stiffness_min", "start_date", "stop_date", "match_label", "question", "answer", "detail",
          "measured_at", "setting", "vaccine", "given_at", "done_at", "findings", "diagnosis")


def load(root: Path, profile: str) -> tuple[list[dict], dx.Ledger]:
    runs = dx.read_runs(root, profile)
    return [r for _, r in runs], dx.replay(runs, events.read(root, dx.EVENT_KINDS, profile))


def _write(root: Path, ledger: dx.Ledger, profile: str, machine: str, ev: dict) -> None:
    from diagnoser.medications import _stamps

    ev["ts"] = _stamps(root, profile, 1, dx.EVENT_KINDS)[0]
    try:
        copy.deepcopy(ledger)._apply(profile, ev)
    except dx.Skip as exc:
        raise UserError(str(exc)) from None
    events.append(root, profile, machine, ev)


def act(root: Path, profile: str, form: dict, machine: str) -> str:
    """Apply one form post; returns the message key. Raises UserError with a reason the page shows."""
    runs, ledger = load(root, profile)
    action = form.get("action")
    if action not in ("status", "rule_out", "withdraw"):
        raise UserError("unknown action")
    reason = issues._form_text(form, "reason", dx.TEXT_MAX, required="say why" if action == "rule_out" else None)
    if action == "status":
        issues._clean(root, {"reason": reason})
        _write(root, ledger, profile, machine, events.new(dx.STATUS, hyp_id=str(form.get("hyp_id")), status=form.get("status"), reason=reason))
        return "hypothesis_saved"
    if action == "withdraw":
        issues._clean(root, {"reason": reason})
        _write(root, ledger, profile, machine, events.new(dx.WITHDRAWN, excl_id=str(form.get("excl_id")), reason=reason))
        return "exclusion_withdrawn"
    fields = {"label": issues._form_text(form, "label"), "code": issues._form_text(form, "code"), "reason": reason}
    scope, hid = form.get("scope"), (form.get("hyp_id") or None)
    issue_id = (form.get("issue_id") or None)
    if hid is not None:
        found = next(((r, h) for r in runs for n, h in enumerate(r["hypotheses"], 1) if dx.hyp_id(r["run_id"], n) == hid), None)
        if found is None:
            raise UserError("that possibility isn't on this profile; reload the page")
        run, h = found
        codes = [c for c in (h.get("icd10"), h.get("rxcui")) if c]
        fields |= {"label": h["label"], "code": " ".join(codes) if codes else None}
        scope, issue_id = "hypothesis", None if form.get("everywhere") else run["issue_id"]
    elif issue_id is not None and (profile, issue_id) not in issues.load(root, profile).issues:
        raise UserError("that issue isn't on this profile's list")
    if not fields["label"]:
        raise UserError("say what is ruled out")
    issues._clean(root, fields)
    if hid is None and fields["code"]:  # one that the match can't read would never match anything
        fields["code"] = fields["code"].upper()
        if not (differential_record.ICD10.fullmatch(fields["code"]) or differential_record.RXCUI.fullmatch(fields["code"])):
            raise UserError("the code isn't one ICD-10 code (as A00.0) or one RxCUI (digits only)")
    doc_id, page = (form.get("doc_id") or "").strip() or None, issues._form_int(form, "page", "page", (1, 9999))
    if doc_id is not None and not (re.fullmatch(DOC_ID, doc_id) and (root / "verified" / profile / f"{doc_id}.json").exists()):
        raise UserError("that document isn't a verified one of this profile")
    try:
        line, line_end = place.parse_lines(form.get("lines"))
    except ValueError:
        raise UserError("the lines aren't a line number or a run such as 12-14") from None
    if (page is not None or line is not None) and doc_id is None:
        raise UserError("a page or a line needs its document")
    if page is not None and line is not None:
        raise UserError("give a page or lines, not both")
    if doc_id is not None:
        _check_place(root, profile, doc_id, page, line, line_end)
        try:
            from diagnoser import trust

            _rec = json.loads((root / "verified" / profile / f"{doc_id}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _rec = None
        if isinstance(_rec, dict) and trust.is_auto_read_doc(_rec):
            raise UserError("an auto-read document can't rule out a possibility until you review and confirm it")
        if form.get("basis") == "test_result" and (left := _unchecked_results(root, profile, doc_id, page, line, line_end)):
            raise UserError(f"nobody has checked {left} of the results there against the document, so they can't rule anything out yet. "
                            "Press Correct beside it on the Trends timeline, check them and press Verify, then rule this out")
    at = {"page": page} if line is None else {"line": line} | ({"line_end": line_end} if line_end else {})
    ev = events.new(dx.EXCLUDED, excl_id=f"ex-{secrets.token_hex(8)}", scope=scope, basis=form.get("basis"), issue_id=issue_id, hyp_id=hid,
                    doc_id=doc_id, **at, **fields)
    _write(root, ledger, profile, machine, ev)
    return "exclusion_added"


def _unchecked_results(root: Path, profile: str, doc_id: str, page: int | None, line: int | None, line_end: int | None) -> int:
    """How many of the results in the cited place Review saved as not checked: of the page or lines, or of the whole document
    when none is given. A result with no place of its own counts for any."""
    from diagnoser import review_trust

    left = review_trust.not_checked_rows(root, profile, doc_id)
    if not left:
        return 0
    rec = json.loads((root / "verified" / profile / f"{doc_id}.json").read_text(encoding="utf-8"))
    found = 0
    for table, places in left.items():
        for i in places:
            row = rec[table][i]
            first = row.get("line")
            if page is not None:
                found += row.get("page") in (None, page)
            elif line is not None and first is not None:
                found += first <= (line_end or line) and (row.get("line_end") or first) >= line
            else:
                found += 1
    return found


def _check_place(root: Path, profile: str, doc_id: str, page: int | None, line: int | None, line_end: int | None) -> None:
    """Lines only for a text or tabular document, within its lines; a page only for one that has pages."""
    try:
        rec = json.loads((root / "verified" / profile / f"{doc_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise UserError("that document isn't a verified one of this profile") from None
    kind = rec.get("source_kind") if isinstance(rec, dict) else None
    if kind in LINE_KINDS and page is not None:
        raise UserError("that document has lines, not pages")
    if line is not None and kind not in LINE_KINDS:
        raise UserError("that document has pages, not lines")
    lines = rec.get("lines") if line is not None else None
    if lines is None and line is not None:
        entry = Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(doc_id)
        lines = entry.lines if entry else None
    if isinstance(lines, int) and line is not None and max(line, line_end or line) > lines:
        raise UserError(f"that document has {lines} line(s)")


# ---- what the page shows ------------------------------------------------------------------


def _score(row: dict) -> str:
    named = " ".join(x for x in (row["instrument"], row.get("subscale")) if x)
    return ", ".join(x for x in (f"{named}: {questionnaires.printed(row)}", row.get("severity"), row.get("answered_at")) if x)


def _tested(row: dict) -> str:
    """The organism comes first, so an antibiotic never reads as another's."""
    who = " ".join(x for x in (row["organism"], f"(isolate {row['isolate']})" if row.get("isolate") else "") if x)
    found = " ".join(x for x in (row.get("result"), row.get("value_raw"), row.get("unit_raw") if row.get("value_raw") else "") if x)
    return ", ".join(x for x in (f"{who}: {row['antibiotic']} {found}", row.get("method"), row.get("specimen"), row.get("collected_at")) if x)


def _grown(row: dict) -> str:
    return ", ".join(str(row[k]) for k in ("test", "specimen", "organism", "growth", "result", "collected_at") if row.get(k))


def _felt(row: dict) -> str:
    """A symptom a document tells, with whose account it is: nobody examined the person's own."""
    when = [f"{word} {row[k]}" for k, word in (("onset", "began"), ("ended", "ended")) if row.get(k)]
    told = {ideas.SELF: "from your own note", ideas.AI: "from your note, written with an AI"}.get(row.get("authored_by"))
    return ", ".join(str(x) for x in (row["title"], row.get("body_site"), *when, row.get("course"), row.get("detail"), told) if x)


def _tracked(row: dict) -> str:
    """One of the owner's issues, with its dates: a closed one never reads as going on now."""
    when = [f"{word} {row[k]}" for k, word in (("onset", "since"), ("ended", "ended")) if row.get(k)]
    return ", ".join(str(x) for x in (row["title"], row.get("body_site"), *when, "a closed issue" if row.get("status") == "closed" else None) if x)


_WORDED = {"issues": _tracked, "symptoms": _felt, "questionnaires": _score, "cultures": _grown, "susceptibilities": _tested}  # how each reads when cited


def _cited(ref: str, refs: dict[str, dict]) -> str:
    """The cited row's own fields, in a line."""
    row = refs.get(ref) or {}
    if ref.split("/", 1)[0] == "family_history" and row:  # whose it is comes first, and an absent illness never reads as there
        said = f"{row['relation']}: {row['condition']}" if row["status"] == family.PRESENT else f"{row['relation']}: doesn't have {row['condition']}"
        ages = [f"{word} {row[k]}" for k, word in (("onset_age", "began at"), ("death_age", "died of it at")) if row.get(k)]
        return ", ".join([said, *ages, *([str(row["detail"])] if row.get("detail") else [])])
    if ref.split("/", 1)[0] in _WORDED and row:
        return _WORDED[ref.split("/", 1)[0]](row)
    shown = [str(row[k]) for k in _SHOWN if row.get(k) not in (None, "")]
    if ref.split("/", 1)[0] in HAPPENED and row.get("status"):  # one planned, refused or not done never reads as done
        shown.append(str(row["status"]).replace("_", " "))
    if row.get("typed_by") == "owner":
        shown.append("a home reading you typed")
    return ", ".join(shown)


def _hypothesis(run: dict, n: int, refs: dict, ledger: dx.Ledger, profile: str, active: list[dict]) -> dict:
    h = run["hypotheses"][n - 1]
    hid = dx.hyp_id(run["run_id"], n)
    state = ledger.hypotheses[(profile, hid)]
    sides = {d: [e | {"cited": _cited(f"{e.get('ref_table')}/{e.get('ref_id')}", refs)} for e in h["evidence"] if e["direction"] == d] for d in dx.DIRECTIONS}
    reopened = [{k: str(m[k]) for k in ("excl_id", "reason", "stated_at", "because")} for m in h.get("reopened", [])]
    standing = {x["excl_id"] for x in active}  # a withdrawn ruling is no longer one to match
    may_match = [{k: str(m[k]) for k in ("excl_id", "label", "reason")} for m in h.get("may_match", []) if m["excl_id"] in standing]
    known = {m["excl_id"] for m in (*reopened, *may_match)}
    drugs = [d for e in sides["for"] for d in differential_record.cited_drugs(
        e.get("ref_table"), refs.get(f"{e.get('ref_table')}/{e.get('ref_id')}"), run["context"])]
    later = []  # ruled out since the run: shown on the older run too, never dropped
    if not state["by"]:
        later = [{"label": x["match_label"], "reason": x["reason"]} for x in active
                 if x["excl_id"] not in known and x["issue_id"] in (None, run["issue_id"]) and differential_record.match(h, x, drugs)]
    return h | {
        "hyp_id": hid, "state": state, "status_label": STATUS_LABELS[state["status"]], "for": sides["for"], "against": sides["against"],
        "reopened": reopened, "may_match": [*may_match, *later],
    }


def _run(run: dict, title: str, ledger: dx.Ledger, profile: str, active: list[dict]) -> dict:
    refs = evidence.refs(run["context"])
    names = {i["item_id"]: i["name"] for i in run["context"].get("medications", [])}
    return {
        "run": run, "title": title,
        "hypotheses": [_hypothesis(run, n, refs, ledger, profile, active) for n in range(1, len(run["hypotheses"]) + 1)],
        "review": [{
            "name": names.get(r["item_id"], r["item_id"]), "considered_as_cause": r["considered_as_cause"], "why": r["why"],
            "pgx_note": r.get("pgx_note"), "filtering_note": r["filtering_note"], "cites": [{"ref": c, "cited": _cited(c, refs)} for c in r["cites"]],
        } for r in run["output"].get("regimen_review", [])],
        "searches": [s for s in run.get("searches", []) if isinstance(s, dict)],
        "owner_papers": [str(p) for p in run.get("owner_papers", [])],
    }


def page_model(root: Path, profile: str, everything: bool = False) -> dict:
    """Newest run first, then what is ruled out: for the whole profile, and for one issue only."""
    runs, ledger = load(root, profile)
    book = issues.load(root, profile)
    titles = {iid: i["title"] for (who, iid), i in book.issues.items() if who == profile}
    rulings = sorted((x for (who, _), x in ledger.exclusions.items() if who == profile), key=lambda x: (x["stated_at"], x["excl_id"]), reverse=True)
    active = [x for x in rulings if x["active"]]
    shown = []
    for run in reversed(runs if everything else runs[-RUNS_SHOWN:]):
        title = titles.get(run["issue_id"], run["issue_id"])
        try:
            shown.append(_run(run, title, ledger, profile, active))
        except (KeyError, TypeError, AttributeError, ValueError):  # a file edited by hand; `record-differential` writes none like it
            shown.append({"run": run, "title": title, "broken": True})
    for x in rulings:
        x["issue"] = titles.get(x["issue_id"], x["issue_id"])
    used = {s.get("search_id"): r["run_id"] for r in runs for s in r.get("searches", []) if isinstance(s, dict)}
    sent = [s | {"issue": titles.get(s["issue_id"], s["issue_id"]), "run_id": used.get(s["search_id"])}
            for s in reversed(literature.searches(root, profile))]
    return {
        "runs": shown, "more": len(runs) - len(shown), "skipped": ledger.skipped,
        "everywhere": [x for x in active if x["issue_id"] is None], "one_issue": [x for x in active if x["issue_id"] is not None],
        "withdrawn": [x for x in rulings if not x["active"]],
        "stale": evidence.stale_log(root, profile, date.today().isoformat()),
        "files_said": events.files_said(book.files_skipped) if book.files_skipped else "",
        "held": sorted({titles.get(h["issue_id"], "") for h in book.open_hits(profile)}),
        "issues": sorted(titles.items(), key=lambda kv: kv[1].casefold()), "scopes": SCOPE_LABELS, "bases": BASIS_LABELS,
        "settable": {k: STATUS_LABELS[k] for k in dx.SETTABLE},
        "searches": sent[:SEARCHES_SHOWN], "searches_more": max(0, len(sent) - SEARCHES_SHOWN),
    }
