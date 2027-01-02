"""Tests for PR 6: rebuild parallel file loading and compact /trends follow-up picker."""

import json

from starlette.testclient import TestClient

from diagnoser import followups, rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

ORIGIN = "http://127.0.0.1:8765"


def test_parallel_rebuild_is_deterministic_with_many_files(fx):
    for i in range(60):
        doc_id = f"{i:016x}"
        (fx.data_root / "verified" / "pa" / f"{doc_id}.json").write_text(json.dumps({
            "doc_id": doc_id, "source_kind": "digital", "doc_type": "lab_report", "doc_date": f"2025-01-{(i % 28) + 1:02d}",
            "pages": 1, "revision": 1, "machine": "desktop", "verified_at": "2025-02-01T00:00:00Z",
            "lab_results": [{"page": 1, "analyte_raw": "Hemoglobin A1c", "value_raw": "5.4", "value_num": 5.4, "unit_raw": "%"}],
        }), encoding="utf-8")
        (fx.data_root / "staging" / "pa" / f"{doc_id}.json").write_text(json.dumps({
            "doc_id": doc_id, "transcripts": {"k": {"doc_type": "lab_report"}},
        }), encoding="utf-8")

    c1, _ = rebuild.run_rebuild(fx.ctx, fx.cfg)
    h1 = rebuild.dump_hash(fx.ctx.cache_db)
    c2, _ = rebuild.run_rebuild(fx.ctx, fx.cfg)
    h2 = rebuild.dump_hash(fx.ctx.cache_db)
    assert h1 == h2
    assert c1["documents"] >= 60


def test_trends_page_uses_shared_datalist_instead_of_repeating_all_later_docs(fx):
    for i in range(40):
        doc_id = f"a{i:015x}"
        (fx.data_root / "verified" / "pa" / f"{doc_id}.json").write_text(json.dumps({
            "doc_id": doc_id, "source_kind": "digital", "doc_type": "visit_note", "doc_date": f"2025-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
            "pages": 1, "revision": 1, "machine": "desktop", "verified_at": "2025-05-01T00:00:00Z",
            "follow_ups": [{"page": 1, "text": f"Check item {i}", "due_by": "2026-06-01"}] if i < 25 else [],
        }), encoding="utf-8")
    rebuild.run_rebuild(fx.ctx, fx.cfg)

    client = TestClient(create_app(ServeState(ctx=fx.ctx, port=8765, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    html = client.get("/trends").text
    assert html.count('<datalist id="later-docs">') == 1
    assert len(html.encode("utf-8")) < 120_000  # well below 926 KB

    # Closing with closed_by_doc_other works
    doc0 = f"a{0:015x}"
    doc39 = f"a{39:015x}"
    conn = followups.rowkey
    from diagnoser import trends
    c = trends.open_cache(fx.ctx.cache_db)
    try:
        rk = conn.by_position(c, "follow_ups")[doc0, 0]
    finally:
        c.close()
    r = client.post(
        "/trends/pa/follow-up",
        data={"doc_id": doc0, "row": "0", "row_key": rk, "status": "closed", "closed_by_doc": "", "closed_by_doc_other": doc39},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 303
