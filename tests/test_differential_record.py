"""`record-differential`: each rule of PLAN §5.3, steps 3 and 4, refuses what it must, and the run is written files-first."""

import copy
import json
import os
import socket
import sqlite3
from datetime import timedelta, timezone

import pytest
from conftest import confirm_settings
from test_brief import _profiles
from dx_scenario import ISSUE, TODAY, add_item, ago, confirm_list, exclude, put, rebuild, scenario, stamp

from diagnoser import differential_record as rec
from diagnoser import brief, dates, evidence, issues, literature, redflags, signals
from diagnoser.errors import GateRefused, UserError
from diagnoser.fixtures import OWNER
from diagnoser.rebuild import dump_hash

WEST, EAST = timezone(timedelta(hours=-5)), timezone(timedelta(hours=9))  # pinned local zones, either side of UTC

pytestmark = pytest.mark.usefixtures("steady_day")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture
def dx(fx):
    scenario(fx)
    rebuild(fx)
    return fx


def bundle(fx):
    return evidence.context(fx.ctx.cache_db, fx.data_root, ISSUE, today=TODAY)


def submission(b, **hyp):
    """An output that passes: every item reviewed, one hypothesis with evidence both ways."""
    return {
        "context_hash": b["context_hash"], "as_of": b["as_of"], "model": "synthetic-model", "prompt_version": "test-1",
        "regimen_review": [
            {"item_id": i["item_id"], "considered_as_cause": False, "why": "Synthetic.", "cites": sorted(rec.must_cite(i["item_id"], b)),
             "pgx_note": "Synthetic note.", "filtering_note": "Label sections were filtered."}
            for i in b["medications"]
        ],
        "hypotheses": [{
            "label": "Synthetic glimmer finding", "icd10": "Z99.9", "rationale": "Synthetic.", "confirm_or_refute_by": "A synthetic test.",
            "evidence": [
                {"direction": "for", "kind": "symptom", "ref": b["checkins"][-1]["ref"]},
                {"direction": "against", "kind": "lab", "ref": b["labs"][0]["newest"][0]["ref"], "note": "Synthetic."},
            ],
        } | hyp],
    }


def record(fx, out):
    return rec.record(fx.ctx.cache_db, fx.data_root, ISSUE, out)


def files(fx):
    return sorted((fx.data_root / "differentials").rglob("*.json"))


def refused(fx, out, match):
    with pytest.raises(UserError, match=match) as exc:
        record(fx, out)
    assert not files(fx)
    return str(exc.value)


def test_a_good_output_becomes_a_file_then_rows(dx):
    run, cached = record(dx, submission(bundle(dx)))
    assert cached and [f.stem for f in files(dx)] == [run["run_id"]]
    conn = sqlite3.connect(dx.ctx.cache_db)
    assert conn.execute("SELECT run_id, issue_id, context_hash FROM differential_runs").fetchall() == [(run["run_id"], ISSUE, run["context_hash"])]
    (lab,) = conn.execute("SELECT ref_table, doc_id, page FROM hypothesis_evidence WHERE direction = 'against'").fetchall()
    assert lab[0] == "lab_results" and lab[1] and lab[2] == 1  # the cited page comes from the records, not the model
    conn.close()


def test_rebuild_gives_the_rows_the_command_wrote(dx):
    record(dx, submission(bundle(dx)))
    first = dump_hash(dx.ctx.cache_db)
    rebuild(dx)
    assert dump_hash(dx.ctx.cache_db) == first


def test_recording_a_run_neither_hides_a_later_change_nor_looks_like_one(dx):
    record(dx, submission(bundle(dx)))
    assert brief.cache_state(dx.data_root, dx.ctx.cache_db, for_agents=True) == "current"
    mapped = dx.data_root / "mappings" / "loinc_map.json"
    made = dx.ctx.cache_db.stat().st_mtime
    os.utime(mapped, (made + 0.01, made + 0.01))
    record(dx, submission(bundle(dx)))
    assert brief.cache_state(dx.data_root, dx.ctx.cache_db, for_agents=True) == "behind"


def test_the_file_is_written_even_when_the_cache_is_not(dx, monkeypatch):
    out = submission(bundle(dx))

    def fail(*args, **kwargs):
        assert files(dx)  # the file is there before the database is touched
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr(rec.dx, "insert_run", fail)
    run, cached = record(dx, out)
    assert not cached and len(files(dx)) == 1


# ---- the regimen review ------------------------------------------------------------------


def test_a_missing_review_entry_is_refused(dx):
    out = submission(bundle(dx))
    del out["regimen_review"][1]
    assert "it-000000a2" in refused(dx, out, "no entry")
    del out["regimen_review"]
    refused(dx, out, "no entry")


@pytest.mark.parametrize("change,match", [
    ({"filtering_note": None}, "filtered"), ({"filtering_note": ["Label sections were filtered."]}, "filtering_note"), ({"filtering_note": "Labels were read in full."}, "filtered"), ({"why": " "}, "why"),
    ({"considered_as_cause": "no"}, "considered_as_cause"), ({"item_id": "it-0000000f"}, "isn't in the context"),
    ({"item_id": "it-000000a2"}, "twice"), ({"cites": ["labs/Quillon"]}, "isn't in the context"), ({"cites": []}, "leaves out 1"),
    ({"extra": 1}, "key"),
])
def test_a_review_entry_that_falls_short_is_refused(dx, change, match):
    out = submission(bundle(dx))
    out["regimen_review"][0] |= change
    assert "Quillon" not in refused(dx, out, match)


def test_a_signal_hit_must_be_cited(dx, monkeypatch):
    monkeypatch.setattr(signals, "TABLE", (signals.Signal("s1", frozenset({"oldmycin"}), "Synthetic effect", "Synthetic source"),))
    b = bundle(dx)
    out = submission(b)
    assert out["regimen_review"][1]["cites"] == ["signals/s1:it-000000a2"]
    good = copy.deepcopy(out)
    out["regimen_review"][1]["cites"] = []
    refused(dx, out, "leaves out 1")
    record(dx, good)


def test_a_pgx_note_is_needed_only_where_a_drug_link_names_the_item(dx):
    b = bundle(dx)
    item = b["medications"][0]
    assert not rec.pgx_linked(item, [{"drug_raw": "Other", "rxcui": "1"}, {"drug_raw": "Other"}])
    assert rec.pgx_linked({"name": "A", "ingredients": [{"name": "A", "rxcui": "1"}]}, [{"drug_raw": "Other", "rxcui": "1"}])
    b["pgx_drug_links"] = [{"drug_raw": "FAKEPROFEN"}]
    out = submission(b)
    out["regimen_review"][0]["pgx_note"] = None
    with pytest.raises(UserError, match="pgx_note"):
        rec.check_review(out, b, evidence.refs(b))
    out["regimen_review"][0]["pgx_note"], out["regimen_review"][1]["pgx_note"] = "Note.", None
    rec.check_review(out, b, evidence.refs(b))


# ---- the evidence -------------------------------------------------------------------------


@pytest.mark.parametrize("n,direction", [(0, "for"), (1, "against")])
def test_a_hypothesis_needs_evidence_both_ways(dx, n, direction):
    out = submission(bundle(dx))
    del out["hypotheses"][0]["evidence"][n]
    refused(dx, out, f"no evidence {direction}")


@pytest.mark.parametrize("change,match", [
    ({"ref": None}, "no source"), ({"ref": "issue_checkins/9999"}, "isn't in the context"), ({"ref": "Quillon"}, "no source"),
    ({"kind": "lab"}, "isn't one for its"), ({"kind": "hunch"}, "known one"), ({"direction": "maybe"}, "for or against"),
    ({"kind": "literature"}, "PubMed"), ({"kind": "literature", "ref": None, "pmid": "x1"}, "PubMed"), ({"pmid": "123"}, "isn't literature"),
    ({"ref": "documents/0123456789abcdef", "page": 1}, "isn't a verified one"), ({"ref": "documents/Quillon", "page": 1}, "isn't a verified one"),
])
def test_uncited_or_unresolved_evidence_is_refused(dx, change, match):
    out = submission(bundle(dx))
    out["hypotheses"][0]["evidence"][0] |= change
    assert "Quillon" not in refused(dx, out, match)


def test_only_this_profiles_verified_documents_are_citable(dx):
    conn = sqlite3.connect(dx.ctx.cache_db)
    for doc, pid, status in (("1" * 16, 2, "verified"), ("2" * 16, 1, "staged"), ("3" * 16, 1, "verified")):
        conn.execute("INSERT INTO documents (doc_id, profile_id, doc_date, status) VALUES (?, ?, '2026-01', ?)", (doc, pid, status))
    conn.commit()
    for doc in ("1" * 16, "2" * 16):
        with pytest.raises(UserError, match="isn't a verified one"):
            rec._document(conn, 1, doc, {"page": 1}, "x")
    assert rec._document(conn, 1, "3" * 16, {"page": 1}, "x")["doc_date"] == "2026-01"
    for page in (0, 10**20, True, "1", None):  # no page count is known for this one
        with pytest.raises(UserError, match="page the document"):
            rec._document(conn, 1, "3" * 16, {"page": page}, "x")
    conn.close()


def test_a_label_that_was_not_read_is_no_evidence(dx):
    b = bundle(dx)
    unread = next(x["ref"] for x in b["labels"] if x["status"] == "not_cached")
    out = submission(b)
    out["hypotheses"][0]["evidence"].append({"direction": "for", "kind": "regimen", "ref": unread})
    refused(dx, out, "wasn't read")


@pytest.mark.parametrize("table,row,day", [
    ("lab_results", {"collected_at": "2026-03-04T10:00:00Z"}, "2026-03-04"), ("lab_results", {}, None),
    ("imaging_studies", {"doc_date": "2026-03"}, "2026-03-01"), ("documents", {"doc_date": "2026"}, "2026-01-01"),
    ("issue_checkins", {"ts": "2026-03-04T10:00:00Z"}, "2026-03-04"),
    # A check-in is from the day it is about: back-dated, or logged on a local evening that is already tomorrow in UTC.
    ("issue_checkins", {"ts": "2026-03-10T15:00:00Z", "local_date": "2026-03-01"}, "2026-03-01"),
    ("issue_checkins", {"ts": "2026-03-05T02:00:00Z", "local_date": "2026-03-04"}, "2026-03-04"),
    ("issue_checkins", {"ts": "2026-03-05T02:00:00Z"}, "2026-03-04"),  # no local_date: the local day of `ts`
    ("issue_checkins", {}, None),
    ("regimen_periods", {"start_date": "2026", "start_precision": "year"}, "2026-01-01"),
    ("regimen_periods", {"start_precision": "unknown"}, "0000-01-01"),
    ("garmin_weekly", {"iso_week": "2026-W10"}, "2026-03-02"), ("biometrics_daily", {"iso_week": "2026-W01"}, "2025-12-29"),
    ("openfda_labels", {"status": "filtered"}, None), ("signals", {}, None), (None, None, None),
])
def test_evidence_counts_from_the_earliest_day_it_can_be_from(monkeypatch, table, row, day):
    monkeypatch.setattr(dates, "LOCAL_ZONE", WEST)
    assert rec.evidence_date(table, row) == day


@pytest.mark.parametrize("stamp_,zone,day", [
    ("2026-12-06T02:00:00Z", WEST, "2026-12-05"), ("2026-12-05T20:00:00Z", EAST, "2026-12-06"),
    ("2026-12-05T20:00:00+00:00", timezone.utc, "2026-12-05"),
    ("2026-12-05", EAST, "2026-12-05"), ("2026-12-05T23:00:00", EAST, "2026-12-05"), ("", WEST, ""), (None, WEST, ""),
])
def test_a_stamp_is_read_as_its_local_day(monkeypatch, stamp_, zone, day):
    monkeypatch.setattr(dates, "LOCAL_ZONE", zone)
    assert dates.local_day(stamp_) == day


def _ruling(stated_at: str) -> dict:
    """A bundle with one synthetic ruling, stated at `stated_at` (the event's UTC stamp)."""
    return {"as_of": "2026-12-11", "medications": [], "exclusions": [{
        "excl_id": "ex-00000001", "match_label": LABEL, "match_code": None, "scope": "condition", "reason": "Tested.",
        "stated_at": stated_at, "profile_wide": True}]}


REOPEN = {"label": "Synthetic glimmer finding", "reopens": [{"excl_id": "ex-00000001", "because": "Synthetic new finding."}]}


@pytest.mark.parametrize("zone,stated_at,table,row,reopens", [
    # A check-in logged after the ruling but about a day before it is not newer (the 8 Dec decision: the day it is about).
    (WEST, "2026-12-05T15:00:00Z", "issue_checkins", {"ts": "2026-12-10T15:00:00Z", "local_date": "2026-12-01"}, False),
    (WEST, "2026-12-05T15:00:00Z", "issue_checkins", {"ts": "2026-12-10T15:00:00Z", "local_date": "2026-12-05"}, False),
    (WEST, "2026-12-05T15:00:00Z", "issue_checkins", {"ts": "2026-12-06T15:00:00Z", "local_date": "2026-12-06"}, True),
    # Without a local_date, a check-in is from the local day of its `ts`: 02:00Z on 6 Dec is 5 Dec here, the ruling's day.
    (WEST, "2026-12-05T15:00:00Z", "issue_checkins", {"ts": "2026-12-06T02:00:00Z"}, False),
    (WEST, "2026-12-05T15:00:00Z", "issue_checkins", {"ts": "2026-12-06T15:00:00Z"}, True),
    # The ruling is from its local day: ruled out on a 5 Dec evening here (6 Dec in UTC), a lab drawn on 6 Dec is newer...
    (WEST, "2026-12-06T02:00:00Z", "lab_results", {"collected_at": "2026-12-06"}, True),
    # ...and ruled out on a 6 Dec morning here (5 Dec in UTC), a lab drawn on 6 Dec is the same day, not newer.
    (EAST, "2026-12-05T20:00:00Z", "lab_results", {"collected_at": "2026-12-06"}, False),
    (EAST, "2026-12-05T20:00:00Z", "lab_results", {"collected_at": "2026-12-07"}, True),
])
def test_rulings_and_check_ins_are_compared_by_local_day(monkeypatch, zone, stated_at, table, row, reopens):
    monkeypatch.setattr(dates, "LOCAL_ZONE", zone)
    stored = [{"direction": "for", "kind": "symptom" if table == "issue_checkins" else "lab", "ref_table": table, "ref_id": "7"}]
    if not reopens:
        with pytest.raises(UserError, match="without evidence dated after"):
            rec.check_exclusions(REOPEN, stored, [row], _ruling(stated_at), "hypothesis 1")
        return
    (got,), may_match = rec.check_exclusions(REOPEN, stored, [row], _ruling(stated_at), "hypothesis 1")
    assert got["new_evidence"] == [f"{table}/7"] and may_match == []


def test_literature_and_a_documents_page_resolve(dx):
    conn = sqlite3.connect(dx.ctx.cache_db)
    doc, pages = conn.execute("SELECT doc_id, pages FROM documents WHERE status = 'verified' AND profile_id = 1").fetchone()
    conn.close()
    put(dx, literature.GIVEN, stamp(1), issue_id=ISSUE, pmid="1234567")  # a paper the owner gave
    out = submission(bundle(dx))
    out["hypotheses"][0]["evidence"] += [{"direction": "for", "kind": "literature", "pmid": "1234567"},
                                         {"direction": "for", "kind": "imaging", "ref": f"documents/{doc}", "page": 999}]
    refused(dx, out, "page the document doesn't have")
    out["hypotheses"][0]["evidence"][-1]["page"] = 1
    run, _ = record(dx, out)
    assert [(e["pmid"], e["doc_id"], e["page"]) for e in run["hypotheses"][0]["evidence"][2:]] == [("1234567", None, None), (None, doc, 1)]
    assert run["hypotheses"][0]["evidence"][2]["found_by"] == "owner" and run["owner_papers"] == ["1234567"] and run["searches"] == []


# ---- what was ruled out ---------------------------------------------------------------------


LABEL = "Synthetic glimmer finding"
FUZZY_LABEL = "Synthetic glimmer findings"


@pytest.mark.parametrize("ruling", [{"label": "synthetic  GLIMMER finding"}, {"label": "Something else", "code": "Z99.9"}, {"label": "Else", "code": "z99"},
                                    {"label": LABEL, "issue_id": ISSUE}])
def test_a_ruled_out_label_or_code_never_returns_without_newer_evidence(dx, ruling):
    exclude(dx, days=20, **ruling)
    put(dx, literature.GIVEN, stamp(1), issue_id=ISSUE, pmid="123")
    rebuild(dx)
    b = bundle(dx)
    refused(dx, submission(b), "was ruled out")
    old = {"evidence": [{"direction": "for", "kind": "symptom", "ref": b["checkins"][0]["ref"]},  # 60 days ago, before the ruling
                        {"direction": "for", "kind": "literature", "pmid": "123"},
                        {"direction": "against", "kind": "symptom", "ref": b["checkins"][1]["ref"]}]}  # newer, but against
    reopen = {"reopens": [{"excl_id": "ex-00000001", "because": "Synthetic new finding."}]}
    refused(dx, submission(b, **old, **reopen), "without evidence dated after")
    run, _ = record(dx, submission(b, **reopen))  # the check-in of 2 days ago is newer
    (got,) = run["hypotheses"][0]["reopened"]
    assert (got["reason"], got["because"], got["new_evidence"]) == ("Tested.", "Synthetic new finding.", [b["checkins"][1]["ref"]])


def test_evidence_of_the_same_day_is_not_newer(dx):
    exclude(dx, days=2, label=LABEL)
    rebuild(dx)
    refused(dx, submission(bundle(dx), reopens=[{"excl_id": "ex-00000001", "because": "x"}]), "without evidence dated after")


def test_a_broader_code_does_not_hide_the_same_label(dx):
    exclude(dx, label=LABEL, code="K99.6")
    rebuild(dx)
    refused(dx, submission(bundle(dx), icd10="K99"), "was ruled out")


@pytest.mark.parametrize("change", [{"icd10": "ICD-10: K99.6"}, {"icd10": "K97.0, K99.6"}, {"icd10": "К99.6"}, {"icd10": "M"}, {"icd10": "k99.6"},
                                    {"rxcui": "RxCUI 77"}, {"rxcui": "077"}, {"rxcui": "\u0667\u0667"}, {"rxcui": 77}])
def test_a_code_in_another_form_is_refused(dx, change):
    refused(dx, submission(bundle(dx), **change), "icd10|rxcui")


def test_a_date_ahead_is_not_newer_evidence(dx):
    """A mistyped year on a medication must not reopen anything."""
    add_item(dx, "it-000000a4", "Newfakol", ago(-300))
    exclude(dx, days=20, label=LABEL)
    rebuild(dx)
    b = bundle(dx)
    period = b["medications"][2]["periods"][0]["ref"]
    ev = [{"direction": "for", "kind": "regimen", "ref": period}, {"direction": "against", "kind": "symptom", "ref": b["checkins"][1]["ref"]}]
    refused(dx, submission(b, evidence=ev, reopens=[{"excl_id": "ex-00000001", "because": "x"}]), "without evidence dated after")


@pytest.mark.parametrize("cite", ["regimen_items", "regimen_periods", "openfda_labels", "signals"])
@pytest.mark.parametrize("direction", ["for", "against"])
def test_citing_an_excluded_drug_for_a_hypothesis_is_shown(dx, monkeypatch, cite, direction):
    monkeypatch.setattr(signals, "TABLE", (signals.Signal("s1", frozenset({"fakeprofen"}), "Synthetic effect", "Synthetic source"),))
    exclude(dx, scope="drug", label="Fakeprofen")
    rebuild(dx)
    b = bundle(dx)
    ref = next(r for r, row in evidence.refs(b).items() if r.startswith(cite + "/") and ("a1" in r or cite == "regimen_periods")
               and (cite != "regimen_periods" or r == b["medications"][0]["periods"][0]["ref"]))
    out = submission(b)
    out["hypotheses"][0]["evidence"].append({"direction": direction, "kind": "regimen", "ref": ref})
    run, _ = record(dx, out)
    assert [m["how"] for m in run["hypotheses"][0]["may_match"]] == (["cited_drug"] if direction == "for" else [])


def test_a_ruling_typed_since_the_last_rebuild_is_not_missed(dx):
    out = submission(bundle(dx))
    exclude(dx, label=LABEL)
    refused(dx, out, "rebuild")


def test_a_fuzzy_match_is_kept_and_shown_not_dropped(dx):
    exclude(dx, label=FUZZY_LABEL)
    rebuild(dx)
    run, _ = record(dx, submission(bundle(dx)))
    (h,) = run["hypotheses"]
    assert [(m["excl_id"], m["reason"]) for m in h["may_match"]] == [("ex-00000001", "Tested.")] and h["reopened"] == []
    assert run["validation"]["may_match"] == 1


def test_a_withdrawn_or_other_issues_ruling_does_not_bind(dx):
    exclude(dx, label=LABEL)
    put(dx, "exclusion_withdrawn", stamp(1), excl_id="ex-00000001")
    exclude(dx, "ex-00000002", label=LABEL, issue_id="is-00ffffff")
    rebuild(dx)
    assert record(dx, submission(bundle(dx)))[0]["validation"]["may_match"] == 0


def test_reopening_what_is_not_ruled_out_is_refused(dx):
    refused(dx, submission(bundle(dx), reopens=[{"excl_id": "ex-00000009", "because": "x"}]), "isn't ruled out")


def _x(scope, label, code=None):
    return {"scope": scope, "match_label": label, "match_code": code}


@pytest.mark.parametrize("text", ["K99.-", "(K99)", "K99.", "K99/K98", "K99-K98"])
def test_an_owners_code_is_read_in_its_common_forms(text):
    assert "K99" in rec.codes(text)[0] and rec.codes(text)[1] == set()


def test_a_filtered_label_section_must_be_cited():
    b = {"signals": [], "labels": [{"ref": "l1", "item_id": "a", "boxed_warning": [], "drug_interactions": [], "adverse_reactions": ["x"]},
                                   {"ref": "l2", "item_id": "a", "boxed_warning": [], "drug_interactions": []}]}
    assert rec.must_cite("a", b) == {"l1"}


@pytest.mark.parametrize("h,x,cited,expected", [
    ({"label": "A", "icd10": "K99.61"}, _x("condition", "B", "K99.6"), [], ("exact", "icd10")),
    ({"label": "A", "icd10": "K99"}, _x("condition", "B", "K99.6"), [], ("fuzzy", "icd10")),
    ({"label": "A", "icd10": "K98"}, _x("condition", "B", "K99.6"), [], None),
    ({"label": "A", "rxcui": "77"}, _x("drug", "B", "77"), [], ("exact", "rxcui")),
    ({"label": "A", "allergen": "Fake-Pollen"}, _x("allergen", "fake pollen"), [], ("exact", "allergen")),
    ({"label": "Reaction"}, _x("drug", "Fakeprofen"), [{"name": "fakeprofen"}], ("fuzzy", "cited_drug")),
    ({"label": "Reaction"}, _x("drug", "B", "77"), [{"name": "z", "rxcui": "77"}], ("fuzzy", "cited_drug")),
    ({"label": "Chronic fakeitis of the zindle"}, _x("condition", "Fakeitis"), [], ("fuzzy", "label")),
    ({"label": "Fakeitis"}, _x("condition", "Otherosis"), [], None),
    ({"label": "A", "icd10": "K996"}, _x("condition", "B", "ICD-10: K99.6"), [], ("exact", "icd10")),
    ({"label": "A", "icd10": "K99.6"}, _x("category", "B", "K97.0; K99"), [], ("exact", "icd10")),
    ({"label": "A", "rxcui": "10"}, _x("condition", "B", "ICD 10 K99.6"), [], None),
    ({"label": "A", "icd10": "Z88.0"}, _x("allergen", "B", "Z88.0"), [], ("exact", "icd10")),
    ({"label": "A", "rxcui": "77"}, _x("category", "B", "RxCUI 077"), [], ("exact", "rxcui")),
    ({"label": "A", "allergen": "fake dander"}, _x("allergen", "Fake"), [], ("fuzzy", "allergen")),
    ({"label": "A", "allergen": "fakepollens"}, _x("allergen", "Fakepollen"), [], ("fuzzy", "allergen")),
    ({"label": "Fakee\u0301 disease"}, _x("condition", "Fake\u00e9 disease"), [], ("exact", "label")),
    ({"label": "Fakee disease"}, _x("condition", "Fake\u00e9 disease"), [], ("exact", "label")),
    ({"label": "Fakeitis, zindle"}, _x("condition", "Zindle fakeitis"), [], ("exact", "label")),
    ({"label": "A"}, _x("allergen", "Fakeate"), [{"name": "Fakeate", "rxcui": None}], ("fuzzy", "cited_drug")),
])
def test_matching_goes_by_code_first_then_by_label(h, x, cited, expected):
    assert rec.match(h, x, cited) == expected


# ---- the records and the gates --------------------------------------------------------------


def test_an_output_built_on_other_records_is_refused(dx):
    out = submission(bundle(dx))
    put(dx, issues.CHECKIN, stamp(1), issue_id=ISSUE, severity=1)
    rebuild(dx)
    refused(dx, out, "context_hash")


@pytest.mark.parametrize("as_of", [None, "soon", ago(3), ago(-1)], ids=["none", "no date", "too old", "ahead"])
def test_an_old_or_undated_context_is_refused(dx, as_of):
    refused(dx, submission(bundle(dx)) | {"as_of": as_of}, "as_of|days old")


def test_the_gates_are_checked_again(dx, monkeypatch):
    out = submission(bundle(dx))
    monkeypatch.setattr(redflags, "RULES", (redflags.Rule("r", frozenset({"checkin"}), lambda ctx: True, "b"),))
    with pytest.raises(GateRefused, match="red flag"):
        record(dx, out)
    monkeypatch.setattr(redflags, "RULES", ())
    monkeypatch.setattr(evidence.medications, "STALE_DAYS", 0)
    with pytest.raises(GateRefused, match="confirmed"):
        record(dx, out)
    assert not files(dx)


@pytest.mark.parametrize("text", [f"As {OWNER} said.", "Said by\n" + OWNER])
def test_a_name_in_the_output_is_refused(dx, text):
    assert OWNER not in refused(dx, submission(bundle(dx), rationale=text), "identifier")


# ---- the command ------------------------------------------------------------------------------


def test_the_command_records_from_a_file(dx, run, tmp_path):
    path = tmp_path / "out.json"
    path.write_text(json.dumps(submission(bundle(dx))), encoding="utf-8")
    code, out, _ = run(dx.ctx, "record-differential", ISSUE, str(path))
    assert code == 3 and not files(dx)  # the settings gate
    confirm_settings(dx)
    code, out, err = run(dx.ctx, "record-differential", ISSUE, str(path))
    assert code == 0, err
    assert files(dx)[0].stem in out and "1 hypothesis" in out


@pytest.mark.parametrize("text", ["{Quillon", "[]", "\udcff", '{"Quillon": "\\ud800"}', '{"Quillon": NaN}', "[" * 100_000,
                                  '{"Quillon": ' + "[" * 50 + "]" * 50 + "}"])
def test_a_broken_file_is_refused_without_echo(dx, run, tmp_path, text):
    confirm_settings(dx)
    path = tmp_path / "Quillon.json"
    path.write_bytes(text.encode("utf-8", "surrogateescape"))
    for source in (path, tmp_path / "none-Quillon.json"):
        code, out, err = run(dx.ctx, "record-differential", ISSUE, str(source))
        assert code == 2 and "Quillon" not in out + err


def test_the_stale_gate_refuses_the_command(fx, run, tmp_path):
    scenario(fx)
    rebuild(fx)
    out = submission(bundle(fx))
    path = tmp_path / "out.json"
    path.write_text(json.dumps(out), encoding="utf-8")
    confirm_settings(fx)
    from diagnoser import medications

    assert medications.STALE_DAYS == 30
    # A later, older-dated confirmation replaces the fresh one: the list was then last confirmed 40 days ago.
    put(fx, "regimen_list_confirmed", stamp(0, 0), date=ago(40), items=[])
    rebuild(fx)
    code, _, err = run(fx.ctx, "record-differential", ISSUE, str(path))
    assert code == 3 and "40 days ago" in err and not files(fx)
    confirm_list(fx, days=0)
    rebuild(fx)
    assert run(fx.ctx, "record-differential", ISSUE, str(path))[0] == 0


@pytest.mark.parametrize("text", ["born 17 Apr 1979", "seen by Quillfeather, Zephyrine"])
def test_a_birth_date_or_a_name_only_in_profiles_toml_is_refused(dx, text):
    _profiles(dx, 'brief_name = "Zephyrine Quillfeather"\nbirth_date = 1979-04-17')
    message = refused(dx, submission(bundle(dx), rationale=text), "a name or an identifier")
    assert text not in message


def test_fhir_document_refuses_page_citation(dx):
    fhir_doc = "cc" * 8
    p = dx.data_root / "verified" / "pa" / f"{fhir_doc}.json"
    p.write_text(json.dumps({
        "doc_id": fhir_doc, "source_kind": "fhir", "doc_type": "lab_report", "doc_date": "2026-01-01",
        "revision": 1, "machine": "desktop", "verified_at": "2026-01-01T00:00:00Z",
    }), encoding="utf-8")
    rebuild(dx)
    out = submission(bundle(dx))
    out["hypotheses"][0]["evidence"].append({"direction": "for", "kind": "lab", "ref": f"documents/{fhir_doc}", "page": 1})
    refused(dx, out, "FHIR document")


def test_a_changed_sex_refuses_the_run_until_rebuild(dx):
    from dx_scenario import change_person

    out = submission(bundle(dx))
    change_person(dx, "sex", '"female"')
    with pytest.raises(UserError, match="birth date or sex"):
        rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, out)
    assert not files(dx)
