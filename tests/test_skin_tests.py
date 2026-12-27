"""Positive allergy skin tests, apart from the allergies (owner, 26 Dec 2026): the brief, the card and the Briefs page list
them under their own words; the person answers each one; agents see them as test results only (`skin_tests.py`)."""

import json
import re
import sqlite3
from html import unescape

import pytest
from test_brief import NEEDS_EDGE, TODAY, _later_tables, _stuff, _verified, bfx  # noqa: F401
from test_brief_allergies import DAY, NOT_CONFIRMED, NOT_RECORDED, POST, _box, _printed, afx, page  # noqa: F401
from test_large_print_card import _card, _client, _section, _text

from diagnoser import allergy_log, brief, brief_agent, events, query, skin_tests
from diagnoser.errors import UserError
from diagnoser.pdflib import pymupdf
from diagnoser.rebuild import run_rebuild
from diagnoser.scrub import Scrubber

DOC, LATER = "e0000000000000a1", "e0000000000000a2"
LINE = f"<b>{skin_tests.HEADING}:</b>"
NKA = "<h3>Allergies: NKA (patient&#39;s own answer, 30 Nov 2026)</h3>"


def _skin(name, **row):
    return {"page": 1, "kind": "allergy_skin_test", "name": name, "unit_raw": "mm"} | row


CAT_WHEAL = _skin("Synthetic cat hair", section="prick; wheal", value_raw="6", value_num=6, flag="positive")
CAT_FLARE = _skin("Synthetic cat hair", section="prick; flare", value_raw="15", value_num=15)  # a size alone, in the same report
DUST = _skin("Synthetic dust mite", section="intradermal", value_text="POS")
GRADED = _skin("Synthetic birch", section="prick", value_text="2+")
SIZED = _skin("Synthetic ragweed", section="prick; wheal", value_raw="9", value_num=9)
CONTROL = _skin("Histamine control", section="prick", value_raw="7", value_num=7, flag="positive")
SALINE = _skin("Saline", section="prick; control", value_text="+")
NEGATIVE = _skin("Synthetic oak", section="prick", value_text="negative")


def _paper(fx, *rows, doc=DOC, day="2025-05-01"):
    _verified(fx, doc, doc_type="other", doc_date=day, measurements=list(rows))


def _brief(fx, rebuild=True, **kw):
    if rebuild:
        run_rebuild(fx.ctx, fx.cfg)
    return brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY, **kw)


def _listed(fx, **kw):
    return [(r["name"], r["day"]) for r in _brief(fx, **kw)["sections"]["allergies"]["skin_tests"]]


def _cache(fx, sql, *args):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        conn.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


@pytest.mark.parametrize(("row", "positive"), [
    ({"value_text": "positive"}, True), ({"value_text": " Positive "}, True), ({"value_text": "POS"}, True), ({"value_text": "+"}, True),
    ({"value_text": "\uff0b"}, True), ({"flag": "Positive"}, True), ({"flag": "pos", "value_raw": "6", "value_num": 6}, True),
    ({"value_text": "2+"}, False), ({"value_text": "+++"}, False), ({"value_text": "+/-"}, False), ({"value_text": "positive?"}, False),
    ({"value_raw": "9", "value_num": 9, "unit_raw": "mm"}, False), ({"value_raw": "positive"}, False), ({"flag": "H"}, False),
    ({"value_text": "negative", "flag": "+"}, False), ({"value_text": "neg"}, False), ({}, False),
])
def test_only_a_word_that_says_positive_counts_never_a_size_or_a_grade(row, positive):
    assert skin_tests.is_positive({"kind": "allergy_skin_test", "name": "Synthetic cat hair"} | row) is positive


@pytest.mark.parametrize("row", [CONTROL, SALINE, {"kind": "allergy_skin_test", "name": "Synthetic cat", "section": "positive control", "flag": "positive"},
                                 {"kind": "other", "name": "Synthetic cat hair", "value_text": "positive"}])
def test_controls_and_other_tests_are_never_listed(row):
    assert not skin_tests.is_positive(row)


def test_the_brief_lists_each_positive_allergen_once_with_its_latest_date(afx):
    _paper(afx, CAT_WHEAL, CAT_FLARE, DUST, GRADED, SIZED, CONTROL, SALINE, NEGATIVE)
    _paper(afx, _skin("synthetic  CAT hair", section="intradermal", value_text="+"), doc=LATER, day="2025-09-14")
    assert _listed(afx) == [("synthetic CAT hair", "2025-09-14"), ("Synthetic dust mite", "2025-05-01")]
    html = _printed(afx, rebuild=False)
    line = unescape(html.split('id="skin-tests">')[1].split("</p>")[0])
    assert line == f"<b>{skin_tests.HEADING}:</b> synthetic CAT hair (14 Sep 2025); Synthetic dust mite (1 May 2025)"
    for left_out in ("birch", "ragweed", "Histamine", "Saline", "oak"):
        assert left_out not in line
    assert "<th>Substance</th>" not in html and NOT_CONFIRMED in html  # a test result, not an allergy row; still asked about


def test_a_test_with_no_date_says_so(afx):
    _verified(afx, DOC, doc_type="other", doc_date=None, measurements=[DUST])
    assert f"Synthetic dust mite ({skin_tests.NO_DATE})" in _printed(afx)


def test_rows_nobody_checked_stay_out_and_withheld_ones_stay_out_for_agents(afx):
    _paper(afx, CAT_WHEAL, DUST)
    run_rebuild(afx.ctx, afx.cfg)
    _cache(afx, "UPDATE measurements SET trust = 'auto_read' WHERE name = ?", "Synthetic cat hair")
    _cache(afx, "UPDATE measurements SET withheld = 1 WHERE name = ?", "Synthetic dust mite")
    assert _listed(afx, rebuild=False) == [("Synthetic dust mite", "2025-05-01")]
    assert _listed(afx, rebuild=False, agents=True) == []


def test_an_allergen_on_the_allergy_list_isnt_listed_again(afx):
    _paper(afx, CAT_WHEAL, DUST)
    _verified(afx, LATER, allergies=[{"substance": "synthetic dust MITE", "basis": "clinician", "page": 1}])
    html = _printed(afx)
    assert html.count("dust mite") + html.count("dust MITE") == 1 and "Synthetic cat hair (1 May 2025)" in html


def test_hidden_allergies_leave_the_group_out(afx):
    _paper(afx, DUST)
    assert _brief(afx, hidden=("allergies",))["sections"]["allergies"]["skin_tests"] == []


# ---- answers ---------------------------------------------------------------------------------------------------------


def _line(fx, name="Synthetic dust mite"):
    (item,) = [i for i in allergy_log.standing(fx.data_root, "pa", skin=_now(fx)[0], listed=_now(fx)[1]).skin if i["name"] == name]
    return item


def _now(fx):
    conn = sqlite3.connect(f"file:{fx.ctx.cache_db.as_posix()}?mode=ro", uri=True)
    try:
        return brief.skin_now(conn, "pa")
    finally:
        conn.close()


def _act(fx, action, **form):
    """One form post, with what the page has from the cache. "none" comes from a page that was just loaded."""
    skin, listed = _now(fx)
    if action == "none":
        form = {"seen": allergy_log.standing(fx.data_root, "pa", skin=skin, listed=listed).seen} | form
    return allergy_log.act(fx.data_root, "pa", {"action": action, **form}, "desktop", DAY, skin=skin, listed=listed)


def _answer(fx, answer, name="Synthetic dust mite"):
    skin, listed = _now(fx)
    return allergy_log.act(fx.data_root, "pa", {"action": "skin_test", "test": _line(fx, name)["key"], "answer": answer}, "desktop", DAY,
                           skin=skin, listed=listed)


def test_add_puts_it_on_the_list_once_and_undo_takes_it_off(afx):
    _paper(afx, DUST)
    run_rebuild(afx.ctx, afx.cfg)
    assert _answer(afx, "add") == "skin_test_added"
    html = _printed(afx, rebuild=False)
    assert "<td>Synthetic dust mite</td>" in html and LINE not in html and html.count("Synthetic dust mite") == 1
    assert html.count("Synthetic dust mite") == _printed(afx).count("Synthetic dust mite") == 1  # nor once the cache has it
    item = _line(afx)
    assert item["added"] and item["added"]["skin_test"] == item["key"]
    with pytest.raises(UserError, match="changed since the page was loaded"):
        _answer(afx, "test")
    allergy_log.act(afx.data_root, "pa", {"action": "undo_skin_test", "allergy": item["added"]["id"]}, "desktop", DAY)
    html = _printed(afx)
    assert "<td>Synthetic dust mite</td>" not in html and "Synthetic dust mite (1 May 2025)" in html and not _line(afx)["added"]


def test_keep_as_a_test_result_stops_the_asking_but_the_brief_still_lists_it(afx):
    _paper(afx, DUST)
    assert NOT_CONFIRMED in _printed(afx) and _line(afx) | {"answer": None} == _line(afx)
    assert any("dust mite" in m["text"] for m in allergy_log.standing(afx.data_root, "pa", skin=_now(afx)[0]).mentions)
    assert _answer(afx, "test") == "skin_test_kept"
    said = allergy_log.standing(afx.data_root, "pa", skin=_now(afx)[0])
    assert not said.mentions and not said.skin_open and not said.added
    html = _printed(afx, rebuild=False)
    assert NOT_RECORDED in html and "Synthetic dust mite (1 May 2025)" in html and "<td>Synthetic dust mite</td>" not in html
    allergy_log.act(afx.data_root, "pa", {"action": "undo_skin_test", "answer": _line(afx)["answer"]["id"]}, "desktop", DAY)
    assert NOT_CONFIRMED in _printed(afx, rebuild=False) and _line(afx)["answer"] is None


def test_not_sure_yet_changes_nothing_and_keeps_asking(afx):
    _paper(afx, DUST)
    run_rebuild(afx.ctx, afx.cfg)
    assert _answer(afx, "unsure") == "skin_test_unsure"
    said = allergy_log.standing(afx.data_root, "pa", skin=_now(afx)[0])
    assert said.mentions and said.skin_open and not said.added
    assert NOT_CONFIRMED in _printed(afx, rebuild=False)
    with pytest.raises(UserError, match="three answers"):
        _answer(afx, "maybe")


def test_nka_beside_positive_skin_tests_still_prints_them(afx):
    _paper(afx, DUST, _skin("Synthetic latex", value_text="positive"))
    run_rebuild(afx.ctx, afx.cfg)
    _act(afx, "none")  # given while both were shown, unanswered: the answer covers them, the brief lists them
    html = _printed(afx, rebuild=False)
    assert NKA in html and "Synthetic dust mite (1 May 2025); Synthetic latex (1 May 2025)" in html
    _answer(afx, "test")  # kept as a test result only: the answer still stands, and the line still prints
    html = _printed(afx, rebuild=False)
    assert NKA in html and "Synthetic dust mite (1 May 2025)" in html
    allergy_log.act(afx.data_root, "pa", {"action": "undo_none", "answer": allergy_log.standing(afx.data_root, "pa").none["id"]}, "desktop", DAY)
    _act(afx, "none")  # given while dust mite was kept as a test: undoing that brings it back as new, so asked again
    allergy_log.act(afx.data_root, "pa", {"action": "undo_skin_test", "answer": _line(afx)["answer"]["id"]}, "desktop", DAY)
    said = allergy_log.standing(afx.data_root, "pa", skin=_now(afx)[0])
    assert said.new and not said.nka and NOT_CONFIRMED in _printed(afx, rebuild=False)


def test_a_later_positive_test_of_the_same_allergen_is_asked_again(afx):
    _paper(afx, DUST)
    run_rebuild(afx.ctx, afx.cfg)
    _answer(afx, "test")
    _paper(afx, _skin("Synthetic dust mite", value_text="positive"), doc=LATER, day="2026-02-01")
    run_rebuild(afx.ctx, afx.cfg)
    assert _line(afx)["answer"] is None and _line(afx)["day"] == "2026-02-01"


# ---- the page and the card ------------------------------------------------------------------------------------------


def test_the_page_asks_about_each_and_each_answer_can_be_undone(page):
    fx, client = page
    _paper(fx, DUST)
    run_rebuild(fx.ctx, fx.cfg)
    box = unescape(_box(client))
    assert skin_tests.HEADING in box and "Synthetic dust mite" in box and "skin test positive: 1 May 2025" in box
    for said in ("Add it to my allergy list:", "Keep it as a test result only:", "Not sure yet:", "You can undo each answer."):
        assert said in box
    key = re.search(r'name="test" value="([0-9a-f]{16})"', box).group(1)
    r = client.post("/briefs/pa/allergies", data={"action": "skin_test", "test": key, "answer": "test"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/briefs?profile=pa&msg=skin_test_kept#allergies"
    box = unescape(_box(client, "/briefs?profile=pa&msg=skin_test_kept"))
    assert "Your answer: keep it as a test result only." in box and "Saved: kept as a test result only." in client.get("/briefs?profile=pa&msg=skin_test_kept").text
    ident = re.search(r'name="action" value="undo_skin_test">\s*<input type="hidden" name="answer" value="([^"]+)"', box).group(1)
    r = client.post("/briefs/pa/allergies", data={"action": "undo_skin_test", "answer": ident}, headers=POST)
    assert r.headers["location"] == "/briefs?profile=pa&msg=skin_test_undone#allergies"
    r = client.post("/briefs/pa/allergies", data={"action": "skin_test", "test": key, "answer": "add"}, headers=POST)
    assert r.headers["location"] == "/briefs?profile=pa&msg=skin_test_added#allergies"
    box = unescape(_box(client))
    assert "Your answer: add it to my allergy list. It is on your allergy list." in box
    r = client.post("/briefs/pa/allergies", data={"action": "skin_test", "test": "0" * 16, "answer": "add"}, headers=POST)
    assert r.status_code == 422 and "changed since the page was loaded" in r.text


def test_the_card_lists_them_under_their_own_heading(afx):
    _paper(afx, DUST)
    run_rebuild(afx.ctx, afx.cfg)
    part = _section(_card(_client(afx)), "allergies")
    assert f'<h3 id="card-skin-tests">{skin_tests.HEADING}</h3>' in part
    assert "Synthetic dust mite Skin test positive: 1 May 2025" in _text(part.split("card-skin-tests")[1])
    assert "Allergies: not confirmed. Please ask the patient." in _text(part)


# ---- agents -------------------------------------------------------------------------------------------------------------


def test_agents_see_the_group_as_test_results_and_none_of_the_answers(afx):
    _paper(afx, DUST, _skin("Synthetic latex", value_text="positive"))
    run_rebuild(afx.ctx, afx.cfg)
    before = json.loads(brief_agent.show(afx.data_root, afx.ctx.cache_db, "pa", today=DAY))["sections"]["allergies"]
    assert before["skin_tests"] == [{"name": "Synthetic dust mite", "day": "2025-05-01"}, {"name": "Synthetic latex", "day": "2025-05-01"}]
    assert before["rows"] == [] and before["instead"] == brief.NOT_RECORDED
    _answer(afx, "test")
    _answer(afx, "unsure", "Synthetic latex")
    run_rebuild(afx.ctx, afx.cfg)
    after = json.loads(brief_agent.show(afx.data_root, afx.ctx.cache_db, "pa", today=DAY))["sections"]["allergies"]
    assert after == before  # neither answer shows
    kinds = [k for (k,) in query.run_query(afx.ctx.cache_db, "SELECT kind FROM events", Scrubber([]))[1]]
    assert not set(kinds) & set(allergy_log.SKIN_KINDS)
    assert {r[0] for r in query.run_query(afx.ctx.cache_db, "SELECT substance FROM allergies", Scrubber([]))[1]} == set()
    _answer(afx, "add", "Synthetic latex")  # on the allergy list, which agents see anyway
    run_rebuild(afx.ctx, afx.cfg)
    added = json.loads(brief_agent.show(afx.data_root, afx.ctx.cache_db, "pa", today=DAY))["sections"]["allergies"]
    assert [r["substance"] for r in added["rows"]] == ["Synthetic latex"] and added["skin_tests"] == before["skin_tests"][:1]
    assert [r[0] for r in query.run_query(afx.ctx.cache_db, "SELECT substance FROM allergies", Scrubber([]))[1]] == ["Synthetic latex"]


def test_answers_are_events_of_the_persons_and_hold_no_text_of_the_paper(afx):
    _paper(afx, DUST)
    run_rebuild(afx.ctx, afx.cfg)
    _answer(afx, "test")
    (ev,) = [e for _who, e in events.read(afx.data_root, allergy_log.SKIN_KINDS, "pa")]
    assert ev["answer"] == "test" and "dust" not in json.dumps(ev).lower()
    assert not allergy_log.standing(afx.data_root, "pa", skin=_now(afx)[0]).mentions  # never read back as the person's own words


def test_no_known_allergies_can_be_pressed_once_a_test_is_kept_as_a_result(page):
    fx, client = page
    _paper(fx, DUST)
    run_rebuild(fx.ctx, fx.cfg)
    _answer(fx, "test")
    box = _box(client)
    seen = re.search(r'name="seen" value="([0-9a-f]{16})"', box).group(1)
    r = client.post("/briefs/pa/allergies", data={"action": "none", "seen": seen}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/briefs?profile=pa&msg=allergies_none#allergies"
    assert allergy_log.standing(fx.data_root, "pa", skin=_now(fx)[0]).nka


@NEEDS_EDGE
@pytest.mark.slow
def test_the_full_brief_with_positive_skin_tests_stays_one_page_with_edge(bfx):
    _stuff(bfx, meds=3)
    _paper(bfx, *(_skin(f"Synthetic allergen extract with a long printed name {i}", value_text="positive") for i in range(6)), doc=LATER)
    run_rebuild(bfx.ctx, bfx.cfg)
    _later_tables(bfx, n=8)
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", [("Is it worth asking " * 12)[:195] + f" {i}?" for i in range(5)], TODAY)
    path, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    assert n["brief_pages"] == 1
    with pymupdf.open(path) as doc:
        flat = "".join(doc[0].get_text().split())
    assert "".join(skin_tests.HEADING.split()) in flat
    for i in range(6):
        assert f"Syntheticallergenextractwithalongprintedname{i}" in flat


def test_an_allergy_typed_by_hand_isnt_shown_as_an_answer(page):
    fx, client = page
    _paper(fx, DUST)
    run_rebuild(fx.ctx, fx.cfg)
    _act(fx, "add", substance="Synthetic dust mite")
    box = unescape(_box(client))
    part = box.split('id="skin-tests"')[1]
    assert "It is on your allergy list." in part and "Your answer" not in part and "undo_skin_test" not in part
    assert "Synthetic dust mite (1 May 2025)" not in _printed(fx)
