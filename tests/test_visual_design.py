"""The page's shared look (Phase 3): one set of tokens, light and dark in step, every status styled."""

from __future__ import annotations

import re
from pathlib import Path

from diagnoser.serve import app, possibilities, spotcheck

CSS = (Path(app.__file__).parent / "static" / "app.css").read_text(encoding="utf-8")
TEMPLATES = Path(app.__file__).parent / "templates"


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


def test_templates_take_colours_from_the_stylesheet():
    for page in TEMPLATES.glob("*.html"):
        text = page.read_text(encoding="utf-8")
        assert "<style" not in text or page.name == "brief_view.html", page.name
        assert not re.search(r'style="[^"]*(?:color|background)', text), page.name
