"""The owner's pregnancy and menopause vocabularies for set ranges (26 Dec 2026; PLAN §6.5), and what they make live.

Each value is a period with its own dates. "Not sure", and a day no period surely covers, read "can't judge (missing:
...)"; "Not sure" is never "not pregnant". A male profile is never asked. No period, and no verdict that depends on one,
reaches agents. Home readings' pregnancy sentence also reads the three pregnant states. Synthetic numbers and dates
only: no range here is a real reference range."""

import json
import sqlite3
from html import unescape

import pytest
from dx_scenario import TODAY
from test_brief import _fake_pdf
from test_ranges_page import POST, client, refused, written
from test_set_range_agents import ax, context, shown, stored  # noqa: F401 (ax is a fixture)
from test_set_range_events import DOC_A, TEST, UNIT, accept, add_doc, at, rng
from test_vital_signs import BP, PREGNANCY, _said_after

from diagnoser import brief, evidence, home_readings, range_drafts, rebuild
from diagnoser import set_ranges as sr
from diagnoser.errors import UserError
from diagnoser.range_drafts import Draft

NOT_PREGNANT, T1, T2, T3, POSTPARTUM, P_UNSURE = sr.PREGNANCY_VALUES
PRE, PERI, POST_M, M_UNSURE = sr.MENOPAUSE_VALUES
# Every word of a period, as value or label: none of them may reach an agent.
PERIOD_WORDS = (*sr.PREGNANCY_VALUES, *sr.MENOPAUSE_VALUES, "trimester", "postpartum", "gave birth", "Not pregnant",
                "Not sure", "pre-menopause", "perimenopause", "post-menopause", "Before menopause", "After menopause")
DATES = ("2023-07", "2024-03", "2025-01", "2022-05")


def period(variable, value, start, start_precision="day", end=None, end_precision=None) -> dict:
    """A period as the cache holds it, with its first and last possible days."""
    p = {"variable": variable, "value": value, "start": start, "start_precision": start_precision, "end": end,
         "end_precision": end_precision}
    first, last, end_first, end_last = sr.period_bounds(p)
    return p | {"start_first": first, "start_last": last, "end_first": end_first, "end_last": end_last}


def on(day, *periods):
    return sr.variables_on(day, (1981, 6), "female", periods)


def ranges_by_state():
    """A not-pregnant and a second-trimester range of one test, made up."""
    return [rng("rg-0000000a", 10.0, 20.0, conditions={"pregnancy": NOT_PREGNANT}),
            rng("rg-0000000b", 12.0, 18.0, conditions={"pregnancy": T2})]


def as_cache(r: dict) -> dict:
    c = sr.check_range(r)
    return {"range_id": c["range_id"], "loinc": c["loinc"], "unit_std": c["unit"], "low": c["low"], "high": c["high"],
            "low_inclusive": c["low_inclusive"], "high_inclusive": c["high_inclusive"], "kind": c["kind"], **c["conditions"]}


# ---- the model -------------------------------------------------------------------------------------------------


def test_not_sure_settles_no_day_and_is_never_not_pregnant():
    ranges = [as_cache(r) for r in ranges_by_state()]
    row = {"loinc": TEST, "value_num": 25.0, "value_std": 25.0, "unit_std": UNIT, "comparator": None}
    unsure = period("pregnancy", P_UNSURE, "2024-01-01")
    v = on("2024-06-01", unsure)
    assert v.pregnancy is None
    assert sr.judge(row, ranges, set(), v) == sr.Verdict("cant_judge", missing=("pregnancy",))
    # beside a not-pregnant period, a "Not sure" that may cover the day leaves it unknown too
    v = on("2024-06-01", period("pregnancy", NOT_PREGNANT, "2020-01-01"), unsure)
    assert v.pregnancy is None and sr.judge(row, ranges, set(), v).status == "cant_judge"
    m = on("2024-06-01", period("menopause", M_UNSURE, "2024-01-01"))
    assert m.menopause is None


def test_a_day_no_period_surely_covers_cant_be_judged():
    ranges = [as_cache(r) for r in ranges_by_state()]
    row = {"loinc": TEST, "value_num": 15.0, "value_std": 15.0, "unit_std": UNIT, "comparator": None}
    np_ = period("pregnancy", NOT_PREGNANT, "2020-01-01", end="2023-12-31", end_precision="day")
    t2 = period("pregnancy", T2, "2024-03", "month", "2024-06", "month")
    assert sr.judge(row, ranges, set(), on("2023-06-01", np_, t2)).range_id == "rg-0000000a"
    assert sr.judge(row, ranges, set(), on("2024-04-15", np_, t2)).range_id == "rg-0000000b"
    for gap in ("2024-01-15", "2024-03-05", "2024-06-20"):  # between periods, or in a month only a month names
        assert sr.judge(row, ranges, set(), on(gap, np_, t2)) == sr.Verdict("cant_judge", missing=("pregnancy",)), gap


def test_recently_gave_birth_has_no_built_in_length():
    """It covers the days its own dates give, however long: no length is made up for it."""
    open_ = period("pregnancy", POSTPARTUM, "2024-02-10")
    assert on("2026-11-30", open_).pregnancy == POSTPARTUM
    closed = period("pregnancy", POSTPARTUM, "2024-02-10", end="2024-02-20", end_precision="day")
    assert on("2024-02-15", closed).pregnancy == POSTPARTUM and on("2024-02-21", closed).pregnancy is None


@pytest.mark.parametrize("conditions", [{"pregnancy": P_UNSURE}, {"menopause": M_UNSURE}])
def test_no_range_is_conditioned_on_not_being_sure(conditions):
    with pytest.raises(UserError, match="not being sure"):
        sr.check_range(rng(conditions=conditions))
    with pytest.raises(ValueError, match="not being sure"):
        Draft(f"rd-{TEST}-syn", TEST, UNIT, 1.0, 2.0, body="B", document="D", source_year=2024, **conditions)


def test_every_other_value_can_condition_a_range_and_be_entered():
    for variable, values in (("pregnancy", sr.PREGNANCY_VALUES), ("menopause", sr.MENOPAUSE_VALUES)):
        for value in values:
            assert sr.check_period({"variable": variable, "value": value, "start": "2024-03", "start_precision": "month",
                                    "end": None, "end_precision": None})["value"] == value
            if value not in sr.UNSURE:
                assert sr.check_range(rng(conditions={variable: value}))["conditions"][variable] == value


def test_a_male_profile_is_still_never_asked():
    assert sr.FEMALE_ONLY == ("pregnancy", "menopause")
    with pytest.raises(UserError, match="male range"):
        sr.check_range(rng(conditions={"sex": "male", "pregnancy": NOT_PREGNANT}))
    r = as_cache(rng(conditions={"pregnancy": NOT_PREGNANT}))
    male = sr.variables_on("2024-06-01", (1981, 6), "male", [period("pregnancy", NOT_PREGNANT, "2020-01-01")])
    assert sr.select([r], male) == sr.Verdict("printed", printed_reason="no_set_range")


def test_an_old_period_value_is_shown_as_it_was_written():
    assert sr.period_label("pregnancy", "zz-retired") == "zz-retired"
    assert sr.period_label("pregnancy", T1) == "Pregnant, first trimester"


# ---- the page --------------------------------------------------------------------------------------------------


def test_the_page_offers_the_owners_words_to_a_female_profile_only(fx):
    html = client(fx).get("/ranges").text
    for variable, values in (("pregnancy", sr.PREGNANCY_VALUES), ("menopause", sr.MENOPAUSE_VALUES)):
        for value in values:  # pb only: pa's sex is male on Setup
            assert html.count(f'<option value="{value}">{sr.period_label(variable, value)}</option>') == 1, value
    assert 'id="periods-pa"' not in html and "values yet" not in html
    assert "enter &#34;Not pregnant&#34;" in html or 'enter "Not pregnant"' in unescape(html)


def test_a_period_is_entered_and_shown_in_the_owners_words(fx, monkeypatch):
    monkeypatch.setattr("diagnoser.serve.page_base._auto_rebuild", lambda state, cfg: None)
    c = client(fx)
    r = c.post("/ranges/condition", data={"profile": "pb", "action": "add", "variable": "pregnancy", "value": T1,
                                          "start_partial": "2024-03"}, headers=POST)
    assert r.status_code == 303
    text = unescape(c.get("/ranges").text)
    assert "Pregnancy: Pregnant, first trimester" in text
    r = c.post("/ranges/condition", data={"profile": "pa", "action": "add", "variable": "menopause", "value": PRE,
                                          "start_partial": "2024"}, headers=POST)
    refused(r, "aren't asked of a profile whose sex is male")
    assert written(fx, "pa") == []


def test_a_ranges_condition_reads_in_the_owners_words():
    from diagnoser.serve import ranges as page
    assert page.conditions_text({"pregnancy": T3, "menopause": None}) == "pregnancy: Pregnant, third trimester"
    assert page.conditions_text({"menopause": PERI}) == "menopause: Around menopause (perimenopause)"


# ---- the pregnancy sentence after a blood pressure ---------------------------------------------------------------


@pytest.mark.parametrize("value, said", [(T1, True), (T2, True), (T3, True), (POSTPARTUM, False), (NOT_PREGNANT, False),
                                         (P_UNSURE, False)])
def test_a_pregnancy_period_brings_the_sentence_after_a_blood_pressure(fx, value, said):
    sr.set_condition(fx.data_root, "pa", "desktop", "pregnancy", value, "2024-04", "month")  # BP is on 2024-05-02
    assert _said_after(fx) is said
    assert home_readings.IN_PREGNANCY == PREGNANCY  # the owner's sentence, word for word


@pytest.mark.parametrize("start, sp, end, ep, said", [
    ("2024-05", "month", None, None, True),  # a month given: it may have begun by the 2nd
    ("2024", "year", "2024-12", "month", True),
    ("2024-05-03", "day", None, None, False),  # began the day after
    ("2023-08", "month", "2024-04-30", "day", False),  # over before
    ("2023-08", "month", None, "unknown", False),  # ended, nobody knows when: it isn't known to run still
    ("2024-05", "month", None, "unknown", True),  # ...unless the reading falls in the month it began
])
def test_the_sentence_follows_the_periods_dates(start, sp, end, ep, said):
    p = {"variable": "pregnancy", "value": T2, "start": start, "start_precision": sp, "end": end, "end_precision": ep}
    assert sr.may_be_pregnant([p], "2024-05-02T07:30") is said
    assert not sr.may_be_pregnant([p | {"variable": "menopause"}], "2024-05-02")
    assert not sr.may_be_pregnant([p], None)


def test_only_a_blood_pressure_brings_the_sentence(fx):
    from test_vital_signs import WEIGHT
    sr.set_condition(fx.data_root, "pa", "desktop", "pregnancy", T2, "2024-04", "month")
    assert not _said_after(fx, WEIGHT)
    sr.set_condition(fx.data_root, "pb", "desktop", "pregnancy", T2, "2024-04", "month")
    assert _said_after(fx, BP)


# ---- agents, end to end ------------------------------------------------------------------------------------------


def _agents_outputs(fx, run) -> list[str]:
    """Everything an agent can read of pb: the bundle, `query` on the readable tables, and `brief show` live and saved,
    with the stderr of each."""
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    texts = [evidence.dump(evidence.context(fx.ctx.cache_db, fx.data_root, "is-00bb22cc", profile="pb", today=TODAY))]
    brief.render(fx.cfg, fx.ctx.cache_db, "pb", TODAY, view="set")
    for argv in (("query", "SELECT * FROM set_ranges"), ("query", "SELECT * FROM events", "--limit", "500"),
                 ("query", "SELECT * FROM lab_results"), ("brief", "show", "pb", "--view", "set"), ("brief", "show", "pb", TODAY)):
        code, out, err = run(fx.ctx, *argv)
        assert code == 0, err
        texts += [out, err]
    saved = json.loads(next((fx.data_root / "exports").rglob("brief.json")).read_text(encoding="utf-8"))
    texts.append(json.dumps(saved[brief.FOR_AGENTS]))
    return texts


def test_no_period_or_verdict_that_depends_on_one_reaches_agents(ax, run, monkeypatch):
    """With every kind of period entered, what agents read is what they read with none, while the owner's verdicts
    follow the periods, "Not sure" reading can't judge."""
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    add_doc(ax, DOC_A, [("2022-08-01", 25.0, {"flag": "H"}), ("2023-10-01", 25.0, {"flag": "H"}),
                        ("2024-06-01", 25.0, {"flag": "H"}), ("2025-06-01", 25.0, {"flag": "H"})])
    for minute, r in enumerate(ranges_by_state()):
        accept(ax, r, minute=minute)
    before = _agents_outputs(ax, run)
    assert {s for _, s, _ in stored(ax)} == {"cant_judge"}
    sr.set_condition(ax.data_root, "pb", "desktop", "pregnancy", NOT_PREGNANT, "2022-05", "month", "2023-06", "month", ts=at(5))
    sr.set_condition(ax.data_root, "pb", "desktop", "pregnancy", T2, "2023-07", "month", "2024-03", "month", ts=at(6))
    sr.set_condition(ax.data_root, "pb", "desktop", "pregnancy", P_UNSURE, "2024-04", "month", "2024-12", "month", ts=at(7))
    sr.set_condition(ax.data_root, "pb", "desktop", "pregnancy", POSTPARTUM, "2025-01", "month", ts=at(8))
    sr.set_condition(ax.data_root, "pb", "desktop", "menopause", PERI, "2025-01", "month", ts=at(9))
    after = _agents_outputs(ax, run)
    # the owner's: not pregnant (above), second trimester (above), not sure (can't judge), postpartum (no range: printed)
    assert [s for _, s, _ in stored(ax)] == ["above", "above", "cant_judge", "printed"]
    events_at = 3  # `events`' output and its stderr gain the five decisions, each one kind to agents; the rest is unchanged
    assert after[:events_at] + after[events_at + 2:] == before[:events_at] + before[events_at + 2:]
    for text in after:
        for word in (*PERIOD_WORDS, *DATES):
            assert word not in text, word
    assert shown(context(ax)) == [{"status": "cant_judge", "missing": ["pregnancy"]}] * 4


def test_the_owners_brief_follows_the_periods(ax, monkeypatch):
    """`brief render` is the owner's: their PDF judges by the periods, while its agents' version doesn't."""
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    add_doc(ax, DOC_A, [("2024-01-10", 25.0, {"flag": "H"})])
    for minute, r in enumerate(ranges_by_state()):
        accept(ax, r, minute=minute)
    sr.set_condition(ax.data_root, "pb", "desktop", "pregnancy", T2, "2023-11", "month", ts=at(5))
    rebuild.run_rebuild(ax.ctx, ax.cfg)
    pdf, _ = brief.render(ax.cfg, ax.ctx.cache_db, "pb", TODAY, view="set")
    saved = json.loads((pdf.parent / brief.INPUT).read_text(encoding="utf-8"))
    assert [r["verdict"] for r in saved["sections"]["labs"]["rows"]] == ["above"]
    assert [r["verdict"] for r in saved[brief.FOR_AGENTS]["sections"]["labs"]["rows"]] == ["cant_judge"]


def test_error_texts_name_no_period(ax, run):
    """A refused period, or a bundle refused until the next rebuild, says why without its value or dates."""
    for bad in ({"value": "zz-other"}, {"start": "2024-13", "start_precision": "month"}):
        args = {"variable": "pregnancy", "value": T2, "start": "2024-03", "start_precision": "month"} | bad
        with pytest.raises(UserError) as e:
            sr.set_condition(ax.data_root, "pb", "desktop", args["variable"], args["value"], args["start"], args["start_precision"])
        assert all(w not in str(e.value) for w in ("zz-other", T2, "2024-13"))
    add_doc(ax, DOC_A, [("2024-01-10", 15.0)])
    rebuild.run_rebuild(ax.ctx, ax.cfg)
    sr.set_condition(ax.data_root, "pb", "desktop", "pregnancy", T2, "2023-11", "month", ts=at(5))
    code, out, err = run(ax.ctx, "context", "is-00bb22cc", "--profile", "pb")
    assert code != 0
    for word in (*PERIOD_WORDS, "2023-11"):
        assert word not in out and word not in err, word
    conn = sqlite3.connect(ax.ctx.cache_db)
    try:  # the cache's logs of skipped events carry no value either
        tables = [n for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        for t in tables:
            if "log" in t:
                assert T2 not in json.dumps(conn.execute(f"SELECT * FROM {t}").fetchall())
    finally:
        conn.close()


def test_range_drafts_has_no_pregnancy_rows_yet():
    """The vocabulary exists; drafting pregnancy and menopause numbers is the next step ("Pregnancy rows")."""
    assert all(d.pregnancy is None and d.menopause is None for d in range_drafts.DRAFTS)
