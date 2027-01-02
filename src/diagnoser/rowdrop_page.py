"""The page of a verified document's rows, where one is dropped or restored. Which rows are dropped: rowdrop.py.

**Positions.** Decisions recorded by position (`review_save.decision_rows`: those
from before row keys) name rows as the cache numbers them, and the cache skips
dropped rows. So a drop or a restore that would renumber a row one of those
decisions names is refused, the same rule a correction follows
(`review_save._check_pins`), and a correction counts each row dropped by position as
a pinned row (`review_save.pinned_rows`), since dropping an earlier row there would
move the drop. Decisions made by row key never hold a drop back. While a document is open for a correction, its rows are dropped on the
review screen instead (the Drop box), so this refuses.
"""

from __future__ import annotations

from pathlib import Path

from diagnoser import events, ideas, review_files, review_save, review_trust, review_words, rowkey
from diagnoser.errors import UserError
from diagnoser.place import place
from diagnoser.rowdrop import _verified, cache_row, dropped, file_row, KIND, TABLES

LAB_LABELS = {"analyte_raw": "Test", "value_raw": "Value", "unit_raw": "Unit", "ref_text": "Range", "flag": "Flag", "collected_at": "Collected"}
_NOT_LISTED = "that row isn't one the page listed"
CHANGED = f"this document changed since you opened the page, and {_NOT_LISTED}. Nothing was written; the rows below are as they are now"


def _heading(table: str) -> str:
    return "Lab results" if table == "lab_results" else review_words.OTHER_TABLES[table][1]


def _reopened(root: Path, profile: str, doc_id: str) -> bool:
    return review_files.is_reopened_current(root, profile, doc_id)


# What each kind of idea is on the Ruled out list (`differentials.SCOPES`).
_SCOPES = {ideas.CAUSE: "condition", ideas.TEST: "category", ideas.TREATMENT: "drug", ideas.ALLERGY: "allergen"}


def _to_rule_out(root: Path, profile: str, doc_id: str, items: list) -> dict[int, dict]:
    """row -> what the page's "Add to Ruled out" form is filled with, for each idea a clinician or the owner ruled out
    (`ideas.RULES_OUT`), or `ruled` when the list already has it from this document."""
    from diagnoser import possibilities

    _, ledger = possibilities.load(root, profile)
    known = {(x["doc_id"], x["match_label"].casefold()) for (who, _), x in ledger.exclusions.items() if who == profile and x["active"]}
    out: dict[int, dict] = {}
    for i, item in enumerate(items):
        if not isinstance(item, dict) or item.get("ruled_out_by") not in ideas.RULES_OUT or item.get("kind") not in _SCOPES:
            continue
        label, line, end = str(item.get("label") or ""), item.get("line"), item.get("line_end")
        out[i] = {"ruled": True} if (doc_id, label.casefold()) in known else {"rule_out": {
            "label": label, "scope": _SCOPES[item["kind"]], "reason": item.get("detail") or "", "page": item.get("page") if line is None else None,
            "lines": (f"{line}-{end}" if end and end != line else str(line)) if line is not None else None,
        }}
    return out


def page_model(root: Path, profile: str, doc_id: str, *, auto_read: bool | None = None) -> dict:
    """What the rows screen shows: every row of the verified document, each marked dropped or not.

    With `auto_read` (whether auto-read is on), each row also says when nobody has checked it (`review_trust.row_marks`)."""
    from diagnoser import trust

    rec = _verified(root, profile, doc_id)
    marks = {} if auto_read is None else review_trust.row_marks(root, profile, doc_id, rec, auto_read=auto_read)
    gone = dropped(root, profile, doc_id)
    tables, issues = [], []
    for table, (_prefix, fields) in review_words._tables().items():
        items = rec.get(table) or []
        if not items:
            continue
        keys = rowkey.keys(rec, table)
        labels = LAB_LABELS if table == "lab_results" else review_words.labels(table)
        offers = _to_rule_out(root, profile, doc_id, items) if table == "ideas" else {}
        if table == "symptoms":
            from diagnoser import symptom_links

            offers, issues = symptom_links.for_rows(root, profile, doc_id, items, keys, day_first=rec.get("date_order") == "day_first")
        tables.append({
            "table": table, "heading": _heading(table), "labels": [labels.get(f, f) for f in fields],
            "rows": [
                {"i": i, "key": keys[i], "page": item.get("page") if isinstance(item, dict) else None,
                 "place": place(item) if isinstance(item, dict) else "",
                 "cells": [review_words.shown(table, f, item.get(f) if isinstance(item, dict) else None) for f in fields],
                 "dropped": i in gone.get(table, set()), "mark": marks[table][i] if table in marks else ""}
                | (offers.get(i, {}) if i not in gone.get(table, set()) else {})
                for i, item in enumerate(items)
            ],
        })
    from diagnoser import history_form, inventory, long_texts, note_reading, possibilities

    return {
        "issues": issues, "systems": history_form.SYSTEMS,
        "bases": possibilities.BASIS_LABELS,
        "read_results": note_reading.held(root, profile, doc_id) is not None,
        "place": long_texts.where(inventory.Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(doc_id)),
        "profile": profile, "doc_id": doc_id, "doc_date": rec.get("doc_date"), "doc_type": rec.get("doc_type"),
        "source_kind": rec.get("source_kind"), "revision": rec.get("revision", 1), "auto_read": trust.is_auto_read_doc(rec),
        "checked": review_trust.paper_checked(rec), "reopened": _reopened(root, profile, doc_id), "tables": tables,
    }


def act(root: Path, profile: str, doc_id: str, form: dict[str, str], machine: str, now: str | None = None) -> str:
    """Drop or restore one row from the page's form. Returns the page message: row_dropped, row_restored or unchanged.

    A second submit of the same choice changes nothing and appends nothing."""
    action, table = form.get("action", ""), form.get("table", "")
    try:
        row = int(form.get("row", ""))
    except ValueError:
        raise UserError(_NOT_LISTED) from None
    if action not in ("drop", "restore") or table not in TABLES or row < 0:
        raise UserError(_NOT_LISTED)
    rec = _verified(root, profile, doc_id)
    if row >= len(rec.get(table, [])):
        raise UserError(CHANGED)
    key = rowkey.keys(rec, table)[row]
    if form.get("row_key", key) != key:  # the document was corrected since the page was shown
        raise UserError(CHANGED)
    if _reopened(root, profile, doc_id):
        raise UserError(f"document {doc_id} is open for a correction; tick Drop on the review screen, or verify the correction first")
    gone = dropped(root, profile, doc_id).get(table, set())
    drop = action == "drop"
    if (row in gone) == drop:
        return "unchanged"
    # Rows after this one move by one in the cache's numbering, so no decision
    # recorded by position may name one of them (or this one).
    at = cache_row(row, gone - {row})
    named = review_save.decision_rows(root, profile, doc_id).get(table, {})
    moved = sorted(p for p in named if p >= at)
    if moved:
        counts: dict[str, int] = {}
        for p in moved:
            for k in named[p]:
                counts[k] = counts.get(k, 0) + 1
        what = ", ".join(f"{n} {review_save.PIN_KINDS[k]}(s)" for k, n in sorted(counts.items()))
        heading = _heading(table).lower()
        raise UserError(
            f"{'dropping' if drop else 'restoring'} {heading} row {row + 1} would move your decisions ({what}) that name "
            f"{heading} row(s) {', '.join(str(file_row(p, gone) + 1) for p in moved)} by position; it is left as it was"
        )
    events.append(root, profile, machine, events.new(KIND, now, doc_id=doc_id, table=table, row=row, row_key=key,
                                                       status="dropped" if drop else "restored"))
    return "row_dropped" if drop else "row_restored"
