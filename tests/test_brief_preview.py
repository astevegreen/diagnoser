"""The brief previewed on the page, with sections left out, and saved as a PDF in one click (Phase 3)."""

import re
from datetime import date

import pymupdf
import pytest
from fastapi.testclient import TestClient

from diagnoser import brief, gates, trends
from diagnoser.errors import GateRefused, UserError
from diagnoser.fixtures import write_demo_history
from diagnoser.rebuild import run_rebuild
from diagnoser.serve import briefs
from diagnoser.serve.app import CSP, ServeState, create_app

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
    assert brief.TITLES["medications"] in html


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
    empty = {n for n in brief.HIDDEN_WHEN_EMPTY if not _assemble(page[0])["sections"][n]["rows"]}
    for name in brief.SECTIONS:
        assert (_h2(name) in r.text) is (name not in empty), name


def _h2(name):
    """A section's heading; its title alone is also on the toggle's label."""
    return f"<h2>{brief.TITLES[name]}"


def test_unticking_a_section_drops_it_from_the_preview_and_the_save_form(page):
    _, client = page
    shown = [n for n in brief.SECTIONS if n != "labs"]
    r = client.get("/briefs/pa/preview", params={"picked": "1", "show": shown})
    assert _h2("labs") not in r.text and _h2("medications") in r.text
    assert 'name="show" value="labs">' in r.text  # its box is there, unticked
    assert '<input type="hidden" name="hide" value="labs">' in r.text
    # Nothing ticked hides everything; `hide` alone works without the toggles.
    none = client.get("/briefs/pa/preview", params={"picked": "1"}).text
    assert _h2("medications") not in none
    assert _h2("labs") not in client.get("/briefs/pa/preview", params={"hide": "labs"}).text


def test_save_as_pdf_renders_without_the_hidden_sections_and_offers_a_download(page, monkeypatch):
    fx, client = page
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    r = client.post("/briefs/pa/render", data={"hide": ["labs"]}, headers=POST)
    today = date.today().isoformat()
    assert r.status_code == 303 and r.headers["location"] == f"/briefs/pa/{today}?saved=1"
    saved = (fx.data_root / "exports" / "pa" / f"{today}-brief" / brief.HTML).read_text(encoding="utf-8")
    assert _h2("labs") not in saved and _h2("medications") in saved

    view = client.get(r.headers["location"]).text
    assert "Your brief is saved as a PDF." in view and f"/briefs/pa/{today}/brief.pdf?download=1" in view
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


def test_a_hidden_section_saves_no_rows(page):
    fx, _ = page
    cut = _assemble(fx, hidden=("labs",))
    assert cut["sections"]["labs"]["rows"] == [] and cut["sections"]["labs"]["hidden"] is True
    assert _assemble(fx)["sections"]["labs"]["rows"], "the demo history has labs to leave out"


@pytest.mark.parametrize("name", brief.SECTIONS)
def test_any_one_section_can_be_left_out_of_the_saved_pdf(page, monkeypatch, name):
    fx, client = page
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    r = client.post("/briefs/pa/render", data={"hide": [name]}, headers=POST)
    assert r.status_code == 303, r.text[:300]
    saved = (fx.data_root / "exports" / "pa" / f"{date.today().isoformat()}-brief" / brief.HTML).read_text(encoding="utf-8")
    assert _h2(name) not in saved


def test_save_as_pdf_is_refused_on_an_unencrypted_portable_machine(page, monkeypatch):
    fx, client = page
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)

    def refuse(*_a, what, **_k):
        raise GateRefused(f"{what} refused: this machine is marked portable, and BitLocker reports C: off")

    monkeypatch.setattr(gates, "check_encryption", refuse)
    r = client.post("/briefs/pa/render", data={}, headers=POST)
    assert r.status_code == 422 and "Save the brief refused" in r.text
    assert not (fx.data_root / "exports" / "pa" / f"{date.today().isoformat()}-brief").exists()


def test_save_as_pdf_needs_the_pages_origin(page, monkeypatch):
    fx, client = page
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    assert client.post("/briefs/pa/render", data={}).status_code == 403
    assert not (fx.data_root / "exports" / "pa").exists()


def test_a_preview_that_fails_keeps_the_strict_policy(page, monkeypatch):
    _, client = page

    def stale(*_a, **_k):
        raise UserError("the cache is behind the event files; run Update database first")

    monkeypatch.setattr(brief, "current", stale)
    r = client.get("/briefs/pa/preview")
    assert r.status_code == 422 and r.headers["content-security-policy"] == CSP
    assert client.get("/briefs").headers["content-security-policy"] == CSP


def test_the_questions_print_first_then_the_issues_and_the_preview_names_what_is_left_out(page):
    fx, client = page
    blank = client.get("/briefs/pa/preview").text
    assert _h2("questions") not in blank and _h2("issues") not in blank
    (named,) = re.findall(r"<span class=\"note\" data-left-empty>(.*?)</span>", blank)
    assert brief.TITLES["questions"] in named and brief.TITLES["issues"] in named and brief.TITLES["labs"] not in named
    client.post("/briefs/pa/questions", data={"questions": "Ask about evening fatigue"}, headers=POST)
    client.post("/issues/pa", data={"action": "create", "title": "Knee ache"}, headers=POST)
    run_rebuild(fx.ctx, fx.cfg)
    page_now = client.get("/briefs/pa/preview").text
    at = [page_now.index(_h2(n)) for n in ("questions", "issues", "labs", "medications", "allergies")]
    assert at == sorted(at)
    without = client.get("/briefs/pa/preview", params={"hide": "questions"}).text
    assert "Ask about evening fatigue" not in without and _h2("issues") in without
    assert "data-left-empty" not in brief.render_html(_assemble(fx))


def test_owner_questions_save_preview_clear_and_validate(page):
    from diagnoser import brief_agent

    fx, client = page
    today = date.today().isoformat()

    # Blank Questions box shows preview-only hint, absent from saved HTML
    preview_blank = client.get("/briefs/pa/preview").text
    assert "Type your own questions on the" in preview_blank
    assert 'class="empty no-print"' in preview_blank
    saved_blank = brief.render_html(_assemble(fx))
    assert "Type your own questions on the" not in saved_blank

    # Reject >5 lines with 422 and preserve typed text
    six_lines = "\n".join(f"Note {i}" for i in range(1, 7))
    r_bad = client.post("/briefs/pa/questions", data={"questions": six_lines}, headers=POST)
    assert r_bad.status_code == 422
    assert "up to 5 questions or notes" in r_bad.text
    assert "Note 6" in r_bad.text

    # Save 2 notes without forced '?'
    r_save = client.post(
        "/briefs/pa/questions",
        data={"questions": "Recheck thyroid panel\nAsk about evening fatigue"},
        headers=POST,
    )
    assert r_save.status_code == 303
    assert r_save.headers["location"] == "/briefs?profile=pa&msg=brief_questions_saved#questions"
    assert "Questions for the doctor saved" in client.get("/briefs?profile=pa&msg=brief_questions_saved").text

    # Appears in preview and saved brief HTML without blank hint
    preview_filled = client.get("/briefs/pa/preview").text
    assert "Recheck thyroid panel" in preview_filled
    assert "Ask about evening fatigue" in preview_filled
    assert "Type your own questions on the" not in preview_filled
    assert "Recheck thyroid panel" in brief.render_html(brief.current(fx.data_root, fx.ctx.cache_db, "pa", today))

    # Clearing takes out the owner's own only; an AI draft is listed apart from the box and stays until set aside
    asked = ["First agent question?", "Second agent question?", "Third agent question?"]
    brief_agent.draft(fx.data_root, fx.ctx.cache_db, "pa", asked, today=today)
    assert client.post("/briefs/pa/questions", data={"questions": "   \n  "}, headers=POST).status_code == 303
    assert brief_agent.latest(fx.data_root, "pa", today) == {"drafted": today, "questions": asked}
    page_html = client.get("/briefs?profile=pa").text
    assert 'If you let AI tools read your records (on <a href="/#agent-data">Home</a>), they can read these questions too, with the names on your privacy lists hidden.' in page_html
    assert f"Drafted by an AI tool on {today}" in page_html and "<li>First agent question?</li>" in page_html
    box = page_html.split('name="questions"', 1)[1].split("</textarea>", 1)[0]
    assert "First agent question?" not in box

    stale = client.post("/briefs/pa/questions", data={"action": "set_aside", "draft": "0" * 16}, headers=POST)
    assert stale.status_code == 422 and "a newer draft has arrived" in stale.text
    ident = re.search(r'name="draft" value="([0-9a-f]{16})"', page_html).group(1)
    r = client.post("/briefs/pa/questions", data={"action": "set_aside", "draft": ident}, headers=POST)
    assert r.headers["location"] == "/briefs?profile=pa&msg=brief_draft_set_aside#questions"
    assert brief_agent.latest(fx.data_root, "pa", today) is None
    assert "First agent question?" not in client.get("/briefs/pa/preview").text
    assert "Drafted by an AI tool" not in client.get("/briefs?profile=pa").text


def test_questions_that_cant_be_read_are_said_and_no_box_offers_to_save_over_them(page):
    from diagnoser import brief_agent

    fx, client = page
    today = date.today().isoformat()
    brief_agent.save_owner_questions(fx.data_root, "pa", ["Recheck thyroid panel"])
    path = brief.export_dir(fx.data_root, "pa", today) / brief_agent.OWNER
    path.write_text("half a file", encoding="utf-8")

    shown = client.get("/briefs?profile=pa").text
    assert "Your saved questions aren" in shown and f"exports/pa/{today}-brief/owner-questions.json" in shown
    assert 'name="questions"' not in shown and "Save questions" not in shown
    assert brief_agent.NOT_READ.replace("'", "&#39;") in client.get("/briefs/pa/preview").text

    # A page opened before the fault: the typed words come back and the file is left alone.
    r = client.post("/briefs/pa/questions", data={"questions": "Typed just now"}, headers=POST)
    assert r.status_code == 422 and "Typed just now</textarea>" in r.text and "Questions couldn&#39;t be saved: the file" in r.text
    r = client.post("/briefs/pa/questions", data={"action": "set_aside", "draft": "0" * 16}, headers=POST)
    assert r.status_code == 422
    assert path.read_text(encoding="utf-8") == "half a file"


def test_earlier_questions_are_asked_about_on_the_page_and_the_preview_before_a_save(page, monkeypatch):
    from diagnoser import brief_agent

    fx, client = page
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    brief_agent.save_owner_questions(fx.data_root, "pa", ["Older one", "Older two"], "2020-01-02")
    for url in ("/briefs?profile=pa", "/briefs/pa/preview"):
        html = client.get(url).text
        assert "Still want to ask these?" in html and html.count('value="keep"') == 2
        assert f"yours, from {'2 Jan 2020' if 'preview' in url else '2020-01-02'}" in html
    assert "Older one" not in html.split("Still want to ask these?")[0]  # not in the printed list
    assert "Older one" not in client.get("/briefs?profile=pa").text.split("<textarea", 1)[1].split("</textarea>")[0]

    r = client.post("/briefs/pa/render", data={}, headers=POST)
    assert r.status_code == 422 and "keep or remove each one" in r.text
    assert client.post("/briefs/pa/render", data={"hide": ["questions"]}, headers=POST).status_code == 303  # none would print

    keys = re.findall(r'name="q-([0-9a-f]{16})" value="keep"', html)
    r = client.post("/briefs/pa/questions", data={"action": "earlier", f"q-{keys[0]}": "keep"}, headers=POST)
    assert r.status_code == 422 and "choose Keep or Remove for each question" in r.text
    r = client.post("/briefs/pa/questions", headers=POST, data={
        "action": "earlier", f"q-{keys[0]}": "keep", f"q-{keys[1]}": "remove", "return_to": "preview", "hide": "labs", "view": "printed"})
    assert r.status_code == 303 and r.headers["location"] == "/briefs/pa/preview?hide=labs&view=printed#questions"
    html = client.get("/briefs/pa/preview").text
    assert "<li>Older one</li>" in html and "Older two" not in html and "Still want" not in html
    assert client.post("/briefs/pa/render", data={}, headers=POST).status_code == 303
