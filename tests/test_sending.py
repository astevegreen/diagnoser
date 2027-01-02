"""Who wrote a document, and the owner's word before a personal one is sent (sending.py, PLAN §6.6), on synthetic data only."""

import dataclasses
import json
import re
import time

import pymupdf
import pytest
from fastapi.testclient import TestClient

from conftest import drawn
from diagnoser import (
    brief, cli, extract, fixtures, inventory, note_reading, rebuild, review_files, review_form, review_save,
    review_screen, review_words, sending, setup_papers, setup_reading, setup_waiting, textdoc, transcribe,
)
from diagnoser.errors import UserError
from diagnoser.fixtures import ADDRESS, MRN, OWNER, PHONE, SPOUSE
from diagnoser.inventory import sha256_file
from diagnoser.ocr import Word
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

pytestmark = pytest.mark.asks_author

PORT = 54391
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
NOTE = "\n".join([
    "# My own list",  # 1
    f"I am {OWNER}, {MRN}.",  # 2: on the privacy list
    "Write to helper.person@example.org or call 555-010-7788.",  # 3: on no list, caught by its shape
    "Member ID: ZX90012345",  # 4: the same
    "Vitamin D3 IU 50000 weekly",  # 5: not a ZIP code
    "TSH 2.41 mIU/L (0.40-4.00)",  # 6
    "Allergy: penicillin, hives",  # 7
]) + "\n"
REPLY = {
    "doc_type": "other", "doc_date": "2025-03-14",
    "lab_results": [{"line": 6, "analyte": "TSH", "value": "2.41", "unit": "mIU/L", "ref_range": "0.40-4.00"}],
    "allergies": [{"line": 7, "substance": "penicillin", "reaction": "hives"}],
}
PAGED = {"doc_type": "other", "doc_date": "2025-03-14", "notes": [{"page": 1, "section": "other", "text": "A made-up line."}]}
SECRETS = (OWNER, MRN, ADDRESS, PHONE, SPOUSE)


class Fake(transcribe.FakeTranscriber):
    """Answers any document, a text one with REPLY and a paged one with PAGED."""

    def transcribe(self, request):
        self.calls.append(request)
        return json.loads(json.dumps(REPLY if request.text is not None else PAGED))


class Home:
    def __init__(self, fx):
        self.fx, self.root = fx, fx.data_root
        for p in (fx.data_root / "verified" / "pa").glob("*.json"):
            p.unlink()
        self.path = fx.cfg.raw_roots["pa1"] / "notes" / "mine.md"
        self.path.parent.mkdir()
        self.path.write_text(NOTE, encoding="utf-8", newline="\n")
        inv = self.root / "private" / "inventory.json"
        inv.unlink()  # the fixture's own says who wrote each file
        inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
        self.note = sha256_file(self.path)[:16]
        self.fake = Fake({}, model=transcribe.DEFAULT_MODEL)

    def entry(self, doc_id=None):
        return inventory.Inventory.load(self.root / "private" / "inventory.json").entries[doc_id or self.note]

    def key(self, name):
        return sha256_file(self.fx.files[name])[:16]

    def file(self, doc_id):
        e = self.entry(doc_id)
        return extract.locate(self.fx.cfg.raw_roots[e.root], e.path)

    def shown(self, doc_id=None, author=None):
        doc_id = doc_id or self.note
        entry = self.entry(doc_id)
        return sending.outgoing(self.file(doc_id), dataclasses.replace(entry, author=author or entry.author), setup_waiting.personal_masker(self.root))

    def allow(self, doc_id=None, author="self"):
        """What the owner's two clicks do: say who wrote it, then allow what the page shows."""
        doc_id = doc_id or self.note
        out = self.shown(doc_id, author)
        assert sending.decide(self.root, doc_id, inventory.SEND, out.mark, author)
        return out

    def run(self, *doc_ids, **kw):
        kw.setdefault("engine", fixtures._NoWordsEngine())
        return extract.run_extract(self.fx.cfg, self.fake, list(doc_ids) or [self.note], **kw)

    def staged(self, doc_id=None):
        return json.loads((self.root / "staging" / "pa" / f"{doc_id or self.note}.json").read_text(encoding="utf-8"))

    def client(self, mode="real"):
        state = ServeState(ctx=self.fx.ctx, port=PORT, mode=mode)
        c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
        c.get("/_auth", params={"t": state.new_token()})
        return c

    def hide(self, term):
        path = self.root / "private" / "identities.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["profiles"]["pa"]["names"].append(term)
        path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def home(fx, reader_key):
    return Home(fx)


# ---- nothing goes without the owner's word -------------------------------------------------------------------------


def test_a_scan_never_says_who_wrote_a_file(home):
    entries = inventory.Inventory.load(home.root / "private" / "inventory.json").entries.values()
    assert entries and all((e.author, e.sending, e.approved) == (None, None, None) for e in entries)


def test_no_file_without_an_author_is_sent_by_any_path(home):
    owners = inventory.root_owners(home.root)
    unread = setup_waiting.unread_documents(home.root, inventory.Inventory.load(home.root / "private" / "inventory.json"))
    pending = [e.doc_id for e in unread if inventory.profile_of(e, owners)]
    assert {home.note, home.key("digital"), home.key("scan")} <= set(pending)
    rep = home.run(*pending)
    assert (rep.staged, rep.skipped) == (0, {sending.NO_AUTHOR: len(pending)})
    assert extract.run_extract(home.fx.cfg, home.fake, None, engine=fixtures._NoWordsEngine()).skipped[sending.NO_AUTHOR] == len(pending)
    plan = extract.dry_run(home.fx.cfg, transcribe.DEFAULT_MODEL)
    assert plan.pages == 0 and plan.skipped[sending.NO_AUTHOR] == len(pending)
    ids, preview = setup_papers.select_extract_candidates(home.fx.cfg, batch_limit=10)
    assert ids == [] and preview.total_ready == 0
    assert setup_papers.preview_extract(home.fx.cfg).skipped["nobody has said who wrote it"] == len(pending)
    state = ServeState(ctx=home.fx.ctx, port=PORT, mode="real")
    with pytest.raises(setup_reading.NotAllRead, match="No papers were read. .*Some wait for you on Read new papers: say who wrote them"):
        setup_reading.run_extract_action(state, home.fx.cfg, home.fake)
    assert home.fake.calls == []


@pytest.mark.parametrize("author", ["self", "ai"])
@pytest.mark.parametrize("which", ["note", "digital", "scan"])
def test_a_personal_file_isnt_sent_until_its_owner_allows_it(home, author, which):
    doc_id = home.note if which == "note" else home.key(which)
    sending.set_authors(home.root, {doc_id: author})
    assert home.run(doc_id).skipped == {sending.NOT_APPROVED: 1} and home.fake.calls == []
    plan = extract.dry_run(home.fx.cfg, transcribe.DEFAULT_MODEL, [doc_id])
    assert plan.pages == 0 and plan.skipped == {sending.NOT_APPROVED: 1}
    home.allow(doc_id, author)
    assert extract.dry_run(home.fx.cfg, transcribe.DEFAULT_MODEL, [doc_id]).pages == 1
    assert home.run(doc_id).staged == 1 and len(home.fake.calls) == (2 if which == "scan" else 1)  # a scan nobody could read locally is read twice
    assert home.staged(doc_id)["record"]["authored_by"] == author


def test_a_clinics_file_needs_an_author_and_no_preview(home):
    sending.set_authors(home.root, {home.note: "provider", home.key("digital"): "provider"})
    assert home.run(home.note, home.key("digital")).staged == 2
    text, paged = sorted(home.fake.calls, key=lambda r: r.text is None)
    assert "helper.person@example.org" in text.text and OWNER not in text.text  # a clinic's text is masked from the list alone, as before
    assert all(p.image for p in paged.pages)
    assert {home.staged(d)["record"]["authored_by"] for d in (home.note, home.key("digital"))} == {"provider"}


def test_a_file_left_out_is_skipped_and_one_kept_as_a_note_stays_here(home):
    sending.set_authors(home.root, dict.fromkeys((home.note, home.key("digital"), home.key("scan")), "self"))
    sending.decide(home.root, home.key("scan"), inventory.LEAVE_OUT)
    for doc_id in (home.note, home.key("digital")):
        sending.decide(home.root, doc_id, inventory.KEEP_NOTE)
    ids, _ = setup_papers.select_extract_candidates(home.fx.cfg, batch_limit=10)
    preview = setup_papers.preview_extract(home.fx.cfg)
    assert sorted(ids) == sorted([home.note, home.key("digital")])
    assert (preview.kept_notes, preview.uses_gemini_count, preview.pages, preview.skipped["left out by you"]) == (2, 0, 0, 1)
    home.fake = None  # no transcriber at all
    rep = home.run(home.note, home.key("digital"), home.key("scan"))
    assert (rep.staged, rep.skipped) == (2, {sending.LEFT_OUT: 1})
    for doc_id in (home.note, home.key("digital")):
        record = home.staged(doc_id)["record"]
        assert record["authored_by"] == "self" and record["notes"] and "lab_results" not in record
        assert not any(s in json.dumps(record, ensure_ascii=False) for s in SECRETS)


def test_a_scan_kept_as_a_note_is_read_on_this_computer(home):
    scan = home.key("scan")

    class Engine(fixtures._NoWordsEngine):
        def read(self, png):
            return [Word(w, 0.99, (10 + 120 * i, 10, 110 + 120 * i, 30)) for i, w in enumerate(["Knee", "pain", "since", *OWNER.split()])]

    sending.set_authors(home.root, {scan: "self"})
    sending.decide(home.root, scan, inventory.KEEP_NOTE)
    home.fake = None
    assert home.run(scan).skipped == {"no text could be read on this computer, so there is nothing to keep as a note": 1}
    assert home.run(scan, engine=Engine()).staged == 1
    staging = home.staged(scan)
    (note,) = staging["record"]["notes"]
    assert (note["page"], note["section"], note["text"]) == (1, "full_text", "Knee pain since [redacted]")
    assert staging["ocr_engine"] == "no-words 0" and staging["record"]["authored_by"] == "self"


# ---- what is sent is what was shown -----------------------------------------------------------------------------


def test_the_lines_sent_are_the_lines_shown_and_only_the_personal_parts_are_masked(home):
    out = home.allow()
    assert home.run().staged == 1
    (request,) = home.fake.calls
    assert request.text == textdoc.numbered(list(out.lines)) and request.pages == ()
    for gone in (*SECRETS, "helper.person@example.org", "555-010-7788", "ZX90012345"):
        assert gone not in request.text, gone
    assert "Vitamin D3 IU 50000 weekly" in request.text and "TSH 2.41 mIU/L (0.40-4.00)" in request.text
    assert len(out.lines) == len(NOTE.splitlines())


def test_a_personal_pdf_page_sends_its_masked_text_and_no_picture(home):
    doc_id = home.key("letterhead")
    out = home.allow(doc_id, "ai")
    assert [(p.page, p.pictures) for p in out.pages] == [(1, 1)] and out.lines is None
    assert home.run(doc_id).staged == 1
    (request,) = home.fake.calls
    (page,) = request.pages
    assert page.image is None and page.text_layer == out.pages[0].text and "Creatinine" in page.text_layer
    assert not any(s in page.text_layer for s in SECRETS)
    parts = transcribe.GeminiTranscriber(model="gemini-test", client=object()).contents(request)
    assert all(p.inline_data is None for p in parts) and "no image is given" in "".join(p.text for p in parts)


def test_a_personal_scan_sends_the_picture_the_page_shows(home):
    doc_id = home.key("scan")
    out = home.allow(doc_id)
    assert out.as_pictures == [1] and out.masked == {}
    shown = home.client().get(f"/setup/run/extract/check/{doc_id}/page/1.jpg")
    assert shown.status_code == 200 and shown.headers["content-type"] == "image/jpeg"
    home.run(doc_id)
    assert home.fake.calls[0].pages[0].image == shown.content


# ---- a change asks again ------------------------------------------------------------------------------------------


def test_a_changed_privacy_list_asks_again_and_never_reuses_the_old_reply(home):
    home.allow()
    home.run()
    home.hide("Vitamin D3")
    for p in (home.root / "staging" / "pa").glob("*.json"):  # read again: only the kept replies are left
        p.write_text(json.dumps({"transcripts": json.loads(p.read_text(encoding="utf-8"))["transcripts"]}), encoding="utf-8")
    assert home.run().skipped == {sending.CHANGED: 1} and len(home.fake.calls) == 1
    home.allow()
    assert home.run().staged == 1 and len(home.fake.calls) == 2
    assert "Vitamin D3" in home.fake.calls[0].text and "Vitamin D3" not in home.fake.calls[1].text


def test_a_list_change_that_masks_nothing_here_keeps_the_approval_and_the_paid_reply(home):
    home.allow()
    home.run()
    home.hide("Somebody Elsewhere")
    p = home.root / "staging" / "pa" / f"{home.note}.json"
    p.write_text(json.dumps({"transcripts": home.staged()["transcripts"]}), encoding="utf-8")
    assert home.run().staged == 1 and len(home.fake.calls) == 1


def test_a_new_author_drops_the_approval(home):
    home.allow(author="self")
    sending.set_authors(home.root, {home.note: "ai"})
    assert home.run().skipped == {sending.NOT_APPROVED: 1} and home.fake.calls == []
    out = home.shown()
    sending.decide(home.root, home.note, inventory.SEND, home.shown(author="self").mark)  # the mark of another author's preview
    assert out.mark != home.entry().approved
    assert home.run().skipped == {sending.CHANGED: 1} and home.fake.calls == []


def test_a_changed_file_is_a_new_document_that_asks_who_wrote_it(home):
    home.allow()
    home.path.write_text(NOTE + "One more line.\n", encoding="utf-8", newline="\n")
    assert home.run().staged == 0
    inventory.write(home.fx.cfg, inventory.scan(home.fx.cfg).inventory)
    new = sha256_file(home.path)[:16]
    assert home.entry(new).author is None and home.run(new).skipped == {sending.NO_AUTHOR: 1}
    assert home.fake.calls == []


def test_an_approval_needs_the_mark_and_a_file_that_is_personal(home):
    with pytest.raises(UserError):
        sending.decide(home.root, home.note, inventory.SEND)
    with pytest.raises(UserError):
        sending.decide(home.root, home.note, inventory.LEAVE_OUT, "ab" * 32)
    assert sending.decide(home.root, home.note, inventory.SEND, "ab" * 32) is False  # nobody has said it is personal
    assert home.entry().approved is None


def test_a_new_scan_keeps_what_the_owner_said(home):
    out = home.allow()
    inventory.write(home.fx.cfg, inventory.scan(home.fx.cfg).inventory)
    assert (home.entry().author, home.entry().sending, home.entry().approved) == ("self", "send", out.mark)


# ---- a run goes on while the owner uses the page ------------------------------------------------------------------


class Meanwhile(Fake):
    """Does `act` once, while Gemini reads the first document."""

    def __init__(self, act):
        super().__init__({}, model=transcribe.DEFAULT_MODEL)
        self.act = act

    def transcribe(self, request):
        act, self.act = self.act, None
        if act:
            act()
        return super().transcribe(request)


def _during(home, act, first="digital", **kw):
    home.fake = Meanwhile(act)
    return home.run(home.key(first), home.note, **kw)


def test_a_clinics_file_called_personal_during_a_run_isnt_sent(home):
    sending.set_authors(home.root, {home.key("digital"): "provider", home.note: "provider"})
    rep = _during(home, lambda: sending.set_authors(home.root, {home.note: "self"}))
    assert (rep.staged, rep.skipped, len(home.fake.calls)) == (1, {sending.NOT_APPROVED: 1}, 1)


@pytest.mark.parametrize(("choice", "why"), [(inventory.LEAVE_OUT, sending.LEFT_OUT), (None, sending.NOT_APPROVED)])
def test_an_approval_taken_back_during_a_run_counts_at_once(home, choice, why):
    home.allow(home.key("digital"))
    home.allow()
    rep = _during(home, lambda: sending.decide(home.root, home.note, choice))
    assert (rep.staged, rep.skipped, len(home.fake.calls)) == (1, {why: 1}, 1)


def test_a_file_kept_as_a_note_during_a_run_stays_here(home):
    home.allow(home.key("digital"))
    home.allow()
    assert _during(home, lambda: sending.decide(home.root, home.note, inventory.KEEP_NOTE)).staged == 2
    assert len(home.fake.calls) == 1 and "lab_results" not in home.staged()["record"]


def test_a_file_allowed_during_a_run_waits_for_the_next_one(home):
    """Its pages weren't in the count the owner confirmed."""
    home.allow(home.key("digital"))
    sending.set_authors(home.root, {home.note: "self"})
    sending.decide(home.root, home.note, inventory.KEEP_NOTE)
    rep = _during(home, home.allow)
    assert (rep.staged, rep.skipped, len(home.fake.calls)) == (1, {sending.CHANGED_MEANWHILE: 1}, 1)


def test_a_name_listed_during_a_run_is_masked_in_the_rest_of_it(home):
    sending.set_authors(home.root, {home.key("digital"): "provider", home.note: "provider"})
    assert _during(home, lambda: home.hide("Vitamin D3")).staged == 2  # a clinic's text: masked with the list as it is now
    assert "Vitamin D3" not in home.fake.calls[1].text and "IU 50000" in home.fake.calls[1].text


def test_a_name_listed_during_a_run_asks_again_about_a_personal_file(home):
    home.allow(home.key("digital"))
    home.allow()
    rep = _during(home, lambda: home.hide("Vitamin D3"))
    assert (rep.staged, rep.skipped, len(home.fake.calls)) == (1, {sending.CHANGED: 1}, 1)


def test_the_owners_word_is_read_again_right_before_the_request(home):
    """Reading a scan's pages on this computer takes a while, and so does its first reading by Gemini."""
    scan = home.key("scan")

    class Slow(fixtures._NoWordsEngine):
        def read(self, png):
            sending.decide(home.root, scan, inventory.LEAVE_OUT)
            return []

    home.allow(scan)
    assert home.run(scan, engine=Slow()).skipped == {sending.LEFT_OUT: 1} and home.fake.calls == []
    home.allow(scan)
    home.fake = Meanwhile(lambda: sending.decide(home.root, scan, inventory.LEAVE_OUT))
    assert home.run(scan).skipped == {sending.SENT_BEFORE + sending.LEFT_OUT: 1} and len(home.fake.calls) == 1  # not a second time


def test_a_name_listed_right_before_a_clinics_text_goes_stops_it(home, monkeypatch):
    sending.set_authors(home.root, {home.note: "provider"})
    real, todo = textdoc.read_entry, [lambda: home.hide("Vitamin D3")]

    def late(*args):
        if todo:
            todo.pop()()
        return real(*args)

    monkeypatch.setattr(textdoc, "read_entry", late)
    assert home.run().skipped == {sending.CHANGED_MEANWHILE: 1} and home.fake.calls == []
    assert home.run().staged == 1 and "Vitamin D3" not in home.fake.calls[0].text


# ---- one-word names ------------------------------------------------------------------------------------------------


def test_a_listed_name_of_one_word_is_masked_in_a_personal_file_only(home):
    home.hide("Marekson")
    home.hide("Will")
    home.hide("Muñoz")
    home.path.write_text("Marekson says TSH 2.41\nMAREKSON's list, for Munoz\nWill asked; I will go\nMarek-\nson again\n", encoding="utf-8", newline="\n")
    inventory.write(home.fx.cfg, inventory.scan(home.fx.cfg).inventory)
    home.note = sha256_file(home.path)[:16]
    out = home.allow()
    assert out.lines == ("[redacted] says TSH 2.41", "[redacted]'s list, for [redacted]", "[redacted] asked; I will go", "[redacted]", "[redacted] again")
    home.run()
    assert "arekson" not in home.fake.calls[0].text.casefold()
    sending.set_authors(home.root, {home.note: "provider"})
    home.run()
    assert "Marekson says TSH 2.41" in home.fake.calls[1].text  # §6.4: a clinic's text keeps a word that may be ordinary


@pytest.mark.parametrize(("listed", "line", "sent"), [
    ("Marekson", "_Marekson_ came, **Marekson** left, Marekson2", "_[redacted]_ came, **[redacted]** left, [redacted]2"),
    ("MAREKSON", "Marekson came; marekson too", "[redacted] came; marekson too"),
    ("MCMAREK", "McMarek came", "[redacted] came"),
    ("marekson", "Marekson came; marekson too", "[redacted] came; [redacted] too"),
    ("Jo Marekson", "Marekson came, _Jo_ too; mareksonite", "[redacted] came, _Jo_ too; mareksonite"),  # "Jo" is under three letters
    ("Ana Kowalski", "_Ana_ and __ANA__: ANA_IFA positive, ANA2", "_[redacted]_ and __[redacted]__: ANA_IFA positive, ANA2"),  # test names stay
    ("Fern-Hollow", "Fern-hollow and Hollow, by a hollow fern", "[redacted] and [redacted], by a hollow fern"),
])
def test_how_a_listed_name_may_be_written_in_a_personal_file(home, listed, line, sent):
    home.hide(listed)
    assert setup_waiting.personal_masker(home.root)(line) == sent


def test_the_check_page_says_what_can_stay(home):
    sending.set_authors(home.root, {home.note: "self"})
    page = home.client().get(f"/setup/run/extract/check/{home.note}").text
    assert "a single name in small letters" in page and "a number shorter than 6 characters" in page


# ---- a document already read, waiting in Review --------------------------------------------------------------------


def test_the_author_given_with_an_approval_replaces_an_older_drafts(home):
    """As "Read results from this" does before a reading that then fails."""
    sending.set_authors(home.root, {home.note: "provider"})
    home.run()
    review_form.save_draft(home.root, "pa", home.note, {"doc_type": "letter", "authored_by": "provider"})
    home.allow(author="ai")
    assert review_screen.screen(home.root, "pa", home.note, cfg=home.fx.cfg)["doc"]["authored_by"] == "ai"


@pytest.mark.parametrize("staged_as", ["provider", None])
@pytest.mark.parametrize("which", ["note", "digital"])
def test_review_goes_by_the_author_given_on_the_extract_page(home, which, staged_as):
    doc_id = home.note if which == "note" else home.key(which)
    sending.set_authors(home.root, {doc_id: "provider"})
    home.run(doc_id)
    path = home.root / "staging" / "pa" / f"{doc_id}.json"
    if staged_as is None:  # staged before anyone was asked
        staging = home.staged(doc_id)
        del staging["record"]["authored_by"]
        path.write_text(json.dumps(staging), encoding="utf-8")
    c = home.client()
    review_form.save_draft(home.root, "pa", doc_id, {"doc_type": "letter", "authored_by": "provider"})  # an older word
    c.post("/setup/run/extract/authors", data={f"author-{doc_id}": "ai"}, headers=POST)
    model = review_screen.screen(home.root, "pa", doc_id, cfg=home.fx.cfg)
    assert (model["doc"]["authored_by"], model["doc"]["doc_type"]) == ("ai", "letter")  # the rest of the draft stays
    assert re.findall(r'name="authored_by" value="(\w+)" checked', c.get(f"/review/pa/{doc_id}").text) == ["ai"]
    review_form.save_draft(home.root, "pa", doc_id, {"doc_type": "letter", "authored_by": "self"})
    assert review_screen.screen(home.root, "pa", doc_id, cfg=home.fx.cfg)["doc"]["authored_by"] == "self"  # a newer one
    review_save.verify(home.root, "pa", doc_id, {"doc_type": "letter", "doc_date": "2025-03-14"}, "test")  # a form that doesn't say
    verified = json.loads((home.root / "verified" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    assert verified["authored_by"] == "ai" and home.entry(doc_id).author == "ai"


def test_a_document_read_before_this_can_be_cleared_and_read_again(home):
    """One staged before authors were asked: the New papers page lists it, so `extract <doc_id>` has a way through."""
    sending.set_authors(home.root, {home.note: "provider"})
    home.run()
    path = home.root / "private" / "inventory.json"
    inv = inventory.Inventory.load(path)
    inv.entries[home.note].author = None
    path.write_text(inv.to_json(), encoding="utf-8")
    assert home.run().skipped == {sending.NO_AUTHOR: 1}
    c = home.client()
    model = setup_waiting.authors_model(home.fx.cfg)
    assert [r["doc_id"] for r in model["staged"]] == [home.note] and home.note not in str(model["folders"])
    page = c.get("/setup/run/extract").text
    assert "Already read, waiting in Review (1)" in page and page.count(f'name="author-{home.note}"') == 1
    c.post("/setup/run/extract/authors", data={f"author-{home.note}": "self"}, headers=POST)
    url = f"/setup/run/extract/check/{home.note}"
    page = c.get("/setup/run/extract").text
    row = page[page.index(f'name="author-{home.note}"'):]
    assert f'href="{url}"' in page and "Not decided" not in row[:row.index("</select>")]  # it has an author: no blank to pick
    c.post(url, data={"choice": "send", "mark": home.shown().mark}, headers=POST)
    assert home.run().staged == 1 and home.staged()["record"]["authored_by"] == "self"


# ---- the pages -----------------------------------------------------------------------------------------------------


def test_the_extract_page_asks_who_wrote_each_file_by_folder(home):
    c = home.client()
    page = c.get("/setup/run/extract").text
    assert "Who wrote each file?" in page and f'name="author-{home.note}"' in page and "nobody has said who wrote it" in page
    assert "wait for you on Read new papers" in c.get("/setup").text
    scan, digital = home.key("scan"), home.key("digital")
    r = c.post("/setup/run/extract/authors", data={"folder": "provider", f"author-{home.note}": "self", f"author-{digital}": "", f"author-{scan}": "someone"}, headers=POST)
    assert r.headers["location"] == "/setup/run/extract?msg=authors_saved#authors"  # two still wait
    assert [home.entry(d).author for d in (home.note, digital, scan)] == ["self", "provider", "provider"]
    page = c.get("/setup/run/extract").text
    assert f'href="/setup/run/extract/check/{home.note}"' in page and "wait for you to check" in page
    assert f'href="/setup/run/extract/check/{digital}"' not in page
    r = c.post("/setup/run/extract/authors", data={f"author-{digital}": ""}, headers=POST)  # nothing picked changes nothing
    assert "msg=unchanged" in r.headers["location"] and home.entry(digital).author == "provider"


def test_the_check_page_shows_what_goes_and_only_its_button_allows_it(home):
    sending.set_authors(home.root, {home.note: "self"})
    c = home.client()
    url = f"/setup/run/extract/check/{home.note}"
    page = c.get(url).text
    out = home.shown()
    assert f'name="mark" value="{out.mark}"' in page and "Vitamin D3 IU 50000 weekly" in page and MRN not in page
    assert home.entry().sending is None  # looking allows nothing
    for form, status in (({"choice": "send"}, 409), ({"choice": "send", "mark": "ab" * 32}, 409), ({"choice": "other", "mark": out.mark}, 303)):
        assert c.post(url, data=form, headers=POST).status_code == status
        assert home.entry().sending is None
    r = c.post(url, data={"choice": "send", "mark": out.mark}, headers=POST)
    assert r.headers["location"] == "/setup/run/extract?msg=sending_send" and home.entry().approved == out.mark
    assert "Sent the next time you read papers" in c.get("/setup/run/extract").text
    c.post(url, data={"choice": "leave", "mark": out.mark}, headers=POST)
    assert (home.entry().sending, home.entry().approved) == ("leave", None) and "Left out" in c.get("/setup/run/extract").text
    c.post(url, data={"choice": "note", "mark": out.mark}, headers=POST)
    assert home.entry().kept_as_note and "Kept as a local note" in c.get("/setup/run/extract").text


def test_the_check_page_says_what_a_page_leaves_out_and_that_a_picture_isnt_masked(home):
    letter, scan = home.key("letterhead"), home.key("scan")
    sending.set_authors(home.root, {letter: "self", scan: "ai"})
    c = home.client()
    assert "This page holds 1 picture(s)" in c.get(f"/setup/run/extract/check/{letter}").text
    page = c.get(f"/setup/run/extract/check/{scan}").text
    assert "Nothing can be masked on a picture." in page and f"/setup/run/extract/check/{scan}/page/1.jpg" in page
    assert c.get(f"/setup/run/extract/check/{letter}/page/1.jpg").status_code == 404  # sent as text
    first = c.post(f"/setup/run/extract/check/{letter}", data={"choice": "leave"}, headers=POST)
    assert first.headers["location"] == f"/setup/run/extract/check/{scan}?msg=sending_leave"  # on to the next one to check


def test_a_clinics_or_unknown_file_has_no_check_page(home):
    sending.set_authors(home.root, {home.key("digital"): "provider"})
    c = home.client()
    for doc_id in (home.note, home.key("digital"), "0" * 16):
        page = c.get(f"/setup/run/extract/check/{doc_id}").text
        assert "say who wrote it on the New papers page" in page and 'name="choice"' not in page
        assert c.get(f"/setup/run/extract/check/{doc_id}/page/1.jpg").status_code == 404


def test_the_demo_keeps_a_personal_note_without_gemini(home):
    sending.set_authors(home.root, {home.note: "self"})
    sending.decide(home.root, home.note, inventory.KEEP_NOTE)
    state = ServeState(ctx=home.fx.ctx, port=PORT, mode="fixtures")
    assert "Extracted 1 file(s)" in setup_reading.run_extract_action(state, home.fx.cfg)


# ---- reading results from a note -----------------------------------------------------------------------------------


def _kept(home):
    assert home.run(home.note, text_as_note=True).staged == 1
    return home.client(), f"/review/pa/{home.note}/results"


def test_an_approval_from_before_split_names_were_masked_is_asked_for_again(home, monkeypatch):
    home.path.write_text("Address: 12 Oak Lane\n- Springfield, IL 62704\nTSH 2.1\n", encoding="utf-8")
    inventory.write(home.fx.cfg, inventory.scan(home.fx.cfg).inventory)
    home.note = sha256_file(home.path)[:16]
    path = home.root / "private" / "identities.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["profiles"]["pa"]["addresses"].append("12 Oak Lane, Springfield, IL 62704")
    path.write_text(json.dumps(data), encoding="utf-8")
    with monkeypatch.context() as m:
        m.setattr(textdoc, "_split_patterns", lambda terms: [])
        assert "Springfield" in home.allow().lines[1]
    assert home.run().skipped == {sending.CHANGED: 1} and home.fake.calls == []
    out = home.allow()
    assert out.lines == ("Address: [redacted]", "- [redacted]", "TSH 2.1")
    home.run()
    assert home.fake.calls[0].text == textdoc.numbered(list(out.lines))


def test_a_name_over_two_lines_of_a_pdf_page_is_masked_as_shown(home):
    path = home.fx.cfg.raw_roots["pa1"] / "split.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), ["12 Oak Lane", "Springfield, IL 62704", *(f"TSH 2.{n} mIU/L on 2025-03-14" for n in range(12))])
        doc.save(path)
    inventory.write(home.fx.cfg, inventory.scan(home.fx.cfg).inventory)
    masker = textdoc.Masker(["12 Oak Lane, Springfield, IL 62704"], personal=True)
    out = sending.outgoing(path, dataclasses.replace(home.entry(sha256_file(path)[:16]), author="self"), masker)
    lines = out.masked[1].split("\n")
    assert lines[:3] == ["[redacted]", "[redacted]", "TSH 2.0 mIU/L on 2025-03-14"] and "Oak" not in out.masked[1]


def test_reading_a_note_asks_who_wrote_it_first(home, monkeypatch):
    monkeypatch.setattr("diagnoser.cli.make_transcriber", lambda: home.fake)
    c, url = _kept(home)
    page = c.get(url).text
    assert "Say who wrote this document first." in page and 'name="confirm_pages"' not in page
    r = c.post(url, data={"confirm_pages": "1"}, headers=POST)
    assert r.status_code == 422 and "say who wrote this document first" in r.text and home.fake.calls == []


def test_reading_a_personal_note_sends_only_what_the_screen_showed(home, monkeypatch):
    monkeypatch.setattr("diagnoser.cli.make_transcriber", lambda: home.fake)
    c, url = _kept(home)
    page = c.get(url, params={"author": "self"}).text
    mark = re.search(r'name="mark" value="(\w+)"', page)[1]
    assert "Vitamin D3 IU 50000 weekly" in page and "helper.person@example.org" not in page and home.entry().author is None
    form = {"confirm_pages": "1", "author": "self"}
    for bad in (form, form | {"mark": "ab" * 32}, form | {"mark": mark, "author": "ai"}):
        assert c.post(url, data=bad, headers=POST).status_code == 422
    assert home.fake.calls == [] and home.entry().approved is None
    r = c.post(url, data=form | {"mark": mark}, headers=POST)
    assert r.status_code == 303
    for _ in range(500):
        snap = c.get(f"{r.headers['location']}/status").json()
        if snap["status"] != "running":
            break
        time.sleep(0.01)
    assert snap["status"] == "completed", snap
    (request,) = home.fake.calls
    assert "helper.person@example.org" not in request.text and home.entry().approved == mark
    assert home.staged()["record"]["authored_by"] == "self"


# ---- Review, and where the author shows ---------------------------------------------------------------------------


def test_review_changes_the_author_and_a_later_send_goes_by_it(home):
    home.allow(author="ai")
    home.run()
    c = home.client()
    url = f"/review/pa/{home.note}"
    page = c.get(url).text
    assert 'value="ai" checked' in page and "can't be taken back" in page
    form = drawn(home.root, home.note) | {"doc_type": "other", "doc_date": "2025-03-14", "authored_by": "provider", "action": "verify",
            "lab-0-analyte_raw": "TSH", "lab-0-value_num": "2.41", "lab-0-unit_raw": "mIU/L"}
    assert c.post(url, data=form, headers=POST).status_code == 303
    assert (home.entry().author, home.entry().sending, home.entry().approved) == ("provider", None, None)


def test_a_pdf_keeps_its_author_through_review(home):
    doc_id = home.key("digital")
    home.allow(doc_id, "self")
    home.run(doc_id)
    review_save.verify(home.root, "pa", doc_id, {"doc_type": "other", "doc_date": "2025-03-14"}, "desktop")
    verified = json.loads(review_files.verified_path(home.root, "pa", doc_id).read_text(encoding="utf-8"))
    assert verified["authored_by"] == "self"


@pytest.mark.parametrize(("author", "said"), [("ai", "(your note, written with an AI)"), ("self", "(your note)")])
def test_a_personal_documents_rows_say_so(home, author, said):
    home.allow(author=author)
    home.run()
    review_save.verify(home.root, "pa", home.note, {"doc_type": "other", "doc_date": "2025-03-14"}, "desktop")
    rebuild.run_rebuild(home.fx.ctx, home.fx.cfg)
    cites = brief._Cites()
    row = {"doc_id": home.note, "page": None, "line": 6, "line_end": None, "authored_by": author}
    assert cites.label(row).endswith(said) and cites.cited()[0]["authored_by"] == author
    verified = json.loads(review_files.verified_path(home.root, "pa", home.note).read_text(encoding="utf-8"))
    assert [a["basis"] for a in verified["allergies"]] == ["self"]


def test_a_page_added_to_the_brief_says_whose_it_is(home):
    doc_id = home.key("digital")
    with pymupdf.open() as doc:
        doc.new_page()
        front = doc.tobytes()
    for author, said in (("ai", "(your note, written with an AI)"), (None, "p.1")):
        cited = [{"label": "A1", "doc_id": doc_id, "page": 1} | ({"authored_by": author} if author else {})]
        out, appended, _ = brief.append_pages(home.fx.cfg, front, cited)
        with pymupdf.open("pdf", out) as doc:
            assert appended == 1 and next(ln for ln in doc[-1].get_text().splitlines() if ln.startswith("A1 ")).endswith(said)


def test_a_file_that_wont_open_is_refused_in_plain_words(home, monkeypatch):
    sending.set_authors(home.root, {home.note: "self"})
    c, mark = home.client(), home.shown().mark

    def broken(*args):
        raise RuntimeError("cannot open C:/somewhere/private.md")

    monkeypatch.setattr(sending, "outgoing", broken)
    r = c.post(f"/setup/run/extract/check/{home.note}", data={"choice": "send", "mark": mark}, headers=POST)
    assert r.status_code == 422 and "the file couldn&#39;t be read" in r.text and "somewhere" not in r.text and home.entry().sending is None


def test_folder_default_author_persists_and_applies_to_new_files(home):
    folder = inventory.folder_of(home.entry(home.note).path)
    root_tok = home.entry(home.note).root
    # Save folder default via the New papers page form (remember_folder=1)
    c = home.client()
    r = c.post(
        "/setup/run/extract/authors",
        data={
            "root_token": root_tok,
            "folder_name": folder,
            "folder": "provider",
            "remember_folder": "1",
            f"author-{home.note}": "",
        },
        headers=POST,
    )
    assert r.status_code == 303 and "msg=authors_saved" in r.headers["location"]
    assert home.entry(home.note).author == "provider"
    inv = inventory.Inventory.load(home.root / "private" / "inventory.json")
    assert inv.folder_authors[(root_tok, folder)] == "provider"

    # A brand-new file added to the same folder inherits the default on scan+write
    new_file = home.path.parent / "second_clinic_note.md"
    new_file.write_text("TSH 2.5 mIU/L\n", encoding="utf-8", newline="\n")
    inventory.write(home.fx.cfg, inventory.scan(home.fx.cfg).inventory)
    new_id = sha256_file(new_file)[:16]
    assert home.entry(new_id).author == "provider"

    # Individual override is preserved on rescan
    sending.set_authors(home.root, {new_id: "self"})
    inventory.write(home.fx.cfg, inventory.scan(home.fx.cfg).inventory)
    assert home.entry(new_id).author == "self"

    # Folder default "self" assigns author to new files, but NEVER approves sending
    r_upd = c.post(
        "/setup/run/extract/folder-authors",
        data={f"fa-{root_tok}\x1f{folder}": "self"},
        headers=POST,
    )
    assert r_upd.status_code == 303 and "msg=folder_authors_saved" in r_upd.headers["location"]
    personal_file = home.path.parent / "third_self_note.md"
    personal_file.write_text("My note: TSH 2.8\n", encoding="utf-8", newline="\n")
    inventory.write(home.fx.cfg, inventory.scan(home.fx.cfg).inventory)
    personal_id = sha256_file(personal_file)[:16]
    assert home.entry(personal_id).author == "self"
    assert home.entry(personal_id).sending is None
    assert home.entry(personal_id).approved is None
    assert sending.undecided(home.entry(personal_id)) == sending.NOT_APPROVED

    # Clearing the folder default stops auto-assigning future scans without changing existing files
    r_clr = c.post(
        "/setup/run/extract/folder-authors",
        data={f"fa-{root_tok}\x1f{folder}": ""},
        headers=POST,
    )
    assert r_clr.status_code == 303 and "msg=folder_authors_saved" in r_clr.headers["location"]
    fourth = home.path.parent / "fourth_note.md"
    fourth.write_text("Another note\n", encoding="utf-8", newline="\n")
    inventory.write(home.fx.cfg, inventory.scan(home.fx.cfg).inventory)
    fourth_id = sha256_file(fourth)[:16]
    assert home.entry(fourth_id).author is None
    assert home.entry(personal_id).author == "self"


# ---- results from a PDF or a picture kept as a note (serve/results.py) ---------------------------------------------


class Words(fixtures._NoWordsEngine):
    def read(self, png):
        return [Word(w, 0.99, (10 + 120 * i, 10, 110 + 120 * i, 30)) for i, w in enumerate(["Knee", "pain", "since", "March"])]


def kept(home, which, author="self"):
    """A paged document of the owner's, kept on this computer as notes, which then wait on Review."""
    doc_id = home.key(which)
    sending.set_authors(home.root, {doc_id: author})
    sending.decide(home.root, doc_id, inventory.KEEP_NOTE)
    assert home.run(doc_id, engine=Words()).staged == 1 and home.fake.calls == []
    return doc_id


def read_it(home, client, url, monkeypatch, **form):
    """The confirm screen's button with what the screen holds, and the finished task's state (None when it was refused)."""
    monkeypatch.setattr(cli, "make_transcriber", lambda: home.fake)
    monkeypatch.setattr(extract, "make_engine", Words)
    shown = dict(re.findall(r'type="hidden" name="(confirm_pages|author|mark|kept_here)" value="(\w+)"', client.get(url).text))
    r = client.post(url, data=shown | form, headers=POST)
    if r.status_code != 303:
        return r, None
    for _ in range(1000):
        snap = client.get(f"{r.headers['location']}/status").json()
        if snap["status"] != "running":
            return r, snap
        time.sleep(0.01)
    pytest.fail("the reading didn't finish")


@pytest.mark.parametrize("which", ["letterhead", "scan"])
def test_a_paged_note_is_read_for_results_as_it_was_shown(home, monkeypatch, which):
    doc_id = kept(home, which)
    note = home.staged(doc_id)["record"]["notes"]
    c, url = home.client(), f"/review/pa/{doc_id}/results"
    assert "Read results from this</a> Sends its pages to Gemini" in c.get(f"/review/pa/{doc_id}").text
    page = c.get(url).text
    assert "Send 1 page to Gemini" in page and extract.estimate(1) in page and "a text document counts as one" not in page
    picture = c.get(f"{url}/page/1.jpg")
    if which == "scan":
        assert "Nothing can be masked on a picture" in page and f'src="{url}/page/1.jpg"' in page and "scans badly" in page
        assert picture.status_code == 200 and picture.headers["content-type"] == "image/jpeg"
    else:
        assert OWNER not in page.split("What Gemini would get")[1] and "[redacted]" in page and picture.status_code == 404
    home.fake.calls.clear()
    _, snap = read_it(home, c, url, monkeypatch)
    assert snap["status"] == "completed", snap
    sent = home.fake.calls[0]
    if which == "scan":
        assert sent.pages[0].image == picture.content and not sent.pages[0].text_layer
    else:
        assert sent.pages[0].image is None and OWNER not in sent.pages[0].text_layer
    staging = home.staged(doc_id)
    assert [n["text"] for n in staging["record"]["notes"]] == [note[0]["text"], "A made-up line."]
    assert staging["reading"]["carried"] == len(note) and staging["record"]["authored_by"] == "self"
    review_screen.screen(home.root, "pa", doc_id, cfg=home.fx.cfg)
    c.post(f"{url}/set-aside", headers=POST)
    assert home.staged(doc_id)["record"]["notes"] == note
    if which == "letterhead":
        assert "its reply is kept" in c.get(url).text  # reading it again is free
        before = len(home.fake.calls)
        assert read_it(home, c, url, monkeypatch)[1]["status"] == "completed" and len(home.fake.calls) == before


def test_a_verified_paged_note_stays_in_force_and_is_never_auto_read(home, monkeypatch):
    doc_id = kept(home, "digital")
    review_save.verify(home.root, "pa", doc_id, {"doc_type": "letter", "doc_date": "2025-03-14", "authored_by": "self"}, "desktop")
    (item,) = [d for d in note_reading.verified_notes(home.root) if d["doc_id"] == doc_id]
    assert item["doc_type"] == "letter"
    c, url = home.client(), f"/review/pa/{doc_id}/results"
    assert f'href="{url}"' in c.get("/review").text and f'href="{url}"' in c.get(f"/review/pa/{doc_id}/rows").text
    monkeypatch.setattr(extract, "_maybe_auto_read", lambda *a, **k: pytest.fail("a note's reading is checked by its owner"))
    c.post("/setup/auto-read", data={"auto_read_digital_labs": "on"}, headers=POST)
    assert home.fx.ctx.load().auto_read_digital_labs
    # A clinic's, by the owner's newer word: sent as it is, after the page says so.
    page = c.get(url, params={"author": "provider"}).text
    assert "the pages themselves go to Google's Gemini" in page and 'name="mark"' not in page
    _, snap = read_it(home, c, url, monkeypatch, author="provider", mark="")
    assert snap["status"] == "completed", snap
    assert home.fake.calls[0].pages[0].image
    assert home.staged(doc_id)["status"] == review_words.REOPENED
    assert json.loads(review_files.verified_path(home.root, "pa", doc_id).read_text(encoding="utf-8"))["revision"] == 1


def test_a_paged_note_goes_nowhere_when_the_form_isnt_what_was_shown(home, monkeypatch):
    doc_id = kept(home, "letterhead")
    c, url = home.client(), f"/review/pa/{doc_id}/results"
    home.fake.calls.clear()
    for form in ({"mark": "f" * 64}, {"confirm_pages": "7"}, {"author": ""}):
        r, snap = read_it(home, c, url, monkeypatch, **form)
        assert (r.status_code, snap) == (422, None) and "Nothing was sent" in r.text
    monkeypatch.setattr(extract, "page_ceiling", lambda cfg: 0)
    assert "This can't be read for results: it is over 0 pages" in c.get(url).text
    r = c.post(url, data={"confirm_pages": "1", "author": "self"}, headers=POST)
    assert r.status_code == 422 and home.fake.calls == []


# ---- what the New papers page showed is what goes, or nothing does ------------------------------------------------


def _shown_fields(c):
    page = c.get("/setup/run/extract").text
    return {n: re.search(rf'name="{n}" value="([^"]*)"', page).group(1) for n in ("shown_pages", "shown_files", "shown_second_model")}


def _action(home, **kw):
    state = ServeState(ctx=home.fx.ctx, port=PORT, mode="real")
    return setup_reading.run_extract_action(state, home.fx.ctx.load(), home.fake, **kw)


def _after_the_check(monkeypatch, act):
    real = setup_reading.check_extract_pages

    def check(*a, **k):
        real(*a, **k)
        act()

    monkeypatch.setattr(setup_reading, "check_extract_pages", check)


@pytest.mark.parametrize("batch", [{}, {"file_type": "pdf"}, {"batch_limit": 3}])
def test_a_file_made_ready_after_the_check_isnt_sent(home, monkeypatch, batch):
    digital, scan = home.key("digital"), home.key("scan")
    sending.set_authors(home.root, {digital: "provider"})
    _after_the_check(monkeypatch, lambda: sending.set_authors(home.root, {scan: "provider"}))
    _action(home, **batch)
    assert [r.sha256[:16] for r in home.fake.calls] == [digital]


def test_a_checked_batch_doesnt_read_a_staged_file_again(home, monkeypatch):
    digital = home.key("digital")
    sending.set_authors(home.root, {digital: "provider"})
    other = Fake({}, model="another-model")  # its reply isn't in this model's cache
    _after_the_check(monkeypatch, lambda: extract.run_extract(home.fx.cfg, other, [digital], engine=fixtures._NoWordsEngine()))
    _action(home, batch_limit=3)
    assert len(other.calls) == 1 and home.fake.calls == []


@pytest.mark.parametrize("url", ["/setup/run/extract", "/setup/tasks/extract"])
@pytest.mark.parametrize("change", ["clinic now", "approval", "privacy list"])
def test_a_file_that_would_go_another_way_than_the_page_said_isnt_sent(home, monkeypatch, url, change):
    from diagnoser import cli

    digital = home.key("digital")
    if change == "privacy list":
        sending.set_authors(home.root, {home.note: "provider"})
    else:
        home.allow(digital)
    monkeypatch.setattr(cli, "make_transcriber", lambda: home.fake)
    c = home.client()
    fields = _shown_fields(c)
    assert "as you checked it" in c.get("/setup/run/extract").text or change == "privacy list"
    if change == "clinic now":  # in another tab: it would go as its raw page
        sending.set_authors(home.root, {digital: "provider"})
    elif change == "approval":  # looked at again under a longer list, and allowed: other text than this page promised
        home.hide("TSH")
        home.allow(digital)
    else:
        home.hide("Vitamin Testperson")
    r = c.post(url, data=fields, headers=POST | ({"Accept": "application/json"} if "tasks" in url else {}))
    assert "another way than this page said" in r.text and home.fake.calls == []
    again = _shown_fields(c)  # the new page's promise is another, and holds
    assert again["shown_files"] != fields["shown_files"]
    shown = setup_reading.parse_shown(again["shown_pages"], again["shown_second_model"], again["shown_files"])
    _action(home, shown=shown)
    assert len(home.fake.calls) == 1


@pytest.mark.parametrize("when", ["after the check", "during the run"])
def test_the_promise_holds_through_the_run(home, monkeypatch, when):
    digital, scan = home.key("digital"), home.key("scan")
    for d in (digital, scan):
        home.allow(d)

    def both_a_clinics():
        sending.set_authors(home.root, {digital: "provider", scan: "provider"})

    if when == "after the check":
        _after_the_check(monkeypatch, both_a_clinics)
    else:
        home.fake = Meanwhile(both_a_clinics)
    with pytest.raises(setup_reading.NotAllRead):  # and the page says that nothing was read
        _action(home)
    assert len(home.fake.calls) == (0 if when == "after the check" else 1)
    assert all(r.author == "self" for r in home.fake.calls)


def test_a_longer_privacy_list_during_the_run_stops_the_next_clinics_text(home):
    other = home.path.with_name("other.md")
    other.write_text(NOTE + "Another line\n", encoding="utf-8", newline="\n")
    inventory.write(home.fx.cfg, inventory.scan(home.fx.cfg).inventory)
    sending.set_authors(home.root, {home.note: "provider", sha256_file(other)[:16]: "provider"})
    home.fake = Meanwhile(lambda: home.hide("Vitamin Testperson"))
    with pytest.raises(setup_reading.NotAllRead) as stop:
        _action(home)
    assert len(home.fake.calls) == 1 and (stop.value.read, stop.value.total) == (1, 2)
    assert "changed since: press Add new papers" in str(stop.value) and stop.value.fix.href == "/setup#checklist"


def test_ticking_keep_here_isnt_refused_for_texts_the_page_asked_about(home):
    """A text nobody gave an author isn't named, and stays on this computer: no loop of refusals."""
    sending.set_authors(home.root, {home.key("digital"): "provider"})
    c = home.client()
    f = _shown_fields(c)
    shown = setup_reading.parse_shown(f["shown_pages"], f["shown_second_model"], f["shown_files"])
    assert home.note not in shown.files
    _action(home, shown=shown, text_as_note=True)
    assert home.staged()["record"]["notes"] and [r.text for r in home.fake.calls] == [None]


def test_unticking_keep_here_on_an_open_page_sends_nothing(home):
    """The page said the text stays here as a note; the box unticked before pressing the button doesn't send it."""
    sending.set_authors(home.root, {home.note: "provider", home.key("digital"): "provider"})
    page = home.client().get("/setup/run/extract?text_as_note=1").text
    assert "nothing is sent until you have seen what would go" in page
    f = {n: re.search(rf'name="{n}" value="([^"]*)"', page).group(1)
         for n in ("shown_pages", "shown_files", "shown_second_model", "shown_note")}
    shown = setup_reading.parse_shown(f["shown_pages"], f["shown_second_model"], f["shown_files"], note=f["shown_note"])
    with pytest.raises(setup_reading.PagesChanged) as refused:
        _action(home, shown=shown, text_as_note=False)
    assert "was unticked since" in str(refused.value) and "text_as_note=1" not in refused.value.href
    assert home.fake.calls == [] and not extract.is_staged(home.root, home.note)
    _action(home, shown=shown, text_as_note=True)  # as the page said: the text stays here
    assert home.staged()["record"]["notes"] and None in [r.text for r in home.fake.calls]
    assert 'name="shown_note"' not in home.client().get("/setup/run/extract?text_as_note=").text


# ---- the folder's remembered answer --------------------------------------------------------------------------------


def test_an_author_assumed_from_the_folder_is_said_beside_the_file_and_can_be_changed(home):
    c = home.client()
    said = "assumed from your answer for this folder"
    sending.set_authors(home.root, {home.note: "provider"})
    sending.set_folder_author(home.root, "pa1", "notes", "provider")
    assert said not in c.get("/setup/run/extract").text  # the owner answered for this one
    new = home.path.with_name("later.md")
    new.write_text(NOTE + "A later line\n", encoding="utf-8", newline="\n")
    inventory.write(home.fx.cfg, inventory.scan(home.fx.cfg).inventory)
    inventory.write(home.fx.cfg, inventory.scan(home.fx.cfg).inventory)  # a second look forgets nothing
    later = sha256_file(new)[:16]
    page = c.get("/setup/run/extract").text
    row = page[page.rindex('<span class="path">later.md'):].split("</tr>")[0]
    assert page.count(said) == 1 and said in row and "A clinic, lab or pharmacy" in row and 'href="#change-authors"' in row
    assert 'id="change-authors"' in page and f'name="author-{later}"' in page[page.index('id="change-authors"'):]
    c.post("/setup/run/extract/authors", data={f"author-{later}": "provider"}, headers=POST)  # confirmed as it is
    assert home.entry(later).author == "provider" and said not in c.get("/setup/run/extract").text


def test_the_check_pages_lead_back_by_the_pages_name(home):
    sending.set_authors(home.root, {home.note: "self"})
    page = home.client().get(f"/setup/run/extract/check/{home.note}").text
    assert "Back to New papers" in page and "Extract new files" not in page
