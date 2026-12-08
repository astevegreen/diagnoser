"""The brief previewed on the page, with sections left out, and saved as a PDF in one click (Phase 3)."""

from datetime import date

import pymupdf
import pytest
from fastapi.testclient import TestClient

from diagnoser import brief, trends
from diagnoser.fixtures import write_demo_history
from diagnoser.rebuild import run_rebuild
from diagnoser.serve import briefs
from diagnoser.serve.app import ServeState, create_app

PORT = 54331
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def _fake_pdf(html_path, pdf_path, edge=None, timeout=None):
    """Stands in for headless Edge: a one-page PDF."""
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "brief", fontsize=11)
    doc.save(pdf_path)
    doc.close()


@pytest.fixture
def page(fx):
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return fx, client


def _assemble(fx, **kw):
    conn = trends.open_cache(fx.ctx.cache_db)
    conn.row_factory = None
    try:
        return brief.assemble(conn, "pa", "2026-12-07", **kw)
    finally:
        conn.close()


# ---- assembly ----------------------------------------------------------------------------


def test_only_known_section_names_are_hidden_in_brief_order():
    assert brief.hidden_sections(["open_loops", "nope", "labs", "../x"]) == ("labs", "open_loops")
    assert brief.hidden_sections(None) == ()


def test_a_hidden_section_is_neither_printed_nor_cited(page):
    fx, _ = page
    full = _assemble(fx)
    assert full["cited"], "the demo history cites at least one document"
    cut = _assemble(fx, hidden=("labs", "allergies", "open_loops"))
    assert cut["hidden"] == ["labs", "allergies", "open_loops"]
    assert cut["cited"] == []  # only these sections cite pages
    html = brief.render_html(cut)
    for name in cut["hidden"]:
        assert brief.TITLES[name] not in html
    assert brief.TITLES["issues"] in html


def test_the_saved_file_keeps_its_own_policy_and_no_toolbar(page):
    fx, _ = page
    html = brief.render_html(_assemble(fx))
    assert 'http-equiv="Content-Security-Policy"' in html
    assert "preview-bar" not in html and "<script" not in html


# ---- the page -----------------------------------------------------------------------------


def test_the_briefs_page_offers_a_preview_with_a_box_per_section(page):
    _, client = page
    html = client.get("/briefs", params={"profile": "pa"}).text
    assert 'action="/briefs/pa/preview"' in html
    assert 'formaction="/briefs/pa/render"' in html
    for name in brief.SECTIONS:
        assert f'value="{name}"' in html


def test_the_preview_is_the_brief_under_its_own_policy(page):
    _, client = page
    r = client.get("/briefs/pa/preview")
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == briefs.PREVIEW_CSP
    assert 'http-equiv="Content-Security-Policy"' not in r.text  # the header is the policy, not a second meta one
    body, sri = briefs.preview_js()
    assert f'integrity="{sri}"' in r.text and 'src="/static/brief-preview.js"' in r.text
    assert "window.print" in body.decode("utf-8")
    js = client.get("/static/brief-preview.js")
    assert js.status_code == 200 and js.content == body
    for name in brief.SECTIONS:
        assert _h2(name) in r.text


def _h2(name):
    """A section's heading; its title alone is also on the toggle's label."""
    return f"<h2>{brief.TITLES[name]}"


def test_unticking_a_section_drops_it_from_the_preview_and_the_save_form(page):
    _, client = page
    shown = [n for n in brief.SECTIONS if n != "labs"]
    r = client.get("/briefs/pa/preview", params={"picked": "1", "show": shown})
    assert _h2("labs") not in r.text and _h2("issues") in r.text
    assert 'name="show" value="labs">' in r.text  # its box is there, unticked
    assert '<input type="hidden" name="hide" value="labs">' in r.text
    # Nothing ticked hides everything; `hide` alone works without the toggles.
    none = client.get("/briefs/pa/preview", params={"picked": "1"}).text
    assert _h2("issues") not in none
    assert _h2("labs") not in client.get("/briefs/pa/preview", params={"hide": "labs"}).text


def test_save_as_pdf_renders_without_the_hidden_sections_and_offers_a_download(page, monkeypatch):
    fx, client = page
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    r = client.post("/briefs/pa/render", data={"hide": ["labs"]}, headers=POST)
    today = date.today().isoformat()
    assert r.status_code == 303 and r.headers["location"] == f"/briefs/pa/{today}?saved=1"
    saved = (fx.data_root / "exports" / "pa" / f"{today}-brief" / brief.HTML).read_text(encoding="utf-8")
    assert brief.TITLES["labs"] not in saved and brief.TITLES["issues"] in saved

    view = client.get(r.headers["location"]).text
    assert "Saved" in view and f"/briefs/pa/{today}/brief.pdf?download=1" in view
    dl = client.get(f"/briefs/pa/{today}/brief.pdf", params={"download": "1"})
    assert dl.headers["content-disposition"] == f'attachment; filename="pa-{today}-brief.pdf"'
    assert dl.content.startswith(b"%PDF")


def test_a_save_that_cant_write_says_so_on_the_page(page, monkeypatch):
    _, client = page

    def full_disk(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(brief, "render", full_disk)
    r = client.post("/briefs/pa/render", data={}, headers=POST)
    assert r.status_code == 422 and "couldn&#39;t be saved" in r.text
    assert "disk full" not in r.text


@pytest.mark.parametrize("path", ["/briefs/zz/preview", "/briefs/..%2Fx/preview"])
def test_an_unknown_profile_has_no_preview(page, path):
    _, client = page
    assert client.get(path).status_code == 404
    assert client.post(path.replace("preview", "render"), headers=POST).status_code == 404
