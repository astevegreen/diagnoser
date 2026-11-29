"""Format listings for M1.0: Genome headers and the exports dropped in inbox/ (PLAN §6 M1.0, §9)."""

import json
import shutil

from diagnoser import formats
from diagnoser.fixtures import EMAIL, MRN, OWNER, PHONE


def _text(listing):
    return "\n".join(listing.lines)


def _no_values(text):
    for s in (OWNER, EMAIL, MRN, PHONE, "CYP2C19", "8123", "clopidogrel"):
        assert s not in text, s


def test_genome_listing_has_headers_and_keys_not_values(fx):
    listing = formats.describe_genome(fx.cfg.genome_reports)
    text = _text(listing)
    assert listing.files == 4 and listing.headers == 2
    assert "columns: gene | diplotype | phenotype | affected_drugs" in text
    assert "{model, sample, scores}" in text
    _no_values(text)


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
