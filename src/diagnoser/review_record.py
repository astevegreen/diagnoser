"""The record a verify saves, built from the reading and the form.

Split from review.py, which re-exports those that something uses."""

from __future__ import annotations

from diagnoser import ideas, measurements
from diagnoser.dates import normalize_compact_date
from diagnoser.errors import UserError
from diagnoser.inventory import PERSONAL
from diagnoser.pages import TEXT
from diagnoser.records import AUTHORED_KINDS, AUTHORS
from diagnoser.review_files import _author_checks
from diagnoser.review_form import _added, _not_checked, _prefilled
from diagnoser.review_rows import _item_from_form, _lab_from_form
from diagnoser.review_words import AN_IDEA, _DATE, DIAGNOSED, _fact_key, _LISTED, OTHER_TABLES, _real_date, SAID


def _diagnosed(
    items: list[dict | None],
    waiting: set[int],
    form: dict[str, str],
    author: str | None,
    known_conds: dict[str, str] | None = None,
) -> list[dict]:
    """Take each condition the owner says nobody diagnosed out of `items`, and return them as ideas. Refuses while one of
    the rows `waiting` for the owner's word has none (and no earlier verified document settled it)."""
    prefix, moved = OTHER_TABLES["conditions"][0], []
    for i, item in enumerate(items):
        said = form.get(f"{prefix}-{i}-{SAID}", "")
        if item is None:
            continue
        if not said and i in waiting and known_conds:
            said = known_conds.get(_fact_key(item.get("label")), "")
        if said == DIAGNOSED:
            continue
        if said == AN_IDEA:
            moved.append(ideas.from_condition(item, author))
            items[i] = None
        elif i in waiting:
            raise UserError(f"conditions row {i + 1}: a clinic didn't write this document, so pick whether a clinician diagnosed this or it "
                            "moves to Ideas, or tick Drop")
    return moved


def _undate_home(items: list[dict | None], staging: dict) -> None:
    """Take back the document's date the screen offered a row the owner then marked as taken at home; the screen says so."""
    for item, read, offered in zip(items, staging["record"].get("measurements", []), _prefilled(staging).get("measurements", []), strict=True):
        if item and item.get("setting") == "home" and not read.get("measured_at") and item.get("measured_at") == offered.get("measured_at"):
            item.pop("measured_at", None)


def verified_record(
    staging: dict,
    form: dict[str, str],
    machine: str,
    now: str,
    revision: int = 1,
    author: str | None = None,
    *,
    known: tuple[dict[str, str], dict[str, str]] = ({}, {}),
    current: dict | None = None,
) -> dict:
    """`author` is who wrote it when the form doesn't say (`_author`), `known` what earlier documents settled
    (`known_fact_decisions`), and `current` the verified record a correction replaces."""
    from diagnoser import trust

    rec = dict(staging["record"])
    for f in ("doc_type", "doc_date"):
        if f in form:
            val = form[f].strip()
            if f == "doc_date":
                val = normalize_compact_date(val) or ""
            rec[f] = val or None
    if isinstance(rec.get("doc_date"), str) and rec["doc_date"]:
        rec["doc_date"] = normalize_compact_date(rec["doc_date"]) or None
    author = ((form["authored_by"] if "authored_by" in form else author or rec.get("authored_by")) or "").strip()
    if rec.get("source_kind") in AUTHORED_KINDS and author in AUTHORS:
        rec["authored_by"] = author
    elif rec.get("source_kind") == TEXT:
        raise UserError("pick who wrote this text document (a clinic or lab, you, or an AI chat)")
    else:  # a PDF read before authors were asked for keeps none
        rec.pop("authored_by", None)
    if rec.get("doc_date") and not _DATE.fullmatch(rec["doc_date"]):
        raise UserError("the document date isn't YYYY-MM-DD")
    if rec.get("doc_date") and not _real_date(rec["doc_date"]):
        raise UserError("the document date isn't a real date")
    labs = [_lab_from_form(lab, form, i) for i, lab in enumerate(rec.get("lab_results", []))]
    rec["lab_results"] = [lab for lab in labs if lab is not None]
    stays = {"lab_results": [i for i, lab in enumerate(labs) if lab is not None]}  # table -> the staged place of each row kept
    waiting = {c["index"] for c in _author_checks(staging, rec.get("authored_by")) if c["kind"] == ideas.WHO_DIAGNOSED}
    moved: list[dict] = []
    moved_from: list[int] = []
    for table in OTHER_TABLES:
        items = [_item_from_form(table, item, form, i) for i, item in enumerate(rec.get(table, []))]
        if table == "measurements":
            _undate_home(items, staging)
        if table == "conditions":
            kept = [i for i, item in enumerate(items) if item is not None]
            moved = _diagnosed(items, waiting, form, rec.get("authored_by"), known_conds=known[0])
            moved_from = [i for i in kept if items[i] is None]
        rec[table] = [item for item in items if item is not None]
        stays[table] = [i for i, item in enumerate(items) if item is not None]
    answered = _answered(staging, form, rec, stays, moved_from, moved, waiting, known, current or {})
    rec["ideas"] += moved  # after the ideas that were read, so none of those moves
    # A whole blood pressure, typed or corrected, is split as extract splits one. Its systolic row keeps the place and
    # the diastolic goes after the rows that were read, so every row stays where the decisions on it expect it.
    halves = [measurements.split_pressure(m) for m in rec["measurements"]]
    unseen = {t: [n for n, i in enumerate(stays[t]) if i in rows] for t, rows in _not_checked(form, staging).items()}
    if "measurements" in unseen:  # a second half is as unseen as the row it was split from
        ends = [n for n, h in enumerate(halves) for _ in h[1:]]
        unseen["measurements"] += [len(halves) + k for k, n in enumerate(ends) if n in unseen["measurements"]]
    rec["measurements"] = [h[0] for h in halves] + [m for h in halves for m in h[1:]]
    rec["measurements"] += [m for row in _added(rec, form) for m in measurements.split_pressure(row)]
    rec["lab_results"] += _added(rec, form, "lab_results")
    for table in _LISTED:
        rec[table] += _added(rec, form, table)
    if rec.get("authored_by"):
        if rec["authored_by"] in PERSONAL:
            for item in rec["allergies"]:
                item["basis"] = "self"
        elif staging["record"].get("authored_by") in PERSONAL:
            for item in rec["allergies"]:
                if item.get("basis") == "self":
                    item["basis"] = "clinician"
    rec |= {"revision": revision, "machine": machine, "verified_at": now}
    rec |= {trust.NOT_CHECKED: {t: rows for t, rows in unseen.items() if rows}, trust.ANSWERED: answered}
    return {k: v for k, v in rec.items() if v not in (None, "") and v != [] and v != {}}


def _answered(
    staging: dict,
    form: dict[str, str],
    rec: dict,
    stays: dict[str, list[int]],
    moved_from: list[int],
    moved: list[dict],
    waiting: set[int],
    known: tuple[dict[str, str], dict[str, str]],
    current: dict,
) -> dict[str, list[int]]:
    """table -> the rows of the new record whose doubt this form settles, for `trust.ANSWERED`.

    An answer an earlier document gave, only repeated here, isn't a new one; one that changes it is. A correction keeps
    the answers of the rows it keeps. `rec["ideas"]` doesn't hold the `moved` conditions yet."""
    from diagnoser import trust

    def doubted(table: str, kind: str) -> set[int]:
        return {c.get("index") for c in staging.get("checks") or [] if isinstance(c, dict) and c.get("table") == table and c.get("kind") == kind}

    out: dict[str, set[int]] = {t: set() for t in trust.ROW_LISTS[trust.ANSWERED]}
    for t, rows in out.items():
        before = trust.listed_rows(current, trust.ANSWERED, t)
        rows |= {n for n, i in enumerate(stays[t]) if i in before}
    before = trust.listed_rows(current, trust.ANSWERED, "conditions")
    prefix = OTHER_TABLES["conditions"][0]
    places = [("conditions", n, i, rec["conditions"][n]) for n, i in enumerate(stays["conditions"])]
    places += [("ideas", len(rec["ideas"]) + k, i, moved[k]) for k, i in enumerate(moved_from)]
    for table, n, i, row in places:
        said = form.get(f"{prefix}-{i}-{SAID}")
        if table == "ideas" and i in before:
            out[table].add(n)
        elif i in waiting | doubted("conditions", ideas.CONDITION_DOUBT) and said and said != known[0].get(_fact_key(row.get("label"))):
            out[table].add(n)
    prefix = OTHER_TABLES["allergies"][0]
    asked = doubted("allergies", ideas.ALLERGY_DOUBT)
    for n, i in enumerate(stays["allergies"]):
        row = rec["allergies"][n]
        said = ideas.SUSPECTED if row.get("certainty") == ideas.SUSPECTED else ""
        if i in asked and f"{prefix}-{i}-certainty" in form and said != known[1].get(_fact_key(row.get("substance"))):
            out["allergies"].add(n)
    return {t: sorted(rows) for t, rows in out.items() if rows}
