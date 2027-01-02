"""The Briefs page: a profile's rendered briefs, listed and shown (PLAN §4.5)."""

import pytest
from fastapi.testclient import TestClient

from diagnoser import brief
from diagnoser.fixtures import write_demo_brief
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, ServeState

PORT = 54321
ORIGIN = f"http://127.0.0.1:{PORT}"
DAY = "2026-11-30"


@pytest.fixture
def page(fx):
    write_demo_brief(fx, "pa", DAY)
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return fx, client


@pytest.mark.plants_files
def test_the_list_holds_the_profiles_rendered_briefs_newest_first(page):
    fx, client = page
    write_demo_brief(fx, "pa", "2026-12-01")
    write_demo_brief(fx, "pb", "2026-10-10")
    base = fx.data_root / "exports" / "pa"
    (base / "2026-12-02-brief").mkdir()  # drafted questions only
    (base / "2026-12-02-brief" / "draft-questions.json").write_text("{}", encoding="utf-8")
    (base / "notes").mkdir()
    html = client.get("/briefs", params={"profile": "pa"}).text
    assert html.index("/briefs/pa/2026-12-01") < html.index(f"/briefs/pa/{DAY}")
    assert "2026-12-02" not in html and "2026-10-10" not in html and "notes" not in html
    assert "/briefs/pb/2026-10-10" in client.get("/briefs", params={"profile": "pb"}).text
    assert client.get("/briefs", params={"profile": "../private"}).status_code == 200  # an unknown token shows the first profile
    home = client.get("/").text
    assert 'href="/briefs"' in home or 'href="/briefs?' in home


def test_no_briefs_yet(page):
    fx, client = page
    assert "No briefs yet" in client.get("/briefs", params={"profile": "pb"}).text


def test_one_brief_is_shown_page_by_page_under_the_strict_policy(page):
    _, client = page
    r = client.get(f"/briefs/pa/{DAY}")
    assert r.status_code == 200 and r.headers["content-security-policy"] == CSP
    assert "<script" not in r.text and "style=" not in r.text
    for n in (1, 2):
        assert f"/briefs/pa/{DAY}/page/{n}.png" in r.text
        png = client.get(f"/briefs/pa/{DAY}/page/{n}.png")
        assert png.status_code == 200 and png.content.startswith(b"\x89PNG") and png.headers["cache-control"] == "no-store"
    pdf = client.get(f"/briefs/pa/{DAY}/brief.pdf")
    assert pdf.content.startswith(b"%PDF") and pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["content-disposition"] == f'inline; filename="pa-{DAY}-brief.pdf"'


@pytest.mark.parametrize("path", [
    "/briefs/pa/2020-01-01", "/briefs/zz/2026-11-30", "/briefs/pb/2026-11-30", "/briefs/pa/2026-11-30-brief", "/briefs/..%2Fpa/2026-11-30",
    "/briefs/pa/..%2F..%2Fprivate", "/briefs/pa/%2E%2E", "/briefs/pa/2026-11-30/page/0.png", "/briefs/pa/2026-11-30/page/3.png",
    "/briefs/pa/2026-11-30/page/-1.png", "/briefs/pa/2026-11-30/brief.json", "/briefs/pa/2020-01-01/brief.pdf",
])
def test_anything_else_is_not_found(page, path):
    fx, client = page
    r = client.get(path)
    assert r.status_code in (404, 422) and str(fx.base) not in r.text


def test_the_briefs_need_the_session(page):
    _, client = page
    client.cookies.clear()
    for path in ("/briefs", f"/briefs/pa/{DAY}", f"/briefs/pa/{DAY}/page/1.png", f"/briefs/pa/{DAY}/brief.pdf"):
        assert client.get(path).status_code == 403


@pytest.mark.parametrize("damage", [lambda data: b"not a pdf", lambda data: data.replace(b"/Pages 2 0 R", b"/Pages 9 0 R")])
def test_an_unreadable_pdf_says_so(page, damage):
    fx, client = page
    path = brief.export_dir(fx.data_root, "pa", DAY) / brief.PDF
    path.write_bytes(damage(path.read_bytes()))
    r = client.get(f"/briefs/pa/{DAY}")
    assert r.status_code == 200 and "can't be read" in r.text and "<img" not in r.text
    assert client.get(f"/briefs/pa/{DAY}/page/1.png").status_code == 404
    assert client.post(f"/briefs/pa/{DAY}", headers={"Origin": ORIGIN}).status_code == 405  # read only


def test_a_damaged_page_is_not_found_rather_than_an_error(page):
    fx, client = page
    path = brief.export_dir(fx.data_root, "pa", DAY) / brief.PDF
    data = path.read_bytes()
    broken = data.replace(b"/Kids[4 0 R", b"/Kids[2 0 R")  # the page tree holds itself: MuPDF raises its own error class
    assert broken != data
    path.write_bytes(broken)
    r = client.get(f"/briefs/pa/{DAY}/page/1.png")
    assert r.status_code == 404 and r.text == "Not found."
