"""Positive allergy skin tests, listed apart from the allergies (owner, 26 Dec 2026).

A positive skin test is a test result, never an allergy (`measurements.py`, `checks.check_skin_allergies`). The brief, the
large-print card and the Briefs page list the positive ones in a group of their own, `HEADING`: each allergen once, by
the name on its latest row, with that row's date.

Which rows (`is_positive`): a skin test's row that the paper, or whoever checked it, marked positive in words, as the whole
of its `value_text` or its `flag` ("positive", "pos" or a lone "+", in any case, after NFKC). Nothing is worked out:
a wheal or flare size, or a grade such as "2+", says nothing here, so a row with only those is left out. So are the
histamine and saline controls (`measurements.is_control`), and a row nobody has checked (its `trust` has a mark, as an
abnormal lab result's does on the brief); a row held for review isn't in the cache at all, and the brief already counts
it in its footer and its papers-waiting lines. For agents (`agents=True`) a document's withheld rows stay out too.

An allergen already on the allergy list the brief prints, by the same name (`allergen`), isn't listed again.

On the Briefs page the person answers each one (`allergy_log`): add it to the allergy list, keep it as a test result
only, or not sure yet. Only the first changes the list; the brief lists the group whatever the answer, less what is on
the list, so a doctor always sees the positive tests.
"""

from __future__ import annotations

import sqlite3
import unicodedata

from diagnoser import allergy_words, measurements
from diagnoser.trust import UNCHECKED

HEADING = "Positive skin tests, not confirmed allergies"
NO_DATE = "date not given"
_POSITIVE = frozenset({"positive", "pos", "+"})
_NEGATIVE = frozenset({"negative", "neg", "-"})


def _word(text) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold() if isinstance(text, str) else ""


def is_positive(row: dict) -> bool:
    """Whether a row is a skin test's, not a control, and marked positive in words by its `value_text` or `flag` alone."""
    if row.get("kind") != measurements.SKIN or measurements.is_control(row.get("kind"), row.get("name"), row.get("section")):
        return False
    said = {_word(row.get(k)) for k in ("value_text", "flag")}
    return bool(said & _POSITIVE) and not said & _NEGATIVE


def allergen(name) -> str:
    """One allergen's name, as compared: NFKC, case and spacing aside."""
    return _word(name)


def key(item: dict) -> str:
    """Names one line, as it stands, in an answer: a later positive test of the same allergen is a new line, asked again."""
    return allergy_words.key("skin_test", allergen(item["name"]), item["day"] or "")


def from_cache(conn: sqlite3.Connection, profile: str, agents: bool = False) -> list[dict]:
    """The profile's positive skin tests, one per allergen, by name: {"name", "day", "doc_ids", "key"}. `day` is "" when no
    row gives a date."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'measurements'").fetchone():
        return []
    rows = conn.execute(
        """SELECT m.kind, m.name, m.section, m.value_text, m.flag, m.trust, m.withheld, m.doc_id,
                  substr(COALESCE(NULLIF(m.measured_at, ''), d.doc_date, ''), 1, 10) AS day
           FROM measurements m JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
           WHERE p.token = ? AND m.kind = ? ORDER BY day, m.id""", (profile, measurements.SKIN)).fetchall()
    found: dict[str, dict] = {}
    for kind, name, section, value_text, flag, trust, withheld, doc_id, day in rows:
        row = {"kind": kind, "name": name, "section": section, "value_text": value_text, "flag": flag}
        if trust in UNCHECKED or (agents and withheld) or not is_positive(row) or not allergen(name):
            continue
        item = found.setdefault(allergen(name), {"name": name, "day": "", "doc_ids": []})
        if (day or "") >= item["day"]:  # the latest row names it
            item["name"], item["day"] = " ".join(name.split()), day or ""
        if doc_id not in item["doc_ids"]:
            item["doc_ids"].append(doc_id)
    out = sorted(found.values(), key=lambda i: allergen(i["name"]))
    return [i | {"key": key(i)} for i in out]


def not_listed(items: list[dict], listed) -> list[dict]:
    """The items whose allergen isn't one of the names `listed` (the allergy list as it prints)."""
    names = {allergen(n) for n in listed}
    return [i for i in items if allergen(i["name"]) not in names]
