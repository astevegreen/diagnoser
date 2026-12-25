"""The brief's allergies: NKA only on the person's own answer, "not recorded" otherwise (`allergy_log.py`)."""

import json
import re
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient
from test_brief import _verified

from diagnoser import allergy_log, brief, brief_agent, events, rowdrop, rowkey
from diagnoser.errors import UserError
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import ServeState, create_app

PORT = 54397
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
DAY = "2026-11-30"
DOC = "e000000000000001"
PEANUT = {"substance": "Synthetic peanut", "basis": "clinician", "page": 1}
NKA, NOT_RECORDED = "<h3>Allergies: NKA</h3>", "<h3>Allergies: not recorded</h3>"


def _act(fx, action, **form):
    return allergy_log.act(fx.data_root, "pa", {"action": action, **form}, "desktop", DAY)


def _printed(fx, rebuild=True, **kw):
    if rebuild:
        run_rebuild(fx.ctx, fx.cfg)
    return brief.render_html(brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY, **kw))


def _staged(fx, status="staged", text=None, **record):
    folder = fx.data_root / "staging" / "pa"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{DOC}.json").write_text(text or json.dumps({"doc_id": DOC, "profile": "pa", "status": status, "record": record}), encoding="utf-8")


@pytest.fixture
def afx(fx):
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def test_nothing_recorded_says_so_and_only_the_persons_answer_prints_nka(afx):
    html = _printed(afx, rebuild=False)
    assert NOT_RECORDED in html and "NKA" not in html
    assert _act(afx, "none") == "allergies_none"
    html = _printed(afx, rebuild=False)  # at once, from the files
    assert NKA in html and "not recorded" not in html
    (ev,) = [e for _who, e in events.read(afx.data_root, allergy_log.KINDS, "pa")]
    assert ev["kind"] == "allergies_none" and ev["date"] == DAY
    answer = allergy_log.standing(afx.data_root, "pa").none["id"]
    with pytest.raises(UserError, match="already changed"):
        _act(afx, "undo_none", answer="ev-other")
    _act(afx, "undo_none", answer=answer)
    assert NOT_RECORDED in _printed(afx, rebuild=False)


def test_leaving_the_allergies_out_never_yields_nka(afx):
    _act(afx, "none")
    b = brief.current(afx.data_root, afx.ctx.cache_db, "pa", DAY, hidden=("allergies",))
    assert "NKA" not in brief.render_html(b) and b["sections"]["allergies"]["none_known"] is None


def test_an_allergy_the_person_adds_ends_the_answer_for_good(afx):
    _act(afx, "none")
    _act(afx, "add", substance="Synthetic latex", reaction="rash")
    html = _printed(afx, rebuild=False)
    assert "<td>Synthetic latex</td><td>rash</td>" in html and "NKA" not in html
    assert _printed(afx).count("Synthetic latex") == 1  # not twice once the cache holds it too
    with pytest.raises(UserError, match="is on the list"):
        _act(afx, "none")
    (a,) = allergy_log.standing(afx.data_root, "pa").added
    _act(afx, "remove", allergy=a["id"])
    assert NOT_RECORDED in _printed(afx)  # asked again, never back to the old answer
    _act(afx, "restore", allergy=a["id"])
    assert "Synthetic latex" in _printed(afx)


@pytest.mark.parametrize("certainty", [None, "suspected"])
def test_a_verified_papers_allergy_doubted_or_not_ends_nka(afx, certainty):
    _act(afx, "none")
    _verified(afx, DOC, allergies=[PEANUT | ({"certainty": certainty} if certainty else {})])
    assert allergy_log.standing(afx.data_root, "pa").none is None
    assert "NKA" not in _printed(afx, rebuild=False)  # before Update database has read the paper
    html = _printed(afx)
    assert "Synthetic peanut" in html and "NKA" not in html
    with pytest.raises(UserError, match="names an allergy"):
        _act(afx, "none")


def test_dropping_a_papers_allergy_asks_again(afx):
    _verified(afx, DOC, allergies=[PEANUT])
    rec = json.loads((afx.data_root / "verified" / "pa" / f"{DOC}.json").read_text(encoding="utf-8"))
    key = rowkey.keys(rec, "allergies")[0]

    def drop(ts, status):
        events.append(afx.data_root, "pa", "desktop", events.new(rowdrop.KIND, ts, doc_id=DOC, table="allergies", row=0, row_key=key, status=status))

    drop("2026-11-01T09:00:00Z", "dropped")
    assert NOT_RECORDED in _printed(afx)
    _act(afx, "none")  # said after the drop, so it stands
    assert NKA in _printed(afx)
    drop("2099-01-01T09:00:00Z", "dropped")
    assert NOT_RECORDED in _printed(afx)


def test_a_correction_that_takes_a_papers_allergy_out_asks_again(afx):
    _act(afx, "none")
    _verified(afx, DOC)  # as corrected: the allergy is gone
    events.append(afx.data_root, "pa", "desktop", events.new(rowkey.REVISED, "2099-01-01T09:00:00Z", doc_id=DOC, rows={"lab_results": {"0" * 16: None}}))
    assert NKA in _printed(afx)  # another table's correction says nothing of allergies
    events.append(afx.data_root, "pa", "desktop", events.new(rowkey.REVISED, "2099-01-01T09:00:01Z", doc_id=DOC, rows={"allergies": {"0" * 16: None}}))
    assert NOT_RECORDED in _printed(afx)


@pytest.mark.parametrize("record", [{"allergies": [PEANUT]}, {"med_mentions": [{"name_raw": "Examplecillin", "context": "allergy", "page": 1}]}])
def test_a_paper_waiting_in_review_that_names_an_allergy_holds_nka(afx, record):
    _act(afx, "none")
    _staged(afx, **record)
    assert NOT_RECORDED in _printed(afx, rebuild=False)
    _staged(afx, "skipped", **record)  # dismissed: not this person's record
    assert NKA in _printed(afx, rebuild=False)


def test_a_medicine_a_verified_paper_names_as_an_allergy_holds_nka(afx):
    _act(afx, "none")
    _verified(afx, DOC, med_mentions=[{"name_raw": "Examplecillin", "context": "allergy", "page": 1}])
    assert NOT_RECORDED in _printed(afx)


@pytest.mark.parametrize("where", ["verified", "staging", "events"])
def test_a_file_that_may_hold_one_and_cant_be_read_holds_nka(afx, where):
    _act(afx, "none")
    if where == "verified":
        _verified(afx, DOC)
        (afx.data_root / "verified" / "pa" / f"{DOC}.json").write_text("half a", encoding="utf-8")
    elif where == "staging":
        _staged(afx, text="half a")
    else:
        path = next((afx.data_root / "events" / "pa").rglob("*.jsonl"))
        path.write_text(path.read_text(encoding="utf-8") + '{"half\n', encoding="utf-8")
    now = allergy_log.standing(afx.data_root, "pa")
    assert now.none and now.unread and not now.nka
    assert NOT_RECORDED in _printed(afx, rebuild=False)


def test_a_paper_that_says_nkda_is_never_the_persons_answer(afx):
    _verified(afx, DOC, notes=[{"page": 1, "text": "NKDA. No known drug allergies."}])
    assert NOT_RECORDED in _printed(afx)


@pytest.mark.parametrize("text", ["none", "NKDA", "NKA", "No known allergies", "no known drug allergies", "N/A"])
def test_typing_none_as_an_allergy_is_refused(afx, text):
    with pytest.raises(UserError, match="press No known allergies"):
        _act(afx, "add", substance=text)


def test_an_added_allergy_reaches_the_cache_and_agents_scrubbed(afx):
    _act(afx, "add", substance="Synthetic latex")
    run_rebuild(afx.ctx, afx.cfg)
    conn = sqlite3.connect(afx.ctx.cache_db)
    assert conn.execute("SELECT substance, basis, doc_id FROM allergies").fetchall() == [("Synthetic latex", "self", None)]
    conn.close()
    shown = json.loads(brief_agent.show(afx.data_root, afx.ctx.cache_db, "pa", today=DAY))["sections"]["allergies"]
    assert [r["substance"] for r in shown["rows"]] == ["Synthetic latex"] and shown["none_known"] is None


# ---- the page ----------------------------------------------------------------------------------------------------


@pytest.fixture
def page(afx):
    state = ServeState(ctx=afx.ctx, port=PORT, mode="real")
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return afx, client


def test_the_question_is_on_the_page_and_the_preview_until_answered(page):
    _, client = page
    for url in ("/briefs?profile=pa", "/briefs/pa/preview"):
        html = client.get(url).text
        assert "Any allergies?" in html and "No known allergies" in html and "Add an allergy" in html
    r = client.post("/briefs/pa/allergies", data={"action": "none", "return_to": "preview", "hide": "labs", "view": "printed"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/briefs/pa/preview?hide=labs&view=printed#allergies"
    html = client.get("/briefs/pa/preview").text
    assert NKA in html and "Any allergies?" not in html
    html = client.get("/briefs?profile=pa").text
    assert f"You said on {date.today().isoformat()}: no known allergies." in html and "Any allergies?" not in html
    ident = re.search(r'name="answer" value="([^"]+)"', html).group(1)
    r = client.post("/briefs/pa/allergies", data={"action": "undo_none", "answer": ident}, headers=POST)
    assert r.headers["location"] == "/briefs?profile=pa&msg=allergies_none_undone#allergies"
    assert "Any allergies?" in client.get("/briefs/pa/preview").text


def test_adding_taking_off_and_putting_back_on_the_page(page):
    _, client = page
    r = client.post("/briefs/pa/allergies", data={"action": "add", "substance": "none", "reaction": "typed"}, headers=POST)
    assert r.status_code == 422 and "press No known allergies" in r.text and 'value="typed"' in r.text
    assert client.post("/briefs/pa/allergies", data={"action": "add", "substance": "Synthetic latex"}, headers=POST).status_code == 303
    html = client.get("/briefs?profile=pa&msg=allergy_added").text
    assert "Allergy added." in html and "Any allergies?" not in html and "Take off" in html
    hit = client.post("/search", data={"q": "latex", "profile": "pa"}, headers=POST).text
    assert "added on Briefs" in hit
    ident = re.search(r'name="allergy" value="([^"]+)"', html).group(1)
    client.post("/briefs/pa/allergies", data={"action": "remove", "allergy": ident}, headers=POST)
    html = client.get("/briefs?profile=pa").text
    assert "Any allergies?" in html and "Put back" in html


def test_the_page_says_why_nka_is_held(page):
    fx, client = page
    _act(fx, "none")
    _staged(fx, allergies=[PEANUT])
    assert "names an allergy. Check that paper" in client.get("/briefs?profile=pa").text
    _staged(fx, text="half a")
    assert "The brief can&#39;t print NKA now" in client.get("/briefs?profile=pa").text or "The brief can't print NKA now" in client.get("/briefs?profile=pa").text


def test_another_site_cant_answer(page):
    fx, client = page
    assert client.post("/briefs/pa/allergies", data={"action": "none"}, headers={"Origin": "http://evil.example"}).status_code == 403
    assert not events.read(fx.data_root, allergy_log.KINDS, "pa")
