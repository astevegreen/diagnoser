"""The brief's open possibilities (PLAN M4): each hypothesis marked "considering", with the refs cited for and against.

The owner's choice (12 Dec 2026): the label and the cited refs only, never the model's rationale or evidence notes.
"""

import json
import sqlite3

import pytest

from diagnoser import brief, brief_agent, possibilities, trends
from diagnoser import differentials as dx
from diagnoser.fixtures import demo_fixtures, write_demo_history
from diagnoser.fixtures_differential import LABEL, OTHER_LABEL, PMIDS
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild

TODAY = "2026-11-30"
RATIONALE = "Synthetic rationale the brief never prints."
NOTE = "Synthetic note the brief never prints."


@pytest.fixture
def bfx(fx):
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _vendor(fx):
    return sha256_file(fx.files["digital"])[:16]


def _run(conn, run_id, ts, hyps, profile_id=1):
    """A run with its hypotheses, straight into the built cache: [(label, status, [(direction, kind, fields)])]."""
    conn.execute("INSERT INTO differential_runs VALUES (?, ?, 'is-00000000', ?, 'demo-model', 'demo-1', ?)",
                 (run_id, profile_id, ts, "0" * 64))
    for n, (label, status, evidence) in enumerate(hyps, 1):
        hid = dx.hyp_id(run_id, n)
        conn.execute("INSERT INTO hypotheses VALUES (?, ?, ?, 'is-00000000', ?, NULL, ?, ?, 'Synthetic check.')",
                     (hid, run_id, profile_id, label, status, RATIONALE))
        for direction, kind, fields in evidence:
            row = {"ref_table": "issue_checkins", "ref_id": "1", "note": NOTE} | fields
            conn.execute(f"INSERT INTO hypothesis_evidence (hyp_id, direction, kind, {', '.join(row)}) "
                         f"VALUES (?, ?, ?, {', '.join('?' * len(row))})", (hid, direction, kind, *row.values()))


def _scenario(fx):
    """An older and a newer run on profile pa, one considering hypothesis on pb, and every other status."""
    doc = _vendor(fx)
    page = {"ref_table": "lab_results", "ref_id": "1", "doc_id": doc, "page": 1}
    conn = sqlite3.connect(fx.ctx.cache_db)
    _run(conn, "run-old", "2026-11-01T09:00:00Z", [("Synthetic older possibility", "considering", [
        ("for", "symptom", {}), ("against", "owner_statement", {"ref_table": "owner_statements"})])])
    _run(conn, "run-new", "2026-11-20T09:00:00Z", [
        ("Synthetic proposed one", "proposed", [("for", "symptom", {}), ("against", "symptom", {})]),
        ("Synthetic newer possibility", "considering", [
            ("for", "lab", page), ("for", "lab", page | {"ref_id": "2"}),  # the same page twice: one ref
            ("for", "symptom", {}), ("for", "symptom", {"ref_id": "2"}),  # two check-ins: one kind
            ("for", "literature", {"ref_table": None, "ref_id": None, "pmid": "99000001"}),
            ("against", "imaging", page | {"ref_table": "imaging_studies"}),
            ("against", "literature", {"ref_table": None, "ref_id": None, "pmid": "99000002"}),
        ]),
        ("Synthetic ruled out one", "ruled_out_owner", [("for", "symptom", {}), ("against", "symptom", {})]),
        ("Synthetic dismissed one", "dismissed", [("for", "symptom", {}), ("against", "symptom", {})]),
        ("Synthetic confirmed one", "confirmed", [("for", "symptom", {}), ("against", "symptom", {})]),
    ])
    _run(conn, "run-pb", "2026-11-25T09:00:00Z", [("Synthetic other profile's", "considering", [
        ("for", "symptom", {}), ("against", "symptom", {})])], profile_id=2)
    conn.commit()
    conn.close()


def _assemble(fx, profile="pa", **kw):
    conn = trends.open_cache(fx.ctx.cache_db)
    conn.row_factory = None
    try:
        return brief.assemble(conn, profile, TODAY, **kw)
    finally:
        conn.close()


def test_only_considering_hypotheses_are_open_newest_run_first(bfx):
    _scenario(bfx)
    b = _assemble(bfx)
    sec = b["sections"]["possibilities"]
    assert (sec["placeholder"], sec["available"], sec["more"]) == (False, True, 0)
    assert [r["label"] for r in sec["rows"]] == ["Synthetic newer possibility", "Synthetic older possibility"]
    newer, older = sec["rows"]
    labs_cite = b["sections"]["labs"]["rows"][0]["cite"]  # the same page as the labs cite: one appendix label
    assert newer["for"] == {"refs": [f"lab {labs_cite}", "symptom", "PubMed 99000001"], "more": 0}
    assert newer["against"] == {"refs": [f"imaging {labs_cite}", "PubMed 99000002"], "more": 0}
    assert older["for"] == {"refs": ["symptom"], "more": 0} and older["against"] == {"refs": ["owner statement"], "more": 0}
    assert brief.counts(b)["possibilities"] == 2
    text = json.dumps(b)
    assert RATIONALE not in text and NOTE not in text and "Synthetic other profile's" not in text
    assert "Synthetic other profile's" in json.dumps(_assemble(bfx, "pb")["sections"]["possibilities"])


def test_possibilities_and_their_refs_are_capped_and_count_the_rest(bfx):
    _scenario(bfx)
    conn = sqlite3.connect(bfx.ctx.cache_db)
    _run(conn, "run-many", "2026-11-28T09:00:00Z", [(f"Synthetic possibility {i}", "considering", [
        *(("for", "literature", {"ref_table": None, "ref_id": None, "pmid": f"9900001{k}"}) for k in range(5)),
        ("against", "symptom", {})]) for i in range(5)])
    conn.commit()
    conn.close()
    sec = _assemble(bfx, limits={"possibilities": 3, "possibility_refs": 2})["sections"]["possibilities"]
    assert [r["label"] for r in sec["rows"]] == [f"Synthetic possibility {i}" for i in range(3)] and sec["more"] == 4
    assert sec["rows"][0]["for"] == {"refs": ["PubMed 99000010", "PubMed 99000011"], "more": 3}
    assert sec["rows"][0]["against"] == {"refs": ["symptom"], "more": 0}
    html = brief.render_html(_assemble(bfx, limits={"possibilities": 3, "possibility_refs": 2}))
    part = html.split('id="possibilities"', 1)[1].split("</section>", 1)[0]
    assert "PubMed 99000010; PubMed 99000011; +3 more not shown" in part and "+4 more not shown" in part
    assert all(k in brief._FEWER and k in brief._FEWEST for k in ("possibilities", "possibility_refs"))


def test_the_page_shows_label_and_refs_and_nothing_else(bfx):
    _scenario(bfx)
    html = brief.render_html(_assemble(bfx))
    part = html.split('id="possibilities"', 1)[1].split("</section>", 1)[0]
    assert "<th>Possibility</th><th>For</th><th>Against</th>" in part and 'class="slot"' not in part
    assert '<td class="full">Synthetic newer possibility</td><td class="full">lab A1; symptom; PubMed 99000001</td>' in part
    assert '<td class="full">imaging A1; PubMed 99000002</td>' in part
    assert RATIONALE not in html and NOTE not in html and "Synthetic proposed one" not in html


def _one(fx, label):
    conn = sqlite3.connect(fx.ctx.cache_db)
    _run(conn, "run-one", "2026-11-20T09:00:00Z", [(label, "considering", [("for", "symptom", {}), ("against", "symptom", {})])])
    conn.commit()
    conn.close()


def test_a_long_label_is_cut_to_fit_its_cell(bfx):
    _one(bfx, "Synthetic " + "x" * 300)
    (row,) = _assemble(bfx)["sections"]["possibilities"]["rows"]
    assert len(row["label"]) == brief.LABEL_MAX and row["label"].endswith("…") and row["label"].startswith("Synthetic x")
    assert row["label"] in brief.render_html(_assemble(bfx))


def test_a_label_that_fits_is_printed_whole(bfx):
    label = "Synthetic " + "y" * (brief.LABEL_MAX - len("Synthetic "))
    _one(bfx, label)
    assert _assemble(bfx)["sections"]["possibilities"]["rows"][0]["label"] == label


def test_a_hostile_label_is_escaped(bfx):
    _one(bfx, '<script>alert("x")</script>')
    html = brief.render_html(_assemble(bfx))
    part = html.split('id="possibilities"', 1)[1].split("</section>", 1)[0]
    assert "<script>" not in part and "&lt;script&gt;alert(&#34;x&#34;)&lt;/script&gt;" in part


def test_a_page_cited_only_by_a_possibility_is_appended(bfx):
    conn = sqlite3.connect(bfx.ctx.cache_db)
    _run(conn, "run-doc", "2026-11-20T09:00:00Z", [("Synthetic possibility", "considering", [
        ("for", "imaging", {"ref_table": "imaging_studies", "doc_id": "d000000000000003", "page": 1}), ("against", "symptom", {})])])
    conn.commit()
    conn.close()
    b = _assemble(bfx, hidden=("open_loops",))
    (cite,) = [c for c in b["cited"] if c["doc_id"] == "d000000000000003"]
    assert b["sections"]["possibilities"]["rows"][0]["for"]["refs"] == [f"imaging {cite['label']}"]


def test_a_hidden_section_cites_nothing(bfx):
    conn = sqlite3.connect(bfx.ctx.cache_db)
    _run(conn, "run-doc", "2026-11-20T09:00:00Z", [("Synthetic possibility", "considering", [
        ("for", "imaging", {"ref_table": "imaging_studies", "doc_id": "e00000000000000f", "page": 2}), ("against", "symptom", {})])])
    conn.commit()
    conn.close()
    b = _assemble(bfx, hidden=("possibilities",))
    assert b["sections"]["possibilities"]["rows"] == [] and all(c["doc_id"] != "e00000000000000f" for c in b["cited"])
    assert 'id="possibilities"' not in brief.render_html(b)


def test_none_open_prints_the_sections_dash_and_a_cache_without_the_tables_too(bfx):
    sec = _assemble(bfx)["sections"]["possibilities"]
    assert sec == {"rows": [], "more": 0, "available": True, "placeholder": False}
    part = brief.render_html(_assemble(bfx)).split('id="possibilities"', 1)[1].split("</section>", 1)[0]
    assert '<div class="empty">&mdash;</div>' in part and 'class="slot"' not in part
    conn = sqlite3.connect(bfx.ctx.cache_db)
    conn.executescript("DROP TABLE hypothesis_evidence; DROP TABLE hypotheses;")
    conn.close()
    assert _assemble(bfx)["sections"]["possibilities"]["available"] is False


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    return demo_fixtures(tmp_path_factory.mktemp("demo"))


def _act(fx, **form):
    possibilities.act(fx.data_root, "pa", form, "desktop")
    run_rebuild(fx.ctx, fx.cfg)


def test_the_demo_run_reaches_the_brief_as_the_owner_rules(demo):
    """The path the guided tour walks: marked "considering" on the page, in the brief; ruled out, gone; the ruling
    withdrawn, back; the agents' `brief show` gets the same rows, scrubbed, with no rationale or note."""
    ((_, run),) = dx.read_runs(demo.data_root)
    first, second = dx.hyp_id(run["run_id"], 1), dx.hyp_id(run["run_id"], 2)

    def rows():
        return brief.current(demo.data_root, demo.ctx.cache_db, "pa")["sections"]["possibilities"]["rows"]

    assert rows() == []
    _act(demo, action="status", hyp_id=first, status="considering")
    _act(demo, action="status", hyp_id=second, status="considering")
    got = {r["label"]: r for r in rows()}
    assert list(got) == [LABEL, OTHER_LABEL]
    assert got[LABEL]["for"]["refs"] == ["symptom", "wearable", f"PubMed {PMIDS[0]}"] and got[LABEL]["against"]["refs"] == ["symptom"]
    imaging, paper = got[OTHER_LABEL]["against"]["refs"]
    assert imaging.startswith("imaging A") and paper == f"PubMed {PMIDS[1]}"

    shown = json.loads(brief_agent.show(demo.data_root, demo.ctx.cache_db, "pa"))["sections"]["possibilities"]
    assert [r["label"] for r in shown["rows"]] == [LABEL, OTHER_LABEL]
    texts = json.dumps(shown)
    assert not any(h["rationale"] in texts for h in run["hypotheses"])
    assert not any(e.get("note") and e["note"] in texts for h in run["hypotheses"] for e in h["evidence"])

    _act(demo, action="rule_out", hyp_id=second, basis="owner_experience", reason="Synthetic reason.")
    assert [r["label"] for r in rows()] == [LABEL]
    (ruling,) = [x for x in possibilities.load(demo.data_root, "pa")[1].exclusions.values() if x["active"]]
    _act(demo, action="withdraw", excl_id=ruling["excl_id"], reason="Synthetic reason.")
    assert [r["label"] for r in rows()] == [LABEL, OTHER_LABEL]  # back to "considering", as it was before the ruling
