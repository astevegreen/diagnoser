"""Trends names every lab result it doesn't chart, with the reason, and one press confirms the tests Diagnoser suggests. Synthetic."""

import json
import re
from html import unescape

import pytest
from addresses import at
from fastapi.testclient import TestClient

from diagnoser import mappings, normalize, trends
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8794
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
DOC = "b" * 16


def _lab(name, value, unit, day="2025-08-01", **more):
    number = {"value_num": float(value)} if re.fullmatch(r"[\d.]+", value) else {"value_text": value}
    return {"page": 1, "analyte_raw": name, "value_raw": value, "unit_raw": unit} | ({"collected_at": day} if day else {}) | number | more


@pytest.fixture
def nfx(fx):
    rows = [
        _lab("Hemoglobin", "14.1", "g/dL", day="2025-02-01", specimen="Blood"),
        _lab("Hemoglobin", "12.9", "g/dL", specimen="Blood", flag="L"),
        _lab("Zindle factor", "3.5", "zU"),
        _lab("Quorble count", "7", "zU", loinc="718-7"),  # a code that has units, and not this one
        _lab("Nodate sodium", "140", "mmol/L", day=None, loinc="2951-2"),
        _lab("Zindle antibody", "Negative", None),
        _lab("Charted sodium", "141", "mmol/L", loinc="2951-2"),
    ]
    doc = {"doc_id": DOC, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-08-01", "pages": 1, "lab_results": rows}
    folder = fx.data_root / "verified" / "pb"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{DOC}.json").write_text(json.dumps(doc), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _rows(fx, profile="pb"):
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        suggested = mappings.page_model(fx.data_root, conn)["suggested"]
        rows = trends.not_charted(conn, profile, suggested, normalize.load_map(fx.data_root))
        charted = sum(t["points"] for t in trends.tests(conn, profile))
        (every,) = conn.execute("SELECT COUNT(*) FROM lab_results r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id) "
                                "WHERE p.token = ? AND r.duplicate_of IS NULL", (profile,)).fetchone()
    finally:
        conn.close()
    assert charted + sum(r["count"] for r in rows) == every  # no result is left out without a word
    return {r["name"]: r for r in rows if r["doc_id"] == DOC}


def _rows_all(fx, profile="pb"):
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        return trends.not_charted(conn, profile, mappings.page_model(fx.data_root, conn)["suggested"], normalize.load_map(fx.data_root))
    finally:
        conn.close()


def test_every_result_without_a_chart_is_listed_with_its_reason(nfx):
    rows = _rows(nfx)
    assert {n: r["why"] for n, r in rows.items()} == {
        "Hemoglobin": ["confirm"], "Zindle factor": ["no_code"], "Quorble count": ["no_conversion"], "Nodate sodium": ["no_date"],
        "Zindle antibody": ["words"]}
    hb = rows["Hemoglobin"]
    assert (hb["count"], hb["day"], hb["result"], hb["unit"], hb["flag"]) == (2, "2025-08-01", "12.9", "g/dL", "L")
    _rows(nfx, "pa")


def test_a_result_in_words_is_listed_with_every_date_and_word_oldest_first(nfx):
    later = "c" * 16
    rows = [_lab("Zindle antibody", "Positive", None, day="2026-03-02", flag="A"), _lab("Zindle antibody", "Weakly positive", None, day="2025-11-20")]
    doc = {"doc_id": later, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2026-03-02", "pages": 1, "lab_results": rows}
    (nfx.data_root / "verified" / "pb" / f"{later}.json").write_text(json.dumps(doc), encoding="utf-8")
    run_rebuild(nfx.ctx, nfx.cfg)
    (words,) = [r for r in _rows_all(nfx) if r["why"] == ["words"]]
    assert [(x["day"], x["result"], x["flag"], x["doc_id"]) for x in words["results"]] == [
        ("2025-08-01", "Negative", None, DOC), ("2025-11-20", "Weakly positive", None, later), ("2026-03-02", "Positive", "A", later)]
    assert words["count"] == 3 and all(r["results"] == [] for r in _rows_all(nfx) if r["why"] != ["words"])
    page = " ".join(unescape(re.sub(r"<[^>]+>", " ", _client(nfx).get("/trends?profile=pb").text)).split())
    assert "Results in words" in page and "aren't numbers" not in page
    assert re.search(r"1 Aug 2025: Negative .*20 Nov 2025: Weakly positive .*2 Mar 2026: Positive Imported \(lab's flag: A\)", page)


def test_the_page_names_them_and_one_press_puts_the_suggested_ones_on_charts(nfx):
    c = _client(nfx)
    html = unescape(c.get("/trends?profile=pb").text)
    banner = html[html.index('id="trends-not-charted"'):].split("</p>")[0]
    assert 'href="#not-charted-confirm" class="btn-link">Sort it out</a>' in banner
    listed = html[html.index('id="not-charted"'):].split("</section>")[0]
    assert "LOINC" not in listed and "Update database" not in listed
    assert "Hemoglobin, Nodate sodium, Quorble count, Zindle factor" in banner and "Zindle antibody" not in banner
    box = html[html.index('id="not-charted"'):].split("</section>")[0]
    assert "12.9 g/dL" in box and "<td>L</td>" in box and "waits for your yes" in box and "Results in words" in box
    [pick] = re.findall(r'name="pick" value="([^"]+)" checked', box)
    assert pick.startswith("718-7 hemoglobin")
    note = next(s["note"] for s in mappings.page_model(nfx.data_root, trends.open_cache(nfx.ctx.cache_db))["suggested"] if s["loinc"] == "718-7")
    assert (note or "") in box

    r = c.post("/mappings", data={"action": "confirm_suggested", "pick": pick, "back": "pb", "view": "printed"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/trends?profile=pb&msg=charted_all#tests"
    after = unescape(c.get(r.headers["location"]).text)
    assert at("/trends/pb/718-7.html") in after and "Hemoglobin" not in _rows(nfx)
    assert 'id="not-charted-confirm"' not in after


def test_the_press_goes_back_only_to_a_person_here(nfx):
    c = _client(nfx)
    pick = re.search(r'name="pick" value="([^"]+)"', c.get("/trends?profile=pb").text)[1]
    r = c.post("/mappings", data={"action": "confirm_suggested", "pick": pick, "back": "//example.com"}, headers=POST)
    assert r.headers["location"] == "/mappings?msg=mapped_all"


def test_a_saved_code_waits_for_the_update_and_says_so(nfx):
    key = next(s["key"] for s in mappings.page_model(nfx.data_root, trends.open_cache(nfx.ctx.cache_db))["suggested"] if s["loinc"] == "718-7")
    mappings.confirm(nfx.data_root, key, "718-7", {key})
    assert _rows(nfx)["Hemoglobin"]["why"] == ["saved"]
    assert "Refresh them on Setup" in _client(nfx).get("/trends?profile=pb").text
