"""M1.4 S2b: line citations on the screens, in differentials and in the brief (PLAN §6.4, "Lines instead of pages")."""

import json
import sqlite3
from types import SimpleNamespace

import pytest
from dx_scenario import exclude
from test_differentials import cache
from test_possibilities import client, post, section

from diagnoser import brief, differential_record as rec, rowdrop_page
from diagnoser.errors import UserError
from diagnoser.inventory import sha256_file
from diagnoser.place import parse_lines, place
from diagnoser.pdflib import pymupdf
from diagnoser.rebuild import run_rebuild

DOC = "0123456789abcdef"


# ---- one label ------------------------------------------------------------------------


@pytest.mark.parametrize("row, label", [
    ({"page": 3}, "page 3"),
    ({"line": 12}, "line 12"),
    ({"line": 12, "line_end": 14}, "lines 12-14"),
    ({"line": 12, "line_end": 12}, "line 12"),
    ({"page": None, "line": None}, ""),
    ({}, ""),
    ({"page": True}, ""),
    ({"page": 0, "line": "3"}, ""),
])
def test_every_place_has_one_label(row, label):
    assert place(row) == label


@pytest.mark.parametrize("text, got", [("", (None, None)), (" 12 ", (12, None)), ("12-14", (12, 14)), ("12 – 14", (12, 14)),
                                       ("7-7", (7, None))])
def test_typed_lines_parse(text, got):
    assert parse_lines(text) == got


@pytest.mark.parametrize("text", ["0", "12-", "a", "14-12", "1,2", "-3"])
def test_typed_lines_that_arent_a_run_are_refused(text):
    with pytest.raises(ValueError):
        parse_lines(text)


# ---- a verified text document -------------------------------------------------------


def _as_text(fx, lines=40):
    path = next((fx.data_root / "verified" / "pa").glob("[0-9a-f]*.json"))
    v = json.loads(path.read_text(encoding="utf-8"))
    v |= {"source_kind": "text", "lines": lines, "pages": None}
    v["lab_results"] = [{k: x for k, x in r.items() if k != "page"} | {"line": 10 + n} for n, r in enumerate(v["lab_results"])]
    v["lab_results"][0]["line_end"] = 12
    v["follow_ups"] = [{k: x for k, x in r.items() if k != "page"} | {"line": 30} for r in v["follow_ups"]]
    path.write_text(json.dumps(v), encoding="utf-8")
    return v["doc_id"]


def test_the_rows_screen_labels_lines(fx):
    doc_id = _as_text(fx)
    labs = next(t for t in rowdrop_page.page_model(fx.data_root, "pa", doc_id)["tables"] if t["table"] == "lab_results")
    assert [r["place"] for r in labs["rows"]] == ["lines 10-12", "line 11", "line 12"]


# ---- differentials -------------------------------------------------------------------


def _docs(dx):
    conn = sqlite3.connect(dx.ctx.cache_db)
    conn.execute("INSERT INTO documents (doc_id, profile_id, doc_date, status, source_kind, lines) VALUES (?, 1, '2026-01', 'verified', 'text', 40)",
                 ("4" * 16,))
    conn.execute("INSERT INTO documents (doc_id, profile_id, doc_date, status, source_kind, pages) VALUES (?, 1, '2026-01', 'verified', 'digital', 2)",
                 ("5" * 16,))
    conn.commit()
    return conn


def test_record_differential_cites_a_text_documents_lines(dx):
    conn = _docs(dx)
    try:
        got = rec._document(conn, 1, "4" * 16, {"line": 12, "line_end": 14}, "x")
        assert (got["page"], got["line"], got["line_end"]) == (None, 12, 14)
        assert rec._document(conn, 1, "4" * 16, {"line": 40, "line_end": 40}, "x")["line_end"] is None
        for e in ({"page": 1}, {"line": 41}, {"line": 39, "line_end": 41}, {"line": 12, "line_end": 11}, {"line_end": 3}, {"line": 0},
                  {"line": 3, "page": 1}):
            with pytest.raises(UserError, match="lines the document doesn't have"):
                rec._document(conn, 1, "4" * 16, e, "x")
        for e in ({"line": 1}, {"page": 1, "line": 1}, {"page": 3}):
            with pytest.raises(UserError, match="page the document doesn't have"):
                rec._document(conn, 1, "5" * 16, e, "x")
        assert rec._document(conn, 1, "5" * 16, {"page": 2}, "x")["line"] is None
    finally:
        conn.close()


@pytest.fixture
def dx(fx):
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def test_an_exclusion_keeps_its_lines(fx):
    exclude(fx, doc_id=DOC, line=12, line_end=14)
    row = dict(cache(fx)[0].execute("SELECT doc_id, page, line, line_end FROM exclusions").fetchone())
    assert row == {"doc_id": DOC, "page": None, "line": 12, "line_end": 14}


@pytest.mark.parametrize("fields", [{"doc_id": DOC, "line": 0}, {"doc_id": DOC, "line": 5, "line_end": 4}, {"doc_id": DOC, "line_end": 4},
                                    {"line": 5}])
def test_an_exclusion_with_malformed_lines_is_skipped(fx, fields):
    exclude(fx, **fields)
    _, counts = cache(fx)
    assert (counts["exclusions"], counts["differential_events_skipped"]) == (0, 1)


# ---- the Possibilities page ------------------------------------------------------------


def _rule_out(c, doc, **at):
    return post(c, {"action": "rule_out", "label": "Fakeol", "scope": "allergen", "basis": "test_result", "reason": "Tested.", "issue_id": "",
                    "doc_id": doc, **at})


def test_the_page_rules_out_from_a_text_documents_lines(fx):
    doc = _as_text(fx)
    c = client(fx)
    assert _rule_out(c, doc, lines="12-14").status_code == 303
    run_rebuild(fx.ctx, fx.cfg)
    assert "lines 12-14" in section(c, "everywhere")


@pytest.mark.parametrize("at, text", [({"page": "1"}, "has lines, not pages"), ({"lines": "39-41"}, "has 40 line(s)"),
                                      ({"lines": "x"}, "a line number or a run"), ({"page": "1", "lines": "3"}, "a page or lines, not both")])
def test_the_page_refuses_a_place_a_text_document_lacks(fx, at, text):
    doc = _as_text(fx)
    r = _rule_out(client(fx), doc, **at)
    assert r.status_code == 422 and text in r.text


def test_the_page_refuses_lines_in_a_pdf(fx):
    doc = next((fx.data_root / "verified" / "pa").glob("[0-9a-f]*.json")).stem
    r = _rule_out(client(fx), doc, lines="3")
    assert r.status_code == 422 and "has pages, not lines" in r.text


# ---- the brief -------------------------------------------------------------------------


def test_the_brief_cites_a_documents_lines_under_one_label():
    cites = brief._Cites()
    assert cites.label({"doc_id": "a" * 16, "page": 2}) == "A1"
    assert cites.label({"doc_id": "b" * 16, "line": 12, "line_end": 14}) == "A2, lines 12-14"
    assert cites.label({"doc_id": "b" * 16, "line": 3}) == "A2, line 3"
    assert cites.label({"doc_id": "b" * 16, "line": 12, "line_end": 14}) == "A2, lines 12-14"
    assert cites.label({"doc_id": "a" * 16, "page": 2}) == "A1"
    assert cites.label({"doc_id": "c" * 16}) is None
    assert cites.cited() == [{"label": "A1", "doc_id": "a" * 16, "page": 2},
                             {"label": "A2", "doc_id": "b" * 16, "lines": [[3, 3], [12, 14]]}]


def test_cited_lines_are_numbered_wrapped_and_paged():
    lines = [f"line {i}" for i in range(1, 201)]
    lines[11] = "word " * 40
    pages = brief.text_pages("A2", "b" * 16, lines, [[3, 3], [12, 14], [100, 199]])
    assert pages[0].startswith(f"A2  {'b' * 16} lines 3, 12-14, 100-199\n")
    body = "\n".join(p.split("\n", 2)[2] for p in pages)
    assert "  3  line 3" in body and " 13  line 13" in body and "199  line 199" in body and "line 4\n" not in body
    assert all(len(row) <= brief._TEXT_WIDTH for p in pages for row in p.split("\n")[2:])
    assert len(pages) == 2 and all(len(p.split("\n")) <= brief._TEXT_LINES for p in pages)


def _text_source(tmp_path, kind="text", body="first\r\nsecond line\nthird\n"):
    raw = tmp_path / "raw"
    raw.mkdir()
    f = raw / "note.md"
    f.write_bytes(body.encode("utf-8"))
    data = tmp_path / "data"
    (data / "private").mkdir(parents=True)
    entry = {"root": "r1", "path": "note.md", "sha256": sha256_file(f), "kind": kind, "format": "md", "lines": 3}
    (data / "private" / "inventory.json").write_text(json.dumps({"version": 2, "documents": {"d" * 16: entry}}), encoding="utf-8")
    return SimpleNamespace(data_root=data, raw_roots={"r1": raw}), f


def _blank_pdf() -> bytes:
    doc = pymupdf.open()
    doc.new_page()
    try:
        return doc.tobytes()
    finally:
        doc.close()


def test_a_text_documents_cited_lines_are_appended_and_stamped(tmp_path):
    cfg, _ = _text_source(tmp_path)
    data, appended, missing = brief.append_pages(cfg, _blank_pdf(), [{"label": "A1", "doc_id": "d" * 16, "lines": [[2, 3]]}])
    out = pymupdf.open("pdf", data)
    try:
        text = out[1].get_text()
    finally:
        out.close()
    assert (appended, missing) == (1, 0)
    assert f"A1  {'d' * 16} lines 2-3" in text and "2  second line" in text and "3  third" in text and "first" not in text


@pytest.mark.parametrize("case", ["changed", "tabular"])
def test_a_changed_file_or_a_table_is_not_found(tmp_path, case):
    cfg, f = _text_source(tmp_path, kind="tabular" if case == "tabular" else "text")
    if case == "changed":
        f.write_bytes(b"something else\n")
    _, appended, missing = brief.append_pages(cfg, _blank_pdf(), [{"label": "A1", "doc_id": "d" * 16, "lines": [[1, 1]]}])
    assert (appended, missing) == (0, 1)


# ---- review follow-ups: a differential's lines end to end, and the lines each reader selects ----------------------


def _line_run():
    from test_differentials import DOC as RUN_DOC
    from test_differentials import make_run

    run = make_run()
    run["hypotheses"][0]["evidence"][0] = {"direction": "for", "kind": "lab", "ref_table": "documents", "ref_id": RUN_DOC,
                                           "doc_id": RUN_DOC, "line": 12, "line_end": 14, "note": "n"}
    return run


def test_a_runs_line_evidence_reaches_the_cache(fx):
    from test_differentials import write

    write(fx, _line_run())
    conn, _ = cache(fx)
    assert [tuple(r) for r in conn.execute("SELECT page, line, line_end FROM hypothesis_evidence WHERE ref_table = 'documents'")] == [
        (None, 12, 14)]


@pytest.mark.parametrize("bad", [{"line_end": 11}, {"line": 0}, {"line": "12"}, {"line": None}, {"page": 2}])
def test_a_run_with_malformed_lines_is_refused(fx, bad):
    from test_differentials import write

    run = _line_run()
    run["hypotheses"][0]["evidence"][0] |= bad
    write(fx, run)
    with pytest.raises(UserError, match="evidence 1"):
        cache(fx)


def test_an_exclusion_citing_a_page_and_a_line_is_skipped(fx):
    exclude(fx, doc_id=DOC, page=2, line=3)
    assert cache(fx)[1]["differential_events_skipped"] == 1


def test_the_review_screen_labels_a_staged_text_documents_lines(fx):
    from diagnoser import inventory, review_screen
    from diagnoser.fixtures import stage_review_demo

    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    path = next(p for p in (fx.data_root / "staging" / "pa").glob("*.json") if "record" in json.loads(p.read_text(encoding="utf-8")))
    staged = json.loads(path.read_text(encoding="utf-8"))
    rec_ = staged["record"]
    rec_ |= {"source_kind": "text", "lines": 40, "pages": None}
    rec_["lab_results"] = [{k: x for k, x in r.items() if k != "page"} | {"line": 4 + n} for n, r in enumerate(rec_.get("lab_results", []))]
    rec_["lab_results"][0]["line_end"] = 6
    path.write_text(json.dumps(staged), encoding="utf-8")
    labs = review_screen.screen(fx.data_root, "pa", path.stem)["labs"]
    assert labs and labs[0]["place"] == "lines 4-6" and all(r["place"].startswith("line") for r in labs)


def _with_line_rows(fx):
    doc_id = _as_text(fx)
    path = fx.data_root / "verified" / "pa" / f"{doc_id}.json"
    v = json.loads(path.read_text(encoding="utf-8"))
    v |= {"allergies": [{"substance": "penicillin", "basis": "clinician", "line": 20, "line_end": 21}],
          "conditions": [{"label": "Synthetic condition", "line": 22}],
          "imaging_studies": [{"modality": "US", "region": "zindle", "line": 23}]}
    path.write_text(json.dumps(v), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    return doc_id


def test_the_brief_cites_an_allergys_lines(fx):
    from diagnoser.trends import open_cache

    doc_id = _with_line_rows(fx)
    conn = open_cache(fx.ctx.cache_db)
    try:
        cites = brief._Cites()
        rows = brief._allergies(conn, "pa", cites, brief.LIMITS)["rows"]
    finally:
        conn.close()
    assert [r["cite"] for r in rows] == ["A1, lines 20-21"] and cites.cited()[0]["doc_id"] == doc_id


def test_the_evidence_bundle_gives_each_rows_lines(fx):
    from dx_scenario import ISSUE, scenario

    from diagnoser import evidence

    scenario(fx)
    _with_line_rows(fx)
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        b = evidence.build(conn, fx.data_root, 1, "pa", ISSUE, "2026-12-05")
    finally:
        conn.close()
    assert [(r.get("line"), r.get("line_end")) for r in b["allergies"]] == [(20, 21)]
    assert [(r.get("line"), r.get("line_end")) for r in b["conditions"]] == [(22, None)]
    assert [(r.get("line"), r.get("line_end")) for r in b["imaging"]] == [(23, None)]
