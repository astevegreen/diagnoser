"""Body scan trends (body_scans.py): which rows share a line, what isn't charted and why, and the charts on the Trends page."""

import base64
import hashlib
import json
import re
from html import unescape

import pytest
from addresses import at
from fastapi.testclient import TestClient

from diagnoser import address, body_scans, trends
from diagnoser.checks import measured_fields
from diagnoser.fixtures import write_demo_scans
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 54392
ORIGIN = f"http://127.0.0.1:{PORT}"
A, B = "d0000000000000e1", "d0000000000000e2"


def _row(name="Fat Mass", value="46.2", unit="lb", day="2024-04-22", *, kind="body_composition", site="Total Body", method="DXA", ref=None):
    return {k: v for k, v in ({"page": 1, "kind": kind, "name": name, "site": site, "method": method, "unit_raw": unit, "measured_at": day}
                              | measured_fields(value, ref)).items() if v not in (None, "")}


def _save(fx, doc_id, *rows, profile="pa"):
    path = fx.data_root / "verified" / profile / f"{doc_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"doc_id": doc_id, "source_kind": "digital", "doc_type": "body_scan", "doc_date": "2024-04-22", "pages": 1, "revision": 1,
                                "machine": "desktop", "verified_at": "2024-05-01T00:00:00Z", "measurements": list(rows)}), encoding="utf-8")


@pytest.fixture
def scans(fx):
    """`scans(rows of one document, rows of another...)` -> the model for pa."""

    def make(*docs):
        for doc_id, rows in zip((A, B), docs, strict=False):
            _save(fx, doc_id, *rows)
        run_rebuild(fx.ctx, fx.cfg)
        conn = trends.open_cache(fx.ctx.cache_db)
        try:
            return body_scans.body_scans(conn, "pa")
        finally:
            conn.close()

    return make


def _shape(got):
    return [(c.metric.key, c.site, [(m, [p.day for p in ps]) for m, ps in c.series]) for c in got["charts"]]


# every measure the owner asked for, as reports print it
@pytest.mark.parametrize("name, unit, key", [
    ("Total Body % Fat", "%", "body-fat-pct"), ("% Fat", None, "body-fat-pct"), ("Body Fat (%)", None, "body-fat-pct"), ("Tissue % Fat", "%", "tissue-fat-pct"),
    ("Fat Mass (lb)", None, "fat-mass"), ("Fat", "g", "fat-mass"), ("Lean Mass", "kg", "lean-mass"), ("Lean Soft Tissue", "g", "lean-mass"),
    ("Fat-Free Mass", "lb", "fat-free-mass"), ("BMC", "g", "bmc"), ("Bone Mineral Content (BMC)", "lbs", "bmc"), ("BMD (g/cm\u00b2)", None, "bmd"),
    ("Bone Mineral Density", "g/cm^2", "bmd"), ("T-Score", None, "t-score"), ("Z-score", None, "z-score"), ("VAT Mass", "lb", "visceral-fat-mass"),
    ("Est. VAT", "g", "visceral-fat-mass"), ("Visceral Fat", "cm\u00b2", "visceral-fat-area"), ("VAT Volume", "in\u00b3", "visceral-fat-volume"),
    ("Weight", "lbs.", "weight"), ("Resting Metabolic Rate", "kcal/day", "rmr"), ("RMR", "kcal", "rmr"),
])
def test_a_printed_name_finds_its_chart(scans, name, unit, key):
    got = scans([_row(name, "1.1", unit)])
    assert [c.metric.key for c in got["charts"]] == [key] and got["left_out"] == []


def test_plain_unit_factors_put_pounds_and_grams_on_one_scale(scans):
    chart, = scans([_row(value="46.2", unit="lb", day="2023-04-18"), _row(value="20956", unit="g", day="2024-04-22")])["charts"]
    assert [round(p.value, 2) for p in chart.points] == [20.96, 20.96] and [p.printed for p in chart.points] == ["46.2 lb", "20956 g"]


def test_methods_and_scanners_are_never_joined(scans):
    got = scans([_row("Body Fat", "26.4", "%", "2023-04-18", method="DEXA scan"), _row("Body Fat", "24.8", "%", "2024-04-22", method="Dual-energy X-ray absorptiometry"),
                 _row("Body Fat", "22.9", "%", "2023-10-02", method="Bod Pod"), _row("Body Fat", "25.0", "%", "2024-05-01", method="Hologic Horizon DXA"),
                 _row("Body Fat", "27.0", "%", "2024-06-01", method=None)])
    (_, _, series), = _shape(got)
    assert [days for _, days in series] == [["2023-10-02"], ["2023-04-18", "2024-04-22"], ["2024-05-01"], ["2024-06-01"]]
    assert series[-1][0] is None  # no method printed: said, not guessed, and last


def test_sites_are_never_joined_and_a_repeated_heading_is(scans):
    got = scans([_row("BMD", "1.14", "g/cm2", kind="bone_density", site="AP Spine L1-L4"), _row("BMD", "0.98", "g/cm2", kind="bone_density", site="Femoral neck"),
                 _row("BMD", "1.15", "g/cm2", "2025-04-22", kind="bone_density", site="AP spine L1\u2013L4"),
                 _row("Fat Mass", "40", "lb", "2023-01-01", site="Whole Body"), _row("Fat Mass", "41", "lb", "2024-01-01", site="Total")])
    assert [(k, len(s[0][1])) for k, _, s in _shape(got)] == [("fat-mass", 2), ("bmd", 2), ("bmd", 1)]


def test_a_reading_a_later_report_repeats_is_one_point_and_a_different_one_is_kept(scans):
    old = _row("BMD", "1.142", "g/cm2", "2023-04-18", kind="bone_density", site="L1-L4")
    chart, = scans([old], [old, _row("BMD", "1.150", "g/cm2", "2023-04-18", kind="bone_density", site="L1-L4")])["charts"]
    assert [(p.value, p.doc_id, p.also_in) for p in chart.points] == [(1.142, A, [B]), (1.15, B, [])]


def test_a_reading_printed_in_two_units_is_one_point_and_a_different_value_is_not(scans):
    chart, = scans([_row(value="46.2", unit="lb"), _row(value="21.0", unit="kg"), _row(value="21.4", unit="kg")])["charts"]
    assert [(round(p.value, 2), p.printed) for p in chart.points] == [(20.96, "46.2 lb, 21.0 kg"), (21.4, "21.4 kg")]


@pytest.mark.parametrize("row, why", [
    (_row("Android/Gynoid Ratio", "0.94", None), "no chart for this name"), (_row(unit=None), "no unit printed"), (_row(unit="stone"), "no chart for this unit"),
    (_row(value="pending"), "the value isn't a number"), (_row(day=None), "no full date"), (_row(day="2024-04"), "no full date"),
    (_row("BMD", "1,142", "g/cm2", kind="bone_density"), "the value's comma can be read two ways"),
])
def test_a_row_that_cannot_be_charted_says_why(scans, row, why):
    got = scans([row])
    assert got["charts"] == [] and [r["why"] for r in got["left_out"]] == [why]


def test_a_nodule_and_a_bacterium_are_not_body_scans(scans):
    assert scans([_row("Weight", "8", "g", kind="imaging"), _row("Fat", "8", "%", kind="microbiome")]) == {"charts": [], "left_out": []}


def test_another_persons_scan_is_not_shown(fx, scans):
    _save(fx, B, _row(), profile="pb")
    assert scans([]) == {"charts": [], "left_out": []}


def test_only_a_printed_range_is_drawn(scans):
    plain, ranged = scans([_row("T-score", "-2.8", None, kind="bone_density", site="Hip"), _row("Z-score", "-0.4", None, kind="bone_density", site="Hip", ref="-2.0 to 2.0")])["charts"]
    assert not [t for t in body_scans.figure(plain).data if "range" in t.name]
    assert [t.y for t in body_scans.figure(ranged).data if "range" in t.name] == [(-2.0,), (2.0,)]


# ---- the page ----------------------------------------------------------------------------------------------------


@pytest.fixture
def client(fx):
    write_demo_scans(fx)
    _save(fx, A, _row("Fat Mass", "40", "lb", "2025-01-01", method="</script><script>alert(1)</script>"), _row("Fat Mass", "41", "lb", "2025-02-01", method=None))
    run_rebuild(fx.ctx, fx.cfg)
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def test_the_trends_page_lists_each_measure_with_its_method(client):
    html = client.get("/trends?profile=pa").text
    section = html[html.index('id="body-scans"'):html.index('id="follow-ups"')]
    text = " ".join(unescape(re.sub(r"<[^>]+>", " ", section)).split())
    for words in ("Body fat %", "Bone mineral density", "T-score", "Visceral fat mass", "Resting metabolic rate", "Synthetic DXA scanner", "Bod Pod",
                  "never joined", "not printed", "Android/Gynoid Ratio", "no chart for this name"):
        assert words in text
    assert "<script" not in section and "+ 8 measured" in html
    for word in ("osteop", "normal", "abnormal", "healthy", "obese"):
        assert word not in text.casefold()


def test_a_scan_chart_opens_under_a_strict_policy_and_names_the_method_on_each_point(client):
    html = client.get("/trends?profile=pa").text
    hrefs = sorted(set(re.findall(r'href="(/trends/pa/scan/[^"]+)"', html)))
    assert len(hrefs) >= 9
    for href in hrefs:
        r = client.get(href)
        assert r.status_code == 200 and re.fullmatch(r"/trends/pa/scan/" + address.PATTERN + r"\.html", href)
    r = next(r for h in hrefs if "alert(1)" in (r := client.get(h)).text)
    csp = r.headers["content-security-policy"]
    inline, = re.findall(r"<script(?! src)[^>]*>(.*?)</script>", r.text, re.S)
    assert "'unsafe-inline'" not in csp.split("style-src")[0]
    assert "sha256-" + base64.b64encode(hashlib.sha256(inline.encode()).digest()).decode() in csp
    assert "alert(1)</script>" not in r.text
    assert "Synthetic DXA scanner" in inline and "method not printed" in inline


@pytest.mark.parametrize("path", ["/trends/pa/scan/nope.html", at("/trends/pa/scan/fat-mass-00000000.html"), at("/trends/zz/scan/fat-mass-00000000.html"), at("/trends/pa/scan/FAT-00000000.html")])
def test_an_unknown_scan_chart_is_not_found(client, path):
    assert client.get(path).status_code == 404


def test_a_scan_chart_belongs_to_its_person(client):
    href = re.search(r'href="(/trends/pa/scan/[^"]+)"', client.get("/trends?profile=pa").text).group(1)
    assert client.get(href.replace("/pa/", "/pb/")).status_code == 404
