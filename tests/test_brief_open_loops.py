"""The brief's open loops name a later report that may answer them (owner, 21 Dec 2026). Synthetic records only."""

from __future__ import annotations

import json

import pytest

from diagnoser import brief, brief_agent, events, panel_drafts, panels
from diagnoser.errors import UserError
from diagnoser.rebuild import run_rebuild

TODAY = "2026-11-30"
NOTE, REPORT, OTHER = "e0000000000000a1", "e0000000000000a2", "e0000000000000b1"
LIPID = panel_drafts.accepted(next(d for d in panel_drafts.DRAFTS if d.panel_id == "pd-lipid"))


def _doc(fx, doc_id, day, profile="pa", **lists):
    folder = fx.data_root / "verified" / profile
    folder.mkdir(parents=True, exist_ok=True)
    doc = {"doc_id": doc_id, "source_kind": "digital", "doc_type": "lab_report", "doc_date": day, "pages": 1, "revision": 1,
           "machine": "desktop", "verified_at": "2025-05-02T12:00:00Z", **lists}
    (folder / f"{doc_id}.json").write_text(json.dumps(doc) + "\n", encoding="utf-8")


def _lab(name, loinc=None):
    return {"page": 1, "collected_at": "2025-08-01", "analyte_raw": name, "value_raw": "5", "value_num": 5.0, "unit_raw": "mg/dL",
            **({"loinc": loinc} if loinc else {})}


def _ask(fx, *texts, results=(), day="2025-08-01"):
    _doc(fx, NOTE, "2025-05-01", follow_ups=[{"page": 1, "text": t} for t in texts])
    _doc(fx, REPORT, day, lab_results=list(results))
    _doc(fx, OTHER, "2025-07-01", "pb", lab_results=[_lab("Triglycerides", "2571-8")])  # another person's report


def _answers(fx):
    made = brief.current(fx.data_root, fx.ctx.cache_db, "pa", TODAY)
    return made, {r["text"]: r.get("answer") for r in made["sections"]["open_loops"]["rows"] if r["doc_id"] == NOTE}


def test_a_panels_count_and_the_reports_date_print_beside_the_loop(fx):
    _ask(fx, "Repeat the lipid panel.", "Bring the old letters.", results=[_lab("LDL", "13457-7")])
    run_rebuild(fx.ctx, fx.cfg)
    assert _answers(fx)[1] == {"Repeat the lipid panel.": None, "Bring the old letters.": None}  # a draft does nothing
    panels.accept(fx.data_root, ["pa", "pb"], "desktop", LIPID)
    run_rebuild(fx.ctx, fx.cfg)
    made, got = _answers(fx)
    assert got == {"Repeat the lipid panel.": {"doc_id": REPORT, "doc_date": "2025-08-01", "holds": "lipid panel: 1 of 4 tests", "checked": True},
                   "Bring the old letters.": None}
    html = brief.render_html(made)
    assert "Repeat the lipid panel.<br><small>A later report may answer this: 2025-08-01 (lipid panel: 1 of 4 tests)</small>" in html
    assert "Bring the old letters.</td>" in html


def test_a_plain_test_name_gets_the_line_with_no_panel_accepted(fx):
    _ask(fx, "Recheck ferritin.", results=[_lab("Ferritin", "2276-4")])
    run_rebuild(fx.ctx, fx.cfg)
    assert "A later report may answer this: 2025-08-01 (1 result)" in brief.render_html(_answers(fx)[0])


def test_a_report_with_nothing_coded_is_never_said_to_answer(fx):
    _ask(fx, "Repeat the lipid panel.", results=[_lab("Synthetic analyte")])
    panels.accept(fx.data_root, ["pa", "pb"], "desktop", LIPID)
    run_rebuild(fx.ctx, fx.cfg)
    html = brief.render_html(_answers(fx)[0])
    assert "couldn't be checked for this: 2025-08-01 (lipid panel: some results have no code yet)" in html.replace("&#39;", "'")
    assert "may answer this" not in html and "0 of 4" not in html


def test_a_panel_decision_the_cache_lacks_stops_the_brief_for_both_people(fx):
    run_rebuild(fx.ctx, fx.cfg)
    panels.accept(fx.data_root, ["pa", "pb"], "desktop", LIPID)  # written in pa's log
    for profile in ("pa", "pb"):
        with pytest.raises(UserError, match="every panel decision"):
            brief.current(fx.data_root, fx.ctx.cache_db, profile, TODAY)


def test_brief_show_gives_agents_the_scrubbed_line_and_no_file_name(fx):
    _ask(fx, "Repeat the lipid panel.", results=[_lab("LDL", "13457-7")])
    panels.accept(fx.data_root, ["pa", "pb"], "desktop", LIPID)
    run_rebuild(fx.ctx, fx.cfg)
    shown = brief_agent.show(fx.data_root, fx.ctx.cache_db, "pa", today=TODAY)
    shown = json.loads(shown) if isinstance(shown, str) else shown
    row = next(r for r in shown["sections"]["open_loops"]["rows"] if r["doc_id"] == NOTE)
    assert set(row["answer"]) == {"doc_id", "doc_date", "holds", "checked"} and OTHER not in json.dumps(shown)
    assert events.read(fx.data_root, ("follow_up_closed",)) == []  # nothing closed it
