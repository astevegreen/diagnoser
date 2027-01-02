"""The sidebar (Home, Health, Records & setup) and the list of upkeep pages (serve/upkeep.py)."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
from dataclasses import replace
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser import review, review_queue, safety_drafts, safety_rules
from diagnoser.fixtures import demo_fixtures
from diagnoser.serve import nav, upkeep
from diagnoser.serve.app import create_app
from diagnoser.serve.nav_pages import NAV_GROUPS
from diagnoser.serve.page_base import PROFILE_COOKIE, ServeState

PORT = 54361
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
LISTED = [path for path, _ in upkeep.listed()]
# GET routes that are not pages of their own in the sidebar or the list, each with what reaches it.
NOT_LISTED = {
    "/_auth": "the launcher's sign-in",
    "/review/next": "a redirect from the review queue",
    "/setup/run/extract": "a step of Setup",
    "/setup/run/extract/new-copy": "a step of Setup",
    "/setup/run/extract/authors": "a step of Setup",
    "/setup/run/extract/keep": "a step of Setup",
    "/setup/run/extract/folder-authors": "a step of Setup",
    "/setup/backup/folder": "a step of Setup",
    "/setup/backup/confirm-key": "a step of Setup",
    "/setup/backup/key": "a step of Setup",
    "/setup/backup/key/save": "a step of Setup",
    "/setup/restore": "a step of Setup",
    "/setup/restore/look": "a step of Setup",
    "/setup/restore/review": "a step of Setup",
    "/setup/restore/run": "a step of Setup",
    "/setup/restore/forget": "a step of Setup",
    "/setup/restore/back": "a step of Setup",
    "/setup/restore/back/run": "a step of Setup",
    "/card": "Large-print card on Home",
    "/lab-marks": "a link under the results your lab marked, on Home",
    "/search": "the search box on every page",
    "/trends/reports": "a link on Trends",
    "/tour": "Take the tour on Home",
    "/tour/continue": "the tour's panel",
    "/tour/now": "the tour's panel",
    "/static/brief-preview.js": "a script",
    "/static/app.css": "a stylesheet",
    "/static/enhance.js": "a script",
    "/static/tour.js": "a script",
    upkeep.PATH: "the list itself",
}


@pytest.fixture(scope="module")
def demo_base(tmp_path_factory):
    return demo_fixtures(tmp_path_factory.mktemp("upkeep"))


@pytest.fixture()
def demo(tmp_path):
    return demo_fixtures(tmp_path)


def _client(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    return state, TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)


def _get(c, path, status=200) -> str:
    r = c.get(path)
    assert r.status_code == status, (path, r.status_code)
    return r.text


def _sidebar(html: str) -> list[tuple[str, str, str]]:
    """(href, label, aria-current) of each sidebar link; the count chips are not part of the label."""
    nav = html.split('<nav class="top-nav"', 1)[1].split("</nav>", 1)[0]
    out = []
    for attrs, body in re.findall(r"<a ([^>]*)>(.*?)</a>", nav, re.S):
        href = re.search(r'href="([^"]*)"', attrs).group(1)
        current = re.search(r'aria-current="([^"]*)"', attrs)
        out.append((href, unescape(body.split("<span", 1)[0]).strip(), current.group(1) if current else ""))
    return out


def _rows(html: str) -> dict[str, str]:
    """Each listed page's path and its row on Records & setup."""
    rows = re.findall(r"<li[^>]*>\s*<div class=\"upkeep-head\">\s*<a href=\"([^\"?]*)[^\"]*\">.*?</li>", html, re.S)
    blocks = re.findall(r"<li[^>]*>\s*<div class=\"upkeep-head\">.*?</li>", html, re.S)
    return dict(zip(rows, blocks, strict=False))


def test_the_sidebar_is_home_the_health_pages_with_data_and_one_upkeep_link(demo_base):
    fx = demo_base
    _, c = _client(fx)
    common = [("/", "Home"), ("/issues?profile={p}", "Issues"), ("/medications?profile={p}", "Medications"),
              ("/trends?profile={p}", "Trends"), ("/diaries?profile={p}", "Diaries"), ("/briefs?profile={p}", "Briefs"),
              ("/possibilities?profile={p}", "Possibilities")]
    # The demo's pa has watch data and pb has none; neither has Genome reports.
    for token, extra in (("pa", [("/garmin?profile={p}", "Garmin")]), ("pb", [])):
        links = _sidebar(_get(c, f"/issues?profile={token}"))
        want = [(href.format(p=token), label) for href, label in [*common, *extra, (upkeep.PATH, upkeep.LABEL)]]
        assert [(h, label) for h, label, _ in links] == want


def test_garmin_and_genome_show_for_a_person_with_that_data_and_their_addresses_always_work(demo_base):
    fx = demo_base
    _, c = _client(fx)
    for path in ("/garmin", "/genome"):
        for token in ("pa", "pb"):
            _get(c, f"{path}?profile={token}")
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        pb = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pb'").fetchone()[0]
        conn.execute("INSERT INTO pgx_phenotypes (profile_id, gene, source) VALUES (?, 'MADEUP1', 'genome_card')", (pb,))
        conn.commit()
        assert "Genome" in [label for _, label, _ in _sidebar(_get(c, "/?profile=pb"))]
        assert "Genome" not in [label for _, label, _ in _sidebar(_get(c, "/?profile=pa"))]
        conn.execute("DELETE FROM pgx_phenotypes WHERE profile_id = ?", (pb,))
        conn.commit()
    finally:
        conn.close()


def test_a_database_that_cant_be_read_hides_neither_and_none_at_all_hides_both(tmp_path):
    cache = tmp_path / "cache.sqlite"
    assert nav._pages_without_data(cache, "pa") == {"/garmin", "/genome"}
    cache.write_bytes(b"not a database" * 100)
    assert nav._pages_without_data(cache, "pa") == set()


def test_every_page_is_in_the_sidebar_or_on_the_list(demo_base):
    """A new page fails here until it is a link in NAV_GROUPS (which lists it) or is named in NOT_LISTED."""
    fx = demo_base
    state, c = _client(fx)
    pages = [p for p, ops in c.app.openapi()["paths"].items() if "get" in ops and "{" not in p]
    assert len(pages) > 15
    known = {path for _, items in NAV_GROUPS for path, _ in items} | set(NOT_LISTED)
    assert not [p for p in pages if p not in known], "a page neither in the sidebar nor on Records & setup"
    rows = _rows(_get(c, upkeep.PATH))
    assert sorted(rows) == sorted(LISTED)
    for path, label in upkeep.listed():
        assert f">{label}</a>" in rows[path]
        assert upkeep.PAGES[path].line in unescape(rows[path]) and upkeep.PAGES[path].line, path


def test_every_old_address_still_opens(demo_base):
    fx = demo_base
    _, c = _client(fx)
    for _, items in NAV_GROUPS:
        for path, _label in items:
            _get(c, path)


def test_every_check_reads_the_demo_records(demo_base):
    fx = demo_base
    state, _ = _client(fx)
    statuses = upkeep.read(state, fx.ctx.load())
    assert {p for p, s in statuses.items() if s.level == upkeep.UNKNOWN} == set()
    assert statuses["/review"].text == "3 documents to check"
    assert statuses["/inventory"].level == statuses["/phone"].level == statuses["/panels"].level == statuses["/safety"].level == upkeep.WAITING
    assert statuses["/spot-check"].level == upkeep.CLEAR


def test_the_count_is_the_pages_that_need_something_and_they_come_first(demo_base):
    fx = demo_base
    state, c = _client(fx)
    html = _get(c, upkeep.PATH)
    statuses = upkeep.read(state, fx.ctx.load())
    waiting = upkeep.summary(statuses)["waiting"]
    assert waiting > 1
    assert f"{waiting} pages need you." in html
    assert f'<span class="nav-count">{waiting}<span class="visually-hidden"> pages need you</span></span>' in html
    assert "nav-unchecked" not in html
    for group in upkeep.groups(statuses, "pa"):
        levels = [r["status"].level == upkeep.WAITING for r in group["rows"]]
        assert levels == sorted(levels, reverse=True), group["label"]
    assert 'class="badge warn">3 documents to check' in _rows(html)["/review"]


def test_a_failed_read_says_couldnt_check_and_never_nothing_waiting(demo, monkeypatch):
    def unreadable(*_a, **_k):
        raise OSError("no")

    monkeypatch.setattr(review, "queue", unreadable)
    monkeypatch.setattr(review_queue, "queue", unreadable)
    state, c = _client(demo)
    html = _get(c, upkeep.PATH)
    row = _rows(html)["/review"]
    assert "Couldn&#39;t check" in row and "Nothing waiting" not in row
    # Setup's checklist reads the review queue too, so two pages can't be checked.
    assert "2 pages couldn't be checked." in html
    assert "Couldn&#39;t check" in _rows(html)["/setup"]
    assert '<span class="nav-unchecked">couldn\'t check</span>' in _get(c, "/issues")


def test_nothing_waiting_shows_no_count(demo, monkeypatch):
    clear = upkeep.Status(upkeep.CLEAR, "Nothing waiting")
    monkeypatch.setattr(upkeep, "read", lambda state, cfg: {p: clear for p in LISTED})
    _, c = _client(demo)
    html = _get(c, upkeep.PATH)
    assert "Nothing needs you right now." in html
    for page in (html, _get(c, "/")):
        assert 'class="nav-count"' not in page and 'class="nav-unchecked"' not in page


def test_a_queue_that_empties_says_nothing_waiting_but_an_unreadable_file_does_not(demo):
    state, _ = _client(demo)
    cfg = demo.ctx.load()
    shutil.rmtree(demo.data_root / "staging")
    assert upkeep.read(state, cfg)["/review"] == upkeep.Status(upkeep.CLEAR, "Nothing waiting")
    bad = demo.data_root / "staging" / "pa" / "0123456789abcdef.json"
    bad.parent.mkdir(parents=True)
    bad.write_text("{half", encoding="utf-8")
    assert upkeep.read(state, cfg)["/review"].level == upkeep.UNKNOWN


@pytest.mark.parametrize("target, path", [
    ("diagnoser.spotcheck.page_model", "/spot-check"),
    ("diagnoser.inventory.needs_profile", "/inventory"),
    ("diagnoser.setup_checklist.build_checklist", "/setup"),
    ("diagnoser.mappings.waiting_names", "/mappings"),
    ("diagnoser.set_ranges.decisions_now", "/ranges"),
    ("diagnoser.panels.decisions_now", "/panels"),
    ("diagnoser.safety_rules.decisions_now", "/safety"),
    ("diagnoser.sources.pending_proposals", "/sources"),
    ("diagnoser.phone_queue.page_model", "/phone"),
])
def test_each_check_that_fails_is_unknown(demo_base, monkeypatch, target, path):
    def broken(*_a, **_k):
        raise ValueError("no")

    monkeypatch.setattr(target, broken)
    fx = demo_base
    state, _ = _client(fx)
    assert upkeep.read(state, fx.ctx.load())[path].level == upkeep.UNKNOWN


@pytest.mark.parametrize("text", ['["not a staged document"]', '{"status": "staged"}'])
def test_a_staged_file_that_isnt_a_document_is_not_an_empty_queue(demo, text):
    state, _ = _client(demo)
    shutil.rmtree(demo.data_root / "staging")
    bad = demo.data_root / "staging" / "pa" / "0123456789abcdef.json"
    bad.parent.mkdir(parents=True)
    bad.write_text(text, encoding="utf-8")
    assert upkeep.read(state, demo.ctx.load())["/review"].level == upkeep.UNKNOWN


def test_a_kept_reply_with_no_record_yet_waits_for_no_review(demo):
    """A refused Gemini reply is kept in a staging file of its own; it is readable and nothing to review."""
    state, _ = _client(demo)
    shutil.rmtree(demo.data_root / "staging")
    kept = demo.data_root / "staging" / "pa" / "0123456789abcdef.json"
    kept.parent.mkdir(parents=True)
    kept.write_text('{"transcripts": {}}', encoding="utf-8")
    assert upkeep.read(state, demo.ctx.load())["/review"] == upkeep.Status(upkeep.CLEAR, "Nothing waiting")


def test_an_event_folder_that_cant_be_listed_is_unreadable(demo, monkeypatch):
    assert not upkeep._unreadable_events(demo.data_root)
    real = os.scandir
    held = next(p for p in (demo.data_root / "events").iterdir() if p.is_dir())

    def scandir(path="."):
        if Path(path) == held:
            raise PermissionError("held")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert upkeep._unreadable_events(demo.data_root)


def test_an_unreadable_staged_file_also_leaves_setup_unsure(demo, monkeypatch):
    state, _ = _client(demo)
    clear = upkeep.Status(upkeep.CLEAR, "Nothing waiting")
    monkeypatch.setitem(upkeep.PAGES, "/setup", replace(upkeep.PAGES["/setup"], check=lambda s, c: clear))
    assert upkeep.read(state, demo.ctx.load())["/setup"] == clear
    (demo.data_root / "staging" / "pa" / "0123456789abcdef.json").write_text("{half", encoding="utf-8")
    assert upkeep.read(state, demo.ctx.load())["/setup"].level == upkeep.UNKNOWN


def test_an_event_file_that_cant_be_read_is_never_nothing_waiting(demo, monkeypatch):
    """The event reader skips a file Drive holds, so each page that rests on it would look empty."""
    state, _ = _client(demo)
    cfg = demo.ctx.load()
    clear = upkeep.Status(upkeep.CLEAR, "Nothing waiting")
    waiting = upkeep.Status(upkeep.WAITING, "1 thing")
    for path in LISTED:
        if upkeep.PAGES[path].check:
            status = waiting if path == "/panels" else clear
            monkeypatch.setitem(upkeep.PAGES, path, replace(upkeep.PAGES[path], check=lambda s, c, status=status: status))
    assert upkeep.read(state, cfg)["/phone"] == clear
    held = next((demo.data_root / "events").rglob("*.jsonl"))
    real = Path.read_bytes

    def read_bytes(self):
        if self == held:
            raise PermissionError("held")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    statuses = upkeep.read(state, cfg)
    assert {p for p, s in statuses.items() if s.level == upkeep.UNKNOWN} == {"/phone", "/sources", "/ranges", "/safety", "/setup"}
    assert statuses["/panels"] == waiting  # what was found still counts
    assert statuses["/review"] == clear


def test_a_measurement_from_two_sources_waits_for_a_pick_and_keeps_garmin_in_the_sidebar(demo):
    state, c = _client(demo)
    conn = sqlite3.connect(demo.ctx.cache_db)
    try:
        pb = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pb'").fetchone()[0]
        conn.executemany("INSERT INTO biometrics_daily (profile_id, date, source, metric, value) VALUES (?, '2026-08-01', ?, 'steps', 1)",
                         [(pb, "band-a"), (pb, "band-b")])
        conn.commit()
    finally:
        conn.close()
    assert "1 measurement needs a preferred source" in upkeep.read(state, demo.ctx.load())["/sources"].text
    assert "Garmin" in [label for _, label, _ in _sidebar(_get(c, "/?profile=pb"))]


def test_a_safety_draft_waits_until_every_person_has_answered_it(demo):
    state, _ = _client(demo)
    cfg = demo.ctx.load()

    def answer(tokens, drafts, draft_hash=None):
        for token in tokens:
            for d in drafts:
                safety_rules.decline(demo.data_root, token, "desktop", d.draft_id, draft_hash or safety_drafts.draft_hash(d))

    first, *rest = safety_drafts.DRAFTS
    answer(["pa", "pb"], rest)
    answer(["pa"], [first])
    assert upkeep.read(state, cfg)["/safety"].text == "1 drafted rule to decide"
    answer(["pb"], [first])
    assert upkeep.read(state, cfg)["/safety"].level == upkeep.CLEAR
    answer(["pb"], [first], "0" * 64)  # answered on an earlier wording
    assert upkeep.read(state, cfg)["/safety"].text == "1 drafted rule to decide"


def test_a_withdrawn_safety_rule_waits_until_it_is_declined(demo):
    state, _ = _client(demo)
    cfg = demo.ctx.load()
    draft = next(d for d in safety_drafts.DRAFTS if d.draft_id == "sr-calf-clot")
    for token in ("pa", "pb"):
        for d in safety_drafts.DRAFTS:
            if d is draft and token == "pa":
                safety_rules.accept(demo.data_root, token, "desktop", safety_drafts.resolve(d, {}, {}, False))
            else:
                safety_rules.decline(demo.data_root, token, "desktop", d.draft_id, safety_drafts.draft_hash(d))
    assert upkeep.read(state, cfg)["/safety"].level == upkeep.CLEAR
    safety_rules.withdraw(demo.data_root, "pa", "desktop", draft.draft_id)
    assert upkeep.read(state, cfg)["/safety"].text == "1 drafted rule to decide"
    safety_rules.decline(demo.data_root, "pa", "desktop", draft.draft_id, safety_drafts.draft_hash(draft))
    assert upkeep.read(state, cfg)["/safety"].level == upkeep.CLEAR


def test_a_records_folder_that_isnt_there_is_unknown_throughout(demo):
    state, _ = _client(demo)
    cfg = demo.ctx.load()
    cfg.data_root = demo.data_root / "gone"
    assert {s.level for s in upkeep.read(state, cfg).values()} == {upkeep.UNKNOWN}


def test_the_sidebar_reuses_a_reading_until_a_form_is_sent_and_the_list_reads_afresh(demo, monkeypatch):
    reads = []
    real = upkeep.read
    monkeypatch.setattr(upkeep, "read", lambda state, cfg: reads.append(1) or real(state, cfg))
    _, c = _client(demo)
    _get(c, "/issues")
    _get(c, "/trends")
    assert len(reads) == 1
    _get(c, upkeep.PATH)
    assert len(reads) == 2
    assert c.post("/settings/theme", data={"theme": "dark", "next": "/"}, headers=POST).status_code == 303
    _get(c, "/issues")
    assert len(reads) == 3
    monkeypatch.setattr(upkeep, "KEEP_SECONDS", 0)
    _get(c, "/issues")
    assert len(reads) == 4


def test_an_upkeep_page_marks_the_upkeep_link_and_leads_back_to_the_list(demo_base):
    fx = demo_base
    _, c = _client(fx)
    back = '<p class="upkeep-back"><a href="/records">'
    for path in LISTED:
        html = _get(c, path)
        assert [(label, cur) for _, label, cur in _sidebar(html) if cur] == [(upkeep.LABEL, "true")], path
        assert back in html, path
    html = _get(c, upkeep.PATH)
    assert [(label, cur) for _, label, cur in _sidebar(html) if cur] == [(upkeep.LABEL, "page")] and back not in html
    html = _get(c, "/issues")
    assert [(label, cur) for _, label, cur in _sidebar(html) if cur] == [("Issues", "page")] and back not in html


def test_the_phone_link_opens_the_person_with_something_waiting(demo, monkeypatch):
    from diagnoser import phone_queue

    monkeypatch.setattr(phone_queue, "page_model",
                        lambda root, token: {"answers": [], "waiting": [1] if token == "pb" else [], "notes": [], "diary": []})
    _, c = _client(demo)
    c.cookies.set(PROFILE_COOKIE, "pa")
    row = _rows(_get(c, upkeep.PATH))["/phone"]
    assert 'href="/phone?profile=pb"' in row and "1 for Averlyn Samplewood" in row
