"""EEGs, allergy skin tests, and bladder, gut and balance tests: what is read, kept apart and never taken for something else."""

import json

import pytest
from conftest import confirm_settings
from dx_scenario import ISSUE, TODAY, rebuild, scenario
from test_fhir import _loinc
from test_measurements import POST, _client, _form, _page, _row, _save, _text, _verified

from diagnoser import (
    contract, evidence, extract, fhir, followups, inventory, measurements, missing_records, review_files,
    review_save, review_screen, review_words, test_numbers, textdoc, trends,
)
from diagnoser.checks import check_homes, check_measurements, check_skin_allergies, printed_lines
from diagnoser.fixtures import _digital_pdf, write_demo_tests
from diagnoser.inventory import sha256_file
from diagnoser.measurements import BALANCE, BLADDER, EEG, GUT, LESS_COMMON, SKIN
from diagnoser.rebuild import run_rebuild
from diagnoser.scrub import Scrubber
from diagnoser.transcribe import FakeTranscriber

ONE, TWO = "d0000000000000a1", "d0000000000000a2"


def _num(name, value, unit=None, day="2024-04-22", *, kind, **more):
    return _row(name, value, unit, day, kind=kind, **({"site": None, "method": None} | more))


def _read(name, value, unit=None, *, kind=SKIN, section=None, method=None, **more):
    return {"page": 1, "kind": kind, "name": name, "value": value, "unit": unit, "section": section, "method": method, "site": None, "ref_range": None, "flag": None} | more


def _model(fx, *docs):
    for doc_id, rows in zip((ONE, TWO), docs, strict=False):
        _save(fx, doc_id, doc_type="other", measurements=rows)
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        got = test_numbers.test_numbers(conn, "pa")
    finally:
        conn.close()
    return [c for _k, _label, charts in got["groups"] for c in charts], got["left_out"]


# ---- what is asked for, and what a record keeps ------------------------------------------------------------------


def test_the_two_schemas_and_the_labels_know_every_kind():
    assert set(LESS_COMMON) < set(measurements.TESTS) and all(k.endswith("_test") for k in LESS_COMMON)
    assert contract.validate({"doc_type": "other", "measurements": [{"page": 1, "kind": k, "name": "x", "value": "1"} for k in LESS_COMMON]})
    assert contract.validate_text({"doc_type": "other", "measurements": [{"line": 1, "kind": k, "name": "x", "value": "1"} for k in LESS_COMMON]})
    assert dict(review_words.KIND_LABELS)[EEG] == measurements.title(EEG) == "EEG" and measurements.title(SKIN) == "Allergy skin test"


@pytest.mark.parametrize("prompt", [contract.PROMPT, contract.TEXT_PROMPT])
def test_both_prompts_say_where_each_look_alike_goes(prompt):
    said = " ".join(prompt.split())
    for kind in LESS_COMMON:
        assert f"{kind})" in said
    assert "a hydrogen or methane breath test (gut_test)" in said and "a urea breath test for H. pylori are lab_results" in said
    assert "An allergy blood test, as IgE to an allergen" in said and "residual in an ultrasound report is kind imaging" in said
    assert "A positive skin test or a positive IgE is a test result, never an allergy" in said and "never turn a grade into a number" in said
    assert "findings and impression go whole in imaging_studies" in said and "impression of any other test go whole in notes" in said


@pytest.mark.parametrize("value", ["2+", "+++", "+/-", "?+", "negative", "absent", "3 mm x 4 mm"])
def test_a_grade_or_a_word_is_kept_as_printed(value):
    ex = contract.validate({"doc_type": "other", "measurements": [{"page": 1, "kind": SKIN, "name": "Cat hair", "value": value}]})
    (row,) = extract.to_record(ex, Scrubber([]))["measurements"]
    assert row["value_raw"] == row["value_text"] == value and "value_num" not in row


# ---- the checks --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("printed, read, good", [
    ("2+", "2+", True), ("+++", "+++", True), ("+/-", "+/-", True), ("(2+)", "2+", True), ("2 +", "2+", True), ("negative", "negative", True), ("-", "-", True),
    ("2", "2+", False), ("3+", "2+", False), ("++", "+++", False), ("+++", "++", False), ("12+", "2+", False), ("2+", "2", False),
])
def test_a_grade_is_checked_sign_by_sign(printed, read, good):
    found = check_measurements([_read("Cat hair", read)], _page(f"Cat hair {printed}"), [])
    assert (not found) is good, found


def test_a_skin_size_and_a_blood_ige_of_one_allergen_are_two_results():
    page = _page("Cat hair 5 mm", "Cat hair 5 kU/L")
    ige = {"page": 1, "analyte": "Cat hair", "value": "5", "unit": "kU/L"}
    assert check_measurements([_read("Cat hair", "5", "mm")], page, [ige]) == []
    assert [c.kind for c in check_measurements([_read("Cat hair", "5", "mm")], page, [ige | {"unit": "mm"}])] == ["also_a_lab_result"]
    rows = {"measurements": [_read("Cat hair", "5", "mm") | {"line": 1}], "lab_results": [ige | {"line": 1}]}
    assert not [c for c in textdoc.check_text(rows, ["Cat hair: skin 5 mm, IgE 5 kU/L"])[0] if c.kind == "also_a_lab_result"]


@pytest.mark.parametrize("measured, lab, found", [
    (_read("Cat dander IgE", "5.2", "kU/L"), None, "belongs_in_labs"), (_read("Cat dander", "5.2", "kU/L", method="ImmunoCAP"), None, "belongs_in_labs"),
    (_read("Urea breath test", "negative", kind=GUT), None, "belongs_in_labs"), (_read("Cat dander", "5", "mm", section="prick, wheal"), None, None),
    (_read("Hydrogen", "31", "ppm", kind=GUT, section="lactulose, 120 min"), None, None),
    (None, ("Cat dander wheal", "5", "mm"), "belongs_in_measurements"), (None, ("Skin prick test cat", "positive", None), "belongs_in_measurements"),
    (None, ("Hydrogen, breath 60 min", "31", "ppm"), "belongs_in_measurements"), (None, ("Cat dander IgE", "5.2", "kU/L"), None),
    (None, ("Urea breath test", "negative", None), None), (None, ("Tuberculin skin prick test", "negative", None), None), (None, ("H. pylori stool antigen", "negative", None), None),
    (None, ("Allergy skin test, cat", "5", "mm"), "belongs_in_measurements"), (None, ("Scratch test cat", "2+", None), "belongs_in_measurements"), (None, ("PPD skin test", "0", "mm"), None),
])
def test_a_result_in_the_wrong_list_is_marked(measured, lab, found):
    labs = [dict(zip(("analyte", "value", "unit"), lab, strict=False))] if lab else []
    assert [k for _t, _i, k in check_homes([measured] if measured else [], labs)] == ([found] if found else [])


PANEL = ("Histamine control 6 mm", "Saline control 0 mm", "Cat hair 2+", "Penicillin 7 mm")
TESTED = [_read("Histamine control", "6", "mm"), _read("Saline control", "0", "mm"), _read("Cat hair", "2+"), _read("Penicillin", "7", "mm")]


@pytest.mark.parametrize("lines, substance, only_tested", [
    (PANEL, "Cat hair", True), (PANEL, "Cat", True), (PANEL, "Penicillin", True),
    (("Allergies: Penicillin (hives)", *PANEL), "Penicillin", False), (("Patient is allergic to cat hair 2+", *PANEL), "Cat hair", False),
    (PANEL, "Histamine", False),  # a control isn't an allergen, so nothing was tested under that name
    (("Allergies: Zindleberry", *PANEL), "Zindleberry", False), (("Allergies: cat hair 2+", *PANEL), "Cat hair", False),
    ((*PANEL, "Impression: Positive skin tests to cat hair and dog"), "Cat hair", True), (("Allergens tested: cat hair, dog", *PANEL), "Cat hair", True),
    (("Cat hair", "2+"), "Cat hair", True), (("No history of allergy to cat hair", *PANEL), "Cat hair", True), (("Tested for allergy to cat hair", *PANEL), "Cat hair", True),
    (("Allergies: none known", *PANEL), "Cat hair", True), (("Allergic rhinitis with sensitization to cat hair", *PANEL), "Cat hair", True),
    (("Allergy: positive skin tests to cat hair", *PANEL), "Cat hair", True), (("Allergy to dust mite; cat hair tested positive", *PANEL), "Cat hair", True),
    (("Allergies", "NKDA", *PANEL), "Cat hair", True), (("Allergies", "None known", "Medications", "Cetirizine 10 mg", *PANEL), "Cat hair", True),
    (("Allergy results: cat hair 2+", *PANEL), "Cat hair", True), (("Allergy to dog, cat hair positive", *PANEL), "Cat hair", True),
    (("Seasonal allergies, skin test positive to cat hair", *PANEL), "Cat hair", True), (("Family history: mother allergic to cat hair", *PANEL), "Cat hair", True),
    (("Allergies: Penicillin, no reaction recorded", *PANEL), "Penicillin", False), (("Allergic reaction to penicillin in 2010", *PANEL), "Penicillin", False),
    (("Penicillin-allergic", *PANEL), "Penicillin", False), (("Drug allergies: Sulfa, latex,", "Penicillin, aspirin", *PANEL), "Penicillin", False),
    (("Allergic to dog, cat hair and dust", *PANEL), "Cat hair", False),
    ((*PANEL, "Assessment: cat hair allergy"), "Cat hair", False), (("Known drug allergies", "Penicillin", *PANEL), "Penicillin", False),
    (("Patient is allergic to", "cat hair and dogs", *PANEL), "Cat hair", False), (("Drug allergies", "Penicillin", "Skin prick test", *PANEL), "Cat hair", True),
])
def test_an_allergy_that_is_only_a_skin_tests_result_is_marked(lines, substance, only_tested):
    allergies, meds = [{"page": 1, "substance": substance}], [{"page": 1, "name_raw": substance, "context": c} for c in ("med_list", "allergy")]
    assert check_skin_allergies(allergies, meds, TESTED, printed_lines(_page(*lines))) == ([("allergies", 0), ("med_mentions", 1)] if only_tested else [])
    text = {"allergies": [{"line": next(n for n, x in enumerate(lines, 1) if substance.casefold() in x.casefold()), "substance": substance}], "measurements": [
        m | {"line": n} for m in TESTED for n, x in enumerate(lines, 1) if x.startswith(m["name"])]}
    assert ("allergy_only_tested" in [c.kind for c in textdoc.check_text(text, list(lines))[0]]) is only_tested


def test_every_new_check_has_words_on_the_review_page():
    assert {"allergy_only_tested", "belongs_in_labs", "belongs_in_measurements"} <= set(review_words.CHECK_LABELS)


SKIN_TEXT = ["Synthetic Allergy Clinic", "Date: 04/22/2024", "Skin prick test", *PANEL, "Impression: Synthetic sensitization, no advice given."]
SKIN_REPLY = {"doc_type": "other", "doc_date": "2024-04-22", "notes": [{"page": 1, "section": "Impression", "text": "Synthetic sensitization, no advice given."}],
              "allergies": [{"page": 1, "substance": "Cat hair"}],
              "measurements": [{"page": 1, "kind": SKIN, "name": m["name"], "value": m["value"], "unit": m["unit"], "section": "prick", "method": "Skin prick test"} for m in TESTED]}


@pytest.fixture
def staged(fx):
    path = fx.cfg.raw_roots["pa1"] / "tests" / "skin.pdf"
    path.parent.mkdir()
    _digital_pdf(path, "\n".join(SKIN_TEXT))
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    rep = extract.run_extract(fx.cfg, FakeTranscriber({sha: SKIN_REPLY}), [sha[:16]])
    assert rep.staged == 1, rep.problems
    return fx, sha[:16]


def test_a_skin_test_is_read_reviewed_and_makes_no_allergy(staged):
    fx, doc_id = staged
    s = json.loads(review_files.staging_path(fx.data_root, "pa", doc_id).read_text(encoding="utf-8"))
    assert [(c["table"], c["kind"]) for c in s["checks"]] == [("allergies", "allergy_only_tested")]  # the one the reply made up
    model = review_screen.screen(fx.data_root, "pa", doc_id)
    allergy = next(g["prefix"] for g in model["others"] if g["table"] == "allergies")
    page = _text(_client(fx).get(f"/review/pa/{doc_id}").text)
    assert "a positive skin test isn't an allergy" in page and "Allergy skin test" in page
    review_save.verify(fx.data_root, "pa", doc_id, _form(model) | {f"{allergy}-0-drop": "on", "measadd-0-at": "1", "measadd-0-name": "Dust mite", "measadd-0-value_raw": "1+",
                                                              "measadd-0-kind": SKIN, "measadd-0-section": "prick"}, "desktop")
    rec = _verified(fx, doc_id)
    assert not rec.get("allergies") and [(r["name"], r["value_raw"]) for r in rec["measurements"]][2:] == [("Cat hair", "2+"), ("Penicillin", "7"), ("Dust mite", "1+")]
    assert "no advice given" in rec["notes"][0]["text"]


# ---- charts ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind, a, b, together", [
    (EEG, {"name": "PDR", "unit": "Hz"}, {"name": "Posterior dominant rhythm", "unit": "Hz"}, True),
    (EEG, {"name": "PDR", "unit": "Hz", "section": "awake"}, {"name": "PDR", "unit": "Hz", "section": "drowsy"}, False),
    (EEG, {"name": "Amplitude", "unit": "uV", "site": "O1"}, {"name": "Amplitude", "unit": "uV", "site": "O2"}, False),
    (SKIN, {"name": "Cat hair", "unit": "mm", "section": "prick, wheal"}, {"name": "Cat hair", "unit": "mm", "section": "wheal, prick"}, True),
    (SKIN, {"name": "Cat hair", "unit": "mm", "section": "prick, wheal"}, {"name": "Cat hair", "unit": "mm", "section": "prick, flare"}, False),
    (SKIN, {"name": "Cat hair", "unit": "mm", "method": "Skin prick test"}, {"name": "Cat hair", "unit": "mm", "method": "Intradermal test"}, False),
    (SKIN, {"name": "Nickel", "unit": "mm", "section": "patch, 48 h"}, {"name": "Nickel", "unit": "mm", "section": "patch, 96 h"}, False),
    (SKIN, {"name": "Histamine control", "unit": "mm"}, {"name": "Histamine", "unit": "mm", "section": "control"}, True),
    (SKIN, {"name": "Histamine control", "unit": "mm"}, {"name": "Saline control", "unit": "mm"}, False),
    (SKIN, {"name": "Positive control", "unit": "mm"}, {"name": "Negative control", "unit": "mm"}, False),
    (BLADDER, {"name": "Qmax", "unit": "mL/s"}, {"name": "Maximum flow rate", "unit": "ml/sec"}, True),
    (BLADDER, {"name": "Qmax", "unit": "mL/s"}, {"name": "Average flow rate", "unit": "mL/s"}, False),
    (BLADDER, {"name": "Qmax", "unit": "mL/s", "method": "Uroflowmetry"}, {"name": "Qmax", "unit": "mL/s", "method": "Pressure-flow study"}, False),
    (BLADDER, {"name": "Pdet", "unit": "cmH2O", "section": "filling"}, {"name": "Pdet", "unit": "cmH2O", "section": "voiding"}, False),
    (BLADDER, {"name": "Pdet", "unit": "cmH2O", "position": "seated"}, {"name": "Pdet", "unit": "cmH2O", "position": "standing"}, False),
    (GUT, {"name": "IRP", "unit": "mmHg"}, {"name": "Integrated relaxation pressure", "unit": "mmHg"}, True),
    (GUT, {"name": "IRP", "unit": "mmHg"}, {"name": "Median IRP", "unit": "mmHg"}, False),
    (GUT, {"name": "DCI", "unit": "mmHg.s.cm", "section": "supine"}, {"name": "DCI", "unit": "mmHg.s.cm", "section": "upright"}, False),
    (GUT, {"name": "Percent retained at 4 h", "unit": "%"}, {"name": "Percent retained", "unit": "%", "section": "at 4 hours"}, True),
    (GUT, {"name": "Percent retained", "unit": "%", "section": "2 h"}, {"name": "Percent retained", "unit": "%", "section": "4 h"}, False),
    (GUT, {"name": "Percent retained", "unit": "%", "section": "4 h"}, {"name": "Percent retained", "unit": "%", "section": "240 min"}, False),  # never converted
    (GUT, {"name": "Hydrogen", "unit": "ppm", "section": "lactulose, 60 min"}, {"name": "Hydrogen", "unit": "ppm", "section": "60 minutes", "method": "Glucose breath test"}, False),
    (GUT, {"name": "Hydrogen", "unit": "ppm", "section": "60 min"}, {"name": "Methane", "unit": "ppm", "section": "60 min"}, False),
    (GUT, {"name": "Resting pressure", "unit": "mmHg", "method": "Anorectal manometry"}, {"name": "Resting pressure", "unit": "mmHg", "method": "Esophageal manometry"}, False),
    (GUT, {"name": "Acid exposure time", "unit": "%", "section": "on PPI"}, {"name": "AET", "unit": "%", "section": "off PPI"}, False),
    (BALANCE, {"name": "Unilateral weakness", "unit": "%", "site": "right"}, {"name": "UW", "unit": "%", "site": "Right"}, True),
    (BALANCE, {"name": "Unilateral weakness", "unit": "%", "site": "right"}, {"name": "UW", "unit": "%", "site": "left"}, False),
    (BALANCE, {"name": "Unilateral weakness", "unit": "%"}, {"name": "Canal paresis", "unit": "%"}, False),
    (BALANCE, {"name": "Gain", "method": "vHIT"}, {"name": "Gain", "method": "Rotary chair"}, False),
    (BALANCE, {"name": "P1 latency", "unit": "ms", "method": "cVEMP"}, {"name": "P1 latency", "unit": "ms", "method": "oVEMP"}, False),
    (BALANCE, {"name": "Gain", "method": "vHIT", "section": "horizontal canal"}, {"name": "Gain", "method": "vHIT", "section": "lateral canal"}, True),
    (BALANCE, {"name": "Gain", "method": "vHIT", "site": "right horizontal canal"}, {"name": "Gain", "method": "vHIT", "site": "Right lateral canal"}, True),
    (BALANCE, {"name": "Gain", "method": "vHIT", "site": "right horizontal canal"}, {"name": "Gain", "method": "vHIT", "site": "left horizontal canal"}, False),
])
def test_only_comparable_values_share_a_chart(fx, kind, a, b, together):
    charts, left_out = _model(fx, [_num(value="8", kind=kind, **a)], [_num(value="9", day="2023-04-01", kind=kind, **b)])
    assert not left_out and len(charts) == (1 if together else 2)


def test_a_grade_is_listed_and_never_drawn(fx):
    charts, left_out = _model(fx, [_num("Cat hair", v, kind=SKIN, section="prick") for v in ("2+", "+1", "negative")])
    assert not charts and [(r["printed"], r["section"], r["why"]) for r in left_out] == [(v, "prick", "the value isn't one number") for v in ("2+", "+1", "negative")]


@pytest.mark.parametrize("kind, name, section, control", [
    (SKIN, "Histamine", None, True), (SKIN, "Histamine 10 mg/mL", None, True), (SKIN, "Normal saline", None, True), (SKIN, "Negative control", None, True),
    (SKIN, "Glycerin", "prick, control", True), (SKIN, "Cat hair", None, False), (SKIN, "Histamine fish extract", None, False), (GUT, "Saline", None, False),
])
def test_a_control_is_known_by_its_own_words(kind, name, section, control):
    assert measurements.is_control(kind, name, section) is control
    row = {"kind": kind, "name": name, "section": section, "position": None}
    assert ("control" in f"{name} {measurements.measured_under(row)}".casefold()) is control


def test_the_page_shows_the_demo_tests_with_their_controls(fx):
    write_demo_tests(fx)
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    text = _text(c.get("/trends?profile=pa").text)
    for words in ("EEG (2)", "Allergy skin test (4)", "Bladder function test (4)", "Gut motility or reflux test (9)", "Balance test (2)", "Lung test (4)", "prick, wheal, control", "2+"):
        assert words in text
    assert text.index("solid meal, 1 h") < text.index("solid meal, 2 h") < text.index("solid meal, 4 h")
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        assert conn.execute("SELECT count(*) FROM allergies WHERE substance IN ('Zindle grass', 'Cat hair')").fetchone()[0] == 0
        charts = [x for _k, _l, cs in test_numbers.test_numbers(conn, "pa")["groups"] for x in cs]
        assert conn.execute("SELECT count(*) FROM imaging_studies WHERE modality LIKE 'Gastric%' AND impression IS NOT NULL").fetchone()[0] == 1
    finally:
        conn.close()
    wheal = next(x for x in charts if x.name == "Zindle grass" and "wheal" in x.section)
    assert "7 mm" in c.get(f"/trends/pa/test/{wheal.key}.html").text
    found = _text(c.post("/search", data={"q": "histamine", "profile": "pa"}, headers=POST).text)
    assert "6 mm, prick, wheal, control" in found


# ---- what agents see ---------------------------------------------------------------------------------------------


def _bundle(fx):
    return evidence.context(fx.ctx.cache_db, fx.data_root, ISSUE, today=TODAY)


def test_agents_get_the_rows_as_printed_and_no_allergy(fx):
    scenario(fx)
    before = _allergies(fx)
    _save(fx, ONE, doc_type="other", measurements=[_num("Histamine", "6", "mm", kind=SKIN, section="prick, wheal, control"), _num("Cat hair", "2+", kind=SKIN, section="prick"),
                                                   _num("Hydrogen", "31", "ppm", kind=GUT, section="lactulose, 120 min")])
    confirm_settings(fx)
    rebuild(fx)
    m = _bundle(fx)["measurements"]
    assert {(r["name"], r["value_raw"], r["section"]) for r in m["listed"] if r["doc_id"] == ONE} == {
        ("Histamine", "6", "prick, wheal, control"), ("Cat hair", "2+", "prick"), ("Hydrogen", "31", "lactulose, 120 min")}
    assert "never write a positive skin test as an allergy" in m["note"] and "not an allergen" in m["note"]
    assert _allergies(fx) == before


def _allergies(fx):
    if not fx.ctx.cache_db.exists():
        return 0
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        return conn.execute("SELECT count(*) FROM allergies").fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize("beside, hidden", [
    ({}, False), ({"notes": [{"text": "Stress leakage, 6 months postpartum."}]}, True), ({"notes": [{"text": "Symptoms began after vaginal delivery."}]}, True),
    ({"notes": [{"text": "Leaks since her last birth."}]}, True), ({"conditions": [{"label": "Postnatal pelvic floor weakness"}]}, True),
    *(({"notes": [{"text": t}]}, True) for t in ("6 weeks after cesarean section", "after C-section in May", "Had a caesarean in May.", "8 weeks after giving birth",
                                                 "third-degree tear at delivery in May 2023", "delivered a baby 3 months ago", "Currently breastfeeding.", "nursing her newborn", "tired since her newborn son arrived", "nursing the baby", "8 weeks post delivery", "after having a baby in May", "since having her baby",
                                                 "since her son was born", "2 vaginal births", "Emergency c/section in May", "s/p SVD x2 in May 2023", "OASIS repair in May", "since the birth of her son")),
    ({"notes": [{"text": "Seen at 20 weeks gestation."}]}, True), ({"notes": [{"text": "Eczema since birth. Drug delivery device tested."}]}, False),
])
@pytest.mark.parametrize("kind", LESS_COMMON)
def test_words_that_date_a_pregnancy_or_a_birth_withhold_the_tests(kind, beside, hidden):
    assert measurements.withheld({"measurements": [_num("Zindle", "8", kind=kind)]} | beside) is hidden


def test_ordinary_test_words_withhold_nothing():
    rows = [_num("P1 latency", "14", "ms", kind=BALANCE, method="Cervical VEMP", section="AC 500 Hz"), _num("First desire", "150", "mL", kind=BLADDER, section="filling"),
            _num("LES length", "3", "cm", kind=GUT, section="supine"), _num("PDR", "9", "Hz", kind=EEG), _num("Cat hair", "5", "mm", kind=SKIN)]
    assert not measurements.withheld({"measurements": rows})


def test_a_premature_babys_age_on_an_eeg_withholds_it():
    assert measurements.withheld({"measurements": [_num("PDR", "4", "Hz", kind=EEG)], "notes": [{"text": "Post-menstrual age 34 weeks."}]})


# ---- the names of the tests --------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind, name, method, section, study", [
    (EEG, "PDR", None, None, ("eeg", False)), (EEG, "PDR", "Routine EEG", None, ("eeg", True)),
    (SKIN, "Cat hair", None, "prick, wheal", ("skin_prick", True)), (SKIN, "Nickel", None, "patch, 48 h", ("patch_test", True)), (SKIN, "Cat hair", None, None, None),
    (BLADDER, "Qmax", "Uroflowmetry", None, ("uroflow", True)), (BLADDER, "Pdet at Qmax", "Urodynamics", "voiding", ("urodynamics", True)), (BLADDER, "Qmax", None, None, ("uroflow", False)),
    (GUT, "IRP", "High-resolution manometry", None, ("esophageal_manometry", True)), (GUT, "Resting pressure", "High-resolution anorectal manometry", None, ("anorectal_manometry", True)),
    (GUT, "Acid exposure time", None, None, ("ph_study", True)), (GUT, "Percent retained", "Gastric emptying scintigraphy", "4 h", ("gastric_emptying", True)),
    (GUT, "Hydrogen", "Lactulose breath test", None, ("breath_test", True)), (GUT, "Percent retained", "Colonic transit study", None, ("transit_study", True)), (GUT, "Pressure", None, None, None),
    *((GUT, "Pressure", f"{organ} manometry", None, None) for organ in ("Antroduodenal", "Colonic", "Small bowel", "Sphincter of Oddi", "High-resolution colonic", "Antroduodenal high-resolution")),
    (GUT, "Antral pressure", "High-resolution manometry", None, None), (GUT, "Anal resting pressure", "High-resolution manometry", None, None), (GUT, "Resting pressure", "Esophageal manometry", None, ("esophageal_manometry", True)),
    (GUT, "Basal pressure", "Esophageal high-resolution manometry", None, ("esophageal_manometry", True)), (GUT, "Gastric pressure", "High-resolution manometry", None, ("esophageal_manometry", True)), (GUT, "Distensibility", "Impedance planimetry", None, None),
    (BALANCE, "Unilateral weakness", None, None, ("vng", True)), (BALANCE, "Gain", "vHIT", None, ("vhit", True)), (BALANCE, "P1 latency", "cVEMP", None, ("vemp", True)),
    (BALANCE, "Gain", "Rotary chair", None, ("rotary_chair", True)), (BALANCE, "Composite score", "Posturography", None, ("posturography", True)), (BALANCE, "Gain", None, None, None),
])
def test_a_result_names_its_study_only_by_its_own_words(kind, name, method, section, study):
    assert test_numbers.study(kind, name, method, section) == study
    if study:
        assert study[0] in missing_records.STUDIES and study[0] in followups._TESTS


@pytest.mark.parametrize("text, title", [
    ("EEG in March 2023 was normal.", "EEG"), ("Skin prick testing in March 2023 was negative.", "allergy skin test"), ("Patch testing in March 2023 was negative.", "patch test"),
    ("Urodynamics in March 2023 were normal.", "urodynamics"), ("Uroflowmetry of March 2023 was normal.", "urine flow test"),
    ("Esophageal manometry in March 2023 was normal.", "esophageal manometry"), ("Anorectal manometry in March 2023 was normal.", "anorectal manometry"),
    ("Esophageal pH monitoring in March 2023 was normal.", "reflux (pH) test"), ("Gastric emptying study in March 2023 was normal.", "gastric emptying study"),
    ("Colonic transit study in March 2023 was normal.", "gut transit study"), ("Lactulose breath test in March 2023 was negative.", "hydrogen or methane breath test"),
    ("VNG in March 2023 was normal.", "VNG or caloric test"), ("Video head impulse test in March 2023 was normal.", "video head impulse test"),
    ("Cervical VEMP in March 2023 was normal.", "VEMP test"), ("Rotary chair testing in March 2023 was normal.", "rotary chair test"), ("Posturography in March 2023 was normal.", "posturography"),
    ("Urea breath test in March 2023 was negative.", None), ("Head impulse test in March 2023 was normal.", None), ("Urine pH in March 2023 was normal.", None),
])
def test_a_mention_of_one_is_listed_when_no_report_is_held(fx, text, title):
    _save(fx, ONE, doc_type="visit_note", doc_date="2024-01-05", notes=[{"page": 1, "text": text}])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        titles = [g.title for g in missing_records.find(conn, "pa", [])]
    finally:
        conn.close()
    assert (title in titles) if title else not {t for t in titles if "test" in t or "reflux" in t}, titles


@pytest.mark.parametrize("text, row, found", [
    ("Repeat EEG in 6 months.", _num("PDR", "9", "Hz", kind=EEG, method="Routine EEG"), True),
    ("Repeat skin prick test in 6 months.", _num("Cat hair", "5", "mm", kind=SKIN, section="prick"), True),
    ("Repeat skin prick test in 6 months.", _num("Nickel", "1+", kind=SKIN, section="patch, 48 h"), False),
    ("Repeat urodynamics in 6 months.", _num("Pdet", "30", "cmH2O", kind=BLADDER, method="Urodynamics"), True),
    ("Repeat gastric emptying study in 6 months.", _num("Percent retained", "6", "%", kind=GUT, method="Gastric emptying scintigraphy", section="4 h"), True),
    ("Repeat caloric testing in 6 months.", _num("Unilateral weakness", "12", "%", kind=BALANCE, method="Caloric test"), True),
    ("Repeat esophageal manometry in 6 months.", _num("Resting pressure", "50", "mmHg", kind=GUT, method="Anorectal manometry"), False),
])
def test_a_later_one_is_suggested_for_a_follow_up(fx, text, row, found):
    _save(fx, ONE, doc_type="visit_note", doc_date="2023-10-05", follow_ups=[{"page": 1, "text": text}])
    _save(fx, TWO, doc_type="other", measurements=[row])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        loop, = [f for f in followups.open_loops(conn, "pa", "2024-06-01") if f["doc_id"] == ONE]
    finally:
        conn.close()
    assert [s["doc_id"] for s in loop["suggested"]] == ([TWO] if found else [])


# ---- look-alikes elsewhere ---------------------------------------------------------------------------------------


def test_a_residual_on_an_ultrasound_and_one_at_urodynamics_never_share_a_chart(fx):
    charts, _ = _model(fx, [_num("Post-void residual", "35", "mL", kind="imaging", site="bladder", method="Ultrasound")], [_num("PVR", "40", "mL", kind=BLADDER, method="Uroflowmetry")])
    assert [(c.kind, c.name) for c in charts] == [(BLADDER, "PVR")]


def test_a_skin_test_from_a_fhir_export_stays_a_lab_result_and_makes_no_allergy():
    res = {"resourceType": "Observation", "status": "final", "code": _loinc("0001-1", "Cat hair skin prick test"), "valueString": "2+", "effectiveDateTime": "2024-04-22"}
    (row,), _ = fhir.lab_results(res, Scrubber([]))
    assert "2+" in (row.get("value_text"), row.get("value_raw"))
