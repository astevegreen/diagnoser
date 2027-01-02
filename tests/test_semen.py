"""Semen analysis results: suggested codes, units, trends, and staying apart from urine and blood (synthetic)."""

import json
import re

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient
from test_missing_records import NOTE, REPORT, Cache

from diagnoser import checks, mappings, normalize, semen, trends
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

ORIGIN = "http://127.0.0.1:8793"
FIRST, SECOND, URINE = "d" * 16, "e" * 16, "f" * 16
# printed name -> (values on the two days, unit, code, standard unit)
REPORTED = {
    "Volume": ((3.1, 2.8), "mL", "3160-9", "mL"),
    "pH": ((7.8, 7.9), None, "2752-4", "pH"),
    "Liquefaction Time": ((20.0, 25.0), "min", "10580-9", "min"),
    "Sperm Concentration": ((41.0, 46.0), "M/mL", "9780-8", "10^6/mL"),
    "Total Sperm Count": ((127.0, 129.0), "x10^6 / ejaculate", "107184-4", "10^6"),
    "Total Motility (%)": ((52.0, 55.0), "%", "6800-7", "%"),
    "Progressive Motility": ((41.0, 44.0), "%", "14194-5", "%"),
    "Non-Progressive Motility": ((11.0, 11.0), "%", "10620-3", "%"),
    "Immotile": ((48.0, 45.0), "%", "10611-2", "%"),
    "Normal Forms": ((5.0, 6.0), "%", "10622-9", "%"),
    "Vitality": ((66.0, 68.0), "%", "10613-8", "%"),
    "WBC": ((0.2, 0.3), "million/mL", "10579-1", "10^6/mL"),
    "Round Cells": ((0.4, 0.5), "10^6/mL", "10585-8", "10^6/mL"),
    "DNA Fragmentation Index": ((14.0, 13.0), "%", "104620-0", "%"),
    "Total Motile Count": ((66.0, 71.0), "million", "107482-2", "10^6"),
}


def _write(fx, doc_id, day, rows):
    labs = [{"page": 1, "collected_at": day, "analyte_raw": n, "value_raw": f"{v:g}", "value_num": v, "unit_raw": u, "specimen": sp} for n, v, u, sp in rows]
    doc = {"doc_id": doc_id, "source_kind": "digital", "doc_type": "lab_report", "doc_date": day, "pages": 1, "lab_results": labs}
    (fx.data_root / "verified" / "pa" / f"{doc_id}.json").write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture
def sfx(fx):
    """Two semen analyses and a urinalysis that prints the same "Volume", "pH" and "WBC"."""
    for doc_id, day, n, specimen in ((FIRST, "2025-02-03", 0, "Semen"), (SECOND, "2025-05-06", 1, "Ejaculate")):
        _write(fx, doc_id, day, [(name, values[n], unit, specimen) for name, (values, unit, _c, _s) in REPORTED.items()])
    _write(fx, URINE, "2025-02-03", [("Volume", 60.0, "mL", "Urine"), ("pH", 6.0, None, "Urine"), ("WBC", 3.0, "/HPF", "Urine")])
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=8793, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _forms(page):
    """Each form's map key and the code its box holds."""
    return dict(re.findall(r'name="key" value="([^"]+)">.*?name="loinc" value="([^"]*)"', page, re.DOTALL))


def test_a_report_is_coded_from_the_suggestions_converted_and_charted_apart_from_urine(sfx):
    before = (sfx.data_root / "mappings" / "loinc_map.json").read_bytes()
    client = _client(sfx)
    page = client.get("/mappings").text
    forms = _forms(page)
    assert forms.items() >= {f"{normalize.analyte_key(n)}|semen": code for n, (_v, _u, code, _s) in REPORTED.items()}.items()
    for name in ("volume", "ph", "wbc"):  # one code for urine too is never suggested
        assert forms[name] == "" and forms[f"{name}|urine"] == ("2756-5" if name == "ph" else "")  # urine pH has a code of its own
    assert "Volume of Semen. Nothing is saved until you save it." in page
    assert (sfx.data_root / "mappings" / "loinc_map.json").read_bytes() == before and mappings.proposals(sfx.data_root) == {}

    for key, code in forms.items():
        if key.endswith("|semen"):
            r = client.post("/mappings", data={"key": key, "loinc": code, "action": "confirm"}, headers={"Origin": ORIGIN})
            assert r.headers["location"] == "/mappings?msg=mapped", key  # every row converts
    run_rebuild(sfx.ctx, sfx.cfg)
    conn = trends.open_cache(sfx.ctx.cache_db)
    try:
        charted = {t["loinc"]: t for t in trends.tests(conn, "pa")}
        for name, (values, _unit, code, std) in REPORTED.items():
            assert (charted[code]["unit"], charted[code]["points"]) == (std, 2), name
            points = trends.series(conn, "pa", code)
            assert [p["value_std"] for p in points] == list(values) and {p["doc_id"] for p in points} == {FIRST, SECOND}, name
        urine = conn.execute("SELECT loinc, value_std, duplicate_of FROM lab_results WHERE doc_id = ?", (URINE,)).fetchall()
        assert [tuple(r) for r in urine] == [(None, None, None), ("2756-5", 6.0, None), (None, None, None)]
    finally:
        conn.close()


def test_an_agents_proposal_replaces_the_suggestion(sfx, run):
    code, _, _ = run(sfx.ctx, "map", "propose", "WBC", "812-8", "--specimen", "semen")
    assert code == 0
    assert _forms(_client(sfx).get("/mappings").text)["wbc|semen"] == "812-8"


def test_a_name_with_a_code_for_every_specimen_is_offered_one_for_semen(sfx):
    client = _client(sfx)
    client.post("/mappings", data={"key": "ph", "loinc": "2756-5", "action": "confirm"}, headers={"Origin": ORIGIN})  # pH of Urine
    page = client.get("/mappings").text
    assert _forms(page)["ph|semen"] == "2752-4" and _forms(page)["ph|urine"] == ""  # already covered
    assert '<details class="sub" open><summary>Give a specimen its own code</summary>' in page
    client.post("/mappings", data={"key": "sperm concentration", "loinc": "9780-8", "action": "confirm"}, headers={"Origin": ORIGIN})
    assert _forms(client.get("/mappings").text)["sperm concentration|semen"] == ""  # its code already covers them


@pytest.mark.parametrize("name, specimens, units, code", [
    ("Sperm Count", ["Semen"], ["million/mL"], "9780-8"), ("Sperm Count", ["Semen"], ["million"], "107184-4"),  # the unit says which
    ("Sperm Count", ["Semen"], ["million/mL", "million"], None), ("Sperm Count", ["Semen"], [None], None),
    ("Total Sperm Count", ["Semen"], ["million/mL"], None),  # a total per mL isn't a total
    ("Total Motile Sperm", ["Semen"], ["%"], "6800-7"), ("Total Motile Sperm", ["Semen"], ["10^6"], "107482-2"),
    ("WBC", ["Semen"], ["/HPF"], None),
    ("Sperm Concentration", [None], ["M/mL"], "9780-8"), ("Sperm Concentration", [None, "Seminal fluid"], ["M/mL"], "9780-8"),
    ("Sperm Concentration", ["Urine"], ["M/mL"], None), ("Sperm Concentration", ["Semen", "Urine"], ["M/mL"], None),
    ("Volume", [None], ["mL"], None), ("pH", [None], [None], None), ("WBC", ["Whole blood"], ["10^3/uL"], None),
    ("Volume", ["Semen, washed"], ["mL"], None), ("Glucose", ["Semen"], ["mg/dL"], None), ("Volume", ["Semen"], [], None),
])
def test_a_code_is_suggested_only_where_name_specimen_and_unit_agree(name, specimens, units, code):
    got = semen.suggest(name, specimens, units, any_specimen=False)
    assert (got and got["loinc"]) == code


def test_a_code_for_any_specimen_needs_a_name_that_says_semen():
    assert semen.suggest("Volume", ["Semen"], ["mL"], any_specimen=True) is None
    assert semen.suggest("Semen volume", ["Semen"], ["mL"], any_specimen=True)["loinc"] == "3160-9"


def test_the_suggested_codes_are_in_the_unit_table_and_their_names_are_keyed():
    assert set(semen.CODES) <= set(normalize.UNITS)
    for c in semen.CODES.values():
        assert all(semen.name_key(n) == n for n in c.names) and len(set(c.names)) == len(c.names)


@pytest.mark.parametrize("printed", ["million/mL", "Million / mL", "10^6/mL", "x10^6/mL", "X10E6/mL", "x 10(6)/mL", "×10⁶/mL", "M/mL", "mill/mL", "10*3/uL", "10^9/L"])
def test_concentration_spellings_are_one_unit(printed):
    assert normalize.factor("9780-8", printed) == ("10^6/mL", 1.0)


@pytest.mark.parametrize("code, printed", [
    ("9780-8", "million"), ("9780-8", "mil/mL"), ("9780-8", "MM/mL"), ("9780-8", ""), ("9780-8", "mIU/mL"), ("107184-4", "million/mL"), ("107184-4", "M"),
    ("107184-4", ""), ("107482-2", "%"), ("10579-1", "/HPF"), ("6800-7", ""),
])
def test_an_unclear_or_other_unit_is_left_for_review(code, printed):
    assert normalize.factor(code, printed) is None


def test_m_per_ml_is_million_only_for_the_semen_counts():
    takes = {c for c, (_std, factors) in normalize.UNITS.items() if "m/ml" in factors}
    assert takes == {"9780-8", "10579-1", "10585-8"}
    assert not checks.same_unit("M/mL", "mIU/mL") and not checks.same_unit("million", "million/mL") and checks.same_unit("M/mL", "million/mL")


# ---- mentioned, not found here -----------------------------------------------------------------------------------

LINE = "Compared with the semen analysis of March 2023, no change."


@pytest.fixture
def cache():
    c = Cache()
    yield c
    c.conn.close()


def _held(cache, name, specimen=None, loinc=None, day="2023-03-12"):
    cache.doc(REPORT, day, doc_type="lab_report").lab(REPORT, name, day, loinc)
    cache.conn.execute("UPDATE lab_results SET specimen = ?", (specimen,))


def test_a_semen_analysis_mentioned_and_not_held_lists(cache):
    assert cache.doc(NOTE, "2024-06-01", LINE).titles() == [("study", "semen analysis")]


@pytest.mark.parametrize("line", ["Repeat semen analysis in 3 months.", "Consider semen analysis.", "Semen analysis was not done.", "Her husband had a semen analysis in 2023."])
def test_a_planned_negated_or_family_semen_analysis_never_lists(cache, line):
    assert cache.doc(NOTE, "2024-06-01", line).find() == []


@pytest.mark.parametrize("held, listed", [
    ({"name": "Motility", "specimen": "Semen"}, False), ({"name": "Sperm Concentration"}, False), ({"name": "x", "loinc": "9780-8"}, False),
    ({"name": "Sperm, post-vasectomy", "specimen": "Semen"}, False),
    ({"name": "Motility", "specimen": "Semen", "day": "2022-03-12"}, True), ({"name": "pH", "specimen": "Semen"}, True), ({"name": "pH", "specimen": "Urine"}, True),
    ({"name": "Spermatozoa", "specimen": "Urine"}, True), ({"name": "Sperm antibodies", "specimen": "Semen"}, True), ({"name": "Motility"}, True),
])
def test_a_held_report_with_sperm_results_settles_it(cache, held, listed):
    _held(cache, **held)
    assert bool(cache.doc(NOTE, "2024-06-01", LINE).find()) is listed


def test_a_semen_report_doesnt_list_itself(cache):
    _held(cache, "Motility", "Semen")
    cache.conn.execute("INSERT INTO notes (doc_id, page, text) VALUES (?, 1, 'Semen analysis was performed within an hour of collection.')", (REPORT,))
    assert cache.find() == []
