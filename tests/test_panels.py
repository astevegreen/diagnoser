"""Panel names (owner, 21 Dec 2026): the drafts, the owner's decisions, and how much of a panel a report holds.

Synthetic documents only. The drafted panels are the repo's own; what each holds is checked against its shape and its
codes, never against anyone's records."""

from __future__ import annotations

import dataclasses
import json
import re
import sqlite3

import pytest

from diagnoser import events, followups, normalize, panel_drafts, panels, query, rebuild
from diagnoser.cli import build_parser
from diagnoser.errors import UserError
from diagnoser.records import SCHEMA as RECORDS_SCHEMA

BY_ID = {d.panel_id: d for d in panel_drafts.DRAFTS}
CHOL, HDL, TRIG, LDL, LDL_DIRECT = "2093-3", "2085-9", "2571-8", "13457-7", "18262-6"
NOTE = "a000000000000001"
ASK = "Repeat the lipid panel."
# Every code a draft may use, as the source research verified it: a code added to a draft is looked up, then added here.
KNOWN_CODES = frozenset("""
2093-3 2571-8 3043-7 12951-0 2085-9 13457-7 96259-7 39469-2 18262-6 2089-1 13458-5 2091-7 43396-1 9830-1 32309-7 11054-4
6690-2 26464-8 789-8 26453-1 718-7 20509-6 4544-3 20570-8 787-2 30428-7 785-6 28539-5 786-4 28540-3 788-0 30385-9 21000-5
777-3 26515-7 32623-1 770-8 26511-6 751-8 26499-4 753-4 736-9 26478-8 731-0 26474-7 732-8 5905-5 26485-3 742-7 26484-6
713-8 26450-7 711-2 26449-9 706-2 30180-4 704-7 26444-0 71695-1 38518-7 53115-2 51584-1 58413-6 771-6
2345-7 2339-0 1558-6 3094-0 6299-2 2160-0 38483-4 2951-2 2947-0 2823-3 6298-4 2075-0 2069-3 2028-9 1963-8 20565-8
17861-6 49765-1 3097-3 44734-2 33037-3 1863-0 98979-8 62238-1 33914-3 48642-3 48643-1 98980-6 69405-9 77147-7 50044-7
70969-1 88293-6 88294-4 2885-2 1751-7 61151-7 61152-5 1975-2 42719-5 6768-6 1920-8 30239-8 88112-8 1742-6 1743-4 1744-2
10834-0 2336-6 1759-0 1968-7 15152-2 29760-6 1971-1 2324-2 3016-3 11580-8 11579-0 3024-7 3026-2 3051-0 3053-6 3050-2 32215-6
""".split())


# ---- the drafts -------------------------------------------------------------------------------------------------


def test_the_seven_panels_are_drafted():
    assert set(BY_ID) == {"pd-lipid", "pd-cbc", "pd-cbc-differential", "pd-basic-metabolic", "pd-comprehensive-metabolic", "pd-liver", "pd-thyroid"}
    assert len(BY_ID) == len(panel_drafts.DRAFTS)


@pytest.mark.parametrize("draft", panel_drafts.DRAFTS, ids=lambda d: d.panel_id)
def test_every_draft_has_its_source_and_known_codes(draft):
    assert draft.sources and draft.note
    for s in draft.sources:
        assert re.fullmatch(r"https?://\S+", s.url) and s.body and s.document and 1990 < s.year <= 2026 and s.lists
    for t in draft.tests:
        assert set(t.codes) <= KNOWN_CODES and all(normalize.loinc_ok(c) for c in t.codes), t.key
    panels.check(panel_drafts.accepted(draft))  # what accepting it writes


def test_a_test_is_the_same_in_every_panel_that_holds_it():
    seen: dict[str, panel_drafts.Test] = {}
    for d in panel_drafts.DRAFTS:
        for t in d.tests:
            assert seen.setdefault(t.key, t) == t


def test_the_drafts_say_where_sources_differ_and_mark_ambiguous_names():
    assert "LDL" in BY_ID["pd-lipid"].note and "direct bilirubin" in BY_ID["pd-liver"].note and "No source fixes" in BY_ID["pd-thyroid"].note
    names = {(d.panel_id, n.text): n for d in panel_drafts.DRAFTS for n in d.names}
    assert names["pd-basic-metabolic", "chem 7"].ambiguous and names["pd-liver", "LFT"].ambiguous
    for (_pid, text), n in names.items():
        assert n.sourced or not n.on, text  # a name no source uses waits for the owner's tick


@pytest.mark.parametrize("change", [{"url": "ftp://example.org"}, {"year": 0}, {"body": ""}])
def test_a_source_needs_a_web_address_a_year_and_a_body(change):
    with pytest.raises(ValueError, match="a source needs"):
        dataclasses.replace(BY_ID["pd-lipid"].sources[0], **change)


# ---- counting ---------------------------------------------------------------------------------------------------


def lipid(**kw) -> dict:
    return panel_drafts.accepted(BY_ID["pd-lipid"], **kw)


def text(panel, *results) -> str:
    return panels.count_text(panels.count(panel, [(*r, None)[:3] if len(r) == 2 else r for r in results]))


def test_counted_by_code():
    assert text(lipid(), (CHOL, "x"), (HDL, "x"), (TRIG, "x"), (LDL, "x")) == "lipid panel: 4 of 4 tests"
    assert text(lipid(), (LDL, "LDL")) == "lipid panel: 1 of 4 tests"


def test_counted_by_printed_name_when_there_is_no_code():
    assert text(lipid(), (None, "Cholesterol, Total"), ("", "HDL CHOLESTEROL"), (TRIG, "x")) == "lipid panel: 3 of 4 tests"


def test_a_repeated_test_and_another_of_its_codes_count_once():
    assert text(lipid(), (LDL, "LDL"), (LDL, "LDL"), (LDL_DIRECT, "Direct LDL"), (None, "LDL")) == "lipid panel: 1 of 4 tests"


def test_an_alternative_code_counts():
    assert text(lipid(), (LDL_DIRECT, "x"), (CHOL, "x")) == "lipid panel: 2 of 4 tests"


def test_results_nothing_can_place_never_give_a_plain_none():
    assert text(lipid(), (None, "Synthetic analyte")) == "lipid panel: some results have no code yet"
    assert text(lipid(), (LDL, "x"), (None, "Synthetic analyte")) == "lipid panel: 1 of 4 tests; some results have no code yet"
    full = [(c, "x") for c in (CHOL, HDL, TRIG, LDL)]
    assert text(lipid(), *full, (None, "Synthetic analyte")) == "lipid panel: 4 of 4 tests"  # nothing is missing


def test_a_result_with_another_code_isnt_counted_by_its_name():
    assert panels.count(lipid(), [("3016-3", "LDL", None)])["held"] == 0


def test_a_urine_result_with_no_code_isnt_a_blood_test():
    bmp = panel_drafts.accepted(BY_ID["pd-basic-metabolic"])
    c = panels.count(bmp, [(None, "Glucose", "Urine"), (None, "Creatinine", "urine, random")])
    assert (c["held"], c["not_coded"]) == (0, False)
    assert panels.count(bmp, [(None, "Glucose", "Serum")])["held"] == 1


@pytest.mark.parametrize("specimen", ["Semen", "Ejaculate", "Seminal fluid", "SMN", "Sem"])
def test_a_semen_result_with_no_code_isnt_a_blood_count(specimen):
    c = panels.count(panel_drafts.accepted(BY_ID["pd-cbc"]), [(None, "WBC", specimen)])
    assert (c["held"], c["not_coded"]) == (0, False)


def test_the_differential_is_never_missing():
    cbc = panel_drafts.accepted(BY_ID["pd-cbc-differential"])
    core = [(t["codes"][0], "x") for t in cbc["tests"] if not t["conditional"]]
    assert text(cbc, *core) == "CBC with differential: 9 of 9 tests, no differential"
    assert text(cbc, *core, ("770-8", "Neutrophils")) == "CBC with differential: 9 of 9 tests, with a differential"
    assert text(cbc, ("770-8", "Neutrophils")) == "CBC with differential: 0 of 9 tests, with a differential"


# ---- the names --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("follow_up", "found"), [
    ("Repeat the lipid panel in six months.", ["pd-lipid"]), ("LIPID PANELS yearly", ["pd-lipid"]), ("lipid-panel", ["pd-lipid"]),
    ("Recheck LFTs", ["pd-liver"]), ("Basic metabolic panel", ["pd-basic-metabolic"]), ("CMP and TSH", ["pd-comprehensive-metabolic"]),
    ("CBC", ["pd-cbc"]), ("CBC with differential", ["pd-cbc-differential"]), ("CBC today, CBC with differential in May", ["pd-cbc", "pd-cbc-differential"]),
    ("Comprehensive metabolic panel", ["pd-comprehensive-metabolic"]), ("lipid panelling", []), ("differential diagnosis", []), ("chem 7", []), (None, []),
])
def test_a_follow_up_names_the_panel_of_the_longest_name(follow_up, found):
    everything = [panel_drafts.accepted(d) for d in panel_drafts.DRAFTS]
    assert [p["panel_id"] for p in panels.named(follow_up, everything)] == found


def test_a_loose_name_never_takes_over_a_panel_that_isnt_accepted():
    basic = panel_drafts.accepted(BY_ID["pd-basic-metabolic"], names=["metabolic panel"])
    assert panels.named("Repeat the metabolic panel", [basic]) == [basic]
    assert panels.named("Repeat the comprehensive metabolic panel", [basic]) == []


# ---- the decisions ----------------------------------------------------------------------------------------------


def test_a_decision_is_shared_and_the_latest_wins(fx):
    root, both = fx.data_root, ["pa", "pb"]
    assert panels.decisions_now(root, both).accepted == {}
    panels.accept(root, both, "desktop", lipid(), "2026-01-01T09:00:00Z")
    assert [who for who, _ in events.read(root, panels.KINDS)] == ["pa"]  # written once
    panels.accept(root, both, "laptop", lipid(tests=["hdl", "ldl"]), "2026-01-02T09:00:00Z")
    held = panels.decisions_now(root, both).accepted["pd-lipid"]
    assert [t["key"] for t in held["tests"]] == ["hdl", "ldl"] and held["changed"] and held["accepted_at"] == "2026-01-02T09:00:00Z"
    panels.withdraw(root, both, "desktop", "pd-lipid", "2026-01-03T09:00:00Z")
    assert panels.decisions_now(root, both).accepted == {}
    with pytest.raises(UserError, match="isn't accepted"):
        panels.withdraw(root, both, "desktop", "pd-lipid")
    panels.accept(root, both, "desktop", lipid(), "2026-01-04T09:00:00Z")
    panels.decline(root, both, "desktop", BY_ID["pd-lipid"], "2026-01-05T09:00:00Z")
    d = panels.decisions_now(root, both)
    assert not d.accepted and set(d.declined) == {"pd-lipid"}


@pytest.mark.parametrize("change", [
    {"tests": []}, {"names": []}, {"names": ["-"]}, {"sources": []}, {"panel_id": "lipid"}, {"draft_hash": "x"}, {"tests": [{"key": "ldl"}]},
    {"tests": "ldl"}, {"changed": None}, {"conditional_word": "extra"},
])
def test_a_panel_that_doesnt_fit_is_refused_and_a_hand_edited_event_left_out(fx, change):
    bad = lipid() | change
    with pytest.raises(UserError):
        panels.accept(fx.data_root, ["pa"], "desktop", bad)
    assert events.read(fx.data_root, panels.KINDS) == []
    d = panels.replay([{"kind": panels.ACCEPTED, "ts": "2026-01-01T09:00:00Z", **bad}])
    assert (d.accepted, d.skipped) == ({}, 1)


def test_the_accepted_copy_stays_when_the_draft_changes(fx, monkeypatch):
    panels.accept(fx.data_root, ["pa"], "desktop", lipid())
    d = BY_ID["pd-lipid"]
    monkeypatch.setattr(panel_drafts, "DRAFTS", (dataclasses.replace(d, tests=d.tests[:1], note="Another note."),))
    held = panels.decisions_now(fx.data_root, ["pa"]).accepted["pd-lipid"]
    assert len(held["tests"]) == 4 and held["draft_hash"] != panel_drafts.draft_hash(panel_drafts.DRAFTS[0])


def test_rebuild_keeps_the_decision_and_stays_deterministic(fx):
    panels.accept(fx.data_root, ["pa", "pb"], "desktop", lipid())
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    first = rebuild.dump_hash(fx.ctx.cache_db)
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    assert rebuild.dump_hash(fx.ctx.cache_db) == first
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        assert [p["panel_id"] for p in panels.from_cache(conn)] == ["pd-lipid"] and not panels.stale(conn, fx.data_root)
        panels.withdraw(fx.data_root, ["pa", "pb"], "desktop", "pd-lipid")
        assert panels.stale(conn, fx.data_root)
    finally:
        conn.close()


def test_no_command_accepts_a_panel():
    assert "panel" not in build_parser().format_help().casefold()


def test_agents_dont_read_what_a_decision_holds():
    assert "payload" not in query.READABLE["events"]


# ---- the scanner ------------------------------------------------------------------------------------------------


def _doc(conn, doc_id, profile_id, day, labs=()):
    conn.execute("INSERT INTO documents (doc_id, profile_id, doc_type, doc_date, status) VALUES (?, ?, 'lab_report', ?, 'verified')", (doc_id, profile_id, day))
    conn.executemany("INSERT INTO lab_results (doc_id, analyte_raw, loinc, collected_at) VALUES (?, ?, ?, '')", [(doc_id, n, c) for c, n in labs])


def _decide(conn, panel, ts="2026-01-01T09:00:00Z", kind=panels.ACCEPTED, profile_id=1):
    ev = events.new(kind, ts) | (panel if kind == panels.ACCEPTED else {"panel_id": panel["panel_id"]})
    conn.execute("INSERT INTO events (profile_id, machine, day, seq, event_id, ts, kind, payload) VALUES (?, 'desktop', ?, 1, ?, ?, ?, ?)",
                 (profile_id, ts[:10], ev["id"], ts, kind, json.dumps(ev)))


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(rebuild.SCHEMA + RECORDS_SCHEMA)
    c.executemany("INSERT INTO profiles (profile_id, token) VALUES (?, ?)", [(1, "pa"), (2, "pb")])
    _doc(c, NOTE, 1, "2024-02-01")
    _doc(c, "a000000000000002", 1, "2024-05-01", [(LDL, "LDL")])
    _doc(c, "a000000000000003", 1, "2024-08-01", [(CHOL, "Chol"), (HDL, "HDL"), (TRIG, "Trig"), (LDL_DIRECT, "LDL direct")])
    _doc(c, "b000000000000001", 2, "2024-03-01")
    _doc(c, "b000000000000002", 2, "2024-06-01", [(None, "Triglycerides"), (HDL, "HDL")])
    yield c
    c.close()


def _holds(conn, profile="pa", doc=NOTE, text=ASK, **kw):
    return [(s["doc_id"], s["holds"]) for s in followups.suggest(conn, profile, doc, text, **kw)]


def test_a_draft_does_nothing_until_accepted_and_nothing_once_withdrawn(conn):
    assert _holds(conn) == []
    _decide(conn, lipid())
    assert _holds(conn) == [("a000000000000003", "lipid panel: 4 of 4 tests"), ("a000000000000002", "lipid panel: 1 of 4 tests")]
    _decide(conn, lipid(tests=["hdl", "triglycerides", "cholesterol-total"]), "2026-01-02T09:00:00Z")
    assert _holds(conn) == [("a000000000000003", "lipid panel: 3 of 3 tests")]
    _decide(conn, lipid(), "2026-01-03T09:00:00Z", panels.WITHDRAWN)
    assert _holds(conn) == []


def test_one_decision_serves_both_people_and_their_reports_stay_apart(conn):
    _decide(conn, lipid())
    assert _holds(conn, "pb", "b000000000000001") == [("b000000000000002", "lipid panel: 2 of 4 tests")]
    assert all(d.startswith("a") for d, _ in _holds(conn))


def test_a_report_nothing_can_check_is_given_last_and_only_alone(conn):
    _decide(conn, lipid())
    _doc(conn, "a000000000000004", 1, "2024-09-01", [(None, "Synthetic analyte")])
    assert "a000000000000004" not in [d for d, _ in _holds(conn)]
    conn.execute("DELETE FROM lab_results WHERE doc_id IN ('a000000000000002', 'a000000000000003')")
    got = followups.suggest(conn, "pa", NOTE, ASK)
    assert [(s["doc_id"], s["holds"], s["score"]) for s in got] == [("a000000000000004", "lipid panel: some results have no code yet", 0)]
    assert followups.suggest(conn, "pa", NOTE, "Bring the old letters.") == []


def test_a_named_test_and_a_panel_are_both_counted(conn):
    _decide(conn, lipid())
    _doc(conn, "a000000000000005", 1, "2024-10-01", [("3016-3", "TSH"), (LDL, "LDL")])
    got = followups.suggest(conn, "pa", NOTE, "Repeat TSH and the lipid panel.")
    s = next(s for s in got if s["doc_id"] == "a000000000000005")
    assert (s["holds"], s["score"], s["labs"], s["loinc"]) == ("1 result, lipid panel: 1 of 4 tests", 2, 2, [LDL, "3016-3"])


def test_the_scanner_closes_nothing(conn):
    _decide(conn, lipid())
    conn.execute("INSERT INTO follow_ups (doc_id, text, status) VALUES (?, ?, 'open')", (NOTE, ASK))
    loop, = followups.open_loops(conn, "pa", "2025-01-01")
    assert loop["suggested"][0]["panels"][0]["of"] == 4
    assert conn.execute("SELECT status, closed_by_doc FROM follow_ups").fetchall() == [("open", None)]
