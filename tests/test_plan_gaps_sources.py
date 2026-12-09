"""PLAN §7 cases for other health-data sources (§6.3) and Leaks that had no test of their own.

- a header row on line 21 matches nothing, for a wearable table and a lab table alike (line 20 still does);
- a mapping file with two tables imports two differently shaped CSVs from one source, both under that source;
- `map propose`, `source headers` and `source propose` refuse to run until the settings gate is confirmed.

Every file is synthetic and generated here.
"""

import json
import sqlite3

import pytest
from conftest import confirm_settings

from diagnoser import extract, inventory, sources, wearables
from diagnoser.errors import EXIT_REFUSED
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import build as rebuild
from diagnoser.transcribe import FakeTranscriber

TODAY = "2026-12-08"
WIDE_HEADER = "Date,Step count,Distance (m),Average weight (kg)"
WIDE_SPEC = {
    "layout": "wide",
    "date": "Date",
    "date_format": "%Y-%m-%d",
    "metrics": {
        "Step count": {"metric": "steps", "unit": "count"},
        "Distance (m)": {"metric": "distance", "unit": "m"},
        "Average weight (kg)": {"metric": "weight", "unit": "kg"},
    },
}
WIDE_ROWS = "2026-11-02,6542,5123.4,80.2\n2026-11-03,2100,1500,\n"
LONG_SPEC = {
    "layout": "long", "date": "When", "date_format": "%Y-%m-%d %H:%M", "metric": "Type", "value": "Value",
    "unit": "Unit", "per_day": "last", "metric_names": {"Body weight": "weight"},
}
LONG_CSV = ("When,Type,Value,Unit\n"
            "2026-11-05 07:00,Body weight,177,lb\n"
            "2026-11-05 21:00,Body weight,178,lb\n"
            "2026-11-06 07:00,resting_hr,58,bpm\n")
LAB_HEADER = "Test Name,Result,Units,Collected"
LAB_ROWS = "Hemoglobin A1c,5.4,%,2025-03-14\nLDL cholesterol,112,mg/dL,2025-03-14\n"
LAB_SPEC = {"layout": "labs", "test": "Test Name", "value": "Result", "collected_at": "Collected", "unit": "Units",
            "date_format": "%Y-%m-%d", "vendor": "Synthetic Lab"}


def _confirm(fx, source, spec, profile="pa"):
    sources.propose(fx.data_root, profile, source, spec, "laptop", now="2026-12-08T09:00:00Z")
    sources.confirm_proposal(fx.data_root, profile, source, "confirm", "laptop", now="2026-12-08T09:01:00Z")


def _drop(fx, text, name):
    inbox = fx.data_root / "inbox"
    inbox.mkdir(exist_ok=True)
    path = inbox / name
    path.write_text(text, encoding="utf-8")
    return path


def _banner(lines: int) -> str:
    """`lines` metadata lines shaped like a vendor's preamble, none holding the header's columns."""
    return "".join(f"Synthetic export note {i}\n" for i in range(1, lines + 1))


def _cache(fx):
    conn = sqlite3.connect(":memory:")
    rebuild(conn, fx.data_root)
    return conn


# ---- a header on line 21 matches nothing (§6.3, §6.4) -----------------------------------------


def test_a_wearable_header_on_line_21_matches_nothing_and_on_line_20_still_matches(fx):
    _confirm(fx, "fit", WIDE_SPEC)
    late = _drop(fx, _banner(20) + WIDE_HEADER + "\n" + WIDE_ROWS, "late.csv")
    (table,) = sources.load_profile_tables(fx.data_root, "pa")
    assert not sources.matches_file(late, table)
    rep = wearables.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.unmatched, late.exists()) == (0, 1, True)
    assert not (fx.data_root / "imports" / "pa" / "fit").exists()

    late.unlink()
    edge = _drop(fx, _banner(19) + WIDE_HEADER + "\n" + WIDE_ROWS, "edge.csv")
    assert sources.matches_file(edge, table)
    rep = wearables.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.unmatched, edge.exists()) == (1, 0, False)
    (folder,) = wearables.import_dirs(fx.data_root / "imports" / "pa" / "fit")
    assert "Synthetic export note" not in (folder / wearables.EXTRACT).read_text(encoding="utf-8")


def test_a_lab_header_on_line_21_matches_nothing_and_stages_nothing(fx):
    _confirm(fx, "synlab", LAB_SPEC)
    (table,) = sources.load_profile_tables(fx.data_root, "pa", layout="labs")
    labs = fx.cfg.raw_roots["pa1"] / "labs"
    labs.mkdir(parents=True, exist_ok=True)
    late = labs / "late.csv"
    late.write_text(_banner(20) + LAB_HEADER + "\n" + LAB_ROWS, encoding="utf-8")
    edge = labs / "edge.csv"
    edge.write_text(_banner(19) + LAB_HEADER + "\n" + LAB_ROWS, encoding="utf-8")

    assert not sources.matches_file(late, table)
    with pytest.raises(Exception, match="header columns not found in the first 20 lines"):
        sources.parse_labs_file(late, table)
    assert sources.matches_file(edge, table)
    rows = sources.parse_labs_file(edge, table)[0]
    assert [r["line"] for r in rows] == [21, 22]

    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    d_late, d_edge = sha256_file(late)[:16], sha256_file(edge)[:16]
    extract.run_extract(fx.cfg, FakeTranscriber({}), [d_late, d_edge])
    assert not (fx.data_root / "staging" / "pa" / f"{d_late}.json").exists()
    staged = (fx.data_root / "staging" / "pa" / f"{d_edge}.json").read_text(encoding="utf-8")
    assert "Synthetic export note" not in staged


# ---- one mapping file, two tables, two shapes (§6.3) --------------------------------------------


def test_a_mapping_with_two_tables_imports_two_shapes_of_csv_under_one_source(fx):
    _confirm(fx, "fit", {"tables": {"daily": WIDE_SPEC, "scale": LONG_SPEC}})
    wide = _drop(fx, WIDE_HEADER + "\n" + WIDE_ROWS, "daily.csv")
    long = _drop(fx, LONG_CSV, "weighings.csv")

    rep = wearables.run_import(fx.data_root, today=TODAY)
    assert (rep.imported, rep.unmatched, rep.ambiguous, rep.refused) == (2, 0, 0, 0), rep.problems
    assert not wide.exists() and not long.exists()
    assert sorted(p.name for p in (fx.data_root / "imports" / "pa").iterdir()) == ["fit"]  # no folder per table
    folders = wearables.import_dirs(fx.data_root / "imports" / "pa" / "fit")
    tables = {json.loads((f / wearables.EXTRACT).read_text(encoding="utf-8"))["table"]: f for f in folders}
    assert sorted(tables) == ["daily", "scale"]
    assert (tables["daily"] / "daily.csv").exists() and (tables["scale"] / "weighings.csv").exists()

    conn = _cache(fx)
    got = {(d, m): (s, v) for d, s, m, v in conn.execute("SELECT date, source, metric, value FROM biometrics_daily")}
    assert {s for s, _v in got.values()} == {"fit"}
    assert got[("2026-11-02", "steps")] == ("fit", 6542)  # the wide file
    assert got[("2026-11-02", "distance")] == ("fit", pytest.approx(5.1234))
    assert got[("2026-11-05", "weight")] == ("fit", pytest.approx(178 * 0.45359237, abs=1e-4))  # the long file, per_day last
    assert got[("2026-11-06", "resting_hr")] == ("fit", 58)


# ---- the settings gate on the proposal commands (§7 Leaks) --------------------------------------

PROPOSAL_COMMANDS = [
    (["map", "propose", "Ferritin", "2276-4"], 2),
    (["source", "headers"], 0),
    (["source", "propose", "pa", "synlab", "--spec", json.dumps(LAB_SPEC)], 0),
]


def _events(fx):
    folder = fx.data_root / "events"
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()} if folder.is_dir() else {}


@pytest.mark.parametrize(("cmd", "after"), PROPOSAL_COMMANDS, ids=lambda c: " ".join(c[:2]) if isinstance(c, list) else "")
def test_proposal_commands_refuse_until_settings_are_confirmed(fx, run, cmd, after):
    _drop(fx, "Alpha,Beta,Gamma\n1,2,3\n4,5,6\n", "unmatched.csv")  # something for `source headers` to print
    before = _events(fx)
    code, out, err = run(fx.ctx, *cmd)
    assert code == EXIT_REFUSED
    assert "model-training" in err
    assert out == ""  # no header, no proposal
    assert _events(fx) == before  # nothing proposed
    assert sources.pending_proposals(fx.data_root) == []

    confirm_settings(fx)
    code, out, err = run(fx.ctx, *cmd)
    assert code == after, err  # past the gate
    assert "model-training" not in err
    if cmd[:2] == ["source", "headers"]:
        assert "inbox #1" in out
    if cmd[:2] == ["source", "propose"]:
        assert [p["source"] for p in sources.pending_proposals(fx.data_root)] == ["synlab"]
