"""Cultures and the antibiotics tested, from the reading to the owner's pages and the agents' views.

What matters most: two organisms on one report never swap antibiotics, in any view."""

import json
import sqlite3

import pytest
from conftest import confirm_settings
from dx_scenario import ISSUE, TODAY, rebuild, scenario
from test_measurements import POST, _client, _form, _page, _save, _text, _verified

from diagnoser import (
    contract, cultures, differential_record, evidence, extract, fhir, followups, inventory, measurements,
    possibilities, records, review_save, review_screen, trends,
)
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER, _digital_pdf, fhir_bundle, write_demo_scores_and_cultures
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild
from diagnoser.scrub import Scrubber
from diagnoser.transcribe import FakeTranscriber

REPORT, LATER_REPORT, BIRTH = "d0000000000000e5", "d0000000000000e6", "a0000000000000e7"
COLI, FAEC = "Escherichia coli", "Enterococcus faecalis"


def _grew(organism=COLI, day="2024-04-22", **more):
    row = {"page": 1, "test": "Urine culture", "specimen": "Urine", "collected_at": day, "organism": organism} | more
    return {k: v for k, v in row.items() if v is not None}


def _drug(antibiotic, organism=COLI, value="<=2", result="S", day="2024-04-22", **more):
    row = {"page": 1, "organism": organism, "specimen": "Urine", "collected_at": day, "antibiotic": antibiotic, **cultures.value_fields(value),
           "unit_raw": "ug/mL", "result": result} | more
    return {k: v for k, v in row.items() if v is not None}


# ---- the checks against the page ---------------------------------------------------------------------------------


def _read(antibiotic, organism, value, result, isolate=None, **at):
    return {"page": 1, "antibiotic": antibiotic, "organism": organism, "value": value, "result": result, "isolate": isolate} | at


def _grown(organism, **more):
    return {"page": 1, "organism": organism, "result": None, "growth": None, "isolate": None, "test": None} | more


def _kinds(lines, tests, grown=None, labs=()):
    grown = grown or [_grown(o) for o in dict.fromkeys(t["organism"] for t in tests)]
    return [(c.table, c.index, c.kind) for c in cultures.check(grown, tests, _page(*lines, gap=130.0), list(labs))]


STACKED = [f"Organism 1: {COLI} >100,000 CFU/mL", ("Ampicillin", ">=32", "R"), ("Nitrofurantoin", "<=16", "S"),
           f"Organism 2: {FAEC}", ("Ampicillin", "<=2", "S"), ("Nitrofurantoin", "32", "S")]
SIDE = [("", COLI, "", FAEC), ("Ampicillin", ">=32", "R", "<=2", "S"), ("Nitrofurantoin", "<=16", "S", "32", "S")]


def test_two_organisms_one_over_the_other():
    right = [_read("Ampicillin", COLI, ">=32", "R"), _read("Ampicillin", FAEC, "<=2", "S"), _read("Nitrofurantoin", FAEC, "32", "S"), _read("Nitrofurantoin", COLI, "<=16", "S")]
    assert _kinds(STACKED, right) == []
    swapped = [_read("Ampicillin", FAEC, ">=32", "R"), _read("Ampicillin", COLI, "<=2", "S")]
    assert _kinds(STACKED, swapped, [_grown(COLI), _grown(FAEC)]) == [("susceptibilities", n, "organism_not_sure") for n in (0, 1)]


def test_two_organisms_side_by_side():
    lines = [("Antibiotic", COLI, FAEC), ("Ampicillin", ">=32 R", "<=2 S"), ("Nitrofurantoin", "<=16 S", "32 S")]
    right = [_read("Ampicillin", COLI, ">=32", "R"), _read("Ampicillin", FAEC, "<=2", "S"), _read("Nitrofurantoin", FAEC, "32", "S"), _read("Nitrofurantoin", COLI, "<=16", "S")]
    assert _kinds(lines, right) == []
    swapped = [_read("Ampicillin", FAEC, ">=32", "R"), _read("Ampicillin", COLI, "<=2", "S")]
    assert [k for _t, _n, k in _kinds(lines, swapped)] == ["organism_not_sure"] * 2


def test_a_missed_organism_shows_on_the_antibiotics_filed_under_the_other():
    all_coli = [_read("Ampicillin", COLI, ">=32", "R"), _read("Ampicillin", COLI, "<=2", "S"), _read("Nitrofurantoin", COLI, "<=16", "S"), _read("Nitrofurantoin", COLI, "32", "S")]
    assert _kinds(STACKED, all_coli) == [("susceptibilities", n, "same_antibiotic_twice") for n in range(4)]
    side = [("Antibiotic", COLI, FAEC), ("Ampicillin", ">=32 R", "<=2 S")]
    assert _kinds(side, [_read("Ampicillin", COLI, "<=2", "S")]) == [("susceptibilities", 0, "printed_more_often")]
    assert _kinds([("Antibiotic", COLI, FAEC), ("Ampicillin", ">=32", "<=2")], [_read("Ampicillin", COLI, "<=2", None)]) == [("susceptibilities", 0, "printed_more_often")]
    assert _kinds([COLI, ("Ampicillin", "32"), FAEC, ("Ampicillin", "2")], [_read("Ampicillin", COLI, "32", None)]) == [("susceptibilities", 0, "printed_more_often")]


def test_two_methods_and_a_longer_name_are_not_a_missed_organism():
    lines = [COLI, ("Ampicillin", "MIC", "32", "R"), ("Ampicillin", "Etest", "24", "R"), ("Ampicillin sulbactam", "MIC", "8", "S")]
    tests = [_read("Ampicillin", COLI, "32", "R", method="MIC"), _read("Ampicillin", COLI, "24", "R", method="Etest"), _read("Ampicillin sulbactam", COLI, "8", "S", method="MIC")]
    assert _kinds(lines, tests) == []


def test_a_list_of_organisms_over_one_table_is_not_sure():
    lines = [f"1. {COLI}", f"2. {FAEC}", ("Ampicillin", ">=32", "R")]
    assert _kinds(lines, [_read("Ampicillin", FAEC, ">=32", "R")], [_grown(COLI), _grown(FAEC)]) == [("susceptibilities", 0, "organism_not_sure")]


def test_two_isolates_of_one_organism_are_told_apart_by_number():
    lines = [f"Isolate 1 {COLI}", ("Ampicillin", ">=32", "R"), f"Isolate 2 {COLI}", ("Ampicillin", "<=2", "S")]
    grown = [_grown(COLI, isolate="1"), _grown(COLI, isolate="2")]
    assert _kinds(lines, [_read("Ampicillin", COLI, ">=32", "R", "1"), _read("Ampicillin", COLI, "<=2", "S", "2")], grown) == []
    assert [k for _t, _n, k in _kinds(lines, [_read("Ampicillin", COLI, ">=32", "R", "2"), _read("Ampicillin", COLI, "<=2", "S", "1")], grown)] == ["organism_not_sure"] * 2


def test_what_the_page_does_not_print_is_flagged():
    lines = [COLI, ("Ampicillin", ">=32", "R")]
    assert _kinds(lines, [_read("Ampicillin", COLI, "16", "R")]) == [("susceptibilities", 0, "value_not_on_row")]
    assert _kinds(lines, [_read("Ampicillin", COLI, ">=32", "S")]) == [("susceptibilities", 0, "value_not_on_row")]
    assert _kinds(lines, [_read("Vancomycin", COLI, ">=32", "R")]) == [("susceptibilities", 0, "name_not_on_page")]
    assert _kinds(lines, [], [_grown("Zindlea fictiva")]) == [("cultures", 0, "organism_not_on_page")]
    assert _kinds(lines, [], [_grown(None)]) == [("cultures", 0, "says_nothing")]
    assert _kinds(["Urine culture: No growth"], [], [_grown(None, result="No growth")]) == []
    lab = {"page": 1, "analyte": "Ampicillin", "value": ">=32"}
    assert _kinds(lines, [_read("Ampicillin", COLI, ">=32", "R")], labs=[lab]) == [("susceptibilities", 0, "also_a_lab_result")]


def test_a_markdown_table_is_placed_by_its_cells():
    lines = [f"| Antibiotic | {COLI} | {FAEC} |", "|---|---|---|", "| Ampicillin | >=32 R | <=2 S |"]
    grown = [_grown(o, line=1) for o in (COLI, FAEC)]

    def kinds(*tests):
        return [c.kind for c in cultures.check_text(grown, list(tests), lines)]

    assert kinds(_read("Ampicillin", COLI, ">=32", "R", line=3), _read("Ampicillin", FAEC, "<=2", "S", line=3)) == []
    assert kinds(_read("Ampicillin", FAEC, ">=32", "R", line=3)) == ["printed_more_often", "organism_not_sure"]


# ---- the reading and the review screen ---------------------------------------------------------------------------

REPLY = {"doc_type": "lab_report", "doc_date": "2024-04-22", "cultures": [
    {"page": 1, "test": "Urine culture", "specimen": "Urine", "organism": COLI, "growth": ">100,000 CFU/mL"}, {"page": 1, "test": "Urine culture", "organism": FAEC}],
    "susceptibilities": [
        {"page": 1, "organism": COLI, "antibiotic": "Ampicillin", "value": ">=32", "unit": "ug/mL", "result": "R"},
        {"page": 1, "organism": FAEC, "antibiotic": "Ampicillin", "value": "<=2", "unit": "ug/mL", "result": "S"}]}
TEXT = ["Synthetic Lab", "Collected: 04/22/2024", "Patient: " + OWNER, "Urine culture", "Specimen: Urine", f"{COLI} >100,000 CFU/mL", "Ampicillin >=32 ug/mL R",
        FAEC, "Ampicillin <=2 ug/mL S"]


@pytest.fixture
def staged(fx):
    path = fx.cfg.raw_roots["pa1"] / "labs" / "culture.pdf"
    path.parent.mkdir(exist_ok=True)
    _digital_pdf(path, "\n".join(TEXT))
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    rep = extract.run_extract(fx.cfg, FakeTranscriber({sha: REPLY}), [sha[:16]])
    assert (rep.staged, rep.culture_rows, rep.susceptibility_rows) == (1, 2, 2), rep.problems
    return fx, sha[:16]


def test_a_culture_report_is_read_and_staged(staged):
    fx, doc_id = staged
    s = json.loads((fx.data_root / "staging" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    assert s["checks"] == [] and s["record"]["cultures"][0]["growth"] == ">100,000 CFU/mL"
    assert [(r["organism"], r["comparator"], r["value_num"], r["result"]) for r in s["record"]["susceptibilities"]] == [(COLI, ">=", 32.0, "R"), (FAEC, "<=", 2.0, "S")]


def test_rows_can_be_corrected_dropped_and_added(staged):
    fx, doc_id = staged
    form = _form(review_screen.screen(fx.data_root, "pa", doc_id)) | {
        "cult-1-growth": "10,000 CFU/mL", "susc-1-value_raw": "4", "suscadd-0-at": "1", "suscadd-0-organism": FAEC, "suscadd-0-antibiotic": "Vancomycin", "suscadd-0-result": "S",
        "cultadd-0-at": "1", "cultadd-0-test": "Blood culture", "cultadd-0-result": "No growth after 5 days"}
    review_save.verify(fx.data_root, "pa", doc_id, form, "desktop")
    rec = _verified(fx, doc_id)
    assert [(c.get("organism"), c.get("growth"), c.get("result"), c["collected_at"]) for c in rec["cultures"]] == [
        (COLI, ">100,000 CFU/mL", None, "2024-04-22"), (FAEC, "10,000 CFU/mL", None, "2024-04-22"), (None, None, "No growth after 5 days", "2024-04-22")]
    assert [(r["organism"], r["antibiotic"], r.get("value_num"), r["result"]) for r in rec["susceptibilities"]] == [
        (COLI, "Ampicillin", 32.0, "R"), (FAEC, "Ampicillin", 4.0, "S"), (FAEC, "Vancomycin", None, "S")]
    assert "comparator" not in rec["susceptibilities"][1]
    run_rebuild(fx.ctx, fx.cfg)


@pytest.mark.parametrize("change, words", [
    ({"susc-0-organism": ""}, "has no organism"), ({"susc-0-value_raw": "", "susc-0-result": ""}, "a value or a result"), ({"cult-1-organism": ""}, "an organism or a result"),
    ({"susc-0-antibiotic": ""}, "[Aa]ntibiotic"), ({"cult-0-specimen": f"from {OWNER}"}, "identifier"),
])
def test_a_row_that_says_too_little_is_refused(staged, change, words):
    fx, doc_id = staged
    with pytest.raises(UserError, match=words):
        review_save.verify(fx.data_root, "pa", doc_id, _form(review_screen.screen(fx.data_root, "pa", doc_id)) | change, "desktop")


@pytest.mark.parametrize("tables", [{"cultures": [{"page": 1, "test": "Urine culture"}]}, {"susceptibilities": [{"page": 1, "antibiotic": "Ampicillin", "result": "S"}]},
                                    {"susceptibilities": [{"page": 1, "antibiotic": "Ampicillin", "organism": COLI}]}])
def test_a_verified_file_that_leaves_the_organism_out_is_refused(tables):
    with pytest.raises(UserError):
        records.check_document(REPORT, {"doc_id": REPORT, "source_kind": "digital", "pages": 1} | tables)


def test_a_count_survives_the_scrubber():
    reply = contract.validate(REPLY | {"cultures": [REPLY["cultures"][0] | {"growth": ">100,000 CFU/mL"}]})
    rec = extract.to_record(reply, Scrubber([OWNER]))
    assert rec["cultures"][0]["growth"] == ">100,000 CFU/mL"


# ---- the owner's pages -------------------------------------------------------------------------------------------


def test_trends_lists_each_antibiotic_under_its_own_organism(fx):
    _save(fx, REPORT, doc_type="lab_report", cultures=[_grew(growth=">100,000 CFU/mL"), _grew(FAEC)],
          susceptibilities=[_drug("Ampicillin", value=">=32", result="R"), _drug("Ampicillin", FAEC), _drug("Vancomycin", "Zindlea fictiva")])
    _save(fx, LATER_REPORT, doc_type="lab_report", doc_date="2024-08-01", cultures=[_grew(None, "2024-08-01", result="No growth")])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        rows = cultures.dated(conn, "pa")
    finally:
        conn.close()
    assert [(c["collected_at"], c["organism"], [(a["antibiotic"], a["result"]) for a in c["antibiotics"]]) for c in rows] == [
        ("2024-08-01", None, []), ("2024-04-22", COLI, [("Ampicillin", "R")]), ("2024-04-22", FAEC, [("Ampicillin", "S")]), ("2024-04-22", "Zindlea fictiva", [("Vancomycin", "S")])]


def test_two_isolates_with_no_number_get_no_guess(fx):
    _save(fx, REPORT, doc_type="lab_report", cultures=[_grew(), _grew(growth="few")], susceptibilities=[_drug("Ampicillin")])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        assert [len(c["antibiotics"]) for c in cultures.dated(conn, "pa")] == [0, 0, 1]
    finally:
        conn.close()


def test_the_page_and_the_search_show_them(fx):
    write_demo_scores_and_cultures(fx)
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    html = c.get("/trends?profile=pa").text
    section = _text(html[html.index('id="cultures"'):html.index('id="follow-ups"')])
    assert f"3 against {COLI}" in section and "Vancomycin S 1 ug/mL MIC" in section and "2 culture results" in _text(html) and "6 antibiotics tested" in _text(html)
    found = _text(c.post("/search", data={"q": "vancomycin", "profile": "pa"}, headers=POST).text)
    assert f"Vancomycin against {FAEC}" in found


@pytest.mark.parametrize("text, found", [
    ("Repeat urine culture in 2 weeks.", True), ("Repeat culture.", True), ("Obtain blood cultures.", False), ("Throat culture if sore.", False), ("Repeat the zindle test.", False),
])
def test_a_later_culture_is_suggested_only_for_its_own_sample(fx, text, found):
    _save(fx, REPORT, doc_type="visit_note", follow_ups=[{"page": 1, "text": text}])
    _save(fx, LATER_REPORT, doc_type="lab_report", doc_date="2024-08-01", cultures=[_grew(None, "2024-08-01", result="No growth")])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        loop, = [f for f in followups.open_loops(conn, "pa", "2024-09-01") if f["doc_id"] == REPORT]
    finally:
        conn.close()
    assert [(s["doc_id"], s["holds"]) for s in loop["suggested"] if s["score"]] == ([(LATER_REPORT, "1 culture")] if found else [])


@pytest.mark.parametrize("clock", ["T09:30", " 09:30:00"])
@pytest.mark.parametrize("same_day", [False, True])
def test_a_culture_dated_with_a_time_is_suggested_by_its_day(fx, clock, same_day):
    _save(fx, REPORT, doc_type="visit_note", follow_ups=[{"page": 1, "text": "Repeat culture."}])
    own = json.loads((fx.data_root / "verified" / "pa" / f"{REPORT}.json").read_text(encoding="utf-8"))["doc_date"]
    when = (own if same_day else "2024-08-01") + clock
    _save(fx, LATER_REPORT, doc_type="lab_report", doc_date="2024-08-01", cultures=[_grew(None, when, result="No growth")])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        assert len(conn.execute("SELECT collected_at FROM cultures").fetchone()[0]) > 10, "the time is kept"
        loop, = [f for f in followups.open_loops(conn, "pa", "2024-09-01") if f["doc_id"] == REPORT]
    finally:
        conn.close()
    assert [s["doc_id"] for s in loop["suggested"] if s["score"]] == ([] if same_day else [LATER_REPORT])


# ---- agents ------------------------------------------------------------------------------------------------------


@pytest.fixture
def agents(fx):
    scenario(fx)
    _save(fx, REPORT, doc_type="lab_report", cultures=[_grew(growth=f"heavy, says {OWNER}"), _grew(FAEC)],
          susceptibilities=[_drug("Ampicillin", value=">=32", result="R"), _drug("Ampicillin", FAEC)])
    _save(fx, BIRTH, doc_type="lab_report", cultures=[_grew("Zindlea fictiva", specimen="Amniotic fluid")], susceptibilities=[_drug("Zindlomycin", "Zindlea fictiva")])
    confirm_settings(fx)
    rebuild(fx)
    return fx


def test_agents_see_each_antibiotic_with_its_organism(agents, run):
    b = evidence.context(agents.ctx.cache_db, agents.data_root, ISSUE, today=TODAY)
    assert [(r["organism"], r["antibiotic"], r["result"]) for r in b["susceptibilities"]["listed"]] == [(COLI, "Ampicillin", "R"), (FAEC, "Ampicillin", "S")]
    assert [r["organism"] for r in b["cultures"]["listed"]] == [COLI, FAEC] and "never supply one from the value" in b["susceptibilities"]["note"]
    out = "".join(run(agents.ctx, "query", f"SELECT * FROM {t}")[1] for t in ("cultures", "susceptibilities"))
    out += run(agents.ctx, "doc", REPORT)[1] + run(agents.ctx, "doc", BIRTH)[1] + evidence.dump(b)
    assert COLI in out and OWNER not in out and "Zindlea" not in out and "Zindlomycin" not in out


def test_an_antibiotic_is_cited_as_a_lab_with_its_organism(agents):
    refs = evidence.refs(evidence.context(agents.ctx.cache_db, agents.data_root, ISSUE, today=TODAY))
    by = {r["organism"]: k for k, r in refs.items() if k.startswith("susceptibilities/")}
    conn = sqlite3.connect(agents.ctx.cache_db)
    try:
        got, _ = differential_record.resolve({"direction": "for", "ref": by[COLI], "note": "Synthetic.", "kind": "lab"}, "x", refs, conn, 1, {})
    finally:
        conn.close()
    assert got["ref_table"] == "susceptibilities" and got["doc_id"] == REPORT
    assert differential_record.evidence_date("susceptibilities", refs[by[COLI]]) == "2024-04-22"
    assert possibilities._cited(by[COLI], refs) == f"{COLI}: Ampicillin R >=32 ug/mL, Urine, 2024-04-22"
    grown = next(k for k, r in refs.items() if k.startswith("cultures/") and r["organism"] == FAEC)
    assert possibilities._cited(grown, refs) == f"Urine culture, Urine, {FAEC}, 2024-04-22"


# ---- FHIR --------------------------------------------------------------------------------------------------------


def _obs(oid, text, **more):
    return {"resourceType": "Observation", "id": oid, "status": "final", "effectiveDateTime": "2024-04-22", "code": {"text": text}} | more


def _organism(oid, name, *members, **more):
    return _obs(oid, "Bacteria identified in Urine by Culture", valueCodeableConcept={"text": name}, hasMember=[{"reference": f"Observation/{m}"} for m in members], **more)


def _tested(oid, call, name="Ampicillin [Susceptibility]", **more):
    return _obs(oid, name, interpretation=[{"coding": [{"code": call}]}], valueString=call, **more)


def _import(*resources):
    doc, skipped, _ = fhir.bundle_record({"resourceType": "Bundle", "entry": [{"resource": r} for r in resources]}, REPORT, Scrubber([]), "desktop")
    records.check_document(REPORT, doc)
    return doc, skipped, [(s["organism"], s["antibiotic"], s["result"]) for s in doc.get("susceptibilities", [])]


def test_a_fhir_antibiotic_needs_a_tie_to_one_organism():
    doc, skipped, tested = _import(
        _tested("a", "R"), _organism("1", COLI, "a"), _organism("2", FAEC), _tested("b", "S", derivedFrom=[{"reference": "Observation/2"}]), _tested("c", "S"),
        {"resourceType": "DiagnosticReport", "status": "final", "result": [{"reference": "Observation/1"}, {"reference": "Observation/c"}]})
    assert tested == [(COLI, "Ampicillin", "R"), (FAEC, "Ampicillin", "S")] and doc["lab_results"] == []
    assert skipped == 2 and [c["organism"] for c in doc["cultures"]] == [COLI, FAEC]  # `c` and the report


def test_a_fhir_antibiotic_tied_to_two_organisms_or_to_twins_is_left_out():
    assert _import(_tested("a", "R"), _organism("1", COLI, "a"), _organism("2", FAEC, "a"))[1:] == (1, [])
    assert _import(_tested("a", "R"), _organism("1", COLI, "a"), _organism("2", COLI))[1:] == (1, [])
    assert _import(_tested("a", "R"), _organism("1", COLI), _organism("1", FAEC), _obs("x", "TSH", valueInteger=2), _tested("b", "S", derivedFrom=[{"reference": "Observation/1"}]))[1:] == (2, [])


def test_a_culture_with_no_organism_and_a_named_germ_test():
    doc, skipped, _ = _import(_obs("1", "Blood culture", valueString="No growth after 5 days"), _obs("2", "Chlamydia trachomatis DNA by PCR", valueString="Not detected"),
                              _obs("3", "Bacteria identified in Urine by Culture", valueCodeableConcept={"text": "Mixed urogenital flora"}),
                              _obs("4", "Colony count in Urine by Culture", valueQuantity={"value": 100, "unit": "CFU/mL"}))
    assert [(c.get("organism"), c.get("result")) for c in doc["cultures"]] == [(None, "No growth after 5 days"), (None, "Mixed urogenital flora")]
    assert [r["analyte_raw"] for r in doc["lab_results"]] == ["Chlamydia trachomatis DNA by PCR", "Colony count in Urine by Culture"] and skipped == 0


@pytest.mark.parametrize("text, named", [
    ("Escherichia coli", True), ("ESCHERICHIA COLI", True), ("Staphylococcus aureus (methicillin resistant)", True), ("Coagulase-negative Staphylococcus species", True),
    ("Klebsiella pneumoniae", True), ("Candida sp.", True), ("Sterile", False), ("Abnormal", False), ("Mixed flora", False), ("Many bacteria", False), ("Yeast", True),
    ("Streptococcus pyogenes", True), ("Klebsiella aerogenes", True), ("Listeria monocytogenes", True), ("Aspergillus niger", True), ("E. coli", True), ("MRSA", True),
    ("Group B Streptococcus", True), ("Staphylococcus, coagulase negative", True), ("Methicillin resistant Staphylococcus aureus", True), ("Escherichia coli (ESBL positive)", True),
    ("Pseudomonas aeruginosa", True), ("Enterobacter cloacae complex", True), ("Positive", False), ("Gram negative bacilli", False),
    ("Clinically insignificant", False), ("Not isolated", False),
])
def test_a_coded_value_is_an_organism_unless_it_words_a_result(text, named):
    got = fhir.culture(_obs("1", "Blood culture", valueCodeableConcept={"text": text}), Scrubber([]))
    assert got["organism" if named else "result"] == text


@pytest.mark.parametrize("call, text", [("SDD", "Susceptible Dose Dependent"), ("S", "Susceptible (S)"), ("R", "Reported as resistant")])
def test_a_tied_antibiotic_is_never_a_lab_result_whatever_its_words(call, text):
    drug = _obs("a", "Fluconazole", interpretation=[{"coding": [{"code": call}]}], valueString=text)
    doc, skipped, tested = _import(drug, _organism("1", "Candida albicans", "a"))
    assert (doc["lab_results"], skipped, tested) == ([], 0, [("Candida albicans", "Fluconazole", call)])


def test_a_loose_flag_does_not_make_a_lab_result_an_antibiotic():
    reactive = _obs("1", "Hepatitis B surface antigen", interpretation=[{"coding": [{"code": "R"}]}], valueString="Reactive")
    doc, skipped, _ = _import(reactive, _tested("a", "R", name="Ampicillin"))
    assert [r["analyte_raw"] for r in doc["lab_results"]] == ["Hepatitis B surface antigen"] and skipped == 1


@pytest.mark.parametrize("specimen", ["Amniotic fluid", "Cord blood", "Products of conception", "Placenta"])
def test_a_culture_of_a_pregnancys_sample_is_withheld(specimen):
    assert measurements.withheld_tables({"cultures": [_grew(specimen=specimen)], "susceptibilities": [_drug("Ampicillin")]}) == {"cultures", "susceptibilities"}
    assert not measurements.withheld_tables({"cultures": [_grew(specimen="Blood, left arm")]})


def test_the_demo_bundle_keeps_the_tied_antibiotic_and_counts_the_other():
    doc, _skipped, _ = fhir.bundle_record(fhir_bundle(), REPORT, Scrubber([]), "desktop")
    assert doc["susceptibilities"] == [{"organism": COLI, "specimen": "Urine", "collected_at": "2025-01-19", "antibiotic": "Ciprofloxacin", "comparator": "<=", "value_raw": "<=0.25",
                                        "value_num": 0.25, "unit_raw": "ug/mL", "result": "S", "method": "Minimum inhibitory concentration (MIC)"}]
    assert "Ampicillin" not in json.dumps(doc)
