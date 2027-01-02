"""PLAN §7 cases for machine-readable records (§6.4) that had no test of their own.

- a reopened tabular document gets the full review screen, even when its mapping is already verified;
- a 5,000-row tabular file verifies within the page's 20,000-field form limit;
- the same draw in a vendor PDF, FHIR and a mapped CSV is counted once, with the PDF canonical (§5.1).

Every file is synthetic and generated here.
"""

import json
import shutil
import sqlite3
from html.parser import HTMLParser

from fastapi.testclient import TestClient

from conftest import drawn
from diagnoser import (
    dedup, extract, fhir, inventory, review_files, review_save, review_screen, review_words, sources, trends,
)
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import MAX_FIELDS, ServeState
from diagnoser.transcribe import FakeTranscriber

PORT = 8779
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
HEADER = "Test Name,Result,Units,Ref Range,Flag,Collected"
LAB_SPEC = {"layout": "labs", "test": "Test Name", "value": "Result", "collected_at": "Collected", "unit": "Units",
            "range": "Ref Range", "flag": "Flag", "date_format": "%Y-%m-%d", "vendor": "Synthetic Lab"}
A1C, LDL = "4548-4", "13457-7"


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _confirm(fx):
    sources.propose(fx.data_root, "pa", "synlab", LAB_SPEC, "desktop")
    sources.confirm_proposal(fx.data_root, "pa", "synlab", "confirm", "desktop")


def _lab_file(fx, name: str, rows: list[str]) -> str:
    """Write a lab CSV into a raw root and return its doc_id (the caller runs the inventory)."""
    p = fx.cfg.raw_roots["pa1"] / "labs" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(HEADER + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return sha256_file(p)[:16]


def _clean_rows(n: int, offset: int) -> list[str]:
    """`n` rows no check fires on: in range, unflagged, no identity, collected in the past."""
    return [f"Synthetic test {offset + i},{(offset + i) % 90 + 1}.5,mg/dL,0-100,,2025-03-14" for i in range(n)]


def _extract(fx, *doc_ids):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    rep = extract.run_extract(fx.cfg, FakeTranscriber({}), list(doc_ids))
    assert rep.tabular_staged == len(doc_ids), rep.problems


class _Form(HTMLParser):
    """The named controls of the review form, as the page renders them."""

    def __init__(self, action: str):
        super().__init__()
        self.action, self.inside, self.controls = action, False, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.inside = a.get("action") == self.action
        elif self.inside and tag in ("input", "select", "textarea", "button") and a.get("name"):
            self.controls.append((tag, a))

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False


def _controls(page: str, profile: str, doc_id: str) -> list[tuple[str, dict]]:
    parser = _Form(f"/review/{profile}/{doc_id}")
    parser.feed(page)
    return parser.controls


# ---- a reopened tabular document gets the full screen (§6.4) -------------------------------------


def test_a_reopened_tabular_document_gets_the_full_screen(fx):
    _confirm(fx)
    first = _lab_file(fx, "first.csv", _clean_rows(15, 0))
    later = _lab_file(fx, "later.csv", _clean_rows(15, 100))
    _extract(fx, first, later)
    review_save.verify(fx.data_root, "pa", first, {}, "desktop")  # the mapping now has a verified file

    before = review_screen.screen(fx.data_root, "pa", later, cfg=fx.cfg)
    assert (before["tabular_full"], len(before["labs"])) == (False, 10)  # a later clean file: the spot check
    review_save.verify(fx.data_root, "pa", later, {}, "desktop")

    client = _client(fx)
    r = client.post(f"/review/pa/{later}/reopen", headers=POST)
    assert r.status_code == 303 and r.headers["location"] == f"/review/pa/{later}?msg=reopened"
    after = review_screen.screen(fx.data_root, "pa", later, cfg=fx.cfg)
    assert (after["tabular_full"], len(after["labs"])) == (True, 15)
    page = client.get(f"/review/pa/{later}").text
    assert "Full table review" in page and "10-row spot check" not in page
    assert "The app can miss an allergy. Compare the allergies with the paper yourself." in page
    drops = [a["name"] for tag, a in _controls(page, "pa", later) if a.get("type") == "checkbox"]
    assert drops == [f"lab-{i}-drop" for i in range(15)]

    r = client.post(f"/review/pa/{later}", data={"action": "verify", "lab-14-drop": "on"} | drawn(fx.data_root, later), headers=POST)
    assert r.status_code == 303 and "msg=revised" in r.headers["location"], r.text
    rec = json.loads(review_files.verified_path(fx.data_root, "pa", later).read_text(encoding="utf-8"))
    assert (rec["revision"], len(rec["lab_results"])) == (2, 14)


# ---- a 5,000-row file verifies within the form limit (§6.4) ---------------------------------------

ROWS = 5000


def test_a_5000_row_file_verifies_within_the_form_field_limit(fx):
    assert ROWS * len(review_words.LAB_FIELDS) > MAX_FIELDS  # an input per value would not fit; one per row must
    _confirm(fx)
    doc = _lab_file(fx, "cumulative.csv", _clean_rows(ROWS, 0))
    _extract(fx, doc)

    client = _client(fx)
    page = client.get(f"/review/pa/{doc}").text
    assert "Full table review" in page  # the first file under the mapping
    controls = _controls(page, "pa", doc)
    drops = [a["name"] for _tag, a in controls if a.get("type") == "checkbox"]
    assert len(drops) == ROWS
    assert len(controls) < MAX_FIELDS
    others = [a["name"] for _tag, a in controls if a.get("type") != "checkbox"]
    assert set(others) <= {"action", "drawn_from"}  # no per-value inputs on the full table

    # The largest form the screen can send, every Drop ticked but the first row's, is read and saved whole.
    form = {"action": "draft"} | {name: "on" for name in drops[1:]}
    assert len(form) == ROWS
    r = client.post(f"/review/pa/{doc}", data=form | drawn(fx.data_root, doc), headers=POST)
    assert r.status_code == 303 and "msg=draft" in r.headers["location"], r.text
    saved = review_screen.screen(fx.data_root, "pa", doc, cfg=fx.cfg)["labs"]
    assert [lab["i"] for lab in saved if not lab["drop"]] == [0]

    # Verify with every Drop unticked again: all 5,000 rows are verified.
    r = client.post(f"/review/pa/{doc}", data={"action": "verify"} | drawn(fx.data_root, doc), headers=POST)
    assert r.status_code == 303 and "msg=verified" in r.headers["location"], r.text
    rec = json.loads(review_files.verified_path(fx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert len(rec["lab_results"]) == ROWS
    assert rec["lab_results"][-1]["line"] == ROWS + 1


# ---- one draw in a vendor PDF, FHIR and a mapped CSV (§5.1, §6.4) ---------------------------------


def test_the_same_draw_in_a_vendor_pdf_fhir_and_a_mapped_csv_is_counted_once_with_the_pdf_canonical(fx):
    """The fixture's vendor PDF (verified) and its FHIR copy hold A1c 5.4 % and LDL 112 mg/dL drawn 2025-03-14."""
    shutil.copy2(fx.files["fhir_bundle"], fx.data_root / "inbox" / "health-records.json")
    assert fhir.run_import(fx.data_root, "desktop", today="2026-11-30").imported == 1
    _confirm(fx)
    csv_doc = _lab_file(fx, "export.csv", [
        "Hemoglobin A1c,5.4,%,4.0-5.6,,2025-03-14",
        "LDL cholesterol,112,mg/dL,0-100,H,2025-03-14",
    ])
    _extract(fx, csv_doc)
    review_save.verify(fx.data_root, "pa", csv_doc, {}, "desktop")
    run_rebuild(fx.ctx, fx.cfg)
    vendor = sha256_file(fx.files["digital"])[:16]

    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        for code in (A1C, LDL):
            rows = conn.execute(
                "SELECT r.doc_id, d.source_kind, r.duplicate_of FROM lab_results r JOIN documents d USING (doc_id) "
                "WHERE r.loinc = ? AND substr(r.collected_at, 1, 10) = '2025-03-14'", (code,)).fetchall()
            assert sorted(kind for _d, kind, _dup in rows) == ["digital", "fhir", "tabular"], code
            counted = [(d, kind) for d, kind, dup in rows if dup is None]
            assert counted == [(vendor, "digital")], code  # counted once, the vendor's printed report canonical
    finally:
        conn.close()

    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        groups = [g for g in dedup.groups(conn, "pa") if g["canonical"]["loinc"] in (A1C, LDL)]
    finally:
        conn.close()
    assert len(groups) == 2
    for g in groups:
        assert g["canonical"]["doc_id"] == vendor
        assert sorted(c["source_kind"] for c in g["copies"]) == ["fhir", "tabular"]
