"""Who wrote a document, and the owner's word before a personal one is sent (sending.py, PLAN §6.6), on synthetic data only."""

import dataclasses
import json
import re
import time

import pytest
from fastapi.testclient import TestClient

from diagnoser import brief, extract, fixtures, inventory, rebuild, review, sending, setup_page, textdoc, transcribe
from diagnoser.errors import UserError
from diagnoser.fixtures import ADDRESS, MRN, OWNER, PHONE, SPOUSE
from diagnoser.inventory import sha256_file
from diagnoser.serve.app import ServeState, create_app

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
        return sending.outgoing(self.file(doc_id), dataclasses.replace(entry, author=author or entry.author), setup_page.personal_masker(self.root))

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
def home(fx):
    return Home(fx)


# ---- nothing goes without the owner's word -------------------------------------------------------------------------


def test_a_scan_never_says_who_wrote_a_file(home):
    entries = inventory.Inventory.load(home.root / "private" / "inventory.json").entries.values()
    assert entries and all((e.author, e.sending, e.approved) == (None, None, None) for e in entries)


def test_no_file_without_an_author_is_sent_by_any_path(home):
    owners = inventory.root_owners(home.root)
    unread = setup_page.unread_documents(home.root, inventory.Inventory.load(home.root / "private" / "inventory.json"))
    pending = [e.doc_id for e in unread if inventory.profile_of(e, owners)]
    assert {home.note, home.key("digital"), home.key("scan")} <= set(pending)
    rep = home.run(*pending)
    assert (rep.staged, rep.skipped) == (0, {sending.NO_AUTHOR: len(pending)})
    assert extract.run_extract(home.fx.cfg, home.fake, None, engine=fixtures._NoWordsEngine()).skipped[sending.NO_AUTHOR] == len(pending)
    plan = extract.dry_run(home.fx.cfg, transcribe.DEFAULT_MODEL)
    assert plan.pages == 0 and plan.skipped[sending.NO_AUTHOR] == len(pending)
    ids, preview = setup_page.select_extract_candidates(home.fx.cfg, batch_limit=10)
    assert ids == [] and preview.total_ready == 0
    assert setup_page.preview_extract(home.fx.cfg).skipped["nobody has said who wrote it"] == len(pending)
    state = ServeState(ctx=home.fx.ctx, port=PORT, mode="real")
    assert "No new files were read" in setup_page.run_extract_action(state, home.fx.cfg, home.fake)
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
    ids, _ = setup_page.select_extract_candidates(home.fx.cfg, batch_limit=10)
    preview = setup_page.preview_extract(home.fx.cfg)
    assert sorted(ids) == sorted([home.note, home.key("digital")])
    assert (preview.kept_notes, preview.uses_gemini_count, preview.pages, preview.skipped["left out by you"]) == (2, 0, 0, 1)
    home.fake = None  # no transcriber at all
    rep = home.run(home.note, home.key("digital"), home.key("scan"))
    assert (rep.staged, rep.skipped) == (2, {sending.LEFT_OUT: 1})
    for doc_id in (home.note, home.key("digital")):
        record = home.staged(doc_id)["record"]
        assert record["authored_by"] == "self" and record["notes"] and "lab_results" not in record
        assert not any(s in json.dumps(record, ensure_ascii=False) for s in SECRETS)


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


# ---- the pages -----------------------------------------------------------------------------------------------------


def test_the_extract_page_asks_who_wrote_each_file_by_folder(home):
    c = home.client()
    page = c.get("/setup/run/extract").text
    assert "Who wrote each file?" in page and f'name="author-{home.note}"' in page and "nobody has said who wrote it" in page
    assert "wait for you on Extract new files" in c.get("/setup").text
    scan, digital = home.key("scan"), home.key("digital")
    r = c.post("/setup/run/extract/authors", data={"folder": "provider", f"author-{home.note}": "self", f"author-{digital}": "", f"author-{scan}": "someone"}, headers=POST)
    assert r.headers["location"] == "/setup/run/extract?msg=authors_saved#authors"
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
    assert r.headers["location"] == "/setup/run/extract?msg=sending_send#authors" and home.entry().approved == out.mark
    assert "Sent at the next extract" in c.get("/setup/run/extract").text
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
        assert "say who wrote it on the Extract page" in page and 'name="choice"' not in page
        assert c.get(f"/setup/run/extract/check/{doc_id}/page/1.jpg").status_code == 404


def test_the_demo_keeps_a_personal_note_without_gemini(home):
    sending.set_authors(home.root, {home.note: "self"})
    sending.decide(home.root, home.note, inventory.KEEP_NOTE)
    state = ServeState(ctx=home.fx.ctx, port=PORT, mode="fixtures")
    assert "Extracted 1 file(s)" in setup_page.run_extract_action(state, home.fx.cfg)


# ---- reading results from a note -----------------------------------------------------------------------------------


def _kept(home):
    assert home.run(home.note, text_as_note=True).staged == 1
    return home.client(), f"/review/pa/{home.note}/results"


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
    form = {"doc_type": "other", "doc_date": "2025-03-14", "authored_by": "provider", "action": "verify",
            "lab-0-analyte_raw": "TSH", "lab-0-value_num": "2.41", "lab-0-unit_raw": "mIU/L"}
    assert c.post(url, data=form, headers=POST).status_code == 303
    assert (home.entry().author, home.entry().sending, home.entry().approved) == ("provider", None, None)


def test_a_pdf_keeps_its_author_through_review(home):
    doc_id = home.key("digital")
    home.allow(doc_id, "self")
    home.run(doc_id)
    review.verify(home.root, "pa", doc_id, {"doc_type": "other", "doc_date": "2025-03-14"}, "desktop")
    verified = json.loads(review.verified_path(home.root, "pa", doc_id).read_text(encoding="utf-8"))
    assert verified["authored_by"] == "self"


@pytest.mark.parametrize(("author", "said"), [("ai", "(your note, written with an AI)"), ("self", "(your note)")])
def test_a_personal_documents_rows_say_so(home, author, said):
    home.allow(author=author)
    home.run()
    review.verify(home.root, "pa", home.note, {"doc_type": "other", "doc_date": "2025-03-14"}, "desktop")
    rebuild.run_rebuild(home.fx.ctx, home.fx.cfg)
    cites = brief._Cites()
    row = {"doc_id": home.note, "page": None, "line": 6, "line_end": None, "authored_by": author}
    assert cites.label(row).endswith(said) and cites.cited()[0]["authored_by"] == author
    verified = json.loads(review.verified_path(home.root, "pa", home.note).read_text(encoding="utf-8"))
    assert [a["basis"] for a in verified["allergies"]] == ["self"]
