"""The brief's list of medicines stopped in the last six months (`brief._stopped`)."""

import json
import sqlite3

import pytest
from test_brief import NEEDS_EDGE, TODAY, _assemble, _ev, _later_tables, _stuff

from diagnoser import brief, regimen
from diagnoser.rebuild import run_rebuild


def _item(fx, n, name, start="2025-01-10", stop=None, precision="day", start_precision="day", **stopped):
    item = f"it-{n + 0x5000:016x}"
    _ev(fx, regimen.ADDED, f"2026-01-01T{n:02}:00:00Z", item_id=item, name=name, item_kind="rx")
    _ev(fx, regimen.STARTED, f"2026-01-01T{n:02}:01:00Z", item_id=item, date=start, precision=start_precision, dose_amount=10, dose_unit="mg",
        frequency={"per_day": 1})
    if stop or precision == "unknown":
        _ev(fx, regimen.STOPPED, f"2026-01-01T{n:02}:02:00Z", item_id=item, date=stop, precision=precision, **stopped)
    return item


def _stopped(fx):
    run_rebuild(fx.ctx, fx.cfg)
    b = _assemble(fx)
    return b, {r["name"]: r for r in b["sections"]["medications"]["stopped"]["rows"]}


def test_the_last_six_months_stops_are_listed_apart_with_the_date_as_known(fx):
    _item(fx, 1, "Aaa current")
    _item(fx, 2, "Bbb to the day", stop="2026-10-05", stop_reason="no longer needed")
    _item(fx, 3, "Ccc to the month", stop="2026-05", precision="month")  # its last days fall in them
    _item(fx, 4, "Ddd to the year", stop="2026", precision="year")
    _item(fx, 5, "Eee too long ago", stop="2026-05-29")
    _item(fx, 6, "Fff on the edge", stop="2026-05-30")
    b, rows = _stopped(fx)
    assert [r["name"] for r in b["sections"]["medications"]["rows"]] == ["Aaa current"]
    assert list(rows) == ["Ddd to the year", "Bbb to the day", "Ccc to the month", "Fff on the edge"]
    html = brief.render_html(b)
    at = html.index("<h3>Stopped in the last 6 months, no longer taken</h3>")
    assert html.index("Aaa current") < at < html.index("Bbb to the day")
    for said in ("2026-10-05</td>", "2026-05, day not known</td>", "2026, month not known</td>", "no longer needed</td>"):
        assert said in html[at:]
    assert rows["Ccc to the month"]["reason"] is None  # none made up


def test_a_side_effect_is_the_reason_only_where_the_log_says_so(fx):
    _item(fx, 1, "Aaa", stop="2026-10-05", side_effect=True)
    _, rows = _stopped(fx)
    assert rows["Aaa"]["reason"] == "side effect"


def test_one_started_again_is_current_only_even_under_another_entry(fx):
    item = _item(fx, 1, "Aaa again", stop="2026-09-01")
    _ev(fx, regimen.STARTED, "2026-01-02T09:00:00Z", item_id=item, date="2026-10-01", precision="day")
    _item(fx, 2, "Bbb twice", stop="2026-09-01")
    _item(fx, 3, "bbb  Twice", start="2026-10-01")
    b, rows = _stopped(fx)
    assert rows == {} and "Stopped in the last" not in brief.render_html(b)
    assert len(b["sections"]["medications"]["rows"]) == 2


def test_one_current_under_another_name_is_matched_by_its_ingredients_codes(fx):
    def item(n, name, coded, **more):
        ident = _item(fx, n, name, **more)
        run_rebuild(fx.ctx, fx.cfg)
        codes[ident] = json.dumps([{"name": c, "rxcui": c if c.isdigit() else None} for c in coded])

    codes: dict[str, str] = {}
    item(1, "Aaa 10 mg tablet", ["101"], stop="2026-10-01")
    item(2, "Aaa", ["101"], start="2026-10-01")
    item(3, "Bbb combined", ["102", "103"], stop="2026-10-01")  # one ingredient more: not the same medicine
    item(4, "Bbb", ["102"], start="2026-10-01")
    item(5, "Ccc 10 mg tablet", ["ccc hydrochloride"], stop="2026-10-01")  # no code, so nobody can be sure
    item(6, "Ccc", ["104"], start="2026-10-01")
    with sqlite3.connect(fx.ctx.cache_db) as conn:
        for ident, coded in codes.items():
            conn.execute("UPDATE regimen_items SET rxcui_ingredients = ?, form_route = ? WHERE item_id = ?", (coded, "oral", ident))
    conn.close()
    stopped = _assemble(fx)["sections"]["medications"]["stopped"]["rows"]
    assert sorted(r["name"] for r in stopped) == ["Bbb combined", "Ccc 10 mg tablet"]


def test_no_allergy_is_cut_while_a_stopped_medicine_is_listed():
    for caps in (brief.LIMITS | extra for _, extra in brief.FITS):
        assert caps["allergies"] == brief.LIMITS["allergies"] or caps["stopped"] == 0


def test_one_never_taken_is_left_out(fx):
    _ev(fx, regimen.ADDED, "2026-01-01T09:00:00Z", item_id="it-00000000000000d1", name="Aaa never", item_kind="rx")
    item = "it-00000000000000d2"  # stopped on the very day it was to begin
    _ev(fx, regimen.ADDED, "2026-01-01T10:00:00Z", item_id=item, name="Bbb planned", item_kind="rx")
    _ev(fx, regimen.STARTED, "2026-01-01T10:01:00Z", item_id=item, date="2026-11-01", precision="day")
    _ev(fx, regimen.PLANNED, "2026-01-01T10:02:00Z", item_id=item, ranges=[{"from": "2026-11-01", "to": "2026-11-20"}])
    _ev(fx, regimen.STOPPED, "2026-01-01T10:03:00Z", item_id=item, date="2026-11-01", precision="day")
    assert _stopped(fx)[1] == {}


def test_a_gap_between_planned_ranges_isnt_a_stop_and_the_last_ones_end_is(fx):
    for n, ranges in ((1, [("2026-10-01", "2026-10-10"), ("2027-01-01", "2027-01-10")]), (2, [("2026-10-01", "2026-10-10")])):
        item = _item(fx, n, f"Course {n}", start="2026-10-01")
        _ev(fx, regimen.PLANNED, f"2026-01-01T{n:02}:30:00Z", item_id=item, ranges=[{"from": a, "to": b} for a, b in ranges])
    b, rows = _stopped(fx)
    assert list(rows) == ["Course 2"]
    assert "after 2026-10-10, its last planned day" in brief.render_html(b)


def test_a_stop_with_no_date_counts_only_when_started_in_those_months(fx):
    _item(fx, 1, "Aaa recent", start="2026-09-01", precision="unknown")
    _item(fx, 2, "Bbb old", start="2020-09-01", precision="unknown")
    b, rows = _stopped(fx)
    assert list(rows) == ["Aaa recent"] and "date not known</td>" in brief.render_html(b)


def test_leaving_the_medications_out_takes_the_stopped_ones_too(fx):
    _item(fx, 1, "Aaa gone", stop="2026-10-05")
    run_rebuild(fx.ctx, fx.cfg)
    b = brief.current(fx.data_root, fx.ctx.cache_db, "pa", TODAY, hidden=("medications",))
    assert "Aaa gone" not in json.dumps(b) and "Aaa gone" not in brief.render_html(b)


@NEEDS_EDGE
@pytest.mark.slow
def test_a_full_brief_with_stopped_medicines_stays_one_page_with_edge(fx):
    from diagnoser.fixtures import write_demo_history

    write_demo_history(fx)
    _stuff(fx)
    for n in range(1, 9):
        _item(fx, n, f"Stopped synthetic medicine number {n}", stop=f"2026-10-{n:02}", stop_reason="a reason long enough to wrap in its narrow column")
    run_rebuild(fx.ctx, fx.cfg)
    _later_tables(fx, n=8)
    _path, n = brief.render(fx.cfg, fx.ctx.cache_db, "pa", TODAY)
    assert n["brief_pages"] == 1 and n["stopped"] == 8


@pytest.mark.parametrize(("stopped", "current", "listed"), [
    ("cream", "Cream", False), ("cream", "oral", True), ("cream", None, True), (None, "cream", True), (None, None, True)])
def test_a_form_nobody_gave_leaves_it_unsure_so_the_stop_is_listed(fx, stopped, current, listed):
    items = {_item(fx, 1, "Aaa cream", stop="2026-10-01"): stopped, _item(fx, 2, "Aaa", start="2026-01-01"): current}
    run_rebuild(fx.ctx, fx.cfg)
    with sqlite3.connect(fx.ctx.cache_db) as conn:
        for ident, form in items.items():
            conn.execute("UPDATE regimen_items SET rxcui_ingredients = ?, form_route = ? WHERE item_id = ?", (json.dumps([{"name": "aaa", "rxcui": "101"}]), form, ident))
    conn.close()
    assert bool(_assemble(fx)["sections"]["medications"]["stopped"]["rows"]) is listed
