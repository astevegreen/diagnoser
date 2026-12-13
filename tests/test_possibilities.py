"""The Possibilities page, and the whole path: context -> JSON -> record-differential -> rebuild -> page (PLAN §5.3, §7)."""

import json
import re
import socket
import sqlite3
from html import unescape

import pytest
from conftest import confirm_settings
from dx_scenario import ISSUE, ago, exclude, put, rebuild, scenario, stamp
from fastapi.testclient import TestClient
from test_differential_record import submission

from diagnoser import differentials as dxm
from diagnoser import evidence, events, issues, redflags
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER
from diagnoser.serve.app import CSP, ServeState, create_app

PORT = 8777
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def post(c, data, profile="pa", headers=POST):
    return c.post(f"/possibilities/{profile}", data=data, headers=headers)


def text(c, profile="pa"):
    r = c.get(f"/possibilities?profile={profile}")
    assert r.status_code == 200
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", r.text)).split())


def section(c, anchor):
    html = c.get("/possibilities?profile=pa").text
    return html.split(f'id="{anchor}"', 1)[1].split("</section>", 1)[0]


def rulings(fx):
    return events.read(fx.data_root, dxm.EVENT_KINDS)


@pytest.fixture
def dx(fx):
    scenario(fx)
    rebuild(fx)
    return fx


@pytest.fixture
def recorded(dx):
    """A run on the scenario; gives (fixture, hyp_id)."""
    from diagnoser import differential_record as rec

    b = evidence.context(dx.ctx.cache_db, dx.data_root, ISSUE)
    run, _ = rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, submission(b))
    return dx, dxm.hyp_id(run["run_id"], 1)


def test_the_whole_path_on_synthetic_data(dx, run, tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("tried to open a network connection")

    monkeypatch.setattr(socket, "create_connection", refuse)
    confirm_settings(dx)
    code, out, err = run(dx.ctx, "context", ISSUE)
    assert code == 0, err
    path = tmp_path / "output.json"
    path.write_text(json.dumps(submission(json.loads(out))), encoding="utf-8")
    code, out, err = run(dx.ctx, "record-differential", ISSUE, str(path))
    assert code == 0, err
    dx.ctx.cache_db.unlink()
    code, out, err = run(dx.ctx, "rebuild")
    assert code == 0 and "Differentials: 1 run(s)" in out
    conn = sqlite3.connect(dx.ctx.cache_db)
    assert conn.execute("SELECT label, status FROM hypotheses").fetchall() == [("Synthetic glimmer finding", "proposed")]
    conn.close()
    page = text(client(dx))
    assert "Possibilities to discuss with a clinician" in page and "Not medical advice" in page
    assert "Synthetic glimmer finding (Z99.9) proposed" in page


def test_a_run_shows_both_sides_its_sources_and_the_review(recorded):
    fx, _ = recorded
    page = text(client(fx))
    assert "Left zindle pain" in page
    assert page.index("For symptom") < page.index("Against lab")
    assert re.search(r"document lab report, \d{4}-\d\d-\d\d [0-9a-f]{16} ?, page 1", page)  # type and date first, the id after
    assert "Regimen review: 2 items" in page and "Fakeprofen Not kept as a cause Synthetic. Synthetic note. Label sections were filtered." in page
    assert re.search(r"openfda_labels/\S+", page)
    for new in ("Could this item be the cause?", "Gene–drug notes", "About the drug label", "Why this status", "Why it's ruled out", "never skipped"):
        assert new in page
    for old in ("Considered as a cause", "PGx"):
        assert old not in page


def test_the_page_is_script_free_and_posts_need_the_origin(recorded):
    fx, hid = recorded
    c = client(fx)
    r = c.get("/possibilities")
    assert "<script" not in r.text and r.headers["content-security-policy"] == CSP
    home = c.get("/").text
    assert 'href="/possibilities"' in home or 'href="/possibilities?' in home
    for headers in ({}, {"Origin": "http://evil.example"}):
        assert post(c, {"action": "status", "hyp_id": hid, "status": "considering"}, headers=headers).status_code == 403
    assert not rulings(fx)


def test_a_status_is_saved_as_an_event_and_survives_rebuild(recorded):
    fx, hid = recorded
    c = client(fx)
    r = post(c, {"action": "status", "hyp_id": hid, "status": "considering", "reason": "Worth asking"})
    assert r.status_code == 303 and "msg=hypothesis_saved" in r.headers["location"]
    assert "(Z99.9) considering" in text(c) and "Worth asking" in text(c)
    rebuild(fx)
    conn = sqlite3.connect(fx.ctx.cache_db)
    assert conn.execute("SELECT status FROM hypotheses").fetchall() == [("considering",)]
    conn.close()


def test_a_save_refreshes_the_database_so_the_brief_still_opens(recorded):
    fx, hid = recorded
    c = client(fx)
    assert post(c, {"action": "status", "hyp_id": hid, "status": "considering"}).status_code == 303
    assert "Database refreshed." in text(c)  # shown here, not on whichever page opens next
    assert "Database refreshed." not in c.get("/issues?profile=pa").text
    conn = sqlite3.connect(fx.ctx.cache_db)
    assert conn.execute("SELECT status FROM hypotheses").fetchall() == [("considering",)]  # no rebuild by hand
    conn.close()
    assert c.get("/briefs/pa/preview").status_code == 200


def test_ruling_out_a_possibility_then_withdrawing_it(recorded):
    fx, hid = recorded
    c = client(fx)
    assert post(c, {"action": "rule_out", "hyp_id": hid, "basis": "owner_experience", "reason": ""}).status_code == 422
    assert post(c, {"action": "rule_out", "hyp_id": hid, "basis": "owner_experience", "reason": "Tried it."}).status_code == 303
    page = text(c)
    assert "Why you're withdrawing it" in page
    assert "Ruled out, because: Tried it." in page and "ruled out (own experience)" in page
    assert "Synthetic glimmer finding" in section(c, "one-issue") and "Synthetic glimmer finding" not in section(c, "everywhere")
    ((_, ev),) = rulings(fx)
    assert (ev["issue_id"], ev["code"], ev["scope"]) == (ISSUE, "Z99.9", "hypothesis")
    assert post(c, {"action": "status", "hyp_id": hid, "status": "confirmed"}).status_code == 422
    assert post(c, {"action": "withdraw", "excl_id": ev["excl_id"], "reason": "Wrong"}).status_code == 303
    assert "(Z99.9) proposed" in text(c) and "Wrong" in section(c, "withdrawn")
    assert post(c, {"action": "withdraw", "excl_id": ev["excl_id"]}).status_code == 422


def test_profile_wide_and_issue_rulings_are_shown_apart(recorded):
    fx, hid = recorded
    c = client(fx)
    doc = next((fx.data_root / "verified" / "pa").glob("[0-9a-f]*.json")).stem
    assert post(c, {"action": "rule_out", "label": "Fakeol", "scope": "allergen", "basis": "test_result", "reason": "Tested.", "issue_id": "",
                    "doc_id": doc, "page": "1"}).status_code == 303
    assert post(c, {"action": "rule_out", "label": "Fakeitis", "scope": "condition", "basis": "clinician_statement", "reason": "Said so.",
                    "issue_id": ISSUE}).status_code == 303
    assert post(c, {"action": "rule_out", "hyp_id": hid, "basis": "test_result", "reason": "Scan.", "everywhere": "on"}).status_code == 303
    wide, one = section(c, "everywhere"), section(c, "one-issue")
    assert "Fakeol" in wide and doc in wide and "Synthetic glimmer finding" in wide and "Fakeitis" not in wide
    assert "Fakeitis" in one and "Left zindle pain" in one and "Fakeol" not in one


@pytest.mark.parametrize("form", [
    {"label": ""}, {"scope": "other"}, {"basis": "guess"}, {"issue_id": "is-00ffffff"}, {"doc_id": "0000000000000000"}, {"doc_id": "../x"}, {"page": "1"},
    {"page": "x"}, {"hyp_id": "nope"}, {"action": "nope"}, {"reason": f"{OWNER} said"}, {"label": OWNER}, {"code": OWNER},
    {"code": "sore zindle"}, {"code": "Z99 Z98"}])
def test_a_ruling_that_does_not_fit_is_refused_and_not_written(recorded, form):
    fx, _ = recorded
    good = {"action": "rule_out", "label": "Fakeol", "scope": "allergen", "basis": "test_result", "reason": "Tested."}
    r = post(client(fx), good | form)
    assert r.status_code == 422 and "Not saved" in r.text and not rulings(fx)


def test_a_fuzzy_match_and_a_reopening_are_shown(dx):
    from diagnoser import differential_record as rec

    exclude(dx, label="Synthetic glimmer findings", reason="Scan was clear.")
    exclude(dx, "ex-00000002", label="Synthetic glimmer finding", reason="Test was negative.")
    rebuild(dx)
    b = evidence.context(dx.ctx.cache_db, dx.data_root, ISSUE)
    rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, submission(b, reopens=[{"excl_id": "ex-00000002", "because": "a new check-in"}]))
    page = text(client(dx))
    assert "May match something you ruled out: Synthetic glimmer findings (Scan was clear.)" in page
    assert re.search(r"Previously ruled out \(Test was negative\., [0-9-]{10}\), reopened because of a new check-in", page)


def test_a_ruling_is_shown_on_the_local_day_it_was_made(dx, monkeypatch):
    """A ruling made on an evening west of UTC (02:00Z the next day) shows that evening's day, as the brief and the reopen check read it."""
    from datetime import timedelta, timezone

    from diagnoser import dates
    from diagnoser import differential_record as rec

    put(dx, dxm.EXCLUDED, stamp(20, 2), excl_id="ex-00000001", scope="condition", label="Synthetic glimmer finding",
        basis="test_result", reason="Test was negative.")
    rebuild(dx)
    b = evidence.context(dx.ctx.cache_db, dx.data_root, ISSUE)
    rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, submission(b, reopens=[{"excl_id": "ex-00000001", "because": "a new check-in"}]))
    monkeypatch.setattr(dates, "LOCAL_ZONE", timezone(timedelta(hours=-5)))  # pinned after recording, so its `today` stays the machine's
    c = client(dx)
    assert f"Previously ruled out (Test was negative., {ago(21)}), reopened because of a new check-in" in text(c)
    wide = section(c, "everywhere")
    assert f", {ago(21)}" in wide and ago(20) not in wide


def test_a_ruling_made_after_the_run_marks_the_older_run_too(recorded):
    fx, _ = recorded
    exclude(fx, label="Synthetic glimmer finding", reason="Later test.")
    assert "May match something you ruled out: Synthetic glimmer finding (Later test.)" in text(client(fx))


def test_a_drug_ruled_out_after_the_run_marks_the_possibility_that_cites_it(dx):
    from diagnoser import differential_record as rec

    b = evidence.context(dx.ctx.cache_db, dx.data_root, ISSUE)
    (item,) = [i for i in b["medications"] if i["name"] == "Fakeprofen"]
    out = submission(b)
    out["hypotheses"][0]["evidence"].append({"direction": "for", "kind": "regimen", "ref": item["periods"][0]["ref"]})
    rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, out)
    c = client(dx)
    assert "May match" not in text(c)
    assert post(c, {"action": "rule_out", "label": "Fakeprofen", "scope": "drug", "basis": "owner_experience", "reason": "Stopped it.",
                    "code": ""}).status_code == 303
    assert "May match something you ruled out: Fakeprofen (Stopped it.)" in text(c)


def test_a_typed_code_is_kept_in_capitals(recorded):
    fx, _ = recorded
    assert post(client(fx), {"action": "rule_out", "label": "Fakeitis", "scope": "condition", "basis": "test_result", "reason": "x", "code": "k99.6"}).status_code == 303
    assert rulings(fx)[0][1]["code"] == "K99.6"


def test_ruling_out_a_possibility_without_an_icd10_code_keeps_its_rxcui(dx):
    from diagnoser import differential_record as rec

    def again(**hyp):
        b = evidence.context(dx.ctx.cache_db, dx.data_root, ISSUE)
        return rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, submission(b, icd10=None, rxcui="77", **hyp))[0]

    first = again()
    assert post(client(dx), {"action": "rule_out", "hyp_id": dxm.hyp_id(first["run_id"], 1), "basis": "test_result", "reason": "x"}).status_code == 303
    rebuild(dx)
    with pytest.raises(UserError, match="was ruled out"):
        again(label="Unlike wording")


def test_a_may_match_goes_when_its_ruling_is_withdrawn(dx):
    from diagnoser import differential_record as rec

    exclude(dx, label="Synthetic glimmer findings", reason="Scan was clear.")
    rebuild(dx)
    rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, submission(evidence.context(dx.ctx.cache_db, dx.data_root, ISSUE)))
    c = client(dx)
    assert "May match" in text(c)
    assert post(c, {"action": "withdraw", "excl_id": "ex-00000001"}).status_code == 303
    assert "May match" not in text(c)


def test_older_runs_are_a_link_away(recorded, monkeypatch):
    from diagnoser import possibilities

    fx, _ = recorded
    monkeypatch.setattr(possibilities, "RUNS_SHOWN", 1)
    first = next((fx.data_root / "differentials" / "pa").glob("*.json"))
    run = json.loads(first.read_text(encoding="utf-8")) | {"run_id": "20200101T000000Z-000001"}
    run["hypotheses"][0]["label"] = "Older wording"
    first.with_name("20200101T000000Z-000001.json").write_text(json.dumps(run), encoding="utf-8")
    c = client(fx)
    assert "1 older run not shown" in text(c) and "Older wording" not in text(c)
    everything = unescape(c.get("/possibilities?profile=pa&all=1").text)
    assert "Older wording" in everything and "not shown" not in everything


@pytest.mark.parametrize("damage", [
    lambda r: r["output"].update(regimen_review=["x"]), lambda r: r["output"].update(regimen_review=5),
    lambda r: r["hypotheses"][0].update(may_match=[{}]), lambda r: r["hypotheses"][0].update(reopened=[{"excl_id": "x"}]),
    lambda r: r["context"].update(medications=[{}])])
def test_a_damaged_run_is_named_and_the_rest_of_the_page_stays(recorded, damage):
    fx, _ = recorded
    path = next((fx.data_root / "differentials" / "pa").glob("*.json"))
    run = json.loads(path.read_text(encoding="utf-8"))
    damage(run)
    path.write_text(json.dumps(run), encoding="utf-8")
    page = text(client(fx))
    assert f"Run {run['run_id']} can't be shown" in page and "Rule something else out" in page


def test_a_run_file_that_cannot_be_read_is_reported(recorded, monkeypatch):
    fx, hid = recorded

    def locked(*args, **kwargs):
        raise OSError("C:/secret")

    monkeypatch.setattr(dxm, "read_runs", locked)
    c = client(fx)
    for r in (c.get("/possibilities?profile=pa"), post(c, {"action": "status", "hyp_id": hid, "status": "considering"})):
        assert r.status_code in (200, 422) and "try again" in r.text and "secret" not in r.text


def test_a_stale_medication_list_is_announced(dx, monkeypatch):
    from diagnoser import medications

    assert "No new run" not in text(client(dx))
    monkeypatch.setattr(medications, "STALE_DAYS", -1)
    assert re.search("No new run: the medication list of profile pa was last confirmed [0-9] days ago", text(client(dx)))


def test_a_red_flag_hold_is_announced_until_acknowledged(dx, monkeypatch):
    monkeypatch.setattr(redflags, "RULES", (redflags.Rule("r", frozenset({"checkin"}), lambda ctx: ctx["checkin"]["severity_0_10"] == 6, "b"),))
    c = client(dx)
    assert "A red flag holds Left zindle pain" in text(c)
    (hit,) = issues.load(dx.data_root, "pa").open_hits("pa")
    assert c.post("/issues/pa", data={"action": "ack", "key": hit["key"]}, headers=POST).status_code == 303
    assert "A red flag holds" not in text(c)


def test_one_profile_never_shows_or_rules_on_the_others_runs(recorded):
    fx, hid = recorded
    c = client(fx)
    assert "Synthetic glimmer finding" not in text(c, "pb")
    assert post(c, {"action": "status", "hyp_id": hid, "status": "dismissed"}, profile="pb").status_code == 422
    assert post(c, {"action": "rule_out", "hyp_id": hid, "basis": "test_result", "reason": "x"}, profile="pb").status_code == 422
    assert not rulings(fx)


def test_a_run_file_that_does_not_fit_is_reported_without_a_value(recorded):
    fx, hid = recorded
    path = next((fx.data_root / "differentials" / "pa").glob("*.json"))
    path.write_text('{"version": 1, "run_id": "Quillon"}', encoding="utf-8")
    r = client(fx).get("/possibilities?profile=pa")
    main = unescape(r.text).split("<main", 1)[1]
    assert r.status_code == 200 and "Can't be shown" in main and "Quillon" not in main


def test_rule_out_keeps_both_icd10_and_rxcui(recorded):
    fx, _hid = recorded
    path = next((fx.data_root / "differentials" / "pa").glob("*.json"))
    run_rec = json.loads(path.read_text(encoding="utf-8"))
    base = dict(run_rec["hypotheses"][0])
    run_rec["hypotheses"].append(base | {"label": "Drug-induced rash", "icd10": "L27.0", "rxcui": "12345"})
    run_rec["hypotheses"].append(base | {"label": "Peanut allergy", "icd10": None, "rxcui": None, "allergen": "peanut"})
    path.write_text(json.dumps(run_rec), encoding="utf-8")
    hid_both = f"{run_rec['run_id']}-{len(run_rec['hypotheses']) - 1}"
    hid_all = f"{run_rec['run_id']}-{len(run_rec['hypotheses'])}"
    c = client(fx)
    r1 = post(c, {"action": "rule_out", "hyp_id": hid_both, "basis": "clinician_statement", "reason": "ruled out"})
    assert r1.status_code == 303, r1.text
    r2 = post(c, {"action": "rule_out", "hyp_id": hid_all, "basis": "owner_experience", "reason": "tolerated"})
    assert r2.status_code == 303, r2.text
    rs = [ev for _p, ev in rulings(fx)]
    assert rs[0]["label"] == "Drug-induced rash" and rs[0]["code"] == "L27.0 12345"
    assert rs[1]["label"] == "Peanut allergy" and "code" not in rs[1]
