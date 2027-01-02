"""Add new papers: one button on Home and Review, then one clear next button per page, to the first paper on Review."""

from __future__ import annotations

import html as html_lib
import re
import shutil
import threading
import time

import pytest
from fastapi.testclient import TestClient

from diagnoser import (
    extract, inventory, sending, setup_checklist, setup_page, setup_papers, setup_reading, setup_waiting, sources, transcribe,
)
from diagnoser.fixtures import write_demo_brief
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from diagnoser.serve.tasks import TaskState

PORT = 54387
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
JSON_POST = {"Origin": ORIGIN, "Accept": "application/json"}
BUTTON = ">Add new papers</button>"


def _client(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return state, client


def _only(fx, **files):
    """Empty the papers folders, and what was read from them, but for these new text files."""
    cfg = fx.ctx.load()
    for root in cfg.raw_roots.values():
        shutil.rmtree(root)
        root.mkdir(parents=True)
    for folder in ("verified", "staging"):
        shutil.rmtree(fx.data_root / folder, ignore_errors=True)
        (fx.data_root / folder).mkdir()
    for name, root in files.items():
        (cfg.raw_roots[root] / f"{name}.md").write_text(f"# {name}\nTSH 2.0 mIU/L\n", encoding="utf-8")
    return cfg


def _text(page) -> str:
    return " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", page.text)).split())


def _scan(cfg):
    inventory.write(cfg, inventory.scan(cfg).inventory)


# ---- the button -------------------------------------------------------------------


def test_home_starts_with_the_button_and_review_has_it_too(fx):
    _, c = _client(fx)
    home = c.get("/").text
    assert home.count(BUTTON) == 1 and "Check for new papers" not in home
    main = home[home.index("<main"):]
    assert main.index(BUTTON) < main.index('id="dash-records"')
    assert re.search(r'<button type="submit" class="big">Add new papers', home)
    review = c.get("/review").text
    assert review.count(BUTTON) == 1 and 'name="back" value="review"' in review


def test_the_button_waits_for_the_first_person(fx):
    (fx.data_root / "private" / "profiles.toml").unlink()
    _, c = _client(fx)
    for page in ("/", "/review"):
        assert BUTTON not in c.get(page).text


@pytest.mark.parametrize("back, page", [("", "/"), ("review", "/review")])
def test_nothing_new_says_so_and_names_the_folder_without_the_user_folder(fx, back, page):
    _only(fx)
    _, c = _client(fx)
    r = c.post("/home/scan-papers", data={"back": back}, headers=POST)
    assert (r.status_code, r.headers["location"]) == (303, page)
    said = _text(c.get(page))
    root = fx.ctx.load().raw_roots["pa1"]
    assert "No new papers were found. Put the new paper in one of these folders:" in said
    assert str(root.relative_to(fx.ctx.home)) in said and str(root) not in said
    assert "(shared with you in Google Drive)" in said and ".shortcut-targets" not in said
    assert "Then press Add new papers again." in said


def test_a_papers_folder_that_isnt_there_is_said(fx):
    cfg = _only(fx)
    cfg.raw_roots["pb1"].rmdir()
    level, text = setup_waiting.nothing_new(fx.ctx, cfg, setup_papers.ExtractPreview())
    assert level == "warn" and "couldn't be opened" in text and cfg.raw_roots["pb1"].name in text


def test_new_papers_go_straight_to_the_page_that_names_them(fx):
    _only(fx, Knee_letter="pa1", Eye_letter="pb1")
    _, c = _client(fx)
    r = c.post("/home/scan-papers", headers=POST)
    assert r.headers["location"] == "/setup/run/extract"
    page = c.get("/setup/run/extract").text
    assert "Knee_letter.md" in page and "Eye_letter.md" in page and "2 files ready to read" in page


def test_a_paper_with_no_person_is_asked_about_then_has_one_way_on(fx):
    _only(fx, Whose_letter="hh1")
    _, c = _client(fx)
    assert c.post("/home/scan-papers", headers=POST).headers["location"] == "/inventory#assign"
    page = c.get("/inventory").text
    assert "say whose each one is" in page
    doc = re.search(r'name="(doc\S*?)"', page[page.index('id="assign"'):])
    assert doc is not None
    r = c.post("/inventory/assign", data={doc.group(1): "pa"}, headers=POST)
    assert "msg=assigned" in r.headers["location"]
    done = c.get("/inventory?msg=assigned").text
    assert '<a href="/setup/run/extract" class="btn-link big">' in done
    assert "go on to your new papers" not in c.get("/inventory").text


# ---- the confirmation -------------------------------------------------------------


def _shown(page: str) -> dict[str, str]:
    return {name: re.search(rf'name="{name}" value="([^"]*)"', page).group(1)
            for name in ("shown_pages", "shown_files", "shown_second_model")}


@pytest.mark.asks_author
def test_who_wrote_it_is_asked_first_by_the_folders_own_name(fx):
    cfg = _only(fx, A_letter="pa1")
    _, c = _client(fx)
    c.post("/home/scan-papers", headers=POST)
    inv = inventory.Inventory.load_or_empty(fx.data_root / "private" / "inventory.json")
    page = c.get("/setup/run/extract").text
    assert page.index('id="authors"') < page.index('id="extract-preview-heading"')
    assert f"Folder {cfg.raw_roots['pa1'].name}: 1 file(s)" in page and "Nothing is ready to read yet" in page
    assert "Yes, read these papers" not in page and "No new papers were found" not in page
    r = c.post("/setup/run/extract/authors", data={"folder": "provider", **{f"author-{d}": "" for d in inv.entries}}, headers=POST)
    assert r.headers["location"] == "/setup/run/extract?msg=authors_saved"
    page = c.get("/setup/run/extract").text
    assert page.index("Yes, read these papers") < page.index('id="authors"')


def test_nothing_is_read_before_the_confirmation_and_the_batch_is_named(fx):
    cfg = _only(fx, A_letter="pa1", B_letter="pa1", C_letter="pa1", D_letter="pa1")
    _, c = _client(fx)
    c.post("/home/scan-papers", headers=POST)
    page = c.get("/setup/run/extract?batch_limit=3").text
    assert not list((fx.data_root / "staging").glob("*/*.json"))
    batch = page[page.index('id="batch-files"'):].split("</p>")[0]
    assert batch.count("_letter.md") == 3
    _, whole = setup_papers.select_extract_candidates(cfg)
    assert _shown(c.get("/setup/run/extract").text)["shown_files"] == whole.shown_files != ""


def test_a_file_the_page_didnt_name_is_not_sent(fx):
    cfg = _only(fx, A_letter="pa1")
    _scan(cfg)
    _, before = setup_papers.select_extract_candidates(cfg)
    shown = setup_reading.parse_shown("99", before.second_model, before.shown_files)
    (cfg.raw_roots["pa1"] / "Late.md").write_text("# Late\nTSH 2.2 mIU/L\n", encoding="utf-8")
    _scan(cfg)
    _, now = setup_papers.select_extract_candidates(cfg)
    args = dict(text_as_note=False, confirmed_pages=None, model=transcribe.DEFAULT_MODEL, file_type="all", batch_limit=None)
    with pytest.raises(setup_reading.PagesChanged, match="didn't name"):
        setup_reading.check_extract_pages(cfg, None, shown=shown, files=now.files, **args)
    setup_reading.check_extract_pages(cfg, None, shown=shown, files=before.files, **args)


@pytest.mark.parametrize("url", ["/setup/run/extract", "/setup/tasks/extract"])
def test_both_ways_to_start_refuse_an_unnamed_file(fx, monkeypatch, url):
    from diagnoser import cli

    _only(fx, A_letter="pa1", B_letter="pa1")
    monkeypatch.setattr(cli, "make_transcriber", lambda: object())
    monkeypatch.setattr(extract, "run_extract", lambda *a, **k: pytest.fail("it read the files"))
    _, c = _client(fx)
    c.post("/home/scan-papers", headers=POST)
    shown = _shown(c.get("/setup/run/extract").text)
    shown["shown_files"] = shown["shown_files"].split()[0]
    r = c.post(url, data=shown, headers=JSON_POST if "tasks" in url else POST)
    assert "didn't name" in html_lib.unescape(r.text)


# ---- while it reads, and after ------------------------------------------------------


def test_progress_is_the_real_count_or_starting(fx, monkeypatch):
    task = TaskState(task_id="t", kind="extract")
    assert task.progress_text() == "Starting\u2026"
    task.total = 3
    assert task.progress_text().startswith("0 of 3 papers tried, 0 read")

    _only(fx, A_letter="pa1", B_letter="pa1", C_letter="pa1")
    _, c = _client(fx)
    c.post("/home/scan-papers", headers=POST)
    hold, real = threading.Event(), extract.run_extract
    monkeypatch.setattr(extract, "run_extract", lambda *a, **k: (hold.wait(5), real(*a, **k))[1])
    r = c.post("/setup/tasks/extract", data=_shown(c.get("/setup/run/extract").text) | {"text_as_note": "1"}, headers=JSON_POST)
    try:
        assert r.status_code == 202 and r.json()["progress_text"].startswith("0 of 3 papers tried, 0 read")
    finally:
        hold.set()
    end = time.monotonic() + 10
    while (st := c.get(r.json()["status_url"]).json())["status"] == "running" and time.monotonic() < end:
        time.sleep(0.02)
    assert st["status"] == "completed", st
    assert (st["next_href"], st["next_label"]) == ("/review/next", "Next: check what was read")
    page = c.get(r.json()["status_url"].removesuffix("/status")).text
    assert page.count('href="/review/next"') == 1


# ---- what comes next ------------------------------------------------------------------


def _checklist(fx):
    state, c = _client(fx)
    return setup_checklist.build_checklist(state, fx.ctx.load()), c


def test_unread_papers_counts_what_the_last_scan_found_once_per_file(fx):
    cfg = _only(fx, A_letter="pa1", B_letter="pa1", Whose_letter="hh1")
    (cfg.raw_roots["pa1"] / "copy.md").write_bytes((cfg.raw_roots["pa1"] / "A_letter.md").read_bytes())
    _scan(cfg)
    inv = inventory.Inventory.load_or_empty(fx.data_root / "private" / "inventory.json")
    owners = inventory.root_owners(fx.data_root)
    assert setup_waiting.new_papers(cfg, inv, owners) == setup_waiting.NewPapers(now=2, later=1)  # the household letter has no person yet
    for doc_id in inv.entries:
        path = fx.data_root / "verified" / "pa" / f"{doc_id}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text("{}", encoding="utf-8")
    assert setup_waiting.new_papers(cfg, inv, owners) == setup_waiting.NewPapers()


@pytest.mark.asks_author
def test_the_count_on_home_agrees_with_what_new_papers_shows(fx):
    from diagnoser.fixtures import _photo

    cfg = _only(fx, A_letter="pa1", B_letter="pa1", C_letter="pa1", Whose_letter="hh1")
    folder = cfg.raw_roots["pa1"]
    _photo(folder / "photo.jpg", "Lab slip\nTSH 1.8 mIU/L")
    (folder / "broken.pdf").write_bytes(b"%PDF-1.4 not a real one")
    (folder / "table.csv").write_text("Quux,Corge\n1,2\n", encoding="utf-8")
    (folder / "mapped.csv").write_text("Day,Test,Result\n2026-03-01,TSH,2.0\n", encoding="utf-8")
    mapping = sources.mapping_path(fx.data_root, "pa", "synth-labs")
    mapping.parent.mkdir(parents=True, exist_ok=True)
    mapping.write_text('source = "synth-labs"\n\n[tables.main]\nlayout = "labs"\ntest = "Test"\nvalue = "Result"\n'
                       'collected_at = "Day"\ndate_format = "%Y-%m-%d"\n', encoding="utf-8")
    _scan(cfg)
    path = fx.data_root / "private" / "inventory.json"
    of = {e.path: d for d, e in inventory.Inventory.load(path).entries.items() if not e.missing}
    sending.set_authors(fx.data_root, {of["A_letter.md"]: "provider", of["C_letter.md"]: "self", of["Whose_letter.md"]: "provider"})
    papers = setup_waiting.new_papers(cfg, inventory.Inventory.load(path), inventory.root_owners(fx.data_root))
    assert papers == setup_waiting.NewPapers(now=2, later=6, asked=2, unmapped=1)
    preview = setup_papers.preview_extract(cfg)
    waits = {why: n for why, n in preview.skipped.items() if why not in setup_waiting._SETTLED}
    assert (preview.total_ready, sum(waits.values()) + preview.unmapped_csv) == (papers.now, papers.later)
    _, c = _client(fx)
    home = c.get("/")
    assert _text(home).count("New papers, for everybody: 2 can be read now, 6 can't be read yet ( see why they wait )") == 2
    assert 'href="/setup/run/extract#waiting"' in home.text and 'id="waiting"' in c.get("/setup/run/extract").text


def test_home_says_that_files_cant_be_read_even_when_none_can(fx):
    cfg = _only(fx, Whose_letter="hh1")
    _scan(cfg)
    _, c = _client(fx)
    page = c.get("/")
    box = page.text[page.text.index('id="add-papers"'):page.text.index("Nothing is sent anywhere until")]
    assert "New papers, for everybody: none can be read now, 1 can't be read yet" in html_lib.unescape(box)
    assert 'href="/setup/run/extract#waiting"' in box and "Save it in your papers folder" in box


def test_a_spreadsheet_without_a_mapping_isnt_passed_over(fx):
    cfg = _only(fx)
    (cfg.raw_roots["pa1"] / "table.csv").write_text("Quux,Corge\n1,2\n", encoding="utf-8")
    _scan(cfg)
    _, c = _client(fx)
    assert "1 other file(s) there can't be read as they are: see why they wait" in _text(c.get("/setup/run/extract"))


# ---- what New papers says when nothing waits ------------------------------------------


def test_new_papers_speaks_of_the_last_look_and_not_of_a_new_one(fx):
    _only(fx)
    (fx.data_root / "private" / "inventory.json").unlink()
    _, c = _client(fx)
    said = _text(c.get("/setup/run/extract"))
    assert "Your papers folders haven't been looked at yet. Press Add new papers to look." in said
    assert "No new papers were found" not in said and "from the last look" not in said
    assert not (fx.data_root / "private" / "inventory.json").exists()  # opening the page looks at nothing
    c.post("/home/scan-papers", headers=POST)
    assert "No new papers were found." in _text(c.get("/"))  # right after the look
    page = c.get("/setup/run/extract")
    said = _text(page)
    assert ("Nothing is waiting to be read from the last look in your papers folders. Press Add new papers to look again. "
            "A new paper goes in one of these folders:") in said
    assert "No new papers were found" not in said and page.text.count(BUTTON) == 1


def test_new_papers_names_a_folder_that_isnt_there(fx):
    cfg = _only(fx)
    cfg.raw_roots["pb1"].rmdir()
    level, text = setup_waiting.nothing_waiting(fx.ctx, cfg, setup_papers.ExtractPreview())
    assert level == "warn" and "couldn't be opened" in text and cfg.raw_roots["pb1"].name in text


def test_matching_test_names_is_optional_and_never_before_papers_or_review(fx):
    checklist, _ = _checklist(fx)
    step = next(s for s in checklist.steps if s.id == "mappings")
    assert step.optional and not step.done
    assert "one chart in Trends" in step.status_text and "It can wait" in step.status_text
    todo = [s for s in checklist.steps if not s.done]
    if any(not s.optional for s in todo):
        assert not checklist.next_step.optional


def _only_upkeep_left(monkeypatch, unread):
    real = setup_checklist.build_checklist

    def built(state, cfg, *a, **k):
        summary = real(state, cfg, *a, **k)
        for s in summary.steps:
            s.is_next, s.done = s.id == "mappings", s.id != "mappings"
        summary.next_step = next(s for s in summary.steps if s.id == "mappings")
        summary.papers = setup_waiting.NewPapers(now=unread)
        return summary

    for module in (setup_page, setup_checklist):  # Setup took the name when it was imported; Home reads it from the checklist
        monkeypatch.setattr(module, "build_checklist", built)


def test_setup_puts_new_papers_first_and_calls_upkeep_optional(fx, monkeypatch):
    _only_upkeep_left(monkeypatch, 3)
    _, c = _client(fx)
    page = c.get("/setup").text
    assert page.index('id="next-papers"') < page.index('id="next-step-heading"')
    cards = re.findall(r'<span class="badge (\w+)">([^<]+)</span>\s*<h3 id="(next-[\w-]+)"', page)
    assert cards == [("warn", "Next step", "next-papers-heading"), ("calm", "Optional, can wait", "next-step-heading")]
    assert "Everything you need is set up" in page


def test_with_no_papers_waiting_setup_says_where_to_add_them(fx, monkeypatch):
    _only_upkeep_left(monkeypatch, 0)
    _, c = _client(fx)
    page = c.get("/setup").text
    assert 'id="next-papers"' not in page and 'href="/#add-papers"' in page


def test_home_says_papers_come_next_and_upkeep_can_wait(fx, monkeypatch):
    _only_upkeep_left(monkeypatch, 2)
    _, c = _client(fx)
    said = _text(c.get("/"))
    assert "New papers, for everybody: 2 can be read now" in said
    assert "Everything you need is set up" in said and "Optional, when you have time: match test names" in said
    assert "Next: Match test names" not in said


# ---- a saved brief ----------------------------------------------------------------------


def test_a_brief_says_what_the_file_is_called_where_it_goes_and_offers_print(fx):
    day = "2026-11-30"
    write_demo_brief(fx, "pa", day)
    _, c = _client(fx)
    page = c.get(f"/briefs/pa/{day}?saved=1")
    said = _text(page)
    assert "Your brief is saved as a PDF." in said
    assert f"pa-{day}-brief.pdf in this computer's Downloads folder" in said
    assert ">Print</a>" in page.text and "Press the printer button" in said
    href = html_lib.unescape(re.search(r'href="([^"]+)"[^>]*>Download</a>', page.text).group(1))
    assert f'filename="pa-{day}-brief.pdf"' in c.get(href).headers["content-disposition"]


# ---- a shared folder: who wrote it, whose it is, then read ------------------------------


@pytest.mark.asks_author
def test_a_paper_in_a_shared_folder_is_asked_about_all_the_way_to_the_confirmation(fx):
    _only(fx, Whose_letter="hh1")
    _, c = _client(fx)
    assert c.post("/home/scan-papers", headers=POST).headers["location"] == "/setup/run/extract"
    page = c.get("/setup/run/extract").text
    doc = re.search(r'name="author-(\w+)"', page).group(1)
    r = c.post("/setup/run/extract/authors", data={"folder": "provider", f"author-{doc}": ""}, headers=POST)
    page = c.get(r.headers["location"]).text
    assert "No new papers were found" not in page and "Nothing new to read" not in page
    assert "nobody has said whose it is" in page and page.count('class="btn-link big"') == 1
    assert '<a href="/inventory#assign" class="btn-link big">Next: say whose it is</a>' in page
    r = c.post("/inventory/assign", data={f"doc-{doc}": "pa"}, headers=POST)
    assert '<a href="/setup/run/extract" class="btn-link big">' in c.get(r.headers["location"]).text
    page = c.get("/setup/run/extract").text
    assert "Whose_letter.md" in page and "Yes, read these papers" in page


def test_a_picture_nobody_decided_on_has_one_button_to_say(fx):
    cfg = _only(fx)
    from diagnoser.fixtures import _photo

    _photo(cfg.raw_roots["pa1"] / "photo.jpg", "Lab slip\nTSH 1.8 mIU/L")
    _scan(cfg)
    _, c = _client(fx)
    page = c.get("/setup/run/extract").text
    assert "No new papers were found" not in page
    assert '<a href="/inventory#pictures" class="btn-link big">Next: look at the picture</a>' in page


@pytest.mark.asks_author
def test_after_a_picture_is_a_paper_inventory_asks_whose_it_is(fx):
    cfg = _only(fx)
    from diagnoser.fixtures import _photo

    _photo(cfg.raw_roots["hh1"] / "photo.jpg", "Lab slip\nTSH 1.8 mIU/L")
    _scan(cfg)
    inv = inventory.Inventory.load_or_empty(fx.data_root / "private" / "inventory.json")
    inventory.decide_pictures(fx.data_root, dict.fromkeys(inv.entries, "document"))
    _, c = _client(fx)
    assert '<a href="/inventory#assign" class="btn-link big">' in c.get("/inventory?msg=pictures_saved").text
