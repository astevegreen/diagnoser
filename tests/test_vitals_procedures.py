"""Vital signs, vaccinations and procedures, from the reading to the owner's pages and the agents' views.

What matters most: nothing planned, refused or not done reads as done; a date keeps the precision printed; a blood
pressure is split only when it is plainly one; records verified before any of this are unchanged."""

import json
import sqlite3

import pytest
from conftest import confirm_settings
from dx_scenario import ISSUE, TODAY, rebuild, scenario
from test_measurements import FETAL_ROWS, POST, _client, _form, _page, _row, _save, _text, _verified

from diagnoser import (
    contract, differential_record, evidence, extract, fhir, followups, inventory, issue_timeline, issues,
    measurements, missing_records, possibilities, query, records, review_files, review_record, review_save,
    review_screen, rowkey, trends,
)
from diagnoser.checks import check_event_lines, check_events, check_measurements
from diagnoser.dates import date_precision, is_ahead, read_event_date
from diagnoser.errors import UserError
from diagnoser.fixtures import CLINICIAN, OWNER, _digital_pdf, fhir_bundle, write_demo_visit
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild
from diagnoser.scrub import Scrubber
from diagnoser.serve import search
from diagnoser.transcribe import FakeTranscriber

VISIT, OLD, LATER = "d0000000000000e1", "d0000000000000e2", "d0000000000000e3"
BP = {"kind": "vital_sign", "name": "Blood pressure"}


def _bp(value, **more):
    return {"page": 1, "kind": "vital_sign", "name": "BP", "value_raw": value} | more


def _vital(name="Pulse", value="64", unit="bpm", day="2024-04-22", **more):
    return _row(name, value, unit, day, kind="vital_sign", site=None, method=None, **more)


def _dose(vaccine="Tdap", status="given", **more):
    return {"page": 1, "vaccine": vaccine, "status": status} | more


def _proc(name="Colonoscopy", status="done", **more):
    return {"page": 1, "name": name, "status": status} | more


# ---- the blood pressure ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("value, halves", [
    ("128/82", ["128", "82"]), ("128 / 82", ["128", "82"]), ("128/82 mmHg", ["128", "82"]), ("128/82/70", None), ("128", None), ("<90/60", None),
    ("90/<60", None), ("82/128", None), ("128/", None), ("128/82, 130/84", None), ("120-130/80", None), ("128.5/82", None), ("not taken", None), (None, None),
])
def test_only_two_plain_whole_numbers_are_split(value, halves):
    row = _bp(value, unit_raw="mmHg", site="Left arm")
    got = measurements.split_pressure(row)
    if halves is None:
        assert got == [row]
    else:
        assert [(r["name"], r["value_raw"], r["value_num"], r["site"]) for r in got] == [
            ("BP, systolic", halves[0], float(halves[0]), "Left arm"), ("BP, diastolic", halves[1], float(halves[1]), "Left arm")]


@pytest.mark.parametrize("kind, name", [("other", "BP"), ("vital_sign", "Visual acuity"), ("vital_sign", "BP, systolic"), ("body_composition", "Ratio")])
def test_a_pair_that_is_not_a_blood_pressure_stays_whole(kind, name):
    row = _bp("120/80", kind=kind, name=name)
    assert measurements.split_pressure(row) == [row]


def test_a_printed_pair_range_and_flag_are_neither_halfs_own():
    for r in measurements.split_pressure(_bp("142/91", ref_text="<120/80", ref_high=120.0, flag="H")):
        assert "ref_high" not in r and "flag" not in r and r["ref_text"] == "<120/80; flag printed for the pair: H"


@pytest.mark.parametrize("line, clean", [
    ("BP 128/82 mmHg", True), ("BP 128/83 mmHg", False), ("BP 128/82/70", False), ("BP <128/82", False), ("BP 1128/82", False), ("BP 128/820", False),
])
def test_the_check_compares_the_pair_as_printed(line, clean):
    item = {"page": 1, "kind": "vital_sign", "name": "BP", "value": "128/82", "unit": None, "site": None, "section": None, "ref_range": None, "flag": None}
    assert (check_measurements([item], _page(line), []) == []) is clean


# ---- dates -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("printed, kept, precision", [
    ("2019", "2019", "year"), ("05/2019", "2019-05", "month"), ("May 2019", "2019-05", "month"), ("2019-05", "2019-05", "month"),
    ("May 4, 2019", "2019-05-04", "day"), ("05/04/2019", "2019-05-04", "day"), ("Spring 2019", "Spring 2019", None), ("2019-13", "2019-13", None),
])
def test_a_date_keeps_the_precision_printed(printed, kept, precision):
    got = read_event_date(printed)[0]
    assert (got, date_precision(got)) == (kept, precision)


def test_a_partial_date_is_ahead_only_when_all_of_it_is():
    assert not is_ahead("2024", "2024-06-01") and not is_ahead("2024-06", "2024-06-01") and is_ahead("2025", "2024-06-01") and is_ahead("2024-07", "2024-06-01")


# ---- the reading -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("extra", [{"lot_number": "X1"}, {"given_by": "someone"}])
def test_the_contract_has_no_place_for_a_lot_number_or_a_person(extra):
    with pytest.raises(UserError):
        contract.validate({"doc_type": "visit_note", "immunizations": [{"page": 1, "vaccine": "Tdap", "status": "given"} | extra]})


@pytest.mark.parametrize("table, row", [("immunizations", {"vaccine": "Tdap"}), ("procedures", {"name": "Colonoscopy"})])
def test_a_row_must_say_whether_it_happened(table, row):
    with pytest.raises(UserError):
        contract.validate({"doc_type": "visit_note", table: [{"page": 1} | row]})


def test_a_date_is_kept_only_for_what_happened():
    rec = extract.to_record(contract.validate({"doc_type": "visit_note", "immunizations": [
        {"page": 1, "vaccine": "Tdap", "status": "given", "given_at": "2019"}, {"page": 1, "vaccine": "Influenza", "status": "not_given", "given_at": "10/01/2024"},
    ], "procedures": [
        {"page": 1, "name": "Colonoscopy", "status": "planned", "done_at": "05/2027"}, {"page": 1, "name": "Appendectomy", "status": "done", "done_at": "May 2004"},
        {"page": 1, "name": "Skin biopsy", "status": "not_done", "done_at": "2020"}]}), Scrubber([]))
    assert [(r["status"], r.get("given_at")) for r in rec["immunizations"]] == [("given", "2019"), ("not_given", None)]
    assert [(r["status"], r.get("done_at")) for r in rec["procedures"]] == [("planned", None), ("done", "2004-05"), ("not_done", None)]
    records.check_document(VISIT, {"doc_id": VISIT, "source_kind": "digital", "pages": 1} | rec)


@pytest.mark.parametrize("table, row", [
    ("immunizations", {"vaccine": "Tdap", "status": "not_given", "given_at": "2019"}), ("procedures", {"name": "x", "status": "planned", "done_at": "2019"}),
    ("procedures", {"name": "x"}), ("procedures", {"name": "x", "status": "maybe"}),
])
def test_a_verified_file_that_dates_what_never_happened_is_refused(table, row):
    with pytest.raises(UserError):
        records.check_document(VISIT, {"doc_id": VISIT, "source_kind": "digital", "pages": 1, table: [{"page": 1} | row]})


def _checks(table, page, **row):
    base = {"immunizations": {"page": 1, "vaccine": "Tdap", "status": "given", "given_at": None},
            "procedures": {"page": 1, "name": "Colonoscopy", "status": "done", "done_at": None}}[table]
    return [c.kind for c in check_events(table, [base | row], _page(*page))]


def test_words_that_say_it_did_not_happen_are_marked():
    assert _checks("immunizations", ["Tdap 2019"], given_at="2019") == []
    assert _checks("immunizations", ["Tdap declined by patient"]) == ["may_not_have_happened"]
    assert _checks("procedures", ["Colonoscopy scheduled for May"]) == ["may_not_have_happened"]
    assert _checks("procedures", ["Colonoscopy scheduled for May"], status="planned") == []
    assert _checks("procedures", ["Something else"]) == ["name_not_on_page"]


def test_a_date_with_more_or_less_than_the_page_prints_is_marked():
    assert _checks("immunizations", ["Tdap 2019"], given_at="01/01/2019") == ["date_not_printed"]
    assert _checks("immunizations", ["Tdap 05/04/2019"], given_at="05/04/2019") == []
    assert _checks("procedures", ["Colonoscopy May 2019"], done_at="05/2019") == []
    assert "date_ahead" in _checks("procedures", ["Colonoscopy 2999"], done_at="2999")
    assert "date_left_out" in _checks("procedures", ["Colonoscopy 2024"], status="planned", done_at="2024")
    for line in ("Tdap due", "Tdap overdue", "Tdap offered today", "No prior Tdap"):
        assert _checks("immunizations", [line]) == ["may_not_have_happened"], line
    assert _checks("immunizations", ["Tdap 2019, next due 2029"], given_at="2019") == []
    assert _checks("immunizations", ["Tdap due to injury"]) == _checks("immunizations", ["Tdap given, no prior reactions"]) == []
    assert check_event_lines("procedures", {"name": "Colonoscopy", "status": "done", "done_at": None}, "- Colonoscopy: **cancelled**") == ["may_not_have_happened"]


VISIT_TEXT = ["Synthetic Visit Note", "Visit Date: 04/22/2024", "Patient: " + OWNER, "Blood pressure 128/82 mmHg", "Pulse 64 bpm", "Tdap 2019", "Influenza declined",
              "Appendectomy 2004", "Colonoscopy planned"]
VISIT_REPLY = {"doc_type": "visit_note", "doc_date": "2024-04-22", "measurements": [
    {"page": 1, **BP, "value": "128/82", "unit": "mmHg", "setting": "clinic"}, {"page": 1, "kind": "vital_sign", "name": "Pulse", "value": "64", "unit": "bpm"},
], "immunizations": [
    {"page": 1, "vaccine": "Tdap", "status": "given", "given_at": "2019"}, {"page": 1, "vaccine": "Influenza", "status": "not_given"},
], "procedures": [
    {"page": 1, "name": "Appendectomy", "status": "done", "done_at": "2004"}, {"page": 1, "name": "Colonoscopy", "status": "planned"},
]}


def _stage(fx, reply):
    path = fx.cfg.raw_roots["pa1"] / "visits" / "visit.pdf"
    path.parent.mkdir()
    _digital_pdf(path, "\n".join(VISIT_TEXT))
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    rep = extract.run_extract(fx.cfg, FakeTranscriber({sha: reply}), [sha[:16]])
    assert rep.staged == 1, rep.problems
    return sha[:16], json.loads((fx.data_root / "staging" / "pa" / f"{sha[:16]}.json").read_text(encoding="utf-8")), rep


@pytest.fixture
def staged(fx):
    return fx, _stage(fx, VISIT_REPLY)[0]


def test_a_visit_note_is_read_checked_split_and_staged(fx):
    _, s, rep = _stage(fx, VISIT_REPLY)
    assert s["checks"] == [] and rep.event_rows == 4
    assert [(m["name"], m["value_raw"], m.get("setting")) for m in s["record"]["measurements"]] == [
        ("Blood pressure, systolic", "128", "clinic"), ("Blood pressure, diastolic", "82", "clinic"), ("Pulse", "64", None)]


def test_what_the_check_says_of_a_pressure_and_of_the_rows_after_it_stays_with_them(fx):
    reply = VISIT_REPLY | {"measurements": [VISIT_REPLY["measurements"][0] | {"value": "129/82"}, VISIT_REPLY["measurements"][1] | {"value": "46"}]}
    _, s, _ = _stage(fx, reply)
    assert {c["index"] for c in s["checks"] if c["table"] == "measurements"} == {0, 1, 2}


# ---- the review screen -------------------------------------------------------------------------------------------


def test_the_screen_shows_each_status_and_keeps_a_year_a_year(staged):
    fx, doc_id = staged
    model = review_screen.screen(fx.data_root, "pa", doc_id)
    rows = {g["table"]: [r["values"] for r in g["rows"]] for g in model["others"]}
    assert [r["given_at"] for r in rows["immunizations"]] == ["2019", ""] and [r["status"] for r in rows["procedures"]] == ["done", "planned"]
    html = _client(fx).get(f"/review/pa/{doc_id}").text
    assert "Vaccinations" in html and 'name="imm-0-given_at_partial"' in html and "2019-01-01" not in html
    review_save.verify(fx.data_root, "pa", doc_id, _form(model), "desktop")
    rec = _verified(fx, doc_id)
    assert rec["immunizations"][0]["given_at"] == "2019" and "given_at" not in rec["immunizations"][1] and len(rec["measurements"]) == 3


def test_rows_can_be_corrected_dropped_and_added(staged):
    fx, doc_id = staged
    form = _form(review_screen.screen(fx.data_root, "pa", doc_id)) | {
        "imm-1-drop": "on", "proc-1-status": "not_done",
        "immadd-0-at": "1", "immadd-0-vaccine": "Hepatitis B", "immadd-0-status": "given", "immadd-0-given_at_partial": "2010-05",
        "procadd-0-at": "1", "procadd-0-name": "Skin biopsy", "procadd-0-status": "planned",
        "measadd-0-at": "1", "measadd-0-kind": "vital_sign", "measadd-0-name": "BP", "measadd-0-value_raw": "118/74", "measadd-0-setting": "home"}
    review_save.verify(fx.data_root, "pa", doc_id, form, "desktop")
    rec = _verified(fx, doc_id)
    assert [(r["vaccine"], r.get("given_at")) for r in rec["immunizations"]] == [("Tdap", "2019"), ("Hepatitis B", "2010-05")]
    assert [(r["name"], r["status"]) for r in rec["procedures"]] == [("Appendectomy", "done"), ("Colonoscopy", "not_done"), ("Skin biopsy", "planned")]
    home = [m for m in rec["measurements"] if m.get("setting") == "home"]
    assert [(m["name"], m["value_num"]) for m in home] == [("BP, systolic", 118), ("BP, diastolic", 74)]
    assert all("measured_at" not in m for m in home)  # a home reading was taken some other day
    run_rebuild(fx.ctx, fx.cfg)


def test_a_row_marked_home_gives_back_the_date_the_screen_offered(staged):
    fx, doc_id = staged
    form = _form(review_screen.screen(fx.data_root, "pa", doc_id))
    assert form["meas-2-measured_at"] == "2024-04-22"
    s = review_files.load(fx.data_root, "pa", doc_id)

    def dates(**change):
        rec = review_record.verified_record(s, form | {k.replace("_", "-", 2): v for k, v in change.items()}, "desktop", "2024-05-01T00:00:00Z")
        return [m.get("measured_at") for m in rec["measurements"]]

    assert dates() == ["2024-04-22"] * 3
    assert dates(meas_2_setting="home") == ["2024-04-22", "2024-04-22", None]
    assert dates(meas_2_setting="home", meas_2_measured_at="2024-04-20")[2] == "2024-04-20"


@pytest.mark.parametrize("change, words", [
    ({"imm-0-status": "not_given"}, "has a date but isn't marked given"), ({"proc-0-status": "maybe"}, "pick a status"), ({"proc-0-done_at_partial": "2999"}, "in the future"),
    ({"proc-0-done_at_partial": "Spring"}, "YYYY"), ({"imm-0-vaccine": ""}, "vaccin"), ({"imm-0-given_where": f"Clinic of {OWNER}"}, "identifier"),
    ({"meas-0-setting": "car"}, "clinic, home or not stated"),
])
def test_a_bad_row_is_refused(staged, change, words):
    fx, doc_id = staged
    form = _form(review_screen.screen(fx.data_root, "pa", doc_id))
    form |= {f"{k}_partial": form.pop(k) for k in ("imm-0-given_at", "proc-0-done_at")}
    with pytest.raises(UserError, match=words) as exc:
        review_save.verify(fx.data_root, "pa", doc_id, form | change, "desktop")
    assert OWNER not in str(exc.value) and not review_files.verified_path(fx.data_root, "pa", doc_id).exists()


# ---- old files, row keys and old caches --------------------------------------------------------------------------


def test_older_records_keep_their_row_keys(fx):
    old = {"doc_id": OLD, "revision": 1, "lab_results": [{"page": 1, "analyte_raw": "TSH", "value_raw": "2.1"}]}
    assert rowkey.stamp(old) == rowkey.stamp(old | {"immunizations": [], "procedures": []}) == "1-fb3e6ec9"
    row = _row()
    now = row | {"setting": None, "position": None}
    assert rowkey.prints([row]) == rowkey.prints([now])  # an empty new column changes no key
    _save(fx, OLD, measurements=[row], notes=[{"page": 1, "text": "Before any of this."}])
    before = rowkey.keys(_verified(fx, OLD), "measurements")
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert (counts["immunizations"], counts["procedures"], counts["measurements"]) == (0, 0, 1)
    conn = sqlite3.connect(fx.ctx.cache_db)
    assert [r[0] for r in conn.execute("SELECT key FROM row_keys WHERE tbl = 'measurements'")] == before
    conn.close()


@pytest.fixture
def old_cache(fx):
    """A cache from before the tables and the two columns."""
    write_demo_visit(fx)
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    with conn:
        cols = ", ".join(r[1] for r in conn.execute("PRAGMA table_info(measurements)") if r[1] not in ("setting", "position"))
        for sql in ("DROP TABLE immunizations", "DROP TABLE procedures", f"CREATE TABLE m2 AS SELECT {cols} FROM measurements", "DROP TABLE measurements",
                    "ALTER TABLE m2 RENAME TO measurements"):
            conn.execute(sql)
    conn.close()
    return fx


def test_the_pages_and_doc_open_on_an_older_cache(old_cache):
    c = _client(old_cache)
    page = c.get("/trends?profile=pa")
    assert page.status_code == 200 and "5 measured" in page.text
    got = query.document(old_cache.ctx.cache_db, "d00000000000000d", Scrubber([]))
    assert len(got["measurements"]) == 5 and "setting" not in got["measurements"][0] and "procedures" not in got
    assert c.post("/search", data={"q": "colonoscopy", "profile": "pa"}, headers=POST).status_code == 200
    name = got["measurements"][0]["name"]
    found = _text(c.post("/search", data={"q": name, "profile": "pa"}, headers=POST).text)
    assert name in found and "Measurements: it couldn't be read" not in found


def test_the_timeline_marks_the_measurements_of_an_older_cache(fx):
    scenario(fx)
    _save(fx, VISIT, doc_date=TODAY, measurements=[_vital(day=None)])
    rebuild(fx)
    conn = sqlite3.connect(fx.ctx.cache_db)
    with conn:
        conn.execute("ALTER TABLE measurements DROP COLUMN setting")
    conn.close()
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        m = issue_timeline.model(issues.load(fx.data_root, "pa"), conn, "pa", ISSUE, TODAY)
    finally:
        conn.close()
    assert [(r["doc_id"], r["day"]) for r in m["measured"] if r["doc_id"] == VISIT] == [(VISIT, TODAY)] and m["home_no_day"] == 0


# ---- FHIR --------------------------------------------------------------------------------------------------------


def _vaccination(status="completed", when="2019", **more):
    return {"resourceType": "Immunization", "status": status, "occurrenceDateTime": when, "lotNumber": "FAKE1", "performer": [{"actor": {"display": CLINICIAN}}],
            "vaccineCode": {"text": "Tdap", "coding": [{"system": fhir.CVX, "code": "115"}]}} | more


def _procedure(status="completed", when="2022-05", **more):
    return {"resourceType": "Procedure", "status": status, "performedDateTime": when, "performer": [{"actor": {"display": CLINICIAN}}],
            "note": [{"text": "free text"}], "code": {"text": "Colonoscopy", "coding": [{"system": "http://www.ama-assn.org/go/cpt", "code": "45378"}]}} | more


def test_a_fhir_vaccination_is_read_and_one_not_given_is_not():
    scrub = Scrubber([])
    assert fhir.immunization(_vaccination(), scrub) == {"vaccine": "Tdap", "cvx": "115", "given_at": "2019", "status": "given"}
    for res in (_vaccination("not-done"), _vaccination("entered-in-error"), _vaccination(notGiven=True), _vaccination(status=None)):
        assert fhir.immunization(res, scrub) is None
    assert "given_at" not in fhir.immunization(_vaccination(when="2999-01-01"), scrub)


def test_a_fhir_procedure_is_done_only_when_completed():
    scrub = Scrubber([])
    assert fhir.procedure(_procedure(), scrub) == {"name": "Colonoscopy", "code": "45378", "code_system": "CPT", "done_at": "2022-05", "status": "done"}
    assert fhir.procedure(_procedure("preparation"), scrub) == {"name": "Colonoscopy", "code": "45378", "code_system": "CPT", "status": "planned"}
    for status in ("not-done", "entered-in-error", "in-progress", "stopped", "on-hold", "unknown", None):
        assert fhir.procedure(_procedure(status), scrub) is None


def test_a_malformed_vaccination_or_category_does_not_stop_the_bundle():
    lab = {"resourceType": "Observation", "status": "final", "category": "laboratory", "code": {"text": "TSH"}, "valueString": "2.1"}
    bundle = {"resourceType": "Bundle", "entry": [{"resource": r} for r in (_vaccination(vaccineCode="Tdap"), _procedure(code="Colonoscopy"), lab)]}
    doc, skipped, unread = fhir.bundle_record(bundle, VISIT, Scrubber([]), "desktop")
    assert (skipped, unread, len(doc["lab_results"])) == (2, 0, 1) and "immunizations" not in doc and "procedures" not in doc


def test_a_fhir_vital_sign_is_a_measurement_and_no_lab_result(fx, run):
    (fx.data_root / "inbox" / "bundle.json").write_text(json.dumps(fhir_bundle()), encoding="utf-8")
    code, out, err = run(fx.ctx, "import")
    assert code == 0, err
    assert "2 vital sign(s), 1 vaccination(s), 1 procedure(s)" in " ".join(out.split())
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        assert conn.execute("SELECT kind, name, value_num, site, setting FROM measurements ORDER BY id").fetchall() == [
            ("vital_sign", "Systolic blood pressure", 118, "Left arm", None), ("vital_sign", "Diastolic blood pressure", 76, "Left arm", None)]
        assert conn.execute("SELECT count(*) FROM lab_results WHERE analyte_raw LIKE '%pressure%'").fetchone() == (0,)
        assert conn.execute("SELECT vaccine, given_at, status FROM immunizations").fetchall() == [("Tdap", "2019", "given")]
    finally:
        conn.close()


@pytest.mark.parametrize("bad", [{"bodySite": [{"text": "Arm"}]}, {"method": "cuff"}, {"device": "cuff"}, {"device": [{"display": "cuff"}]}])
def test_a_misshapen_site_or_device_is_left_out_and_the_value_kept(bad):
    obs = {"code": {"text": "Pulse"}, "valueString": "64", "status": "final"} | bad
    (row,), unread = fhir.vital_signs(obs, Scrubber([]))
    assert row["name"] == "Pulse" and not unread and "site" not in row and "method" not in row


def test_a_fhir_pressure_given_as_one_text_is_split():
    obs = {"code": {"text": "Blood pressure"}, "valueString": "128/82", "status": "final", "effectiveDateTime": "2024-04-22"}
    assert [(r["name"], r["value_num"]) for r in fhir.vital_signs(obs, Scrubber([]))[0]] == [("Blood pressure, systolic", 128), ("Blood pressure, diastolic", 82)]


# ---- what agents see ---------------------------------------------------------------------------------------------


@pytest.fixture
def agents(fx):
    scenario(fx)
    _save(fx, "a0000000000000c0", doc_type="visit_note", doc_date="2024-02-02",
          measurements=[*FETAL_ROWS, _vital("Pulse", "97", day="2024-02-02")], procedures=[_proc("Amnioquux", done_at="2024-02-02")])
    _save(fx, VISIT, doc_type="visit_note", measurements=[
        _vital("BP, systolic", "128", "mmHg", setting="clinic"), _vital("BP, systolic", "118", "mmHg", setting="home"), _vital("BP, systolic", "118", "mmHg", setting="home")],
        immunizations=[_dose(given_at="2019", given_where="Zindle Pharmacy"), _dose("Influenza", "not_given")],
        procedures=[_proc("Skin biopsy", done_at="2024-02", site=f"back of {OWNER}", diagnosis="Benign"), _proc(status="planned")])
    confirm_settings(fx)
    rebuild(fx)
    return fx


def _bundle(fx):
    return evidence.context(fx.ctx.cache_db, fx.data_root, ISSUE, today=TODAY)


def test_vital_signs_beside_an_obstetric_measurement_stay_out_of_every_agents_view(agents, run):
    code, out, err = run(agents.ctx, "query", "SELECT count(*), min(id), max(id) FROM measurements")
    assert code == 0 and "97" not in out and "3" in out, err
    code, out, _ = run(agents.ctx, "query", "SELECT name, value_raw FROM measurements")
    assert "128" in out and "97" not in out
    code, out, _ = run(agents.ctx, "doc", "a0000000000000c0")
    assert code == 0 and "Pulse" not in out and "Biparietal" not in out and "Amnioquux" in out  # procedures have no such filter
    b = _bundle(agents)
    assert "Pulse" not in json.dumps(b["measurements"]) and b["measurements"]["not_listed"] == []
    assert "Amnioquux" in json.dumps(b["procedures"])


def test_home_and_clinic_readings_of_one_day_stay_apart(agents):
    listed = [(r["setting"], r["value_raw"]) for r in _bundle(agents)["measurements"]["listed"]]
    assert sorted(listed) == [("clinic", "128"), ("home", "118"), ("home", "118")]


def test_agents_see_every_row_with_its_status_scrubbed(agents, run):
    b = _bundle(agents)
    assert [(r["vaccine"], r["status"], r.get("given_at")) for r in b["immunizations"]["listed"]] == [("Influenza", "not_given", None), ("Tdap", "given", "2019")]
    assert {(r["name"], r["status"]) for r in b["procedures"]["listed"]} == {("Skin biopsy", "done"), ("Colonoscopy", "planned"), ("Amnioquux", "done")}
    code, out, err = run(agents.ctx, "query", "SELECT name, status, site, done_at FROM procedures")
    assert code == 0 and "planned" in out and OWNER not in out, err
    code, doc, _ = run(agents.ctx, "doc", VISIT)
    assert "not_given" in doc and OWNER not in doc
    assert "Zindle" not in doc and "Zindle Pharmacy" not in evidence.dump(b)  # where it was given, as a document's facility


def test_what_did_not_happen_has_no_date_and_is_shown_with_its_status(agents):
    refs = evidence.refs(_bundle(agents))
    planned = next(k for k, r in refs.items() if k.startswith("procedures/") and r["status"] == "planned")
    done = next(k for k, r in refs.items() if r.get("name") == "Skin biopsy")
    assert differential_record.evidence_date("procedures", refs[planned]) is None  # never the document's day
    assert differential_record.evidence_date("procedures", refs[done]) == "2024-02-01"
    assert "planned" in possibilities._cited(planned, refs) and "done" in possibilities._cited(done, refs)
    assert differential_record.evidence_date("measurements", {"doc_date": "2024-04-22", "setting": "home"}) is None
    conn = sqlite3.connect(agents.ctx.cache_db)
    try:
        got, _ = differential_record.resolve({"direction": "for", "kind": "lab", "ref": done, "note": "Synthetic."}, "x", refs, conn, 1, {})
        assert got["ref_table"] == "procedures" and got["doc_id"] == VISIT
    finally:
        conn.close()


def test_a_vital_sign_two_exports_share_is_listed_once(fx):
    scenario(fx)
    at = "2024-04-22T08:15:00-05:00"
    twice = [_vital(day=at), _vital(day=at)]  # one document says it twice: two readings
    _save(fx, VISIT, measurements=[*twice, _vital("Weight", "70", "kg")])
    _save(fx, LATER, measurements=[*twice, _vital(day=at.replace("08:15", "09:15")), _vital("Weight", "70", "kg")])
    confirm_settings(fx)
    rebuild(fx)
    listed = [(r["name"], r["doc_id"], r["measured_at"]) for r in _bundle(fx)["measurements"]["listed"] if r["doc_id"] in (VISIT, LATER)]
    assert sorted(x for x in listed if x[0] == "Pulse") == [("Pulse", VISIT, at)] * 2 + [("Pulse", LATER, at.replace("08:15", "09:15"))]
    assert len([x for x in listed if x[0] == "Weight"]) == 2  # no time to tell two readings of a day apart


# ---- the owner's pages -------------------------------------------------------------------------------------------


def test_search_and_trends_say_what_did_not_happen(fx):
    _save(fx, VISIT, doc_type="visit_note", immunizations=[_dose("Quuxvax", "not_given")], procedures=[_proc("Zindlescopy", "planned"), _proc("Zindlectomy")])
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)

    def search(word):
        return _text(c.post("/search", data={"q": word, "profile": "pa"}, headers=POST).text)

    assert "not given" in search("quuxvax").lower() and "planned" in search("zindlescopy").lower() and "date not printed" in search("zindlectomy")
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        row, = [d for d in trends.timeline(conn, "pa") if d["doc_id"] == VISIT]
    finally:
        conn.close()
    assert (row["vaccinations"], row["procedures"], row["not_done"]) == (0, 1, 2)
    assert "2 planned or not done" in _text(c.get("/trends?profile=pa").text)


def test_an_undated_home_reading_is_not_shown_on_the_visits_day(fx):
    scenario(fx)
    _save(fx, VISIT, doc_date=TODAY, measurements=[_vital("Quuxpulse", day=None, setting="home"), _vital("Zindlepulse", day=None, setting="clinic")])
    confirm_settings(fx)
    rebuild(fx)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        m = issue_timeline.model(issues.load(fx.data_root, "pa"), conn, "pa", ISSUE, TODAY)
        for word, day in (("quuxpulse", ""), ("zindlepulse", TODAY)):
            find = search._Finder(search.patterns(word))
            search._measurements(conn, "pa", find)
            assert [h.date for h in find.hits["measurements"]] == [day], word
    finally:
        conn.close()
    assert [(r["day"], r["n"]) for r in m["measured"] if r["doc_id"] == VISIT] == [(TODAY, 1)] and m["home_no_day"] == 1
    assert "1 value(s) measured at home without a date" in issue_timeline.chart_html(m)


def test_the_timeline_marks_only_what_happened_on_a_known_day(fx):
    scenario(fx)
    _save(fx, VISIT, doc_date=TODAY, measurements=[_vital(day=TODAY)], immunizations=[_dose(given_at=TODAY), _dose("Influenza", "not_given"), _dose("MMR", given_at="2019")],
          procedures=[_proc("Skin biopsy", done_at=TODAY), _proc(status="planned")])
    rebuild(fx)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        m = issue_timeline.model(issues.load(fx.data_root, "pa"), conn, "pa", ISSUE, TODAY)
    finally:
        conn.close()
    assert [r["name"] for r in m["immunizations"]] == ["Tdap"] and [r["name"] for r in m["procedures"]] == ["Skin biopsy"] and m["no_day"] == 1
    html = issue_timeline.chart_html(m)
    assert "Skin biopsy" in html and "Colonoscopy" not in html and "without a full date" in html and "vital sign" in html


@pytest.mark.parametrize("text, row, found", [
    ("Repeat colonoscopy in 5 years.", _proc("Colonoscopy with polypectomy", done_at="2024-04-20"), True),
    ("Repeat colonoscopy in 5 years.", _proc(done_at="2024"), True),
    ("Repeat colonoscopy in 5 years.", _proc(done_at="2023"), False),  # it may be the one before
    ("Repeat colonoscopy in 5 years.", _proc(), False),
    ("Repeat colonoscopy in 5 years.", _proc(status="planned"), False),
    ("Repeat colonoscopy in 5 years.", _proc(status="not_done"), False),
    ("Repeat colonoscopy in 5 years.", _proc("Upper endoscopy", done_at="2024-04-20"), False),
    ("Hernia repair to be arranged.", _proc("Hernia repair", done_at="2024-04-20"), True),
])
def test_only_a_later_done_procedure_answers_a_follow_up(fx, text, row, found):
    _save(fx, OLD, doc_type="visit_note", doc_date="2023-01-05", follow_ups=[{"page": 1, "text": text}])
    _save(fx, LATER, doc_type="procedure_report", procedures=[row])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        loop, = [f for f in followups.open_loops(conn, "pa", "2024-06-01") if f["doc_id"] == OLD]
    finally:
        conn.close()
    assert [(s["doc_id"], s["holds"]) for s in loop["suggested"]] == ([(LATER, "1 procedure")] if found else [])


REPORTED = {"findings": "No polyps.", "done_at": "2023-03-10"}


@pytest.mark.parametrize("doc_type, row, listed, maybe", [
    ("procedure_report", _proc(**REPORTED), False, None),
    ("procedure_report", _proc(**(REPORTED | {"done_at": "2023-03"})), False, None),
    ("procedure_report", _proc(**(REPORTED | {"done_at": "2023"})), True, True),  # the year's one, or not
    ("procedure_report", _proc(**(REPORTED | {"done_at": "2021-03-10"})), True, False),
    ("procedure_report", _proc(done_at="2023-03-10"), True, True),  # listed in a history, with nothing reported
    ("visit_note", _proc(**REPORTED), True, True),  # a letter that tells of it isn't its report
    ("visit_note", _proc(done_at="2023-03-10"), True, False),
    ("procedure_report", _proc(status="planned"), True, False),
    ("procedure_report", _proc(status="not_done", findings="Not done."), True, False),
])
def test_only_a_report_of_a_done_procedure_settles_a_mention(fx, doc_type, row, listed, maybe):
    _save(fx, OLD, doc_type="visit_note", doc_date="2024-01-05", notes=[{"page": 1, "text": "Colonoscopy of March 2023 showed no polyps."}])
    _save(fx, LATER, doc_type=doc_type, doc_date="2023-03-12", procedures=[row])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        gaps = [g for g in missing_records.find(conn, "pa", []) if g.title == "colonoscopy"]
    finally:
        conn.close()
    assert bool(gaps) is listed and (not gaps or bool(gaps[0].maybe) is maybe)


def test_a_surgical_history_does_not_hide_the_missing_report_it_names(fx):
    _save(fx, OLD, doc_type="visit_note", doc_date="2024-01-05", notes=[{"page": 1, "text": "Colonoscopy of March 2023 showed no polyps."}],
          procedures=[_proc(done_at="2023-03", findings="No polyps.")])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        assert [g.title for g in missing_records.find(conn, "pa", [])] == ["colonoscopy"]
    finally:
        conn.close()
