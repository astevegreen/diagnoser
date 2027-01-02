"""Vital sign charts and home readings typed on the page (vital_signs.py, home_readings.py), on synthetic data."""

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from html import unescape
from zoneinfo import ZoneInfo

import pytest
from addresses import at
from fastapi.testclient import TestClient

from conftest import confirm_settings
from diagnoser import (brief, dates, differential_record, events, evidence, home_readings, issues, normalize, possibilities, query, range_drafts, set_ranges, trends,
                       vital_signs)
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER, write_demo_visit
from diagnoser.measurements import split_pressure
from diagnoser.rebuild import run_rebuild
from diagnoser.scrub import Scrubber
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from dx_scenario import ISSUE, TODAY, rebuild, scenario

PORT = 54393
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
A, B = "d0000000000000f1", "d0000000000000f2"
DAY = "2024-04-22"
BP = {"action": "save", "sign": "blood-pressure", "systolic": "128", "diastolic": "82", "date": "2024-05-02", "time": "07:30"}
WEIGHT = {"action": "save", "sign": "weight", "value": "171.2", "unit": "lb", "date": "2024-05-02", "time": "07:30"}


@pytest.fixture(autouse=True)
def zone(monkeypatch):
    monkeypatch.setattr(dates, "LOCAL_ZONE", timezone(timedelta(hours=-5)))


def _row(name="Pulse", value="64", unit="bpm", day=DAY, **more):
    num = {"value_num": float(value)} if re.fullmatch(r"-?[0-9.]+", value) else {"value_text": value}
    return {k: v for k, v in ({"page": 1, "kind": "vital_sign", "name": name, "value_raw": value, "unit_raw": unit, "measured_at": day} | num | more).items()
            if v is not None}


def _bp(value="124/79", day=DAY, **more):
    row = {"page": 1, "kind": "vital_sign", "name": "BP", "value_raw": value, "unit_raw": "mmHg", "measured_at": day} | more
    return split_pressure({k: v for k, v in row.items() if v is not None})


def _save(fx, doc_id, *rows, profile="pa"):
    path = fx.data_root / "verified" / profile / f"{doc_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"doc_id": doc_id, "source_kind": "digital", "doc_type": "visit_note", "doc_date": DAY, "pages": 1, "revision": 1,
                                "machine": "desktop", "verified_at": "2024-05-01T00:00:00Z", "measurements": list(rows)}), encoding="utf-8")


def _model(fx, profile="pa"):
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        return vital_signs.vital_signs(conn, profile, home_readings.rows(home_readings.load(fx.data_root, profile)))
    finally:
        if conn is not None:
            conn.close()


@pytest.fixture
def charts(fx):
    """`charts(rows of one document, rows of another...)` -> the model for pa."""

    def make(*docs):
        for doc_id, rows in zip((A, B), docs, strict=False):
            _save(fx, doc_id, *rows)
        run_rebuild(fx.ctx, fx.cfg)
        return _model(fx)

    return make


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _post(c, form, profile="pa", headers=POST):
    return c.post(f"/trends/{profile}/reading", data=form, headers=headers)


def _text(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _section(c, profile="pa"):
    html = c.get(f"/trends?profile={profile}").text
    return html[html.index('id="vital-signs"'):].split("</section>")[0]


def _logged(fx, profile="pa"):
    return [ev for _, ev in events.read(fx.data_root, home_readings.KINDS, profile)]


# ---- charts ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name, unit, key", [
    ("Heart rate", "/min", "pulse"), ("Pulse", None, "pulse"), ("HR (bpm)", None, "pulse"), ("Body temperature", "[degF]", "temperature"), ("Temp (C)", None, "temperature"),
    ("SpO2", "%", "oxygen"), ("O2 Sat (%)", None, "oxygen"), ("Oxygen saturation in Arterial blood by Pulse oximetry", "%", "oxygen"),
    ("Respiratory rate", "{breaths}/min", "breathing"), ("Body weight", "[lb_av]", "weight"), ("Wt", "lbs.", "weight"), ("Height", "in", "height"),
    ("Body mass index (BMI) [Ratio]", "kg/m2", "bmi"), ("Systolic blood pressure", "mm[Hg]", "blood-pressure"),
    ("BP (mmHg), diastolic", None, "blood-pressure"), ("B/P, systolic", None, "blood-pressure"),
])
def test_a_printed_name_and_unit_find_their_chart(charts, name, unit, key):
    got = charts([_row(name, "64", unit)])
    assert [c.sign.key for c in got["charts"]] == [key] and got["left_out"] == []


def test_every_printed_name_belongs_to_one_sign():
    names = [n for s in vital_signs.SIGNS for _label, part in s.parts for n in part]
    assert len(names) == len(set(names)) and all(vital_signs._words(n) == (n, "") for n in names)


@pytest.mark.parametrize("name, value, unit, shown", [
    ("Weight", "180", "lb", 81.6466), ("Temperature", "98.6", "\u00b0F", 37.0), ("Temperature", "37.2", "Cel", 37.2), ("Height", "70", "in", 177.8),
    ("Height", "1.75", "m", 175.0),
])
def test_plain_unit_factors_only(charts, name, value, unit, shown):
    chart, = charts([_row(name, value, unit)])["charts"]
    point = chart.series[0].points[0][0]
    assert point.value == pytest.approx(shown, abs=1e-3) and point.printed == f"{value} {unit}"


def test_a_blood_pressure_is_one_chart_with_two_lines(charts):
    chart, = charts([*_bp("124/79", setting="clinic"), *_bp("130/84", "2024-06-01", setting="clinic")])["charts"]
    traces = [(t.name, t.mode, list(t.x), list(t.y)) for t in vital_signs.figure(chart).data]
    days = [DAY, "2024-06-01"]
    assert traces == [("Systolic", "lines+markers", days, [124, 130]), ("Diastolic", "lines+markers", days, [79, 84])]
    assert chart.latest(chart.series[0]) == "130/84 mmHg" and chart.readings(chart.series[0]) == "2"


def test_a_half_with_no_partner_is_not_paired_with_another_reading(charts):
    chart, = charts([*_bp("124/79", setting="clinic"), _row("Systolic blood pressure", "150", "mmHg", "2024-06-01", setting="clinic")])["charts"]
    assert chart.latest(chart.series[0]) == "systolic 150 mmHg, diastolic 79 mmHg" and chart.readings(chart.series[0]) == "2 systolic, 1 diastolic"


def _latest(charts, *docs):
    chart, = charts(*docs)["charts"]
    s, = chart.series
    return chart.latest(s), chart.readings(s)


def test_only_the_halves_of_one_reading_are_shown_as_a_pair(charts):
    apart = "systolic 150 mmHg, diastolic 70 mmHg", "1 systolic, 1 diastolic"
    assert _latest(charts, [_bp("150/90", section="Triage")[0], _bp("120/70", section="Recheck")[1]]) == apart
    assert _latest(charts, [_bp("150/90", page=1)[0], _bp("120/70", page=2)[1]]) == apart
    assert _latest(charts, [_row("Systolic", "150", "mmHg"), _row("Diastolic", "70", "mmHg")]) == apart  # one day, and nothing more ties them
    # two readings of one day, the last one whole
    assert _latest(charts, [*_bp("150/90"), *_bp("120/70")]) == ("120/70 mmHg", "2")


def test_a_fhir_reading_is_a_pair_by_its_full_time(charts):
    at, later = "2024-04-22T08:15:00-05:00", "2024-04-22T09:15:00-05:00"
    names = "Systolic blood pressure", "Diastolic blood pressure"
    assert _latest(charts, [_row(names[0], "124", "mmHg", at), _row(names[1], "79", "mmHg", at)]) == ("124/79 mmHg", "1")
    assert _latest(charts, [_row(names[0], "124", "mmHg", at), _row(names[1], "79", "mmHg", later)])[1] == "1 systolic, 1 diastolic"
    # two systolic values at one time: which one the diastolic goes with isn't said
    assert _latest(charts, [_row(names[0], "124", "mmHg", at), _row(names[0], "130", "mmHg", at), _row(names[1], "79", "mmHg", at)]) == (
        "systolic 130 mmHg, diastolic 79 mmHg", "2 systolic, 1 diastolic")


@pytest.mark.parametrize("value, unit, latest", [
    ("100.25", "kg", "100.25 kg"), ("80.0", "kg", "80.0 kg"), ("1234.567", "kg", "1234.567 kg"), ("171.2", "lb", "77.66 kg (171.2 lb)"),
])
def test_a_value_in_the_charts_unit_is_shown_as_printed(charts, value, unit, latest):
    chart, = charts([_row("Weight", value, unit)])["charts"]
    assert chart.latest(chart.series[0]) == latest and latest.split(" (")[0] in vital_signs.figure(chart).data[0].text[0]


def test_clinic_home_and_not_stated_never_share_a_chart(charts):
    got = charts([*_bp("124/79", setting="clinic"), *_bp("118/74", setting="home"), *_bp("121/77")])
    assert [(c.key, [[p.value for p in ps] for ps in c.series[0].points]) for c in got["charts"]] == [
        ("blood-pressure-clinic", [[124], [79]]), ("blood-pressure-home", [[118], [74]]), ("blood-pressure-unstated", [[121], [77]])]
    # nothing says readings of an unstated setting belong together: points, no line
    assert {t.mode for t in vital_signs.figure(got["charts"][2]).data} == {"markers"}


def test_arm_position_and_device_stay_apart_and_one_spelled_twice_does_not(charts):
    got = charts([_row(setting="home", site="Left arm"), _row(setting="home", site="left  ARM", day="2024-05-01"), _row(setting="home", site="Right arm"),
                  _row(setting="home", site="Left arm", position="standing"), _row(setting="home", site="Left arm", method="Cuff A"),
                  _row(setting="home", position="sitting"), _row(setting="home", position="Seated"), _row(setting="home")])
    chart, = got["charts"]
    assert sorted((s.details, len(s.points[0])) for s in chart.series) == sorted(
        [("Left arm", 2), ("Right arm", 1), ("Left arm, standing", 1), ("Left arm, Cuff A", 1), ("sitting", 2), ("", 1)])
    traces = vital_signs.figure(chart).data
    assert len({t.name for t in traces}) == 6 and vital_signs.NO_DETAILS in traces[-1].name


def test_a_sign_that_tells_two_devices_apart_is_kept(charts):
    chart, = charts([_row(setting="home", method=m) for m in ("Cuff A", "Cuff A+", "cuff  a +", "Cuff A-", "CUFF A.", "Cuff A/B")])["charts"]
    assert sorted((s.details, len(s.points[0])) for s in chart.series) == [("Cuff A", 2), ("Cuff A+", 2), ("Cuff A-", 1), ("Cuff A/B", 1)]


def test_more_lines_than_colours_still_look_different(charts):
    chart, = charts([_row(setting="home", method=f"Cuff {n}") for n in "abcdefgh"])["charts"]
    traces = vital_signs.figure(chart).data
    assert len({(t.marker.color, t.marker.symbol[0]) for t in traces}) == 8


@pytest.mark.parametrize("row, why", [
    (_row("Resting heart rate"), "no chart for this name"), (_row("Weight", "70", None), "no unit printed"), (_row("Weight", "11", "stone"), "no chart for this unit"),
    (_row("Blood pressure, systolic", "17", "kPa"), "no chart for this unit"), (_row(value="regular"), "the value isn't a number"),
    (_row(day="2024-04"), "no full date"), (_row(day=None, setting="home"), "a home reading with no date"),
])
def test_a_row_that_cannot_be_charted_is_listed_with_the_reason(charts, row, why):
    got = charts([row])
    assert got["charts"] == [] and [r["why"] for r in got["left_out"]] == [why]


def test_only_a_reading_that_is_not_a_home_one_takes_the_documents_date(charts):
    got = charts([_row(day=None, setting="clinic"), _row(day=None), _row(day=None, setting="home", value="58")])
    assert [(c.setting, [p.day for p in c.series[0].points[0]]) for c in got["charts"]] == [("clinic", [DAY]), (None, [DAY])]
    assert [r["value_raw"] for r in got["left_out"]] == ["58"]
    assert "the document's date" in vital_signs.figure(got["charts"][0]).data[0].text[0]


def test_a_reading_two_exports_share_is_drawn_once_and_two_of_one_day_twice(charts):
    at = "2024-04-22T08:15:00-05:00"
    chart, = charts([_row(day=at), _row(day=at), _row(value="70")],
                    [_row(day=at), _row(day=at.replace("08:15", "09:15")), _row(value="70")])["charts"]
    points = chart.series[0].points[0]
    # one document saying it twice is two readings; with a day and no time, nothing tells two documents' readings apart
    assert [(p.day, p.value, p.doc_id) for p in points] == [
        (DAY, 70, A), (DAY, 70, B), (f"{DAY}T08:15", 64, A), (f"{DAY}T08:15", 64, A), (f"{DAY}T09:15", 64, B)]
    assert [p.also_in for p in points if p.day == f"{DAY}T08:15"] == [[B], []]


@pytest.mark.parametrize("stamp, at", [
    ("2024-04-22T13:15:00Z", "2024-04-22T08:15"), ("2024-04-22T02:00:00Z", "2024-04-21T21:00"), ("2024-04-22T08:15", "2024-04-22T08:15"),
    ("2024-04-22", "2024-04-22"), ("2024-04-22 morning", "2024-04-22"), ("2024-02-30", None), ("2024-04", None), ("", None), (None, None),
])
def test_a_reading_goes_at_its_local_time(stamp, at):
    assert vital_signs.when(stamp) == at


def test_only_a_printed_range_is_drawn(charts):
    clinic, home = charts([_row(setting="home"), _row(setting="clinic", ref_low=60.0, ref_high=100.0)])["charts"]
    assert len(vital_signs.figure(home).data) == 1 and len(vital_signs.figure(clinic).data) == 3


# ---- the form ----------------------------------------------------------------------------------------------------


def test_a_typed_reading_shows_at_once_beside_the_documents_home_readings(fx):
    _save(fx, A, *_bp("118/74", setting="home"), *_bp("140/90", setting="clinic"))
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    r = _post(c, BP | {"site": "Left arm", "position": "Seated", "device": "Synthetic cuff"})
    # without the random entry id, which can hold any digits
    assert r.status_code == 303 and "128" not in re.sub(r"ev-[0-9a-f]+", "", r.headers["location"])
    page = c.get(r.headers["location"]).text
    assert "Reading saved" in page and "Undo this reading" in page
    assert _post(c, BP | {"time": "7:45"}).status_code == 303
    by_key = {ch.key: ch for ch in _model(fx)["charts"]}
    # the typed one with no details joins the document's home reading, and never the clinic's
    assert [(s.details, [p.value for p in s.points[0]]) for s in by_key["blood-pressure-home"].series] == [
        ("Left arm, Seated, Synthetic cuff", [128]), ("", [118, 128])]
    assert [[p.value for p in s.points[0]] for s in by_key["blood-pressure-clinic"].series] == [[140]]
    text = _text(_section(c))
    assert "2 May 2024 07:30 Blood pressure 128/82 mmHg Left arm, Seated, Synthetic cuff" in text and "2 May 2024 07:45" in text
    chart = c.get(at("/trends/pa/vital/blood-pressure-home.html"))
    assert chart.status_code == 200 and "typed on the page" in chart.text
    assert "'unsafe-inline'" not in chart.headers["content-security-policy"].split("style-src")[0]


PREGNANCY = "Diagnoser doesn't judge blood pressure in pregnancy. Ask your doctor or midwife about this reading."


def _issue(fx, title, onset=None, profile="pa", closed=False):
    ev = events.new("issue_reported", issue_id="is-00000001", issue=title, onset=onset)
    events.append(fx.data_root, profile, "desktop", ev)
    if closed:
        events.append(fx.data_root, profile, "desktop", events.new("issue_closed", issue_id="is-00000001"))


def _said_after(fx, form=BP):
    c = _client(fx)
    r = _post(c, form)
    assert r.status_code == 303
    page = _text(c.get(r.headers["location"]).text)
    assert "Reading saved" in page
    return PREGNANCY in page


@pytest.mark.parametrize("numbers", [{}, {"systolic": "165", "diastolic": "112"}, {"systolic": "92", "diastolic": "55"}])
def test_in_pregnancy_the_owners_sentence_follows_every_blood_pressure_whatever_the_numbers(fx, numbers):
    _issue(fx, "Pregnancy", "2024-02")
    assert home_readings.IN_PREGNANCY == PREGNANCY and _said_after(fx, BP | numbers)


def test_the_pregnancy_sentence_belongs_to_that_reading_and_person(fx):
    _issue(fx, "Pregnant, 26 weeks", profile="pb")
    assert not _said_after(fx)
    _issue(fx, "Pregnant, 26 weeks")
    assert not _said_after(fx, WEIGHT)
    assert PREGNANCY not in _text(_client(fx).get("/trends?profile=pa").text)


@pytest.mark.parametrize("title, onset, closed, said", [
    ("Second pregnancy", None, False, True), ("Nausea in pregnancy", "2024", False, True), ("PREGNANCY", "2024-05-02", False, True),
    ("Nausea in pregnancy", "2024-05-03", False, True), ("Pregnancy", None, True, False),
    *((t, None, False, True) for t in (
        "Pregnant after IVF", "Pregnant again after miscarriage", "Pregnant, planned c-section", "Second pregnancy, previous c-section", "Pregnancy, last trimester",
        "Pregnancy (last period 1 May)", "Pregnant, not sleeping", "Pregnancy with a history of high blood pressure", "High blood pressure since getting pregnant",
        "Pregnant after a lost pregnancy", "Positive pregnancy test", "Pregnancy test positive",
        "High blood pressure before pregnancy", "Diabetes since before my pregnancy",
        "Pregnancy test negative last month, positive now", "Planning pregnancy leave", "No pregnancy diabetes", "Pregnancy loss of appetite",
        "Pregnancy ended up on bed rest", "Back pain since pregnancy", "Heartburn since pregnancy began", "Vomiting after pregnancy began", "Heartburn since second pregnancy", "Rash since early pregnancy",
        "Pregnancy test confirmed", "Pregnancy test: yes", "Confirmed by pregnancy test", "No pregnancy complications so far", "Happy to be pregnant",
        "Hard to be pregnant with asthma", "Planning pregnancy care", "Last pregnancy, due May", "Anemia since becoming pregnant", "Tired after my second pregnancy")),
    *((t, None, False, False) for t in (
        "Not pregnant", "Not yet pregnant", "Wants to get pregnant", "Trouble getting pregnant", "Planning a pregnancy", "Pregnancy test negative", "Pregnancy loss",
        "Terminated pregnancy", "Miscarriage of pregnancy", "Wife pregnant", "Not currently pregnant",
        "Never been pregnant", "Not a pregnancy", "No pregnancy", "Trying for a second pregnancy", "Hoping for another pregnancy", "Birth control to prevent pregnancy",
        "Was pregnant in 2019", "Pregnancy, ended in miscarriage", "Back pain since my last pregnancy", "Can\u2019t get pregnant", "No longer pregnant")),
    ("Trying to get pregnant", None, False, False), ("Hoping to be pregnant", None, False, False), ("History of ectopic pregnancy", None, False, False),
    ("Lost pregnancy", None, False, False), ("Isn\u2019t pregnant", None, False, False), ("High blood pressure", None, False, False),
])
def test_only_an_active_issue_that_says_the_person_is_pregnant_brings_the_sentence(fx, title, onset, closed, said):
    _issue(fx, title, onset, closed=closed)
    assert _said_after(fx) is said


def test_issues_that_cannot_be_read_still_leave_the_reading_saved(fx, monkeypatch):
    def fail(*a, **k):
        raise OSError("synthetic")

    monkeypatch.setattr(issues, "load", fail)
    assert not _said_after(fx)


def test_a_typed_reading_needs_no_rebuild_and_no_cache(fx, monkeypatch):
    monkeypatch.setattr("diagnoser.serve.trends_page._auto_rebuild", lambda *a: None)
    c = _client(fx)
    assert not fx.ctx.cache_db.exists() and "Add a home reading" in _section(c)
    assert _post(c, WEIGHT).status_code == 303
    text = _text(_section(c))
    assert "77.66 kg (171.2 lb)" in text and "2 May 2024 07:30 Weight 171.2 lb" in text
    assert c.get(at("/trends/pa/vital/weight-home.html")).status_code == 200 and not fx.ctx.cache_db.exists()
    assert "171.2" not in c.get("/trends?profile=pb").text and c.get(at("/trends/pb/vital/weight-home.html")).status_code == 404


@pytest.mark.parametrize("form, words", [
    (BP | {"systolic": ""}, "type the systolic number"), (BP | {"diastolic": " "}, "type the diastolic number"), (BP | {"systolic": "abc"}, "isn't a plain whole number"),
    (BP | {"systolic": "128.5"}, "isn't a plain whole number"), (BP | {"systolic": "82", "diastolic": "128"}, "must be above"),
    (BP | {"systolic": "82"}, "must be above"), (BP | {"diastolic": "0"}, "can't be zero"), (BP | {"date": "2024-02-30"}, "isn't a real date"),
    (BP | {"date": ""}, "pick the date"), (BP | {"time": ""}, "give the time"), (BP | {"time": "25:10"}, "isn't a real time"),
    (BP | {"date": "2999-01-01"}, "1 Jan 2999 at 07:30 hasn't come yet"), (BP | {"date": "0204-05-02"}, "check the year"), (BP | {"site": "Tail"}, "pick the arm"),
    (WEIGHT | {"value": ""}, "type the weight"), (WEIGHT | {"value": "81,5"}, "isn't a plain number"), (WEIGHT | {"value": "-81"}, "isn't a plain number"),
    (WEIGHT | {"value": "nan"}, "isn't a plain number"), (WEIGHT | {"value": "\u0668\u0661"}, "isn't a plain number"), (WEIGHT | {"unit": ""}, "pick the unit"),
    (WEIGHT | {"unit": "stone"}, "pick the unit"), (WEIGHT | {"sign": "oxygen", "value": "101", "unit": "%"}, "can't be over 100"),
    (WEIGHT | {"sign": "bmi"}, "pick what you measured"), (WEIGHT | {"sign": "zindle"}, "pick what you measured"),
    (WEIGHT | {"device": f"{OWNER} scale"}, "an identifier is in the device"), (WEIGHT | {"device": "x" * 81}, "longer than 80"),
    (WEIGHT | {"action": "zindle"}, "unknown action"),
])
def test_what_cannot_be_a_reading_is_refused_and_nothing_is_saved(fx, form, words):
    r = _post(_client(fx), form)
    assert r.status_code == 422 and words in _text(r.text) and _logged(fx) == []


def test_a_reading_later_today_is_refused_and_this_minutes_is_not(fx):
    now = datetime(2024, 5, 2, 7, 30, 40, tzinfo=dates.LOCAL_ZONE)
    assert home_readings.reading_event(fx.data_root, BP, now)["taken_at"] == "2024-05-02T07:30"
    with pytest.raises(UserError) as refused:
        home_readings.reading_event(fx.data_root, BP | {"time": "07:31"}, now)
    assert "2 May 2024 at 07:31 hasn't come yet. This computer's clock says 07:30 on 2 May 2024." in str(refused.value)


@pytest.mark.parametrize("zone", [ZoneInfo("America/New_York"), None])
def test_a_reading_from_before_the_clocks_go_back_is_not_in_the_future(fx, monkeypatch, zone):
    monkeypatch.setattr(dates, "LOCAL_ZONE", zone)
    if zone is None:  # the machine's own zone, whatever it is: a far year is still refused, not a crash
        with pytest.raises(UserError, match="hasn't come yet"):
            home_readings.reading_event(fx.data_root, BP | {"date": "9999-12-31"})
        return
    form = BP | {"date": "2024-11-03", "time": "01:50"}
    after = datetime(2024, 11, 3, 6, 10, tzinfo=timezone.utc)  # 01:10 for the second time; 01:50 was 20 minutes ago
    assert home_readings.reading_event(fx.data_root, form, after)["taken_at"] == "2024-11-03T01:50"
    for refused, now in ((form, after - timedelta(hours=1)), (form | {"time": "02:00"}, after)):  # 01:10 the first time; 02:00 comes once
        with pytest.raises(UserError, match="hasn't come yet"):
            home_readings.reading_event(fx.data_root, refused, now)


def test_a_refused_form_keeps_what_was_typed(fx):
    html = _post(_client(fx), BP | {"time": "", "device": 'Cuff "><script>alert(1)</script>'}).text
    assert 'value="128"' in html and 'value="2024-05-02"' in html and "<script>alert(1)" not in html


@pytest.mark.parametrize("form", [
    BP | {"systolic": "260", "diastolic": "30"}, WEIGHT | {"value": "1200"}, WEIGHT | {"sign": "temperature", "value": "112", "unit": "\u00b0F"},
    WEIGHT | {"sign": "oxygen", "value": "41", "unit": "%"},
])
def test_an_unusual_value_is_saved_without_a_word(fx, form):
    c = _client(fx)
    r = _post(c, form)
    assert r.status_code == 303
    text = _text(c.get(r.headers["location"]).text).casefold()
    for word in ("unusual", "abnormal", "too high", "too low", "elevated", "hypert", "are you sure"):
        assert word not in text


def test_a_double_submit_saves_one_and_says_so(fx):
    c = _client(fx)
    assert _post(c, BP).status_code == 303
    again = _post(c, BP | {"site": "Left arm"})  # the same reading with a detail added is asked about too
    assert again.status_code == 422 and "already on your list" in again.text and 'name="again" value="1"' in again.text and len(_logged(fx)) == 1
    assert _post(c, BP | {"again": "1"}).status_code == 303 and len(_logged(fx)) == 2  # the owner says it is another one
    assert _post(c, BP | {"again": "1"}).status_code == 422 and len(_logged(fx)) == 2  # and pressing that twice saves one
    assert _post(c, BP, profile="pb").status_code == 303


def test_a_reading_can_be_removed_and_brought_back(fx):
    c = _client(fx)
    _post(c, BP)
    reading_id, = home_readings.load(fx.data_root, "pa").readings
    assert _post(c, {"action": "remove", "reading_id": reading_id}, profile="pb").status_code == 422
    r = _post(c, {"action": "remove", "reading_id": reading_id, "sign": "blood-pressure"})
    page = c.get(r.headers["location"]).text
    assert "Reading removed" in page and "Bring it back" in page and 'id="typed-readings"' not in _section(c) and _model(fx)["charts"] == []
    assert c.get(at("/trends/pa/vital/blood-pressure-home.html")).status_code == 404
    assert _post(c, {"action": "remove", "reading_id": reading_id}).status_code == 422
    assert _post(c, {"action": "restore", "reading_id": reading_id}).status_code == 303 and "128/82" in _section(c)
    assert [ev["kind"] for ev in _logged(fx)] == list(home_readings.KINDS)  # the files keep every step


def test_a_removed_reading_can_be_brought_back_later(fx):
    c = _client(fx)
    _post(c, BP)
    assert "Removed readings" not in _section(c)
    reading_id, = home_readings.load(fx.data_root, "pa").readings
    _post(c, {"action": "remove", "reading_id": reading_id})
    _post(c, WEIGHT)  # the banner is long gone
    html = _section(c)
    block = html[html.index('id="removed-readings"'):]
    assert block.startswith('id="removed-readings">') and "2 May 2024 07:30 Blood pressure 128/82 mmHg" in _text(block)  # closed
    assert f'name="reading_id" value="{reading_id}"' in block and "Removed readings" not in _section(c, "pb")
    assert _post(c, {"action": "restore", "reading_id": reading_id}).status_code == 303
    assert reading_id in home_readings.load(fx.data_root, "pa").readings and "Removed readings" not in _section(c)


def test_bringing_back_a_reading_typed_again_since_asks_first(fx):
    c = _client(fx)
    _post(c, BP)
    first, = home_readings.load(fx.data_root, "pa").readings
    _post(c, {"action": "remove", "reading_id": first})
    _post(c, BP)
    restore = {"action": "restore", "reading_id": first, "sign": "blood-pressure"}
    r = _post(c, restore)
    log = home_readings.load(fx.data_root, "pa")
    assert r.status_code == 422 and "already on your list" in r.text and len(log.readings) == 1 and list(log.removed) == [first]
    assert "Bring it back too" in r.text and 'id="removed-readings" open' in r.text and "Save it again" not in r.text
    assert re.search(r'name="again" value="1"', r.text)
    assert _post(c, restore | {"again": "1"}).status_code == 303 and len(home_readings.load(fx.data_root, "pa").readings) == 2


def test_the_form_has_the_pages_protections(fx):
    c = _client(fx)
    assert _post(c, BP, headers={}).status_code == 403 and _post(c, BP, headers={"Origin": "http://evil.example"}).status_code == 403
    r = _post(c, BP, profile="zz")
    assert r.status_code == 303 and r.headers["location"] == "/trends" and _logged(fx) == [] and _logged(fx, "zz") == []
    assert "script-src" not in c.get("/trends?profile=pa").headers["content-security-policy"]


def test_each_sign_the_form_offers_can_be_saved(fx):
    c = _client(fx)
    for sign in home_readings.FORM_SIGNS:
        html = c.get(at(f"/trends?profile=pa&reading={sign.key}")).text
        assert f'name="sign" value="{sign.key}"' in html and all(u in unescape(html) for u in sign.typed_units)
        form = {"action": "save", "sign": sign.key, "date": "2024-05-02", "time": "07:30", "value": "60", "systolic": "120", "diastolic": "80",
                "unit": sign.typed_units[-1]}
        assert _post(c, form).status_code == 303
    got = _model(fx)
    assert [ch.sign for ch in got["charts"] if ch.setting == "home"] == list(home_readings.FORM_SIGNS) and got["left_out"] == []
    assert 'name="sign" value="blood-pressure"' in c.get("/trends?profile=pa&reading=%3Cscript%3E").text


# ---- agents ------------------------------------------------------------------------------------------------------


def _query(fx, run, sql):
    code, out, err = run(fx.ctx, "query", sql)
    assert code == 0, err
    return out


def _bundle(fx):
    return evidence.context(fx.ctx.cache_db, fx.data_root, ISSUE, today=TODAY)


@pytest.fixture
def agents(fx):
    scenario(fx)
    confirm_settings(fx)
    return fx


def test_agents_read_typed_readings_marked_as_typed(agents, run):
    fx, c = agents, _client(agents)
    _save(fx, A, _row("Pulse", "61", setting="home"))
    assert _post(c, BP | {"site": "Left arm", "position": "Seated", "device": "Quuxcuff HEM-7156T"}).status_code == 303
    assert _post(c, WEIGHT).status_code == 303
    rebuild(fx)
    out = _query(fx, run, "SELECT name, value_num, unit_raw, measured_at, site, position, device, typed_by FROM home_readings ORDER BY id")
    assert "Blood pressure, systolic\t128.0\tmmHg\t2024-05-02T07:30\tLeft arm\tSeated\tQuuxcuff HEM-7156T\towner" in out and "171.2" in out
    b = _bundle(fx)
    got = b["home_readings"]
    assert [(r["name"], r["value_raw"], r["typed_by"]) for r in got["listed"]] == [
        ("Blood pressure, systolic", "128", "owner"), ("Blood pressure, diastolic", "82", "owner"), ("Weight", "171.2", "owner")]
    assert (got["not_listed"], got["unread"], got["note"]) == ([], 0, evidence.HOME_READINGS_NOTE)
    assert ["61"] == [r["value_raw"] for r in b["measurements"]["listed"] if r["doc_id"] == A]  # a document's stays with the documents'


def test_a_typed_reading_is_cited_as_the_owners_with_its_day(agents):
    _post(_client(agents), WEIGHT)  # the save refreshes the cache by itself
    refs = evidence.refs(_bundle(agents))
    ref, = [k for k in refs if k.startswith("home_readings/")]
    for kind in ("symptom", "owner_statement"):
        got, row = differential_record.resolve({"direction": "for", "kind": kind, "ref": ref, "note": "Synthetic."}, "x", refs, None, 1, {})
        assert (got["ref_table"], got["doc_id"]) == ("home_readings", None)
    assert differential_record.evidence_date("home_readings", row) == "2024-05-02"
    assert possibilities._cited(ref, refs) == "171.2, lb, Weight, 2024-05-02T07:30, a home reading you typed"


@pytest.mark.parametrize("device, seen", [
    ("HEM-7156T", "HEM-7156T"), ("Quuxcuff BP652N, large cuff", "Quuxcuff BP652N, large cuff"), ("Quuxcuff 3 Series 10", "Quuxcuff 3 Series 10"),
    ("Quuxcuff SN 4417", "Quuxcuff [redacted]"), ("Quuxcuff serial no. AB12", "Quuxcuff [redacted]"), ("Quuxcuff S/N: 20A-77", "Quuxcuff [redacted]"),
    ("Quuxcuff A4:C1:38:0B:FF:EE", "Quuxcuff [redacted]"), ("Quuxcuff 20231100417LF", "Quuxcuff [redacted]"), ("Quuxcuff 1234 5678 90", "Quuxcuff [redacted]"),
    *((f"Quuxcuff {number}", "Quuxcuff [redacted]") for number in (
        "SN12345", "S/N20A77", "SN_4417", "SNAB1234", "S.N. 4417", "serial number is 12345", "SN: AB 1234", "SN 12 345", "serial-4417",
        "#12345", "No. 12345", "SN, 4417", "SerialNo 4417", "SerialNumber4417", "A4C1380BFFEE", "A4C1.380B.FFEE")),
    ("Quuxcuff serial number (4417)", "Quuxcuff [redacted])"),
    ("Quuxcuff model id BP7450", "Quuxcuff model id BP7450"), ("Quuxcuff #2, snug 22-32 cm", "Quuxcuff #2, snug 22-32 cm"),
    (f"{OWNER} cuff", "[redacted] cuff"),
])
def test_names_and_device_ids_are_masked(device, seen):
    assert home_readings.agent_device(Scrubber([OWNER]), device) == seen


def test_every_view_scrubs_the_device_text(agents, run):
    # Written as another version might: the form refuses a listed name.
    for n, device in enumerate((f"cuff of {OWNER}", "Quuxcuff SN 98127364")):
        events.append(agents.data_root, "pa", "laptop", events.new(
            home_readings.LOGGED, f"2024-05-02T12:00:0{n}Z", sign="weight", values=["70"], unit="kg", taken_at="2024-05-02T07:30", device=device))
    rebuild(agents)
    for out in (_query(agents, run, "SELECT * FROM home_readings"), evidence.dump(_bundle(agents))):
        assert "cuff of [redacted]" in out and "Quuxcuff [redacted]" in out and OWNER not in out and "98127364" not in out
    assert _query(agents, run, "SELECT count(*) FROM home_readings WHERE device LIKE '%98127364%'").split()[-1] == "0"


def test_a_removed_reading_and_the_events_stay_out(agents, run):
    fx, c = agents, _client(agents)
    assert _post(c, WEIGHT | {"value": "173.4", "device": "Quuxscale"}).status_code == 303
    assert _post(c, {"action": "remove", "reading_id": next(iter(home_readings.load(fx.data_root, "pa").readings))}).status_code == 303
    rebuild(fx)
    conn = sqlite3.connect(fx.ctx.cache_db)
    total, vital = conn.execute("SELECT count(*), sum(kind LIKE 'vital%') FROM events").fetchone()
    conn.close()
    assert vital == 2 and _query(fx, run, "SELECT count(*) FROM events").split()[-1] == str(total - 2)
    outs = [_query(fx, run, "SELECT * FROM events"), _query(fx, run, "SELECT * FROM home_readings"), evidence.dump(_bundle(fx))]
    assert not any(word in out for out in outs for word in ("173.4", "Quuxscale", "vital_logged", "vital_removed"))


def test_context_waits_for_a_reading_typed_since_and_the_brief_does_not(agents):
    rebuild(agents)
    _bundle(agents)
    events.append(agents.data_root, "pa", "laptop", events.new(  # the page that saves one refreshes its own cache
        home_readings.LOGGED, "2024-05-02T12:00:00Z", sign="weight", values=["70"], unit="kg", taken_at="2024-05-02T07:30"))
    with pytest.raises(UserError, match="rebuild"):
        _bundle(agents)
    brief.current(agents.data_root, agents.ctx.cache_db, "pa", TODAY)
    rebuild(agents)
    assert len(_bundle(agents)["home_readings"]["listed"]) == 1


def test_the_oldest_readings_beyond_the_limit_are_counted_and_unread_ones_too(agents, run, monkeypatch):
    monkeypatch.setattr(evidence, "HOME_PER_SERIES", 2)
    ok = {"sign": "blood-pressure", "values": ["120", "80"], "unit": "mmHg"}
    for n in range(4):
        events.append(agents.data_root, "pa", "desktop", events.new(home_readings.LOGGED, f"2024-05-02T12:00:0{n}Z", **ok, taken_at=f"2024-05-0{n + 1}T07:30"))
    events.append(agents.data_root, "pa", "desktop", events.new(home_readings.LOGGED, "2024-05-02T13:00:00Z", **ok | {"sign": "grip"}, taken_at="2024-05-01T07:30"))
    events.append(agents.data_root, "pb", "desktop", events.new(home_readings.LOGGED, "2024-05-02T13:00:00Z", **ok, taken_at="2024-05-09T07:30"))
    rebuild(agents)
    got = _bundle(agents)["home_readings"]
    assert [(r["name"][16:], r["measured_at"][:10]) for r in got["listed"]] == [
        ("systolic", "2024-05-04"), ("diastolic", "2024-05-04"), ("systolic", "2024-05-03"), ("diastolic", "2024-05-03")]
    assert got["not_listed"] == [{"name": "Blood pressure, diastolic", "rows": 2}, {"name": "Blood pressure, systolic", "rows": 2}] and got["unread"] == 1
    assert _query(agents, run, "SELECT count(*) FROM home_readings").split()[-1] == "10"  # both people's, every one


def test_no_gap_in_the_events_says_a_reading_was_typed(fx, run):
    confirm_settings(fx)
    own = [("pa", "desktop", 1), ("pa", "desktop", 3), ("pb", "desktop", 6), ("pa", "laptop", 8), ("pa", "desktop", 9)]
    typed = [("pa", "desktop", 2), ("pa", "desktop", 4), ("pa", "laptop", 5), ("pb", "desktop", 7)]
    for profile, machine, n in sorted(own + typed, key=lambda e: e[2]):
        kind = home_readings.LOGGED if (profile, machine, n) in typed else "zz_other"
        events.append(fx.data_root, profile, machine, events.new(kind, f"2031-05-02T12:00:0{n}Z"))
    run_rebuild(fx.ctx, fx.cfg)

    def rows(sql):
        code, out, err = run(fx.ctx, "query", sql)
        assert code == 0, err
        return [line.split("\t") for line in out.splitlines()]

    ids = [int(r[0]) for r in rows("SELECT id FROM events ORDER BY id") if r[0].isdigit()]
    assert len(ids) >= len(own) and ids == list(range(1, len(ids) + 1))
    assert [int(r[0]) for r in rows("SELECT rowid FROM events ORDER BY rowid") if r[0].isdigit()] == ids
    seen = [r for r in rows("SELECT p.token, machine, day, seq, ts FROM events JOIN profiles p USING (profile_id) WHERE kind = 'zz_other' ORDER BY id") if r[-1].startswith("2031")]
    assert [r[-1][-3:-1] for r in seen] == ["01", "03", "06", "08", "09"]  # in the order they were
    files = {}
    for token, machine, day, seq, _ts in rows("SELECT p.token, machine, day, seq, ts FROM events JOIN profiles p USING (profile_id) ORDER BY seq"):
        if seq.isdigit():
            files.setdefault((token, machine, day), []).append(int(seq))
    assert files and all(seqs == list(range(1, len(seqs) + 1)) for seqs in files.values())


def test_an_event_without_a_kind_is_still_copied(fx, run):
    confirm_settings(fx)
    events.append(fx.data_root, "pa", "desktop", {"id": "ev-00000000000000ab", "ts": "2024-05-02T00:00:00Z"})
    run_rebuild(fx.ctx, fx.cfg)
    code, out, _ = run(fx.ctx, "query", "SELECT count(*) FROM events WHERE event_id = 'ev-00000000000000ab'")
    assert code == 0 and out.split()[-1] == "1"


def test_doc_reads_nothing_of_a_typed_reading(fx):
    _save(fx, A, _row())
    _post(_client(fx), WEIGHT)
    run_rebuild(fx.ctx, fx.cfg)
    assert len(query.document(fx.ctx.cache_db, A, Scrubber([]))["measurements"]) == 1


# ---- other versions, other machines, search ----------------------------------------------------------------------


def test_readings_of_another_machine_are_read_and_one_not_understood_is_counted(fx):
    ok = {"sign": "weight", "values": ["70"], "unit": "kg", "taken_at": "2024-05-02T07:30"}
    for n, (machine, ev) in enumerate([("laptop", ok), ("laptop", ok | {"sign": "grip"}), ("laptop", ok | {"taken_at": "yesterday"}),
                                       ("laptop", ok | {"values": "70"}), ("desktop", ok | {"values": ["71"]})]):
        events.append(fx.data_root, "pa", machine, events.new(home_readings.LOGGED, f"2024-05-02T12:00:0{n}Z", **ev))
    log = home_readings.load(fx.data_root, "pa")
    assert [r.value for r in log.readings.values()] == ["70 kg", "71 kg"] and log.unread == 3
    first = next(iter(log.readings))
    for machine in ("laptop", "desktop"):  # both removed it before their files synced
        events.append(fx.data_root, "pa", machine, events.new(home_readings.REMOVED, "2024-05-02T13:00:00Z", reading_id=first))
    log = home_readings.load(fx.data_root, "pa")
    assert [r.value for r in log.readings.values()] == ["71 kg"] and log.unread == 3
    run_rebuild(fx.ctx, fx.cfg)
    assert "3 typed readings can't be read by this version" in _text(_section(_client(fx)))


def test_a_line_that_cannot_be_read_is_said(fx):
    path = events.append(fx.data_root, "pa", "laptop", events.new(
        home_readings.LOGGED, "2024-05-02T12:00:00Z", sign="weight", values=["70"], unit="kg", taken_at="2024-05-02T07:30"))
    path.write_bytes(path.read_bytes() + b'{"id": "ev-1')
    text = _text(_section(_client(fx)))
    assert "Some readings you typed may be missing here" in text and "70 kg" in text


@pytest.mark.parametrize("module, name", [(events, "problem"), (home_readings, "load")])
def test_event_files_that_cannot_be_checked_leave_the_documents_charts(charts, fx, monkeypatch, module, name):
    charts([_row(setting="clinic")])

    def fail(*a, **k):
        raise OSError("C:/secret/path")

    monkeypatch.setattr(module, name, fail)
    text = _text(_section(_client(fx)))
    assert "the event files couldn't be checked" in text and "64 per minute" in text and "secret" not in text


def test_a_cache_from_before_the_columns_or_the_table_still_opens(fx):
    write_demo_visit(fx)
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    cols = ", ".join(r[1] for r in conn.execute("PRAGMA table_info(measurements)") if r[1] not in ("setting", "position"))
    with conn:
        for sql in (f"CREATE TABLE m2 AS SELECT {cols} FROM measurements", "DROP TABLE measurements", "ALTER TABLE m2 RENAME TO measurements"):
            conn.execute(sql)
    assert {c.setting for c in _model(fx)["charts"]} == {None}
    assert _client(fx).get(at("/trends/pa/vital/pulse-unstated.html")).status_code == 200
    with conn:
        conn.execute("DROP TABLE measurements")
    conn.close()
    assert _model(fx) == {"charts": [], "left_out": []}


def test_the_page_lists_the_demo_visit_and_says_nothing_about_the_values(fx):
    write_demo_visit(fx)
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    html = _section(c)
    text = _text(html)
    for words in ("at a clinic Left arm, seated", "at home Synthetic arm cuff", "124/79 mmHg", "118/74 mmHg"):
        assert words in text
    for word in ("normal", "too high", "too low", "hypert", "goal", "target", "healthy"):
        assert word not in text.casefold()
    hrefs = set(re.findall(r'href="(/trends/pa/vital/[^"]+)"', html))
    assert len(hrefs) == 3 and all(c.get(h).status_code == 200 for h in hrefs)


@pytest.mark.parametrize("path", ["/trends/pa/vital/nope.html", at("/trends/pa/vital/pulse-home.html"), at("/trends/zz/vital/pulse-home.html"), at("/trends/pa/vital/PULSE-home.html")])
def test_an_unknown_chart_is_not_found(fx, path):
    run_rebuild(fx.ctx, fx.cfg)
    assert _client(fx).get(path).status_code == 404


def test_search_finds_a_typed_reading_and_links_to_it(fx):
    c = _client(fx)
    _post(c, WEIGHT | {"device": "Quuxscale"})
    html = c.post("/search", data={"q": "quuxscale", "profile": "pa"}, headers=POST).text
    reading_id, = home_readings.load(fx.data_root, "pa").readings
    assert "171.2 lb" in _text(html) and f"/trends?profile=pa#{reading_id}" in html and f'id="{reading_id}"' in c.get("/trends?profile=pa").text
    assert "171.2 lb" not in c.post("/search", data={"q": "quuxscale", "profile": "pb"}, headers=POST).text


# ---- blood glucose -----------------------------------------------------------------------------------------------

GLUCOSE = {"action": "save", "sign": "glucose", "value": "96", "unit": "mg/dL", "date": "2024-05-02", "time": "07:30", "context": "Fasting"}


def test_a_blood_glucose_keeps_its_unit_and_context_and_each_context_is_a_line(fx):
    c = _client(fx)
    html = c.get(at("/trends?profile=pa&reading=glucose")).text
    assert all(f"<option>{w}</option>" in html for w in ("mg/dL", "mmol/L", "Fasting", "Before a meal", "After a meal", "Bedtime")) and 'name="site"' not in html
    assert _post(c, GLUCOSE).status_code == 303
    assert _post(c, GLUCOSE | {"value": "7.0", "unit": "mmol/L", "time": "13:00", "context": "After a meal"}).status_code == 303
    assert _post(c, GLUCOSE | {"value": "5.5", "unit": "mmol/L", "date": "2024-05-03", "context": ""}).status_code == 303
    first, *_ = _logged(fx)
    assert {k: v for k, v in first.items() if k not in ("id", "ts")} == {
        "kind": "vital_logged", "sign": "glucose", "values": ["96"], "unit": "mg/dL", "taken_at": "2024-05-02T07:30", "context": "Fasting"}
    chart, = _model(fx)["charts"]
    assert (chart.key, chart.title) == ("glucose-home", "Blood glucose \u00b7 at home")
    assert [(s.details, chart.latest(s)) for s in chart.series] == [
        ("After a meal", "126.1 mg/dL (7.0 mmol/L)"), ("Fasting", "96 mg/dL"), ("", "99.09 mg/dL (5.5 mmol/L)")]
    assert [t.name for t in vital_signs.figure(chart).data] == ["After a meal", "Fasting", vital_signs.NO_CONTEXT]
    section = _text(_section(c))
    assert "never joined with a lab's glucose" in section and "7.0 mmol/L After a meal" in section
    assert c.get(at("/trends/pa/vital/glucose-home.html")).status_code == 200


def test_the_glucose_factor_is_the_lab_tables():
    units = vital_signs.BY_KEY["glucose"].units
    assert {u: units[u][0] for u in units} == {u: normalize.factor("2345-7", u)[1] for u in units}


@pytest.mark.parametrize("form, words", [
    ({"unit": ""}, "pick the unit"), ({"context": "Quux"}, "pick the meal or bedtime"), ({"value": "0"}, "can't be zero"), ({"value": "HI"}, "isn't a plain number"),
])
def test_a_glucose_that_cannot_be_a_reading_is_refused(fx, form, words):
    r = _post(_client(fx), GLUCOSE | form)
    assert r.status_code == 422 and words in unescape(r.text) and _logged(fx) == []


def test_a_context_is_kept_only_for_the_sign_that_asks_it(fx):
    assert _post(_client(fx), WEIGHT | {"context": "Fasting"}).status_code == 303
    assert "context" not in _logged(fx)[0]


def test_events_from_before_the_context_still_replay_and_an_unknown_one_is_counted(fx):
    old = {"sign": "weight", "values": ["70"], "unit": "kg", "taken_at": "2024-05-02T07:30"}
    glucose = {"sign": "glucose", "values": ["96"], "unit": "mg/dL", "taken_at": "2024-05-02T07:30"}
    for n, (fields, context) in enumerate(((old, None), (glucose, None), (glucose, "Quux"), (old, "Fasting"), (glucose, ["Fasting"]))):
        events.append(fx.data_root, "pa", "laptop", events.new(home_readings.LOGGED, f"2024-05-02T12:00:0{n}Z", **fields, context=context))
    log = home_readings.load(fx.data_root, "pa")
    assert [(r.sign.key, r.context) for r in log.readings.values()] == [("weight", None), ("glucose", None)] and log.unread == 3


def test_a_documents_glucose_is_charted_only_when_it_was_taken_at_home(charts):
    got = charts([_row("Glucose", "101", "mg/dL", setting="home"), _row("Glucose", "102", "mg/dL", setting="clinic"), _row("Glucose", "103", "mg/dL")])
    assert [(c.key, c.readings(c.series[0])) for c in got["charts"]] == [("glucose-home", "1")]
    assert [(r["value_raw"], r["why"]) for r in got["left_out"]] == [("102", "not marked as taken at home"), ("103", "not marked as taken at home")]


def test_a_typed_glucose_changes_no_lab_result_range_or_fasting_mark(agents, run):
    fx, c = agents, _client(agents)
    lab = {"page": 1, "analyte_raw": "Glucose", "loinc": "2345-7", "value_raw": "95", "value_num": 95.0, "unit_raw": "mg/dL", "collected_at": "2024-05-02"}
    (fx.data_root / "verified" / "pa" / f"{B}.json").write_text(json.dumps({
        "doc_id": B, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2024-05-02", "pages": 1, "lab_results": [lab]}), encoding="utf-8")
    draft, = [d for d in range_drafts.DRAFTS if d.loinc == "2345-7"]
    set_ranges.accept(fx.data_root, "pa", "desktop", range_drafts.accepted(draft))

    def judged():
        rebuild(fx)
        conn = sqlite3.connect(fx.ctx.cache_db)
        try:
            return [conn.execute(sql).fetchall() for sql in ("SELECT * FROM lab_results ORDER BY id", "SELECT * FROM set_range_verdicts ORDER BY 1, 2")], \
                [tuple(p) for p in trends.series(trends.open_cache(fx.ctx.cache_db), "pa", "2345-7")]
        finally:
            conn.close()

    before = judged()
    assert len(before[1]) == 1 and before[0][1]
    assert _post(c, GLUCOSE).status_code == 303
    assert judged() == before
    out = _query(fx, run, "SELECT name, value_num, unit_raw, typed_by FROM home_readings")
    assert "Blood glucose, fasting\t96.0\tmg/dL\towner" in out
    b = _bundle(fx)
    row, = b["home_readings"]["listed"]
    assert (row["name"], row["value_raw"], row["typed_by"]) == ("Blood glucose, fasting", "96", "owner") and "never a lab result" in b["home_readings"]["note"]


def test_search_finds_a_typed_glucose_by_its_context(fx):
    c = _client(fx)
    _post(c, GLUCOSE | {"context": "Bedtime"})
    assert "96 mg/dL" in _text(c.post("/search", data={"q": "bedtime", "profile": "pa"}, headers=POST).text)


# ---- a typed reading that a document holds too ------------------------------------------------------------------

AT = "2024-05-02T07:30"


def _both(fx, form, *rows):
    """The charts after `form` is typed on the page and a document holds `rows`."""
    _save(fx, A, *rows)
    run_rebuild(fx.ctx, fx.cfg)
    assert _post(_client(fx), form).status_code == 303
    return {ch.key: ch for ch in _model(fx)["charts"]}


def _points(chart):
    return [(s.details, [len(ps) for ps in s.points]) for s in chart.series]


def test_a_typed_reading_a_document_holds_is_one_point_naming_both(fx):
    chart = _both(fx, BP | {"site": "Left arm"}, *_bp("128/82", day=f"{AT}:00-05:00", setting="home"))["blood-pressure-home"]
    assert _points(chart) == [("Left arm", [1, 1])]
    assert chart.latest(chart.series[0]) == "128/82 mmHg"
    hover = [t for trace in vital_signs.figure(chart).data for t in trace.text]
    assert len(hover) == 2 and all(A in t and "also typed on the page as" in t for t in hover)
    assert len(_logged(fx)) == 1 and "128" in _section(_client(fx))  # still stored and listed


def test_the_same_value_in_another_unit_is_one_point(fx):
    form = WEIGHT | {"sign": "temperature", "value": "98.6", "unit": "°F"}
    chart = _both(fx, form, _row("Temperature", "37", "C", f"{AT}:00-05:00", setting="home"))["temperature-home"]
    assert _points(chart) == [("", [1])] and chart.series[0].points[0][0].note == "also typed on the page as 98.6 °F"


@pytest.mark.parametrize("value, day, more", [
    (("129/82"), f"{AT}:00-05:00", {"setting": "home"}),  # one half differs: both readings stay whole
    ("128/82", "2024-05-02T07:31:00-05:00", {"setting": "home"}),
    ("128/82", "2024-05-02", {"setting": "home"}),  # a day alone could mean any reading of it
    ("128/82", f"{AT}:00-05:00", {"setting": "home", "site": "Right arm"}),
])
def test_a_reading_that_may_be_another_is_kept(fx, value, day, more):
    chart = _both(fx, BP | {"site": "Left arm"}, *_bp(value, day=day, **more))["blood-pressure-home"]
    assert [sum(n) for n in zip(*(c for _d, c in _points(chart)), strict=False)] == [2, 2]


def test_a_clinic_reading_is_never_joined_to_a_typed_one(fx):
    charts = _both(fx, BP, *_bp("128/82", day=f"{AT}:00-05:00", setting="clinic"))
    assert _points(charts["blood-pressure-home"]) == _points(charts["blood-pressure-clinic"]) == [("", [1, 1])]


def test_one_typed_reading_takes_one_of_a_documents_two(fx):
    row = _row(day=f"{AT}:00-05:00", setting="home")
    chart = _both(fx, WEIGHT | {"sign": "pulse", "value": "64", "unit": "per minute"}, row, row)["pulse-home"]
    assert _points(chart) == [("", [2])]


def test_a_joined_reading_is_no_longer_unchecked_and_another_still_is(fx):
    _save(fx, A, _row(day=f"{AT}:00-05:00", setting="home"), _row(value="70", day="2024-05-02T08:00:00-05:00", setting="home"))
    path = fx.data_root / "verified" / "pa" / f"{A}.json"
    doc = json.loads(path.read_text(encoding="utf-8")) | {"not_checked": {"measurements": [0, 1]}}
    path.write_text(json.dumps(doc), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    assert all(p.mark for p in _model(fx)["charts"][0].series[0].points[0])
    assert _post(_client(fx), WEIGHT | {"sign": "pulse", "value": "64", "unit": "per minute"}).status_code == 303
    chart, = _model(fx)["charts"]
    assert [(p.value, bool(p.mark), bool(p.note)) for p in chart.series[0].points[0]] == [(64, False, True), (70, True, False)]


@pytest.mark.parametrize("typed, stated, line, note", [
    ({}, {"site": "Left arm"}, "Left arm", "also typed on the page as 128 mmHg"),
    ({"position": "Seated"}, {"site": "Left arm"}, "Seated", "also typed on the page as 128 mmHg; also stated: left arm"),
    ({"site": "Left arm"}, {"site": "Left arm", "position": "Seated"}, "Left arm, Seated", "also typed on the page as 128 mmHg"),
])
def test_a_joined_reading_keeps_what_either_states(fx, typed, stated, line, note):
    chart = _both(fx, BP | typed, *_bp("128/82", day=f"{AT}:00-05:00", setting="home", **stated))["blood-pressure-home"]
    assert _points(chart) == [(line, [1, 1])] and chart.series[0].points[0][0].note == note


def test_a_bounded_value_is_never_joined(fx):
    chart = _both(fx, WEIGHT | {"sign": "pulse", "value": "64", "unit": "per minute"},
                  _row(day=f"{AT}:00-05:00", setting="home", comparator=">"))["pulse-home"]
    assert _points(chart) == [("", [2])]


def test_the_document_line_closest_to_the_typed_one_is_joined(fx):
    rows = [_row(day=f"{AT}:00-05:00", setting="home", **more) for more in ({"site": "Left arm"}, {})]
    chart = _both(fx, WEIGHT | {"sign": "pulse", "value": "64", "unit": "per minute"}, *rows)["pulse-home"]
    assert [(s.details, [p.note != "" for p in s.points[0]]) for s in chart.series] == [("Left arm", [False]), ("", [True])]
