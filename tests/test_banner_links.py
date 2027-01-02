"""A banner that names a page or button links to it (serve/banner_links.py; docs/design-system.md)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader
from markupsafe import Markup

from diagnoser import skipped, trends, versioning
from diagnoser.serve import banner_links, tasks
from diagnoser.serve.app import create_app
from diagnoser.serve.messages import MESSAGES
from diagnoser.serve.page_base import ServeState

TEMPLATES = Path(__file__).resolve().parents[1] / "src" / "diagnoser" / "serve" / "templates"
# A banner's opening tag to the end of its element (a paragraph, or the first line of a block)
BANNER = re.compile(r'<(p|div|span)\b[^>]*class="banner[^>]*>(.*?)</\1>', re.S)
# Values a banner shows whole: their text is written elsewhere, so the filter has to find the page names in it
TEXT_VALUES = re.compile(
    r"\{\{\s*\(?(?:message\[1\]|rebuild_notice\[1\]|error|problem|unreadable|blocked|source_issue|cfg_error"
    r"|nav\.version_notice|s\.text|s\.todo|inv\.error|missing\.error|task\.message|task\.error|p|line"
    r"|identities_error|profiles_error|gemini_key_error)(?!\w)[^}]*\}\}"
)


def _links(html: str) -> list[tuple[str, str]]:
    return re.findall(r'<a href="([^"]+)">([^<]+)</a>', html)


def test_the_text_is_escaped_and_only_known_phrases_become_links():
    got = banner_links.linked("<b>x</b>: press Import inbox & Garmin on Setup, then Update database.")
    assert _links(got) == [("/setup#step-import_rebuild", "Import inbox &amp; Garmin on Setup"),
                           ("/setup#update-database", "Update database")]
    assert got.startswith("&lt;b&gt;x&lt;/b&gt;: press ") and got.endswith("</a>.")
    assert banner_links.linked("Stopped & kept.") == "Stopped &amp; kept."
    assert banner_links.linked(None) == "" and banner_links.linked(Markup("<i>on Setup</i>")) == "<i>on Setup</i>"


def test_a_refused_action_is_not_offered_again_and_sections_are_linked_directly():
    assert banner_links.find("Update database refused: this machine is marked portable.") == []
    for text, href in {"Open the Privacy list section on Setup to save entries.": "/setup#identities",
                       "confirm it on Setup under Encrypted backup": "/setup#backup",
                       "Open Setup, Encrypted backup, check the fingerprint": "/setup#backup",
                       "a profile whose sex is male on Setup": "/setup#profiles",
                       "are turned off on the Home page first": "/#agent-data",
                       "Open Inventory to assign each file.": "/inventory#assign"}.items():
        assert [x["href"] for x in banner_links.find(text)] == [href]
    assert '<a href="/setup#update-database">Update database on Setup</a>' in trends.view_header("pa", "1-1", "set", stale=True)


def test_a_page_that_could_not_open_links_to_the_fix():
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True)
    env.filters["linked"] = banner_links.linked
    line = next(x for x in env.loader.get_source(env, "closed.html")[0].splitlines() if "{{ text" in x)
    assert _links(env.from_string(line).render(text="Press Update database on Setup, <then> reload.")) == [
        ("/setup#update-database", "Update database on Setup")]


def test_the_empty_review_page_says_when_documents_were_dismissed():
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True)
    text = env.loader.get_source(env, "review_done.html")[0]
    title = re.search(r'empty-state-title">(.*?)</p>', text).group(1)
    said = env.from_string(title).render
    assert said(progress={"skipped": 2}).endswith("every extracted document is verified or dismissed.")
    assert said(progress={"skipped": 0}).endswith("every document brought in for review is verified.")


def test_messages_that_say_what_to_press_link_to_it():
    texts = [t for _, t in MESSAGES.values()] + [versioning.skew_notice("older")] + [todo for _, todo in skipped._TEXTS.values()]
    naming = [t for t in texts if "on Setup" in t]
    assert len(naming) > 8
    for t in naming:
        assert _links(banner_links.linked(t)), t


def test_every_address_is_a_real_page_and_anchor(fx):
    c = TestClient(create_app(ServeState(ctx=fx.ctx, port=8765, mode="fixtures")), base_url="http://127.0.0.1:8765")
    every = "".join(p.read_text(encoding="utf-8") for p in TEMPLATES.glob("*.html"))
    for href in set(banner_links.PHRASES.values()):
        path, _, anchor = href.partition("#")
        assert c.get(path).status_code == 200, href
        if anchor and not anchor.startswith("step-"):  # the steps' ids are checked in test_repo.py
            assert f'id="{anchor}"' in every, href


@pytest.mark.parametrize("path", sorted(TEMPLATES.glob("*.html")), ids=lambda p: p.name)
def test_banner_text_goes_through_the_filter_and_named_pages_are_links(path):
    for m in BANNER.finditer(path.read_text(encoding="utf-8")):
        body = m.group(2)
        for value in TEXT_VALUES.findall(body):
            assert "| linked" in value, f"{path.name}: {value} needs the `linked` filter"
        plain = re.sub(r"<a\b.*?</a>", "", body, flags=re.S).replace("&amp;", "&")
        plain = re.sub(r"\{[{%].*?[%}]\}", "", plain)
        assert not banner_links.find(plain), f"{path.name}: link the page this banner names: {plain.strip()[:120]}"


def test_a_task_result_carries_its_links(fx):
    state = ServeState(ctx=fx.ctx, port=8765, mode="fixtures")
    task = tasks.create_task(state, "extract", label="Read new papers")
    tasks.finish_task(state, task.task_id, status="completed", summary="Extracted 2 file(s) (3 lab row(s)) ready for your review.")
    assert task.to_dict()["links"] == [{"text": "ready for your review", "href": "/review"}]
    c = TestClient(create_app(state), base_url="http://127.0.0.1:8765")
    assert '<a href="/review">ready for your review</a>' in c.get(f"/setup/tasks/{task.task_id}").text
    assert c.get(f"/setup/tasks/{task.task_id}/status").json()["links"][0]["href"] == "/review"
