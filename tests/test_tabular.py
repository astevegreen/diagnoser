"""M1.4 S4: mapped lab tables (PLAN §6.3 mapping core + §6.4 route A)."""

import json
from dataclasses import replace

import pytest
from starlette.testclient import TestClient

from diagnoser import brief, extract, inventory, rebuild, review_save, review_screen, sources
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER
from diagnoser.guard.precommit import path_reason
from diagnoser.inventory import sha256_file
from diagnoser.layout import check_layout
from diagnoser.pdflib import pymupdf
from diagnoser.scrub import Scrubber
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from diagnoser.transcribe import FakeTranscriber

LAB_CSV = "\n".join([
    "Patient Export Banner (ignored)",
    "Generated 2025-03-15",
    "Test Name,Result,Units,Ref Range,Flag,Collected,Extra Secret",
    "Hemoglobin A1c,5.4,%,4.0-5.6,,2025-03-14,raw-secret-1",
    "LDL cholesterol,155,mg/dL,0-130,H,2025-03-14,raw-secret-2",
    "Urine protein,Negative,,,N,2025-03-14,raw-secret-3",
]) + "\n"

LAB_SPEC = {
    "layout": "labs",
    "test": "Test Name",
    "value": "Result",
    "collected_at": "Collected",
    "unit": "Units",
    "range": "Ref Range",
    "flag": "Flag",
    "date_format": "%Y-%m-%d",
    "vendor": "Synthetic Lab",
}


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=8765, mode="fixtures")), base_url="http://127.0.0.1:8765")


@pytest.mark.plants_files
def test_layout_and_precommit_cover_source_mappings_and_new_data_extensions(fx):
    p = fx.data_root / "mappings" / "sources" / "pa" / "quest.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('source = "quest"\n', encoding="utf-8")
    rep = check_layout(fx.data_root)
    assert rep.ok, rep.details()

    bad = fx.data_root / "mappings" / "sources" / "pa" / "not-valid.txt"
    bad.write_text("x", encoding="utf-8")
    assert not check_layout(fx.data_root).ok

    for ext in (".docx", ".xlsx", ".xls", ".rtf", ".odt"):
        assert path_reason(f"notes/report{ext}") == f"data file ({ext})"


def test_mapping_validation_refuses_two_digit_years_and_supports_wide_long():
    with pytest.raises(UserError, match="%Y"):
        sources.validate_table_spec(LAB_SPEC | {"date_format": "%m/%d/%y"})

    wide = sources.validate_table_spec({
        "layout": "wide",
        "date": "Day",
        "date_format": "%Y-%m-%d",
        "per_day": "mean",
        "metrics": {"Weight": {"metric": "weight", "unit": "kg"}},
    })
    assert wide["layout"] == "wide"

    long = sources.validate_table_spec({
        "layout": "long",
        "date": "Day",
        "date_format": "%Y-%m-%d",
        "metric": "Metric",
        "value": "Val",
        "unit": "Unit",
    })
    assert long["layout"] == "long"


def test_header_privacy_heuristic_and_unmatched_headers(fx):
    inbox_csv = fx.data_root / "inbox" / "unmatched.csv"
    inbox_csv.write_text(LAB_CSV, encoding="utf-8")

    # Header with an owner name is rejected by survivors.
    bad_csv = fx.data_root / "inbox" / "named.csv"
    bad_csv.write_text(f"{OWNER},Test,Result,Date\n1,A1c,5.4,2025-03-14\n2,TSH,2.1,2025-03-14\n", encoding="utf-8")

    # No two digit-bearing data rows following -> no header found.
    nodata_csv = fx.data_root / "inbox" / "nodata.csv"
    nodata_csv.write_text("Test,Result,Date\nA1c,Negative,unknown\n", encoding="utf-8")

    scrub = Scrubber.from_identities(fx.files["identities"])
    assert sources.header_for_file(inbox_csv, scrub) == [
        "Test Name", "Result", "Units", "Ref Range", "Flag", "Collected", "Extra Secret"
    ]
    assert sources.header_for_file(bad_csv, scrub) is None
    assert sources.header_for_file(nodata_csv, scrub) is None

    res = sources.unmatched_headers(fx.cfg, scrub)
    assert len(res["inbox"]) == 3
    assert res["inbox"][0]["label"] == "inbox #1"


def test_propose_preview_confirm_extract_review_and_brief_appendix(fx):
    csv_path = fx.cfg.raw_roots["pa1"] / "labs" / "export.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    csv_path.write_text(LAB_CSV, encoding="utf-8")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    doc_id = sha256_file(csv_path)[:16]

    # Propose via sources.propose
    sources.propose(fx.data_root, "pa", "synlab", LAB_SPEC, "desktop")
    client = _client(fx)
    resp = client.get("/sources")
    assert resp.status_code == 200
    assert "pa/synlab" in resp.text
    assert "Hemoglobin A1c" in resp.text
    assert "raw-secret-1" not in resp.text  # unmapped columns never shown

    # Confirm on the page
    resp = client.post(
        "/sources",
        data={"profile": "pa", "source": "synlab", "action": "confirm"},
        headers={"Origin": "http://127.0.0.1:8765"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert (fx.data_root / "mappings" / "sources" / "pa" / "synlab.toml").exists()

    # Extract Route A (never calls Gemini)
    rep = extract.run_extract(fx.cfg, FakeTranscriber({}), [doc_id])
    assert rep.staged == 1 and rep.tabular_staged == 1 and rep.lab_rows == 3, rep.problems
    staged = json.loads((fx.data_root / "staging" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    assert staged["record"]["source_kind"] == "tabular"
    assert staged["record"]["doc_type"] == "lab_export"
    assert staged["record"]["doc_date"] == "2025-03-14"
    assert staged["record"]["mapping"] == "synlab/synlab"
    assert staged["record"]["extractor_version"].startswith("tabular-")
    assert "raw-secret-1" not in json.dumps(staged)

    # First file under mapping gets full read-only review (1 checkbox per row)
    r_resp = client.get(f"/review/pa/{doc_id}")
    assert r_resp.status_code == 200
    assert "Full table review" in r_resp.text
    assert 'name="lab-0-drop"' in r_resp.text
    assert 'name="lab-0-value_raw"' not in r_resp.text

    # Verify and rebuild
    review_save.verify(fx.data_root, "pa", doc_id, {}, "desktop")
    rebuild.run_rebuild(fx.ctx, fx.cfg)

    # Brief appendix renders mapped columns only, never raw CSV cells
    doc = pymupdf.open()
    doc.new_page()
    blank_pdf = doc.tobytes()
    doc.close()
    appended_pdf, appended, missing = brief.append_pages(
        fx.cfg, blank_pdf, [{"label": "A1", "doc_id": doc_id, "lines": [[5, 5]]}]
    )
    assert appended == 1 and missing == 0
    out_doc = pymupdf.open("pdf", appended_pdf)
    try:
        txt = out_doc[1].get_text()
        assert "LDL cholesterol" in txt and "155" in txt
        assert "raw-secret-2" not in txt
    finally:
        out_doc.close()


def test_second_clean_tabular_file_gets_10_row_spot_check(fx):
    sources.propose(fx.data_root, "pa", "synlab", LAB_SPEC, "desktop")
    sources.confirm_proposal(fx.data_root, "pa", "synlab", "confirm", "desktop")

    def make_csv(name: str, n: int, offset: int) -> str:
        lines = ["Test Name,Result,Units,Ref Range,Flag,Collected"]
        for i in range(n):
            lines.append(f"Test {i},{offset + i}.5,mg/dL,0-100,,2025-03-14")
        p = fx.cfg.raw_roots["pa1"] / "labs" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return sha256_file(p)[:16]

    d1 = make_csv("first.csv", 15, 10)
    d2 = make_csv("second.csv", 15, 30)
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    rep = extract.run_extract(fx.cfg, FakeTranscriber({}), [d1, d2])
    assert rep.tabular_staged == 2

    s1 = review_screen.screen(fx.data_root, "pa", d1, cfg=fx.cfg)
    assert s1["tabular_full"] is True and len(s1["labs"]) == 15
    review_save.verify(fx.data_root, "pa", d1, {}, "desktop")

    s2 = review_screen.screen(fx.data_root, "pa", d2, cfg=fx.cfg)
    assert s2["tabular_full"] is False and len(s2["labs"]) == 10


def test_tabular_decimal_comma_and_refusals(fx, tmp_path):
    spec = LAB_SPEC | {"decimal": ",", "delimiter": ";", "low": "Low", "high": "High"}
    spec.pop("range")
    sources.propose(fx.data_root, "pa", "eurolab", spec, "desktop")
    sources.confirm_proposal(fx.data_root, "pa", "eurolab", "confirm", "desktop")

    p = fx.cfg.raw_roots["pa1"] / "labs" / "euro.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        "Test Name;Result;Units;Low;High;Flag;Collected\n"
        "Glucose;1.234,5;mg/dL;70,0;100,0;H;2025-03-14\n"
        "BadNum;12.34;mg/dL;0;50;;2025-03-14\n",
        encoding="utf-8",
    )
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    doc_id = sha256_file(p)[:16]
    rep = extract.run_extract(fx.cfg, FakeTranscriber({}), [doc_id])
    assert rep.staged == 1
    staged = json.loads((fx.data_root / "staging" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    assert staged["record"]["lab_results"][0]["value_num"] == 1234.5
    assert staged["record"]["lab_results"][0]["ref_low"] == 70.0
    assert any(c["kind"] == "value_not_a_number" and c["index"] == 1 for c in staged["checks"])

    # Wrong width row refuses the whole file
    bad = tmp_path / "bad_width.csv"
    bad.write_text("Test Name;Result;Units;Low;High;Flag;Collected\nGlucose;5,0\n", encoding="utf-8")
    tbl = sources.load_profile_tables(fx.data_root, "pa", layout="labs")[0]
    with pytest.raises(UserError, match="cell"):
        sources.parse_labs_file(bad, tbl)


def test_bad_collection_date_cp1252_inbox_notice_reject_and_cli(fx, monkeypatch):
    from diagnoser import cli, gates

    monkeypatch.setattr(gates, "check_encryption", lambda *a, **k: None)
    sources.propose(fx.data_root, "pa", "synlab", LAB_SPEC, "desktop")
    client = _client(fx)

    # Reject proposal via POST /sources
    r_rej = client.post(
        "/sources",
        data={"profile": "pa", "source": "synlab", "action": "reject"},
        headers={"Origin": "http://127.0.0.1:8765"},
        follow_redirects=False,
    )
    assert r_rej.status_code == 303 and "source_rejected" in r_rej.headers["location"]
    assert sources.pending_proposals(fx.data_root) == []

    # Propose via CLI (with agent settings confirmed)
    from conftest import confirm_settings

    confirm_settings(fx)
    assert cli.main(["source", "propose", "pa", "synlab", "--spec", json.dumps(LAB_SPEC)], ctx=fx.ctx) == 0
    sources.confirm_proposal(fx.data_root, "pa", "synlab", "confirm", "desktop")

    # Lab table dropped in inbox/ shows "put it in a records folder"
    (fx.data_root / "inbox" / "drop.csv").write_text(LAB_CSV, encoding="utf-8")
    assert sources.inbox_lab_tables(fx.data_root) == [{"label": "inbox #1", "note": "put it in a records folder"}]
    assert "put it in a records folder" in client.get("/sources").text

    # Future collection date & cp1252 trigger full review even after an earlier verified file
    first = fx.cfg.raw_roots["pa1"] / "labs" / "first.csv"
    first.parent.mkdir(parents=True, exist_ok=True)
    first.write_text(LAB_CSV, encoding="utf-8")
    second = fx.cfg.raw_roots["pa1"] / "labs" / "cp1252.csv"
    second.write_bytes((
        "Test Name,Result,Units,Ref Range,Flag,Collected\n"
        "Café A1c,5.4,%,4.0-5.6,,2099-01-01\n"
    ).encode("cp1252"))
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    d1, d2 = sha256_file(first)[:16], sha256_file(second)[:16]
    extract.run_extract(fx.cfg, FakeTranscriber({}), [d1, d2])
    review_save.verify(fx.data_root, "pa", d1, {}, "desktop")

    staged2 = json.loads((fx.data_root / "staging" / "pa" / f"{d2}.json").read_text(encoding="utf-8"))
    assert staged2["encoding"] == "cp1252"
    assert any(c["kind"] == "bad_collection_date" for c in staged2["checks"])
    assert review_screen.screen(fx.data_root, "pa", d2, cfg=fx.cfg)["tabular_full"] is True

    # CLI `source headers` on an unmatched file in raw root
    unmatched = fx.cfg.raw_roots["pa1"] / "labs" / "other.csv"
    unmatched.write_text("ColA,ColB,ColC\n1,2,3\n4,5,6\n", encoding="utf-8")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    assert cli.main(["source", "headers"], ctx=fx.ctx) == 0


def test_a_quoted_cell_may_run_over_several_lines_and_cites_both_lines(fx, tmp_path):
    sources.propose(fx.data_root, "pa", "synlab", LAB_SPEC, "desktop")
    sources.confirm_proposal(fx.data_root, "pa", "synlab", "confirm", "desktop")
    tbl = sources.load_profile_tables(fx.data_root, "pa", layout="labs")[0]
    p = tmp_path / "multi.csv"
    p.write_text(
        "Test Name,Result,Units,Ref Range,Flag,Collected\n"
        "Alpha,5.4,%,4.0-5.6,,2025-03-14\n"
        '"Beta\nsecond line\nthird line",155,mg/dL,0-130,H,2025-03-14\n'
        "\n"
        "Gamma,7,mmol/L,,,2025-03-14\n",
        encoding="utf-8",
    )
    rows, _checks, _enc, total, _day = sources.parse_labs_file(p, tbl)
    assert [r["analyte_raw"] for r in rows] == ["Alpha", "Beta\nsecond line\nthird line", "Gamma"]
    assert [(r["line"], r.get("line_end")) for r in rows] == [(2, None), (3, 5), (7, None)]
    assert total == 7


def test_an_unterminated_quote_is_still_refused(fx, tmp_path):
    sources.propose(fx.data_root, "pa", "synlab", LAB_SPEC, "desktop")
    sources.confirm_proposal(fx.data_root, "pa", "synlab", "confirm", "desktop")
    tbl = sources.load_profile_tables(fx.data_root, "pa", layout="labs")[0]
    p = tmp_path / "open.csv"
    p.write_text(
        "Test Name,Result,Units,Ref Range,Flag,Collected\n"
        'Alpha,5.4,%,"4.0-5.6,,2025-03-14\nBeta,1,x,,,2025-03-14\n',
        encoding="utf-8",
    )
    with pytest.raises(UserError, match="line 2 has a quoted cell that isn't closed"):
        sources.parse_labs_file(p, tbl)


def test_a_tabs_only_line_is_blank_and_a_banner_quote_does_not_hide_the_header(fx, tmp_path):
    sources.propose(fx.data_root, "pa", "synlab", LAB_SPEC, "desktop")
    sources.confirm_proposal(fx.data_root, "pa", "synlab", "confirm", "desktop")
    tbl = sources.load_profile_tables(fx.data_root, "pa", layout="labs")[0]
    p = tmp_path / "tabs.tsv"
    p.write_text(
        '"Exported by vendor\n'
        "Test Name\tResult\tUnits\tRef Range\tFlag\tCollected\n"
        "Alpha\t5.4\t%\t4.0-5.6\t\t2025-03-14\n"
        "\t\t\t\t\t\n"
        "Gamma\t7\tmmol/L\t\t\t2025-03-14\n"
        "footer text\n",
        encoding="utf-8",
    )
    tbl = replace(tbl, spec={**tbl.spec, "footer_lines": 1})
    rows = sources.parse_labs_file(p, tbl)[0]
    assert [(r["analyte_raw"], r["line"]) for r in rows] == [("Alpha", 3), ("Gamma", 5)]


def test_a_row_of_quoted_empty_cells_is_skipped_like_a_blank_line(fx, tmp_path):
    sources.propose(fx.data_root, "pa", "synlab", LAB_SPEC, "desktop")
    sources.confirm_proposal(fx.data_root, "pa", "synlab", "confirm", "desktop")
    tbl = sources.load_profile_tables(fx.data_root, "pa", layout="labs")[0]
    p = tmp_path / "empty.csv"
    p.write_text(
        "Test Name,Result,Units,Ref Range,Flag,Collected\n"
        "Alpha,5.4,%,4.0-5.6,,2025-03-14\n"
        '"","","","","",""\n'
        "Gamma,7,mmol/L,,,2025-03-14\n",
        encoding="utf-8",
    )
    rows = sources.parse_labs_file(p, tbl)[0]
    assert [(r["analyte_raw"], r["line"]) for r in rows] == [("Alpha", 2), ("Gamma", 4)]
