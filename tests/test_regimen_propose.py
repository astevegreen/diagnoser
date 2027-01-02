"""`diagnoser regimen propose` (run 2 item 12): an agent's proposal changes nothing until the owner confirms it on the page."""

import json
import re
import sqlite3

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import events, reconcile, regimen, regimen_propose
from diagnoser.cli import ALLOWLIST
from diagnoser.fixtures import OWNER
from diagnoser.rebuild import build, run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

STATIN = "it-00000000000000a1"
DOC = "e" * 16


@pytest.fixture
def pfx(fx):
    """A logged statin for `pa`, one verified document, the settings confirmed and the cache built."""
    events.append(fx.data_root, "pa", "desktop", events.new(regimen.ADDED, "2026-01-01T09:00:00Z", item_id=STATIN, name="Atorvastatin",
                                                           item_kind="rx", ingredients=["atorvastatin"]))
    events.append(fx.data_root, "pa", "desktop", events.new(regimen.STARTED, "2026-01-01T09:01:00Z", item_id=STATIN, date="2024-01-10",
                                                           precision="day", dose_amount=10, dose_unit="mg"))
    doc = {"doc_id": DOC, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1, "lab_results": []}
    (fx.data_root / "verified" / "pa" / f"{DOC}.json").write_text(json.dumps(doc), encoding="utf-8")
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _rows(fx, sql, *args):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def _log_state(fx):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return (conn.execute("SELECT * FROM regimen_items").fetchall(), conn.execute("SELECT * FROM regimen_periods").fetchall(),
                [(p["name_entered"], p["dose_amount"]) for p in regimen.regimen_on(conn, "pa", "2025-06-01")])
    finally:
        conn.close()


def test_a_proposal_alone_leaves_the_log_and_regimen_on_unchanged(pfx, run):
    before = _log_state(pfx)
    code, out, err = run(pfx.ctx, "regimen", "propose", "pa", "Vitamin D3", "--kind", "supplement", "--ingredient", "cholecalciferol",
                         "--dose", "1000", "--unit", "IU", "--start", "2019", "--doc", DOC)
    assert code == 0, err
    assert "pa" in out and "Vitamin" not in out  # tokens and counts only
    counts, _ = run_rebuild(pfx.ctx, pfx.cfg)
    assert _log_state(pfx) == before == ([before[0][0]], before[1], [("Atorvastatin", 10.0)])
    assert (counts["regimen_proposals"], counts["regimen_proposals_skipped"]) == (1, 0)
    (kind, status, proposal), = _rows(pfx, "SELECT kind, status, proposal FROM reconciliation_items WHERE kind = 'proposed'")
    proposal = json.loads(proposal)
    assert (kind, status, proposal["by"]) == ("proposed", "open", "agent")
    assert proposal["proposal_id"].startswith("pr-") and proposal["entry"] == {
        "name": "Vitamin D3", "item_kind": "supplement", "ingredients": ["cholecalciferol"], "dose_amount": 1000.0, "dose_unit": "IU",
        "start": {"date": "2019", "precision": "year"}, "doc_id": DOC}


def test_the_proposal_id_is_the_same_on_every_rebuild(pfx, run):
    run(pfx.ctx, "regimen", "propose", "pa", "Ibuprofen", "--kind", "otc", "--start", "2025-03", "--stop", "2025-04")
    run_rebuild(pfx.ctx, pfx.cfg)
    first = _rows(pfx, "SELECT proposal FROM reconciliation_items WHERE kind = 'proposed'")
    run_rebuild(pfx.ctx, pfx.cfg)
    assert _rows(pfx, "SELECT proposal FROM reconciliation_items WHERE kind = 'proposed'") == first


@pytest.mark.parametrize("argv, words", [
    (["pz", "Ibuprofen"], "profile"),  # not in the cache
    (["pa", "Ibuprofen", "--start", "March 2025"], "YYYY"),
    (["pa", "Ibuprofen", "--start", "2025-02-30"], "real date"),
    (["pa", "Ibuprofen", "--start", "2025-04", "--stop", "2025-03"], "before the start"),
    (["pa", "Ibuprofen", "--dose", "-5"], "positive"),
    (["pa", " "], "name"),
    (["pa", "Ibuprofen", "--doc", "f" * 16], "doc_id"),  # no such document
    (["pa", "Ibuprofen", "--doc", "not-a-doc"], "doc_id"),
    (["pb", "Ibuprofen", "--doc", DOC], "doc_id"),  # another profile's document
])
def test_propose_refuses_what_wouldnt_fit_and_writes_nothing(pfx, run, argv, words):
    code, _, err = run(pfx.ctx, "regimen", "propose", *argv)
    assert code == 2 and words in err
    run_rebuild(pfx.ctx, pfx.cfg)
    assert _rows(pfx, "SELECT COUNT(*) FROM reconciliation_items WHERE kind = 'proposed'") == [(0,)]


def test_propose_needs_the_settings_gate(fx, run):
    run_rebuild(fx.ctx, fx.cfg)
    code, _, _ = run(fx.ctx, "regimen", "propose", "pa", "Ibuprofen")
    assert code == 3


def _event(fx, ts, **fields):
    events.append(fx.data_root, "pa", "desktop", events.new(regimen_propose.PROPOSED, ts, **fields))


def test_rebuild_skips_a_proposal_that_doesnt_fit(pfx):
    good = {"name": "Ibuprofen", "item_kind": "otc", "start": {"date": None, "precision": "unknown"}}
    _event(pfx, "2026-02-01T00:00:00Z", proposal_id="pr-00000000000000aa", by="agent", entry=good)
    _event(pfx, "2026-02-01T00:01:00Z", proposal_id="pr-00000000000000aa", by="agent", entry=good)  # id used twice
    _event(pfx, "2026-02-01T00:02:00Z", proposal_id="pr-1", by="agent", entry=good)
    _event(pfx, "2026-02-01T00:03:00Z", proposal_id="pr-00000000000000bb", by="agent", entry=good | {"item_kind": "drug"})
    _event(pfx, "2026-02-01T00:04:00Z", proposal_id="pr-00000000000000cc", by="agent", entry="Ibuprofen")
    _event(pfx, "2026-02-01T00:05:00Z", proposal_id="pr-00000000000000dd", by="agent", entry=good | {"dose_amount": True})
    _event(pfx, "2026-02-01T00:06:00Z", proposal_id="pr-00000000000000ee", by="agent", entry=good | {"doc_id": "f" * 16})  # no such doc
    _event(pfx, "2026-02-01T00:07:00Z", proposal_id="pr-00000000000000ff", by="agent", entry=good | {"doc_id": DOC})  # pa's own: kept
    conn = sqlite3.connect(":memory:")
    try:
        counts = build(conn, pfx.data_root)
        assert (counts["regimen_proposals"], counts["regimen_proposals_skipped"]) == (2, 6)
        assert counts["regimen_events_skipped"] == 0  # the log's replay never sees them
    finally:
        conn.close()


def test_the_rebuild_summary_counts_proposals(pfx, run):
    run(pfx.ctx, "regimen", "propose", "pa", "Ibuprofen")
    code, out, _ = run(pfx.ctx, "rebuild")
    assert code == 0 and "1 agent proposal(s) waiting on the page" in out


def test_the_help_says_the_owner_confirms_on_the_page():
    assert "confirms it on the page" in ALLOWLIST["regimen"][1]


# ---- confirming a proposal on the Medications page ------------------------------------

PORT = 8777
ORIGIN = f"http://127.0.0.1:{PORT}"
IBU = "it-00000000000000b2"
VITD = ("Vitamin D3", "--kind", "supplement", "--ingredient", "cholecalciferol", "--dose", "1000", "--unit", "IU",
        "--start", "2019", "--stop", "2020-06", "--doc", DOC)
ADD = {"action": "reconcile_confirm", "mode": "add", "name": "Vitamin D3", "item_kind": "supplement",
       "ingredients": "cholecalciferol", "date": "2019", "dose_amount": "2000", "dose_unit": "IU", "stop_date": "2020-06"}


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _post(c, data, profile="pa", headers=None):
    return c.post(f"/medications/{profile}", data=data, headers={"Origin": ORIGIN} if headers is None else headers)


def _propose(fx, run, *argv, profile="pa"):
    """Propose through the CLI, rebuild, and return the new row's key."""
    code, _, err = run(fx.ctx, "regimen", "propose", profile, *argv)
    assert code == 0, err
    run_rebuild(fx.ctx, fx.cfg)
    keys = _rows(fx, "SELECT r.key FROM reconciliation_items r JOIN profiles p USING (profile_id) "
                     "WHERE r.kind = 'proposed' AND p.token = ? ORDER BY r.id", profile)
    return keys[-1][0]


def _answers(fx, profile="pa"):
    return [ev for _, ev in events.read(fx.data_root, (reconcile.ANSWERED,), profile)]


def _log(fx):
    return regimen.replay(events.read(fx.data_root, regimen.EVENT_KINDS, "pa"))


def _form(page, key, mode):
    return page.split(f'name="key" value="{key}"><input type="hidden" name="mode" value="{mode}">', 1)[1].split("</form>", 1)[0]


def test_confirm_shows_the_add_form_filled_in_from_the_proposal(pfx, run):
    key = _propose(pfx, run, *VITD)
    before = events.read(pfx.data_root, regimen.EVENT_KINDS, "pa")
    page = _client(pfx).get("/medications").text
    form = _form(page, key, "add")
    for want in ('value="Vitamin D3"', '<option value="supplement" selected>', ">cholecalciferol</textarea>",
                 'name="dose_amount" inputmode="decimal"', 'value="1000"', 'value="IU"',
                 'name="date_partial" size="10" value="2019"',
                 'name="stop_date_partial" size="10" value="2020-06"'):
        assert want in form, want
    assert re.search(r'<input type="date"[^>]*name="date" value=""', form)
    assert re.search(r'<input type="date"[^>]*name="stop_date" value=""', form)
    scripts = re.findall(r"<script\b[^>]*>.*?</script>", page, re.I | re.S)
    assert f"<code>{DOC}</code>" in page and len(scripts) == 1 and 'src="/static/enhance.js"' in scripts[0]
    assert f'value="{key}"><input type="hidden" name="mode" value="start">' not in page  # nothing to start again on the log
    assert events.read(pfx.data_root, regimen.EVENT_KINDS, "pa") == before  # showing the forms writes nothing


def test_submit_writes_reconciled_events_and_answers_the_row(pfx, run):
    key = _propose(pfx, run, *VITD)
    c = _client(pfx)
    r = _post(c, ADD | {"key": key})  # the owner corrected the dose before saving
    assert r.status_code == 303 and "msg=rec_confirmed" in r.headers["location"]
    log = _log(pfx)
    new = next(k for k, v in log.items.items() if v["name_entered"] == "Vitamin D3")
    assert (log.items[new]["kind"], [i["name"] for i in log.items[new]["rxcui_ingredients"]]) == ("supplement", ["cholecalciferol"])
    (period,) = [p for p in log.periods if p["item_id"] == new]
    assert (period["start_date"], period["start_precision"], period["stop_date"], period["dose_amount"], period["source"]) == (
        "2019", "year", "2020-06", 2000.0, "reconciled")
    (ev,) = _answers(pfx)
    assert (ev["key"], ev["action"], ev["item_id"]) == (key, "confirm", new)
    assert key not in c.get("/medications").text  # the row leaves the page at once
    counts, _ = run_rebuild(pfx.ctx, pfx.cfg)
    assert _rows(pfx, "SELECT status, resolution FROM reconciliation_items WHERE key = ?", key) == [("resolved", "confirm")]
    assert _rows(pfx, "SELECT source, start_date, stop_date FROM regimen_periods WHERE item_id = ?", new) == [("reconciled", "2019", "2020-06")]
    assert counts["regimen_events_skipped"] == 0
    assert key not in c.get("/medications").text


@pytest.mark.parametrize("stop,msg", [("2026-01-20", "rec_confirmed"), ("2026-02-10", "rec_confirmed_flag"), ("", "rec_confirmed_flag")])
def test_a_confirmed_course_is_read_with_its_stop_before_it_raises_a_red_flag(pfx, run, stop, msg):
    from diagnoser import issues, safety_drafts, safety_rules

    draft = next(d for d in safety_drafts.DRAFTS if d.draft_id == "sr-fq-tendon")
    safety_rules.accept(pfx.data_root, "pa", "desktop", safety_drafts.resolve(draft, {"window": "during", "action": "help"}, {}, False))
    iid = "is-00000000000000a1"
    events.append(pfx.data_root, "pa", "desktop", events.new(issues.REPORTED, issue_id=iid, issue="Zindle"))
    events.append(pfx.data_root, "pa", "desktop", events.new(issues.CHECKIN, issue_id=iid, local_date="2026-02-05", signs=["tendon_new"]))
    key = _propose(pfx, run, "Cipro", "--kind", "rx", "--start", "2026-01-10")
    r = _post(_client(pfx), {"action": "reconcile_confirm", "mode": "add", "key": key, "name": "Cipro", "item_kind": "rx",
                             "date": "2026-01-10", "stop_date": stop})
    assert r.status_code == 303 and r.headers["location"].endswith(f"msg={msg}")
    assert len(issues.load(pfx.data_root, "pa").open_hits("pa")) == (msg == "rec_confirmed_flag")


def test_a_proposal_can_be_confirmed_with_a_stop_and_no_start(pfx, run):
    key = _propose(pfx, run, "Zindlestat", "--kind", "rx")
    form = {"action": "reconcile_confirm", "mode": "add", "key": key, "name": "Zindlestat", "item_kind": "rx"}
    r = _post(_client(pfx), form | {"side_effect": "yes"})  # ticked, but no date: refused, not left out in silence
    assert r.status_code == 422 and "give the stop date too" in r.text
    assert _post(_client(pfx), form | {"stop_date": "2026-01-20"}).status_code == 303
    log = regimen.replay(events.read(pfx.data_root, regimen.EVENT_KINDS, "pa"))
    item_id = next(k for k, v in log.items.items() if v["name_entered"] == "Zindlestat")
    assert [(p["start_precision"], p["stop_date"]) for p in log.periods if p["item_id"] == item_id] == [("unknown", "2026-01-20")]


def test_a_confirmation_cut_short_and_sent_again_is_still_read_as_one_save(pfx, run, monkeypatch):
    from diagnoser import issues, safety_drafts, safety_rules

    draft = next(d for d in safety_drafts.DRAFTS if d.draft_id == "sr-fq-tendon")
    safety_rules.accept(pfx.data_root, "pa", "desktop", safety_drafts.resolve(draft, {"window": "during", "action": "help"}, {}, False))
    iid = "is-00000000000000a1"
    events.append(pfx.data_root, "pa", "desktop", events.new(issues.REPORTED, issue_id=iid, issue="Zindle"))
    events.append(pfx.data_root, "pa", "desktop", events.new(issues.CHECKIN, issue_id=iid, local_date="2026-02-05", signs=["tendon_new"]))
    key = _propose(pfx, run, "Cipro", "--kind", "rx", "--start", "2026-01-10")
    form = {"action": "reconcile_confirm", "mode": "add", "key": key, "name": "Cipro", "item_kind": "rx",
            "date": "2026-01-10", "stop_date": "2026-01-20"}
    append = events.append

    def cut_short(root, profile, machine, event):
        if event["kind"] == regimen.STOPPED:
            raise OSError("made up")
        return append(root, profile, machine, event)

    monkeypatch.setattr(events, "append", cut_short)
    assert _post(_client(pfx), form).status_code == 422
    monkeypatch.setattr(events, "append", append)
    assert _post(_client(pfx), form).headers["location"].endswith("msg=rec_confirmed")
    saved = [ev["save_id"] for _, ev in events.read(pfx.data_root, regimen.EVENT_KINDS, "pa") if ev.get("reconciles") == key]
    assert len(saved) == 3 and len(set(saved)) == 1
    assert issues.load(pfx.data_root, "pa").open_hits("pa") == []


def test_a_proposal_naming_a_logged_item_starts_a_period_on_it(pfx, run):
    _stopped_ibuprofen(pfx)
    key =_propose(pfx, run, "Ibuprofen 200 mg", "--kind", "otc", "--dose", "200", "--unit", "mg", "--start", "2025-03")
    c = _client(pfx)
    page = c.get("/medications").text
    start = _form(page, key, "start")
    assert "it names Ibuprofen" in start and f'<option value="{IBU}" selected>' in start and 'value="2025-03"' in start
    assert page.index(f'value="{key}"><input type="hidden" name="mode" value="start">') < page.index(
        f'value="{key}"><input type="hidden" name="mode" value="add">')  # the item on the log is offered first
    r = _post(c, {"action": "reconcile_confirm", "key": key, "mode": "start", "item_id": IBU, "date": "2025-03",
                  "dose_amount": "200", "dose_unit": "mg"})
    assert r.status_code == 303 and "msg=rec_confirmed" in r.headers["location"]
    log = _log(pfx)
    assert sorted(log.items) == [STATIN, IBU]  # no duplicate item
    assert (log.open[IBU]["start_date"], log.open[IBU]["dose_amount"], log.open[IBU]["source"]) == ("2025-03", 200.0, "reconciled")
    assert [(e["action"], e["item_id"]) for e in _answers(pfx)] == [("confirm", IBU)]


def test_a_proposal_naming_an_item_being_taken_offers_no_second_start(pfx, run):
    key = _propose(pfx, run, "Atorvastatin", "--kind", "rx", "--start", "2025-01")
    c = _client(pfx)
    page = c.get("/medications").text
    assert "which is on the current list" in page and f'value="{key}"><input type="hidden" name="mode" value="start">' not in page
    r = _post(c, {"action": "reconcile_confirm", "key": key, "mode": "start", "item_id": STATIN, "date": "2025-01"})
    assert r.status_code == 422 and "already being taken" in r.text
    assert _answers(pfx) == []


def test_a_foreign_closed_or_unknown_proposal_is_refused(pfx, run):
    c = _client(pfx)
    theirs = _propose(pfx, run, "Ibuprofen", "--kind", "otc", profile="pb")
    ours = _propose(pfx, run, *VITD)
    before = events.read(pfx.data_root, regimen.EVENT_KINDS, "pa")
    for key in (theirs, "proposed:pr-0000000000000000", ""):
        r = _post(c, ADD | {"key": key})
        assert r.status_code == 422 and "no longer open" in r.text
    assert _post(c, {"action": "reconcile_dismiss", "key": ours, "reason": "already on the log"}).status_code == 303
    r = _post(c, ADD | {"key": ours})  # dismissed, so closed
    assert r.status_code == 422 and "no longer open" in r.text
    assert events.read(pfx.data_root, regimen.EVENT_KINDS, "pa") == before
    assert [e["action"] for e in _answers(pfx)] == ["dismiss"] and _answers(pfx, "pb") == []


def test_only_a_proposal_can_be_confirmed(pfx, run):
    path = pfx.data_root / "verified" / "pa" / f"{DOC}.json"
    doc = json.loads(path.read_text(encoding="utf-8")) | {"med_mentions": [{"page": 1, "name_raw": "Examplezole", "context": "med_list"}]}
    path.write_text(json.dumps(doc), encoding="utf-8")
    run_rebuild(pfx.ctx, pfx.cfg)
    _propose(pfx, run, *VITD)
    ((key,),) = _rows(pfx, "SELECT key FROM reconciliation_items WHERE kind = 'rx_without_record'")
    r = _post(_client(pfx), ADD | {"key": key})
    assert r.status_code == 422 and "only an agent&#39;s proposal" in r.text
    assert _answers(pfx) == []


def test_a_double_submit_writes_once(pfx, run):
    key = _propose(pfx, run, *VITD)
    c = _client(pfx)
    first, second = _post(c, ADD | {"key": key}), _post(c, ADD | {"key": key})
    assert [r.status_code for r in (first, second)] == [303, 303] and "msg=rec_confirmed" in second.headers["location"]
    assert [v["name_entered"] for v in _log(pfx).items.values()].count("Vitamin D3") == 1
    assert len(_answers(pfx)) == 1


@pytest.mark.parametrize("headers", [{}, {"Origin": "http://evil.example"}])
def test_a_post_without_our_origin_is_refused(pfx, run, headers):
    key = _propose(pfx, run, *VITD)
    before = events.read(pfx.data_root, regimen.EVENT_KINDS, "pa")
    assert _post(_client(pfx), ADD | {"key": key}, headers=headers).status_code == 403
    assert events.read(pfx.data_root, regimen.EVENT_KINDS, "pa") == before and _answers(pfx) == []


def _stopped_ibuprofen(fx):
    for ts, kind, fields in [
        ("2026-01-02T09:00:00Z", regimen.ADDED, {"name": "Ibuprofen", "item_kind": "otc", "ingredients": ["ibuprofen"]}),
        ("2026-01-02T09:01:00Z", regimen.STARTED, {"date": "2023", "precision": "year"}),
        ("2026-01-02T09:02:00Z", regimen.STOPPED, {"date": "2023-12", "precision": "month"}),
    ]:
        events.append(fx.data_root, "pa", "desktop", events.new(kind, ts, item_id=IBU, **fields))


PERIOD_FIELDS = ("dose_unit", "reason", "stop_reason", "frequency_text")


@pytest.mark.parametrize("mode, field", [("add", f) for f in ("name", "ingredients", "form_route", *PERIOD_FIELDS)]
                         + [("start", f) for f in PERIOD_FIELDS])
def test_a_typed_identifier_is_refused_by_kind(pfx, run, mode, field):
    _stopped_ibuprofen(pfx)
    key = _propose(pfx, run, *VITD)
    data = ADD | {"key": key, field: f"from {OWNER}"} | ({"frequency": "once a day"} if field == "frequency_text" else {})
    if mode == "start":
        data |= {"mode": "start", "item_id": IBU}
    before = events.read(pfx.data_root, regimen.EVENT_KINDS, "pa")
    r = _post(_client(pfx), data)
    assert r.status_code == 422 and "identifier" in r.text and "known" in r.text
    assert OWNER not in r.text.split("Not saved", 1)[1].split("</p>", 1)[0]
    assert events.read(pfx.data_root, regimen.EVENT_KINDS, "pa") == before and _answers(pfx) == []


def test_a_retry_after_the_answer_failed_to_write_makes_no_second_item(pfx, run, monkeypatch):
    key = _propose(pfx, run, *VITD)
    c = _client(pfx)
    real = events.append

    def failing(root, profile, machine, ev):
        if ev["kind"] == reconcile.ANSWERED:
            raise OSError("the disk is full")
        return real(root, profile, machine, ev)

    monkeypatch.setattr(events, "append", failing)
    r = _post(c, ADD | {"key": key})
    assert r.status_code == 422 and "be written; try again" in r.text
    assert _answers(pfx) == [] and key in c.get("/medications").text  # the log entries are in, the row is still open
    monkeypatch.setattr(events, "append", real)
    r = _post(c, ADD | {"key": key})
    assert r.status_code == 303 and "msg=rec_confirmed" in r.headers["location"]
    (new,) = [k for k, v in _log(pfx).items.items() if v["name_entered"] == "Vitamin D3"]  # one item, not two
    assert [(e["action"], e["item_id"]) for e in _answers(pfx)] == [("confirm", new)]
    assert len([p for p in _log(pfx).periods if p["item_id"] == new]) == 1


def _fails_at(monkeypatch, n):
    """The nth append of the next batch fails."""
    real, calls = events.append, []

    def failing(root, profile, machine, ev):
        calls.append(ev)
        if len(calls) == n:
            raise OSError("the disk is full")
        return real(root, profile, machine, ev)

    monkeypatch.setattr(events, "append", failing)
    return lambda: monkeypatch.setattr(events, "append", real)


@pytest.mark.parametrize("n", [2, 3, 4])  # the start, the stop, the answer
def test_a_retry_writes_the_start_and_stop_that_are_missing(pfx, run, monkeypatch, n):
    key = _propose(pfx, run, *VITD)
    c = _client(pfx)
    form = ADD | {"key": key, "date": "2026-01-05", "stop_date": "2026-02-05"}
    restore = _fails_at(monkeypatch, n)
    assert _post(c, form).status_code == 422
    restore()
    assert _post(c, form).status_code == 303
    (new,) = [k for k, v in _log(pfx).items.items() if v["name_entered"] == "Vitamin D3"]
    (p,) = [p for p in _log(pfx).periods if p["item_id"] == new]
    assert (p["start_date"], p["stop_date"], p["source"]) == ("2026-01-05", "2026-02-05", "reconciled")
    assert [(e["action"], e["item_id"]) for e in _answers(pfx)] == [("confirm", new)]


def test_a_retry_leaves_what_the_owner_logged_on_the_item_since(pfx, run, monkeypatch):
    key = _propose(pfx, run, *VITD)
    c = _client(pfx)
    form = ADD | {"key": key, "date": "2026-01-05", "stop_date": "2026-02-05"}
    restore = _fails_at(monkeypatch, 2)  # the item is in, its start isn't
    assert _post(c, form).status_code == 422
    restore()
    (new,) = [k for k, v in _log(pfx).items.items() if v["name_entered"] == "Vitamin D3"]
    assert _post(c, {"action": "start", "item_id": new, "date": "2026-03-01"}).status_code == 303
    assert _post(c, form).status_code == 303
    assert [(p["start_date"], p["stop_date"]) for p in _log(pfx).periods if p["item_id"] == new] == [("2026-03-01", None)]
    assert len(_answers(pfx)) == 1


def test_a_retry_of_a_start_on_a_logged_item_writes_the_answer(pfx, run, monkeypatch):
    _stopped_ibuprofen(pfx)
    key = _propose(pfx, run, *VITD)
    c = _client(pfx)
    form = ADD | {"key": key, "mode": "start", "item_id": IBU, "date": "2026-11-01", "stop_date": ""}
    restore = _fails_at(monkeypatch, 2)
    assert "be written; try again" in _post(c, form).text
    restore()
    assert _post(c, form).status_code == 303  # not "already being taken": the start is this form's own
    assert [(e["action"], e["item_id"]) for e in _answers(pfx)] == [("confirm", IBU)]


def _half_written(fx, run, monkeypatch, n, **form):
    """A confirm whose nth append failed: its key and the events written so far."""
    _stopped_ibuprofen(fx)
    key = _propose(fx, run, *VITD)
    restore = _fails_at(monkeypatch, n)
    assert _post(_client(fx), ADD | {"key": key, "date": "2026-11-01", "stop_date": ""} | form).status_code == 422
    restore()
    return key, events.read(fx.data_root, regimen.EVENT_KINDS, "pa")


def test_a_retry_that_picks_another_item_than_the_one_begun_is_refused(pfx, run, monkeypatch):
    key, before = _half_written(pfx, run, monkeypatch, 2)  # the new item is in, its start isn't
    c = _client(pfx)
    form = ADD | {"key": key, "date": "2026-11-01", "stop_date": ""}
    for other in ({"mode": "start", "item_id": IBU}, {"name": "Cholecalciferol"}):
        r = _post(c, form | other)
        assert r.status_code == 422 and "already went to Vitamin D3" in r.text
    assert events.read(pfx.data_root, regimen.EVENT_KINDS, "pa") == before and _answers(pfx) == []
    (new,) = [k for k, v in _log(pfx).items.items() if v["name_entered"] == "Vitamin D3"]
    assert _post(c, form | {"mode": "start", "item_id": new}).status_code == 303  # its own start form finishes it
    assert [p["start_date"] for p in _log(pfx).periods if p["item_id"] == new] == ["2026-11-01"]
    assert [e["item_id"] for e in _answers(pfx)] == [new]


def test_a_retry_that_adds_an_item_after_a_start_on_a_logged_one_is_refused(pfx, run, monkeypatch):
    key, before = _half_written(pfx, run, monkeypatch, 2, mode="start", item_id=IBU)  # started, not answered
    for name in ("Vitamin D3", "Ibuprofen"):
        r = _post(_client(pfx), ADD | {"key": key, "name": name, "date": "2026-11-01", "stop_date": "2026-11-20"})
        assert r.status_code == 422 and "already went to Ibuprofen" in r.text
    assert events.read(pfx.data_root, regimen.EVENT_KINDS, "pa") == before and _answers(pfx) == []


def test_a_retry_may_not_start_another_item_that_is_being_taken(pfx, run, monkeypatch):
    key, before = _half_written(pfx, run, monkeypatch, 2)
    assert _post(_client(pfx), {"action": "start", "item_id": IBU, "date": "2026-11-02"}).status_code == 303
    r = _post(_client(pfx), ADD | {"key": key, "mode": "start", "item_id": IBU, "date": "2026-11-03", "stop_date": ""})
    assert r.status_code == 422 and "already being taken" in r.text
    assert len(events.read(pfx.data_root, regimen.EVENT_KINDS, "pa")) == len(before) + 1


# ---- which logged item a proposal names ---------------------------------------------------


def _log_items(*rows):
    return {item_id: {"name_entered": name, "rxcui_ingredients": [{"name": i, "rxcui": None} for i in ings]} for item_id, name, *ings in rows}


PLAIN = ("a", "Alphadrug", "Alphadrug")
COMBO = ("b", "Duopill", "Alphadrug", "Betadrug")
BRAND = ("e", "Brandname", "Alphadrug")


@pytest.mark.parametrize("items, name, ingredients, want", [
    ([PLAIN], "Alphadrug 20 mg", [], "a"),
    ([PLAIN], "Alphadrug 20 mg", ["alphadrug"], "a"),
    ([PLAIN], "Brandname", ["Alphadrug calcium"], "a"),
    ([PLAIN], "Alphadrug / Betadrug", ["Alphadrug", "Betadrug"], None),  # a combination isn't the plain drug it holds
    ([PLAIN], "Duopill", ["Alphadrug", "Betadrug"], None),
    ([COMBO], "Alphadrug", ["Alphadrug"], None),  # nor the other way round
    ([COMBO], "Alphadrug", [], None),
    ([PLAIN, COMBO], "Other brand", ["Betadrug", "Alphadrug"], "b"),
    ([PLAIN, COMBO], "Alphadrug", ["Alphadrug"], "a"),
    ([COMBO], "Other brand", ["Alphadrug", "Gammadrug"], None),  # one ingredient shared
    ([COMBO], "Other brand", ["Alphadrug", "Betadrug", "Gammadrug"], None),
    ([("c", "Duopill", "Duopill")], "Duopill 10 mg", ["Alphadrug", "Betadrug"], "c"),  # logged by its brand, no ingredients given
    ([("c", "Duopill", "Duopill"), COMBO[:1] + ("Elsewhere",) + COMBO[2:]], "Duopill 10 mg", ["Alphadrug", "Betadrug"], "c"),  # own name first
    ([("a", "Alphadrug", "Alphadrug"), ("d", "Alphadrug", "Alphadrug", "Betadrug")], "alphadrug", ["Alphadrug", "Betadrug"], "d"),
    ([PLAIN], "Zetadrug", [], None),
    ([BRAND], "Brandname Plus", ["Alphadrug", "Betadrug"], None),  # a brand isn't its "Plus"
    ([BRAND, COMBO], "Brandname Plus", ["Alphadrug", "Betadrug"], "b"),
    ([BRAND], "Brandname 20 mg", ["Alphadrug"], "e"),
    ([PLAIN], "Alphadrug", ["Alphadrug", "Betadrug"], None),  # named after one of its ingredients
    ([COMBO], "Duopill", ["Alphadrug", "Betadrug", "Gammadrug"], "b"),  # the same name, its ingredients listed otherwise
    ([("f", "Alphadrug / Betadrug", "Alphadrug / Betadrug")], "Duopill", ["Alphadrug", "Betadrug"], "f"),  # logged by its joined names
    ([("f", "Alphadrug and Betadrug", "Alphadrug and Betadrug")], "Duopill", ["Betadrug", "Alphadrug"], "f"),
    ([("f", "Alphadrug / Betadrug / Gammadrug", "Alphadrug / Betadrug / Gammadrug")], "Duopill", ["Alphadrug", "Betadrug"], None),
    ([PLAIN, COMBO], "Alphadrug / Betadrug", [], "b"),  # none listed: the fuller match
    ([("e", "Brandname", "Brandname")], "Brandname Plus", ["Alphadrug", "Betadrug"], None),
])
def test_a_proposal_matches_the_same_product_only(items, name, ingredients, want):
    assert reconcile.match_item(_log_items(*items), {"name": name, "ingredients": ingredients}) == want


def test_a_combination_proposal_keeps_the_start_form_while_its_plain_drug_is_taken(pfx, run):
    assert _post(_client(pfx), {"action": "add", "name": "Alphadrug", "item_kind": "rx", "date": "2026-01-05"}).status_code == 303
    assert _post(_client(pfx), {"action": "add", "name": "Duopill", "item_kind": "rx"}).status_code == 303
    key = _propose(pfx, run, "Alphadrug with Betadrug", "--kind", "rx", "--ingredient", "Alphadrug", "--ingredient", "Betadrug",
                   "--start", "2026-02-01")
    page = _client(pfx).get("/medications").text
    assert key in page and "It names Alphadrug" not in page and _form(page, key, "start")


def test_reconcile_confirm_refuses_saved_phone_alias_name(pfx, run):
    from diagnoser import phone

    _stopped_ibuprofen(pfx)
    key = _propose(pfx, run, *VITD)
    phone.save_alias(pfx.data_root, "pa", "Vitamin D3", IBU)
    before = events.read(pfx.data_root, regimen.EVENT_KINDS, "pa")
    r = _post(_client(pfx), ADD | {"key": key})
    assert r.status_code == 422 and "already uses that name" in r.text
    assert events.read(pfx.data_root, regimen.EVENT_KINDS, "pa") == before and _answers(pfx) == []


def test_propose_refuses_dose_amount_matching_listed_number(pfx, run):
    ident = pfx.data_root / "private" / "identities.json"
    data = json.loads(ident.read_text(encoding="utf-8"))
    data["profiles"]["pa"]["identifiers"] = ["41555"]
    ident.write_text(json.dumps(data), encoding="utf-8")
    code, out, err = run(pfx.ctx, "regimen", "propose", "pa", "Vitamin D3", "--kind", "supplement",
                         "--dose", "41555", "--unit", "IU", "--start", "2026-01")
    assert code != 0 and "dose_amount" in err and not out


def test_a_proposal_naming_an_item_with_a_later_stop_says_nothing_can_be_logged_yet(pfx, run):
    events.append(pfx.data_root, "pa", "desktop", events.new(regimen.STOPPED, "2026-01-02T09:00:00Z", item_id=STATIN, date="2099-01-01",
                                                            precision="day"))
    _propose(pfx, run, "Atorvastatin", "--kind", "rx", "--start", "2025-01")
    page = _client(pfx).get("/medications").text
    assert "nothing can be logged for it until its stop on 1 Jan 2099" in page


def test_a_retry_with_another_dose_than_the_first_try_saved_is_refused(pfx, run, monkeypatch):
    key = _propose(pfx, run, *VITD)
    c = _client(pfx)
    form = ADD | {"key": key, "date": "2026-01-05", "stop_date": "2026-02-05"}
    restore = _fails_at(monkeypatch, 3)  # the item and its start are in, the stop isn't
    assert _post(c, form).status_code == 422
    restore()
    before = events.read(pfx.data_root, regimen.EVENT_KINDS, "pa")
    for other in ({"dose_amount": "4000"}, {"date": "2026-01-06"}):
        r = _post(c, form | other)
        assert r.status_code == 422 and "cut short after it saved part of it on Vitamin D3" in r.text
    assert events.read(pfx.data_root, regimen.EVENT_KINDS, "pa") == before and _answers(pfx) == []
    assert _post(c, form | {"name": "vitamin d3"}).status_code == 303  # the same form, a name as the phone matches it
    (p,) = [p for p in _log(pfx).periods if p["source"] == "reconciled"]
    assert (p["start_date"], p["stop_date"], p["dose_amount"]) == ("2026-01-05", "2026-02-05", 2000)


def test_a_retry_after_the_first_try_was_taken_back_saves_it_again(pfx, run, monkeypatch):
    key = _propose(pfx, run, *VITD)
    c = _client(pfx)
    form = ADD | {"key": key, "date": "2026-01-05", "stop_date": ""}
    restore = _fails_at(monkeypatch, 3)  # the item and its start are in, the answer isn't
    assert _post(c, form).status_code == 422
    restore()
    (first,) = [k for k, v in _log(pfx).items.items() if v["name_entered"] == "Vitamin D3"]
    (start,) = _log(pfx).entries[first]
    assert _post(c, {"action": "take_back", "item_id": first, "entry_id": start["id"], "newest": start["id"]}).status_code == 303
    assert first in _log(pfx).withdrawn
    assert _post(c, form).status_code == 303
    log = _log(pfx)
    (p,) = [p for p in log.periods if p["source"] == "reconciled"]
    assert p["item_id"] != first and p["start_date"] == "2026-01-05" and p["item_id"] in log.open
    assert [(e["action"], e["item_id"]) for e in _answers(pfx)] == [("confirm", p["item_id"])]
