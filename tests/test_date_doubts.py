"""Reports read automatically whose date order is in doubt later come back to Review, and their rows are held (date_order.doubted)."""

from __future__ import annotations

import json
import sqlite3
from html import unescape
from types import SimpleNamespace
from html.parser import HTMLParser

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import (
    cli, date_order, extract, rebuild, review_files, review_form, review_queue, review_rulings, review_save,
    review_trust, rowkey, setup_actions, setup_papers, setup_reading, skipped, trust,
)
from diagnoser.date_order import DAY_FIRST, LAB, MONTH_FIRST, NEVER, PERSON, SETTING, UNSET
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from diagnoser.serve.results import read_note
from diagnoser.serve.tasks import TaskCancelled
from test_date_order import MARCH, MAY, ORIGIN, PORT, _day, reports  # noqa: F401  (a fixture)

SAVED = {"profile": "pa", "display_name": "Person"}


@pytest.fixture
def auto(reports):  # noqa: F811
    """A report read automatically, day first, because Setup said so."""
    reports.verify(reports.add("2025-03-01"))  # the lab's first report, checked by a person: it says nothing of the order
    reports.setting(DAY_FIRST)
    reports.doc = reports.add()
    rec = reports.verified(reports.doc)
    assert _day(rec) == MARCH and rec["date_order_basis"] == "setting" and _listed(reports) == {}
    return reports


@pytest.fixture
def taught(reports):  # noqa: F811
    """A report read automatically, day first, because a person said so of the lab's earlier one."""
    first = reports.add("06/04/2025")
    reports.switch(first, DAY_FIRST)
    reports.verify(first)
    reports.doc = reports.add()
    assert reports.verified(reports.doc)["date_order_basis"] == "lab" and _listed(reports) == {}
    return reports


def _listed(r) -> dict[str, str]:
    """The reason the queue page gives for each report whose dates are in doubt."""
    return {i["doc_id"]: i["date_doubt"].partition(", so month and day")[0] for i in review_queue.queue_items(r.root, auto_read=True) if i["date_doubt"]}


def _why(reason: str) -> str:
    return date_order.DOUBTS[reason]


def _loaded(r, doc) -> int:
    """How many results of a document count, from a fresh database."""
    r.fx.ctx.save(r.fx.cfg)
    rebuild.run_rebuild(r.fx.ctx, r.fx.cfg)
    return _in_database(r, doc)[0]


def _in_database(r, doc) -> tuple[int, int]:
    conn = sqlite3.connect(r.fx.ctx.cache_db)
    try:
        return (conn.execute("SELECT COUNT(*) FROM lab_results WHERE doc_id = ?", (doc,)).fetchone()[0],
                conn.execute("SELECT held_rows FROM documents WHERE doc_id = ?", (doc,)).fetchone()[0])
    finally:
        conn.close()


def _files(r) -> dict:
    return {p: p.read_bytes() for d in ("verified", "staging") for p in (r.root / d).rglob("*.json")}


def _client(r) -> TestClient:
    r.fx.ctx.save(r.fx.cfg)
    return TestClient(create_app(ServeState(ctx=r.fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


# ---- what is found --------------------------------------------------------------------------


@pytest.mark.parametrize(("setting", "why"), [(MONTH_FIRST, SETTING), (None, UNSET)])
def test_a_changed_setting_brings_the_report_back_and_holds_its_rows(auto, setting, why):
    assert _loaded(auto, auto.doc) == 2
    auto.setting(setting)
    before = _files(auto)
    assert _listed(auto) == {auto.doc: _why(why)}
    assert _loaded(auto, auto.doc) == 0 and _in_database(auto, auto.doc)[1] == 2
    assert _files(auto) == before  # no date is changed, and nothing is written
    auto.setting(DAY_FIRST)
    assert _listed(auto) == {} and _loaded(auto, auto.doc) == 2


def test_a_waiting_report_that_proves_the_other_order_brings_it_back_until_dismissed(taught):
    proving = taught.add("03/14/2025")
    assert taught.verified(proving) is None and _listed(taught) == {taught.doc: _why(LAB)}
    assert _loaded(taught, taught.doc) == 0
    review_save.dismiss(taught.root, "pa", proving, "desktop")
    assert _listed(taught) == {} and _loaded(taught, taught.doc) == 2
    review_save.restore(taught.root, "pa", proving, "desktop")
    assert _listed(taught) == {taught.doc: _why(LAB)}


def test_a_verified_report_that_proves_the_other_order_brings_it_back(auto):
    proving = auto.add("03/14/2025")
    auto.verify(proving)
    assert _listed(auto) == {auto.doc: _why(LAB)}
    staging = auto.staged(auto.doc)
    assert staging["status"] == "auto_read" and _day(auto.verified(auto.doc)) == MARCH


def test_an_order_that_only_ruled_the_other_out_is_doubted_by_the_lab(auto):
    path, target = review_files.staging_path(auto.root, "pa", auto.doc), review_files.verified_path(auto.root, "pa", auto.doc)
    staging = auto.staged(auto.doc)
    staging["date_order"] |= {"ruled_out": [MONTH_FIRST], "basis": "ruled_out"}
    path.write_text(json.dumps(staging), encoding="utf-8")
    target.write_text(json.dumps(auto.verified(auto.doc) | {"date_order_basis": "ruled_out"}), encoding="utf-8")
    auto.setting(MONTH_FIRST)
    assert _listed(auto) == {}  # a setting never outweighs the document
    path.unlink()
    assert _listed(auto) == {}  # nor what the verified file still says of it
    auto.verify(auto.add("03/14/2025"))
    assert _listed(auto) == {auto.doc: _why(LAB)}


def test_another_labs_or_persons_report_says_nothing(taught):
    taught.add("03/14/2025", lab="Other Lab")
    rec = taught.verified(taught.doc)
    proving = {k: v for k, v in rec.items() if k != "reading"} | {"verified_at": "2026-01-01T00:00:00Z", "date_order": MONTH_FIRST, "date_order_basis": "proof"}
    mine = {p.stem: ("pa", taught.verified(p.stem)) for p in (taught.root / "verified" / "pa").glob("*.json")}
    assert date_order.doubted(taught.root, mine | {"e" * 16: ("pb", proving)}) == {}
    assert date_order.doubted(taught.root, mine | {"e" * 16: ("pa", proving)}) == {taught.doc: LAB}


# ---- what is never listed -------------------------------------------------------------------


def test_a_report_that_proved_its_order_is_never_listed(reports):  # noqa: F811
    reports.verify(reports.add("2025-03-01"))
    doc = reports.add("05/03/2025", also=["Drawn on 5 March 2025"])
    assert reports.verified(doc)["date_order_basis"] == "proof"
    reports.setting(MONTH_FIRST)
    reports.verify(reports.add("03/14/2025"))
    assert _listed(reports) == {} and _loaded(reports, doc) == 2


def test_a_report_a_person_gave_an_order_is_never_listed(reports):  # noqa: F811
    from diagnoser import date_settle

    reports.verify(reports.add("2025-03-01"))
    doc = reports.add()
    assert date_settle.switch(reports.root, "pa", doc, DAY_FIRST, reports.fx.cfg) == [doc]
    assert trust.is_auto_read_doc(reports.verified(doc))
    reports.setting(MONTH_FIRST)
    reports.verify(reports.add("03/14/2025"))
    assert _listed(reports) == {}


def test_a_report_with_no_date_to_read_both_ways_is_never_listed(auto):
    assert auto.verified(auto.add("05/05/2025"))["reading"]
    auto.setting(MONTH_FIRST)
    assert set(_listed(auto)) == {auto.doc}


def test_one_whose_rows_a_person_confirmed_isnt_listed_and_keeps_them(auto):
    rec = auto.verified(auto.doc)
    keys = rowkey.keys(rec, "lab_results")
    review_rulings.confirm_row(auto.root, "pa", auto.doc, "lab_results", keys[0], "desktop")
    auto.setting(MONTH_FIRST)
    assert set(_listed(auto)) == {auto.doc} and _loaded(auto, auto.doc) == 1
    review_rulings.confirm_row(auto.root, "pa", auto.doc, "lab_results", keys[1], "desktop")
    assert _listed(auto) == {} and _loaded(auto, auto.doc) == 2


# ---- checking one ---------------------------------------------------------------------------


@pytest.mark.parametrize(("order", "days"), [(DAY_FIRST, MARCH), (MONTH_FIRST, MAY)])
def test_verifying_it_settles_it_either_way(auto, order, days):
    auto.setting(MONTH_FIRST)
    m = auto.screen(auto.doc)
    assert m["date_order"]["unsure"] and m["date_order"]["order"] == DAY_FIRST and "Setup says" not in m["date_order"]["why"]
    assert _why(SETTING) in m["doc_checks"][0] and not any("Setup says" in lab["date_how"] for lab in m["labs"])
    auto.switch(auto.doc, order)
    assert _listed(auto) == {auto.doc: _why(SETTING)}  # a draft isn't a check yet
    assert not auto.screen(auto.doc)["date_order"]["unsure"]
    rec = auto.verify(auto.doc)
    assert _day(rec) == days and (rec["date_order"], rec["date_order_basis"]) == (order, "person")
    assert _listed(auto) == {} and _loaded(auto, auto.doc) == 2


def test_one_open_for_a_correction_says_so_too(auto):
    review_save.reopen(auto.root, "pa", auto.doc, "desktop")
    assert _listed(auto) == {}
    auto.setting(MONTH_FIRST)
    m = auto.screen(auto.doc)
    assert _listed(auto) == {auto.doc: _why(SETTING)} and m["reopened"] and m["date_order"]["unsure"]


def test_one_dismissed_and_restored_waits_with_its_order_worked_out_again(auto):
    auto.setting(None)
    review_save.dismiss(auto.root, "pa", auto.doc, "desktop")
    assert _listed(auto) == {} and auto.verified(auto.doc) is None
    review_save.restore(auto.root, "pa", auto.doc, "desktop")
    fact = auto.staged(auto.doc)["date_order"]
    assert (fact["basis"], fact["hold"]) == ("unset", True) and auto.screen(auto.doc)["date_order"]["unsure"]


# ---- files that say less --------------------------------------------------------------------


@pytest.mark.parametrize("left", [None, "{", "{}", '{"date_order": {"proof": []}}'])
def test_a_lost_staging_file_doesnt_hide_it(auto, left):
    path = review_files.staging_path(auto.root, "pa", auto.doc)
    path.unlink() if left is None else path.write_text(left, encoding="utf-8")
    assert review_trust.dates_in_doubt(auto.root) == {}
    auto.setting(MONTH_FIRST)
    assert review_trust.dates_in_doubt(auto.root) == {auto.doc: SETTING}


def test_without_a_staging_file_a_day_past_the_12th_is_in_no_doubt(auto):
    rec = json.loads(json.dumps(auto.verified(auto.doc)).replace("2025-03-05", "2025-03-25"))
    review_files.staging_path(auto.root, "pa", auto.doc).unlink()
    auto.setting(MONTH_FIRST)
    assert date_order.doubted(auto.root, {auto.doc: ("pa", rec)}) == {}


@pytest.mark.parametrize(("printed", "expected"), [("05/03/2025", {DAY_FIRST: SETTING, None: NEVER}), ("03/14/2025", {})])
def test_one_read_before_the_order_was_kept_was_read_month_first(auto, printed, expected):
    rec = {k: v for k, v in auto.verified(auto.doc).items() if not k.startswith("date_order")}
    staging = auto.staged(auto.doc)
    staging.pop("date_order")
    for r in staging["date_reads"]:
        r["printed"] = printed
    review_files.staging_path(auto.root, "pa", auto.doc).write_text(json.dumps(staging), encoding="utf-8")
    for order in (MONTH_FIRST, DAY_FIRST, None):
        auto.setting(order)
        assert date_order.doubted(auto.root, {auto.doc: ("pa", rec)}) == ({auto.doc: expected[order]} if order in expected else {})


# ---- the pages ------------------------------------------------------------------------------


class _Text(HTMLParser):
    def __init__(self, page: str):
        super().__init__()
        self.said = ""
        self.feed(page)

    def handle_data(self, data):
        self.said += data


def test_setup_says_so_and_the_database_holds_them_at_once(auto):
    assert _loaded(auto, auto.doc) == 2
    client = _client(auto)
    client.post("/setup/profiles", data=SAVED | {"date_order": MONTH_FIRST}, headers={"origin": ORIGIN})
    assert _in_database(auto, auto.doc) == (0, 2)
    assert "1 report read automatically earlier may have month and day swapped, so it waits in Review" in client.get("/setup").text
    queue = _Text(client.get("/review").text).said
    assert "Dates to check" in queue and _why(SETTING) in queue
    page = _Text(client.get(f"/review/pa/{auto.doc}").text).said
    assert _why(SETTING) in page and "Are these dates day first?" in page
    client.post("/setup/profiles", data=SAVED | {"date_order": DAY_FIRST}, headers={"origin": ORIGIN})
    assert _in_database(auto, auto.doc) == (2, 0)
    assert "month and day swapped" not in client.get("/setup").text


@pytest.fixture
def run_adds(taught, monkeypatch):
    """Has the next `extract.run_extract` bring one more report, printed as given, and report what `rep` says."""
    assert _loaded(taught, taught.doc) == 2
    preview = setup_papers.ExtractPreview(ready_pdf=1)
    monkeypatch.setattr(setup_reading, "select_extract_candidates", lambda *a, **k: ([], preview))
    monkeypatch.setattr(setup_reading, "check_extract_pages", lambda *a, **k: None)
    real = extract.run_extract

    def adds(printed, **rep):
        def run(*a, **k):
            with monkeypatch.context() as m:
                m.setattr(extract, "run_extract", real)
                taught.add(printed)
            return extract.ExtractReport(**({"staged": 1} | rep))

        monkeypatch.setattr(extract, "run_extract", run)
        return ServeState(ctx=taught.fx.ctx, port=PORT, mode="fixtures")

    return adds


def test_an_extract_that_brings_doubt_updates_the_database_and_says_so(taught, run_adds):
    assert "swapped" not in setup_reading.run_extract_action(run_adds("07/04/2025"), taught.fx.cfg, object())
    said = setup_reading.run_extract_action(run_adds("03/14/2025"), taught.fx.cfg, object())
    assert "2 reports read automatically earlier may have month and day swapped, so they wait in Review" in said
    assert _in_database(taught, taught.doc) == (0, 2)


def test_a_cancelled_extract_says_it_too(taught, run_adds):
    with pytest.raises(TaskCancelled, match="1 report read automatically earlier may have month and day swapped"):
        setup_reading.run_extract_action(run_adds("03/14/2025", cancelled=True), taught.fx.cfg, object())
    assert _in_database(taught, taught.doc) == (0, 2)


def test_an_extract_whose_update_fails_says_that_trends_still_counts_them(taught, run_adds, monkeypatch):
    def refuse(*a, **k):
        raise sqlite3.OperationalError("locked")

    state = run_adds("03/14/2025")
    monkeypatch.setattr(rebuild, "run_rebuild", refuse)
    said = setup_reading.run_extract_action(state, taught.fx.cfg, object())
    assert "month and day swapped" in said and "The database couldn't be updated with this yet, so Trends still counts them" in said
    assert _in_database(taught, taught.doc) == (2, 0)


def test_results_read_from_a_note_that_bring_doubt_update_the_database(taught, run_adds, monkeypatch):
    monkeypatch.setattr("diagnoser.serve.results.note_reading.Reading", lambda *a, **k: None)
    said = read_note(run_adds("03/14/2025"), taught.fx.cfg, SimpleNamespace(doc_id="e" * 16, revision=None), object())
    assert "1 report read automatically earlier may have month and day swapped" in said
    assert _in_database(taught, taught.doc) == (0, 2)


def test_the_command_says_to_update_the_database(taught, run_adds, run, monkeypatch):
    confirm_settings(taught.fx)
    monkeypatch.setattr(cli, "make_transcriber", object)
    for printed, told in (("07/04/2025", False), ("03/14/2025", True)):
        run_adds(printed)
        code, out, err = run(taught.fx.ctx, "extract", "--all", "--yes")
        assert code == 0, err
        assert ("month and day swapped" in out and "Trends still counts them: run `uv run diagnoser rebuild`" in out) is told


# ---- a waiting report's file that can't be read ---------------------------------------------


@pytest.mark.parametrize("left", [b"", b"\0" * 40, b"[]", None])
def test_a_waiting_file_that_cant_be_read_is_said_by_the_update_and_on_review(taught, run, left):
    path = review_files.staging_path(taught.root, "pa", taught.add("03/14/2025"))
    whole, place = path.read_bytes(), f"staging/pa/{path.name}"
    path.write_bytes(whole[:-40] if left is None else left)
    confirm_settings(taught.fx)
    code, out, err = run(taught.fx.ctx, "rebuild")
    assert code == 0 and "Skipped 1 report(s) waiting in Review that can't be read" in out and place in out, err
    client = _client(taught)
    for page in ("/review", "/"):
        assert client.get(page).text.count(place) == 1
    path.write_bytes(whole)  # synced since: Review looks at the files, the other pages at the last update
    assert place not in client.get("/review").text and place in client.get("/").text
    assert "need a look" not in setup_actions.run_rebuild_action(ServeState(ctx=taught.fx.ctx, port=PORT, mode="fixtures"), taught.fx.cfg)
    assert skipped.notices(taught.fx.ctx.cache_db) == []


def test_review_says_it_before_any_update_and_not_of_a_verified_report(taught):
    client = _client(taught)
    review_files.staging_path(taught.root, "pa", taught.doc).write_text("{", encoding="utf-8")
    assert "that can't be read, so they aren't in its list" not in unescape(client.get("/review").text)
    path = review_files.staging_path(taught.root, "pa", taught.add("03/14/2025"))
    path.write_text("{", encoding="utf-8")
    assert "that can't be read, so they aren't in its list" in unescape(client.get("/review").text)


# ---- a draft kept through a dismissal -------------------------------------------------------


def test_a_draft_dismissed_and_restored_keeps_its_warning(auto):
    auto.setting(MONTH_FIRST)
    review_form.save_draft(auto.root, "pa", auto.doc, auto.form(auto.doc, **{"lab-0-value_raw": "92"}))
    draft = auto.staged(auto.doc)["review"]
    review_save.dismiss(auto.root, "pa", auto.doc, "desktop")
    review_save.restore(auto.root, "pa", auto.doc, "desktop")
    before = _files(auto)
    assert auto.staged(auto.doc)["review"] == draft and _listed(auto) == {auto.doc: _why(SETTING)}
    m = auto.screen(auto.doc)
    assert m["date_order"]["unsure"] and "Setup says" not in m["date_order"]["why"] and m["labs"][0]["values"]["value_raw"] == "92"
    assert m["doc_checks"] == [f"{_why(SETTING)}, so month and day may be swapped here. Check each date."]  # nothing of it counts now
    assert _files(auto) == before
    auto.setting(DAY_FIRST)
    assert _listed(auto) == {} and not auto.screen(auto.doc)["date_order"]["unsure"]


def test_a_draft_that_says_the_order_isnt_doubted(auto):
    auto.setting(MONTH_FIRST)
    auto.switch(auto.doc, DAY_FIRST)
    review_save.dismiss(auto.root, "pa", auto.doc, "desktop")
    review_save.restore(auto.root, "pa", auto.doc, "desktop")
    assert _listed(auto) == {} and auto.screen(auto.doc)["doc_checks"] == []


def test_a_draft_whose_file_holds_a_persons_order_isnt_doubted(auto):
    auto.setting(MONTH_FIRST)
    review_form.save_draft(auto.root, "pa", auto.doc, auto.form(auto.doc))
    review_save.dismiss(auto.root, "pa", auto.doc, "desktop")
    review_save.restore(auto.root, "pa", auto.doc, "desktop")
    assert _listed(auto) == {auto.doc: _why(SETTING)}
    staging = auto.staged(auto.doc)
    staging["date_order"]["basis"] = PERSON
    review_files.staging_path(auto.root, "pa", auto.doc).write_text(json.dumps(staging), encoding="utf-8")
    assert _listed(auto) == {}


# ---- rows folded away -----------------------------------------------------------------------


def _flag_first(r, doc):
    path = review_files.staging_path(r.root, "pa", doc)
    checks = [{"table": "lab_results", "index": 0, "page": 1, "kind": "value_not_on_row"}]
    path.write_text(json.dumps(r.staged(doc) | {"checks": checks}), encoding="utf-8")


def test_no_row_of_a_doubted_report_is_folded_until_a_person_says_the_order(auto):
    _flag_first(auto, auto.doc)
    assert auto.screen(auto.doc)["folded"]["lab_results"]["rows"] == "1"
    auto.setting(MONTH_FIRST)
    assert auto.screen(auto.doc)["folded"] == {}
    auto.switch(auto.doc, DAY_FIRST)
    assert auto.screen(auto.doc)["folded"]["lab_results"]["rows"] == "1"


def test_no_row_of_a_report_held_for_its_order_is_folded(reports):  # noqa: F811
    doc = reports.add()
    assert reports.staged(doc)["date_order"]["hold"]
    _flag_first(reports, doc)
    assert reports.screen(doc)["folded"] == {} and not reports.verify(doc).get("not_checked")


def test_no_row_is_folded_when_only_the_verified_file_says_it_was_held(auto):
    target = review_files.verified_path(auto.root, "pa", auto.doc)
    rec = auto.verified(auto.doc)
    rec["reading"]["checks"] = [{"kind": date_order.UNSURE}, {"table": "lab_results", "index": 0, "page": 1, "kind": "value_not_on_row"}]
    target.write_text(json.dumps(rec), encoding="utf-8")
    review_files.staging_path(auto.root, "pa", auto.doc).unlink()
    m = auto.screen(auto.doc)
    assert m["folded"] == {} and m["flagged"] == 1


def test_an_open_correction_carries_no_counts_of_the_automatic_reading(auto):
    _flag_first(auto, auto.doc)
    auto.setting(MONTH_FIRST)
    item, = review_queue.queue_items(auto.root, auto_read=True)
    assert (item["auto_read_held"], item["reopened"]) == (2, False)
    review_save.reopen(auto.root, "pa", auto.doc, "desktop")
    item, = review_queue.queue_items(auto.root, auto_read=True)
    assert (item["auto_read_held"], item["auto_read_promoted"], item["reopened"]) == (0, 0, True) and item["date_doubt"]
