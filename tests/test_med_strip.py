"""The medication strip under each lab chart (run 2, item 14): the profile's periods as bars by date."""

import sqlite3

import pytest
from addresses import at
from fastapi.testclient import TestClient

from diagnoser import events, regimen, trends
from diagnoser.fixtures import write_demo_history
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8767
ORIGIN = f"http://127.0.0.1:{PORT}"
A1C = "4548-4"
STATIN, VITD, OLD = "it-00000000000000a1", "it-00000000000000b2", "it-00000000000000d4"


def _ev(fx, kind, ts, profile="pa", **fields):
    events.append(fx.data_root, profile, "desktop", events.new(kind, ts, **fields))


@pytest.fixture
def sfx(fx):
    """The demo history for `pa` (results 2023-03 to 2025-03), a statin changed once and stopped, vitamin D since 2019,
    and a course that ended before the first result."""
    write_demo_history(fx)
    _ev(fx, regimen.ADDED, "2026-01-01T09:00:00Z", item_id=STATIN, name="Atorvastatin", item_kind="rx", ingredients=["atorvastatin"])
    _ev(fx, regimen.STARTED, "2026-01-01T09:01:00Z", item_id=STATIN, date="2024-01-10", precision="day", dose_amount=10, dose_unit="mg")
    _ev(fx, regimen.CHANGED, "2026-01-01T09:02:00Z", item_id=STATIN, date="2024-06-01", precision="day", dose_amount=20, dose_unit="mg")
    _ev(fx, regimen.STOPPED, "2026-01-01T09:03:00Z", item_id=STATIN, date="2024-09", precision="month")
    _ev(fx, regimen.ADDED, "2026-01-01T09:04:00Z", item_id=VITD, name="Vitamin D3", item_kind="supplement", ingredients=["cholecalciferol"])
    _ev(fx, regimen.STARTED, "2026-01-01T09:05:00Z", item_id=VITD, date="2019", precision="year", dose_amount=1000, dose_unit="IU")
    _ev(fx, regimen.ADDED, "2026-01-01T09:06:00Z", item_id=OLD, name="Old course", item_kind="rx")
    _ev(fx, regimen.STARTED, "2026-01-01T09:07:00Z", item_id=OLD, date="2020-01-01", precision="day")
    _ev(fx, regimen.STOPPED, "2026-01-01T09:08:00Z", item_id=OLD, date="2020-02-01", precision="day")
    run_rebuild(fx.ctx, fx.cfg)
    return fx


@pytest.fixture
def conn(sfx):
    c = trends.open_cache(sfx.ctx.cache_db)
    yield c
    c.close()


def _chart(conn, **kw):
    rows = trends.series(conn, "pa", A1C)
    days = [r["day"] for r in rows]
    return trends.chart_html(A1C, rows, trends.med_periods(conn, "pa", min(days), max(days)), **kw)


def test_only_periods_that_may_touch_the_charts_days_are_drawn(conn):
    periods = trends.med_periods(conn, "pa", "2023-03-10", "2025-03-14")
    assert sorted((p["name_entered"], p["dose_amount"]) for p in periods) == [
        ("Atorvastatin", 10.0), ("Atorvastatin", 20.0), ("Vitamin D3", 1000.0)]
    assert trends.med_periods(conn, "pb", "2023-03-10", "2025-03-14") == []


def test_the_chart_has_a_strip_with_a_bar_per_period(conn):
    html = _chart(conn)
    assert "medications (from the medication log)" in html
    assert "Atorvastatin 10 mg" in html and "Atorvastatin 20 mg" in html and "Vitamin D3 1000 IU" in html
    assert "Old course" not in html
    assert "from 2019 to now (still taken)" in html and "from 2024-06-01 to 2024-09" in html
    from diagnoser import signals

    assert signals.TABLE == () and trends._BAR_SIGNAL not in html  # the owner's table is empty: nothing highlighted
    assert ".x2tick text" in html and ".y2tick text" in html  # the strip's axes turn dark with the chart
    trends.chart_csp(html)  # still only its own scripts


def test_without_periods_the_chart_is_as_before(conn):
    html = trends.chart_html(A1C, trends.series(conn, "pa", A1C))
    assert "medications" not in html and "collection day" in html


def test_a_signal_entry_highlights_its_ingredient(conn, monkeypatch):
    from diagnoser import signals

    monkeypatch.setattr(signals, "TABLE", (signals.Signal("sig-1", frozenset({"Atorvastatin"}), "raises A1c", "synthetic", loincs=frozenset({A1C})),))
    assert trends._BAR_SIGNAL in _chart(conn)


def _period(start, s_prec, stop=None, e_prec=None):
    return {"start_bounds": regimen.bounds(start, s_prec), "stop_bounds": regimen.bounds(stop, e_prec) if e_prec else None}


@pytest.mark.parametrize("period, spans", [
    (_period("2024-01-10", "day", "2024-06-01", "day"), [("2024-01-10", "2024-06-01", True)]),
    (_period("2024-06-01", "day", "2024-09", "month"), [("2024-06-01", "2024-09-01", True), ("2024-09-01", "2024-09-30", False)]),
    (_period("2019", "year"), [("2024-01-01", "2024-12-31", True)]),  # began before the chart, still taken
    (_period("2024", "year"), [("2024-01-01", "2024-12-31", False)]),
    (_period("2024-02-03", "day", "2024-02-03", "day"), [("2024-02-03", "2024-02-03", True)]),  # given once
    (_period("2023-06-01", "day", "2023-12-01", "day"), []),  # ended before the chart
    (_period(None, "unknown", "2024-03-01", "day"), [("2024-01-01", "2024-03-01", False)]),
    (_period("2024-05", "month", "2024-05", "month"), [("2024-05-01", "2024-05-31", False)]),  # one span, not two
    (_period("2023-06-01", "day", "2024-01-01", "day"), [("2024-01-01", "2024-01-01", True)]),  # ends on the chart's first day
    (_period("2024-03-01", "day", None, "unknown"), [("2024-03-01", "2024-12-31", False)]),  # stopped, date unknown
])
def test_uncertain_dates_draw_a_dotted_span(period, spans):
    assert trends._strip_segments(period, "2024-01-01", "2024-12-31") == spans


def test_a_cache_from_before_the_medication_log_draws_no_strip(sfx):
    db = sqlite3.connect(sfx.ctx.cache_db)
    db.execute("DROP TABLE regimen_periods")
    db.commit()
    db.close()
    c = trends.open_cache(sfx.ctx.cache_db)
    try:
        assert trends.med_periods(c, "pa", "2023-01-01", "2025-12-31") == []
    finally:
        c.close()


def test_the_chart_route_draws_the_strip_under_its_own_policy(sfx):
    c = TestClient(create_app(ServeState(ctx=sfx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    r = c.get(at(f"/trends/pa/{A1C}.html"))
    assert r.status_code == 200 and "Atorvastatin 20 mg" in r.text
    assert r.headers["content-security-policy"] == trends.chart_csp(r.text)
