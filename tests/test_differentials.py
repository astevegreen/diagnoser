"""Differential runs, hypotheses and exclusions: the files and events `rebuild` loads (PLAN §5.3, §6 M3)."""

import json
import sqlite3

import pytest

from diagnoser import differentials as dx
from diagnoser import events
from diagnoser.errors import UserError
from diagnoser.rebuild import build, dump_hash, run_rebuild

RUN = "20260301T100000Z-0a1b2c"
ISSUE = "is-00aa11bb"
DOC = "0123456789abcdef"


def make_run(run_id=RUN, profile="pa", **over):
    return {
        "version": 1, "run_id": run_id, "profile": profile, "issue_id": ISSUE, "ts": "2026-03-01T10:00:00Z",
        "model": "synthetic-model", "prompt_version": "test-1", "context_hash": "ab" * 32,
        "context": {}, "output": {}, "validation": {},
        "hypotheses": [
            {"label": "Synthetic condition one", "icd10": "Z00.0", "rationale": "Because.", "confirm_or_refute_by": "A test.",
             "evidence": [
                 {"direction": "for", "kind": "lab", "ref_table": "lab_results", "ref_id": "labs-1", "doc_id": DOC, "page": 2, "note": "n"},
                 {"direction": "against", "kind": "literature", "pmid": "1234567"}]},
            {"label": "Synthetic condition two", "rationale": "Because.", "confirm_or_refute_by": "A test.", "evidence": []},
        ],
    } | over


def write(fx, run=None, profile="pa"):
    run = run or make_run()
    folder = fx.data_root / "differentials" / profile
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{run['run_id']}.json").write_text(json.dumps(run), encoding="utf-8")


def add(fx, kind, ts, profile="pa", **fields):
    events.append(fx.data_root, profile, "desktop", events.new(kind, ts, **fields))


def exclude(fx, excl="ex-00000001", ts="2026-03-02T10:00:00Z", profile="pa", **over):
    fields = {"excl_id": excl, "scope": "condition", "label": "Synthetic condition one", "basis": "test_result", "reason": "Tested."} | over
    add(fx, dx.EXCLUDED, ts, profile, **{k: v for k, v in fields.items() if v is not None})


def cache(fx):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn, build(conn, fx.data_root)


def status(fx, n=1):
    conn, _ = cache(fx)
    return conn.execute("SELECT status FROM hypotheses WHERE hyp_id = ?", (f"{RUN}-{n}",)).fetchone()[0]


def test_a_run_file_fills_its_tables(fx):
    write(fx)
    conn, counts = cache(fx)
    assert [counts[k] for k in dx.COUNTS] == [1, 2, 2, 0, 0]
    run = dict(conn.execute("SELECT * FROM differential_runs").fetchone())
    assert run == {"run_id": RUN, "profile_id": 1, "issue_id": ISSUE, "ts": "2026-03-01T10:00:00Z", "model": "synthetic-model",
                   "prompt_version": "test-1", "context_hash": "ab" * 32}
    hyps = [dict(r) for r in conn.execute("SELECT hyp_id, issue_id, icd10, status FROM hypotheses ORDER BY hyp_id")]
    assert hyps == [{"hyp_id": f"{RUN}-1", "issue_id": ISSUE, "icd10": "Z00.0", "status": "proposed"},
                    {"hyp_id": f"{RUN}-2", "issue_id": ISSUE, "icd10": None, "status": "proposed"}]
    ev = [tuple(r) for r in conn.execute("SELECT hyp_id, direction, kind, ref_table, ref_id, doc_id, page, pmid FROM hypothesis_evidence ORDER BY id")]
    assert ev == [(f"{RUN}-1", "for", "lab", "lab_results", "labs-1", DOC, 2, None),
                  (f"{RUN}-1", "against", "literature", None, None, None, None, "1234567")]


def test_runs_and_rulings_survive_a_rebuild_with_the_same_hash(fx):
    write(fx)
    write(fx, make_run("20260302T100000Z-0a1b2c", profile="pb"), "pb")
    exclude(fx, hyp_id=f"{RUN}-1")
    run_rebuild(fx.ctx, fx.cfg)
    first = dump_hash(fx.ctx.cache_db)
    fx.ctx.cache_db.unlink()
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert dump_hash(fx.ctx.cache_db) == first
    assert (counts["differential_runs"], counts["hypotheses"], counts["exclusions"]) == (2, 4, 1)


def _broken(path, value):
    run = make_run()
    at = run
    for key in path[:-1]:
        at = at[key]
    if value is None:
        del at[path[-1]]
    else:
        at[path[-1]] = value
    return run


EV = ("hypotheses", 0, "evidence", 0)


@pytest.mark.parametrize("path,value", [
    (("version",), 2), (("profile",), "pb"), (("issue_id",), "Quillon"), (("context_hash",), "Quillon"), (("ts",), None),
    (("model",), " "), (("context",), []), (("output",), None), (("validation",), None), (("hypotheses",), {}), (("hypotheses", 0), "Quillon"),
    (("hypotheses", 0, "label"), None), (("hypotheses", 0, "rationale"), ""), (("hypotheses", 0, "confirm_or_refute_by"), None),
    (("hypotheses", 0, "icd10"), 5), (("hypotheses", 0, "evidence"), None), ((*EV, "direction"), "Quillon"), ((*EV, "kind"), "Quillon"),
    ((*EV, "ref_id"), None), ((*EV, "ref_id"), 5), ((*EV, "pmid"), {"a": 1}), ((*EV, "pmid"), "Quillon"),
    (("hypotheses", 0, "evidence", 1, "pmid"), None), (("hypotheses", 0, "evidence", 1, "ref_table"), "Quillon"), ((*EV, "doc_id"), "Quillon"), ((*EV, "page"), 0), ((*EV, "page"), True), ((*EV, "note"), 3),
])
def test_a_run_file_that_does_not_fit_stops_rebuild_without_a_value(fx, path, value):
    run = _broken(path, value)
    write(fx, run)
    with pytest.raises(UserError) as exc:
        cache(fx)
    assert RUN in str(exc.value) and "Quillon" not in str(exc.value)


def test_a_run_file_that_is_not_json_or_is_filed_twice_stops_rebuild(fx):
    write(fx)
    write(fx, make_run(profile="pb"), "pb")
    with pytest.raises(UserError, match="more than one profile"):
        cache(fx)
    (fx.data_root / "differentials" / "pb" / f"{RUN}.json").write_text("{Quillon", encoding="utf-8")
    with pytest.raises(UserError, match="not valid JSON") as exc:
        cache(fx)
    assert "Quillon" not in str(exc.value)


def test_a_run_of_an_unlisted_profile_stops_rebuild(fx):
    write(fx, make_run(profile="pz"), "pz")
    with pytest.raises(UserError, match="pz"):
        cache(fx)


def test_evidence_with_no_source_is_refused_by_the_table_too(fx):
    write(fx)
    conn, _ = cache(fx)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO hypothesis_evidence (hyp_id, direction, kind) VALUES (?, 'for', 'lab')", (f"{RUN}-1",))


# ---- the owner's rulings ------------------------------------------------------------------


def test_the_status_follows_the_latest_event(fx):
    write(fx)
    add(fx, dx.STATUS, "2026-03-03T10:00:00Z", hyp_id=f"{RUN}-1", status="dismissed", reason="r")
    add(fx, dx.STATUS, "2026-03-02T10:00:00Z", hyp_id=f"{RUN}-1", status="considering")
    assert status(fx) == "dismissed"
    assert status(fx, 2) == "proposed"


@pytest.mark.parametrize("basis,expected", [
    ("owner_experience", "ruled_out_owner"), ("test_result", "ruled_out_clinical"), ("clinician_statement", "ruled_out_clinical")])
def test_an_exclusion_naming_a_hypothesis_rules_it_out(fx, basis, expected):
    write(fx)
    exclude(fx, hyp_id=f"{RUN}-1", basis=basis)
    assert status(fx) == expected


def test_a_ruled_out_hypothesis_stays_so_until_the_exclusion_is_withdrawn(fx):
    write(fx)
    add(fx, dx.STATUS, "2026-03-01T12:00:00Z", hyp_id=f"{RUN}-1", status="considering")
    exclude(fx, hyp_id=f"{RUN}-1")
    add(fx, dx.STATUS, "2026-03-03T10:00:00Z", hyp_id=f"{RUN}-1", status="confirmed")
    conn, counts = cache(fx)
    assert status(fx) == "ruled_out_clinical" and counts["differential_events_skipped"] == 1
    add(fx, dx.WITHDRAWN, "2026-03-04T10:00:00Z", excl_id="ex-00000001", reason="Wrong.")
    assert status(fx) == "considering"
    assert cache(fx)[0].execute("SELECT active FROM exclusions").fetchone()[0] == 0


@pytest.mark.parametrize("first,left", [("ex-00000001", "ruled_out_clinical"), ("ex-00000002", "ruled_out_owner")])
def test_two_rulings_on_one_hypothesis_both_stand(fx, first, left):
    """Each machine may write one before Drive syncs; the run file syncing must not delete either."""
    exclude(fx, hyp_id=f"{RUN}-1", basis="owner_experience")
    exclude(fx, "ex-00000002", "2026-03-03T10:00:00Z", hyp_id=f"{RUN}-1")
    assert cache(fx)[1]["exclusions"] == 2
    write(fx)
    _, counts = cache(fx)
    assert (counts["exclusions"], counts["differential_events_skipped"], status(fx)) == (2, 0, "ruled_out_clinical")
    add(fx, dx.WITHDRAWN, "2026-03-04T10:00:00Z", excl_id=first)
    assert status(fx) == left
    add(fx, dx.WITHDRAWN, "2026-03-05T10:00:00Z", excl_id={"ex-00000001": "ex-00000002"}.get(first, "ex-00000001"))
    assert status(fx) == "proposed"


def test_ruled_out_is_not_a_status_one_can_set(fx):
    write(fx)
    add(fx, dx.STATUS, "2026-03-02T10:00:00Z", hyp_id=f"{RUN}-1", status="ruled_out_owner")
    assert status(fx) == "proposed" and cache(fx)[1]["differential_events_skipped"] == 1


def test_an_exclusion_keeps_its_fields(fx):
    exclude(fx, code="Z00.0", doc_id=DOC, page=3, issue_id=ISSUE)
    row = dict(cache(fx)[0].execute("SELECT * FROM exclusions").fetchone())
    assert row == {"excl_id": "ex-00000001", "profile_id": 1, "issue_id": ISSUE, "scope": "condition", "match_label": "Synthetic condition one",
                   "match_code": "Z00.0", "reason": "Tested.", "basis": "test_result", "doc_id": DOC, "page": 3, "line": None, "line_end": None,
                   "stated_at": "2026-03-02T10:00:00Z", "active": 1}


@pytest.mark.parametrize("over", [
    {"excl": "nope"}, {"scope": "other"}, {"basis": "guess"}, {"label": None}, {"reason": None}, {"issue_id": "x"}, {"doc_id": "x"}, {"page": -1}])
def test_an_exclusion_that_does_not_fit_is_skipped_and_counted(fx, over):
    exclude(fx, **over)
    _, counts = cache(fx)
    assert (counts["exclusions"], counts["differential_events_skipped"]) == (0, 1)


def test_an_exclusion_stands_even_when_its_run_file_has_not_synced(fx):
    exclude(fx, hyp_id=f"{RUN}-1")
    _, counts = cache(fx)
    assert (counts["exclusions"], counts["differential_events_skipped"]) == (1, 0)


def test_one_profile_never_touches_the_others_rows(fx):
    write(fx)
    exclude(fx)
    add(fx, dx.STATUS, "2026-03-03T10:00:00Z", "pb", hyp_id=f"{RUN}-1", status="dismissed")
    add(fx, dx.WITHDRAWN, "2026-03-03T10:00:00Z", "pb", excl_id="ex-00000001")
    exclude(fx, ts="2026-03-04T10:00:00Z", profile="pb", hyp_id=f"{RUN}-1")
    conn, counts = cache(fx)
    assert counts["differential_events_skipped"] == 2
    assert [tuple(r) for r in conn.execute("SELECT profile_id, active FROM exclusions ORDER BY profile_id")] == [(1, 1), (2, 1)]
    assert status(fx) == "proposed"


def test_rebuild_prints_the_counts(fx, run):
    write(fx)
    exclude(fx)
    exclude(fx, "bad")
    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    assert "Differentials: 1 run(s), 1 exclusion(s), 1 event(s) skipped." in out
    assert "4 record(s)" in out  # the differential tables are counted on their own line


def test_agents_cannot_query_the_new_tables(fx, run):
    """Reasons are typed text; which columns agents may read is query.py's decision, not a default."""
    from conftest import confirm_settings

    write(fx)
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    code, _, err = run(fx.ctx, "query", "SELECT reason FROM exclusions")
    assert code != 0 and "allowed" in err
