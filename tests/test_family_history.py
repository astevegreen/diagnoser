"""Family history, from the reading to the owner's pages and the agents' views.

What matters most: a relative is never named or dated, and their illness never reads as the person's own; one the
document says they don't have never reads as one they have."""

import json
import sqlite3

import pytest
from conftest import confirm_settings
from dx_scenario import ISSUE, TODAY, rebuild, scenario
from test_measurements import POST, _client, _form, _page, _save, _text, _verified

from diagnoser import (
    contract, differential_record, evidence, extract, family, fhir, inventory, possibilities, query, records,
    review_files, review_save, review_screen, rowkey, trends,
)
from diagnoser.checks import check_family, check_own_conditions
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER, _digital_pdf, write_demo_visit
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild
from diagnoser.scrub import Scrubber
from diagnoser.transcribe import FakeTranscriber

VISIT = "d0000000000000f1"
KIN_NAME = "Marvella"


def _kin(relation="mother", condition="Type 2 diabetes", status="present", **more):
    return {"page": 1, "relation": relation, "condition": condition, "status": status} | more


# ---- which relative, and which age -------------------------------------------------------------------------------


@pytest.mark.parametrize("text, kept", [
    ("Mother", "mother"), (f"Mother ({KIN_NAME})", "mother"), (f"{KIN_NAME}, maternal aunt", "maternal aunt"), ("Mother's side: grandmother", "maternal, grandmother"),
    ("MGM", "maternal grandmother"), ("half-brother", "half brother"), ("Father and brother", "father, brother"), ("mother-in-law", "mother in-law"),
    ("Family", "family"), (KIN_NAME, None), ("maternal", None), ("", None), (None, None),
])
def test_only_words_that_name_a_relation_are_kept(text, kept):
    assert family.relation(text) == kept
    if kept:
        assert family.relation(kept) == kept  # what is stored passes the check it is stored under


@pytest.mark.parametrize("text, kept", [
    ("52", "52"), ("early 50s", "early 50s"), ("in childhood", "in childhood"), ("6 months", "6 months"), ("1961", None), ("03/04/61", None), ("'61", None),
    ("born 61", None), ("152", None), ("in 61", None), ("12-61", None), ("in her 40s", "in her 40s"), ("50-55", "50-55"), (f"52, {KIN_NAME}", None), ("", None), (None, None),
])
def test_an_age_is_kept_and_a_date_or_a_year_is_not(text, kept):
    assert family.age(text) == kept


@pytest.mark.parametrize("text, kept", [
    ("Breast cancer 1998", "Breast cancer [date]"), ("born 03/04/1950, diagnosed 1998", "[date], diagnosed [date]"), ("since March 4, 1950", "since [date]"),
    ("4 March 1950", "[date]"), ("found 6/2015", "found [date]"), ("DOB 1950-02-03", "[date]"), ("in '98", "in [date]"), ("19500203", "[date]"), ("02031950", "[date]"), ("b.03.04.1950", "b.[date]"),
    ("died 98", "died [date]"), ("1998'99", "[date][date]"), ("in 10 relatives", "in 10 relatives"), ("Type 2 diabetes", "Type 2 diabetes"),
    ("BRCA 1/2, stage 3, grade 2-3", "BRCA 1/2, stage 3, grade 2-3"), ("HLA-B2705", "HLA-B2705"), ("Marfan 2, decreased 10", "Marfan 2, decreased 10"), (None, None),
])
def test_dates_and_years_are_masked_in_the_illness_and_the_detail(text, kept):
    assert family.undated(text) == kept == family.undated(kept)


@pytest.mark.parametrize("text, illness", [
    ("No family history of colon cancer", "colon cancer"), ("Family history negative for colon cancer", "colon cancer"), ("Colon cancer: none", "Colon cancer"),
    ("Colon cancer - denied", "Colon cancer"), ("Colon cancer: No", "Colon cancer"), ("Family history of cancer? No", "Family history of cancer"),
    ("Cancer not present", "Cancer"), ("Without diabetes", "diabetes"), ("Never had asthma", "asthma"), ("No family history of diabetes mellitus (situation)", "diabetes mellitus"), ("Free of cancer", "cancer"), ("Absence of diabetes", "diabetes"), ("Unaffected by diabetes", "diabetes"),
    ("Diabetes: false", "Diabetes"), ("Cancer excluded", "Cancer"), ("Colon cancer: negative", "Colon cancer"), ("No cancer or diabetes", "cancer or diabetes"), ("Denies any known stroke", "stroke"),
])
def test_a_denied_illness_is_never_one_they_have(text, illness):
    assert family.illness(text) == (illness, "absent")


@pytest.mark.parametrize("text", ["Unknown", "Family history unknown", "Diabetes: unknown", "No known problems", "No significant family history", "None", "",
                                  "Does not have cancer", "Doesn't have cancer", "Noncontributory",
                                  "Breast cancer, BRCA negative", "Breast cancer, genetic testing negative", "Lupus, ANA negative", "Breast cancer - BRCA negative",
                                  "Breast cancer: BRCA: negative", "No diabetes; mother had breast cancer", "No diabetes, has asthma", "No cancer except melanoma",
                                  "No cancer and mother diabetic", "Not controlled diabetes", "Never treated hypertension", "Not insulin dependent diabetes",
                                  "No recurrence of breast cancer", "No other cancer", "Non-diabetic", "Cancer-free", "Cancer free", "Lack of diabetes", "Diabetes: 0", "Diabetes: N/A", "Nobody has cancer",
                                  "Healthy", "Alive and well", "Deceased", "Not diabetic", "Breast cancer BRCA: negative", "No insulin type 2 diabetes",
                                  "No heart disease apart from hypertension"])
def test_a_text_that_names_no_illness_or_leaves_it_unclear_gives_none(text):
    assert family.illness(text) is None


@pytest.mark.parametrize("text", ["Type 2 diabetes mellitus without complications", "Triple-negative breast cancer", "Breast cancer, HER2 negative",
                                  "Leukemia, not otherwise specified", "Cancer of unknown primary", "Family history of asthma", "Nodular melanoma",
                                  "Non-Hodgkin lymphoma", "Nonalcoholic fatty liver disease", "Non-small cell lung cancer"])
def test_a_no_that_denies_no_illness_leaves_it_there(text):
    assert family.illness(text) == (text, "present")


# ---- the reading -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("extra", [{"name": KIN_NAME}, {"birth_date": "1950-01-01"}, {"status": "maybe"}])
def test_the_contract_has_no_place_for_who_the_relative_is(extra):
    with pytest.raises(UserError):
        contract.validate({"doc_type": "visit_note", "family_history": [_kin() | extra]})


def test_a_record_keeps_the_relation_alone_and_no_year():
    rec = extract.to_record(contract.validate({"doc_type": "visit_note", "family_history": [
        _kin(f"Mother {KIN_NAME}", onset_age="52", death_age="1999"), _kin(KIN_NAME, "Stroke"), _kin("Family", "Colon cancer", "absent"),
        _kin(condition="Breast cancer 1998", detail="born 03/04/1950, left side")]}), Scrubber([]))
    assert rec["family_history"] == [_kin(onset_age="52"), _kin("relative", "Stroke"), _kin("family", "Colon cancer", "absent"),
                                     _kin(condition="Breast cancer [date]", detail="[date], left side")]
    records.check_document(VISIT, {"doc_id": VISIT, "source_kind": "digital", "pages": 1} | rec)
    assert "family_history" not in extract.to_record(contract.validate({"doc_type": "visit_note"}), Scrubber([]))


@pytest.mark.parametrize("bad", [
    {"relation": f"mother {KIN_NAME}"}, {"relation": KIN_NAME}, {"relation": None}, {"onset_age": "1961"}, {"death_age": "03/04/1999"}, {"status": None},
    {"status": "maybe"}, {"condition": ""}, {"condition": "Breast cancer 1998"}, {"detail": "born 03/04/1950"},
])
def test_a_verified_file_that_says_more_is_refused(bad):
    row = {k: v for k, v in (_kin() | bad).items() if v is not None}
    with pytest.raises(UserError) as exc:
        records.check_document(VISIT, {"doc_id": VISIT, "source_kind": "digital", "pages": 1, "family_history": [row]})
    assert KIN_NAME not in str(exc.value)


def _checks(line, **row):
    return [c.kind for c in check_family([_kin(onset_age=None, death_age=None) | row], _page(line))]


def test_a_no_on_the_page_must_match_the_status():
    assert _checks("Mother: Type 2 diabetes, age 52") == []
    assert _checks("No family history of Type 2 diabetes") == ["may_be_absent"]
    assert _checks("No family history of Type 2 diabetes", relation="family", status="absent") == []
    assert _checks("Mother: Type 2 diabetes", status="absent") == ["may_be_present"]
    assert _checks("Type 2 diabetes: No") == _checks("Type 2 diabetes - denied") == ["may_be_absent"]
    assert _checks("No Type 2 diabetes", condition="No Type 2 diabetes") == ["may_be_absent"]
    assert _checks("Something else") == ["name_not_on_page"]
    assert _checks("Mother: Type 2 diabetes", relation=KIN_NAME, onset_age="1961") == ["relation_unread", "age_left_out"]


def test_a_condition_printed_only_beside_a_relative_is_flagged():
    own = [{"page": 1, "label": "Hypertension"}]
    assert [c.kind for c in check_own_conditions(own, _page("Father: Hypertension"))] == ["may_be_relatives"]
    assert check_own_conditions(own, _page("Father: Hypertension", "Assessment: Hypertension")) == []
    assert check_own_conditions(own, _page("Hypertension, stage 1")) == []


TEXT = ["Synthetic Visit Note", "Visit Date: 04/22/2024", "Patient: " + OWNER, "Mother: Type 2 diabetes at 52", "No family history of colon cancer", "Father: Hypertension"]
REPLY = {"doc_type": "visit_note", "doc_date": "2024-04-22", "conditions": [{"page": 1, "label": "Hypertension"}], "family_history": [
    _kin("Mother", onset_age="52"), _kin("Family", "colon cancer", "absent")]}


@pytest.fixture
def staged(fx):
    path = fx.cfg.raw_roots["pa1"] / "visits" / "visit.pdf"
    path.parent.mkdir()
    _digital_pdf(path, "\n".join(TEXT))
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    rep = extract.run_extract(fx.cfg, FakeTranscriber({sha: REPLY}), [sha[:16]])
    assert rep.staged == 1, rep.problems
    assert rep.family_rows == 2 and "2 family history row(s)" in rep.rows_read()
    return fx, sha[:16]


def test_a_visit_note_is_read_checked_and_staged(staged):
    fx, doc_id = staged
    s = json.loads((fx.data_root / "staging" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    assert [(c["table"], c["kind"]) for c in s["checks"]] == [("conditions", "may_be_relatives")]
    assert s["record"]["family_history"] == [_kin(onset_age="52"), _kin("family", "colon cancer", "absent")]


def test_a_text_note_is_read_with_its_lines(fx):
    path = fx.cfg.raw_roots["pa1"] / "notes" / "visit.md"
    path.parent.mkdir()
    path.write_text("# Visit\n\nMother: asthma since age 9\nNo family history of stroke\n", encoding="utf-8", newline="\n")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    rows = [{"line": 3, "relation": "Mother", "condition": "asthma", "status": "present", "onset_age": "9"},
            {"line": 4, "relation": "family", "condition": "stroke", "status": "present"}]
    rep = extract.run_extract(fx.cfg, FakeTranscriber({sha: {"doc_type": "visit_note", "family_history": rows}}), [sha[:16]])
    assert (rep.staged, rep.family_rows) == (1, 2), rep.problems
    s = json.loads((fx.data_root / "staging" / "pa" / f"{sha[:16]}.json").read_text(encoding="utf-8"))
    assert [(r["line"], r["relation"], r["condition"]) for r in s["record"]["family_history"]] == [(3, "mother", "asthma"), (4, "family", "stroke")]
    assert [(c["index"], c["kind"]) for c in s["checks"] if c["table"] == "family_history"] == [(1, "may_be_absent")]


# ---- the review screen -------------------------------------------------------------------------------------------


def test_rows_can_be_corrected_dropped_and_added(staged):
    fx, doc_id = staged
    html = _client(fx).get(f"/review/pa/{doc_id}").text
    assert "Family history" in html and "beside a relative" in html and "never a name, a birth date or a year" in html
    form = _form(review_screen.screen(fx.data_root, "pa", doc_id)) | {
        "cond-0-drop": "on", "fam-0-relation": f"Mother ({KIN_NAME})",
        "famadd-0-at": "1", "famadd-0-relation": "Father", "famadd-0-condition": "Hypertension", "famadd-0-status": "present", "famadd-0-death_age": "71"}
    review_save.verify(fx.data_root, "pa", doc_id, form, "desktop")
    rec = _verified(fx, doc_id)
    assert rec["family_history"] == [_kin(onset_age="52"), _kin("family", "colon cancer", "absent"), _kin("father", "Hypertension", death_age="71")]
    assert not rec.get("conditions") and KIN_NAME not in json.dumps(rec)
    run_rebuild(fx.ctx, fx.cfg)


@pytest.mark.parametrize("change, words", [
    ({"fam-0-relation": KIN_NAME}, "relation only"), ({"fam-0-relation": ""}, "relation only"), ({"fam-0-status": "maybe"}, "pick whether they have it"),
    ({"fam-0-onset_age": "1961"}, "never a date or a year"), ({"fam-0-condition": ""}, "[Ii]llness|condition"), ({"fam-0-condition": "Breast cancer 1998"}, "leave dates and years out"),
    ({"fam-0-detail": "born 03/04/1950"}, "leave dates and years out"), ({"fam-0-detail": f"as {OWNER} has"}, "identifier"),
])
def test_a_row_that_says_who_it_is_is_refused(staged, change, words):
    fx, doc_id = staged
    with pytest.raises(UserError, match=words) as exc:
        review_save.verify(fx.data_root, "pa", doc_id, _form(review_screen.screen(fx.data_root, "pa", doc_id)) | change, "desktop")
    assert KIN_NAME not in str(exc.value) and OWNER not in str(exc.value) and not review_files.verified_path(fx.data_root, "pa", doc_id).exists()


# ---- old files and old caches ------------------------------------------------------------------------------------


def test_older_records_and_caches_still_work(fx):
    old = {"doc_id": VISIT, "revision": 1, "lab_results": [{"page": 1, "analyte_raw": "TSH", "value_raw": "2.1"}]}
    assert rowkey.stamp(old) == rowkey.stamp(old | {"family_history": []}) == "1-fb3e6ec9"
    write_demo_visit(fx)
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    with conn:
        assert conn.execute("SELECT count(*) FROM family_history").fetchone() == (3,)
        conn.execute("DROP TABLE family_history")
    conn.close()
    c = _client(fx)
    page = c.get("/trends?profile=pa")
    assert page.status_code == 200 and "5 measured" in page.text
    assert c.post("/search", data={"q": "colonoscopy", "profile": "pa"}, headers=POST).status_code == 200
    assert "family_history" not in query.document(fx.ctx.cache_db, "d00000000000000d", Scrubber([]))


# ---- FHIR --------------------------------------------------------------------------------------------------------


def _member(*conditions, code="MTH", display="mother", **more):
    return {"resourceType": "FamilyMemberHistory", "status": "completed", "name": KIN_NAME, "bornDate": "1950-02-03",
            "relationship": {"coding": [{"code": code, "display": display}]}, "condition": list(conditions)} | more


def test_a_fhir_family_member_gives_a_row_per_illness_and_never_a_name():
    scrub = Scrubber([])
    rows = fhir.relatives(_member(
        {"code": {"text": "Type 2 diabetes"}, "onsetAge": {"value": 52, "unit": "years"}},
        {"code": {"text": "Heart attack"}, "contributedToDeath": True, "onsetString": "1999"},
        {"code": {"text": "No family history of colon cancer"}}, {"note": [{"text": "no code"}]}, deceasedAge={"value": 71, "unit": "a"}), scrub)
    assert rows == [
        {"relation": "mother", "condition": "Type 2 diabetes", "status": "present", "onset_age": "52"},
        {"relation": "mother", "condition": "Heart attack", "status": "present", "death_age": "71"},
        {"relation": "mother", "condition": "colon cancer", "status": "absent"}]
    ill = {"code": {"text": "Asthma"}, "onsetAge": {"value": 6, "unit": "months"}}
    assert fhir.relatives(_member(ill, code="MGRMTH", display=None), scrub)[0] == {
        "relation": "maternal grandmother", "condition": "Asthma", "status": "present", "onset_age": "6 months"}
    assert fhir.relatives(_member(ill, code="XX", display=KIN_NAME), scrub)[0]["relation"] == "relative"
    kept, = fhir.relatives(_member({"code": {"text": f"{KIN_NAME} had breast cancer, diagnosed 1998, born 1950"}}), scrub)
    assert kept["condition"] == "[redacted] had breast cancer, diagnosed [date], [date]" and kept["status"] == "present"
    odd = {"code": {"text": "Asthma"}, "onsetAge": {"value": 12, "unit": "hours"}}
    assert "onset_age" not in fhir.relatives(_member(odd, name="Mother"), scrub)[0]
    for status in ("entered-in-error", "health-unknown"):
        assert fhir.relatives(_member(ill, status=status), scrub) == []


def test_a_member_with_no_illness_or_a_wrong_shape_is_skipped_and_counted():
    ill = {"code": {"text": "Asthma"}}
    bundle = {"resourceType": "Bundle", "entry": [{"resource": r} for r in (_member(ill), _member(), _member("asthma"), _member(relationship="mother"),
                                                                       _member(ill, {"code": {"text": "Unknown"}}))]}
    doc, skipped, _ = fhir.bundle_record(bundle, VISIT, Scrubber([]), "desktop")
    assert skipped == 4 and doc["family_history"] == [{"relation": "mother", "condition": "Asthma", "status": "present"}] * 2
    assert KIN_NAME not in json.dumps(doc) and "1950" not in json.dumps(doc)


# ---- what agents and the owner see -------------------------------------------------------------------------------


@pytest.fixture
def agents(fx):
    scenario(fx)
    _save(fx, VISIT, doc_type="visit_note", family_history=[
        _kin(onset_age="52", detail=f"told by {OWNER}"), _kin("family", "Zindle disease", "absent"), _kin("father", "Heart attack", death_age="71")])
    confirm_settings(fx)
    rebuild(fx)
    return fx


def test_agents_see_every_row_scrubbed_with_whose_it_is(agents, run):
    b = evidence.context(agents.ctx.cache_db, agents.data_root, ISSUE, today=TODAY)
    assert "never the person's own" in b["family_history"]["note"]
    assert [(r["relation"], r["condition"], r["status"]) for r in b["family_history"]["listed"]] == [
        ("mother", "Type 2 diabetes", "present"), ("family", "Zindle disease", "absent"), ("father", "Heart attack", "present")]
    code, out, err = run(agents.ctx, "query", "SELECT relation, condition, status, detail FROM family_history")
    assert code == 0 and "absent" in out and OWNER not in out, err
    code, doc, _ = run(agents.ctx, "doc", VISIT)
    assert "Zindle disease" in doc and OWNER not in doc and OWNER not in evidence.dump(b)


def test_a_relatives_illness_is_cited_as_family_history_only(agents):
    refs = evidence.refs(evidence.context(agents.ctx.cache_db, agents.data_root, ISSUE, today=TODAY))
    by = {r["condition"]: k for k, r in refs.items() if k.startswith("family_history/")}
    assert [t for t, tables in differential_record.KIND_TABLES.items() if "family_history" in tables] == ["family_history"]
    conn = sqlite3.connect(agents.ctx.cache_db)
    try:
        cite = {"direction": "for", "ref": by["Type 2 diabetes"], "note": "Synthetic."}
        got, _ = differential_record.resolve(cite | {"kind": "family_history"}, "x", refs, conn, 1, {})
        assert got["ref_table"] == "family_history" and got["doc_id"] == VISIT
        with pytest.raises(UserError):
            differential_record.resolve(cite | {"kind": "symptom"}, "x", refs, conn, 1, {})
    finally:
        conn.close()
    assert differential_record.evidence_date("family_history", refs[by["Heart attack"]]) is None
    assert possibilities._cited(by["Heart attack"], refs) == "father: Heart attack, died of it at 71"
    assert possibilities._cited(by["Zindle disease"], refs) == "family: doesn't have Zindle disease"
    assert possibilities._cited(by["Type 2 diabetes"], refs).startswith("mother: Type 2 diabetes, began at 52")


def test_search_and_trends_say_whose_it_is(agents):
    c = _client(agents)
    found = _text(c.post("/search", data={"q": "zindle disease", "profile": "pa"}, headers=POST).text)
    assert "Family: Zindle disease" in found and "Doesn't have it" in found
    conn = trends.open_cache(agents.ctx.cache_db)
    try:
        row, = [d for d in trends.timeline(conn, "pa") if d["doc_id"] == VISIT]
    finally:
        conn.close()
    assert row["relatives"] == 3 and "3 family history" in _text(c.get("/trends?profile=pa").text)
