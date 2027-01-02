"""The demo differential in `serve --fixtures`: a recorded PubMed search and a run the real checks accept."""

from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from diagnoser import differentials, literature
from diagnoser.fixtures import PLANTED, demo_fixtures
from diagnoser.fixtures_differential import LABEL, OTHER_LABEL, PMIDS, DemoPubMed
from diagnoser.fixtures_tracking import ISSUE
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 54341
ORIGIN = f"http://127.0.0.1:{PORT}"


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    return demo_fixtures(tmp_path_factory.mktemp("demo"))


def test_the_demo_run_is_one_rebuild_reads_and_cites_its_search(demo):
    ((profile, run),) = differentials.read_runs(demo.data_root)  # read_runs checks each file as rebuild does
    assert profile == "pa" and run["issue_id"] == ISSUE and run["validation"]["passed"] is True
    assert [h["label"] for h in run["hypotheses"]] == [LABEL, OTHER_LABEL]
    for h in run["hypotheses"]:
        assert {e["direction"] for e in h["evidence"]} == {"for", "against"}
    cited = [e for h in run["hypotheses"] for e in h["evidence"] if e["pmid"]]
    assert [e["pmid"] for e in cited] == PMIDS[:2] and {e["found_by"] for e in cited} == {"search"}
    (search,) = run["searches"]
    assert search["query"] == "(zindle overuse strain) AND (ibuprofen)" and search["pmids"] == PMIDS
    assert literature.searches(demo.data_root, "pa", ISSUE, run["context_hash"]) == run["searches"]


def test_the_cache_holds_the_demo_run(demo):
    with sqlite3.connect(demo.ctx.cache_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM differential_runs").fetchone() == (1,)
        assert conn.execute("SELECT COUNT(*) FROM hypotheses").fetchone() == (2,)


def test_the_demo_holds_nothing_real(demo):
    (path,) = (demo.data_root / differentials.FOLDER / "pa").glob("*.json")
    text = path.read_text(encoding="utf-8")
    assert not [p for p in PLANTED if p in text]
    assert all(int(p) > 50_000_000 for p in PMIDS)  # above any ID PubMed has issued
    assert DemoPubMed().summaries(["1", PMIDS[0]]).keys() == {PMIDS[0]}
    assert json.loads(text)["model"] == "demo-model"


def test_the_possibilities_page_shows_the_demo_run_and_search(demo):
    c = TestClient(create_app(ServeState(ctx=demo.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    r = c.get("/possibilities?profile=pa")
    assert r.status_code == 200
    page = r.text
    assert LABEL in page and OTHER_LABEL in page
    assert "Sent to PubMed" in page and "(zindle overuse strain) AND (ibuprofen)" in page
    assert f"PubMed {PMIDS[0]}, from a search below" in page
