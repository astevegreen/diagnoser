"""Known identifiers in other spellings, and the ordinary values that must stay (PLAN §4.2)."""

import sqlite3

import pytest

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


@pytest.mark.parametrize("text", ["4155550199 x", "415.5550199", "+14155550199", "14155550199", "923456789", "923.456789", "5550142"])
@pytest.mark.parametrize("kind", ["INTEGER", "REAL"])
def test_other_spellings_read_as_a_number_are_masked(text, kind):
    n = sqlite3.connect(":memory:").execute(f"SELECT CAST(? AS {kind})", (text,)).fetchone()[0]
    assert Scrubber(TERMS).masks_number(n) or n < 1000  # fewer than four whole digits: a count or a lab value
