"""Whatever goes to Gemini goes the way the New papers page promised, or not at all (`sending.way`, `sending.recheck`), on synthetic data only."""

import contextlib
import json
import re

import pymupdf
import pytest

from conftest import pressed
from diagnoser import cli, extract, fixtures, inventory, sending, setup_add_person, setup_reading, textdoc, transcribe
from diagnoser.inventory import sha256_file
from test_add_new_papers import POST as PAPERS
from test_add_new_papers import _client, _only, _scan
from test_second_reader import SECOND, _doc, _model, _read, lab  # noqa: F401
from test_sending import POST, Fake, Meanwhile, _action, _after_the_check, home  # noqa: F401

pytestmark = pytest.mark.asks_author


# ---- every part of the way, at every point where time passes ------------------------------------------------------


def _entry(root, doc_id, **fields):
    path = root / "private" / "inventory.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["documents"][doc_id].update(fields)
    path.write_text(json.dumps(data), encoding="utf-8")


def _folder_to(root, person):
    """The papers folder pa1 is someone else's now, as after an edit of the people."""
    path = root / "private" / "profiles.toml"
    text = path.read_text(encoding="utf-8").replace('"pa1", ', "").replace('"pa1"', "")
    path.write_text(re.sub(rf"(\[profiles\.{person}\][^\[]*raw_roots = \[)", r'\1"pa1", ', text), encoding="utf-8")
    assert inventory.root_owners(root)["pa1"] == [person]


# Each part of `sending.way`, changed in the inventory, the people, the privacy list or the file itself.
CHANGES = {
    "whose it is": lambda h, d: _entry(h.root, d, profile="pb"),
    "whose folder it is": lambda h, d: _folder_to(h.root, "pb"),
    "who wrote it": lambda h, d: _entry(h.root, d, author="self"),
    "what was allowed": lambda h, d: _entry(h.root, d, sending="send"),
    "what was approved": lambda h, d: _entry(h.root, d, approved="f" * 64),
    "not a document": lambda h, d: inventory.decide_pictures(h.root, {d: "not_document"}),
    "missing": lambda h, d: _entry(h.root, d, missing=True),
    "its hash": lambda h, d: _entry(h.root, d, sha256="f" * 64),
    "its pages": lambda h, d: _entry(h.root, d, page_kinds=["scan", "scan"]),
    "its kind of page": lambda h, d: _entry(h.root, d, page_kinds=["digital"]),
    "the file itself": lambda h, d: h.photo.write_bytes(h.photo.read_bytes() + b"\0"),
}


@pytest.fixture
def photo(home, monkeypatch):  # noqa: F811
    """A clinic's photo in pa's folder: a scan whose poor page goes to Gemini twice."""
    home.photo = home.fx.cfg.raw_roots["pa1"] / "slip.jpg"
    fixtures._photo(home.photo, "Lab slip\nTSH 1.8 mIU/L")
    _scan(home.fx.cfg)
    home.doc = sha256_file(home.photo)[:16]
    inventory.decide_pictures(home.root, {home.doc: "document"})
    sending.set_authors(home.root, {home.doc: "provider"})
    monkeypatch.setattr(extract, "make_engine", lambda: fixtures._NoWordsEngine())
    return home


def _press(home):  # noqa: F811
    shown = pressed(home.client())
    with contextlib.suppress(setup_reading.NotAllRead):  # the page says that nothing was read, where a change stopped it
        _action(home, shown=setup_reading.parse_shown(shown["shown_pages"], shown["shown_second_model"], shown["shown_files"]))


def _terminal(home):  # noqa: F811
    home.run(home.doc)


STARTS = pytest.mark.parametrize("start", [_press, _terminal])


@STARTS
def test_the_photo_goes_twice_when_nothing_changes(photo, start):
    start(photo)
    assert len(photo.fake.calls) == 2 and photo.staged(photo.doc)["record"]


@STARTS
@pytest.mark.parametrize("what", CHANGES)
def test_nothing_goes_once_it_changed_before_its_turn(photo, monkeypatch, start, what):
    act = lambda: CHANGES[what](photo, photo.doc)  # noqa: E731
    if start is _press:
        _after_the_check(monkeypatch, act)
    else:
        refresh = extract.Batch.refresh
        monkeypatch.setattr(extract.Batch, "refresh", lambda self, d: (act(), refresh(self, d))[1])
    start(photo)
    assert photo.fake.calls == [] and not list((photo.root / "staging").glob(f"*/{photo.doc}.json"))


@STARTS
@pytest.mark.parametrize("what", CHANGES)
def test_nothing_goes_once_it_changed_while_it_was_read_here(photo, monkeypatch, start, what):
    real = extract.read_pages

    def read_pages(*a, **k):
        out = real(*a, **k)
        CHANGES[what](photo, photo.doc)
        return out

    monkeypatch.setattr(extract, "read_pages", read_pages)
    start(photo)
    assert photo.fake.calls == [] and not list((photo.root / "staging").glob(f"*/{photo.doc}.json"))


@STARTS
@pytest.mark.parametrize("what", CHANGES)
def test_nothing_goes_again_once_it_changed_between_two_requests(photo, start, what):
    photo.fake = Meanwhile(lambda: CHANGES[what](photo, photo.doc))
    start(photo)
    assert len(photo.fake.calls) == 1 and "record" not in photo.staged(photo.doc)


@pytest.mark.parametrize("what", [w for w in CHANGES if w not in ("not a document", "the file itself", "its pages", "its kind of page")])
def test_the_second_model_isnt_asked_once_it_changed(lab, what):  # noqa: F811
    lab.root = lab.data_root
    sending.set_authors(lab.root, {_doc(lab): "provider"})
    first, second = _model(lab), _model(lab, model=SECOND)
    real = first.transcribe
    first.transcribe = lambda request: (CHANGES[what](lab, _doc(lab)), real(request))[1]
    rep = _read(lab, second, first=first)
    assert len(first.calls) == 1 and second.calls == [], rep.problems


@pytest.mark.parametrize("when", ["read here", "tried again"])
@pytest.mark.parametrize("what", ["whose it is", "missing", "the list", "the file itself"])
def test_a_clinics_text_is_held_too(home, monkeypatch, when, what):  # noqa: F811
    sending.set_authors(home.root, {home.note: "provider"})
    home.photo = home.path
    act = (lambda: home.hide("Vitamin Testperson")) if what == "the list" else (lambda: CHANGES[what](home, home.note))
    if when == "read here":
        real = textdoc.read_entry
        monkeypatch.setattr(textdoc, "read_entry", lambda *a: (real(*a), act())[0])
    else:  # Gemini was busy: the request is checked again before it goes out again
        class Busy(Fake):
            def transcribe(self, request):
                self.calls.append(request)
                act()
                request.before(sent=True)
                pytest.fail("it went out again")

        home.fake = Busy({}, model=transcribe.DEFAULT_MODEL)
    rep = home.run()
    assert rep.staged == 0 and len(home.fake.calls) == (when == "tried again")
    assert all(why.startswith(sending.SENT_BEFORE) == (when == "tried again") for why in rep.skipped)


# ---- the batch the page named -----------------------------------------------------------------------------------


@pytest.fixture
def four(reader_key, fx, monkeypatch):
    """Three short letters and a report of six pages, all ready."""
    cfg = _only(fx, A="pa1", B="pa1", C="pa1")
    with pymupdf.open() as doc:
        for i in range(6):
            doc.new_page().insert_text((72, 72), f"Report page {i}\nTSH 2.{i} mIU/L\n" + "words of a report here\n" * 20)
        doc.save(cfg.raw_roots["pa1"] / "D.pdf")
    _scan(cfg)
    ids = {e.name.partition(".")[0]: d for d, e in inventory.Inventory.load(fx.data_root / "private" / "inventory.json").entries.items() if not e.missing}
    sending.set_authors(fx.data_root, dict.fromkeys(ids.values(), "provider"))
    fx.fake = Fake({}, model=transcribe.DEFAULT_MODEL)
    monkeypatch.setattr(cli, "make_transcriber", lambda: fx.fake)
    monkeypatch.setattr(extract, "make_engine", lambda: fixtures._NoWordsEngine())
    return fx, cfg, ids


ROUTES = pytest.mark.parametrize("url", ["/setup/run/extract", "/setup/tasks/extract"])


@ROUTES
def test_a_file_outside_the_named_batch_isnt_sent(four, url):
    fx, cfg, ids = four
    _, c = _client(fx)
    form = pressed(c, file_type="all", batch_limit="3", text_as_note="")
    assert form["shown_batch"] == "all:3" and form["shown_pages"] == "3"
    assert {f.partition(":")[0] for f in form["shown_files"].split()} == {ids[k] for k in "ABC"}
    extract.run_extract(cfg, Fake({}, model=transcribe.DEFAULT_MODEL), [ids["A"]], engine=fixtures._NoWordsEngine())
    r = c.post(url, data=form, headers=PAPERS)
    assert r.status_code == 422 and fx.fake.calls == []
    assert "batch_limit=3" in r.text  # back to the new batch, with its own pages
    r = c.post(url, data=form | {"batch_limit": ""}, headers=PAPERS)  # nor every file, from a page that named three
    assert r.status_code == 422 and fx.fake.calls == []


def test_the_named_batch_is_sent_and_a_page_for_every_file_covers_a_batch(four):
    fx, cfg, ids = four
    _, c = _client(fx)
    assert "shown_batch" not in (whole := pressed(c, text_as_note=""))
    assert c.post("/setup/run/extract", data=pressed(c, batch_limit="3", text_as_note=""), headers=PAPERS).status_code == 303
    assert {q.sha256[:16] for q in fx.fake.calls} == {ids[k] for k in "ABC"}
    assert c.post("/setup/run/extract", data=whole | {"batch_limit": "3"}, headers=PAPERS).status_code == 303
    assert fx.fake.calls[-1].sha256[:16] == ids["D"]


def test_a_file_that_stays_here_is_outside_a_named_batch_too(four):
    fx, cfg, ids = four
    _, c = _client(fx)
    form = pressed(c, file_type="text", batch_limit="3", text_as_note="1")
    (cfg.raw_roots["pa1"] / "0.md").write_text("0", encoding="utf-8")
    (cfg.raw_roots["pa1"] / "A.md").unlink()
    _scan(cfg)
    new = sha256_file(cfg.raw_roots["pa1"] / "0.md")[:16]
    sending.set_authors(fx.data_root, {new: "provider"})
    assert c.post("/setup/run/extract", data=form, headers=PAPERS).status_code == 422
    assert not list((fx.data_root / "staging").glob("*/*.json"))


@ROUTES
@pytest.mark.parametrize("gone", ["shown_files", "shown_pages"])
def test_a_press_that_doesnt_say_what_it_showed_starts_nothing(four, url, gone):
    fx, _, _ = four
    _, c = _client(fx)
    form = pressed(c, text_as_note="")
    del form[gone]
    assert c.post(url, data=form, headers=PAPERS).status_code == 422 and fx.fake.calls == []


# ---- the privacy list and notes that stay here ----------------------------------------------------------------------


@pytest.mark.parametrize("when", ["before the press", "after the check"])
def test_a_longer_privacy_list_doesnt_refuse_a_note_that_stays_here(home, monkeypatch, when):  # noqa: F811
    sending.set_authors(home.root, {home.note: "provider"})
    c = home.client()
    form = pressed(c, file_type="text", text_as_note="1")
    if when == "before the press":
        home.hide("Vitamin D3")
    else:
        _after_the_check(monkeypatch, lambda: home.hide("Vitamin D3"))
    assert c.post("/setup/run/extract", data=form, headers=POST).status_code == 303
    [note] = home.staged()["record"]["notes"]
    assert "Vitamin D3" not in note["text"] and "TSH 2.41" in note["text"] and home.fake.calls == []


# ---- whose folder it is ---------------------------------------------------------------------------------------------


def _nobodys(fx, *tokens):
    """The papers folders `tokens` are in nobody's list."""
    path = fx.data_root / "private" / "profiles.toml"
    text = path.read_text(encoding="utf-8")
    for t in tokens:
        text = re.sub(rf'"{t}"(, )?', "", text)
    path.write_text(re.sub(r", \]", "]", text), encoding="utf-8")
    assert not {*tokens} & {*inventory.root_owners(fx.data_root)}


def _big(page):
    return re.findall(r'<a href="([^"]*)" class="btn-link big">([^<]*)', page)


@pytest.mark.parametrize("people", [["pb"], ["pa", "pb"]])
def test_a_folder_that_is_nobodys_is_given_to_someone_on_the_page(fx, people):
    cfg = _only(fx, Letter="pb1")
    _nobodys(fx, "pb1")
    _scan(cfg)
    _, c = _client(fx)
    doc = next(d for d, e in inventory.Inventory.load(fx.data_root / "private" / "inventory.json").entries.items() if not e.missing)
    sending.set_authors(fx.data_root, {doc: "provider"})
    assert c.post("/home/scan-papers", headers=PAPERS).headers["location"] == "/inventory#whose-folder"
    assert _big(c.get("/setup/run/extract").text) == [("/inventory#whose-folder", "Next: say whose folder it is")]
    page = c.get("/inventory").text
    section = page[page.index('id="whose-folder"'):].split("</section>")[0]
    assert "still undecided" not in page  # that is counted for shared folders only
    assert "Whose papers are in this folder?" in section and cfg.raw_roots["pb1"].name in section and 'id="assign"' in section

    before = (fx.data_root / "private" / "profiles.toml").read_text(encoding="utf-8")
    r = c.post("/inventory/whose-folder", data={"root": "pb1"}, headers=PAPERS)
    assert "tick whose papers" in c.get(r.headers["location"]).text
    c.post("/inventory/whose-folder", data={"root": "zz9", "person": people}, headers=PAPERS)  # not a folder here
    c.post("/inventory/whose-folder", data={"root": "pb1", "person": "zz"}, headers=PAPERS)  # nor a person
    c.post("/inventory/whose-folder", data={"root": "pa1", "person": "pb"}, headers=PAPERS)  # nor one that is someone's
    assert (fx.data_root / "private" / "profiles.toml").read_text(encoding="utf-8") == before

    r = c.post("/inventory/whose-folder", data={"root": "pb1", "person": people}, headers=PAPERS)
    assert inventory.root_owners(fx.data_root)["pb1"] == people
    page = c.get(r.headers["location"]).text
    assert "Whose papers are in this folder?" not in page
    if len(people) == 1:
        assert _big(page) == [("/setup/run/extract", "Next: go on to your new papers")]
    else:  # shared: each paper is asked about, as in any shared folder
        assert _big(page) == [("/inventory#assign", "Next: say whose each paper is")] and f'name="doc-{doc}"' in page
        c.post("/inventory/assign", data={f"doc-{doc}": "pb"}, headers=PAPERS)
    assert "Letter.md" in c.get("/setup/run/extract").text


@pytest.mark.parametrize("written", ['raw_roots = [\n  "pa1",  # mine\n  "x[1]",\n]\n', ""])
def test_a_folder_is_added_to_a_list_over_several_lines_or_to_none(fx, written):
    path = fx.data_root / "private" / "profiles.toml"
    path.write_text(f'# kept\n[profiles.pa]\ndisplay_name = "A"\n{written}emails = ["a@example.org"]\n\n[profiles.pb]\ndisplay_name = "B"\n', encoding="utf-8")
    setup_add_person.give_folder(fx.data_root, fx.cfg, "pb1", ["pa"])
    text = path.read_text(encoding="utf-8")
    # Nobody but "pa" was ticked for pb1. Whose papers the other two hold was never said, and "pb" has no folder.
    assert inventory.root_owners(fx.data_root) == ({"pa1": ["pa", "pb"], "x[1]": ["pa", "pb"]} if written else {}) | {"pb1": ["pa"]}
    assert text.startswith("# kept\n") and 'emails = ["a@example.org"]' in text and text.endswith('[profiles.pb]\ndisplay_name = "B"\n')


@pytest.mark.parametrize("nobodys", [False, True])
def test_a_file_left_out_doesnt_ask_whose_it_is(fx, nobodys):
    cfg = _only(fx, Mine="hh1")
    if nobodys:
        _nobodys(fx, "hh1")
    _scan(cfg)
    doc = next(d for d, e in inventory.Inventory.load(fx.data_root / "private" / "inventory.json").entries.items() if not e.missing)
    sending.set_authors(fx.data_root, {doc: "self"})
    sending.decide(fx.data_root, doc, inventory.LEAVE_OUT)
    _, c = _client(fx)
    page = c.get("/setup/run/extract").text
    assert _big(page) == [] and "Nothing is waiting to be read from the last look" in page and "nobody has said whose" not in page
    assert not c.post("/home/scan-papers", headers=PAPERS).headers["location"].startswith("/inventory")
    inv = inventory.Inventory.load(fx.data_root / "private" / "inventory.json")
    assert inventory.needs_profile(inv, inventory.root_owners(fx.data_root)) == []


@pytest.mark.parametrize(("edited", "named"), [("[profiles.pb]  # hers", "has the line [profiles.pb]  # hers where it should read exactly [profiles.pb]"),
                                               ('[profiles."pb"]', "has the line [profiles.&#34;pb&#34;] where it should read exactly [profiles.pb]")])
def test_a_section_header_edited_by_hand_is_named_when_a_folder_cant_be_saved(fx, edited, named):
    cfg = _only(fx, Letter="pb1")
    _nobodys(fx, "pb1")
    _scan(cfg)
    _, c = _client(fx)
    path = fx.data_root / "private" / "profiles.toml"
    path.write_text(path.read_text(encoding="utf-8").replace("[profiles.pb]", edited), encoding="utf-8")
    before = path.read_text(encoding="utf-8")
    r = c.post("/inventory/whose-folder", data={"root": "pb1", "person": "pb"}, headers=PAPERS)
    assert r.headers["location"] == "/inventory?msg=folder_header&who=pb#whose-folder"
    assert path.read_text(encoding="utf-8") == before
    page = c.get(r.headers["location"]).text
    assert named in page.replace("&#39;", "'") and "Nothing was saved" in page
    path.write_text(before.replace(edited, "[profiles.pb]"), encoding="utf-8")  # corrected: the old message isn't shown
    assert "should read exactly" not in c.get(r.headers["location"]).text
    assert c.post("/inventory/whose-folder", data={"root": "pb1", "person": "pb"}, headers=PAPERS).headers["location"].startswith("/inventory?msg=folder_saved")
