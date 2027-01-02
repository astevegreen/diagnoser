"""Scored questionnaires, from the reading to the owner's pages and the agents' views.

What matters most: a score, a maximum or a severity the page doesn't print is never supplied, and the answer to a
single question is stored nowhere."""

import json
import re
import sqlite3

import pytest
from conftest import confirm_settings
from dx_scenario import ISSUE, TODAY, put, rebuild, scenario
from test_measurements import POST, _client, _form, _page, _save, _text, _verified

from diagnoser import (
    contract, differential_record, evidence, extract, fhir, followups, inventory, possibilities, query,
    questionnaires, records, review_files, review_save, review_screen, rowkey, score_charts, trends,
)
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER, _digital_pdf, fhir_bundle, write_demo_scores_and_cultures
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild
from diagnoser.scrub import Scrubber
from diagnoser.transcribe import FakeTranscriber

VISIT, LATER_VISIT, BIRTH = "d0000000000000e1", "d0000000000000e2", "a0000000000000e3"


def _score(instrument="PHQ-9", score="14", top="27", day="2024-04-22", **more):
    row = {"page": 1, "instrument": instrument, "answered_at": day} | questionnaires.score_fields(score, top) | more
    return {k: v for k, v in row.items() if v is not None}


# ---- the reading -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("score, top, kept", [
    ("14", "27", ("14", 14.0, "27")), ("14/27", None, ("14", 14.0, "27")), ("14 out of 27", "27", ("14", 14.0, "27")), ("22%", None, ("22%", 22.0, None)),
    ("7", None, ("7", 7.0, None)), ("7", "/21 points", ("7", 7.0, "21")), ("4.5", "10", ("4.5", 4.5, "10")), ("mild", None, ("mild", None, None)),
    ("14/27", "30", ("14/27", None, "30")),
])
def test_a_score_keeps_what_is_printed(score, top, kept):
    assert tuple(questionnaires.score_fields(score, top).values()) == kept


@pytest.mark.parametrize("extra", [{"answers": [1, 2]}, {"item": 9}, {"question": "x"}])
def test_the_contract_has_no_place_for_an_answer(extra):
    with pytest.raises(UserError):
        contract.validate({"doc_type": "visit_note", "questionnaires": [{"page": 1, "instrument": "PHQ-9", "score": "14"} | extra]})


def test_both_prompts_say_what_is_never_supplied():
    for prompt in (contract.PROMPT, contract.TEXT_PROMPT):
        text = " ".join(prompt.split())
        assert "questionnaires" in text and "PHQ-9" in text and "PCR" in text


def _kinds(*lines, **row):
    r = {"page": 1, "instrument": "PHQ-9", "score": "14", "subscale": None, "max_score": None, "severity": None, "answered_at": None} | row
    return [c.kind for c in questionnaires.check([r], _page(*lines))]


def test_a_printed_score_passes():
    assert _kinds("PHQ-9 total score: 14") == []
    assert _kinds("PHQ-9 14/27 Moderate depression", score="14/27", severity="Moderate depression") == []
    assert _kinds("PHQ-9", "Total 14 (range 0-27)", max_score="27") == []


@pytest.mark.parametrize("name", ["Suicide Behaviors Questionnaire-Revised (SBQ-R)", "Columbia-Suicide Severity Rating Scale", "PHQ-9", "Patient Health Questionnaire 9 item"])
def test_a_whole_questionnaire_is_not_one_question(name):
    assert not questionnaires.one_answer({"instrument": name}) and not questionnaires.one_answer({"instrument": name, "subscale": "Somatic"})


@pytest.mark.parametrize("part", ["Suicidal thoughts", "Suicidal thoughts rating", "Columbia-Suicide Severity Rating Scale", "Item 10"])
def test_a_part_that_words_one_question_is_one(part):
    assert questionnaires.one_answer({"instrument": "MADRS", "subscale": part}) and questionnaires.one_answer({"instrument": "MADRS suicidal thoughts scale"})


def test_what_the_page_does_not_print_is_flagged():
    answers = ("PHQ-9", "Little interest 3", "Feeling down 3", "Trouble sleeping 2")
    assert _kinds(*answers, score="8") == ["value_not_on_row"]  # added up from the answers
    assert _kinds(*answers, score="2") == ["value_from_other_row"]
    assert _kinds("PHQ-9 total 14", max_score="27") == ["max_not_printed"]
    assert _kinds("PHQ-9 total 14", severity="moderate") == ["severity_not_printed"]
    assert _kinds("PHQ-9 total 14", "10-14 moderate", severity="moderate") == ["severity_from_key"]
    assert _kinds("PHQ-9 total 14 moderate", "10-14 moderate", severity="moderate") == []
    assert _kinds("GAD-7 total 14") == ["name_not_on_page"]
    assert _kinds("PHQ-9", "Question 9 1", score="1", subscale="Question 9") == ["one_answer"]
    assert "score_over_max" in _kinds("PHQ-9 30/27", score="30/27")


# ---- staging and the review screen ---------------------------------------------------------------------------------

TEXT = ["Synthetic Visit Note", "Visit Date: 04/22/2024", "Patient: " + OWNER, "PHQ-9 total score: 14/27", "GAD-7 score 8", "Key: 10-14 moderate"]
REPLY = {"doc_type": "visit_note", "doc_date": "2024-04-22", "questionnaires": [
    {"page": 1, "instrument": "PHQ-9", "score": "14/27", "severity": "moderate"}, {"page": 1, "instrument": "GAD-7", "score": "8"}]}


@pytest.fixture
def staged(fx):
    path = fx.cfg.raw_roots["pa1"] / "visits" / "visit.pdf"
    path.parent.mkdir()
    _digital_pdf(path, "\n".join(TEXT))
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    rep = extract.run_extract(fx.cfg, FakeTranscriber({sha: REPLY}), [sha[:16]])
    assert (rep.staged, rep.questionnaire_rows) == (1, 2), rep.problems
    return fx, sha[:16]


def test_scores_are_staged_with_their_checks(staged):
    fx, doc_id = staged
    s = json.loads((fx.data_root / "staging" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    assert [(c["table"], c["index"], c["kind"]) for c in s["checks"]] == [("questionnaires", 0, "severity_from_key")]
    assert s["record"]["questionnaires"] == [_score(day=None, severity="moderate"), _score("GAD-7", "8", None, day=None)]


def test_a_text_note_is_read_with_its_lines(fx):
    path = fx.cfg.raw_roots["pa1"] / "notes" / "visit.md"
    path.parent.mkdir()
    path.write_text("# Visit\n\n| Questionnaire | Score |\n|---|---|\n| PHQ-9 | 14/27 |\n| GAD-7 | 8 |\n", encoding="utf-8", newline="\n")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    rows = [{"line": 5, "instrument": "PHQ-9", "score": "14", "max_score": "27"}, {"line": 6, "instrument": "GAD-7", "score": "9"}]
    rep = extract.run_extract(fx.cfg, FakeTranscriber({sha: {"doc_type": "visit_note", "questionnaires": rows}}), [sha[:16]])
    assert (rep.staged, rep.questionnaire_rows) == (1, 2), rep.problems
    s = json.loads((fx.data_root / "staging" / "pa" / f"{sha[:16]}.json").read_text(encoding="utf-8"))
    assert [(r["line"], r["score_num"]) for r in s["record"]["questionnaires"]] == [(5, 14.0), (6, 9.0)]
    assert [c["index"] for c in s["checks"] if c["table"] == "questionnaires"] == [1]


def test_rows_can_be_corrected_dropped_and_added(staged):
    fx, doc_id = staged
    html = _client(fx).get(f"/review/pa/{doc_id}").text
    assert "Questionnaires" in html and "only in a key of score bands" in html
    form = _form(review_screen.screen(fx.data_root, "pa", doc_id)) | {
        "quest-0-severity": "", "quest-1-drop": "on",
        "questadd-0-at": "1", "questadd-0-instrument": "AUDIT-C", "questadd-0-score_raw": "3/12"}
    review_save.verify(fx.data_root, "pa", doc_id, form, "desktop")
    assert _verified(fx, doc_id)["questionnaires"] == [_score(), _score("AUDIT-C", "3", "12")]
    run_rebuild(fx.ctx, fx.cfg)


@pytest.mark.parametrize("change, words", [
    ({"quest-0-score_raw": ""}, "has no score"), ({"quest-0-score_max": "many"}, "isn't a number"), ({"quest-0-instrument": ""}, "[Qq]uestionnaire|instrument"),
    ({"quest-0-subscale": "Question 9"}, "answer to one question"), ({"quest-0-subscale": "How often do you worry"}, "answer to one question"),
    ({"quest-0-answered_at": "2024-13-40"}, "date"), ({"quest-0-severity": f"as {OWNER} said"}, "identifier"),
])
def test_a_row_that_is_not_a_score_is_refused(staged, change, words):
    fx, doc_id = staged
    with pytest.raises(UserError, match=words):
        review_save.verify(fx.data_root, "pa", doc_id, _form(review_screen.screen(fx.data_root, "pa", doc_id)) | change, "desktop")
    assert not review_files.verified_path(fx.data_root, "pa", doc_id).exists()


@pytest.mark.parametrize("bad", [{"score_raw": None}, {"instrument": None}, {"score_max": "about 27"}])
def test_a_verified_file_without_a_score_is_refused(bad):
    row = {k: v for k, v in (_score() | bad).items() if v is not None}
    with pytest.raises(UserError):
        records.check_document(VISIT, {"doc_id": VISIT, "source_kind": "digital", "pages": 1, "questionnaires": [row]})


# ---- Trends, search and follow-ups -------------------------------------------------------------------------------


def _charts(fx, *docs):
    for doc_id, rows in docs:
        _save(fx, doc_id, doc_type="visit_note", questionnaires=rows)
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        return score_charts.score_charts(conn, "pa")
    finally:
        conn.close()


def test_one_line_per_questionnaire_part_and_maximum(fx):
    got = _charts(fx, (VISIT, [_score(severity="Moderate"), _score(score="12", top=None), _score(score="50%", top=None), _score(score="5", subscale="Somatic")]),
                  (LATER_VISIT, [_score("Patient Health Questionnaire-9 (PHQ-9)", "9", day="2024-08-01"), _score(), _score("GAD-7", "mild", None), _score("GAD-7", "4", None, day="2024-08")]))
    assert sorted((c.subscale or "", c.scale, [(p.day, p.value) for p in c.points]) for c in got["charts"]) == [
        ("", "%", [("2024-04-22", 50.0)]), ("", "maximum not printed", [("2024-04-22", 12.0)]),
        ("", "out of 27", [("2024-04-22", 14.0), ("2024-08-01", 9.0)]), ("Somatic", "out of 27", [("2024-04-22", 5.0)])]
    joined = next(c for c in got["charts"] if len(c.points) == 2)
    assert joined.points[0].also_in == [LATER_VISIT] and joined.points[1].note == "" and joined.severity is None
    assert [r["why"] for r in got["left_out"]] == ["the score isn't one number", "no full date"]
    text = json.dumps(score_charts.figure(joined).to_plotly_json(), default=str)
    assert "printed severity: Moderate" in text and "printed range" not in text and '"shapes"' not in text


def test_shared_initials_do_not_join_two_questionnaires(fx):
    got = _charts(fx, (VISIT, [_score("Pain intensity (VAS)", "7", "10"), _score("Neck Disability Index (NDI)", "20", "50")]),
                  (LATER_VISIT, [_score("Fatigue severity (VAS)", "3", "10", day="2024-08-01"), _score("VAS", "4", "10", day="2024-08-01"), _score("NDI", "12", "50", day="2024-08-01")]))
    assert sorted([p.value for p in c.points] for c in got["charts"]) == [[3.0], [4.0], [7.0], [20.0, 12.0]]


def test_the_severity_beside_the_latest_score_is_its_own(fx):
    got = _charts(fx, (VISIT, [_score(severity="Moderate"), _score(score="4", severity="Minimal")]), (LATER_VISIT, [_score(severity="Moderate")]))
    chart, = got["charts"]
    assert (chart.points[-1].printed, chart.severity) == ("4 out of 27", "Minimal")


def test_trends_shows_the_scores_and_their_charts(fx):
    write_demo_scores_and_cultures(fx)
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    html = c.get("/trends?profile=pa").text
    section = _text(html[html.index('id="questionnaires"'):html.index('id="cultures"')])
    assert "4 out of 27" in section and "maximum not printed" in section and "22%" in section and "2 scores" in _text(html)
    for href in set(re.findall(r'href="(/trends/pa/score/[^"]+)"', html)):
        r = c.get(href)
        assert r.status_code == 200 and "Content-Security-Policy" in r.headers
    for bad in ("nope", "0" * 16):
        assert c.get(f"/trends/pa/score/{bad}.html").status_code == 404
    found = _text(c.post("/search", data={"q": "phq-9", "profile": "pa"}, headers=POST).text)
    assert "PHQ-9" in found and "11 out of 27" in found


def test_a_later_score_is_suggested_for_a_follow_up_that_names_it(fx):
    _save(fx, VISIT, doc_type="visit_note", follow_ups=[{"page": 1, "text": "Repeat the PHQ-9 in 3 months."}, {"page": 1, "text": "Repeat the zindle test."}], questionnaires=[_score()])
    _save(fx, LATER_VISIT, doc_type="visit_note", doc_date="2024-08-01", questionnaires=[_score(score="9", day="2024-08-01"), _score("GAD-7", "4", "21", day="2024-08-01")])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        loops = [f["suggested"] for f in followups.open_loops(conn, "pa", "2024-09-01") if f["doc_id"] == VISIT]
    finally:
        conn.close()
    assert [(s["doc_id"], s["holds"], s["score"]) for s in loops[0]] == [(LATER_VISIT, "1 questionnaire", 1)]
    assert [s for s in loops[1] if s["score"]] == []


def test_a_later_score_dated_with_a_time_is_suggested_by_its_day(fx):
    _save(fx, VISIT, doc_type="visit_note", follow_ups=[{"page": 1, "text": "Repeat the PHQ-9 in 3 months."}])
    _save(fx, LATER_VISIT, doc_type="visit_note", doc_date="2024-08-01", questionnaires=[_score(score="9", day="2024-08-01T14:05")])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        loop, = [f for f in followups.open_loops(conn, "pa", "2024-09-01") if f["doc_id"] == VISIT]
    finally:
        conn.close()
    assert [(s["doc_id"], s["holds"]) for s in loop["suggested"]] == [(LATER_VISIT, "1 questionnaire")]


# ---- agents ------------------------------------------------------------------------------------------------------


@pytest.fixture
def agents(fx):
    scenario(fx)
    _save(fx, VISIT, doc_type="visit_note", questionnaires=[_score(severity=f"Moderate, says {OWNER}"), _score("GAD-7", "8", None)])
    _save(fx, BIRTH, doc_type="visit_note", questionnaires=[_score("Edinburgh Postnatal Depression Scale (EPDS)", "6", "30"), _score("PHQ-2", "1", "6")])
    confirm_settings(fx)
    rebuild(fx)
    return fx


def test_agents_see_scores_scrubbed_and_none_asked_around_a_birth(agents, run):
    b = evidence.context(agents.ctx.cache_db, agents.data_root, ISSUE, today=TODAY)
    assert [(r["instrument"], r["score_raw"], r.get("score_max")) for r in b["questionnaires"]["listed"]] == [("PHQ-9", "14", "27"), ("GAD-7", "8", None)]
    assert "never infer one from a score" in b["questionnaires"]["note"]
    code, out, err = run(agents.ctx, "query", "SELECT instrument, score_raw, severity FROM questionnaires")
    assert code == 0 and "Moderate" in out and OWNER not in out and "EPDS" not in out and "PHQ-2" not in out, err
    assert "1" not in run(agents.ctx, "query", "SELECT withheld FROM questionnaires")[1].replace("(2 row(s))", "")
    assert "GAD-7" in run(agents.ctx, "doc", VISIT)[1]
    hidden = run(agents.ctx, "doc", BIRTH)[1]
    assert "EPDS" not in hidden and "PHQ-2" not in hidden and "questionnaires" not in hidden
    assert "EPDS" not in evidence.dump(b) and OWNER not in evidence.dump(b)


def test_the_ai_preview_hides_a_questionnaire_asked_around_a_birth(agents):
    html = _client(agents).get(f"/review/pa/{BIRTH}/ai-view").text
    assert "EPDS" not in html and "Kept from AI" in html
    assert "EPDS" in _client(agents).get(f"/review/pa/{BIRTH}/rows").text


def test_a_score_is_cited_as_a_symptom(agents):
    refs = evidence.refs(evidence.context(agents.ctx.cache_db, agents.data_root, ISSUE, today=TODAY))
    by = {r["instrument"]: k for k, r in refs.items() if k.startswith("questionnaires/")}
    assert [t for t, tables in differential_record.KIND_TABLES.items() if "questionnaires" in tables] == ["symptom"]
    conn = sqlite3.connect(agents.ctx.cache_db)
    try:
        got, _ = differential_record.resolve({"direction": "for", "ref": by["PHQ-9"], "note": "Synthetic.", "kind": "symptom"}, "x", refs, conn, 1, {})
    finally:
        conn.close()
    assert got["ref_table"] == "questionnaires" and got["doc_id"] == VISIT
    assert differential_record.evidence_date("questionnaires", refs[by["PHQ-9"]]) == "2024-04-22"
    assert possibilities._cited(by["GAD-7"], refs) == "GAD-7: 8, 2024-04-22"
    assert possibilities._cited(by["PHQ-9"], refs).startswith("PHQ-9: 14 out of 27, Moderate")


def test_older_records_and_caches_still_work(fx):
    old = {"doc_id": VISIT, "revision": 1, "lab_results": [{"page": 1, "analyte_raw": "TSH", "value_raw": "2.1"}]}
    assert rowkey.stamp(old) == rowkey.stamp(old | {"questionnaires": [], "cultures": [], "susceptibilities": []}) == "1-fb3e6ec9"
    ids = write_demo_scores_and_cultures(fx)
    put(fx, "issue.reported", "2024-01-01T00:00:00Z", issue_id=ISSUE, issue="Zindle pain")
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    with conn:
        for table in ("questionnaires", "cultures", "susceptibilities"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] > 0
            conn.execute(f"DROP TABLE {table}")
    conn.close()
    c = _client(fx)
    page = c.get("/trends?profile=pa")
    assert page.status_code == 200 and 'id="questionnaires"' not in page.text and 'id="cultures"' not in page.text
    assert c.post("/search", data={"q": "phq", "profile": "pa"}, headers=POST).status_code == 200
    assert "questionnaires" not in query.document(fx.ctx.cache_db, ids[0], Scrubber([]))


# ---- FHIR --------------------------------------------------------------------------------------------------------


def _survey(text, value, code=None, **more):
    coding = [{"system": "http://loinc.org", "code": code}] if code else []
    return {"resourceType": "Observation", "status": "final", "category": [{"coding": [{"code": "survey"}]}], "effectiveDateTime": "2024-04-22",
            "code": {"text": text, "coding": coding}, "valueInteger": value} | more


def _bundle(*resources):
    return fhir.bundle_record({"resourceType": "Bundle", "entry": [{"resource": r} for r in resources]}, VISIT, Scrubber([]), "desktop")


def test_a_fhir_total_is_a_score_and_an_answer_is_imported_nowhere():
    asked = "Thoughts that you would be better off dead, or of hurting yourself in some way"
    uncategorized = {k: v for k, v in _survey(asked, 1).items() if k != "category"}
    by_code = {k: v for k, v in _survey("Item nine", 1, "44260-8").items() if k != "category"}
    doc, skipped, unread = _bundle(
        _survey("PHQ-9 total", 14, "44261-6"), _survey("Zindle Pain Scale total score [Reported]", 30), _survey("Feeling down", 2, "44255-8"),
        _survey(asked, 1), uncategorized, by_code, _survey("Pain now", 4), {"resourceType": "QuestionnaireResponse", "status": "completed", "item": [{"text": asked}]},
        _survey("PHQ-9 total", 9, "44261-6", status="entered-in-error"),
        _survey("GAD-7 total score", 7, component=[{"code": {"text": "Feeling nervous"}, "valueInteger": 3}]),
        {"resourceType": "Observation", "status": "final", "code": {"text": "Panel"}, "component": [{"code": {"text": asked}, "valueInteger": 1}, {"code": {"text": "TSH"}, "valueInteger": 2}]})
    assert [(q["instrument"], q["score_num"]) for q in doc["questionnaires"]] == [("PHQ-9", 14.0), ("Zindle Pain Scale", 30.0), ("GAD-7", 7.0)]
    assert [r["analyte_raw"] for r in doc["lab_results"]] == ["TSH"]
    assert (skipped, unread) == (9, 0) and doc["doc_date"] == "2024-04-22"
    assert not re.search("dead|hurting|nervous|Feeling down", json.dumps(doc))
    records.check_document(VISIT, doc)


@pytest.mark.parametrize("name, code, more", [
    ("Wish to be dead", None, {}), ("Have you wished you were dead or wished you could go to sleep and not wake up", "93246-1", {}), ("PHQ-9 question 9", None, {}),
    ("Feeling nervous, anxious, or on edge", "69725-0", {}), ("Drinks on a typical day", "68518-0", {"category": [{"coding": [{"code": "social-history"}]}]}),
    ("Suicidal thoughts Montgomery-Asberg depression rating scale", None, {}), ("Suicide item, Hamilton depression rating scale", None, {}), ("Suicidal ideation rating", None, {}),
    ("C-SSRS screen", None, {}), ("PHQ-9 score", None, {}),
])
def test_an_answer_with_no_survey_category_is_known_by_its_code_name_or_wording(name, code, more):
    res = {k: v for k, v in _survey(name, 2, code).items() if k != "category"} | more
    doc, skipped, _ = _bundle(res)
    assert skipped == 1 and doc["lab_results"] == [] and "questionnaires" not in doc


@pytest.mark.parametrize("name", ["GAD-65 antibody", "GAD2 antibody", "GAD-2 Ab", "GAD antibodies", "Coenzyme Q10", "Factor 8 activity", "TSH"])
def test_a_lab_name_is_not_taken_for_a_question(name):
    doc, skipped, _ = _bundle({k: v for k, v in _survey(name, 2).items() if k != "category"})
    assert skipped == 0 and [r["analyte_raw"] for r in doc["lab_results"]] == [name]


def test_a_total_with_no_survey_category_is_a_score():
    doc, _skipped, _ = _bundle({k: v for k, v in _survey("Patient Health Questionnaire 9 item (PHQ-9) total score [Reported]", 6).items() if k != "category"})
    assert doc["lab_results"] == [] and [q["score_raw"] for q in doc["questionnaires"]] == ["6"]


def test_the_demo_bundle_keeps_the_total_and_counts_the_answer():
    doc, _skipped, _ = fhir.bundle_record(fhir_bundle(), VISIT, Scrubber([]), "desktop")
    assert [(q["instrument"], q["score_raw"]) for q in doc["questionnaires"]] == [("PHQ-9", "6")]
    assert "Little interest" not in json.dumps(doc)
