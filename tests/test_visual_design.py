"""The page's shared look (Phase 3): one set of tokens, light and dark in step, every status styled."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser.serve import app, dashboard, possibilities, spotcheck
from diagnoser.serve.app import ServeState, create_app

CSS = (Path(app.__file__).parent / "static" / "app.css").read_text(encoding="utf-8")
TEMPLATES = Path(app.__file__).parent / "templates"
PORT = 54371
ORIGIN = f"http://127.0.0.1:{PORT}"


def _root_blocks() -> tuple[set[str], set[str]]:
    light = re.search(r"^:root \{(.*?)^\}", CSS, re.S | re.M).group(1)
    dark = re.search(r"@media \(prefers-color-scheme: dark\) \{\s*:root \{(.*?)\}", CSS, re.S).group(1)
    names = lambda block: set(re.findall(r"(--[a-z0-9-]+)\s*:", block))  # noqa: E731
    return names(light), names(dark)


def test_every_variable_the_css_reads_is_defined():
    defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", CSS))
    used = set(re.findall(r"var\((--[a-z0-9-]+)", CSS))
    assert used <= defined, sorted(used - defined)


def test_dark_mode_sets_every_colour_light_mode_sets():
    light, dark = _root_blocks()
    colours = {n for n in light if not n.startswith(("--space-", "--radius"))}
    assert colours <= dark, sorted(colours - dark)


def test_the_four_status_colours_exist_for_banners_and_badges():
    for status in ("ok", "warn", "info", "fail"):
        assert f"--{status}-bg" in CSS and f"--{status}-fg" in CSS
        assert re.search(rf"\.badge\.{status}\b", CSS), status
        assert re.search(rf"\.banner\.{status}\b", CSS), status


def test_every_message_level_has_a_style():
    levels = {lvl for table in (app.MESSAGES, possibilities.MESSAGES, spotcheck.MESSAGES) for lvl, _text in table.values()}
    for level in levels:
        assert re.search(rf"(^|[\s,]){re.escape('.' + level)}\b", CSS, re.M), level


def test_narrow_and_half_screen_layouts_exist():
    assert "@media (max-width: 640px)" in CSS and "@media (max-width: 960px)" in CSS
    narrow = CSS[CSS.index("@media (max-width: 640px)"):]
    assert "table { display: block; overflow-x: auto" in narrow  # wide tables scroll inside their card
    assert "@media print" in CSS


def test_table_columns_keep_whole_words_but_paths_still_wrap():
    # `anywhere` on every cell let a column shrink below its longest word ("Activitie s");
    # long unbroken tokens (codes, file paths) keep it so they don't widen their table.
    assert "td, th { overflow-wrap: break-word; }" in CSS
    assert re.search(r"td code, li code, p code, \.path \{ overflow-wrap: anywhere; \}", CSS)
    for name in ("inventory.html", "review_queue.html", "share.html"):
        assert 'class="path"' in (TEMPLATES / name).read_text(encoding="utf-8"), name


def test_templates_take_colours_from_the_stylesheet():
    for page in TEMPLATES.glob("*.html"):
        text = page.read_text(encoding="utf-8")
        assert "<style" not in text, page.name
        assert not re.search(r'style="[^"]*(?:color|background)', text), page.name


def _home_with(fx, monkeypatch, **overrides):
    real = dashboard.build_model

    def build(*a, **k):
        return real(*a, **k) | overrides

    monkeypatch.setattr(dashboard, "build_model", build)
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return client.get("/").text


def _card_class(html: str, card_id: str) -> str:
    return re.search(rf'<article class="([^"]*)" id="{card_id}">', html).group(1)


def test_cards_that_need_attention_carry_their_status(fx, monkeypatch):
    html = _home_with(fx, monkeypatch, open_flags_count=2, cache_ready=True, follow_ups_overdue_count=1,
                      follow_ups_open_count=1, review_waiting=3, meds_stale=True, last_backup=None)
    assert "status-fail" in _card_class(html, "dash-issues")
    assert "status-fail" in _card_class(html, "dash-followups")
    assert "status-warn" in _card_class(html, "dash-records")
    assert "status-warn" in _card_class(html, "dash-medications")
    assert "status-warn" in _card_class(html, "dash-backup")


def test_calm_cards_carry_no_status_and_counts_are_blue(fx, monkeypatch):
    html = _home_with(fx, monkeypatch, open_flags_count=0, cache_ready=True, follow_ups_overdue_count=0,
                      follow_ups_due_soon_count=0, follow_ups_open_count=2, review_waiting=0,
                      spot_check_waiting=0, inv_pending=0, meds_stale=False,
                      last_backup={"last_backup_date": "2026-12-01"}, days_ago=6)
    for card in ("dash-issues", "dash-medications", "dash-followups", "dash-records", "dash-backup"):
        assert "status-" not in _card_class(html, card), card
    assert '<span class="badge info">2 open</span>' in html
    assert re.search(r'<span class="badge info">\d+ active</span>', html)


@pytest.mark.parametrize("days, warn", [(31, True), (30, False)])
def test_an_old_backup_turns_the_card_amber(fx, monkeypatch, days, warn):
    html = _home_with(fx, monkeypatch, last_backup={"last_backup_date": "2026-11-01"}, days_ago=days)
    assert ("status-warn" in _card_class(html, "dash-backup")) is warn
