"""Known identifiers in other spellings, and the ordinary values that must stay (PLAN §4.2)."""

import re
import sqlite3

import pytest

from diagnoser.agent_scrub import AgentScrubber
from diagnoser.fixtures import ADDRESS, MRN, MRN_2, PASSPORT, PHONE, SSN
from diagnoser.scrub import MASK, Scrubber

PHONE_10 = "415-555-0199"
TERMS = [SSN, MRN, MRN_2, PASSPORT, PHONE, ADDRESS, PHONE_10, "417533", "X 12345", "PH7400"]
NBSP, NBHY, EN, MINUS = "\u00a0", "\u2011", "\u2013", "\u2212"

SPELLINGS = [
    "923456789", "923 45 6789", "923.45.6789", f"923{NBHY}45{NBHY}6789", f"923{EN}45{EN}6789", f"923{NBSP}45{NBSP}6789", "923 - 45 - 6789", "92345 6789",
    "(415)555-0199", "(415) 555-0199", "4155550199", "415.555.0199", "415 555 0199", "415/555-0199", f"415{NBHY}555{NBHY}0199", "+1 415 555 0199",
    "+14155550199", "1-415-555-0199", "1 (415) 555-0199", "14155550199", "5550142", "555 0142", "555.0142",
    "MRN TEST 0417", "mrn-test 0417", "MRNTEST0417", f"MRN{EN}TEST{EN}0417", "ZZ 88213", "ZZ88213", "zz.88213",
    "ZXQ 900417", "ZXQ-900417", "ZXQ 900 417", "X12345", "X-12345", "1428  Larkspur Lane", "1428 LARKSPUR LANE",
]


@pytest.mark.parametrize("text", SPELLINGS)
def test_a_known_identifier_is_masked_however_it_is_spelled(text):
    scrub = Scrubber(TERMS)
    assert scrub(f"seen: {text}, then") in (f"seen: {MASK}, then", f"seen: +{MASK}, then")
    assert scrub.survivors(f"seen: {text}, then")[0] == "known"


@pytest.mark.parametrize("text", [
    "417.533", "41.7533", "4175.33", "417 533", "417-533", "4,175,330",  # 417533 is listed: a short one keeps its own spelling
    "Platelets 150-400", "LDL cholesterol 112 mg/dL (<100)", "BP 120/80", "PH 7.400", "7.400", "0.1428", "1428", "142.8", "88213", "88.213", "12345", "123.45", "X 123.45",
    "HbA1c 5.5 %", "5.5 - 5.01", "TSH 4.15 (0.45-4.50)", "2025-03-14", "03/14/2025", "2025-03-14T08:30:00", "ferritin 900", "900-417", "10^3/uL 6.7",
    "415 (340-555)", "9234567890", "LOINC 13457-7", "NDC 0904-5809-80", "ICD E11.9", "1:160", "4.5 11.0 13.5 17.5", "X 123.45",
])
def test_ordinary_values_stay(text):
    scrub = Scrubber(TERMS)
    assert scrub(text) == text and not scrub.survivors(text)


@pytest.mark.parametrize("text", [
    "(212)555-0177", "(212) 555-0177", "212) 555-0177", "212-555-0177", f"212{NBHY}555{NBHY}0177", f"212{EN}555{EN}0177", "+12125550177", "+1 212 555 0177", f"900{NBHY}12{NBHY}3456", f"900{MINUS}12{MINUS}3456",
])
def test_an_unlisted_phone_or_ssn_is_masked_with_any_dash(text):
    assert Scrubber([])(f"at {text}.") == f"at {MASK}."


@pytest.mark.parametrize(("term", "text"), [
    (PHONE_10, "4155550199 x"), (PHONE_10, "415.5550199"), (PHONE_10, "+14155550199"), (PHONE_10, "14155550199"), (PHONE_10, "415555 0199"),
    (PHONE_10, "415.555.0199"), (SSN, "923456789"), (SSN, "923.456789"), (SSN, "92345 6789"), (PHONE, "5550142"), ("+1 415 555 0199", "4155550199"),
    ("41-7533", "417533"), ("923-4567-A", "9234567A"), ("123-456-789-B", "123456789B"), ("0417-7533 X", "04177533X"), ("00417733", "00417 733-"),
])
@pytest.mark.parametrize("kind", ["INTEGER", "REAL"])
def test_other_spellings_read_as_a_number_are_masked(term, text, kind):
    scrub = Scrubber([term])
    assert MASK in scrub(text)
    n = sqlite3.connect(":memory:").execute(f"SELECT CAST(? AS {kind})", (text,)).fetchone()[0]
    assert scrub.masks_number(n) or n < 1000 and n == int(n)  # under four digits: a count or a lab value


@pytest.mark.parametrize(("term", "numbers"), [
    ("0000417", [417, 41.7, 4.17]), ("0004120", [412, 41.2, 4.12]), ("00-00012", [12, 1.2, 0.12, 0.012]), ("540-0000", [540, 54, 5.4, 5400, 54000]),
    ("1200000", [120, 12, 1.2, 1200]), ("0000000", [0]), ("20251234", [2025, 20.25, 2.025]), ("41-7533", [41, 41.75, 4.175]), ("12-3456", [12, 12.3456]),
])
def test_numbers_that_share_a_few_digits_with_an_identifier_stay(term, numbers):
    assert [n for n in numbers if Scrubber([term]).masks_number(n)] == []


@pytest.mark.parametrize(("term", "text"), [("41-753", "41.753"), ("12-3456", "12.3456"), ("12345", "12.345")])
def test_a_short_identifier_leaves_a_decimal(term, text):
    assert Scrubber([term])(text) == text


@pytest.mark.parametrize(("term", "text"), [
    (PHONE, "415 555 0142"), (PHONE, "(415) 555-0142"), (PHONE, "415.555.0142"), ("+44 20 7946 0958", "+442079460958"), ("+44 20 7946 0958", "44 20 7946 0958"),
])
def test_a_phone_number_is_masked_whole(term, text):
    assert Scrubber([term])(text) == MASK


@pytest.mark.parametrize("text", [
    "jdoe.212-555-0177@example.org", "212-555-0177@example.org", "jdoe.5550142@example.org", "jdoe+4155550199@example.org", "jdoe.417533@example.org",
    "4155550199@example.org",
])
def test_an_email_holding_a_number_is_masked_whole(text):
    assert Scrubber([*TERMS, "41-7533"])(f"to {text}.") == f"to {MASK}."
    assert AgentScrubber([*TERMS, "41-7533"], [])(f"to {text}.") == f"to {MASK}."


def test_the_agents_check_flags_a_respelled_identifier_but_not_a_run_of_results():
    scrub = AgentScrubber([*TERMS, "41-7533"], [])
    assert scrub.survivors("seen as 41 7533") == ["known"]
    assert scrub.survivors("120 135 1400") == []  # the phone shape only masks: a run of results has it too


@pytest.mark.parametrize(("terms", "text"), [
    # In each of these another spelling, or an email with text glued to it, covers part of what the listed one or a detector covers whole.
    (["415 555 0199"], "jo@example.org.415 555 0199"),
    (["1428 Larkspur Lane"], "jo@example.org-1428 Larkspur Lane"),
    (["jo.quill@example.org"], "jo.quill@example.org.MRN 123-4567"),
    (["123-4567"], "900-12-3456 7 Elm St"),
    (["123-4567"], "Policy No. 88-1234 123-4567"),
    (["12-3456"], "123456 Oak Lane"),
    (["123-4567"], "Policy AB-1234567"),
    (["41-7533"], "Member ID 417533-A22"),
    ([], "+14155550199MRN 123-4567-Policy No. 88-1234"),
])
def test_another_spelling_never_uncovers_what_the_listed_one_and_the_detectors_mask(terms, text):
    for scrub in (Scrubber(terms), AgentScrubber(terms, [])):
        out = scrub(f"at {text}, then")
        assert out.startswith("at ") and out.endswith(", then")
        assert not re.search(r"\w", out[3:-6].replace(MASK, ""))


def test_the_agents_scrubber_masks_a_phone_number_listed_without_its_area_code():
    assert AgentScrubber([PHONE], [])("415 555 0142") == MASK


@pytest.mark.parametrize("text", ["1981-11-22", "1981", "11/23", "1981 mg", "steps 19812", "198.1", "lab_results/112", "e3b0c44298fc1c14", "LOINC 13457-7"])
def test_ordinary_values_stay_for_the_agents_beside_a_birth_date(text):
    scrub = AgentScrubber(TERMS, ["1981-11-23"])
    assert scrub(text) == text and not scrub.survivors(text)


def test_only_the_whole_birth_date_is_masked_as_a_number():
    scrub = AgentScrubber([], ["1981-11-23"])
    assert scrub.masks_number(19811123)
    assert [n for n in (1981, 19811, 198.11, 1.9811, 198111) if scrub.masks_number(n)] == []


def test_a_listed_number_next_to_a_birth_date_never_uncovers_the_year():
    assert AgentScrubber(["123-1123"], ["1981-11-23"])("123 11/23/1981") == MASK
