"""Small things that misled testers: a problem that starts in the future, a date in figures, a medicine taken every few weeks, a
list that isn't empty offered as empty, a value with false decimals, a done test still on the brief, a small Print button.
Synthetic records only."""

import json
import os
import random
import re
import time
from datetime import date, timedelta
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser import (
    brief, events, issues, medications, normalize, regimen, set_ranges, setup_people, setup_reading, trends,
)
from diagnoser.dates import day_words, not_yet
from diagnoser.errors import UserError
from diagnoser.fixtures import write_demo_history
from diagnoser.rebuild import run_rebuild
from diagnoser.serve import tasks
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8802
ORIGIN = f"http://127.0.0.1:{PORT}"
AHEAD = (date.today() + timedelta(days=160)).isoformat()


@pytest.fixture
def c(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _post(c, path, **data):
    r = c.post(path, data=data, headers={"Origin": ORIGIN})
    return r, unescape(r.text)


# ---- dates ------------------------------------------------------------------------


@pytest.mark.parametrize(("value", "words"), [
    ("2027-03-06", "6 Mar 2027"), ("2027-03", "Mar 2027"), ("2027", "2027"), ("", ""), (None, None), ("not a date", "not a date"),
    ("2027-02-31", "2027-02-31"), ("2027-03-06; taking it since 2024-04-01", "6 Mar 2027; taking it since 1 Apr 2024"),
])
def test_a_date_reads_with_its_month_as_a_word(value, words):
    assert day_words(value) == words


def test_a_day_ahead_is_named_in_words_beside_today():
    assert not_yet("2027-06-03", "2027-03-06") == "3 Jun 2027 hasn't come yet (today is 6 Mar 2027)"


def test_a_problem_cannot_start_ahead_of_today(fx, c):
    r, html = _post(c, "/issues/pa", action="create", title="Knee ache", onset=AHEAD)
    assert r.status_code == 422 and f"{day_words(AHEAD)} hasn't come yet (today is {day_words(date.today().isoformat())})" in html
    assert "leave the date empty if you don't know it" in html
    assert not issues.load(fx.data_root, "pa").issues
    r, _html = _post(c, "/issues/pa", action="create", title="Knee ache", onset=date.today().isoformat())
    assert r.status_code == 303 and len(issues.load(fx.data_root, "pa").issues) == 1


@pytest.mark.parametrize("dates", [{"date": AHEAD}, {"date": "2024-01-01", "stop_date": AHEAD}])
def test_a_medicine_cannot_start_or_stop_ahead_of_today_but_a_plan_may(fx, c, dates):
    r, html = _post(c, "/medications/pa", action="add", name="Examplestatin", item_kind="rx", **dates)
    assert r.status_code == 422 and f"{day_words(AHEAD)} hasn't come yet" in html and "use Planned dates for the days ahead" in html
    assert events.read(fx.data_root, regimen.EVENT_KINDS, "pa") == []
    r, _html = _post(c, "/medications/pa", action="add", name="Examplestatin", item_kind="rx", plan_from_1=AHEAD, plan_to_1=AHEAD)
    assert r.status_code == 303


def test_a_birth_date_ahead_of_today_is_refused(fx):
    with pytest.raises(UserError, match="hasn't come yet .*Check the birth date"):
        setup_people.save_profile(fx.data_root, "pa", {"display_name": "Test", "birth_date": AHEAD}, fx.cfg)


def test_medications_and_the_brief_say_dates_in_words_and_keep_figures_in_the_data(fx, c):
    _post(c, "/medications/pa", action="add", name="Examplestatin", item_kind="rx", date="2024-03-06", taking_now="yes")
    html = c.get("/medications?profile=pa").text
    assert "6 Mar 2024" in html and 'value="2024-03-06"' in html  # said in words; the input keeps the browser's form
    run_rebuild(fx.ctx, fx.cfg)
    made = brief.current(fx.data_root, fx.ctx.cache_db, "pa")
    assert "2024-03-06" in json.dumps(made) and "6 Mar 2024" not in json.dumps(made)
    page = brief.render_html(made)
    assert "6 Mar 2024" in page and not re.search(r">[^<]*\b20\d\d-\d\d-\d\d\b[^<]*<", page.split("<body", 1)[1])


# ---- how often, and an empty list -----------------------------------------------------


@pytest.mark.parametrize(("often", "days"), [("once a week", 7), ("every two weeks", 14), ("every four weeks", 28), ("once a month", 30)])
def test_a_medicine_taken_every_few_weeks_is_never_counted_as_daily(fx, c, often, days):
    assert f'<option value="{often}">{often.capitalize()}</option>' in c.get("/medications?profile=pa").text
    r, html = _post(c, "/medications/pa", action="add", name="Exampleject", item_kind="rx", date="2024-03-06", taking_now="yes",
                    dose_amount="1000", dose_unit="mcg", frequency=often)
    assert r.status_code == 303, html
    (piece,) = medications.load(fx.data_root, "pa").open.values()
    assert json.loads(piece["frequency"]) == {"every_days": days}
    run_rebuild(fx.ctx, fx.cfg)
    (row,) = brief.current(fx.data_root, fx.ctx.cache_db, "pa")["sections"]["medications"]["rows"]
    assert row["dose"] == f"1000 mcg {often}"


def test_an_empty_list_is_not_confirmed_while_the_database_cannot_say_what_the_papers_name(fx, c):
    empty = "Confirm: nothing is being taken"

    def refused(pages=("/medications?profile=pa", "/?profile=pa")):
        for url in pages:
            html = unescape(c.get(url).text)
            assert empty not in html and "the app can't tell yet whether your papers name a medicine that isn't on this list" in html, url
            assert '<a href="/setup#update-database">Update database on Setup</a>, then confirm the list.' in html, url
        r, html = _post(c, "/medications/pa", action="confirm")  # a page left open from before
        assert r.status_code in (422, 503) and "Update database on Setup" in html
        assert not medications.load(fx.data_root, "pa").confirmed

    refused()  # no database yet
    run_rebuild(fx.ctx, fx.cfg)
    assert empty in c.get("/medications?profile=pa").text and empty in c.get("/?profile=pa").text
    paper = fx.data_root / "verified" / "pa" / f"{'e' * 16}.json"
    paper.write_text(json.dumps({"doc_id": "e" * 16, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1,
                                 "lab_results": []}), encoding="utf-8")
    refused()  # a paper checked since
    run_rebuild(fx.ctx, fx.cfg)
    assert empty in c.get("/medications?profile=pa").text
    os.utime(paper, (time.time() + 2, time.time() + 2))  # corrected since
    refused()
    fx.ctx.cache_db.write_bytes(b"not a database, " * 64)
    refused(pages=("/?profile=pa",))  # damaged: Medications shows the fault instead of the page
    assert empty not in c.get("/medications?profile=pa").text


def test_a_list_with_a_medicine_on_it_is_confirmed_without_a_database(fx, c):
    _post(c, "/medications/pa", action="add", name="Examplestatin", item_kind="rx", date="2024-03-06", taking_now="yes")
    fx.ctx.cache_db.unlink(missing_ok=True)
    (now,) = medications.page_model(fx.data_root, "pa")["current"]
    r, html = _post(c, "/medications/pa", action="confirm", shown=now["shown"], items=now["item"]["item_id"])
    assert r.status_code == 303 and medications.load(fx.data_root, "pa").confirmed, html


def test_an_issue_already_stored_with_a_day_ahead_can_still_be_corrected(fx, c):
    r, html = _post(c, "/issues/pa", action="create", title="Knee ache")
    assert r.status_code == 303, html
    ((_pa, iid),) = issues.load(fx.data_root, "pa").issues
    (at,) = (fx.data_root / "events" / "pa").rglob(f"*-{events.now()[:10]}.jsonl")  # the file the page wrote, so the edit follows it
    events.append(fx.data_root, "pa", at.stem[:-11], events.new(issues.UPDATED, issue_id=iid, onset=AHEAD))  # from before such a day was refused
    r, html = _post(c, "/issues/pa", action="update", issue_id=iid, title="Left knee ache", onset=AHEAD, notes="worse on stairs")
    assert r.status_code == 303, html
    kept = issues.load(fx.data_root, "pa").issues["pa", iid]
    assert (kept["title"], kept["notes"], kept["onset"]) == ("Left knee ache", "worse on stairs", AHEAD)
    later = (date.fromisoformat(AHEAD) + timedelta(days=1)).isoformat()
    r, html = _post(c, "/issues/pa", action="update", issue_id=iid, title="Left knee ache", onset=later)
    assert r.status_code == 422 and "hasn't come yet" in html
    r, _html = _post(c, "/issues/pa", action="update", issue_id=iid, title="Left knee ache", onset="2024-05-01")
    assert r.status_code == 303 and issues.load(fx.data_root, "pa").issues["pa", iid]["onset"] == "2024-05-01"


def test_a_very_small_or_large_number_is_written_in_full_digits():
    for value, words in ((1e-05, "0.00001"), (2.5e-07, "0.00000025"), (-3e-06, "-0.000003"), (1.2e16, "12000000000000000"),
                         (0.1 + 0.2, "0.3"), (1234567.0, "1234567"), (5.0, "5"), (0.0, "0"),
                         (1234567890123456.0, "1234567890123456"), (-9007199254740991.0, "-9007199254740991"), (1.2e23, "120000000000000000000000"),
                         (1234567890123456, "1234567890123456"), (-0.0, "0"), (round(-0.001, 2), "0")):
        assert normalize.number_words(value) == words
    assert normalize.shown_value(None, None, None, 1e-05, 1e-05) == "0.00001"
    code, unit = next((code, unit) for code, (_std, factors) in normalize.UNITS.items() for unit, f in factors.items() if f not in (0, 1))
    assert "e" not in normalize.shown_value(code, unit, None, 1e-05, 1e-05 * normalize.factor(code, unit)[1])  # with nothing printed
    row = {"value_raw": None, "comparator": "<", "value_num": 1e-05, "value_text": None, "ref_text": None, "ref_low": 0.00002, "ref_high": 1234567.0}
    assert brief._value(row) == "<0.00001" and brief._range(row) == "0.00002-1234567"
    assert trends._as_printed(row) == "<0.00001"


def test_the_phone_form_guide_lists_every_frequency(fx):
    guide = (Path(__file__).parent.parent / "docs" / "phone-form.md").read_text(encoding="utf-8")
    (line,) = [ln for ln in guide.splitlines() if ln.strip().startswith("| Frequency |")]
    assert [x.casefold() for x in re.findall(r"`([^`]+)`", line)] == [k for k in regimen.FREQUENCIES if k]


def test_a_list_with_a_medicine_still_to_answer_is_not_offered_as_empty(fx, c, run):
    from conftest import confirm_settings

    empty = "Confirm: nothing is being taken"
    run_rebuild(fx.ctx, fx.cfg)
    assert empty in c.get("/medications?profile=pa").text and empty in c.get("/?profile=pa").text
    doc = "e" * 16
    (fx.data_root / "verified" / "pa" / f"{doc}.json").write_text(json.dumps(
        {"doc_id": doc, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1, "lab_results": []}), encoding="utf-8")
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    code, _, err = run(fx.ctx, "regimen", "propose", "pa", "Examplezole", "--kind", "otc", "--start", "2025", "--doc", doc)
    assert code == 0, err
    run_rebuild(fx.ctx, fx.cfg)
    for url in ("/medications?profile=pa", "/?profile=pa"):
        html = c.get(url).text
        assert empty not in html and "your papers name 1 medicine that is not on this list yet" in html and "#reconcile" in html, url
    r, html = _post(c, "/medications/pa", action="confirm")  # a page left open from before
    assert r.status_code == 422 and "your papers name 1 medicine" in html
    assert not medications.load(fx.data_root, "pa").confirmed


def test_a_list_of_planned_medicines_is_confirmed_as_none_taken_today(fx, c):
    run_rebuild(fx.ctx, fx.cfg)
    _post(c, "/medications/pa", action="add", name="Exampleject", item_kind="rx", plan_from_1=AHEAD, plan_to_1=AHEAD)
    for url in ("/medications?profile=pa", "/?profile=pa"):
        html = c.get(url).text
        assert "Confirm: nothing on the list is taken today" in html and "nothing is being taken" not in html, url


# ---- converted values ------------------------------------------------------------------


@pytest.mark.parametrize(("raw", "num", "std", "shown"), [("76", 76.0, 0.859712, 0.86), ("76.0", 76.0, 0.859712, 0.86), ("106", 106.0, 1.199072, 1.2)])
def test_a_converted_value_shows_no_more_decimals_than_were_printed(raw, num, std, shown):
    assert normalize.as_exact_as_printed("2160-0", "umol/L", raw, num, std) == shown
    assert normalize.as_exact_as_printed("2160-0", "mg/dL", "0.859712", 0.859712, 0.859712) == 0.859712  # printed so: left alone


@pytest.mark.parametrize(("loinc", "unit", "num", "limits", "shown"), [
    ("2160-0", "umol/L", 115.0, (None, 1.3), "1.301"),  # 1.30088, above the limit
    ("2345-7", "mmol/L", 5.55, (70.0, 100.0), "99.99"),  # just within "< 100"
    ("2160-0", "umol/L", 115.0, (0.6, 1.4), "1.3"),
    ("2160-0", "umol/L", 76.0, (), "0.86"),
])
def test_a_rounded_value_stays_on_its_side_of_a_limit(loinc, unit, num, limits, shown):
    std = num * normalize.factor(loinc, unit)[1]
    assert normalize.shown_value(loinc, unit, f"{num:g}", num, std, limits) == shown


def test_no_value_is_ever_shown_on_the_wrong_side_of_a_limit():
    rnd = random.Random(20261226)
    units = [(code, unit) for code, (_std, factors) in normalize.UNITS.items() for unit, by in factors.items() if by not in (0, 1)]
    side = lambda a, b: (a > b) - (a < b)  # noqa: E731
    shorter = 0
    for _ in range(20_000):
        code, unit = rnd.choice(units)
        by = normalize.factor(code, unit)[1]
        places = rnd.randrange(4)
        num = round(rnd.choice((1, 10, 1000)) * rnd.random(), places) + 10 ** -places
        raw, std = f"{num:.{places}f}", float(f"{num:.{places}f}") * by
        near = [round(std, rnd.randrange(5)), std, std * (1 + rnd.choice((-1, 1)) * 10 ** -rnd.randrange(1, 9)),
                round(num + rnd.choice((-1, 0, 1)) * 10 ** -places, places) * by, round(std * rnd.uniform(0.5, 2), 1), None]
        limits = rnd.sample(near, 3)
        if any(at is not None and at != std and abs(at - std) < 1e-13 * abs(std) for at in limits):
            continue  # nearer than print can tell apart: the next test
        said = normalize.shown_value(code, unit, raw, float(raw), std, limits)
        for at in limits:
            if at is not None:
                assert side(float(said), float(normalize.number_words(at))) == side(std, at), (code, unit, raw, std, at, said)
        shorter += len(said) < len(repr(std))
    assert shorter > 10_000  # and most are still rounded


def test_a_value_judged_apart_from_a_limit_by_the_dust_of_its_conversion_shows_every_digit():
    std = 4.555 * 60  # 273.29999999999995, judged below 273.3
    assert std < 273.3 and normalize.shown_value("2157-6", "ukat/L", "4.555", 4.555, std, [273.3]) == repr(std)
    assert normalize.shown_value("2157-6", "ukat/L", "4.555", 4.555, std, [std]) == "273.3"  # the lab's own limit, converted alike


def test_trends_shows_a_value_on_its_side_of_the_set_limit_in_the_list_and_on_the_chart(fx, c):
    doc = "e" * 15 + "3"
    row = {"page": 1, "collected_at": "2025-05-01", "analyte_raw": "Creatinine", "loinc": "2160-0", "value_raw": "115", "value_num": 115.0,
           "unit_raw": "umol/L", "specimen": "serum"}
    (fx.data_root / "verified" / "pa" / f"{doc}.json").write_text(json.dumps(
        {"doc_id": doc, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1, "lab_results": [row]}), encoding="utf-8")
    set_ranges.accept(fx.data_root, "pa", "laptop", {
        "range_id": "rg-0000000c", "loinc": "2160-0", "unit": "mg/dL", "low": 0.6, "high": 1.3, "kind": "reference", "conditions": {},
        "body": "Synthetic Body", "document": "Synthetic guidance", "source_year": 2024}, ts="2026-12-01T10:00:00Z")
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        (listed,) = [t["latest"] for t in trends.tests(conn, "pa") if t["loinc"] == "2160-0"]
        rows = trends.series(conn, "pa", "2160-0", "set")
        assert rows[-1]["set_status"] == "above"
        text = trends.figure("2160-0", rows, view="set").data[-1].text[-1]
    finally:
        conn.close()
    assert listed == "1.301" and text.startswith("1.301 mg/dL") and "≤ 1.3 ·" in text


def test_trends_shows_the_rounded_value_and_the_database_keeps_its_own(fx, c):
    doc = "e" * 15 + "1"
    row = {"page": 1, "collected_at": "2025-05-01", "analyte_raw": "Creatinine", "loinc": "2160-0", "value_raw": "76", "value_num": 76.0,
           "unit_raw": "umol/L", "specimen": "serum"}
    (fx.data_root / "verified" / "pa" / f"{doc}.json").write_text(json.dumps(
        {"doc_id": doc, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1, "lab_results": [row]}), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        ((std,),) = [tuple(r) for r in conn.execute("SELECT value_std FROM lab_results WHERE doc_id = ?", (doc,))]
    finally:
        conn.close()
    assert len(repr(std)) > 5  # 76 umol/L, unrounded
    html = c.get("/trends?profile=pa").text
    assert "0.86" in html and repr(std) not in html


# ---- a test that is done, and printing ---------------------------------------------------


def test_the_preview_leads_to_the_done_button_and_the_printed_brief_does_not(fx, c, monkeypatch):
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    html = c.get("/briefs/pa/preview").text
    assert "<h2>Still to be done</h2>" in html and "Open loops" not in html
    links = re.findall(r'<a class="no-print" href="/trends\?profile=pa#(fu-[0-9a-f]+-\d+)">Already done\? Take it off this list</a>', html)
    asked = c.get("/trends?profile=pa").text
    assert links and all(f'id="{at}"' in asked for at in links) and ">Done</button>" in asked
    # Each link belongs to its own row.
    (row,) = [r for r in html.split("<tr>") if "Repeat the lipid panel" in r and "Already done?" in r]
    assert "fu-d000000000000003-0" in row

    made = brief.current(fx.data_root, fx.ctx.cache_db, "pa")
    assert "loops_at" not in made and "Already done?" not in brief.render_html(made)

    form = asked.split('id="fu-d000000000000003-0"', 1)[1].split("</form>", 1)[0]
    sent = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', form)) | {"status": "closed"}
    r, _ = _post(c, "/trends/pa/follow-up", **sent)
    assert r.status_code == 303
    assert "fu-d000000000000003-0" not in c.get("/briefs/pa/preview").text


def test_print_is_big_and_the_buttons_and_the_line_stay_off_the_paper(fx, c):
    run_rebuild(fx.ctx, fx.cfg)
    html = c.get("/briefs/pa/preview").text
    bar = html.split('<nav class="preview-bar"', 1)[1].split("</nav>", 1)[0]  # what the print rules hide
    assert '<p class="printed" role="status" data-printed hidden>The print window should be open. Nothing there? Press Print again.</p>' in bar
    print_button, save = re.search(r"<button[^>]*data-print[^>]*>", bar)[0], re.search(r"<button[^>]*>Save as PDF</button>", bar)[0]
    assert "secondary" not in print_button and "secondary" in save
    css = html.split("<style", 1)[1].split("</style>", 1)[0]
    size = css.split(".preview-bar .go", 1)[1]
    assert "60px" in size and "180px" in size and "24px" in size
    assert re.search(r"@media print\s*\{[^@]*\.preview-bar[^{]*\{[^}]*display: none", css)
    assert "data-printed" not in brief.render_html(brief.current(fx.data_root, fx.ctx.cache_db, "pa"))


@pytest.mark.skipif(brief.find_edge() is None, reason="needs Microsoft Edge")
@pytest.mark.slow
def test_edge_prints_the_preview_without_its_buttons_or_the_line(fx, c, tmp_path):
    import pymupdf

    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    html = c.get("/briefs/pa/preview").text
    page = tmp_path / "preview.html"
    page.write_text(html.replace("data-printed hidden", "data-printed"), encoding="utf-8")  # as after a press
    brief.html_to_pdf(page, tmp_path / "preview.pdf")
    with pymupdf.open(tmp_path / "preview.pdf") as doc:
        text = " ".join(" ".join(p.get_text() for p in doc).split())
    assert "Still to be done" in text and "Repeat the lipid panel" in text
    assert not any(words in text for words in ("print window", "Save as PDF", "Already done?"))


@pytest.mark.skipif(brief.find_edge() is None, reason="needs Microsoft Edge")
@pytest.mark.slow
def test_a_long_symptom_is_printed_to_its_last_word(fx, c):
    import pymupdf

    title = "Felt dizzy when standing up, three mornings this week, when I stand up"
    place = "back of the head and down both sides of the neck, worse on the left"
    r, html = _post(c, "/issues/pa", action="create", title=title, body_site=place)
    assert r.status_code == 303, html
    run_rebuild(fx.ctx, fx.cfg)
    pdf, _counts = brief.render(fx.cfg, fx.ctx.cache_db, "pa")
    with pymupdf.open(pdf) as doc:
        flat = "".join(doc[0].get_text().split())
    assert "".join(title.split()) in flat and "".join(place.split()) in flat, flat


@pytest.mark.skipif(brief.find_edge() is None, reason="needs Microsoft Edge")
@pytest.mark.slow
def test_a_long_line_still_to_be_done_and_a_long_test_name_are_printed_to_their_last_word(fx):
    import pymupdf

    todo = ("Repeat the synthetic panel in three months, fasting from the evening before, and bring the list of every tablet, drop and cream "
            "that is taken at home, with the boxes, to the visit after that one zindlefirst")
    name = "Synthetic enzyme antibody, second method, measured again in the morning sample after the first one clotted zindlelast"
    doc = "e" * 15 + "2"
    row = {"page": 1, "collected_at": "2025-05-01", "analyte_raw": name, "value_raw": "112", "value_num": 112.0, "unit_raw": "U/L", "ref_text": "<100",
           "ref_high": 100.0, "flag": "H", "specimen": "serum"}
    (fx.data_root / "verified" / "pa" / f"{doc}.json").write_text(json.dumps(
        {"doc_id": doc, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1, "lab_results": [row],
         "follow_ups": [{"page": 1, "text": todo, "due_by": "2025-08-01"}]}), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    pdf, counts = brief.render(fx.cfg, fx.ctx.cache_db, "pa")
    with pymupdf.open(pdf) as doc_pdf:
        flat = "".join("".join(doc_pdf[i].get_text() for i in range(counts["brief_pages"])).split())
    assert "".join(todo.split()) in flat and "".join(name.split()) in flat, flat


# ---- a run that read nothing ----------------------------------------------------------------


@pytest.mark.parametrize(("papers", "said"), [((0, 3), "0 of 3 papers read"), ((1, 3), "1 of 3 papers read"), ((0, 1), "0 of 1 paper read")])
def test_a_run_counts_the_papers_it_read_not_those_it_tried(fx, papers, said):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    task = tasks.create_task(state, "extract", total=3)
    tasks.update_progress(state, task.task_id, 3, 3)
    tasks.finish_task(state, task.task_id, status="failed", error="None of the 3 papers were read.",
                      next_step=("/setup#gemini-key", "Put in a new AI reader key"), papers=papers)
    sent = state.tasks[task.task_id].to_dict()
    assert sent["progress_text"] == said and sent["next_href"] == "/setup#gemini-key"


def test_a_running_reading_shows_papers_tried_and_read_apart(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    task = tasks.create_task(state, "extract", total=2)
    tasks.update_progress(state, task.task_id, 1, 2, 0)
    assert task.progress_text() == "1 of 2 papers tried, 0 read so far"
    tasks.finish_task(state, task.task_id, status="cancelled", summary="Cancelled.")
    assert task.progress_text() == "1 of 2 papers tried, 0 read"


def test_the_task_page_says_why_first_with_one_button(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    c = TestClient(create_app(state), base_url=ORIGIN)
    task = tasks.create_task(state, "extract", total=3)
    tasks.finish_task(state, task.task_id, status="failed", error="None of the 3 papers were read. The AI reader key was refused.",
                      next_step=("/setup#gemini-key", "Put in a new AI reader key"), papers=(0, 3))
    html = c.get(f"/setup/tasks/{task.task_id}").text
    assert "3 of 3" not in html and "0 of 3 papers read" in html and "None of the 3 papers were read." in html
    assert len(re.findall(r'<a href="/setup#gemini-key" class="btn-link">Put in a new AI reader key</a>', html)) == 1


def test_a_run_cut_short_says_how_many_were_read_and_how_many_were_not():
    from diagnoser import extract, transcribe

    rep = extract.ExtractReport(staged=1, to_read=3, unanswered={transcribe.KEY_REJECTED: 1})
    said = setup_reading._not_all_read(rep, "")
    assert str(said).startswith("1 of 3 papers was read, and 2 were not. The AI reader key saved on this computer was refused")
    assert "What was read is ready for your review." in str(said) and (said.read, said.total) == (1, 3)
    assert setup_reading._not_all_read(extract.ExtractReport(staged=3, to_read=3), "") is None
