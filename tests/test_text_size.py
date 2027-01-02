"""The Text size pick (Normal, Large, Extra large): kept like Appearance, applied by the server on every page."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from diagnoser import trends
from diagnoser.fixtures import write_demo_history
from diagnoser.rebuild import run_rebuild
from diagnoser.serve import page_base
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState, TEXT_COOKIE

PORT = 54381
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
CSS = (Path(page_base.__file__).parent / "static" / "app.css").read_text(encoding="utf-8")


def _client(fx, mode: str = "fixtures"):
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    return state, TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)


def _meta(size: str) -> str:
    return f'<meta name="diagnoser-text-size" content="{size}">'


def test_the_pick_is_kept_in_a_cookie_and_applied_to_the_page(fx):
    _, c = _client(fx)
    r0 = c.get("/trends")
    assert "diagnoser-text-size" not in r0.text  # Normal adds nothing
    assert 'action="/settings/text-size"' in r0.text and 'value="normal" aria-pressed="true"' in r0.text

    for size in ("large", "xlarge"):
        r = c.post("/settings/text-size", data={"size": size, "next": "/trends?profile=pb"}, headers=POST)
        assert r.status_code == 303 and r.headers["location"] == "/trends?profile=pb"
        cookie = r.headers["set-cookie"]
        assert f"{TEXT_COOKIE}={size}" in cookie and "HttpOnly" in cookie and "SameSite=strict" in cookie
        assert f"Max-Age={400 * 24 * 3600}" in cookie  # kept for a later visit, not only while the window is open
        for path in ("/", "/review", "/medications", "/issues", "/trends", "/briefs", "/setup", "/sent"):
            page = c.get(path).text
            assert _meta(size) in page and f'value="{size}" aria-pressed="true"' in page, path

    r = c.post("/settings/text-size", data={"size": "normal", "next": "/setup"}, headers=POST)
    assert f'{TEXT_COOKIE}=""' in r.headers["set-cookie"]
    assert "diagnoser-text-size" not in c.get("/").text
    c.cookies.set(TEXT_COOKIE, "<script>")  # anything unknown counts as Normal and is never echoed
    page = c.get("/").text
    assert "diagnoser-text-size" not in page and "<script>" not in page


def test_text_size_and_appearance_are_kept_apart(fx):
    _, c = _client(fx)
    c.post("/settings/theme", data={"theme": "dark", "next": "/"}, headers=POST)
    c.post("/settings/text-size", data={"size": "large", "next": "/"}, headers=POST)
    page = c.get("/").text
    assert _meta("large") in page and '<meta name="color-scheme" content="dark">' in page


def test_the_post_only_returns_to_this_page(fx):
    _, c = _client(fx)
    for bad_next in ("https://evil.example/", "//evil.example", "/\\evil", "javascript:alert(1)", ""):
        r = c.post("/settings/text-size", data={"size": "large", "next": bad_next}, headers=POST)
        assert r.status_code == 303 and r.headers["location"] == "/", bad_next
    r = c.post("/settings/text-size", data={"size": "large", "next": "/"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_pages_without_the_shell_take_the_pick(fx):
    _, c = _client(fx, mode="real")  # no session: the sign-in page
    c.cookies.set(TEXT_COOKIE, "xlarge")
    r = c.get("/")
    assert r.status_code != 200 and _meta("xlarge") in r.text and "site-header" not in r.text


def test_chart_pages_draw_larger_text(fx):
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    _, c = _client(fx)
    link = re.search(r'href="(/trends/pa/[^"?]+)', c.get("/trends?profile=pa").text).group(1)
    assert '"font":{"size":' not in c.get(link).text
    for size, scale in trends.TEXT_SCALES.items():
        c.cookies.set(TEXT_COOKIE, size)
        assert f'"font":{{"size":{round(12 * scale)}}}' in c.get(link).text, size


def test_the_stylesheet_scales_the_same_as_the_charts():
    for size, scale in trends.TEXT_SCALES.items():
        rule = f':root:has(> head > meta[name="diagnoser-text-size"][content="{size}"]) {{ font-size: {scale * 100:g}%; }}'
        assert rule in CSS, size
    screen = CSS[CSS.index("@media screen {"):CSS.index("/* Profile identity")]
    assert screen.count("diagnoser-text-size") == len(trends.TEXT_SCALES)  # paper keeps Normal


def test_controls_that_hold_text_grow_with_it():
    for token in ("--control-h: 2.25rem;", "--sidebar-w: 16rem;", "--content-w: 55rem;"):
        assert token in CSS, token
