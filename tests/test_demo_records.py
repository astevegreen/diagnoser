"""The invented demo records agree with the invented papers, and the app can judge what they print."""

import json

import pymupdf

from diagnoser import brief, trends
from diagnoser.fixtures import write_demo_microbiome
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild


def test_the_brief_can_judge_the_demo_stool_tests(fx):
    write_demo_microbiome(fx)
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    conn.row_factory = None
    try:
        said = json.dumps(brief.assemble(conn, "pa", "2026-11-30"), default=str)
    finally:
        conn.close()
    assert "can't judge" not in said


def test_the_demo_lab_paper_prints_the_flags_and_follow_ups_of_its_record(fx):
    paper = fx.files["digital"]
    record = json.loads((fx.data_root / "verified" / "pa" / f"{sha256_file(paper)[:16]}.json").read_text(encoding="utf-8"))
    with pymupdf.open(paper) as doc:
        lines = [line.strip() for page in doc for line in page.get_text().splitlines()]
    for lab in record["lab_results"]:
        printed = next(line for line in lines if line.startswith(lab["analyte_raw"]))
        assert printed.endswith(f"({lab['ref_text']}) {lab['flag']}" if lab.get("flag") else f"({lab['ref_text']})")
    for follow_up in record["follow_ups"]:
        assert follow_up["text"] in lines
