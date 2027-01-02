"""Home's "Nothing waiting to be done today" (serve/loose_ends.py): what it lists, and that it never says so falsely."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from datetime import date, timedelta
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser import (
    backup, events, followups, issues, medications, rebuild, reconcile, regimen, review, review_queue, safety_drafts,
    safety_rules, setup_checklist, setup_waiting, spotcheck, trends,
)
from diagnoser.fixtures import demo_fixtures
from diagnoser.serve import loose_ends, upkeep
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

ORIGIN = "http://127.0.0.1:54362"


@pytest.fixture()
def demo(tmp_path):
    return demo_fixtures(tmp_path)


def _home(fx) -> str:
    state = ServeState(ctx=fx.ctx, port=54362, mode="fixtures")
    r = TestClient(create_app(state), base_url=ORIGIN).get("/")
    assert r.status_code == 200
    return r.text


def _block(fx) -> str:
    """The block's text, tags removed."""
    html = re.search(r'<section class="loose-ends".*?</section>', _home(fx), re.S).group(0)
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _build(fx) -> loose_ends.Block:
    state = ServeState(ctx=fx.ctx, port=54362, mode="fixtures")
    cfg = fx.ctx.load()
    return loose_ends.build(state, cfg, "pa", upkeep.reading(state, cfg, fresh=True))


@pytest.fixture()
def clean(demo, monkeypatch):
    """The demo records with nothing left to do: every source is still read for real, only what waits is emptied."""
    real_reading, real_meds, real_follow_ups = upkeep.reading, medications.page_model, trends.open_follow_ups

    def reading(state, cfg, **kwargs):
        return {path: upkeep.Status(upkeep.CLEAR, "Nothing waiting") if s.level == upkeep.WAITING else s
                for path, s in real_reading(state, cfg, **kwargs).items()}

    cfg = demo.ctx.load()
    cfg.agent_settings.claude_training_off = cfg.agent_settings.antigravity_telemetry_off = True
    cfg.agent_settings.confirmed_at = "2026-01-01T00:00:00Z"
    demo.ctx.save(cfg)
    backup.record_backup_status(demo.ctx, cfg, 1, 1)
    monkeypatch.setattr(upkeep, "reading", reading)
    for module in (setup_waiting, setup_checklist):  # the row here, and the Setup checklist behind the upkeep rows
        monkeypatch.setattr(module, "new_papers", lambda *a, **k: setup_waiting.NewPapers())
    monkeypatch.setattr(medications, "page_model", lambda *a, **k: real_meds(*a, **k) | {"stale": False, "reconcile": [], "compared": True})
    monkeypatch.setattr(trends, "open_follow_ups",
                        lambda *a, **k: [f | {"due": "no_date"} for f in real_follow_ups(*a, **k)])
    return demo


def test_nothing_left_says_what_was_checked_and_when(clean):
    text = _block(clean)
    assert text.startswith("Nothing waiting to be done today")
    assert re.search(r"Checked \d{1,2} [A-Z][a-z]{2} \d{4} \d\d:\d\d: overdue follow-ups, medication list confirmation, medication differences to sort out, Review, ", text)
    assert "This is about tasks, not about health." in text
    assert "Couldn't check" not in text


def test_a_backup_holding_a_file_that_wasnt_imported_is_a_loose_end(clean):
    backup.record_backup_status(clean.ctx, clean.ctx.load(), 1, 1, left=[{"name": "Quillon.json", "why": "x"}])
    block = _build(clean)
    assert block.upkeep == [{"text": "The last backup holds a file that couldn't be imported", "href": "/setup#backup"}] and not block.clear


@pytest.mark.parametrize("papers, words", [
    ({"now": 4}, "New papers, for everybody: 4 can be read now"),
    ({"now": 1, "later": 2}, "New papers, for everybody: 1 can be read now, 2 can't be read yet (see why they wait)"),
    ({"later": 3, "asked": 1}, "New papers, for everybody: none can be read now, 3 can't be read yet (see why they wait)"),
])
def test_papers_not_read_yet_are_a_loose_end(clean, monkeypatch, papers, words):
    for module in (setup_waiting, setup_checklist):  # the row here, and the Setup checklist behind the upkeep rows
        monkeypatch.setattr(module, "new_papers", lambda *a, **k: setup_waiting.NewPapers(**papers))
    block = _build(clean)
    text = unescape(re.sub(r"<[^>]+>", "", str(block.upkeep[0]["text"])))
    assert (len(block.upkeep), text, block.upkeep[0]["href"], block.clear) == (1, words, "/setup/run/extract", False)
    assert ('href="/setup/run/extract#waiting"' in block.upkeep[0]["text"]) == ("later" in papers)


def test_files_that_only_cant_be_read_are_no_loose_end(clean, monkeypatch):
    for module in (setup_waiting, setup_checklist):  # the row here, and the Setup checklist behind the upkeep rows
        monkeypatch.setattr(module, "new_papers", lambda *a, **k: setup_waiting.NewPapers(later=2))
    assert _build(clean).upkeep == []


def test_no_red_flag_rules_is_said_and_red_flags_are_not_counted_as_checked(clean):
    text = _block(clean)
    assert "No red-flag rules are in force for this person, so red flags aren't checked." in text
    assert "open red flags" not in text


def test_a_rule_in_force_counts_red_flags_as_checked(clean):
    draft = next(d for d in safety_drafts.DRAFTS if d.draft_id == "sr-calf-clot")
    safety_rules.accept(clean.data_root, "pa", "desktop", safety_drafts.resolve(draft, {}, {}, False))
    rebuild.run_rebuild(clean.ctx, clean.ctx.load())
    text = _block(clean)
    assert "open red flags" in text
    assert "No red-flag rules" not in text


def test_few_results_are_said_and_many_are_not(clean, monkeypatch):
    monkeypatch.setattr(loose_ends, "FEW_RESULTS", 10_000)
    assert re.search(r"Only \d+ lab results are read in for this person\.", _block(clean))
    monkeypatch.setattr(loose_ends, "FEW_RESULTS", 0)
    assert "read in for this person" not in _block(clean)


def test_no_results_read_in_is_said(clean):
    for path in (clean.data_root / "verified" / "pa").glob("*.json"):
        if path.name.startswith("."):
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        record.pop("lab_results", None)
        path.write_text(json.dumps(record), encoding="utf-8")
    rebuild.run_rebuild(clean.ctx, clean.ctx.load())
    assert "No lab results are read in for this person." in _block(clean)


def test_health_tasks_come_before_upkeep(demo):
    text = _block(demo)
    assert text.startswith("To do")
    order = [text.index(part) for part in ("overdue follow-up", "Medication list is due for confirmation", "Records & setup: ")]
    assert order == sorted(order)
    assert "Nothing waiting to be done today" not in text


def test_an_open_red_flag_is_listed_first(clean, monkeypatch):
    monkeypatch.setattr(issues.Book, "open_hits", lambda self, profile=None: [{"issue_id": None, "rule_id": "synthetic", "banner": "Synthetic banner"}])
    assert re.match(r"To do .*? 1 open red flag waiting to be acknowledged Open", _block(clean))


def _fail(*_a, **_k):
    raise OSError("synthetic")


@pytest.mark.parametrize("target, name, line", [
    (issues, "load", "Red flags: it couldn't be read"),
    (loose_ends, "_database", "Database: it couldn't be checked"),
    (medications, "page_model", "Medication list: it couldn't be read"),
    (followups, "closed_in_files", "Follow-ups: it couldn't be read"),
    (review, "queue", "Review: open the page to see why"),
    (spotcheck, "page_model", "Spot-check: open the page to see why"),
])
def test_each_source_that_fails_on_its_own_is_named(clean, monkeypatch, target, name, line):
    """The block alone: some of these would also stop the older cards below it."""
    monkeypatch.setattr(target, name, _fail)
    if target is review:  # the count beside it reads the queue in its own module
        monkeypatch.setattr(review_queue, name, _fail)
    block = _build(clean)
    assert line in block.unchecked
    assert not block.clear and not block.tasks


@pytest.mark.parametrize("target, line", [
    ("diagnoser.followups.closed_in_files", "Follow-ups: it couldn't be read"),
    ("diagnoser.review.queue", "Review: "),
])
def test_a_file_held_by_drive_leaves_home_open_and_named(clean, monkeypatch, target, line):
    """The older cards read these as well; they must not take the page down before the block can say so."""
    def held(*_a, **_k):
        raise PermissionError("held")

    monkeypatch.setattr(target, held)
    if target == "diagnoser.review.queue":  # the count beside it reads the queue in its own module
        monkeypatch.setattr(review_queue, "queue", held)
    text = _block(clean)
    assert line in text.split("Couldn't check:", 1)[1]
    assert not text.startswith("Nothing waiting to be done today")


def test_a_failed_source_changes_the_heading(clean, monkeypatch):
    monkeypatch.setattr(spotcheck, "page_model", _fail)
    assert _block(clean).startswith("Couldn't check everything")


def test_an_unreadable_inventory_is_named(clean):
    (clean.data_root / "private" / "inventory.json").write_text("{", encoding="utf-8")
    text = _block(clean)
    assert "Inventory: open the page to see why" in text
    assert "Nothing waiting to be done today" not in text


def test_an_event_file_that_cannot_be_opened_is_named(clean, monkeypatch):
    real = Path.read_bytes

    def read_bytes(path):
        if path.suffix == ".jsonl":
            raise OSError("synthetic")
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    text = _block(clean)
    assert "Saved entries: an event file couldn't be opened" in text
    assert "Nothing waiting to be done today" not in text


def test_an_event_line_that_cannot_be_read_is_named(clean):
    path = next((clean.data_root / "events" / "pa").rglob("*.jsonl"))
    with path.open("ab") as f:
        f.write(b"not an entry\n")
    text = _block(clean)
    assert "Saved entries: some lines in the event files can't be read" in text
    assert "Nothing waiting to be done today" not in text


def test_differences_arent_said_to_be_checked_when_no_paper_was_compared(clean, monkeypatch):
    real = medications.page_model
    monkeypatch.setattr(medications, "page_model", lambda *a, **k: real(*a, **k) | {"compared": False})
    text = _block(clean)
    assert "medication list confirmation" in text and "medication differences" not in text


def test_no_database_is_said_with_the_way_to_make_one(clean):
    clean.ctx.cache_db.unlink()
    text = _block(clean)
    assert "Database: there is no database yet" in text
    assert "Follow-ups: they need a current database" in text
    assert "Update database on Setup" in text
    assert "Nothing waiting to be done today" not in text


def test_a_record_verified_since_the_last_update_makes_the_database_stale(clean):
    source = next(p for p in (clean.data_root / "verified" / "pa").glob("*.json") if not p.name.startswith("."))
    record = json.loads(source.read_text(encoding="utf-8"))
    record["revision"] = (record.get("revision") or 1) + 1
    source.write_text(json.dumps(record), encoding="utf-8")
    text = _block(clean)
    assert "Database: the database is behind your files" in text
    assert "Follow-ups: they need a current database" in text
    assert "Nothing waiting to be done today" not in text


def test_a_stale_database_still_lists_the_overdue_follow_ups_it_holds(demo):
    issues.act(demo.data_root, "pa", {"action": "create", "title": "Synthetic stiffness"}, "desktop")
    text = _block(demo)
    assert "overdue follow-up" in text and "Database: the database is behind your files" in text


def test_an_entry_saved_since_the_last_update_makes_the_database_stale(clean):
    issues.act(clean.data_root, "pa", {"action": "create", "title": "Synthetic stiffness"}, "desktop")
    text = _block(clean)
    assert "Database: the database is behind your files" in text
    assert "Nothing waiting to be done today" not in text


def test_a_records_folder_that_is_gone_is_never_clear(demo):
    shutil.rmtree(demo.data_root)
    home = _home(demo)
    assert "Nothing waiting to be done today" not in home


def test_setup_progress_is_below_the_cards_and_a_blocking_item_above_them(demo):
    home = _home(demo)
    assert home.index('class="dashboard-grid"') < home.index("Setup progress:")
    cfg = demo.ctx.load()
    cfg.agent_settings.antigravity_telemetry_off = False
    cfg.agent_settings.claude_training_off = False
    cfg.agent_settings.confirmed_at = ""
    demo.ctx.save(cfg)
    home = _home(demo)
    assert home.index("Do you use Claude or Antigravity on this computer?") < home.index('id="loose-ends"')


@pytest.mark.parametrize("why", ["encryption", "agent settings"])
def test_a_blocking_item_keeps_home_from_saying_nothing_is_left(clean, bitlocker, why):
    cfg = clean.ctx.load()
    if why == "encryption":
        cfg.portable = True
        clean.ctx.save(cfg)
        bitlocker(1)
        assert _block(clean).startswith("Nothing waiting to be done today")  # the same machine, encrypted
        bitlocker(2)
    else:
        cfg.agent_settings.claude_training_off = cfg.agent_settings.antigravity_telemetry_off = False
        cfg.agent_settings.confirmed_at = ""
        clean.ctx.save(cfg)
    text = _block(clean)
    assert text.startswith("To do")
    assert "See what needs your attention above." in text


def _save(fx, kind: str, **fields) -> None:
    events.append(fx.data_root, "pa", "desktop", events.new(kind, **fields))
    rebuild.run_rebuild(fx.ctx, fx.ctx.load())


def test_a_skipped_medication_entry_is_not_clear(clean):
    _save(clean, regimen.CONFIRMED, date="not a day", items=[])
    text = _block(clean)
    assert "Medication list: some saved entries were skipped" in text
    assert "Nothing waiting to be done today" not in text


@pytest.mark.parametrize("with_rule", [False, True])
def test_a_skipped_issue_entry_is_not_clear(clean, with_rule):
    if with_rule:
        draft = next(d for d in safety_drafts.DRAFTS if d.draft_id == "sr-calf-clot")
        safety_rules.accept(clean.data_root, "pa", "desktop", safety_drafts.resolve(draft, {}, {}, False))
    _save(clean, safety_rules.ACCEPTED, rule_id="synthetic")
    text = _block(clean)
    assert "Red flags: some saved entries were skipped" in text
    assert "open red flags" not in text and "Nothing waiting to be done today" not in text


def test_entries_to_reconcile_are_a_health_line(clean, monkeypatch):
    page_model = medications.page_model
    monkeypatch.setattr(medications, "page_model", lambda *a, **k: page_model(*a, **k) | {"reconcile": [{}, {}]})
    block = _build(clean)
    assert block.health == [{"text": "2 medication differences to sort out", "href": "/medications?profile=pa#reconcile"}]


def test_entries_to_reconcile_are_read_from_the_database(demo):
    (demo.data_root / "verified" / "pa" / f"{'aa' * 8}.json").write_text(json.dumps({
        "doc_id": "aa" * 8, "source_kind": "digital", "doc_type": "visit_note", "doc_date": "2026-01-05", "pages": 1,
        "revision": 1, "machine": "desktop", "verified_at": "2026-01-05T00:00:00Z",
        "med_mentions": [{"page": 1, "name_raw": "SynthMed", "dose_raw": "10 mg", "context": "med_list"}],
    }), encoding="utf-8")
    rebuild.run_rebuild(demo.ctx, demo.ctx.load())
    waiting = len(reconcile.open_rows(demo.ctx.cache_db, demo.data_root, "pa"))
    assert waiting
    block = _build(demo)
    other = waiting - sum(r["kind"] in reconcile.MENTION_KINDS for r in reconcile.open_rows(demo.ctx.cache_db, demo.data_root, "pa"))
    lines = [h["text"] for h in block.health if h["href"].endswith("#reconcile")]
    assert lines == ([f"{other} medication difference{'' if other == 1 else 's'} to sort out"] if other else [])
    (later,) = block.later  # a paper's lines are for when the person likes, and never a task
    assert later["href"].endswith("#paper-medicines")


@pytest.mark.parametrize("waiting, words", [(1, "1 page needs you"), (3, "3 pages need you")])
def test_upkeep_is_one_row_however_many_pages_wait(clean, waiting, words):
    state = ServeState(ctx=clean.ctx, port=54362, mode="fixtures")
    cfg = clean.ctx.load()
    statuses = upkeep.reading(state, cfg)
    for path in list(statuses)[:waiting]:
        statuses[path] = upkeep.Status(upkeep.WAITING, "synthetic")
    block = loose_ends.build(state, cfg, "pa", statuses)
    assert block.upkeep == [{"text": f"Records & setup: {words}", "href": "/records"}]


def _event_file(fx) -> Path:
    return next((fx.data_root / "events" / "pa").rglob("*.jsonl"))


@pytest.mark.parametrize("rebuilt", [False, True])
def test_a_write_cut_short_blocks_the_clear_state(clean, rebuilt):
    with _event_file(clean).open("ab") as f:
        f.write(b'{"id": "ev-cut')
    if rebuilt:
        rebuild.run_rebuild(clean.ctx, clean.ctx.load())
    text = _block(clean)
    assert "Saved entries: some lines in the event files can't be read" in text and "Nothing waiting to be done today" not in text


def test_a_line_that_is_json_but_no_entry_is_named(clean):
    with _event_file(clean).open("ab") as f:
        f.write(b"[1, 2]\n")
    assert "Saved entries: some lines in the event files can't be read" in _block(clean)


def test_a_verified_folder_no_profile_owns_does_not_block_the_clear_state(clean):
    source = next(p for p in (clean.data_root / "verified" / "pa").glob("*.json") if not p.name.startswith("."))
    record = json.loads(source.read_text(encoding="utf-8")) | {"doc_id": "ffff0000ffff0000"}
    folder = clean.data_root / "verified" / "pz"
    folder.mkdir()
    (folder / "ffff0000ffff0000.json").write_text(json.dumps(record), encoding="utf-8")
    rebuild.run_rebuild(clean.ctx, clean.ctx.load())
    assert _block(clean).startswith("Nothing waiting to be done today")


def _follow_up_card(fx) -> str:
    return unescape(re.search(r'id="dash-followups">.*?</article>', _home(fx), re.S).group(0))


@pytest.mark.parametrize("error, says, not_says", [
    (PermissionError("held"), "The follow-ups couldn't be read.", "Update database"),
    (sqlite3.DatabaseError("synthetic"), "Update database on Setup", "couldn't be read"),
])
def test_the_follow_up_card_says_why_it_is_empty(clean, monkeypatch, error, says, not_says):
    def fail(*_a, **_k):
        raise error

    monkeypatch.setattr(followups, "closed_in_files", fail)
    card = _follow_up_card(clean)
    assert says in card and not_says not in card


@pytest.mark.parametrize("days_old, line", [(None, "No backup is recorded yet"), (31, "Backup is overdue: the last one was 31 days ago"), (30, None)])
def test_a_missing_or_overdue_backup_is_a_loose_end(clean, days_old, line):
    path = clean.ctx.local / backup.STATUS_FILE
    if days_old is None:
        path.unlink()
    else:
        day = date.today() - timedelta(days=days_old)
        path.write_text(json.dumps({"last_backup_date": day.isoformat(), "files": 1, "size_bytes": 1}), encoding="utf-8")
    block = _build(clean)
    text = _block(clean)
    if line is None:
        assert block.clear and "backup" in block.checked and text.startswith("Nothing waiting to be done today")
    else:
        assert block.upkeep == [{"text": line, "href": "/setup#backup"}] and "backup" not in block.checked
        assert "Nothing waiting to be done today" not in text and line in text
