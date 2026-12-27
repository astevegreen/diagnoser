"""What agents see of set ranges (PLAN §6.5, M7): `context` gives each lab result the owner's own verdict (the
owner's choice, 10 Dec 2026), except that a test with a range conditioned on pregnancy or menopause is judged from
the birth year alone and with no period; `query` reads the accepted ranges but not the verdicts, the periods or the
kept tests. Synthetic numbers and dates only: no range here is a real reference range. The pregnancy and menopause
values are the owner's vocabularies (26 Dec 2026), so these paths run as they do on the page."""

import json
import sqlite3

import pytest
from conftest import confirm_settings
from dx_scenario import TODAY, confirm_list, put, stamp
from test_brief import _fake_pdf
from test_set_range_events import CITE, DOC_A, DOC_B, OTHER, TEST, UNIT, accept, add_doc, at, rng

from diagnoser import brief, evidence, issues, normalize, query, range_drafts, rebuild
from diagnoser import set_ranges as sr
from diagnoser.errors import UserError
from diagnoser.range_drafts import Draft
from diagnoser.scrub import Scrubber

ISSUE_B = "is-00bb22cc"
PREGNANT, MENOPAUSAL = "pregnant_trimester_2", "postmenopause"  # values from the owner's vocabularies
OTHER_UNIT = normalize.UNITS[OTHER][0]
SOURCE = {"kind": "reference", "body": CITE["body"], "source_year": CITE["source_year"], "changed": False}


@pytest.fixture
def ax(fx):
    """Profile pb (female, born 1981, synthetic) with an issue and a confirmed medication list, the settings confirmed."""
    put(fx, issues.REPORTED, stamp(30), "pb", issue_id=ISSUE_B, issue="Synthetic zindle ache", onset="2024")
    confirm_list(fx, profile="pb")
    confirm_settings(fx)
    return fx


@pytest.fixture
def vocab():
    """The owner's vocabularies are in the code since 26 Dec 2026; this only checks the values used here are theirs."""
    assert PREGNANT in sr.PREGNANCY_VALUES and MENOPAUSAL in sr.MENOPAUSE_VALUES


def context(fx) -> dict:
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    return evidence.context(fx.ctx.cache_db, fx.data_root, ISSUE_B, profile="pb", today=TODAY)


def shown(bundle: dict, test: str = TEST) -> list[dict]:
    """The `set_range` of each of the test's results in the bundle, oldest first."""
    (t,) = [t for t in bundle["labs"] if t["test"] == test]
    return [r["set_range"] for r in reversed(t["newest"])]


def stored(fx) -> list[tuple]:
    """(day, status, missing) of pb's verdicts as the owner's views read them, in lab row order."""
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return conn.execute("""SELECT v.day, v.status, v.missing FROM set_range_verdicts v JOIN profiles p USING (profile_id)
                               WHERE p.token = 'pb' ORDER BY v.lab_result_id""").fetchall()
    finally:
        conn.close()


def rows(fx, sql: str) -> list[list[str]]:
    return query.run_query(fx.ctx.cache_db, sql, Scrubber([]))[1]


@pytest.fixture
def born(ax):
    """Call it with the lines that stand for pb's synthetic `birth_year = 1981` in profiles.toml."""
    toml = ax.data_root / "private" / "profiles.toml"
    original = toml.read_text(encoding="utf-8")

    def write(lines: str) -> None:
        toml.write_text(original.replace("birth_year = 1981", lines), encoding="utf-8")

    return write


# ---- the verdict in `context` --------------------------------------------------------------------------------


def test_each_result_carries_its_verdict_and_the_ranges_source(ax):
    add_doc(ax, DOC_A, [("2024-03-10", 15.0), ("2024-06-10", 25.0), ("2024-09-10", 20.0)])
    accept(ax, rng("rg-0000000a", 10.0, 20.0, high_inclusive=False))
    b = context(ax)
    assert b["version"] == evidence.VERSION == 18 and b["set_range_note"] == evidence.SET_RANGE_NOTE
    bounds = {"low": 10.0, "low_inclusive": True, "high": 20.0, "high_inclusive": False}
    assert shown(b) == [{"status": s} | SOURCE | bounds for s in ("within", "above", "above")]  # 20 is outside "<20"
    assert "rg-0000000a" not in evidence.dump(b)

    sr.keep_printed(ax.data_root, "pb", "desktop", TEST, UNIT, ts=at(1))
    assert shown(context(ax)) == [{"status": "printed", "printed_reason": "kept_printed"}] * 3
    sr.keep_printed(ax.data_root, "pb", "desktop", TEST, UNIT, on=False, ts=at(2))
    sr.withdraw(ax.data_root, "pb", "desktop", "rg-0000000a", ts=at(3))
    assert shown(context(ax)) == [{"status": "printed", "printed_reason": "no_set_range"}] * 3


def test_a_numberless_range_and_the_owners_numbers_say_so(ax):
    add_doc(ax, DOC_A, [("2024-03-10", 15.0), ("2024-03-10", 15.0, {"loinc": OTHER, "unit_raw": OTHER_UNIT})])
    accept(ax, rng("rg-0000000a", None, None, kind="lab_established"))
    draft = Draft(f"rd-{OTHER}-synthetic", OTHER, OTHER_UNIT, 1.0, 10.0, **CITE)
    accept(ax, range_drafts.accepted(draft, high=12.0), minute=1)
    b = context(ax)
    assert shown(b) == [{"status": "printed", "printed_reason": "no_set_range"} | SOURCE | {"kind": "lab_established"}]
    assert shown(b, OTHER) == [{"status": "above", "low": 1.0, "low_inclusive": True, "high": 12.0, "high_inclusive": True}
                               | SOURCE | {"changed": True}]
    assert draft.draft_id not in evidence.dump(b)


def test_an_age_banded_range_carries_its_bounds_but_no_band_or_id(ax):
    """pb, born 1981: 33 or 34 in 2015, 42 or 43 in 2024, inside the band either way."""
    add_doc(ax, DOC_A, [("2015-09-10", 15.0), ("2024-09-10", 25.0)])
    draft = Draft(f"rd-{TEST}-synthetic-30-60", TEST, UNIT, 10.0, 20.0, age_min=30, age_max=60, **CITE)
    accept(ax, range_drafts.accepted(draft))
    b = context(ax)
    bounds = {"low": 10.0, "low_inclusive": True, "high": 20.0, "high_inclusive": True}
    assert shown(b) == [{"status": "within"} | SOURCE | bounds, {"status": "above"} | SOURCE | bounds]
    text = evidence.dump(b)
    assert draft.draft_id not in text and "age_min" not in text and "age_max" not in text


# ---- the owner's own verdicts --------------------------------------------------------------------------------


def test_agents_get_the_owners_own_verdicts_and_query_holds_no_birth_month(ax, run, born):
    """Two bands meet at 43. pb was born in 1981, so turned 43 in 2024: the owner's verdicts, which know the month,
    differ by it, and agents get them as they are (the owner's choice). `query` still reads the same whatever the
    month: the cache holds no birth month, and the verdicts can't be queried."""
    add_doc(ax, DOC_A, [("2023-09-15", 19.0), ("2024-02-10", 19.0), ("2024-09-15", 19.0), ("2025-09-15", 19.0)])
    accept(ax, rng("rg-0000000a", 10.0, 20.0, conditions={"age_max": 43}), minute=0)
    accept(ax, rng("rg-0000000b", 12.0, 18.0, conditions={"age_min": 43}), minute=1)
    tables = ("set_ranges", "events", "lab_results", "profiles", "documents", "meta")
    seen, owners = [], []
    for line in ("birth_year = 1981", "birth_year = 1981\nbirth_date = 1981-02-03", "birth_year = 1981\nbirth_date = 1981-11-20"):
        born(line)
        b = context(ax)
        outputs = [evidence.dump(b)]
        for table in tables:
            code, out, err = run(ax.ctx, "query", f"SELECT * FROM {table}", "--limit", "500")
            assert code == 0, err
            outputs.append(out)
        seen.append(outputs[1:])
        owners.append([s for _, s, _ in stored(ax)])
        assert [(s["status"], s.get("missing")) for s in shown(b)] == [
            (status, json.loads(missing) if missing else None) for _, status, missing in stored(ax)]
    assert owners == [["within", "cant_judge", "cant_judge", "above"],  # the year alone
                      ["within", "cant_judge", "above", "above"],  # February: the birth month itself can't be judged
                      ["within", "within", "within", "above"]]  # November: still 42 in September
    assert seen[0] == seen[1] == seen[2]


def test_with_only_a_birth_date_agents_still_get_the_owners_verdict(ax, born):
    """The Setup page sets `birth_date` alone: `person` shows its year, never the month."""
    add_doc(ax, DOC_A, [("2015-09-10", 15.0)])
    accept(ax, rng("rg-0000000a", conditions={"age_min": 30, "age_max": 60}))
    born("birth_date = 1981-02-03")
    b = context(ax)
    assert b["person"]["birth_year"] == 1981 and "1981-02" not in evidence.dump(b)
    assert [s for _, s, _ in stored(ax)] == ["within"]
    assert shown(b) == [{"status": "within"} | SOURCE | {"low": 10.0, "low_inclusive": True, "high": 20.0,
                                                          "high_inclusive": True}]


def test_a_test_with_a_pregnancy_range_is_judged_from_the_birth_year_alone(ax, born, vocab):
    """Beside a pregnancy-conditioned range, the age-banded one is judged again with no birth month and no band's
    bounds, so a run of the test's verdicts can't date a period."""
    add_doc(ax, DOC_A, [("2024-09-15", 19.0)])
    accept(ax, rng("rg-0000000a", 10.0, 20.0, conditions={"age_max": 43}), minute=0)
    accept(ax, rng("rg-0000000b", 12.0, 18.0, conditions={"age_min": 43, "pregnancy": PREGNANT}), minute=1)
    born("birth_year = 1981\nbirth_date = 1981-11-20")
    b = context(ax)
    assert [s for _, s, _ in stored(ax)] == ["within"]  # the owner's: still 42 in September
    (seen,) = shown(b)
    assert seen["status"] == "cant_judge" and "birth month" in seen["missing"] and "low" not in seen


def test_with_only_a_birth_date_a_test_judged_again_has_an_age(ax, born, vocab):
    """Beside a pregnancy range, an age band well clear of the reading is judged from the birth date's year."""
    add_doc(ax, DOC_A, [("2015-09-10", 15.0)])
    accept(ax, rng("rg-0000000a", conditions={"age_max": 60}), minute=0)
    accept(ax, rng("rg-0000000b", conditions={"age_min": 60, "pregnancy": PREGNANT}), minute=1)
    born("birth_date = 1981-02-03")
    assert shown(context(ax)) == [{"status": "within"} | SOURCE]


# ---- `brief show` in the set view ----------------------------------------------------------------------------


@pytest.mark.parametrize("lists", brief.LISTS)
def test_no_verdict_in_brief_show_dates_a_period(ax, run, vocab, monkeypatch, lists):
    """Two pregnancy or menopause ranges and an age-banded one: what `brief show` prints, live or saved, is the same
    with the owner's periods as without, whichever rows the set view lists, while the owner's own brief follows them."""
    monkeypatch.setattr(brief, "SET_VIEW_LISTS", lists)
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    high = {"flag": "H"}
    other = {"loinc": OTHER, "unit_raw": OTHER_UNIT, "analyte_raw": "Synthetic rate"} | high
    add_doc(ax, DOC_A, [("2023-10-01", 25.0, high)])
    add_doc(ax, DOC_B, [("2026-06-01", 5.0, other)])
    accept(ax, rng("rg-0000000a", 10.0, 20.0, conditions={"pregnancy": PREGNANT}), minute=0)
    accept(ax, rng("rg-0000000b", 6.0, 10.0, loinc=OTHER, unit=OTHER_UNIT, conditions={"menopause": MENOPAUSAL}), minute=1)

    def outputs() -> tuple[list[str], list[str]]:
        rebuild.run_rebuild(ax.ctx, ax.cfg)
        brief.render(ax.cfg, ax.ctx.cache_db, "pb", TODAY, view="set")
        texts = []
        for argv in (["--view", "set"], [TODAY]):
            code, out, err = run(ax.ctx, "brief", "show", "pb", *argv)
            assert code == 0, err
            texts.append(out)
        mine = brief.current(ax.data_root, ax.ctx.cache_db, "pb", TODAY, view="set")
        return texts, [r["verdict"] for r in mine["sections"]["labs"]["rows"]]

    before, owners_before = outputs()
    sr.set_condition(ax.data_root, "pb", "desktop", "pregnancy", PREGNANT, "2023-07", "month", "2024-03", "month", ts=at(3))
    sr.set_condition(ax.data_root, "pb", "desktop", "menopause", MENOPAUSAL, "2025", "year", ts=at(4))
    after, owners_after = outputs()
    assert sorted(owners_after) == ["above", "below"] and owners_before != owners_after  # the owner's follow the periods
    assert after == before
    for text in after:
        rows_ = json.loads(text)["sections"]["labs"]["rows"]
        assert {r["verdict"] for r in rows_} <= {"cant_judge"} and (rows_ or lists == "set")
        assert PREGNANT not in text and MENOPAUSAL not in text and "2023-07" not in text and "2024-03" not in text


def test_the_line_counting_results_outside_the_set_range_alone_never_dates_a_period(ax, run, vocab, monkeypatch):
    """Inside the lab's range, above a pregnancy range: the owner's brief counts it once the period is set; what agents get,
    live or saved, takes its count from `for_agents` and is the same with the period as without."""
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    add_doc(ax, DOC_A, [("2023-10-01", 25.0, {"ref_low": 5.0, "ref_high": 30.0, "ref_text": "5-30"})])
    accept(ax, rng("rg-0000000a", 10.0, 20.0, conditions={"pregnancy": PREGNANT}), minute=0)

    def outputs() -> tuple[list[str], str | None]:
        rebuild.run_rebuild(ax.ctx, ax.cfg)
        brief.render(ax.cfg, ax.ctx.cache_db, "pb", TODAY, view="set")
        texts = []
        for argv in (["--view", "set"], [TODAY]):
            code, out, err = run(ax.ctx, "brief", "show", "pb", *argv)
            assert code == 0, err
            texts.append(out)
        return texts, brief.current(ax.data_root, ax.ctx.cache_db, "pb", TODAY, view="set")["sections"]["labs"]["outside_set"]

    before, owners_before = outputs()
    sr.set_condition(ax.data_root, "pb", "desktop", "pregnancy", PREGNANT, "2023-07", "month", "2024-03", "month", ts=at(3))
    after, owners_after = outputs()
    assert owners_before is None and owners_after == "1 result is outside the set range but not the lab's; it is on Trends."
    assert after == before and all(json.loads(t)["sections"]["labs"]["outside_set"] is None for t in after)


def test_brief_show_hides_the_bounds_of_a_band_it_judges_again(ax, run, vocab):
    add_doc(ax, DOC_A, [("2015-09-10", 25.0, {"flag": "H", "unit_raw": UNIT})])
    accept(ax, rng("rg-0000000a", 10.0, 20.0, conditions={"age_max": 60}), minute=0)
    accept(ax, rng("rg-0000000b", conditions={"age_min": 60, "pregnancy": PREGNANT}), minute=1)
    rebuild.run_rebuild(ax.ctx, ax.cfg)
    code, out, err = run(ax.ctx, "brief", "show", "pb", "--view", "set")
    assert code == 0, err
    (row,) = json.loads(out)["sections"]["labs"]["rows"]
    assert (row["range"], row["flag"], row["verdict"]) == ("S1", "above set range (lab: H)", "above")


# ---- no pregnancy or menopause -------------------------------------------------------------------------------


def test_pregnancy_and_menopause_never_reach_context_or_query(ax, run, vocab):
    """A range conditioned on either is never settled for agents, whatever periods the owner entered: the bundle is
    the same with the periods as without, while the owner's verdicts follow them."""
    add_doc(ax, DOC_A, [("2023-01-10", 15.0), ("2023-10-01", 15.0), ("2024-06-01", 15.0)])
    add_doc(ax, DOC_B, [("2024-06-01", 5.0, {"loinc": OTHER, "unit_raw": OTHER_UNIT}),
                        ("2026-06-01", 5.0, {"loinc": OTHER, "unit_raw": OTHER_UNIT})])
    accept(ax, rng("rg-0000000a", conditions={"pregnancy": PREGNANT}), minute=0)
    accept(ax, rng("rg-0000000b", 1.0, 10.0, loinc=OTHER, unit=OTHER_UNIT, conditions={"menopause": MENOPAUSAL}), minute=1)
    accept(ax, rng("rg-0000000c", 1.0, 10.0, loinc=OTHER, unit=OTHER_UNIT, conditions={"sex": "male"}), minute=2)
    before = context(ax)
    assert all(s == "cant_judge" for _, s, _ in stored(ax))
    sr.set_condition(ax.data_root, "pb", "desktop", "pregnancy", PREGNANT, "2023-07", "month", "2024-03", "month", ts=at(3))
    sr.set_condition(ax.data_root, "pb", "desktop", "menopause", MENOPAUSAL, "2025", "year", ts=at(4))
    after = context(ax)
    assert [s for _, s, _ in stored(ax)] == ["cant_judge", "within", "cant_judge", "cant_judge", "within"]  # the owner's
    assert after == before
    assert shown(after) == [{"status": "cant_judge", "missing": ["pregnancy"]}] * 3
    assert shown(after, OTHER) == [{"status": "cant_judge", "missing": ["menopause"]}] * 2
    outputs = [evidence.dump(after)]
    for table in ("set_ranges", "events", "lab_results", "profiles"):
        code, out, err = run(ax.ctx, "query", f"SELECT * FROM {table}", "--limit", "500")
        assert code == 0, err
        outputs.append(out)
    for text in outputs:
        assert PREGNANT not in text and MENOPAUSAL not in text and "2023-07" not in text and "2024-03-" not in text
    # the conditioned ranges aren't copied; the male range is, with no condition hidden
    assert rows(ax, "SELECT range_id, sex FROM set_ranges") == [["rg-0000000c", "male"]]
    assert rows(ax, "SELECT count(*) FROM set_ranges WHERE pregnancy IS NOT NULL OR menopause IS NOT NULL") == [["0"]]


@pytest.mark.parametrize("table", ["set_range_verdicts", "range_conditions", "set_range_printed"])
def test_the_verdicts_periods_and_kept_tests_cant_be_queried(ax, run, vocab, table):
    add_doc(ax, DOC_A, [("2024-06-01", 15.0)])
    accept(ax, rng())
    sr.keep_printed(ax.data_root, "pb", "desktop", OTHER, OTHER_UNIT, ts=at(1))
    sr.set_condition(ax.data_root, "pb", "desktop", "pregnancy", PREGNANT, "2023-07", "month", ts=at(2))
    rebuild.run_rebuild(ax.ctx, ax.cfg)
    conn = sqlite3.connect(ax.ctx.cache_db)
    assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] >= 1  # the cache holds it
    conn.close()
    assert table not in query.READABLE
    for sql in (f"SELECT * FROM {table}", f"SELECT count(*) FROM {table}",
                f"SELECT profile_id FROM {table} FULL JOIN (SELECT NULL AS profile_id WHERE 0) x USING (profile_id)"):
        code, out, _ = run(ax.ctx, "query", sql)
        assert code == 2 and out == "", sql


def test_every_set_range_decision_is_one_kind_to_agents(ax, vocab):
    """A period's event would date it; with one kind for all six, it reads as any other decision."""
    root = ax.data_root
    sr.accept(root, "pb", "desktop", rng(), ts=at(0))
    sr.withdraw(root, "pb", "desktop", "rg-0000000a", ts=at(1))
    sr.keep_printed(root, "pb", "desktop", TEST, UNIT, ts=at(2))
    period = sr.set_condition(root, "pb", "desktop", "pregnancy", PREGNANT, "2023-07", "month", ts=at(3))
    sr.remove_condition(root, "pb", "desktop", period["id"], ts=at(4))
    sr.set_fasting(root, "pb", "desktop", DOC_A, "2024-09-15", True, ts=at(5))
    rebuild.run_rebuild(ax.ctx, ax.cfg)
    kinds = rows(ax, "SELECT kind, count(*) FROM events GROUP BY kind")
    assert [query.SET_RANGE_DECISION, "6"] in kinds
    assert not {k for k, _ in kinds} & set(sr.EVENT_KINDS)
    assert rows(ax, f"SELECT count(*) FROM events WHERE ts = '{at(3)}'") == [["1"]]  # still there, as one of six


# ---- `set_ranges` in `query` ---------------------------------------------------------------------------------


def test_agents_read_the_accepted_ranges(ax):
    draft = Draft(f"rd-{TEST}-synthetic-30-60", TEST, UNIT, 10.0, 20.0, age_min=30, age_max=60, **CITE)
    accept(ax, range_drafts.accepted(draft))
    accept(ax, rng("rg-0000000b", 1.0, 10.0, loinc=OTHER, unit=OTHER_UNIT, conditions={"fasting": True}), minute=1)
    rebuild.run_rebuild(ax.ctx, ax.cfg)
    assert rows(ax, "SELECT range_id, low, high, age_min, age_max, fasting, body, source_year, based_on, changed FROM set_ranges "
                    "ORDER BY range_id") == [
        ["rd-1759-0-synthetic-30-60", "10.0", "20.0", "30", "60", "", "Synthetic Body", "2024", "rd-1759-0-synthetic-30-60", "0"],
        ["rg-0000000b", "1.0", "10.0", "", "", "1", "Synthetic Body", "2024", "", "0"],
    ]
    assert rows(ax, "SELECT count(*) FROM set_ranges WHERE accepted_at IS NOT NULL OR event_id IS NOT NULL OR draft_hash IS NOT NULL") == [["0"]]


def test_every_set_ranges_column_is_readable_or_left_out_by_name(ax):
    """A new column stays unreadable until someone puts it in one of the two lists."""
    rebuild.run_rebuild(ax.ctx, ax.cfg)
    conn = sqlite3.connect(ax.ctx.cache_db)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(set_ranges)")}
    conn.close()
    assert cols - set(query.READABLE["set_ranges"]) == {"pregnancy", "menopause", "accepted_at", "event_id", "draft_hash"}
    assert set(query.READABLE["set_ranges"]) <= cols


# ---- versions and older caches -------------------------------------------------------------------------------


def test_the_bundle_version_and_the_layout_rebuild_writes_agree():
    assert evidence.VERSION == 18
    assert evidence.SCHEMA_VERSION == rebuild.SCHEMA_VERSION


def test_a_cache_from_before_set_ranges_still_gives_a_valid_bundle(ax, run):
    add_doc(ax, DOC_A, [("2024-09-10", 15.0)])
    accept(ax, rng())
    assert shown(context(ax)) == [{"status": "within"} | SOURCE | {"low": 10.0, "low_inclusive": True, "high": 20.0,
                                                                    "high_inclusive": True}]
    conn = sqlite3.connect(ax.ctx.cache_db)
    for table in ("set_range_verdicts", "set_ranges", "set_range_printed", "range_conditions"):
        conn.execute(f"DROP TABLE {table}")
    conn.execute("UPDATE meta SET value = 'm1.4-planned' WHERE key = 'schema_version'")
    conn.commit()
    with pytest.raises(UserError, match="rebuild"):  # `context` asks for a rebuild first, as before
        evidence.context(ax.ctx.cache_db, ax.data_root, ISSUE_B, profile="pb", today=TODAY)
    (pid,) = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pb'").fetchone()
    b = evidence.build(conn, ax.data_root, pid, "pb", ISSUE_B, TODAY)  # as `record-differential` and `literature` build it
    conn.close()
    assert shown(b) == [{"status": "printed", "printed_reason": "no_set_range"}]
    assert b["version"] == 18 and b["context_hash"] == evidence.context_hash(b)
    code, out, _ = run(ax.ctx, "query", "SELECT * FROM set_ranges")
    assert code == 2 and out == ""
