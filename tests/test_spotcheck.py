"""The spot check of FHIR imports (PLAN §6 M1.1): a sample of rows, confirmed by the owner on the page."""

import json
import shutil
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from diagnoser import events, fhir, review_files, review_save, rowdrop_page, rowkey, spotcheck
from diagnoser.dates import day_words
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER
from diagnoser.rebuild import build
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8767
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


@pytest.fixture
def sfx(fx):
    """The fixtures' FHIR bundle, imported."""
    shutil.copy2(fx.files["fhir_bundle"], fx.data_root / "inbox" / "health-records.json")
    assert fhir.run_import(fx.data_root, "desktop", today="2026-11-30").imported == 1
    return fx


def _one(fx):
    (doc,) = spotcheck.page_model(fx.data_root)["waiting"]
    return doc


def _path(fx, doc):
    return review_files.verified_path(fx.data_root, doc["profile"], doc["doc_id"])


def _many_labs(fx, n):
    doc = _one(fx)
    rec = json.loads(_path(fx, doc).read_text(encoding="utf-8"))
    rec["lab_results"] = [{"analyte_raw": f"Test {i}", "value_raw": str(i), "value_num": i} for i in range(n)]
    _path(fx, doc).write_text(json.dumps(rec), encoding="utf-8")


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _confirm(fx, doc, seen=None):
    return spotcheck.confirm(fx.data_root, doc["profile"], doc["doc_id"], seen or doc["seen"], "desktop", now="2026-12-03T10:00:00Z")


def test_only_fhir_documents_wait(sfx):
    doc = _one(sfx)
    assert json.loads(_path(sfx, doc).read_text(encoding="utf-8"))["source_kind"] == "fhir"
    assert doc["rows"] >= 1 and doc["total"] >= doc["rows"]


def test_a_range_given_as_bounds_is_shown(sfx):
    doc = _one(sfx)
    rec = json.loads(_path(sfx, doc).read_text(encoding="utf-8"))
    assert rec["lab_results"][0]["ref_low"] == 4.0 and "ref_text" not in rec["lab_results"][0]  # the test means something
    labs = next(t for t in doc["tables"] if t["heading"] == "Lab results")
    assert "4.0" in labs["rows"][0]["cells"][labs["labels"].index("Range")]


def test_the_sample_is_limited_and_the_same_every_time(sfx):
    _many_labs(sfx, 40)
    doc = _one(sfx)
    labs = next(t for t in doc["tables"] if t["heading"] == "Lab results")
    picked = [r["i"] for r in labs["rows"]]
    assert (len(picked), labs["of"]) == (spotcheck.SAMPLE_LABS, 40) and picked == sorted(picked)
    assert picked != list(range(spotcheck.SAMPLE_LABS))  # not just the first ones
    assert _one(sfx) == doc


def test_confirming_records_the_version_once_and_the_document_stops_waiting(sfx):
    doc = _one(sfx)
    assert _confirm(sfx, doc) == "spot_checked"
    assert _confirm(sfx, doc) == "unchanged"
    ((who, ev),) = events.read(sfx.data_root, (spotcheck.KIND,))
    assert who == doc["profile"] and ev == {
        "id": ev["id"], "ts": "2026-12-03T10:00:00Z", "kind": spotcheck.KIND, "doc_id": doc["doc_id"],
        "version": doc["version"], "rows": doc["rows"], "total": doc["total"]}
    m = spotcheck.page_model(sfx.data_root)
    assert m["waiting"] == [] and [d["at"] for d in m["done"]] == ["2026-12-03"]
    build(sqlite3.connect(":memory:"), sfx.data_root)  # the event loads


def test_a_dropped_row_leaves_the_sample_and_the_old_page_is_refused(sfx):
    _many_labs(sfx, 40)
    doc = _one(sfx)
    row = next(t for t in doc["tables"] if t["heading"] == "Lab results")["rows"][0]
    rowdrop_page.act(sfx.data_root, doc["profile"], doc["doc_id"], {"action": "drop", "table": "lab_results", "row": str(row["i"])}, "desktop")
    with pytest.raises(UserError, match="changed since the page was shown"):
        _confirm(sfx, doc)
    labs = next(t for t in _one(sfx)["tables"] if t["heading"] == "Lab results")
    assert row["i"] not in [r["i"] for r in labs["rows"]] and labs["of"] == 39
    assert _confirm(sfx, _one(sfx)) == "spot_checked"


def test_a_correction_blocks_the_check_and_its_new_version_waits_again(sfx):
    doc = _one(sfx)
    _confirm(sfx, doc)
    review_save.reopen(sfx.data_root, doc["profile"], doc["doc_id"], "desktop", now="2026-12-03T11:00:00Z")
    with pytest.raises(UserError, match="open for a correction"):
        _confirm(sfx, doc)
    review_save.verify(sfx.data_root, doc["profile"], doc["doc_id"], {"lab-0-value_raw": "5.1"}, "desktop", now="2026-12-03T12:00:00Z")
    again = _one(sfx)
    assert again["version"] != doc["version"] and rowkey.revision(json.loads(_path(sfx, doc).read_text(encoding="utf-8"))) == 2
    assert _confirm(sfx, again) == "spot_checked"


def test_an_unreadable_verified_file_is_counted(sfx):
    _path(sfx, _one(sfx)).with_name("0" * 16 + ".json").write_text("{", encoding="utf-8")
    m = spotcheck.page_model(sfx.data_root)
    assert m["unreadable"] == 1 and len(m["waiting"]) == 1


def test_the_page_shows_the_sample_and_saves_the_check(sfx):
    c, doc = _client(sfx), _one(sfx)
    html = c.get("/spot-check").text
    assert doc["doc_id"] in html and "These rows match" in html and OWNER not in html.split("<main", 1)[1]
    url = f"/spot-check/{doc['profile']}/{doc['doc_id']}"
    assert c.post(url, data={"seen": doc["seen"]}).status_code == 403  # no Origin
    assert c.post(url, data={"seen": "stale"}, headers=POST).status_code == 422
    assert c.post("/spot-check/pa/nonsense", data={"seen": doc["seen"]}, headers=POST).status_code == 422
    r = c.post(url, data={"seen": doc["seen"]}, headers=POST)
    assert (r.status_code, r.headers["location"]) == (303, "/spot-check?msg=spot_checked")
    html = c.get("/spot-check?msg=spot_checked").text
    assert "No FHIR import waits" in html and f"checked {day_words(date.today().isoformat())}" in html
    assert 'href="/spot-check"' in c.get("/").text


def test_the_page_links_to_an_open_correction_and_offers_no_confirm(sfx):
    doc = _one(sfx)
    review_save.reopen(sfx.data_root, doc["profile"], doc["doc_id"], "desktop", now="2026-12-03T11:00:00Z")
    html = _client(sfx).get("/spot-check").text
    assert "open for a correction" in html and f'href="/review/{doc["profile"]}/{doc["doc_id"]}"' in html
    assert "These rows match" not in html


def test_a_failed_event_write_shows_a_fixed_message(sfx, monkeypatch):
    doc = _one(sfx)

    def full_disk(*args):
        raise OSError("disk full: C:/secret/path")

    monkeypatch.setattr(events, "append", full_disk)
    r = _client(sfx).post(f"/spot-check/{doc['profile']}/{doc['doc_id']}", data={"seen": doc["seen"]}, headers=POST)
    assert r.status_code == 422 and "couldn&#39;t be written" in r.text and "secret" not in r.text


@pytest.mark.parametrize("row, shown", [
    ({}, ""), ({"ref_low": 4.0}, "from 4.0"), ({"ref_high": 5.6}, "up to 5.6"), ({"ref_low": 0, "ref_high": 5.6}, "0 to 5.6")])
def test_ranges_with_one_bound_or_none(row, shown):
    assert spotcheck._range(row) == shown


def test_without_a_data_root_the_page_goes_home(sfx, monkeypatch):
    monkeypatch.setattr("diagnoser.serve.page_base._load", lambda state: None)
    c = _client(sfx)
    for r in (c.get("/spot-check"), c.post("/spot-check/pa/" + "0" * 16, data={"seen": "x"}, headers=POST)):
        assert (r.status_code, r.headers["location"]) == (303, "/")
