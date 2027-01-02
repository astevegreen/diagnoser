"""What the person already decided about a condition or an allergy on another paper, which settles a check on this one.

Split from review.py, which re-exports those that something uses."""

from __future__ import annotations

import json
import re
from pathlib import Path

from diagnoser import date_order, ideas
from diagnoser.layout import DOC_ID, is_junk
from diagnoser.review_words import AN_IDEA, DIAGNOSED, _fact_key


def known_fact_decisions(root: Path, profile: str, *, exclude_doc: str | None = None) -> tuple[dict[str, str], dict[str, str]]:
    """The conditions and allergies a doubt was raised about and a person settled, for one profile (ask once per fact).

    A row counts only when the question was put on the document and answered there (`trust.ANSWERED`): one that was read
    in, imported, or verified with no doubt on it settles nothing, so a later document that doubts it is still flagged.

    Returns `(conditions_map, allergies_map)`:
    - `conditions_map`: normalized label -> `DIAGNOSED` or `AN_IDEA` (`DIAGNOSED` wins over older `AN_IDEA`).
    - `allergies_map`: normalized substance -> `""` (stated) or `ideas.SUSPECTED` (stated wins over suspected).
    """
    from diagnoser import rowdrop, trust

    conds: dict[str, str] = {}
    allergies: dict[str, str] = {}
    vdir = root / "verified" / profile
    if not vdir.is_dir():
        return conds, allergies
    records: list[tuple[str, str, dict]] = []
    for path in vdir.iterdir():
        if not path.is_file() or path.suffix != ".json" or is_junk(path.name) or not re.fullmatch(DOC_ID, path.stem):
            continue
        if path.stem == exclude_doc:
            continue
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("verified_at") and rec.get(trust.ANSWERED):
            records.append((str(rec["verified_at"]), path.stem, rec))
    records.sort(key=lambda item: (item[0], item[1]))
    for _at, d_id, rec in records:
        gone = rowdrop.dropped(root, profile, d_id)
        asked = {t: trust.listed_rows(rec, trust.ANSWERED, t) - gone.get(t, set()) for t in ("conditions", "ideas", "allergies")}
        for i, row in enumerate(rec.get("conditions") or []):
            if i not in asked["conditions"] or not isinstance(row, dict):
                continue
            key = _fact_key(row.get("label"))
            if key:
                conds[key] = DIAGNOSED
        for i, row in enumerate(rec.get("ideas") or []):
            if i not in asked["ideas"] or not isinstance(row, dict) or row.get("kind") != ideas.CAUSE:
                continue
            key = _fact_key(row.get("label"))
            if key:
                conds.setdefault(key, AN_IDEA)
        for i, row in enumerate(rec.get("allergies") or []):
            if i not in asked["allergies"] or not isinstance(row, dict):
                continue
            key = _fact_key(row.get("substance"))
            if not key:
                continue
            if row.get("certainty") == ideas.SUSPECTED:
                allergies.setdefault(key, ideas.SUSPECTED)
            else:
                allergies[key] = ""
    return conds, allergies


def _fact_settled_check(check: dict, rec: dict, known_conds: dict[str, str], known_allergies: dict[str, str]) -> bool:
    """Whether a single condition/allergy doubt or author check is already settled by an earlier verified document."""
    try:
        table, idx, kind = str(check.get("table")), int(check["index"]), check.get("kind")
    except (KeyError, TypeError, ValueError):
        return False
    rows = rec.get(table) or []
    if not (0 <= idx < len(rows)) or not isinstance(rows[idx], dict):
        return False
    if table == "conditions" and kind in (ideas.WHO_DIAGNOSED, ideas.CONDITION_DOUBT):
        return _fact_key(rows[idx].get("label")) in known_conds
    if table == "allergies" and kind == ideas.ALLERGY_DOUBT:
        return _fact_key(rows[idx].get("substance")) in known_allergies
    return False


def _order_unsure(staging: dict, doubt: str | None, said: bool) -> bool:
    """Whether nothing settles if this document's dates are month first or day first. `said` is the person's own answer."""
    return not said and bool(
        doubt or (date_order.of(staging) or {}).get("hold") or any(c.get("kind") == date_order.UNSURE for c in staging.get("checks") or []))
