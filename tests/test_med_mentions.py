"""Medications named in the records: the contract, FHIR, the review rows and `record_med_mentions` (PLAN §5.2, §6 M2a)."""

import shutil
import sqlite3

import pytest

from diagnoser import contract, fhir, records
from diagnoser.errors import UserError
from diagnoser.rebuild import build
from diagnoser.scrub import Scrubber

RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
SCRUB = Scrubber(["Quillon Testperson"])


def test_the_contract_takes_a_mention_and_refuses_an_unknown_context():
    ok = contract.validate({"doc_type": "visit_note", "med_mentions": [{"page": 1, "name_raw": "Examplestatin", "context": "started"}]})
    assert ok.med_mentions[0].context == "started"
    with pytest.raises(UserError, match="med_mentions.0.context"):
        contract.validate({"doc_type": "visit_note", "med_mentions": [{"page": 1, "name_raw": "X", "context": "maybe"}]})
    assert "med_mentions" in contract.PROMPT and contract.PROMPT_VERSION == "extract-7"


def test_a_statement_becomes_a_med_list_mention_with_its_code_dose_and_sig():
    res = {
        "resourceType": "MedicationStatement", "status": "active",
        "medicationCodeableConcept": {"coding": [{"system": RXNORM, "code": "990001"}], "text": "Examplestatin 20 mg tablet"},
        "dosage": [{"text": "once daily, per Quillon Testperson", "doseAndRate": [{"doseQuantity": {"value": 20, "unit": "mg"}}]}],
    }
    assert fhir.med_mention(res, SCRUB) == {
        "name_raw": "Examplestatin 20 mg tablet", "rxcui": "990001", "dose_raw": "20 mg",
        "sig_raw": SCRUB("once daily, per Quillon Testperson"), "context": "med_list",
    }
    assert "Quillon" not in fhir.med_mention(res, SCRUB)["sig_raw"]


@pytest.mark.parametrize(
    "res, context",
    [
        ({"resourceType": "MedicationStatement", "status": "stopped", "medicationCodeableConcept": {"text": "A"}}, "stopped"),
        ({"resourceType": "MedicationStatement", "status": "completed", "medicationCodeableConcept": {"text": "A"}}, "stopped"),
        ({"resourceType": "MedicationRequest", "status": "active", "medicationReference": {"display": "A"},
          "dosageInstruction": [{"text": "twice daily"}]}, "prescribed"),
    ],
)
def test_the_context_follows_the_resource(res, context):
    assert fhir.med_mention(res, SCRUB)["context"] == context


@pytest.mark.parametrize(
    "res",
    [
        {"resourceType": "MedicationStatement", "status": "entered-in-error", "medicationCodeableConcept": {"text": "A"}},
        {"resourceType": "MedicationRequest", "status": "cancelled", "medicationCodeableConcept": {"text": "A"}},
        {"resourceType": "MedicationRequest", "status": "entered-in-error", "medicationCodeableConcept": {"text": "A"}},
    ],
)
def test_what_never_held_is_skipped(res):
    assert fhir.med_mention(res, SCRUB) is None


def test_the_contract_and_the_table_share_the_contexts():
    import typing

    from diagnoser import regimen

    field = contract.MedMentionRow.model_fields["context"].annotation
    literal = next(a for a in typing.get_args(field) if a is not type(None))
    assert typing.get_args(literal) == regimen.CONTEXTS


def test_a_medication_without_a_name_is_skipped():
    assert fhir.med_mention({"resourceType": "MedicationStatement", "medicationCodeableConcept": {"coding": [{"code": "1"}]}}, SCRUB) is None


def test_a_verified_file_with_a_bad_context_or_no_name_is_refused():
    with pytest.raises(UserError, match="context"):
        records.check_document("0123456789abcdef", {"med_mentions": [{"name_raw": "A", "context": "rumour"}]})
    with pytest.raises(UserError, match="name_raw"):
        records.check_document("0123456789abcdef", {"med_mentions": [{"dose_raw": "1 mg"}]})


def test_rebuild_fills_record_med_mentions_from_a_fhir_import(fx):
    shutil.copy2(fx.files["fhir_bundle"], fx.data_root / "inbox" / "health-records.json")
    rep = fhir.run_import(fx.data_root, "desktop", today="2026-11-30")
    assert rep.rows["med_mentions"] == 1
    conn = sqlite3.connect(":memory:")
    counts = build(conn, fx.data_root)
    assert counts["med_mentions"] == 1
    rows = conn.execute("SELECT name_raw, rxcui, context, doc_date IS NOT NULL FROM record_med_mentions").fetchall()
    assert rows == [("ciprofloxacin 500 mg tablet", "2551", "stopped", 1)]
