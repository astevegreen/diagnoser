"""Format listings for M1.0: Genome headers and the exports dropped in inbox/ (PLAN §6 M1.0, §9)."""

import json
import shutil

import pytest

from diagnoser import formats
from diagnoser.fixtures import EMAIL, GENOME_FAKE, MRN, OWNER, PHONE, SPOUSE_FIRST


def _text(listing):
    return "\n".join(listing.lines)


def _no_values(text):
    for s in (OWNER, EMAIL, MRN, PHONE, "CYP2C19", "8123", "clopidogrel"):
        assert s not in text, s


def test_genome_listing_has_headers_and_keys_not_values(fx):
    listing = formats.describe_genome(fx.cfg.genome_reports)
    text = _text(listing)
    assert listing.files == 9 and listing.headers == 7
    assert "columns: gene | diplotype | phenotype | tier | drugs | guidance | source" in text
    assert "columns: chrom | pos | ref | alt | variant_id | rsid | gene" in text
    assert "{sample, reference_metadata, ancestry, scores}" in text
    _no_values(text)


def test_each_genome_report_name_is_described_once(fx):
    reports = fx.cfg.genome_reports
    second = reports / "sample02"
    second.mkdir()
    for name in GENOME_FAKE:
        shutil.copy(reports / SPOUSE_FIRST / name, second / name)
    listing = formats.describe_genome(reports)
    assert listing.files == 17 and listing.headers == 7
    assert sum("pgx_medication_card.tsv (" in line for line in listing.lines) == 1


def test_no_genome_folder_gives_no_listing(fx):
    assert formats.describe_genome(None) is None
    assert formats.describe_genome(fx.base / "nowhere") is None


def test_a_fhir_bundle_is_recognized(fx):
    shutil.copy(fx.files["fhir_bundle"], fx.data_root / "inbox")
    [listing] = formats.describe_inbox(fx.data_root)
    text = _text(listing)
    assert listing.title == "inbox/health-records.json"
    assert "FHIR Bundle (collection)" in text and "Observation 3" in text and "Patient 1" in text
    _no_values(text)


def test_a_takeout_zip_is_listed_by_folder(fx):
    shutil.copy(fx.files["takeout_zip"], fx.data_root / "inbox")
    [listing] = formats.describe_inbox(fx.data_root)
    text = _text(listing)
    assert listing.files == 4
    assert "columns: date | steps | resting_heart_rate" in text
    assert "Takeout/Fake Health/Daily summaries/: .csv 2" in text
    assert "{name, email, height_cm}" in text
    assert "__MACOSX" not in text
    _no_values(text)


@pytest.mark.parametrize("mark", ["\u2028", "\u2029", "\x85"], ids=ascii)
def test_ndjson_with_a_line_separator_inside_a_string(mark):
    line = json.dumps({"resourceType": "Observation", "note": f"a{mark}b"}, ensure_ascii=False)
    got = formats._ndjson_shape(b"\xef\xbb\xbf" + f"{line}\r\n{line}\n".encode())
    assert got.startswith("2 line(s)") and "Observation 2" in got


def test_ndjson_and_a_folder_export(fx):
    folder = fx.data_root / "inbox" / "records export"
    folder.mkdir()
    lines = [{"resourceType": "Observation", "id": "a"}, {"resourceType": "Observation", "id": "b"}, {"resourceType": "Patient", "name": OWNER}]
    (folder / "records.ndjson").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    [listing] = formats.describe_inbox(fx.data_root)
    text = _text(listing)
    assert "3 line(s)" in text and "FHIR: Observation 2, Patient 1" in text
    _no_values(text)


def test_a_broken_zip_and_the_allowed_inbox_files(fx):
    (fx.data_root / "inbox" / "broken.zip").write_bytes(b"PK\x03\x04 not really")
    listings = formats.describe_inbox(fx.data_root)
    assert [x.title for x in listings] == ["inbox/broken.zip"]  # form_choices.json and the .gsheet are skipped
    assert listings[0].lines == ["  not a readable zip"]
