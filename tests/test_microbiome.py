"""Gut microbiome reports (microbiome.py): the printed values under their headings, which readings share a chart, and the page."""

import base64
import hashlib
import json
import re
import sqlite3
from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import microbiome, trends
from diagnoser.checks import measured_fields
from diagnoser.fixtures import write_demo_microbiome
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import ServeState, create_app

PORT = 54393
ORIGIN = f"http://127.0.0.1:{PORT}"
A, B, C = "d0000000000000a1", "d0000000000000a2", "d0000000000000a3"
LAB, METHOD = "Synthetic Gut Lab", "16S rRNA sequencing"
DAYS = {A: "2023-05-01", B: "2024-05-01", C: "2025-05-01"}


def _row(name="Shannon Index", value="3.1", unit=None, section="Diversity", *, method=METHOD, day=None, ref=None, flag=None):
    return {"name": name, "section": section, "method": method, "unit_raw": unit, "measured_at": day, "flag": flag} | measured_fields(value, ref)


def _save(fx, doc_id, rows, *, lab=LAB, profile="pa", labs=()):
    path = fx.data_root / "verified" / profile / f"{doc_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [{k: v for k, v in ({"page": 1, "kind": "microbiome"} | r | {"measured_at": r["measured_at"] or DAYS[doc_id]}).items() if v not in (None, "")} for r in rows]
    path.write_text(json.dumps({"doc_id": doc_id, "source_kind": "digital", "doc_type": "microbiome_report", "doc_date": DAYS[doc_id], "pages": 1, "revision": 1,
                                "machine": "desktop", "verified_at": "2025-06-01T00:00:00Z", "measurements": rows, "lab_results": list(labs)}
                               | ({"facility": lab} if lab else {})), encoding="utf-8")


@pytest.fixture
def model(fx):
    """`model((rows, lab), (rows, lab)...)` -> the page's model for pa, each pair a report a year after the one before."""

    def make(*docs):
        for doc_id, (rows, lab) in zip((A, B, C), docs):
            _save(fx, doc_id, rows, lab=lab)
        run_rebuild(fx.ctx, fx.cfg)
        conn = trends.open_cache(fx.ctx.cache_db)
        try:
            return microbiome.microbiome(conn, "pa")
        finally:
            conn.close()

    return make


def _all(got):
    return [t for source in got["trends"] for _heading, ts in source.groups for t in ts]


# ---- which readings share a trend --------------------------------------------------------------------------------


def test_two_reports_of_one_lab_trend_together(model):
    trend, = _all(model(([_row(value="3.1", ref="2.8 - 4.2")], LAB), ([_row(value="3.4", method="16S rRNA gene sequencing")], "SYNTHETIC GUT LAB")))
    assert [(p.day, p.value, p.doc_id) for p in trend.points] == [("2023-05-01", 3.1, A), ("2024-05-01", 3.4, B)]
    assert trend.joined and trend.charted
    traces = microbiome.figure(trend).data
    assert [t.mode for t in traces if "range" not in t.name] == ["lines+markers"]
    assert [t.y for t in traces if "range" in t.name] == [(2.8, None), (4.2, None)]  # only the range that was printed


@pytest.mark.parametrize("other", [
    dict(lab="Other Synthetic Lab"), dict(lab=None), dict(method="Shotgun metagenomics"), dict(method="16S rRNA sequencing V3-V4"), dict(method=None),
    dict(section="Alpha diversity"), dict(section=None), dict(unit="%"), dict(name="Simpson Index"), dict(name="Shannon Index (genus)"),
])
def test_readings_that_differ_in_any_of_the_five_never_join(model, other):
    lab = other.pop("lab", LAB)
    assert model(([_row()], LAB), ([_row(**other)], lab))["trends"] == []


def test_two_labs_with_two_reports_each_get_two_charts(model, fx):
    _save(fx, C, [_row(value="4.4"), _row(value="4.1", day="2022-01-01")], lab="Other Synthetic Lab")
    got = _all(model(([_row()], LAB), ([_row(value="3.4")], LAB)))
    assert sorted((t.lab, [p.value for p in t.points]) for t in got) == [("Other Synthetic Lab", [4.1, 4.4]), (LAB, [3.1, 3.4])]
    assert all(len({t.name for t in microbiome.figure(x).data}) == 1 for x in got)


@pytest.mark.parametrize("lab, method", [(None, None), (None, METHOD), ("[redacted] Laboratories", METHOD)])
def test_with_no_full_lab_name_the_points_are_never_joined(model, lab, method):
    trend, = _all(model(([_row(method=method)], lab), ([_row(value="3.4", method=method)], lab)))
    assert not trend.joined and trend.source.startswith("lab not known")
    trace, = microbiome.figure(trend).data
    assert trace.mode == "markers" and set(trace.marker.symbol) == {"circle-open"}
    assert "no line joins them" in " ".join(microbiome.chart_notes(trend))


@pytest.mark.parametrize("old, new, section", [
    ("Firmicutes", "Bacillota", "Phylum"), ("Bacteroidetes", "Bacteroidota", "Phyla"), ("Actinobacteria", "Actinomycetota", "Phylum level"),
    ("Proteobacteria", "Pseudomonadota", None), ("Verrucomicrobia", "Verrucomicrobiota", "Bacteria"),
    ("Firmicutes/Bacteroidetes Ratio", "Bacillota/Bacteroidota ratio", "Balance scores"),
])
def test_a_renamed_phylum_matches_and_keeps_its_printed_names(model, old, new, section):
    got = model(([_row(old, "50", "%", section)], LAB), ([_row(new, "48", "%", section)], LAB))
    trend, = _all(got)
    assert (trend.name, trend.other_names, [p.name for p in trend.points]) == (new, [old], [old, new])
    assert [r.groups[0].rows[0].name for r in got["reports"]] == [new, old]


@pytest.mark.parametrize("old, new, section", [
    ("Actinobacteria", "Actinomycetota", "Class"), ("Actinobacteria", "Actinomycetota", None),  # also a class's name
    ("Ruminococcus", "[Ruminococcus]", "Genus"), ("Firmicutes + Bacteroidetes", "Firmicutes/Bacteroidetes", "Phylum"),
    ("Firmicutes", "Firmicutes_A", "Phylum"), ("Proteobacteria", "Desulfobacterota", "Phylum"), ("Lactobacillus", "Lacticaseibacillus", "Genus"),
])
def test_a_name_that_may_be_another_thing_does_not_match(model, old, new, section):
    assert model(([_row(old, "5", "%", section)], LAB), ([_row(new, "4", "%", section)], LAB))["trends"] == []


def test_a_percent_sign_in_the_name_is_the_unit(model):
    trend, = _all(model(([_row("Bacteroides (%)", "12", None, "Genus")], LAB), ([_row("Bacteroides", "14", "%", "Genera")], LAB)))
    assert [p.value for p in trend.points] == [12.0, 14.0]


def test_a_result_in_words_is_listed_and_not_drawn(model):
    rows = [([_row("Akkermansia", v, "%", "Genus")], LAB) for v in ("0.4", "0.9", "not detected")]
    trend, = _all(model(*rows))
    assert [p.value for p in trend.points] == [0.4, 0.9] and trend.latest == ("2025-05-01", "not detected")
    assert microbiome.chart_notes(trend) == ["Not drawn: 2025-05-01, not detected."]


def test_one_number_beside_a_word_is_no_chart_and_still_shows(model):
    trend, = _all(model(*[([_row("Akkermansia", v, "%", "Genus")], LAB) for v in ("not detected", "0.9")]))
    assert not trend.charted and trend.readings == [("2023-05-01", "not detected"), ("2024-05-01", "0.9 %")]


def test_two_values_on_one_day_are_both_drawn_with_no_line(model):
    trend, = _all(model(([_row(value="3.1"), _row(value="2.7")], LAB), ([_row(value="3.4")], LAB)))
    assert len(trend.points) == 3 and not trend.joined and trend.first[1] == "3.1, 2.7"
    assert microbiome.figure(trend).data[0].mode == "markers"


def test_a_reading_a_later_report_repeats_is_one_point(model):
    trend, = _all(model(([_row()], LAB), ([_row(value="3.4"), _row(day=DAYS[A])], LAB)))
    assert [(p.value, p.also_in) for p in trend.points] == [(3.1, [B]), (3.4, [])] and trend.joined


@pytest.mark.parametrize("beside, drawn", [("0.31", 1214.0), ("12,5", None), ("7", None)])
def test_a_comma_that_can_be_read_two_ways_is_not_drawn(model, beside, drawn):
    trend, = _all(model(*[([_row("Observed Species", v), _row(f"Synthetica {v[0]}", beside, "%", "Genus")], LAB) for v in ("1,214", "2,107")]))
    assert [p.value for p in trend.points][:1] == ([drawn] if drawn else []) and trend.first[1] == "1,214"


def test_a_value_with_no_full_date_stays_in_its_report(model):
    got = model(([_row(day="2023-05")], LAB), ([_row()], LAB))
    assert got["trends"] == [] and [r.total for r in got["reports"]] == [1, 1]


# ---- the reports -------------------------------------------------------------------------------------------------


def test_a_report_keeps_its_headings_order_ranges_and_flags(model):
    report, = model(([_row("Shannon Index", "3.1", ref="2.8 - 4.2"), _row("Zeta", "2", "%", "Genus", flag="Low"), _row("Alpha", "1", "%", "Genus"), _row("Simpson", "0.9"),
                      _row("Dysbiosis score", "Mild", None, None)], LAB))["reports"]
    assert [(g.heading, [(r.name, r.value, r.range, r.flag) for r in g.rows]) for g in report.groups] == [
        ("Diversity", [("Shannon Index", "3.1", "2.8 - 4.2", None), ("Simpson", "0.9", None, None)]),
        ("Genus", [("Zeta", "2 %", None, "Low"), ("Alpha", "1 %", None, None)]), (None, [("Dysbiosis score", "Mild", None, None)])]
    assert (report.doc_date, report.lab, report.methods) == (DAYS[A], LAB, [METHOD])


def test_only_gut_microbiome_rows_of_this_person_are_read(fx, model):
    _save(fx, B, [_row()], profile="pb")
    _save(fx, C, [_row("Fat Mass", "40", "lb") | {"kind": "body_composition"}])
    assert model() == {"reports": [], "trends": []}


# ---- the page ----------------------------------------------------------------------------------------------------


@pytest.fixture
def client(fx):
    write_demo_microbiome(fx)
    evil = "<script>alert(1)</script><b>Synthetica</b>"
    for doc_id, value in ((A, "1"), (B, "not detected"), (C, "2")):
        _save(fx, doc_id, [_row(evil, value, "%", "<i>Genus</i>", method="</script><script>alert(2)</script>")], lab="<img src=x>")
    run_rebuild(fx.ctx, fx.cfg)
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _words(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def test_the_page_shows_the_reports_and_what_can_be_compared(client):
    html = client.get("/trends/microbiome?profile=pa").text
    text = _words(html[html.index('id="over-time"'):])
    for words in ("can't be compared and are never joined", "Synthetic Gut Lab · 16S rRNA gene sequencing (V4)", "Bacillota also printed as Firmicutes", "Balance scores (1)",
                  "Fixture Metagenomics", "Genus (20)", "2.80 - 4.20", "Lab results in the same report (2)", "Calprotectin 22 ug/g", "not detected"):
        assert words in text, words
    for word in ("dysbiosis", "healthy", "beneficial", "harmful", "abnormal", "good", "bad"):
        assert word not in text.casefold().split()
    genus = html[html.rindex("<details", 0, html.index("Genus (20)")):]
    assert genus.startswith('<details class="sub">')  # a long group starts closed
    assert html.count('class="issue"') == 6 and len(re.findall(r'class="issue" id="report-\w+" open', html)) == 1


def test_names_with_markup_are_escaped_on_the_page_and_in_a_chart(client):
    html = client.get("/trends/microbiome?profile=pa").text
    assert "<script" not in html and "<b>Synthetica" not in html and "<img src=x" not in html and "<i>Genus" not in html
    href = re.search(r'href="([^"]+)" target="_blank" rel="noopener">&lt;script&gt;', html).group(1)
    r = client.get(href)
    assert r.status_code == 200 and "alert(1)</script>" not in r.text and "alert(2)</script>" not in r.text
    assert "Not drawn: 2024-05-01, not detected." in r.text


def test_every_chart_opens_under_a_strict_policy(client):
    html = client.get("/trends/microbiome?profile=pa").text
    hrefs = sorted(set(re.findall(r'href="(/trends/pa/microbiome/[^"]+)"', html)))
    assert len(hrefs) == 3 + 5 + 19 + 1 + 1  # diversity, phyla, the genera with two numbers, the ratio, and the one with markup
    r = client.get(hrefs[0])
    inline, = re.findall(r"<script(?! src)[^>]*>(.*?)</script>", r.text, re.S)
    csp = r.headers["content-security-policy"]
    assert "'unsafe-inline'" not in csp.split("style-src")[0]
    assert "sha256-" + base64.b64encode(hashlib.sha256(inline.encode()).digest()).decode() in csp
    assert all(client.get(h).status_code == 200 for h in hrefs)
    assert client.get(hrefs[0].replace("/pa/", "/pb/")).status_code == 404


@pytest.mark.parametrize("path", ["/trends/pa/microbiome/nope.html", "/trends/pa/microbiome/0000000000000000.html", "/trends/zz/microbiome/0000000000000000.html"])
def test_an_unknown_chart_is_not_found(client, path):
    assert client.get(path).status_code == 404


def test_trends_links_each_report_and_a_switch_of_person_stays_on_the_page(client):
    html = client.get("/trends?profile=pa").text
    section = html[html.index('id="microbiome"'):html.index('id="follow-ups"')]
    link = re.search(r'href="(/trends/microbiome\?profile=pa)#(report-d00000000000000c)"', section)
    assert link and f'id="{link.group(2)}"' in client.get(link.group(1)).text
    r = client.post("/profile/switch", data={"profile": "pb", "next": "/trends/microbiome?profile=pa"}, headers={"Origin": ORIGIN})
    assert r.headers["location"] == "/trends/microbiome?profile=pb"
    page = client.get("/trends/microbiome?profile=pb").text
    assert "No gut microbiome values yet" in page and 'name="next" value="/trends/microbiome?profile=pb"' in page
    assert 'id="microbiome"' not in client.get("/trends?profile=pb").text


def test_hundreds_of_rows_render(fx):
    for doc_id in (A, B):
        _save(fx, doc_id, [_row(f"Synthetica {i}", f"0.{i:03d}1", "%", "Species") for i in range(600)])
    run_rebuild(fx.ctx, fx.cfg)
    client = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN)
    html = client.get("/trends/microbiome?profile=pa").text
    assert html.count("Species (600)") == 3 and html.count("Synthetica 599") == 3
    assert not re.search(r'<details class="sub" open>\s*<summary>Species', html)


def test_a_cache_from_before_the_table_still_opens_the_page(fx, client):
    conn = sqlite3.connect(fx.ctx.cache_db)
    conn.execute("DROP TABLE measurements")
    conn.commit()
    conn.close()
    page = client.get("/trends/microbiome?profile=pa")
    assert page.status_code == 200 and "No gut microbiome values yet" in page.text
    assert client.get("/trends?profile=pa").status_code == 200  # the results on no chart need that table too
    assert client.get("/trends/pa/microbiome/0000000000000000.html").status_code == 404


def test_no_cache_says_how_to_build_one(fx):
    client = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN)
    r = client.get("/trends/microbiome")
    assert r.status_code == 200 and "There is no records database yet" in r.text
