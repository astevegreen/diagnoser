"""The counts a verify or a correction leaves in the log: the edits, and the errors no check had marked. Never the values.

Split from review.py, which re-exports those that something uses."""

from __future__ import annotations

from diagnoser.checks import is_number, signed_number
from diagnoser.dates import date_precision, normalize_compact_date
from diagnoser.records import HAPPENED
from diagnoser.review_files import _norm_compare_val
from diagnoser.review_words import _DATE, _DATED, _DAY_FIELDS, LAB_FIELDS, OTHER_TABLES, _real_date, _tables, _WHEN


def _date_refused(table: str, value) -> bool:
    """Whether verify would refuse this date, so the screen marks it first: "14/03/2025" left as printed, 30 February."""
    text = normalize_compact_date(value) if isinstance(value, str) else None
    if table in HAPPENED:
        return bool(text) and not date_precision(text)
    pattern = _WHEN if table in _DATED else _DATE
    return bool(text) and not (pattern.fullmatch(text) and _real_date(text))


def _is_numeric_row(table: str, row: dict) -> bool:
    if row.get("value_num") is not None:
        return True
    raw = row.get("value_raw")
    if table == "lab_results":
        return is_number(raw)
    return signed_number(raw) is not None


def _row_place(row: dict) -> tuple[int | None, int | None]:
    return row.get("page"), row.get("line")


def _row_identity_key(table: str, row: dict) -> tuple[str, ...]:
    if table == "lab_results":
        return (_norm_compare_val(row.get("analyte_raw")).casefold(),)
    return (
        _norm_compare_val(row.get("name")).casefold(),
        _norm_compare_val(row.get("site")).casefold(),
        _norm_compare_val(row.get("section")).casefold(),
    )


def silent_error_counts(before: dict, after: dict, checks: list[dict], skipped: dict[str, set[int]] | None = None) -> dict[str, int]:
    """Content-matched forward-only silent-error counts for `document_verified`: counts only, never values.

    Evaluates numeric `lab_results` and `measurements` rows:
    - `unchecked_rows`: staged numeric rows with no reading check (ignoring `out_of_range` alone) and a valid date.
    - `unchecked_edits`: those unchecked numeric rows that were changed, dropped, or re-dated.
    - `rows_added`: verified rows that matched no staged row (neither exactly nor as an in-place edit).
    - `skipped_rows`: the rows folded away and not ticked as checked (`skipped`), which are in none of the others: an
      error there would have gone uncounted. Its presence marks a count that allows for them.
    """
    skipped = skipped or {}
    flagged: set[tuple[str, int]] = set()
    for c in checks:
        if not isinstance(c, dict) or c.get("kind") == "out_of_range":
            continue
        if "table" in c and "index" in c:
            try:
                flagged.add((str(c["table"]), int(c["index"])))
            except (TypeError, ValueError):
                continue

    unchecked_rows = 0
    unchecked_edits = 0
    rows_added = 0

    for table, fields in (("lab_results", LAB_FIELDS), ("measurements", OTHER_TABLES["measurements"][2])):
        date_field = _DAY_FIELDS[table]
        staged = list(before.get(table) or [])
        verified = list(after.get(table) or [])

        def _vec(r: dict) -> tuple[str, ...]:
            return tuple(_norm_compare_val(r.get(f), is_date=(f == date_field)) for f in fields)  # noqa: B023 - called before the loop moves on

        s_vecs = [_vec(r) for r in staged]
        v_vecs = [_vec(r) for r in verified]
        s_places = [_row_place(r) for r in staged]
        v_places = [_row_place(r) for r in verified]

        exact_s: set[int] = set()
        exact_v: set[int] = set()
        # Pass 1: exact content match, order-independent, preferring the same (page, line).
        for i, sv in enumerate(s_vecs):
            same = [j for j, vv in enumerate(v_vecs) if j not in exact_v and vv == sv]
            if not same:
                continue
            pick = next((j for j in same if v_places[j] == s_places[i]), same[0])
            exact_s.add(i)
            exact_v.add(pick)

        # Pass 2: match modified-in-place rows on remaining unmatched indices.
        rem_s = [i for i in range(len(staged)) if i not in exact_s]
        rem_v = [j for j in range(len(verified)) if j not in exact_v]
        edited_v: set[int] = set()
        pairs: list[tuple[int, int, int, int]] = []
        s_ids = [_row_identity_key(table, r) for r in staged]
        v_ids = [_row_identity_key(table, r) for r in verified]
        for i in rem_s:
            for j in rem_v:
                same_id = s_ids[i] == v_ids[j] and any(s_ids[i])
                same_pl = s_places[i] == v_places[j]
                same_val = _norm_compare_val(staged[i].get("value_raw")) == _norm_compare_val(verified[j].get("value_raw"))
                if same_id and same_pl:
                    tier = 0
                elif same_id:
                    tier = 1
                elif same_pl and same_val and same_val != "":
                    tier = 2
                else:
                    continue
                score = sum(1 for a, b in zip(s_vecs[i], v_vecs[j], strict=False) if a == b)
                pairs.append((tier, -score, i, j))
        pairs.sort()
        matched_s: set[int] = set()
        for _tier, _neg, i, j in pairs:
            if i in matched_s or j in edited_v:
                continue
            matched_s.add(i)
            edited_v.add(j)

        for i, r in enumerate(staged):
            if i in skipped.get(table, ()):
                continue
            is_checked = (table, i) in flagged or _date_refused(table, r.get(date_field))
            if _is_numeric_row(table, r) and not is_checked:
                unchecked_rows += 1
                if i not in exact_s:
                    unchecked_edits += 1
        rows_added += len(verified) - len(exact_v) - len(edited_v)

    return {
        "unchecked_rows": unchecked_rows,
        "unchecked_edits": unchecked_edits,
        "rows_added": rows_added,
        "skipped_rows": sum(len(rows) for rows in skipped.values()),
    }


def _edits(before: dict, after: dict) -> int:
    """How many fields the owner changed, plus the rows dropped, in every table: a count, never the values.

    A dropped row shifts the rows after it, so this counts differences, not an exact list of edits.
    """
    n = 0
    for table, (_prefix, fields) in _tables().items():
        a, b = before.get(table, []), after.get(table, [])
        n += abs(len(a) - len(b))
        for x, y in zip(a, b, strict=False):
            n += sum(1 for f in fields if str(x.get(f) or "") != str(y.get(f) or ""))
    return n
