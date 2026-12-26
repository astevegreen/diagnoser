"""What names an allergy, or may (`allergy_words.py`): a wrong yes costs one press on the Briefs page, a wrong no prints a
wrong NKA. So a word is enough, and only a whole field from a closed list is let through."""

import itertools
import time

import pytest

from diagnoser.allergy_words import Found, key, named_in, names, only_denials, parts, says_none

WORDS = ["Allergies", "allergic", "Alergies", "Allegies", "Alérgico", "NKDA", "nka", "Anaphylaxis", "Hypersensitivity", "sensitive to sulfa", "Sulfa sensitivity",
         "Penicillin intolerance", "adverse reactions", "Reaction to penicillin", "reacted badly", "hives", "Rash with amoxicillin", "itching", "urticaria",
         "angioedema", "EpiPen", "throat swelled", "swelling of my lips"]
AROUND = ["{}", "no {}", "Denies {}.", "No known {}, latex", "{}: none\nPenicillin", "{}: NKDA; latex", "{}? No", "not {}, but unsure", "({})", "\u2022 {} -", "NKDA. {}",
          "Mother: {}", "past {} / resolved", "{}\u2014n/a"]
TITLES = [None, "Plan", "Allergies", "ALLERGIES/ADVERSE REACTIONS", "Allergies (reviewed)", "Allergy information", "Patient allergies", "Drug Allergies:"]
FILL = "Seen today and feels well. " * 40
PLACES = ["{}", FILL + "{}", "{} " + FILL, FILL + "{} " + FILL]
ROWS = {
    "notes": lambda text, title: {"page": 1, "text": text} | ({"section": title} if title else {}),
    "follow_ups": lambda text, _t: {"page": 1, "text": text},
    "conditions": lambda text, _t: {"page": 1, "label": "Zindlewort", "status": text},
    "med_mentions": lambda text, _t: {"page": 1, "name_raw": "Examplecillin", "context": "stopped", "sig_raw": text},
    "imaging_studies": lambda text, _t: {"page": 1, "modality": "CT", "impression": text},
    "procedures": lambda text, _t: {"page": 1, "name": "Zindlescopy", "findings": text},
    "symptoms": lambda text, _t: {"title": "Zindle", "detail": text},
    "ideas": lambda text, _t: {"kind": "condition", "label": "Zindle", "raised_by": "self", "detail": text},
    "lab_results": lambda text, _t: {"page": 1, "analyte_raw": "Zindle", "value_text": text},
    "a_newer_list": lambda text, _t: {"said": text},
}


def _whole(text):
    shown, whole = parts(text)
    return whole or shown


def _shown(text):
    return "".join(piece for piece, _hit in parts(text)[0])


@pytest.mark.parametrize("table", ROWS)
def test_every_word_in_every_place_is_found_whatever_is_said_of_it(table):
    """Words x denials and punctuation x places in a long text x section titles, in every kind of record."""
    titles = TITLES if table == "notes" else [None]
    n = 0
    for word, around, place, title in itertools.product(WORDS, AROUND, PLACES, titles):
        text = place.format(around.format(word))
        found = named_in({table: [ROWS[table](text, title)]})
        if only_denials(text, title or ""):
            assert table != "notes" or not found  # only a denial in a note of its own is let through
            continue
        (f,) = found
        assert text.strip() in f.text and not f.hard, (table, text[:80], title)  # whole, never cut
        assert "".join(p for p, _h in _whole(f.text)) == " ".join(f.text.split())
        assert any(hit for _p, hit in parts(f.text)[0])
        assert all(piece in [p for p, _h in parts(f.text)[0]] for piece, hit in _whole(f.text) if hit)  # no word is hidden
        n += 1
    assert n >= len(WORDS) * len(AROUND) * len(PLACES) * len(titles) - 30 * len(titles)  # hardly any is let through


@pytest.mark.parametrize("title", [t for t in TITLES if t and t != "Plan"] + ["Allergies & Intolerances", "Medication allergies and reactions"])
@pytest.mark.parametrize("text", ["Sulfa, penicillin", "Latex", "NKDA, latex", "None. Penicillin", "see list", "no\nPenicillin"])
def test_anything_under_a_title_with_an_allergy_word_is_found(title, text):
    (f,) = named_in({"notes": [{"section": title, "text": text}]})
    assert f.section == title and _shown(f.text) == " ".join(text.split())  # shown whole


@pytest.mark.parametrize("text", [
    # The reviewer's cases: a denial with something else beside it.
    "Allergies: NKDA, latex", "Allergies: NKDA; latex", "Allergies: NKDA. Latex - rash", "NKDA, latex", "NKDA. Latex (rash)", "NKDA/latex", "Allergies: None. Penicillin - rash",
    "Allergies: No known drug allergies, latex", "No known drug allergies. Foods: peanuts, shellfish", "Drug allergies: none; food: peanut", "Allergies: NKDA\nLatex: rash",
    "Allergies: none\nPenicillin", "Allergies: No\nPenicillin: hives", "Any allergies? No, just latex", "Any allergies? None that I know of, maybe penicillin",
    "Allergies: none (sulfa - rash)", "Allergies: none / penicillin", "No known allergies to medications. Peanuts cause wheeze", "PCN allergy", "Allergic: PCN",
    "Adverse reactions: penicillin", "Reactions: sulfa", "Not allergic to penicillin, sulfa yes", "Drug allergies: penicillin: none known", "Avoid NSAIDs - bronchospasm",
    "Allergies: not recorded, patient reports penicillin", "Allergies - no: penicillin, sulfa", "Alergies: penicilin", "Allegies: penicillin", "Allergies: N/A penicillin",
    "Denies allergy, penicillin", "Denies any allergies to food, latex positive",
    # Denials that were read as such before.
    "No history of allergies", "She isn\u2019t allergic to latex", "Non-allergic rhinitis", "Any allergies? No.",
    "NKDA?", "Allergies: ?", "Allergies:", "Allergies: -", "Allergies: N/A", "Allergies: not recorded",
    # More in the same sentence, or one next to it that may go on from it.
    "NKDA except penicillin", "No known allergies per patient, hives with amoxicillin", "No rash or lesions", "NKDA. Penicillin", "Penicillin. NKDA.",
    "Seen today and feels well. Allergies: none\nPenicillin", "Allergies: none. None. Penicillin", "Allergies: NKDA. It was penicillin that made her collapse.",
    "NKDA. Seen today and feels well. Foods: peanuts", "Allergies: NKDA. No rash or lesions.", "NKDA. Seen today with a rash.", "Allergies:\nPlan: rest at home.",
    "NKDA\nPenicillin made her collapse once", "Allergies: NKDA. Penicillin, sulfa and two others",
])
def test_a_denial_is_never_interpreted(text):
    (f,) = named_in({"notes": [{"page": 1, "text": text}]})
    assert f.text == text


@pytest.mark.parametrize(("text", "title"), [
    ("NKA", None), ("NKA.", None), ("  nka ", None), ("No known allergies", None), ("Allergies: none", None), ("Allergies: NKA", None),
    ("ALLERGIES:\nNKA", None), ("Allergies: none known.", None), ("NKA", "Allergies"), ("None", "Known Allergies:"), ("Allergies: none", "Allergies"), ("NKA", "Plan"),
    # A denial of any kind names nothing.
    ("NKDA", None), ("Allergies: NKDA.", None), ("Allergies: No known drug allergies", None), ("ALLERGIES:\nNKDA", None), ("NKDA", "Allergies"),
    ("No known food allergies", None), ("No known drug or food allergies", None), ("No known environmental allergies", "Allergies"),
    ("Patient denies any food or drug allergies.", None), ("NKDA. No known drug allergies.", "Allergies"),
    # A sentence of its own in a longer note.
    ("Seen today and feels well. Allergies: NKDA. Assessment: stable.", None), ("Allergies: NKDA. Seen today and feels well after the visit.", "Plan"),
    ("Current medications: examplecillin 5 mg\nAllergies: No known drug allergies\nVitals: normal", None),
])
def test_a_whole_field_from_the_closed_list_isnt_a_mention(text, title):
    row = {"text": text} | ({"section": title} if title else {})
    assert not named_in({"notes": [row, {"section": "Assessment", "text": "Feels well."}]})


@pytest.mark.parametrize(("text", "title"), [
    ("Drug allergies: none", None), ("None", "Drug allergies"), ("None", "Food allergies"), ("NKDA", "Allergies and reactions"), ("NKDA. Feels well today, thanks.", "Allergies")])
def test_a_title_or_label_that_isnt_plain_allergies_is_asked_about(text, title):
    assert named_in({"notes": [{"text": text, "section": title}]})


@pytest.mark.parametrize("text", ["NKDA", "No known drug allergies", "Allergies: NKDA"])
def test_a_denial_where_an_allergys_name_goes_isnt_a_mention(text):
    for table, row in (("allergies", {"substance": text}), ("med_mentions", {"name_raw": text, "context": "allergy"}), ("conditions", {"label": text})):
        assert not named_in({table: [row]})
        assert named_in({table: [row | {"reaction": "hives"}]})


OTHER = {"section": "Assessment", "text": "Feels well."}
NONE_ROWS = {"allergies": {"substance": "No known allergies", "page": 1}, "med_mentions": {"name_raw": "None", "context": "allergy", "page": 1},
             "conditions": {"label": "No known allergies", "page": 1}}


@pytest.mark.parametrize("beside", [{"text": "Peanuts"}, *({"section": t, "text": "Peanuts"} for t in (
    "Food", "Drug", "Environmental", "Other", "Continued", "Allergy list, continued", "Intolerances", "Reactions", "Pets", "Penicillins"))])
def test_a_neighbour_that_may_go_on_from_an_entry_of_the_closed_list(beside):
    for mine in ({"section": "Allergies", "text": "None"}, {"text": "Allergies: none"}):
        assert not named_in({"notes": [OTHER, mine, OTHER]})
        assert named_in({"notes": [beside, mine, OTHER]}) and named_in({"notes": [OTHER, mine, beside]})
    for table, row in NONE_ROWS.items():
        assert not named_in({table: [row], "notes": [OTHER | {"page": 1}]})
        assert [f.table for f in named_in({table: [row], "notes": [beside | {"page": 1}]}) if f.table == table], table
        assert named_in({"notes": [beside], table: [row]})  # with no page to tell


def test_a_sibling_title_counts_from_anywhere_in_the_paper():
    mine = {"section": "Allergies", "text": "None"}
    assert named_in({"notes": [mine, OTHER, {"section": "Food", "text": "Peanuts"}]})
    assert not named_in({"notes": [mine, OTHER, {"section": "Family tree", "text": "Two sisters"}]})


@pytest.mark.parametrize("rows", [
    [{"section": "Allergies", "text": "None"}, {"section": "Allergies", "text": "Penicillin"}],
    [{"section": "Allergies", "text": "None"}, {"section": "allergies:", "text": "Penicillin"}],
    [{"section": "Allergies", "text": "NKDA"}, {"text": "Penicillin"}],  # it may go on from the row above
    [{"text": "Allergies: none"}, {"text": "Penicillin"}],
    [{"section": "Past history", "text": "NKDA"}, {"section": "Past history", "text": "It gave her a bad time"}],
    [{"section": "Allergies (none): penicillin", "text": "NKDA"}],
])
def test_an_entry_of_the_closed_list_with_something_beside_it_is_asked_about(rows):
    assert named_in({"notes": rows})


def test_a_text_with_no_such_word_isnt_a_mention():
    assert not named_in({"notes": [{"section": "Plan", "text": "Feels well. Botox (Allergan). Non-reactive. None. Pulse regular."}], "facility": "Allergy Clinic"})


@pytest.mark.parametrize(("record", "hard"), [
    ({"allergies": [{"substance": "Latex"}]}, True),
    ({"allergies": [{"substance": "No known drug allergies", "reaction": "bad time with latex"}]}, False),
    ({"med_mentions": [{"name_raw": "Examplecillin", "context": "allergy"}]}, True),
    ({"conditions": [{"label": "Allergy to penicillin"}]}, True),
    ({"conditions": [{"label": "Status, drug", "icd10": "Z88.0"}]}, True),
    ({"conditions": [{"label": "History, other", "icd10": "Z87.892"}]}, True),
    ({"conditions": [{"label": "Seasonal rhinitis", "icd10": "J30.2"}]}, True),
    ({"conditions": [{"label": "Chronic hives"}]}, False),
    ({"conditions": [{"label": "Non-allergic rhinitis"}]}, False),  # it may be right as it stands, so dropping it can't be the only way out
    ({"ideas": [{"kind": "allergy", "label": "nuts", "raised_by": "clinician"}]}, True),
    ({"ideas": [{"kind": "allergy", "label": "nuts", "raised_by": "other_person"}]}, True),
    ({"measurements": [{"kind": "allergy_skin_test", "name": "Cat hair", "value_num": 7, "value_raw": "7", "unit_raw": "mm"}]}, False),
    ({"lab_results": [{"analyte_raw": "Peanut IgE", "value_num": 12, "value_raw": "12", "ref_high": 0.35, "flag": "H"}]}, False),
    ({"lab_results": [{"analyte_raw": "Peanut IgE", "value_num": 12}]}, False),
    ({"lab_results": [{"analyte_raw": "Peanut IgE", "value_num": 0.1, "ref_high": 0.35}]}, False),  # nothing printed says it was negative
    ({"lab_results": [{"analyte_raw": "Reaction to amoxicillin", "value_raw": "Yes", "value_text": "Yes"}]}, False),
    ({"lab_results": [{"analyte_raw": "Drug sensitivities", "value_raw": "Penicillin", "value_text": "Penicillin"}]}, False),
    ({"lab_results": [{"analyte_raw": "Penicillin", "value_raw": "Sensitive"}]}, False),
    ({"lab_results": [{"analyte_raw": "Drug allergies", "value_raw": "0 latex", "value_num": 0}]}, False),
    ({"lab_results": [{"analyte_raw": "Tolerated without a reaction", "value_raw": "N"}]}, False),
    ({"measurements": [{"kind": "other", "name": "Adverse drug reactions", "value_raw": "Penicillin", "value_text": "Penicillin"}]}, False),
    ({"measurements": [{"kind": "other", "name": "Penicillin", "section": "Adverse reactions", "value_text": "Collapse"}]}, False),
    ({"measurements": [{"kind": "other", "name": "Penicillin", "method": "Reaction seen", "value_text": "Yes"}]}, False),
    ({"measurements": [{"kind": "allergy_skin_test", "name": "Penicillin", "section": "prick; positive vs control", "value_raw": "8", "value_num": 8}]}, False),
    ({"ideas": [{"kind": "allergy", "label": "nuts", "raised_by": "ai"}]}, False),
    ({"ideas": [{"kind": "allergy", "label": "none", "raised_by": "clinician", "detail": "penicillin"}]}, False),
    ({"ideas": [{"kind": "allergy", "label": "latex", "raised_by": "self", "ruled_out_by": "clinician", "detail": "it was the penicillin"}]}, False),
    ({"ideas": [{"kind": "treatment", "label": "azithromycin", "raised_by": "ai", "detail": "because of your penicillin allergy"}]}, False),
    ({"family_history": [{"relation": "mother", "condition": "Asthma", "status": "has", "detail": "patient is allergic to penicillin"}]}, False),
    ({"susceptibilities": [{"antibiotic": "Penicillin", "organism": "E", "result": "not tested, patient allergic"}]}, False),
    ({"susceptibilities": [{"antibiotic": "Penicillin", "organism": "E", "result": "R", "method": "gave hives"}]}, False),
    ({"allergies": [{"substance": "No known allergies", "rxcui": "7980"}]}, False),
    ({"med_mentions": [{"name_raw": "None", "rxcui": "7980", "context": "allergy"}]}, False),
])
def test_every_part_of_a_record_is_asked(record, hard):
    (found,) = named_in(record)
    assert found.hard is hard and found.text


@pytest.mark.parametrize("record", [
    {"allergies": [{"substance": "No known allergies", "basis": "clinician"}]},
    {"conditions": [{"label": "No known allergies"}, {"label": "Zindlewort syndrome", "icd10": "M54.5"}]},
    {"ideas": [{"kind": "cause", "label": "Zindlewort", "raised_by": "ai", "detail": "fits the fatigue"}]},
    {"family_history": [{"relation": "mother", "condition": "Allergy to penicillin", "status": "has"}]},
    {"measurements": [{"kind": "allergy_skin_test", "name": "Histamine control", "value_num": 6}, {"kind": "allergy_skin_test", "name": "Cat hair", "value_num": 0, "value_raw": "0"}]},
    {"lab_results": [{"analyte_raw": "Peanut IgE", "value_num": 0.1, "value_raw": "0.1", "ref_high": 0.35}, {"analyte_raw": "Cat IgE", "value_raw": "<0.10", "value_num": 0.1}]},
    {"lab_results": [{"analyte_raw": "Reaction to amoxicillin", "value_raw": "Negative"}, {"analyte_raw": "Adverse reactions", "value_text": "No reaction"}]},
    {"lab_results": [{"analyte_raw": "CRP, high sensitivity", "value_raw": "9", "value_num": 9}, {"analyte_raw": "Zindle DNA", "value_raw": "Detected"}]},
    {"measurements": [{"kind": "other", "name": "Zindle DNA", "method": "Polymerase chain reaction", "value_text": "Detected"}]},
    {"susceptibilities": [{"antibiotic": "Zindlemycin", "result": "sensitive", "method": "Sensitivity by disk"}]},
])
def test_what_doesnt_count(record):
    assert named_in(record) == []


def test_a_list_it_cant_read_is_refused():
    with pytest.raises(ValueError):
        named_in({"notes": "allergic"})


def test_a_key_is_the_exact_place_and_the_whole_text():
    f = Found("Allergic to latex.", "notes", 3, section="Mother", at=(1, None))
    same = Found("Allergic to latex.", "notes", 7, section="Mother", at=(1, None))
    assert f.key("a") == same.key("a")  # another row went: this place didn't change
    others = [Found("Allergic to latex", "notes", 3, section="Mother", at=(1, None)), Found(f.text, "notes", 3, section="Patient", at=(1, None)),
              Found(f.text, "notes", 3, section="Mother", at=(2, None)), Found(f.text, "conditions", 3, section="Mother", at=(1, None)),
              Found(f.text, "notes", 3, section="Mother", at=(1, None), nth=1)]
    assert len({f.key("a"), f.key("b"), *(o.key("a") for o in others)}) == 7
    assert key("a", "bc") != key("ab", "c")
    twice = named_in({"notes": [{"text": "Rash"}, {"text": "Rash"}]})
    assert len({x.key("a") for x in twice}) == 2


def test_what_is_typed_as_an_allergys_name():
    assert says_none("None.") and says_none("N/A") and not says_none("Nonesuch pollen") and names("no allergy")


@pytest.mark.parametrize("text", ["allergy, " * 20000, "no known drug food and " * 9000, "face " * 40000, "swelling of the " * 12000, "allergies" + " " * 200000 + "x", "NKDA. " * 30000, "Allergies:" + "\n" * 90000, FILL * 200])
def test_a_long_text_is_read_in_a_moment(text):
    start = time.perf_counter()
    named_in({"notes": [{"text": text}]})
    only_denials(text)
    parts(text)
    assert time.perf_counter() - start < 3
