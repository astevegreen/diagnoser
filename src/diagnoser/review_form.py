"""The review form as a whole: what it opens with, the rows added by hand, the dates for every row, and its saved draft.

Split from review.py, which re-exports those that something uses."""

from __future__ import annotations

import json
import re
from pathlib import Path

from diagnoser import date_order, medicine_lines, whose_paper
from diagnoser.dates import is_iso_day, normalize_compact_date, normalize_valid_compact_date, resolve_date_form
from diagnoser.errors import UserError
from diagnoser.pages import TABULAR, TEXT
from diagnoser.paths import atomic_write_text
from diagnoser.records import HAPPENED
from diagnoser.review_files import _author, _load_for, _norm_compare_val, _now, open_reading, record_hash, staging_path
from diagnoser.review_rows import _item_from_form, _lab_from_form
from diagnoser.review_words import (
    ADD_BLANK, ADD_MAX, ADDED, _ADDED_NAMES, AN_IDEA, _ANY_PARTIAL, _CODED, _DATE, _DATED, _DAY_FIELDS, DOC_FIELDS, EMPTIED, FILLED, FOLDED,
    _FROM_LINE, labels, _LISTED, NONE_PRINTED, _ORDER_KEYS, OTHER_TABLES, _PARTIAL_DATES, _real_date, REOPENED, _ROW_MARKS, SAID, _SCORED, _tables,
)


def _prefilled(staging: dict) -> dict:
    """The staged record as the screen offers it: a row of a `_DATED` table with no date takes the document's date."""
    rec = dict(staging["record"])
    if isinstance(rec.get("doc_date"), str):
        rec["doc_date"] = normalize_valid_compact_date(rec["doc_date"])
    for table, field in (*_DATED.items(), ("follow_ups", "due_by")):
        if rec.get(table):
            rec[table] = [r | {field: normalize_valid_compact_date(r[field])} if isinstance(r.get(field), str) else r for r in rec[table]]
    day = rec.get("doc_date")
    corrected = staging.get("status") == REOPENED and open_reading(staging) is None  # rows read from a note are new ones
    if corrected or not (isinstance(day, str) and _DATE.fullmatch(day) and _real_date(day)):
        return rec
    # A home reading isn't of the visit's day.
    return rec | {"lab_results": rec.get("lab_results", [])} | {
        table: [r if r.get(field) or r.get("setting") == "home" else r | {field: day} for r in rec[table]] for table, field in _DATED.items() if rec.get(table)}


def _can_add(record: dict) -> bool:
    """Rows are typed from a page or a line the screen shows; a FHIR export or a table has neither."""
    return record.get("source_kind") not in ("fhir", TABULAR)


def _added_rows(form: dict[str, str], table: str = "measurements") -> dict[int, dict[str, str]]:
    """The rows of one table typed by hand on the form: n -> field -> text. A row with only a choice picked is empty."""
    day = _PARTIAL_DATES.get(table)
    out: dict[int, dict[str, str]] = {}
    for key, value in form.items():
        m = re.fullmatch(rf"{ADDED[table]}-([0-9]{{1,3}})-([a-z_]+)", key)
        if m and int(m.group(1)) < ADD_MAX and m.group(2).removesuffix("_partial").removesuffix("_was") in ("at", *_ROW_MARKS, *_tables()[table][1]):
            out.setdefault(int(m.group(1)), {})[m.group(2)] = " ".join(value.split())
    for row in out.values():
        if day and f"{day}_partial" in row:
            row[day] = resolve_date_form(row, day)
            row.pop(f"{day}_partial")
            row.pop(f"{day}_was_partial", None)
    return {n: row for n, row in sorted(out.items()) if any(v for f, v in row.items() if f not in ("kind", "setting", "status", *_ROW_MARKS))}


def _add_rows(form: dict[str, str], table: str = "measurements") -> dict:
    """The add form's rows: what was typed, renumbered from 0, then empty ones. `emptied` says, for each typed row, whether
    masking left boxes to fill in, and which of them the paper may print nothing for."""
    typed = list(_added_rows(form, table).values())
    return {"rows": [*typed, *({} for _ in range(min(ADD_BLANK, max(0, ADD_MAX - len(typed)))))], "typed": len(typed),
            "emptied": [{"open": bool(_to_fill(r)), "may_be_none": [_FROM_LINE[f] for f in _to_fill(r | {NONE_PRINTED: ""}) if f in _MAY_BE_NONE]} for r in typed]}


_MAY_BE_NONE = ("unit_raw", "ref_text")


def _emptied(row: dict[str, str]) -> list[str]:
    """The boxes of an added row that masking emptied. A row marked before the boxes were noted says only that some were, so
    it may be any that is empty."""
    if row.get(FILLED) == EMPTIED and not row.get(EMPTIED):
        return [f for f in _FROM_LINE if row.get(f) == ""]
    return [f for f in (row.get(EMPTIED) or "").split() if f in _FROM_LINE]


def _to_fill(row: dict[str, str]) -> list[str]:
    """The boxes of an added row that masking emptied and nobody has filled in, or ticked as not printed, since."""
    return [f for f in _emptied(row) if not row.get(f) and not (f in _MAY_BE_NONE and row.get(NONE_PRINTED) == "on")]


def _event_adds(form: dict[str, str]) -> list[dict]:
    """The add forms of the `_LISTED` tables. `date` is a date that may be a year or a month alone, `day` one that is a whole day."""
    return [_add_rows(form, t) | {"table": t, "prefix": ADDED[t], "what": _ADDED_NAMES[t], "labels": labels(t), "date": _PARTIAL_DATES.get(t), "day": _DATED.get(t),
                                  "fields": [f for f in OTHER_TABLES[t][2] if f not in _CODED]} for t in _LISTED]


def _added(record: dict, form: dict[str, str], table: str = "measurements") -> list[dict]:
    """The rows of one table added by hand, as the record holds them."""
    if not _can_add(record):
        return []
    line = record.get("source_kind") == TEXT
    last = record.get("lines") if line else record.get("pages")
    out = []
    for n, row in enumerate(_added_rows(form, table).values()):
        where, at = f"added {_ADDED_NAMES[table]} {n + 1}", row.pop("at", "")
        to_fill, from_line = _to_fill(row), bool(row.get(FILLED))
        for mark in _ROW_MARKS:
            row.pop(mark, None)
        if not at.isascii() or not at.isdigit() or int(at) < 1 or (isinstance(last, int) and int(at) > last):
            raise UserError(f"{where}: type the {'line' if line else 'page'} it is on, a number from 1{f' to {last}' if last else ''}")
        prefix = _tables()[table][0]
        if table == "lab_results":
            item = _lab_from_form({"line" if line else "page": int(at)}, {f"{prefix}-0-{f}": v for f, v in row.items()}, 0, where=where)
            if not item.get("value_raw"):
                raise UserError(f"{where} has no value; type it as the page prints it, or clear the row")
        else:
            item = _item_from_form(table, {"line" if line else "page": int(at)}, {f"{prefix}-0-{f}": v for f, v in row.items()}, 0, where=where)
        if table == "measurements" and not item.get("value_raw"):
            raise UserError(f"{where} has no value; type it as the page prints it, or clear the row")
        if to_fill:
            raise UserError(f"{where}: the {' and the '.join(_FROM_LINE[f] for f in to_fill)} may have held part of a text you asked to hide, so it was emptied. "
                            "Fill it in from the paper, or tick that the paper prints none")
        if table == "lab_results" and not from_line and not item.get("collected_at") and record.get("doc_date"):
            # So that it reaches its chart; the form says so. A row filled in from a printed line has no date only where
            # the page's results have several, so it stays undated.
            item["collected_at"] = record["doc_date"]
        if table == "measurements" and not item.get("measured_at") and item.get("setting") != "home" and record.get("doc_date"):
            item["measured_at"] = record["doc_date"]  # as the rows that were read are offered; the form says so
        if table in _SCORED and not item.get(_DATED[table]) and record.get("doc_date"):
            item[_DATED[table]] = record["doc_date"]
        out.append(item)
    return out


def _keyed_lines(staging: dict) -> dict[str, dict]:
    """The `unread_lines` by what names them on the form: a number drawn when the document was read (extract.py), so it says
    nothing of the line and names no line of another reading. One read before there were numbers goes by its position."""
    return {str(u.get("id") or n): u for n, u in enumerate(staging.get("unread_lines") or []) if isinstance(u, dict)}


def _line_table(found: dict) -> tuple[str, dict[str, str]]:
    """The add form a left-out line belongs in, and what it fills in there."""
    if found.get("vital"):
        fields = {"kind": "vital_sign", "name": found["name"]}
        table = "measurements"
    else:
        fields, table = {"analyte_raw": found["name"]}, "lab_results"
    return table, fields | {"at": str(found["page"]), "value_raw": found["value"], "unit_raw": found.get("unit") or "", "ref_text": found.get("range") or ""}


def _still_its_line(row: dict[str, str], line: str, fields: dict[str, str]) -> bool:
    """Whether a row filled in from a line still has its name and its value. An empty box is still to fill in. When the line
    left the value open, a number may belong to either, so whatever the line prints will do: "Vitamin B12" and "450"."""
    def printed(text: str) -> bool:
        letters = r"\s*".join(map(re.escape, "".join(text.split())))
        return re.search(rf"(?<![\w.,]){letters}(?![\w]|[.,]\d)", line, re.IGNORECASE) is not None

    pairs = [(row.get(f) or "", fields[f]) for f in ("name", "analyte_raw", "value_raw") if f in fields]
    return all(not typed or typed == was or (not fields["value_raw"] and printed(typed)) for typed, was in pairs)


def _lines_added(lines: dict[str, dict], form: dict[str, str]) -> tuple[set[str], set[str]]:
    """The keys of the lines an added row stands for, and of those whose own row was typed over with something else. Worked
    out for all of them at once, so that no row stands for two: first the rows the buttons filled in, then each row left
    takes one line left with its page, name, value and unit, or without a unit of its own one that has the rest."""
    added, changed = set(), set()
    for table in ("lab_results", "measurements"):
        here = {}
        for key, found in lines.items():
            if found.get("line") and (made := _line_table(found))[0] == table:
                here[key] = {f: " ".join(v.split()) for f, v in made[1].items()}
        left = []
        for row in _added_rows(form, table).values():
            key = row.get(FILLED)
            if key in here and key not in added and _still_its_line(row, lines[key]["line"], here[key]):
                added.add(key)
                continue
            if key in here:
                changed.add(key)
            left.append(row)
        for own_unit in (True, False):
            for row in list(left):
                for key, fields in here.items():
                    if (key not in added and fields["value_raw"] and (row.get("unit_raw", "") == fields["unit_raw"] if own_unit else not row.get("unit_raw"))
                            and all(row.get(f, "") == fields[f] for f in ("at", "name", "analyte_raw", "value_raw") if f in fields)):
                        added.add(key)
                        left.remove(row)
                        break
    return added, changed - added


def _left_out_lines(staging: dict, draft: dict[str, str]) -> list[dict]:
    """The printed lines no row was read from, as the screen lists them. A correction doesn't list them again: they were
    in front of the person who verified the document."""
    if staging.get("status") == REOPENED and open_reading(staging) is None:
        return []
    lines = _keyed_lines(staging)
    added, changed = _lines_added(lines, draft)
    return [{"page": u.get("page"), "line": u.get("line"), "key": key, "added": key in added, "changed": key in changed} for key, u in lines.items()]


def _medicines_left(staging: dict) -> list[dict]:
    """The printed lines with no match among the medicines and allergies read, each kind together. A correction doesn't list
    them again, as with `_left_out_lines`."""
    if staging.get("status") == REOPENED and open_reading(staging) is None:
        return []
    lines = [u for u in staging.get("unread_medicines") or [] if isinstance(u, dict)]
    return sorted(lines, key=lambda u: u.get("about") != medicine_lines.MEDICINE)


def add_line(root: Path, profile: str, doc_id: str, form: dict[str, str], key: str, now: str | None = None) -> str:
    """Fill an added row in from one of the left-out lines, for the person to check, saved as a draft. Returns its table."""
    staging = _load_for(root, profile, doc_id, form)
    lines = _keyed_lines(staging)
    found = lines.get(key)
    if not found or not found.get("line"):
        raise UserError("the list of lines changed after this page was opened; what you typed is kept as a draft, so look at the list below")
    table, fields = _line_table(found)
    updated = dict(form)
    if key not in _lines_added(lines, form)[0]:
        taken = _added_rows(form, table)
        n = next((n for n in range(ADD_MAX) if n not in taken), None)
        if n is None:
            raise UserError(f"no more than {ADD_MAX} rows can be added to one document")
        updated |= {f"{ADDED[table]}-{n}-{f}": v for f, v in (fields | {FILLED: key, EMPTIED: "", NONE_PRINTED: ""}).items()}
        if table == "lab_results":  # an empty measurement date takes the document's by itself; a result from a line stays undated, in no trend
            labs = _prefilled(date_order.reread(staging, form.get("date_order"))).get("lab_results") or []
            days = {form.get(f"lab-{i}-collected_at", r.get("collected_at") or "") for i, r in enumerate(labs)
                    if r.get("page") == found["page"] and not _leaves(form, "lab", i)} or {form.get("doc_date", "")}
            updated[f"{ADDED[table]}-{n}-collected_at"] = days.pop() if len(days) == 1 else ""
    save_draft(root, profile, doc_id, updated, now=now)
    return table


def _form_values(form: dict[str, str], record: dict) -> dict[str, str]:
    keep = {f: form[f] for f in (*DOC_FIELDS, *_ORDER_KEYS) if f in form}
    keep |= {f"{prefix}-{n}-{f}": v for t, prefix in ADDED.items() for n, row in enumerate(_added_rows(form, t).values()) for f, v in row.items()}
    for table, (prefix, fields) in _tables().items():
        for i in range(len(record.get(table, []))):
            for f in (*fields, "drop", SAID):
                key = f"{prefix}-{i}-{f}"
                if f in _ANY_PARTIAL.get(table, ()):
                    if key in form or f"{key}_partial" in form:
                        keep[key] = resolve_date_form(form, key)
                elif key in form:
                    keep[key] = form[key]
    keep |= {k: v for k, v in form.items() if re.fullmatch(r"over-(?:lab|meas)-[0-9]{1,4}", k)}  # which value was meant (typed_over.py)
    if form.get("whose") == whose_paper.MINE:
        keep["whose"] = whose_paper.MINE
    keep |= {f"checked-{t}": "on" for t in FOLDED if form.get(f"checked-{t}") == "on"}
    return keep


def _not_checked(form: dict[str, str], staging: dict) -> dict[str, set[int]]:
    """table -> the staged rows the page had folded away, whose list nobody ticked as checked.

    A row the person changed or dropped is left out: they had it in front of them. A date the document prints more than
    once over isn't such a change, since one press puts it on every row (`apply_candidate_date`)."""
    out = {}
    offered = _prefilled(staging)
    for_all = set(staging.get("candidate_dates") or [])
    for t in FOLDED:
        if form.get(f"checked-{t}") == "on":
            continue
        rows, (prefix, fields) = offered.get(t) or [], _tables()[t]
        named = {int(x) for x in form.get(f"folded-{t}", "").split(",") if x.isdecimal()}
        left = set()
        for i in named:
            own = [f for f in fields if f != _DATED[t] or form.get(f"{prefix}-{i}-{f}") not in for_all]
            if i < len(rows) and not _leaves(form, prefix, i) and not _typed_over(form, prefix, i, own, rows[i]):
                left.add(i)
        if left:
            out[t] = left
    return out


def _typed_over(form: dict[str, str], prefix: str, i: int, fields: list[str], row: dict) -> bool:
    """Whether the form holds another value for any field of a row than the page first offered."""
    return any(_norm_compare_val(form[key]) != _norm_compare_val(row.get(f)) for f in fields if (key := f"{prefix}-{i}-{f}") in form)


def _each_row_its_own_date(record: dict, draft: dict[str, str]) -> bool:
    """Whether the paper holds vaccinations or procedures and nothing else, as a vaccine card does: each keeps the day the page
    prints for it (`HAPPENED`), so there is no row a single collection date could go on. A row typed in that takes one (`_DATED`)
    counts, and so does anything else read from the paper: a visit letter has a day of its own."""
    others = any(record.get(t) for t in ("lab_results", *OTHER_TABLES) if t not in HAPPENED)
    return any(record.get(t) for t in HAPPENED) and not others and not any(_added_rows(draft, t) for t in _DATED)


def _shown_candidate_dates(staging: dict, labs: list[dict], others: list[dict], draft: dict[str, str]) -> list[str]:
    """Candidate dates for the single-question prompt: hidden on reopened docs, multi-date tables and vaccine cards."""
    cands = [d for d in (staging.get("candidate_dates") or []) if isinstance(d, str) and is_iso_day(d)]
    if len(cands) < 2 or staging.get("status") == REOPENED or _each_row_its_own_date(staging["record"], draft):
        return []
    distinct = {r["values"].get("collected_at") for r in labs if r["values"].get("collected_at")}
    for g in others:
        if g["table"] == "measurements":
            distinct |= {r["values"].get("measured_at") for r in g["rows"] if r["values"].get("measured_at")}
    return cands if len(distinct) <= 1 else []


def apply_candidate_date(root: Path, profile: str, doc_id: str, form: dict[str, str], picked_date: str, now: str | None = None) -> None:
    """Apply one chosen candidate date to `doc_date` and every non-dropped dated row, saved as a draft."""
    staging = date_order.reread(_load_for(root, profile, doc_id, form), form.get("date_order"))
    picked = (picked_date or "").strip()
    allowed = set(staging.get("candidate_dates") or [])
    if not is_iso_day(picked) or picked not in allowed:
        raise UserError("pick one of the dates printed on this document")
    updated = dict(form)
    updated["doc_date"] = picked
    rec = staging["record"]
    for table, field in _DATED.items():
        prefix = _tables()[table][0]
        for i, row in enumerate(rec.get(table) or []):
            if form.get(f"{prefix}-{i}-drop") == "on":
                continue
            if table == "measurements" and (form.get(f"{prefix}-{i}-setting") or row.get("setting")) == "home":
                continue
            updated[f"{prefix}-{i}-{field}"] = picked
    updated |= {f"{ADDED['lab_results']}-{n}-collected_at": picked for n in _added_rows(form, "lab_results")}
    save_draft(root, profile, doc_id, updated, now=now)


def apply_date_order(root: Path, profile: str, doc_id: str, form: dict[str, str], order: str, now: str | None = None) -> None:
    """Read every date of the document month first or day first, as the person says, saved as a draft.

    A date they typed themselves stays; one they picked from the page's own list turns with the rest."""
    if order not in date_order.ORDERS:
        raise UserError("pick month first or day first")
    staging = date_order.reread(_load_for(root, profile, doc_id, form), form.get("date_order"))
    then = date_order.reread(staging, order)
    before, after = _prefilled(staging), _prefilled(then)
    offered, offers = set(staging.get("candidate_dates") or []), set(then.get("candidate_dates") or [])
    updated = dict(form)

    def turn(key: str, old, new, partial: bool = False) -> None:
        value = (resolve_date_form(form, key) if partial else form.get(key)) if key in form or f"{key}_partial" in form else old
        if (normalize_compact_date(value) or "") != (old or ""):
            if value not in offered or date_order.turned(value) not in offers:
                return
            new = date_order.turned(value)
        for k in (f"{key}_partial", f"{key}_was_partial"):
            updated.pop(k, None)
        updated[key] = new or ""

    if order != (date_order.of(staging) or {}).get("order"):
        turn("doc_date", before.get("doc_date"), after.get("doc_date"))
        for table, field in _DAY_FIELDS.items():
            for i, (old, new) in enumerate(zip(before.get(table) or [], after.get(table) or [], strict=True)):
                turn(f"{_tables()[table][0]}-{i}-{field}", old.get(field), new.get(field), field in _ANY_PARTIAL.get(table, ()))
        # An added row's date, when it is one the rows beside it were read with (`add_line` fills it in from them) or one of
        # the page's own list, as for the rows that were read.
        turns = {o.get("collected_at"): n.get("collected_at") for o, n in zip(before.get("lab_results") or [], after.get("lab_results") or [], strict=True)}
        for table, field in _DATED.items():
            for n, row in _added_rows(form, table).items():
                value = row.get(field) or ""
                new = turns.get(normalize_compact_date(value) or None) if table == "lab_results" else None
                if not new and value in offered and date_order.turned(value) in offers:
                    new = date_order.turned(value)
                if new:
                    updated[f"{ADDED[table]}-{n}-{field}"] = new
    save_draft(root, profile, doc_id, updated | {"date_order": order, "date_order_said": "on"}, now=now)


def said_only_the_order(root: Path, profile: str, doc_id: str, form: dict[str, str]) -> bool:
    """Whether a page posted by the date-order switch holds nothing else a person said: no draft, nothing typed, dropped,
    added or ticked. Only then may the document be read automatically in place of being reviewed (`date_settle.switch`)."""
    staging = _load_for(root, profile, doc_id, form)
    if staging.get("status") != "staged" or staging.get("review") or form.get("date_order") != (date_order.of(staging) or {}).get("order"):
        return False
    offered = _prefilled(staging) | {"authored_by": _author(root, doc_id, staging)}
    if any(f in form and _norm_compare_val(form[f]) != _norm_compare_val(offered.get(f)) for f in DOC_FIELDS):
        return False
    if any(_added_rows(form, t) for t in ADDED) or any(form.get(f"checked-{t}") == "on" for t in FOLDED):
        return False
    values = _form_values(form, staging["record"])
    return not any(
        _leaves(values, prefix, i) or values.get(f"{prefix}-{i}-{SAID}") or _typed_over(values, prefix, i, fields, row)
        for t, (prefix, fields) in _tables().items() for i, row in enumerate(offered.get(t) or []))


def _order_fields(staging: dict, form: dict[str, str], *, checked: bool) -> dict:
    """What the verified file says of the document's date order (`date_order.verified_fields`)."""
    asked = form.get("date_order")
    offered = _prefilled(date_order.reread(staging, asked))

    def final(table: str, i: int | None, field: str) -> str | None:
        if table == "record":
            return normalize_compact_date(form.get(field, offered.get(field)))
        rows, prefix = offered.get(table) or [], _tables()[table][0]
        if i is None or i >= len(rows) or _leaves(form, prefix, i):
            return None
        key = f"{prefix}-{i}-{field}"
        typed = key in form or f"{key}_partial" in form
        return normalize_compact_date(resolve_date_form(form, key) if typed else rows[i].get(field))

    return date_order.verified_fields(staging, asked, final, checked=checked, said=form.get("date_order_said") == "on")


def save_draft(root: Path, profile: str, doc_id: str, form: dict[str, str], now: str | None = None) -> None:
    staging = _load_for(root, profile, doc_id, form)
    staging["review"] = {
        "draft": _form_values(form, staging["record"]),
        "record": record_hash(staging["record"]), "saved_at": now or _now(),
    }
    path = staging_path(root, profile, doc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")


def _leaves(form: dict[str, str], prefix: str, i: int) -> bool:
    """Whether the form takes a row out of its table: dropped, or a condition moved to the ideas."""
    return form.get(f"{prefix}-{i}-drop") == "on" or (prefix == OTHER_TABLES["conditions"][0] and form.get(f"{prefix}-{i}-{SAID}") == AN_IDEA)
