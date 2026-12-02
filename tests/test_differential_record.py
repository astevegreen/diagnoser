"""`record-differential`: each rule of PLAN §5.3, steps 3 and 4, refuses what it must, and the run is written files-first."""

import copy
import json
import socket
import sqlite3

import pytest
from conftest import confirm_settings
from dx_scenario import ISSUE, TODAY, ago, confirm_list, exclude, put, rebuild, scenario, stamp

from diagnoser import differential_record as rec
from diagnoser import evidence, issues, redflags, signals
from diagnoser.errors import GateRefused, UserError
from diagnoser.fixtures import OWNER
from diagnoser.rebuild import dump_hash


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
            "label": "Synthetic tendon finding", "icd10": "Z99.9", "rationale": "Synthetic.", "confirm_or_refute_by": "A synthetic test.",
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
    ({"filtering_note": None}, "filtered"), ({"filtering_note": "Labels were read in full."}, "filtered"), ({"why": " "}, "why"),
    ({"considered_as_cause": "no"}, "considered_as_cause"), ({"item_id": "it-0000000f"}, "isn't in the context"),
    ({"item_id": "it-000000a2"}, "twice"), ({"cites": ["labs/Quillon"]}, "isn't in the context"), ({"cites": []}, "leaves out 1"),
    ({"extra": 1}, "key"),
])
def test_a_review_entry_that_falls_short_is_refused(dx, change, match):
    out = submission(bundle(dx))
    out["regimen_review"][0 if "a2" not in str(change) else 0] |= change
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


def test_literature_and_a_documents_page_resolve(dx):
    conn = sqlite3.connect(dx.ctx.cache_db)
    doc, pages = conn.execute("SELECT doc_id, pages FROM documents WHERE status = 'verified' AND profile_id = 1").fetchone()
    conn.close()
    out = submission(bundle(dx))
    out["hypotheses"][0]["evidence"] += [{"direction": "for", "kind": "literature", "pmid": "1234567"},
                                         {"direction": "for", "kind": "imaging", "ref": f"documents/{doc}", "page": 999}]
    refused(dx, out, "page the document doesn't have")
    out["hypotheses"][0]["evidence"][-1]["page"] = 1
    run, _ = record(dx, out)
    assert [(e["pmid"], e["doc_id"], e["page"]) for e in run["hypotheses"][0]["evidence"][2:]] == [("1234567", None, None), (None, doc, 1)]


# ---- what was ruled out ---------------------------------------------------------------------


LABEL = "Synthetic tendon finding"
FUZZY_LABEL = "Synthetic tendon findings"


@pytest.mark.parametrize("ruling", [{"label": "synthetic  TENDON finding"}, {"label": "Something else", "code": "Z99.9"}, {"label": "Else", "code": "z99"},
                                    {"label": LABEL, "issue_id": ISSUE}])
def test_a_ruled_out_label_or_code_never_returns_without_newer_evidence(dx, ruling):
    exclude(dx, days=20, **ruling)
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


@pytest.mark.parametrize("h,x,cited,expected", [
    ({"label": "A", "icd10": "M76.61"}, _x("condition", "B", "M76.6"), [], ("exact", "icd10")),
    ({"label": "A", "icd10": "M76"}, _x("condition", "B", "M76.6"), [], ("fuzzy", "icd10")),
    ({"label": "A", "icd10": "M77"}, _x("condition", "B", "M76.6"), [], None),
    ({"label": "A", "rxcui": "77"}, _x("drug", "B", "77"), [], ("exact", "rxcui")),
    ({"label": "A", "allergen": "Fake-Pollen"}, _x("allergen", "fake pollen"), [], ("exact", "allergen")),
    ({"label": "Reaction"}, _x("drug", "Fakeprofen"), [{"ingredients": [{"name": "fakeprofen"}]}], ("fuzzy", "cited_medication")),
    ({"label": "Reaction"}, _x("drug", "B", "77"), [{"ingredients": [{"name": "z", "rxcui": "77"}]}], ("fuzzy", "cited_medication")),
    ({"label": "Chronic fakeitis of the heel"}, _x("condition", "Fakeitis"), [], ("fuzzy", "label")),
    ({"label": "Fakeitis"}, _x("condition", "Otherosis"), [], None),
])
def test_matching_goes_by_code_first_then_by_label(h, x, cited, expected):
    assert rec.match(h, x, cited) == expected


# ---- the records and the gates --------------------------------------------------------------


def test_an_output_built_on_other_records_is_refused(dx):
    out = submission(bundle(dx))
    put(dx, issues.CHECKIN, stamp(1), issue_id=ISSUE, severity=1)
    rebuild(dx)
    refused(dx, out, "context_hash")


@pytest.mark.parametrize("as_of", [None, "soon", ago(3), ago(-1)])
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


@pytest.mark.parametrize("text", [f"As {OWNER} said.", f"Said by
{OWNER}"])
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


@pytest.mark.parametrize("text", ["{Quillon", "[]", "\udcff"])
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
