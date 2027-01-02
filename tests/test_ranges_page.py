"""My set range, the owner's page (PLAN §6.5, M3): `/ranges` and its POST routes, and Setup's `sex`.

Synthetic drafts, numbers and documents only: no range here is a real reference range, the sources are made up,
and the pregnancy and menopause values are stand-ins ("p-1", "m-1") for the owner's vocabularies where a test needs
values of its own; `tests/test_range_condition_states.py` covers the owner's."""

from __future__ import annotations

import ast
import json
import re
import tomllib
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser import address, events, normalize, range_drafts, rebuild
from diagnoser import set_ranges as sr
from diagnoser.cli import build_parser
from diagnoser.range_drafts import Draft
from diagnoser.serve import page_base, ranges as page
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, ServeState

PORT = 54393
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
TEST = "1759-0"  # any code in the unit table; the numbers below are made up, far from any real range
UNIT = normalize.UNITS[TEST][0]
OTHER = "4537-7"
DOC = "aa00000000000001"
SRC = Path(sr.__file__).parent
WRITERS = ("accept", "withdraw", "keep_printed", "set_condition", "remove_condition", "set_fasting")


def draft(slug: str = "syn-a", **over) -> Draft:
    return Draft(**({"draft_id": f"rd-{TEST}-{slug}", "loinc": TEST, "unit": UNIT, "low": 10.0, "high": 20.0,
                     "body": "Synthetic Body", "document": "Synthetic guidance", "source_year": 2024,
                     "source_url": "https://example.org/synthetic"} | over))


@pytest.fixture
def drafts(monkeypatch):
    def put(*ds: Draft) -> tuple[Draft, ...]:
        monkeypatch.setattr(range_drafts, "DRAFTS", ds)
        return ds

    return put


@pytest.fixture
def owner_words(monkeypatch):
    """Synthetic stand-ins for the owner's vocabularies."""
    monkeypatch.setattr(sr, "PREGNANCY_VALUES", ("p-1",))
    monkeypatch.setattr(sr, "MENOPAUSE_VALUES", ("m-1",))


@pytest.fixture
def rebuilds(monkeypatch):
    """Count the page's cache refreshes instead of running them (one test runs the real one)."""
    calls = []
    monkeypatch.setattr(page_base, "_auto_rebuild", lambda state, cfg: calls.append(cfg))
    return calls


def client(fx, mode: str = "fixtures") -> TestClient:
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    if mode == "real":
        assert c.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return c


def written(fx, profile: str, kind: str | None = None) -> list[dict]:
    return [ev for _, ev in events.read(fx.data_root, sr.EVENT_KINDS, profile) if kind in (None, ev["kind"])]


def refused(r, words: str) -> None:
    assert r.status_code == 422, r.status_code
    said = re.search(r'<p class="banner fail" role="alert">(.*?)</p>', r.text).group(1)
    assert words in unescape(re.sub(r"</?a\b[^>]*>", "", said))  # the words, with any link's tags left out


def add_doc(fx, doc_id: str, day: str, profile: str = "pb", loinc: str = TEST, analyte: str = "Synthetic ratio") -> None:
    """A verified lab document with one synthetic result."""
    folder = fx.data_root / "verified" / profile
    folder.mkdir(parents=True, exist_ok=True)
    doc = {"doc_id": doc_id, "source_kind": "digital", "doc_type": "lab_report", "doc_date": day, "pages": 1,
           "quality": "good", "revision": 1, "machine": "desktop", "extractor_version": "fixture",
           "verified_at": "2025-01-01T00:00:00Z",
           "lab_results": [{"page": 1, "analyte_raw": analyte, "loinc": loinc, "value_raw": "15",
                            "value_num": 15.0, "unit_raw": normalize.UNITS[loinc][0], "collected_at": day}]}
    (folder / f"{doc_id}.json").write_text(json.dumps(doc), encoding="utf-8")


def ticked(html: str, prefix: str, d: Draft) -> dict[str, bool]:
    return {tok: bool(on) for tok, on in re.findall(
        rf'<input type="checkbox" id="{prefix}-{re.escape(d.draft_id)}-(\w+)" name="profiles" value="\w+"( checked)?', html)}


# ---- the page and its empty states ----------------------------------------------------------------------------


def test_empty_states_say_what_would_fill_them(fx, drafts):
    drafts()  # an empty table
    r = client(fx).get("/ranges")
    assert r.status_code == 200 and r.headers["content-security-policy"] == CSP and "<script" not in r.text.lower()
    assert re.search(r'class="nav-active" aria-current="true">Records &amp; setup\b', r.text)  # the page that lists it
    text = unescape(r.text)
    assert "No drafted ranges yet" in text and "every result is compared with the lab's printed range" in text
    assert "No periods recorded." in text and "values yet" not in text
    assert r.text.count('action="/ranges/condition"') == 2  # pb's two period forms; pa's sex is male on Setup
    assert "No draw needs a fasting mark" in text
    assert "A birth date or sex changed on" in text and "counts from the next Update database" in text


def test_the_drafted_table_shows_every_draft_under_a_plain_name_with_its_source(fx):
    """The real table (M4): each draft can be accepted, and a test the records don't hold still reads by name."""
    html = client(fx).get("/ranges").text
    text = unescape(html)
    assert "No drafted ranges yet" not in text
    for d in range_drafts.DRAFTS:
        assert f'id="draft-{address.code('range', d.draft_id)}"' in html and f'<a href="{d.source_url}" rel="noopener noreferrer"' in html
    for code in normalize.UNITS:  # named by the records where they hold the test, else by `NAMES`
        assert re.search(rf'<h3 id="test-{address.code('lab', code)}">[^<]+ <span class="muted">LOINC {re.escape(code)},', html), code
    assert f'{range_drafts.NAMES[OTHER]} <span class="muted">LOINC {OTHER},' in html  # a test the fixtures lack


def test_the_banner_says_when_the_database_lacks_a_decision(fx, drafts):
    d, = drafts(draft())
    c = client(fx)
    assert "No database yet" in c.get("/ranges").text
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    r = c.get("/ranges")
    assert 'id="cache-state"' not in r.text
    sr.accept(fx.data_root, "pb", "laptop", range_drafts.accepted(d))  # another machine's decision, not yet rebuilt
    assert "doesn't hold every decision" in unescape(c.get("/ranges").text)
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    assert 'id="cache-state"' not in c.get("/ranges").text


def test_a_draft_shows_its_numbers_conditions_and_source_with_its_year(fx, drafts):
    drafts(draft(low=10.0, high=20.0, high_inclusive=False, age_min=18, age_max=40, locator="Table 9"),
           draft("syn-b", low=None, high=None, kind="lab_established", sex="female"))
    text = unescape(client(fx).get("/ranges").text)
    assert "≥ 10 and < 20 ratio" in text and "age 18–39" in text
    assert "Synthetic Body, Synthetic guidance, 2024, Table 9" in text
    assert "no numbers: the lab's printed range stands" in text and "lab established" in text
    assert 'href="https://example.org/synthetic" rel="noopener noreferrer"' in text
    assert text.count('action="/ranges/change"') == 1  # a numberless draft has no numbers to change


def test_hostile_strings_are_escaped(fx, drafts, owner_words, monkeypatch):
    monkeypatch.setattr(sr, "PREGNANCY_VALUES", ('"><script>p</script>',))
    drafts(draft(body="<script>alert(1)</script>", document='Doc "><img src=x onerror=alert(1)>', note="<b>n</b>",
                 source_url="javascript:alert(1)"))
    c = client(fx)
    r = c.get("/ranges", params={"msg": "<script>m</script>"})
    assert r.status_code == 200
    assert "<script>alert(1)" not in r.text and "<img src=x" not in r.text and "<b>n</b>" not in r.text
    assert "<script>p</script>" not in r.text and "<script>m</script>" not in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text
    assert "javascript:" not in r.text  # a source address is a link only when it is http or https


def test_a_hostile_test_name_from_the_records_is_escaped(fx, drafts):
    d, = drafts(draft())
    add_doc(fx, DOC, "2024-09-15", analyte='Ratio "><script>x</script>')
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    c = client(fx)
    assert c.post("/ranges/accept", data={"draft_id": d.draft_id, "profiles": ["pb"]}, headers=POST).status_code == 303
    html = c.get("/ranges").text
    assert "<script>x</script>" not in html and "&lt;script&gt;x&lt;/script&gt;" in html


# ---- accept and change ----------------------------------------------------------------------------------------


def test_an_accept_writes_one_event_per_ticked_profile(fx, drafts, rebuilds):
    a, b = drafts(draft(age_max=50), draft("syn-b", low=30.0, high=40.0, age_min=50))
    c = client(fx)
    r = c.post("/ranges/accept", data={"draft_id": a.draft_id, "profiles": ["pa", "pb"]}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == f"/ranges?msg=range_accepted#draft-{address.code('range', a.draft_id)}"
    assert len(rebuilds) == 1
    for tok in ("pa", "pb"):
        evs = written(fx, tok, sr.ACCEPTED)
        assert len(evs) == 1
        assert sr.decisions_now(fx.data_root, tok).ranges[a.draft_id]["changed"] is False
    r = c.post("/ranges/accept", data={"draft_id": b.draft_id, "profiles": ["pb"]}, headers=POST)
    assert r.status_code == 303
    assert len(written(fx, "pa", sr.ACCEPTED)) == 1 and len(written(fx, "pb", sr.ACCEPTED)) == 2
    text = unescape(c.get(r.headers["location"]).text)
    assert "Accepted as written." in text and "accepted as written" in text


def test_profiles_are_ticked_in_advance_where_the_sex_condition_fits(fx, drafts):
    anyone, female, male = drafts(draft(), draft("syn-f", sex="female", age_min=50), draft("syn-m", sex="male", age_min=70))
    c = client(fx)
    html = c.get("/ranges").text
    assert ticked(html, "acc", anyone) == {"pa": True, "pb": True}
    assert ticked(html, "acc", female) == {"pa": False, "pb": True}
    assert ticked(html, "acc", male) == {"pa": True, "pb": False}
    assert ticked(html, "chg", female) == {"pa": False, "pb": True}
    # A profile whose sex isn't set is ticked only for a draft without a sex condition.
    path = fx.data_root / "private" / "profiles.toml"
    path.write_text(path.read_text(encoding="utf-8").replace('sex = "female"', ""), encoding="utf-8")
    html = c.get("/ranges").text
    assert ticked(html, "acc", anyone)["pb"] and not ticked(html, "acc", female)["pb"]


def test_an_accept_refuses_no_tick_an_unknown_profile_or_draft(fx, drafts, rebuilds):
    d, = drafts(draft())
    c = client(fx)
    refused(c.post("/ranges/accept", data={"draft_id": d.draft_id}, headers=POST), "tick at least one profile")
    refused(c.post("/ranges/accept", data={"draft_id": d.draft_id, "profiles": ["pa", "zz"]}, headers=POST),
            "isn't in your profile settings")
    refused(c.post("/ranges/accept", data={"draft_id": f"rd-{TEST}-nope", "profiles": ["pa"]}, headers=POST),
            "that draft isn't in the table")
    assert written(fx, "pa") == [] and written(fx, "pb") == [] and rebuilds == []


@pytest.mark.parametrize("low, high, words", [
    ("abc", "20", "enter the low as a number"),
    ("nan", "20", "enter the low as a number"),
    ("10", "inf", "enter the high as a number"),
    ("1" * 40, "", "enter the low as a number"),
    ("30", "20", "a range's low must be below its high"),
    ("", "", "a reference range needs a low or a high"),
])
def test_a_change_validates_its_numbers(fx, drafts, rebuilds, low, high, words):
    d, = drafts(draft())
    r = client(fx).post("/ranges/change", data={"draft_id": d.draft_id, "profiles": ["pb"], "low": low, "high": high,
                                                "low_inclusive": "1", "high_inclusive": "1"}, headers=POST)
    refused(r, words)
    assert written(fx, "pb") == [] and rebuilds == []


def test_a_change_is_accepted_and_marked_as_changed_by_you(fx, drafts, rebuilds):
    d, = drafts(draft())
    c = client(fx)
    r = c.post("/ranges/change", data={"draft_id": d.draft_id, "profiles": ["pb"], "low": "12.5", "high": "18",
                                       "high_inclusive": "1"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == f"/ranges?msg=range_changed#draft-{address.code('range', d.draft_id)}"
    held = sr.decisions_now(fx.data_root, "pb").ranges[d.draft_id]
    assert (held["low"], held["high"], held["low_inclusive"], held["high_inclusive"], held["changed"]) == (12.5, 18.0, False, True, True)
    assert held["body"] == d.body and held["source_year"] == d.source_year  # the citation stays the draft's
    text = unescape(c.get("/ranges").text)
    assert "> 12.5 and ≤ 18 ratio" in text and "changed by you" in text
    # The same numbers as the draft are an accept as written.
    r = c.post("/ranges/change", data={"draft_id": d.draft_id, "profiles": ["pb"], "low": "10", "high": "20",
                                       "low_inclusive": "1", "high_inclusive": "1"}, headers=POST)
    assert r.headers["location"].startswith("/ranges?msg=range_accepted")
    assert sr.decisions_now(fx.data_root, "pb").ranges[d.draft_id]["changed"] is False


def test_the_change_form_holds_every_digit_so_an_unchanged_post_is_an_accept_as_written(fx, drafts, rebuilds):
    d, = drafts(draft(low=0.1234567891234, high=1234567.5, high_inclusive=False))
    c = client(fx)
    html = c.get("/ranges").text
    low, high = (re.search(rf'id="chg-{re.escape(d.draft_id)}-{k}" name="{k}"[^>]* value="([^"]*)"', html).group(1)
                 for k in ("low", "high"))
    assert (float(low), float(high)) == (d.low, d.high)
    r = c.post("/ranges/change", data={"draft_id": d.draft_id, "profiles": ["pb"], "low": low, "high": high,
                                       "low_inclusive": "1"}, headers=POST)
    assert r.headers["location"].startswith("/ranges?msg=range_accepted")
    assert sr.decisions_now(fx.data_root, "pb").ranges[d.draft_id]["changed"] is False


def test_an_overlap_is_refused_and_nothing_is_written_for_any_profile(fx, drafts, rebuilds):
    a, b = drafts(draft(), draft("syn-b", low=11.0, high=19.0))
    c = client(fx)
    assert c.post("/ranges/accept", data={"draft_id": a.draft_id, "profiles": ["pb"]}, headers=POST).status_code == 303
    refused(c.post("/ranges/accept", data={"draft_id": b.draft_id, "profiles": ["pa", "pb"]}, headers=POST), a.draft_id)
    refused(c.post("/ranges/change", data={"draft_id": b.draft_id, "profiles": ["pa", "pb"], "low": "1", "high": "2"},
                   headers=POST), "withdraw that one first")
    assert written(fx, "pa") == []  # pa had no clash, yet nothing was written for it either
    assert list(sr.decisions_now(fx.data_root, "pb").ranges) == [a.draft_id]


def test_a_numberless_draft_has_no_numbers_to_change(fx, drafts, rebuilds):
    d, = drafts(draft(low=None, high=None, kind="method_dependent"))
    refused(client(fx).post("/ranges/change", data={"draft_id": d.draft_id, "profiles": ["pb"], "low": "1"}, headers=POST),
            "carries no numbers to change")


def test_a_changed_draft_is_flagged_on_the_ranges_accepted_from_it(fx, drafts, rebuilds):
    d, = drafts(draft())
    c = client(fx)
    c.post("/ranges/accept", data={"draft_id": d.draft_id, "profiles": ["pb"]}, headers=POST)
    drafts(draft(document="Synthetic guidance, revised"))
    text = unescape(c.get("/ranges").text)
    assert "the draft has changed since" in text
    drafts()
    assert "the draft is no longer in the table" in unescape(c.get("/ranges").text)


# ---- withdraw and keep printed ----------------------------------------------------------------------------------


def test_withdraw_takes_back_only_a_range_the_profile_holds(fx, drafts, rebuilds):
    d, = drafts(draft())
    c = client(fx)
    c.post("/ranges/accept", data={"draft_id": d.draft_id, "profiles": ["pa", "pb"]}, headers=POST)
    r = c.post("/ranges/withdraw", data={"profile": "pa", "range_id": d.draft_id}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/ranges?msg=range_withdrawn#accepted-pa"
    assert sr.decisions_now(fx.data_root, "pa").ranges == {} and d.draft_id in sr.decisions_now(fx.data_root, "pb").ranges
    refused(c.post("/ranges/withdraw", data={"profile": "pa", "range_id": d.draft_id}, headers=POST), "isn't accepted for this profile")
    refused(c.post("/ranges/withdraw", data={"profile": "zz", "range_id": d.draft_id}, headers=POST), "isn't in your profile settings")


def test_keep_printed_is_offered_for_drafted_tests_and_undone(fx, drafts, rebuilds):
    d, = drafts(draft(low=None, high=None, kind="lab_established"))
    c = client(fx)
    keep = {"profile": "pb", "loinc": TEST, "unit": UNIT, "on": "1"}
    r = c.post("/ranges/printed", data=keep, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/ranges?msg=printed_kept#printed-pb"
    assert sr.decisions_now(fx.data_root, "pb").printed == {(TEST, UNIT)}
    text = unescape(c.get("/ranges").text)
    assert "Tests kept on the lab's printed range" in text and "test kept on the lab's printed range" in text
    r = c.post("/ranges/printed", data=keep | {"on": "0"}, headers=POST)
    assert r.headers["location"] == "/ranges?msg=printed_undone#printed-pb"
    assert sr.decisions_now(fx.data_root, "pb").printed == set()
    other = normalize.UNITS[OTHER][0]
    refused(c.post("/ranges/printed", data=keep | {"loinc": OTHER, "unit": other}, headers=POST), "that test isn't on this page")
    refused(c.post("/ranges/printed", data=keep | {"on": "yes"}, headers=POST), "on or off")


def test_one_form_per_test_ticks_who_keeps_the_printed_range(fx, drafts, rebuilds):
    drafts(draft())
    c = client(fx)
    url = "/ranges/printed/test"

    def boxes() -> dict[str, bool]:
        html = c.get("/ranges").text
        assert html.count(f'action="{url}"') == 1  # one form for the test, whatever the number of profiles
        return {t: bool(on) for t, on in re.findall(
            rf'<input type="checkbox" id="keep-{TEST}-(\w+)" name="profiles" value="\w+"( checked)?', html)}

    test = {"loinc": TEST, "unit": UNIT}
    assert boxes() == {"pa": False, "pb": False}
    r = c.post(url, data=test | {"profiles": ["pa", "pb"]}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == f"/ranges?msg=printed_saved#test-{address.code('lab', TEST)}"
    assert boxes() == {"pa": True, "pb": True} and c.get("/ranges").text.count('name="shown"') == 2
    c.post(url, data=test | {"profiles": ["pa"], "shown": ["pa", "pb"]}, headers=POST)
    assert boxes() == {"pa": True, "pb": False}
    assert len(written(fx, "pa")) == 1 and len(written(fx, "pb")) == 2  # only a changed tick is an event
    # An older tab that showed neither ticked: pb's new tick is saved, and pa's, made since, isn't undone.
    c.post(url, data=test | {"profiles": ["pb"]}, headers=POST)
    assert boxes() == {"pa": True, "pb": True}
    c.post(url, data=test | {"shown": ["pa", "pb"]}, headers=POST)  # nobody keeps it: no tick is a fair answer
    assert boxes() == {"pa": False, "pb": False}


def test_the_ticks_are_refused_whole_when_one_doesnt_fit(fx, drafts, rebuilds):
    drafts(draft())
    c = client(fx)
    test = {"loinc": TEST, "unit": UNIT}
    refused(c.post("/ranges/printed/test", data=test | {"profiles": ["pa", "zz"]}, headers=POST), "isn't in your profile settings")
    refused(c.post("/ranges/printed/test", data={"loinc": OTHER, "unit": normalize.UNITS[OTHER][0], "profiles": ["pa"]},
                   headers=POST), "that test isn't on this page")
    assert written(fx, "pa") == [] and written(fx, "pb") == [] and rebuilds == []


def test_a_birth_date_changed_on_setup_shows_the_database_is_behind(fx, drafts):
    d, = drafts(draft(age_min=43))
    add_doc(fx, DOC, "2024-09-15")
    c = client(fx)
    c.post("/ranges/accept", data={"draft_id": d.draft_id, "profiles": ["pb"]}, headers=POST)
    assert 'id="cache-state"' not in c.get("/ranges").text
    toml = fx.data_root / "private" / "profiles.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("birth_year = 1981", "birth_year = 1981\nbirth_date = 1981-11-20"),
                    encoding="utf-8")
    text = c.get("/ranges").text
    assert 'id="cache-state"' in text and 'a birth date or sex changed <a href="/setup#profiles">on Setup</a> since' in text
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    assert 'id="cache-state"' not in c.get("/ranges").text


# ---- pregnancy and menopause periods ------------------------------------------------------------------------------


def test_a_period_form_offers_only_the_owners_values(fx, owner_words):
    html = client(fx).get("/ranges").text
    assert html.count('<option value="p-1">p-1</option>') == 1  # pb only: pa's sex is male on Setup
    assert html.count('<option value="m-1">m-1</option>') == 1
    assert 'id="periods-pa"' not in html and 'id="periods-pb"' in html
    assert not re.search(r'<input[^>]*name="value"', html)  # a pick, never free text


def test_periods_are_added_and_removed(fx, owner_words, rebuilds):
    c = client(fx)
    add = {"profile": "pb", "action": "add", "variable": "pregnancy", "value": "p-1", "start_partial": "2024-03"}
    r = c.post("/ranges/condition", data=add, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/ranges?msg=period_added#periods-pb"
    r = c.post("/ranges/condition", data=add | {"variable": "menopause", "value": "m-1", "start": "2020-01-02",
                                               "start_partial": "", "end_unknown": "1"}, headers=POST)
    assert r.status_code == 303
    periods = sr.decisions_now(fx.data_root, "pb").periods
    got = sorted((p["variable"], p["start"], p["start_precision"], p["end"], p["end_precision"]) for p in periods.values())
    assert got == [("menopause", "2020-01-02", "day", None, "unknown"), ("pregnancy", "2024-03", "month", None, None)]
    text = unescape(c.get("/ranges").text)
    assert "no end yet" in text and "ended, date not known" in text
    target = next(eid for eid, p in periods.items() if p["variable"] == "pregnancy")
    r = c.post("/ranges/condition", data={"profile": "pb", "action": "remove", "target": target}, headers=POST)
    assert r.headers["location"] == "/ranges?msg=period_removed#periods-pb"
    assert [p["variable"] for p in sr.decisions_now(fx.data_root, "pb").periods.values()] == ["menopause"]
    refused(c.post("/ranges/condition", data={"profile": "pb", "action": "remove", "target": target}, headers=POST),
            "isn't recorded for this profile")


@pytest.mark.parametrize("change, words", [
    ({"value": "p-2"}, "must come from the owner's vocabulary"),
    ({"variable": "cycle"}, "a period is of pregnancy or menopause"),
    ({"start_partial": ""}, "enter the date the period started"),
    ({"start_partial": "March"}, "type the date as YYYY-MM-DD, YYYY-MM or YYYY"),
    ({"end_partial": "2023"}, "a period can't end before it starts"),
    ({"end_partial": "2025", "end_unknown": "1"}, "not both"),
    ({"profile": "pa"}, "aren't asked of a profile whose sex is male"),
    ({"action": "edit"}, "added or removed"),
])
def test_a_period_that_doesnt_fit_is_refused(fx, owner_words, rebuilds, change, words):
    add = {"profile": "pb", "action": "add", "variable": "pregnancy", "value": "p-1", "start_partial": "2024-03"}
    refused(client(fx).post("/ranges/condition", data=add | change, headers=POST), words)
    assert written(fx, "pa") == [] and written(fx, "pb") == []


def test_a_value_outside_the_vocabulary_takes_no_period(fx, rebuilds):
    add = {"profile": "pb", "action": "add", "variable": "pregnancy", "value": "p-1", "start_partial": "2024-03"}
    refused(client(fx).post("/ranges/condition", data=add, headers=POST), "must come from the owner's vocabulary")


# ---- fasting per draw -----------------------------------------------------------------------------------------------


def test_fasting_lists_only_the_draws_a_range_needs_and_marks_them(fx, drafts, rebuilds):
    d, = drafts(draft(fasting=True))
    add_doc(fx, DOC, "2024-09-15")
    add_doc(fx, "aa00000000000002", "2024-10-01", loinc=OTHER)
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    c = client(fx)
    assert "No draw needs a fasting mark" in c.get("/ranges").text
    refused(c.post("/ranges/fasting", data={"profile": "pb", "doc_id": DOC, "day": "2024-09-15", "fasting": "yes"},
                   headers=POST), "that draw isn't on this page")
    c.post("/ranges/accept", data={"draft_id": d.draft_id, "profiles": ["pb"]}, headers=POST)
    html = c.get("/ranges").text
    assert f"<code>{DOC}</code>" in html and "aa00000000000002" not in html  # the other test has no fasting range
    assert "not marked" in html
    mark = {"profile": "pb", "doc_id": DOC, "day": "2024-09-15", "fasting": "yes"}
    r = c.post("/ranges/fasting", data=mark, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/ranges?msg=fasting_marked#fasting-pb"
    assert sr.decisions_now(fx.data_root, "pb").fasting == {(DOC, "2024-09-15"): True}
    c.post("/ranges/fasting", data=mark | {"fasting": "no"}, headers=POST)
    assert sr.decisions_now(fx.data_root, "pb").fasting == {(DOC, "2024-09-15"): False}
    # A marked draw stays listed after its range goes, so the mark can still be cleared.
    c.post("/ranges/withdraw", data={"profile": "pb", "range_id": d.draft_id}, headers=POST)
    assert f"<code>{DOC}</code>" in c.get("/ranges").text
    r = c.post("/ranges/fasting", data=mark | {"fasting": "clear"}, headers=POST)
    assert r.headers["location"] == "/ranges?msg=fasting_cleared#fasting-pb"
    assert sr.decisions_now(fx.data_root, "pb").fasting == {}
    refused(c.post("/ranges/fasting", data=mark | {"fasting": "maybe"}, headers=POST), "fasting, not fasting, or cleared")
    refused(c.post("/ranges/fasting", data=mark | {"profile": "pa"}, headers=POST), "that draw isn't on this page")


def test_a_fasting_code_needs_no_mark(fx, rebuilds):
    d, = [d for d in range_drafts.DRAFTS if d.loinc == "1558-6"]
    add_doc(fx, DOC, "2024-09-15", loinc="1558-6")
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    c = client(fx)
    c.post("/ranges/accept", data={"draft_id": d.draft_id, "profiles": ["pb"]}, headers=POST)
    assert d.draft_id in sr.decisions_now(fx.data_root, "pb").ranges
    assert f"<code>{DOC}</code>" not in c.get("/ranges").text


# ---- the routes' guards and the save's cache refresh -----------------------------------------------------------


ROUTES = ("accept", "change", "withdraw", "printed", "printed/test", "condition", "fasting")


@pytest.mark.parametrize("name", ROUTES)
def test_the_routes_are_post_only_and_refuse_a_foreign_origin(fx, rebuilds, name):
    c = client(fx)
    assert c.get(f"/ranges/{name}").status_code == 405
    assert c.post(f"/ranges/{name}", data={"profile": "pb"}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post(f"/ranges/{name}", data={"profile": "pb"}).status_code == 403  # no Origin at all
    assert written(fx, "pb") == [] and rebuilds == []


def test_the_page_needs_the_session_in_real_mode(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert c.get("/ranges").status_code != 200
    assert c.post("/ranges/accept", data={}, headers=POST).status_code != 303
    assert client(fx, mode="real").get("/ranges").status_code == 200


def test_a_save_refreshes_the_database(fx, drafts):
    d, = drafts(draft())
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    c = client(fx)
    r = c.post("/ranges/accept", data={"draft_id": d.draft_id, "profiles": ["pb"]}, headers=POST)
    text = unescape(c.get(r.headers["location"]).text)
    assert "Database refreshed" not in text and 'id="cache-state"' not in text


def test_an_unwritable_event_file_is_reported_without_its_path(fx, drafts, rebuilds, monkeypatch):
    d, = drafts(draft())

    def fail(*a, **k):
        raise OSError(f"denied: {fx.data_root}")

    monkeypatch.setattr(events, "append", fail)
    r = client(fx).post("/ranges/accept", data={"draft_id": d.draft_id, "profiles": ["pb"]}, headers=POST)
    refused(r, "the event file couldn't be written; try again")
    assert str(fx.data_root) not in r.text and rebuilds == []


def test_a_write_that_fails_part_way_names_the_profiles_saved(fx, drafts, rebuilds, monkeypatch):
    d, = drafts(draft())
    real = events.append

    def second_fails(root, profile, *a, **k):
        if profile == "pb":
            raise OSError(f"denied: {fx.data_root}")
        return real(root, profile, *a, **k)

    monkeypatch.setattr(events, "append", second_fails)
    r = client(fx).post("/ranges/accept", data={"draft_id": d.draft_id, "profiles": ["pa", "pb"]}, headers=POST)
    refused(r, "saved for pa only: the event file couldn't be written for the rest; try again for them")
    assert str(fx.data_root) not in r.text and len(written(fx, "pa")) == 1 and written(fx, "pb") == []


# ---- no other way in ----------------------------------------------------------------------------------------------


def test_no_cli_subcommand_can_accept_a_range():
    """Only the page writes a decision: no subcommand is about ranges, periods or fasting, and the one module
    outside `set_ranges` that calls a writer, under any name, is the page's router."""
    sub = next(a for a in build_parser()._actions if a.dest == "command")
    assert not [n for n in sub.choices if any(w in n for w in ("range", "fasting", "period", "accept"))]
    callers = set()
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if rel == "set_ranges.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        aliases = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "diagnoser":
                aliases |= {a.asname or a.name for a in node.names if a.name == "set_ranges"}
            if isinstance(node, ast.Import):
                aliases |= {a.asname or a.name for a in node.names if a.name == "diagnoser.set_ranges"}
            if isinstance(node, ast.ImportFrom) and node.module == "diagnoser.set_ranges" and {a.name for a in node.names} & set(WRITERS):
                callers.add(rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in WRITERS and isinstance(node.value, ast.Name) and node.value.id in aliases:
                callers.add(rel)
    assert callers == {"serve/ranges.py"}


# ---- Setup's sex field -----------------------------------------------------------------------------------------------


def _profiles(fx) -> dict:
    return tomllib.loads((fx.data_root / "private" / "profiles.toml").read_text(encoding="utf-8"))["profiles"]


def test_setup_saves_sex_and_leaves_it_not_set(fx):
    c = client(fx, mode="real")
    form = {"profile": "pb", "display_name": "Synth Spouse", "birth_date": ""}
    r = c.post("/setup/profiles", data=form | {"sex": "male"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/setup?msg=setup_profile_saved_ranges#profiles"
    assert _profiles(fx)["pb"]["sex"] == "male"
    assert 'from the next <a href="/setup#update-database">Update database</a>.' in c.get(r.headers["location"]).text
    r = c.post("/setup/profiles", data=form | {"sex": ""}, headers=POST)
    assert r.status_code == 303 and "sex" not in _profiles(fx)["pb"]
    r = c.post("/setup/profiles", data=form | {"sex": ""}, headers=POST)  # nothing the ranges read changed
    assert r.headers["location"] == "/setup?msg=setup_profile_saved#profiles"
    r = c.post("/setup/profiles", data=form | {"sex": "other"}, headers=POST)
    assert r.status_code == 422 and "Sex must be female, male or not set." in unescape(r.text)


def test_setup_keeps_sex_when_the_form_has_no_sex_field(fx):
    before = _profiles(fx)["pa"]["sex"]
    r = client(fx, mode="real").post("/setup/profiles", data={"profile": "pa", "display_name": "Synth Owner", "garmin": "on"},
                                     headers=POST)
    assert r.status_code == 303 and _profiles(fx)["pa"]["sex"] == before


def test_setup_shows_the_sex_pick_and_names_a_value_nothing_reads(fx):
    path = fx.data_root / "private" / "profiles.toml"
    path.write_text(path.read_text(encoding="utf-8").replace('sex = "female"', 'sex = "Unknown-x"'), encoding="utf-8")
    html = client(fx, mode="real").get("/setup").text
    assert re.search(r'<select id="prof-pa-sex" name="sex"[^>]*>\s*<option value="">Not set</option>\s*'
                     r'<option value="female">Female</option><option value="male" selected>Male</option>', html)
    assert re.search(r'<option value="" selected>Not set</option>', html)  # pb: not one of the values
    assert "<code>Unknown-x</code>, which nothing reads; saving replaces it" in unescape(html)
    assert '<select id="add-sex" name="sex">' in html


def test_adding_a_person_saves_their_sex(fx):
    c = client(fx, mode="real")
    r = c.post("/setup/profiles/add", data={"display_name": "Synth Third", "sex": "female"}, headers=POST)
    assert r.status_code == 303
    added = [e for t, e in _profiles(fx).items() if t not in ("pa", "pb")]
    assert len(added) == 1 and added[0]["sex"] == "female"
    r = c.post("/setup/profiles/add", data={"display_name": "Synth Fourth", "sex": "x"}, headers=POST)
    assert r.status_code == 422


def test_the_page_module_writes_only_through_set_ranges():
    text = (Path(page.__file__)).read_text(encoding="utf-8")
    assert not [kind for kind in sr.EVENT_KINDS if f'"{kind}"' in text]  # it names no event kind itself
    assert "events.append" not in text
