"""A paper the owner keeps on this computer (`Entry.kept_as_note`, `sending.keep_here`): whoever wrote it, no route sends it."""

import json
import re
from html import unescape

import pytest

from diagnoser import cli, extract, fixtures, inventory, keystore, sending, setup_page, textdoc, transcribe
from diagnoser.errors import UserError
from test_long_texts import chat, parts, rescan, save
from test_new_copy_warning import _resave
from test_second_reader import SECOND, _doc, _model, _read, _staging, lab  # noqa: F401  (a fixture)
from test_send_again import UNUSABLE
from test_sending import POST, Words, home, read_it  # noqa: F401  (a fixture)

pytestmark = pytest.mark.asks_author
WHO = [None, "provider", "self", "ai"]
PAGE = "/setup/run/extract"
LOST = "its results aren't read out into your lists and charts"


def keep(home, *docs, back=False):
    return sending.keep_here(home.root, docs, not back)


def _entries(raw) -> list[dict]:
    """Every entry in the saved file, wherever it stands in it."""
    if isinstance(raw, dict):
        return [raw] if "sending" in raw else [e for v in raw.values() for e in _entries(v)]
    return [e for v in raw for e in _entries(v)] if isinstance(raw, list) else []


def section(page: str, name: str) -> str:
    return (re.search(rf'<section id="{name}".*?</section>', page, re.DOTALL) or [""])[0]


@pytest.mark.parametrize("author", WHO)
@pytest.mark.parametrize("which", ["note", "digital"])
def test_a_kept_paper_is_read_here_whoever_wrote_it(home, author, which):
    doc_id = home.note if which == "note" else home.key(which)
    if author:
        sending.set_authors(home.root, {doc_id: author})
    assert keep(home, doc_id) == 1 and keep(home, doc_id) == 0
    ids, _ = setup_page.select_extract_candidates(home.fx.cfg, batch_limit=10)
    seen = setup_page.preview_extract(home.fx.cfg)
    plan = extract.dry_run(home.fx.cfg, transcribe.DEFAULT_MODEL, [doc_id])
    assert ids == [doc_id] and (seen.kept_notes, seen.uses_gemini_count, seen.pages, plan.pages) == (1, 0, 0, 0)
    assert home.run(doc_id).staged == 1 and home.fake.calls == []
    record = home.staged(doc_id)["record"]
    assert record["notes"] and "lab_results" not in record


@pytest.mark.parametrize("author", WHO)
def test_a_run_over_everything_reads_a_kept_paper_here(home, author):
    kept, sent = home.key("digital"), home.key("letterhead")
    sending.set_authors(home.root, {sent: "provider"} | ({kept: author} if author else {}))
    keep(home, kept)
    extract.run_extract(home.fx.cfg, home.fake, None, engine=fixtures._NoWordsEngine())
    assert {r.sha256[:16] for r in home.fake.calls} == {sent}
    assert home.staged(kept)["record"]["notes"]


@pytest.mark.parametrize("argv", [("--doc",), ("--all",)])
def test_the_command_line_sends_no_kept_paper(home, run, monkeypatch, argv):
    doc_id = home.key("digital")
    sending.set_authors(home.root, {doc_id: "provider"})
    keep(home, doc_id)
    monkeypatch.setattr(cli, "make_transcriber", lambda: home.fake)
    monkeypatch.setattr(extract, "make_engine", fixtures._NoWordsEngine)
    code, out, err = run(home.fx.ctx, "extract", *(("--all",) if argv == ("--all",) else (doc_id,)))
    assert home.fake.calls == [] and home.staged(doc_id)["record"]["notes"], (code, out, err)


@pytest.mark.parametrize("before", WHO)
@pytest.mark.parametrize("after", ["provider", "self", "ai"])
def test_a_new_author_never_lifts_it(home, before, after):
    doc_id = home.key("digital")
    if before:
        sending.set_authors(home.root, {doc_id: before})
    keep(home, doc_id)
    sending.set_authors(home.root, {doc_id: after})
    e = home.entry(doc_id)
    assert (e.author, e.kept_as_note) == (after, True) and not extract.uses_gemini(e, False)
    home.run(doc_id)
    assert home.fake.calls == []


def test_a_folders_author_and_a_scan_never_lift_it(home):
    doc_id = home.note
    keep(home, doc_id)
    e = home.entry()
    sending.set_folder_author(home.root, e.root, inventory.folder_of(e.path), "provider")
    assert (home.entry().author, home.entry().kept_as_note) == ("provider", True)
    rescan(home)
    assert (home.entry().author, home.entry().kept_as_note) == ("provider", True)
    home.run()
    assert home.fake.calls == []


def test_an_older_version_sees_a_kept_clinics_paper_as_one_nobody_said_who_wrote(home):
    sending.set_authors(home.root, {home.note: "provider"})
    keep(home, home.note)
    raw = json.loads((home.root / "private" / "inventory.json").read_text(encoding="utf-8"))
    (saved,) = [e for e in _entries(raw) if e.get("sending") == inventory.KEEP_NOTE]
    assert not saved.get("author") and home.entry().author == "provider"


def test_taking_it_back_lets_it_go_again_by_the_rules_of_its_author(home):
    paper = home.key("digital")
    sending.set_authors(home.root, {paper: "provider", home.note: "self"})
    keep(home, paper, home.note)
    assert keep(home, paper, home.note, back=True) == 2 and keep(home, paper, back=True) == 0
    rep = home.run(paper, home.note)
    assert rep.staged == 1 and rep.skipped == {sending.NOT_APPROVED: 1}  # the owner's own is looked at first
    assert [r.sha256[:16] for r in home.fake.calls] == [paper]


def test_a_paper_left_out_or_read_already_isnt_changed(home):
    sending.set_authors(home.root, {home.note: "self", home.key("digital"): "provider"})
    sending.decide(home.root, home.note, inventory.LEAVE_OUT)
    home.run(home.key("digital"))
    assert keep(home, home.note, home.key("digital")) == 0 and home.entry().left_out


@pytest.mark.parametrize("author", WHO)
def test_each_gate_refuses_a_kept_paper_by_itself(home, author):
    """Whatever a caller forgot to ask: the gate before a document is read for sending, and the one before each request."""
    if author:
        sending.set_authors(home.root, {home.note: author})
    keep(home, home.note)
    e, masker = home.entry(), setup_page.personal_masker(home.root)
    with pytest.raises(UserError, match=re.escape(sending.KEPT_HERE)):
        sending.require(e, home.path, masker)
    listed = textdoc.Masker.from_identities(home.root / "private" / "identities.json", personal=e.author in inventory.PERSONAL)
    with pytest.raises(UserError, match=re.escape(sending.KEPT_HERE)):
        sending.recheck(home.root, e, home.path, sending.way(e, "pa", listed.version))


# ---- a run already under way ------------------------------------------------------------------------------------


@pytest.mark.parametrize("which", ["note", "digital"])
@pytest.mark.parametrize("when", ["before it is read", "right before it goes"])
def test_a_paper_kept_during_a_run_isnt_sent(home, monkeypatch, which, when):
    doc_id = home.note if which == "note" else home.key(which)
    sending.set_authors(home.root, {doc_id: "provider"})
    if when == "before it is read":
        refresh = extract.Batch.refresh
        monkeypatch.setattr(extract.Batch, "refresh", lambda self, d: (keep(home, doc_id), refresh(self, d))[1])
    else:
        home.fake.prepare = lambda: keep(home, doc_id)
    rep = home.run(doc_id)
    assert home.fake.calls == [] and home.entry(doc_id).kept_as_note
    if when == "right before it goes":
        assert rep.staged == 0 and any(sending.KEPT_HERE in s for s in (*rep.skipped, *rep.problems)), rep


def test_a_paper_kept_after_the_first_look_isnt_sent_for_the_second(home):
    doc_id = home.key("scan")
    sending.set_authors(home.root, {doc_id: "provider"})
    answer = home.fake.transcribe
    home.fake.transcribe = lambda request: (answer(request), keep(home, doc_id))[0]
    home.run(doc_id)
    assert len(home.fake.calls) == 1


def test_a_paper_kept_after_the_first_model_isnt_sent_to_the_second(lab):  # noqa: F811
    sending.set_authors(lab.data_root, {_doc(lab): "provider"})
    first, second = _model(lab), _model(lab, model=SECOND)
    answer = first.transcribe
    first.transcribe = lambda request: (answer(request), sending.keep_here(lab.data_root, [_doc(lab)], True))[0]
    _read(lab, second, first=first)
    assert len(first.calls) == 1 and second.calls == []


def test_neither_model_gets_a_kept_paper_and_no_estimate_counts_it(lab):  # noqa: F811
    sending.keep_here(lab.data_root, [_doc(lab)], True)
    plan = extract.dry_run(lab.cfg, transcribe.DEFAULT_MODEL, [_doc(lab)])
    assert (plan.pages, plan.second_pages) == (0, 0)
    first, second = _model(lab), _model(lab, model=SECOND)
    _read(lab, second, first=first)
    assert first.calls == second.calls == [] and _staging(lab)["record"]["notes"]


def test_a_paper_whose_answer_couldnt_be_used_isnt_sent_again_once_kept(home, monkeypatch):
    doc_id = home.key("digital")
    sending.set_authors(home.root, {doc_id: "provider"})
    monkeypatch.setattr(cli, "make_transcriber", lambda: home.fake)
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: True)
    sha = home.entry(doc_id).sha256
    home.fake = transcribe.FakeTranscriber({sha: UNUSABLE}, model=transcribe.DEFAULT_MODEL)
    home.run(doc_id)
    c = home.client()
    form = section(c.get(PAGE).text, "send-again")
    assert "Keep on this computer" in form
    hidden = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', form.split(f'action="{PAGE}" ')[1]))
    r = c.post(f"{PAGE}/keep", data={"doc_id": doc_id, "choice": "keep"}, headers=POST)
    assert r.headers["location"] == f"{PAGE}?msg=paper_kept"
    page = c.get(PAGE).text
    assert not section(page, "send-again")
    c.post(PAGE, data=hidden, headers=POST)  # a page opened before it was kept
    home.run(doc_id)
    assert len(home.fake.calls) == 1


# ---- long texts and new copies ------------------------------------------------------------------------------------


@pytest.fixture
def long(home, monkeypatch):  # noqa: F811
    monkeypatch.setattr(textdoc, "MAX_LINES", 100)
    return home


@pytest.mark.parametrize("author", [None, "provider", "ai"])
def test_a_long_text_is_kept_whole_and_so_are_the_parts_it_gets_later(long, author):
    save(long, chat(35))
    ids = [e.doc_id for e in parts(long)]
    if author:
        sending.set_authors(long.root, dict.fromkeys(ids, author))
    assert keep(long, ids[1]) == len(ids)
    save(long, chat(60))
    now = parts(long)
    assert len(now) > len(ids) and all(e.kept_as_note for e in now)
    sending.set_authors(long.root, dict.fromkeys([e.doc_id for e in now], "provider"))
    long.run(*[e.doc_id for e in now])
    assert long.fake.calls == []


def test_a_new_copy_of_a_kept_paper_is_kept(home):
    doc_id = home.key("digital")
    sending.set_authors(home.root, {doc_id: "provider"})
    keep(home, doc_id)
    home.run(doc_id)
    _resave(home.fx, "digital")
    rescan(home)
    (new,) = [e for e in inventory.Inventory.load(home.root / "private" / "inventory.json").entries.values() if e.new_copy_of == doc_id]
    assert new.kept_as_note


def test_the_next_file_in_a_place_kept_apart_is_kept_too(home):
    """A monthly export: the owner said that each is a paper of its own, and keeps this one here."""
    first = home.key("digital")
    _resave(home.fx, "digital")
    rescan(home)
    (second,) = [e.doc_id for e in inventory.Inventory.load(home.root / "private" / "inventory.json").entries.values() if e.new_copy_of == first]
    assert inventory.set_kept_apart(home.root, second, True) and keep(home, second) == 1
    _resave(home.fx, "digital")
    now = inventory.scan(home.fx.cfg).inventory.entries.values()  # the scan by itself, before `write` looks again
    (third,) = [e for e in now if e.kept_apart and e.doc_id != second]
    assert third.kept_as_note


def kept_while_it_scans(home, monkeypatch, *docs):
    """`rescan`, with the papers kept on the page after the scan read the inventory and before it saves."""
    write = inventory.write
    monkeypatch.setattr(inventory, "write", lambda cfg, inv: (keep(home, *docs), write(cfg, inv))[1])
    rescan(home)


def test_a_new_copy_found_while_its_paper_is_being_kept_is_kept(home, monkeypatch):
    doc_id = home.key("digital")
    sending.set_authors(home.root, {doc_id: "provider"})
    _resave(home.fx, "digital")
    kept_while_it_scans(home, monkeypatch, doc_id)
    (new,) = [e for e in inventory.Inventory.load(home.root / "private" / "inventory.json").entries.values() if e.new_copy_of == doc_id]
    assert new.kept_as_note


def test_a_third_file_in_a_place_is_kept_as_the_second_was(home, monkeypatch):
    first = home.key("letterhead")
    _resave(home.fx, "letterhead")
    while home.key("letterhead") < first:  # the third is called a copy of the lowest id, so not of the one that is kept
        _resave(home.fx, "letterhead")
    second = home.key("letterhead")
    rescan(home)
    _resave(home.fx, "letterhead")
    kept_while_it_scans(home, monkeypatch, second)
    third = home.entry(home.key("letterhead"))
    assert third.new_copy_of == first and third.kept_as_note


def test_a_long_text_cut_short_while_it_is_being_kept_is_kept(long, monkeypatch):
    save(long, chat(35))
    ids = [e.doc_id for e in parts(long)]
    sending.set_authors(long.root, dict.fromkeys(ids, "provider"))
    save(long, chat(4, start=90), scan=False)
    kept_while_it_scans(long, monkeypatch, *ids)
    now = inventory.Inventory.load(long.root / "private" / "inventory.json").entries.values()
    (short,) = [e for e in now if e.path.endswith("chat.md") and not e.missing]
    assert short.part is None and short.kept_as_note


@pytest.mark.parametrize("was", [35, 5])  # in parts already, or one document until now
def test_the_parts_a_text_gets_while_it_is_being_kept_are_kept(long, monkeypatch, was):
    save(long, chat(was))
    now = inventory.Inventory.load(long.root / "private" / "inventory.json").entries.values()
    ids = [e.doc_id for e in now if not e.missing and e.path.endswith("chat.md")]
    sending.set_authors(long.root, dict.fromkeys(ids, "provider"))
    e = long.entry(ids[0])
    sending.set_folder_author(long.root, e.root, inventory.folder_of(e.path), "provider")
    save(long, chat(60), scan=False)
    kept_while_it_scans(long, monkeypatch, *ids)
    later = parts(long)
    assert len(later) > len(ids) and all(p.kept_as_note for p in later)


# ---- the pages ----------------------------------------------------------------------------------------------------


def test_new_papers_keeps_a_paper_here_and_takes_it_back(home):
    doc_id, c = home.key("digital"), home.client()
    sending.set_authors(home.root, {doc_id: "provider"})
    page = unescape(c.get(PAGE).text)
    assert "Keep on this computer" in page and LOST in page and not section(page, "kept-here") and 'href="/sent"' in page
    r = c.post(f"{PAGE}/keep", data={"doc_id": doc_id, "choice": "keep"}, headers=POST)
    said = c.get(r.headers["location"]).text
    assert "What you chose to keep stays on this computer" in said
    assert home.entry(doc_id).name in section(said, "kept-here") and "Let it be sent" in section(said, "kept-here")
    r = c.post(f"{PAGE}/keep", data={"doc_id": doc_id, "choice": "back"}, headers=POST)
    page = c.get(r.headers["location"]).text
    assert "kept back any more" in page and not section(page, "kept-here") and not home.entry(doc_id).kept_as_note


def test_a_paper_is_kept_before_anyone_said_who_wrote_it(home):
    c, before = home.client(), home.entry()
    page = c.get(PAGE).text
    assert f'name="keep-{home.note}"' in page
    r = c.post(f"{PAGE}/authors", data={f"keep-{home.note}": "1"}, headers=POST)
    assert "msg=paper_kept" in r.headers["location"] and before.author is None
    page = c.get(PAGE).text
    assert home.entry().kept_as_note and f'name="keep-{home.note}"' not in page and "mine.md" in section(page, "kept-here")


def test_a_paper_ticked_in_a_folder_that_gets_an_author_is_kept_too(home):
    c = home.client()
    page = c.get(PAGE).text
    row = re.search(rf'name="(doc-{home.note}|author-{home.note}|[^"]*{home.note})"[^>]*>', page)[1]
    r = c.post(f"{PAGE}/authors", data={f"keep-{home.note}": "1", row: "provider"}, headers=POST)
    assert r.status_code == 303 and home.entry().kept_as_note
    home.run()
    assert home.fake.calls == []


@pytest.mark.parametrize("form", [{"doc_id": "../x", "choice": "keep"}, {"doc_id": "a" * 16, "choice": "keep"}, {"choice": "keep"}, {}])
def test_a_form_that_names_no_paper_changes_nothing(home, form):
    before = (home.root / "private" / "inventory.json").read_bytes()
    assert home.client().post(f"{PAGE}/keep", data=form, headers=POST).status_code == 303
    assert (home.root / "private" / "inventory.json").read_bytes() == before


def test_a_choice_that_cant_be_saved_says_so(home, monkeypatch):
    def broken(*a):
        raise UserError("no")
    monkeypatch.setattr(sending, "keep_here", broken)
    c = home.client()
    r = c.post(f"{PAGE}/keep", data={"doc_id": home.note, "choice": "keep"}, headers=POST)
    assert "Your choice couldn't be saved, so nothing changed." in unescape(c.get(r.headers["location"]).text)
    r = c.post(f"{PAGE}/authors", data={f"keep-{home.note}": "1"}, headers=POST)
    assert "Not everything could be saved" in c.get(r.headers["location"]).text


# ---- "Read results from this" -------------------------------------------------------------------------------------


@pytest.mark.parametrize("author", ["provider", "self"])
def test_read_results_says_it_was_kept_here_and_then_sends_it(home, monkeypatch, author):
    doc_id = home.key("letterhead")
    sending.set_authors(home.root, {doc_id: author})
    keep(home, doc_id)
    home.run(doc_id, engine=Words())
    c, url = home.client(), f"/review/pa/{doc_id}/results"
    page = c.get(url).text
    assert "You chose to keep this paper on this computer." in page and "sends it to Google's Gemini after all" in page
    r, snap = read_it(home, c, url, monkeypatch, kept_here="")  # a page that didn't say so
    assert (r.status_code, snap) == (422, None) and home.fake.calls == [] and home.entry(doc_id).kept_as_note
    _, snap = read_it(home, c, url, monkeypatch)
    assert snap["status"] == "completed" and len(home.fake.calls) >= 1 and not home.entry(doc_id).kept_as_note


@pytest.mark.parametrize("which", ["scan", "digital"])
def test_read_results_never_promises_that_nothing_is_sent_for_a_scan(home, which):
    """The first look's reply is here, but a page that scanned badly can still need its second."""
    doc_id = home.key(which)
    sending.set_authors(home.root, {doc_id: "provider"})
    answer = home.fake.transcribe
    if which == "scan":  # kept between its two looks
        home.fake.transcribe = lambda request: (answer(request), keep(home, doc_id))[0]
        home.run(doc_id)
    else:
        home.run(doc_id)
        path = home.root / "staging" / "pa" / f"{doc_id}.json"
        kept = {"transcripts": json.loads(path.read_text(encoding="utf-8"))["transcripts"]}
        path.write_text(json.dumps(kept), encoding="utf-8")
        assert keep(home, doc_id) == 1
    home.run(doc_id, engine=Words())
    page = unescape(home.client().get(f"/review/pa/{doc_id}/results").text)
    assert "the reply that is already here" in page
    assert ("nothing is sent" in page) == (which == "digital")
    assert ("a page that scanned badly may be sent to Google's Gemini a second time" in page) == (which == "scan")


def test_reviews_own_answer_to_who_wrote_it_doesnt_lift_it(home):
    keep(home, home.note)
    sending.keep_author(home.root, home.note, "provider")
    assert (home.entry().author, home.entry().kept_as_note) == ("provider", True)
