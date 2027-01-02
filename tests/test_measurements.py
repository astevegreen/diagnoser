"""Measured values that aren't lab results (measurements.py), from the reading to the owner's pages and the agents' views."""

import copy
import json
import re
import sqlite3
from html import unescape

import pytest
from addresses import at
from conftest import confirm_settings
from dx_scenario import ISSUE, TODAY, rebuild, scenario
from fastapi.testclient import TestClient

from diagnoser import (
    contract, differential_record, events, evidence, extract, followups, inventory, issue_timeline, issues,
    measurements, query, records, review_files, review_form, review_save, review_screen, review_words, rowdrop,
    rowkey, trends,
)
from diagnoser.checks import Check, check_measurement_flags, check_measurements, measured_fields, signed_number, signed_range
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER, _digital_pdf, write_demo_scans
from diagnoser.inventory import sha256_file
from diagnoser.ocr import Word
from diagnoser.rebuild import run_rebuild
from diagnoser.scrub import Scrubber
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from diagnoser.transcribe import FakeTranscriber

PORT = 54391
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
SCAN, FETAL, OLD = "d0000000000000c1", "d0000000000000c2", "d0000000000000c3"


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _text(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _row(name="Fat Mass", value="46.2", unit="lb", day="2024-04-22", *, kind="body_composition", site="Total Body", method="Synthetic DXA", **more):
    return {k: v for k, v in ({"page": 1, "kind": kind, "name": name, "site": site, "method": method, "unit_raw": unit, "measured_at": day}
                              | measured_fields(value, more.pop("ref", None)) | more).items() if v not in (None, "")}


def _save(fx, doc_id, profile="pa", **tables):
    rec = {"doc_id": doc_id, "source_kind": "digital", "doc_type": "body_scan", "doc_date": "2024-04-22", "pages": 2, "revision": 1,
           "machine": "desktop", "verified_at": "2024-05-01T00:00:00Z"} | tables
    path = fx.data_root / "verified" / profile / f"{doc_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec), encoding="utf-8")
    return rec


FETAL_ROWS = [_row("Biparietal diameter", "48", "mm", kind="imaging", site="Fetus", method="Ultrasound"),
              _row("Heart rate", "151", "bpm", kind="imaging", site=None, method="Ultrasound")]


# ---- reading a printed value -------------------------------------------------------------------------------------


@pytest.mark.parametrize("text, num", [
    ("-2.1", -2.1), ("\u22122.1", -2.1), ("\u20131.0", -1.0), ("- 2.1", -2.1), ("+0.4", 0.4), ("1.024", 1.024), ("<0.5", 0.5), ("< -2.5", -2.5), ("1,012", 1012.0),
    ("0.94", 0.94), ("22", 22.0), ("-1.0 SD", None), ("not detected", None), ("", None), (None, None),
])
def test_a_signed_value_keeps_its_sign_and_digits(text, num):
    assert signed_number(text) == num


@pytest.mark.parametrize("text, bounds", [
    ("-1.0 - 1.0", (-1.0, 1.0)), ("-2.5 to -1.0", (-2.5, -1.0)), ("> -1.0", (-1.0, None)), ("18-24", (18.0, 24.0)), ("18.5 \u2013 24.9", (18.5, 24.9)),
    ("average for age", (None, None)), (None, (None, None)),
])
def test_a_signed_range_is_read(text, bounds):
    assert signed_range(text) == bounds


# ---- the contract ------------------------------------------------------------------------------------------------


def test_the_contract_covers_every_kind_and_draws_the_line_to_lab_results():
    ex = contract.validate({"doc_type": "body_scan", "measurements": [
        {"page": 1, "kind": k, "name": "x", "value": "1"} for k in measurements.KINDS]})
    assert [m.kind for m in ex.measurements] == list(measurements.KINDS)
    for prompt in (contract.PROMPT, contract.TEXT_PROMPT):
        for words in ("semen", "stool", "T-score", "minus"):
            assert words in prompt
    with pytest.raises(UserError):
        contract.validate({"doc_type": "body_scan", "measurements": [{"page": 1, "kind": "body_composition", "name": "x", "value": "1", "age": 41}]})


def test_a_reply_without_the_new_list_is_still_valid():
    assert contract.validate({"doc_type": "lab_report"}).measurements == []


# ---- the record --------------------------------------------------------------------------------------------------


def _extraction(*rows, **more):
    return contract.validate({"doc_type": "body_scan", "doc_date": "2024-04-22", "measurements": [{"page": 1} | r for r in rows]} | more)


def test_a_record_holds_the_value_as_printed_and_parsed():
    rec = extract.to_record(_extraction(
        {"kind": "bone_density", "name": "T-score", "site": "AP Spine L1-L4", "value": "-1.3", "ref_range": "> -1.0", "measured_at": "04/18/2023", "method": "DXA"},
        {"kind": "microbiome", "name": "Bacteroides", "section": "Genus", "value": "<0.01", "unit": "%"},
        {"kind": "microbiome", "name": "Akkermansia", "value": "not detected"}), Scrubber(["Quillon"]))
    t, b, a = rec["measurements"]
    assert (t["value_raw"], t["value_num"], t["ref_low"], t["measured_at"], t["method"], t["site"]) == ("-1.3", -1.3, -1.0, "2023-04-18", "DXA", "AP Spine L1-L4")
    assert "ref_high" not in t and "value_text" not in t
    assert (b["comparator"], b["value_num"], b["section"]) == ("<", 0.01, "Genus")
    assert a["value_text"] == "not detected" and "value_num" not in a
    records.check_document(SCAN, {"doc_id": SCAN, "source_kind": "digital", "pages": 1} | rec)


def test_a_record_with_no_measurements_has_no_such_key():
    assert "measurements" not in extract.to_record(_extraction(), Scrubber([]))


def test_a_name_in_a_measurements_free_text_is_scrubbed():
    rec = extract.to_record(_extraction({"kind": "other", "name": "Grip", "value": f"by {OWNER}", "site": f"{OWNER} hand", "method": f"for {OWNER}"}),
                            Scrubber([OWNER]))
    assert OWNER not in json.dumps(rec)


# ---- the value against the page ----------------------------------------------------------------------------------


def _page(*lines, gap=60.0):
    """Words of a page: a tuple is a row whose cells start at fixed columns, a string a run of words."""
    out = []
    for n, line in enumerate(lines):
        y = 20.0 * n
        for c, cell in enumerate(line if isinstance(line, tuple) else (line,)):
            x = 10.0 + c * gap
            for w in cell.split():
                out.append(Word(w, 1.0, (x, y, x + 5.0 * len(w), y + 10)))
                x += 5.0 * len(w) + 4
    return {1: out}


def _read(name, value, *, unit=None, site=None, kind="body_composition", ref=None, flag=None):
    return {"page": 1, "kind": kind, "name": name, "value": value, "unit": unit, "site": site, "ref_range": ref, "flag": flag}


BONE = _page(("Region", "BMD", "T-score", "Z-score"), ("L1-L4", "1.142", "-0.4", "0.1"), ("Neck", "0.981", "-1.3", "-0.6"))


def _kinds(items, page, labs=()):
    return [(c.index, c.kind) for c in check_measurements(items, page, labs)]


def test_a_table_with_measures_across_the_top_passes():
    items = [_read(n, v, site=s, kind="bone_density") for s, row in (("L1-L4", ("1.142", "-0.4", "0.1")), ("Neck", ("0.981", "-1.3", "-0.6")))
             for n, v in zip(("BMD", "T-score", "Z-score"), row, strict=False)]
    assert _kinds(items, BONE) == []


def test_a_value_beside_or_under_its_name_passes():
    assert _kinds([_read("Fat Mass", "46.2", unit="lb")], _page("Fat Mass 46.2 lb")) == []
    assert _kinds([_read("Body Fat", "22.9", unit="%")], _page(("Body Fat", "Weight"), ("22.9 %", "172.1 lb"))) == []


def test_a_swapped_column_a_wrong_row_and_a_lost_minus_are_marked():
    t = _read("T-score", "0.1", site="L1-L4", kind="bone_density")
    z = _read("Z-score", "-0.4", site="L1-L4", kind="bone_density")
    assert _kinds([t, z], BONE) == [(0, "value_from_other_column"), (1, "value_from_other_column")]
    assert _kinds([_read("T-score", "-1.3", site="L1-L4", kind="bone_density")], BONE) == [(0, "value_from_other_row")]
    assert _kinds([_read("T-score", "0.4", site="L1-L4", kind="bone_density")], BONE) == [(0, "value_not_on_row")]


def test_a_value_or_name_the_page_does_not_print_is_marked():
    page = _page("Fat Mass 46.2 lb")
    assert _kinds([_read("Fat Mass", "42.6", unit="lb")], page) == [(0, "value_not_on_row")]
    assert _kinds([_read("Visceral Fat", "46.2")], page) == [(0, "test_name_not_on_page")]
    assert _kinds([_read("Fat Mass", "46.2", unit="kg")], page) == [(0, "unit_not_on_row")]


def test_a_number_also_read_as_a_lab_result_is_marked():
    lab = {"page": 1, "analyte": "Fat mass", "value": "46.2"}
    assert _kinds([_read("Fat Mass", "46.2", unit="lb")], _page("Fat Mass 46.2 lb"), [lab]) == [(0, "also_a_lab_result")]


def test_only_a_printed_range_judges_a_value():
    items = [_read("T-score", "-3.1", kind="bone_density"), _read("T-score", "-1.3", ref="> -1.0"), _read("Body Fat", "22", ref="18-24", flag="H")]
    assert [(c.index, c.kind) for c in check_measurement_flags(items)] == [(1, "out_of_range"), (2, "flag_disagrees")]


def test_a_second_reading_that_differs_in_sign_or_value_disagrees():
    a = [_read("T-score", "-0.4", site="L1-L4") | {"measured_at": None, "section": None}]
    assert extract.compare_measured_passes(a, copy.deepcopy(a), [1]) == []
    assert extract.compare_measured_passes(a, [a[0] | {"value": "0.4"}], [1]) == [Check("measurements", 0, 1, "passes_disagree")]


# ---- a whole document --------------------------------------------------------------------------------------------


DXA_TEXT = "Synthetic Imaging\nDXA scan 2024-04-22\nTotal Body\nFat Mass 46.2 lb\nBody Fat 26.4 %\nLumbar spine T-score -0.4\n"
DXA_REPLY = {"doc_type": "body_scan", "doc_date": "2024-04-22", "measurements": [
    {"page": 1, "kind": "body_composition", "name": "Fat Mass", "site": "Total Body", "value": "46.2", "unit": "lb", "method": "DXA"},
    {"page": 1, "kind": "body_composition", "name": "Body Fat", "site": "Total Body", "value": "26.4", "unit": "%", "method": "DXA"},
    {"page": 1, "kind": "bone_density", "name": "T-score", "site": "Lumbar spine", "value": "-0.4", "method": "DXA"},
]}


@pytest.fixture
def staged(fx):
    path = fx.cfg.raw_roots["pa1"] / "scans" / "dxa.pdf"
    path.parent.mkdir()
    _digital_pdf(path, DXA_TEXT)
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    rep = extract.run_extract(fx.cfg, FakeTranscriber({sha: DXA_REPLY}), [sha[:16]])
    assert rep.staged == 1, rep.problems
    assert rep.measured_rows == 3
    return fx, sha[:16]


def _form(model, **changes):
    form = {f: model["doc"][f] for f in review_words.DOC_FIELDS}
    for lab in model["labs"]:
        form |= {f"lab-{lab['i']}-{f}": v for f, v in lab["values"].items()}
    for group in model["others"]:
        for row in group["rows"]:
            form |= {f"{group['prefix']}-{row['i']}-{f}": v for f, v in row["values"].items()}
    return form | changes


def _verified(fx, doc_id):
    return json.loads(review_files.verified_path(fx.data_root, "pa", doc_id).read_text(encoding="utf-8"))


def test_a_dxa_report_is_read_checked_and_staged(staged):
    fx, doc_id = staged
    s = json.loads((fx.data_root / "staging" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    assert s["checks"] == [] and "lab_results" in s["record"] and s["record"]["lab_results"] == []
    assert [m["value_num"] for m in s["record"]["measurements"]] == [46.2, 26.4, -0.4]


def test_a_text_note_is_read_the_same_way(fx):
    path = fx.cfg.raw_roots["pa1"] / "notes" / "scan.md"
    path.parent.mkdir()
    path.write_text("# Bod Pod\nBody fat 22.9 %\nT-score -0.4\n", encoding="utf-8", newline="\n")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    reply = {"doc_type": "body_scan", "doc_date": "2024-04-22", "measurements": [
        {"line": 2, "kind": "body_composition", "name": "Body fat", "value": "22.9", "unit": "%", "method": "Bod Pod"},
        {"line": 3, "kind": "bone_density", "name": "T-score", "value": "0.4"}]}
    rep = extract.run_extract(fx.cfg, FakeTranscriber({sha: reply}), [sha[:16]])
    assert rep.staged == 1, rep.problems
    s = json.loads((fx.data_root / "staging" / "pa" / f"{sha[:16]}.json").read_text(encoding="utf-8"))
    assert [(m["line"], m["value_num"]) for m in s["record"]["measurements"]] == [(2, 22.9), (3, 0.4)]
    assert [(c["table"], c["index"]) for c in s["checks"]] == [("measurements", 1)]  # the page prints a minus


# ---- the review screen -------------------------------------------------------------------------------------------


def test_the_screen_offers_the_rows_with_the_documents_date(staged):
    fx, doc_id = staged
    model = review_screen.screen(fx.data_root, "pa", doc_id)
    group = next(g for g in model["others"] if g["table"] == "measurements")
    assert [r["values"]["measured_at"] for r in group["rows"]] == ["2024-04-22"] * 3 and all(r["date_from_doc"] for r in group["rows"])
    html = _client(fx).get(f"/review/pa/{doc_id}").text
    assert 'name="meas-2-value_raw" value="-0.4"' in html and 'id="add-measurements"' in html and "Body scan" in html


def test_edits_drops_and_added_rows_reach_the_verified_file(staged):
    fx, doc_id = staged
    form = _form(review_screen.screen(fx.data_root, "pa", doc_id))
    form |= {"meas-0-value_raw": "46.8", "meas-1-drop": "on", "meas-2-kind": "bone_density",
             "measadd-1-at": "1", "measadd-1-name": "Z-score", "measadd-1-value_raw": "\u22120.6", "measadd-1-kind": "bone_density", "measadd-3-kind": "other"}
    review_save.verify(fx.data_root, "pa", doc_id, form, "desktop")
    rows = _verified(fx, doc_id)["measurements"]
    assert [(r["name"], r["value_num"]) for r in rows] == [("Fat Mass", 46.8), ("T-score", -0.4), ("Z-score", -0.6)]
    assert rows[2]["measured_at"] == "2024-04-22" and rows[2]["page"] == 1
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    assert [r[0] for r in conn.execute("SELECT value_num FROM measurements ORDER BY id")] == [46.8, -0.4, -0.6]
    conn.close()


@pytest.mark.parametrize("change, words", [
    ({"meas-0-name": ""}, "measurements row 1"), ({"meas-0-measured_at": "2024-02-31"}, "isn't a real date"), ({"meas-0-measured_at": "spring"}, "YYYY-MM-DD"),
    ({"meas-0-kind": "blood"}, "kinds in the list"), ({"meas-0-value_raw": "9" * 400}, "too large"),
    ({"measadd-0-name": "BMC", "measadd-0-value_raw": "6"}, "type the page"), ({"measadd-0-name": "BMC", "measadd-0-value_raw": "6", "measadd-0-at": "9"}, "from 1 to 1"),
    ({"measadd-0-name": "BMC", "measadd-0-at": "1"}, "has no value"),
])
def test_a_bad_measurement_is_refused(staged, change, words):
    fx, doc_id = staged
    with pytest.raises(UserError, match=words):
        review_save.verify(fx.data_root, "pa", doc_id, _form(review_screen.screen(fx.data_root, "pa", doc_id)) | change, "desktop")
    assert not review_files.verified_path(fx.data_root, "pa", doc_id).exists()


def test_a_draft_keeps_an_added_row(staged):
    fx, doc_id = staged
    form = _form(review_screen.screen(fx.data_root, "pa", doc_id)) | {"measadd-2-name": "Lean Mass", "measadd-2-value_raw": "121.9"}
    review_form.save_draft(fx.data_root, "pa", doc_id, form)
    adds = review_screen.screen(fx.data_root, "pa", doc_id)["adds"]
    assert adds["typed"] == 1 and adds["rows"][0]["name"] == "Lean Mass"
    assert 'name="measadd-0-name" value="Lean Mass"' in _client(fx).get(f"/review/pa/{doc_id}").text


def test_an_identifier_typed_into_a_measurement_refuses_the_verify(staged):
    fx, doc_id = staged
    with pytest.raises(UserError) as exc:
        review_save.verify(fx.data_root, "pa", doc_id, _form(review_screen.screen(fx.data_root, "pa", doc_id)) | {"meas-0-method": f"DXA of {OWNER}"}, "desktop")
    assert OWNER not in str(exc.value)


def test_a_report_verified_before_the_table_existed_can_be_filled_in(fx):
    _save(fx, OLD, notes=[{"page": 1, "text": "Body fat 26.4 %."}])
    review_save.reopen(fx.data_root, "pa", OLD, "desktop")
    form = _form(review_screen.screen(fx.data_root, "pa", OLD)) | {"measadd-0-at": "1", "measadd-0-name": "Body fat", "measadd-0-value_raw": "26.4", "measadd-0-unit_raw": "%"}
    review_save.verify(fx.data_root, "pa", OLD, form, "desktop")
    rec = _verified(fx, OLD)
    assert rec["revision"] == 2 and rec["measurements"][0]["value_num"] == 26.4 and rec["notes"][0]["text"] == "Body fat 26.4 %."


# ---- old files and old caches ------------------------------------------------------------------------------------


def test_an_old_records_row_keys_are_unchanged():
    old = {"doc_id": OLD, "revision": 1, "lab_results": [{"page": 1, "analyte_raw": "TSH", "value_raw": "2.1"}]}
    assert rowkey.stamp(old) == rowkey.stamp(old | {"measurements": []}) == "1-fb3e6ec9"
    assert rowkey.stamp(old | {"measurements": [_row()]}) != rowkey.stamp(old)


def test_a_verified_file_without_measurements_still_rebuilds(fx):
    _save(fx, OLD, notes=[{"page": 1, "text": "Nothing measured."}])
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["measurements"] == 0


@pytest.fixture
def old_cache(fx):
    """A cache from before the table: the pages and `doc` still answer."""
    write_demo_scans(fx)
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    with conn:
        conn.execute("DROP TABLE measurements")
    conn.close()
    return fx


def test_the_pages_open_on_a_cache_from_before_the_table(old_cache):
    r = _client(old_cache).get("/trends?profile=pa")
    assert r.status_code == 200 and 'id="body-scans"' not in r.text
    assert _client(old_cache).get(at("/trends/pa/scan/body-fat-pct-00000000.html")).status_code == 404
    assert "measurements" not in query.document(old_cache.ctx.cache_db, "d000000000000005", Scrubber([]))


# ---- a pregnancy scan stays out of every agent's view ------------------------------------------------------------


@pytest.mark.parametrize("row", [
    _row("Crown-rump length", "12", "mm", kind="imaging"), _row("BPD", "48", "mm", kind="imaging"), _row("Gestational age", "20w3d", None, kind="other"),
    _row("Length", "31", "mm", kind="imaging", site="Fetal femur"), _row("EFW", "350", "g", kind="imaging"), _row("AFI", "14", "cm", kind="imaging"),
    _row("Abdominal circumference", "150", "mm", kind="imaging"), _row("Placenta thickness", "20", "mm", kind="imaging"),
    _row("Size", "20 weeks 3 days", None, kind="imaging"), _row("BPD (mm)", "48", None, kind="imaging"), _row("FL (mm)", "31", None, kind="imaging"),
    _row("HC/AC", "1.18", None, kind="imaging"), _row("Mean HC, cm", "17.6", None, kind="other"), _row("B.P.D.", "48", "mm", kind="imaging"),
    _row("EGA", "20.4", None, kind="imaging"), _row("Composite age", "20.4", "wks", kind="imaging"), _row("Size", "48", "mm", kind="imaging", method="Hadlock"),
])
def test_an_obstetric_measurement_is_known(row):
    assert measurements.withheld({"measurements": [_row("Weight", "150"), row]})


@pytest.mark.parametrize("row", [
    _row(), _row("BMD", "1.1", "g/cm2", kind="bone_density", site="Femur neck"), _row("Nodule", "8", "mm", kind="imaging", site="Left thyroid lobe"),
    _row("AC joint space", "3", "mm", kind="imaging"),
    _row("AC", "92", "cm", kind="body_composition"), _row("Abdominal circumference", "92", "cm"), _row("Bacteroides", "12", "%", kind="microbiome"),
])
def test_other_measurements_are_not_withheld(row):
    assert not measurements.withheld({"measurements": [row]})


@pytest.mark.parametrize("beside", [
    {"imaging_studies": [{"page": 1, "modality": "US", "region": "Pelvis, obstetric"}]}, {"notes": [{"page": 1, "text": "Intrauterine pregnancy."}]},
    {"doc_type": "prenatal_ultrasound"},
])
def test_the_words_beside_an_image_measurement_count(beside):
    assert measurements.withheld({"measurements": [_row("Heart rate", "151", kind="imaging")]} | beside)


@pytest.fixture
def agents(fx):
    """An issue to build a context for, a scan with a nodule, and an obstetric ultrasound read first of the two."""
    scenario(fx)
    _save(fx, "a0000000000000c0", doc_type="imaging_report", doc_date="2024-02-02", measurements=FETAL_ROWS)
    _save(fx, SCAN, measurements=[_row(), _row("Nodule", "8", "mm", kind="imaging", site=f"Left lobe {OWNER}", method="Ultrasound")])
    confirm_settings(fx)
    rebuild(fx)
    return fx


HIDDEN = ("Biparietal", "151", "bpm", "2024-02-02")


def _bundle(fx):
    return evidence.context(fx.ctx.cache_db, fx.data_root, ISSUE, today=TODAY)


def test_query_neither_returns_nor_hints_at_the_withheld_rows(agents, run):
    code, out, err = run(agents.ctx, "query", "SELECT id, doc_id, name, value_raw, measured_at FROM measurements ORDER BY id")
    assert code == 0, err
    assert "Nodule" in out and not any(h in out for h in HIDDEN)
    code, out, _ = run(agents.ctx, "query", "SELECT min(id), max(id), count(*) FROM measurements")
    assert "1" in out and re.search(r"1\D+2\D+2", out)  # the ids have no gap: the withheld rows are numbered last
    code, out, err = run(agents.ctx, "query", "SELECT withheld FROM measurements")
    assert "1" not in out.replace("(2 rows)", "")


def test_doc_shows_a_scans_measurements_scrubbed_and_never_the_withheld_ones(agents, run):
    code, out, err = run(agents.ctx, "doc", SCAN)
    assert code == 0, err
    assert "Nodule" in out and OWNER not in out
    code, out, err = run(agents.ctx, "doc", "a0000000000000c0")
    assert code == 0, err
    assert not any(h in out for h in HIDDEN[:3]) and "measurements" not in out and "withheld" not in out


def test_the_context_lists_measurements_but_never_the_withheld_ones(agents):
    b = _bundle(agents)
    assert [r["name"] for r in b["measurements"]["listed"]] == ["Fat Mass", "Nodule"]
    text = evidence.dump(b)
    assert not any(h in text for h in HIDDEN[:3]) and OWNER not in text and "pregnancy scan" in b["measurements"]["note"]


def test_a_withheld_row_cannot_be_cited(agents):
    refs = evidence.refs(_bundle(agents))
    assert {"measurements/1", "measurements/2"} <= set(refs) and "measurements/3" not in refs
    e = {"direction": "for", "kind": "imaging", "ref": "measurements/2", "note": "Synthetic."}
    conn = sqlite3.connect(agents.ctx.cache_db)
    try:
        got, row = differential_record.resolve(e, "x", refs, conn, 1, {})
        assert (got["ref_table"], got["doc_id"], got["page"]) == ("measurements", SCAN, 1)
        assert differential_record.evidence_date("measurements", row) == "2024-04-22"
        with pytest.raises(UserError, match="isn't in the context"):
            differential_record.resolve(e | {"ref": "measurements/3"}, "x", refs, conn, 1, {})
    finally:
        conn.close()


def test_the_ai_preview_hides_them_and_the_owners_page_shows_them(agents):
    c = _client(agents)
    page = c.get("/review/pa/a0000000000000c0/ai-view")
    assert page.status_code == 200 and "Biparietal" not in page.text and "Kept from AI" in page.text
    assert "Biparietal" in c.get("/review/pa/a0000000000000c0/rows").text
    assert "Nodule" in c.get(f"/review/pa/{SCAN}/ai-view").text


def test_dropping_the_obstetric_row_does_not_show_agents_the_rest(agents):
    key = rowkey.keys(_verified(agents, "a0000000000000c0"), "measurements")[0]
    conn = sqlite3.connect(agents.ctx.cache_db)
    assert conn.execute("SELECT count(*) FROM measurements WHERE withheld = 1").fetchone() == (2,)
    conn.close()
    events.append(agents.data_root, "pa", "desktop", events.new(rowdrop.KIND, "2026-11-30T12:00:00Z", doc_id="a0000000000000c0", table="measurements", row=0, row_key=key, status="dropped"))
    rebuild(agents)
    conn = sqlite3.connect(agents.ctx.cache_db)
    assert conn.execute("SELECT name, withheld FROM measurements WHERE doc_id = 'a0000000000000c0'").fetchall() == [("Heart rate", 1)]
    conn.close()


def test_the_context_caps_a_long_report_and_says_what_it_left_out(fx):
    scenario(fx)
    n = evidence.MEASURED_PER_DOC + 7
    _save(fx, SCAN, doc_type="microbiome_report", measurements=[_row(f"Synthetica {i}", "0.1", "%", kind="microbiome", site=None, method=None) for i in range(n)])
    repeated = [_row("Weight", str(150 + i), day=f"2023-01-{i + 1:02d}") for i in range(evidence.MEASURED_PER_SERIES + 2)]
    _save(fx, OLD, measurements=repeated)
    _save(fx, FETAL, measurements=repeated[-1:])  # the same reading, printed again
    rebuild(fx)
    m = _bundle(fx)["measurements"]
    assert len(m["listed"]) == evidence.MEASURED_PER_DOC + evidence.MEASURED_PER_SERIES
    assert m["not_listed"] == [{"doc_id": SCAN, "kind": "microbiome", "rows": 7}, {"doc_id": OLD, "kind": "body_composition", "rows": 2}]


# ---- the owner's other pages -------------------------------------------------------------------------------------


def test_search_finds_a_measurement_by_name_site_and_method(fx):
    _save(fx, SCAN, measurements=[_row("Quuxfat", "46.2", method="Zindlescan")])
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    for word in ("quuxfat", "zindlescan"):
        text = _text(c.post("/search", data={"q": word, "profile": "pa"}, headers=POST).text)
        assert "Measurements" in text and "46.2 lb" in text and "Nothing found" not in text


def test_an_issues_timeline_marks_a_body_scan_and_not_an_image_size(fx):
    scenario(fx)
    day = TODAY if isinstance(TODAY, str) else TODAY.isoformat()
    _save(fx, SCAN, doc_date=day, measurements=[_row(day=day), _row("BMD", "1.1", day=day, kind="bone_density"), _row("Nodule", "8", day=day, kind="imaging")])
    rebuild(fx)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        m = issue_timeline.model(issues.load(fx.data_root, "pa"), conn, "pa", ISSUE, day)
    finally:
        conn.close()
    assert [(r["day"], r["kind"], r["n"]) for r in m["measured"]] == [(day, "body_composition", 1), (day, "bone_density", 1)]
    html = issue_timeline.chart_html(m)
    assert issue_timeline.MEASURED_ROW in html and "46.2" not in html


@pytest.mark.parametrize("text, row, found", [
    ("Repeat DEXA in two years.", _row("BMD", "1.1", kind="bone_density", method="Dual-energy X-ray absorptiometry"), True),
    ("Repeat bone density scan in two years.", _row("BMD", "1.1", kind="bone_density", method=None), True),
    ("Repeat the Bod Pod.", _row(method="Air displacement plethysmography"), True), ("Repeat DEXA.", _row(method="Bod Pod"), False),
    ("Repeat DEXA.", _row("T-score", "-0.4", None, kind="bone_density", method="Heel ultrasound"), False),
])
def test_a_scan_is_offered_as_the_answer_to_a_follow_up(fx, text, row, found):
    _save(fx, OLD, doc_type="visit_note", doc_date="2023-01-05", follow_ups=[{"page": 1, "text": text}])
    _save(fx, SCAN, measurements=[row])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        loop, = [f for f in followups.open_loops(conn, "pa", "2024-06-01") if f["doc_id"] == OLD]
    finally:
        conn.close()
    assert [s["doc_id"] for s in loop["suggested"] if s["score"]] == ([SCAN] if found else [])
