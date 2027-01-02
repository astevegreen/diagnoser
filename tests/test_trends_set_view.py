"""My set range on the lab charts (PLAN §6.5 M5): `view=printed|set` on the chart route and the Trends page.

Synthetic numbers, sources and documents only: no range here is a real reference range. Profile `pa` (birth year
1979, no month; male) has the demo history's A1c, LDL and TSH results. Two synthetic A1c ranges split at age 45,
so the 2024 reading, at 44 or 45, can't be judged without the birth month; TSH is kept on the printed range; LDL
has no set range."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path

import pytest
from addresses import at as address_at
from fastapi.testclient import TestClient

from diagnoser import trends
from diagnoser import set_ranges as sr
from diagnoser.fixtures import write_demo_history
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, ServeState

PORT = 54397
ORIGIN = f"http://127.0.0.1:{PORT}"
A1C, LDL, TSH = "4548-4", "13457-7", "3016-3"
CITE = "Synthetic Body, Synthetic guidance, 2024"
CHANGED_ON = "2026-12-01"


def at(minute: int) -> str:
    return f"{CHANGED_ON}T10:{minute:02d}:00Z"


def rng(range_id: str, low, high, loinc=A1C, unit="%", **over) -> dict:
    conditions = {k: over.pop(k) for k in ("age_min", "age_max") if k in over}
    return {"range_id": range_id, "loinc": loinc, "unit": unit, "low": low, "high": high, "kind": "reference",
            "conditions": conditions, "body": "Synthetic Body", "document": "Synthetic guidance", "source_year": 2024, **over}


@pytest.fixture
def sfx(fx):
    write_demo_history(fx)
    root = fx.data_root
    sr.accept(root, "pa", "desktop", rng("rg-0000000a", 4.2, 5.9, age_min=40, age_max=45), ts=at(0))
    sr.accept(root, "pa", "desktop", rng("rg-0000000b", 4.4, 6.1, age_min=45, changed=True), ts=at(1))
    sr.keep_printed(root, "pa", "desktop", TSH, "mIU/L", ts=at(2))
    run_rebuild(fx.ctx, fx.cfg)
    return fx


@pytest.fixture
def conn(sfx):
    c = trends.open_cache(sfx.ctx.cache_db)
    yield c
    c.close()


def client(fx) -> TestClient:
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def traces(fig) -> dict:
    return {t.name: t for t in fig.data}


def set_figure(conn, loinc: str):
    return trends.figure(loinc, trends.series(conn, "pa", loinc, "set"), view="set")


# ---- the printed view stays as it was ---------------------------------------------------------------------------

ROWS = [
    {"day": "2023-03-10", "value_std": 5.1, "comparator": None, "ref_low_std": 4.0, "ref_high_std": 5.6, "analyte_raw": "Synthetic A1c",
     "unit_std": "%", "doc_id": "d000000000000001", "source_kind": "digital", "doc_type": "lab_report", "authored_by": None},
    {"day": "2023-09-12", "value_std": 5.3, "comparator": None, "ref_low_std": None, "ref_high_std": 5.7, "analyte_raw": "Synthetic A1c",
     "unit_std": "%", "doc_id": "d000000000000002", "source_kind": "fhir", "doc_type": "lab_report", "authored_by": None},
    {"day": "2024-03-15", "value_std": 6.0, "comparator": ">", "ref_low_std": 4.0, "ref_high_std": 5.6, "analyte_raw": "Synthetic A1c",
     "unit_std": "%", "doc_id": "d000000000000003", "source_kind": "digital", "doc_type": "lab_report", "authored_by": None},
    {"day": "2025-03-14", "value_std": 5.6, "comparator": None, "ref_low_std": 4.0, "ref_high_std": 5.6, "analyte_raw": "Synthetic A1c",
     "unit_std": "%", "doc_id": "d000000000000004", "source_kind": "text", "doc_type": "note", "authored_by": "self"},
]
ROWS = [r | {"loinc": "4548-4", "unit_raw": "%", "value_raw": str(r["value_std"]), "value_num": r["value_std"]} for r in ROWS]
PERIOD = {"name_entered": "Synthetic item", "dose_amount": 10.0, "dose_unit": "mg", "start_date": "2023-06", "start_precision": "month",
          "stop_date": None, "stop_precision": None, "start_bounds": ("2023-06-01", "2023-06-30"), "stop_bounds": None,
          "planned_ranges": None, "rxcui_ingredients": "[]"}
# sha256 of the printed chart page as origin/main drew it before the set view (0412f29, plotly 7.2.0), but for
# its title, which names no test since 30 Dec 2026: the golden.
GOLDEN = {
    "no strip, Auto": (9614, "eae5d3d17e60555ef070af41d5ababb78a0f07325c5538f11d3d4c4e0b34401d"),
    "strip, Dark": (11043, "3e6519494b8109c89854112dae8ebbfa634594049cf2cb4e65211fc786dff78c"),
}


@pytest.mark.parametrize("case, periods, theme", [("no strip, Auto", (), ""), ("strip, Dark", (PERIOD,), "dark")])
@pytest.mark.parametrize("view", [{}, {"view": "printed"}, {"view": "bogus"}])
def test_the_printed_chart_is_byte_for_byte_what_it_was(case, periods, theme, view):
    """The golden. Plotly writes the page, so a Plotly upgrade changes these bytes too: then open a printed chart, check
    it looks as before, and record the new length and hash from `trends.chart_html` on these rows."""
    html = trends.chart_html(A1C, ROWS, periods, theme=theme, **view)
    assert (len(html), hashlib.sha256(html.encode("utf-8")).hexdigest()) == GOLDEN[case]


@pytest.mark.parametrize("query", ["", "?view=printed"])
def test_the_printed_chart_route_is_the_chart_alone(sfx, conn, query):
    rows = trends.series(conn, "pa", A1C)
    days = [r["day"] for r in rows]
    r = client(sfx).get(address_at(f"/trends/pa/{A1C}.html{query}"))
    assert r.status_code == 200
    assert r.text == trends.chart_html(A1C, rows, trends.med_periods(conn, "pa", min(days), max(days)))
    assert "My set range" not in r.text and "view-head" not in r.text


def test_the_printed_view_never_reads_the_set_range_tables(conn):
    said: list[str] = []
    conn.set_trace_callback(said.append)
    trends.series(conn, "pa", A1C)
    assert said and not any("set_range" in s for s in said)
    trends.series(conn, "pa", A1C, "set")
    assert any("set_range_verdicts" in s for s in said)


# ---- the set view's data ----------------------------------------------------------------------------------------


def test_the_set_view_joins_each_points_verdict_and_range(conn):
    rows = trends.series(conn, "pa", A1C, "set")
    assert [(r["day"], r["value_std"]) for r in rows] == [(r["day"], r["value_std"]) for r in trends.series(conn, "pa", A1C)]
    assert [r["set_status"] for r in rows] == ["within", "within", "cant_judge", "within"]
    assert [r["set_range_id"] for r in rows] == ["rg-0000000a", "rg-0000000a", None, "rg-0000000b"]
    assert [(r["set_low"], r["set_high"]) for r in rows] == [(4.2, 5.9), (4.2, 5.9), (None, None), (4.4, 6.1)]
    assert json.loads(rows[2]["set_missing"]) == ["birth month"]
    assert [r["set_reason"] for r in trends.series(conn, "pa", TSH, "set")] == ["kept_printed"] * 3


# ---- the set view's figure --------------------------------------------------------------------------------------


def test_my_set_range_is_drawn_as_steps_broken_where_a_reading_cant_be_judged(conn):
    fig = set_figure(conn, A1C)
    t = traces(fig)
    low, high = t["My set range, low"], t["My set range, high"]
    assert list(low.y) == [4.2, 4.2, None, 4.4] and list(high.y) == [5.9, 5.9, None, 6.1]
    for line in (low, high):
        assert line.line.shape == "hv" and line.line.dash is None and line.connectgaps is False
        assert line.marker.symbol == "line-ew"  # a tick at each reading, so a lone one's range shows too
    assert not {"printed range, low", "printed range, high", "lab's printed range, low", "lab's printed range, high"} & set(t)
    assert fig.layout.title.text == "Hemoglobin A1c (%) · LOINC 4548-4 · My set range"


def test_every_set_figure_carries_its_source_and_year(conn):
    t = traces(set_figure(conn, A1C))
    for name in ("My set range, low", "My set range, high"):
        texts = [x for x in t[name].text if x]
        assert len(texts) == 3 and all(CITE in x for x in texts)
    assert t["My set range, low"].text[0] == f"My set range, low: ≥ 4.2 · {CITE}"
    points = t["Hemoglobin A1c"].text
    assert points[0].endswith(f"<br>my set range: ≥ 4.2 and ≤ 5.9 · {CITE}")
    assert points[3].endswith(f"<br>my set range: ≥ 4.4 and ≤ 6.1 · {CITE} · changed by you on {CHANGED_ON}")


def test_a_reading_that_cant_be_judged_says_what_is_missing(conn):
    assert traces(set_figure(conn, A1C))["Hemoglobin A1c"].text[2].endswith("<br>can't judge (missing: birth month)")


def test_where_the_printed_range_stands_it_is_dotted_and_the_point_says_why(conn):
    t = traces(set_figure(conn, LDL))
    assert "My set range, high" not in t and "lab's printed range, low" not in t  # LDL prints a high bound only
    fallback = t["lab's printed range, high"]
    assert fallback.line.dash == "dot" and fallback.line.shape == "hv" and all(y is not None for y in fallback.y)
    assert all(x.endswith("<br>lab's printed range · no set range: none accepted for this test") for x in t["LDL cholesterol"].text)
    tsh = traces(set_figure(conn, TSH))
    assert tsh["lab's printed range, low"].line.dash == "dot"
    assert all(x.endswith("no set range: you kept the lab's printed range for this test") for x in tsh["TSH"].text)


def row(**over) -> dict:
    return ROWS[0] | dict.fromkeys(name for name, _ in trends.SET_COLUMNS) | over


def test_every_reason_the_printed_range_stands_has_its_words():
    assert set(trends._PRINTED_WHY) == set(sr.PRINTED_REASONS)
    for reason in sr.PRINTED_REASONS:
        assert trends._set_note(row(set_status="printed", set_reason=reason)).startswith("lab's printed range · no set range: ")


def test_an_accepted_range_with_no_numbers_names_its_source():
    note = trends._set_note(row(set_status="printed", set_reason="no_set_range", set_range_id="rg-0000000c", set_kind="lab_established",
                                set_body="Synthetic Body", set_document="Synthetic guidance", set_year=2024, set_changed=0))
    assert note == f"lab's printed range · no set range: your accepted range sets no numbers (lab established · {CITE})"


def test_exclusive_bounds_and_a_missing_verdict_read_as_they_are():
    judged = row(set_status="not_outside", set_low=None, set_high=100.0, set_high_inclusive=0, set_body="Synthetic Body",
                 set_document="Synthetic guidance", set_year=2024, set_changed=0)
    assert trends._set_note(judged) == f"my set range: < 100 · {CITE}"
    assert trends._set_note(row()) == "no set-range verdict yet: run Update database on Setup"
    assert trends._set_note(row(set_status="cant_judge", set_missing='["birth month", "fasting"]')) == \
        "can't judge (missing: birth month, fasting)"


VERDICT_WORDS = re.compile(r"\b(within|above|below|not_outside|outside|normal|abnormal|flag)", re.I)


@pytest.mark.parametrize("loinc", [A1C, LDL, TSH])
def test_the_set_view_never_words_a_verdict(conn, loinc):
    """The chart shows where a value sits; the words for it are the owner's to supply (PLAN §6.5, 9b.6)."""
    fig = set_figure(conn, loinc)
    words = [fig.layout.title.text] + [t.name for t in fig.data] + [x for t in fig.data for x in (t.text or ()) if x]
    assert words and not [w for w in words if VERDICT_WORDS.search(w)]


# ---- the route and the page ---------------------------------------------------------------------------------------


def test_the_set_chart_has_a_two_way_switch_of_plain_links(sfx):
    r = client(sfx).get(address_at(f"/trends/pa/{A1C}.html"), params={"view": "set"})
    assert r.status_code == 200
    assert address_at(f'<a href="/trends/pa/{A1C}.html?view=printed">Lab&#x27;s printed range</a>') in r.text
    assert address_at(f'<a href="/trends/pa/{A1C}.html?view=set" aria-current="page">My set range</a>') in r.text
    assert "<title>Chart · Diagnoser</title>" in r.text
    assert 'class="view-banner"' not in r.text  # the cache holds every decision


def test_the_set_chart_keeps_its_script_policy(sfx):
    r = client(sfx).get(address_at(f"/trends/pa/{A1C}.html"), params={"view": "set"})
    assert r.headers["content-security-policy"] == trends.chart_csp(r.text)
    assert len(trends.script_hashes(r.text)) == 2 and len(re.findall(r"<script\b", r.text, re.I)) == 2
    head = r.text[r.text.index("<body>"):r.text.index('<div id="chart"')]
    assert "view-head" in head and "<script" not in head


HOSTILE = "</script><script>alert(1)</script>"


def test_a_hostile_source_stays_inert(fx):
    write_demo_history(fx)
    sr.accept(fx.data_root, "pa", "desktop", rng("rg-0000000d", 4.2, 5.9, body=HOSTILE,
                                                 document='<a href="https://example.invalid/">x</a>'), ts=at(0))
    run_rebuild(fx.ctx, fx.cfg)
    r = client(fx).get(address_at(f"/trends/pa/{A1C}.html"), params={"view": "set"})
    assert r.status_code == 200 and r.headers["content-security-policy"] == trends.chart_csp(r.text)
    assert len(trends.script_hashes(r.text)) == 2 and HOSTILE not in r.text
    figure = r.text.replace("\\u0026", "&")
    assert "\\u003ca href" not in r.text and "&lt;a href" in figure  # drawn as typed, never as a link


@pytest.mark.parametrize("bad", ["bogus", "SET", "set ", "<script>x</script>", ""])
def test_a_bad_view_is_the_printed_view(sfx, bad):
    c = client(sfx)
    chart = c.get(address_at(f"/trends/pa/{A1C}.html"), params={"view": bad})
    assert chart.status_code == 200 and chart.text == c.get(address_at(f"/trends/pa/{A1C}.html")).text
    page = c.get("/trends", params={"view": bad})
    assert page.status_code == 200 and page.headers["content-security-policy"] == CSP
    assert address_at(f'href="/trends/pa/{A1C}.html?view=printed"') in page.text
    assert '<a href="/trends?profile=pa&amp;view=printed#tests" aria-current="page">' in page.text
    if bad in ("bogus", "<script>x</script>"):  # never echoed, as typed or escaped
        assert bad not in page.text and bad not in chart.text and "&lt;script" not in page.text


def test_the_trends_page_switches_its_chart_links(sfx):
    page = client(sfx).get("/trends", params={"view": "set"})
    assert page.status_code == 200 and page.headers["content-security-policy"] == CSP and "<script" not in page.text
    assert address_at(f'href="/trends/pa/{A1C}.html?view=set"') in page.text and address_at(f'href="/trends/pa/{A1C}.html?view=printed"') not in page.text
    assert '<a href="/trends?profile=pa&amp;view=set#tests" aria-current="page">My set range</a>' in page.text
    assert '<a href="/trends?profile=pa&amp;view=printed#tests">' in page.text
    assert "solid steps" in page.text and 'id="set-stale"' not in page.text and 'id="set-none"' not in page.text


def test_the_chart_head_copies_the_pages_tokens():
    """The chart pages load no app.css, so `header_css` carries copies; they must not drift from the stylesheet."""
    css = (Path(trends.__file__).parent / "serve" / "static" / "app.css").read_text(encoding="utf-8")
    pairs = dict(re.findall(r"--([\w-]+):\s*light-dark\(((?:[^()]|\([^()]*\))+)\);", css))
    for name in trends._HEAD_LIGHT:
        light, dark = (half.strip() for half in re.split(r",\s*(?![^()]*\))", pairs[name]))
        assert (trends._HEAD_LIGHT[name], trends._HEAD_DARK[name]) == (light, dark), name


def test_without_a_set_range_the_set_view_says_so(fx):
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    page = client(fx).get("/trends", params={"view": "set"})
    assert 'id="set-none"' in page.text and 'href="/ranges"' in page.text and 'id="set-stale"' not in page.text
    assert 'id="set-none"' not in client(fx).get("/trends").text


# ---- the stale guard ---------------------------------------------------------------------------------------------


def test_a_decision_the_cache_lacks_shows_the_banner_until_a_rebuild(sfx):
    sr.withdraw(sfx.data_root, "pa", "desktop", "rg-0000000b", ts=at(5))  # written, not yet rebuilt
    c = client(sfx)
    chart = c.get(address_at(f"/trends/pa/{A1C}.html"), params={"view": "set"})
    assert 'class="view-banner"' in chart.text and "may be out of date" in chart.text
    assert chart.headers["content-security-policy"] == trends.chart_csp(chart.text)
    assert 'id="set-stale"' in c.get("/trends", params={"view": "set"}).text
    assert "view-banner" not in c.get(address_at(f"/trends/pa/{A1C}.html")).text  # the printed view never says so
    assert 'id="set-stale"' not in c.get("/trends").text
    run_rebuild(sfx.ctx, sfx.cfg)
    assert 'class="view-banner"' not in c.get(address_at(f"/trends/pa/{A1C}.html"), params={"view": "set"}).text
    assert 'id="set-stale"' not in c.get("/trends", params={"view": "set"}).text


def test_a_cache_from_before_the_set_ranges_draws_no_verdict_and_says_so(sfx):
    db = sqlite3.connect(sfx.ctx.cache_db)
    with db:
        db.execute("DROP TABLE set_range_verdicts")
        db.execute("DROP TABLE set_ranges")
        db.execute("UPDATE meta SET value = 'm1.4-older' WHERE key = 'schema_version'")
    db.close()
    c = client(sfx)
    chart = c.get(address_at(f"/trends/pa/{A1C}.html"), params={"view": "set"})
    assert chart.status_code == 200 and 'class="view-banner"' in chart.text
    assert "no set-range verdict yet" in chart.text and "My set range, low" not in chart.text
    page = c.get("/trends", params={"view": "set"})
    assert page.status_code == 200 and 'id="set-stale"' in page.text
    assert c.get(address_at(f"/trends/pa/{A1C}.html")).status_code == 200  # the printed view never needed those tables
