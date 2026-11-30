"""The M1 output on the page (PLAN §6 M1 Output): trend charts, the timeline and the open follow-ups."""

import re

import pytest
from fastapi.testclient import TestClient

from diagnoser import trends
from diagnoser.fixtures import write_demo_history
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import CSP, ServeState, create_app

PORT = 8767
ORIGIN = f"http://127.0.0.1:{PORT}"
A1C, LDL, TSH = "4548-4", "13457-7", "3016-3"


@pytest.fixture
def tfx(fx):
    """The fixtures with three earlier lab reports for `pa`, and the cache built."""
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


@pytest.fixture
def conn(tfx):
    c = trends.open_cache(tfx.ctx.cache_db)
    yield c
    c.close()


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _vendor(fx):
    return sha256_file(fx.files["digital"])[:16]


# ---- the data ----------------------------------------------------------------------


def test_each_test_with_a_code_and_a_standard_value_gets_a_series(conn):
    tests = {t["loinc"]: t for t in trends.tests(conn, "pa")}
    assert set(tests) == {A1C, LDL, TSH}
    a1c = tests[A1C]
    assert (a1c["name"], a1c["unit"], a1c["points"], a1c["first"], a1c["last"]) == ("Hemoglobin A1c", "%", 4, "2023-03-10", "2025-03-14")
    assert tests[TSH]["points"] == 3  # one report had no TSH


def test_a_value_in_another_unit_is_drawn_in_the_standard_one(conn):
    rows = trends.series(conn, "pa", LDL)
    assert {r["unit_std"] for r in rows} == {"mg/dL"}
    assert [round(r["value_std"]) for r in rows] == [128, 120, 104, 112]  # 3.1 mmol/L is about 120 mg/dL


def test_a_draw_reported_twice_is_one_point(tfx, conn):
    before = len(trends.series(conn, "pa", A1C))
    conn.close()
    # The same draw again, in a second verified document (as a FHIR export would repeat a vendor PDF).
    folder = tfx.data_root / "verified" / "pa"
    copy = (folder / "d000000000000003.json").read_text(encoding="utf-8").replace("d000000000000003", "d000000000000004")
    (folder / "d000000000000004.json").write_text(copy.replace('"source_kind": "digital"', '"source_kind": "fhir"'), encoding="utf-8")
    run_rebuild(tfx.ctx, tfx.cfg)
    c = trends.open_cache(tfx.ctx.cache_db)
    try:
        assert len(trends.series(c, "pa", A1C)) == before
        row = next(d for d in trends.timeline(c, "pa") if d["doc_id"] == "d000000000000004")
        assert row["dups"] > 0
    finally:
        c.close()


def test_the_timeline_is_newest_first_with_counts(tfx, conn):
    rows = trends.timeline(conn, "pa")
    assert [r["doc_id"] for r in rows] == [_vendor(tfx), "d000000000000003", "d000000000000002", "d000000000000001"]
    assert (rows[1]["labs"], rows[1]["follow_ups"]) == (3, 1)


def test_open_follow_ups_soonest_first(tfx, conn):
    fus = trends.open_follow_ups(conn, "pa")
    assert [(f["due_by"], f["doc_id"]) for f in fus] == [("2024-09-15", "d000000000000003"), ("2025-06-14", _vendor(tfx))]


def test_a_profile_sees_only_its_own_documents(conn):
    assert trends.tests(conn, "pb") == [] and trends.timeline(conn, "pb") == []


# ---- the chart ---------------------------------------------------------------------


def test_the_chart_is_one_standalone_page_with_no_external_script(conn):
    html = trends.chart_html(A1C, trends.series(conn, "pa", A1C))
    assert html.lstrip().lower().startswith("<html") or html.lstrip().lower().startswith("<!doctype")
    assert not re.search(r"<script[^>]*\bsrc=", html) and "cdn." not in html.split("<body", 1)[1][:2000]
    assert "<title>Hemoglobin A1c · Diagnoser</title>" in html and "printed range, high" in html


def test_the_chart_policy_allows_exactly_its_own_scripts(conn):
    html = trends.chart_html(A1C, trends.series(conn, "pa", A1C))
    csp = trends.chart_csp(html)
    hashes = re.findall(r"'sha256-[A-Za-z0-9+/=]+'", csp)
    assert hashes and hashes == trends.script_hashes(html)
    assert "unsafe-eval" not in csp and "default-src 'none'" in csp and "frame-ancestors 'none'" in csp
    assert "script-src 'unsafe-inline'" not in csp


def test_a_script_with_a_source_is_refused():
    with pytest.raises(ValueError):
        trends.script_hashes('<html><script src="https://example.invalid/x.js"></script></html>')


# ---- the page ----------------------------------------------------------------------


def test_the_trends_page_lists_tests_timeline_and_follow_ups(tfx):
    r = _client(tfx).get("/trends")
    assert r.status_code == 200 and r.headers["content-security-policy"] == CSP
    assert f'href="/trends/pa/{A1C}.html"' in r.text
    assert "Repeat the lipid panel in six months." in r.text and "d000000000000002" in r.text
    assert "<script" not in r.text


def test_the_page_switches_profile(tfx):
    r = _client(tfx).get("/trends?profile=pb")
    assert r.status_code == 200 and "No results with a LOINC code" in r.text and "No dated documents yet." in r.text


def test_an_unknown_profile_falls_back_to_the_first(tfx):
    r = _client(tfx).get("/trends?profile=zz")
    assert r.status_code == 200 and f"/trends/pa/{A1C}.html" in r.text and "zz" not in r.text


def test_the_chart_route_sends_its_own_policy(tfx):
    r = _client(tfx).get(f"/trends/pa/{A1C}.html")
    assert r.status_code == 200 and r.headers["content-security-policy"] != CSP
    assert r.headers["content-security-policy"] == trends.chart_csp(r.text)


@pytest.mark.parametrize("path", ["/trends/pa/4548.html", "/trends/PA/4548-4.html", "/trends/pa/0000-0.html", "/trends/pb/4548-4.html",
                                  "/trends/pa/..%2F4548-4.html"])
def test_a_chart_that_isnt_there_is_404(tfx, path):
    r = _client(tfx).get(path)
    assert r.status_code == 404 and r.headers["content-security-policy"] == CSP


def test_a_route_outside_trends_cannot_send_its_own_policy(tfx):
    from fastapi.responses import PlainTextResponse

    app = create_app(ServeState(ctx=tfx.ctx, port=PORT, mode="fixtures"))

    @app.get("/elsewhere")
    async def elsewhere():
        return PlainTextResponse("x", headers={"Content-Security-Policy": "script-src *"})

    r = TestClient(app, base_url=ORIGIN).get("/elsewhere")
    assert r.status_code == 200 and r.headers["content-security-policy"] == CSP


def test_without_a_cache_the_page_says_to_rebuild(fx):
    r = _client(fx).get("/trends")
    assert r.status_code == 200 and "uv run diagnoser rebuild" in r.text
    assert _client(fx).get(f"/trends/pa/{A1C}.html").status_code == 404


def test_the_home_page_links_the_trends(tfx):
    assert 'href="/trends"' in _client(tfx).get("/").text
