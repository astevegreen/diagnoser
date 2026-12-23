"""`context`: the evidence bundle, the stale-log gate and the red-flag hold (PLAN §5.3, steps 1 and 2)."""

import json
import socket
import sqlite3
from contextlib import closing
from datetime import date, timedelta

import pytest
from conftest import confirm_settings
from test_brief import _profiles
from dx_scenario import ISSUE, TODAY, add_item, ago, confirm_list, exclude, judge_rows, put, rebuild, scenario, stamp

from diagnoser import cli, events, evidence, issues, redflags, regimen, signals
from diagnoser.errors import GateRefused, UserError
from diagnoser.fixtures import EMAIL, MRN, OWNER, SSN


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def bundle(fx, issue=ISSUE, **kw):
    return evidence.context(fx.ctx.cache_db, fx.data_root, issue, today=TODAY, **kw)


@pytest.fixture
def dx(fx):
    scenario(fx)
    rebuild(fx)
    return fx


def test_the_bundle_holds_the_issue_its_history_and_the_records(dx):
    b = bundle(dx)
    assert (b["profile"], b["issue"]["title"], b["issue"]["onset"]) == ("pa", "Left zindle pain", ago(100))
    assert [c.get("severity_0_10") for c in b["checkins"]] == [5, 6]
    assert b["labs"] and all(t["newest"][0]["ref"].startswith("lab_results/") for t in b["labs"])
    assert len(evidence.refs(b)) > 5


def test_every_active_item_and_every_one_in_the_window_is_in(dx):
    b = bundle(dx)
    assert [(i["name"], i["active"]) for i in b["medications"]] == [("Fakeprofen", True), ("Oldmycin", False)]
    assert b["medications"][1]["periods"][0]["stop_reason"] == "Finished"


@pytest.mark.parametrize("onset,names", [("", {"Fakeprofen", "Oldmycin", "Ancientol"}), ("2002", {"Fakeprofen", "Ancientol"}),
                                         ("2003-01", {"Fakeprofen", "Ancientol"}), ("2003-06", {"Fakeprofen"})])
def test_a_vague_onset_counts_from_its_first_day_to_its_last(dx, onset, names):
    """Oldmycin ended long after these onsets and isn't active, so only an unknown onset takes it."""
    put(dx, issues.UPDATED, stamp(1, 6), issue_id=ISSUE, onset=onset)
    rebuild(dx)
    assert {i["name"] for i in bundle(dx)["medications"]} == names


def test_an_item_added_but_not_started_is_in(dx):
    add_item(dx, "it-000000a4", "Newfakol")
    rebuild(dx)
    assert [i["not_started"] for i in bundle(dx)["medications"]] == [False, False, True]


@pytest.mark.parametrize("start,stop", [(ago(-1), None), (ago(-400), None), (ago(50), None)])
def test_an_item_active_now_is_in_even_when_dated_ahead_or_started_after_the_onset(dx, start, stop):
    add_item(dx, "it-000000a4", "Newfakol", start, stop, prescriber="Dr Unlisted Person")
    rebuild(dx)
    b = bundle(dx)
    assert [(i["name"], i["active"]) for i in b["medications"]] == [("Fakeprofen", True), ("Oldmycin", False), ("Newfakol", True)]
    assert "Unlisted" not in json.dumps(b)


# The scenario's onset is ago(100): the window runs from a year before it through it.
FIRST = regimen.year_before(ago(100))


def _days_from(day: str, n: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=n)).isoformat()


@pytest.mark.parametrize("start,stop,inside", [
    (ago(800), FIRST, True),                     # stopped on the window's first day
    (ago(800), _days_from(FIRST, -1), False),    # stopped the day before it
    (ago(100), ago(20), True),                   # started on the onset day, stopped since
    (ago(99), ago(20), False),                   # started the day after the onset, stopped since
    (ago(800), ago(700), False),                 # over long before the window
    (ago(30), ago(-30), True),                   # active today
    (ago(30), TODAY, False),                     # began after the onset and stopped today: not active now
])
def test_the_medication_window_is_a_year_before_the_onset_through_it_plus_what_is_active(dx, start, stop, inside):
    add_item(dx, "it-000000a4", "Newfakol", start, stop)
    rebuild(dx)
    b = bundle(dx)
    assert ("Newfakol" in [i["name"] for i in b["medications"]]) is inside
    assert (b["medications_from"], b["medications_through"]) == (FIRST, ago(100))


@pytest.mark.parametrize("start,changed,inside", [(ago(800), FIRST, True), (ago(99), ago(60), False)])
def test_a_dose_change_counts_only_inside_the_window(dx, start, changed, inside):
    """Changed on the window's first day: in. Started and changed after the onset, stopped since: out."""
    add_item(dx, "it-000000a4", "Newfakol", start)
    put(dx, regimen.CHANGED, stamp(3, 2), item_id="it-000000a4", date=changed, precision="day", dose_amount=2)
    put(dx, regimen.STOPPED, stamp(3, 3), item_id="it-000000a4", date=ago(20), precision="day", stop_reason="Finished")
    rebuild(dx)
    items = {i["name"]: i for i in bundle(dx)["medications"]}
    assert ("Newfakol" in items) is inside
    if inside:
        assert [p.get("dose_amount") for p in items["Newfakol"]["periods"]] == [1, 2]


@pytest.mark.parametrize("last, active", [(ago(-10), True), (ago(1), False)])
def test_a_planned_course_is_active_only_inside_its_dates_and_carries_them(dx, last, active):
    """Started after the onset: in while today is inside its planned dates; once they have ended, it is out like a stop."""
    add_item(dx, "it-000000a4", "Newfakol", ago(30))
    put(dx, regimen.PLANNED, stamp(3, 5), item_id="it-000000a4", ranges=[{"from": ago(30), "to": last}])
    rebuild(dx)
    items = {i["name"]: i for i in bundle(dx)["medications"]}
    assert ("Newfakol" in items) is active
    if active:
        [p] = items["Newfakol"]["periods"]
        assert items["Newfakol"]["active"] and p["planned_ranges"] == [{"from": ago(30), "to": last}]
        assert (p["stop_date"], p["stop_precision"]) == (ago(-11), "day")


def _record_rows(conn, pid, tag):
    """One row per record table for a profile, every text tagged with `tag`."""
    doc = f"{pid}" * 16
    conn.execute("INSERT INTO documents (doc_id, profile_id, doc_date, pages, status) VALUES (?, ?, '2026-01-01', 1, 'verified')", (doc, pid))
    conn.execute("INSERT INTO imaging_studies (doc_id, page, modality, region, impression) VALUES (?, 1, 'XR', 'zindle', ?)", (doc, f"{tag} image"))
    conn.execute("INSERT INTO conditions (profile_id, label, status, doc_id, page) VALUES (?, ?, 'active', ?, 1)", (pid, f"{tag} condition", doc))
    conn.execute("INSERT INTO allergies (profile_id, substance, basis, doc_id, page) VALUES (?, ?, 'test', ?, 1)", (pid, f"{tag} allergen", doc))
    conn.execute("INSERT INTO pgx_phenotypes (profile_id, gene, phenotype, source) VALUES (?, 'FAKE1', ?, 'genome_card')", (pid, f"{tag} phenotype"))
    conn.execute("INSERT INTO pgx_drug_links (profile_id, gene, drug_raw, source) VALUES (?, 'FAKE1', ?, 'genome_card')", (pid, f"{tag} drug"))
    conn.execute("INSERT INTO garmin_activities (profile_id, activity_key, activity_type, start_utc, start_local, local_date, iso_week, "
                 "duration_s, distance_m, source_file) VALUES (?, ?, ?, '', '', ?, ?, 60, 100, 'x')",
                 (pid, f"k{pid}", f"{tag} run", ago(5), evidence._week(ago(5))))
    conn.execute("INSERT INTO biometrics_daily VALUES (?, ?, 'garmin', ?, 40, 'ms', 'x')", (pid, ago(5), f"{tag} metric"))
    for n in range(8):
        conn.execute("INSERT INTO lab_results (doc_id, page, collected_at, analyte_raw, value_raw) VALUES (?, 1, ?, ?, ?)",
                     (doc, f"2026-01-0{n + 1}", f"{tag} test", f"v{n}"))
    conn.execute("INSERT INTO lab_results (doc_id, page, collected_at, analyte_raw, value_raw, duplicate_of) "
                 "SELECT doc_id, page, '2026-02-01', analyte_raw, 'copy', id FROM lab_results WHERE analyte_raw = ? LIMIT 1", (f"{tag} test",))


def test_every_record_table_is_in_with_its_ref_and_only_this_profiles_rows(dx):
    conn = evidence.sqlite3.connect(dx.ctx.cache_db)
    _record_rows(conn, 1, "Mine")
    _record_rows(conn, 2, "Theirs")
    judge_rows(conn, dx)
    conn.commit()
    conn.close()
    b = bundle(dx)
    assert "Theirs" not in json.dumps(b)
    for key, field, table in (("imaging", "impression", "imaging_studies"), ("conditions", "label", "conditions"), ("allergies", "substance", "allergies"),
                              ("pgx_phenotypes", "phenotype", "pgx_phenotypes"), ("pgx_drug_links", "drug_raw", "pgx_drug_links")):
        (row,) = [r for r in b[key] if r[field].startswith("Mine")]
        assert evidence.refs(b)[row["ref"]] is row and row["ref"].startswith(f"{table}/"), key
    assert [r["activity_type"] for r in b["wearable"]["activity_by_week"]] == ["Mine run"]
    assert [r["metric"] for r in b["wearable"]["metrics_by_week"]] == ["Mine metric"]


def test_labs_are_the_newest_six_of_each_test_without_copies(dx):
    conn = evidence.sqlite3.connect(dx.ctx.cache_db)
    _record_rows(conn, 1, "Mine")
    judge_rows(conn, dx)
    conn.commit()
    conn.close()
    (test,) = [t for t in bundle(dx)["labs"] if t["test"] == "mine test"]
    assert (test["results"], [r["value_raw"] for r in test["newest"]]) == (8, ["v7", "v6", "v5", "v4", "v3", "v2"])


def test_a_number_that_is_a_known_identifier_is_masked(dx):
    digits = next(t for t in (MRN, SSN) if t.replace("-", "").isdigit()).replace("-", "")
    scrub = evidence.Scrubber([digits])
    assert evidence._scrubbed({"a": [float(digits), 5, True]}, scrub) == {"a": ["[redacted]", 5, True]}


def test_labels_are_the_filtered_excerpts_and_say_so(dx):
    got = {x["ingredient"]: x for x in bundle(dx)["labels"]}
    assert got["Fakeprofen"]["boxed_warning"] == ["Synthetic boxed warning."]
    assert got["Fakeprofen"]["note"].startswith("Label sections were filtered")
    assert got["Oldmycin"]["status"] == "not_cached"


def test_a_no_label_is_read_as_of_the_bundles_date_not_the_clock(dx):
    from diagnoser import labels, rxnorm

    fetched = date.today() - timedelta(days=35)
    labels.store(dx.data_root, "Oldmycin", {}, today=fetched.isoformat())
    inside = (fetched + timedelta(days=rxnorm.NO_MATCH_DAYS - 1)).isoformat()
    got = {x["ingredient"]: x for x in evidence.context(dx.ctx.cache_db, dx.data_root, ISSUE, today=inside)["labels"]}
    assert got["Oldmycin"]["status"] == "no_label"
    assert bundle(dx)  # at the real clock the same row has expired
    assert {x["ingredient"]: x for x in bundle(dx)["labels"]}["Oldmycin"]["status"] == "not_cached"


def test_only_active_exclusions_of_this_profile_and_issue(dx):
    exclude(dx)
    exclude(dx, "ex-00000002", issue_id=ISSUE)
    exclude(dx, "ex-00000003", issue_id="is-00ffffff")
    exclude(dx, "ex-00000004")
    put(dx, "exclusion_withdrawn", stamp(1), excl_id="ex-00000004")
    exclude(dx, "ex-00000005", profile="pb")
    rebuild(dx)
    assert [(x["excl_id"], x["profile_wide"]) for x in bundle(dx)["exclusions"]] == [("ex-00000001", True), ("ex-00000002", False)]


def test_the_same_records_give_the_same_hash_and_a_new_one_changes_it(dx):
    first = bundle(dx)
    assert bundle(dx) == first
    rebuild(dx)
    assert bundle(dx)["context_hash"] == first["context_hash"]
    exclude(dx)
    rebuild(dx)
    assert bundle(dx)["context_hash"] != first["context_hash"]


def test_the_other_profile_never_reaches_the_bundle(dx):
    put(dx, issues.REPORTED, stamp(50), "pb", issue_id=ISSUE, issue="Secret of pb")
    put(dx, issues.CHECKIN, stamp(40), "pb", issue_id=ISSUE, severity=9)
    add_item(dx, "it-000000b1", "Otherol", ago(10), profile="pb")
    confirm_list(dx, profile="pb")
    rebuild(dx)
    with pytest.raises(UserError, match="more than one profile"):
        bundle(dx)
    a, b = bundle(dx, profile="pa"), bundle(dx, profile="pb")
    assert "Secret of pb" not in json.dumps(a) and "Otherol" not in json.dumps(a)
    assert b["issue"]["title"] == "Secret of pb" and [i["name"] for i in b["medications"]] == ["Otherol"] and not b["labs"]


def test_names_and_identifiers_in_typed_text_are_masked(dx):
    put(dx, issues.CHECKIN, stamp(1), issue_id=ISSUE, notes=f"{OWNER} {MRN} {SSN} {EMAIL}")
    put(dx, regimen.CHANGED, stamp(1, 1), item_id="it-000000a1", date=ago(1), precision="day", dose_amount=2, notes="Seen by a relative")
    rebuild(dx)
    confirm_settings(dx)
    text = json.dumps(bundle(dx))
    assert not any(x in text for x in (OWNER, MRN, SSN, EMAIL)) and "[redacted]" in text
    assert "Seen by a relative" not in text  # the medication notes are left out


def test_wearable_weeks_come_from_the_window_only(dx):
    conn = evidence.sqlite3.connect(dx.ctx.cache_db)
    for n, day in enumerate((ago(5), ago(120), "2010-01-05")):
        conn.execute("INSERT INTO garmin_activities (profile_id, activity_key, activity_type, start_utc, start_local, local_date, iso_week, "
                     "duration_s, distance_m, source_file) VALUES (1, ?, 'running', '', '', ?, ?, 60, 100, 'x')", (f"k{n}", day, evidence._week(day)))
        conn.execute("INSERT INTO biometrics_daily VALUES (1, ?, 'garmin', 'hrv', ?, 'ms', 'x')", (day, 40 + n))
    conn.commit()
    conn.close()
    w = bundle(dx)["wearable"]
    assert [r["iso_week"] for r in w["activity_by_week"]] == sorted({evidence._week(ago(5)), evidence._week(ago(120))})
    assert sorted(r["mean"] for r in w["metrics_by_week"]) == [40, 41]


# ---- the gates ---------------------------------------------------------------------------


def test_the_stale_log_gate_blocks_after_30_days(fx):
    scenario(fx)
    rebuild(fx)
    with pytest.raises(GateRefused, match="31 days ago"):
        evidence.check_gates(fx.data_root, "pa", ISSUE, evidence.date.fromordinal(evidence.date.today().toordinal() + 30).isoformat())
    evidence.check_gates(fx.data_root, "pa", ISSUE, evidence.date.fromordinal(evidence.date.today().toordinal() + 29).isoformat())


def test_a_list_never_confirmed_blocks(fx, run):
    put(fx, issues.REPORTED, stamp(90), issue_id=ISSUE, issue="Left zindle pain")
    rebuild(fx)
    confirm_settings(fx)
    code, out, err = run(fx.ctx, "context", ISSUE)
    assert code == 3 and not out and "never been confirmed" in err


def test_no_cli_command_lifts_a_gate():
    """No command or option writes a confirmation, an acknowledgement or a ruling: only the page (or the Form) does."""
    src = (evidence.Path(cli.__file__)).read_text(encoding="utf-8")
    assert not any(k in src for k in (regimen.CONFIRMED, redflags.ACK, "exclusion_added", "exclusion_withdrawn", "hypothesis_status"))
    parser = cli.build_parser()
    assert vars(parser.parse_args(["context", ISSUE])).keys() == {"command", "func", "issue_id", "profile"}


def test_an_open_red_flag_holds_until_the_page_acknowledges_it(dx, monkeypatch):
    rule = redflags.Rule("synthetic", frozenset({"checkin"}), lambda ctx: ctx["checkin"]["severity_0_10"] == 6, "Synthetic banner.")
    assert bundle(dx)
    monkeypatch.setattr(redflags, "RULES", (rule,))  # the rules run again here, not only at the last rebuild
    with pytest.raises(GateRefused, match="red flag"):
        bundle(dx)
    hit = issues.load(dx.data_root, "pa").open_hits("pa")[0]
    put(dx, redflags.ACK, stamp(0, 0), "pb", key=hit["key"])  # the other profile's acknowledges nothing
    with pytest.raises(GateRefused):
        bundle(dx)
    issues.act(dx.data_root, "pa", {"action": "ack", "key": hit["key"]}, "desktop")
    rebuild(dx)
    assert bundle(dx)


def test_an_open_flag_on_a_checkin_without_an_issue_holds_every_issue(dx, monkeypatch):
    put(dx, issues.CHECKIN, stamp(0, 0), "pa", via="phone", character="synthetic-trigger")
    monkeypatch.setattr(redflags, "RULES", (redflags.Rule(
        "synthetic", frozenset({"checkin"}), lambda ctx: ctx["checkin"]["character"] == "synthetic-trigger", "Synthetic banner."),))
    rebuild(dx)
    (hit,) = issues.load(dx.data_root, "pa").open_hits("pa")
    assert hit["issue_id"] is None

    def held():
        with closing(sqlite3.connect(dx.ctx.cache_db)) as conn:
            (pid,) = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pa'").fetchone()
            return redflags.held(conn, pid, ISSUE)

    assert held()
    with pytest.raises(GateRefused, match="without an issue"):
        bundle(dx)
    issues.act(dx.data_root, "pa", {"action": "ack", "key": hit["key"]}, "desktop")
    rebuild(dx)
    assert not held() and bundle(dx)


def test_an_entry_the_cache_lacks_refuses_until_rebuild(dx):
    exclude(dx)
    with pytest.raises(UserError, match="rebuild"):
        bundle(dx)
    rebuild(dx)
    assert bundle(dx)["exclusions"]


@pytest.mark.parametrize("field, value", [("sex", '"female"'), ("birth_year", "1950")])
def test_a_changed_birth_date_or_sex_refuses_until_rebuild(dx, field, value):
    path = dx.data_root / "private" / "profiles.toml"
    head, mine = path.read_text(encoding="utf-8").split("[profiles.pa]", 1)
    kept = [ln for ln in mine.split("[profiles.pb]")[0].splitlines() if not ln.startswith((field, "birth_date"))]
    rest = "[profiles.pb]" + mine.split("[profiles.pb]")[1]
    path.write_text(head + "[profiles.pa]" + "\n".join([*kept, f"{field} = {value}", ""]) + "\n" + rest, encoding="utf-8")
    with pytest.raises(UserError, match="rebuild"):
        bundle(dx)
    rebuild(dx)
    assert bundle(dx)


# ---- the signal table ----------------------------------------------------------------------


def test_the_signal_table_is_empty_until_the_owner_fills_it(dx):
    assert signals.TABLE == () and bundle(dx)["signals"] == []


def test_a_signal_hit_is_in_the_bundle(dx, monkeypatch):
    monkeypatch.setattr(signals, "TABLE", (signals.Signal("s1", frozenset({"oldmycin"}), "Synthetic effect", "Synthetic source"),))
    b = bundle(dx)
    assert [(s["ref"], s["effect"], s["source"]) for s in b["signals"]] == [("signals/s1:it-000000a2", "Synthetic effect", "Synthetic source")]


def test_signals_match_by_name_or_code_and_need_a_source():
    table = (signals.Signal("s1", frozenset({"Fake  Ingredient"}), "effect", "source"),
             signals.Signal("s2", frozenset(), "effect", "source", rxcuis=frozenset({"99"}), loincs=frozenset({"1-1"})))
    items = [{"item_id": "a", "ingredients": [{"name": "fake ingredient", "rxcui": None}]},
             {"item_id": "b", "ingredients": [{"name": "other", "rxcui": "99"}]}, {"item_id": "c", "ingredients": [{"name": "fake", "rxcui": None}]}]
    assert [(h["signal_id"], h["item_id"], h["loincs"]) for h in signals.hits(items, table)] == [("s1", "a", []), ("s2", "b", ["1-1"])]
    with pytest.raises(ValueError):
        signals.Signal("s", frozenset({"x"}), "effect", " ")
    with pytest.raises(ValueError):
        signals.Signal("s", frozenset(), "effect", "source")


# ---- the command -----------------------------------------------------------------------------


def test_the_command_prints_the_bundle_behind_the_read_gates(dx, run):
    code, out, err = run(dx.ctx, "context", ISSUE)
    assert code == 3 and not out  # the settings gate
    confirm_settings(dx)
    code, out, err = run(dx.ctx, "context", ISSUE, "--profile", "pa")
    assert code == 0, err
    assert json.loads(out)["context_hash"] == bundle(dx)["context_hash"]


@pytest.mark.parametrize("argv", [[], ["Quillon"], ["is-00ffffff"], [ISSUE, "--profile", "pb"]])
def test_a_wrong_issue_is_refused_without_echo(dx, run, argv):
    confirm_settings(dx)
    code, out, err = run(dx.ctx, "context", *argv)
    assert code == 2 and not out and "Quillon" not in err


def test_a_birth_date_and_a_name_only_in_profiles_toml_are_masked(dx):
    _profiles(dx, 'brief_name = "Zephyrine Quillfeather"\nbirth_date = 1979-04-17')
    put(dx, issues.UPDATED, stamp(1, 6), issue_id=ISSUE, notes="Quillfeather, Zephyrine, born April 17th, 1979 (4/17/79)")
    rebuild(dx)
    b = bundle(dx)
    assert b["issue"]["notes"].count("[redacted]") == 3
    assert not any(s in json.dumps(b) for s in ("Quillfeather", "Zephyrine", "April 17", "4/17/79"))


def test_a_name_in_an_activity_type_is_not_printed(dx):
    first, last = OWNER.lower().split()
    conn = evidence.sqlite3.connect(dx.ctx.cache_db)
    for n, kind in enumerate((f"{first}_{last}_run", "other", f"{last}_ride", "trail_running")):
        conn.execute("INSERT INTO garmin_activities (profile_id, activity_key, activity_type, start_utc, start_local, local_date, iso_week, "
                     "duration_s, distance_m, source_file) VALUES (1, ?, ?, '', '', ?, ?, 60, 100, 'x')",
                     (f"k{n}", kind, ago(5), evidence._week(ago(5))))
    conn.commit()
    conn.close()
    rows = bundle(dx)["wearable"]["activity_by_week"]
    assert sorted(r["activity_type"] for r in rows) == ["other", "other", "other", "trail_running"]
    assert sorted(r["ref"].split(":", 1)[1] for r in rows) == ["other", "other:withheld-1", "other:withheld-2", "trail_running"]


@pytest.mark.parametrize("kind", ["row_dropped", "document_revised", "document_verified", "dedup_override"])
def test_a_decision_on_a_document_the_cache_lacks_refuses_the_bundle(dx, kind):
    evidence.context(dx.ctx.cache_db, dx.data_root, ISSUE)
    put(dx, kind, stamp(0, 0), doc_id="e" * 16, status="dropped", table="lab_results", row=0)
    with pytest.raises(UserError, match="latest entries"):
        evidence.context(dx.ctx.cache_db, dx.data_root, ISSUE)


def _typed(fx, *pairs):
    """Hand-typed check-in lines, each with its own file day. `events.append` can't write these times."""
    for n, (day, extra) in enumerate(pairs):
        path = fx.data_root / "events" / "pa" / day[:7] / f"desktop-{day}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(f'{{"id": "ev-typed{n}", "kind": "{issues.CHECKIN}", "issue_id": "{ISSUE}", {extra}}}\n')


@pytest.mark.parametrize("pairs", [
    [("2020-01-02", '"ts": null')],
    [("2020-01-02", '"ts": null'), ("2020-01-01", '"ts": ""')],
    [("2020-01-01", '"ts": 0'), ("2020-01-02", '"ts": ""')],
])
def test_an_odd_hand_typed_event_does_not_refuse_the_bundle_for_ever(dx, pairs):
    _typed(dx, *pairs)
    with pytest.raises(UserError, match="latest entries"):
        evidence.context(dx.ctx.cache_db, dx.data_root, ISSUE)
    rebuild(dx)
    evidence.context(dx.ctx.cache_db, dx.data_root, ISSUE)


def test_an_event_without_a_time_comes_first_in_the_files_as_in_the_cache(dx):
    _typed(dx, ("2020-01-02", '"ts": null'), ("2020-01-01", '"ts": "2020-01-01T09:00:00Z"'))
    got = [ev["id"] for _, ev in events.read(dx.data_root, (issues.CHECKIN,), "pa")]
    assert got[:2] == ["ev-typed0", "ev-typed1"]


def test_wearable_metrics_follow_the_preferred_source_and_leave_vendor_scores_out(dx):
    conn = evidence.sqlite3.connect(dx.ctx.cache_db)
    for source, metric, value in (("fit", "weight", 80), ("scale", "weight", 79), ("fit", "fit:heart_points", 30), ("fit", "steps", 5000)):
        conn.execute("INSERT INTO biometrics_daily VALUES (1, ?, ?, ?, ?, '', 'x')", (ago(5), source, metric, value))
    conn.commit()

    def metrics():
        return sorted((r["metric"], r["source"], r["mean"]) for r in bundle(dx)["wearable"]["metrics_by_week"])

    assert metrics() == [("steps", "fit", 5000)]  # two sources and no pick: weight is left out; a vendor score never comes in
    conn.execute("INSERT INTO biometric_source_pick VALUES (1, 'weight', 'scale')")
    conn.commit()
    conn.close()
    assert metrics() == [("steps", "fit", 5000), ("weight", "scale", 79)]


def _two_scales(dx, days: int, odd: int) -> None:
    """Weight from two sources over the last `days` days, the second about 1 % higher but on day `odd`; the first is picked."""
    conn = evidence.sqlite3.connect(dx.ctx.cache_db)
    for n in range(1, days + 1):
        scale = 80 + n % 4 / 10
        fit = scale * (1.3 if n == odd else 1.01 + 0.001 * (n % 3 - 1))
        conn.executemany("INSERT INTO biometrics_daily VALUES (1, ?, ?, 'weight', ?, 'kg', 'x')", [(ago(n), "scale", scale), (ago(n), "fit", fit)])
    conn.execute("INSERT INTO biometric_source_pick VALUES (1, 'weight', 'scale')")
    conn.commit()
    conn.close()


def test_a_week_lists_the_days_the_other_source_differs_beside_its_mean(dx):
    _two_scales(dx, 20, odd=9)
    w = bundle(dx)["wearable"]
    rows = [r for r in w["metrics_by_week"] if r["metric"] == "weight"]
    assert {r["source"] for r in rows} == {"scale"} and sum(r["days"] for r in rows) == 20
    (flagged,) = [r for r in rows if "differs" in r]
    assert flagged["iso_week"] == evidence._week(ago(9)) and flagged["ref"] == f"biometrics_daily/{flagged['iso_week']}:scale:weight"
    (d,) = flagged["differs"]
    assert (d["date"], d["value"], d["other_source"]) == (ago(9), 80.1, "fit") and d["other_value"] == pytest.approx(80.1 * 1.3)
    assert "outside its usual agreement" in w["note"] and "fewer than 14" in w["note"]


def test_under_fourteen_days_both_reported_no_week_lists_a_difference(dx):
    _two_scales(dx, 13, odd=9)
    rows = [r for r in bundle(dx)["wearable"]["metrics_by_week"] if r["metric"] == "weight"]
    assert rows and not any("differs" in r for r in rows)


def test_a_back_dated_checkin_takes_its_days_place_in_the_bundle(dx):
    put(dx, issues.CHECKIN, stamp(1), issue_id=ISSUE, severity=8, local_date=ago(30))  # logged yesterday, about a month ago
    rebuild(dx)
    got = [(c["severity_0_10"], c.get("local_date")) for c in bundle(dx)["checkins"]]
    assert [s for s, _d in got] == [5, 8, 6]
    assert got[1][1] == ago(30)
