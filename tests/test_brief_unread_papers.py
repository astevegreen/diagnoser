"""The brief never reads as "nothing abnormal" when papers wait, or when nothing was compared. Synthetic papers only."""

import asyncio
import json
import re
import shutil
from html import unescape

import pytest
from fastapi.testclient import TestClient
from test_brief import _lab, _verified
from test_brief_allergies import _two_pages

from diagnoser import brief, brief_agent, events, inventory, papers_left, regimen
from diagnoser.fixtures import stage_review_demo
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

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
    line = f"{before['unread']} papers in the folder haven't been read yet, so anything in them, such as a result, a medicine or an allergy, isn't on this page."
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


@pytest.mark.parametrize(("n", "words"), [(1, "1 paper in the folder hasn't been read yet, so anything in it, such as a result, a medicine or an allergy, isn't on this page."),
                                          (2, "2 papers in the folder haven't been read yet, so anything in them, such as a result, a medicine or an allergy, isn't on this page.")])
def test_one_and_many(n, words):
    assert papers_left.lines(papers_left.UNKNOWN | {"known": True, "unread": n})[0].startswith(words)
    assert papers_left.lines(papers_left.UNKNOWN | {"known": True}) == []


@pytest.mark.parametrize(("left", "line"), [
    ({"known": False}, "Whether other papers still wait to be read isn't known here, so anything in them, such as a result, a medicine or an allergy, may be missing from this page."),
    ({"unsorted": 1}, "1 file in the folder waits for an answer (whose it is, or whether a picture is a paper), so anything in it, such as a result, a medicine or an allergy, isn't on this page."),
    ({"new_files": 2}, "2 files were added or changed since the folder was last looked through, so anything in them, such as a result, a medicine or an allergy, may be missing from this page.")])
def test_the_other_lines_name_what_may_be_missing_too(left, line):
    assert papers_left.lines(papers_left.UNKNOWN | {"known": True} | left) == [line]


def test_checked_results_inside_their_range_say_what_they_cover(fx):
    _verified(fx, "e0000000000000a1", lab_results=[_lab("Sodium", 140, 135, 145, day="2026-03-02")])
    said = _box(_brief(fx))
    assert "No test's latest checked result is marked outside the lab's range." in said
    assert "only the papers checked so far; the newest result in them is from 2 Mar 2026." in said and NONE_YET not in said


def test_a_result_with_nothing_to_compare_it_with_is_not_called_normal(fx):
    _verified(fx, "e0000000000000a1", lab_results=[_lab("Sodium", 140, day="2026-03-02")])
    said = _box(_brief(fx))
    assert "1 test came with no flag and no range to compare with" in said and "is marked outside" not in said


def _odd(name, raw, **more):
    return {"page": 1, "collected_at": "2026-03-02", "analyte_raw": name, "value_raw": raw, "unit_raw": "mg/L"} | more


@pytest.mark.parametrize("agents", [False, True])
def test_a_mark_or_value_that_cannot_be_judged_is_named_as_printed(fx, agents):
    _verified(fx, "e0000000000000a1", lab_results=[
        _lab("Sodium", 140, 135, 145, day="2026-03-02"), _lab("Potassium", 4, flag="Normal", day="2026-03-02"),
        _odd("Lipozin", "80", value_num=80.0, flag="High Risk"),
        _odd("Virozin", "Detected", value_text="Detected", unit_raw=None, flag="Detected"),
        _odd("Crezin", "<10", value_num=10.0, comparator="<", ref_high=5.0, ref_text="<5"),
        _odd("Notezin", "12", value_num=12.0, ref_low=5.0, ref_high=20.0, flag="See note"),
        _odd("Smallzin", "<2", value_num=2.0, comparator="<", ref_high=5.0, ref_text="<5")])
    said = _box(_brief(fx, agents=agents))
    assert "is marked outside" not in said
    assert "Of 7 tests' latest checked results, 3 are inside the lab's range or marked normal by the lab." in said
    assert "4 results have a mark or value that the app can't judge: " in said
    for one in ('Lipozin 80 mg/L, marked "High Risk"', 'Virozin Detected, marked "Detected"', "Crezin <10 mg/L, range <5", 'Notezin 12 mg/L, marked "See note"'):
        assert one in said


def test_many_that_cannot_be_judged_are_counted(fx):
    _verified(fx, "e0000000000000a1", lab_results=[_odd(f"Virozin {n}", "Detected", value_text="Detected", unit_raw=None) for n in range(6)])
    said = _box(_brief(fx))
    assert "6 results have a mark or value that the app can't judge." in said and "Virozin" not in said


def _abnormal_and(fx, *more):
    _verified(fx, "e0000000000000a1", lab_results=[_lab("Sodium", 150, 135, 145, day="2026-03-02"), *more])


@pytest.mark.parametrize("view", ["page", "agents", "saved"])
def test_under_a_table_of_abnormal_results_the_ones_it_cannot_judge_are_still_named(fx, view, monkeypatch):
    _abnormal_and(fx, _odd("Lipozin", "80", value_num=80.0, flag="High Risk"), _lab("Potassium", 4, 3, 5, day="2026-03-02"),
                  _odd("Virozin", "Detected", value_text="Detected", unit_raw=None, flag="Detected"), _odd("Barezin", "7", value_num=7.0))
    want = ('2 results have a mark or value that the app can\'t judge: Lipozin 80 mg/L, marked "High Risk"; Virozin Detected, marked "Detected". '
            "1 test came with no flag and no range to compare with, so this page can't say whether its result is outside one.")
    b = _brief(fx, agents=view == "agents")
    if view == "saved":
        monkeypatch.setattr(brief, "_printed", lambda _path: _two_pages())
        path, _n = brief.render(fx.cfg, fx.ctx.cache_db, "pa", DAY)
        b = json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))
        assert "Lipozin 80 mg/L" in _text((path.parent / brief.HTML).read_text(encoding="utf-8"))
    labs = b["sections"]["labs"]
    assert [r["name"] for r in labs["rows"]] == ["Sodium"] and labs["nothing"] is None and labs["unjudged"] == want
    said = _box(b)
    assert said.index("Sodium") < said.index(want) and "covers only the papers" not in said
    if view == "agents":
        shown = json.loads(brief_agent.show(fx.data_root, fx.ctx.cache_db, "pa", today=DAY, cfg=fx.cfg))
        assert shown["sections"]["labs"]["unjudged"] == want
    hidden = _brief(fx, hidden=("labs",))
    assert hidden["sections"]["labs"]["unjudged"] is None and "Lipozin" not in brief.render_html(hidden)


def test_a_result_the_table_shows_is_not_named_again_under_it(fx):
    """The partners of an abnormal result stand in the table, with the lab's own mark."""
    _abnormal_and(fx, _lab("Potassium", 4, 3, 5, day="2026-03-02"))
    assert _brief(fx)["sections"]["labs"]["unjudged"] is None


@pytest.mark.parametrize(("row", "said"), [
    ({"flag": "."}, "1 test came with no flag and no range"), ({"flag": " (.) "}, "1 test came with no flag and no range"),
    ({"flag": ".", "ref_low": 1.0, "ref_high": 20.0}, "No test's latest checked result is marked outside"),
    ({"flag": ".", "ref_text": "see report"}, "can't judge: Dotzin 9 mg/L, range see report."),
    ({"flag": "*"}, "can't judge: Dotzin 9 mg/L, marked \"*\"."), ({"flag": "-"}, "can't judge: Dotzin 9 mg/L, marked \"-\"."),
    ({"ref_high": 9.0, "ref_text": "<9"}, "can't judge: Dotzin 9 mg/L, range <9."),
    ({"ref_low": 0.0, "ref_high": 500.0, "ref_text": "0-500 mg/dL"}, "can't judge: Dotzin 9 mg/L, range 0-500 mg/dL.")])
def test_a_flag_of_punctuation_a_bound_and_another_unit_never_give_an_all_clear(fx, row, said):
    _verified(fx, "e0000000000000a1", lab_results=[_odd("Dotzin", "9", value_num=9.0, **row)])
    text = _box(_brief(fx))
    assert said in text and (said.startswith("No test") or "is marked outside" not in text)


@pytest.mark.parametrize("many", [0, 6])
def test_a_range_in_another_unit_never_calls_a_result_outside_it(fx, many):
    other = {"value_num": 5.5, "ref_low": 70.0, "ref_high": 99.0, "ref_text": "70-99 mg/dL", "unit_raw": "mmol/L"}
    _verified(fx, "e0000000000000a1", lab_results=[
        _odd("Glucozin", "5.5", **other), _odd("Flagzin", "5.5", **other, flag="H"), *(_odd(f"Virozin {n}", "Detected", value_text="Detected") for n in range(many))])
    b = _brief(fx)
    assert [(r["name"], r["flag"]) for r in b["sections"]["labs"]["rows"]] == [("Flagzin", "H")]
    want = "7 results have a mark or value that the app can't judge, among them" if many else "1 result has a mark or value that the app can't judge"
    assert f"{want}: Glucozin 5.5 mmol/L, range 70-99 mg/dL." in _box(b) and "Virozin" not in _box(b)


@pytest.mark.parametrize(("value", "comparator", "low", "high", "text", "inside"), [
    (14, None, None, 14, "<14", False), (13.9, None, None, 14, "<14", True), (14, None, None, 14, "<=14", True), (14, None, None, 14, "≤ 14", True),
    (14, None, None, 14, "< or = 14", True), (60, None, 60, None, ">60", False), (60, None, 60, None, "≥60", True), (60, None, 60, None, None, False),
    (14, "<", None, 14, "<14", True), (14, "<=", None, 14, "<14", False), (60, ">", 60, None, ">60", True), (5, None, 3, 5, "3-5", True),
    (4, None, 3, 5, "3-5 mg/dL", False), (4, None, 3, 5, "3-5 MG/L", True), (4, None, 3, 5, "3-5 mg/L", True)])
def test_a_bound_is_inside_only_where_the_range_takes_it_in(value, comparator, low, high, text, inside):
    row = {"value_std": None, "ref_low_std": None, "ref_high_std": None, "value_num": value, "comparator": comparator, "ref_low": low, "ref_high": high,
           "ref_text": text, "unit_raw": "mg/L"}
    assert brief._inside(row) is inside


@pytest.mark.parametrize(("value", "comparator", "low", "high", "inside"), [
    (4, None, 3, 5, True), (6, None, 3, 5, False), (4, None, None, 5, True), (4, None, None, None, False),
    (10, "<", None, 5, False), (4, "<", None, 5, True), (4, "<", 3, 5, False), (4, "<", 0, 5, True),
    (90, ">", 60, None, True), (50, ">", 60, None, False), (90, ">", 60, 120, False), (4, "~", 3, 5, False), (None, None, 3, 5, False)])
def test_inside_means_every_value_it_allows(value, comparator, low, high, inside):
    row = {"value_std": None, "ref_low_std": None, "ref_high_std": None, "value_num": value, "comparator": comparator, "ref_low": low, "ref_high": high,
           "ref_text": None, "unit_raw": None}
    assert brief._inside(row) is inside


def test_the_folder_is_never_listed_on_the_thread_that_serves_every_page(fx, monkeypatch):
    """A slow drive would hold up every other page."""
    seen, real = [], papers_left.waiting

    def waiting(*args):
        try:
            asyncio.get_running_loop()
            seen.append("blocks")
        except RuntimeError:
            seen.append("apart")
        return real(*args)

    run_rebuild(fx.ctx, fx.cfg)
    monkeypatch.setattr(papers_left, "waiting", waiting)
    origin = f"http://127.0.0.1:{PORT}"
    c = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=origin, follow_redirects=False)
    post = {"Origin": origin}
    assert c.get("/briefs?profile=pa").status_code == c.get("/briefs/pa/preview").status_code == 200
    assert c.post("/briefs/pa/allergies", data={"action": "add"}, headers=post).status_code == 422
    assert c.post("/briefs/pa/questions", data={"questions": "x" * 100_000}, headers=post).status_code == 422
    assert len(seen) >= 4 and set(seen) == {"apart"}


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
    assert "The patient confirmed on 1 Nov 2026 that nothing was." in _box(_brief(fx), "medications")
