"""Which labs an issue's differential sees: every test or the owner's pick, the newest X of each (owner, 10 Dec 2026)."""

import json
import re
import sqlite3
from html import unescape

import pytest
from dx_scenario import ISSUE, TODAY, judge_rows, put, rebuild, scenario, stamp
from test_issues import _client, _post

from diagnoser import cli, evidence, events, issues
from diagnoser.errors import UserError

A1C, LDL, TSH = "4548-4", "13457-7", "3016-3"  # the fixture's three tests for profile pa, by LOINC code


@pytest.fixture
def dx(fx):
    scenario(fx)
    rebuild(fx)
    return fx


def bundle(fx, issue=ISSUE):
    return evidence.context(fx.ctx.cache_db, fx.data_root, issue, today=TODAY)


def choose(fx, days=1, profile="pa", **fields):
    return put(fx, issues.LABS_CHOSEN, stamp(days), profile, **({"issue_id": ISSUE} | fields))


def _lab_rows(fx, name, n, loinc=None):
    """`n` results of one synthetic test, straight into the cache (the next rebuild drops them)."""
    conn = sqlite3.connect(fx.ctx.cache_db)
    doc = "ab" * 8
    conn.execute("INSERT OR IGNORE INTO documents (doc_id, profile_id, doc_date, pages, status) VALUES (?, 1, '2026-01-01', 1, 'verified')", (doc,))
    for k in range(n):
        conn.execute("INSERT INTO lab_results (doc_id, page, collected_at, analyte_raw, loinc, value_raw) VALUES (?, 1, ?, ?, ?, ?)",
                     (doc, f"2026-01-{k + 1:02d}", name, loinc, f"v{k}"))
    judge_rows(conn, fx)
    conn.commit()
    conn.close()


# ---- the event and its replay ----------------------------------------------------------------------


def test_a_choice_replays_folded_and_the_latest_one_counts(dx):
    choose(dx, 3, scope="picked", per_test=4, tests=[" LDL  Cholesterol ", TSH, TSH])
    book = issues.load(dx.data_root, "pa")
    assert book.labs[("pa", ISSUE)] | {"chosen_at": ""} == {"scope": "picked", "per_test": 4, "tests": [TSH, "ldl cholesterol"],
                                                            "chosen_at": ""}
    choose(dx, 2, scope="every", per_test=10)
    assert issues.labs_of(issues.load(dx.data_root, "pa"), "pa", ISSUE) == {"scope": "every", "per_test": 10, "tests": None, "set": True}
    assert issues.labs_of(issues.load(dx.data_root, "pa"), "pa", "is-00ffffff")["set"] is False


@pytest.mark.parametrize("fields", [
    {"scope": "some", "per_test": 6},
    {"scope": "every"},
    {"scope": "every", "per_test": 0},
    {"scope": "every", "per_test": issues.LABS_PER_TEST_MAX + 1},
    {"scope": "every", "per_test": 2.5},
    {"scope": "every", "per_test": True},
    {"scope": "every", "per_test": 6, "tests": [TSH]},
    {"scope": "picked", "per_test": 6},
    {"scope": "picked", "per_test": 6, "tests": []},
    {"scope": "picked", "per_test": 6, "tests": [7]},
    {"scope": "picked", "per_test": 6, "tests": ["  "]},
    {"scope": "picked", "per_test": 6, "tests": "TSH"},
    {"issue_id": "is-00ffffff", "scope": "every", "per_test": 6},
])
def test_a_choice_that_does_not_fit_is_skipped_and_counted(dx, fields):
    choose(dx, **fields)
    book = issues.load(dx.data_root, "pa")
    assert not book.labs and book.skipped == 1


def test_another_profiles_choice_never_reaches_this_issue(dx):
    put(dx, issues.REPORTED, stamp(50), "pb", issue_id=ISSUE, issue="Other zindle")
    choose(dx, profile="pb", scope="picked", per_test=2, tests=[TSH])
    assert ("pa", ISSUE) not in issues.load(dx.data_root, "pa").labs
    assert issues.load(dx.data_root, "pb").labs[("pb", ISSUE)]["tests"] == [TSH]


def test_rebuild_caches_the_choice(dx):
    choose(dx, scope="picked", per_test=3, tests=[TSH, LDL])
    counts, _ = rebuild(dx)
    assert counts["issue_lab_choices"] == 1
    conn = sqlite3.connect(dx.ctx.cache_db)
    row = conn.execute("SELECT issue_id, scope, per_test, tests FROM issue_labs").fetchone()
    conn.close()
    assert row == (ISSUE, "picked", 3, json.dumps(sorted([TSH, LDL])))


# ---- the bundle ------------------------------------------------------------------------------------------


def test_no_choice_is_every_test_the_newest_six(dx):
    _lab_rows(dx, "Synthetic enzyme", 8)
    b = bundle(dx)
    assert b["labs_choice"] == {"tests": "every_test", "per_test": 6, "left_out": 0, "note": evidence.LABS_NOTE["every_test"]}
    assert evidence.LABS_PER_TEST == issues.LABS_PER_TEST == 6
    (enzyme,) = [t for t in b["labs"] if t["test"] == "synthetic enzyme"]
    assert (enzyme["results"], [r["value_raw"] for r in enzyme["newest"]]) == (8, ["v7", "v6", "v5", "v4", "v3", "v2"])
    assert {t["test"] for t in b["labs"]} == {A1C, LDL, TSH, "synthetic enzyme"}


def test_every_test_with_the_owners_number(dx):
    choose(dx, scope="every", per_test=3)
    rebuild(dx)
    _lab_rows(dx, "Synthetic enzyme", 8)
    b = bundle(dx)
    (enzyme,) = [t for t in b["labs"] if t["test"] == "synthetic enzyme"]
    assert (enzyme["results"], [r["value_raw"] for r in enzyme["newest"]]) == (8, ["v7", "v6", "v5"])
    assert (b["labs_choice"]["tests"], b["labs_choice"]["per_test"], len(b["labs"])) == ("every_test", 3, 4)


def test_a_pick_sends_only_its_tests_and_says_how_many_it_left_out(dx):
    choose(dx, scope="picked", per_test=2, tests=[TSH, "synthetic enzyme"])
    rebuild(dx)
    _lab_rows(dx, "Synthetic enzyme", 5)
    b = bundle(dx)
    assert [(t["test"], len(t["newest"])) for t in b["labs"]] == [(TSH, 1), ("synthetic enzyme", 2)]
    assert b["labs_choice"] == {"tests": "owner_picked", "per_test": 2, "left_out": 2, "note": evidence.LABS_NOTE["owner_picked"]}
    assert "never read its absence as normal" in b["labs_choice"]["note"]
    refs = evidence.refs(b)
    assert not any(r.get("loinc") in (A1C, LDL) for r in refs.values())


def test_a_test_picked_by_name_stays_in_once_it_is_mapped_to_a_code(dx):
    choose(dx, scope="picked", per_test=6, tests=["synthetic enzyme"])
    rebuild(dx)
    _lab_rows(dx, "Synthetic Enzyme", 2, loinc="99999-9")  # the same printed name, now with a code: its test is the code
    (only,) = bundle(dx)["labs"]
    assert (only["test"], only["results"]) == ("99999-9", 2)


def test_a_choice_the_cache_lacks_refuses_until_rebuild(dx):
    first = bundle(dx)
    choose(dx, scope="picked", per_test=6, tests=[TSH])
    with pytest.raises(UserError, match="rebuild"):
        bundle(dx)
    rebuild(dx)
    b = bundle(dx)
    assert [t["test"] for t in b["labs"]] == [TSH] and b["context_hash"] != first["context_hash"]
    assert issues.LABS_CHOSEN in evidence.WATCHED


def test_an_older_cache_layout_is_refused(dx):
    conn = sqlite3.connect(dx.ctx.cache_db)
    conn.execute("UPDATE meta SET value = 'm1.4-history' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    with pytest.raises(UserError, match="older version"):
        bundle(dx)


def test_the_tick_list_is_the_profiles_tests_as_the_cache_names_them(dx):
    _lab_rows(dx, "Synthetic enzyme", 3)
    tests = evidence.cached_lab_tests(dx.ctx.cache_db, "pa")
    assert [(t["test"], t["name"], t["results"]) for t in tests] == [
        (A1C, "Hemoglobin A1c", 1), (LDL, "LDL cholesterol", 1), ("synthetic enzyme", "Synthetic enzyme", 3), (TSH, "TSH", 1)]
    assert {t["test"] for t in bundle(dx)["labs"]} == {t["test"] for t in tests}
    assert evidence.cached_lab_tests(dx.ctx.cache_db, "pb") == []
    assert evidence.cached_lab_tests(dx.ctx.cache_db.with_name("none.sqlite"), "pa") is None


# ---- the page (owner-only) -----------------------------------------------------------------------------


def _labs_section(html: str) -> str:
    return unescape(html.split("Labs a differential sees", 1)[1].split("</details>", 1)[0])


def test_the_page_shows_every_test_by_default_and_lists_the_tests(dx):
    r = _client(dx).get("/issues?profile=pa")
    assert r.status_code == 200
    part = _labs_section(r.text)
    assert part.startswith(": every test, the newest 6 results of each")
    assert re.search(r'name="labs_scope" value="every" checked', part)
    assert [v for v in re.findall(r'name="tests" value="([^"]+)"', part)] == [A1C, LDL, TSH]
    assert "TSH" in part and "checked>" not in part.split("Tests in your records", 1)[1]


def test_the_owner_picks_tests_on_the_page_and_the_bundle_follows(dx):
    c = _client(dx)
    r = _post(c, {"action": "labs", "issue_id": ISSUE, "labs_scope": "picked", "labs_per_test": "3", "tests": [TSH, LDL]})
    assert r.status_code == 303 and "msg=labs_chosen" in r.headers["location"], r.text
    (ev,) = [e for _p, e in events.read(dx.data_root, (issues.LABS_CHOSEN,), "pa")]
    assert {k: ev[k] for k in ("issue_id", "scope", "per_test", "tests")} == {"issue_id": ISSUE, "scope": "picked", "per_test": 3,
                                                                               "tests": sorted([TSH, LDL])}
    part = _labs_section(c.get("/issues?profile=pa").text)
    assert part.startswith(": 2 tests you picked, the newest 3 results of each")
    assert sorted(re.findall(r'name="tests" value="([^"]+)" checked', part)) == sorted([TSH, LDL])
    b = bundle(dx)  # the save rebuilt the cache
    assert [t["test"] for t in b["labs"]] == [LDL, TSH] and b["labs_choice"]["left_out"] == 1
    assert _post(c, {"action": "labs", "issue_id": ISSUE, "labs_scope": "picked", "labs_per_test": "3", "tests": [LDL, TSH]}
                 ).headers["location"].endswith("msg=unchanged")


def test_each_choice_is_on_the_issues_history_in_words(dx):
    c = _client(dx)
    _post(c, {"action": "labs", "issue_id": ISSUE, "labs_scope": "picked", "labs_per_test": "3", "tests": [TSH, LDL]})
    _post(c, {"action": "labs", "issue_id": ISSUE, "labs_scope": "every", "labs_per_test": "1"})
    page = " ".join(c.get("/issues?profile=pa").text.split())
    latest, first = ("<strong>labs chosen</strong>: every test, the newest result of each",
                     "<strong>labs chosen</strong>: 2 tests you picked, the newest 3 results of each")
    assert page.index(latest) < page.index(first)  # newest first, and the earlier choice stays
    conn = sqlite3.connect(dx.ctx.cache_db)
    try:
        assert conn.execute("SELECT change, reason FROM issue_history WHERE change = 'labs chosen'").fetchall() == [("labs chosen", None)] * 2
    finally:
        conn.close()


def test_choosing_every_test_again_drops_the_pick(dx):
    c = _client(dx)
    _post(c, {"action": "labs", "issue_id": ISSUE, "labs_scope": "picked", "labs_per_test": "6", "tests": [TSH]})
    r = _post(c, {"action": "labs", "issue_id": ISSUE, "labs_scope": "every", "labs_per_test": "6", "tests": [TSH]})
    assert "msg=labs_chosen" in r.headers["location"]
    assert issues.labs_of(issues.load(dx.data_root, "pa"), "pa", ISSUE) == {"scope": "every", "per_test": 6, "tests": None, "set": True}
    assert len(bundle(dx)["labs"]) == 3


def test_saving_the_default_on_an_issue_without_a_choice_changes_nothing(dx):
    r = _post(_client(dx), {"action": "labs", "issue_id": ISSUE, "labs_scope": "every", "labs_per_test": "6"})
    assert r.headers["location"].endswith("msg=unchanged")
    assert not events.read(dx.data_root, (issues.LABS_CHOSEN,), "pa")


@pytest.mark.parametrize("form,reason", [
    ({"labs_scope": "picked", "labs_per_test": "6"}, "tick at least one test"),
    ({"labs_scope": "picked", "labs_per_test": "6", "tests": ["not a test"]}, "isn't one of this profile's tests"),
    ({"labs_scope": "every", "labs_per_test": "0"}, "from 1 to 100"),
    ({"labs_scope": "every", "labs_per_test": "abc"}, "isn't a whole number"),
    ({"labs_scope": "every", "labs_per_test": ""}, "how many of each test"),
    ({"labs_scope": "", "labs_per_test": "6"}, "choose every test"),
])
def test_a_choice_that_does_not_fit_is_refused_on_the_page(dx, form, reason):
    r = _post(_client(dx), {"action": "labs", "issue_id": ISSUE} | form)
    assert r.status_code == 422 and reason in unescape(r.text)
    assert not events.read(dx.data_root, (issues.LABS_CHOSEN,), "pa")


def test_a_picked_test_no_longer_in_the_cache_stays_listed_and_can_be_kept(dx):
    choose(dx, scope="picked", per_test=6, tests=["gone test", TSH])
    rebuild(dx)
    part = _labs_section(_client(dx).get("/issues?profile=pa").text)
    assert 'value="gone test" checked' in part and "no results in the database now" in part
    assert part.startswith(": 2 tests you picked")
    r = _post(_client(dx), {"action": "labs", "issue_id": ISSUE, "labs_scope": "picked", "labs_per_test": "2", "tests": ["gone test", TSH]})
    assert "msg=labs_chosen" in r.headers["location"]


def test_without_a_cache_the_page_says_so_and_a_pick_is_refused(fx):
    scenario(fx)
    fx.ctx.cache_db.unlink(missing_ok=True)
    c = _client(fx)
    part = _labs_section(c.get("/issues?profile=pa").text)
    assert "database isn't built yet" in part
    r = _post(c, {"action": "labs", "issue_id": ISSUE, "labs_scope": "picked", "labs_per_test": "6", "tests": [TSH]})
    assert r.status_code == 422


def test_no_cli_command_chooses_the_labs():
    src = evidence.Path(cli.__file__).read_text(encoding="utf-8")
    assert issues.LABS_CHOSEN not in src and "labs_scope" not in src
