"""An event file that can't be opened (one Google Drive holds, or hasn't fetched) is counted and said, and whatever needs
the whole log waits for it. The pages, the refusals and the logs give a count, never a file's name. Invented data only."""

from __future__ import annotations

import json
import os
import re
from html import unescape
from pathlib import Path

import pytest
from dx_scenario import ISSUE, TODAY, add_item, ago, rebuild, scenario, stamp
from fastapi.testclient import TestClient

from diagnoser import brief, cli, events, evidence, issues, medications, phone, possibilities, regimen, setup_page
from diagnoser.errors import GateRefused, UserError
from diagnoser.serve import loose_ends, upkeep
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 54371
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
HELD = "zorblat"  # the other machine, whose files can't be opened
SAID = "1 file of saved entries couldn't be opened"

pytestmark = pytest.mark.usefixtures("steady_day")


@pytest.fixture
def held(fx, monkeypatch):
    """The scenario, and a second medicine in a file of the other machine that Drive holds. `held.open()` lets it go,
    `held.shut()` holds it again."""
    scenario(fx)
    events.append(fx.data_root, "pa", HELD, events.new(regimen.ADDED, stamp(2), item_id="it-000000b1", name="Latecillin", item_kind="rx",
                                                       ingredients=["Latecillin"]))
    rebuild(fx)
    real, shut = Path.read_bytes, [True]

    def read(path):
        if shut[0] and path.name.startswith(HELD):
            raise PermissionError(13, "held by another program", str(path))
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    fx.open, fx.shut = (lambda: shut.__setitem__(0, False)), (lambda: shut.__setitem__(0, True))
    return fx


def client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def text(c, path):
    r = c.get(path)
    assert r.status_code == 200 and HELD not in r.text
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", r.text)).split())


def test_the_reader_counts_what_it_could_not_open(held):
    evs, n = events.read_counted(held.data_root, regimen.EVENT_KINDS, "pa")
    assert n == 1 and evs == events.read(held.data_root, regimen.EVENT_KINDS, "pa")
    assert events.read_counted(held.data_root, regimen.EVENT_KINDS)[1] == 1
    assert events.read_counted(held.data_root, regimen.EVENT_KINDS, "pb") == ([], 0), "a person with no entries lacks none"
    assert medications.load(held.data_root, "pa").files_skipped == issues.load(held.data_root, "pa").files_skipped == 1
    assert medications.load(held.data_root, "pa").copy().files_skipped == 1
    held.open()
    assert events.read_counted(held.data_root, regimen.EVENT_KINDS, "pa")[1] == 0


@pytest.mark.plants_files
def test_a_folder_that_cannot_be_listed_counts_too(held, monkeypatch):
    held.open()
    real = os.scandir

    def scandir(path="."):
        if Path(path).parent.name == "pa" and Path(path).parent.parent.name == "events":
            raise PermissionError(13, "held", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    evs, n = events.read_counted(held.data_root, regimen.EVENT_KINDS, "pa")
    assert evs == [] and n >= 1


def test_home_issues_and_medications_say_so_until_it_opens(held):
    c = client(held)
    home, listed, meds = (text(c, p) for p in ("/?profile=pa", "/issues?profile=pa", "/medications?profile=pa"))
    assert home.count(f"{SAID} just now") == 2 and f"Red flags: {SAID}" in home and f"Medication list: {SAID}" in home
    assert "Nothing waiting to be done today" not in home and "Medication list is due" not in home
    assert f"{SAID} just now" in listed and "a red flag with it" in listed and "Left zindle pain" in listed
    assert f"{SAID} just now" in meds and "Fakeprofen" in meds
    for path in ("/?profile=pa", "/medications?profile=pa"):
        html = c.get(path).text
        assert "Confirm current list" not in html and "Confirm: nothing" not in html and 'name="shown"' not in html
    assert "Latecillin" not in {i["name_entered"] for i in medications.load(held.data_root, "pa").items.values()}
    held.open()
    for path in ("/?profile=pa", "/issues?profile=pa", "/medications?profile=pa"):
        assert "couldn't be opened" not in text(c, path)
    assert "Confirm current list" in text(c, "/medications?profile=pa") and "Latecillin" in text(c, "/medications?profile=pa")


def test_an_empty_list_is_never_shown_as_nothing_taken_or_no_issues(fx, monkeypatch):
    events.append(fx.data_root, "pa", HELD, events.new(issues.REPORTED, stamp(2), issue_id=ISSUE, issue="Vorple"))
    monkeypatch.setattr(Path, "read_bytes", lambda p, real=Path.read_bytes: (_ for _ in ()).throw(PermissionError(13, "x")) if p.name.startswith(HELD) else real(p))
    c = client(fx)
    home, meds = text(c, "/?profile=pa"), text(c, "/medications?profile=pa")
    assert "No active issues recorded" not in home and "No active issues in the entries that could be read" in home
    assert "Nothing is being taken." not in home + meds and "Confirm: nothing" not in home + meds


def test_the_list_cannot_be_confirmed_until_every_file_opens(held):
    c = client(held)
    before = medications.load(held.data_root, "pa").confirmed["pa"]
    form = {"action": "confirm", "items": ["it-000000a1"], "shown": [x["shown"] for x in medications.page_model(held.data_root, "pa")["current"]]}
    r = c.post("/medications/pa", data=form, headers=POST)
    assert r.status_code == 422 and f"Not saved: {SAID} just now" in unescape(r.text) and HELD not in r.text
    assert medications.load(held.data_root, "pa").confirmed["pa"] == before
    held.open()
    assert c.post("/medications/pa", data=form, headers=POST).status_code == 303
    assert medications.load(held.data_root, "pa").confirmed["pa"]["date"] == TODAY


def test_a_question_about_the_records_waits_too(held):
    """Its answer, or the medicine it would add, may be in the file that can't be opened."""
    held.open()
    paper = {"doc_id": "a0000000000000f1", "source_kind": "digital", "doc_type": "visit_note", "doc_date": ago(3), "pages": 1,
             "med_mentions": [{"page": 1, "name_raw": "Examplezole", "context": "med_list"}]}
    (held.data_root / "verified" / "pa" / "a0000000000000f1.json").write_text(json.dumps(paper), encoding="utf-8")
    rebuild(held)
    held.shut()
    key = medications.page_model(held.data_root, "pa", cache_db=held.ctx.cache_db)["reconcile"][0]["key"]
    form = {"action": "reconcile_dismiss", "key": key, "reason": "Asked twice"}
    r = client(held).post("/medications/pa", data=form, headers=POST)
    assert r.status_code == 422 and f"Not saved: {SAID} just now" in unescape(r.text)
    held.open()
    assert client(held).post("/medications/pa", data=form, headers=POST).status_code == 303


def test_a_medicine_can_still_be_logged_meanwhile(held):
    r = client(held).post("/medications/pa", data={"action": "add", "name": "Newthing", "item_kind": "rx", "date": ago(1)}, headers=POST)
    assert r.status_code == 303 and "Newthing" in {i["name_entered"] for i in medications.load(held.data_root, "pa").items.values()}


def test_no_run_starts_and_no_brief_is_made_while_a_red_flag_could_be_missing(held):
    """The database here holds the file's entries or, once it was rebuilt before they came, doesn't: neither lets a run by."""
    for make in (lambda: evidence.context(held.ctx.cache_db, held.data_root, ISSUE, today=TODAY), lambda: brief.current(held.data_root, held.ctx.cache_db, "pa")):
        with pytest.raises(UserError, match=SAID) as exc:
            make()
        assert HELD not in str(exc.value) and "rebuild" not in str(exc.value)
    with pytest.raises(GateRefused, match=SAID) as exc:
        evidence.check_gates(held.data_root, "pa", ISSUE, TODAY)
    assert HELD not in str(exc.value)
    assert possibilities.page_model(held.data_root, "pa")["files_said"] == SAID
    assert f"No new run: {SAID}" in text(client(held), "/possibilities?profile=pa")
    assert setup_page._cache_current(held.ctx.cache_db, held.data_root) == "unchecked"
    held.open()
    evidence.check_gates(held.data_root, "pa", ISSUE, TODAY)
    assert "No new run" not in text(client(held), "/possibilities?profile=pa")
    assert setup_page._cache_current(held.ctx.cache_db, held.data_root) == "current"


def test_loose_ends_never_reads_a_short_log_as_done(held):
    """Also when the file is held only while the log itself is read, and the check of the files just before it passed."""
    state, cfg = ServeState(ctx=held.ctx, port=PORT, mode="fixtures"), held.ctx.load()
    block = loose_ends.Block()
    loose_ends._health(state, block, held.data_root, "pa", events_ok=True)
    assert not block.clear and not {"open red flags", "medication list confirmation", "medication differences to sort out"} & set(block.checked)
    assert [line.split(":")[0] for line in block.unchecked if SAID in line] == ["Red flags", "Medication list"]
    whole = loose_ends.build(state, cfg, "pa", upkeep.reading(state, cfg, fresh=True))
    assert not whole.clear and HELD not in " ".join(whole.unchecked)


def test_the_phone_form_keeps_its_last_whole_list(held):
    path = held.data_root / "inbox" / "form_choices.json"
    path.unlink(missing_ok=True)
    assert phone.write_choices(held.data_root) is None and not path.exists()
    held.open()
    assert phone.write_choices(held.data_root) == path
    whole = path.read_bytes()
    assert "Latecillin" in {i["name"] for i in json.loads(whole)["items"]["pa"]}
    add_item(held, "it-000000c1", "Thirdol", ago(5))
    held.shut()
    rep = cli._run_phone(held.ctx.load())
    assert path.read_text(encoding="utf-8").encode() == whole.replace(b"\r\n", b"\n") and rep.choices_kept
    assert "weren't updated" in phone.summary(rep) and HELD not in phone.summary(rep)
    held.open()
    rep = cli._run_phone(held.ctx.load())
    assert not rep.choices_kept and "Thirdol" in path.read_text(encoding="utf-8") and "weren't updated" not in phone.summary(rep)
