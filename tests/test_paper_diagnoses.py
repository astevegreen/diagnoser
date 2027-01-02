"""The diagnoses a checked letter names, offered one by one after Verify (paper_diagnoses.py). Synthetic papers only."""

import html
import json
import re
import sqlite3

import pytest

from diagnoser import (
    events, issues, not_mine, paper_diagnoses, rebuild, review_files, review_pages, review_save, review_screen,
    review_words, rowdrop, rowkey,
)
from test_paper_medicines import OTHER, PAPER, THIRD, _build, _client, _events, _pdf, _post, _text, home  # noqa: F401 - the fixture
from test_review import _form, _id, rfx  # noqa: F401 - the fixture

DIAB, ASTH = {"label": "Type 2 diabetes"}, {"label": "Asthma", "status": "resolved", "onset": "2012"}


def _write(fx, doc_id, *rows, day="2026-02-28", profile="pa", kind="digital", **more):
    rec = {"doc_id": doc_id, "source_kind": kind, "doc_type": "visit_note", "doc_date": day, "pages": 1, "revision": 1, "machine": "desktop",
           "verified_at": "2026-03-01T00:00:00Z", "conditions": [{"page": 1, **r} for r in rows], **more}
    path = fx.data_root / "verified" / profile / f"{doc_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec), encoding="utf-8")
    return rec


@pytest.fixture
def letter(home):  # noqa: F811
    """A letter that prints two diagnoses, checked."""
    _pdf(home, PAPER, "Assessment: Type 2 diabetes", "Asthma, resolved, since 2012")
    _write(home, PAPER, DIAB, ASTH)
    return home


def _step(fx, doc_id=PAPER, profile="pa"):
    return paper_diagnoses.step(fx.data_root, profile, doc_id)


def _states(fx, doc_id=PAPER, profile="pa"):
    return [x.state for x in _step(fx, doc_id, profile).paper.lines]


def _lid(row):
    return paper_diagnoses.line_id(row)


def _url(row, doc_id=PAPER, profile="pa"):
    return f"/review/{profile}/{doc_id}/diagnoses/{_lid(row)}"


def _page(c, doc_id=PAPER, profile="pa"):
    r = c.get(f"/review/{profile}/{doc_id}/diagnoses")
    assert r.status_code == 200, r.text
    return html.unescape(r.text)


def _add(c, row, doc_id=PAPER, profile="pa", **form):
    return _post(c, _url(row, doc_id, profile), **({"do": "add", "title": row["label"], "over": "0"} | form))


def _titles(fx, profile="pa"):
    return {i["title"]: i for i in issues.load(fx.data_root, profile).issues.values() if i["profile"] == profile and i["issue_id"] not in _DEMO}


_DEMO = set()


@pytest.fixture(autouse=True)
def demo_issues(home):  # noqa: F811
    """The demo has issues of its own; the tests speak of the others."""
    _DEMO.clear()
    _DEMO.update(i for p in ("pa", "pb") for i in issues.load(home.data_root, p).issues)


# ---- what is offered -------------------------------------------------------------------------


def test_each_diagnosis_is_offered_in_the_letters_words_beside_its_printed_line(letter):
    c = _client(letter)
    page = _page(c)
    text = _text(page)
    assert "2 to answer" in text and "Type 2 diabetes" in text and "Asthma" in text and "status “resolved”, since “2012”" in text
    for row in (DIAB, ASTH):
        crop = f"{_url(row)}/page/1.png"
        assert f'<img src="{crop}"' in page and c.get(crop).content.startswith(b"\x89PNG")
        assert page.index(crop) < page.index(f'{_url(row)}?do=add')  # the printed line comes before the button
        figure = next(f for f in re.findall(r"<figure.*?</figure>", page, re.S) if crop in f)
        assert f'<a href="/review/pa/{PAPER}/page/1.png">See the whole page</a>' in figure
        assert f'<a href="{crop}">open this picture larger</a>' in figure  # a plain link: the page allows no script
    assert "“no”, “family history of”, “rule out”, “suspected” or “resolved”" in text
    assert "checked>" not in page and _titles(letter) == {}


def test_a_page_that_says_the_words_twice_is_shown_whole(home):  # noqa: F811
    """"No diabetes" further up has the same words: a picture of one of the two lines could hide the "No"."""
    _pdf(home, PAPER, "Family history: no diabetes, none seen", "Impression: diabetes")
    _write(home, PAPER, {"label": "Diabetes"})
    c = _client(home)
    page = _page(c)
    assert f'<img src="/review/pa/{PAPER}/page/1.png"' in page and f"{_url({'label': 'Diabetes'})}/page/1.png" not in page
    assert "Look for this line on it." in page
    assert c.get(f"{_url({'label': 'Diabetes'})}/page/1.png").status_code == 404


def test_the_picture_reaches_the_heading_of_a_short_list(home):  # noqa: F811
    _pdf(home, PAPER, "Family history", "Father: gout", "Mother: diabetes")  # 60 points apart
    spec = ("conditions", 0, 1, {"label": "Diabetes"})
    tight, tall = (review_pages.row_crop_boxes(home.ctx.load(), PAPER, [spec], alone)[("conditions", 0)] for alone in (False, True))
    assert tight[1] > 90 > tall[1] and tight[3] == tall[3]


def test_a_notes_line_is_shown_with_the_lines_around_it(home, monkeypatch):  # noqa: F811
    monkeypatch.setattr(review_screen, "source_lines", lambda cfg, doc_id: (["Dear doctor", "Family history of:", *["none known"] * 7, "gout", "", "Yours"], None))
    _write(home, PAPER, {"label": "Gout", "page": None, "line": 10, "line_end": 10}, kind="text", pages=None, lines=12)
    page = _page(_client(home))
    assert "2  Family history of:" in page and "10  gout" in page and "1  Dear doctor" not in page and "?do=add" in page


def test_nothing_can_be_added_while_the_paper_cant_be_shown(home):  # noqa: F811
    _write(home, PAPER, DIAB)
    c = _client(home)
    page = _page(c)
    assert "can’t be added here while the paper can’t be shown" in page and "?do=add" not in page and "Not now, or not mine" in page
    assert c.get(f"{_url(DIAB)}?do=add").status_code == 409
    r = _add(c, DIAB)
    assert r.status_code == 409 and "so nothing can be added from it" in html.unescape(r.text) and _titles(home) == {}


def _spoil(fx, how):
    """The paper's file as a computer can find it one day; the inventory's copy of its hash follows only for `damaged`."""
    from diagnoser.inventory import Inventory, sha256_file

    at = fx.data_root / "private" / "inventory.json"
    inv = Inventory.load_or_empty(at)
    entry = inv.entries[PAPER]
    path = fx.ctx.load().raw_roots[entry.root] / entry.path
    if how == "gone":
        return path.unlink()
    path.write_bytes(path.read_bytes() + b" " if how == "changed" else b"%PDF-1.7 not a page in it")
    if how == "damaged":
        entry.sha256 = sha256_file(path)
        at.write_text(inv.to_json(), encoding="utf-8")


@pytest.mark.parametrize("how", ["changed", "damaged", "gone", "past the end"])
def test_a_page_that_cant_be_opened_is_not_in_sight(letter, how):
    c = _client(letter)
    assert c.get(f"{_url(DIAB)}?do=add").status_code == 200
    if how == "past the end":
        _write(letter, PAPER, {**DIAB, "page": 2}, ASTH)
    else:
        _spoil(letter, how)
    page = _page(c)
    assert f"{_url(DIAB)}?do=add" not in page and "can’t be added here while the paper can’t be shown" in page and "/page/2.png" not in page
    assert (f"{_url(ASTH)}?do=add" in page) == (how == "past the end") and ("<img" in page) == (how == "past the end")  # no broken picture
    assert c.get(f"{_url(DIAB)}?do=add").status_code == 409
    assert _add(c, DIAB).status_code == 409 and _titles(letter) == {}
    assert _post(c, _url(DIAB), do="leave").status_code == 303


def test_a_photo_is_in_sight_only_while_it_can_be_drawn(home):  # noqa: F811
    from PIL import Image

    from diagnoser.inventory import Inventory, sha256_file

    _pdf(home, PAPER, "-")
    at = home.data_root / "private" / "inventory.json"
    inv = Inventory.load_or_empty(at)
    entry = inv.entries[PAPER]
    path = home.ctx.load().raw_roots[entry.root] / f"{PAPER}.png"
    Image.new("RGB", (60, 40), "white").save(path)
    entry.path, entry.kind, entry.format, entry.sha256 = path.name, "image", "png", sha256_file(path)
    at.write_text(inv.to_json(), encoding="utf-8")
    cfg = home.ctx.load()
    assert review_pages.pages_shown(cfg, PAPER, [1, 2]) == {1} and review_pages.page_png(cfg, PAPER, 1)
    path.write_bytes(path.read_bytes()[:40])
    assert review_pages.pages_shown(cfg, PAPER, [1]) == set()
    entry.sha256 = sha256_file(path)
    at.write_text(inv.to_json(), encoding="utf-8")
    assert review_pages.pages_shown(cfg, PAPER, [1]) == set()


def test_a_paper_with_many_lines_is_read_a_fixed_number_of_times(home, monkeypatch):  # noqa: F811
    _pdf(home, PAPER, *(f"Finding {n}" for n in range(10)))
    _write(home, PAPER, *({"label": f"Finding {n}"} for n in range(10)))
    opened, real = [], review_pages._open_checked_pdf
    monkeypatch.setattr(review_pages, "_open_checked_pdf", lambda *a: opened.append(1) or real(*a))
    assert _page(_client(home)).count("?do=add") == 10 and len(opened) == 2


def test_only_papers_a_person_checked_are_asked_about(home):  # noqa: F811
    _write(home, PAPER, DIAB, kind="fhir", pages=None)
    _write(home, OTHER, DIAB, verified_at=None, reading={"checks": []})
    _write(home, THIRD, {"label": "Gout"}, kind="scan")
    assert [p.doc_id for p in paper_diagnoses.papers(home.data_root, "pa") if p.doc_id in (PAPER, OTHER, THIRD)] == [THIRD]


def test_a_doubt_from_review_and_a_line_nobody_checked_are_said(letter):
    rec = _write(letter, PAPER, DIAB, ASTH)
    rec["not_checked"] = {"conditions": [1]}
    (letter.data_root / "verified" / "pa" / f"{PAPER}.json").write_text(json.dumps(rec), encoding="utf-8")
    staged = letter.data_root / "staging" / "pa" / f"{PAPER}.json"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_text(json.dumps({"status": "verified", "record": {"conditions": [{"label": "Dropped"}, DIAB]},
                                  "checks": [{"table": "conditions", "index": 1, "kind": "may_be_relatives"}]}), encoding="utf-8")
    review_save.reopen(letter.data_root, "pa", PAPER, "desktop")  # a correction starts without the checks, and the doubt stays
    kept = json.loads(staged.read_text(encoding="utf-8"))
    assert kept["checks"] == [] and kept["diagnosis_marks"] == [{"line": _lid(DIAB), "kind": "may_be_relatives"}]
    a, b = _step(letter).paper.lines
    assert a.marks == [paper_diagnoses.here(review_words.CHECK_LABELS["may_be_relatives"])] and b.marks == [paper_diagnoses.NOT_CHECKED]
    page = _page(_client(letter))
    assert page.count("Marked on Review") == 2


def test_a_mark_written_for_review_leads_there_from_this_page_which_has_no_drop(letter):
    _write(letter, PAPER, DIAB)
    _doubt(letter, PAPER, DIAB)
    page = _text(_page(_client(letter)))
    assert "tick Drop" not in page
    assert 'if it isn\'t the person\'s own illness, open the paper on Review and tick its Drop box there and add it to the family history' in page
    assert "Correct it on Review" in page


# ---- the answers -----------------------------------------------------------------------------


def test_adding_makes_the_issue_a_typed_one_makes_with_the_paper_as_its_source(letter):
    c = _client(letter)
    form = html.unescape(c.get(f"{_url(ASTH)}?do=add").text)
    assert 'value="Asthma"' in form and 'value="2012"' in form and not re.search(r'name="over"[^>]*checked', form)  # over or not is asked, though the letter says so
    assert form.index("/page/1.png") < form.index('name="title"')
    r = _add(c, ASTH, over="1", onset_partial="2012", ended_partial="2020")
    assert r.status_code == 303 and r.headers["location"].endswith("msg=dx_added")
    made = _titles(letter)["Asthma"]
    assert (made["status"], made["onset"], made["ended"]) == ("closed", "2012", "2020")
    ev = next(ev for ev in _events(letter, issues.REPORTED) if ev["issue_id"] == made["issue_id"])
    assert ev["from_condition"] == {"doc_id": PAPER, "line": _lid(ASTH)}
    page = html.unescape(c.get("/issues?profile=pa").text)
    assert "Named on your paper" in page and f'href="/review/pa/{PAPER}/diagnoses"' in page
    assert _states(letter) == ["waiting", "add"]


def test_nothing_is_added_before_the_person_says_whether_they_still_have_it(letter):
    c = _client(letter)
    r = _add(c, DIAB, over="", onset_partial="2019")
    assert r.status_code == 422 and "say whether you still have it" in html.unescape(r.text) and 'value="2019"' in r.text
    assert _titles(letter) == {} and _states(letter) == ["waiting", "waiting"]


def test_an_issue_added_from_a_letter_is_the_same_in_the_database_as_a_typed_one(letter):
    c = _client(letter)
    _add(c, DIAB)
    issues.act(letter.data_root, "pa", {"action": "create", "title": "Gout"}, "desktop")
    rebuild.run_rebuild(letter.ctx, letter.ctx.load())
    conn = sqlite3.connect(letter.ctx.cache_db)
    conn.row_factory = sqlite3.Row
    try:
        rows = [{k: r[k] for k in r.keys() if k not in ("issue_id", "title")} for t in ("Type 2 diabetes", "Gout")
                for r in conn.execute("SELECT * FROM issues WHERE title = ?", (t,))]
        assert len(rows) == 2 and rows[0] == rows[1]
        everything = "\n".join(str(tuple(r)) for t in ("issues", "issue_history", "issue_symptoms") for r in conn.execute(f"SELECT * FROM {t}"))
    finally:
        conn.close()
    assert _lid(DIAB) not in everything and "from_condition" not in everything


def test_a_brief_says_the_same_of_it_as_of_a_typed_one(letter):
    from diagnoser import brief, trends

    c = _client(letter)
    _add(c, DIAB, onset_partial="2019")
    issues.act(letter.data_root, "pa", {"action": "create", "title": "Gout", "onset_partial": "2019"}, "desktop")
    rebuild.run_rebuild(letter.ctx, letter.ctx.load())
    conn = trends.open_cache(letter.ctx.cache_db)
    conn.row_factory = None
    try:
        made = brief.assemble(conn, "pa", "2026-04-01")
    finally:
        conn.close()
    by = {i["title"]: i for i in made["sections"]["issues"]["rows"]}
    added, typed = ({k: v for k, v in by[t].items() if k not in ("title", "issue_id")} for t in ("Type 2 diabetes", "Gout"))
    assert added == typed and added["onset"] == "2019"
    page = brief.render_html(made)
    lines = {t: next(x for x in page.splitlines() if t in x) for t in ("Type 2 diabetes", "Gout")}
    assert lines["Type 2 diabetes"].replace("Type 2 diabetes", "Gout") == lines["Gout"] and PAPER not in page


def test_the_brief_counts_the_diagnoses_nobody_has_answered_for_and_never_names_them(letter):
    from diagnoser import brief

    _write(letter, OTHER, DIAB | {"status": "stable"}, day="2026-03-20")  # the same diagnosis on a second paper is one diagnosis
    _pdf(letter, OTHER, "Assessment: Type 2 diabetes, stable")
    rebuild.run_rebuild(letter.ctx, letter.ctx.load())
    c = _client(letter)

    def made(**more):
        return brief.current(letter.data_root, letter.ctx.cache_db, "pa", "2026-04-01", **more)

    def printed(b, **more):
        return _text(re.search(r'<section id="issues">.*?</section>|$', brief.render_html(b, **more), re.S).group())

    now = made()
    assert "2 diagnoses named in the patient's papers are not answered yet" in printed(now)
    for b in (now, made(agents=True)):
        assert b["sections"]["issues"]["open_diagnoses"] == 2 and not {"Type 2 diabetes", "Asthma"} & {r["title"] for r in b["sections"]["issues"]["rows"]}
    assert "diabetes" not in printed(now) and "Asthma" not in printed(now) and "under Diagnoses your papers name" not in printed(now)

    preview = html.unescape(c.get("/briefs/pa/preview").text)
    assert "are not answered yet" in preview and 'href="/issues?profile=pa#paper-diagnoses"' in preview

    def card():
        return html.unescape(re.search(r'<section aria-labelledby="card-issues">.*?</section>', c.get("/card?profile=pa").text, re.S).group())

    on_card = card()
    assert "2 diagnoses named in the patient's papers are not answered yet" in on_card and 'href="/issues?profile=pa#paper-diagnoses"' in on_card
    assert "diabetes" not in on_card and "Asthma" not in on_card

    # With no issue listed the section still prints, and the preview doesn't say it is left out.
    now["sections"]["issues"]["rows"], now["sections"]["issues"]["more"] = [], 0
    assert "Active issues" in printed(now) and "are not answered yet" in printed(now) and "\u2014" not in printed(now)

    hidden = made(hidden=("issues",))
    assert hidden["sections"]["issues"]["open_diagnoses"] == 0 and "not answered yet" not in brief.render_html(hidden)

    _post(c, _url(ASTH), do="leave")
    assert "1 diagnosis named in the patient's papers is not answered yet" in printed(made())
    assert "1 diagnosis named in the patient's papers is not answered yet" in card()
    _post(c, _url(DIAB), do="leave")
    _post(c, _url(DIAB | {"status": "stable"}, OTHER), do="leave")
    done = made()
    assert "not answered yet" not in brief.render_html(done)
    assert "not answered yet" not in card()
    done["sections"]["issues"]["rows"] = []
    assert printed(done) == ""  # nothing listed and nothing to answer: left out, as before


def test_picking_an_issue_changes_no_issue_and_undo_asks_again(letter):
    c = _client(letter)
    for title in ("Bad knee", "Diabetes (sugar)"):
        issues.act(letter.data_root, "pa", {"action": "create", "title": title}, "desktop")
    before = _titles(letter)
    form = html.unescape(c.get(f"{_url(DIAB)}?do=listed").text)
    assert form.index("With a word in common") < form.index("It is Diabetes (sugar)") < form.index("Your other issues")
    r = _post(c, _url(DIAB), do="listed", issue_id=before["Diabetes (sugar)"]["issue_id"])
    assert r.status_code == 303 and _states(letter) == ["listed", "waiting"] and _titles(letter) == before
    page = _text(c.get(r.headers["location"]).text)
    assert "Your issues stay as they are" in page and "Pressed by mistake?" in page
    assert "Named on your paper" in _text(c.get("/issues?profile=pa").text)
    _post(c, _url(DIAB), do="open")
    assert _states(letter) == ["waiting", "waiting"]
    assert "Pressed by mistake?" not in _text(c.get(r.headers["location"]).text)
    assert _post(c, _url(DIAB), do="listed", issue_id="is-0000000000000000").status_code == 422


def test_not_now_settles_the_line_and_undo_brings_it_back(letter):
    c = _client(letter)
    r = _post(c, _url(DIAB), do="leave")
    assert _states(letter) == ["leave", "waiting"] and _titles(letter) == {}
    page = html.unescape(c.get(r.headers["location"]).text)
    assert "not now, or not mine" in page and page.count('value="open"') >= 1
    _post(c, _url(DIAB), do="open")
    assert _states(letter) == ["waiting", "waiting"]


def test_one_press_leaves_only_the_lines_the_page_showed(letter):
    c = _client(letter)
    shown = re.search(r'name="lines" value="([^"]+)"', _page(c)).group(1)
    _write(letter, PAPER, DIAB, ASTH, {"label": "Gout"}, revision=2)
    _post(c, f"/review/pa/{PAPER}/diagnoses", lines=shown)
    assert _states(letter) == ["leave", "leave", "waiting"]


def test_two_letters_with_the_same_diagnosis_make_one_issue(letter):
    _pdf(letter, OTHER, "Assessment: Type 2 diabetes")
    _write(letter, OTHER, DIAB, day="2026-03-20")
    _write(letter, THIRD, {"label": "type 2  Diabetes", "status": "stable"}, day="2026-03-21")
    c = _client(letter)
    _add(c, DIAB)
    assert _states(letter, OTHER) == ["same"] and _states(letter, THIRD) == ["same"]  # nothing to answer, and no way to add it twice
    assert "Your issues have this name already" in _page(c, OTHER) and "?do=add" not in _page(c, OTHER)
    assert c.get(f"{_url(DIAB, OTHER)}?do=add").status_code == 303
    assert _add(c, DIAB, OTHER).status_code == 422 and len(_titles(letter)) == 1
    assert _add(c, DIAB).status_code == 409 and len(_titles(letter)) == 1  # the same form pressed again


def test_not_mine_on_one_letter_leaves_the_same_words_waiting_on_every_other(letter):
    """"Mother: diabetes" is not mine; the letter that says it of the person must still ask."""
    _write(letter, THIRD, DIAB, day="2026-01-10")
    _write(letter, OTHER, DIAB, day="2026-03-20")
    c = _client(letter)
    _post(c, _url(DIAB), do="leave")
    assert _states(letter) == ["leave", "waiting"] and _states(letter, OTHER) == _states(letter, THIRD) == ["waiting"]


def test_the_same_words_added_or_picked_on_one_letter_need_no_answer_on_the_next(letter):
    _write(letter, OTHER, DIAB, {**DIAB, "status": "confirmed"}, day="2026-03-20")
    c = _client(letter)
    _add(c, DIAB, title="Diabetes, from the clinic")
    assert _states(letter, OTHER) == ["carried", "waiting"]  # other words beside it are another line
    page = _page(c, OTHER)
    made = _titles(letter)["Diabetes, from the clinic"]
    assert "You answered the same words on another paper: add it to my issues" in _text(page) and f'#issue-{made["issue_id"]}' in page
    _post(c, _url(ASTH), do="listed", issue_id=made["issue_id"])
    _write(letter, THIRD, ASTH)
    assert _states(letter, THIRD) == ["carried"]
    _post(c, _url(ASTH), do="open")
    assert _states(letter, THIRD) == ["waiting"]


def _doubt(fx, doc_id, row, kind="may_be_relatives"):
    staged = fx.data_root / "staging" / "pa" / f"{doc_id}.json"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_text(json.dumps({"status": "verified", "record": {"conditions": [row]}, "checks": [{"table": "conditions", "index": 0, "kind": kind}]}), encoding="utf-8")


def test_a_line_review_marked_always_waits(letter):
    """Marked as maybe a relative's: neither an answer on another letter nor an issue of that name settles it."""
    c = _client(letter)
    _add(c, DIAB)
    _add(c, ASTH, title="Asthma as a child", over="1")
    _pdf(letter, OTHER, "Mother: type 2 diabetes")
    for row in (DIAB, ASTH):
        _write(letter, OTHER, row, day="2026-03-20")
        assert _states(letter, OTHER) == [{"Type 2 diabetes": "same", "Asthma": "carried"}[row["label"]]]
        _doubt(letter, OTHER, row)
        assert _states(letter, OTHER) == ["waiting"] and "Marked on Review" in _page(c, OTHER)
    _write(letter, OTHER, DIAB, day="2026-03-20")
    _doubt(letter, OTHER, DIAB)
    page = _page(c, OTHER)
    assert "Your issues have this name already." in page and "?do=add" not in page and "?do=listed" in page  # it can't be added twice
    _post(c, _url(DIAB, OTHER), do="leave")
    assert _states(letter, OTHER) == ["leave"]


def test_an_identifier_typed_into_the_name_is_refused(letter, monkeypatch):
    from diagnoser.scrub import Scrubber

    monkeypatch.setattr(Scrubber, "survivors", lambda self, text, free_text=False: ["a name"] if "Quux" in text else [])
    r = _add(_client(letter), DIAB, title="Quux diabetes")
    assert r.status_code == 422 and "an identifier is in the title" in r.text and _titles(letter) == {}


# ---- the answers last ------------------------------------------------------------------------


def test_the_answers_follow_the_words_through_a_correction_and_a_drop(letter):
    c = _client(letter)
    _add(c, DIAB)
    _post(c, _url(ASTH), do="leave")
    review_save.reopen(letter.data_root, "pa", PAPER, "desktop")
    assert _states(letter) == ["add", "leave"]
    rec = _write(letter, PAPER, {"label": "Gout"}, ASTH, DIAB, revision=2, facility="Elsewhere")  # another order, one more line
    assert _states(letter) == ["waiting", "leave", "add"]
    ev = events.new(rowdrop.KIND, doc_id=PAPER, table="conditions", row=1, row_key=rowkey.keys(rec, "conditions")[1], status="dropped")
    events.append(letter.data_root, "pa", "desktop", ev)
    assert [x.label for x in _step(letter).paper.lines] == ["Gout", "Type 2 diabetes"]
    events.append(letter.data_root, "pa", "desktop", events.new(rowdrop.KIND, **{k: v for k, v in ev.items() if k not in ("id", "ts", "kind", "status")}, status="restored"))
    assert _states(letter) == ["waiting", "leave", "add"]
    _write(letter, PAPER, {**ASTH, "status": "active"}, revision=3)  # other words: asked again
    assert _states(letter) == ["waiting"]


def test_an_issue_added_from_words_that_were_corrected_is_pointed_out(letter):
    c = _client(letter)
    _add(c, DIAB)
    _write(letter, PAPER, {"label": "Type 2 diabetes ruled out in 2020"}, revision=2)
    page = _text(_page(c))
    assert "Check these on your list" in page and "it was corrected since" in page
    assert "Named on your paper" not in _text(c.get("/issues?profile=pa").text)  # the paper doesn't name it now
    made = _titles(letter)["Type 2 diabetes"]
    issues.act(letter.data_root, "pa", {"action": "close", "issue_id": made["issue_id"]}, "desktop")
    assert "Check these on your list" not in _page(c)


@pytest.mark.parametrize("corrected", [{"label": "Type II diabetes"}, {**DIAB, "status": "active"}])
def test_saying_that_the_corrected_words_are_that_issue_ends_the_reminder(letter, corrected):
    """The second keeps the issue's own name, and is asked about all the same: it could read "ruled out" now."""
    c = _client(letter)
    _add(c, DIAB)
    _write(letter, PAPER, corrected, revision=2)
    assert _states(letter) == ["waiting"] and "Check these on your list" in _page(c)
    _post(c, _url(corrected), do="listed", issue_id=_titles(letter)["Type 2 diabetes"]["issue_id"])
    assert "Check these on your list" not in _page(c) and _step(letter).paper.gone == [] and not _step(letter).paper.waiting
    assert "Named on your paper" in _text(c.get("/issues?profile=pa").text)


def test_an_answer_on_another_letter_doesnt_end_the_reminder_on_this_one(letter):
    """The person says on this paper that its new words are the issue added from it."""
    c = _client(letter)
    _add(c, DIAB)
    corrected = {"label": "Type II diabetes"}
    _write(letter, PAPER, corrected, revision=2)
    other = "e0000000000000d2"
    _write(letter, other, corrected)
    _post(c, _url(corrected, other), do="listed", issue_id=_titles(letter)["Type 2 diabetes"]["issue_id"])
    assert _states(letter, other) == ["listed"]
    assert _states(letter) == ["waiting"] and "Check these on your list" in _page(c) and _step(letter).paper.gone
    _post(c, _url(corrected), do="listed", issue_id=_titles(letter)["Type 2 diabetes"]["issue_id"])
    assert "Check these on your list" not in _page(c) and _step(letter).paper.gone == []


def test_a_paper_filed_under_the_other_person_waits_for_them_and_comes_back_answered(rfx):  # noqa: F811
    root, doc = rfx.data_root, _id(rfx, "letterhead")
    review_save.verify(root, "pa", doc, _form(review_screen.screen(root, "pa", doc)), "desktop")
    path = review_files.verified_path(root, "pa", doc)
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"conditions": [{"page": 1, **DIAB}, {"page": 1, **ASTH}]}), encoding="utf-8")
    paper_diagnoses.answer(root, "pa", "desktop", doc, _lid(DIAB), {"do": "add", "title": "Type 2 diabetes", "over": "0"})
    paper_diagnoses.answer(root, "pa", "desktop", doc, _lid(ASTH), {"do": "leave"})
    not_mine.take_out(root, "pa", doc, "desktop")
    assert paper_diagnoses.step(root, "pa", doc) is None and "Type 2 diabetes" in _titles(rfx)  # what they added themselves stays
    not_mine.put_back(root, "pa", doc, "desktop")
    assert _states(rfx, doc) == ["add", "leave"]
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    review_save.verify(root, "pb", doc, _form(review_screen.screen(root, "pb", doc)), "desktop")
    assert _states(rfx, doc, "pb") == ["waiting", "waiting"] and paper_diagnoses.step(root, "pa", doc) is None
    assert "Type 2 diabetes" not in _titles(rfx, "pb")
    not_mine.take_out(root, "pb", doc, "desktop", to="pa")
    review_save.verify(root, "pa", doc, _form(review_screen.screen(root, "pa", doc)), "desktop")
    assert _states(rfx, doc) == ["add", "leave"]


def test_a_doubted_diagnosis_keeps_its_mark_with_the_next_person(rfx):  # noqa: F811
    root, doc = rfx.data_root, _id(rfx, "letterhead")
    review_save.verify(root, "pa", doc, _form(review_screen.screen(root, "pa", doc)), "desktop")
    vp, sp = review_files.verified_path(root, "pa", doc), review_files.staging_path(root, "pa", doc)
    kept = json.loads(sp.read_text(encoding="utf-8"))
    kept["record"]["conditions"], kept["checks"] = [DIAB], [{"table": "conditions", "index": 0, "page": 1, "kind": "may_be_relatives"}]
    sp.write_text(json.dumps(kept), encoding="utf-8")
    vp.write_text(json.dumps(json.loads(vp.read_text(encoding="utf-8")) | {"conditions": [{"page": 1, **DIAB}]}), encoding="utf-8")
    said = [paper_diagnoses.here(review_words.CHECK_LABELS["may_be_relatives"])]
    assert paper_diagnoses.step(root, "pa", doc).paper.lines[0].marks == said
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    review_save.verify(root, "pb", doc, _form(review_screen.screen(root, "pb", doc)), "desktop")
    assert paper_diagnoses.step(root, "pb", doc).paper.lines[0].marks == said


def test_an_answer_is_the_persons_own(letter):
    _pdf(letter, OTHER, "Assessment: Type 2 diabetes")
    _write(letter, OTHER, DIAB, profile="pb")
    c = _client(letter)
    _add(c, DIAB)
    assert _states(letter, OTHER, "pb") == ["waiting"] and _titles(letter, "pb") == {}
    assert _post(c, _url(DIAB, PAPER, "pb"), do="leave").headers["location"] == "/issues?profile=pb&msg=dx_gone"


def test_an_event_file_that_cant_be_opened_holds_every_answer_back(letter, monkeypatch):
    real = events.read_counted
    monkeypatch.setattr(events, "read_counted", lambda *a, **k: (real(*a, **k)[0], 1))
    c = _client(letter)
    page = _page(c)
    assert "1 file of saved entries couldn't be opened" in page and "?do=add" not in page and 'value="leave"' not in page
    assert _post(c, _url(DIAB), do="leave").status_code == 422
    monkeypatch.setattr(events, "read_counted", real)
    assert _states(letter) == ["waiting", "waiting"]


# ---- the way there ---------------------------------------------------------------------------


def _verify(c, monkeypatch, doc_id=PAPER):
    monkeypatch.setattr(review_save, "verify", lambda *a, **k: {"revision": 1})
    monkeypatch.setattr(review_files, "check_page", lambda *a, **k: None)
    return _post(c, f"/review/pa/{doc_id}", action="verify").headers["location"]


def test_verify_leads_to_the_diagnoses_and_after_the_medicines_when_there_are_both(letter, monkeypatch):
    c = _client(letter)
    assert _verify(c, monkeypatch) == f"/review/pa/{PAPER}/diagnoses?msg=dx_verified"
    _write(letter, PAPER, DIAB, ASTH, med_mentions=[{"page": 1, "name_raw": "Lisinopril", "context": "med_list"}],
           lab_results=[{"page": 1, "analyte_raw": "Potassium", "value_raw": "6", "flag": "H"}])
    _build(letter)
    to = _verify(c, monkeypatch)
    assert to == f"/review/pa/{PAPER}/medicines?msg=paper_verified&marks=pa/{PAPER}"
    meds = html.unescape(c.get(to).text)
    assert "The lab marked 1 result on this paper as high or low." in meds
    assert re.search(rf'href="/review/pa/{PAPER}/diagnoses">Do this later<', meds)
    _post(c, f"/review/pa/{PAPER}/diagnoses", lines=" ".join((_lid(DIAB), _lid(ASTH))))
    assert f"/review/pa/{PAPER}/diagnoses" not in c.get(to).text  # settled: the next paper


def test_a_letter_that_names_none_or_only_known_ones_leads_on(letter, monkeypatch):
    c = _client(letter)
    _add(c, DIAB)
    _write(letter, PAPER, DIAB)
    assert _verify(c, monkeypatch) == "/review?msg=verified"
    _write(letter, PAPER)
    assert _verify(c, monkeypatch) == "/review?msg=verified"
    assert c.get(f"/review/pa/{PAPER}/diagnoses").headers["location"] == "/issues?profile=pa"


def test_home_and_issues_lead_there_calmly_and_back_to_a_settled_paper(letter):
    c = _client(letter)
    home_page = html.unescape(c.get("/?profile=pa").text)
    line = next(x for x in re.findall(r'<p class="dash-note[^"]*">.*?</p>', home_page, re.S) if "diagnoses you can compare" in x)
    assert 'class="dash-note info"' in line and "/issues?profile=pa#paper-diagnoses" in line
    page = html.unescape(c.get("/issues?profile=pa").text)
    assert "Diagnoses your papers name" in page and "2 to answer" in page
    for row in (DIAB, ASTH):
        _post(c, _url(row), do="leave")
    page = html.unescape(c.get("/issues?profile=pa").text)
    assert "Papers already settled" in page and f"/review/pa/{PAPER}/diagnoses" in page


def test_no_agent_command_shows_or_gives_an_answer(letter):
    """Of the answers `query` shows only that an event of the kind exists; the line and the choice stay with the page, and the CLI has no way to add."""
    from diagnoser import cli, query
    from diagnoser.scrub import Scrubber

    c = _client(letter)
    _add(c, DIAB)
    _post(c, _url(ASTH), do="leave")
    rebuild.run_rebuild(letter.ctx, letter.ctx.load())
    said = json.dumps([query.run_query(letter.ctx.cache_db, f"SELECT * FROM {t}", Scrubber([])) for t in query.READABLE])
    assert "Type 2 diabetes" in said and paper_diagnoses.ANSWERED in said
    assert _lid(DIAB) not in said and _lid(ASTH) not in said and "from_condition" not in said
    assert "paper_diagnoses" not in open(cli.__file__, encoding="utf-8").read()
