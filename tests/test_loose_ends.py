"""Home's "No loose ends today" (serve/loose_ends.py): what it lists, and that it never says so falsely."""

from __future__ import annotations

import json
import re
import shutil
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser import followups, issues, medications, rebuild, review, safety_drafts, safety_rules, spotcheck, trends
from diagnoser.fixtures import demo_fixtures
from diagnoser.serve import loose_ends, upkeep
from diagnoser.serve.app import ServeState, create_app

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
    monkeypatch.setattr(upkeep, "reading", reading)
    monkeypatch.setattr(medications, "page_model", lambda *a, **k: real_meds(*a, **k) | {"stale": False, "skipped": 0})
    monkeypatch.setattr(trends, "open_follow_ups",
                        lambda *a, **k: [f | {"due": "no_date"} for f in real_follow_ups(*a, **k)])
    return demo


def test_nothing_left_says_what_was_checked_and_when(clean):
    text = _block(clean)
    assert text.startswith("No loose ends today")
    assert re.search(r"Checked \d{4}-\d\d-\d\d \d\d:\d\d: overdue follow-ups, medication list confirmation, Review, ", text)
    assert "This is about tasks, not about health." in text
    assert "Couldn't check" not in text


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
    assert text.startswith("Loose ends")
    order = [text.index(part) for part in ("overdue follow-up", "Medication list is due for confirmation", "Review: ")]
    assert order == sorted(order)
    assert "No loose ends today" not in text


def test_an_open_red_flag_is_listed_first(clean, monkeypatch):
    monkeypatch.setattr(issues.Book, "open_hits", lambda self, profile=None: [{"issue_id": None, "rule_id": "synthetic", "banner": "Synthetic banner"}])
    assert re.match(r"Loose ends .*? 1 open red flag waiting to be acknowledged Open", _block(clean))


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
    text = _block(clean)
    assert line in text.split("Couldn't check:", 1)[1]
    assert not text.startswith("No loose ends today")


def test_a_failed_source_changes_the_heading(clean, monkeypatch):
    monkeypatch.setattr(spotcheck, "page_model", _fail)
    assert _block(clean).startswith("Couldn't check everything")


def test_an_unreadable_inventory_is_named(clean):
    (clean.data_root / "private" / "inventory.json").write_text("{", encoding="utf-8")
    text = _block(clean)
    assert "Inventory: open the page to see why" in text
    assert "No loose ends today" not in text


def test_an_event_file_that_cannot_be_opened_is_named(clean, monkeypatch):
    real = Path.read_bytes

    def read_bytes(path):
        if path.suffix == ".jsonl":
            raise OSError("synthetic")
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    text = _block(clean)
    assert "Saved entries: an event file couldn't be opened" in text
    assert "No loose ends today" not in text


def test_an_event_line_that_cannot_be_read_is_named(clean):
    path = next((clean.data_root / "events" / "pa").rglob("*.jsonl"))
    with path.open("ab") as f:
        f.write(b"not an entry\n")
    text = _block(clean)
    assert "Saved entries: some lines in the event files can't be read" in text
    assert "No loose ends today" not in text


def test_no_database_is_said_with_the_way_to_make_one(clean):
    clean.ctx.cache_db.unlink()
    text = _block(clean)
    assert "Database: there is no database yet" in text
    assert "Follow-ups: they need a current database" in text
    assert "Update database on Setup" in text
    assert "No loose ends today" not in text


def test_a_record_verified_since_the_last_update_makes_the_database_stale(clean):
    source = next(p for p in (clean.data_root / "verified" / "pa").glob("*.json") if not p.name.startswith("."))
    record = json.loads(source.read_text(encoding="utf-8"))
    record["revision"] = (record.get("revision") or 1) + 1
    source.write_text(json.dumps(record), encoding="utf-8")
    text = _block(clean)
    assert "Database: the database is behind your files" in text
    assert "Follow-ups: they need a current database" in text
    assert "No loose ends today" not in text


def test_a_stale_database_still_lists_the_overdue_follow_ups_it_holds(demo):
    issues.act(demo.data_root, "pa", {"action": "create", "title": "Synthetic stiffness"}, "desktop")
    text = _block(demo)
    assert "overdue follow-up" in text and "Database: the database is behind your files" in text


def test_an_entry_saved_since_the_last_update_makes_the_database_stale(clean):
    issues.act(clean.data_root, "pa", {"action": "create", "title": "Synthetic stiffness"}, "desktop")
    text = _block(clean)
    assert "Database: the database is behind your files" in text
    assert "No loose ends today" not in text


def test_a_records_folder_that_is_gone_is_never_clear(demo):
    shutil.rmtree(demo.data_root)
    home = _home(demo)
    assert "No loose ends today" not in home


def test_setup_progress_is_below_the_cards_and_a_blocking_item_above_them(demo):
    home = _home(demo)
    assert home.index('class="dashboard-grid"') < home.index("Setup progress:")
    cfg = demo.ctx.load()
    cfg.agent_settings.antigravity_telemetry_off = False
    cfg.agent_settings.claude_training_off = False
    cfg.agent_settings.confirmed_at = ""
    demo.ctx.save(cfg)
    home = _home(demo)
    assert home.index("Agent data settings need confirmation") < home.index('id="loose-ends"')


def test_a_blocking_item_keeps_the_block_from_saying_nothing_is_left(clean, monkeypatch):
    real = loose_ends.build
    monkeypatch.setattr(loose_ends, "build", lambda state, cfg, profile, statuses, blocked=False: real(state, cfg, profile, statuses, True))
    text = _block(clean)
    assert text.startswith("Loose ends")
    assert "See what needs your attention above." in text
