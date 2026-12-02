"""`context`: the evidence bundle, the stale-log gate and the red-flag hold (PLAN §5.3, steps 1 and 2)."""

import json
import socket

import pytest
from conftest import confirm_settings
from dx_scenario import ISSUE, TODAY, add_item, ago, confirm_list, exclude, put, rebuild, scenario, stamp

from diagnoser import cli, evidence, issues, redflags, regimen, signals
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
    assert (b["profile"], b["issue"]["title"], b["issue"]["onset"]) == ("pa", "Left heel pain", ago(100))
    assert [c.get("severity_0_10") for c in b["checkins"]] == [5, 6]
    assert b["labs"] and all(t["newest"][0]["ref"].startswith("lab_results/") for t in b["labs"])
    assert len(evidence.refs(b)) > 5


def test_every_active_item_and_every_one_in_the_window_is_in(dx):
    b = bundle(dx)
    assert [(i["name"], i["active"]) for i in b["medications"]] == [("Fakeprofen", True), ("Oldmycin", False)]
    assert b["medications"][1]["periods"][0]["stop_reason"] == "Finished"


@pytest.mark.parametrize("onset,names", [("", {"Fakeprofen", "Oldmycin", "Ancientol"}), ("2002", {"Fakeprofen", "Oldmycin", "Ancientol"}),
                                         ("2003-06", {"Fakeprofen", "Oldmycin"})])
def test_a_vague_onset_errs_towards_including(dx, onset, names):
    put(dx, issues.UPDATED, stamp(1, 6), issue_id=ISSUE, onset=onset)
    rebuild(dx)
    assert {i["name"] for i in bundle(dx)["medications"]} == names


def test_an_item_added_but_not_started_is_in(dx):
    add_item(dx, "it-000000a4", "Newfakol")
    rebuild(dx)
    assert [i["not_started"] for i in bundle(dx)["medications"]] == [False, False, True]


def test_labels_are_the_filtered_excerpts_and_say_so(dx):
    got = {x["ingredient"]: x for x in bundle(dx)["labels"]}
    assert got["Fakeprofen"]["boxed_warning"] == ["Synthetic boxed warning."]
    assert got["Fakeprofen"]["note"].startswith("Label sections were filtered")
    assert got["Oldmycin"]["status"] == "not_cached"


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
    put(fx, issues.REPORTED, stamp(90), issue_id=ISSUE, issue="Left heel pain")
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


def test_an_entry_the_cache_lacks_refuses_until_rebuild(dx):
    exclude(dx)
    with pytest.raises(UserError, match="rebuild"):
        bundle(dx)
    rebuild(dx)
    assert bundle(dx)["exclusions"]


# ---- the signal table ----------------------------------------------------------------------


def test_the_signal_table_is_empty_until_the_owner_fills_it(dx):
    assert signals.TABLE == () and bundle(dx)["signals"] == []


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
