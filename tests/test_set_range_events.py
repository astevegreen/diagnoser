"""My set range, the owner's decisions (PLAN §6.5, M2): the events the page writes, their replay into the cache,
the verdicts, the fasting marks and the stale guard. Synthetic numbers and documents only: no range here is a real
reference range, and the pregnancy and menopause values are made up ("p-1", "m-1")."""

import ast
import json
import sqlite3
from pathlib import Path

import pytest
from dx_scenario import ISSUE, TODAY, scenario

from diagnoser import evidence, events, normalize, range_drafts, rebuild
from diagnoser import set_ranges as sr
from diagnoser.cli import build_parser
from diagnoser.errors import UserError
from diagnoser.range_drafts import Draft

TEST = "1759-0"  # any code in the unit table; the numbers below are made up, far from any real range
UNIT = normalize.UNITS[TEST][0]
OTHER = "4537-7"
DOC_A, DOC_B, DOC_C = "aa00000000000001", "aa00000000000002", "aa00000000000003"
CITE = {"body": "Synthetic Body", "document": "Synthetic guidance", "source_year": 2024}
SRC = Path(sr.__file__).parent


def rng(range_id="rg-0000000a", low=10.0, high=20.0, **over):
    return {"range_id": range_id, "loinc": TEST, "unit": UNIT, "low": low, "high": high, "kind": "reference",
            "conditions": over.pop("conditions", {}), **CITE, **over}


def event_of(r: dict) -> dict:
    """A range's fields as its accepted event holds them: its kind as `range_kind`."""
    return {("range_kind" if k == "kind" else k): v for k, v in r.items() if k != "kind"} | {"range_kind": r["kind"]}


def at(minute: int) -> str:
    return f"2026-12-01T10:{minute:02d}:00Z"


def add_doc(fx, doc_id, rows, profile="pb", doc_date="2024-09-15"):
    """A verified lab document of synthetic results: rows are (collected_at, value) or (collected_at, value, extra)."""
    folder = fx.data_root / "verified" / profile
    folder.mkdir(parents=True, exist_ok=True)
    items = []
    for row in rows:
        day, value, extra = (*row, {})[:3]
        item = {"page": 1, "analyte_raw": "Synthetic ratio", "loinc": TEST, "value_raw": str(value), "value_num": value, "unit_raw": UNIT}
        items.append(item | ({"collected_at": day} if day else {}) | extra)
    doc = {"doc_id": doc_id, "source_kind": "digital", "doc_type": "lab_report", "doc_date": doc_date, "pages": 1, "quality": "good",
           "revision": 1, "machine": "desktop", "extractor_version": "fixture", "verified_at": "2025-01-01T00:00:00Z", "lab_results": items}
    (folder / f"{doc_id}.json").write_text(json.dumps(doc), encoding="utf-8")


class _Conn(sqlite3.Connection):
    counts: dict


def build(fx) -> _Conn:
    """The cache, built in memory from the fixture's files, with rebuild's counts."""
    conn = sqlite3.connect(":memory:", factory=_Conn)
    conn.counts = rebuild.build(conn, fx.data_root)
    conn.row_factory = sqlite3.Row
    return conn


def verdicts(conn, profile="pb"):
    """(day, value, status, range_id, missing, printed_reason) per judged row, by id."""
    return [tuple(r) for r in conn.execute(
        """SELECT v.day, l.value_num, v.status, v.range_id, v.missing, v.printed_reason FROM set_range_verdicts v
           JOIN lab_results l ON l.id = v.lab_result_id JOIN profiles p ON p.profile_id = v.profile_id
           WHERE p.token = ? ORDER BY l.id""", (profile,))]


def accept(fx, r, profile="pb", minute=0):
    return sr.accept(fx.data_root, profile, "desktop", r, ts=at(minute))


@pytest.fixture
def owner_words(monkeypatch):
    """Synthetic stand-ins for the owner's vocabularies, which the code holds empty."""
    monkeypatch.setattr(sr, "PREGNANCY_VALUES", ("p-1",))
    monkeypatch.setattr(sr, "MENOPAUSE_VALUES", ("m-1",))


@pytest.fixture
def pb(fx):
    """Profile pb (female, synthetic) with one synthetic result of 15 on 2024-09-15."""
    add_doc(fx, DOC_A, [("2024-09-15", 15.0)])
    return fx


# ---- the writers ---------------------------------------------------------------------------------------------


def test_each_writer_writes_one_event_of_its_kind(fx, owner_words):
    root = fx.data_root
    sr.accept(root, "pb", "desktop", rng(), ts=at(0))
    sr.withdraw(root, "pb", "desktop", "rg-0000000a", ts=at(1))
    sr.keep_printed(root, "pb", "desktop", TEST, UNIT, ts=at(2))
    period = sr.set_condition(root, "pb", "desktop", "pregnancy", "p-1", "2024-03", "month", ts=at(3))
    sr.remove_condition(root, "pb", "desktop", period["id"], ts=at(4))
    sr.set_fasting(root, "pb", "desktop", DOC_A, "2024-09-15", None, ts=at(5))
    written = [ev for _, ev in events.read(root, sr.EVENT_KINDS, "pb")]
    assert [ev["kind"] for ev in written] == list(sr.EVENT_KINDS)
    accepted = written[0]
    assert (accepted["kind"], accepted["range_kind"]) == (sr.ACCEPTED, "reference")  # the event's kind, and the range's
    assert {k: accepted[k] for k in (*sr.RANGE_KEYS, "range_kind") if k != "kind"} == event_of(rng()) | {
        "based_on": None, "draft_hash": None, "low_inclusive": True, "high_inclusive": True, "source_url": "", "changed": False,
        "conditions": dict.fromkeys(sr.CONDITION_KEYS)}
    assert written[2]["on"] is True
    assert {k: written[3].get(k) for k in ("variable", "value", "start", "start_precision", "end")} == {
        "variable": "pregnancy", "value": "p-1", "start": "2024-03", "start_precision": "month", "end": None}
    assert written[4]["target"] == period["id"]
    assert "fasting" in written[5] and written[5]["fasting"] is None  # a cleared mark says so, it isn't left out
    assert events.read(root, sr.EVENT_KINDS, "pa") == []


@pytest.mark.parametrize("change", [
    {"range_id": "r1"}, {"range_id": "rd-4537-7-other"}, {"loinc": "1759-1"}, {"unit": "mg/dL"}, {"low": 30.0},
    {"low": "10"}, {"low": float("nan")}, {"low": 20.0, "low_inclusive": False}, {"low": None, "high": None},
    {"kind": "guess"}, {"kind": "method_dependent"}, {"low_inclusive": 1}, {"changed": "yes"},
    {"conditions": {"pregnancy": "p-1"}}, {"conditions": {"sex": "M"}}, {"conditions": {"age_min": 50, "age_max": 40}},
    {"conditions": {"age_min": 40.5}}, {"conditions": {"fasting": 1}}, {"conditions": {"cycle": "c-1"}},
    {"body": ""}, {"body": "two\nlines"}, {"document": None}, {"source_year": 0}, {"source_year": "2024"},
    {"source_url": "ftp://example.org/x"}, {"note": "an unknown key"},
    {"based_on": "rd-4537-7-other", "draft_hash": "0" * 16}, {"based_on": "rd-1759-0-synthetic"},
    {"draft_hash": "0" * 16}, {"range_id": "rd-1759-0-synthetic"},
])
def test_a_range_that_doesnt_fit_is_refused_and_nothing_is_written(fx, change):
    with pytest.raises(UserError):
        accept(fx, rng() | change)
    assert events.read(fx.data_root, sr.EVENT_KINDS) == []


def test_a_male_range_cant_be_conditioned_on_pregnancy(fx, owner_words):
    accept(fx, rng("rg-0000000b", conditions={"pregnancy": "p-1"}))  # the owner's word, once there is one
    with pytest.raises(UserError, match="male"):
        accept(fx, rng("rg-0000000c", 30.0, 40.0, conditions={"sex": "male", "menopause": "m-1"}))


@pytest.mark.parametrize("write", [
    lambda root: sr.accept(root, "../pb", "desktop", rng()),
    lambda root: sr.withdraw(root, "pb", "desktop", "rg-xyz"),
    lambda root: sr.keep_printed(root, "pb", "desktop", TEST, "mg/dL"),
    lambda root: sr.keep_printed(root, "pb", "desktop", "1759-1", UNIT),
    lambda root: sr.keep_printed(root, "pb", "desktop", TEST, UNIT, on="yes"),
    lambda root: sr.set_condition(root, "pb", "desktop", "pregnancy", "p-1", "2024-03", "month"),  # the vocabulary is empty
    lambda root: sr.remove_condition(root, "pb", "desktop", "period-1"),
    lambda root: sr.set_fasting(root, "pb", "desktop", "not-a-doc-id", "2024-09-15", True),
    lambda root: sr.set_fasting(root, "pb", "desktop", DOC_A, "2024-13-01", True),
    lambda root: sr.set_fasting(root, "pb", "desktop", DOC_A, "2024-09-15", 1),
    lambda root: sr.set_fasting(root, "pb", "desktop", DOC_A, "2024-09-15", "yes"),
])
def test_each_writer_refuses_what_doesnt_fit(fx, write):
    with pytest.raises(UserError):
        write(fx.data_root)
    assert events.read(fx.data_root, sr.EVENT_KINDS) == []


@pytest.mark.parametrize("args", [
    ("cycle", "p-1", "2024-03", "month"),
    ("pregnancy", "p-2", "2024-03", "month"),
    ("pregnancy", "p-1", None, "unknown"),  # a period needs its start
    ("pregnancy", "p-1", "2024-03-15", "month"),
    ("pregnancy", "p-1", "2024-02-30", "day"),
    ("pregnancy", "p-1", "2024-03", "month", "2023", "year"),  # ends before it starts
    ("pregnancy", "p-1", "2024-03", "month", "2024-06"),  # an end needs its precision
])
def test_a_period_that_doesnt_fit_is_refused(fx, owner_words, args):
    with pytest.raises(UserError):
        sr.set_condition(fx.data_root, "pb", "desktop", *args)
    assert events.read(fx.data_root, sr.EVENT_KINDS) == []


def test_a_period_may_end_on_a_day_nobody_knows(fx, owner_words):
    ev = sr.set_condition(fx.data_root, "pb", "desktop", "menopause", "m-1", "2020", "year", None, "unknown")
    assert (ev["end_precision"], "end" in ev) == ("unknown", False)
    p = sr.check_period(ev, write=False)
    assert sr.period_bounds(p) == ("2020-01-01", "2020-12-31", "0000-01-01", "9999-12-31")  # never surely covers a day


# ---- overlaps ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("a, b, expected", [
    ({}, {}, True),
    ({"age_min": 40, "age_max": 50}, {"age_min": 50}, False),
    ({"age_min": 40, "age_max": 50}, {"age_min": 45, "age_max": 60}, True),
    ({"age_max": 18}, {"age_min": 18}, False),
    ({"sex": "female"}, {"sex": "male"}, False),
    ({"sex": "female"}, {}, True),
    ({"sex": "male"}, {"pregnancy": "p-1"}, False),
    ({"pregnancy": "p-1"}, {}, True),
    ({"menopause": "m-1"}, {"menopause": "m-2"}, False),
    ({"fasting": True}, {"fasting": False}, False),
    ({"fasting": True}, {}, True),
])
def test_two_ranges_overlap_when_one_reading_could_take_both(a, b, expected):
    one = sr.check_range(rng("rg-0000000a", conditions=a), write=False)
    two = sr.check_range(rng("rg-0000000b", conditions=b), write=False)
    assert sr.overlaps(one, two) is expected and sr.overlaps(two, one) is expected
    assert not sr.overlaps(one, two | {"loinc": OTHER})


def test_accepting_an_overlap_is_refused_until_the_other_is_withdrawn(fx):
    accept(fx, rng("rg-0000000a"), minute=0)
    with pytest.raises(UserError, match="rg-0000000a"):
        accept(fx, rng("rg-0000000b", 30.0, 40.0), minute=1)
    accept(fx, rng("rg-0000000a", 11.0, 19.0), minute=2)  # re-accepting the same range replaces it
    accept(fx, rng("rg-0000000b", 30.0, 40.0, loinc=OTHER, unit=normalize.UNITS[OTHER][0]), minute=3)  # another test
    accept(fx, rng("rg-0000000c", 30.0, 40.0), profile="pa", minute=4)  # the other profile holds its own ranges
    sr.withdraw(fx.data_root, "pb", "desktop", "rg-0000000a", ts=at(5))
    accept(fx, rng("rg-0000000d", 30.0, 40.0), minute=6)
    assert sorted(sr.decisions_now(fx.data_root, "pb").ranges) == ["rg-0000000b", "rg-0000000d"]


# ---- the replay into the cache -------------------------------------------------------------------------------


def test_the_last_event_wins_and_withdraw_falls_back_to_the_printed_range(pb):
    accept(pb, rng("rg-0000000a", 10.0, 20.0), minute=0)
    accept(pb, rng("rg-0000000a", 1.0, 5.0), minute=1)
    conn = build(pb)
    (row,) = conn.execute("SELECT * FROM set_ranges").fetchall()
    assert (row["range_id"], row["low"], row["high"], row["unit_std"], row["accepted_at"]) == ("rg-0000000a", 1.0, 5.0, UNIT, at(1))
    assert verdicts(conn) == [("2024-09-15", 15.0, "above", "rg-0000000a", None, None)]
    sr.withdraw(pb.data_root, "pb", "desktop", "rg-0000000a", ts=at(2))
    conn = build(pb)
    assert conn.execute("SELECT COUNT(*) FROM set_ranges").fetchone()[0] == 0
    assert verdicts(conn) == [("2024-09-15", 15.0, "printed", None, None, "no_set_range")]
    accept(pb, rng("rg-0000000a", 10.0, 20.0), minute=3)  # accepted again after the withdrawal
    assert verdicts(build(pb)) == [("2024-09-15", 15.0, "within", "rg-0000000a", None, None)]


def test_the_latest_event_wins_whichever_machine_wrote_it(pb):
    sr.accept(pb.data_root, "pb", "laptop", rng("rg-0000000a", 1.0, 5.0), ts=at(1))
    sr.accept(pb.data_root, "pb", "desktop", rng("rg-0000000a", 10.0, 20.0), ts=at(0))
    assert verdicts(build(pb))[0][2:4] == ("above", "rg-0000000a")


def test_a_replaced_range_is_judged_again_at_the_next_rebuild(pb):
    draft = Draft("rd-1759-0-synthetic", TEST, UNIT, 10.0, 20.0, **CITE)
    accept(pb, range_drafts.accepted(draft), minute=0)
    rebuild.run_rebuild(pb.ctx, pb.cfg)
    db = sqlite3.connect(pb.ctx.cache_db)
    db.row_factory = sqlite3.Row
    assert verdicts(db) == [("2024-09-15", 15.0, "within", "rd-1759-0-synthetic", None, None)]
    assert not sr.stale(db, pb.data_root, ["pa", "pb"])
    accept(pb, range_drafts.accepted(draft, high=12.0), minute=1)  # the owner changes the draft's numbers
    assert verdicts(db)[0][2] == "within" and sr.stale(db, pb.data_root, ["pb"])  # the cache keeps the old verdict until...
    db.close()
    rebuild.run_rebuild(pb.ctx, pb.cfg)
    db = sqlite3.connect(pb.ctx.cache_db)
    db.row_factory = sqlite3.Row
    assert verdicts(db) == [("2024-09-15", 15.0, "above", "rd-1759-0-synthetic", None, None)]  # ...the rebuild
    (row,) = db.execute("SELECT based_on, draft_hash, changed, high FROM set_ranges").fetchall()
    assert tuple(row) == ("rd-1759-0-synthetic", range_drafts.draft_hash(draft), 1, 12.0)
    assert not sr.stale(db, pb.data_root, ["pb"])
    db.close()


def test_a_test_kept_on_the_printed_range(pb):
    accept(pb, rng(), minute=0)
    sr.keep_printed(pb.data_root, "pb", "desktop", TEST, UNIT, ts=at(1))
    conn = build(pb)
    assert [tuple(r) for r in conn.execute("SELECT loinc, unit_std FROM set_range_printed")] == [(TEST, UNIT)]
    assert verdicts(conn)[0][2:] == ("printed", None, None, "kept_printed")
    sr.keep_printed(pb.data_root, "pb", "desktop", TEST, UNIT, on=False, ts=at(2))
    conn = build(pb)
    assert conn.execute("SELECT COUNT(*) FROM set_range_printed").fetchone()[0] == 0
    assert verdicts(conn)[0][2:4] == ("within", "rg-0000000a")


def test_condition_periods_with_month_and_year_precision(fx, owner_words):
    days = ["2023-07-15", "2023-10-01", "2024-03-01", "2025-02-01"]
    add_doc(fx, DOC_A, [(d, 15.0) for d in days])
    accept(fx, rng("rg-0000000a", conditions={"pregnancy": "p-1"}), minute=0)
    # began some day in July 2023 (month precision) and ended some day in 2024 (year precision)
    period = sr.set_condition(fx.data_root, "pb", "desktop", "pregnancy", "p-1", "2023-07", "month", "2024", "year", ts=at(1))
    sr.set_condition(fx.data_root, "pb", "desktop", "menopause", "m-1", "2025", "year", ts=at(2))  # open: runs to now
    conn = build(fx)
    assert [tuple(r) for r in conn.execute(
        "SELECT variable, value, start_first, start_last, end_first, end_last FROM range_conditions ORDER BY variable DESC")] == [
        ("pregnancy", "p-1", "2023-07-01", "2023-07-31", "2024-01-01", "2024-12-31"),
        ("menopause", "m-1", "2025-01-01", "2025-12-31", None, None)]
    cant = (None, "cant_judge", None, '["pregnancy"]', None)
    assert [v[0:1] + (None,) + v[2:] for v in verdicts(conn)] == [
        ("2023-07-15", *cant),  # may not have begun
        ("2023-10-01", None, "within", "rg-0000000a", None, None),  # surely within the period
        ("2024-03-01", *cant),  # may have ended
        ("2025-02-01", *cant),  # no period covers it
    ]
    sr.remove_condition(fx.data_root, "pb", "desktop", period["id"], ts=at(3))
    conn = build(fx)
    assert [r[0] for r in conn.execute("SELECT variable FROM range_conditions")] == ["menopause"]
    assert verdicts(conn)[1][2] == "cant_judge"


def test_a_removal_counts_whichever_event_replays_first():
    period = {"id": "ev-00000001", "ts": at(2), "kind": sr.CONDITION_SET, "variable": "pregnancy", "value": "p-1",
              "start": "2024", "start_precision": "year"}
    removal = {"id": "ev-00000002", "ts": at(1), "kind": sr.CONDITION_REMOVED, "target": "ev-00000001"}
    assert sr.replay([removal, period]).periods == {}
    assert sr.replay([period]).periods["ev-00000001"]["value"] == "p-1"  # the replay keeps a value it no longer offers


def test_fasting_marks_fill_the_lab_rows(fx):
    add_doc(fx, DOC_A, [("2024-09-15T08:10:00Z", 15.0), ("2024-09-15", 16.0), ("2024-09-16", 17.0)])
    add_doc(fx, DOC_B, [("2024-09-15", 18.0), (None, 19.0, {"fasting": 0})], doc_date="2024-09-20")  # no time: the document's date
    accept(fx, rng(conditions={"fasting": True}), minute=0)

    def fasting(conn):
        return [r[0] for r in conn.execute("SELECT fasting FROM lab_results l JOIN documents d USING (doc_id) WHERE d.profile_id = 2 ORDER BY l.id")]

    conn = build(fx)
    assert fasting(conn) == [None, None, None, None, 0]  # nothing marked: the record's own value stands
    assert [v[2] for v in verdicts(conn)] == ["cant_judge", "cant_judge", "cant_judge", "cant_judge", "printed"]
    sr.set_fasting(fx.data_root, "pb", "desktop", DOC_A, "2024-09-15", True, ts=at(1))
    sr.set_fasting(fx.data_root, "pb", "desktop", DOC_B, "2024-09-20", True, ts=at(2))  # the mark wins over the record
    sr.set_fasting(fx.data_root, "pa", "desktop", DOC_A, "2024-09-16", True, ts=at(3))  # another profile's mark: not its draw
    conn = build(fx)
    assert fasting(conn) == [1, 1, None, None, 1]
    assert conn.counts["set_range_fasting_marked"] == 3
    assert [v[2] for v in verdicts(conn)] == ["within", "within", "cant_judge", "cant_judge", "within"]
    sr.set_fasting(fx.data_root, "pb", "desktop", DOC_A, "2024-09-15", False, ts=at(4))
    sr.set_fasting(fx.data_root, "pb", "desktop", DOC_B, "2024-09-20", None, ts=at(5))  # cleared: the record's 0 is back
    conn = build(fx)
    assert fasting(conn) == [0, 0, None, None, 0]
    assert [v[2] for v in verdicts(conn)] == ["printed", "printed", "cant_judge", "cant_judge", "printed"]


def test_only_canonical_rows_are_judged(fx):
    add_doc(fx, DOC_A, [("2024-09-15", 15.0)])
    add_doc(fx, DOC_B, [("2024-09-15", 15.0)])  # the same result again: a copy
    conn = build(fx)
    canonical = [r[0] for r in conn.execute("SELECT id FROM lab_results WHERE duplicate_of IS NULL ORDER BY id")]
    assert conn.execute("SELECT COUNT(*) FROM lab_results WHERE duplicate_of IS NOT NULL").fetchone()[0] == 1
    assert [r[0] for r in conn.execute("SELECT lab_result_id FROM set_range_verdicts ORDER BY lab_result_id")] == canonical
    assert conn.counts["set_range_verdicts"] == len(canonical)


def test_the_birth_date_is_read_to_the_month(fx):
    add_doc(fx, DOC_A, [("2024-09-15", 15.0)])  # pb, born 1981: 42 or 43 that day from the year alone
    accept(fx, rng("rg-0000000a", conditions={"age_min": 43}), minute=0)
    assert verdicts(build(fx))[0][2:5] == ("cant_judge", None, '["birth month"]')
    toml = fx.data_root / "private" / "profiles.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("birth_year = 1981", "birth_year = 1981\nbirth_date = 1981-02-03"),
                    encoding="utf-8")
    assert verdicts(build(fx))[0][2:4] == ("within", "rg-0000000a")  # 43 by then


def test_a_changed_standard_unit_marks_the_range_and_never_converts(pb, monkeypatch):
    accept(pb, rng(), minute=0)
    monkeypatch.setitem(normalize.UNITS, TEST, ("{synthetic}", {UNIT.lower(): 1.0}))
    conn = build(pb)
    assert [tuple(r) for r in conn.execute("SELECT unit_std, low, high FROM set_ranges")] == [(UNIT, 10.0, 20.0)]
    assert verdicts(conn)[0][2:] == ("printed", None, None, "unit_changed")


def test_a_malformed_event_is_left_out_and_counted(pb):
    folder = pb.data_root / "events" / "pb" / "2026-12"
    folder.mkdir(parents=True)
    bad = [
        {"id": "ev-00000001", "ts": at(0), "kind": sr.ACCEPTED, **event_of(rng(low=30.0))},  # low above high
        {"ts": at(1), "kind": sr.ACCEPTED, **event_of(rng())},  # no id
        {"id": "ev-00000003", "ts": at(2), "kind": sr.WITHDRAWN, "range_id": "nonsense"},
        {"id": "ev-00000004", "ts": at(3), "kind": sr.PRINTED_KEPT, "loinc": TEST, "unit": UNIT, "on": "yes"},
        {"id": "ev-00000005", "ts": at(4), "kind": sr.CONDITION_SET, "variable": "cycle", "value": "c-1", "start": "2024", "start_precision": "year"},
        {"id": "ev-00000006", "ts": at(5), "kind": sr.FASTING_SET, "doc_id": DOC_A, "day": "2024-09-15"},  # no mark at all
    ]
    (folder / "desktop-2026-12-01.jsonl").write_text("".join(json.dumps(e) + "\n" for e in bad), encoding="utf-8")
    conn = build(pb)
    assert conn.counts["set_range_events_skipped"] == len(bad)
    assert all(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0 for t in ("set_ranges", "set_range_printed", "range_conditions"))
    assert verdicts(conn)[0][2:] == ("printed", None, None, "no_set_range")


def test_rebuild_is_idempotent(pb, owner_words):
    add_doc(pb, DOC_B, [("2024-09-16", 15.0), ("2023-10-01", 11.0)])
    accept(pb, rng("rg-0000000a", conditions={"fasting": True}), minute=0)
    accept(pb, rng("rg-0000000b", 12.0, 14.0, conditions={"pregnancy": "p-1", "fasting": False}, low_inclusive=False), minute=1)
    sr.keep_printed(pb.data_root, "pb", "desktop", OTHER, normalize.UNITS[OTHER][0], ts=at(2))
    sr.set_condition(pb.data_root, "pb", "desktop", "pregnancy", "p-1", "2023-07", "month", "2024", "year", ts=at(3))
    sr.set_fasting(pb.data_root, "pb", "desktop", DOC_B, "2024-09-16", True, ts=at(4))
    counts, _ = rebuild.run_rebuild(pb.ctx, pb.cfg)
    assert counts["set_ranges"] == 2 and counts["set_range_verdicts"] == 6  # pa's three fixture results, and pb's three
    first = rebuild.dump_hash(pb.ctx.cache_db)
    rebuild.run_rebuild(pb.ctx, pb.cfg)
    assert rebuild.dump_hash(pb.ctx.cache_db) == first


# ---- privacy: only verdicts persist --------------------------------------------------------------------------


def test_no_cache_column_holds_a_birth_month_or_an_age(fx):
    """The set-range tables name no birth or age column (a range's own age band is its condition, not the person's
    age), and the cache built with one birth month is the cache built with another, verdict for verdict."""
    conn = build(fx)
    for table in ("set_ranges", "set_range_printed", "range_conditions", "set_range_verdicts"):
        columns = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        assert not [c for c in columns if "birth" in c or "month" in c or ("age" in c and c not in ("age_min", "age_max"))], table
    assert [r[1] for r in conn.execute("PRAGMA table_info(profiles)")] == ["profile_id", "token", "birth_year", "sex"]

    add_doc(fx, DOC_A, [("2024-09-15", 15.0), ("2025-09-15", 16.0)])
    accept(fx, rng("rg-0000000a", conditions={"age_min": 30, "age_max": 60}), minute=0)
    toml = fx.data_root / "private" / "profiles.toml"
    text = toml.read_text(encoding="utf-8")
    dumps = []
    for born in ("1981-02-03", "1981-11-20"):  # synthetic
        toml.write_text(text.replace("birth_year = 1981", f"birth_year = 1981\nbirth_date = {born}"), encoding="utf-8")
        conn = build(fx)
        assert [v[2] for v in verdicts(conn)] == ["within", "within"]
        dumps.append("\n".join(conn.iterdump()))
    assert dumps[0] == dumps[1]
    assert "1981-02" not in dumps[0] and "1981-11" not in dumps[0]


# ---- context and the stale guard -----------------------------------------------------------------------------


def _write_each_kind():
    return {
        sr.ACCEPTED: lambda root: sr.accept(root, "pa", "desktop", rng()),
        sr.WITHDRAWN: lambda root: sr.withdraw(root, "pa", "desktop", "rg-0000000a"),
        sr.PRINTED_KEPT: lambda root: sr.keep_printed(root, "pa", "desktop", TEST, UNIT),
        sr.CONDITION_SET: lambda root: sr.set_condition(root, "pa", "desktop", "menopause", "m-1", "2024", "year"),
        sr.CONDITION_REMOVED: lambda root: sr.remove_condition(root, "pa", "desktop", "ev-00000001"),
        sr.FASTING_SET: lambda root: sr.set_fasting(root, "pa", "desktop", DOC_A, "2024-09-15", True),
    }


def test_every_kind_has_a_writer():
    assert set(_write_each_kind()) == set(sr.EVENT_KINDS)
    assert set(sr.EVENT_KINDS) <= set(evidence.WATCHED)


@pytest.mark.parametrize("kind", sr.EVENT_KINDS)
def test_context_refuses_after_a_new_decision_until_a_rebuild(fx, owner_words, kind):
    scenario(fx)
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    first = evidence.context(fx.ctx.cache_db, fx.data_root, ISSUE, today=TODAY)
    _write_each_kind()[kind](fx.data_root)
    with pytest.raises(UserError, match="rebuild"):
        evidence.context(fx.ctx.cache_db, fx.data_root, ISSUE, today=TODAY)
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    assert evidence.context(fx.ctx.cache_db, fx.data_root, ISSUE, today=TODAY)["issue_id"] == first["issue_id"]


def test_stale_until_a_rebuild_and_per_profile(pb):
    rebuild.run_rebuild(pb.ctx, pb.cfg)
    conn = sqlite3.connect(pb.ctx.cache_db)
    try:
        assert not sr.stale(conn, pb.data_root, ["pa", "pb"])
        accept(pb, rng(), minute=0)
        assert sr.stale(conn, pb.data_root, ["pb"]) and sr.stale(conn, pb.data_root, ["pa", "pb"])
        assert not sr.stale(conn, pb.data_root, ["pa"])  # pa's verdicts don't depend on pb's decisions
        assert sr.stale(conn, pb.data_root, ["pz"])  # a profile the cache doesn't hold
        with pytest.raises(UserError):
            sr.stale(conn, pb.data_root, ["../pb"])
    finally:
        conn.close()
    rebuild.run_rebuild(pb.ctx, pb.cfg)
    conn = sqlite3.connect(pb.ctx.cache_db)
    try:
        assert not sr.stale(conn, pb.data_root, ["pb"])
        conn.execute("UPDATE meta SET value = 'm1.4-lab-choice' WHERE key = 'schema_version'")
        assert sr.stale(conn, pb.data_root, ["pb"])  # a cache of an older layout
    finally:
        conn.close()
    assert sr.stale(sqlite3.connect(":memory:"), pb.data_root, ["pb"])  # no cache tables at all


@pytest.mark.parametrize("was, now, behind", [
    ("birth_year = 1981\nbirth_date = 1981-02-03", "birth_year = 1981\nbirth_date = 1981-11-20", True),  # the month moves a verdict
    ("birth_year = 1981", "birth_date = 1981-11-20", True),
    ("birth_year = 1981", "birth_year = 1982", True),
    ("birth_year = 1981\nbirth_date = 1981-11-20", "birth_year = 1981\nbirth_date = 1981-11-21", False),  # nothing depends on the day
])
def test_a_changed_birth_date_is_stale_until_a_rebuild_with_nothing_stored(pb, was, now, behind):
    toml = pb.data_root / "private" / "profiles.toml"
    text = toml.read_text(encoding="utf-8")
    add_doc(pb, DOC_A, [("2024-09-15", 19.0)])
    accept(pb, rng("rg-0000000a", conditions={"age_max": 43}), minute=0)
    accept(pb, rng("rg-0000000b", 12.0, 18.0, conditions={"age_min": 43}), minute=1)

    def stale_after(lines: str, rebuilt: bool) -> bool:
        toml.write_text(text.replace("birth_year = 1981", lines), encoding="utf-8")
        if rebuilt:
            rebuild.run_rebuild(pb.ctx, pb.cfg)
        conn = sqlite3.connect(pb.ctx.cache_db)
        try:
            assert not sr.stale(conn, pb.data_root, ["pa"])  # the other profile isn't touched
            # nothing about a birth date: `loinc_map` is a digest of mappings/loinc_map.json alone
            assert sorted(k for (k,) in conn.execute("SELECT key FROM meta")) == ["loinc_map", "schema_version"]
            return sr.stale(conn, pb.data_root, ["pb"])
        finally:
            conn.close()

    assert not stale_after(was, rebuilt=True)
    assert stale_after(now, rebuilt=False) is behind
    assert not stale_after(now, rebuilt=True)


def test_a_changed_sex_or_an_unreadable_profiles_file_is_stale(pb):
    toml = pb.data_root / "private" / "profiles.toml"
    text = toml.read_text(encoding="utf-8")
    rebuild.run_rebuild(pb.ctx, pb.cfg)
    conn = sqlite3.connect(pb.ctx.cache_db)
    try:
        assert 'sex = "female"' in text and not sr.stale(conn, pb.data_root, ["pb"])
        for changed in (text.replace('sex = "female"', 'sex = "male"'), text.replace('sex = "female"', ""), "not [toml"):
            toml.write_text(changed, encoding="utf-8")
            assert sr.stale(conn, pb.data_root, ["pb"])
    finally:
        conn.close()


def test_the_schema_versions_move_together():
    assert evidence.SCHEMA_VERSION == rebuild.SCHEMA_VERSION == "m1.9-questionnaires-cultures"


# ---- owner-only: no CLI path writes a decision ---------------------------------------------------------------


WRITERS = ("accept", "withdraw", "keep_printed", "set_condition", "remove_condition", "set_fasting")


def test_no_cli_path_writes_a_set_range_decision():
    """No subcommand is about ranges, and no module but `set_ranges` itself (and, from M3, the page's own) calls a
    writer or names an event kind."""
    sub = next(a for a in build_parser()._actions if a.dest == "command")
    assert not [name for name in sub.choices if "range" in name or "fasting" in name]
    callers, naming = [], []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if rel == "set_ranges.py" or rel.startswith("serve/"):
            continue
        text = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Attribute) and node.attr in WRITERS and isinstance(node.value, ast.Name) and node.value.id == "set_ranges":
                callers.append(rel)
            if isinstance(node, ast.ImportFrom) and node.module == "diagnoser.set_ranges" and {a.name for a in node.names} & set(WRITERS):
                callers.append(rel)
        naming += [rel for kind in sr.EVENT_KINDS if f'"{kind}"' in text]
    assert callers == [] and naming == []
    cli = (SRC / "cli.py").read_text(encoding="utf-8")
    assert not any(f"set_ranges.{w}" in cli for w in WRITERS)


def test_the_rebuild_command_counts_ranges_apart_from_records(fx, run):
    accept(fx, rng(), minute=0)
    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    assert "4 record(s)" in out and "Set ranges: 1 range(s) accepted." in out


# ---- a draft accepted as written or changed ------------------------------------------------------------------


def test_a_draft_is_accepted_as_written_or_with_the_owners_numbers():
    draft = Draft("rd-1759-0-synthetic", TEST, UNIT, 10.0, 20.0, age_min=40, age_max=50, **CITE)
    same = range_drafts.accepted(draft)
    assert sr.check_range(same) == same
    assert (same["changed"], same["based_on"], same["conditions"]["age_min"]) == (False, draft.draft_id, 40)
    changed = range_drafts.accepted(draft, high=12.0, high_inclusive=False)
    assert (changed["changed"], changed["high"], changed["body"], changed["draft_hash"]) == (True, 12.0, CITE["body"], same["draft_hash"])
    assert range_drafts.accepted(draft, high=20)["changed"] is False
    with pytest.raises(ValueError):
        range_drafts.accepted(draft, age_min=30)  # the conditions are the draft's
    other = Draft("rd-1759-0-synthetic", TEST, UNIT, 10.0, 21.0, age_min=40, age_max=50, **CITE)
    assert range_drafts.draft_hash(other) != same["draft_hash"] and len(same["draft_hash"]) == 16
