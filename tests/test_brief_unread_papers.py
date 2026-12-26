"""The brief never reads as "nothing abnormal" when papers wait, or when nothing was compared. Synthetic papers only."""

import json
import re
import shutil
from html import unescape

import pytest
from fastapi.testclient import TestClient
from test_brief import _lab, _verified

from diagnoser import brief, brief_agent, events, inventory, papers_left, regimen
from diagnoser.fixtures import stage_review_demo
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import ServeState, create_app

DAY = "2026-11-30"
PORT = 8797
NONE_YET = "No blood test results have been checked in yet."


def _text(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _brief(fx, **kw):
    run_rebuild(fx.ctx, fx.cfg)
    return brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY, papers=papers_left.waiting(fx.cfg, "pa"), **kw)


def _box(b, name="labs"):
    return _text(brief.render_html(b).split(f'<section id="{name}">')[1].split("</section>")[0])


@pytest.fixture
def fx(fx):
    """Without the checked papers that the fixtures start with."""
    for path in (fx.data_root / "verified").glob("*/*.json"):
        path.unlink()
    return fx


def _look(fx):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)


def _folder(fx):
    token = next(t for t, who in inventory.root_owners(fx.data_root).items() if "pa" in who and any(fx.cfg.raw_roots[t].rglob("*.pdf")))
    return token, fx.cfg.raw_roots[token]


def test_files_the_app_never_looked_at_are_said_too(fx):
    left = papers_left.waiting(fx.cfg, "pa")
    assert left["known"] and left["new_files"] > 0 and left["unread"] == 0  # no look yet: it can't know what they are
    assert "added or changed since the folder was last looked through" in _box(_brief(fx))


def test_unread_and_unchecked_papers_are_counted_above_the_results(fx):
    _look(fx)
    before = papers_left.waiting(fx.cfg, "pa")
    assert before["unread"] > 1 and before["new_files"] == 0 and not before["unreachable"]
    said = _box(_brief(fx))
    line = f"{before['unread']} papers in the folder haven't been read yet, so any results in them aren't on this page."
    assert said.index(line) < said.index(NONE_YET)
    stage_review_demo(fx)
    after = papers_left.waiting(fx.cfg, "pa")
    assert after["unchecked"] > 0 and after["unread"] < before["unread"]
    assert "read but not checked yet" in _box(_brief(fx))


def test_a_file_added_or_replaced_since_the_look_is_noticed(fx):
    _look(fx)
    _token, folder = _folder(fx)
    paper = next(p for p in sorted(folder.rglob("*.pdf")) if not p.name.startswith("._"))
    shutil.copy(paper, folder / "Zz new one.pdf")
    assert papers_left.waiting(fx.cfg, "pa")["new_files"] == 1
    with paper.open("ab") as fh:
        fh.write(b"changed")
    left = papers_left.waiting(fx.cfg, "pa")
    assert left["new_files"] == 2
    assert "Zz new one" not in json.dumps(left) + " ".join(papers_left.lines(left))


def test_a_folder_that_cannot_be_opened_never_counts_as_nothing_waiting(fx):
    _look(fx)
    token, folder = _folder(fx)
    fx.cfg.raw_roots[token] = folder / "not here"
    left = papers_left.waiting(fx.cfg, "pa")
    assert left["unreachable"] and "couldn't be opened" in papers_left.lines(left)[-1]
    (fx.data_root / "private" / "inventory.json").write_text("{", encoding="utf-8")
    left = papers_left.waiting(fx.cfg, "pa")
    assert not left["known"] and "isn't known here" in papers_left.lines(left)[0]


def test_without_the_folders_the_brief_says_that_it_does_not_know(fx):
    run_rebuild(fx.ctx, fx.cfg)
    assert "isn't known here" in _box(brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY))


@pytest.mark.parametrize(("n", "words"), [(1, "1 paper in the folder hasn't been read yet, so any results in it aren't"),
                                          (2, "2 papers in the folder haven't been read yet, so any results in them aren't")])
def test_one_and_many(n, words):
    assert papers_left.lines(papers_left.UNKNOWN | {"known": True, "unread": n})[0].startswith(words)
    assert papers_left.lines(papers_left.UNKNOWN | {"known": True}) == []


def test_checked_results_inside_their_range_say_what_they_cover(fx):
    _verified(fx, "e0000000000000a1", lab_results=[_lab("Sodium", 140, 135, 145, day="2026-03-02")])
    said = _box(_brief(fx))
    assert "No test's latest checked result is marked outside the range." in said
    assert "only the papers checked so far; the newest result in them is from 2026-03-02." in said and NONE_YET not in said


def test_a_result_with_nothing_to_compare_it_with_is_not_called_normal(fx):
    _verified(fx, "e0000000000000a1", lab_results=[_lab("Sodium", 140, day="2026-03-02")])
    said = _box(_brief(fx))
    assert "1 test came with no flag and no range to compare with" in said and "is marked outside" not in said


def test_the_agents_brief_holds_counts_and_no_file_names(fx):
    _look(fx)
    run_rebuild(fx.ctx, fx.cfg)
    shown = brief_agent.show(fx.data_root, fx.ctx.cache_db, "pa", today=DAY, cfg=fx.cfg)
    assert json.loads(shown)["papers"] == papers_left.waiting(fx.cfg, "pa")
    names = {e.name for e in inventory.Inventory.load(fx.data_root / "private" / "inventory.json").entries.values()}
    assert names and not any(n in shown for n in names)


def test_the_pages_say_it_and_the_saved_page_has_no_link(fx):
    _look(fx)
    run_rebuild(fx.ctx, fx.cfg)
    origin = f"http://127.0.0.1:{PORT}"
    c = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=origin, follow_redirects=False)
    for page in ("/briefs?profile=pa", "/briefs/pa/preview"):
        html = c.get(page).text
        assert "haven't been read yet" in _text(html) and 'href="/setup"' in html
    assert "Go on with these" not in brief.render_html(_brief(fx))


def test_an_empty_medicine_list_says_none_only_when_that_was_confirmed(fx):
    assert "the patient hasn't confirmed that none is" in _box(_brief(fx), "medications")
    events.append(fx.data_root, "pa", "desktop", events.new(regimen.CONFIRMED, "2026-11-01T09:00:00Z", date="2026-11-01", items=[]))
    assert "The patient confirmed on 2026-11-01 that nothing was." in _box(_brief(fx), "medications")
