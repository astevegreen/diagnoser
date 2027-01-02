"""The de-dup override on the page (PLAN §5.1 `duplicate_of`; an owner action, §4.5)."""

import json
import re
import shutil
import sqlite3
from datetime import timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from diagnoser import dedup, fhir, rowkey, trends
from diagnoser.errors import UserError
from diagnoser.fixtures import fhir_bundle
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8774
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
NOTE = "c" * 16
LETTER = "d" * 16
A1C = "4548-4"


@pytest.fixture
def dfx(fx):
    """The vendor report and its FHIR copy (A1c and LDL joined), plus a visit note with a different A1c the same day."""
    shutil.copy2(fx.files["fhir_bundle"], fx.data_root / "inbox" / "health-records.json")
    assert fhir.run_import(fx.data_root, "desktop", today="2026-11-30").imported == 1
    note = {"doc_id": NOTE, "source_kind": "digital", "doc_type": "visit_note", "doc_date": "2025-03-14", "pages": 1,
            "lab_results": [{"page": 1, "collected_at": "2025-03-14", "analyte_raw": "Hemoglobin A1c", "value_raw": "5.9",
                             "value_num": 5.9, "unit_raw": "%"}]}
    (fx.data_root / "verified" / "pa" / f"{NOTE}.json").write_text(json.dumps(note), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _vendor(fx):
    return sha256_file(fx.files["digital"])[:16]


def _model(fx, profile="pa"):
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        return dedup.page_model(conn, profile)
    finally:
        conn.close()


def _a1c_canon(fx):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return conn.execute(
            "SELECT r.doc_id FROM lab_results r WHERE r.loinc = ? AND r.duplicate_of IS NULL ORDER BY r.doc_id", (A1C,)
        ).fetchall()
    finally:
        conn.close()


def _overrides(fx):
    return [json.loads(line) for p in sorted((fx.data_root / "events" / "pa").rglob("*.jsonl"))
            for line in p.read_text(encoding="utf-8").splitlines() if json.loads(line).get("kind") == "dedup_override"]


def test_the_view_lists_each_joined_group_and_each_near_miss(dfx):
    m = _model(dfx)
    assert len(m["groups"]) == 2  # A1c and LDL
    a1c = next(g for g in m["groups"] if g["canonical"]["loinc"] == A1C)
    assert a1c["canonical"]["doc_id"] == _vendor(dfx) and [c["source_kind"] for c in a1c["copies"]] == ["fhir"]
    assert {frozenset((a["doc_id"], b["doc_id"])) for a, b in m["near"]} == {frozenset((_vendor(dfx), NOTE)), frozenset((NOTE, a1c["copies"][0]["doc_id"]))}
    assert _model(dfx, "pb") == {"groups": [], "near": []}


def test_the_page_shows_both_with_their_controls(dfx):
    r = _client(dfx).get("/duplicates")
    assert r.status_code == 200 and "<script" not in r.text
    assert len(re.findall(r"<li>[^<]*<(?:(?!</li>).)*Imported", r.text, re.S)) == 4  # the portal's copy in both groups and in both near misses
    assert "Keep this one" in r.text and "Not the same result" in r.text and "Same, keep the first" in r.text
    listed = _client(dfx).get("/records").text
    assert 'href="/duplicates"' in listed or 'href="/duplicates?' in listed


def test_these_are_separate_splits_a_group_after_rebuild(dfx):
    group = next(g for g in _model(dfx)["groups"] if g["canonical"]["loinc"] == A1C)
    form = {"decision": "separate", "a": group["canonical"]["ref"], "b": group["copies"][0]["ref"]}
    r = _client(dfx).post("/duplicates/pa", data=form, headers=POST)
    assert r.status_code == 303 and "msg=dedup" in r.headers["location"]
    (ev,) = _overrides(dfx)
    assert ev["decision"] == "separate" and ev["a"] == {"doc_id": _vendor(dfx), "row": 0, "row_key": group["canonical"]["row_key"]}
    counts, _ = run_rebuild(dfx.ctx, dfx.cfg)
    assert counts["duplicates"] == 1  # only LDL now
    assert len(_a1c_canon(dfx)) == 3


def test_keep_this_one_makes_another_copy_canonical(dfx):
    group = next(g for g in _model(dfx)["groups"] if g["canonical"]["loinc"] == A1C)
    fhir_ref = group["copies"][0]["ref"]
    _client(dfx).post("/duplicates/pa", data={"decision": "same", "a": fhir_ref, "b": [group["canonical"]["ref"]]}, headers=POST)
    run_rebuild(dfx.ctx, dfx.cfg)
    canon = {d for (d,) in _a1c_canon(dfx)}
    assert fhir_ref.split(":")[0] in canon and _vendor(dfx) not in canon


def test_a_near_miss_can_be_joined_keeping_the_chosen_one(dfx):
    a, b = next((a, b) for a, b in _model(dfx)["near"] if {a["doc_id"], b["doc_id"]} == {_vendor(dfx), NOTE})
    note, vendor = (a, b) if a["doc_id"] == NOTE else (b, a)
    _client(dfx).post("/duplicates/pa", data={"decision": "same", "a": vendor["ref"], "b": note["ref"]}, headers=POST)
    run_rebuild(dfx.ctx, dfx.cfg)
    assert [d for (d,) in _a1c_canon(dfx)] == [_vendor(dfx)]
    assert _model(dfx)["near"] == []


def _fhir_a1c(fx, value, when, zone=timezone.utc):
    """The fixture bundle with only its A1c, at another value and time. Its times stay in UTC unless `zone` is given:
    a profile set to UTC, or a bundle imported before `import` wrote times in the profile's zone."""
    bundle = fhir_bundle()
    bundle["entry"] = [e for e in bundle["entry"] if e["resource"]["id"] in ("pat-1", "obs-a1c")]
    obs = bundle["entry"][1]["resource"]
    obs["effectiveDateTime"] = when
    obs["valueQuantity"] = obs["valueQuantity"] | {"value": value}
    (fx.data_root / "inbox" / "one.json").write_text(json.dumps(bundle), encoding="utf-8")
    assert fhir.run_import(fx.data_root, "desktop", today="2026-11-30", zones={"pa": zone}).imported == 1


def _note_a1c(fx, value, day):
    note = {"doc_id": NOTE, "source_kind": "digital", "doc_type": "visit_note", "doc_date": day[:10], "pages": 1,
            "lab_results": [{"page": 1, "collected_at": day, "analyte_raw": "Hemoglobin A1c", "value_raw": value,
                             "value_num": float(value), "unit_raw": "%"}]}
    (fx.data_root / "verified" / "pa" / f"{NOTE}.json").write_text(json.dumps(note), encoding="utf-8")


def test_a_whole_number_from_fhir_does_not_absorb_a_different_value(fx):
    _fhir_a1c(fx, 6.0, "2025-06-01T08:10:00Z")  # kept as "6": FHIR doesn't say how it was rounded
    _note_a1c(fx, "5.6", "2025-06-01")
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["duplicates"] == 0
    assert [{a["value_raw"], b["value_raw"]} for a, b in _model(fx)["near"]] == [{"6", "5.6"}]


def test_the_same_value_from_fhir_is_still_one_result(fx):
    _fhir_a1c(fx, 6.0, "2025-06-01T08:10:00Z")
    _note_a1c(fx, "6.0", "2025-06-01")
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["duplicates"] == 1 and _model(fx)["near"] == []


def test_an_evening_draw_in_the_profiles_zone_joins_its_printed_copy(fx):
    """Drawn at 21:00 in New York, which is the next day in UTC: imported in the profile's zone, it keeps its own day."""
    _fhir_a1c(fx, 5.9, "2025-01-16T02:00:00Z", zone=ZoneInfo("America/New_York"))
    assert _fhir_rows(fx) == [("2025-01-15T21:00:00-05:00",)]
    _note_a1c(fx, "5.9", "2025-01-15")
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["duplicates"] == 1 and _model(fx)["near"] == []  # joined by rebuild, nothing for the owner to do
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        days = [r["day"] for r in conn.execute(trends._SERIES, ("pa", A1C))]
        assert days.count("2025-01-15") == 1 and "2025-01-16" not in days  # one point, on the local day
    finally:
        conn.close()


def _fhir_rows(fx):
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return conn.execute("SELECT r.collected_at FROM lab_results r JOIN documents d USING (doc_id) "
                            "WHERE d.source_kind = 'fhir' AND r.loinc = ?", (A1C,)).fetchall()
    finally:
        conn.close()


def test_an_evening_draw_in_utc_is_offered_as_a_near_miss(fx):
    _fhir_a1c(fx, 5.9, "2025-06-02T01:10:00Z")  # the evening of 1 June, west of UTC
    _note_a1c(fx, "5.9", "2025-06-01")
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["duplicates"] == 0  # the owner decides; nothing is joined across days
    ((a, b),) = _model(fx)["near"]
    assert {a["day"], b["day"]} == {"2025-06-01", "2025-06-02"}
    r = _client(fx).post("/duplicates/pa", data={"decision": "same", "a": a["ref"], "b": b["ref"]}, headers=POST)
    assert r.status_code == 303
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["duplicates"] == 1 and _model(fx)["near"] == []


def _group_across_the_utc_day(fx):
    """A note of 1 June, the FHIR row of 2 June in UTC and a letter of 2 June, joined by the owner. Returns the group's refs."""
    _fhir_a1c(fx, 5.9, "2025-06-02T01:10:00Z")
    _note_a1c(fx, "5.9", "2025-06-01")
    path = fx.data_root / "verified" / "pa" / f"{NOTE}.json"
    letter = json.loads(path.read_text(encoding="utf-8")) | {"doc_id": LETTER}
    letter["lab_results"][0]["collected_at"] = "2025-06-02"  # joined to the FHIR row by its day
    (path.parent / f"{LETTER}.json").write_text(json.dumps(letter), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    ((a, b),) = [p for p in _model(fx)["near"] if "fhir" in (p[0]["source_kind"], p[1]["source_kind"])]
    assert "1 Jun 2025 and 2 Jun 2025" in _client(fx).get("/duplicates").text
    _client(fx).post("/duplicates/pa", data={"decision": "same", "a": a["ref"], "b": b["ref"]}, headers=POST)
    run_rebuild(fx.ctx, fx.cfg)
    (group,) = _model(fx)["groups"]
    refs = [r["ref"] for r in (group["canonical"], *group["copies"])]
    assert len(refs) == 3
    return refs


def test_a_group_joined_across_the_utc_day_can_still_be_changed(fx):
    refs = _group_across_the_utc_day(fx)
    (letter_ref,) = [x for x in refs if x.startswith(f"{LETTER}:0:")]
    r = _client(fx).post("/duplicates/pa", headers=POST,
                         data={"decision": "same", "a": letter_ref, "b": [x for x in refs if x != letter_ref]})
    assert r.status_code == 303
    run_rebuild(fx.ctx, fx.cfg)
    assert _model(fx)["groups"][0]["canonical"]["ref"] == letter_ref


def test_two_rows_of_different_days_kept_apart_can_be_joined_again(fx):
    refs = _group_across_the_utc_day(fx)
    pair = [next(x for x in refs if x.startswith(f"{doc}:0:")) for doc in (NOTE, LETTER)]
    for decision, size, listed in (("separate", 2, True), ("same", 3, False)):
        r = _client(fx).post("/duplicates/pa", data={"decision": decision, "a": pair[0], "b": pair[1]}, headers=POST)
        assert r.status_code == 303
        run_rebuild(fx.ctx, fx.cfg)
        model = _model(fx)
        assert [1 + len(g["copies"]) for g in model["groups"]] == [size]
        assert (pair in [[a["ref"], b["ref"]] for a, b in model["near"]]) is listed


def test_a_day_in_another_shape_still_pairs_with_itself(fx):
    _note_a1c(fx, "5.1", "20250601")
    path = fx.data_root / "verified" / "pa" / f"{NOTE}.json"
    letter = json.loads(path.read_text(encoding="utf-8")) | {"doc_id": LETTER}
    letter["lab_results"][0] |= {"value_raw": "5.9", "value_num": 5.9}
    (path.parent / f"{LETTER}.json").write_text(json.dumps(letter), encoding="utf-8")
    run_rebuild(fx.ctx, fx.cfg)
    assert len(_model(fx)["near"]) == 1


@pytest.mark.parametrize("when, day, zone", [
    ("2025-06-02T01:10:00-05:00", "2025-06-01", ZoneInfo("America/Chicago")),  # a local time: its day is the day
    ("2025-06-02", "2025-06-01", timezone.utc),  # a date
    ("2025-06-03T01:10:00Z", "2025-06-01", timezone.utc),  # two days away
    ("2025-06-02T15:10:00Z", "2025-06-01", timezone.utc),  # 2 June wherever the draw was
    ("2025-06-02T01:10:00Z", "2025-06-03", timezone.utc),  # 2 June or earlier
    ("2025-06-02T01:10:00Z", "2025-06-01T20:10:00Z", timezone.utc),  # both in UTC: two draws
])
def test_other_days_are_not_offered_or_joined(fx, when, day, zone):
    _fhir_a1c(fx, 5.9, when, zone)
    _note_a1c(fx, "5.9", day)
    run_rebuild(fx.ctx, fx.cfg)
    assert _model(fx)["near"] == []
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        refs = {r["doc_id"]: r["ref"] for r in dedup._rows(conn, "pa") if r["loinc"] == A1C}
    finally:
        conn.close()
    r = _client(fx).post("/duplicates/pa", data={"decision": "same", "a": refs[_fhir_doc(fx)], "b": refs[NOTE]}, headers=POST)
    assert r.status_code == 422 and "same test and day" in r.text and _overrides(fx) == []


def test_a_morning_draw_east_of_utc_is_offered_too(fx):
    _fhir_a1c(fx, 5.9, "2025-06-02T22:10:00+00:00")  # the morning of 3 June, east of UTC
    _note_a1c(fx, "5.9", "2025-06-03")
    run_rebuild(fx.ctx, fx.cfg)
    assert len(_model(fx)["near"]) == 1


@pytest.mark.parametrize("form", [
    {"decision": "merge", "a": "x", "b": "y"},
    {"decision": "same", "a": "zz:0", "b": "zz:1"},
    {"decision": "same"},
])
def test_the_page_refuses_what_it_didnt_list(dfx, form):
    r = _client(dfx).post("/duplicates/pa", data=form, headers=POST)
    assert r.status_code == 422 and "Not saved" in r.text and _overrides(dfx) == []


def test_two_different_tests_cannot_be_joined(dfx):
    ldl = next(g for g in _model(dfx)["groups"] if g["canonical"]["loinc"] != A1C)["canonical"]["ref"]
    a1c = next(g for g in _model(dfx)["groups"] if g["canonical"]["loinc"] == A1C)["canonical"]["ref"]
    r = _client(dfx).post("/duplicates/pa", data={"decision": "same", "a": a1c, "b": ldl}, headers=POST)
    assert r.status_code == 422 and _overrides(dfx) == []


def test_a_result_cannot_be_paired_with_itself(dfx):
    ref = _model(dfx)["groups"][0]["canonical"]["ref"]
    r = _client(dfx).post("/duplicates/pa", data={"decision": "separate", "a": ref, "b": ref}, headers=POST)
    assert r.status_code == 422 and _overrides(dfx) == []


def test_another_profiles_rows_are_refused(dfx):
    ref = _model(dfx)["groups"][0]["canonical"]["ref"]
    other = _model(dfx)["groups"][0]["copies"][0]["ref"]
    r = _client(dfx).post("/duplicates/pb", data={"decision": "separate", "a": ref, "b": other}, headers=POST)
    assert r.status_code == 422 and not list((dfx.data_root / "events").glob("pb/*/*.jsonl"))


def test_override_writes_need_the_right_origin(dfx):
    g = _model(dfx)["groups"][0]
    r = _client(dfx).post("/duplicates/pa", data={"decision": "separate", "a": g["canonical"]["ref"], "b": g["copies"][0]["ref"]},
                          headers={"Origin": "http://evil"})
    assert r.status_code == 403 and _overrides(dfx) == []


def test_without_a_cache_the_page_says_to_rebuild(fx):
    r = _client(fx).get("/duplicates")
    assert r.status_code == 200 and "Update database on Setup" in r.text


def _fhir_doc(fx):
    (doc,) = [p.stem for p in (fx.data_root / "verified" / "pa").glob("*.json")
              if not p.name.startswith("._") and json.loads(p.read_text(encoding="utf-8")).get("source_kind") == "fhir"]
    return doc


def test_the_last_word_on_a_pair_wins_even_when_the_pair_was_decided_first(dfx):
    """Three "same" decisions in one second: the last names the FHIR copy, so it is canonical."""
    vendor, copy = _vendor(dfx), _fhir_doc(dfx)
    ts = "2026-11-30T12:00:00Z"
    lines = [
        {"id": "ev-3", "ts": ts, "kind": "dedup_override", "decision": "same", "a": {"doc_id": vendor, "row": 0}, "b": {"doc_id": copy, "row": 0}},
        {"id": "ev-2", "ts": ts, "kind": "dedup_override", "decision": "same", "a": {"doc_id": NOTE, "row": 0}, "b": {"doc_id": vendor, "row": 0}},
        {"id": "ev-1", "ts": ts, "kind": "dedup_override", "decision": "same", "a": {"doc_id": copy, "row": 0}, "b": {"doc_id": vendor, "row": 0}},
    ]
    folder = dfx.data_root / "events" / "pa" / "2026-11"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "desktop-2026-11-30.jsonl").write_text("".join(json.dumps(e) + "\n" for e in lines), encoding="utf-8")
    run_rebuild(dfx.ctx, dfx.cfg)
    assert _a1c_canon(dfx) == [(copy,)]


def _write(fx, profile, machine, *evs):
    folder = fx.data_root / "events" / profile / "2026-11"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{machine}-2026-11-30.jsonl").write_text("".join(json.dumps(e) + "\n" for e in evs), encoding="utf-8")


def _decision(fx, decision, ts, keyed=False):
    """The vendor report's A1c and its FHIR copy."""
    rows = {"a": (_vendor(fx), 0), "b": (_fhir_doc(fx), 0)}
    conn = trends.open_cache(fx.ctx.cache_db)
    keys = rowkey.by_position(conn, "lab_results")
    conn.close()
    sides = {s: {"doc_id": d, "row": n} | ({"row_key": keys[d, n]} if keyed else {}) for s, (d, n) in rows.items()}
    return {"id": f"ev-{ts}", "ts": ts, "kind": "dedup_override", "decision": decision, **sides}


@pytest.mark.parametrize("keyed", [True, False])
def test_an_event_under_another_profile_changes_nothing(dfx, keyed):
    before, ev = _a1c_canon(dfx), _decision(dfx, "separate", "2026-11-30T12:00:00Z", keyed)
    _write(dfx, "pb", "desktop", ev)
    run_rebuild(dfx.ctx, dfx.cfg)
    assert _a1c_canon(dfx) == before
    _write(dfx, "pa", "desktop", ev)
    run_rebuild(dfx.ctx, dfx.cfg)
    assert len(_a1c_canon(dfx)) == len(before) + 1  # the same event in its own profile's folder counts


@pytest.mark.parametrize("last", ["desktop", "laptop"])
def test_the_latest_decision_wins_whichever_machine_made_it(dfx, last):
    """Files load by name, desktop first; the time decides."""
    before = len(_a1c_canon(dfx))
    for machine in ("desktop", "laptop"):
        late = machine == last
        _write(dfx, "pa", machine, _decision(dfx, "separate" if late else "same", f"2026-11-30T1{int(late)}:00:00Z"))
    run_rebuild(dfx.ctx, dfx.cfg)
    assert len(_a1c_canon(dfx)) == before + 1


def _recode(fx, **lab):
    path = fx.data_root / "verified" / "pa" / f"{NOTE}.json"
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec["lab_results"][0] |= lab
    path.write_text(json.dumps(rec), encoding="utf-8")


def _same(fx):
    """The note's A1c counted as the vendor's, named by position so a rewritten file keeps the decision."""
    _write(fx, "pa", "desktop", {"id": "ev-1", "ts": "2026-11-30T12:00:00Z", "kind": "dedup_override", "decision": "same",
                                 "a": {"doc_id": _vendor(fx), "row": 0}, "b": {"doc_id": NOTE, "row": 0}})
    run_rebuild(fx.ctx, fx.cfg)
    assert _hidden(fx) is True


def _hidden(fx):
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return conn.execute("SELECT duplicate_of IS NOT NULL FROM lab_results WHERE doc_id = ?", (NOTE,)).fetchone()[0] == 1
    finally:
        conn.close()


def test_a_same_decision_stops_when_the_rows_are_no_longer_the_same_test(dfx):
    _same(dfx)
    _recode(dfx, analyte_raw="LDL cholesterol", loinc="13457-7")
    run_rebuild(dfx.ctx, dfx.cfg)
    assert not _hidden(dfx)
    _recode(dfx, analyte_raw="Hemoglobin A1c", loinc=A1C)
    run_rebuild(dfx.ctx, dfx.cfg)
    assert _hidden(dfx)  # the decision is still there; it applies again


def test_a_joined_result_can_be_separated_even_when_its_day_has_changed(dfx):
    _same(dfx)
    _recode(dfx, collected_at="2025-03-20")
    run_rebuild(dfx.ctx, dfx.cfg)
    conn = trends.open_cache(dfx.ctx.cache_db)
    try:
        (g,) = [g for g in dedup.groups(conn, "pa") if NOTE in {r["doc_id"] for r in g["copies"]}]
        copy = next(r for r in g["copies"] if r["doc_id"] == NOTE)
        assert dedup.override(dfx.data_root, conn, "pa", "separate", g["canonical"]["ref"], [copy["ref"]], "desktop") == 1
    finally:
        conn.close()
    run_rebuild(dfx.ctx, dfx.cfg)
    assert not _hidden(dfx)


def test_a_joined_result_of_another_test_can_be_separated_whatever_its_code(dfx):
    _same(dfx)  # a cache from before joins stopped with the code
    for code in ("13457-7", None):
        conn = sqlite3.connect(dfx.ctx.cache_db)
        conn.execute("UPDATE lab_results SET loinc = ? WHERE doc_id = ?", (code, NOTE))
        conn.commit()
        conn.close()
        conn = trends.open_cache(dfx.ctx.cache_db)
        try:
            (g,) = [g for g in dedup.groups(conn, "pa") if NOTE in {r["doc_id"] for r in g["copies"]}]
            copy = next(r for r in g["copies"] if r["doc_id"] == NOTE)
            with pytest.raises(UserError, match="same test and day"):
                dedup.override(dfx.data_root, conn, "pa", "same", copy["ref"], [g["canonical"]["ref"]], "desktop")
            assert dedup.override(dfx.data_root, conn, "pa", "separate", g["canonical"]["ref"], [copy["ref"]], "desktop") == 1
        finally:
            conn.close()


def test_a_same_decision_stops_when_neither_row_has_a_code_any_more(dfx):
    _same(dfx)
    for doc in (NOTE, _vendor(dfx)):
        path = dfx.data_root / "verified" / "pa" / f"{doc}.json"
        rec = json.loads(path.read_text(encoding="utf-8"))
        rec["lab_results"][0] |= {"analyte_raw": f"Unmapped {doc[0]}", "loinc": None}
        path.write_text(json.dumps(rec), encoding="utf-8")
    run_rebuild(dfx.ctx, dfx.cfg)
    assert not _hidden(dfx)


def _write_verified(fx, doc_id: str, rec: dict) -> None:
    p = fx.data_root / "verified" / "pa" / f"{doc_id}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"doc_id": doc_id, "revision": 1, "machine": "desktop", "verified_at": "2026-01-01T00:00:00Z", **rec}), encoding="utf-8")


def test_s5_ranking_tabular_below_fhir_and_text_with_summaries(fx):
    _fhir_a1c(fx, 5.4, "2025-06-01T08:00:00Z")
    fhir_id = _fhir_doc(fx)
    tab_id = "aa" * 8
    txt_id = "bb" * 8
    _write_verified(fx, tab_id, {
        "source_kind": "tabular", "doc_type": "lab_export", "doc_date": "2025-06-01", "lines": 5, "mapping": "synlab/synlab",
        "lab_results": [{"line": 2, "collected_at": "2025-06-01", "analyte_raw": "Hemoglobin A1c", "loinc": A1C,
                         "value_raw": "5.4", "value_num": 5.4, "unit_raw": "%"}],
    })
    _write_verified(fx, txt_id, {
        "source_kind": "text", "doc_type": "lab_report", "doc_date": "2025-06-01", "lines": 5, "authored_by": "provider",
        "lab_results": [{"line": 2, "collected_at": "2025-06-01", "analyte_raw": "Hemoglobin A1c", "loinc": A1C,
                         "value_raw": "5.4", "value_num": 5.4, "unit_raw": "%"}],
    })
    run_rebuild(fx.ctx, fx.cfg)
    g = next(g for g in _model(fx)["groups"] if g["canonical"]["doc_id"] == fhir_id)
    copy_ids = {c["doc_id"] for c in g["copies"]}
    assert {tab_id, txt_id}.issubset(copy_ids)

    # Without FHIR, tabular ranks above text even when text says doc_type=lab_report
    (fx.data_root / "verified" / "pa" / f"{fhir_id}.json").unlink()
    run_rebuild(fx.ctx, fx.cfg)
    g2 = next(g for g in _model(fx)["groups"] if tab_id in {g["canonical"]["doc_id"], *(c["doc_id"] for c in g["copies"])})
    assert g2["canonical"]["doc_id"] == tab_id
    assert txt_id in {c["doc_id"] for c in g2["copies"]}


def test_s5_tabular_and_text_round_as_printed_and_cumulative_exports_join_without_loinc(fx):
    # Printed rounding: tabular 5.4 joins text 5.42, while 5.40 stays apart from 5.42
    t1, x1 = "cc" * 8, "dd" * 8
    _write_verified(fx, t1, {
        "source_kind": "tabular", "doc_type": "lab_export", "doc_date": "2025-07-01", "lines": 5, "mapping": "synlab/synlab",
        "lab_results": [{"line": 2, "collected_at": "2025-07-01", "analyte_raw": "Hemoglobin A1c", "loinc": A1C,
                         "value_raw": "5.4", "value_num": 5.4, "unit_raw": "%"}],
    })
    _write_verified(fx, x1, {
        "source_kind": "text", "doc_type": "visit_note", "doc_date": "2025-07-01", "lines": 5, "authored_by": "provider",
        "lab_results": [{"line": 2, "collected_at": "2025-07-01", "analyte_raw": "Hemoglobin A1c", "loinc": A1C,
                         "value_raw": "5.42", "value_num": 5.42, "unit_raw": "%"}],
    })
    run_rebuild(fx.ctx, fx.cfg)
    assert any(g["canonical"]["doc_id"] == t1 and any(c["doc_id"] == x1 for c in g["copies"]) for g in _model(fx)["groups"])

    # Cumulative exports under one mapping join repeated rows even without LOINC; another mapping stays separate
    c1, c2, c3 = "11" * 8, "22" * 8, "33" * 8
    _write_verified(fx, c1, {
        "source_kind": "tabular", "doc_type": "lab_export", "doc_date": "2025-08-01", "lines": 5, "mapping": "quest/labs",
        "lab_results": [
            {"line": 2, "collected_at": "2025-08-01", "analyte_raw": "Unmapped Test", "value_raw": "42", "value_num": 42.0, "unit_raw": "U/L"},
            {"line": 3, "collected_at": "2025-08-01", "analyte_raw": "Urine Screen", "value_raw": "Negative", "value_text": "Negative"},
        ],
    })
    _write_verified(fx, c2, {
        "source_kind": "tabular", "doc_type": "lab_export", "doc_date": "2025-08-05", "lines": 5, "mapping": "quest/labs",
        "lab_results": [
            {"line": 2, "collected_at": "2025-08-01", "analyte_raw": "Unmapped Test", "value_raw": "42", "value_num": 42.0, "unit_raw": "U/L"},
            {"line": 3, "collected_at": "2025-08-01", "analyte_raw": "Urine Screen", "value_raw": "Negative", "value_text": "Negative"},
        ],
    })
    _write_verified(fx, c3, {
        "source_kind": "tabular", "doc_type": "lab_export", "doc_date": "2025-08-05", "lines": 5, "mapping": "other/labs",
        "lab_results": [
            {"line": 2, "collected_at": "2025-08-01", "analyte_raw": "Unmapped Test", "value_raw": "42", "value_num": 42.0, "unit_raw": "U/L"},
        ],
    })
    run_rebuild(fx.ctx, fx.cfg)
    conn = trends.open_cache(fx.ctx.cache_db)
    try:
        rows = conn.execute("SELECT doc_id, analyte_raw, duplicate_of FROM lab_results WHERE doc_id IN (?, ?, ?) ORDER BY doc_id, id", (c1, c2, c3)).fetchall()
        by_doc = {(d, a): dup for d, a, dup in rows}
        assert by_doc[(c1, "Unmapped Test")] is None
        assert by_doc[(c2, "Unmapped Test")] is not None
        assert by_doc[(c2, "Urine Screen")] is not None
        assert by_doc[(c3, "Unmapped Test")] is None  # different mapping stays separate
    finally:
        conn.close()
