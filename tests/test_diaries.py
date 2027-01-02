"""The shared diary base (diaries.py), its page, chart, brief lines and what agents see of it: nothing. Synthetic data."""

import json
import re
from datetime import date, datetime, timedelta, timezone
from html import unescape

import pytest
from addresses import at
from fastapi.testclient import TestClient

from diagnoser import brief, brief_agent, dates, diaries, diary_chart, events, evidence, issue_timeline, issues, query
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER
from diagnoser.rebuild import run_rebuild
from diagnoser.scrub import Scrubber
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 54411
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
BOWEL, HEADACHE = diaries.BOWEL, diaries.HEADACHE
NOW = datetime(2026, 11, 20, 17, tzinfo=timezone.utc)
STOOL = {"at_date": ["2026-11-02"], "at_time": ["07:30"], "f:type": ["4"], "f:signs": ["blood", "urgent"], "f:notes": ["After zindle soup"]}
ACHE = {"at_date": ["2026-11-02"], "at_time": ["22:00"], "until_date": ["2026-11-03"], "until_time": ["03:30"], "f:worst": ["7"], "f:where": ["left"], "f:helped": ["some"]}


@pytest.fixture(autouse=True)
def zone(monkeypatch):
    monkeypatch.setattr(dates, "LOCAL_ZONE", timezone(timedelta(hours=-5)))


def _save(fx, diary, form, **more):
    return diaries.act(fx.data_root, "pa", diary, {"action": ["save"]} | form | more, "desktop")[1]


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _ago(days):
    return (datetime.now(dates.LOCAL_ZONE).date() - timedelta(days=days)).isoformat()


# ---- the base ----


def test_each_definition_can_be_kept_and_drawn():
    assert len({d.key for d in diaries.DIARIES}) == len(diaries.DIARIES)
    for d in diaries.DIARIES:
        assert d.span in diaries.SPANS and len(d.by_key) == len(d.fields)
        for f in d.fields:
            assert f.kind in diaries.FIELD_KINDS and bool(f.options) == (f.kind in (diaries.CHOICE, diaries.TICKS)), (d.key, f.key)
            assert len(f.words) == len(f.options) and set(f.off_axis) <= set(f.words)
        assert not d.chart or d.by_key[d.chart].kind in (diaries.CHOICE, diaries.NUMBER, diaries.SCALE)


def test_one_set_of_code_keeps_a_diary_nobody_has_written_yet(fx, monkeypatch):
    """The design's own test: a new diary is a definition and nothing else, a whole-day one with a number included."""
    sleep = diaries.Diary("sleep", "Sleep", "night", "nights", "No sleep that night", diaries.DAY, "One entry for each night.",
                          (diaries.Field("hours", "Hours slept", diaries.NUMBER, unit="h", high=24), diaries.Field("notes", "Notes", diaries.TEXT)), chart="hours")
    monkeypatch.setattr(diaries, "DIARIES", (*diaries.DIARIES, sleep))
    c = _client(fx)
    r = c.post(at("/diaries/pa/sleep"), data={"action": "save", "at_date": _ago(1), "f:hours": "6.5"}, headers=POST)
    assert r.status_code == 303 and "msg=diary_saved" in r.headers["location"]
    page = c.get(at("/diaries?profile=pa&diary=sleep")).text
    assert "Hours slept: 6.5 h" in page and "1 night on 1 of 2 days" in page and "Hours slept (1 answered): 6.5 h." in page
    assert c.get(at("/trends/pa/diary/sleep.html")).status_code == 200
    again = c.post(at("/diaries/pa/sleep"), data={"action": "save", "at_date": _ago(1), "f:hours": "7"}, headers=POST)
    assert again.status_code == 422 and "already an entry for" in again.text


def test_an_entry_holds_the_words_it_was_asked_in(fx, monkeypatch):
    entry = _save(fx, BOWEL, STOOL)
    _who, ev = events.read(fx.data_root, diaries.KINDS, "pa")[0]
    assert ev["answers"][0] == {"k": "type", "q": "Stool type", "a": "4", "w": "Type 4: like a sausage, smooth and soft"}
    changed = diaries.Diary(**{**BOWEL.__dict__, "fields": (diaries.Field("type", "Kind of stool", diaries.CHOICE, (("9", "Something else"),)),), "chart": "type"})
    monkeypatch.setattr(diaries, "DIARIES", (changed, HEADACHE))
    e = diaries.load(fx.data_root, "pa").entries[entry]
    assert e.said.startswith("Stool type: Type 4: like a sausage, smooth and soft; What applied: Blood seen, Urgent")
    assert e.value("type") is None and e.value("signs") is None  # an answer the questions don't have now isn't counted as one they do


def test_a_blank_day_is_not_a_zero(fx):
    _save(fx, BOWEL, STOOL)
    _save(fx, BOWEL, {"none": ["1"], "at_date": ["2026-11-04"]})
    s = diaries.summary(diaries.load(fx.data_root, "pa"), BOWEL, "2026-10-01", "2026-11-06")
    assert (s.first, s.days, s.count, s.with_one, s.with_none, s.not_recorded) == ("2026-11-02", 5, 1, 1, 1, 3)  # from the first entry on
    assert diaries.said(s)[0] == "1 bowel movement on 1 of 5 days; 1 day noted as having none; 3 not recorded."


def test_an_entry_past_midnight_counts_on_both_days(fx):
    e = diaries.load(fx.data_root, "pa").entries.get(_save(fx, HEADACHE, ACHE)) or diaries.load(fx.data_root, "pa").of(HEADACHE)[0]
    assert e.when == "2 Nov 2026, 22:00 to 3 Nov 2026, 03:30" and e.minutes == 330
    s = diaries.summary(diaries.load(fx.data_root, "pa"), HEADACHE, "2026-11-01", "2026-11-05")
    assert (s.count, s.with_one, s.not_recorded) == (1, 2, 2) and "How long (1 with both times): 5 h 30 min." in diaries.said(s)
    until_midnight = diaries.Entry("x", HEADACHE, "2026-11-02T22:00", "2026-11-03T00:00")
    assert until_midnight.last_day == "2026-11-02"


def test_the_period_takes_only_its_own_days(fx):
    _save(fx, HEADACHE, ACHE)
    s = diaries.summary(diaries.load(fx.data_root, "pa"), HEADACHE, "2026-11-03", "2026-11-04")
    assert (s.first, s.with_one, s.count) == ("2026-11-03", 1, 1)
    before = diaries.summary(diaries.load(fx.data_root, "pa"), HEADACHE, "2026-10-01", "2026-10-31")
    assert before.entries == [] and before.count == 0


@pytest.mark.parametrize("diary, change, why", [
    (BOWEL, {"at_date": [""]}, "pick the date"),
    (BOWEL, {"at_date": ["2026-02-30"]}, "isn't a real date"),
    (BOWEL, {"at_date": ["1826-11-02"]}, "before 1900"),
    (BOWEL, {"at_date": ["2026-11-21"], "at_time": [""]}, "hasn't come yet"),
    (BOWEL, {"at_date": ["2026-11-20"], "at_time": ["23:00"]}, "hasn't come yet"),
    (BOWEL, {"at_time": ["7 in the morning"]}, "isn't a real time"),
    (BOWEL, {"f:type": ["8"]}, "pick from the list"),
    (BOWEL, {"f:signs": ["blood", "other"]}, "pick from the list"),
    (BOWEL, {"f:notes": ["z" * 301]}, "longer than 300"),
    (HEADACHE, {"f:worst": ["11"]}, "whole number from 0 to 10"),
    (HEADACHE, {"f:worst": ["6.5"]}, "whole number from 0 to 10"),
    (HEADACHE, {"until_date": ["2026-11-01"]}, "end is before the start"),
    (HEADACHE, {"until_date": ["2026-11-02"], "until_time": ["21:00"]}, "end is before the start"),
])
def test_what_the_form_refuses(fx, diary, change, why):
    with pytest.raises(UserError, match=why):
        diaries.entry_fields(fx.data_root, diary, (STOOL if diary is BOWEL else ACHE) | change, NOW)


def test_an_end_time_alone_is_on_the_day_it_started(fx):
    made = diaries.entry_fields(fx.data_root, HEADACHE, ACHE | {"until_date": [""], "until_time": ["23:10"]}, NOW)
    assert made["until"] == "2026-11-02T23:10"
    assert diaries.entry_fields(fx.data_root, HEADACHE, ACHE | {"until_date": [""], "until_time": [""]}, NOW)["until"] is None


def test_correct_remove_and_bring_back(fx):
    entry = _save(fx, HEADACHE, ACHE | {"until_date": [""], "until_time": [""]})
    assert diaries.load(fx.data_root, "pa").entries[entry].when.endswith("end not noted")
    act = lambda action, **form: diaries.act(fx.data_root, "pa", HEADACHE, {"action": [action], "entry_id": [entry]} | form, "desktop")  # noqa: E731
    assert act("correct", **ACHE) == ("diary_corrected", entry)
    e = diaries.load(fx.data_root, "pa").entries[entry]
    assert e.corrected and e.until == "2026-11-03T03:30" and diaries.as_form(e)["f:worst"] == ["7"]
    act("remove")
    book = diaries.load(fx.data_root, "pa")
    assert not book.entries and entry in book.removed
    with pytest.raises(UserError, match="reload the page"):
        act("remove")
    act("restore")
    assert diaries.load(fx.data_root, "pa").entries[entry].until == "2026-11-03T03:30"
    with pytest.raises(UserError, match="isn't on this person's list"):  # another diary's entry
        diaries.act(fx.data_root, "pa", BOWEL, {"action": ["remove"], "entry_id": [entry]}, "desktop")


def test_a_double_press_adds_nothing_and_a_day_of_none_holds_nothing_else(fx):
    entry = _save(fx, BOWEL, STOOL)
    with pytest.raises(diaries.AlreadySaved) as twice:
        _save(fx, BOWEL, STOOL)
    assert twice.value.copies == 1
    _save(fx, BOWEL, STOOL, again=["1"])
    with pytest.raises(UserError, match="already an entry that covers"):
        _save(fx, BOWEL, {"none": ["1"], "at_date": ["2026-11-02"]})
    _save(fx, BOWEL, {"none": ["1"], "at_date": ["2026-11-03"]})
    with pytest.raises(UserError, match="No bowel movement that day"):
        _save(fx, BOWEL, STOOL | {"at_date": ["2026-11-03"]})
    with pytest.raises(UserError, match="already said"):
        _save(fx, BOWEL, {"none": ["1"], "at_date": ["2026-11-03"]})
    _save(fx, HEADACHE, ACHE)  # another diary has its own days
    diaries.act(fx.data_root, "pa", BOWEL, {"action": ["remove"], "entry_id": [entry]}, "desktop")
    with pytest.raises(diaries.AlreadySaved):
        diaries.act(fx.data_root, "pa", BOWEL, {"action": ["restore"], "entry_id": [entry]}, "desktop")


def test_a_day_said_to_have_none_on_another_computer_gives_way_to_an_entry(fx):
    _save(fx, BOWEL, STOOL)
    events.append(fx.data_root, "pa", "laptop", events.new(diaries.LOGGED, diary="bowel", at="2026-11-02", none=True))
    s = diaries.summary(diaries.load(fx.data_root, "pa"), BOWEL, "2026-11-02", "2026-11-02")
    assert (s.with_one, s.with_none, s.not_recorded) == (1, 0, 0)


@pytest.mark.parametrize("ev", [
    {"diary": "tomorrow's", "at": "2026-11-02"}, {"diary": "bowel", "at": "soon"}, {"diary": "bowel", "at": "2026-11-02", "answers": [{"k": "type", "a": "4"}]},
    {"diary": "headache", "at": "2026-11-02", "until": "2026-11-01"}, {"diary": "bowel", "at": "2026-11-02T07:00", "none": True},
])
def test_an_entry_this_version_cannot_read_is_counted_never_dropped_quietly(fx, ev):
    events.append(fx.data_root, "pa", "laptop", events.new(diaries.LOGGED, **ev))
    assert diaries.load(fx.data_root, "pa").unread == 1
    assert "1 diary entry can&#39;t be read" in _client(fx).get("/diaries?profile=pa").text.replace("can't", "can&#39;t")


# ---- the page ----


def test_the_page_saves_undoes_corrects_and_keeps_what_was_typed(fx):
    c = _client(fx)
    empty = c.get("/diaries?profile=pa").text
    assert "Nothing in this diary yet" in empty and empty.count('class="diary-picture"') == 7 and "new and sudden" in empty
    r = c.post(at("/diaries/pa/bowel"), data={"action": "save", "at_date": _ago(2), "at_time": "07:30", "f:type": "4", "f:signs": ["blood", "pain"]}, headers=POST)
    assert r.status_code == 303
    page = c.get(r.headers["location"]).text
    assert "Entry saved" in page and "Undo this entry" in page and "What applied: Blood seen, Pain" in page
    entry = re.search(r"undo=([\w-]+)", r.headers["location"])[1]
    correct = c.get(at(f"/diaries?profile=pa&diary=bowel&correct={entry}")).text
    assert re.search(r'value="4" checked', correct) and re.search(r'value="blood" checked', correct) and 'value="07:30"' in correct
    bad = c.post(at("/diaries/pa/bowel"), data={"action": "correct", "entry_id": entry, "at_date": _ago(2), "at_time": "x", "f:type": "6"}, headers=POST)
    assert bad.status_code == 422 and "a real time" in bad.text and re.search(r'value="6" checked', bad.text) and "Correct an entry" in bad.text
    twice = c.post(at("/diaries/pa/bowel"), data={"action": "save", "at_date": _ago(2), "at_time": "07:30", "f:type": "4", "f:signs": ["blood", "pain"]}, headers=POST)
    assert twice.status_code == 422 and 'name="again" value="1"' in twice.text
    r = c.post(at("/diaries/pa/bowel"), data={"action": "remove", "entry_id": entry}, headers=POST)
    assert "Bring it back" in c.get(r.headers["location"]).text


def test_an_identifier_is_refused_and_never_shown_again(fx):
    c = _client(fx)
    r = c.post(at("/diaries/pa/bowel"), data={"action": "save", "at_date": _ago(1), "f:notes": f"with {OWNER}", "f:type": "3"}, headers=POST)
    assert r.status_code == 422 and f"with {OWNER}" not in r.text and "identifier is in the notes" in r.text and not diaries.load(fx.data_root, "pa").entries


def test_no_address_reaches_another_person_or_a_diary_that_is_not_there(fx):
    c = _client(fx)
    assert c.post(at("/diaries/zz/bowel"), data={"action": "save"}, headers=POST).headers["location"] == "/diaries"
    assert c.post("/diaries/pa/nope", data={"action": "save"}, headers=POST).headers["location"] == "/diaries"
    assert c.get("/diaries?profile=pa&diary=nope&days=x&correct=../x&undo=<b>&msg=diary_saved").status_code == 200
    assert c.get("/trends/pa/diary/nope.html").status_code == 404 and c.get(at("/trends/pa/diary/bowel.html")).status_code == 404
    entry = _save(fx, BOWEL, STOOL)
    assert entry not in c.get("/diaries?profile=pb").text


# ---- the chart, the issue and the search ----


def test_the_chart_draws_what_was_recorded_and_says_what_was_not(fx):
    _save(fx, BOWEL, STOOL)
    _save(fx, BOWEL, STOOL | {"at_time": [""], "f:type": ["unsure"]})
    _save(fx, BOWEL, {"none": ["1"], "at_date": ["2026-11-04"]})
    fig, panels = diary_chart.figure(diaries.summary(diaries.load(fx.data_root, "pa"), BOWEL, "2026-11-01", "2026-11-06"))
    bars, none, types = fig.data
    assert panels == 2 and list(bars.x) == ["2026-11-02T12:00"] and list(bars.y) == [2] and list(none.x) == ["2026-11-04T12:00"]
    assert list(types.x) == ["2026-11-02T07:30"] and list(types.y) == [4] and fig.layout.yaxis2.ticktext == tuple(f"Type {n}" for n in range(1, 8))
    title = fig.layout.title.text
    assert "3 of 5 days not recorded" in title and "1 without an answer to draw below" in title


def test_the_chart_page_shows_typed_markup_as_text(fx):
    _save(fx, HEADACHE, ACHE | {"at_date": [_ago(3)], "until_date": [_ago(2)], "f:notes": ["</script><script>zindle()</script>"]})
    r = _client(fx).get(at("/trends/pa/diary/headache.html"))
    assert r.status_code == 200 and "script-src 'sha256-" in r.headers["content-security-policy"] and "<script>zindle" not in r.text


def test_a_diary_kept_with_an_issue_has_a_row_on_its_timeline(fx):
    c = _client(fx)
    c.post("/issues/pa", data={"action": "create", "title": "Zindle ache"}, headers=POST)
    ((_p, issue_id),) = issues.load(fx.data_root, "pa").issues
    today = datetime.now(dates.LOCAL_ZONE).date().isoformat()
    _save(fx, HEADACHE, ACHE | {"at_date": [_ago(3)], "until_date": [_ago(2)]})
    timeline = lambda: issue_timeline.model(issues.load(fx.data_root, "pa"), None, "pa", issue_id, today, None, diaries.load(fx.data_root, "pa"))["diaries"]  # noqa: E731
    assert timeline() == []
    r = c.post(at("/diaries/pa/headache"), data={"action": "link", "issue_id": issue_id}, headers=POST)
    assert "msg=diary_linked" in r.headers["location"]
    assert timeline() == [("headache diary", [(_ago(3), "1 headache you noted"), (_ago(2), "1 headache you noted")])]
    assert "Diary kept with this issue" in c.get("/issues?profile=pa").text and "headache diary" in c.get(f"/trends/pa/issue/{issue_id}.html").text
    assert c.post(at("/diaries/pa/headache"), data={"action": "link", "issue_id": "is-00000000000000ff"}, headers=POST).status_code == 422
    c.post(at("/diaries/pa/headache"), data={"action": "link", "issue_id": ""}, headers=POST)
    assert timeline() == [] and "Diary kept with this issue" not in c.get("/issues?profile=pa").text


def test_the_search_finds_an_entry_and_not_a_removed_one(fx):
    entry = _save(fx, BOWEL, STOOL)
    c = _client(fx)
    assert at(f"/diaries?profile=pa&amp;diary=bowel#{entry}") in c.post("/search", data={"q": "zindle soup", "profile": "pa"}, headers=POST).text
    diaries.act(fx.data_root, "pa", BOWEL, {"action": ["remove"], "entry_id": [entry]}, "desktop")
    assert entry not in c.post("/search", data={"q": "zindle soup", "profile": "pa"}, headers=POST).text


# ---- the brief, and agents ----


def test_the_preview_prints_the_counts_without_the_notes_and_can_leave_them_out(fx):
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    assert 'value="diaries"' not in c.get("/briefs?profile=pa").text and 'value="diaries"' not in c.get("/briefs/pa/preview").text
    _save(fx, BOWEL, STOOL | {"at_date": [_ago(5)]})
    run_rebuild(fx.ctx, fx.cfg)
    assert 'value="diaries"' in c.get("/briefs?profile=pa").text
    page = c.get("/briefs/pa/preview").text
    # The entry's day is in the pinned zone; the preview counts to the machine's own today, a day later on a UTC machine
    # between midnight and 05:00.
    days = (date.today() - date.fromisoformat(_ago(5))).days + 1
    assert '<section id="diaries">' in page and f"1 bowel movement on 1 of {days} days" in page and "Blood seen (1); Urgent (1)" in page and "zindle soup" not in page
    left_out = c.get("/briefs/pa/preview?picked=1&show=labs").text
    assert '<section id="diaries">' not in left_out and '<input type="hidden" name="hide" value="diaries">' in left_out


def test_the_saved_brief_prints_it_and_its_json_does_not_hold_it(fx, monkeypatch):
    monkeypatch.setattr(brief, "_printed", _one_page)
    _save(fx, BOWEL, STOOL | {"at_date": [_ago(5)]})
    run_rebuild(fx.ctx, fx.cfg)
    pdf, _n = brief.render(fx.cfg, fx.ctx.cache_db, "pa")
    assert "1 bowel movement on" in (pdf.parent / brief.HTML).read_text(encoding="utf-8")
    kept = (pdf.parent / brief.INPUT).read_text(encoding="utf-8")
    assert "bowel" not in kept.lower() and "diar" not in kept.lower()
    brief.render(fx.cfg, fx.ctx.cache_db, "pa", hidden=("diaries",))
    assert "bowel movement on" not in (pdf.parent / brief.HTML).read_text(encoding="utf-8")
    assert "diar" not in (pdf.parent / brief.INPUT).read_text(encoding="utf-8").lower()
    assert "diar" not in json.dumps(brief.current(fx.data_root, fx.ctx.cache_db, "pa")).lower()


def test_a_diary_that_fills_the_page_changes_nothing_in_the_brief_agents_read(fx, monkeypatch):
    """The page's rows are cut until it fits, and a diary takes up room: the agents' version has the rows of the full page."""
    from diagnoser.pdflib import pymupdf

    printed, rows = [], []

    def by_room(html_path):  # two pages with a diary on it, until the last step
        text = html_path.read_text(encoding="utf-8")
        printed.append(text)
        with pymupdf.open() as doc:
            for _ in range(2 if 'id="diaries"' in text else 1):
                doc.new_page()
            return doc.tobytes()

    monkeypatch.setattr(brief, "_printed", by_room)
    monkeypatch.setattr(brief, "FITS", ((8, {}), (6.5, {"labs": 0, "open_loops": 0})))
    today = datetime.now(dates.LOCAL_ZONE).date().isoformat()

    def shown(**kw):
        printed.clear()
        brief.render(fx.cfg, fx.ctx.cache_db, "pa", today, **kw)
        saved = json.loads((brief.export_dir(fx.data_root, "pa", today) / brief.INPUT).read_text(encoding="utf-8"))
        rows.append(sum(len(saved["sections"][n]["rows"]) for n in ("labs", "open_loops")))
        return brief_agent.show(fx.data_root, fx.ctx.cache_db, "pa", today)

    run_rebuild(fx.ctx, fx.cfg)
    before = shown()
    assert len(printed) == 1
    _save(fx, BOWEL, STOOL | {"at_date": [_ago(5)]})
    run_rebuild(fx.ctx, fx.cfg)
    assert shown() == before and len(printed) == 2 and rows[1] < rows[0]  # the page lost rows to the diary, and agents can't tell
    assert shown(hidden=("diaries",)) == before


def test_entries_that_cannot_be_read_are_said_on_the_brief_without_any_other(fx):
    events.append(fx.data_root, "pa", "laptop", events.new(diaries.LOGGED, diary="tomorrow's", at=_ago(1)))
    run_rebuild(fx.ctx, fx.cfg)
    page = unescape(_client(fx).get("/briefs/pa/preview").text)
    assert "1 diary entry couldn't be read and isn't counted" in page and 'value="diaries"' in page


def _one_page(_html):
    from diagnoser.pdflib import pymupdf

    with pymupdf.open() as doc:
        doc.new_page()
        return doc.tobytes()


def test_agents_see_nothing_of_a_diary(fx):
    run_rebuild(fx.ctx, fx.cfg)
    ask = "SELECT id, seq, kind FROM events ORDER BY id"
    scrub = Scrubber([])
    before = query.run_query(fx.ctx.cache_db, ask, scrub)
    entry = _save(fx, BOWEL, STOOL)
    diaries.act(fx.data_root, "pa", BOWEL, {"action": ["remove"], "entry_id": [entry]}, "desktop")
    run_rebuild(fx.ctx, fx.cfg)
    assert query.run_query(fx.ctx.cache_db, ask, scrub) == before
    assert not set(diaries.KINDS) & set(evidence.WATCHED)


def test_the_demo_has_both_diaries(tmp_path, bitlocker):
    from diagnoser import fixtures_tracking

    assert {key for key, _ in fixtures_tracking.DIARY_ENTRIES} == {d.key for d in diaries.DIARIES}
    assert all(date.fromisoformat(form["at_date"][0]) < date(2026, 11, 20) for _, form in fixtures_tracking.DIARY_ENTRIES)
