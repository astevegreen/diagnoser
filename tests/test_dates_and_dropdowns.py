"""Tests for R1: shared date parsing/detection, date pickers, YYYYMMDD normalization, and dropdowns."""

from __future__ import annotations

import json
import re
import tomllib
from datetime import date

import pytest
from fastapi.testclient import TestClient

from diagnoser import (
    dates, errors, extract, inventory, issues, medications, rebuild, review_files, review_save, review_screen,
    review_words,
)
from diagnoser.inventory import sha256_file
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from diagnoser.transcribe import FakeTranscriber

PORT = 8779
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def _client(fx, mode: str = "fixtures") -> TestClient:
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode=mode)), base_url=ORIGIN, follow_redirects=False)


# ---- dates.py unit tests ----------------------------------------------------------------------


def test_normalize_compact_date():
    assert dates.normalize_compact_date(None) is None
    assert dates.normalize_compact_date("   ") is None
    assert dates.normalize_compact_date("20250314") == "2025-03-14"
    assert dates.normalize_compact_date("  20250314  ") == "2025-03-14"
    # Invalid calendar dates still convert to dashed form so caller's calendar check rejects them
    assert dates.normalize_compact_date("20250230") == "2025-02-30"
    assert dates.normalize_compact_date("00000101") == "0000-01-01"
    # Non-8-digit shapes stay as stripped text
    assert dates.normalize_compact_date("2025-03-14") == "2025-03-14"
    assert dates.normalize_compact_date("2025-03") == "2025-03"
    assert dates.normalize_compact_date("2025") == "2025"
    assert dates.normalize_compact_date("2025-03-14T08:10:00Z") == "2025-03-14T08:10:00Z"
    assert dates.normalize_compact_date("childhood") == "childhood"


def test_normalize_valid_compact_date():
    assert dates.normalize_valid_compact_date("20250314") == "2025-03-14"
    assert dates.normalize_valid_compact_date("20250230") == "20250230"
    assert dates.normalize_valid_compact_date("00000101") == "00000101"
    assert dates.normalize_valid_compact_date("2025-03-14T08:10:00Z") == "2025-03-14T08:10:00Z"
    assert dates.normalize_valid_compact_date(None) is None


def test_is_iso_day():
    assert dates.is_iso_day("2025-03-14") is True
    assert dates.is_iso_day("2024-02-29") is True
    assert dates.is_iso_day("2025-02-30") is False
    assert dates.is_iso_day("0000-01-01") is False
    assert dates.is_iso_day("2025-03") is False
    assert dates.is_iso_day("20250314") is False
    assert dates.is_iso_day("") is False
    assert dates.is_iso_day(None) is False


def test_resolve_date_form():
    # Direct API/test POSTs
    assert dates.resolve_date_form({"date": "2019"}, "date") == "2019"
    assert dates.resolve_date_form({"date": "20250314"}, "date") == "20250314"
    # Prefilled partial unchanged, picker blank -> preserves partial
    assert dates.resolve_date_form({"date": "", "date_partial": "2020-06", "date_was_partial": "2020-06"}, "date") == "2020-06"
    # Prefilled partial unchanged, user picks exact date -> exact wins
    assert dates.resolve_date_form({"date": "2025-03-14", "date_partial": "2020-06", "date_was_partial": "2020-06"}, "date") == "2025-03-14"
    # User explicitly edits partial -> edited partial wins
    assert dates.resolve_date_form({"date": "2025-03-14", "date_partial": "2021", "date_was_partial": "2020-06"}, "date") == "2021"
    # User clears partial and leaves picker blank -> empty
    assert dates.resolve_date_form({"date": "", "date_partial": "", "date_was_partial": "2020-06"}, "date") == ""


def test_detect_doc_date_header_and_filename_priority():
    # Header lines take precedence over filename and inspect only first 15 lines
    lines = ["Clinic Report", "Collected: 20250410", "Other 2024-01-01"]
    assert dates.detect_doc_date("20240101_old.pdf", lines) == "2025-04-10"
    # Line 16+ is ignored, falling back to filename
    many = ["line"] * 15 + ["20250410"]
    assert dates.detect_doc_date("20240203_report.pdf", many) == "2024-02-03"
    # Folder segment fallback when basename has no date
    assert dates.detect_doc_date("visits/20250314/summary.md", ["No date here"]) == "2025-03-14"


def test_detect_doc_date_skips_dob_and_scrubbed_and_invalid():
    lines = [
        "DOB: 1980-05-14",
        "Date of birth: 19800514",
        "Birth date 1979-11-02",
        "Born 1981-01-01",
        "Invalid 20250230 and out-of-range 1899-12-31 and 2099-01-01",
        "Long MRN 120250314 or 2025031400",
    ]
    assert dates.detect_doc_date("dob_19800514.pdf", lines) is None
    assert dates.detect_doc_date("patient_birth_date_1980-05-14.pdf", lines) is None
    # Non-DOB word containing "dob" or "born" still allows real report date
    assert dates.detect_doc_date("adobe_20250314.pdf", []) == "2025-03-14"
    assert dates.detect_doc_date("newborn_20250314.pdf", []) == "2025-03-14"
    # Scrubber prevents masked identifier/DOB from becoming doc_date
    def scrub(s):
        return s.replace("20250314", "[redacted]").replace("1985-07-04", "[redacted]")
    assert dates.detect_doc_date("20250314_note.md", ["Header 1985-07-04"], scrub=scrub) is None


def test_detect_doc_date_scrubs_underscore_delimited_tokens_with_real_scrubber():
    from diagnoser.scrub import Scrubber

    scrub = Scrubber(["19820719"])
    assert dates.detect_doc_date("19820719_visit.md", scrub=scrub) is None
    assert dates.detect_doc_date("visit.md", ["ref_19820719_header"], scrub=scrub) is None
    assert dates.detect_doc_date("19820719_20250314_visit.md", scrub=scrub) == "2025-03-14"


# ---- extract.py compact date normalization & auto-detection -----------------------------------


def test_extract_to_record_normalizes_compact_dates(fx):
    from diagnoser.contract import Extraction
    from diagnoser.scrub import Scrubber

    scrub = Scrubber.from_identities(fx.data_root / "private" / "identities.json")
    ex = Extraction.model_validate({
        "doc_type": "lab_report",
        "doc_date": "20250314",
        "lab_results": [
            {"page": 1, "analyte": "TSH", "value": "2.1", "collected_at": "20250312"},
            {"page": 1, "analyte": "LDL", "value": "99", "collected_at": "2025-03-12T08:10:00Z"},
            {"page": 1, "analyte": "CRP", "value": "0.5", "collected_at": "20250230"},
        ],
        "follow_ups": [{"page": 1, "text": "Repeat", "due_by": "20250601"}],
    })
    rec = extract.to_record(ex, scrub)
    assert rec["doc_date"] == "2025-03-14"
    assert rec["lab_results"][0]["collected_at"] == "2025-03-12"
    assert rec["lab_results"][1]["collected_at"] == "2025-03-12T08:10:00Z"
    assert rec["lab_results"][2]["collected_at"] == "20250230"  # invalid day left for review to flag
    assert rec["follow_ups"][0]["due_by"] == "2025-06-01"


def test_extract_document_autodetects_compact_date_when_missing(fx):
    from diagnoser.pdflib import pymupdf

    pa1 = fx.cfg.raw_roots["pa1"]
    pdf_path = pa1 / "20250405_panel.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "Report date 20250406\nTSH 2.1 mIU/L (0.4-4.0)")
        doc.save(pdf_path)

    inv_rep = inventory.scan(fx.cfg)
    inventory.write(fx.cfg, inv_rep.inventory)
    doc_id = sha256_file(pdf_path)[:16]
    sha = sha256_file(pdf_path)

    fake = FakeTranscriber({sha: {"doc_type": "lab_report", "doc_date": None, "lab_results": [
        {"page": 1, "analyte": "TSH", "value": "2.1", "unit": "mIU/L", "ref_range": "0.4-4.0"}
    ]}})
    rep = extract.run_extract(fx.cfg, fake, [doc_id])
    assert rep.staged == 1 and not rep.skipped
    staged = json.loads((fx.data_root / "staging" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    assert staged["record"]["doc_date"] == "2025-04-06"


def test_extract_document_does_not_override_existing_doc_date(fx):
    from diagnoser.pdflib import pymupdf

    pa1 = fx.cfg.raw_roots["pa1"]
    pdf_path = pa1 / "20250405_panel.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "Report date 20250406\nTSH 2.1 mIU/L (0.4-4.0)")
        doc.save(pdf_path)

    inv_rep = inventory.scan(fx.cfg)
    inventory.write(fx.cfg, inv_rep.inventory)
    doc_id = sha256_file(pdf_path)[:16]
    sha = sha256_file(pdf_path)

    fake = FakeTranscriber({sha: {"doc_type": "lab_report", "doc_date": "20250115", "lab_results": [
        {"page": 1, "analyte": "TSH", "value": "2.1", "unit": "mIU/L", "ref_range": "0.4-4.0"}
    ]}})
    rep = extract.run_extract(fx.cfg, fake, [doc_id])
    assert rep.staged == 1
    staged = json.loads((fx.data_root / "staging" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    assert staged["record"]["doc_date"] == "2025-01-15"


def test_extract_text_document_and_text_as_note_detect_compact_dates_safely(fx):
    pa1 = fx.cfg.raw_roots["pa1"]
    note_hdr = pa1 / "visit_20250301.md"
    note_hdr.write_text("DOB: 19800514\nVisit date: 20250412\nTSH 2.1 mIU/L\n", encoding="utf-8")
    note_fn = pa1 / "20250520_summary.md"
    note_fn.write_text("No date inside body.\n", encoding="utf-8")
    note_dob = pa1 / "dob_19800514.md"
    note_dob.write_text("DOB: 1980-05-14\nNo visit date.\n", encoding="utf-8")

    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    id_hdr = sha256_file(note_hdr)[:16]
    id_fn = sha256_file(note_fn)[:16]
    id_dob = sha256_file(note_dob)[:16]

    # 1. text-as-note detects from header (skipping DOB) and filename, omits when only DOB present
    rep = extract.run_extract(fx.cfg, None, [id_hdr, id_fn, id_dob], text_as_note=True)
    assert rep.staged == 3
    rec_hdr = json.loads((fx.data_root / "staging" / "pa" / f"{id_hdr}.json").read_text(encoding="utf-8"))["record"]
    rec_fn = json.loads((fx.data_root / "staging" / "pa" / f"{id_fn}.json").read_text(encoding="utf-8"))["record"]
    rec_dob = json.loads((fx.data_root / "staging" / "pa" / f"{id_dob}.json").read_text(encoding="utf-8"))["record"]
    assert rec_hdr["doc_date"] == "2025-04-12"
    assert rec_fn["doc_date"] == "2025-05-20"
    assert "doc_date" not in rec_dob

    # 2. extract_text_document detects when transcriber omits doc_date
    fake = FakeTranscriber({sha256_file(note_hdr): {"doc_type": "visit_note", "doc_date": None}})
    rep2 = extract.run_extract(fx.cfg, fake, [id_hdr], text_as_note=False)
    assert rep2.staged == 1
    rec_text = json.loads((fx.data_root / "staging" / "pa" / f"{id_hdr}.json").read_text(encoding="utf-8"))["record"]
    assert rec_text["doc_date"] == "2025-04-12"


# ---- the review form & review.html ------------------------------------------------------------------


def _stage_doc(fx, doc_id: str, record: dict) -> None:
    p = fx.data_root / "staging" / "pa" / f"{doc_id}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"doc_id": doc_id, "profile": "pa", "status": "staged", "record": record}), encoding="utf-8")


def test_review_date_pickers_fallbacks_and_dropdowns(fx):
    doc = "a" * 16
    _stage_doc(fx, doc, {
        "doc_id": doc,
        "source_kind": "fhir",
        "doc_type": "discharge_summary",  # custom unknown type
        "doc_date": "20250314",  # compact YYYYMMDD normalized for picker
        "lab_results": [
            {"analyte_raw": "TSH", "value_raw": "2.1", "collected_at": "2025-03-14T08:10:00Z"},
            {"analyte_raw": "LDL", "value_raw": "99", "collected_at": "20250310"},
        ],
        "conditions": [
            {"label": "Asthma", "onset": "childhood"},
            {"label": "Sprain", "onset": "2024-06-01"},
        ],
        "follow_ups": [
            {"text": "Repeat TSH", "due_by": "20250901"},
            {"text": "Check BP", "due_by": "next month"},
        ],
        "med_mentions": [
            {"name_raw": "Albuterol", "context": "started"},
            {"name_raw": "Aspirin", "context": "legacy_ctx"},
        ],
    })
    c = _client(fx)
    page = c.get(f"/review/pa/{doc}").text
    assert "<script" not in page

    # doc_type select with standard options + custom preserved selected
    assert '<select name="doc_type">' in page
    assert '<option value="lab_report">Lab report</option>' in page
    assert '<option value="discharge_summary" selected>discharge_summary</option>' in page

    # doc_date normalized to date picker
    assert '<input type="date" name="doc_date" value="2025-03-14">' in page

    # collected_at: T-timestamp falls back to text input; compact YYYYMMDD uses date picker
    assert '<input autocomplete="off" type="text" name="lab-0-collected_at" value="2025-03-14T08:10:00Z"' in page
    assert '<input autocomplete="off" type="date" name="lab-1-collected_at" value="2025-03-10">' in page

    # follow_ups due_by: valid compact uses date picker; malformed uses text input
    assert '<input type="date" name="fu-0-due_by" value="2025-09-01"' in page
    assert '<input type="text" name="fu-1-due_by" value="next month"' in page

    # conditions onset: free text in _partial/_was_partial; ISO day in date picker
    assert '<input type="date" name="cond-0-onset" value="">' in page
    assert 'name="cond-0-onset_partial" value="childhood"' in page
    assert 'name="cond-0-onset_was_partial" value="childhood"' in page
    assert '<input type="date" name="cond-1-onset" value="2024-06-01">' in page

    # med_mentions context dropdown preserves standard and custom unknown values
    assert '<select name="med-0-context">' in page
    assert '<option value="started" selected>Started</option>' in page
    assert '<option value="legacy_ctx" selected>legacy_ctx</option>' in page


def test_review_verify_compact_dates_and_condition_onset_partial_preservation(fx):
    doc = "b" * 16
    _stage_doc(fx, doc, {
        "doc_id": doc,
        "source_kind": "fhir",
        "doc_type": "visit_note",
        "doc_date": "2025-03-14",
        "lab_results": [{"analyte_raw": "TSH", "value_raw": "2.1"}],
        "conditions": [
            {"label": "Asthma", "onset": "childhood"},
            {"label": "Knee pain", "onset": "2020-06"},
        ],
        "follow_ups": [{"text": "Repeat TSH", "due_by": "2025-09-01"}],
    })
    # Verify with YYYYMMDD inputs, preserved partial onset, and edited onset_partial
    form = {
        "doc_type": "visit_note",
        "doc_date": "20250315",
        "lab-0-analyte_raw": "TSH",
        "lab-0-value_raw": "2.1",
        "lab-0-collected_at": "20250314",
        "cond-0-label": "Asthma",
        "cond-0-onset": "",
        "cond-0-onset_partial": "childhood",
        "cond-0-onset_was_partial": "childhood",
        "cond-1-label": "Knee pain",
        "cond-1-onset": "20200615",
        "fu-0-text": "Repeat TSH",
        "fu-0-due_by": "20251001",
    }
    review_save.verify(fx.data_root, "pa", doc, form, "desktop")
    verified = json.loads(review_files.verified_path(fx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert verified["doc_date"] == "2025-03-15"
    assert verified["lab_results"][0]["collected_at"] == "2025-03-14"
    assert verified["conditions"][0]["onset"] == "childhood"
    assert verified["conditions"][1]["onset"] == "2020-06-15"
    assert verified["follow_ups"][0]["due_by"] == "2025-10-01"


def test_review_partial_post_does_not_wipe_omitted_condition_onset(fx):
    doc = "c" * 16
    _stage_doc(fx, doc, {
        "doc_id": doc,
        "source_kind": "fhir",
        "doc_type": "visit_note",
        "doc_date": "2025-03-14",
        "conditions": [{"label": "Asthma", "onset": "childhood"}],
    })
    review_save.verify(fx.data_root, "pa", doc, {"cond-0-label": "Asthma"}, "desktop")
    verified = json.loads(review_files.verified_path(fx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert verified["conditions"][0]["onset"] == "childhood"


def test_review_rejects_invalid_compact_dates(fx):
    doc = "d" * 16
    _stage_doc(fx, doc, {
        "doc_id": doc,
        "source_kind": "fhir",
        "doc_type": "visit_note",
        "doc_date": "2025-03-14",
        "lab_results": [{"analyte_raw": "TSH", "value_raw": "2.1"}],
        "follow_ups": [{"text": "Repeat TSH", "due_by": "2025-09-01"}],
    })
    with pytest.raises(errors.UserError, match="isn't a real date"):
        review_save.verify(fx.data_root, "pa", doc, {"doc_date": "20250230"}, "desktop")
    with pytest.raises(errors.UserError, match="isn't a real date"):
        review_save.verify(fx.data_root, "pa", doc, {"lab-0-analyte_raw": "TSH", "lab-0-value_raw": "2.1", "lab-0-collected_at": "20250230"}, "desktop")
    with pytest.raises(errors.UserError, match="isn't a real date"):
        review_save.verify(fx.data_root, "pa", doc, {"fu-0-text": "Repeat TSH", "fu-0-due_by": "20250230"}, "desktop")


def test_review_fallback_screen_handles_paired_onset(fx):
    model = review_screen.fallback_screen("pa", "a" * 16, {
        "doc_type": "other",
        "doc_date": "2025-03-14",
        "cond-0-label": "Asthma",
        "cond-0-onset": "",
        "cond-0-onset_partial": "2020-06",
        "cond-0-onset_was_partial": "2020-06",
    })
    assert model["others"][0]["rows"][0]["values"]["onset"] == "2020-06"
    assert model["doc_types"] == review_words.DOC_TYPES


# ---- medications.py & medications.html --------------------------------------------------------


def test_medications_date_pickers_compact_and_partial_dates(fx):
    c = _client(fx)
    page = c.get("/medications").text
    assert re.search(r'<input type="date"[^>]*name="date" value=""', page)
    assert 'name="date_partial"' in page
    assert 'name="date_was_partial"' in page

    # Add with partial date only (no dose!) via date_partial
    r = c.post("/medications/pa", data={
        "action": "add", "name": "Vitamin C", "item_kind": "vitamin",
        "date": "", "date_partial": "2021-05", "date_was_partial": "",
    }, headers=POST)
    assert r.status_code == 303 and "msg=med_added" in r.headers["location"]
    log = medications.load(fx.data_root, "pa")
    it = next(v for v in log.items.values() if v["name_entered"] == "Vitamin C")
    p = log.open[it["item_id"]]
    assert (p["start_date"], p["start_precision"]) == ("2021-05", "month")

    # Dose change with compact YYYYMMDD
    r2 = c.post("/medications/pa", data={
        "action": "change", "item_id": it["item_id"],
        "date": "20250314", "dose_amount": "500", "dose_unit": "mg",
    }, headers=POST)
    assert r2.status_code == 303 and "msg=med_changed" in r2.headers["location"]
    log2 = medications.load(fx.data_root, "pa")
    assert log2.open[it["item_id"]]["start_date"] == "2025-03-14"

    # Invalid compact date rejected cleanly as UserError 422
    r_bad = c.post("/medications/pa", data={
        "action": "stop", "item_id": it["item_id"], "date": "20250230",
    }, headers=POST)
    assert r_bad.status_code == 422 and "real date" in r_bad.text


def test_medications_reconcile_confirm_preserves_prefilled_partial_stop_date(fx, run):
    from conftest import confirm_settings

    confirm_settings(fx)
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    code, _, err = run(fx.ctx, "regimen", "propose", "pa", "Magnesium", "--kind", "supplement", "--start", "2020", "--stop", "2022-08")
    assert code == 0, err
    rebuild.run_rebuild(fx.ctx, fx.cfg)

    c = _client(fx)
    page = c.get("/medications").text
    assert 'name="date_partial" size="10" value="2020"' in page
    assert 'name="stop_date_partial" size="10" value="2022-08"' in page

    key = next(r["key"] for r in medications.page_model(fx.data_root, "pa", cache_db=fx.ctx.cache_db)["reconcile"] if r["kind"] == "proposed")
    # Submit browser-style payload where <input type="date"> is "" and partial values are unchanged
    r = c.post("/medications/pa", data={
        "action": "reconcile_confirm", "key": key, "mode": "add",
        "name": "Magnesium", "item_kind": "supplement", "ingredients": "magnesium",
        "date": "", "date_partial": "2020", "date_was_partial": "2020",
        "stop_date": "", "stop_date_partial": "2022-08", "stop_date_was_partial": "2022-08",
    }, headers=POST)
    assert r.status_code == 303 and "msg=rec_confirmed" in r.headers["location"]
    log = medications.load(fx.data_root, "pa")
    it = next(v for v in log.items.values() if v["name_entered"] == "Magnesium")
    (period,) = [p for p in log.periods if p["item_id"] == it["item_id"]]
    assert (period["start_date"], period["start_precision"], period["stop_date"], period["stop_precision"]) == (
        "2020", "year", "2022-08", "month"
    )


# ---- issues.py & issues.html ------------------------------------------------------------------


def test_issues_date_pickers_compact_and_partial_preservation(fx):
    c = _client(fx)
    # Empty create form has paired date + partial inputs
    page0 = c.get("/issues").text
    assert re.search(r'<input type="date"[^>]*name="onset" value=""', page0)
    assert 'name="onset_partial"' in page0
    assert 'name="onset_was_partial"' in page0

    # Create with compact YYYYMMDD
    r = c.post("/issues/pa", data={"action": "create", "title": "Wrist ache", "onset": "20250314"}, headers=POST)
    assert r.status_code == 303 and "msg=issue_created" in r.headers["location"]
    book = issues.load(fx.data_root, "pa")
    iid = next(i["issue_id"] for i in book.issues.values() if i["title"] == "Wrist ache")
    assert book.issues[("pa", iid)]["onset"] == "2025-03-14"

    # Edit form prefills ISO day into <input type="date">
    page1 = c.get("/issues").text
    assert re.search(r'<input type="date"[^>]*name="onset" value="2025-03-14"', page1)

    # Update to partial onset via onset_partial
    r2 = c.post("/issues/pa", data={
        "action": "update", "issue_id": iid, "title": "Wrist ache",
        "onset": "2025-03-14", "onset_partial": "2025-03", "onset_was_partial": "",
    }, headers=POST)
    assert r2.status_code == 303 and "msg=issue_updated" in r2.headers["location"]
    assert issues.load(fx.data_root, "pa").issues[("pa", iid)]["onset"] == "2025-03"

    # Edit form now prefills partial into onset_partial/onset_was_partial
    page2 = c.get("/issues").text
    assert 'name="onset_partial" size="10" placeholder="or YYYY-MM / YYYY" value="2025-03"' in page2
    assert 'name="onset_was_partial" value="2025-03"' in page2

    # Unrelated edit leaving date picker blank preserves partial onset
    r3 = c.post("/issues/pa", data={
        "action": "update", "issue_id": iid, "title": "Right wrist ache",
        "onset": "", "onset_partial": "2025-03", "onset_was_partial": "2025-03",
    }, headers=POST)
    assert r3.status_code == 303 and "msg=issue_updated" in r3.headers["location"]
    i3 = issues.load(fx.data_root, "pa").issues[("pa", iid)]
    assert (i3["title"], i3["onset"]) == ("Right wrist ache", "2025-03")

    # Invalid compact date rejected
    r_bad = c.post("/issues/pa", data={"action": "create", "title": "Bad date", "onset": "20250230"}, headers=POST)
    assert r_bad.status_code == 422 and "YYYY-MM-DD" in r_bad.text


# ---- setup_page.py & setup.html ---------------------------------------------------------------


def test_setup_birth_date_picker_compact_normalization_and_fallback(fx, monkeypatch):
    from diagnoser import keystore

    monkeypatch.setattr(keystore, "has_gemini_key", lambda: False)
    c = _client(fx)

    # Normal valid date renders as <input type="date">
    r0 = c.get("/setup")
    assert r0.status_code == 200
    assert 'type="date" id="prof-pa-birth-date" name="birth_date"' in r0.text

    # Submitting compact YYYYMMDD normalizes and saves YYYY-MM-DD in profiles.toml
    r1 = c.post("/setup/profiles", data={
        "profile": "pa", "display_name": "Synth Owner", "birth_date": "19810412", "garmin": "on",
    }, headers=POST)
    assert r1.status_code == 303
    prof_path = fx.data_root / "private" / "profiles.toml"
    saved = tomllib.loads(prof_path.read_text(encoding="utf-8"))["profiles"]["pa"]["birth_date"]
    assert isinstance(saved, date) and saved.isoformat() == "1981-04-12"

    # Invalid compact date rejected
    r_bad = c.post("/setup/profiles", data={
        "profile": "pa", "display_name": "Synth Owner", "birth_date": "19810230", "garmin": "on",
    }, headers=POST)
    assert r_bad.status_code == 422 and "real calendar date" in r_bad.text

    # Non-empty invalid birth_date stored in profiles.toml falls back to <input type="text"> so it stays visible
    prof_text = prof_path.read_text(encoding="utf-8").replace("birth_date = 1981-04-12", 'birth_date = "05/14/1981"')
    prof_path.write_text(prof_text, encoding="utf-8")
    r_fallback = c.get("/setup")
    assert 'type="text" id="prof-pa-birth-date" name="birth_date" value="05/14/1981"' in r_fallback.text


# ---- printed dates: one order, month first (D-4), and ids that aren't dates ----------------------


@pytest.mark.parametrize(
    ("printed", "iso"),
    [
        ("03/14/2025", "2025-03-14"),
        ("3/4/2025", "2025-03-04"),  # both parts 12 or less: month first
        ("03-14-2025", "2025-03-14"),
        ("03.14.2025", "2025-03-14"),
        (" 03/14/2025 ", "2025-03-14"),
        ("03/14/2025 08:15", "2025-03-14T08:15"),
        ("03/14/2025 08:15:30", "2025-03-14T08:15:30"),
        ("03/14/2025 8:05 PM", "2025-03-14T20:05"),
        ("03/14/2025 12:30 am", "2025-03-14T00:30"),
        ("03/14/2025 12:05 PM", "2025-03-14T12:05"),
    ],
)
def test_a_printed_date_is_read_month_first(printed, iso):
    assert dates.read_printed_date(printed) == (iso, printed.strip())


@pytest.mark.parametrize(
    "value",
    ["2025-03-14", "2025-03-14T08:15:00Z", "20250314", "", None, "March 14", "14/03/2025", "25/25/2025",
     "02/30/2025", "03/14/25", "03/14/1850", "03/14/2025 25:00", "03/14/2025 13:00 PM", "2025/02/30", "2025/14/03"],
)
def test_other_values_are_left_exactly_as_they_were(value):
    out, printed = dates.read_printed_date(value)
    assert printed is None
    assert out == (dates.normalize_valid_compact_date(value))


def test_a_day_first_date_is_not_swapped():
    assert dates.read_printed_date("14/03/2025") == ("14/03/2025", None)
    assert dates.read_printed_date("31.12.2025") == ("31.12.2025", None)


@pytest.mark.parametrize("text", ["Accession A20250314", "Scan 20250314B", "ID x20250314-1", "No. 120250314", "ref20250314"])
def test_an_eight_digit_run_inside_an_id_is_not_a_date(text):
    assert dates.detect_doc_date(None, [text]) is None
    assert dates.detect_doc_date(f"{text}.pdf", []) is None


@pytest.mark.parametrize(
    ("text", "iso"),
    [("Collected 20250314", "2025-03-14"), ("Date: 20250314.", "2025-03-14"), ("(20250314)", "2025-03-14"), ("Report 2025-03-14", "2025-03-14")],
)
def test_a_standing_alone_eight_digit_run_still_is(text, iso):
    assert dates.detect_doc_date(None, [text]) == iso


def test_a_stand_alone_run_beats_an_id_before_it():
    assert dates.detect_doc_date(None, ["Accession A20250101 collected 20250314"]) == "2025-03-14"
    assert dates.detect_doc_date(None, ["20251399 collected 20250314"]) == "2025-03-14"  # not a real date


@pytest.fixture
def on_21_dec_2026(monkeypatch):
    class Fixed(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 21)

    monkeypatch.setattr(dates, "date", Fixed)


@pytest.mark.parametrize(("printed", "iso"), [
    ("2025/03/14", "2025-03-14"), ("2025/3/4", "2025-03-04"), ("2025/03/14 08:15", "2025-03-14T08:15"),
])
def test_a_year_first_date_has_one_reading_so_nothing_is_said_about_it(printed, iso):
    assert dates.read_printed_date(printed) == (iso, None)


@pytest.mark.parametrize(("printed", "iso"), [
    ("03/14/25", "2025-03-14"), ("3/4/25", "2025-03-04"), ("12/21/26", "2026-12-21"),
    ("01/01/70", "1970-01-01"),  # the earliest 19YY read
    ("05/14/81", "1981-05-14"), ("02/29/00", "2000-02-29"), ("03/14/25 8:15 PM", "2025-03-14T20:15"),
])
def test_a_two_digit_year_is_a_past_day_from_1970_on(on_21_dec_2026, printed, iso):
    assert dates.read_printed_date(printed, past=True) == (iso, printed)
    assert dates.read_printed_date(printed) == (printed, None)  # a date that may lie ahead keeps its print


@pytest.mark.parametrize("value", ["14/03/25", "02/29/25", "13/13/25", "25/03/14", "03-14-25", "03.14.25", "03/14/025", "03/25",
                                   "12/22/26", "01/01/27", "12/31/69"])  # tomorrow, next year, and before 1970
def test_other_two_digit_years_stay_as_printed(on_21_dec_2026, value):
    assert dates.read_printed_date(value, past=True) == (value, None)


@pytest.mark.parametrize("name", [
    "labs20250314.pdf", "LabResults20250314.pdf", "Report2025-03-14.pdf", "20250314labs.pdf", "2024-01-01/labs20250314.pdf",
    "A20240101_bloodtest20250314.pdf",
])
def test_a_date_touching_a_document_word_in_a_file_name_counts(name):
    assert dates.detect_doc_date(name) == "2025-03-14"


@pytest.mark.parametrize("name", [
    "A20250314.pdf", "ACC20250314.pdf", "MRN20250314.pdf", "scan20250314.pdf", "xlabs20250314.pdf", "labs20250314B.pdf",
    "labs120250314.pdf", "labs202503141.pdf", "labs20250230.pdf", "labs20991231.pdf", "doblabs19800514.pdf", "1labs20250314.pdf",
])
def test_other_letters_or_digits_touching_a_date_make_it_an_id(name):
    assert dates.detect_doc_date(name) is None


def test_a_glued_date_counts_only_in_a_file_name_and_only_when_it_is_not_listed():
    from diagnoser.scrub import Scrubber

    assert dates.detect_doc_date(None, ["labs20250314"]) is None
    assert dates.detect_doc_date("labs20250101_20250314.pdf") == "2025-03-14"  # one standing alone comes first
    scrub = Scrubber(["1982-07-19"])
    assert dates.detect_doc_date("labs19820719.pdf", scrub=scrub) is None
    assert dates.detect_doc_date("labs20250314.pdf", scrub=scrub) == "2025-03-14"


@pytest.mark.parametrize("lines", [
    ["Printed 2025-03-20", "Collected: 2025-03-14"],
    ["Reported on 2025-03-16", "Drawn 2025-03-14"],
    ["Printed 2025-03-20", "Reported: 2025-03-14"],
    ["Printed 2025-03-20", "Report date 2025-03-14"],
    ["Reported: 2025-03-16  Collected: 2025-03-14"],
    ["2025-03-20 Specimen collected on 08:10am 2025-03-14"],
    ["Printed 2025-03-20 | Collection date/time: 08:10 20250314"],
    ["2025-03-20", "Collected: 2025-03-14", "Collected: 2025-03-12"],  # the first of two alike
])
def test_a_labelled_header_date_wins(lines):
    assert dates.detect_doc_date("20240101.pdf", lines) == "2025-03-14"


@pytest.mark.parametrize("lines", [
    ["2025-03-14", "Received 2025-03-16"],
    ["Visit 2025-03-14", "The patient reported 2024-01-01 as the first day"],
    ["Visit 2025-03-14", "Collected: 03/12/2025 2025-03-16"],  # the label belongs to the date it can't read
    ["Visit 2025-03-14", "Collected: Received: 2025-03-16"],
    ["Visit 2025-03-14", "Withdrawn 2025-03-16"],
    ["Visit 2025-03-14", "Collected 2025-02-30"],
    ["2025-03-14 collected, 2025-03-16 reported"],
    ["Visit 2025-03-14", "DOB 1980-05-14 collected 1980-05-14", "D.O.B. collected: 1980-05-14"],
    ["D.O.B.: 1980-05-14", "Visit 2025-03-14"],
])
def test_a_label_counts_only_for_its_own_date_and_never_on_a_birth_date_line(lines):
    assert dates.detect_doc_date(None, lines) == "2025-03-14"
