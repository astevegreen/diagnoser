"""The hand-confirmed LOINC map (PLAN §6 M1 Normalization): agents propose, the owner confirms on the page."""

import json
import sqlite3

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import mappings, normalize
from diagnoser.cli import build_parser
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import ServeState, create_app

PORT = 8772
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
FERRITIN = "2276-4"
DOC = "e" * 16


@pytest.fixture
def mfx(fx):
    """The fixtures with one verified report holding a test the map doesn't have, rebuilt, and the settings confirmed."""
    doc = {"doc_id": DOC, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1,
           "lab_results": [{"page": 1, "collected_at": "2025-05-01", "analyte_raw": "Ferritin", "value_raw": "40", "value_num": 40.0,
                            "unit_raw": "ng/mL"},
                           {"page": 1, "collected_at": "2025-05-01", "analyte_raw": "FERRITIN.", "value_raw": "41", "value_num": 41.0,
                            "unit_raw": "ng/mL"}]}
    (fx.data_root / "verified" / "pa" / f"{DOC}.json").write_text(json.dumps(doc), encoding="utf-8")
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _codes(fx):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return [r[0] for r in conn.execute("SELECT loinc FROM lab_results WHERE doc_id = ? ORDER BY id", (DOC,))]
    finally:
        conn.close()


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def test_the_fixture_code_is_a_valid_loinc():
    assert normalize.loinc_ok(FERRITIN) and not normalize.loinc_ok("2276-5")


def test_a_proposal_alone_changes_nothing(mfx, run):
    before = (mfx.data_root / "mappings" / "loinc_map.json").read_text(encoding="utf-8")
    code, out, err = run(mfx.ctx, "map", "propose", "Ferritin", FERRITIN, "--unit", "ng/mL")
    assert code == 0, err
    assert "pa" in out and "Ferritin" not in out and "ng/mL" not in out  # tokens and counts only
    assert (mfx.data_root / "mappings" / "loinc_map.json").read_text(encoding="utf-8") == before
    run_rebuild(mfx.ctx, mfx.cfg)
    assert _codes(mfx) == [None, None]
    live = mappings.proposals(mfx.data_root)
    assert live["ferritin"]["loinc"] == FERRITIN and live["ferritin"]["unit"] == "ng/mL"


def test_propose_refuses_a_bad_code_or_a_name_not_in_the_cache(mfx, run):
    code, _, err = run(mfx.ctx, "map", "propose", "Ferritin", "2276-5")
    assert code == 2 and "LOINC" in err
    code, _, err = run(mfx.ctx, "map", "propose", "Unheard-of test", FERRITIN)
    assert code == 2 and "cache" in err
    assert mappings.proposals(mfx.data_root) == {}


def test_propose_needs_the_settings_gate(fx, run):
    run_rebuild(fx.ctx, fx.cfg)
    code, _, _ = run(fx.ctx, "map", "propose", "Ferritin", FERRITIN)
    assert code == 3


def test_the_page_lists_each_unmapped_name_once_with_its_count_and_proposal(mfx, run):
    run(mfx.ctx, "map", "propose", "Ferritin", FERRITIN)
    r = _client(mfx).get("/mappings")
    assert r.status_code == 200
    assert r.text.count('name="key" value="ferritin"') == 1 and "2 result(s)" in r.text
    assert f"Proposed by an agent: <code>{FERRITIN}</code>" in r.text
    assert "hemoglobin a1c" in r.text  # the confirmed map is listed too


def test_confirming_on_the_page_fills_loinc_after_a_rebuild(mfx):
    r = _client(mfx).post("/mappings", data={"key": "ferritin", "loinc": FERRITIN, "action": "confirm"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/mappings?msg=mapped"
    text = (mfx.data_root / "mappings" / "loinc_map.json").read_text(encoding="utf-8")
    assert normalize.read_map(text)["ferritin"] == FERRITIN and text == normalize.dump_map(normalize.read_map(text))
    page = _client(mfx).get("/mappings").text
    assert 'value="ferritin"' not in page  # confirmed since the rebuild, so no longer waiting
    assert f"<td><code>{FERRITIN}</code></td><td>ng/mL</td>" in page  # ferritin's standard unit, from the unit table
    run_rebuild(mfx.ctx, mfx.cfg)
    assert _codes(mfx) == [FERRITIN, FERRITIN]


def test_a_confirmed_code_the_unit_table_lacks_says_so(mfx):
    ldh = "2532-0"  # lactate dehydrogenase: a valid code with no unit table entry
    assert normalize.loinc_ok(ldh) and ldh not in normalize.UNITS
    r = _client(mfx).post("/mappings", data={"key": "ferritin", "loinc": ldh, "action": "confirm"}, headers=POST)
    assert r.status_code == 303
    page = _client(mfx).get("/mappings").text
    assert f"<td><code>{ldh}</code></td><td><span class=\"muted\">no standard unit yet</span></td>" in page


def test_the_page_refuses_a_malformed_code(mfx):
    for bad in ("2276-5", "abc", "", "2276-4; x"):
        r = _client(mfx).post("/mappings", data={"key": "ferritin", "loinc": bad, "action": "confirm"}, headers=POST)
        assert r.status_code == 422 and "LOINC" in r.text
    assert "ferritin" not in normalize.load_map(mfx.data_root)


def test_the_page_refuses_a_name_it_didnt_list(mfx):
    for key in ("Ferritin", "unheard of test"):
        r = _client(mfx).post("/mappings", data={"key": key, "loinc": FERRITIN, "action": "confirm"}, headers=POST)
        assert r.status_code == 422 and "listed" in r.text
    assert set(normalize.load_map(mfx.data_root)) == {"hemoglobin a1c", "ldl cholesterol", "tsh"}


def test_rejecting_hides_the_proposal_and_keeps_the_map(mfx, run):
    run(mfx.ctx, "map", "propose", "Ferritin", FERRITIN)
    r = _client(mfx).post("/mappings", data={"key": "ferritin", "action": "reject"}, headers=POST)
    assert r.headers["location"] == "/mappings?msg=rejected"
    assert mappings.proposals(mfx.data_root) == {}
    assert "ferritin" not in normalize.load_map(mfx.data_root)
    run(mfx.ctx, "map", "propose", "Ferritin", FERRITIN)  # a new proposal shows again
    assert "ferritin" in mappings.proposals(mfx.data_root)


def test_mapping_writes_need_the_right_origin(mfx):
    r = _client(mfx).post("/mappings", data={"key": "ferritin", "loinc": FERRITIN, "action": "confirm"}, headers={"Origin": "http://evil"})
    assert r.status_code == 403
    assert "ferritin" not in normalize.load_map(mfx.data_root)


def test_no_cli_path_confirms_a_mapping():
    parser = build_parser()
    sub = next(a for a in parser._actions if a.dest == "command")
    actions = next(a for a in sub.choices["map"]._actions if a.dest == "action").choices
    assert set(actions) == {"propose"}


def test_the_latest_of_two_same_second_proposals_wins_as_in_the_cache(fx):
    import json as _json

    ts = "2026-11-30T12:00:00Z"
    folder = fx.data_root / "events" / "pa" / "2026-11"
    folder.mkdir(parents=True, exist_ok=True)
    first = {"id": "ev-ffffffffffffffff", "ts": ts, "kind": "map_proposed", "key": "example test", "loinc": "4548-4"}
    second = {"id": "ev-0000000000000000", "ts": ts, "kind": "map_proposed", "key": "example test", "loinc": "2345-7"}
    (folder / "desktop-2026-11-30.jsonl").write_text(_json.dumps(first) + "\n" + _json.dumps(second) + "\n", encoding="utf-8")
    assert mappings.proposals(fx.data_root)["example test"]["loinc"] == "2345-7"
