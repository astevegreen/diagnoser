"""The brief's allergies: NKA only on the person's own answer, and only while everything that could name an
allergy was read and nothing in it does; "not recorded" otherwise (`allergy_log.py`, `allergy_words.py`)."""

import json
import re
import sqlite3
from datetime import date
from html import unescape

import pytest
from fastapi.testclient import TestClient
from test_brief import _verified
from test_brief_stopped import _item

from diagnoser import allergy_log, allergy_words, brief, brief_agent, events, fhir, regimen, review, rowdrop, rowkey
from diagnoser.errors import UserError
from diagnoser.fixtures import fhir_bundle
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import ServeState, create_app

PORT = 54397
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
DAY = "2026-11-30"
DOC = "e000000000000001"
PEANUT = {"substance": "Synthetic peanut", "basis": "clinician", "page": 1}
NKA, NOT_RECORDED = "<h3>Allergies: NKA</h3>", "<h3>Allergies: not recorded</h3>"
NOT_CONFIRMED = "<h3>Allergies: not confirmed. Please ask the patient.</h3>"


def _act(fx, action, **form):
    return allergy_log.act(fx.data_root, "pa", {"action": action, **form}, "desktop", DAY)


def _printed(fx, rebuild=True, **kw):
    if rebuild:
        run_rebuild(fx.ctx, fx.cfg)
    return brief.render_html(brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY, **kw))


def _staged(fx, status="staged", text=None, **record):
    folder = fx.data_root / "staging" / "pa"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{DOC}.json").write_text(text or json.dumps({"doc_id": DOC, "profile": "pa", "status": status, "record": record}), encoding="utf-8")


@pytest.fixture(autouse=True)
def nka_on(monkeypatch):
    """What the brief and the page do once NKA is switched on; `test_brief_nka_off.py` has them as they are now."""
    monkeypatch.setattr(allergy_log, "NKA_PRINTS", True)


@pytest.fixture
def afx(fx):
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def test_nothing_recorded_says_so_and_only_the_persons_answer_prints_nka(afx):
    html = _printed(afx, rebuild=False)
    assert NOT_RECORDED in html and "NKA" not in html
    assert _act(afx, "none") == "allergies_none"
    html = _printed(afx, rebuild=False)  # at once, from the files
    assert NKA in html and "not recorded" not in html
    (ev,) = [e for _who, e in events.read(afx.data_root, allergy_log.KINDS, "pa")]
    assert ev["kind"] == "allergies_none" and ev["date"] == DAY
    answer = allergy_log.standing(afx.data_root, "pa").none["id"]
    with pytest.raises(UserError, match="already changed"):
        _act(afx, "undo_none", answer="ev-other")
    _act(afx, "undo_none", answer=answer)
    assert NOT_RECORDED in _printed(afx, rebuild=False)


def test_leaving_the_allergies_out_never_yields_nka(afx):
    _act(afx, "none")
    b = brief.current(afx.data_root, afx.ctx.cache_db, "pa", DAY, hidden=("allergies",))
    assert "NKA" not in brief.render_html(b) and b["sections"]["allergies"]["none_known"] is None


def test_an_allergy_the_person_adds_ends_the_answer_for_good(afx):
    _act(afx, "none")
    _act(afx, "add", substance="Synthetic latex", reaction="rash")
    html = _printed(afx, rebuild=False)
    assert '<td class="full">Synthetic latex</td><td class="full">rash</td>' in html and "NKA" not in html
    assert _printed(afx).count("Synthetic latex") == 1  # not twice once the cache holds it too
    with pytest.raises(UserError, match="is on the list"):
        _act(afx, "none")
    (a,) = allergy_log.standing(afx.data_root, "pa").added
    _act(afx, "remove", allergy=a["id"])
    assert NOT_RECORDED in _printed(afx)  # asked again, never back to the old answer
    _act(afx, "restore", allergy=a["id"])
    assert "Synthetic latex" in _printed(afx)


@pytest.mark.parametrize("certainty", [None, "suspected"])
def test_a_verified_papers_allergy_doubted_or_not_ends_nka(afx, certainty):
    _act(afx, "none")
    _verified(afx, DOC, allergies=[PEANUT | ({"certainty": certainty} if certainty else {})])
    assert allergy_log.standing(afx.data_root, "pa").none is None
    assert "NKA" not in _printed(afx, rebuild=False)  # before Update database has read the paper
    html = _printed(afx)
    assert "Synthetic peanut" in html and "NKA" not in html
    with pytest.raises(UserError, match="names an allergy"):
        _act(afx, "none")


def test_dropping_a_papers_allergy_asks_again(afx):
    _verified(afx, DOC, allergies=[PEANUT])
    rec = json.loads((afx.data_root / "verified" / "pa" / f"{DOC}.json").read_text(encoding="utf-8"))
    key = rowkey.keys(rec, "allergies")[0]

    def drop(ts, status):
        events.append(afx.data_root, "pa", "desktop", events.new(rowdrop.KIND, ts, doc_id=DOC, table="allergies", row=0, row_key=key, status=status))

    drop("2026-11-01T09:00:00Z", "dropped")
    assert NOT_RECORDED in _printed(afx)
    _act(afx, "none")  # said after the drop, so it stands
    assert NKA in _printed(afx)
    drop("2099-01-01T09:00:00Z", "dropped")
    assert NOT_RECORDED in _printed(afx)


def test_a_correction_that_takes_a_papers_allergy_out_asks_again(afx):
    _act(afx, "none")
    _verified(afx, DOC)  # as corrected: the allergy is gone
    events.append(afx.data_root, "pa", "desktop", events.new(rowkey.REVISED, "2099-01-01T09:00:00Z", doc_id=DOC, rows={"lab_results": {"0" * 16: None}}))
    assert NKA in _printed(afx)  # another table's correction says nothing of allergies
    events.append(afx.data_root, "pa", "desktop", events.new(rowkey.REVISED, "2099-01-01T09:00:01Z", doc_id=DOC, rows={"allergies": {"0" * 16: None}}))
    assert NOT_RECORDED in _printed(afx)


@pytest.mark.parametrize("record", [{"allergies": [PEANUT]}, {"med_mentions": [{"name_raw": "Examplecillin", "context": "allergy", "page": 1}]}])
def test_a_paper_waiting_in_review_that_names_an_allergy_holds_nka(afx, record):
    _act(afx, "none")
    _staged(afx, **record)
    assert NOT_CONFIRMED in _printed(afx, rebuild=False)
    _staged(afx, "skipped", **record)  # dismissed: not this person's record
    assert NKA in _printed(afx, rebuild=False)


def test_a_medicine_a_verified_paper_names_as_an_allergy_holds_nka(afx):
    _act(afx, "none")
    _verified(afx, DOC, med_mentions=[{"name_raw": "Examplecillin", "context": "allergy", "page": 1}])
    html = _printed(afx)
    assert "Examplecillin (not confirmed)" in html and "NKA" not in html


@pytest.mark.parametrize("where", ["verified", "staging", "events"])
def test_a_file_that_may_hold_one_and_cant_be_read_holds_nka(afx, where):
    _act(afx, "none")
    if where == "verified":
        _verified(afx, DOC)
        (afx.data_root / "verified" / "pa" / f"{DOC}.json").write_text("half a", encoding="utf-8")
    elif where == "staging":
        _staged(afx, text="half a")
    else:
        path = next((afx.data_root / "events" / "pa").rglob("*.jsonl"))
        path.write_text(path.read_text(encoding="utf-8") + '{"half\n', encoding="utf-8")
    now = allergy_log.standing(afx.data_root, "pa")
    assert now.none and now.unread and not now.nka
    assert NOT_RECORDED in _printed(afx, rebuild=False)


def test_a_paper_that_says_nkda_is_never_the_persons_answer(afx):
    _verified(afx, DOC, notes=[{"page": 1, "text": "NKDA"}])
    assert NOT_CONFIRMED in _printed(afx)


@pytest.mark.parametrize("text", ["none", "NKDA", "NKA", "No known allergies", "no known drug allergies", "N/A"])
def test_typing_none_as_an_allergy_is_refused(afx, text):
    with pytest.raises(UserError, match="press No known allergies"):
        _act(afx, "add", substance=text)


def test_an_added_allergy_reaches_the_cache_and_agents_scrubbed(afx):
    _act(afx, "add", substance="Synthetic latex")
    run_rebuild(afx.ctx, afx.cfg)
    conn = sqlite3.connect(afx.ctx.cache_db)
    assert conn.execute("SELECT substance, basis, doc_id FROM allergies").fetchall() == [("Synthetic latex", "self", None)]
    conn.close()
    shown = json.loads(brief_agent.show(afx.data_root, afx.ctx.cache_db, "pa", today=DAY))["sections"]["allergies"]
    assert [r["substance"] for r in shown["rows"]] == ["Synthetic latex"] and shown["none_known"] is None


# ---- everything that could name one was read, and nothing in it does ----------------------------------------------


LATER, LATEST = "2099-01-01T09:00:00Z", "2099-01-02T09:00:00Z"  # after any answer given while the test runs


def _event(fx, kind, ts=None, **fields):
    events.append(fx.data_root, "pa", "desktop", events.new(kind, ts, **fields))


def _held(fx, message, rebuild=True):
    """NKA neither prints for an answer given before nor can be said now."""
    assert "NKA" not in _printed(fx, rebuild=rebuild)
    with pytest.raises(UserError, match=message):
        _act(fx, "none")


@pytest.mark.parametrize(("record", "message"), [
    ({"notes": [{"page": 1, "text": "Allergies: penicillin (anaphylaxis)"}]}, "a text in your records"),
    ({"notes": [{"page": 1, "text": "I am allergic to penicillin"}], "authored_by": "self"}, "a text in your records"),
    ({"conditions": [{"page": 1, "label": "Allergy to penicillin", "icd10": "Z88.0"}]}, "one of your papers names an allergy"),
    ({"ideas": [{"page": 1, "kind": "allergy", "label": "penicillin", "raised_by": "clinician"}]}, "one of your papers names an allergy"),
    ({"ideas": [{"page": 1, "kind": "allergy", "label": "penicillin", "raised_by": "self"}]}, "one of your papers names an allergy"),
])
def test_an_allergy_anywhere_in_a_verified_paper_holds_nka(afx, record, message):
    _act(afx, "none")
    _verified(afx, DOC, **record)
    _held(afx, message)


def test_a_bare_none_under_its_title_doesnt_hold_nka(afx):
    _act(afx, "none")
    _verified(afx, DOC, notes=[{"page": 1, "section": "Allergies", "text": "None"}, {"page": 1, "section": "Plan", "text": "Recheck iron."}])
    assert NKA in _printed(afx)


@pytest.mark.parametrize("idea", [{"raised_by": "ai"}, {"raised_by": "self", "ruled_out_by": "clinician"}])
def test_an_ais_idea_of_an_allergy_and_one_ruled_out_are_asked_about(afx, idea):
    _act(afx, "none")
    _verified(afx, DOC, ideas=[{"page": 1, "kind": "allergy", "label": "penicillin", **idea}])
    _held(afx, "a text in your records")
    _answer_all(afx)
    assert NKA in _printed(afx)


def test_why_an_allergen_was_ruled_out_is_read(afx):
    from diagnoser import possibilities

    _act(afx, "none")
    possibilities.act(afx.data_root, "pa", {"action": "rule_out", "scope": "allergen", "label": "Latex", "basis": "owner_experience", "reason": "It was the penicillin"}, "desktop")
    (m,) = allergy_log.standing(afx.data_root, "pa").mentions
    assert "Latex" in m["text"] and "It was the penicillin" in m["text"] and "NKA" not in _printed(afx)
    _answer_all(afx)
    assert NKA in _printed(afx)


@pytest.mark.parametrize("line", ["Peanut IgE 12 H", "Rash with sulfa 2010"])
def test_a_line_left_out_of_a_paper_in_review_is_read(afx, line):
    _act(afx, "none")
    _staged(afx)
    path = afx.data_root / "staging" / "pa" / f"{DOC}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(data | {"unread_lines": [{"page": 1, "line": "Sodium 140"}, {"page": 1}]}), encoding="utf-8")
    assert allergy_log.standing(afx.data_root, "pa").nka
    path.write_text(json.dumps(data | {"unread_lines": [{"page": 1, "line": line, "name": "Peanut IgE", "value": "12"}]}), encoding="utf-8")
    (m,) = allergy_log.standing(afx.data_root, "pa").mentions
    assert m["text"] == line


def test_a_stop_reason_that_tells_an_allergic_reaction_holds_nka(afx):
    _act(afx, "none")
    _item(afx, 1, "Examplecillin", stop="2026-10-05", stop_reason="allergic reaction, throat swelling")
    html = _printed(afx)
    assert "throat swelling" in html and "NKA" not in html
    _held(afx, "a text in your records", rebuild=False)


@pytest.mark.parametrize(("kind", "fields"), [
    ("issue_reported", {"issue_id": "is-1", "issue": "Sore hands", "notes": "I'm allergic to latex gloves"}),
    ("checkin_logged", {"issue_id": "is-1", "severity": 3, "note": "Hives after the new cream"}),
    ("issue_answered", {"issue_id": "is-1", "answers": {"q1": {"question": "Any drug allergies?", "answer": "yes", "detail": "penicillin"}}}),
    ("phone_note", {"via": "phone", "response_id": "r1", "note": "Possible allergy to shrimp"}),
    ("a_kind_from_a_newer_version", {"said": "allergic to shrimp"}),
])
def test_what_the_person_logs_is_read_too(afx, kind, fields):
    _act(afx, "none")
    _event(afx, kind, **fields)
    now = allergy_log.standing(afx.data_root, "pa")
    assert now.none and not now.nka and len(now.mentions) == 1


def test_an_agents_question_holds_nothing_until_it_is_answered(afx):
    _act(afx, "none")
    _event(afx, "clarify_proposed", by="agent", questions=[{"question": "Are you allergic to latex?"}])
    assert allergy_log.standing(afx.data_root, "pa").nka


def test_the_persons_own_question_for_the_doctor_is_read_too(afx):
    _act(afx, "none")
    brief_agent.save_owner_questions(afx.data_root, "pa", ["Is my penicillin allergy still real?"])
    assert not allergy_log.standing(afx.data_root, "pa").nka


def test_a_checked_paper_that_isnt_on_this_computer_counts_as_unread(afx):
    _act(afx, "none")
    _event(afx, "document_verified", doc_id=DOC, revision=1)
    now = allergy_log.standing(afx.data_root, "pa")
    assert now.none and not now.nka and "isn't on this computer" in now.unread[0]["text"]
    _held(afx, "isn't on this computer")
    _verified(afx, DOC)  # Drive brought it
    assert allergy_log.standing(afx.data_root, "pa").nka


@pytest.mark.parametrize("status", ["staged", "needs_review"])
def test_a_paper_whose_reading_was_refused_counts_as_unread(afx, status):
    _act(afx, "none")
    folder = afx.data_root / "staging" / "pa"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{DOC}.json").write_text(json.dumps({"doc_id": DOC, "profile": "pa", "status": status, "rejected": [{"at": DAY}]}), encoding="utf-8")
    _held(afx, "couldn't be read: A paper wasn't read", rebuild=False)


def test_the_saved_draft_of_a_paper_in_review_is_read(afx):
    _act(afx, "none")
    _staged(afx, med_mentions=[{"name_raw": "Examplecillin", "context": "med_list", "page": 1}])
    assert allergy_log.standing(afx.data_root, "pa").nka
    review.save_draft(afx.data_root, "pa", DOC, {"med-0-name_raw": "Examplecillin", "med-0-context": "allergy"})
    _held(afx, "waits in Review names an allergy", rebuild=False)


def test_what_a_second_model_read_of_a_paper_in_review_is_read(afx):
    _act(afx, "none")
    _staged(afx)
    path = afx.data_root / "staging" / "pa" / f"{DOC}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(data | {"checks": [{"kind": "second_model_also", "table": "allergies", "second": {"substance": "Latex"}}]}), encoding="utf-8")
    assert not allergy_log.standing(afx.data_root, "pa").nka


# ---- once ended, an answer stays ended ---------------------------------------------------------------------------


@pytest.mark.parametrize("record", [
    {"med_mentions": [{"name_raw": "Examplecillin", "context": "allergy", "page": 1}]},
    {"conditions": [{"label": "Allergy to penicillin", "page": 1}]},
    {"notes": [{"text": "Allergies: penicillin", "page": 1}]},
])
def test_dropping_the_row_that_named_an_allergy_doesnt_bring_the_answer_back(afx, record):
    _act(afx, "none")
    _verified(afx, DOC, **record)
    ((table, rows),) = record.items()
    rec = json.loads((afx.data_root / "verified" / "pa" / f"{DOC}.json").read_text(encoding="utf-8"))
    _event(afx, rowdrop.KIND, LATER, doc_id=DOC, table=table, row=0, row_key=rowkey.keys(rec, table)[0], status="dropped")
    assert NOT_RECORDED in _printed(afx) and allergy_log.standing(afx.data_root, "pa").asks
    _act(afx, "none")
    assert NKA in _printed(afx)


def test_correcting_or_verifying_an_allergy_away_doesnt_bring_the_answer_back(afx):
    was = {"doc_id": DOC, "revision": 1, "conditions": [{"label": "Allergy to penicillin", "page": 1}]}
    _act(afx, "none")
    _verified(afx, DOC, revision=2, conditions=[{"label": "Asthma", "page": 1}])
    assert allergy_log.standing(afx.data_root, "pa").nka
    _staged(afx, "verified", conditions=[{"label": "Asthma", "page": 1}])
    path = afx.data_root / "staging" / "pa" / f"{DOC}.json"
    staging = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(staging | {"revisions": [was]}), encoding="utf-8")
    _event(afx, rowkey.REVISED, LATER, doc_id=DOC, revision=2, rows={"conditions": {"0" * 16: "1" * 16}})
    assert allergy_log.standing(afx.data_root, "pa").none is None  # what it said before is kept, and named one
    _act(afx, "none")
    assert allergy_log.standing(afx.data_root, "pa").nka
    # Read with an allergy that the person took out on the Review screen.
    path.write_text(json.dumps(staging | {"record": was}), encoding="utf-8")
    _event(afx, rowkey.REVISED, LATEST, doc_id=DOC, revision=3, rows={})
    assert allergy_log.standing(afx.data_root, "pa").none is None


def test_a_correction_whose_old_version_is_gone_ends_the_answer(afx):
    _act(afx, "none")
    _verified(afx, DOC, revision=2)
    _event(afx, rowkey.REVISED, LATER, doc_id=DOC, revision=2, rows={"notes": {"0" * 16: None}})
    assert allergy_log.standing(afx.data_root, "pa").none is None


def test_dismissing_the_paper_that_named_an_allergy_doesnt_bring_the_answer_back(afx):
    _act(afx, "none")
    _staged(afx, allergies=[PEANUT])
    review.dismiss(afx.data_root, "pa", DOC, "desktop", now=LATER)
    assert NOT_RECORDED in _printed(afx, rebuild=False)
    _act(afx, "none")
    assert NKA in _printed(afx, rebuild=False)


def test_undo_ends_every_answer_before_it(afx):
    """Two computers each hold an answer; taking one back never leaves the other standing."""
    first, second = events.new(allergy_log.NONE, "2026-11-01T09:00:00Z", date=DAY), events.new(allergy_log.NONE, "2026-11-01T09:00:05Z", date=DAY)
    undo = events.new(allergy_log.NONE_UNDONE, "2026-11-01T10:00:00Z", answer=first["id"])
    assert allergy_log.replay([first, second, undo]).none is None
    again = events.new(allergy_log.NONE, "2026-11-01T11:00:00Z", date=DAY)
    assert allergy_log.replay([first, second, undo, again]).none["id"] == again["id"]


# ---- a FHIR export's allergy with no name in words ---------------------------------------------------------------


def _import(fx, *resources):
    before = {p.name for p in (fx.data_root / "verified" / "pa").glob("*.json")}
    bundle = fhir_bundle()
    bundle["entry"] = [e for e in bundle["entry"] if e["resource"]["resourceType"] == "Patient"] + [{"resource": r} for r in resources]
    (fx.data_root / "inbox" / "coded.json").write_text(json.dumps(bundle), encoding="utf-8")
    assert fhir.run_import(fx.data_root, "desktop", today=DAY).imported == 1
    (name,) = {p.name for p in (fx.data_root / "verified" / "pa").glob("*.json")} - before
    return fx.data_root / "verified" / "pa" / name


CODED = {"resourceType": "AllergyIntolerance", "code": {"coding": [{"system": fhir.RXNORM, "code": "7980"}]}}


@pytest.mark.parametrize("version", [6, 7])
@pytest.mark.parametrize(("resource", "table", "name"), [
    (CODED, "allergies", "unnamed allergy (RxNorm 7980)"),
    ({"resourceType": "AllergyIntolerance", "reaction": [{"substance": {"text": "Latex"}}]}, "allergies", "Latex"),
    ({"resourceType": "AllergyIntolerance"}, "allergies", "unnamed allergy"),
    ({"resourceType": "Condition", "code": {"coding": [{"system": fhir.ICD10[0], "code": "Z88.0"}]}}, "conditions", "Allergy (ICD-10 Z88.0)"),
])
def test_an_imported_allergy_with_no_name_is_kept_and_holds_nka(fx, resource, table, name, version):
    path = _import(fx, resource)
    (row,) = json.loads(path.read_text(encoding="utf-8"))[table]
    assert row["label" if table == "conditions" else "substance"] == name
    _held(fx, "names an allergy")
    # The same export, imported before such a row was kept: its original still tells.
    rec = json.loads(path.read_text(encoding="utf-8")) | {"extractor_version": f"fhir-import-{version}", table: []}
    path.write_text(json.dumps(rec), encoding="utf-8")
    _held(fx, "may name an allergy")  # with no row to drop there, it is asked about on Briefs
    (m,) = allergy_log.standing(fx.data_root, "pa").mentions
    assert name in m["text"] and "left out when it was imported" in m["detail"]
    # Without the original nobody can know, so it counts as unread.
    for old in (fx.data_root / "imports" / "pa" / "fhir").rglob("*.json"):
        old.unlink()
    _held(fx, "its original is gone")


def test_an_import_that_says_no_known_allergies_neither_holds_nka_nor_answers(fx):
    path = _import(fx, {"resourceType": "AllergyIntolerance", "code": {"coding": [{"system": "http://snomed.info/sct", "code": "716186003"}]}})
    assert json.loads(path.read_text(encoding="utf-8"))["allergies"][0]["substance"] == "No known allergies"
    assert NOT_RECORDED in _printed(fx)
    _act(fx, "none")
    assert NKA in _printed(fx)


@pytest.mark.parametrize("coding", [{"system": "http://snomed.info/sct", "code": "91936005"}, {"system": fhir.ICD10[0], "code": "Z87.892"}, {"system": "urn:x", "code": "q1"}])
@pytest.mark.parametrize("old", [False, True])
def test_a_condition_with_a_code_and_no_words_counts_as_not_read(fx, coding, old):
    _act(fx, "none")
    path = _import(fx, {"resourceType": "Condition", "code": {"coding": [coding]}})
    if old:  # imported before such a condition was kept
        rec = {k: v for k, v in json.loads(path.read_text(encoding="utf-8")).items() if k not in ("notes", "conditions")}
        path.write_text(json.dumps(rec | {"extractor_version": "fhir-import-7"}), encoding="utf-8")
    assert "NKA" not in _printed(fx)
    now = allergy_log.standing(fx.data_root, "pa")
    if now.mentions:
        assert coding["code"] in now.mentions[0]["text"]
        _act(fx, "not_mine", sentence=now.mentions[0]["key"])
        assert allergy_log.standing(fx.data_root, "pa").nka
    else:
        assert now.recorded and coding["code"] == "Z87.892"


@pytest.mark.parametrize("old", [0, 6, 8])
@pytest.mark.parametrize(("more", "word"), [
    ({"code": {"text": "No known allergies"}, "reaction": [{"substance": {"text": "Latex"}, "manifestation": [{"text": "rash"}]}]}, "Latex"),
    ({"code": {"coding": [{"system": "http://snomed.info/sct", "code": "716186003"}]}, "reaction": [{"substance": {"text": "Latex"}}]}, "Latex"),
    ({"code": {"text": "No known drug allergies"}, "note": [{"text": "Trouble with latex"}]}, "latex"),
    ({"code": {"text": "No known allergies"}, "reaction": [{"description": "Collapsed after latex"}]}, "latex"),
    ({"code": {"text": "No known allergies"}, "reaction": [{"note": [{"text": "Trouble with latex"}]}]}, "latex"),
    ({"code": {"text": "No known allergies"}, "reaction": [{"manifestation": [{"coding": [{"system": "http://snomed.info/sct", "code": "39579001"}]}]}]}, "39579001"),
    ({"code": {"text": "NKA", "coding": [{"system": fhir.RXNORM, "code": "7980"}]}}, "7980"),
    ({"code": {"coding": [{"system": "http://snomed.info/sct", "code": "716186003", "display": "No known allergies"}, {"system": fhir.RXNORM, "code": "7980", "display": "Latex"}]}}, "Latex"),
    ({"code": {"coding": [{"system": "http://snomed.info/sct", "code": "716186003", "display": "No known allergies"}, {"system": "urn:x", "code": "q1", "display": "Latex"}]}}, "Latex"),
])
def test_what_stands_beside_a_no_known_allergies_code_is_an_allergy_to_check(fx, more, word, old):
    _act(fx, "none")
    path = _import(fx, {"resourceType": "AllergyIntolerance", **more})
    (row,) = json.loads(path.read_text(encoding="utf-8"))["allergies"]
    assert (word in row["substance"] and row["certainty"] == "suspected") or word in row["reaction"]
    if old:  # as versions before kept it: the "none" alone
        rec = json.loads(path.read_text(encoding="utf-8")) | {"extractor_version": f"fhir-import-{old}", "allergies": [{"substance": "No known allergies", "basis": "clinician"}]}
        path.write_text(json.dumps(rec), encoding="utf-8")
        assert word in allergy_log.standing(fx.data_root, "pa").mentions[0]["text"]
    assert "NKA" not in _printed(fx)
    if not old:  # as version 8 kept it: what is on its list isn't asked about a second time
        path.write_text(path.read_text(encoding="utf-8").replace(fhir.EXTRACTOR_VERSION, "fhir-import-8"), encoding="utf-8")
        assert not any("left out" in m["detail"] for m in allergy_log.standing(fx.data_root, "pa").mentions)


def test_an_older_import_that_only_says_none_by_its_code_holds_nothing(fx):
    path = _import(fx, {"resourceType": "AllergyIntolerance", "code": {"coding": [{"system": "http://snomed.info/sct", "code": "160244002"}]}})
    path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text(encoding="utf-8")).items() if k != "allergies"} | {"extractor_version": "fhir-import-6"}), encoding="utf-8")
    assert not allergy_log.standing(fx.data_root, "pa").held


def test_importing_the_same_file_again_settles_an_old_import_whose_original_was_gone(fx):
    path = _import(fx, CODED)
    (raw,) = (fx.data_root / "imports" / "pa" / "fhir").rglob("*.json")
    data = raw.read_bytes()
    raw.unlink()
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"extractor_version": "fhir-import-6", "allergies": []}), encoding="utf-8")
    assert allergy_log.standing(fx.data_root, "pa").unread
    (fx.data_root / "inbox" / "again.json").write_bytes(data)
    fhir.run_import(fx.data_root, "desktop", today=DAY)
    now = allergy_log.standing(fx.data_root, "pa")
    assert not now.unread and "RxNorm 7980" in now.mentions[0]["text"]


# ---- nothing said of an allergy is interpreted, and an answer is for one place and one text -------------------------


def _answer_all(fx):
    for m in allergy_log.standing(fx.data_root, "pa").mentions:
        assert not allergy_log.standing(fx.data_root, "pa").nka
        _act(fx, "not_mine", sentence=m["key"])


@pytest.mark.parametrize("note", [
    {"text": "Allergies: NKDA, latex"}, {"text": "No known drug allergies. Foods: peanuts, shellfish"}, {"text": "Allergies: none\nPenicillin"},
    *({"section": title, "text": "Sulfa, penicillin"} for title in ("ALLERGIES/ADVERSE REACTIONS", "Allergies (reviewed)", "Allergy information", "Patient allergies"))])
def test_a_denial_with_more_beside_it_holds_nka(afx, note):
    _act(afx, "none")
    _verified(afx, DOC, notes=[{"page": 1, **note}])
    _held(afx, "a text in your records")


@pytest.mark.parametrize("detail", ["just penicillin", "but not sure", None])
def test_an_answer_to_a_question_about_allergies_is_read_whatever_it_says(afx, detail):
    _act(afx, "none")
    _event(afx, "issue_answered", issue_id="is-1", answers={"q": {"question": "Any drug allergies?", "answer": "no"} | ({"detail": detail} if detail else {})})
    (m,) = allergy_log.standing(afx.data_root, "pa").mentions
    assert m["text"].startswith("Any drug allergies? \u00b7 no") and (detail or "") in m["text"]
    _answer_all(afx)
    assert allergy_log.standing(afx.data_root, "pa").nka


def test_nka_prints_only_when_the_last_mention_was_answered(afx):
    """Every kind of record at once, each with a denial that something follows."""
    _act(afx, "none")
    text = "No known allergies. Rash with latex"
    _verified(afx, DOC, notes=[{"page": 1, "text": text}, {"page": 1, "text": text}, {"page": 2, "section": "Allergies", "text": "see list"}, {"page": 2, "section": "Plan", "text": "Rest."}],
              follow_ups=[{"page": 1, "text": text}], conditions=[{"page": 1, "label": "Non-allergic rhinitis"}], med_mentions=[{"page": 1, "name_raw": "Examplecillin", "context": "stopped", "sig_raw": text}],
              imaging_studies=[{"page": 1, "modality": "CT", "impression": text}], symptoms=[{"title": "Zindle", "status": "active", "detail": text}], lab_results=[{"page": 1, "analyte_raw": "Zindle", "value_text": text}])
    _event(afx, "checkin_logged", issue_id="is-1", severity=3, note=text)
    _event(afx, "phone_note", via="phone", response_id="r1", note=text)
    brief_agent.save_owner_questions(afx.data_root, "pa", ["Is it an allergy?"])
    assert len(allergy_log.standing(afx.data_root, "pa").mentions) == 12
    _answer_all(afx)
    assert allergy_log.standing(afx.data_root, "pa").nka and NKA in _printed(afx)


def test_the_same_words_about_a_second_medicine_ask_again(afx):
    _act(afx, "none")
    _item(afx, 1, "Examplecillin", stop="2026-10-05", stop_reason="allergic reaction")
    _answer_all(afx)
    assert NKA in _printed(afx)
    _item(afx, 2, "Othersulfa", stop="2026-11-05", stop_reason="allergic reaction")
    (m,) = allergy_log.standing(afx.data_root, "pa").mentions
    assert "Othersulfa" in m["detail"] and "NKA" not in _printed(afx)


def test_the_same_words_in_another_section_or_paper_ask_again(afx):
    _act(afx, "none")
    mother = {"page": 1, "section": "Mother", "text": "Allergic to latex."}
    _verified(afx, DOC, notes=[mother])
    _answer_all(afx)
    assert allergy_log.standing(afx.data_root, "pa").nka
    _verified(afx, DOC, revision=2, notes=[mother, {"page": 1, "section": "Patient", "text": "Allergic to latex."}])
    (m,) = allergy_log.standing(afx.data_root, "pa").mentions
    assert m["detail"].startswith("Patient")
    _answer_all(afx)
    _verified(afx, "e000000000000002", notes=[mother])
    assert len(allergy_log.standing(afx.data_root, "pa").mentions) == 1


def test_a_change_far_into_a_long_text_asks_again_and_ends_the_answer(afx):
    start = "Mother is allergic to latex and " + "was seen for a long list of other things and " * 30
    _act(afx, "none")
    _verified(afx, DOC, notes=[{"page": 1, "text": start + "the patient is well"}])
    _answer_all(afx)
    assert allergy_log.standing(afx.data_root, "pa").nka
    now = {"page": 1, "text": start + "the patient is allergic to penicillin"}
    _verified(afx, DOC, revision=2, notes=[now])
    (m,) = allergy_log.standing(afx.data_root, "pa").mentions
    shown = "".join(p for p, _hit in m["shown"])
    assert "latex" in shown and "penicillin" in shown and len(shown) < 600 and "".join(p for p, _hit in m["whole"]) == now["text"]
    # Corrected to the long text it had before: what differs lies past where a cut would have been.
    _answer_all(afx)
    _staged(afx, "verified", notes=[now])
    _verified(afx, DOC, revision=3, notes=[{"page": 1, "text": start + "the patient is well"}])
    path = afx.data_root / "staging" / "pa" / f"{DOC}.json"
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"revisions": [{"revision": 2, "notes": [now | {"text": now["text"] + "."}]}]}), encoding="utf-8")
    _event(afx, rowkey.REVISED, LATER, doc_id=DOC, revision=3, rows={"notes": {"0" * 16: "1" * 16}})
    assert allergy_log.standing(afx.data_root, "pa").none is None


def _auto_read(fx, checks=(), **record):
    _verified(fx, DOC, **record)
    path = fx.data_root / "verified" / "pa" / f"{DOC}.json"
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec.pop("verified_at", None)
    path.write_text(json.dumps(rec | {"reading": {"reader": "r", "model": "m", "prompt_version": "p", "checks_version": "c", "lab_key": "x", "checks": list(checks)}}), encoding="utf-8")
    _staged(fx, "auto_read", **record)
    path = fx.data_root / "staging" / "pa" / f"{DOC}.json"
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"checks": list(checks)}), encoding="utf-8")


def test_a_paper_read_automatically_is_held_by_its_second_reading_and_its_draft(afx):
    record = {"lab_results": [{"analyte_raw": "Sodium", "value_raw": "140", "page": 1}], "med_mentions": [{"name_raw": "Examplecillin", "context": "med_list", "page": 1}]}
    _act(afx, "none")
    _auto_read(afx, **record)
    assert allergy_log.standing(afx.data_root, "pa").nka
    _auto_read(afx, [{"kind": "second_model_also", "table": "allergies", "second": {"substance": "Latex"}}], **record)
    assert allergy_log.standing(afx.data_root, "pa").waiting
    _auto_read(afx, **record)
    review.save_draft(afx.data_root, "pa", DOC, {"med-0-name_raw": "Examplecillin", "med-0-context": "allergy"})
    assert allergy_log.standing(afx.data_root, "pa").waiting


def test_a_draft_that_changes_nothing_isnt_a_second_mention(afx):
    _staged(afx, notes=[{"page": 1, "section": "Plan", "text": "No rash."}])
    review.save_draft(afx.data_root, "pa", DOC, {"note-0-section": "Plan", "note-0-text": "No rash."})
    assert len(allergy_log.standing(afx.data_root, "pa").mentions) == 1
    review.save_draft(afx.data_root, "pa", DOC, {"note-0-section": "Plan", "note-0-text": "Rash with latex."})
    assert len(allergy_log.standing(afx.data_root, "pa").mentions) == 2


# ---- papers that couldn't be read, and papers nobody sent to be read ------------------------------------------------


def _refused(fx):
    folder = fx.data_root / "staging" / "pa"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{DOC}.json").write_text(json.dumps({"doc_id": DOC, "profile": "pa", "status": "needs_review", "rejected": [{"at": DAY}]}), encoding="utf-8")


def test_a_paper_opened_again_elsewhere_with_no_checked_copy_here_counts_as_unread(afx):
    _event(afx, "document_verified", "2026-01-01T09:00:00Z", doc_id=DOC, revision=1)
    _event(afx, "document_reopened", "2026-01-02T09:00:00Z", doc_id=DOC, revision=1)
    _staged(afx)
    (u,) = allergy_log.standing(afx.data_root, "pa").unread
    assert "isn't on this computer" in u["text"] and u["links"]


def test_a_checked_paper_that_never_comes_is_settled_by_the_person_until_it_is_checked_again(afx):
    _act(afx, "none")
    _event(afx, "document_verified", "2026-01-01T09:00:00Z", doc_id=DOC, revision=1)
    _held(afx, "isn't on this computer")
    _act(afx, "not_mine", sentence=allergy_log.standing(afx.data_root, "pa").unread[0]["key"])
    assert NKA in _printed(afx)
    _event(afx, rowkey.REVISED, "2026-01-02T09:00:00Z", doc_id=DOC, revision=2, rows={})
    assert allergy_log.standing(afx.data_root, "pa").unread


def test_every_reason_says_what_to_do_and_leads_to_where(afx):
    _act(afx, "none")
    _refused(afx)
    _event(afx, "document_verified", doc_id="e000000000000002", revision=1)
    _verified(afx, "e000000000000003", source_kind="fhir", extractor_version="fhir-import-6")
    (afx.data_root / "verified" / "pa" / "e000000000000004.json").write_text("half a", encoding="utf-8")
    path = next((afx.data_root / "events" / "pa").rglob("*.jsonl"))
    path.write_text(path.read_text(encoding="utf-8") + '{"half\n', encoding="utf-8")
    unread = allergy_log.standing(afx.data_root, "pa").unread
    assert len(unread) == 5 and all(u["links"] for u in unread)
    for u in unread:  # what only the person can still read, they can answer for; nothing else
        if "key" in u:
            _act(afx, "not_mine", sentence=u["key"])
    now = allergy_log.standing(afx.data_root, "pa")
    assert len(now.unread) == 2 and len(now.not_mine) == 3 and not now.nka


def test_papers_nobody_sent_to_be_read_are_counted_and_hold_nothing(fx):
    from diagnoser import inventory

    assert allergy_log.not_read(fx.data_root, "pa") == 0  # nothing scanned yet
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    _act(fx, "none")
    before = allergy_log.not_read(fx.data_root, "pa")
    assert before and allergy_log.standing(fx.data_root, "pa").nka
    inv = inventory.Inventory.load_or_empty(fx.data_root / "private" / "inventory.json")
    owners = inventory.root_owners(fx.data_root)
    doc_id = next(d for d, e in inv.entries.items() if e.is_document and not e.missing and inventory.profile_of(e, owners) == "pa")
    _verified(fx, doc_id)
    assert allergy_log.not_read(fx.data_root, "pa") == before - 1
    (fx.data_root / "private" / "inventory.json").write_text("half a", encoding="utf-8")
    assert allergy_log.not_read(fx.data_root, "pa") is None


# ---- the page ----------------------------------------------------------------------------------------------------


@pytest.fixture
def page(afx):
    state = ServeState(ctx=afx.ctx, port=PORT, mode="real")
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return afx, client


def test_the_question_is_on_the_page_and_the_preview_until_answered(page):
    _, client = page
    for url in ("/briefs?profile=pa", "/briefs/pa/preview"):
        html = client.get(url).text
        assert "Any allergies?" in html and "No known allergies" in html and "Add an allergy" in html
    r = client.post("/briefs/pa/allergies", data={"action": "none", "return_to": "preview", "hide": "labs", "view": "printed"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/briefs/pa/preview?hide=labs&view=printed#allergies"
    html = client.get("/briefs/pa/preview").text
    assert NKA in html and "Any allergies?" not in html
    html = client.get("/briefs?profile=pa").text
    assert f"You said on {date.today().isoformat()}: no known allergies." in html and "Any allergies?" not in html
    ident = re.search(r'name="answer" value="([^"]+)"', html).group(1)
    r = client.post("/briefs/pa/allergies", data={"action": "undo_none", "answer": ident}, headers=POST)
    assert r.headers["location"] == "/briefs?profile=pa&msg=allergies_none_undone#allergies"
    assert "Any allergies?" in client.get("/briefs/pa/preview").text


def test_adding_taking_off_and_putting_back_on_the_page(page):
    _, client = page
    r = client.post("/briefs/pa/allergies", data={"action": "add", "substance": "none", "reaction": "typed"}, headers=POST)
    assert r.status_code == 422 and "press No known allergies" in r.text and 'value="typed"' in r.text
    assert client.post("/briefs/pa/allergies", data={"action": "add", "substance": "Synthetic latex"}, headers=POST).status_code == 303
    html = client.get("/briefs?profile=pa&msg=allergy_added").text
    assert "Allergy added." in html and "Any allergies?" not in html and "Take off" in html
    hit = client.post("/search", data={"q": "latex", "profile": "pa"}, headers=POST).text
    assert "added on Briefs" in hit
    ident = re.search(r'name="allergy" value="([^"]+)"', html).group(1)
    client.post("/briefs/pa/allergies", data={"action": "remove", "allergy": ident}, headers=POST)
    html = client.get("/briefs?profile=pa").text
    assert "Any allergies?" in html and "Put back" in html


def test_the_page_says_why_nka_is_held(page):
    fx, client = page
    _act(fx, "none")
    _staged(fx, allergies=[PEANUT])
    assert "names an allergy. Check that paper" in client.get("/briefs?profile=pa").text
    _staged(fx, text="half a")
    html = client.get("/briefs?profile=pa").text
    assert "A saved document can&#39;t be opened." in html and 'href="/setup/restore/review"' in html


def test_the_person_can_say_a_text_isnt_an_allergy_of_theirs_and_take_it_back(page):
    fx, client = page
    _act(fx, "none")
    _verified(fx, DOC, doc_type="clinic_note", notes=[{"page": 1, "text": "Mother is allergic to latex."}])
    html = client.get("/briefs?profile=pa").text
    assert 'Mother is <mark class="hit">allergic</mark> to latex.' in html and f'href="/review/pa/{DOC}/rows">clinic note, 2025-05-01</a>' in html
    assert "This isn't an allergy of mine</button>" in html
    r = client.post("/briefs/pa/allergies", data={"action": "none"}, headers=POST)
    assert r.status_code == 422 and "a text in your records may name an allergy" in r.text  # said at once
    key = re.search(r'name="sentence" value="([0-9a-f]{16})"', html).group(1)
    r = client.post("/briefs/pa/allergies", data={"action": "not_mine", "sentence": key}, headers=POST)
    assert r.headers["location"] == "/briefs?profile=pa&msg=allergy_not_mine#allergies"
    assert NKA in _printed(fx)
    assert "latex" not in json.dumps([e for _who, e in events.read(fx.data_root, allergy_log.KINDS, "pa")])  # named by a hash, never quoted
    assert "Not an allergy of yours (1)" in client.get("/briefs?profile=pa").text
    client.post("/briefs/pa/allergies", data={"action": "undo_not_mine", "sentence": key}, headers=POST)
    assert NOT_CONFIRMED in _printed(fx)
    r = client.post("/briefs/pa/allergies", data={"action": "not_mine", "sentence": "0" * 16}, headers=POST)
    assert r.status_code == 422 and "that text changed" in r.text


@pytest.mark.parametrize("record", [{"allergies": [PEANUT]}, {"conditions": [{"page": 1, "label": "Latex allergy"}]}])
def test_a_recorded_allergy_is_settled_on_its_paper_never_here(page, record):
    fx, client = page
    _verified(fx, DOC, **record)
    html = client.get("/briefs?profile=pa").text  # before the database has it
    assert "This isn't an allergy of mine" not in html and f'href="/review/pa/{DOC}/rows"' in html


def test_the_page_groups_by_paper_and_offers_one_button_each(page):
    fx, client = page
    long = "Seen today and feels well. " * 40
    _verified(fx, DOC, doc_type="clinic_note", notes=[{"page": 1, "section": "Allergies", "text": "NKDA, latex"}, {"page": 2, "text": f"{long}Rash with sulfa. {long}"}])
    _event(fx, "checkin_logged", issue_id="is-1", severity=3, note="Hives <b>again</b>")
    html = client.get("/briefs?profile=pa").text
    at = html.index('<section id="allergies">')
    box = html[at:html.index("</section>", at)]
    assert box.count("This isn't an allergy of mine</button>") == 3 and "checkbox" not in box and "all of" not in box.casefold()
    assert box.count(f'href="/review/pa/{DOC}/rows">clinic note') == 1 and "Allergies, page 1" in box and "What you logged: a check-in" in box
    assert '<mark class="hit">Rash</mark> with sulfa.' in box and box.count("Show the whole text") == 1 and "&lt;b&gt;again" in box


def test_a_paper_whose_reading_keeps_being_refused_is_settled_on_the_page(page):
    fx, client = page
    _act(fx, "none")
    _refused(fx)
    html = client.get("/briefs?profile=pa").text
    assert "Read it yourself" in html and 'href="/setup/run/extract#waiting"' in html
    key = re.search(r'name="sentence" value="([0-9a-f]{16})"', html).group(1)
    assert client.post("/briefs/pa/allergies", data={"action": "not_mine", "sentence": key}, headers=POST).status_code == 303
    assert NKA in _printed(fx)


def test_the_papers_not_read_are_told_beside_the_question_and_beside_nka(page, monkeypatch):
    fx, client = page
    monkeypatch.setattr(allergy_log, "not_read", lambda *_: 3)
    said = "3 papers that were found haven't been read yet"
    for url in ("/briefs?profile=pa", "/briefs/pa/preview"):
        assert said in unescape(client.get(url).text)
    _act(fx, "none")
    for url in ("/briefs?profile=pa", "/briefs/pa/preview"):
        assert said in unescape(client.get(url).text)
    assert said not in _printed(fx)  # never on the paper itself
    monkeypatch.setattr(allergy_log, "not_read", lambda *_: 0)
    assert "been read yet" not in client.get("/briefs/pa/preview").text


def test_another_site_cant_answer(page):
    fx, client = page
    assert client.post("/briefs/pa/allergies", data={"action": "none"}, headers={"Origin": "http://evil.example"}).status_code == 403
    assert not events.read(fx.data_root, allergy_log.KINDS, "pa")


@pytest.mark.parametrize("url", ["/briefs?profile=pa", "/briefs/pa/preview"])
def test_the_papers_are_read_once_for_a_page(page, monkeypatch, url):
    fx, client = page
    _verified(fx, DOC, notes=[{"page": 1, "text": "Rash with sulfa."}])
    run_rebuild(fx.ctx, fx.cfg)
    calls = []
    for owner, name in ((allergy_log, "_Papers"), (allergy_words, "parts")):
        monkeypatch.setattr(owner, name, lambda *a, _real=getattr(owner, name), _name=name, **k: (calls.append(_name), _real(*a, **k))[1])
    assert client.get(url).status_code == 200
    assert sorted(calls) == ["_Papers", "parts"]


def test_saving_a_brief_reads_the_papers_once(afx, monkeypatch):
    calls = []
    real = allergy_log._Papers
    monkeypatch.setattr(allergy_log, "_Papers", lambda *a: (calls.append(1), real(*a))[1])
    monkeypatch.setattr(brief, "_printed", lambda _path: _two_pages())
    brief.render(afx.cfg, afx.ctx.cache_db, "pa", DAY)
    assert len(calls) == 1


def _two_pages():
    """A PDF that never fits, so every size is tried."""
    from diagnoser.pdflib import pymupdf

    with pymupdf.open() as doc:
        doc.new_page()
        doc.new_page()
        return doc.tobytes()
