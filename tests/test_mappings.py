"""The hand-confirmed LOINC map (PLAN §6 M1 Normalization): agents propose, the owner confirms on the page."""

import html
import json
import sqlite3

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import mappings, normalize
from diagnoser.cli import build_parser
from diagnoser.fixtures import OWNER
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8772
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
FERRITIN = "2276-4"
VITAMIN_D = "62292-8"
DOC = "e" * 16


@pytest.fixture
def mfx(fx):
    """The fixtures with one verified report holding a non-clear test the map doesn't have, rebuilt, and the settings confirmed."""
    doc = {"doc_id": DOC, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1,
           "lab_results": [{"page": 1, "collected_at": "2025-05-01", "analyte_raw": "Vitamin D", "value_raw": "40", "value_num": 40.0,
                            "unit_raw": "ng/mL"},
                           {"page": 1, "collected_at": "2025-05-01", "analyte_raw": "VITAMIN D.", "value_raw": "41", "value_num": 41.0,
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
    assert normalize.loinc_ok(VITAMIN_D) and not normalize.loinc_ok("62292-9")


def test_a_proposal_alone_changes_nothing(mfx, run):
    before = (mfx.data_root / "mappings" / "loinc_map.json").read_text(encoding="utf-8")
    code, out, err = run(mfx.ctx, "map", "propose", "Vitamin D", VITAMIN_D, "--unit", "ng/mL")
    assert code == 0, err
    assert "pa" in out and "Vitamin D" not in out and "ng/mL" not in out  # tokens and counts only
    assert (mfx.data_root / "mappings" / "loinc_map.json").read_text(encoding="utf-8") == before
    run_rebuild(mfx.ctx, mfx.cfg)
    assert _codes(mfx) == [None, None]
    live = mappings.proposals(mfx.data_root)
    assert live["vitamin d"]["loinc"] == VITAMIN_D and live["vitamin d"]["unit"] == "ng/mL"


def test_propose_refuses_a_bad_code_or_a_name_not_in_the_cache(mfx, run):
    code, _, err = run(mfx.ctx, "map", "propose", "Vitamin D", "62292-9")
    assert code == 2 and "LOINC" in err
    code, _, err = run(mfx.ctx, "map", "propose", "Unheard-of test", VITAMIN_D)
    assert code == 2 and "cache" in err
    assert mappings.proposals(mfx.data_root) == {}


def test_propose_needs_the_settings_gate(fx, run):
    run_rebuild(fx.ctx, fx.cfg)
    code, _, _ = run(fx.ctx, "map", "propose", "Vitamin D", VITAMIN_D)
    assert code == 3


def test_the_page_lists_each_unmapped_name_once_with_its_count_and_proposal(mfx, run):
    run(mfx.ctx, "map", "propose", "Vitamin D", VITAMIN_D)
    r = _client(mfx).get("/mappings")
    assert r.status_code == 200
    assert r.text.count('name="key" value="vitamin d"') == 1 and "2 result(s)" in r.text
    assert f"Suggested by an AI tool: <code>{VITAMIN_D}</code>" in r.text
    assert "hemoglobin a1c" in r.text  # the confirmed map is listed too


def test_confirming_on_the_page_fills_loinc_after_a_rebuild(mfx):
    r = _client(mfx).post("/mappings", data={"key": "vitamin d", "loinc": VITAMIN_D, "action": "confirm"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/mappings?msg=mapped"
    text = (mfx.data_root / "mappings" / "loinc_map.json").read_text(encoding="utf-8")
    assert normalize.read_map(text)["vitamin d"] == VITAMIN_D and text == normalize.dump_map(normalize.read_map(text))
    page = _client(mfx).get("/mappings").text
    assert 'value="vitamin d"' not in page.split('id="confirmed"')[0]  # confirmed since the rebuild, so no longer waiting
    assert f"<td><code>{VITAMIN_D}</code></td><td>ng/mL</td>" in page  # vitamin d's standard unit, from the unit table
    run_rebuild(mfx.ctx, mfx.cfg)
    assert _codes(mfx) == [VITAMIN_D, VITAMIN_D]


def test_a_confirmed_code_the_unit_table_lacks_says_so(mfx):
    bnp = "47092-2"  # natriuretic peptide B in moles: a valid code with no unit table entry
    assert normalize.loinc_ok(bnp) and bnp not in normalize.UNITS
    r = _client(mfx).post("/mappings", data={"key": "vitamin d", "loinc": bnp, "action": "confirm"}, headers=POST)
    assert r.status_code == 303
    page = _client(mfx).get("/mappings").text
    assert f"<td><code>{bnp}</code></td><td><span class=\"muted\">no standard unit yet</span></td>" in page


def test_the_page_refuses_a_malformed_code(mfx):
    for bad in ("62292-9", "abc", "", "62292-8; x"):
        r = _client(mfx).post("/mappings", data={"key": "vitamin d", "loinc": bad, "action": "confirm"}, headers=POST)
        assert r.status_code == 422 and "LOINC" in r.text
    assert "vitamin d" not in normalize.load_map(mfx.data_root)


def test_the_page_refuses_a_name_it_didnt_list(mfx):
    for key in ("Vitamin D", "unheard of test"):
        r = _client(mfx).post("/mappings", data={"key": key, "loinc": VITAMIN_D, "action": "confirm"}, headers=POST)
        assert r.status_code == 422 and "listed" in r.text
    assert set(normalize.load_map(mfx.data_root)) == {"hemoglobin a1c", "ldl cholesterol", "tsh"}


def test_rejecting_hides_the_proposal_and_keeps_the_map(mfx, run):
    run(mfx.ctx, "map", "propose", "Vitamin D", VITAMIN_D)
    r = _client(mfx).post("/mappings", data={"key": "vitamin d", "action": "reject"}, headers=POST)
    assert r.headers["location"] == "/mappings?msg=rejected"
    assert mappings.proposals(mfx.data_root) == {}
    assert "vitamin d" not in normalize.load_map(mfx.data_root)
    run(mfx.ctx, "map", "propose", "Vitamin D", VITAMIN_D)  # a new proposal shows again
    assert "vitamin d" in mappings.proposals(mfx.data_root)


def test_mapping_writes_need_the_right_origin(mfx):
    r = _client(mfx).post("/mappings", data={"key": "vitamin d", "loinc": VITAMIN_D, "action": "confirm"}, headers={"Origin": "http://evil"})
    assert r.status_code == 403
    assert "vitamin d" not in normalize.load_map(mfx.data_root)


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


DOC2 = "f" * 16


@pytest.fixture
def mixed(mfx):
    """`mfx` plus a second report whose vitamin D rows print a specimen, a unit the code has no factor for, and a text value."""
    rows = [{"page": 1, "collected_at": "2025-06-01", "analyte_raw": "Vitamin D", "value_raw": "90", "value_num": 90.0,
             "unit_raw": "pmol/L", "specimen": "Serum"},
            {"page": 1, "collected_at": "2025-06-02", "analyte_raw": "vitamin d", "value_raw": "95", "value_num": 95.0,
             "unit_raw": "PMOL/L", "specimen": "serum"},
            {"page": 1, "collected_at": "2025-06-03", "analyte_raw": "Vitamin D", "value_raw": "see note", "value_text": "see note"}]
    doc = {"doc_id": DOC2, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-06-01", "pages": 1, "lab_results": rows}
    (mfx.data_root / "verified" / "pa" / f"{DOC2}.json").write_text(json.dumps(doc), encoding="utf-8")
    run_rebuild(mfx.ctx, mfx.cfg)
    return mfx


def test_the_page_shows_each_names_units_and_specimens_with_counts(mixed):
    page = _client(mixed).get("/mappings").text
    assert "Units: ng/mL (2), pmol/L (2), no unit (1) · Specimen: Serum (2), not recorded (3)" in page


def test_a_name_with_no_printed_specimen_shows_none(mfx):
    page = _client(mfx).get("/mappings").text
    assert "Units: ng/mL (2)</p>" in page and "Specimen:" not in page


def test_a_proposal_warns_before_confirm_when_some_rows_wont_convert(mixed, run):
    run(mixed.ctx, "map", "propose", "Vitamin D", VITAMIN_D)
    page = _client(mixed).get("/mappings").text
    assert f"2 rows in pmol/L won&#39;t convert under {VITAMIN_D}" in page
    assert "no unit won" not in page  # the text value has no number to convert


def test_confirming_a_name_with_unconvertible_rows_warns_but_still_saves(mixed):
    r = _client(mixed).post("/mappings", data={"key": "vitamin d", "loinc": VITAMIN_D, "action": "confirm"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/mappings?msg=mapped_warn#confirmed"
    assert normalize.load_map(mixed.data_root)["vitamin d"] == VITAMIN_D
    page = _client(mixed).get("/mappings?msg=mapped_warn").text
    assert "The code is saved, but some of the results are in a unit that Diagnoser can&#39;t convert" in page
    assert f"2 rows in pmol/L won&#39;t convert under {VITAMIN_D}" in page
    run_rebuild(mixed.ctx, mixed.cfg)  # the rows now carry the code, and the map still names them
    assert f"2 rows in pmol/L won&#39;t convert under {VITAMIN_D}" in _client(mixed).get("/mappings").text


def test_confirming_a_name_whose_rows_all_convert_gives_no_warning(mfx):
    r = _client(mfx).post("/mappings", data={"key": "vitamin d", "loinc": VITAMIN_D, "action": "confirm"}, headers=POST)
    assert r.headers["location"] == "/mappings?msg=mapped"
    assert "won&#39;t convert" not in _client(mfx).get("/mappings").text


def test_usage_counts_only_numbers_and_follows_the_unit_table():
    def row(unit, specimen=None, has_num=True):
        return mappings.Row("Ferritin", None, unit, specimen, has_num, "pa")

    rows = [row("pmol/L"), row(" pmol/l"), row(None, "Urine"), row("ng/mL"), row("pmol/L", has_num=False)]
    got = mappings.usage(rows, FERRITIN)
    assert got["units"] == [{"label": "pmol/L", "count": 3}, {"label": "", "count": 1}, {"label": "ng/mL", "count": 1}]
    assert got["specimens"] == [{"label": "Urine", "count": 1}]
    assert got["wont_convert"] == [f"2 rows in pmol/L won't convert under {FERRITIN}", f"1 row with no unit won't convert under {FERRITIN}"]
    assert mappings.usage(rows, None)["wont_convert"] == []
    ratio = "1759-0"  # a code whose unit table entry takes a row printed with no unit
    assert "" in normalize.UNITS[ratio][1]
    assert mappings.usage([row("")], ratio)["wont_convert"] == []
    bnp = "30934-4"  # no unit table entry: no row converts
    assert mappings.usage([row("U/L")], bnp)["wont_convert"] == [f"1 row in U/L won't convert under {bnp}"]


def test_a_failure_reading_the_cache_after_the_save_still_reports_it_saved(mixed, monkeypatch):
    real, calls = mappings.page_model, []

    def flaky(root, conn):
        calls.append(1)
        if len(calls) > 1:  # the build after the save, for the warning
            raise OSError("synthetic read failure")
        return real(root, conn)

    monkeypatch.setattr(mappings, "page_model", flaky)
    r = _client(mixed).post("/mappings", data={"key": "vitamin d", "loinc": VITAMIN_D, "action": "confirm"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/mappings?msg=mapped"
    assert len(calls) == 2
    assert normalize.load_map(mixed.data_root)["vitamin d"] == VITAMIN_D


def test_markup_in_a_unit_or_specimen_is_escaped(mfx):
    doc = {"doc_id": DOC2, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-06-01", "pages": 1,
           "lab_results": [{"page": 1, "collected_at": "2025-06-01", "analyte_raw": "Ferritin", "value_raw": "90", "value_num": 90.0,
                            "unit_raw": "<b>u</b>", "specimen": "<b>s</b>"}]}
    (mfx.data_root / "verified" / "pa" / f"{DOC2}.json").write_text(json.dumps(doc), encoding="utf-8")
    run_rebuild(mfx.ctx, mfx.cfg)
    mapped = _client(mfx).post("/mappings", data={"key": "ferritin", "loinc": FERRITIN, "action": "confirm"}, headers=POST)
    assert mapped.headers["location"] == "/mappings?msg=mapped_warn#confirmed"
    page = _client(mfx).get("/mappings").text
    assert "<b>u</b>" not in page and "<b>s</b>" not in page
    assert "&lt;b&gt;u&lt;/b&gt; (1)" in page and "Specimen: &lt;b&gt;s&lt;/b&gt; (1)" in page
    assert f"1 row in &lt;b&gt;u&lt;/b&gt; won&#39;t convert under {FERRITIN}" in page


# ---- a name with a specimen --------------------------------------------------------------

SERUM, URINE = "2345-7", "2350-7"  # glucose in serum or plasma, and in urine
GLUCOSE = [("Serum", "92"), ("plasma", "95"), ("Urine", "3"), (None, "90"), ("Zindle fluid", "50")]


@pytest.fixture
def gfx(mfx):
    """`mfx` plus a report printing glucose in serum, plasma, urine, an unknown specimen and with none recorded."""
    rows = [{"page": 1, "collected_at": f"2025-07-0{n}", "analyte_raw": "Glucose", "value_raw": v, "value_num": float(v), "unit_raw": "mg/dL"}
            | ({"specimen": sp} if sp else {}) for n, (sp, v) in enumerate(GLUCOSE, 1)]
    doc = {"doc_id": DOC2, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-07-01", "pages": 1, "lab_results": rows}
    (mfx.data_root / "verified" / "pa" / f"{DOC2}.json").write_text(json.dumps(doc), encoding="utf-8")
    run_rebuild(mfx.ctx, mfx.cfg)
    return mfx


def _glucose(fx):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return [r[0] for r in conn.execute("SELECT loinc FROM lab_results WHERE doc_id = ? ORDER BY id", (DOC2,))]
    finally:
        conn.close()


def _model(fx):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return mappings.page_model(fx.data_root, conn)
    finally:
        conn.close()


def _save(fx, key, code):
    return _client(fx).post("/mappings", data={"key": key, "loinc": code, "action": "confirm"}, headers=POST)


def test_the_page_lists_a_names_specimens_apart(gfx):
    entry = next(w for w in _model(gfx)["waiting"] if w["key"] == "glucose")
    assert [(c["key"], c["label"], c["count"]) for c in entry["choices"]] == [
        ("glucose|serum or plasma", "Serum or plasma", 2), ("glucose|urine", "Urine", 1), ("glucose|zindle fluid", "Zindle fluid", 1)]
    assert entry["count"] == 5 and entry["unrecorded"] == 1
    page = _client(gfx).get("/mappings").text
    for key in ("glucose", "glucose|serum or plasma", "glucose|urine", "glucose|zindle fluid"):
        assert page.count(f'name="key" value="{key}"') == 1
    assert ("One code here would cover different specimens: Serum or plasma (2), Urine (1), Zindle fluid (1), no specimen recorded (1)"
            in page)


def test_each_specimen_gets_its_own_code_and_the_rest_wait(gfx):
    assert _save(gfx, "glucose|serum or plasma", SERUM).status_code == 303
    assert _save(gfx, "glucose|urine", URINE).status_code == 303
    assert "A code has changed since the last database update" in _client(gfx).get("/mappings").text
    run_rebuild(gfx.ctx, gfx.cfg)
    assert _glucose(gfx) == [SERUM, SERUM, URINE, None, None]
    assert "A code has changed" not in _client(gfx).get("/mappings").text
    entry = next(w for w in _model(gfx)["waiting"] if w["key"] == "glucose")
    assert entry["count"] == 2 and entry["unrecorded"] == 1  # the unknown specimen and the row with none


def test_a_specimen_can_be_split_off_a_name_that_already_has_a_code(gfx):
    before = normalize.load_map(gfx.data_root)
    _save(gfx, "glucose", SERUM)
    run_rebuild(gfx.ctx, gfx.cfg)
    assert _glucose(gfx) == [SERUM] * 5
    page = _client(gfx).get("/mappings").text
    assert "One code covers different specimens: Serum or plasma (2), Urine (1)" in page and 'value="glucose|urine"' in page
    _save(gfx, "glucose|urine", URINE)
    assert normalize.load_map(gfx.data_root) == before | {"glucose": SERUM, "glucose|urine": URINE}
    urine = next(c for c in _model(gfx)["confirmed"] if c["key"] == "glucose|urine")
    assert [u["count"] for u in urine["units"]] == [1]  # counted before the rebuild moves its row
    run_rebuild(gfx.ctx, gfx.cfg)
    assert _glucose(gfx) == [SERUM, SERUM, URINE, SERUM, SERUM]


def test_the_page_refuses_a_specimen_it_didnt_list(gfx):
    r = _save(gfx, "glucose|stool", SERUM)
    assert r.status_code == 422 and "listed" in r.text


def test_propose_for_one_specimen(gfx, run):
    code, out, err = run(gfx.ctx, "map", "propose", "Glucose", URINE, "--specimen", "urine specimen")
    assert code == 0, err
    assert "1 result(s), 0 of them with no specimen recorded" in out and "Glucose" not in out and "rine" not in out
    assert set(mappings.proposals(gfx.data_root)) == {"glucose|urine"}
    run_rebuild(gfx.ctx, gfx.cfg)
    assert _glucose(gfx) == [None] * 5
    page = _client(gfx).get("/mappings").text
    assert page.count(f"Suggested by an AI tool: <code>{URINE}</code>") == 1
    r = _client(gfx).post("/mappings", data={"key": "glucose|urine", "action": "reject"}, headers=POST)
    assert r.headers["location"] == "/mappings?msg=rejected" and mappings.proposals(gfx.data_root) == {}


def test_propose_for_the_name_says_how_many_specimens_it_would_cover(gfx, run):
    code, out, _ = run(gfx.ctx, "map", "propose", "Glucose", SERUM)
    assert code == 0 and "5 result(s), 1 of them with no specimen recorded" in out
    assert "carry 3 different specimens" in out and "--specimen" in out


def test_propose_a_specimen_under_a_name_the_map_already_covers(gfx, run):
    _save(gfx, "glucose", SERUM)
    run_rebuild(gfx.ctx, gfx.cfg)
    code, _, err = run(gfx.ctx, "map", "propose", "Glucose", URINE, "--specimen", "Urine")
    assert code == 0, err
    assert f"Suggested by an AI tool: <code>{URINE}</code>" in _client(gfx).get("/mappings").text
    code, _, err = run(gfx.ctx, "map", "propose", "Glucose", URINE)
    assert code == 2 and "already has a code" in err


def test_propose_refuses_a_specimen_not_in_the_cache_or_holding_an_identifier(gfx, run):
    code, _, err = run(gfx.ctx, "map", "propose", "Glucose", URINE, "--specimen", "stool")
    assert code == 2 and "specimen" in err
    for blank in ("", " - "):
        assert run(gfx.ctx, "map", "propose", "Glucose", URINE, "--specimen", blank)[0] == 2
    code, out, err = run(gfx.ctx, "map", "propose", "Glucose", URINE, "--specimen", f"Urine {OWNER}")
    assert code == 2 and "identifier" in err and OWNER not in out + err
    assert mappings.proposals(gfx.data_root) == {}


def test_clear_lab_names_auto_code_with_undo_and_map_override(fx, run):
    doc_id = "d" * 16
    doc = {
        "doc_id": doc_id, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1,
        "lab_results": [
            {"page": 1, "collected_at": "2025-05-01", "analyte_raw": "Ferritin", "value_raw": "40", "value_num": 40.0, "unit_raw": "ng/mL"},
        ],
    }
    (fx.data_root / "verified" / "pa" / f"{doc_id}.json").write_text(json.dumps(doc), encoding="utf-8")
    confirm_settings(fx)
    map_path = fx.data_root / "mappings" / "loinc_map.json"
    before_map = map_path.read_text(encoding="utf-8")

    # Auto-coded in rebuild with loinc_source='auto', never written to loinc_map.json.
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        assert conn.execute("SELECT loinc, loinc_source FROM lab_results WHERE doc_id = ?", (doc_id,)).fetchall() == [(FERRITIN, "auto")]
    finally:
        conn.close()
    assert map_path.read_text(encoding="utf-8") == before_map

    # Shown under #auto-matched on /mappings.
    c = _client(fx)
    page = c.get("/mappings").text
    assert 'id="auto-matched"' in page and "Not this test" in page and FERRITIN in page

    # Clicking "Not this test" records loinc_auto_undone, marks cache behind, and leaves row uncoded after rebuild.
    r = c.post("/mappings", data={"key": "ferritin", "loinc": FERRITIN, "action": "undo_auto"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/mappings?msg=auto_undone"
    assert ("ferritin", FERRITIN) in normalize.auto_undone(fx.data_root)
    assert "A code has changed since the last database update" in c.get("/mappings").text
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        assert conn.execute("SELECT loinc, loinc_source FROM lab_results WHERE doc_id = ?", (doc_id,)).fetchall() == [(None, None)]
    finally:
        conn.close()

    # Now an agent can propose for it, and the user's explicit map entry always wins (loinc_source='map').
    code, _, err = run(fx.ctx, "map", "propose", "Ferritin", FERRITIN)
    assert code == 0, err
    r = c.post("/mappings", data={"key": "ferritin", "loinc": FERRITIN, "action": "confirm"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/mappings?msg=mapped"
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        assert conn.execute("SELECT loinc, loinc_source FROM lab_results WHERE doc_id = ?", (doc_id,)).fetchall() == [(FERRITIN, "map")]
    finally:
        conn.close()


# ---- the suggestions saved together, and a saved code changed or taken out ----------------

HEMOGLOBIN, LDL = "718-7", "13457-7"
DOC3 = "a" * 16


@pytest.fixture
def sfx(mfx):
    """`mfx` plus a panel: a test with a suggestion per specimen, one for the bare name, and one with none."""
    rows = [("Hemoglobin", "14", "g/dL", "Blood"), ("Total Cholesterol", "180", "mg/dL", None), ("Total Cholesterol", "182", "mg/dL", "Serum"),
            ("Glucose", "90", "mg/dL", None)]
    doc = {"doc_id": DOC3, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-08-01", "pages": 1,
           "lab_results": [{"page": 1, "collected_at": f"2025-08-0{n}", "analyte_raw": name, "value_raw": v, "value_num": float(v), "unit_raw": unit}
                           | ({"specimen": sp} if sp else {}) for n, (name, v, unit, sp) in enumerate(rows, 1)]}
    (mfx.data_root / "verified" / "pa" / f"{DOC3}.json").write_text(json.dumps(doc), encoding="utf-8")
    run_rebuild(mfx.ctx, mfx.cfg)
    return mfx


def _picks(fx):
    return {s["key"]: f"{s['loinc']} {s['key']}" for s in _model(fx)["suggested"]}


def _together(fx, picks):
    return _client(fx).post("/mappings", data={"action": "confirm_suggested", "pick": picks}, headers=POST)


def _by_name(fx):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return conn.execute("SELECT analyte_raw, loinc, loinc_source FROM lab_results WHERE doc_id = ? ORDER BY id", (DOC3,)).fetchall()
    finally:
        conn.close()


def test_the_page_lists_the_suggestions_ticked_with_their_notes(sfx):
    suggested = {s["key"]: s for s in _model(sfx)["suggested"]}
    assert {"hemoglobin|blood", "total cholesterol", "vitamin d"} <= set(suggested)
    assert "total cholesterol|serum or plasma" not in suggested  # the name's own code covers it
    assert [k for k in suggested if k.startswith("glucose")] == ["glucose|(none)"]  # never the bare name, which covers urine too
    assert "assumes blood" in suggested["glucose|(none)"]["note"]
    page = _client(sfx).get("/mappings").text
    form = page[page.index('id="suggested"'):page.index("One at a time")]
    for key, pick in _picks(sfx).items():
        assert f'name="pick" value="{pick}" checked' in form
        assert html.escape(suggested[key]["note"], quote=True).replace("&quot;", "&#34;").replace("&#x27;", "&#39;") in form
    assert "autofocus" not in page  # the page opens on the list, not on the first name below it


def test_one_button_saves_the_ticked_suggestions_and_updates_the_database(sfx):
    before, picks = normalize.load_map(sfx.data_root), _picks(sfx)
    left = picks.pop("vitamin d")  # unticked
    r = _together(sfx, list(picks.values()))
    assert r.status_code == 303 and r.headers["location"] == "/mappings?msg=mapped_all"
    assert normalize.load_map(sfx.data_root) == before | {k: v.split(" ")[0] for k, v in picks.items()}
    assert [(name, bool(code), src) for name, code, src in _by_name(sfx)] == [
        ("Hemoglobin", True, "map"), ("Total Cholesterol", True, "map"), ("Total Cholesterol", True, "map"), ("Glucose", True, "map")]
    assert _by_name(sfx)[0][1] == HEMOGLOBIN
    assert _codes(sfx) == [None, None]
    assert list(_picks(sfx).values()) == [left]
    page = _client(sfx).get("/mappings?msg=mapped_all").text
    assert "The ticked codes are saved" in page and "A code has changed since" not in page


def test_only_what_the_page_suggests_can_be_saved_together(sfx):
    before = normalize.load_map(sfx.data_root)
    for bad in ([], [f"{LDL} hemoglobin|blood"], [f"{HEMOGLOBIN} glucose"], ["nonsense"]):
        r = _together(sfx, bad)
        assert r.status_code == 422 and "Not saved" in r.text and normalize.load_map(sfx.data_root) == before
    good = _picks(sfx)["hemoglobin|blood"]
    r = _together(sfx, [good, f"{LDL} total cholesterol"])  # the second is from a page loaded before the suggestions changed
    assert r.headers["location"] == "/mappings?msg=mapped_some"
    assert normalize.load_map(sfx.data_root) == before | {"hemoglobin|blood": HEMOGLOBIN}


def test_a_proposal_or_a_code_turned_down_before_stays_out_of_the_list(sfx, run):
    code = _picks(sfx)["vitamin d"].split(" ")[0]
    assert run(sfx.ctx, "map", "propose", "Vitamin D", code)[0] == 0
    assert "vitamin d" not in _picks(sfx)  # answered on its own
    r = _client(sfx).post("/mappings", data={"key": "vitamin d", "action": "reject"}, headers=POST)
    assert r.headers["location"] == "/mappings?msg=rejected"
    assert "vitamin d" not in _picks(sfx)  # the same code, turned down
    assert next(w for w in _model(sfx)["waiting"] if w["key"] == "vitamin d")["every"]["suggestion"]  # still there one at a time


def test_an_undone_automatic_match_isnt_offered_again_with_the_rest(sfx):
    doc = {"doc_id": DOC2, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1,
           "lab_results": [{"page": 1, "collected_at": "2025-05-01", "analyte_raw": "Ferritin", "value_raw": "40", "value_num": 40.0, "unit_raw": "ng/mL"}]}
    (sfx.data_root / "verified" / "pa" / f"{DOC2}.json").write_text(json.dumps(doc), encoding="utf-8")
    run_rebuild(sfx.ctx, sfx.cfg)
    _client(sfx).post("/mappings", data={"key": "ferritin", "loinc": FERRITIN, "action": "undo_auto"}, headers=POST)
    assert "ferritin" in {w["key"] for w in _model(sfx)["waiting"]} and "ferritin" not in _picks(sfx)


def _take_out(fx, key, saved):
    return _client(fx).post("/mappings", data={"key": key, "saved": saved, "loinc": "", "action": "remove"}, headers=POST).headers["location"]


def test_a_code_taken_out_isnt_offered_again_with_the_rest(sfx):
    pick = _picks(sfx)["hemoglobin|blood"]
    _together(sfx, [pick])
    assert _take_out(sfx, "hemoglobin|blood", HEMOGLOBIN) == "/mappings?msg=unmapped#confirmed"
    assert "hemoglobin|blood" not in _picks(sfx)  # before the database is updated, and after
    run_rebuild(sfx.ctx, sfx.cfg)
    assert "hemoglobin|blood" not in _picks(sfx) and "total cholesterol" in _picks(sfx)
    assert _together(sfx, [pick]).status_code == 422
    assert "hemoglobin" in {w["key"] for w in _model(sfx)["waiting"]}  # still there, one at a time


def test_another_specimens_code_taken_out_counts_before_the_database_is_updated(mfx):
    """Its rows wait again, so one code for the name can't be saved over them as if they weren't there."""
    rows = [("14", "g/dL", "Blood"), ("0.1", "g/dL", "Urine"), ("13", "g/dL", None)]
    doc = {"doc_id": DOC3, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-08-01", "pages": 1,
           "lab_results": [{"page": 1, "collected_at": f"2025-08-0{n}", "analyte_raw": "Hemoglobin", "value_raw": v, "value_num": float(v), "unit_raw": u}
                           | ({"specimen": sp} if sp else {}) for n, (v, u, sp) in enumerate(rows, 1)]}
    (mfx.data_root / "verified" / "pa" / f"{DOC3}.json").write_text(json.dumps(doc), encoding="utf-8")
    run_rebuild(mfx.ctx, mfx.cfg)  # the page lists the name once its document is in the database
    assert _save(mfx, "hemoglobin|urine", "725-2").status_code == 303
    run_rebuild(mfx.ctx, mfx.cfg)
    assert "hemoglobin" in _picks(mfx)  # the urine row has its own code, so one for the rest is safe
    assert _by_name(mfx)[1] == ("Hemoglobin", "725-2", "map")
    _take_out(mfx, "hemoglobin|urine", "725-2")
    assert next(w for w in _model(mfx)["waiting"] if w["key"] == "hemoglobin")["count"] == 3
    assert "hemoglobin" not in _picks(mfx)
    _together(mfx, list(_picks(mfx).values()))
    assert _by_name(mfx)[1] == ("Hemoglobin", None, None)


def test_a_changed_code_shows_its_rows_and_their_units_before_the_database_is_updated(sfx):
    _together(sfx, [_picks(sfx)["total cholesterol"]])
    r = _save(sfx, "total cholesterol", HEMOGLOBIN)
    assert r.headers["location"] == "/mappings?msg=mapped_warn#confirmed"
    entry = next(c for c in _model(sfx)["confirmed"] if c["key"] == "total cholesterol")
    assert entry["wont_convert"] == [f"2 rows in mg/dL won't convert under {HEMOGLOBIN}"]


def test_pressing_the_button_twice_is_no_error(sfx):
    picks = list(_picks(sfx).values())
    assert _together(sfx, picks).headers["location"] == _together(sfx, picks).headers["location"] == "/mappings?msg=mapped_all"


def test_a_name_that_mixes_specimens_says_so_in_the_list(sfx):
    doc = {"doc_id": DOC2, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1,
           "lab_results": [{"page": 1, "collected_at": "2025-05-01", "analyte_raw": "Total Cholesterol", "value_raw": "180", "value_num": 180.0,
                            "unit_raw": "mg/dL", "specimen": "Blood"}]}
    (sfx.data_root / "verified" / "pa" / f"{DOC2}.json").write_text(json.dumps(doc), encoding="utf-8")
    run_rebuild(sfx.ctx, sfx.cfg)
    offered = {s["key"]: s["mix"] for s in _model(sfx)["suggested"]}
    page = _client(sfx).get("/mappings").text
    form = page[page.index('id="suggested"'):page.index("One at a time")]
    assert offered["total cholesterol"] and "One code for different specimens: " in form
    assert not offered["hemoglobin|blood"]


def test_a_busy_database_still_saves_the_codes_and_says_so(sfx):
    state = ServeState(ctx=sfx.ctx, port=PORT, mode="fixtures")
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert state.run_lock.acquire(blocking=False)
    try:
        r = client.post("/mappings", data={"action": "confirm_suggested", "pick": [_picks(sfx)["hemoglobin|blood"]]}, headers=POST)
    finally:
        state.run_lock.release()
    assert r.status_code == 303 and normalize.load_map(sfx.data_root)["hemoglobin|blood"] == HEMOGLOBIN
    page = client.get(r.headers["location"]).text
    assert "the database refresh was skipped" in page and "A code has changed since" in page


def test_a_saved_code_can_be_changed_or_taken_out_on_the_page(mfx):
    before = normalize.load_map(mfx.data_root)
    _save(mfx, "vitamin d", VITAMIN_D)
    page = _client(mfx).get("/mappings").text
    assert f'name="saved" value="{VITAMIN_D}"' in page and "Take this code out" in page
    assert _save(mfx, "vitamin d", "1989-3").headers["location"] == "/mappings?msg=mapped"
    assert normalize.load_map(mfx.data_root) == before | {"vitamin d": "1989-3"}

    def take_out(saved):
        return _client(mfx).post("/mappings", data={"key": "vitamin d", "saved": saved, "loinc": "", "action": "remove"}, headers=POST).headers["location"]

    assert take_out(VITAMIN_D) == "/mappings?msg=unchanged#confirmed"  # a page loaded before the change
    assert normalize.load_map(mfx.data_root)["vitamin d"] == "1989-3"
    assert take_out("1989-3") == "/mappings?msg=unmapped#confirmed"
    assert normalize.load_map(mfx.data_root) == before
    run_rebuild(mfx.ctx, mfx.cfg)
    assert _codes(mfx) == [None, None]


# ---- a code for rows with no recorded specimen only ----------------------------------------

BLANK = "glucose|(none)"
DOC4 = "b" * 16


def _report(fx, doc_id, *rows, **more):
    """A verified report of (name, value, unit, specimen) rows, and the database updated. A value that isn't a number is kept as text."""
    labs = [{"page": 1, "collected_at": "2025-08-01", "analyte_raw": name, "value_raw": v, "unit_raw": unit}
            | ({"value_num": float(v)} if v.replace(".", "", 1).isdigit() else {"value_text": v}) | ({"specimen": sp} if sp else {})
            for name, v, unit, sp in rows]
    doc = {"doc_id": doc_id, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-08-01", "pages": 1, "lab_results": labs} | more
    (fx.data_root / "verified" / "pa" / f"{doc_id}.json").write_text(json.dumps(doc), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)


def _coded(fx, doc_id):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return [r[0] for r in conn.execute("SELECT loinc FROM lab_results WHERE doc_id = ? ORDER BY id", (doc_id,))]
    finally:
        conn.close()


def _glucose_entry(fx):
    return next(w for w in _model(fx)["waiting"] if w["key"] == "glucose")


def test_a_shared_name_with_no_specimen_is_suggested_never_applied_and_never_reaches_urine(mfx):
    _report(mfx, DOC3, ("Glucose", "90", "mg/dL", None), ("Sodium", "140", "mmol/L", None))
    assert _coded(mfx, DOC3) == [None, None]  # nothing is applied without the owner
    picks = _picks(mfx)
    assert picks[BLANK] == f"{SERUM} {BLANK}" and "sodium|(none)" in picks and "glucose" not in picks
    page = _client(mfx).get("/mappings").text
    assert "assumes blood" in page and "One code for Glucose, any specimen" in page
    assert _together(mfx, [picks[BLANK]]).headers["location"] == "/mappings?msg=mapped_all"
    assert _coded(mfx, DOC3) == [SERUM, None]
    entry = next(c for c in _model(mfx)["confirmed"] if c["key"] == BLANK)
    assert entry["specimen"] == "not recorded" and entry["units"] == [{"label": "mg/dL", "count": 1}]
    _report(mfx, DOC4, ("Glucose", "3", "mg/dL", "Urine"), ("Glucose", "4", "mg/dL", "Urine, random"), ("Glucose", "95", "mg/dL", "None"))
    assert _coded(mfx, DOC4) == [None, None, None]  # any printed specimen, even the word "None", keeps the code off
    assert _take_out(mfx, BLANK, SERUM) == "/mappings?msg=unmapped#confirmed"
    run_rebuild(mfx.ctx, mfx.cfg)
    assert _coded(mfx, DOC3) == [None, None] and BLANK not in _picks(mfx)


@pytest.mark.parametrize("line, more", [
    (("Specific Gravity", "1.02", "", None), {}), (("Leukocyte Esterase", "Negative", "", None), {}), (("WBC", "3", "/HPF", None), {}),
    (("Protein", "Trace", "", None), {}), (("Microalbumin", "5", "mg/L", None), {}), (("Creatinine, Ur", "90", "mg/dL", None), {}),
    (("Protein", "12", "mg/dL", None), {}), (("Albumin", "12", "mg/L", None), {}), (("Prot/Creat Ratio", "130", "mg/g", None), {}),
    (("WBC, Synovial", "9", "K/uL", None), {}), (("Cocaine Metabolite", "Negative", "", None), {}),
    (("Sodium", "140", "mmol/L", None), {"notes": [{"page": 1, "section": "Pleural fluid analysis", "text": "Cloudy."}]}),
    (("Sodium", "140", "mmol/L", None), {"susceptibilities": [{"page": 1, "organism": "Escherichia coli", "specimen": "Urine", "antibiotic": "Ampicillin", "result": "S"}]}),
    (("Volume", "3", "mL", "Semen"), {}), (("Sodium", "140", "mmol/L", None), {"notes": [{"page": 1, "section": "Urinalysis", "text": "Clean catch."}]}),
    (("Sodium", "140", "mmol/L", None), {"cultures": [{"page": 1, "test": "Urine culture", "result": "No growth"}]}),
])
def test_a_report_that_shows_another_sample_gets_no_suggestion_and_no_code(mfx, line, more):
    _report(mfx, DOC3, ("Glucose", "90", "mg/dL", None))
    _together(mfx, [_picks(mfx)[BLANK]])
    _report(mfx, DOC4, ("Glucose", "100", "mg/dL", None), line, **more)
    assert _coded(mfx, DOC3) == [SERUM] and _coded(mfx, DOC4)[0] is None  # the saved code leaves the later urinalysis out
    entry = _glucose_entry(mfx)
    assert entry["count"] == 1 and entry["blank"] is None and entry["every_first"] and not entry["every"]["suggestion"]
    assert not any(k.startswith("glucose") for k in _picks(mfx))
    assert "1 result(s) record no specimen, on a report that also shows urine" in _client(mfx).get("/mappings").text


def test_a_serum_panel_beside_a_row_with_no_specimen_is_no_sign_of_urine(mfx):
    _report(mfx, DOC3, ("Glucose", "90", "mg/dL", None), ("Sodium", "140", "mmol/L", "Serum"), ("WBC", "6", "K/uL", "Whole blood"))
    assert BLANK in _picks(mfx)


def test_the_name_with_no_specimen_can_be_typed_by_hand_and_its_own_code_wins_over_the_names(mfx):
    _report(mfx, DOC3, ("Glucose", "90", "mg/dL", None), ("Glucose", "91", "mg/dL", "Zindle fluid"))
    assert BLANK not in _picks(mfx)  # a sample Diagnoser doesn't know: unsure, so nothing
    assert _save(mfx, BLANK, SERUM).status_code == 422
    _report(mfx, DOC4, ("Glucose", "90", "mg/dL", None))
    assert _save(mfx, "glucose", URINE).status_code == 303 and _save(mfx, "sodium|(none)", SERUM).status_code == 422
    normalize_map = normalize.load_map(mfx.data_root) | {BLANK: SERUM}
    (mfx.data_root / "mappings" / "loinc_map.json").write_text(normalize.dump_map(normalize_map), encoding="utf-8")
    run_rebuild(mfx.ctx, mfx.cfg)
    assert _coded(mfx, DOC3) == [URINE, URINE] and _coded(mfx, DOC4) == [SERUM]


def test_rows_held_for_review_keep_the_code_off_until_they_are_checked(mfx):
    _report(mfx, DOC3, ("Glucose", "90", "mg/dL", None))
    conn = sqlite3.connect(mfx.ctx.cache_db)
    try:
        assert BLANK in {s["key"] for s in mappings.page_model(mfx.data_root, conn)["suggested"]}
        normalize_map = normalize.load_map(mfx.data_root) | {BLANK: SERUM}
        (mfx.data_root / "mappings" / "loinc_map.json").write_text(normalize.dump_map(normalize_map), encoding="utf-8")
        for held, code in ((1, None), (0, SERUM)):  # the held row could be "Creatinine, Urine"
            conn.execute("UPDATE documents SET held_rows = ? WHERE doc_id = ?", (held, DOC3))
            conn.row_factory = sqlite3.Row
            normalize.apply(conn, mfx.data_root)
            conn.row_factory = None
            assert conn.execute("SELECT loinc FROM lab_results WHERE doc_id = ?", (DOC3,)).fetchone()[0] == code
            assert ("glucose" in {w["key"] for w in mappings.page_model(mfx.data_root, conn)["waiting"]}) == bool(held)
    finally:
        conn.close()


def test_a_count_in_a_unit_urine_prints_too_is_left_out_of_a_saved_code(mfx):
    _report(mfx, DOC3, ("WBC", "6", "K/uL", None))
    _together(mfx, [_picks(mfx)["wbc|(none)"]])
    _report(mfx, DOC4, ("WBC", "12", "/uL", None))
    assert _coded(mfx, DOC3) == ["6690-2"] and _coded(mfx, DOC4) == [None]


def test_a_name_saved_for_any_specimen_can_still_get_a_code_for_no_specimen(mfx, run):
    _report(mfx, DOC3, ("Glucose", "90", "mg/dL", None), ("Sodium", "140", "mmol/L", "Serum"))
    _save(mfx, "glucose", URINE)
    run_rebuild(mfx.ctx, mfx.cfg)
    assert run(mfx.ctx, "map", "propose", "Glucose", SERUM, "--no-specimen")[0] == 0
    page = _client(mfx).get("/mappings").text
    assert f'name="key" value="{BLANK}"' in page and "Turn it down" in page
    assert _save(mfx, BLANK, SERUM).status_code == 303
    run_rebuild(mfx.ctx, mfx.cfg)
    assert _coded(mfx, DOC3)[0] == SERUM


def test_propose_for_rows_with_no_specimen(mfx, run):
    _report(mfx, DOC3, ("Glucose", "90", "mg/dL", None), ("Sodium", "140", "mmol/L", "Serum"))
    code, out = run(mfx.ctx, "map", "propose", "Glucose", SERUM, "--no-specimen")[:2]
    assert code == 0 and "1 result(s), 1 of them with no specimen recorded" in out
    assert mappings.proposals(mfx.data_root)[BLANK]["loinc"] == SERUM and BLANK not in _picks(mfx)  # answered on its own
    assert f'name="key" value="{BLANK}"' in _client(mfx).get("/mappings").text
    assert run(mfx.ctx, "map", "propose", "Sodium", "2951-2", "--no-specimen")[0] != 0
    assert _save(mfx, BLANK, SERUM).status_code == 303
    run_rebuild(mfx.ctx, mfx.cfg)
    assert _coded(mfx, DOC3)[0] == SERUM
