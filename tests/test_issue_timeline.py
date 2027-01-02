"""The issue timeline chart (PLAN §6 M2b): severity, training load, records and the medication strip on one time axis."""

import json
import re
import shutil
import sqlite3
import subprocess
from datetime import timezone
from html import unescape
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from diagnoser import dates, events, home_readings, issue_timeline, issue_timeline_phone, issues, trends
from diagnoser.fixtures_tracking import ASK, IMAGING_DOC, ISSUE, SPOUSE_ISSUE, write_demo_tracking
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, SCRIPT_CSP, ServeState

PORT = 8772
ORIGIN = f"http://127.0.0.1:{PORT}"
TODAY = "2026-12-02"
URL = f"/trends/pa/issue/{ISSUE}.html"


@pytest.fixture(autouse=True)
def _utc_zone(monkeypatch):
    """The machine's zone is fixed, so no test depends on where it runs."""
    monkeypatch.setattr(dates, "LOCAL_ZONE", timezone.utc)


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


@pytest.fixture
def tfx(fx):
    write_demo_tracking(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _model(fx, profile="pa", issue_id=ISSUE, today=TODAY, cache=True):
    conn = trends.open_cache(fx.ctx.cache_db) if cache else None
    try:
        return issue_timeline.model(issues.load(fx.data_root, profile), conn, profile, issue_id, today, home_readings.load(fx.data_root, profile))
    finally:
        if conn is not None:
            conn.close()


def _add(fx, kind, ts, profile="pa", **fields):
    events.append(fx.data_root, profile, "desktop", events.new(kind, ts, **fields))


# ---- what it draws ------------------------------------------------------------------------


def test_the_window_starts_a_year_before_the_onset_and_ends_today(tfx):
    m = _model(tfx)
    assert (m["first"], m["last"]) == ("2025-08-01", TODAY)


def test_without_an_onset_the_window_starts_a_year_before_the_first_entry(tfx):
    _add(tfx, issues.REPORTED, "2028-02-29T10:00:00Z", issue_id="is-00000000000000a2", issue="Sore wrist")
    m = _model(tfx, issue_id="is-00000000000000a2", today="2028-03-05")
    assert (m["first"], m["last"]) == ("2027-02-28", "2028-03-05")


def test_a_closed_issue_ends_at_its_closing_or_a_later_check_in(tfx):
    _add(tfx, issues.CLOSED, "2026-11-25T10:00:00Z", issue_id=ISSUE)
    assert _model(tfx)["last"] == "2026-11-25"
    _add(tfx, issues.CHECKIN, "2026-11-27T10:00:00Z", issue_id=ISSUE, severity=3)
    assert _model(tfx)["last"] == "2026-11-27"
    _add(tfx, issues.REOPENED, "2026-11-28T10:00:00Z", issue_id=ISSUE)
    assert _model(tfx)["last"] == TODAY


def test_load_is_summed_per_week_and_a_week_without_any_has_no_bar(tfx):
    load = {w["iso_week"]: w["load"] for w in _model(tfx)["load"]}
    assert load["2026-W32"] == 130  # a run (70) and a ride (60)
    assert "2026-W38" not in load and len(load) == 15  # the week off


def test_activities_without_a_load_draw_no_zero_bar(tfx):
    conn = sqlite3.connect(tfx.ctx.cache_db)
    conn.execute("UPDATE garmin_activities SET training_load = NULL WHERE iso_week = '2026-W32'")
    conn.commit()
    conn.close()
    assert "2026-W32" not in {w["iso_week"] for w in _model(tfx)["load"]}


def test_labs_imaging_and_periods_come_from_the_window_only(tfx):
    m = _model(tfx)
    assert [(r["day"], r["doc_id"], r["n"]) for r in m["labs"]] == [("2026-09-02", IMAGING_DOC, 2)]
    assert [(r["day"], r["modality"], r["region"]) for r in m["imaging"]] == [("2026-09-02", "XR", "left zindle")]
    assert {p["name_entered"] for p in m["periods"]} == {"Ibuprofen", "Vitamin D3"}
    spouse = _model(tfx, "pb", SPOUSE_ISSUE)
    assert spouse["first"] < "2026-09-02" < spouse["last"]  # pa's study would fall in this window
    assert spouse["labs"] == spouse["imaging"] == spouse["load"] == spouse["periods"] == []  # nothing of pa's


def test_an_imaging_study_outside_the_window_is_left_out(tfx):
    conn = sqlite3.connect(tfx.ctx.cache_db)
    conn.execute("UPDATE documents SET doc_date = '2025-06-30' WHERE doc_id = ?", (IMAGING_DOC,))  # a day before the window
    conn.commit()
    conn.close()
    assert _model(tfx)["imaging"] == []


def test_a_medication_name_is_drawn_as_typed(tfx):
    m = _model(tfx)
    m["periods"] = [dict(p, name_entered="<b>Vitamin</b>") for p in m["periods"]]
    html = issue_timeline.chart_html(m)
    assert "&lt;b" in html


def _measured(fx, doc_id="d000000000000fe1"):
    """A document's own pulse, on the day of the demo's first typed blood pressures."""
    (fx.data_root / "verified" / "pa" / f"{doc_id}.json").write_text(json.dumps({
        "doc_id": doc_id, "source_kind": "digital", "doc_type": "visit_note", "doc_date": "2026-11-02", "pages": 1,
        "measurements": [{"page": 1, "kind": "vital_sign", "name": "Pulse", "value_raw": "61", "value_num": 61.0, "unit_raw": "bpm", "setting": "clinic"}]}),
        encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    return doc_id


def test_typed_home_readings_have_a_row_of_their_own(tfx):
    doc_id = _measured(tfx)
    m = _model(tfx)
    assert m["typed"][:2] == [{"day": "2026-11-02", "sign": "Blood pressure", "n": 2}, {"day": "2026-11-02", "sign": "Weight", "n": 1}]
    assert [(r["day"], r["doc_id"], r["n"]) for r in m["measured"]] == [("2026-11-02", doc_id, 1)]  # the document's stay apart
    html = issue_timeline.chart_html(m)
    assert issue_timeline.TYPED_ROW in html and issue_timeline.MEASURED_ROW in html and "Blood pressure: 2 readings you typed" in html
    assert "triangle-up-open" in html and "118" not in html and "171.2" not in html  # never a value
    assert _model(tfx, "pb", SPOUSE_ISSUE)["typed"] == []


def test_a_typed_reading_shows_and_goes_without_a_rebuild(tfx):
    before = _model(tfx)["typed"]
    _add(tfx, home_readings.LOGGED, "2026-11-28T18:00:00Z", sign="glucose", values=["5.4"], unit="mmol/L", taken_at="2026-11-28T07:30", context="Fasting")
    _add(tfx, home_readings.LOGGED, "2026-11-28T18:00:01Z", sign="weight", values=["70"], unit="kg", taken_at="2024-11-28T07:30")  # before the window
    _add(tfx, home_readings.LOGGED, "2026-11-28T18:00:02Z", sign="grip", values=["70"], unit="kg", taken_at="2026-11-28T07:30")  # another version's
    for cache in (True, False):
        m = _model(tfx, cache=cache)
        assert m["typed"] == [*before, {"day": "2026-11-28", "sign": "Blood glucose", "n": 1}] and m["typed_unread"] == 1
        assert "1 typed home reading(s) this version can't read" in unescape(issue_timeline.chart_html(m))
    assert "Blood glucose: 1 reading you typed" in _client(tfx).get(URL).text
    reading, = [r.id for r in home_readings.load(tfx.data_root, "pa").readings.values() if r.sign.key == "glucose"]
    _add(tfx, home_readings.REMOVED, "2026-11-28T18:05:00Z", reading_id=reading)
    assert _model(tfx)["typed"] == before and "Blood glucose" not in _client(tfx).get(URL).text


def test_a_duplicate_lab_row_is_not_counted(tfx):
    conn = sqlite3.connect(tfx.ctx.cache_db)
    ids = [r[0] for r in conn.execute("SELECT id FROM lab_results WHERE doc_id = ? ORDER BY id", (IMAGING_DOC,))]
    conn.execute("UPDATE lab_results SET duplicate_of = ? WHERE id = ?", ids)
    conn.commit()
    conn.close()
    assert [r["n"] for r in _model(tfx)["labs"]] == [1]


def test_the_chart_holds_each_panel_and_no_interpretation(tfx):
    html = issue_timeline.chart_html(_model(tfx))
    for text in ("severity of each check-in (0-10)", "training load per week (Garmin)", "medications (from the medication log)",
                 "lab results", "imaging", "check-in, no severity", "XR left zindle", "2 results", "severity 6 of 10", "as of the last rebuild"):
        assert text in html, text
    assert "No fracture" not in html and "flare" not in html.lower()
    trends.chart_csp(html)
    assert ".x4tick text" in html


def test_a_new_check_in_shows_before_the_next_rebuild(tfx):
    n = len(_model(tfx)["checkins"])
    _add(tfx, issues.CHECKIN, "2026-12-01T10:00:00Z", issue_id=ISSUE, severity=9)
    assert len(_model(tfx)["checkins"]) == n + 1 and "severity 9 of 10" in issue_timeline.chart_html(_model(tfx))


def test_without_a_cache_the_severity_still_draws(tfx):
    m = _model(tfx, cache=False)
    html = issue_timeline.chart_html(m)
    assert "severity 6 of 10" in html and "training load" not in html and "Update database on Setup" in html


def test_a_cache_from_before_the_garmin_tables_draws_the_rest(tfx):
    conn = sqlite3.connect(tfx.ctx.cache_db)
    conn.execute("DROP VIEW garmin_weekly")
    conn.commit()
    conn.close()
    m = _model(tfx)
    assert m["load"] == [] and m["labs"]


def test_a_check_in_with_an_unusable_time_is_left_out_of_the_axis(tfx):
    book = issues.load(tfx.data_root, "pa")
    book.checkins[0]["ts"] = "yesterday"
    m = issue_timeline.model(book, None, "pa", ISSUE, TODAY)
    assert len(m["checkins"]) == len(book.checkins) - 1
    issue_timeline.chart_html(m)


def test_an_issue_with_no_check_in_still_opens(tfx):
    html = issue_timeline.chart_html(_model(tfx, "pb", SPOUSE_ISSUE))
    assert "no check-in with a severity yet" in html


@pytest.mark.parametrize("title", ["</script><script>alert(1)</script>", '<a href="https://example.invalid/">x</a>'])
def test_a_hostile_title_stays_inert(tfx, title):
    _add(tfx, issues.UPDATED, "2026-12-01T10:00:00Z", issue_id=ISSUE, issue=title)
    html = issue_timeline.chart_html(_model(tfx))
    assert len(trends.script_hashes(html)) == 2 and title not in html
    assert "\\u0026lt;" in html or "&lt;" in html


# ---- a narrow window --------------------------------------------------------------


def _figures(html: str) -> tuple[list, list[dict]]:
    """The wide figure's traces, and the narrow figures, as the page holds them."""
    start = html.index("[", html.index("Plotly.newPlot("))
    wide, _ = json.JSONDecoder().raw_decode(html, start)
    tiers, _ = json.JSONDecoder().raw_decode(html, html.index("var tiers = ") + len("var tiers = "))
    return wide, [t["figure"] for t in tiers]


def test_a_narrow_window_names_each_row_above_it_and_keeps_the_data(tfx):
    name = "Magnesium glycinate extended release complex"
    m = _model(tfx)
    m["periods"] = [dict(p, name_entered=name) for p in m["periods"]]
    html = issue_timeline.chart_html(m)
    wide, narrow = _figures(html)
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in html
    assert len(trends.script_hashes(html)) == 2 and len(narrow) == len(issue_timeline_phone.TIERS)
    for fig in narrow:
        assert [t.get("x") for t in fig["data"]] == [t.get("x") for t in wide]  # the same points
        layout = fig["layout"]
        labels = [unescape(a["text"].replace("<br>", " ")) for a in layout["annotations"]]
        assert name in labels and issue_timeline.HISTORY_ROW in labels
        assert all(a["showticklabels"] is False for k, a in layout.items() if k.startswith("yaxis") and a.get("type") == "linear")
    phone = narrow[0]["layout"]
    assert all(len(line) <= issue_timeline_phone.TIERS[0]["title"] + 8 for line in phone["title"]["text"].split("<sup>")[0].split("<br>"))
    assert any(t.get("y", [""])[0] == issue_timeline.HISTORY_ROW for t in wide)  # the wide figure names rows beside the plot


def test_the_narrow_figures_part_neighbouring_markers_and_wrap_the_hover(tfx):
    for day in ("2026-10-01", "2026-10-02"):
        _add(tfx, issues.LABS_CHOSEN, f"{day}T09:00:00Z", issue_id=ISSUE, scope="every", per_test=8)
    html = issue_timeline.chart_html(_model(tfx))
    for tier, fig in zip(issue_timeline_phone.TIERS, _figures(html)[1], strict=True):
        chosen = next(t for t in fig["data"] if "a differential" in " ".join(t.get("text", [])))
        assert chosen["x"] == ["2026-10-01", "2026-10-02"] and chosen["y"][1] - chosen["y"][0] >= 11  # a marker's height
        lines = [line for t in fig["data"] for said in t.get("text", []) for line in unescape(said).split("<br>")]
        assert lines and max(map(len, lines)) <= tier["hover"]


def test_the_page_switches_layout_with_the_windows_width(tfx):
    html = issue_timeline.chart_html(_model(tfx))
    for said in ('"query": "(max-width: 500px)"', '"query": "(max-width: 1119px)"', "addEventListener('change', apply)",
                 "\napply();\n", "Plotly.newPlot(gd, next.data, next.layout"):
        assert said in html, said


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_script_draws_the_layout_for_each_width_it_is_turned_to(tfx, tmp_path):
    """The page's own script, run with a stand-in for the window and for Plotly: phone, on its side, desktop, phone."""
    html = issue_timeline.chart_html(_model(tfx))
    code = html[html.index("var gd = "):]
    code = code[:code.index("apply();", code.index("addEventListener")) + 8]
    stage = """
var width = 375, heard = [], drawn = [];
var chart = {data: ['wide'], layout: {height: 1}, style: {}};
var document = {getElementById: function () { return chart; }};
var window = {matchMedia: function (q) {
  return {matches: width <= Number(q.match(/[0-9]+/)[0]), addEventListener: function (kind, f) { heard.push(f); }};
}};
var Plotly = {newPlot: function (gd, data, layout) { drawn.push([data.length, layout.height, gd.style.height]); }};
"""
    turns = "\n[812, 1280, 375].forEach(function (w) { width = w; heard.forEach(function (f) { f(); }); });\nconsole.log(JSON.stringify(drawn));\n"
    path = tmp_path / "chart.js"
    path.write_text(stage + code + turns, encoding="utf-8")
    ran = subprocess.run(["node", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert ran.returncode == 0, ran.stderr
    phone, side = ([len(f["data"]), f["layout"]["height"], f'{f["layout"]["height"]:g}px'] for f in _figures(html)[1])
    assert json.loads(ran.stdout) == [phone, side, [1, 1, "1px"], phone]


def test_markers_on_neighbouring_days_take_their_own_lanes():
    assert issue_timeline_phone.lanes(["2026-10", "2026-10-02"], 19) == [0, 1]  # a month-only day still has a place
    assert issue_timeline_phone.lanes(["2026-10-02", "2026-10-01", "2026-10-01", "2026-12-20"], 19) == [2, 0, 1, 0]
    assert max(issue_timeline_phone.lanes([f"2026-10-{d:02}" for d in range(1, 10)], 19)) == 3  # never more than four


def test_a_hostile_name_stays_inert_in_the_narrow_figures(tfx):
    m = _model(tfx)
    m["periods"] = [dict(p, name_entered="</script><script>alert(1)</script> & <b>x</b>") for p in m["periods"]]
    html = issue_timeline.chart_html(m)
    assert len(trends.script_hashes(html)) == 2
    for fig in _figures(html)[1]:
        said = " ".join(a["text"] for a in fig["layout"]["annotations"])
        assert "<script>" not in said and "<b>" not in said and "&lt;b&gt;" in said


# ---- the route ----------------------------------------------------------------------------


def test_the_route_sends_its_own_policy(tfx):
    r = _client(tfx).get(URL)
    assert r.status_code == 200 and r.headers["content-security-policy"] == trends.chart_csp(r.text) != CSP
    assert r.headers["cache-control"] == "no-store" and "Left zindle pain" in r.text


@pytest.mark.parametrize("path", [f"/trends/pb/issue/{ISSUE}.html", "/trends/pa/issue/is-ffffffffffffffff.html", f"/trends/PA/issue/{ISSUE}.html",
                                  "/trends/pa/issue/..%2Fx.html"])
def test_another_profiles_or_an_unknown_issue_is_404(tfx, path):
    r = _client(tfx).get(path)
    assert r.status_code == 404 and r.headers["content-security-policy"] == CSP


def test_the_chart_follows_the_appearance_pick(tfx):
    from diagnoser.serve.page_base import THEME_COOKIE

    c = _client(tfx)
    c.cookies.set(THEME_COOKIE, "light")
    r = c.get(URL)
    assert r.status_code == 200 and '<meta name="color-scheme" content="light">' in r.text
    assert "prefers-color-scheme" not in r.text and "#111214" not in r.text  # no dark set, even when Windows is dark


def test_a_chart_that_fails_its_script_check_is_refused(tfx, monkeypatch):
    monkeypatch.setattr(issue_timeline, "chart_html", lambda m, theme="", text="": "<html><script>alert(1)</script></html>")
    r = _client(tfx).get(URL)
    assert r.status_code == 422 and "alert(1)" not in r.text and r.headers["content-security-policy"] == CSP


def test_the_issues_page_links_each_chart_and_stays_script_free(tfx):
    _add(tfx, issues.CLOSED, "2026-11-25T10:00:00Z", issue_id=SPOUSE_ISSUE, profile="pb")
    r = _client(tfx).get("/issues")
    scripts = re.findall(r"<script\b[^>]*>.*?</script>", r.text, re.I | re.S)
    assert f'href="{URL}"' in r.text and len(scripts) == 1 and 'src="/static/enhance.js"' in scripts[0] and r.headers["content-security-policy"] == SCRIPT_CSP
    assert f'href="/trends/pb/issue/{SPOUSE_ISSUE}.html"' in _client(tfx).get("/issues?profile=pb").text


def test_timeline_uses_local_date_when_different_from_utc(tfx):
    c = {"profile": "pa", "issue_id": ISSUE, "ts": "2026-03-02T03:30:00Z", "local_date": "2026-03-01",
         "severity_0_10": 5, "stiffness_min": None}
    assert issue_timeline._at(c) == "2026-03-01"
    first, last = issue_timeline.window({"onset": None, "status": "active"}, [c], [], "2026-03-02")
    assert (first, last) == ("2025-03-01", "2026-03-02")


def test_an_evening_in_new_york_keeps_its_day_for_check_ins_and_saves(tfx, monkeypatch):
    monkeypatch.setattr(dates, "LOCAL_ZONE", ZoneInfo("America/New_York"))
    base = {"profile": "pa", "issue_id": ISSUE, "stiffness_min": None}
    afternoon = base | {"ts": "2026-03-01T19:00:00Z", "local_date": "2026-03-01", "severity_0_10": 4}  # 14:00 local
    evening = base | {"ts": "2026-03-02T01:30:00Z", "local_date": "2026-03-01", "severity_0_10": 6}  # 20:30 local
    assert issue_timeline._at(afternoon) == issue_timeline._at(evening) == "2026-03-01"
    assert issue_timeline._when("2026-03-02T01:30:00Z") == "2026-03-01"  # an answers save at the same moment
    assert issue_timeline._when("2026-03-02T06:00:00Z") == "2026-03-02"
    assert issue_timeline._when("2026-03-02") == "2026-03-02"
    # an evening close stays on its local day in the window
    history = [{"change": "closed", "ts": "2026-03-02T01:30:00Z"}]
    issue = {"onset": None, "status": "closed"}
    assert issue_timeline.window(issue, [afternoon], history, "2026-06-01")[1] == "2026-03-01"


def test_saves_and_unrated_check_ins_of_one_day_share_one_point_with_every_hover_and_the_time(tfx, monkeypatch):
    monkeypatch.setattr(dates, "LOCAL_ZONE", ZoneInfo("America/New_York"))
    assert issue_timeline._clock("2026-03-02T01:30:00Z") == "20:30 · " and issue_timeline._clock("2026-03-02") == ""
    points = issue_timeline._by_day([("2026-03-02", "b"), ("2026-03-01", "a1"), ("2026-03-01", "a2")])
    assert points == [("2026-03-01", "a1<br><br>a2"), ("2026-03-02", "b")]
    m = _model(tfx)
    save = {"ts": "2026-03-02T01:30:00Z", "answers": m["answers"][0]["answers"][:1]}
    later = {"ts": "2026-03-02T03:00:00Z", "answers": m["answers"][0]["answers"][1:2]}
    m["answers"] = [save, later]
    html = issue_timeline.chart_html(m)
    assert "20:30" in html and "22:00" in html and html.split("var tiers = ")[0].count("1 history answer") == 2  # one point, both hovers, in the wide figure


# ---- history answers ----------------------------------------------------------------------


def test_history_answers_are_one_marker_per_save_in_the_pages_order(tfx):
    [save] = _model(tfx)["answers"]
    assert save["ts"] == "2026-08-10T16:05:00Z"
    assert [(a["label"], a["answer"]) for a in save["answers"]] == [
        ("laterality", "left"), ("mode of onset", "gradually, over weeks or longer"), ("nocturnal symptoms", "no"),
        ("start-up pain", "yes"), ("change in load", "yes")]
    html = issue_timeline.chart_html(_model(tfx))
    for text in ("history answers", "5 history answers", "nocturnal symptoms: no", "change in load: yes (more hill repeats)"):
        assert text in html, text


def test_a_changed_answer_moves_to_its_save_and_not_sure_is_listed(tfx):
    _add(tfx, issues.ANSWERED, "2026-11-01T09:00:00Z", issue_id=ISSUE,
         answers={"night": {"question": "Does it wake you at night?", "answer": "not sure"}})
    first, second = _model(tfx)["answers"]
    assert "night" not in {a["key"] for a in first["answers"]} and len(first["answers"]) == 4
    assert [(a["key"], a["answer"]) for a in second["answers"]] == [("night", "not sure")]
    assert "nocturnal symptoms: not sure" in issue_timeline.chart_html(_model(tfx))


def test_clarifying_answers_and_another_systems_questions_are_left_out(tfx):
    _add(tfx, issues.ANSWERED, "2026-11-21T09:00:00Z", issue_id=ISSUE, answers={
        f"{ASK}/1": {"answer": "both"},  # an agent's clarifying question
        "skin_itch": {"question": "Is it itchy?", "answer": "yes"},  # a question the joint system doesn't ask
    })
    book = issues.load(tfx.data_root, "pa")
    assert {f"{ASK}/1", "skin_itch"} <= set(book.answers[("pa", ISSUE)])  # both were taken, then left off the chart
    assert len(_model(tfx)["answers"]) == 1


def test_a_hostile_detail_stays_inert(tfx):
    hostile = '<a href="https://example.invalid/">x</a>'
    _add(tfx, issues.ANSWERED, "2026-11-01T09:00:00Z", issue_id=ISSUE,
         answers={"spread": {"question": "Does it spread?", "answer": "yes", "detail": hostile}})
    html = issue_timeline.chart_html(_model(tfx))
    assert hostile not in html and len(trends.script_hashes(html)) == 2


# ---- the labs a differential sees ----------------------------------------------------------


def test_lab_choices_are_one_marker_per_day_with_each_choice(tfx):
    assert _model(tfx)["labs_chosen"] == [] and issue_timeline.LABS_CHOSEN_ROW not in issue_timeline.chart_html(_model(tfx))
    _add(tfx, issues.LABS_CHOSEN, "2026-11-01T09:00:00Z", issue_id=ISSUE, scope="picked", per_test=3, tests=["zindle"])
    _add(tfx, issues.LABS_CHOSEN, "2026-11-01T10:30:00Z", issue_id=ISSUE, scope="every", per_test=8)
    _add(tfx, issues.LABS_CHOSEN, "2026-12-20T09:00:00Z", issue_id=ISSUE, scope="every", per_test=9)  # past the chart's last day
    m = _model(tfx, cache=False)
    assert [h["labs"]["per_test"] for h in m["labs_chosen"]] == [3, 8]
    html = issue_timeline.chart_html(m)
    assert issue_timeline.LABS_CHOSEN_ROW in html and "newest 9 results" not in html
    for said in ("09:00", "a differential sees 1 test you picked, the newest 3 results of each", "10:30",
                 "a differential sees every test, the newest 8 results of each"):
        assert said in html, said
