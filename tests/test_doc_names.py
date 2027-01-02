"""A document is named by its type and date, with the id in small print (docname.py, `_doc.html`)."""

import json
import re
import shutil
from html import unescape

import pytest
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader
from test_review import _client as review_client
from test_review import _id, rfx  # noqa: F401

from diagnoser import docname, fhir
from diagnoser.fixtures import write_demo_history
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import _env, HERE, ServeState

PORT = 8781
ORIGIN = f"http://127.0.0.1:{PORT}"
HEX = r"[0-9a-f]{16}"


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _small(page):
    """The ids printed in small print, as `<span class="muted doc-id"><code>id</code></span>`."""
    return re.findall(rf'<span class="muted doc-id"><code>({HEX})</code></span>', page)


@pytest.fixture
def hfx(fx):
    write_demo_history(fx)
    shutil.copy2(fx.files["fhir_bundle"], fx.data_root / "inbox" / "health-records.json")
    assert fhir.run_import(fx.data_root, "desktop", today="2026-11-30").imported == 1
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _no_file_names(fx, page):
    for p in fx.files.values():
        assert p.name not in unescape(page)


def test_label_gives_type_and_date_and_what_is_known():
    assert docname.label("lab_report", "2025-03-03") == "lab report, 3 Mar 2025"
    assert docname.label("lab_report", None) == "lab report"
    assert docname.label(None, "2025-03-03") == "3 Mar 2025"
    assert docname.label("", "") == "document"


def test_the_macro_prints_the_name_then_the_id_and_links_when_asked():
    tpl = _env.from_string('{% from "_doc.html" import doc_ref %}{{ doc_ref(i, t, d) }}|{{ doc_ref(i, t, d, "/x/y") }}')
    plain, linked = tpl.render(i="a" * 16, t="visit_note", d="2025-03-03").split("|")
    assert plain == 'visit note, 3 Mar 2025 <span class="muted doc-id"><code>' + "a" * 16 + "</code></span>"
    assert linked.startswith('<a href="/x/y">visit note, 3 Mar 2025</a> ')
    unknown = _env.from_string('{% from "_doc.html" import doc_ref %}{{ doc_ref(i, none, none) }}').render(i="b" * 16)
    assert unknown.startswith("document <span") and "b" * 16 in unknown
    assert Environment(loader=FileSystemLoader(HERE / "templates"))  # the shared file loads on its own


def test_trends_follow_ups_name_documents_by_type_and_date(hfx):
    page = _client(hfx).get("/trends?profile=pa").text
    section = page.split('id="follow-ups"', 1)[1] if 'id="follow-ups"' in page else page
    assert re.search(rf"from [a-z ]+, \d{{1,2}} [A-Z][a-z][a-z] \d{{4}} <span class=\"muted doc-id\"><code>{HEX}</code>", section)
    assert not re.search(rf"from <code>{HEX}</code>", page)
    _no_file_names(hfx, page)


def test_the_trends_timeline_names_documents_by_type_and_date(hfx):
    page = _client(hfx).get("/trends?profile=pa").text
    assert "<th>Document</th>" in page
    rows = re.findall(r"<tr>\s*<td>\d{1,2} [A-Z][a-z]{2} \d{4}</td><td>(.*?)</td>", page, re.S)
    assert rows
    for cell in rows:
        assert re.fullmatch(rf"[a-z ]+(, \d{{1,2}} [A-Z][a-z][a-z] \d{{4}})? <span class=\"muted doc-id\"><code>{HEX}</code></span>", cell)
    _no_file_names(hfx, page)


def test_duplicates_name_documents_by_type_and_date(hfx):
    page = _client(hfx).get("/duplicates?profile=pa").text
    assert len(_small(page)) >= 2
    assert re.search(rf"[a-z ]+, \d{{1,2}} [A-Z][a-z][a-z] \d{{4}} <span class=\"muted doc-id\"><code>{HEX}", page)
    assert not re.search(rf"<li><code>{HEX}</code>", page)
    _no_file_names(hfx, page)


def test_the_review_heading_names_the_document_and_the_page_still_resolves(rfx):  # noqa: F811
    doc = _id(rfx, "letterhead")
    c = review_client(rfx)
    r = c.get(f"/review/pa/{doc}")
    assert r.status_code == 200
    h1 = re.search(r"<h1>(.*?)</h1>", r.text, re.S).group(1)
    assert h1.startswith("Review ") and f'<code>{doc}</code></span>' in h1 and "doc-id" in h1
    assert f'src="/review/pa/{doc}/page/1.png"' in r.text and f'action="/review/pa/{doc}"' in r.text
    _no_file_names(rfx, r.text)


def test_a_hostile_type_is_escaped():
    out = _env.from_string('{% from "_doc.html" import doc_ref %}{{ doc_ref(i, t, d) }}').render(i="a" * 16, t="<b>x</b>", d="2025-03-03")
    assert "&lt;b&gt;" in out and "<b>" not in out


def test_duplicates_show_the_document_date_not_the_result_day(hfx):
    note = {"doc_id": "c" * 16, "source_kind": "digital", "doc_type": "visit_note", "doc_date": "2025-04-02", "pages": 1,
            "lab_results": [{"page": 1, "collected_at": "2025-03-14", "analyte_raw": "Hemoglobin A1c", "value_raw": "5.9",
                             "value_num": 5.9, "unit_raw": "%"}]}
    (hfx.data_root / "verified" / "pa" / f"{'c' * 16}.json").write_text(json.dumps(note), encoding="utf-8")
    run_rebuild(hfx.ctx, hfx.cfg)
    page = _client(hfx).get("/duplicates?profile=pa").text
    assert f'visit note, 2 Apr 2025 <span class="muted doc-id"><code>{"c" * 16}</code>' in page
    assert f'visit note, 14 Mar 2025 <span class="muted doc-id"><code>{"c" * 16}</code>' not in page
