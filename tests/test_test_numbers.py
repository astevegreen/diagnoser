"""The numbers of heart, lung, sleep, nerve, hearing and eye tests: what shares a chart, what is drawn, and what a stored one settles."""

import pytest
from conftest import confirm_settings
from test_measurements import _client, _row, _save, _text

from diagnoser import followups, measurements, missing_records, test_numbers, trends
from diagnoser.fixtures import write_demo_tests
from diagnoser.rebuild import run_rebuild

ONE, TWO, THREE = "d0000000000000a1", "d0000000000000a2", "d0000000000000a3"


def _num(name="FEV1", value="3.10", unit="L", day="2024-04-22", kind="lung_test", **more):
    return _row(name, value, unit, day, kind=kind, **({"site": None, "method": "Synthetic spirometer"} | more))


def _model(fx, *docs):
    for doc_id, rows in zip((ONE, TWO, THREE), docs, strict=False):
        _save(fx, doc_id, doc_type="other", measurements=rows)
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        got = test_numbers.test_numbers(conn, "pa")
    finally:
        conn.close()
    return [c for _k, _label, charts in got["groups"] for c in charts], got["left_out"]


@pytest.mark.parametrize("a, b, together", [
    ({}, {"name": "Forced expiratory volume in 1 second"}, True),
    ({}, {"name": "FEV1 (L)", "unit": "L"}, False),  # a name the short table doesn't know stays apart
    ({"section": "pre-bronchodilator"}, {"section": "Pre bronchodilator"}, True),
    ({"section": "pre-bronchodilator"}, {"section": "post-bronchodilator"}, False),
    ({}, {"unit": "%", "section": "% predicted"}, False),
    ({"unit": "%", "section": "% predicted"}, {"name": "FEV1 % predicted", "unit": None}, True),
    ({"kind": "heart_test", "name": "LVEF", "unit": "%"}, {"kind": "heart_test", "name": "Ejection Fraction (%)", "unit": None}, True),
    ({"kind": "heart_test", "name": "LVEF", "unit": "%"}, {"kind": "heart_test", "name": "RVEF", "unit": "%"}, False),
    ({"kind": "heart_test", "name": "QTc (Bazett)", "unit": "ms"}, {"kind": "heart_test", "name": "QTc (Fridericia)", "unit": "ms"}, False),
    ({"kind": "heart_test", "name": "QTc (Bazett)", "unit": "ms"}, {"kind": "heart_test", "name": "QTc", "unit": "ms"}, False),
    ({"kind": "heart_test", "name": "QRS", "unit": "ms"}, {"kind": "heart_test", "name": "QRS", "unit": "msec"}, True),
    ({"kind": "eye_test", "name": "IOP", "unit": "mmHg", "site": "OD"}, {"kind": "eye_test", "name": "Intraocular pressure", "unit": "mmHg", "site": "Right eye"}, True),
    ({"kind": "eye_test", "name": "IOP", "unit": "mmHg", "site": "OD"}, {"kind": "eye_test", "name": "IOP", "unit": "mmHg", "site": "OS"}, False),
    ({"kind": "hearing_test", "name": "1000 Hz", "unit": "dB HL", "site": "right"}, {"kind": "hearing_test", "name": "1 kHz", "unit": "dB HL", "site": "right ear"}, True),
    ({"unit": "L"}, {"unit": "mL"}, False),  # nothing is converted
    ({"kind": "heart_test", "name": "E", "unit": "cm/s"}, {"kind": "heart_test", "name": "e'", "unit": "cm/s"}, False),
    ({"kind": "heart_test", "name": "e\u2019", "unit": "cm/s"}, {"kind": "heart_test", "name": "e prime", "unit": "cm/s"}, True),
    ({"kind": "sleep_test", "name": "Time SpO2 <90%", "unit": "min"}, {"kind": "sleep_test", "name": "Time SpO2 >90%", "unit": "min"}, False),
    ({"kind": "sleep_test", "name": "Time SpO2 <90%", "unit": "min"}, {"kind": "sleep_test", "name": "Time SpO2 < 90 %", "unit": "min"}, True),
    ({"kind": "sleep_test", "name": "Time", "unit": "min", "section": "SpO2 <90"}, {"kind": "sleep_test", "name": "Time", "unit": "min", "section": "SpO2 >90"}, False),
    ({"kind": "eye_test", "name": "Lens -2", "unit": "dB"}, {"kind": "eye_test", "name": "Lens 2", "unit": "dB"}, False),
])
def test_only_one_measure_shares_a_chart(fx, a, b, together):
    charts, left_out = _model(fx, [_num(**a)], [_num(**(b | {"day": "2023-04-01", "value": "2.95"}))])
    assert not left_out and len(charts) == (1 if together else 2)


def test_methods_are_never_joined_and_none_printed_draws_no_line(fx):
    (chart,), _ = _model(fx, [_num(), _num(day="2023-04-01", method="Zindle spirometer"), _num(day="2022-04-01", method=None), _num(day="2021-04-01", method=None)])
    assert [m for m, _ in chart.series] == ["Synthetic spirometer", "Zindle spirometer", None] or [m for m, _ in chart.series][-1] is None
    modes = {t.name: t.mode for t in test_numbers.figure(chart).data}
    assert len(modes) == 3 and modes[test_numbers.NO_METHOD] == "markers"


def test_a_repeated_reading_is_one_point_and_two_values_of_a_day_draw_no_line(fx):
    (chart,), _ = _model(fx, [_num(), _num(day="2023-04-01", value="2.95")], [_num()])
    ((_, points),) = chart.series
    assert [(p.day, p.printed, p.also_in) for p in points] == [("2023-04-01", "2.95 L", []), ("2024-04-22", "3.10 L", [TWO])]
    (chart,), _ = _model(fx, [_num(), _num(value="3.30"), _num(day="2023-04-01")])
    assert [t.mode for t in test_numbers.figure(chart).data] == ["markers"]


def test_what_is_not_one_number_or_has_no_full_date_is_listed_with_the_reason(fx):
    charts, left_out = _model(fx, [
        _num("Ejection fraction", "55-60", "%", kind="heart_test"), _num("Visual acuity", "20/25", None, kind="eye_test"), _num("Rhythm", "sinus", None, kind="heart_test"),
        _num("PR interval", "156", "ms", None, kind="heart_test"), _num("Amplitude", "1,214", "uV", kind="nerve_test"), _num("Other thing", "4", kind="other")])
    assert not charts and [(r["name"], r["why"]) for r in left_out] == [
        ("Ejection fraction", "the value isn't one number"), ("Visual acuity", "the value isn't one number"), ("Rhythm", "the value isn't one number"),
        ("PR interval", "no full date"), ("Amplitude", "the value's comma can be read two ways")]


def test_the_page_lists_the_charts_and_each_opens(fx):
    write_demo_tests(fx)
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    c = _client(fx)
    page = c.get("/trends?profile=pa").text
    text = _text(page)
    assert "Test numbers" in text and "Lung test (4)" in text and "Hearing test (8)" in text and "55-60 %" in text
    assert text.index("500 Hz") < text.index("1000 Hz") < text.index("4000 Hz")
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        charts = [x for _k, _l, cs in test_numbers.test_numbers(conn, "pa")["groups"] for x in cs]
    finally:
        conn.close()
    assert len({x.key for x in charts}) == len(charts)
    for chart in charts:
        assert f"/trends/pa/test/{chart.key}.html" in page
    fev1 = next(x for x in charts if x.name == "FEV1" and x.section == "pre-bronchodilator")
    got = c.get(f"/trends/pa/test/{fev1.key}.html")
    assert got.status_code == 200 and "3.10 L" in got.text and "printed range" in got.text and "script-src" in got.headers["Content-Security-Policy"]
    for bad in (f"/trends/pb/test/{fev1.key}.html", "/trends/pa/test/0000000000000000.html", "/trends/pa/test/x.html"):
        assert c.get(bad).status_code == 404


@pytest.mark.parametrize("kind, name, method, study", [
    ("heart_test", "QTc", None, ("ecg", True)), ("heart_test", "LVEF", None, ("echo", False)), ("heart_test", "LVEF", "TTE", ("echo", True)), ("heart_test", "Heart rate", "Holter", ("holter", True)),
    ("heart_test", "LVEF", "Cardiac MRI", None), ("heart_test", "Ejection fraction", "MUGA scan", None), ("heart_test", "LVEF", "SPECT", None),
    ("heart_test", "LVEF", "Gradient echo MRI", None), ("heart_test", "Peak METs", None, ("stress_test", False)), ("heart_test", "Peak METs", "Treadmill", ("stress_test", True)), ("heart_test", "Heart rate", None, None), ("lung_test", "FEV1", None, ("lung_function", True)),
    ("lung_test", "Peak flow", None, ("lung_function", False)), ("sleep_test", "AHI", None, ("sleep_study", False)), ("sleep_test", "AHI", "Polysomnography", ("sleep_study", True)), ("nerve_test", "Amplitude", None, ("emg", False)),
    ("eye_test", "IOP", None, None), ("vital_sign", "Pulse", "ECG", None),
])
def test_a_number_names_its_study_only_by_its_own_words(kind, name, method, study):
    assert test_numbers.study(kind, name, method) == study
    if study:
        assert study[0] in missing_records.STUDIES


@pytest.mark.parametrize("doc_type, row, listed, maybe", [
    ("other", _num("FEV1", day="2023-03-12"), False, None),
    ("other", _num("Peak flow", day="2023-03-12", method=None), True, True),  # suggests one, doesn't say so
    ("visit_note", _num("FEV1", day="2023-03-12"), True, True),  # a letter that quotes the number isn't the report
    ("other", _num("QTc", day="2023-03-12", kind="heart_test", method=None), True, False),
])
def test_a_stored_test_settles_a_mention_of_it(fx, doc_type, row, listed, maybe):
    _save(fx, ONE, doc_type="visit_note", doc_date="2024-01-05", notes=[{"page": 1, "text": "Spirometry of March 2023 was normal."}])
    _save(fx, TWO, doc_type=doc_type, doc_date="2023-03-12", measurements=[row])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        gaps = [g for g in missing_records.find(conn, "pa", []) if g.title == "lung function test"]
    finally:
        conn.close()
    assert bool(gaps) is listed and (not gaps or bool(gaps[0].maybe) is maybe)


@pytest.mark.parametrize("text, found", [("Repeat ECG in 6 months.", True), ("Repeat electrocardiogram in 6 months.", True), ("Repeat echo in 6 months.", False)])
def test_a_later_test_is_suggested_for_a_follow_up(fx, text, found):
    _save(fx, ONE, doc_type="visit_note", doc_date="2023-10-05", follow_ups=[{"page": 1, "text": text}])
    _save(fx, TWO, doc_type="other", measurements=[_num("QTc", "412", "ms", kind="heart_test", method=None)])
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        loop, = [f for f in followups.open_loops(conn, "pa", "2024-06-01") if f["doc_id"] == ONE]
    finally:
        conn.close()
    assert [s["doc_id"] for s in loop["suggested"]] == ([TWO] if found else [])


def test_an_audiograms_letters_never_read_as_a_pregnancy():
    air = {"measurements": [_num("500 Hz", "10", "dB HL", kind="hearing_test", section="AC", site="right ear")]}
    assert not measurements.withheld(air)
    assert measurements.withheld({"measurements": [_num("FHR", "151", "bpm", kind="heart_test")]})  # a fetal echocardiogram's
    assert measurements.withheld(air | {"notes": [{"text": "Seen at 20 weeks gestation."}]})
