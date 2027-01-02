"""The M1 output on the page (PLAN §6 M1 Output): trend charts, the timeline and the open follow-ups."""

import base64
import hashlib
import re

import pytest
from addresses import at
from fastapi.testclient import TestClient

from diagnoser import trends
from diagnoser.fixtures import write_demo_history
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, ServeState

PORT = 8767
ORIGIN = f"http://127.0.0.1:{PORT}"
A1C, LDL, TSH, URINE_CREAT = "4548-4", "13457-7", "3016-3", "2161-8"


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
    assert set(tests) == {A1C, LDL, TSH, URINE_CREAT}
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
    assert [r["doc_id"] for r in rows] == [_vendor(tfx), "d000000000000003", "d000000000000004", "d000000000000002", "d000000000000001"]
    assert (rows[1]["labs"], rows[1]["follow_ups"]) == (3, 1)


def test_open_follow_ups_soonest_first(tfx, conn):
    fus = trends.open_follow_ups(conn, "pa")
    assert [(f["due_by"], f["doc_id"]) for f in fus] == [("2024-09-15", "d000000000000003"), ("2025-06-14", _vendor(tfx))]


def test_a_profile_sees_only_its_own_documents(conn):
    assert trends.tests(conn, "pb") == [] and trends.timeline(conn, "pb") == []


# ---- the chart ---------------------------------------------------------------------


def test_the_chart_loads_only_the_bundled_library_from_this_page(conn):
    html = trends.chart_html(A1C, trends.series(conn, "pa", A1C))
    assert html.lstrip().lower().startswith("<html") or html.lstrip().lower().startswith("<!doctype")
    _, path, sri = trends.plotly_js()
    assert re.findall(r'<script[^>]*\bsrc="([^"]*)"', html) == [path]
    assert f'integrity="{sri}"' in html and "cdn." not in html and len(html) < 100_000  # the library isn't inlined
    assert "<title>Chart · Diagnoser</title>" in html and "printed range, high" in html


def test_the_chart_turns_dark_with_the_system_by_css_alone(conn):
    html = trends.chart_html(A1C, trends.series(conn, "pa", A1C))
    assert "@media (prefers-color-scheme: dark)" in html and 'content="light dark"' in html
    assert "rgba(0,0,0,0)" in html  # transparent backgrounds, so the page colour shows through


DARK_CANVAS, LIGHT_CANVAS = "background: #111214", "background: #f5f3ee"


@pytest.mark.parametrize("theme, scheme, light, dark, media", [
    ("", "light dark", True, True, True),  # Auto: Windows decides
    ("dark", "dark", True, True, False),  # the dark set always, after the light one
    ("light", "light", True, False, False),  # never the dark set, even when Windows is dark
    ("<script>", "light dark", True, True, True),  # anything else counts as Auto and is never echoed
])
def test_the_chart_follows_the_appearance_pick(conn, theme, scheme, light, dark, media):
    html = trends.chart_html(A1C, trends.series(conn, "pa", A1C), theme=theme)
    assert f'<meta name="color-scheme" content="{scheme}">' in html
    assert (LIGHT_CANVAS in html, DARK_CANVAS in html, "prefers-color-scheme" in html) == (light, dark, media)
    assert html.split("</head>", 1)[0].count("<script") == 1  # the library alone: an unknown pick is never echoed
    if dark and not media:
        assert html.index(DARK_CANVAS) > html.index(LIGHT_CANVAS)


def test_the_chart_css_names_every_panels_axes():
    css = trends.chart_css("dark", panels=4)
    assert ".x4tick text" in css and ".g-y4title text" in css and ".x5tick" not in css
    assert ".xtick text" in trends.chart_css() and ".x2tick text" in trends.chart_css() and ".x3tick" not in trends.chart_css()


@pytest.mark.parametrize("pick, scheme", [("dark", "dark"), ("light", "light"), ("", "light dark")])
def test_the_chart_route_reads_the_appearance_cookie(tfx, pick, scheme):
    from diagnoser.serve.page_base import THEME_COOKIE

    c = _client(tfx)
    if pick:
        c.cookies.set(THEME_COOKIE, pick)
    r = c.get(at(f"/trends/pa/{A1C}.html"))
    assert r.status_code == 200 and f'<meta name="color-scheme" content="{scheme}">' in r.text
    assert r.headers["content-security-policy"] == trends.chart_csp(r.text)


def test_the_library_is_served_once_by_its_hash_and_may_be_cached(tfx):
    body, path, sri = trends.plotly_js()
    r = _client(tfx).get(path)
    assert r.status_code == 200 and r.content == body and r.headers["content-type"].startswith("text/javascript")
    assert "immutable" in r.headers["cache-control"]
    assert sri == "sha256-" + base64.b64encode(hashlib.sha256(r.content).digest()).decode()
    other = _client(tfx).get("/static/plotly-0000000000000000.min.js")
    assert other.status_code == 404 and other.headers["cache-control"] == "no-store"
    assert _client(tfx).get("/trends").headers["cache-control"] == "no-store"


def test_a_script_with_another_source_is_refused():
    _, path, sri = trends.plotly_js()
    with pytest.raises(ValueError):
        trends.script_hashes(f'<html><script src="{path}"></script></html>')  # no integrity
    with pytest.raises(ValueError):
        trends.script_hashes(f'<html><script src="/static/other.js" integrity="{sri}"></script></html>')


def test_the_chart_policy_allows_exactly_its_own_scripts(conn):
    html = trends.chart_html(A1C, trends.series(conn, "pa", A1C))
    csp = trends.chart_csp(html)
    hashes = re.findall(r"'sha256-[A-Za-z0-9+/=]+'", csp)
    assert hashes and hashes == trends.script_hashes(html)
    assert f"'{trends.plotly_js()[2]}'" in csp
    assert "unsafe-eval" not in csp and "default-src 'none'" in csp and "frame-ancestors 'none'" in csp
    assert "script-src 'unsafe-inline'" not in csp


def test_a_script_with_a_source_is_refused():
    with pytest.raises(ValueError):
        trends.script_hashes('<html><script src="https://example.invalid/x.js"></script></html>')


HOSTILE = "</script><script>alert(1)</script>"


def _hostile_rows():
    """One synthetic point whose printed name tries to close Plotly's script and open its own."""
    return [{"day": "2024-01-01", "value_std": 5.1, "comparator": None, "ref_low_std": 4.0, "ref_high_std": 5.6,
             "analyte_raw": HOSTILE, "unit_std": "%", "loinc": "4548-4", "unit_raw": "%", "value_raw": "5.1", "value_num": 5.1, "doc_id": "d000000000000001", "source_kind": "digital", "doc_type": "lab"}]


def test_a_hostile_printed_name_stays_inert(conn):
    plain = trends.script_hashes(trends.chart_html(A1C, trends.series(conn, "pa", A1C)))
    html = trends.chart_html(A1C, _hostile_rows())
    hashes = trends.script_hashes(html)
    assert len(hashes) == len(plain) == 2  # the library and Plotly's one inline script, as for any chart
    assert len(re.findall(r"<script\b", html, re.I)) == 2 and html.count("</script>") == 2
    assert HOSTILE not in html and "alert(1)" in html  # present only escaped, inside the figure JSON or the title
    alone = "'sha256-" + base64.b64encode(hashlib.sha256(b"alert(1)").digest()).decode() + "'"
    assert alone not in trends.chart_csp(html)


def test_a_printed_name_with_markup_is_drawn_as_typed():
    """Plotly reads a few tags in titles, legends and hover text, links among them: a document's name is escaped first."""
    link = '<a href="https://example.invalid/">x</a>'
    rows = [_hostile_rows()[0] | {"analyte_raw": link, "unit_std": "<b>%</b>"}]
    html = trends.chart_html(A1C, rows)
    assert len(trends.script_hashes(html)) == 2
    assert "\\u003ca href" not in html and "\\u003cb\\u003e" not in html  # no tag reaches the figure JSON...
    figure = html.replace("\\u0026", "&")  # whether Plotly also escapes `&` depends on its version
    assert '"name":"&lt;a href' in figure and '"text":"&lt;a href' in figure and '"text":"&lt;b&gt;%' in figure  # ...only its text


def test_a_chart_whose_json_escaping_failed_is_refused(monkeypatch):
    import plotly.io._json as pjson

    monkeypatch.setattr(pjson, "_safe", lambda s, _swap: s)  # as if Plotly stopped escaping `<`, `>` and `/`
    monkeypatch.setattr(trends, "plain", lambda s: s)  # and the printed name went in unescaped
    html = trends.chart_html(A1C, _hostile_rows())
    assert "<script>alert(1)</script>" in html  # the injected script is really there...
    with pytest.raises(ValueError):
        trends.chart_csp(html)  # ...and the chart gets no policy that would run it


@pytest.mark.parametrize("extra", ["<script>alert(1)</script>", "<SCRIPT>alert(1)</SCRIPT>", "<script >x</script>"])
def test_a_script_beyond_plotlys_own_is_refused(conn, extra):
    html = trends.chart_html(A1C, trends.series(conn, "pa", A1C))
    with pytest.raises(ValueError):
        trends.script_hashes(html.replace("</body>", extra + "</body>", 1))


# ---- the page ----------------------------------------------------------------------


def test_the_trends_page_lists_tests_timeline_and_follow_ups(tfx):
    r = _client(tfx).get("/trends")
    assert r.status_code == 200 and r.headers["content-security-policy"] == CSP
    assert at(f'href="/trends/pa/{A1C}.html?view=printed"') in r.text  # the printed view, the default (test_trends_set_view.py)
    assert "Repeat the lipid panel in six months." in r.text and "d000000000000002" in r.text
    assert "<script" not in r.text


def test_the_page_switches_profile(tfx):
    r = _client(tfx).get("/trends?profile=pb")
    assert r.status_code == 200 and "No lab result with a number has been checked in yet" in r.text and "No dated documents yet." in r.text


def test_an_unknown_profile_falls_back_to_the_first(tfx):
    r = _client(tfx).get("/trends?profile=zz")
    assert r.status_code == 200 and at(f"/trends/pa/{A1C}.html") in r.text and "zz" not in r.text


def test_the_chart_route_sends_its_own_policy(tfx):
    r = _client(tfx).get(at(f"/trends/pa/{A1C}.html"))
    assert r.status_code == 200 and r.headers["content-security-policy"] != CSP
    assert r.headers["content-security-policy"] == trends.chart_csp(r.text)


def test_a_chart_that_fails_its_script_check_is_refused_not_a_500(tfx, monkeypatch):
    real = trends.chart_html
    monkeypatch.setattr(trends, "chart_html", lambda *a, **kw: real(*a, **kw).replace("</body>", "<script>alert(1)</script></body>", 1))
    r = _client(tfx).get(at(f"/trends/pa/{A1C}.html"))
    assert r.status_code == 422 and "script check" in r.text and "alert(1)" not in r.text
    assert r.headers["content-security-policy"] == CSP


@pytest.mark.parametrize("path", ["/trends/pa/4548.html", at("/trends/PA/4548-4.html"), at("/trends/pa/0000-0.html"), at("/trends/pb/4548-4.html"),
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
    assert r.status_code == 200 and "Update database on Setup" in r.text
    assert _client(fx).get(at(f"/trends/pa/{A1C}.html")).status_code == 404


def test_the_home_page_links_the_trends(tfx):
    home = _client(tfx).get("/").text
    assert 'href="/trends"' in home or 'href="/trends?' in home


def test_empty_trends_says_why_in_plain_words(fx):
    run_rebuild(fx.ctx, fx.cfg)
    html = _client(fx).get("/trends?profile=pb").text
    empty = html[html.index("No lab result with a number has been checked in yet"):].split("</p>")[0]
    assert "goes on a chart by itself after a save" in empty and "waits for your word" in empty and 'href="/review"' in empty
    assert "LOINC" not in empty and "Update database" not in empty
