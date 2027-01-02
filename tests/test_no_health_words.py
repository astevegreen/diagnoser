"""No page's title or address holds a health word (ARCHITECTURE 5.7): browsers and Windows keep both."""

import ast
import re
from html import unescape
from pathlib import Path
from urllib.parse import unquote

import pytest
from conftest import confirm_settings
from starlette.testclient import TestClient

from diagnoser import address, diaries, home_readings, panel_drafts, range_drafts, safety_drafts, trends, vital_signs
from diagnoser.body_scans import METRICS
from diagnoser.fixtures_tracking import write_demo_tracking
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

SRC = Path(trends.__file__).parent
ORIGIN = "http://127.0.0.1:8377"
PAGES = ("/", "/trends?profile=pa", "/trends?profile=pa&view=set", "/trends/reports?profile=pa", "/diaries?profile=pa", "/issues?profile=pa", "/phone?profile=pa",
         "/medications?profile=pa", "/garmin?profile=pa", "/briefs?profile=pa", "/duplicates?profile=pa", "/genome?profile=pa", "/possibilities?profile=pa", "/ranges?profile=pa", "/mappings?profile=pa",
         "/panels", "/safety", "/inventory", "/review?profile=pa", "/setup", "/setup/run/extract", "/sent")
KEYS = {d.key for d in diaries.DIARIES} | {s.key for s in vital_signs.SIGNS} | {m.key for m in METRICS} | {"microbiome"}
LOINC = re.compile(r"(?<!\w)\d{3,5}-\d(?!\d)")
DRAFTS = {d.panel_id for d in panel_drafts.DRAFTS} | {d.draft_id for d in (*range_drafts.DRAFTS, *safety_drafts.DRAFTS)}


@pytest.fixture
def client(fx, run):
    write_demo_tracking(fx)
    confirm_settings(fx)
    assert run(fx.ctx, "rebuild")[0] == 0
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=8377, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _words(url: str) -> list[str]:
    """What an address says that it shouldn't: a key of a diary or a measurement, a test's code, or a drafted range, rule or panel.
    Its fragment counts too."""
    parts = re.split(r"[/?&=#.]", unquote(url))
    return [p for p in parts if p in KEYS or any(p.startswith(f"{k}-") for k in KEYS) or LOINC.search(p) or any(d in p for d in DRAFTS)]


def test_the_check_sees_the_words():
    assert _words("/trends/pa/4548-4.html") and _words("/diaries?profile=pa&diary=headache") and _words("/trends/pa/vital/pulse-home.html")
    assert _words("/trends/microbiome?profile=pa") and not _words("/trends?profile=pa&view=set#tests")
    assert _words("/ranges?msg=x#test-4548-4") and _words("/safety#draft-sr-chest-pain") and _words("/panels#panel-pd-lipid")


@pytest.mark.parametrize("path", PAGES)
def test_no_link_or_form_names_a_test_or_a_diary(client, path):
    r = client.get(path)
    assert r.status_code == 200, path
    links = [unescape(u) for u in re.findall(r'(?:href|action|formaction)="([^"]+)"', r.text) if u.startswith("/")]
    assert links and not {u: w for u in links if (w := _words(u))}


def test_every_chart_opens_at_its_code_and_its_title_says_nothing(client):
    seen = set()
    for path in ("/trends?profile=pa", "/trends?profile=pa&view=set", "/trends/reports?profile=pa", "/issues?profile=pa", "/garmin?profile=pa"):
        for href in {unescape(u) for u in re.findall(r'href="(/trends/pa/[^"]+\.html[^"]*)"', client.get(path).text)}:
            r = client.get(href)
            assert r.status_code == 200, href
            assert re.findall(r"<title>(.*?)</title>", r.text) == [trends.CHART_TITLE], href
            assert not [u for u in re.findall(r'href="(/[^"]+)"', r.text) if _words(u)]
            seen.add(href.split("/")[3].split(".")[0] if href.count("/") > 3 else "lab")
    assert len(seen) >= 3


def test_the_address_after_saving_doesnt_say_what_was_saved(client):
    post = {"Origin": ORIGIN}
    for diary in diaries.DIARIES:
        r = client.post(f"/diaries/pa/{address.code('diary', diary.key)}", data={"action": "save", "none": "1", "at_date": "2026-11-02"}, headers=post)
        assert r.status_code == 303 and not _words(r.headers["location"])
        assert re.search(rf'aria-current="page">{diary.label}', client.get(r.headers["location"]).text)
    form = {"action": "save", "sign": "pulse", "date": "2026-11-02", "time": "08:00", "value": "61"}
    r = client.post("/trends/pa/reading", data=form, headers=post)
    assert r.status_code == 303
    assert "reading=" in r.headers["location"] and not _words(r.headers["location"])


def test_the_address_after_a_decision_on_a_draft_opens_at_its_code(client):
    test, whole = range_drafts.DRAFTS[0], next(d for d in range_drafts.DRAFTS if d.age_min is None and d.age_max is None)
    lipid = next(d for d in panel_drafts.DRAFTS if d.panel_id == "pd-lipid")
    rule = next(d for d in safety_drafts.DRAFTS if not d.choices)
    ticked = {"draft_id": rule.draft_id, "draft_hash": safety_drafts.draft_hash(rule), "profiles": "pa", "earlier": "new"}
    for path, form in (("/ranges/printed/test", {"loinc": test.loinc, "unit": test.unit, "profiles": "pa"}), ("/ranges/accept", {"draft_id": whole.draft_id, "profiles": "pa"}),
                       ("/panels/accept", {"panel_id": lipid.panel_id, "draft_hash": panel_drafts.draft_hash(lipid)}),
                       ("/safety/decline", ticked), ("/safety/accept", ticked)):
        r = client.post(path, data=form, headers={"Origin": ORIGIN})
        assert r.status_code == 303, path
        to, at = r.headers["location"].split("#")
        assert not _words(r.headers["location"]) and f'id="{at}"' in client.get(to).text, path


def test_the_page_opens_on_what_the_code_stands_for(client):
    for sign in home_readings.FORM_SIGNS:
        assert f'name="sign" value="{sign.key}"' in client.get(f"/trends?profile=pa&reading={address.code('sign', sign.key)}").text
    assert client.get("/trends/pa/0123456789abcdef.html").status_code == 404
    assert client.get("/trends/pa/4548-4.html").status_code == 404


def test_only_a_plain_title_or_a_papers_type_and_day_is_ever_a_title():
    """A template's title is fixed words, or one of these; a chart's comes from `trends.page_html` alone."""
    allowed = {"title", "doc_id", 'task.label or "Setup Task"', "day | day_words", "doc.doc_type | doc_label(doc.doc_date)", "brief.profile", "brief.generated | day_words"}
    for page in SRC.rglob("*.html"):
        for title in re.findall(r"{% block title %}(.*?){% endblock %}|<title>(?!{% block)(.*?)</title>", page.read_text(encoding="utf-8")):
            assert set(re.findall(r"{{\s*(.*?)\s*}}", "".join(title))) <= allowed, page.name
            assert not re.search("microbiome|diabet|pregnan", "".join(title), re.I), page.name
    for path in SRC.rglob("*.py"):
        if "<title>" in path.read_text(encoding="utf-8"):
            made = [n for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(n, ast.JoinedStr) and "<title>" in ast.unparse(n)]
            assert all("<title>{CHART_TITLE}</title>" in ast.unparse(n) for n in made), path.name
