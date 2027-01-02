"""The Panel names page (`/panels`): the owner accepts, changes, declines or withdraws a drafted panel. Synthetic records only."""

from __future__ import annotations

import ast
import dataclasses
import json
import re
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser import address, events, panel_drafts, panels
from diagnoser.fixtures import write_demo_history
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, ServeState

PORT = 54397
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
LIPID = next(d for d in panel_drafts.DRAFTS if d.panel_id == "pd-lipid")
FORM = {"panel_id": "pd-lipid", "draft_hash": panel_drafts.draft_hash(LIPID)}
LOOP = "Repeat the lipid panel in six months."  # the demo's own follow-up


@pytest.fixture
def pfx(fx):
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def client(fx) -> TestClient:
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def written(fx) -> list[tuple[str, str]]:
    return [(who, ev["kind"]) for who, ev in events.read(fx.data_root, panels.KINDS)]


def badge(html: str, panel_id: str = "pd-lipid") -> str:
    return unescape(re.search(rf'id="panel-{address.code('panel', panel_id)}">.*?<span class="badge \w+">(.*?)</span></summary>', html, re.DOTALL).group(1))


def loop(c: TestClient) -> str:
    return c.get("/trends").text.split(LOOP, 1)[1].split("</form>", 1)[0]


def test_every_draft_is_shown_with_its_sources_and_flags(pfx):
    r = client(pfx).get("/panels")
    assert r.status_code == 200 and r.headers["content-security-policy"] == CSP and "<script" not in r.text.lower()
    assert re.search(r'class="nav-active" aria-current="true">Records &amp; setup\b', r.text)  # the page that lists it
    text = unescape(r.text)
    for d in panel_drafts.DRAFTS:
        assert badge(r.text, d.panel_id) == "not accepted" and d.note in text
        assert all(s.url in text and s.document in text for s in d.sources)
    assert re.search(r'value="chem 7"> chem 7 <span class="badge warn">ambiguous</span>', r.text)
    assert "no source seen for this name" in r.text


def test_accept_then_withdraw_reaches_the_follow_up(pfx):
    c = client(pfx)
    assert "Suggested:" not in loop(c)
    r = c.post("/panels/accept", data=FORM, headers=POST)
    assert (r.status_code, r.headers["location"]) == (303, f"/panels?msg=panel_accepted#panel-{address.code('panel', 'pd-lipid')}")
    assert written(pfx) == [("pa", panels.ACCEPTED)]
    page = c.get("/panels").text
    assert badge(page).startswith("accepted as written") and 'id="held-pd-lipid"' in page and 'id="cache-state"' not in page
    assert re.search(r"Suggested: .*\(lipid panel: \d of 4 tests", loop(c)) and " selected" in loop(c)
    assert c.post("/panels/withdraw", data={"panel_id": "pd-lipid"}, headers=POST).status_code == 303
    assert badge(c.get("/panels").text) == "not accepted" and "Suggested:" not in loop(c)


def test_a_report_nothing_can_check_is_named_but_never_preselected(pfx):
    verified = pfx.data_root / "verified" / "pa"
    for path in verified.glob("*.json"):  # leave out the demo's own results, which the panel can check
        text = path.read_text(encoding="utf-8")
        doc = json.loads(text) if text.startswith("{") else {}  # a macOS "._" stub is not JSON
        if doc.pop("lab_results", None):
            path.write_text(json.dumps(doc), encoding="utf-8")
    report = "e0000000000000c1"
    (verified / f"{report}.json").write_text(json.dumps({
        "doc_id": report, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-08-01", "pages": 1, "revision": 1,
        "machine": "desktop", "verified_at": "2025-08-02T12:00:00Z",
        "lab_results": [{"page": 1, "collected_at": "2025-08-01", "analyte_raw": "Synthetic analyte", "value_raw": "5", "value_num": 5.0,
                         "unit_raw": "mg/dL"}],
    }), encoding="utf-8")
    c = client(pfx)
    c.post("/panels/accept", data=FORM, headers=POST)
    form = unescape(loop(c))
    assert "Couldn't be checked:" in form and "some results have no code yet" in form and "Suggested:" not in form
    assert f'value="{report}"' in form and "couldn't be checked</option>" in form and " selected" not in form


def test_the_page_says_when_the_database_lacks_a_decision_or_one_cant_be_read(pfx):
    c = client(pfx)
    assert 'id="cache-state"' not in c.get("/panels").text
    panels.accept(pfx.data_root, ["pa", "pb"], "desktop", panel_drafts.accepted(LIPID))  # written, with no rebuild after it
    assert "doesn't hold every decision" in unescape(c.get("/panels").text)
    events.append(pfx.data_root, "pa", "desktop", events.new(panels.ACCEPTED, panel_id="pd-lipid"))
    assert "A decision couldn't be read" in unescape(c.get("/panels").text)
    pfx.ctx.cache_db.unlink()
    assert "No database yet" in c.get("/panels").text


def test_accept_with_the_owners_ticks(pfx):
    c = client(pfx)
    r = c.post("/panels/change", data=FORM | {"tests": ["hdl", "triglycerides"], "names": ["lipid panel", "lipids"]}, headers=POST)
    assert r.headers["location"].startswith("/panels?msg=panel_changed")
    held = panels.decisions_now(pfx.data_root, ["pa", "pb"]).accepted["pd-lipid"]
    assert ([t["key"] for t in held["tests"]], held["names"], held["changed"]) == (["hdl", "triglycerides"], ["lipid panel", "lipids"], True)
    page = c.get("/panels").text
    assert badge(page).startswith("changed by you")
    assert 'value="hdl" checked' in page and 'value="ldl" checked' not in page  # the ticks show what is in force


def test_decline_is_recorded_and_can_be_reversed(pfx):
    c = client(pfx)
    assert c.post("/panels/decline", data=FORM, headers=POST).status_code == 303
    assert badge(c.get("/panels").text).startswith("declined") and "Suggested:" not in loop(c)
    c.post("/panels/accept", data=FORM, headers=POST)
    assert badge(c.get("/panels").text).startswith("accepted as written")


def test_the_page_says_when_a_draft_changed_and_keeps_the_accepted_copy(pfx, monkeypatch):
    c = client(pfx)
    c.post("/panels/accept", data=FORM, headers=POST)
    before = loop(c)
    monkeypatch.setattr(panel_drafts, "DRAFTS", (dataclasses.replace(LIPID, tests=LIPID.tests[:1], note="Another note."),))
    page = c.get("/panels").text
    assert badge(page).endswith("the draft has changed since") and "Your accepted copy stays in force" in page
    assert loop(c) == before
    assert "changed since the page was shown" in unescape(c.post("/panels/accept", data=FORM, headers=POST).text)
    monkeypatch.setattr(panel_drafts, "DRAFTS", ())
    page = c.get("/panels").text
    assert "Accepted panels whose draft is gone" in page and loop(c) == before
    c.post("/panels/withdraw", data={"panel_id": "pd-lipid"}, headers=POST)
    assert "whose draft is gone" not in c.get("/panels").text


@pytest.mark.parametrize(("path", "form", "words"), [
    ("accept", FORM | {"panel_id": "pd-other"}, "isn't in the table"),
    ("accept", {"panel_id": "pd-lipid"}, "changed since the page was shown"),
    ("change", FORM | {"names": ["lipid panel"]}, "tick at least one test"),
    ("change", FORM | {"tests": ["ldl"]}, "tick at least one name"),
    ("change", FORM | {"tests": ["ldl", "tsh"], "names": ["lipid panel"]}, "isn't in the draft"),
    ("change", FORM | {"tests": ["ldl"], "names": ["Quentin Example"]}, "isn't in the draft"),
    ("withdraw", {"panel_id": "pd-lipid"}, "isn't accepted"),
])
def test_a_form_the_page_didnt_offer_is_refused_whole(pfx, path, form, words):
    r = client(pfx).post(f"/panels/{path}", data=form, headers=POST)
    assert r.status_code == 422 and words in unescape(re.search(r'role="alert">(.*?)</p>', r.text).group(1))
    assert "Quentin" not in r.text and written(pfx) == []


def test_another_origin_cant_accept(pfx):
    assert client(pfx).post("/panels/accept", data=FORM, headers={"Origin": "http://example.org"}).status_code == 403
    assert written(pfx) == []


def test_only_the_page_calls_the_writers():
    src = Path(panels.__file__).parent
    for path in src.rglob("*.py"):
        calls = {n.func.attr for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) and n.func.value.id == "panels"}
        if calls & {"accept", "withdraw", "decline"}:
            assert path == src / "serve" / "panels.py"
