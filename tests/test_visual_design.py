"""The page's shared look (Phase 3): one set of tokens, light and dark in step, every status styled."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser.serve import dashboard, messages, page_base, possibilities, ranges, safety, spotcheck
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

CSS = (Path(page_base.__file__).parent / "static" / "app.css").read_text(encoding="utf-8")
TEMPLATES = Path(page_base.__file__).parent / "templates"
PORT = 54371
ORIGIN = f"http://127.0.0.1:{PORT}"


def _tokens(block: str) -> dict[str, str]:
    block = re.sub(r"/\*.*?\*/", "", block, flags=re.S)
    return dict(re.findall(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", block))


ROOT = _tokens(re.search(r"^:root \{(.*?)^\}", CSS, re.S | re.M).group(1))


def _pair(value: str) -> tuple[str, str]:
    """The light and dark halves of a `light-dark(#light, #dark)` token."""
    m = re.fullmatch(r"light-dark\((#[0-9a-f]{6}), (#[0-9a-f]{6})\)", value.strip())
    assert m, value
    return m.group(1), m.group(2)


def _contrast(a: str, b: str) -> float:
    def lum(hex_: str) -> float:
        rgb = [int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_every_variable_the_css_reads_is_defined():
    defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", CSS))
    used = set(re.findall(r"var\((--[a-z0-9-]+)", CSS))
    assert used <= defined, sorted(used - defined)


def test_every_colour_token_carries_a_light_and_a_dark_value():
    colours = {n: v for n, v in ROOT.items() if re.search(r"#[0-9a-f]{3,8}\b|rgb\(", v)}
    assert len(colours) > 20
    for name, value in colours.items():
        assert "light-dark(" in value, name
    # The page's Light / Dark pick (a <meta> the server writes) wins over Windows.
    for scheme in ("light", "dark"):
        assert f':root:has(> head > meta[name="color-scheme"][content="{scheme}"]) {{ color-scheme: {scheme}; }}' in CSS


TEXT_PAIRS = [
    ("--ink", "--canvas"), ("--ink", "--surface"), ("--ink", "--surface-2"),
    ("--ink-2", "--canvas"), ("--ink-2", "--surface"), ("--ink-2", "--surface-2"),
    ("--ink-3", "--surface"), ("--ink-3", "--surface-2"),
    ("--accent", "--canvas"), ("--accent", "--surface"), ("--accent", "--accent-soft"), ("--accent-hover", "--surface"),
    ("--on-accent", "--accent"), ("--on-accent", "--accent-hover"),
    ("--ok-fg", "--ok-bg"), ("--warn-fg", "--warn-bg"), ("--fail-fg", "--fail-bg"), ("--info-fg", "--info-bg"),
    ("--pill-fg", "--pill-bg"),
]


@pytest.mark.parametrize("fg, bg", TEXT_PAIRS)
def test_text_colours_meet_wcag_aa_in_light_and_dark(fg, bg):
    for half, scheme in enumerate(("light", "dark")):
        ratio = _contrast(_pair(ROOT[fg])[half], _pair(ROOT[bg])[half])
        assert ratio >= 4.5, (fg, bg, scheme, round(ratio, 2))


@pytest.mark.parametrize("status", ["ok", "warn", "fail", "info"])
def test_status_marks_stand_out_from_the_card(status):
    # Dots and rules carry meaning without text, so they need 3:1 (WCAG 1.4.11).
    for half, scheme in enumerate(("light", "dark")):
        ratio = _contrast(_pair(ROOT[f"--{status}-solid"])[half], _pair(ROOT["--surface"])[half])
        assert ratio >= 3, (status, scheme, round(ratio, 2))


def test_profile_colours_are_readable_on_their_own_tint():
    slots = re.findall(r'\[data-profile-slot="\d"\], \[data-slot="\d"\] \{([^}]*)\}', CSS)
    assert len(slots) == 4
    for block in slots:
        tokens = _tokens(block)
        for half in (0, 1):
            ratio = _contrast(_pair(tokens["--profile-accent"])[half], _pair(tokens["--profile-soft"])[half])
            assert ratio >= 4.5, (block, half, round(ratio, 2))


def test_the_four_status_colours_exist_for_banners_and_badges():
    for status in ("ok", "warn", "info", "fail"):
        assert f"--{status}-bg" in CSS and f"--{status}-fg" in CSS
        assert re.search(rf"\.badge\.{status}\b", CSS), status
        assert re.search(rf"\.banner\.{status}\b", CSS), status


def test_every_message_level_has_a_style():
    levels = {lvl for table in (messages.MESSAGES, possibilities.MESSAGES, ranges.MESSAGES, safety.MESSAGES, spotcheck.MESSAGES) for lvl, _text in table.values()}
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


@pytest.mark.parametrize("name", ["briefs", "duplicates", "garmin", "genome", "inventory", "issues", "mappings", "medications",
                                  "phone", "ranges", "review_queue", "safety", "share", "sources", "spot_check", "trends"])
def test_each_nav_page_opens_with_a_one_line_intro(name):
    """docs/design-system.md §7: the page head carries a `.page-lede` saying what the page is for."""
    text = (TEMPLATES / f"{name}.html").read_text(encoding="utf-8")
    head = re.search(r'<header class="page-head">(.*?)</header>', text, re.S)
    assert head and head.group(1).count('<p class="page-lede">') == 1, name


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


def test_a_row_of_links_wraps_on_a_phone_and_the_appearance_buttons_dont():
    assert re.search(r"^nav\.segmented \{ flex-wrap: wrap; \}", CSS, re.M)
    assert "wrap" not in re.search(r"^\.segmented \{([^}]*)\}", CSS, re.M).group(1)
    assert '<nav class="segmented"' in (TEMPLATES / "_vitals.html").read_text(encoding="utf-8")
