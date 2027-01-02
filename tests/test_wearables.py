"""The general wearable importer, the metric table and the preferred source per metric (PLAN §5.1, §6.3, M2c).

Every file here is synthetic: the header is shaped like Google Fit's Takeout daily summary, with a banner line
above it and columns the mapping doesn't name, but the values are invented.
"""

import json
import sqlite3
import tomllib

import pytest
from fastapi.testclient import TestClient

from diagnoser import biometrics, events, sources, wearables
from diagnoser.errors import UserError
from diagnoser.rebuild import build as rebuild
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

TODAY = "2026-12-08"
FIT_HEADER = "Date,Move Minutes count,Calories (kcal),Distance (m),Heart Points,Low latitude (deg),Average weight (kg),Step count"
FIT_SPEC = {
    "layout": "wide",
    "date": "Date",
    "date_format": "%Y-%m-%d",
    "metrics": {
        "Step count": {"metric": "steps", "unit": "count"},
        "Distance (m)": {"metric": "distance", "unit": "m"},
        "Average weight (kg)": {"metric": "weight", "unit": "kg"},
        "Move Minutes count": {"metric": "active_min", "unit": "min"},
        "Heart Points": {"metric": "heart_points", "unit": "points", "vendor": True},
    },
}


def _fit_csv(*rows: str, banner: bool = True) -> str:
    return ("Exported daily summary\n" if banner else "") + FIT_HEADER + "\n" + "\n".join(rows) + "\n"


GOOD = _fit_csv(
    "2026-11-02,41,2210.5,5123.4,30,12.5,80.2,6542",
    "2026-11-03,12,1990,,4,12.5,,2100",
)


def _confirm(fx, profile="pa", source="fit", spec=None):
    sources.propose(fx.data_root, profile, source, spec or FIT_SPEC, "laptop", now="2026-12-08T09:00:00Z")
    sources.confirm_proposal(fx.data_root, profile, source, "confirm", "laptop", now="2026-12-08T09:01:00Z")


def _drop(fx, text, name="Daily activity metrics.csv"):
    inbox = fx.data_root / "inbox"
    inbox.mkdir(exist_ok=True)
    path = inbox / name
    path.write_text(text, encoding="utf-8")
    return path


def _cache(fx):
    conn = sqlite3.connect(":memory:")
    rebuild(conn, fx.data_root)
    return conn


def _rows(conn, sql, *args):
    return conn.execute(sql, args).fetchall()


# ---- the metric table ---------------------------------------------------------------------


def test_units_convert_to_the_standard_unit_and_an_unknown_one_is_refused():
    assert biometrics.convert("weight", 176.37, "lb") == pytest.approx(80.0, abs=0.01)
    assert biometrics.convert("distance", 5123.4, "m") == pytest.approx(5.1234)
    assert biometrics.convert("sleep_min", 7.5, "h") == 450
    assert biometrics.convert("weight", 80, "stone") is None
    assert biometrics.convert("mood", 3, "points") is None
    with pytest.raises(UserError, match="unknown metric"):
        biometrics.check_metric("mood", "points")
    with pytest.raises(UserError, match="can't be read in"):
        biometrics.check_metric("weight", "stone")


def test_every_metric_converts_from_its_own_unit():
    for m in biometrics.METRICS.values():
        assert biometrics.convert(m.name, 1.0, m.unit) == 1.0, m.name


# ---- the mapping ---------------------------------------------------------------------------


def test_a_wide_mapping_names_a_known_metric_and_unit_per_column():
    with pytest.raises(UserError, match="needs `metric` and `unit`"):
        sources.validate_table_spec(FIT_SPEC | {"metrics": {"Weight": "kg"}})
    with pytest.raises(UserError, match="unknown metric"):
        sources.validate_table_spec(FIT_SPEC | {"metrics": {"Mood": {"metric": "mood", "unit": "points"}}})
    with pytest.raises(UserError, match="can't be read in"):
        sources.validate_table_spec(FIT_SPEC | {"metrics": {"Weight": {"metric": "weight", "unit": "stone"}}})
    with pytest.raises(UserError, match="date column"):
        sources.validate_table_spec(FIT_SPEC | {"metrics": {"Date": {"metric": "steps", "unit": "count"}}})
    spec = sources.validate_table_spec(FIT_SPEC)
    assert spec["metrics"]["Heart Points"] == {"metric": "heart_points", "unit": "points", "vendor": True}


def test_a_built_in_importers_name_is_not_a_source_name(fx):
    for name in ("garmin", "fhir", "genome", "phone"):
        with pytest.raises(UserError, match="built-in importer"):
            sources.propose(fx.data_root, "pa", name, FIT_SPEC, "laptop")


def test_a_confirmed_mapping_round_trips_through_its_toml(fx):
    long = {"layout": "long", "date": "When", "date_format": "%Y-%m-%d %H:%M", "metric": "Type", "value": "Value",
            "unit": "Unit", "per_day": "last", "metric_names": {"Body weight": "weight"}}
    _confirm(fx, spec={"tables": {"daily": FIT_SPEC, "scale": long}})
    path = sources.mapping_path(fx.data_root, "pa", "fit")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["tables"]["daily"]["metrics"]["Heart Points"] == {"metric": "heart_points", "unit": "points", "vendor": True}
    assert data["tables"]["scale"]["metric_names"] == {"Body weight": "weight"}
    tables = sources.load_profile_tables(fx.data_root, "pa")
    assert sorted((t.name, t.layout) for t in tables) == [("daily", "wide"), ("scale", "long")]


# ---- the import -----------------------------------------------------------------------------


def test_a_matching_file_is_imported_in_standard_units_and_archived(fx):
    _confirm(fx)
    src = _drop(fx, GOOD)
    rep = wearables.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.readings, rep.refused, rep.unmatched) == (1, 8, 0, 0)
    assert not src.exists()
    (folder,) = wearables.import_dirs(fx.data_root / "imports" / "pa" / "fit")
    assert folder.name.startswith(TODAY)
    assert (folder / "Daily activity metrics.csv").read_text(encoding="utf-8") == GOOD
    extract = json.loads((folder / "daily.json").read_text(encoding="utf-8"))
    got = {(r["date"], r["metric"]): (r["value"], r["unit"]) for r in extract["rows"]}
    assert got[("2026-11-02", "distance")] == (pytest.approx(5.1234), "km")
    assert got[("2026-11-02", "weight")] == (80.2, "kg")
    assert got[("2026-11-02", "fit:heart_points")] == (30, "points")
    assert ("2026-11-03", "weight") not in got  # an empty cell is no reading, never a zero
    assert "Low latitude (deg)" not in json.dumps(extract)  # columns the mapping doesn't name are never read


def test_the_same_file_twice_adds_nothing(fx):
    _confirm(fx)
    _drop(fx, GOOD)
    wearables.run_import(fx.data_root, today=TODAY)
    again = _drop(fx, GOOD, name="copy.csv")
    rep = wearables.run_import(fx.data_root, today="2026-12-09")
    assert (rep.imported, rep.already) == (0, 1)
    assert not again.exists()
    assert len(wearables.import_dirs(fx.data_root / "imports" / "pa" / "fit")) == 1


@pytest.mark.parametrize(("row", "why"), [
    ("02/11/2026,41,2210,5123,30,12.5,80.2,6542", "1 unreadable or blank date(s)"),
    ("2026-11-04,41,2210,5123,30,12.5,heavy,6542", "1 value(s) that aren't a number"),
    ("2026-11-04,41,2210,5123,30,12.5,<80,6542", "1 value(s) that aren't a number"),
    ("2026-11-04,41,2210,5123", "1 row(s) of the wrong width"),
    ("2026-11-02,41,2210,5123,30,12.5,80.2,6542", "metric-day(s) with two readings"),
])
def test_one_bad_row_refuses_the_whole_file_with_counts_only(fx, row, why):
    _confirm(fx)
    src = _drop(fx, GOOD + row + "\n")
    rep = wearables.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.refused) == (0, 1)
    assert src.exists()
    assert not (fx.data_root / "imports" / "pa" / "fit").exists()
    assert why in rep.problems[0]
    assert "heavy" not in rep.problems[0]  # counts, never values


def test_per_day_combines_several_readings_of_a_day(fx):
    _confirm(fx, spec=FIT_SPEC | {"per_day": "mean"})
    _drop(fx, _fit_csv("2026-11-02,10,0,1000,0,0,80,100", "2026-11-02,20,0,3000,0,0,81,300"))
    wearables.run_import(fx.data_root, today=TODAY)
    conn = _cache(fx)
    got = dict(_rows(conn, "SELECT metric, value FROM biometrics_daily WHERE source = 'fit'"))
    assert got["weight"] == pytest.approx(80.5)
    assert got["steps"] == 200


def test_a_long_file_names_its_metric_and_unit_per_row(fx):
    long = {"layout": "long", "date": "When", "date_format": "%Y-%m-%d %H:%M", "metric": "Type", "value": "Value",
            "unit": "Unit", "per_day": "last", "metric_names": {"Body weight": "weight"}}
    _confirm(fx, source="scale", spec=long)
    _drop(fx, "When,Type,Value,Unit\n2026-11-02 07:00,Body weight,177,lb\n2026-11-02 21:00,Body weight,178,lb\n"
              "2026-11-03 07:00,resting_hr,58,bpm\n", name="scale.csv")
    rep = wearables.run_import(fx.data_root, today=TODAY)
    assert rep.imported == 1
    conn = _cache(fx)
    got = {(d, m): v for d, m, v in _rows(conn, "SELECT date, metric, value FROM biometrics_daily WHERE source = 'scale'")}
    assert got[("2026-11-02", "weight")] == pytest.approx(178 * 0.45359237, abs=1e-4)  # the day's last reading
    assert got[("2026-11-03", "resting_hr")] == 58


def test_a_long_file_with_an_unknown_metric_or_unit_is_refused(fx):
    long = {"layout": "long", "date": "When", "date_format": "%Y-%m-%d", "metric": "Type", "value": "Value", "unit": "Unit"}
    _confirm(fx, source="scale", spec=long)
    _drop(fx, "When,Type,Value,Unit\n2026-11-02,weight,12,stone\n2026-11-03,mood,3,points\n", name="scale.csv")
    rep = wearables.run_import(fx.data_root, today=TODAY)
    assert rep.refused == 1
    assert "1 unknown metric name(s), 1 unknown unit(s)" in rep.problems[0]


def test_a_file_no_mapping_or_two_mappings_match_stays_in_the_inbox(fx):
    src = _drop(fx, GOOD)
    rep = wearables.run_import(fx.data_root, today=TODAY)
    assert (rep.unmatched, src.exists()) == (1, True)
    _confirm(fx, "pa")
    _confirm(fx, "pb")
    rep = wearables.run_import(fx.data_root, today=TODAY)
    assert (rep.ambiguous, rep.imported, src.exists()) == (1, 0, True)
    assert "matches more than one mapping and none is picked" in rep.problems[0]


def test_the_owners_pick_imports_a_file_two_mappings_match(fx):
    src = _drop(fx, GOOD)
    _confirm(fx, "pa")
    _confirm(fx, "pb")
    sha = wearables._sha256(src)
    (choice,) = [m for m in wearables.inbox_status(fx.data_root)[0]["matches"] if m.startswith("pb/")]
    assert wearables.assign(fx.data_root, sha, choice) == "assigned"
    assert wearables.assign(fx.data_root, sha, choice) == "unchanged"
    rep = wearables.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.ambiguous, src.exists()) == (1, 0, False)
    assert (fx.data_root / "imports" / "pb" / "fit").is_dir() and not (fx.data_root / "imports" / "pa").exists()
    assert wearables.assignments(fx.data_root) == {}  # the pick is dropped once the file is archived


def test_a_pick_names_only_a_mapping_that_matches_a_waiting_file(fx):
    src = _drop(fx, GOOD)
    _confirm(fx, "pa")
    sha = wearables._sha256(src)
    with pytest.raises(UserError, match="fewer than two"):
        wearables.assign(fx.data_root, sha, "pa/x")
    _confirm(fx, "pb")
    with pytest.raises(UserError, match="doesn't match"):
        wearables.assign(fx.data_root, sha, "pc/fit")
    with pytest.raises(UserError, match="invalid file reference"):
        wearables.assign(fx.data_root, "../x", "")
    with pytest.raises(UserError, match="no longer in inbox"):
        wearables.assign(fx.data_root, "0" * 64, "")
    assert wearables.assignments(fx.data_root) == {}


def test_a_stale_pick_leaves_the_file_waiting(fx):
    src = _drop(fx, GOOD)
    _confirm(fx, "pa")
    _confirm(fx, "pb")
    (fx.data_root / "private" / wearables.ASSIGNMENTS).write_text(json.dumps({wearables._sha256(src): "pc/fit"}), encoding="utf-8")
    rep = wearables.run_import(fx.data_root, today=TODAY)
    assert (rep.ambiguous, rep.imported, src.exists()) == (1, 0, True)


# ---- the cache and the preferred source -------------------------------------------------------


def _garmin_weight(fx, day, value):
    """A second source for one metric: an import folder of another mapped source, written as the importer does."""
    folder = fx.data_root / "imports" / "pa" / "scale" / f"{TODAY}-0000aaaa"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "daily.json").write_text(json.dumps({"version": 1, "rows": [
        {"date": day, "metric": "weight", "value": value, "unit": "kg"}]}), encoding="utf-8")
    (folder / "import_order").write_text("1\n", encoding="utf-8")


def _unified(conn, metric):
    return _rows(conn, "SELECT date, source, value FROM v_biometrics_daily_unified WHERE metric = ? ORDER BY date, source", metric)


def test_a_later_import_wins_a_day_it_shares_with_an_earlier_one(fx):
    _confirm(fx)
    _drop(fx, _fit_csv("2026-11-02,1,0,0,0,0,80,100"))
    wearables.run_import(fx.data_root, today="2026-12-01")
    _drop(fx, _fit_csv("2026-11-02,1,0,0,0,0,81,100", "2026-11-03,1,0,0,0,0,82,100"))
    wearables.run_import(fx.data_root, today="2026-12-02")
    conn = _cache(fx)
    assert _rows(conn, "SELECT date, value FROM biometrics_daily WHERE metric = 'weight' ORDER BY date") == [("2026-11-02", 81), ("2026-11-03", 82)]


def test_the_view_keeps_the_only_source_and_lists_two_without_a_pick(fx):
    _confirm(fx)
    _drop(fx, GOOD)
    wearables.run_import(fx.data_root, today=TODAY)
    conn = _cache(fx)
    assert _unified(conn, "weight") == [("2026-11-02", "fit", 80.2)]
    _garmin_weight(fx, "2026-11-02", 79.0)  # a day both sources hold
    conn = _cache(fx)
    assert _unified(conn, "weight") == []  # two sources, no pick: neither is chosen
    assert _unified(conn, "steps")  # a metric only one source has is unaffected
    (m,) = biometrics.sources_by_metric(conn, "pa")
    assert (m["metric"], m["sources"], m["shared_days"], m["pick"]) == ("weight", {"fit": 1, "scale": 1}, 1, None)
    assert _rows(conn, "SELECT COUNT(*) FROM biometrics_daily WHERE metric = 'weight'") == [(2,)]  # both values are kept


def test_a_pick_chooses_the_source_and_a_later_empty_pick_clears_it(fx):
    _confirm(fx)
    _drop(fx, GOOD)
    wearables.run_import(fx.data_root, today=TODAY)
    _garmin_weight(fx, "2026-11-02", 79.0)
    biometrics.pick(fx.data_root, "pa", "weight", "scale", "laptop", now="2026-12-08T10:00:00Z")
    conn = _cache(fx)
    assert _unified(conn, "weight") == [("2026-11-02", "scale", 79.0)]
    biometrics.pick(fx.data_root, "pa", "weight", "fit", "laptop", now="2026-12-08T10:01:00Z")
    assert _unified(_cache(fx), "weight") == [("2026-11-02", "fit", 80.2)]
    biometrics.pick(fx.data_root, "pa", "weight", "", "laptop", now="2026-12-08T10:02:00Z")
    assert _unified(_cache(fx), "weight") == []


def test_a_pick_refuses_a_malformed_metric_or_source(fx):
    with pytest.raises(UserError, match="metric"):
        biometrics.pick(fx.data_root, "pa", "Weight; DROP", "fit", "laptop")
    with pytest.raises(UserError, match="source"):
        biometrics.pick(fx.data_root, "pa", "weight", "Fit!", "laptop")
    biometrics.pick(fx.data_root, "pa", "fit:heart_points", "fit", "laptop")  # a vendor score may be picked too


def test_rebuild_refuses_an_import_for_an_unlisted_profile(fx):
    folder = fx.data_root / "imports" / "pz" / "fit" / f"{TODAY}-0000bbbb"
    folder.mkdir(parents=True)
    (folder / "daily.json").write_text(json.dumps({"version": 1, "rows": []}), encoding="utf-8")
    with pytest.raises(UserError, match="profiles.toml doesn't list"):
        _cache(fx)


# ---- the pages -----------------------------------------------------------------------------------

PORT = 8773
ORIGIN = f"http://127.0.0.1:{PORT}"


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def test_the_source_map_page_lists_a_waiting_file_and_previews_a_proposal(fx):
    _drop(fx, GOOD)
    sources.propose(fx.data_root, "pa", "fit", FIT_SPEC, "laptop")
    page = _client(fx).get("/sources").text
    assert 'id="wearable-inbox"' in page
    assert "Step count" in page and "no mapping yet" in page
    assert "daily reading(s) from the matching file in inbox/" in page
    assert "fit:heart_points" in page


def test_the_source_map_page_says_why_a_proposal_would_be_refused(fx):
    _drop(fx, GOOD + "2026-11-04,41,2210,5123,30,12.5,heavy,6542\n")
    sources.propose(fx.data_root, "pa", "fit", FIT_SPEC, "laptop")
    page = _client(fx).get("/sources").text
    assert "would be refused: refused: 1 value(s) that aren&#39;t a number" in page
    assert "heavy" not in page.split('id="pending"')[1]


def test_picking_a_source_on_the_page_logs_it_and_refreshes_the_cache(fx):
    _confirm(fx)
    _drop(fx, GOOD)
    wearables.run_import(fx.data_root, today=TODAY)
    _garmin_weight(fx, "2026-11-02", 79.0)
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    page = c.get("/sources").text
    assert 'action="/sources/pick"' in page and "not used until picked" in page
    assert "Held from more than one source" in c.get("/garmin?profile=pa").text
    r = c.post("/sources/pick", data={"profile": "pa", "metric": "weight", "source": "scale"}, headers={"Origin": ORIGIN})
    assert r.status_code == 303 and "msg=source_picked" in r.headers["location"]
    assert [e["source"] for _p, e in events.read(fx.data_root, (biometrics.PICK_KIND,))] == ["scale"]
    garmin = c.get("/garmin?profile=pa").text
    assert 'id="measured"' in garmin and "Held from more than one source" not in garmin
    assert "weight (kg)" in garmin


def test_the_owner_picks_a_mapping_for_a_file_two_match_on_the_page(fx):
    src = _drop(fx, GOOD)
    _confirm(fx, "pa")
    _confirm(fx, "pb")
    c = _client(fx)
    page = c.get("/sources").text
    assert 'action="/sources/assign"' in page and "Not decided" in page
    sha = wearables._sha256(src)
    (choice,) = [m for m in wearables.inbox_status(fx.data_root)[0]["matches"] if m.startswith("pa/")]
    assert c.post("/sources/assign", data={"file": sha, "choice": choice}).status_code == 403  # no Origin
    r = c.post("/sources/assign", data={"file": sha, "choice": choice}, headers={"Origin": ORIGIN})
    assert r.status_code == 303 and "msg=wearable_assigned" in r.headers["location"]
    assert wearables.assignments(fx.data_root) == {sha: choice}
    assert f'value="{choice}" selected' in c.get("/sources").text
    r = c.post("/sources/assign", data={"file": sha, "choice": "pz/nope"}, headers={"Origin": ORIGIN})
    assert r.status_code == 422 and "doesn&#39;t match" in r.text
    r = c.post("/sources/assign", data={"file": sha, "choice": ""}, headers={"Origin": ORIGIN})
    assert "msg=wearable_cleared" in r.headers["location"] and wearables.assignments(fx.data_root) == {}


def test_a_bad_pick_is_refused_on_the_page(fx):
    r = _client(fx).post("/sources/pick", data={"profile": "pa", "metric": "x;y", "source": "fit"}, headers={"Origin": ORIGIN})
    assert r.status_code == 422 and "Not saved" in r.text


def test_a_pick_of_a_source_without_the_metric_is_refused_on_the_page(fx):
    _confirm(fx)
    _drop(fx, GOOD)
    wearables.run_import(fx.data_root, today=TODAY)
    _garmin_weight(fx, "2026-11-02", 79.0)
    run_rebuild(fx.ctx, fx.cfg)
    r = _client(fx).post("/sources/pick", data={"profile": "pa", "metric": "weight", "source": "other"}, headers={"Origin": ORIGIN})
    assert r.status_code == 422 and "holds no values" in r.text
    assert list(events.read(fx.data_root, (biometrics.PICK_KIND,))) == []


def test_an_unreadable_mapping_stops_only_the_wearable_import(fx):
    path = sources.mapping_path(fx.data_root, "pa", "fit")
    path.parent.mkdir(parents=True)
    path.write_text('[tables.daily]\nlayout = "wide"\ndate = "Date"\ndate_format = "%Y-%m-%d"\n[tables.daily.metrics]\n"Weight" = "kg"\n', encoding="utf-8")
    src = _drop(fx, GOOD)
    rep = wearables.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.unmatched, src.exists()) == (0, 1, True)
    assert "needs `metric` and `unit`" in rep.problems[0]


def test_an_unreadable_picks_file_holds_only_the_waiting_files(fx):
    two = _drop(fx, GOOD)
    _confirm(fx, "pa")
    _confirm(fx, "pb")
    picks = fx.data_root / "private" / wearables.ASSIGNMENTS
    picks.write_text("{", encoding="utf-8")
    rep = wearables.run_import(fx.data_root, today=TODAY)
    assert (rep.ambiguous, rep.imported, two.exists()) == (1, 0, True)
    assert any(wearables.ASSIGNMENTS in p for p in rep.problems)
    assert picks.read_text(encoding="utf-8") == "{"  # left for the owner, not overwritten


def test_a_pick_is_a_known_private_file_so_rebuild_and_layout_still_pass(fx):
    from diagnoser.layout import check_layout

    src = _drop(fx, GOOD)
    _confirm(fx, "pa")
    _confirm(fx, "pb")
    sha = wearables._sha256(src)
    (choice,) = [m for m in wearables.inbox_status(fx.data_root)[0]["matches"] if m.startswith("pb/")]
    assert wearables.assign(fx.data_root, sha, choice) == "assigned"
    assert (fx.data_root / "private" / wearables.ASSIGNMENTS).is_file()
    rep = check_layout(fx.data_root)
    assert rep.ok and rep.unexpected == []
    run_rebuild(fx.ctx, fx.cfg)  # refused with "1 unexpected" before the file was listed
    # ...and the backup takes it too, with the pick in the archive
    import pyrage

    from diagnoser.backup import decrypt_listing, run_backup

    ident = pyrage.x25519.Identity.generate()
    cfg = fx.ctx.load()
    cfg.backup_recipients = [str(ident.to_public())]
    fx.ctx.save(cfg)
    dest = fx.data_root.parent / "usb"
    dest.mkdir()
    run_backup(fx.ctx, cfg, dest)
    assert "data/private/wearable_assignments.json" in decrypt_listing(next(dest.iterdir()), str(ident))


def test_a_quoted_cell_over_several_lines_is_one_row_not_a_refusal(fx):
    _confirm(fx)
    src = _drop(fx, _fit_csv(
        '2026-11-02,41,2210.5,5123.4,30,"12.5\nnote",80.2,6542',
        '"2026-11-03",12,1990,,4,12.5,,2100',
    ))
    (table,) = sources.load_profile_tables(fx.data_root, "pa")
    rows = wearables.parse_file(src, table)
    assert {r["date"] for r in rows} == {"2026-11-02", "2026-11-03"}


def test_a_quote_still_open_at_the_end_refuses_the_file(fx):
    _confirm(fx)
    src = _drop(fx, _fit_csv('2026-11-02,41,2210.5,5123.4,30,"12.5,80.2,6542'))
    (table,) = sources.load_profile_tables(fx.data_root, "pa")
    with pytest.raises(UserError, match="quoted cell that isn't closed"):
        wearables.parse_file(src, table)


def test_a_tabs_only_line_in_a_tsv_is_blank(fx):
    _confirm(fx)
    text = _fit_csv("2026-11-02,41,2210.5,5123.4,30,12.5,80.2,6542", "\t\t\t\t\t\t\t", "2026-11-03,12,1990,,4,12.5,,2100")
    text = text.replace(",", "\t")
    src = _drop(fx, text, name="Daily activity metrics.tsv")
    (table,) = sources.load_profile_tables(fx.data_root, "pa")
    rows = wearables.parse_file(src, table)
    assert {r["date"] for r in rows} == {"2026-11-02", "2026-11-03"}
