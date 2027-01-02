"""A paper whose reading came back unusable: New papers lists it as not read, with the one button that sends it again, and no
run that left it says there is nothing new. Synthetic papers and a fake AI reader only."""

import json
import re
import time
from html import unescape

import pytest
from conftest import pressed
from test_add_new_papers import JSON_POST, POST, _client, _only, _scan
from test_extract import RECORDINGS
from test_read_results_from_note import Doc

from diagnoser import cli, extract, inventory, keystore, setup_papers, setup_reading, transcribe
from diagnoser.inventory import sha256_file

SAID = "The AI reader answered, but its answer couldn't be used."
MONEY = f"{SAID} Sending a paper again may cost money again."
CHANGED = "This list has changed. Look at it again before sending."
UNUSABLE = {"not": "the contract"}


class Papers:
    """Two papers from a lab in pa's folder, and an AI reader that gives what `answers` holds for each."""

    def __init__(self, fx, monkeypatch):
        letters = {name: fx.files[key].read_bytes() for name, key in (("one", "digital"), ("two", "letterhead"))}
        self.fx, self.cfg = fx, _only(fx)
        self.good, self.paths = {}, {}
        for (name, data), reply in zip(letters.items(), (RECORDINGS["digital"], RECORDINGS["letterhead"]), strict=True):
            path = self.paths[name] = self.cfg.raw_roots["pa1"] / f"{name}.pdf"
            path.write_bytes(data)
            self.good[sha256_file(path)] = reply
        _scan(self.cfg)
        self.reader = transcribe.FakeTranscriber(dict.fromkeys(self.good, UNUSABLE), model=transcribe.DEFAULT_MODEL)
        monkeypatch.setattr(cli, "make_transcriber", lambda: self.reader)
        monkeypatch.setattr(keystore, "has_gemini_key", lambda: True)
        self.state, self.client = _client(fx)

    @property
    def sent(self) -> int:
        return len(self.reader.calls)

    def page(self) -> str:
        return self.client.get("/setup/run/extract").text

    def words(self, r) -> str:
        return " ".join(unescape(re.sub(r"<[^>]+>", " ", r.text)).split())

    def read(self):
        """The page's ordinary button."""
        return self.client.post("/setup/run/extract", data=pressed(self.client), headers=POST)

    def form(self) -> dict[str, str]:
        section = re.search(r'<section id="send-again".*?</section>', self.page(), re.DOTALL)[0]
        section = section[section.index('<form method="post" action="/setup/run/extract" '):]  # past the buttons that keep one paper here
        assert section.count("<button") == 1
        return {n: unescape(v) for n, v in re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', section)}

    def again(self, **changed):
        return self.client.post("/setup/run/extract", data=self.form() | changed, headers=POST)


@pytest.fixture
def papers(fx, monkeypatch):
    return Papers(fx, monkeypatch)


def test_a_paper_whose_answer_couldnt_be_used_is_sent_again_by_its_button_alone(papers):
    old_page = pressed(papers.client)
    r = papers.read()
    said = papers.words(r)
    assert r.status_code == 422 and papers.sent == 2
    assert f"None of the 2 papers were read. {SAID} New papers has a button to send such a paper again. Sending a paper again may cost money again." in said
    assert 'href="/setup/run/extract?look=again"' in r.text and "nothing new to review" not in said

    page = papers.page()  # the way out, in the page's own words, and no command
    assert "Not read: the AI reader's answer couldn't be used" in unescape(page) and MONEY in unescape(page)
    assert "one.pdf" in page and "two.pdf" in page and ">Send these 2 papers again</button>" in page
    assert "extract &lt;" not in page and "Yes, read these papers" not in page and "Nothing new to read" not in page
    assert "New papers, for everybody: 2 can be read now" in papers.client.get("/").text  # and Home leads to it
    # Looking, and the ordinary button of a page that was open, send nothing.
    r = papers.client.post("/setup/run/extract", data=old_page, headers=POST)
    said = papers.words(r)
    assert papers.sent == 2 and r.status_code == 422 and SAID in said and "nothing new to review" not in said

    r = papers.again()  # the second press: refused again
    assert papers.sent == 4 and r.status_code == 422 and f"None of the 2 papers were read. {SAID}" in papers.words(r)
    r = papers.again()  # the third: refused once more, and still offered
    assert papers.sent == 6 and r.status_code == 422 and ">Send these 2 papers again</button>" in papers.page()
    papers.reader.replies.update(papers.good)
    r = papers.again()  # then a good answer
    assert papers.sent == 8 and r.status_code < 400 and "ready for your review" in papers.words(papers.client.get("/setup")) + papers.words(r)
    assert all(extract.is_staged(papers.fx.data_root, sha[:16]) for sha in papers.good)
    assert 'id="send-again"' not in papers.page()


def test_one_paper_is_one_and_a_new_one_isnt_sent_with_it(papers):
    first, second = papers.good
    papers.reader.replies[second] = papers.good[second]
    assert "1 of 2 papers was read, and 1 was not. The AI reader answered" in papers.words(papers.read())
    new = papers.cfg.raw_roots["pa1"] / "three.pdf"
    new.write_bytes(papers.paths["one"].read_bytes() + b"\n%new\n")
    _scan(papers.cfg)
    page = papers.page()
    assert ">Send this paper again</button>" in page and "Yes, read these papers" in page
    assert page.index("Yes, read these papers") < page.index('id="send-again"')  # new papers first
    papers.reader.replies[first] = papers.good[first]
    before = papers.sent
    papers.again()
    assert [c.sha256 for c in papers.reader.calls[before:]] == [first]
    assert "Yes, read these papers" in papers.page()  # the new one still waits for its own press


@pytest.mark.parametrize("choice", [{"file_type": "pdf"}, {"batch_limit": "3"}, {}])
def test_no_run_that_left_such_papers_says_there_is_nothing_new(papers, choice):
    papers.read()
    with pytest.raises(setup_reading.NotAllRead) as stop:
        setup_reading.run_extract_action(papers.state, papers.cfg, papers.reader, file_type=choice.get("file_type", "all"),
                                      batch_limit=int(choice["batch_limit"]) if "batch_limit" in choice else None)
    assert str(stop.value).startswith(f"No papers were read. {SAID}") and stop.value.fix.href == "/setup/run/extract?look=again"
    assert papers.sent == 2


def test_the_same_limits_and_questions_hold_when_a_paper_goes_again(papers, monkeypatch):
    papers.read()
    form = papers.form()
    # The pages it named: a page without them, or that names fewer files, sends nothing.
    assert papers.client.post("/setup/run/extract", data={"file_type": "again"}, headers=POST).status_code == 422
    assert papers.again(shown_files=form["shown_files"].split()[0]).status_code == 422
    assert papers.sent == 2
    # The machine's limit of pages: only with the box ticked for this count.
    cfg = papers.fx.ctx.load()
    cfg.extract_page_ceiling = 1
    papers.fx.ctx.save(cfg)
    page = papers.page()
    tick = re.search(r'name="confirm_pages" value="(\d+)"', page)[1]
    r = papers.again()
    assert r.status_code == 422 and "over this machine" in papers.words(r) and papers.sent == 2
    assert 'href="/setup/run/extract?look=again"' in r.text
    papers.again(confirm_pages=tick)
    assert papers.sent == 4
    # The key: without one there is no button, and the page says where to add it.
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: False)
    section = re.search(r'<section id="send-again".*?</section>', papers.page(), re.DOTALL)[0]
    assert "again</button>" not in section and 'href="/setup#gemini-key"' in section


@pytest.mark.asks_author
def test_a_paper_that_waits_for_an_answer_isnt_sent_again_before_it(papers):
    from diagnoser import sending

    ids = {sha[:16]: "provider" for sha in papers.good}
    sending.set_authors(papers.fx.data_root, ids)
    papers.read()
    form = papers.form()
    path = papers.fx.data_root / "private" / "inventory.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for doc_id in ids:
        data["documents"][doc_id]["author"] = None
    path.write_text(json.dumps(data), encoding="utf-8")
    section = re.search(r'<section id="send-again".*?</section>', papers.page(), re.DOTALL)[0]
    assert "<button" not in section and "nobody has said who wrote it" in section and SAID in unescape(section)
    r = papers.client.post("/setup/run/extract", data=form, headers=POST)
    assert r.status_code == 422 and CHANGED in papers.words(r) and papers.sent == 2


def test_a_text_says_that_it_goes_masked_even_where_notes_are_kept_here(papers, monkeypatch):
    note = papers.cfg.raw_roots["pa1"] / "note.md"
    note.write_text("# Synthetic letter\nTSH 2.0 mIU/L\n", encoding="utf-8")
    papers.reader.replies[sha256_file(note)] = UNUSABLE
    _scan(papers.cfg)
    papers.read()
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: False)  # then the page offers to keep texts as notes
    section = re.search(r'<section id="send-again".*?</section>', papers.page(), re.DOTALL)[0]
    assert "note.md" in section and "1 page, with listed names masked" in section and "Kept on this computer" not in section


def test_the_button_runs_as_a_task_with_its_progress(papers):
    papers.read()
    papers.reader.replies.update(papers.good)
    r = papers.client.post("/setup/tasks/extract", data=papers.form(), headers=JSON_POST)
    assert r.status_code == 202, r.text
    for _ in range(1000):
        snap = papers.client.get(r.json()["status_url"], headers=JSON_POST).json()
        if snap["status"] != "running" and not papers.state.run_lock.locked():
            break
        time.sleep(0.01)
    assert snap["status"] == "completed" and papers.sent == 4


def _during(papers, monkeypatch, happens):
    """Something that happens while the AI reader reads the first paper. Returns the two papers' ids, in the order they go."""
    ids = sorted(sha[:16] for sha in papers.good)
    real, done = papers.reader.transcribe, []

    def transcribe_(request):
        reply = real(request)
        if not done:
            done.append(happens(ids[1]))
        return reply

    monkeypatch.setattr(papers.reader, "transcribe", transcribe_)
    return ids


def _task(papers, form) -> dict:
    r = papers.client.post("/setup/tasks/extract", data=form, headers=JSON_POST)
    assert r.status_code == 202, r.text
    for _ in range(1000):
        snap = papers.client.get(r.json()["status_url"], headers=JSON_POST).json()
        if snap["status"] != "running" and not papers.state.run_lock.locked():
            return snap
        time.sleep(0.01)
    raise AssertionError("the task didn't end")


def test_one_form_sends_at_most_once(papers):
    papers.read()
    form = papers.form()
    def post():
        return papers.client.post("/setup/run/extract", data=form, headers=POST)
    post()
    assert papers.sent == 4  # the same unusable answers came back
    for _ in range(3):
        r = post()
        assert r.status_code == 422 and CHANGED in papers.words(r) and papers.sent == 4
        assert 'href="/setup/run/extract?look=again"' in r.text and ">Look at the list again<" in r.text
    r = papers.client.post("/setup/tasks/extract", data=form, headers=JSON_POST)
    assert r.status_code == 422 and papers.sent == 4 and not papers.state.run_lock.locked()
    assert r.json() == {"error": CHANGED, "fixes": [{"label": "Look at the list again", "href": "/setup/run/extract?look=again", "method": "get"}]}
    fresh = papers.form()  # a new look is good for one more, as a task too
    assert _task(papers, fresh)["status"] == "failed" and papers.sent == 6
    assert papers.client.post("/setup/tasks/extract", data=fresh, headers=JSON_POST).status_code == 422 and papers.sent == 6


def test_a_form_whose_run_got_no_answer_at_all_is_used_too(papers, monkeypatch):
    papers.read()
    form, tries = papers.form(), []

    def broke_off(request):  # it may have been charged, and the kept answers are as they were
        tries.append(request.sha256)
        raise transcribe.GeminiError("synthetic", "network")

    monkeypatch.setattr(papers.reader, "transcribe", broke_off)
    papers.client.post("/setup/run/extract", data=form, headers=POST)
    assert len(tries) == 2
    assert CHANGED in papers.words(papers.client.post("/setup/run/extract", data=form, headers=POST)) and len(tries) == 2
    papers.again()
    assert len(tries) == 4


def test_a_kept_answer_that_changed_elsewhere_makes_the_form_old(papers):
    papers.read()
    form = papers.form()
    path = next((papers.fx.data_root / "staging").glob(f"*/{next(iter(papers.good))[:16]}.json"))
    staging = json.loads(path.read_text(encoding="utf-8"))
    [slot] = [s for s in staging["transcripts"] if s.startswith(transcribe.REJECTED)]
    staging["transcripts"][slot]["reply"] = {"another": "answer"}
    path.write_text(json.dumps(staging), encoding="utf-8")
    r = papers.client.post("/setup/run/extract", data=form, headers=POST)
    assert r.status_code == 422 and CHANGED in papers.words(r) and papers.sent == 2


def test_two_quick_presses_send_once(papers, monkeypatch):
    papers.read()
    form, during = papers.form(), []
    _during(papers, monkeypatch, lambda _doc: during.append(papers.client.post("/setup/tasks/extract", data=form, headers=JSON_POST).status_code))
    _task(papers, form)
    assert during == [409] and papers.sent == 4


def test_the_link_back_shows_the_list_first_and_is_no_jump_within_the_old_page(papers):
    papers.read()
    new = papers.cfg.raw_roots["pa1"] / "three.pdf"
    new.write_bytes(papers.paths["one"].read_bytes() + b"\n%new\n")
    _scan(papers.cfg)
    assert "#" not in setup_reading._SEND_AGAIN.href  # a browser that is on New papers would only scroll
    page = papers.client.get(setup_reading._SEND_AGAIN.href).text
    assert page.index('id="send-again"') < page.index("Yes, read these papers") and page.count('id="send-again"') == 1


def _verified(papers, doc_id):
    folder = papers.fx.data_root / "verified" / "pa"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{doc_id}.json").write_text(json.dumps({"doc_id": doc_id, "source_kind": "digital", "doc_type": "lab_report",
                                                       "doc_date": "2025-05-01", "pages": 1, "lab_results": []}), encoding="utf-8")


ELSEWHERE = "1 was already read in the meantime."


@pytest.mark.parametrize("answer", ["good", "unusable", "quota"])
def test_a_paper_read_on_another_computer_meanwhile_is_no_failure(papers, monkeypatch, answer):
    papers.read()
    if answer == "good":
        papers.reader.replies.update(papers.good)

    def happens(doc_id):
        _verified(papers, doc_id)
        if answer == "quota":
            raise transcribe.GeminiError("synthetic", transcribe.QUOTA_REACHED, 429)

    _during(papers, monkeypatch, happens)
    snap = _task(papers, papers.form())
    said = snap["error"] or snap["message"]
    assert papers.sent == 3 and ELSEWHERE in said and "Something went wrong" not in said and "skipped" not in said
    if answer == "good":
        assert snap["status"] == "completed" and said.startswith("Extracted 1 file(s)") and (snap["done"], snap["total"]) == (1, 1)
    else:
        assert snap["status"] == "failed" and said.startswith("The paper wasn't read.") and (snap["done"], snap["total"]) == (0, 1)
        assert ("reached its limit" if answer == "quota" else SAID) in said
    assert 'id="send-again"' not in papers.page() if answer == "good" else ">Send this paper again</button>" in papers.page()


def test_the_words_for_papers_read_elsewhere():
    def run(staged, *unread):
        rep = extract.ExtractReport(staged=staged, to_read=staged + len(unread))
        for why in unread:
            rep.skip("d" * 16, why)
        return rep, setup_reading._not_all_read(rep, "")

    both = (extract.ALREADY_VERIFIED, extract.ALREADY_STAGED)
    assert run(1, *both)[1] is None and run(0, *both)[1] is None  # nothing was left unread
    assert setup_reading._read_elsewhere(run(0, *both)[0]) == " 2 were already read in the meantime."
    stop = run(1, *both, "Gemini's reply wasn't JSON")[1]
    assert str(stop) == ("1 of 2 papers was read, and 1 was not. Something went wrong while reading it. Try again. If it says the same, ask the person who "
                         "set this up. 2 were already read in the meantime. What was read is ready for your review. The rest stay on the list, "
                         "so nothing is lost.")
    assert (stop.read, stop.total) == (1, 2)


def test_when_every_paper_was_read_elsewhere_nothing_went_wrong(papers, monkeypatch):
    papers.read()
    before = papers.sent
    real = extract.Batch.hold

    def hold(self, ids):  # after the run chose its papers, and before the first one goes
        for doc_id in ids:
            _verified(papers, doc_id)
        return real(self, ids)

    monkeypatch.setattr(extract.Batch, "hold", hold)
    snap = _task(papers, papers.form())
    assert snap["status"] == "completed" and papers.sent == before
    assert snap["message"].startswith("No papers were read. 2 were already read in the meantime.") and "skipped" not in snap["message"]


@pytest.mark.parametrize("both", [False, True])
def test_a_paper_set_aside_after_the_page_opened_isnt_sent(papers, both):
    from diagnoser import sending

    papers.read()
    form, ids = papers.form(), sorted(sha[:16] for sha in papers.good)
    for doc_id in ids if both else ids[:1]:
        assert sending.decide(papers.fx.data_root, doc_id, inventory.LEAVE_OUT, author="self")
    r = papers.client.post("/setup/run/extract", data=form, headers=POST)
    assert r.status_code == 422 and CHANGED in papers.words(r) and papers.sent == 2
    if both:
        assert "<button" not in (re.search(r'<section id="send-again".*?</section>', papers.page(), re.DOTALL) or [""])[0]
        return
    papers.again()  # the list as it is now: the other one alone
    assert [c.sha256[:16] for c in papers.reader.calls[2:]] == ids[1:]


@pytest.mark.parametrize("cut", ["limit", "cancel"])
def test_a_run_cut_off_halfway_leaves_the_rest_for_a_new_press(papers, monkeypatch, cut):
    papers.read()
    form, real = papers.form(), papers.reader.transcribe
    papers.reader.replies.update(papers.good)
    tries = []

    def cut_off(request):
        tries.append(request.sha256[:16])
        if len(tries) == 2:
            raise transcribe.Cancelled if cut == "cancel" else transcribe.GeminiError("synthetic", transcribe.QUOTA_REACHED, 429)
        return real(request)

    monkeypatch.setattr(papers.reader, "transcribe", cut_off)
    snap = _task(papers, form)
    assert len(tries) == 2 and snap["status"] == ("cancelled" if cut == "cancel" else "failed")
    assert "Something went wrong" not in (snap["error"] or "")
    if cut == "limit":
        assert snap["error"].startswith("1 of 2 papers was read, and 1 was not. The AI reader has reached its limit")
    assert extract.is_staged(papers.fx.data_root, tries[0]) and not extract.is_staged(papers.fx.data_root, tries[1])
    r = papers.client.post("/setup/run/extract", data=form, headers=POST)  # the old form
    assert CHANGED in papers.words(r) and len(tries) == 2
    assert ">Send this paper again</button>" in papers.page()
    papers.again()
    assert tries[2:] == tries[1:2] and extract.is_staged(papers.fx.data_root, tries[1])


def test_a_note_read_again_says_why_it_wasnt_read(fx, monkeypatch):
    """The reason is a list of them for a run of many papers, and one for a single note."""
    doc = Doc(fx, monkeypatch)
    before = doc.but_transcripts()

    def refused(_request):
        raise transcribe.GeminiError("synthetic", transcribe.KEY_REJECTED, 401)

    monkeypatch.setattr(doc.fake, "transcribe", refused)
    r = doc.post()
    assert r.status_code == 303
    for _ in range(1000):
        page = doc.client.get(r.headers["location"]).text
        if not doc.state.run_lock.locked():
            page = doc.client.get(r.headers["location"]).text
            break
        time.sleep(0.01)
    said = unescape(page)
    assert "The AI reader key saved on this computer was refused" in said and "The note is as it was." in said
    assert 'href="/setup#gemini-key"' in page and "couldn't finish" not in said and doc.but_transcripts() == before
    assert inventory.Inventory.load(fx.data_root / "private" / "inventory.json").entries[doc.id]


def test_a_paper_that_may_be_somebody_elses_is_named_before_it_goes_again(papers, monkeypatch):
    papers.read()
    old = papers.form()
    first = next(iter(papers.good))[:16]
    for module in (setup_papers, setup_reading):  # the page names the doubt, and the send checks it again
        monkeypatch.setattr(module, "whose_doubts", lambda cfg, files, **k: setup_papers.Doubts({f.doc_id: ["The name on it differs."] for f in files if f.doc_id == first}))
    before = papers.sent
    r = papers.client.post("/setup/run/extract", data=old, headers=POST)  # a page that didn't say so yet
    assert papers.sent == before and "1 paper(s) may be somebody else's" in papers.words(r)
    section = re.search(r'<section id="send-again".*?</section>', papers.page(), re.DOTALL)[0]
    assert section.count("<strong>Look first:</strong> The name on it differs.") == 1 and papers.form()["shown_doubts"] == first
    papers.again()  # said on the page now, so it goes
    assert papers.sent == before + 2
