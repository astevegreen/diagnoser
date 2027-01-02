"""What the pages say before there is anything to show: the first thing to do, and never "couldn't check" for nothing. Synthetic."""

import shutil
from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import datainit, inventory
from diagnoser.rebuild import run_rebuild
from diagnoser.serve import people, upkeep
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8795
ORIGIN = f"http://127.0.0.1:{PORT}"
NEED_A_PERSON = ("/ranges", "/panels", "/safety", "/phone")
DRAWN = ("/trends", "/mappings", "/duplicates", "/garmin", "/genome", "/trends/reports")
DATABASE = "There is no records database yet"


def _state(fx):
    return ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")


def _page(fx, path):
    r = TestClient(create_app(_state(fx)), base_url=ORIGIN).get(path)
    assert r.status_code == 200, (path, r.status_code)
    return unescape(r.text)


def _main(html):
    return html.split("<h1", 1)[1]


def _list(fx):
    return fx.data_root / "private" / "profiles.toml"


def _nothing_added(fx):
    for top in ("verified", "staging", "imports", "events"):
        shutil.rmtree(fx.data_root / top, ignore_errors=True)
        (fx.data_root / top).mkdir()
        (fx.data_root / top / "desktop.ini").write_text("", encoding="utf-8")  # Drive's own file is no record


@pytest.mark.parametrize("text, state", [("", people.NOBODY), ("[profiles]\n", people.NOBODY), ("[profiles.pa]\n", people.SOME),
                                         ("[profiles", people.UNREAD), ("profiles = 3\n", people.UNREAD), ("[profiles]\npa = 3\n", people.UNREAD)])
def test_nobody_added_and_a_list_that_cant_be_read_are_told_apart(fx, text, state):
    _list(fx).write_text(text, encoding="utf-8")
    assert people.state(fx.data_root) == state


def test_a_missing_list_is_nobody_only_where_there_are_no_records(fx):
    _list(fx).unlink()
    _nothing_added(fx)
    assert people.state(fx.data_root) == people.NOBODY
    (fx.data_root / "verified" / "pa").mkdir()
    (fx.data_root / "verified" / "pa" / "a100000000000001.json").write_text("{}", encoding="utf-8")
    assert people.state(fx.data_root) == people.UNREAD
    assert people.state(fx.data_root / "gone") == people.UNREAD


@pytest.mark.parametrize("path", DRAWN)
def test_a_page_asks_for_a_person_before_a_database(fx, path):
    assert not fx.ctx.cache_db.exists()
    page = _main(_page(fx, path))
    assert DATABASE in page and "Add the first person" not in page
    _list(fx).write_text("", encoding="utf-8")
    page = _main(_page(fx, path))
    assert "No person has been added yet." in page and '<a href="/setup#add-person" class="btn-link big">Add the first person</a>' in page
    assert DATABASE not in page
    _list(fx).write_text("[profiles", encoding="utf-8")
    page = _main(_page(fx, path))
    assert "The list of people couldn't be read" in page and "No person has been added" not in page and DATABASE not in page


@pytest.mark.parametrize("path", DRAWN)
def test_a_database_made_before_anybody_was_added_changes_nothing(fx, path):
    _list(fx).write_text("", encoding="utf-8")
    _nothing_added(fx)
    run_rebuild(fx.ctx, fx.cfg)
    assert "Add the first person" in _main(_page(fx, path))


def test_records_and_setup_says_add_a_person_first(fx):
    _list(fx).write_text("", encoding="utf-8")
    _nothing_added(fx)
    got = upkeep.read(_state(fx), fx.ctx.load())
    for path in (*NEED_A_PERSON, "/mappings"):
        assert (got[path].level, got[path].text) == (upkeep.NO_QUEUE, "Add a person first"), path
    assert upkeep.summary(got)["unknown"] == 0
    assert got["/setup"].level == upkeep.WAITING  # so the list never says that nothing needs anybody
    page = _page(fx, upkeep.PATH)
    assert '<a href="/setup#add-person">Add a person first</a>' in page and "Couldn't check" not in page and "couldn't check" not in page


def test_with_nothing_added_there_is_nothing_to_check_yet(fx):
    _nothing_added(fx)
    got = upkeep.read(_state(fx), fx.ctx.load())
    assert got["/mappings"].text == got["/ranges"].text == "Nothing to check yet"
    assert upkeep.summary(got)["unknown"] == 0


def test_records_without_a_database_ask_for_the_update(fx):
    paper = fx.data_root / "verified" / "pa" / "a100000000000001.json"
    paper.parent.mkdir(parents=True, exist_ok=True)
    paper.write_text("{}", encoding="utf-8")
    got = upkeep.read(_state(fx), fx.ctx.load())
    assert got["/mappings"].text == got["/ranges"].text == "Press Update database first"
    assert got["/sources"].text != "Nothing waiting"  # what needs a preferred source wasn't looked at
    assert got["/setup"].level == upkeep.WAITING
    assert '<a href="/setup#update-database">Press Update database first</a>' in _page(fx, upkeep.PATH)


def test_what_is_there_and_cant_be_read_is_still_couldnt_check(fx):
    _list(fx).write_text("[profiles", encoding="utf-8")
    got = upkeep.read(_state(fx), fx.ctx.load())
    for path in (*NEED_A_PERSON, "/mappings"):
        assert got[path].level == upkeep.UNKNOWN and "Add a person" not in got[path].text, path


def test_a_database_that_cant_be_read_is_still_couldnt_check(fx):
    fx.ctx.cache_db.parent.mkdir(parents=True, exist_ok=True)
    fx.ctx.cache_db.write_text("not a database, " * 100, encoding="utf-8")
    got = upkeep.read(_state(fx), fx.ctx.load())
    assert got["/mappings"].level == got["/ranges"].level == upkeep.UNKNOWN


def test_an_empty_inventory_says_what_is_so(fx, monkeypatch):
    from diagnoser.serve import inventory_page

    listed = fx.data_root / "private" / "inventory.json"
    listed.unlink(missing_ok=True)
    cfg = fx.ctx.load()
    monkeypatch.setattr(inventory_page, "_load", lambda state: cfg)
    scan = '<a href="/setup#step-inventory">Scan record folders on Setup</a>'

    for fresh in (None, datainit.SKELETONS["private", "inventory.json"]):  # `init` writes an empty list before any scan
        if fresh:
            listed.write_text(fresh, encoding="utf-8")
        page = _main(_page(fx, "/inventory"))
        assert "haven't been scanned yet" in page and scan in page and "whoever helps" not in page
    empty = fx.data_root.parent / "empty-papers"
    empty.mkdir()
    cfg.raw_roots = {t: empty for t in cfg.raw_roots}
    inventory.write(cfg, inventory.scan(cfg).inventory)
    page = _main(_page(fx, "/inventory"))
    assert "The last scan listed no files" in page and scan in page and "whoever helps" not in page
    folders = cfg.raw_roots
    cfg.raw_roots = {t: p / "gone" for t, p in folders.items()}
    page = _main(_page(fx, "/inventory"))
    assert "can't be opened right now" in page and "listed no files" not in page and "gone" not in page
    cfg.raw_roots = {}
    page = _main(_page(fx, "/inventory"))
    assert "No folder with papers is connected on this computer yet." in page and "whoever helps you with this computer" in page
    assert "person who set this up" not in page
    cfg.data_root = cfg.data_root / "gone"
    page = _main(_page(fx, "/inventory"))
    assert "The folder with your records can't be opened right now" in page and "scanned" not in page


def test_an_event_file_that_cant_be_read_is_not_an_update_away(fx, monkeypatch):
    monkeypatch.setattr(upkeep, "_unreadable_events", lambda root: True)
    paper = fx.data_root / "verified" / "pa" / "a100000000000001.json"
    paper.parent.mkdir(parents=True, exist_ok=True)
    paper.write_text("{}", encoding="utf-8")
    got = upkeep.read(_state(fx), fx.ctx.load())
    assert got["/ranges"].level == got["/sources"].level == upkeep.UNKNOWN
