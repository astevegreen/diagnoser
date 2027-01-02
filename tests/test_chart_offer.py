"""Right after Verify, the page asks whether to put the paper's tests on charts (serve/chart_offer.py). Synthetic papers only."""

import json
import re
from html import unescape

import pytest

from diagnoser import normalize, review_files, review_screen
from diagnoser.serve import chart_offer
from test_review import POST, _client, _form, _id, rfx  # noqa: F401 - the fixture


def _staged(fx, *rows, doc_date="2026-02-03"):
    """The demo's letterhead panel with these results instead of its own."""
    doc = _id(fx, "letterhead")
    path = review_files.staging_path(fx.data_root, "pa", doc)
    staged = json.loads(path.read_text(encoding="utf-8"))
    staged["record"] |= {"doc_date": doc_date, "med_mentions": [], "conditions": [], "lab_results": [{"page": 1, **r} for r in rows]}
    path.write_text(json.dumps(staged), encoding="utf-8")
    return doc


def _verify(fx, doc, **typed):
    c = _client(fx)
    r = c.post(f"/review/pa/{doc}", data=_form(review_screen.screen(fx.data_root, "pa", doc)) | typed | {"action": "verify"}, headers=POST)
    assert r.status_code == 303, r.text
    return c, r.headers["location"]


def _follow(c, url):
    while (r := c.get(url)).status_code == 303:
        url = r.headers["location"]
    return unescape(r.text)


def _offer(page):
    m = re.search(r'<form[^>]*id="chart-offer".*?</form>', page, re.S)
    return m[0] if m else ""


CREATININE = {"analyte_raw": "Creatinine", "value_raw": "0.9", "value_num": 0.9, "unit_raw": "mg/dL", "collected_at": "2026-02-03"}
UNKNOWN = {"analyte_raw": "Zindle factor", "value_raw": "3.5", "value_num": 3.5, "unit_raw": "zU", "collected_at": "2026-02-03"}


def _charted(fx):
    from diagnoser import trends

    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        return {r[0] for r in conn.execute("SELECT r.analyte_raw FROM lab_results r WHERE r.loinc IS NOT NULL AND r.analyte_raw IN ('Creatinine', 'Zindle factor')")}
    finally:
        conn.close()


def test_the_next_page_asks_with_the_tests_ticked_and_charts_nothing_before_the_yes(rfx):  # noqa: F811
    doc = _staged(rfx, CREATININE, UNKNOWN)
    before = normalize.load_map(rfx.data_root)
    c, to = _verify(rfx, doc)
    assert to.endswith(f"&charts=pa/{doc}") and "reatinine" not in to
    form = _offer(_follow(c, to))
    assert "They stay off the charts until you say yes." in form and "Zindle" not in form
    [pick] = re.findall(r'name="pick" value="([^"]+)" checked', form)
    assert "creatinine" in pick
    assert _charted(rfx) == set() and normalize.load_map(rfx.data_root) == before

    here = re.search(r'name="then" value="([^"]+)"', form)[1]
    r = c.post("/mappings", data={"action": "confirm_suggested", "pick": pick, "then": here}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == f"{here}?msg=charted_all"
    page = _follow(c, r.headers["location"])
    assert "is on a chart now" in page and not _offer(page) and _charted(rfx) == {"Creatinine"}


def test_nothing_is_asked_without_a_test_that_waits_for_a_yes(rfx):  # noqa: F811
    doc = _staged(rfx, UNKNOWN)
    c, to = _verify(rfx, doc)
    assert "charts=" not in to and not _offer(_follow(c, to))


@pytest.mark.parametrize("step, more", [("medicines", {"med_mentions": [{"page": 1, "name_raw": "Metformin", "dose_raw": "500 mg", "context": "med_list"}]}),
                                        ("diagnoses", {"conditions": [{"page": 1, "label": "Vorpal elbow", "status": "active"}]})])
def test_the_papers_own_medicines_and_diagnoses_ask_too_and_the_press_comes_back(rfx, step, more):  # noqa: F811
    doc = _staged(rfx, CREATININE)
    path = review_files.staging_path(rfx.data_root, "pa", doc)
    staged = json.loads(path.read_text(encoding="utf-8"))
    staged["record"] |= more
    path.write_text(json.dumps(staged), encoding="utf-8")
    c, to = _verify(rfx, doc, authored_by="provider")
    here = f"/review/pa/{doc}/{step}"
    assert to.startswith(here + "?") and f"charts=pa/{doc}" in to
    assert f'name="then" value="{here}"' in _offer(_follow(c, to))


def test_suggestions_that_changed_are_said(rfx):  # noqa: F811
    doc = _staged(rfx, CREATININE)
    c, to = _verify(rfx, doc)
    [pick] = re.findall(r'name="pick" value="([^"]+)" checked', _offer(_follow(c, to)))
    r = c.post("/mappings", data={"action": "confirm_suggested", "pick": [pick, "718-7 zindle"], "then": "/review"}, headers=POST)
    assert r.headers["location"] == "/review?msg=charted_rest"


@pytest.mark.parametrize("raw", ["", "//example.com", "/reviews", "/review/pa/../x", "/setup", "/review/pa/a100000000000001/rows", "/review\n"])
def test_the_press_comes_back_only_to_a_page_that_asks(raw):
    assert chart_offer.then(raw) == ""


@pytest.mark.parametrize("url", ["/review", "/review/next"])
@pytest.mark.parametrize("which", ["pa/<script>", "pa/ffffffffffffffff"])
def test_an_address_made_up_by_hand_asks_nothing(rfx, url, which):  # noqa: F811
    assert not _offer(_follow(_client(rfx), f"{url}?msg=verified&charts={which}"))


def test_a_typed_lab_result_with_no_date_takes_the_papers(rfx):  # noqa: F811
    doc = _staged(rfx, CREATININE)
    page = " ".join(_client(rfx).get(f"/review/pa/{doc}").text.split())
    assert "Type each as the page prints it. An empty date in a row you type takes the document's date;" in page
    typed = {"labadd-0-at": "1", "labadd-0-analyte_raw": "Sodium", "labadd-0-value_raw": "140", "labadd-0-unit_raw": "mmol/L",
             "labadd-1-at": "1", "labadd-1-analyte_raw": "Potassium", "labadd-1-value_raw": "4.1", "labadd-1-collected_at": "2026-01-30"}
    _verify(rfx, doc, **typed)
    rec = json.loads((rfx.data_root / "verified" / "pa" / f"{doc}.json").read_text(encoding="utf-8"))
    assert {r["analyte_raw"]: r["collected_at"] for r in rec["lab_results"]} == {
        "Creatinine": "2026-02-03", "Sodium": "2026-02-03", "Potassium": "2026-01-30"}


def test_a_typed_lab_result_stays_undated_on_a_paper_without_a_date(rfx):  # noqa: F811
    doc = _staged(rfx, CREATININE, doc_date=None)
    _verify(rfx, doc, **{"doc_date": "", "labadd-0-at": "1", "labadd-0-analyte_raw": "Sodium", "labadd-0-value_raw": "140"})
    rec = json.loads((rfx.data_root / "verified" / "pa" / f"{doc}.json").read_text(encoding="utf-8"))
    assert not rec["lab_results"][-1].get("collected_at")


def test_a_result_filled_in_from_a_line_stays_undated(rfx):  # noqa: F811
    """`add_line` leaves the date out where the page's results have several, so the paper's date could be the wrong one."""
    doc = _staged(rfx, CREATININE)
    _verify(rfx, doc, **{"labadd-0-at": "1", "labadd-0-analyte_raw": "Sodium", "labadd-0-value_raw": "140", "labadd-0-from_line": "0123456789ab"})
    rec = json.loads((rfx.data_root / "verified" / "pa" / f"{doc}.json").read_text(encoding="utf-8"))
    assert rec["lab_results"][-1]["analyte_raw"] == "Sodium" and not rec["lab_results"][-1].get("collected_at")


def test_review_itself_asks_too_with_papers_waiting_and_with_none(rfx):  # noqa: F811
    doc = _staged(rfx, CREATININE)
    c, _to = _verify(rfx, doc)
    url = f"/review?msg=verified&charts=pa/{doc}"
    listed = unescape(c.get(url).text)
    assert 'name="then" value="/review"' in _offer(listed) and "before you type" not in listed
    for path in (rfx.data_root / "staging").glob("*/*.json"):
        path.unlink()
    done = unescape(c.get(url).text)
    assert 'name="then" value="/review"' in _offer(done) and done != listed


def test_the_other_notes_on_the_paper_stay_after_the_press(rfx):  # noqa: F811
    doc = _staged(rfx, CREATININE | {"flag": "H"})
    c, to = _verify(rfx, doc)
    form = _offer(_follow(c, to))
    assert f'name="marks" value="pa/{doc}"' in form and "do it before you type anything below" in form
    [pick] = re.findall(r'name="pick" value="([^"]+)" checked', form)
    sent = {"action": "confirm_suggested", "pick": pick, "then": "/review", "marks": f"pa/{doc}", "ruled": "//example.com"}
    r = c.post("/mappings", data=sent, headers=POST)
    assert r.headers["location"] == f"/review?msg=charted_all&marks=pa/{doc}"
    assert "The paper you just checked" in c.get(r.headers["location"]).text
