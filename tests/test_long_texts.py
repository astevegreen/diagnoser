"""Texts too long for one document, read as parts (text_parts.py, long_texts.py), on synthetic data only."""

import dataclasses
import datetime
import json
import os
import re

import pytest
from test_sending import POST, Home

from diagnoser import (
    brief, extract, inventory, long_texts, review_queue, review_save, review_screen, sending, setup_actions,
    setup_waiting, textdoc, transcribe,
)
from diagnoser.fixtures import OWNER
from diagnoser.text_parts import Known, digest, head_of, split

pytestmark = pytest.mark.asks_author

BIG = 300_000


def days(n, start=datetime.date(2025, 1, 1), lines=3, fmt="%Y-%m-%d"):
    """A diary: `n` dated entries of `lines` lines and a blank one."""
    out = []
    for i in range(n):
        out += [(start + datetime.timedelta(i)).strftime(fmt), *(f"made-up line {i}.{j}" for j in range(lines - 1)), ""]
    return out


def chat(n, start=0):
    out = []
    for i in range(start, start + n):
        out += ["You said:", f"question {i}", "", "ChatGPT said:", f"answer {i}", "", "## A heading in the answer", "- 2025-03-01 one", "more", ""]
    return out


def known(lines, spans):
    return [Known(digest(lines[a:b]), head_of(lines[a:b]), b - a, a + 1) for a, b in spans]


def whole(lines, spans, limit):
    assert [a for a, _ in spans] == [0, *(b for _, b in spans[:-1])] and spans[-1][1] == len(lines)
    assert all(0 < b - a <= limit for a, b in spans)
    return spans


# ---- where a text is cut -------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["%Y-%m-%d", "## %d %B %Y", "%d/%m/%Y", "%m/%d/%Y", "%A, %B %d, %Y"])
def test_a_diary_is_cut_at_a_new_month_and_never_inside_an_entry(fmt):
    text = days(200, fmt=fmt)
    spans = whole(text, split(text, 200, BIG), 200)
    first = [text[a] for a, _ in spans]
    assert all(line for line in first) and all(text.index(line) % 4 == 0 for line in first)
    months = {(datetime.date(2025, 1, 1) + datetime.timedelta(a // 4)).day for a, _ in spans[1:]}
    assert months == {1}


def test_a_date_that_could_be_read_two_ways_is_no_new_month():
    text = [line for n in range(1, 60) for line in (f"0{n % 9 + 1}/05/2025", "x", "y", "")]
    spans = whole(text, split(text, 50, BIG), 50)
    assert {a % 4 for a, _ in spans} == {0}


def test_a_turn_of_a_chat_is_kept_whole_whatever_stands_in_it():
    text = chat(60)
    for a, _ in whole(text, split(text, 100, BIG), 100):
        assert text[a] in ("You said:", "ChatGPT said:")


def test_a_turn_longer_than_a_part_is_cut_at_a_paragraph():
    text = ["You said:", "q", "", "ChatGPT said:", *(line for n in range(60) for line in ("words", "words", ""))]
    spans = whole(text, split(text, 50, BIG), 50)
    assert spans[0] == (0, 3) and all(text[a] == "words" and text[a - 1] == "" for a, _ in spans[2:])


def test_a_text_without_dates_is_cut_at_its_headings_and_one_without_either_at_a_paragraph():
    text = [line for n in range(20) for line in ("# Chapter", "a", "### Small", *["b"] * 10, "")]
    assert all(text[a] == "# Chapter" for a, _ in whole(text, split(text, 40, BIG), 40))
    text = [line for n in range(30) for line in (*["b"] * 7, "")]
    assert all(a % 8 == 0 for a, _ in whole(text, split(text, 50, BIG), 50))
    assert split(["b"] * 120, 50, BIG) == [(0, 50), (50, 100), (100, 120)]


def test_a_table_and_a_code_block_stay_whole_where_they_fit():
    table = ["| a | b |"] * 30
    text = ["words"] * 30 + table + ["words"] * 30
    assert split(text, 50, BIG)[0] == (0, 30)
    text = ["words"] * 30 + ["```", "", "# no heading", "", *["code"] * 20, "```"] + ["words"] * 30
    assert split(text, 50, BIG)[0] == (0, 30)
    whole(table * 5, split(table * 5, 50, BIG), 50)  # one that doesn't fit is cut all the same


def test_a_text_is_cut_by_its_size_too_and_a_line_over_it_can_not_be():
    text = ["é" * 100] * 50
    spans = split(text, 3000, 1000)
    assert all(len("\n".join(text[a:b]).encode()) < 1000 for a, b in spans) and spans[-1][1] == 50
    assert split(["x" * 2000], 3000, 1000) is None


def test_the_same_lines_give_the_same_parts_and_new_ones_at_the_end_change_only_the_last():
    for text, more in ((days(200), days(30, datetime.date(2025, 7, 20))), (chat(60), chat(10, 60)), (["b"] * 420, ["c"] * 9)):
        spans = split(text, 100, BIG)
        assert split(list(text), 100, BIG) == spans
        assert split(text + more, 100, BIG)[: len(spans) - 1] == spans[:-1]


def test_known_parts_are_found_again_wherever_they_stand():
    text = chat(60)
    spans = split(text, 100, BIG)
    old = known(text, spans)
    longer = ["Exported by a made-up app", "", *text, *chat(10, 60)]
    now = whole(longer, split(longer, 100, BIG, old), 100)
    assert [digest(longer[a:b]) in {k.sha256 for k in old} for a, b in now] == [False, *[True] * len(old), False]
    changed = [*text]
    changed[spans[2][0] + 1] = "question edited"
    now = whole(changed, split(changed, 100, BIG, old), 100)
    assert now == spans  # the edited part alone is another document
    assert sum(digest(changed[a:b]) not in {k.sha256 for k in old} for a, b in now) == 1


def test_a_known_part_whose_last_turn_went_on_is_cut_again():
    text = chat(20)
    spans = split(text, 100, BIG)
    longer = [*text, "the answer went on", "", *chat(10, 20)]
    now = whole(longer, split(longer, 100, BIG, known(text, spans)), 100)
    assert now[0] == spans[0] and now[1] != spans[1] and all(longer[a] in ("You said:", "ChatGPT said:") for a, _ in now)


# ---- the scan ------------------------------------------------------------------------


@pytest.fixture
def home(fx, monkeypatch):
    monkeypatch.setattr(textdoc, "MAX_LINES", 100)
    return Home(fx)


def save(home, lines, name="chat.md", scan=True):
    path = home.path.parent / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return rescan(home) if scan else None


def rescan(home):
    rep = inventory.scan(home.fx.cfg)
    inventory.write(home.fx.cfg, rep.inventory)
    return rep


def parts(home, name="chat.md", missing=False):
    inv = inventory.Inventory.load(home.root / "private" / "inventory.json")
    found = [e for e in inv.entries.values() if e.part and e.path.endswith(name) and e.missing == missing]
    return sorted(found, key=lambda e: e.part.n)


def test_a_long_text_becomes_documents_that_say_where_they_are_from(home):
    text, before = chat(35), rescan(home).duplicates
    rep = save(home, text)
    got = parts(home)
    assert [(e.part.n, e.part.total) for e in got] == [(1, 4), (2, 4), (3, 4), (4, 4)]
    path = home.path.parent / "chat.md"
    joined = []
    for e in got:
        lines = textdoc.read_entry(path, e).lines
        assert len(lines) == e.lines == e.part.line_end - e.part.line + 1 and lines == text[e.part.line - 1:e.part.line_end]
        assert e.doc_id == e.sha256[:16] and e.file_sha256 == inventory.sha256_file(path) and e.name == f"chat.md (part {e.part.n} of 4)"
        joined += lines
    assert joined == text
    assert inventory.sha256_file(path)[:16] not in rep.inventory.entries and len(rep.inventory.long_texts) == 1
    assert (rep.long_texts, rep.new_parts, rep.kept_parts, rep.duplicates) == (1, 4, 0, before)
    assert "1 text(s) too long for one document were split into parts: 4 new." in "\n".join(inventory.summary_lines(rep))


def test_a_text_within_the_limits_is_one_document_as_ever(home):
    save(home, chat(10))
    path = home.path.parent / "chat.md"
    e = home.entry(inventory.sha256_file(path)[:16])
    assert e.part is None and e.lines == 100 and not parts(home)
    raw = json.loads((home.root / "private" / "inventory.json").read_text(encoding="utf-8"))
    assert "long_texts" not in raw and not any("part" in d or "parts" in d for d in raw["documents"].values())


def test_scanning_again_changes_nothing(home):
    save(home, chat(35))
    before = (home.root / "private" / "inventory.json").read_text(encoding="utf-8")
    rep = rescan(home)
    assert (home.root / "private" / "inventory.json").read_text(encoding="utf-8") == before
    assert (rep.new, rep.long_texts, rep.newly_missing) == (0, 0, 0)


def test_a_longer_copy_offers_only_what_is_new_and_keeps_what_was_said(home):
    save(home, chat(35))
    old = parts(home)
    ids = [e.doc_id for e in old]
    sending.set_authors(home.root, dict.fromkeys(ids, "ai"))
    for d in ids:
        home.allow(d, "ai")
    save(home, chat(60))
    now = parts(home)
    assert [e.doc_id for e in now][:3] == ids[:3] and {e.part.total for e in now} == {len(now)} and len(now) >= 6
    assert all(e.approved and e.author == "ai" for e in now[:3])
    fresh = [e for e in now if e.doc_id not in ids]
    assert fresh and all((e.author, e.sending, e.approved) == ("ai", None, None) for e in fresh)
    gone = [d for d in ids if d not in {e.doc_id for e in now}]
    inv = inventory.Inventory.load(home.root / "private" / "inventory.json")
    assert not any(d in inv.entries for d in gone)  # never read, and its lines are in a part now


def test_a_copy_under_another_name_and_a_second_copy_share_the_parts(home):
    save(home, chat(35))
    ids = [e.doc_id for e in parts(home)]
    save(home, chat(35), name="same.md")
    assert len(inventory.Inventory.load(home.root / "private" / "inventory.json").long_texts) == 1 and [e.doc_id for e in parts(home)] == ids
    (home.path.parent / "same.md").unlink()
    save(home, chat(60), name="later.md")
    inv = inventory.Inventory.load(home.root / "private" / "inventory.json")
    assert len(inv.long_texts) == 2
    both = [e for e in inv.entries.values() if e.part]
    assert len({e.doc_id for e in both}) == len(both) and set(ids) <= {e.doc_id for e in both}
    (home.path.parent / "chat.md").unlink()  # the shorter export is deleted: the shared parts stand in the other
    rescan(home)
    assert set(ids[:3]) <= {e.doc_id for e in parts(home, "later.md")}


def test_a_part_already_read_stays_and_the_one_in_its_place_says_so(home):
    text = chat(35)
    save(home, text)
    old = parts(home)
    sending.set_authors(home.root, dict.fromkeys([e.doc_id for e in old], "provider"))
    assert home.run(old[1].doc_id).staged == 1
    review_save.verify(home.root, "pa", old[1].doc_id, {"doc_type": "other", "authored_by": "provider"}, "desktop")
    text[old[1].part.line] = "question edited"
    save(home, text)
    now = parts(home)
    assert [e.doc_id == o.doc_id for e, o in zip(now, old, strict=False)] == [True, False, True, True]
    assert now[1].new_copy_of == old[1].doc_id and now[1].author is None  # a clinic's word isn't carried to new lines
    assert [e.doc_id for e in parts(home, missing=True)] == [old[1].doc_id]


def test_a_text_that_cannot_be_split_is_left_out_with_a_reason(home, monkeypatch):
    monkeypatch.setattr(textdoc, "MAX_BYTES", 1000)
    save(home, ["x" * 5000])
    e = home.entry(inventory.sha256_file(home.path.parent / "chat.md")[:16])
    assert e.problem == "too large" and not parts(home)


def test_a_long_web_page_is_split_too(home):
    path = home.path.parent / "chat.html"
    path.write_text("".join(f"<h2>Part {n}</h2>" + "<p>x</p>" * 30 for n in range(10)), encoding="utf-8")
    rescan(home)
    got = parts(home, "chat.html")
    assert [textdoc.read_entry(path, e).lines[0] for e in got] == ["Part 0", "Part 3", "Part 6", "Part 9"]  # at its own headings


def test_a_long_word_file_is_split_at_its_headings(home):
    from test_doclines import NS, docx, p, rel

    head = '<w:p><w:pPr><w:pStyle w:val="Titel"/></w:pPr><w:r><w:t>Chapter</w:t></w:r></w:p>'
    styles = f'<w:styles {NS}><w:style w:styleId="Titel"><w:pPr><w:outlineLvl w:val="0"/></w:pPr></w:style></w:styles>'
    path = docx(home.path.parent / "diary.docx", "".join(head + p(f"words {n}") * 30 for n in range(10)), parts={"word/styles.xml": styles}, rels=rel("s", "styles", "styles.xml"))
    rescan(home)
    assert [textdoc.read_entry(path, e).lines[0] for e in parts(home, "diary.docx")] == ["Chapter"] * 4


def test_a_part_is_refused_once_its_file_changed(home):
    save(home, chat(35))
    first = parts(home)[0].doc_id
    sending.set_authors(home.root, {first: "provider"})
    save(home, chat(36), scan=False)
    assert home.run(first).skipped == {"file changed since the inventory; run the inventory again": 1} and home.fake.calls == []
    assert review_screen.source_document(home.fx.cfg, first)[0] is None


# ---- each part passes every gate -------------------------------------------------------


def test_each_part_needs_an_author_a_look_and_its_own_approval(home):
    save(home, chat(35))
    ids = [e.doc_id for e in parts(home)]
    assert home.run(*ids).skipped == {sending.NO_AUTHOR: 4}
    sending.set_authors(home.root, dict.fromkeys(ids, "ai"))
    assert home.run(*ids).skipped == {sending.NOT_APPROVED: 4} and home.fake.calls == []
    out = home.allow(ids[1], "ai")
    assert extract.dry_run(home.fx.cfg, transcribe.DEFAULT_MODEL, ids).pages == 1
    rep = home.run(*ids)
    assert rep.staged == 1 and rep.skipped == {sending.NOT_APPROVED: 3}
    (request,) = home.fake.calls
    assert request.text == textdoc.numbered(list(out.lines)) and request.text.lstrip().startswith("1")
    m = review_screen.screen(home.root, "pa", ids[1], cfg=home.fx.cfg)
    e = home.entry(ids[1])
    assert m["text_lines"] == chat(35)[e.part.line - 1:e.part.line_end]
    page = home.client().get(f"/review/pa/{ids[1]}").text
    assert f"Part 2 of 4 of <span class=\"path\">chat.md</span>: its lines {e.part.line} to {e.part.line_end}" in page
    assert brief._source_lines(home.fx.cfg, inventory.Inventory.load(home.root / "private" / "inventory.json"), ids[1]) == m["text_lines"]


@pytest.mark.parametrize("author", ["ai", "provider"])
def test_a_listed_name_over_a_cut_is_masked_on_both_sides(home, author):
    first, last = OWNER.split()[0], OWNER.split()[-1]
    assert OWNER == f"{first} {last}"
    text = ["plain words"] * 99 + [f"written by {first}", f"{last} on a made-up day"] + ["plain words"] * 60
    save(home, text)
    a, b = parts(home)
    assert a.part.line_end == 100
    sending.set_authors(home.root, dict.fromkeys((a.doc_id, b.doc_id), author))
    if author == "ai":
        home.allow(a.doc_id, author), home.allow(b.doc_id, author)
    assert home.run(a.doc_id, b.doc_id).staged == 2
    sent = [r.text for r in home.fake.calls]
    assert len(sent) == 2 and not any(first in s or last in s for s in sent)
    for d in (a.doc_id, b.doc_id):
        (home.root / "staging" / "pa" / f"{d}.json").unlink()
    assert home.run(a.doc_id, b.doc_id, text_as_note=True).staged == 2
    kept = json.dumps([home.staged(d)["record"] for d in (a.doc_id, b.doc_id)])
    assert first not in kept and last not in kept


def test_parts_of_one_text_are_not_called_copies_of_each_other(home):
    save(home, chat(35))
    ids = [e.doc_id for e in parts(home)]
    sending.set_authors(home.root, dict.fromkeys(ids, "provider"))
    assert home.run(*ids).staged == 4
    items = [i for i in review_queue.queue_items(home.root) if i["doc_id"] in ids]
    assert len(items) == 4 and not any(v for i in items for k, v in i.items() if "dup" in k)
    assert {i["filename"] for i in items} == {f"chat.md (part {n} of 4)" for n in range(1, 5)}


# ---- one answer for a file --------------------------------------------------------------


def test_the_page_asks_once_who_wrote_a_long_text(home):
    save(home, chat(35))
    ids = [e.doc_id for e in parts(home)]
    c = home.client()
    page = c.get("/setup/run/extract").text
    asked = [d for d in ids if f'name="author-{d}"' in page]
    assert asked == ids[:1] and "a long text, 4 part(s)" in page
    c.post("/setup/run/extract/authors", data={f"author-{ids[0]}": "ai"}, headers=POST)
    assert {home.entry(d).author for d in ids} == {"ai"} and home.entry().author is None


def marks(page):
    return dict(re.findall(r'name="(mark-\w+)" value="(\w+)"', page))


def test_a_files_parts_are_looked_through_and_allowed_together(home, monkeypatch):
    monkeypatch.setattr(long_texts, "SHOWN_TOGETHER", 3)
    save(home, chat(35))
    ids = [e.doc_id for e in parts(home)]
    sending.set_authors(home.root, dict.fromkeys(ids, "ai"))
    c = home.client()
    url = f"/setup/run/extract/check/{ids[0]}/all"
    assert f'href="{url}"' in c.get("/setup/run/extract").text
    page = c.get(url).text
    shown = marks(page)
    assert list(shown) == [f"mark-{d}" for d in ids[:3]] and "question 0" in page and "question 34" not in page
    assert "Part 2 of 4" in page and extract.estimate(3) in page
    # The answers that need no reading are at the top too, for the same form; Allow sending is only after the text.
    top = page[:page.index('id="sending-heading"')]
    assert 'form="parts-choice" name="choice" value="note"' in top and 'form="parts-choice" name="choice" value="leave"' in top
    assert 'value="send"' not in top and 'id="parts-choice"' in page
    r = c.post(url, data=shown | {"choice": "send"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"].startswith(url)
    assert [home.entry(d).approved for d in ids] == [*shown.values(), None]
    page = c.get(url).text
    assert list(marks(page)) == [f"mark-{ids[3]}"] and "question 34" in page
    r = c.post(url, data=marks(page) | {"choice": "send"}, headers=POST)
    assert r.headers["location"] == "/setup/run/extract?msg=sending_send&parts=1&left=0"
    assert "You have answered for every part" in c.get(url).text
    assert home.run(*ids).staged == 4 and len(home.fake.calls) == 4


def test_the_answer_says_how_many_parts_it_was_for_and_how_many_are_left(home, monkeypatch):
    monkeypatch.setattr(long_texts, "SHOWN_TOGETHER", 3)
    save(home, chat(35))
    ids = [e.doc_id for e in parts(home)]
    sending.set_authors(home.root, dict.fromkeys(ids, "ai"))
    c = home.client()
    url = f"/setup/run/extract/check/{ids[0]}/all"

    def answer(url, choice):
        page = c.get(url).text
        shown = marks(page) or {"mark": re.search(r'name="mark" value="(\w+)"', page).group(1)}
        return c.get(c.post(url, data=shown | {"choice": choice}, headers=POST).headers["location"]).text

    page = answer(url, "send")
    assert "Saved for 3 part(s) of that text. They are sent as you saw them, the next time you read papers. 1 part(s) are still to look at." in page
    assert "That file is sent" not in page
    page = answer(url[:-4], "send")  # one part on its own page, allowed already
    assert "Saved for 1 part(s) of that text. It is sent as you saw it, the next time you read papers. 1 part(s) are still to look at." in page
    page = answer(url, "leave")
    assert "Saved for 1 part(s) of that text. It is left out, and nothing reads it. No part of it is left to look at." in page
    assert "What to do" not in page  # back on the New papers page
    assert c.get("/setup/run/extract?msg=sending_send&parts=x&left=<b>").status_code == 200


def test_the_parts_page_is_about_the_text_that_was_opened(home):
    save(home, chat(36)[:355])
    old = [e.doc_id for e in parts(home)]
    sending.set_authors(home.root, dict.fromkeys(old, "ai"))
    home.allow(old[0], "ai")
    assert home.run(old[0]).staged == 1
    (home.root / "staging" / "pa" / f"{old[0]}.json").rename(home.root / "verified" / "pa" / f"{old[0]}.json")
    for d in old[1:3]:
        home.allow(d, "ai")
    save(home, ["Exported by a made-up app", "", *chat(60)], name="later.md")
    inv = inventory.Inventory.load(home.root / "private" / "inventory.json")
    fresh = [e for e in parts(home, "later.md") if e.doc_id not in old]
    whole = inv.whole_of(fresh[0].doc_id)
    total, listed = len(whole.parts), len(whole.parts) - 1
    c = home.client()
    page = c.get(f"/setup/run/extract/check/{fresh[0].doc_id}/all").text
    assert '<span class="path">later.md</span>' in page and "chat.md" not in page
    assert f"It has {total} part(s): 1 you have checked on Review, and {listed} listed here." in re.sub(r"\s+", " ", page)
    assert "2 of those listed are also in another copy of this text" in page
    assert f"<strong>{listed - 2}</strong> of the {listed} part(s) listed here wait for you" in page
    numbers = [(int(n), int(a.replace(",", ""))) for n, a in re.findall(r">Part (\d+)</a>, lines ([\d,]+) to", page)]
    assert numbers == [(n, a) for n, (d, a, _) in enumerate(whole.parts, 1) if d != old[0]]
    assert set(re.findall(r"Part \d+ of (\d+)", page)) == {str(total)}


def test_the_scan_says_that_a_long_text_was_split(home):
    state = type("S", (), {"ctx": home.fx.ctx})()
    def files(text):
        return int(re.match(r"Scanned (\d+) file", text).group(1))
    before = setup_actions.run_inventory_action(state, home.fx.cfg)
    assert "split" not in before
    save(home, chat(35), scan=False)
    text = setup_actions.run_inventory_action(state, home.fx.cfg)
    assert files(text) == files(before) + 1 and "(1 new, 0 missing)" in text
    assert "1 text(s) too long to read in one go were split into 4 part(s): 4 new." in text
    save(home, chat(60), scan=False)
    text = setup_actions.run_inventory_action(state, home.fx.cfg)
    split_into, new, kept = map(int, re.search(r"split into (\d+) part\(s\): (\d+) new and (\d+) already known", text).groups())
    assert split_into == new + kept and new and kept >= 3 and files(text) == files(before) + 1
    save(home, ["\ufeff" + chat(60)[0], *chat(60)[1:]], name="same.md", scan=False)  # another file with the very same parts
    text = setup_actions.run_inventory_action(state, home.fx.cfg)
    assert "(1 new, 0 missing)" in text and "0 new and" in text and files(text) == files(before) + 2
    assert re.search(rf"(Scanned|Found) {files(text)} file\(s\)(?! \()", home.client().get("/setup").text)


# ---- masking each part again on every page ------------------------------------------------


@pytest.fixture
def masked(monkeypatch):
    """How many texts were masked."""
    calls, real = [], textdoc.masked_entry
    monkeypatch.setattr(textdoc, "masked_entry", lambda path, entry, masker: calls.append(entry.doc_id) or real(path, entry, masker))
    monkeypatch.setattr(sending, "_marks", {})
    return calls


def allowed(home, n=35):
    save(home, ["Zanthorpe asked:", *chat(n)[1:]])
    ids = [e.doc_id for e in parts(home)]
    sending.set_authors(home.root, dict.fromkeys(ids, "ai"))
    for d in ids:
        home.allow(d, "ai")
    return ids


def states(home):
    return {r["doc_id"]: r["state"] for r in setup_waiting.authors_model(home.fx.cfg)["personal"]}


def test_the_extract_page_masks_each_part_once(home, masked):
    ids = allowed(home)
    sending._marks.clear()
    masked.clear()
    c = home.client()
    assert "Sent the next time you read papers" in c.get("/setup/run/extract").text and sorted(masked) == sorted(ids)
    masked.clear()
    c.get("/setup/run/extract")
    c.get(f"/setup/run/extract/check/{ids[0]}")
    assert masked == ids[:1]  # the page that shows a part masks it then


def test_a_changed_list_file_part_or_author_is_noticed_at_once(home, masked):
    ids = allowed(home)
    assert set(states(home).values()) == {"send"}
    home.hide("Zanthorpe")
    assert [states(home)[d] for d in ids] == ["changed", "send", "send", "send"]
    path = home.root / "private" / "identities.json"
    path.write_text(path.read_text(encoding="utf-8").replace("Zanthorpe", "Zanthorpia"), encoding="utf-8")
    assert set(states(home).values()) == {"send"}

    entry, file, masker = home.entry(ids[1]), home.file(ids[1]), setup_waiting.personal_masker(home.root)
    def blocked(e):
        return sending.blocked(e, file, masker)
    assert blocked(entry) is None
    masked.clear()
    assert blocked(dataclasses.replace(entry, author="self")) == sending.CHANGED
    assert blocked(dataclasses.replace(entry, part=dataclasses.replace(entry.part, line=entry.part.line + 1))) == textdoc.FILE_CHANGED
    assert blocked(dataclasses.replace(entry, sha256="0" * 64)) == textdoc.FILE_CHANGED
    assert blocked(dataclasses.replace(entry, approved=None)) == sending.NOT_APPROVED
    assert blocked(dataclasses.replace(entry, approved="0" * 64)) == sending.CHANGED
    assert len(masked) == 3
    was, times = file.read_bytes(), file.stat()
    file.write_bytes(was.replace(b"question 34", b"question 43"))  # another part's line, the same size and time
    os.utime(file, ns=(times.st_atime_ns, times.st_mtime_ns))
    assert blocked(entry) == textdoc.FILE_CHANGED
    file.unlink()
    assert blocked(entry) is not None


def test_a_file_saved_while_it_is_masked_leaves_no_mark(home, masked, monkeypatch):
    ids = allowed(home)
    entry, file, masker = home.entry(ids[0]), home.file(ids[0]), setup_waiting.personal_masker(home.root)
    sending._marks.clear()
    real = textdoc.masked_entry

    def slow(*args):
        out = real(*args)
        file.write_bytes(file.read_bytes() + b"more\n")
        return out

    monkeypatch.setattr(textdoc, "masked_entry", slow)
    sending.outgoing(file, entry, masker)
    assert not sending._marks


def test_a_file_saved_while_it_is_read_is_refused_and_its_lines_arent_kept(home, monkeypatch):
    ids = allowed(home)
    entry, file, masker = home.entry(ids[0]), home.file(ids[0]), setup_waiting.personal_masker(home.root)
    real = textdoc.read_document

    def slow(path, *args, **kw):
        path.write_bytes(path.read_bytes().replace(b"question 34", b"question 43"))  # not a line of this part
        return real(path, *args, **kw)

    monkeypatch.setattr(textdoc, "_last_whole", None)
    monkeypatch.setattr(textdoc, "read_document", slow)
    with pytest.raises(sending.UserError, match="file changed"):
        sending.require(entry, file, masker)
    assert textdoc._last_whole is None


def test_what_is_sent_never_goes_by_a_kept_mark(home, masked):
    ids = allowed(home)
    entry, file, masker = home.entry(ids[0]), home.file(ids[0]), setup_waiting.personal_masker(home.root)
    for key in list(sending._marks):
        sending._marks[key] = entry.approved = "f" * 64  # a kept mark that says yes to anything
    assert sending.blocked(entry, file, masker) is None
    masked.clear()
    with pytest.raises(sending.UserError, match="changed since you approved it"):
        sending.require(entry, file, masker)
    assert masked == ids[:1]
    stored = home.root / "private" / "inventory.json"
    data = json.loads(stored.read_text(encoding="utf-8"))
    data["documents"][ids[0]]["approved"] = "f" * 64
    stored.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(sending.UserError, match="changed since you approved it"):
        sending.recheck(home.root, entry, file, sending.way(entry, "pa", masker.version))
    assert home.run(ids[0]).staged == 0 and home.fake.calls == []


def test_only_hashes_are_kept_of_what_was_masked(home, masked):
    home.hide("Quillonette Testperson")
    ids = allowed(home)
    assert len(sending._marks) == len(ids)
    kept = repr(sending._marks)
    assert not any(t in kept for t in ("question", "answer", "Quillonette", "chat.md", str(home.root)))
    assert all(re.fullmatch(r"[0-9a-f]{64}", m) for m in sending._marks.values())


def test_nothing_is_allowed_when_one_part_isnt_what_was_shown(home):
    save(home, chat(35))
    ids = [e.doc_id for e in parts(home)]
    sending.set_authors(home.root, dict.fromkeys(ids, "ai"))
    c = home.client()
    url = f"/setup/run/extract/check/{ids[0]}/all"
    shown = marks(c.get(url).text)
    home.hide("question 3")
    r = c.post(url, data=shown | {"choice": "send"}, headers=POST)
    assert r.status_code == 409 and "nothing was approved" in r.text
    assert c.post(url, data={"choice": "send"}, headers=POST).status_code == 409
    assert not any(home.entry(d).approved for d in ids)
    r = c.post(url, data=shown | {f"mark-{home.note}": "f" * 64, "choice": "send"}, headers=POST)
    assert r.status_code == 409 and not any(home.entry(d).approved for d in ids)


@pytest.mark.parametrize("choice, attr", [("note", "kept_as_note"), ("leave", "left_out")])
def test_a_note_or_leaving_out_goes_for_every_part_that_waits(home, monkeypatch, choice, attr):
    monkeypatch.setattr(long_texts, "SHOWN_TOGETHER", 1)
    save(home, chat(35))
    ids = [e.doc_id for e in parts(home)]
    sending.set_authors(home.root, dict.fromkeys(ids, "self"))
    home.allow(ids[0])
    c = home.client()
    c.post(f"/setup/run/extract/check/{ids[0]}/all", data={"choice": choice}, headers=POST)
    assert [getattr(home.entry(d), attr) for d in ids] == [False, True, True, True]
    assert home.entry(ids[0]).approved


def test_a_file_in_parts_waits_as_one_file(home):
    before = setup_waiting.waiting_for_owner(home.root, inventory.Inventory.load(home.root / "private" / "inventory.json"))
    rep = save(home, chat(35))
    assert setup_waiting.waiting_for_owner(home.root, rep.inventory) == before + 1


def test_a_shared_folders_long_text_is_asked_about_and_given_once(home):
    path = home.fx.cfg.raw_roots["hh1"] / "chat.md"
    path.write_text("\n".join(chat(35)), encoding="utf-8")
    inv = rescan(home).inventory
    ids = [e.doc_id for e in parts(home)]
    owners = inventory.root_owners(home.root)
    assert len(ids) == 4 and sum(e.part is not None for e in inventory.needs_profile(inv, owners)) == 1
    page = home.client().get("/inventory").text
    assert "a long text in 4 part(s)" in page and [d for d in ids if re.search(rf'<select name="[^"]*{d}', page)] == ids[:1]
    assert inventory.assign_profiles(home.root, {ids[0]: "pb"})
    assert {home.entry(d).profile for d in ids} == {"pb"}
    path.write_text("\n".join(chat(60)), encoding="utf-8")
    rescan(home)
    assert {e.profile for e in parts(home)} == {"pb"}  # the new parts are the same person's


def test_a_parts_date_is_its_own_and_not_the_files(home):
    save(home, days(80, lines=2), name="diary 2025-12-31.md")
    got = parts(home, "diary 2025-12-31.md")
    sending.set_authors(home.root, dict.fromkeys([e.doc_id for e in got], "provider"))
    assert home.run(got[1].doc_id, text_as_note=True).staged == 1
    assert home.staged(got[1].doc_id)["record"]["doc_date"] == textdoc.read_entry(home.path.parent / "diary 2025-12-31.md", got[1]).lines[0]


def test_parts_of_two_long_texts_are_never_mixed_up(home):
    save(home, chat(35))
    save(home, chat(35, 100), name="other.md")
    a, b = parts(home)[0], parts(home, "other.md")[0]
    folder = home.path.parent
    assert textdoc.read_entry(folder / "chat.md", a).lines[1] == "question 0"
    assert textdoc.read_entry(folder / "other.md", b).lines[1] == "question 100"
    assert textdoc.read_entry(folder / "chat.md", a).lines[1] == "question 0"


def test_a_code_block_that_never_ends_hides_nothing_after_it():
    text = [*chat(5), "You said:", "q", "", "ChatGPT said:", "```python", "x = 1", "", *chat(60)]
    assert all(text[a] in ("You said:", "ChatGPT said:") for a, _ in whole(text, split(text, 100, BIG), 100))


def test_a_later_export_beside_the_older_one_is_looked_through_together(home):
    save(home, chat(36)[:355])  # it ends inside an answer
    old = [e.doc_id for e in parts(home)]
    sending.set_authors(home.root, dict.fromkeys(old, "ai"))
    save(home, chat(60), name="later.md")
    fresh = [e for e in parts(home, "later.md") if e.doc_id not in old]
    assert fresh and fresh[0].new_copy_of == old[3]  # that answer went on
    c = home.client()
    url = f"/setup/run/extract/check/{fresh[0].doc_id}/all"
    assert "/all" in c.get("/setup/run/extract").text
    page = c.get(url).text
    shown = marks(page)
    ids = [*old[:3], *(e.doc_id for e in fresh)]
    assert list(shown) == [f"mark-{d}" for d in ids] and "question 0" in page and "question 59" in page
    assert c.post(url, data=shown | {"choice": "send"}, headers=POST).status_code == 303
    assert all(home.entry(d).approved for d in ids) and home.entry(old[3]).approved is None
    assert home.run(*ids).staged == len(ids)


def test_another_persons_copy_gives_neither_its_profile_nor_its_author(home):
    shared = home.fx.cfg.raw_roots["hh1"] / "chat.md"
    shared.write_text("\n".join(chat(35)), encoding="utf-8")
    rescan(home)
    ids = [e.doc_id for e in parts(home)]
    inventory.assign_profiles(home.root, {ids[0]: "pa"})
    sending.set_authors(home.root, dict.fromkeys(ids, "self"))
    (home.fx.cfg.raw_roots["pb1"] / "longer.md").write_text("\n".join(chat(60)), encoding="utf-8")
    rescan(home)
    fresh = [e for e in parts(home, "longer.md") if e.doc_id not in ids]
    assert fresh and all((e.profile, e.author) == (None, None) for e in fresh)


def test_a_long_text_trimmed_to_one_document_says_it_was_read(home):
    save(home, chat(35))
    first = parts(home)[0].doc_id
    sending.set_authors(home.root, {first: "provider"})
    assert home.run(first).staged == 1
    save(home, chat(9))
    assert home.entry(inventory.sha256_file(home.path.parent / "chat.md")[:16]).new_copy_of == first


def test_a_text_over_the_whole_limit_is_refused(home, monkeypatch):
    monkeypatch.setattr(textdoc, "MAX_WHOLE", 2000)
    save(home, chat(60))
    e = home.entry(inventory.sha256_file(home.path.parent / "chat.md")[:16])
    assert e.problem == "too large" and not parts(home)
