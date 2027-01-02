"""What the Set ranges page and the counts on Records & setup both read: the people, whom a draft fits, and the draws
that need a fasting mark."""

from __future__ import annotations

import sqlite3
import tomllib
from pathlib import Path

from diagnoser import range_drafts
from diagnoser import set_ranges as sr


def _people(root: Path) -> list[dict]:
    """profiles.toml's profiles: token, display name and `sex` as the verdicts read it (None: not set)."""
    try:
        data = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8"))
        entries = sorted((data.get("profiles") or {}).items())
    except (OSError, ValueError, AttributeError):  # Setup says what is wrong with the file
        return []
    return [{"token": t, "name": str(e.get("display_name") or t) if isinstance(e, dict) else t,
             "sex": sr.sex_of(e) if isinstance(e, dict) else None} for t, e in entries]


def _fits(draft: range_drafts.Draft, sex: str | None) -> bool:
    """Whether the accept form pre-ticks a profile: the draft's sex condition fits the profile's sex (PLAN 9a.2).
    A sex-specific draft is not pre-ticked for a profile whose sex isn't set; the owner can still tick it."""
    if draft.sex is not None:
        return sex == draft.sex
    female_only = any(getattr(draft, k) is not None for k in sr.FEMALE_ONLY)
    return not (female_only and sex == "male")


def fasting_draws(conn: sqlite3.Connection | None, token: str, decided: sr.Decisions) -> list[dict]:
    """The draws (a document's results of one day) that need a fasting mark: those holding a test for which the
    profile accepted a range with a fasting condition, unless its code itself says fasting. Draws already marked stay listed, so a mark can be changed
    or cleared. Newest first."""
    need = sorted({r["loinc"] for r in decided.ranges.values() if r["conditions"]["fasting"] is not None}
                  - sr.FASTING_LOINCS)  # a code that itself says fasting needs no mark
    draws: dict[tuple[str, str], dict] = {}
    if conn is not None and need:
        rows = conn.execute(
            f"""SELECT l.doc_id, l.collected_at, d.doc_date, l.analyte_raw
                FROM lab_results l JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
                WHERE p.token = ? AND l.duplicate_of IS NULL AND l.loinc IN ({', '.join('?' * len(need))})""",
            (token, *need),
        )
        for doc_id, collected_at, doc_date, name in rows:
            day = sr.draw_day(collected_at, doc_date)
            if day is not None:  # an undated reading is judged against the printed range: nothing to mark
                draws.setdefault((doc_id, day), {"doc_id": doc_id, "day": day, "tests": set()})["tests"].add(name)
    for doc_id, day in decided.fasting:
        draws.setdefault((doc_id, day), {"doc_id": doc_id, "day": day, "tests": set()})
    out = []
    for key, draw in sorted(draws.items(), key=lambda kv: (kv[0][1], kv[0][0]), reverse=True):
        out.append(draw | {"tests": sorted(draw["tests"]), "mark": decided.fasting.get(key)})
    return out
