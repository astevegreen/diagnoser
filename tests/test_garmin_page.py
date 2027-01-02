"""The Garmin page and its chart (PLAN §6 M2b): weekly volume, distance and pace, HRV and load."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from diagnoser import garmin_page, trends
from diagnoser.dates import day_words
from diagnoser.fixtures_tracking import write_demo_tracking
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, ServeState

PORT = 8772
ORIGIN = f"http://127.0.0.1:{PORT}"
CHART = "/trends/pa/garmin/weekly.html"


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


@pytest.fixture
def gfx(fx):
    write_demo_tracking(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _sql(fx, *statements):
    conn = sqlite3.connect(fx.ctx.cache_db)
    for s in statements:
        conn.execute(s)
    conn.commit()
    conn.close()


def _read(fx, fn, *args):
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        return fn(conn, *args)
    finally:
        conn.close()


# ---- the tables ---------------------------------------------------------------------------


def test_the_weeks_are_newest_first_with_a_row_per_type(gfx):
    m = _read(gfx, garmin_page.page_model, "pa")
    assert [(a["iso_week"], a["type"]) for a in m["activities"][:3]] == [("2026-W47", "cycling"), ("2026-W47", "running"), ("2026-W46", "cycling")]
    first = next(a for a in m["activities"] if (a["iso_week"], a["type"]) == ("2026-W32", "running"))
    assert (first["activities"], first["time"], first["km"], first["pace"], first["training_load"]) == (1, "0:40", 7.0, "5:43", 70)
    assert "2026-W38" not in {a["iso_week"] for a in m["activities"]}  # the week off is absent, not zero
    assert not m["more"]


def test_hrv_is_the_mean_of_its_nights_and_load_the_weeks_last_day(gfx):
    _sql(gfx, "DELETE FROM biometrics_daily WHERE date > '2026-08-05' AND metric = 'hrv_overnight'",
         "DELETE FROM biometrics_daily WHERE date = '2026-08-09' AND metric = 'training_load_acute'")
    week = _read(gfx, garmin_page.page_model, "pa")["wellness"][-1]
    assert (week["iso_week"], week["nights"], week["hrv"]) == ("2026-W32", 3, 45.0)  # 44, 45, 46
    assert (week["acute"], week["chronic"]) == (305, 310)  # Saturday's acute, Sunday's having none
    other = _read(gfx, garmin_page.page_model, "pa")["wellness"][0]
    assert other["hrv"] is None and other["nights"] == 0


def test_only_garmins_rows_count(gfx):
    _sql(gfx, "INSERT INTO biometrics_daily SELECT profile_id, date, 'other', metric, 999, unit, source_file FROM biometrics_daily")
    assert _read(gfx, garmin_page.page_model, "pa")["wellness"][0]["hrv"] < 100


def test_the_tables_stop_at_the_latest_weeks(gfx, monkeypatch):
    monkeypatch.setattr(garmin_page, "WEEKS_SHOWN", 3)
    m = _read(gfx, garmin_page.page_model, "pa")
    assert {a["iso_week"] for a in m["activities"]} == {"2026-W47", "2026-W46", "2026-W45"} and len(m["wellness"]) == 3 and m["more"]
    assert "latest 3 weeks" in _client(gfx).get("/garmin").text


def test_missing_values_are_dashes_not_zeros(gfx):
    _sql(gfx, "UPDATE garmin_activities SET duration_s = NULL, distance_m = NULL, training_load = NULL, pace_s_per_km = NULL",
         "DELETE FROM biometrics_daily")
    a = _read(gfx, garmin_page.page_model, "pa")["activities"][0]
    assert (a["time"], a["km"], a["pace"], a["training_load"]) == (None, None, None, None)
    text = _client(gfx).get("/garmin").text
    assert "<td>–</td>" in text and "No HRV or load" in text
    assert "Open the chart" not in text  # it would have nothing to draw
    assert _client(gfx).get("/trends/pa/garmin/weekly.html").status_code == 404


def test_the_pace_line_stops_at_a_week_off(gfx):
    rows = [w for w in _read(gfx, garmin_page.weekly, "pa") if w["activity_type"] == "running"]
    weeks = [w and w["iso_week"] for w in garmin_page._paced(rows)]
    assert weeks.count(None) == 1 and weeks[weeks.index(None) - 1:][:3] == ["2026-W37", None, "2026-W39"]


@pytest.mark.parametrize("seconds, text", [(None, None), (0, "0:00"), (3599, "1:00"), (5400, "1:30"), (360000, "100:00")])
def test_clock(seconds, text):
    assert garmin_page.clock(seconds) == text


@pytest.mark.parametrize("seconds, text", [(None, None), (299.6, "5:00"), (330.4, "5:30")])
def test_pace_text(seconds, text):
    assert garmin_page.pace_text(seconds) == text


# ---- the chart ----------------------------------------------------------------------------


def test_the_chart_has_each_panel(gfx):
    html = _read(gfx, garmin_page.chart_html, "pa")
    for text in ("time per week (hours)", "distance per week (km)", "pace per week (minutes per km)", "training load per week (Garmin)",
                 "overnight HRV (ms)", "acute and chronic load (Garmin)", "running 5:43 per km", "as of the last rebuild"):
        assert text in html, text
    trends.chart_csp(html)
    assert ".x6tick text" in html and ".y6tick text" in html  # every panel turns dark


def test_the_top_three_types_by_time_keep_a_colour_and_ties_go_by_name():
    rows = [{"activity_type": t, "duration_s": s} for t, s in (("yoga", 10), ("b", 50), ("a", 50), ("run", 90), ("swim", None))]
    assert list(garmin_page.colours(rows)) == ["run", "a", "b"]


def test_the_remaining_types_are_drawn_together_without_a_pace(gfx):
    _sql(gfx, "UPDATE garmin_activities SET activity_type = 'walking' WHERE iso_week = '2026-W32' AND activity_type = 'running'",
         "UPDATE garmin_activities SET activity_type = 'lap_swimming' WHERE iso_week = '2026-W33' AND activity_type = 'running'")
    html = _read(gfx, garmin_page.chart_html, "pa")
    assert "other types 0.7 h" in html and "lap swimming 0.7 h" in html  # the 40-minute walk is the fourth type
    assert "walking 5:43 per km" not in html


def test_a_line_breaks_at_a_missing_day():
    assert garmin_page._with_gaps({"2026-08-01": 1.0, "2026-08-02": 2.0, "2026-08-05": 3.0}) == (
        ["2026-08-01", "2026-08-02", "2026-08-03", "2026-08-05"], [1.0, 2.0, None, 3.0])


# ---- the routes ---------------------------------------------------------------------------


def test_the_page_is_script_free_and_links_the_chart(gfx):
    c = _client(gfx)
    r = c.get("/garmin")
    assert r.status_code == 200 and r.headers["content-security-policy"] == CSP and "<script" not in r.text
    assert f'href="{CHART}"' in r.text and "2026-W47" in r.text
    home = c.get("/").text
    assert 'href="/garmin"' in home or 'href="/garmin?' in home


def test_the_chart_sends_its_own_policy(gfx):
    r = _client(gfx).get(CHART)
    assert r.status_code == 200 and r.headers["content-security-policy"] == trends.chart_csp(r.text) != CSP


@pytest.mark.parametrize("path", [CHART, "/trends/pa/garmin/measured.html"])
def test_both_charts_follow_the_appearance_pick(gfx, path):
    from diagnoser.serve.page_base import THEME_COOKIE

    c = _client(gfx)
    assert '<meta name="color-scheme" content="light dark">' in c.get(path).text
    c.cookies.set(THEME_COOKIE, "dark")
    r = c.get(path)
    assert r.status_code == 200 and '<meta name="color-scheme" content="dark">' in r.text and "prefers-color-scheme" not in r.text
    assert ".x3tick text" in r.text  # the panels past the second take the dark text too


def test_another_profile_sees_none_of_it(gfx):
    c = _client(gfx)
    assert "No Garmin data for this profile" in c.get("/garmin?profile=pb").text
    for path in ("/trends/pb/garmin/weekly.html", "/trends/zz/garmin/weekly.html", "/trends/PA/garmin/weekly.html"):
        assert c.get(path).status_code == 404


def test_without_a_cache_or_with_an_older_one(fx, gfx):
    _sql(gfx, "DROP VIEW garmin_weekly", "DROP TABLE biometrics_daily")
    assert "No Garmin data for this profile" in _client(gfx).get("/garmin").text
    gfx.ctx.cache_db.unlink()
    c = _client(gfx)
    assert "Update database on Setup" in c.get("/garmin").text and c.get(CHART).status_code == 404


# ---- the other daily measurements ---------------------------------------------------------

MEASURED = "/trends/pa/garmin/measured.html"
DOT = "\\u00b7"  # "\u00b7" as Plotly writes it in the figure's JSON


def test_the_measured_chart_has_a_panel_per_mapped_metric(gfx):
    html = _read(gfx, garmin_page.measured_chart_html, "pa")
    for text in (f"resting heart rate (bpm) {DOT} demo-band", f"sleep (min) {DOT} demo-band", f"steps (count) {DOT} demo-band",
                 "as of the last rebuild"):
        assert text in html, text
    assert "overnight HRV" not in html and "acute load" not in html  # Garmin's own are on the other chart
    trends.chart_csp(html)
    assert ".x3tick text" in html and ".y3tick text" in html  # every panel turns dark


def test_a_metric_two_sources_hold_stays_out_until_one_is_picked(gfx):
    _sql(gfx, "INSERT INTO biometrics_daily SELECT profile_id, date, 'other-band', metric, value + 1, unit, source_file "
              "FROM biometrics_daily WHERE metric = 'steps'")
    html = _read(gfx, garmin_page.measured_chart_html, "pa")
    assert "steps (count)" not in html and "resting heart rate (bpm)" in html
    _sql(gfx, "INSERT INTO biometric_source_pick SELECT profile_id, 'steps', 'other-band' FROM profiles WHERE token = 'pa'")
    assert f"steps (count) {DOT} other-band" in _read(gfx, garmin_page.measured_chart_html, "pa")


def test_the_page_links_the_measured_chart_which_sends_its_own_policy(gfx):
    c = _client(gfx)
    page = c.get("/garmin")
    assert page.headers["content-security-policy"] == CSP and "<script" not in page.text
    assert f'href="{MEASURED}"' in page.text
    r = c.get(MEASURED)
    assert r.status_code == 200 and r.headers["content-security-policy"] == trends.chart_csp(r.text) != CSP
    assert "cdn" not in r.text.lower() and "https://" not in r.text.split("<body", 1)[0]  # the library comes from this page's own route


def test_without_measurements_there_is_no_chart_and_a_calm_note(gfx):
    _sql(gfx, "DELETE FROM biometrics_daily WHERE source != 'garmin'")
    assert _read(gfx, garmin_page.measured_chart_html, "pa") is None
    c = _client(gfx)
    page = c.get("/garmin")
    assert page.status_code == 200 and page.headers["content-security-policy"] == CSP
    assert MEASURED not in page.text and "None yet" in page.text
    assert c.get(MEASURED).status_code == 404


def test_the_measured_chart_is_for_this_profile_only(gfx):
    c = _client(gfx)
    assert MEASURED.replace("/pa/", "/pb/") not in c.get("/garmin?profile=pb").text
    for path in ("/trends/pb/garmin/measured.html", "/trends/zz/garmin/measured.html", "/trends/PA/garmin/measured.html"):
        assert c.get(path).status_code == 404


# ---- the other source beside the pick ------------------------------------------------------------

ODD = ("2026-09-09", "2026-10-14")  # the two days the second band reads half as much again


def _second_band(fx):
    """Steps from a second band, about 3 % above the first every day, but for the two odd days; the first is picked."""
    _sql(fx, "INSERT INTO biometrics_daily SELECT profile_id, date, 'other-band', metric, "
             "value * (1.03 + 0.002 * (CAST(julianday(date) AS INTEGER) % 3 - 1)), unit, source_file "
             "FROM biometrics_daily WHERE source = 'demo-band' AND metric = 'steps'",
         f"UPDATE biometrics_daily SET value = value * 1.5 WHERE source = 'other-band' AND date IN {ODD}",
         "INSERT INTO biometric_source_pick SELECT profile_id, 'steps', 'demo-band' FROM profiles WHERE token = 'pa'")


def test_an_odd_day_of_the_other_source_is_shown_beside_the_pick_in_its_week(gfx):
    _second_band(gfx)
    m = _read(gfx, garmin_page.page_model, "pa")["measured"]
    (a,) = m["agreement"]
    assert (a["metric"], a["pick"], a["source"], sorted(a["days"])) == ("steps", "demo-band", "other-band", list(ODD))
    assert 2 < a["limits"][0] < a["limits"][1] < 4  # the steady 3 % isn't flagged
    col = [c["metric"] for c in m["columns"]].index("steps")
    (d,) = next(r for r in m["rows"] if r["iso_week"] == "2026-W37")["beside"][col]
    assert (d["date"], d["source"]) == (ODD[0], "other-band") and d["other"] > 1.4 * d["value"]
    assert [(r["iso_week"], i) for r in m["rows"] for i, days in enumerate(r["beside"]) if days] == [("2026-W42", col), ("2026-W37", col)]
    page = _client(gfx).get("/garmin").text
    assert 'id="agreement"' in page and "steps, other-band beside demo-band: usual difference +" in page and "2 days outside it" in page
    assert f'<span class="hint nowrap">{day_words(ODD[0])}: ' in page and f'<span class="hint nowrap">{day_words(ODD[1])}: ' in page


def test_with_too_few_days_both_reported_the_page_says_so_and_shows_nothing_beside(gfx):
    _second_band(gfx)
    _sql(gfx, "DELETE FROM biometrics_daily WHERE source = 'other-band' AND date > '2026-08-14'")  # 11 days left: one wasn't worn
    page = _client(gfx).get("/garmin").text
    assert "there aren't yet enough days that both sources reported to judge (11 of 14), so nothing is shown beside it" in page
    assert 'class="hint nowrap"' not in page


def test_with_one_source_per_metric_there_is_nothing_to_show_beside(gfx):
    assert _read(gfx, garmin_page.page_model, "pa")["measured"]["agreement"] == []
    page = _client(gfx).get("/garmin").text
    assert 'id="agreement"' not in page and 'class="hint nowrap"' not in page


MARKUP = "<a href=x>band</a>"


def test_an_activity_type_with_markup_is_drawn_as_text(gfx):
    """Plotly reads a few tags (links, bold) in names and hover text; the weekly chart escapes them like the trend chart."""
    _sql(gfx, f"UPDATE garmin_activities SET activity_type = '{MARKUP}' WHERE activity_type = 'running'")
    html = _read(gfx, garmin_page.chart_html, "pa")
    assert MARKUP not in html and "\\u003ca href" not in html  # no tag reaches the figure JSON...
    assert "&lt;a href=x&gt;band" in html  # ...only its text (Plotly writes the slash as \\/)


def test_a_copied_source_reads_0_percent_unsigned_and_a_marked_up_one_is_escaped(gfx):
    _sql(gfx, "INSERT INTO biometrics_daily SELECT profile_id, date, 'copy-band', metric, value, unit, source_file "
              "FROM biometrics_daily WHERE source = 'demo-band' AND metric = 'steps'",
         "INSERT INTO biometric_source_pick SELECT profile_id, 'steps', 'demo-band' FROM profiles WHERE token = 'pa'")
    assert "usual difference 0.0 % to 0.0 %" in _client(gfx).get("/garmin").text
    _sql(gfx, f"UPDATE biometrics_daily SET source = '{MARKUP}' WHERE source = 'copy-band'",
         f"UPDATE biometrics_daily SET value = value * 1.5 WHERE source = '{MARKUP}' AND date IN {ODD}")
    page = _client(gfx).get("/garmin").text
    assert MARKUP not in page and "steps, &lt;a href=x&gt;band&lt;/a&gt; beside demo-band" in page


def test_a_source_or_metric_with_markup_is_drawn_as_text(gfx):
    _sql(gfx, f"UPDATE biometrics_daily SET source = '{MARKUP}' WHERE source = 'demo-band'")
    html = _read(gfx, garmin_page.measured_chart_html, "pa")
    assert MARKUP not in html and "\\u003ca href" not in html  # no tag reaches the figure JSON...
    assert "&lt;a href=x&gt;band" in html  # ...only its text (Plotly writes the slash as \\/)
