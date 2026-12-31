"""The record "What was sent" (sent_papers.py, serve/sent.py): written before each request, on synthetic data only."""

import json
import re
import time
import sqlite3
from html import unescape
from types import SimpleNamespace

import pytest

from diagnoser import allergy_log, brief, events, extract, inventory, not_mine, sending, sent_papers, setup_page, transcribe
from diagnoser.errors import GateRefused, UserError
from diagnoser.rebuild import run_rebuild
from diagnoser.serve import sent
from conftest import confirm_settings
from test_contract import FailingModels, _api_error
from test_second_reader import FIRST, SECOND, _doc, _model, _read, _verified, lab  # noqa: F401  (a fixture)
from test_sending import NOTE, home  # noqa: F401  (a fixture)
from test_sending import PAGED

pytestmark = pytest.mark.asks_author


def log(root):
    return [ev for _, ev in events.read(root, sent_papers.KINDS)]


def add(root, doc_id, day="2026-12-01", who="pa", machine="desktop", **more):
    fields = {"doc_id": doc_id, "service": "gemini", "model": "gemini-test", "reading": "first", "pictures": [1]} | more
    events.append(root, who, machine, events.new(sent_papers.KIND, f"{day}T12:00:00Z", **fields))


def page(home):
    r = home.client().get("/sent")
    assert r.status_code == 200
    return unescape(r.text)


# ---- written before it goes ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("which", ["note", "digital"])
def test_a_request_is_written_down_before_it_goes(home, which):
    doc_id = home.note if which == "note" else home.key(which)
    sending.set_authors(home.root, {doc_id: "provider"})
    seen, answer = [], home.fake.transcribe
    home.fake.transcribe = lambda request: (seen.extend(log(home.root)), answer(request))[1]
    assert home.run(doc_id).staged == 1
    (ev,) = seen
    said = {k: v for k, v in ev.items() if k not in ("id", "ts", "seq", "schema_version", "v", "machine")}
    how = {"lines": len(NOTE.splitlines())} if which == "note" else {"pictures": [1]}
    assert said == {"kind": "paper_sent", "doc_id": doc_id, "service": "gemini", "model": transcribe.DEFAULT_MODEL, "reading": "first"} | how
    assert log(home.root) == seen
    written = "".join(p.read_text(encoding="utf-8") for p in (home.root / "events").rglob("*.jsonl"))
    assert home.entry(doc_id).name not in written  # no file's name


def test_a_crash_after_it_went_loses_nothing(home):
    sending.set_authors(home.root, {home.note: "provider"})

    class Killed(BaseException):
        pass

    def crash(request):
        raise Killed
    home.fake.transcribe = crash
    with pytest.raises(Killed):
        home.run()
    assert len(log(home.root)) == 1


@pytest.mark.parametrize("which", ["note", "digital"])
def test_what_cant_be_written_down_isnt_sent(home, monkeypatch, which):
    doc_id = home.note if which == "note" else home.key(which)
    sending.set_authors(home.root, {doc_id: "provider"})

    def full(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(sent_papers.events, "append", full)
    rep = home.run(doc_id)
    assert home.fake.calls == [] and rep.staged == 0
    assert any(sent_papers.NOT_WRITTEN in s for s in (*rep.skipped, *rep.problems)), rep


def test_a_reply_that_is_kept_sends_nothing_and_writes_nothing(home):
    sending.set_authors(home.root, {home.note: "provider"})
    home.run()
    p = home.root / "staging" / "pa" / f"{home.note}.json"
    p.write_text(json.dumps({"transcripts": home.staged()["transcripts"]}), encoding="utf-8")
    assert home.run().staged == 1 and len(home.fake.calls) == 1 and len(log(home.root)) == 1


def test_a_paper_that_isnt_sent_is_not_written_down(home):
    sending.keep_here(home.root, [home.note], True)
    home.run(home.note, home.key("digital"))  # one kept here, and one nobody said who wrote
    assert log(home.root) == []


def test_masked_text_is_written_down_as_text(home):
    doc_id = home.key("letterhead")
    home.allow(doc_id, "ai")
    home.run(doc_id)
    (ev,) = log(home.root)
    assert ev["texts"] == [1] and not ev.get("pictures")


def test_the_second_look_and_the_second_model_are_entries_of_their_own(home):
    doc_id = home.key("scan")
    sending.set_authors(home.root, {doc_id: "provider"})
    home.run(doc_id)
    assert [e["reading"] for e in log(home.root)] == ["first", "second_look"] and len(home.fake.calls) == 2


def test_the_second_model_is_named(lab):  # noqa: F811
    sending.set_authors(lab.data_root, {_doc(lab): "provider"})
    _read(lab, _model(lab, model=SECOND))
    assert [(e["reading"], e["model"]) for e in log(lab.data_root)] == [("first", FIRST), ("second_model", SECOND)]


def test_a_second_model_that_cant_be_written_down_isnt_asked_and_the_first_reading_stands(lab, monkeypatch):  # noqa: F811
    append = events.append

    def second_fails(root, profile, machine, ev):
        if ev.get("reading") == "second_model":
            raise OSError("disk full")
        return append(root, profile, machine, ev)
    monkeypatch.setattr(events, "append", second_fails)
    sending.set_authors(lab.data_root, {_doc(lab): "provider"})
    second = _model(lab, model=SECOND)
    rep = _read(lab, second)
    assert second.calls == [] and rep.staged == 1 and rep.second_failed == 1 and _verified(lab)


def test_a_request_tried_again_is_written_down_again(home):
    sending.set_authors(home.root, {home.key("digital"): "provider"})
    models = FailingModels(_api_error(503, "UNAVAILABLE"), SimpleNamespace(text=json.dumps(PAGED)))
    home.fake = transcribe.GeminiTranscriber(model="gemini-test", client=SimpleNamespace(models=models), sleep=lambda s: None)
    home.run(home.key("digital"))
    assert len(log(home.root)) == 2


def test_no_key_writes_nothing(home):
    sending.set_authors(home.root, {home.note: "provider"})

    def no_key():
        raise UserError("no key")
    home.fake.prepare = no_key
    home.run()
    assert log(home.root) == [] and home.fake.calls == []


# ---- who sees it --------------------------------------------------------------------------------------------------


def test_agents_see_nothing_and_no_database_is_behind(home):
    run_rebuild(home.fx.ctx, home.fx.cfg)
    state = [brief.cache_state(home.root, home.fx.ctx.cache_db, for_agents=a) for a in (False, True)]
    assert state == ["current", "current"]
    add(home.root, home.note)
    assert [brief.cache_state(home.root, home.fx.ctx.cache_db, for_agents=a) for a in (False, True)] == state
    run_rebuild(home.fx.ctx, home.fx.cfg)
    con = sqlite3.connect(home.fx.ctx.cache_db)
    kept = con.execute("SELECT COUNT(*) FROM events WHERE kind = 'paper_sent'").fetchone()[0]
    con.close()
    assert kept == 1
    assert set(sent_papers.KINDS) <= set(allergy_log._NOT_THEIRS)


def test_the_query_command_shows_an_agent_no_entry(home, run):
    add(home.root, home.note)
    run_rebuild(home.fx.ctx, home.fx.cfg)
    confirm_settings(home.fx)
    code, out, err = run(home.fx.ctx, "query", "SELECT kind, COUNT(*) FROM events GROUP BY kind")
    assert code == 0 and "paper_sent" not in out and "(" in out + err


# ---- the page -----------------------------------------------------------------------------------------------------


def test_two_computers_entries_stand_in_one_list_the_newest_first(home):
    add(home.root, home.note, "2026-12-01", machine="desktop")
    add(home.root, home.key("scan"), "2026-12-03", machine="laptop", reading="second_look")
    add(home.root, home.key("digital"), "2026-12-02", machine="desktop", pictures=None, texts=[1, 2, 3, 5])
    rows, trouble = sent.listed(home.root)
    assert trouble == "" and [r.day for r in rows] == ["2026-12-03", "2026-12-02", "2026-12-01"]
    assert rows[1].pages == "1 to 3, 5" and rows[1].how == sent_papers.MASKED
    text = page(home)
    assert text.index(home.entry(home.key("scan")).name) < text.index(home.entry().name)
    assert "Second look, at pages that scanned badly" in text and "As a picture, with any name printed on it" in text


def test_an_empty_list_and_what_the_list_covers(home):
    text = page(home)
    assert "No paper has been sent since this list began." in text and "Couldn't check" not in text
    assert "A paper sent before that isn't listed." in text and "If the sending failed, it is listed too." in text


@pytest.mark.parametrize("bad", ["a line", "a file", "the folder"])
def test_a_log_that_cant_be_read_never_says_nothing_was_sent(home, monkeypatch, bad):
    if bad == "a line":
        events.append(home.root, "pa", "desktop", events.new("follow_up_closed", "2026-12-01T12:00:00Z", follow_up_id="fu-1", outcome="done"))
        (path, *_) = (home.root / "events" / "pa").rglob("*.jsonl")
        with path.open("ab") as f:
            f.write(b"{broken\n")
    elif bad == "a file":
        monkeypatch.setattr(events, "read_counted", lambda *a, **k: ([], 1))
    else:
        def held(*a, **k):
            raise OSError("held")
        monkeypatch.setattr(events, "read_counted", held)
    text = page(home)
    assert "Couldn't check" in text and "No paper has been sent" not in text


def test_a_paper_of_which_nothing_is_left_is_still_listed(home):
    add(home.root, "a" * 16)
    text = page(home)
    assert "A paper that isn't here any more" in text and "a" * 16 not in text


def test_a_list_of_papers_that_cant_be_opened_leaves_the_sendings(home):
    add(home.root, home.note)
    (home.root / "private" / "inventory.json").write_text("{", encoding="utf-8")
    rows, trouble = sent.listed(home.root)
    assert len(rows) == 1 and trouble and "Couldn't check" in page(home)


def test_a_paper_moved_to_somebody_else_stands_under_them(home):
    doc_id = home.key("digital")
    sending.set_authors(home.root, {doc_id: "provider"})
    home.run(doc_id)
    names = not_mine.household(home.root)
    assert [r.paper.whose for r in sent.listed(home.root)[0]] == [names["pa"]]
    not_mine.take_out(home.root, "pa", doc_id, "desktop", to="pb")
    (row,) = sent.listed(home.root)[0]
    assert row.paper.whose == names["pb"] and row.paper.href == f"/review/pb/{doc_id}"
    assert f"/review/pb/{doc_id}" in page(home)
    assert home.client().get(row.paper.href).status_code in (200, 303)


def test_a_paper_sent_and_never_read_leads_to_new_papers(home):
    add(home.root, home.note)
    (row,) = sent.listed(home.root)[0]
    assert row.paper.href == "/setup/run/extract" and row.paper.name == home.entry().name


def test_demo_mode_says_its_sendings_are_made_up(home):
    text = unescape(home.client("fixtures").get("/sent").text)
    assert "Demo mode never sends anything." in text


def test_nothing_else_in_the_app_sends_a_paper():
    """Every reading goes through `extract._ask`, which writes it down; what else calls Gemini sends invented pages.
    A new call fails here: give its request to `_ask` first, then add it."""
    calls = [(p.name, line.strip()) for p in sorted(inventory.Path(extract.__file__).parent.rglob("*.py"))
             for line in p.read_text(encoding="utf-8").splitlines() if re.search(r"(?<!def )transcribe_cached\(|\.transcribe\(", line)]
    kept = [line for name, line in calls if name == "extract.py" and "transcribe_cached(" in line]
    assert len(kept) == 4, kept
    assert [c for c in calls if c[1] not in kept] == [
        ("extract.py", "transcriber.transcribe(probe_request())"),
        ("reading_testset.py", "reply = reader.transcribe(request)"),
        ("transcribe.py", "reply = transcriber.transcribe(request)"),
    ]


# ---- what a run that failed says of it ----------------------------------------------------------------------------

NOTHING = "No paper was sent this time, so nothing was charged."


def ends(home, url):
    """What a failed reading started on New papers says: (text, the pages it links to, the progress where a task has one)."""
    c = home.client()
    page_now = c.get("/setup/run/extract").text
    data = {name: re.search(rf'name="{name}" value="([^"]*)"', page_now).group(1) for name in ("shown_pages", "shown_files", "shown_second_model")}
    r = c.post(url, data=data, headers={"Origin": "http://127.0.0.1:" + str(c.base_url.port), "Accept": "application/json"})
    if "tasks" not in url:
        box = re.search(r'<p class="banner fail" role="alert">(.*?)</p>', r.text, re.S).group(1)
        return unescape(re.sub(r"<[^>]+>", "", box)), re.findall(r'href="([^"]+)"', box), None
    end = time.monotonic() + 10
    while (st := c.get(r.json()["status_url"]).json())["status"] == "running" and time.monotonic() < end:
        time.sleep(0.02)
    assert st["status"] == "failed", st
    return st["error"], [link["href"] if isinstance(link, dict) else link[1] for link in st["links"]], st


def stopped(root, during):
    with pytest.raises(UserError) as exc, sent_papers.told(root, "desktop"):
        during()
        raise UserError("It stopped.")
    return sent_papers.after(exc.value)


def test_a_failed_run_counts_its_own_papers_once_each(home):
    today = events.now()[:10]
    add(home.root, "a" * 16, day=today)  # sent before this run
    assert stopped(home.root, lambda: None) == " " + NOTHING
    said = stopped(home.root, lambda: add(home.root, "a" * 16, day=today))  # the same paper again
    assert said == " 1 paper was sent or about to be sent, and may have been charged. See the page What was sent."

    def three():
        for doc in ("b", "b", "c"):
            add(home.root, doc * 16, day=today)
        add(home.root, "d" * 16, day=today, machine="laptop")  # another computer's
    assert stopped(home.root, three).startswith(" 2 papers were sent or about to be sent, and may have been charged.")


def test_a_failed_run_says_when_the_list_cant_be_read(home, monkeypatch):
    def spoil():
        add(home.root, "a" * 16, day=events.now()[:10])
        path, = (home.root / "events" / "pa").rglob(f"desktop-{events.now()[:10]}.jsonl")
        path.write_bytes(path.read_bytes() + b"not json\n")
    assert "isn't known" in stopped(home.root, spoil)
    assert "isn't known" in stopped(home.root, lambda: None)  # unreadable from the start

    def closed(*a, **k):
        raise OSError("held by Drive")
    monkeypatch.setattr(sent_papers, "iter_files", closed)
    assert "isn't known" in stopped(home.root, lambda: None)


def test_an_old_unreadable_line_doesnt_hide_what_this_run_sent(home):
    add(home.root, "a" * 16, day="2026-01-02")
    path, = (home.root / "events" / "pa").rglob("desktop-2026-01-02.jsonl")
    path.write_bytes(path.read_bytes() + b"not json\n")
    assert stopped(home.root, lambda: None) == " " + NOTHING


def test_a_paper_that_was_tried_and_not_read_isnt_counted_as_read(home):
    def refused(request):
        raise UserError("no usable reply")
    sending.set_authors(home.root, {home.note: "provider"})
    home.fake.transcribe = refused
    ticks = []
    assert home.run(on_progress=lambda *t: ticks.append(t)).staged == 0
    assert ticks == [(0, 1, 0), (1, 1, 0)]


def test_a_failure_from_before_a_run_says_nothing_of_it():
    assert sent_papers.after(UserError("refused")) == ""


FAULTS = {"not read": None, "refused": UserError("It can't be done."), "gate": GateRefused("The gate is closed."), "a fault": RuntimeError("x")}


@pytest.mark.parametrize("url", ["/setup/run/extract", "/setup/tasks/extract"])
@pytest.mark.parametrize("goes", [True, False])
@pytest.mark.parametrize("fault", FAULTS)
def test_the_red_box_says_whether_papers_went_with_a_link(home, monkeypatch, url, goes, fault):
    def failing(cfg, tr, *a, on_progress=None, **k):
        if on_progress:
            on_progress(2, 3, 1)
        if goes:
            add(home.root, home.note, day=events.now()[:10])
        if FAULTS[fault]:
            raise FAULTS[fault]
        return extract.ExtractReport(to_read=1, unanswered={"network": 1})
    sending.set_authors(home.root, {home.note: "provider"})
    monkeypatch.setattr(setup_page.cli, "make_transcriber", lambda *a, **k: home.fake)
    monkeypatch.setattr(extract, "run_extract", failing)
    text, links, task = ends(home, url)
    if goes:
        assert "1 paper was sent or about to be sent, and may have been charged." in text and "/sent" in links
    else:
        assert text.endswith(NOTHING)
    if task and FAULTS[fault]:  # a run that ends without a fault gives its own count
        assert "2 of 3 papers tried, 1 read" in str(task)
