"""M1.4 S2a: line storage. Rows of a text or tabular document cite lines (PLAN §5.1, §6.4)."""

import json
import sqlite3

import pytest

from diagnoser.errors import UserError
from diagnoser.query import READABLE
from diagnoser.rebuild import run_rebuild
from diagnoser.records import RECORD_COLUMNS
from diagnoser.rowkey import prints


def _rows(db, sql):
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _verified(fx):
    path = next((fx.data_root / "verified" / "pa").glob("[0-9a-f]*.json"))
    return path, json.loads(path.read_text(encoding="utf-8"))


def _as_text(v: dict, **doc) -> dict:
    """The fixture's lab report, turned into a text note whose rows cite lines."""
    v = v | {"source_kind": "text", "lines": 40, "pages": None} | doc
    v["lab_results"] = [{k: x for k, x in r.items() if k != "page"} | {"line": 10 + n} for n, r in enumerate(v["lab_results"])]
    v["lab_results"][0]["line_end"] = 12
    v["follow_ups"] = [{k: x for k, x in r.items() if k != "page"} | {"line": 30} for r in v["follow_ups"]]
    return v


def test_a_text_document_loads_its_lines_and_who_wrote_it(fx):
    path, v = _verified(fx)
    path.write_text(json.dumps(_as_text(v, authored_by="self")), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    db = fx.ctx.cache_db
    assert _rows(db, f"SELECT source_kind, pages, lines, authored_by, mapping FROM documents WHERE doc_id = '{v['doc_id']}'") == [
        ("text", None, 40, "self", None),
    ]
    assert _rows(db, "SELECT page, line, line_end FROM lab_results ORDER BY id") == [(None, 10, 12), (None, 11, None), (None, 12, None)]
    assert _rows(db, "SELECT page, line FROM follow_ups") == [(None, 30)]


def test_a_tabular_document_names_its_mapping(fx):
    path, v = _verified(fx)
    path.write_text(json.dumps(_as_text(v, source_kind="tabular", doc_type="lab_export", mapping="examplelab.toml#results")),
                    encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    assert _rows(fx.ctx.cache_db, "SELECT mapping, authored_by FROM documents WHERE source_kind = 'tabular'") == [
        ("examplelab.toml#results", None),
    ]


def test_the_inventory_line_count_reaches_the_documents_table(fx):
    inv_path = fx.data_root / "private" / "inventory.json"
    inv = json.loads(inv_path.read_text(encoding="utf-8"))
    _, v = _verified(fx)
    doc_id = next(d for d in sorted(inv["documents"]) if d != v["doc_id"])
    entry = inv["documents"][doc_id]
    entry |= {"kind": "text", "format": "md", "lines": 7}
    entry.pop("pages", None)
    entry.pop("page_kinds", None)
    inv_path.write_text(json.dumps(inv), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    assert _rows(fx.ctx.cache_db, f"SELECT source_kind, pages, lines FROM documents WHERE doc_id = '{doc_id}'") == [("text", None, 7)]


def test_a_pdf_still_loads_with_pages_and_no_lines(fx):
    run_rebuild(fx.ctx, fx.cfg)
    assert set(_rows(fx.ctx.cache_db, "SELECT page, line, line_end FROM lab_results")) == {(1, None, None)}


def _first_lab(v):
    return v["lab_results"][0]


@pytest.mark.parametrize(
    "change, needle",
    [
        (lambda v: _first_lab(v).update(page=2), "cites a page in a text document"),
        (lambda v: _first_lab(v).pop("line"), "a `line_end` without a `line`"),
        (lambda v: _first_lab(v).update(line_end=9), "a `line_end` without a `line` or below it"),
        (lambda v: _first_lab(v).update(line=0), "`line` isn't a whole number of 1 or more"),
        (lambda v: _first_lab(v).update(line="10"), "`line` isn't a whole number of 1 or more"),
        (lambda v: _first_lab(v).update(line=True), "`line` isn't a whole number of 1 or more"),
        (lambda v: _first_lab(v).update(line_end=41), "cites a line past the document's 40"),
        (lambda v: v.update(lines=-1), "`lines` is for a text or tabular document"),
        (lambda v: v.update(authored_by="someone"), "`authored_by` is for a text or paged document"),
        (lambda v: v.update(mapping="examplelab.toml"), "`mapping` is for a tabular document"),
        (lambda v: v.update(source_kind="digital", lines=None), "cites a line in a digital document"),
        (lambda v: v.update(source_kind="fhir", lines=None), "cites a line in a FHIR document"),
        (lambda v: v.update(source_kind="tabular", authored_by="self"), "`authored_by` is for a text or paged document"),
    ],
)
def test_a_misplaced_row_is_refused_without_its_values(fx, change, needle):
    path, v = _verified(fx)
    v = _as_text(v)
    change(v)
    path.write_text(json.dumps(v), encoding="utf-8")
    with pytest.raises(UserError) as exc:
        run_rebuild(fx.ctx, fx.cfg)
    assert needle in str(exc.value)
    assert "5.4" not in str(exc.value) and "Hemoglobin" not in str(exc.value)


def test_a_pdf_row_with_a_line_is_refused(fx):
    path, v = _verified(fx)
    v["lab_results"][0]["line"] = 3
    path.write_text(json.dumps(v), encoding="utf-8")
    with pytest.raises(UserError, match="cites a line in a digital document"):
        run_rebuild(fx.ctx, fx.cfg)


def test_existing_row_keys_dont_change():
    """Keys hash a row's non-empty columns, so rows written before lines keep their keys."""
    row = {"page": 1, "analyte_raw": "TSH", "value_raw": "2.1"}
    assert prints([row]) == prints([row | {"line": None, "line_end": None}])


def test_every_cited_place_is_readable_beside_its_page():
    for table in RECORD_COLUMNS:
        assert {"line", "line_end"} <= set(RECORD_COLUMNS[table])
    for table, cols in READABLE.items():
        if "page" in cols and table != "documents":
            assert cols[cols.index("page") + 1: cols.index("page") + 3] == ("line", "line_end"), table
    assert {"lines", "mapping", "authored_by"} <= set(READABLE["documents"])


@pytest.mark.parametrize("table", ["hypothesis_evidence", "exclusions", "record_med_mentions", "lab_results"])
def test_the_database_refuses_a_line_end_without_a_line(fx, table):
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        assert {"page", "line", "line_end"} <= set(cols)
        check = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
        assert "line_end IS NULL OR (line IS NOT NULL AND line_end >= line)" in check
    finally:
        conn.close()


def test_a_fhir_row_with_a_page_still_loads(fx):
    """Deliberate: FHIR rows cite no line, but a page written before lines is still accepted."""
    path, v = _verified(fx)
    path.write_text(json.dumps(v | {"source_kind": "fhir"}), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    assert set(_rows(fx.ctx.cache_db, "SELECT page, line FROM lab_results")) == {(1, None)}


def test_lines_on_a_pdf_is_refused(fx):
    path, v = _verified(fx)
    path.write_text(json.dumps(v | {"lines": 12}), encoding="utf-8")
    with pytest.raises(UserError, match="`lines` is for a text or tabular document"):
        run_rebuild(fx.ctx, fx.cfg)


def test_the_inventory_kind_and_line_count_apply_when_the_json_leaves_them_out(fx):
    inv_path = fx.data_root / "private" / "inventory.json"
    inv = json.loads(inv_path.read_text(encoding="utf-8"))
    path, v = _verified(fx)
    entry = inv["documents"][v["doc_id"]]
    entry |= {"kind": "text", "format": "md", "lines": 11}
    entry.pop("pages", None)
    entry.pop("page_kinds", None)
    inv_path.write_text(json.dumps(inv), encoding="utf-8")
    v = _as_text(v)
    del v["source_kind"], v["lines"]
    path.write_text(json.dumps(v), encoding="utf-8")
    with pytest.raises(UserError, match="cites a line past the document's 11"):
        run_rebuild(fx.ctx, fx.cfg)
    v["lab_results"][0]["line_end"] = None
    v["follow_ups"][0]["line"] = 11
    v["lab_results"][0]["page"] = 1
    path.write_text(json.dumps(v), encoding="utf-8")
    with pytest.raises(UserError, match="cites a page in a text document"):
        run_rebuild(fx.ctx, fx.cfg)
