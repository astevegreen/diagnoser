"""What may name an allergy (`allergy_words.py`): a wrong yes costs one press on the Briefs page, a wrong no prints a wrong NKA."""

import pytest

from diagnoser import allergy_words
from diagnoser.allergy_words import named_in, sentences


@pytest.mark.parametrize("text", [
    "Allergies: penicillin (anaphylaxis)", "I am allergic to penicillin", "Penicillin-allergic.", "Possible allergy to latex", "Severe hives after amoxicillin",
    "allergic reaction, throat swelling", "Throat swelled after the first dose", "She reacted badly to codeine", "No other allergies", "No new allergies",
    "No known drug allergies except penicillin", "NKDA but latex gives her a rash", "No known allergies, however allergic to nuts", "No longer allergic to eggs?",
    "Not allergic to penicillin, allergic to sulfa", "No allergy shots this month", "Denies food allergies, hives with penicillin", "Any allergies? Yes, latex",
    "Any allergies? No longer to eggs, still to nuts", "Allergies: no, only to latex", "My mother says I'm allergic to nuts", "Allergie: Penicillin", "Alérgico a la penicilina",
    "Allergies:\nPenicillin", "Allergies\n\nLatex", "Allergies:\nNone\nPenicillin", "Carries an EpiPen",
])
def test_a_text_that_may_name_one(text):
    assert sentences(text), text


@pytest.mark.parametrize("text", [
    "No known allergies", "NKDA", "NKA.", "NKDA. No known drug allergies.", "Allergies: none", "Allergies: NKDA", "ALLERGIES - None known.", "Drug allergies: no",
    "Allergies: No known drug allergies", "Patient denies any food or drug allergies.", "No history of allergies", "Denies allergies, hives or angioedema", "No allergy to penicillin",
    "I'm not allergic to anything", "She isn\u2019t allergic to latex", "Non-allergic rhinitis", "Any allergies? No.", "Allergies?\nNo", "Allergies:\nNone known",
    "Allergies to medications: none", "Botox (Allergan)", "Feels well. Energy is low.", "",
])
def test_a_text_that_denies_one_or_says_nothing(text):
    assert not sentences(text), text


def test_a_notes_section_is_read_with_its_text():
    assert [f.text for f in named_in({"notes": [{"section": "Allergies", "text": "None. Latex, itching"}]})] == ["Allergies: Latex, itching"]
    assert not named_in({"notes": [{"section": "Allergies", "text": "NKDA"}, {"section": "Plan", "text": "Recheck iron"}]})


@pytest.mark.parametrize(("record", "hard"), [
    ({"allergies": [{"substance": "Latex"}]}, True),
    ({"allergies": [{"substance": "No known drug allergies", "reaction": "hives with latex"}]}, False),
    ({"med_mentions": [{"name_raw": "Examplecillin", "context": "allergy"}]}, True),
    ({"conditions": [{"label": "Allergy to penicillin"}]}, True),
    ({"conditions": [{"label": "Status, drug", "icd10": "Z88.0"}]}, True),
    ({"conditions": [{"label": "Seasonal rhinitis", "icd10": "J30.2"}]}, True),
    ({"conditions": [{"label": "Chronic hives"}]}, False),
    ({"ideas": [{"kind": "allergy", "label": "nuts", "raised_by": "clinician"}]}, True),
    ({"ideas": [{"kind": "allergy", "label": "nuts", "raised_by": "other_person"}]}, True),
    ({"follow_ups": [{"text": "Ask about the latex allergy"}]}, False),
    ({"procedures": [{"name": "Zindlescopy", "findings": "anaphylaxis to contrast"}]}, False),
    ({"measurements": [{"kind": "allergy_skin_test", "name": "Cat hair", "value_num": 7, "value_raw": "7", "unit_raw": "mm"}]}, False),
    ({"lab_results": [{"analyte_raw": "Peanut IgE", "value_num": 12, "value_raw": "12", "ref_high": 0.35, "flag": "H"}]}, False),
    ({"some_new_list": [{"said": "allergic to latex"}]}, False),
])
def test_every_part_of_a_record_is_asked(record, hard):
    (found,) = named_in(record)
    assert found.hard is hard and found.text


@pytest.mark.parametrize("record", [
    {"allergies": [{"substance": "No known allergies", "basis": "clinician"}]},
    {"ideas": [{"kind": "allergy", "label": "nuts", "raised_by": "ai"}, {"kind": "allergy", "label": "eggs", "raised_by": "self", "ruled_out_by": "clinician"}]},
    {"family_history": [{"relation": "mother", "condition": "Allergy to penicillin", "status": "has"}]},
    {"measurements": [{"kind": "allergy_skin_test", "name": "Histamine control", "value_num": 6}, {"kind": "allergy_skin_test", "name": "Cat hair", "value_num": 0, "value_raw": "0"}]},
    {"lab_results": [{"analyte_raw": "Peanut IgE", "value_num": 0.1, "value_raw": "0.1", "ref_high": 0.35}]},
    {"facility": "Allergy Clinic", "conditions": [{"label": "Zindlewort syndrome", "icd10": "M54.5"}]},
])
def test_what_doesnt_count(record):
    assert named_in(record) == []


def test_a_list_it_cant_read_is_refused():
    with pytest.raises(ValueError):
        named_in({"notes": "allergic"})


def test_a_sentences_key_is_its_words_and_its_place():
    assert allergy_words.key("a", "Latex  allergy") == allergy_words.key("a", "latex allergy") != allergy_words.key("b", "latex allergy")
