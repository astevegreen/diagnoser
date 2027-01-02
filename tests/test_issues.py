"""Issues and check-ins: events typed on the page or sent from the phone, replayed by rebuild (PLAN §5.1, §6 M2b)."""

import json
from html import unescape
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from diagnoser import brief, cli, events, issues, phone, redflags, regimen
from diagnoser.fixtures import EMAIL, MRN, SPOUSE, SSN
from diagnoser.rebuild import build, dump_hash, run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8776
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _post(c, data, profile="pa", headers=POST):
    return c.post(f"/issues/{profile}", data=data, headers=headers)


def _book(fx, profile="pa"):
    return issues.load(fx.data_root, profile)


def _issue(book, title):
    return next(i for i in book.issues.values() if i["title"] == title)


def _create(c, title="Left zindle pain", profile="pa", **extra):
    r = _post(c, {"action": "create", "title": title} | extra, profile=profile)
    assert r.status_code == 303 and "msg=issue_created" in r.headers["location"], r.text
    return r


def _issue_events(fx):
    return events.read(fx.data_root, issues.ISSUE_KINDS + (redflags.ACK,))


def _cache(fx):
    conn = sqlite3.connect(":memory:")
    counts = build(conn, fx.data_root)
    return conn, counts


def _ev(kind, ts, **fields):
    return events.new(kind, ts, **fields)


def _pid(conn, token):
    return conn.execute("SELECT profile_id FROM profiles WHERE token = ?", (token,)).fetchone()[0]


def _phone(fx, rid, profile, section, answers, at="2026-04-01T10:00:00Z"):
    """Drop one phone response for `profile` (EMAIL may log for pa and pb) and import it."""
    inbox = fx.data_root / "inbox" / "phone"
    inbox.mkdir(parents=True, exist_ok=True)
    resp = {"version": 1, "response_id": rid, "submitted_at": at, "email": EMAIL, "profile": profile, "section": section, "answers": answers}
    (inbox / f"{rid}.json").write_text(json.dumps(resp), encoding="utf-8")
    assert phone.run_import(fx.data_root, "desktop").imported == 1


# ---- the page ---------------------------------------------------------------------------


def test_the_page_renders_for_each_profile(fx):
    c = _client(fx)
    r = c.get("/issues")
    assert r.status_code == 200 and "Issues" in unescape(r.text) and "No active issues" in unescape(r.text)
    scripts = re.findall(r"<script\b[^>]*>.*?</script>", r.text, re.I | re.S)
    assert len(scripts) == 1 and 'src="/static/enhance.js"' in scripts[0] and 'integrity="sha256-' in scripts[0]
    assert c.get("/issues?profile=pb").status_code == 200
    home = c.get("/").text
    assert 'href="/issues"' in home or 'href="/issues?' in home


def test_create_checkin_and_timeline(fx):
    c = _client(fx)
    _create(c, body_site="left zindle", onset="2025-01", notes="worse in the morning")
    i = _issue(_book(fx), "Left zindle pain")
    assert (i["body_site"], i["onset"], i["status"], i["source"]) == ("left zindle", "2025-01", "active", "page")
    r = _post(c, {"action": "checkin", "issue_id": i["issue_id"], "severity": "4", "stiffness": "20", "character": "ache",
                  "helped": "ice", "treatment": "rest", "function_note": "stairs slow"})
    assert "msg=checkin_logged" in r.headers["location"]
    (ck,) = _book(fx).checkins
    assert (ck["severity_0_10"], ck["stiffness_min"], ck["relief"], ck["treatment"], ck["function_note"]) == (4, 20, "ice", "rest", "stairs slow")
    page = c.get("/issues").text
    assert "Left zindle pain" in page and "severity 4" in page and "helped: ice" in page and "1 check-in," in page


def test_close_and_reopen(fx):
    c = _client(fx)
    _create(c)
    iid = _issue(_book(fx), "Left zindle pain")["issue_id"]
    r = _post(c, {"action": "close", "issue_id": iid, "reason": "gone for a month"})
    assert "msg=issue_closed" in r.headers["location"]
    assert _book(fx).issues[("pa", iid)]["status"] == "closed"
    r = _post(c, {"action": "close", "issue_id": iid})
    assert r.status_code == 422 and "already closed" in unescape(r.text)
    r = _post(c, {"action": "reopen", "issue_id": iid, "reason": "back after a long run"})
    assert "msg=issue_reopened" in r.headers["location"]
    book = _book(fx)
    assert book.issues[("pa", iid)]["status"] == "active"
    assert [h["change"] for h in book.history] == ["reported", "closed", "reopened"]
    r = _post(c, {"action": "reopen", "issue_id": iid})
    assert r.status_code == 422 and "isn't closed" in unescape(r.text)
    conn, counts = _cache(fx)
    assert conn.execute("SELECT status FROM issues").fetchall() == [("active",)]
    assert [r[0] for r in conn.execute("SELECT change FROM issue_history ORDER BY id")] == ["reported", "closed", "reopened"]


def test_update_sets_and_clears_fields_and_keeps_old_titles(fx):
    c = _client(fx)
    _create(c, body_site="left zindle", onset="2025")
    iid = _issue(_book(fx), "Left zindle pain")["issue_id"]
    r = _post(c, {"action": "update", "issue_id": iid, "title": "Left zindle", "body_site": "", "onset": "2025-02-03", "notes": ""})
    assert "msg=issue_updated" in r.headers["location"]
    i = _book(fx).issues[("pa", iid)]
    assert (i["title"], i["body_site"], i["onset"]) == ("Left zindle", None, "2025-02-03")
    r = _post(c, {"action": "update", "issue_id": iid, "title": "Left zindle", "onset": "2025-02-03"})
    assert "msg=unchanged" in r.headers["location"]
    # A phone check-in that still names the old title finds the issue.
    events.append(fx.data_root, "pa", "desktop", _ev(issues.CHECKIN, "2099-01-01T00:00:00Z", via="phone", issue="left zindle pain", severity=3))
    assert [c_["issue_id"] for c_ in _book(fx).checkins] == [iid]


@pytest.mark.parametrize(
    "data, reason",
    [
        ({"action": "create", "title": ""}, "give the issue a title"),
        ({"action": "create", "title": "X", "onset": "last spring"}, "YYYY-MM-DD"),
        ({"action": "create", "title": "X", "onset": "2025-02-30"}, "YYYY-MM-DD"),
        ({"action": "create", "title": "x" * 201}, "longer than 200"),
        ({"action": "checkin", "issue_id": "is-0000000000000000", "severity": "3"}, "isn't on this profile"),
        ({"action": "close", "issue_id": "is-0000000000000000"}, "isn't on this profile"),
        ({"action": "explode"}, "unknown action"),
        ({"action": "ack", "key": "nothing:here:"}, "isn't open"),
    ],
)
def test_a_bad_entry_is_refused_and_nothing_is_written(fx, data, reason):
    r = _post(_client(fx), data)
    assert r.status_code == 422 and reason in unescape(r.text)
    assert _issue_events(fx) == []


@pytest.mark.parametrize("severity", ["11", "-1", "4.5", "lots"])
def test_a_checkin_severity_outside_the_scale_is_refused(fx, severity):
    c = _client(fx)
    _create(c)
    iid = _issue(_book(fx), "Left zindle pain")["issue_id"]
    r = _post(c, {"action": "checkin", "issue_id": iid, "severity": severity})
    assert r.status_code == 422 and "whole number from 0 to 10" in unescape(r.text)
    assert _book(fx).checkins == []


def test_an_empty_checkin_is_refused(fx):
    c = _client(fx)
    _create(c)
    iid = _issue(_book(fx), "Left zindle pain")["issue_id"]
    r = _post(c, {"action": "checkin", "issue_id": iid})
    assert r.status_code == 422 and "at least one field" in unescape(r.text)


def test_a_duplicate_title_is_refused(fx):
    c = _client(fx)
    _create(c)
    r = _post(c, {"action": "create", "title": "left ZINDLE pain"})
    assert r.status_code == 422 and "already on this profile's list" in unescape(r.text)
    _create(c, title="Left zindle pain", profile="pb")  # another profile may use the same title


@pytest.mark.parametrize("field", ["title", "body_site", "notes"])
@pytest.mark.parametrize("planted", [SPOUSE, MRN, SSN, EMAIL])
def test_identifiers_in_free_text_are_refused(fx, field, planted):
    data = {"action": "create", "title": "Left zindle pain"} | {field: f"seen with {planted} today"}
    r = _post(_client(fx), data)
    assert r.status_code == 422 and "an identifier is in the" in unescape(r.text)
    assert planted not in unescape(r.text).split("Not saved:")[1].split("</p>")[0]
    assert _issue_events(fx) == []


@pytest.mark.parametrize("field", ["character", "triggers", "helped", "function_note", "treatment", "notes"])
def test_identifiers_in_checkin_text_are_refused(fx, field):
    c = _client(fx)
    _create(c)
    iid = _issue(_book(fx), "Left zindle pain")["issue_id"]
    r = _post(c, {"action": "checkin", "issue_id": iid, "severity": "2", field: f"call {SPOUSE}"})
    assert r.status_code == 422 and "an identifier is in the" in unescape(r.text)
    assert _book(fx).checkins == []


def test_identifiers_in_a_close_reason_are_refused(fx):
    c = _client(fx)
    _create(c)
    iid = _issue(_book(fx), "Left zindle pain")["issue_id"]
    r = _post(c, {"action": "close", "issue_id": iid, "reason": f"seen under {MRN}"})
    assert r.status_code == 422 and "an identifier is in the reason" in unescape(r.text)
    assert _book(fx).issues[("pa", iid)]["status"] == "active"


def test_post_needs_the_origin_and_a_known_profile(fx):
    c = _client(fx)
    r = c.post("/issues/pa", data={"action": "create", "title": "X"})  # no Origin
    assert r.status_code == 403
    r = _post(c, {"action": "create", "title": "X"}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    r = _post(c, {"action": "create", "title": "X"}, headers={"Origin": "http://127.0.0.1:9999"})
    assert r.status_code == 403
    r = _post(c, {"action": "create", "title": "X"}, profile="zz")
    assert r.status_code == 303 and r.headers["location"] == "/issues"
    assert _issue_events(fx) == []


def test_profile_isolation(fx):
    c = _client(fx)
    _create(c, title="Left zindle pain")
    iid = _issue(_book(fx), "Left zindle pain")["issue_id"]
    for data in ({"action": "checkin", "issue_id": iid, "severity": "3"}, {"action": "close", "issue_id": iid},
                 {"action": "update", "issue_id": iid, "title": "Mine now"}):
        r = _post(c, data, profile="pb")
        assert r.status_code == 422 and "isn't on this profile" in unescape(r.text)
    assert "Left zindle pain" not in c.get("/issues?profile=pb").text
    assert _book(fx, "pb").issues == {}
    # In the cache, a forged event under pb that names pa's issue is skipped, not applied.
    events.append(fx.data_root, "pb", "desktop", _ev(issues.CHECKIN, "2099-01-01T00:00:00Z", issue_id=iid, severity=9))
    conn, counts = _cache(fx)
    assert counts["issue_checkins"] == 0 and counts["issue_events_skipped"] == 1
    assert conn.execute("SELECT p.token FROM issues i JOIN profiles p USING (profile_id)").fetchall() == [("pa",)]


def test_a_forged_report_under_the_other_profile_keeps_the_first_profiles_issue(fx):
    """pb reusing pa's id, even earlier in time, gets its own issue; pa's issue and its check-ins stay pa's."""
    root = fx.data_root
    iid = "is-00000000000000f1"
    events.append(root, "pa", "desktop", _ev(issues.REPORTED, "2026-01-02T00:00:00Z", issue_id=iid, issue="Left zindle pain"))
    events.append(root, "pa", "desktop", _ev(issues.CHECKIN, "2026-01-03T00:00:00Z", issue_id=iid, severity=4))
    events.append(root, "pb", "desktop", _ev(issues.REPORTED, "2026-01-01T00:00:00Z", issue_id=iid, issue="Forged"))
    events.append(root, "pb", "desktop", _ev(issues.CLOSED, "2026-01-04T00:00:00Z", issue_id=iid))
    conn, counts = _cache(fx)
    assert counts["issue_events_skipped"] == 0
    got = conn.execute("SELECT p.token, i.title, i.status FROM issues i JOIN profiles p USING (profile_id) ORDER BY p.token").fetchall()
    assert got == [("pa", "Left zindle pain", "active"), ("pb", "Forged", "closed")]
    assert conn.execute("SELECT p.token, c.severity_0_10 FROM issue_checkins c JOIN profiles p USING (profile_id)").fetchall() == [("pa", 4)]
    s = brief.assemble(conn, "pa", today="2026-12-01")["sections"]["issues"]
    assert [(r["title"], r["severities"]) for r in s["rows"]] == [("Left zindle pain", [4])]
    assert _book(fx).issues[("pa", iid)]["title"] == "Left zindle pain"


def test_a_phone_checkin_under_the_other_profile_naming_a_title_stays_unmatched(fx):
    _create(_client(fx), title="Left zindle pain")
    _phone(fx, "r-201", "pb", "checkin", {"issue": "Left zindle pain", "severity": "5"})
    assert _book(fx).checkins == [] and [u["name"] for u in _book(fx, "pb").unmatched] == ["Left zindle pain"]
    conn, counts = _cache(fx)
    assert (counts["issue_checkins"], counts["issue_checkins_unmatched"]) == (0, 1)


def test_a_phone_checkin_with_a_typed_issue_title(fx):
    _create(_client(fx), title="Left zindle pain")
    _phone(fx, "r-202", "pa", "checkin", {"issue": "Other (type it)", "other_issue": "left zindle pain", "severity": "2"})
    _phone(fx, "r-203", "pa", "checkin", {"issue": "Other (type it)", "other_issue": "Right wrist", "severity": "3"},
           at="2026-04-02T10:00:00Z")
    book = _book(fx)
    assert [c["severity_0_10"] for c in book.checkins] == [2]
    assert [u["name"] for u in book.unmatched] == ["Right wrist"]


@pytest.mark.parametrize("answers", [{}, {"issue": "Other (type it)"}])
def test_a_phone_checkin_with_no_issue_waits_unmatched(fx, answers):
    c = _client(fx)
    _create(c, title="Left zindle pain")
    _phone(fx, "r-206", "pa", "checkin", answers | {"severity": "7", "notes": "after the <stairs>"})
    book = _book(fx)
    assert book.checkins == [] and book.skipped == 0 and [(u["name"], u["severity_0_10"]) for u in book.unmatched] == [(None, 7)]
    page = c.get("/issues").text
    assert "Check-ins naming no issue" in page and "No issue given" in page
    assert "severity 7" in page and "after the &lt;stairs&gt;" in page
    _create(c, title="No issue given")  # a title never claims it
    assert len(_book(fx).unmatched) == 1
    conn, counts = _cache(fx)
    assert (counts["issue_checkins"], counts["issue_checkins_unmatched"], counts["issue_events_skipped"]) == (0, 1, 0)


def test_a_page_checkin_with_no_issue_is_still_skipped(fx):
    events.append(fx.data_root, "pa", "desktop", _ev(issues.CHECKIN, "2026-01-01T08:00:00Z", severity=2))
    book = _book(fx)
    assert book.skipped == 1 and book.unmatched == []


def test_a_waiting_checkin_attaches_when_an_issue_is_renamed_to_its_title(fx):
    c = _client(fx)
    _phone(fx, "r-204", "pa", "checkin", {"issue": "Right knee", "severity": "6"})
    _create(c, title="Knee")
    iid = _issue(_book(fx), "Knee")["issue_id"]
    assert _book(fx).checkins == []
    r = _post(c, {"action": "update", "issue_id": iid, "title": "Right knee"})
    assert "msg=issue_updated" in r.headers["location"]
    book = _book(fx)
    assert [(ck["issue_id"], ck["severity_0_10"]) for ck in book.checkins] == [(iid, 6)] and book.unmatched == []
    conn, counts = _cache(fx)
    assert (counts["issue_checkins"], counts["issue_checkins_unmatched"]) == (1, 0)


def test_the_rebuild_command_prints_issue_counts_only(fx, run):
    c = _client(fx)
    _create(c, title="Synthetic zindle title", body_site="left zindle", notes="synthetic private note")
    iid = _issue(_book(fx), "Synthetic zindle title")["issue_id"]
    _post(c, {"action": "checkin", "issue_id": iid, "severity": "3", "character": "synthetic character"})
    _phone(fx, "r-205", "pa", "checkin", {"issue": "Synthetic waiting title", "severity": "1"})
    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    assert "Issues: 1 issue(s), 1 check-in(s), 1 check-in(s) naming no issue." in out
    for leak in ("Synthetic zindle title", "Synthetic waiting title", "left zindle", "synthetic private note", "synthetic character",
                 iid, SPOUSE, MRN, SSN, EMAIL):
        assert leak not in out and leak not in err


def test_no_cli_path_writes_issues():
    assert not any(re.search(r"issue|check-?in|flag|^ack", n) for n in cli.ALLOWLIST), sorted(cli.ALLOWLIST)


# ---- the replay and rebuild -----------------------------------------------------------


def _scripted(fx):
    """A history typed on the page and sent from the phone, out of file order across two machines."""
    root = fx.data_root
    iid = "is-00000000000000a1"
    events.append(root, "pa", "laptop", _ev(issues.REPORTED, "2026-01-02T08:00:00Z", issue_id=iid, issue="Left zindle pain", onset="2025-12"))
    events.append(root, "pa", "desktop", _ev(issues.CHECKIN, "2026-01-03T08:00:00Z", issue_id=iid, severity=5))
    events.append(root, "pa", "laptop", _ev(issues.CHECKIN, "2026-01-01T08:00:00Z", via="phone", issue="Right knee", severity=2))
    events.append(root, "pa", "desktop", _ev(issues.CLOSED, "2026-02-01T08:00:00Z", issue_id=iid))
    events.append(root, "pa", "desktop", _ev(issues.REOPENED, "2026-03-01T08:00:00Z", issue_id=iid))
    events.append(root, "pa", "laptop", _ev(issues.CHECKIN, "2026-03-02T08:00:00Z", via="phone", issue="left zindle pain", severity=6, stiffness="a while"))
    events.append(root, "pb", "desktop", _ev(issues.REPORTED, "2026-01-05T08:00:00Z", via="phone", issue="Rash"))
    return iid


def test_events_replay_to_the_same_state_as_the_page(fx):
    iid = _scripted(fx)
    book = _book(fx)
    conn, counts = _cache(fx)
    assert (counts["issues"], counts["issue_checkins"], counts["issue_checkins_unmatched"], counts["issue_events_skipped"]) == (2, 2, 1, 0)
    page = {(c["issue_id"], c["severity_0_10"], c["stiffness_min"]) for c in book.checkins}
    cache = set(conn.execute("SELECT issue_id, severity_0_10, stiffness_min FROM issue_checkins").fetchall())
    assert page == cache == {(iid, 5, None), (iid, 6, None)}
    assert conn.execute("SELECT status, onset, source FROM issues WHERE issue_id = ?", (iid,)).fetchone() == ("active", "2025-12", "page")
    # The phone's report takes its event's id.
    (pb_id, source) = conn.execute("SELECT issue_id, source FROM issues WHERE title = 'Rash'").fetchone()
    assert re.fullmatch(r"is-[0-9a-f]{16}", pb_id) and source == "phone"
    assert [u["name"] for u in book.unmatched] == ["Right knee"]


def test_an_unmatched_checkin_attaches_when_the_issue_is_added(fx):
    _scripted(fx)
    c = _client(fx)
    page = c.get("/issues").text
    assert "Check-ins naming no issue" in page and "Right knee" in page
    r = _post(c, {"action": "create", "title": "Right knee"})
    assert "msg=issue_created" in r.headers["location"]
    book = _book(fx)
    knee = _issue(book, "Right knee")["issue_id"]
    assert [ck["severity_0_10"] for ck in book.checkins if ck["issue_id"] == knee] == [2]
    assert book.unmatched == []
    conn, counts = _cache(fx)
    assert counts["issue_checkins_unmatched"] == 0 and counts["issue_checkins"] == 3
    # The cache orders check-ins by time, so the knee's earlier check-in comes first.
    assert conn.execute("SELECT issue_id FROM issue_checkins ORDER BY id LIMIT 1").fetchone() == (knee,)


def test_events_that_dont_fit_are_skipped_and_counted(fx):
    root = fx.data_root
    iid = "is-00000000000000b2"
    for ev in (
        _ev(issues.REPORTED, "2026-01-01T00:00:00Z", issue_id=iid, issue="Zindle"),
        _ev(issues.REPORTED, "2026-01-01T00:00:01Z", issue_id=iid, issue="Again"),  # id reused
        _ev(issues.REPORTED, "2026-01-01T00:00:02Z", issue_id="is-00000000000000b3", issue="zindle"),  # title taken
        _ev(issues.REPORTED, "2026-01-01T00:00:03Z", issue_id="bad", issue="Bad id"),
        _ev(issues.REOPENED, "2026-01-01T00:00:04Z", issue_id=iid),  # not closed
        _ev(issues.CHECKIN, "2026-01-01T00:00:05Z", issue_id=iid, severity=12),  # off the scale
        _ev(issues.CHECKIN, "2026-01-01T00:00:06Z", issue_id="is-00000000000000ff", severity=1),  # unknown issue
        _ev(issues.UPDATED, "2026-01-01T00:00:07Z", issue_id=iid, issue=""),  # a title can't be cleared
    ):
        events.append(root, "pa", "desktop", ev)
    book = _book(fx)
    assert book.skipped == 7 and list(book.issues) == [("pa", iid)] and book.checkins == []
    assert "7 entries among the saved entries" in _client(fx).get("/issues").text


def test_rebuild_is_deterministic(fx):
    _scripted(fx)
    run_rebuild(fx.ctx, fx.ctx.load())
    first = dump_hash(fx.ctx.cache_db)
    run_rebuild(fx.ctx, fx.ctx.load())
    assert dump_hash(fx.ctx.cache_db) == first


# ---- red flags: the plumbing (the rules are the owner's, and empty) ---------------------


def test_no_red_flag_rules_ship():
    assert redflags.RULES == ()


SYNTHETIC = redflags.Rule("test-rule", frozenset({"checkin", "regimen"}),
                          lambda ctx: (ctx.get("checkin") or {}).get("character") == "synthetic-trigger"
                          or (ctx.get("event") or {}).get("kind") == regimen.STARTED,
                          "Synthetic banner text.")


def test_a_rule_hit_shows_a_banner_until_acknowledged(fx, monkeypatch):
    monkeypatch.setattr(redflags, "RULES", (SYNTHETIC,))
    c = _client(fx)
    _create(c)
    iid = _issue(_book(fx), "Left zindle pain")["issue_id"]
    _post(c, {"action": "checkin", "issue_id": iid, "character": "synthetic-trigger"})
    _post(c, {"action": "checkin", "issue_id": iid, "character": "other"})
    page = c.get("/issues").text
    assert page.count("Synthetic banner text.") == 1
    conn, counts = _cache(fx)
    assert counts["red_flag_hits"] == 1 and redflags.held(conn, _pid(conn, "pa"), iid)
    (key,) = [h["key"] for h in _book(fx).open_hits("pa")]
    assert _post(c, {"action": "ack", "key": key}, profile="pb").status_code == 422  # not pb's flag
    r = _post(c, {"action": "ack", "key": key})
    assert "msg=flag_acknowledged" in r.headers["location"]
    assert "Synthetic banner text." not in c.get("/issues").text
    conn, _ = _cache(fx)
    assert not redflags.held(conn, _pid(conn, "pa"), iid)
    assert conn.execute("SELECT acknowledged_at IS NOT NULL FROM red_flag_hits").fetchall() == [(1,)]


def test_a_checkin_without_an_issue_runs_the_rules(fx, monkeypatch):
    seen = []
    rule = redflags.Rule("test-rule", frozenset({"checkin"}), lambda ctx: seen.append(ctx["issue"]) or SYNTHETIC.test(ctx), SYNTHETIC.banner)
    monkeypatch.setattr(redflags, "RULES", (rule,))
    events.append(fx.data_root, "pa", "desktop", _ev(issues.CHECKIN, "2026-01-01T00:00:00Z", via="phone", character="synthetic-trigger"))
    events.append(fx.data_root, "pa", "desktop", _ev(issues.CHECKIN, "2026-01-01T00:00:01Z", via="phone", character="other"))
    (hit,) = _book(fx).open_hits("pa")
    assert seen == [None, None] and hit["issue_id"] is None and hit["ts"] == "2026-01-01T00:00:00Z"
    c = _client(fx)
    page = c.get("/issues").text
    assert page.count("Synthetic banner text.") == 1 and "<strong>No issue</strong>" in page
    conn, counts = _cache(fx)
    assert counts["red_flag_hits"] == 1 and conn.execute("SELECT issue_id FROM red_flag_hits").fetchall() == [(None,)]
    assert "msg=flag_acknowledged" in _post(c, {"action": "ack", "key": hit["key"]}).headers["location"]
    assert _book(fx).open_hits("pa") == []


@pytest.mark.parametrize("still_fires", [True, False])
def test_a_flag_on_a_waiting_checkin_moves_to_the_issue_that_claims_it(still_fires):
    rule = redflags.Rule("test-rule", frozenset({"checkin"}), lambda ctx: ctx["issue"] is None or still_fires, "Synthetic banner text.")
    waiting = ("pa", _ev(issues.CHECKIN, "2026-01-01T00:00:00Z", via="phone", issue="Left shin", character="x"))
    (hit,) = issues.replay([waiting], (rule,)).hits
    assert hit["issue_id"] is None
    iid = "is-00000000000000f1"
    book = issues.replay([waiting, ("pa", _ev(issues.REPORTED, "2026-01-02T00:00:00Z", issue_id=iid, issue="Left shin"))], (rule,))
    assert [h["issue_id"] for h in book.hits] == [iid if still_fires else None]  # one hit, never none
    # Acknowledged before the claim: the issue's own hit is a new one, since the rule now saw the issue.
    ack = ("pa", _ev(redflags.ACK, "2026-01-01T12:00:00Z", key=hit["key"]))
    book = issues.replay([waiting, ack, ("pa", _ev(issues.REPORTED, "2026-01-02T00:00:00Z", issue_id=iid, issue="Left shin"))], (rule,))
    assert [h["issue_id"] for h in book.open_hits("pa")] == ([iid] if still_fires else [])


def test_an_acknowledgement_under_the_other_profile_acknowledges_nothing(fx, monkeypatch):
    monkeypatch.setattr(redflags, "RULES", (SYNTHETIC,))
    c = _client(fx)
    _create(c)
    iid = _issue(_book(fx), "Left zindle pain")["issue_id"]
    _post(c, {"action": "checkin", "issue_id": iid, "character": "synthetic-trigger"})
    (key,) = [h["key"] for h in _book(fx).open_hits("pa")]
    # A forged acknowledgement written straight into pb's events, with pa's key.
    events.append(fx.data_root, "pb", "desktop", _ev(redflags.ACK, "2099-01-01T00:00:00Z", key=key))
    assert [h["key"] for h in _book(fx).open_hits("pa")] == [key]
    assert "Synthetic banner text." in c.get("/issues").text
    conn, _ = _cache(fx)
    assert redflags.held(conn, _pid(conn, "pa"), iid)
    assert conn.execute("SELECT acknowledged_at FROM red_flag_hits").fetchall() == [(None,)]
    # The cache replays both profiles together; the forged acknowledgement still only counts for pb.
    book = issues.replay([(p, ev) for p, ev in events.read(fx.data_root, issues.REPLAY_KINDS)])
    assert [h["key"] for h in book.open_hits("pa")] == [key]


def test_a_medication_change_runs_the_rules_for_each_active_issue(fx, monkeypatch):
    monkeypatch.setattr(redflags, "RULES", (SYNTHETIC,))
    root = fx.data_root
    events.append(root, "pa", "desktop", _ev(issues.REPORTED, "2026-01-01T00:00:00Z", issue_id="is-00000000000000c1", issue="A"))
    events.append(root, "pa", "desktop", _ev(issues.REPORTED, "2026-01-01T00:00:01Z", issue_id="is-00000000000000c2", issue="B"))
    events.append(root, "pa", "desktop", _ev(issues.CLOSED, "2026-01-01T00:00:02Z", issue_id="is-00000000000000c2"))
    events.append(root, "pa", "desktop", _ev(regimen.ADDED, "2026-01-02T00:00:00Z", item_id="it-00000000000000c3", name="Examplecin",
                                             item_kind="rx", ingredients=["Examplecin"]))
    events.append(root, "pa", "desktop", _ev(regimen.STARTED, "2026-01-02T00:00:01Z", item_id="it-00000000000000c3", date="2026-01-02",
                                             precision="day"))
    conn, counts = _cache(fx)
    assert conn.execute("SELECT issue_id, trigger FROM red_flag_hits").fetchall() == [("is-00000000000000c1", "regimen")]


def test_a_corrected_start_date_runs_the_medication_rules():
    rule = redflags.Rule("test-rule", frozenset({"regimen"}), lambda ctx: ctx["event"]["kind"] == regimen.START_CORRECTED, "Synthetic banner text.")
    item = "it-00000000000000c3"
    evs = [_ev(issues.REPORTED, "2026-01-01T00:00:00Z", issue_id="is-00000000000000c1", issue="A"),
           _ev(regimen.ADDED, "2026-01-02T00:00:00Z", item_id=item, name="Examplecin", item_kind="rx", ingredients=["Examplecin"]),
           _ev(regimen.STARTED, "2026-01-02T00:00:01Z", item_id=item, date="2026-01-02", precision="day")]
    fix = _ev(regimen.START_CORRECTED, "2026-01-03T00:00:00Z", item_id=item, date="2026-01-01", precision="day")
    unknown = _ev(regimen.START_CORRECTED, "2026-01-04T00:00:00Z", item_id="it-00000000000000c4", date="2026-01-01", precision="day")
    book = issues.replay([("pa", e) for e in (*evs, fix, unknown)], (rule,))
    assert [(h["event_id"], h["issue_id"]) for h in book.hits] == [(fix["id"], "is-00000000000000c1")]


# ---- the brief and the phone ------------------------------------------------------------


def test_the_brief_lists_active_issues_with_their_severities(fx):
    iid = _scripted(fx)
    events.append(fx.data_root, "pa", "desktop", _ev(issues.REPORTED, "2026-01-02T09:00:00Z", issue_id="is-00000000000000d1", issue="Old one"))
    events.append(fx.data_root, "pa", "desktop", _ev(issues.CLOSED, "2026-01-03T09:00:00Z", issue_id="is-00000000000000d1"))
    conn, _ = _cache(fx)
    s = brief.assemble(conn, "pa", today="2026-12-01")["sections"]["issues"]
    assert [(r["issue_id"], r["title"], r["onset"], r["status"], r["severities"]) for r in s["rows"]] == [
        (iid, "Left zindle pain", "2025-12", "active", [5, 6])
    ]
    html = brief.render_html(brief.assemble(conn, "pa", today="2026-12-01"))
    assert "Left zindle pain" in html and "Old one" not in html


def test_form_choices_list_active_issue_titles(fx):
    _scripted(fx)
    events.append(fx.data_root, "pa", "desktop", _ev(issues.REPORTED, "2026-01-02T09:00:00Z", issue_id="is-00000000000000e1", issue="Closed one"))
    events.append(fx.data_root, "pa", "desktop", _ev(issues.CLOSED, "2026-01-03T09:00:00Z", issue_id="is-00000000000000e1"))
    data = json.loads(phone.write_choices(fx.data_root).read_text(encoding="utf-8"))
    assert data["issues"] == {"pa": ["Left zindle pain"], "pb": ["Rash"]}


def test_phone_checkins_and_reports_flow_into_the_cache(fx):
    resp = {"version": 1, "submitted_at": "2026-04-01T10:00:00Z", "email": EMAIL, "profile": "pa"}
    inbox = fx.data_root / "inbox" / "phone"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "r-101.json").write_text(json.dumps(resp | {"response_id": "r-101", "section": "new_issue",
                                                         "answers": {"issue": "Left shin", "onset": "2026-03-20"}}), encoding="utf-8")
    (inbox / "r-102.json").write_text(json.dumps(resp | {"response_id": "r-102", "section": "checkin", "submitted_at": "2026-04-02T10:00:00Z",
                                                         "answers": {"issue": "Left shin", "severity": "3", "stiffness": "15", "helped": "rest"}}),
                                      encoding="utf-8")
    rep = phone.run_import(fx.data_root, "desktop")
    assert rep.imported == 2
    conn, counts = _cache(fx)
    assert counts["issues"] == 1 and counts["issue_checkins"] == 1
    assert conn.execute("SELECT i.title, i.onset, c.severity_0_10, c.stiffness_min, c.relief, c.source "
                        "FROM issue_checkins c JOIN issues i USING (profile_id, issue_id)").fetchone() == ("Left shin", "2026-03-20", 3, 15, "rest", "phone")


def test_attach_orphan_checkin_moves_it_to_the_issue_and_dedups_flag(fx):
    rules = (redflags.Rule("high_sev", ("checkin",), lambda ctx: (ctx["checkin"].get("severity_0_10") or 0) >= 8, "High severity"),)
    events.append(fx.data_root, "pa", "desktop", events.new(issues.REPORTED, "2026-03-01T10:00:00Z", issue_id="is-aaaa1111", issue="Knee"))
    orphan = events.new(issues.CHECKIN, "2026-03-02T10:00:00Z", via="phone", severity=9, local_date="2026-03-01", notes="bad night")
    events.append(fx.data_root, "pa", "desktop", orphan)

    book_before = issues.replay(events.read(fx.data_root, issues.REPLAY_KINDS, "pa"), rules)
    assert len(book_before.unmatched) == 1 and len(book_before.open_hits("pa")) == 1
    assert book_before.open_hits("pa")[0]["issue_id"] is None

    c = _client(fx)
    assert 'value="attach_checkin"' in c.get("/issues").text
    r = _post(c, {"action": "attach_checkin", "checkin_id": orphan["id"], "issue_id": "is-aaaa1111"})
    assert r.status_code == 303 and "msg=checkin_attached" in r.headers["location"]

    book_after = issues.replay(events.read(fx.data_root, issues.REPLAY_KINDS, "pa"), rules)
    assert book_after.unmatched == []
    assert len(book_after.checkins) == 1 and book_after.checkins[0]["issue_id"] == "is-aaaa1111"
    assert book_after.checkins[0]["local_date"] == "2026-03-01"
    assert [(h["issue_id"], h["rule_id"]) for h in book_after.open_hits("pa")] == [("is-aaaa1111", "high_sev")]


def test_handwritten_checkin_without_id_dedups_flag_on_claim(fx):
    rules = (redflags.Rule("high_sev", ("checkin",), lambda ctx: (ctx["checkin"].get("severity_0_10") or 0) >= 8, "High severity"),)
    evs = [
        ("pa", {"kind": issues.CHECKIN, "ts": "2026-03-01T10:00:00Z", "issue": "Wrist", "severity": 9}),
        ("pa", {"kind": issues.REPORTED, "ts": "2026-03-02T10:00:00Z", "issue_id": "is-bbbb2222", "issue": "Wrist"}),
    ]
    book = issues.replay(evs, rules)
    assert [(h["issue_id"], h["rule_id"]) for h in book.open_hits("pa")] == [("is-bbbb2222", "high_sev")]


def test_a_back_dated_checkin_takes_its_days_place(fx):
    """Check-ins sort by the day they are about, then by when they were logged (owner, 8 Dec 2026)."""
    iid = "is-aaaa1111"
    for ev in (
        _ev(issues.REPORTED, "2026-03-01T09:00:00Z", issue_id=iid, issue="Knee"),
        _ev(issues.CHECKIN, "2026-03-05T10:00:00Z", issue_id=iid, severity=3, local_date="2026-03-05"),
        _ev(issues.CHECKIN, "2026-03-06T10:00:00Z", issue_id=iid, severity=9, local_date="2026-03-02"),  # logged late
        _ev(issues.CHECKIN, "2026-03-06T11:00:00Z", issue_id=iid, severity=5),  # no local_date: its logged day
    ):
        events.append(fx.data_root, "pa", "desktop", ev)
    book = _book(fx)
    assert [c["severity_0_10"] for c in book.ordered_checkins()] == [9, 3, 5]
    assert [r["severity_0_10"] for r in issues._timeline(book, iid) if r["kind"] == "checkin"] == [5, 3, 9]
    conn, _ = _cache(fx)
    assert [s for (s,) in conn.execute("SELECT severity_0_10 FROM issue_checkins ORDER BY id")] == [9, 3, 5]
    (row,) = brief.assemble(conn, "pa", today="2026-03-10")["sections"]["issues"]["rows"]
    assert row["severities"] == [9, 3, 5]  # oldest to newest: the brief's trail ends on the current state
