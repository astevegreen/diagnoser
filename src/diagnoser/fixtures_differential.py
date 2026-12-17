"""A synthetic differential for `serve --fixtures`: a PubMed search and a recorded run on the demo issue.

Every value is invented: two made-up hypotheses on the demo's fictional body part, and paper IDs above any that
PubMed has issued (`PMIDS`), with made-up titles. The run goes through the checks `record-differential` makes
(`differential_record.make_run`), on a fixed day, so the demo can't hold a run the real command would refuse. Only
the gates are left out: the demo's medication list is never confirmed, and the Medications page shows that. The
search goes through `literature.search` with a stand-in client (`DemoPubMed`), so nothing goes online.
`demo_fixtures` writes both once the cache is built, then builds it again.
"""

from __future__ import annotations

from datetime import datetime, timezone

from diagnoser import differential_record, evidence, literature, trends
from diagnoser.fixtures_tracking import ISSUE, ITEM, ITEM_LONG

DAY = "2026-11-30"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
LABEL = "Zindle overuse strain"
OTHER_LABEL = "Zindle stress fracture"
MACHINE = "desktop"
# PubMed's IDs are still far below 99 million, so none of these names a real paper.
PAPERS = {
    "99000001": {"title": "Synthetic cohort: zindle strain in weekly runners", "journal": "Journal of Invented Findings", "year": "2024"},
    "99000002": {"title": "Synthetic review: reading zindle X-rays", "journal": "Made-up Imaging Letters", "year": "2023"},
    "99000003": {"title": "Synthetic trial: rest weeks after zindle pain", "journal": "Journal of Invented Findings", "year": "2025"},
}
PMIDS = list(PAPERS)


class DemoPubMed:
    """Answers every search with the made-up papers above; nothing goes online."""

    def search(self, term: str) -> dict:
        return {"count": len(PMIDS), "pmids": list(PMIDS)}

    def summaries(self, pmids: list[str]) -> dict[str, dict]:
        return {p: PAPERS[p] for p in pmids if p in PAPERS}


def demo_output(context_hash: str) -> dict:
    """What a differential would submit for the demo issue: every medication reviewed, each hypothesis with evidence
    for and against it, one paper cited from the search."""
    filtering = "Label sections were filtered; this one wasn't in the cache, so it wasn't read."
    return {
        "context_hash": context_hash, "as_of": DAY, "model": "demo-model", "prompt_version": "demo-1",
        "regimen_review": [
            {"item_id": ITEM, "considered_as_cause": False, "cites": ["regimen_periods/1"], "filtering_note": filtering,
             "why": "Synthetic: started in the month the pain began, and stopped since."},
            {"item_id": ITEM_LONG, "considered_as_cause": False, "cites": ["regimen_periods/2"], "filtering_note": filtering,
             "why": "Synthetic: taken since before the pain began, at the same dose."},
        ],
        "hypotheses": [
            {"label": LABEL, "rationale": "Synthetic: the pain eased over weeks of steady running.",
             "confirm_or_refute_by": "Synthetic: a rest week, with check-ins before and after.",
             "evidence": [
                 {"direction": "for", "kind": "symptom", "ref": "issue_checkins/1", "note": "Synthetic: the first check-in, the worst."},
                 {"direction": "for", "kind": "wearable", "ref": "garmin_weekly/2026-W37:running"},
                 {"direction": "for", "kind": "literature", "pmid": PMIDS[0]},
                 {"direction": "against", "kind": "symptom", "ref": "issue_checkins/10", "note": "Synthetic: the newest check-in, much milder."},
             ]},
            {"label": OTHER_LABEL, "rationale": "Synthetic: pain in one place, during weeks of running.",
             "confirm_or_refute_by": "Synthetic: a second X-ray if the pain comes back.",
             "evidence": [
                 {"direction": "for", "kind": "wearable", "ref": "garmin_weekly/2026-W37:running"},
                 {"direction": "against", "kind": "imaging", "ref": "imaging_studies/1", "note": "Synthetic: the X-ray found no fracture."},
                 {"direction": "against", "kind": "literature", "pmid": PMIDS[1]},
             ]},
        ],
    }


def write_demo_differential(fx) -> str:
    """Record the search and the run on the demo issue, as of `DAY`; returns the run_id. Needs the cache built."""
    conn = trends.open_cache(fx.ctx.cache_db)
    conn.row_factory = None
    try:
        pid, token = evidence.find_issue(conn, ISSUE)
        bundle = evidence.build(conn, fx.data_root, pid, token, ISSUE, DAY)
        parts = literature.terms(bundle, LABEL, ingredients=["ibuprofen"], root=fx.data_root)
        literature.search(fx.data_root, token, ISSUE, bundle, parts, MACHINE, DemoPubMed(), today=DAY)
        run = differential_record.make_run(conn, fx.data_root, pid, token, ISSUE, demo_output(bundle["context_hash"]), NOW)
    finally:
        conn.close()
    differential_record.write_run(fx.data_root, run)
    return run["run_id"]
