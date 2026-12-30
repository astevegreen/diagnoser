"""openFDA labels: recorded replies, the refcache, the filtered excerpt, and `diagnoser label` (PLAN §5.2, §6 M2a, §7)."""

import json
import socket
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest
from conftest import confirm_settings

from diagnoser import cli, events, genome, labels, regimen
from diagnoser.layout import check_layout

RECORDINGS = json.loads((Path(__file__).parent / "recordings" / "openfda.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def privacy_list(tmp_path):
    """A lookup sends nothing without a usable privacy list (`scrub.sendable`)."""
    (tmp_path / "private").mkdir(exist_ok=True)
    (tmp_path / "private" / "identities.json").write_text('{"profiles": {}}', encoding="utf-8")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


class Recorded:
    def __init__(self, fail=False):
        self.requests: list[httpx.Request] = []
        self.fail = fail

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail:
            return httpx.Response(503)
        key = request.url.path + "?" + urlencode(sorted(request.url.params.multi_items()))
        if key not in RECORDINGS:
            return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})
        return httpx.Response(200, json=RECORDINGS[key])


def _client(fail=False):
    rec = Recorded(fail)
    return labels.OpenFDAClient(transport=httpx.MockTransport(rec)), rec


def _add(fx, profile, item_id, name, ingredients, start="2026-01-05", stop=None):
    def put(kind, sec, **fields):
        events.append(fx.data_root, profile, "desktop", events.new(kind, f"2026-01-01T09:00:0{sec}Z", item_id=item_id, **fields))

    put(regimen.ADDED, 0, name=name, item_kind="rx", ingredients=ingredients)
    put(regimen.STARTED, 1, date=start, precision="day", dose_amount=1)
    if stop:
        put(regimen.STOPPED, 2, date=stop, precision="day")


class _NoRx:
    def ingredients(self, name):
        return []


def test_the_client_keeps_only_the_sections_used():
    client, rec = _client()
    got = client.label("Clopidogrel ")
    assert set(got) == {"boxed_warning", "drug_interactions", "adverse_reactions", "warnings_and_cautions", "effective_time"}
    assert rec.requests[0].url.params["search"] == 'openfda.generic_name:"clopidogrel"'


def test_no_label_is_cached_as_empty_and_a_failure_is_not_cached(tmp_path):
    client, _ = _client()
    assert client.label("nonexistentium") == {}
    n = labels.refresh(tmp_path, client, ["nonexistentium", "clopidogrel"], pause=0)
    assert n == {"fetched": 1, "missing": 1, "failed": 0, "left": 0, "not_sent": 0}
    assert labels.cached(tmp_path, "NONEXISTENTIUM") == {}
    bad, _ = _client(fail=True)
    assert labels.refresh(tmp_path, bad, ["examplestatin"], pause=0)["failed"] == 1
    assert labels.cached(tmp_path, "examplestatin") is None


def test_refresh_skips_what_is_cached_and_respects_the_limit(tmp_path):
    client, rec = _client()
    labels.refresh(tmp_path, client, ["clopidogrel"], pause=0)
    n = labels.refresh(tmp_path, client, ["clopidogrel", "examplestatin", "a", "b"], limit=2, pause=0)
    assert n["left"] == 1 and len(rec.requests) == 3


def test_the_cache_passes_the_layout_check(fx):
    client, _ = _client()
    labels.refresh(fx.data_root, client, ["clopidogrel", "nonexistentium"], pause=0)
    rep = check_layout(fx.data_root)
    assert rep.ok


def test_the_excerpt_keeps_the_boxed_warning_and_filters_interactions():
    client, _ = _client()
    label = client.label("clopidogrel")
    ex = labels.excerpt(label, others=["Examplestatin"], cyp_genes=["CYP2C19", "CYP2D6"])
    assert ex["boxed_warning"] == [" ".join(label["boxed_warning"][0].split())]
    kept = ex["drug_interactions"]
    assert len(kept) == 2 and kept[0].startswith("7.1 CYP2C19") and kept[1].startswith("7.2 Examplestatin")
    assert not any("Warfarin" in p or "CYP2C8" in p for p in kept)  # a drug not taken, and a CYP that isn't a PGx gene
    assert ex["adverse_reactions"] == [] and "left out until the owner" in ex["note"]


def test_each_paragraph_and_section_is_capped():
    long = " ".join(["Examplestatin"] * 200)
    label = {"drug_interactions": [f"7.{i} Examplestatin {long}" for i in range(1, 12)]}
    ex = labels.excerpt(label, ["examplestatin"], [])
    assert len(ex["drug_interactions"]) == labels.MAX_PARAGRAPHS and ex["drug_interactions_more"] == 3
    assert all(len(p) <= labels.PARAGRAPH_CAP for p in ex["drug_interactions"])


def test_the_body_system_hook_filters_once_terms_are_set(monkeypatch):
    monkeypatch.setitem(labels.BODY_SYSTEM_TERMS, "example_system", ("bleeding",))
    client, _ = _client()
    ex = labels.excerpt(client.label("clopidogrel"), [], [], body_system="example_system")
    assert len(ex["adverse_reactions"]) == 1 and "term list" in ex["note"]


def test_pending_names_come_from_the_log(fx):
    _add(fx, "pb", "it-00000000000000b1", "Examplecet 300/30", ["Codeine", "acetaminophen"])
    assert labels.pending_names(fx.data_root) == ["acetaminophen", "Codeine"]


def test_cli_label_prints_the_excerpt_from_the_cache(fx, run):
    _add(fx, "pb", "it-00000000000000b1", "Clopi", ["clopidogrel"])
    _add(fx, "pb", "it-00000000000000b2", "Statin", ["examplestatin"])
    _add(fx, "pb", "it-00000000000000b3", "Old", ["warfarin"], start="2019-01-01", stop="2020-01-01")  # stopped long ago: not "recent"
    client, _ = _client()
    labels.refresh(fx.data_root, client, ["clopidogrel"], pause=0)
    genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-11-30")  # the CYP2C19 and CYP2D6 card
    confirm_settings(fx)
    assert run(fx.ctx, "rebuild")[0] == 0
    code, out, err = run(fx.ctx, "label", "it-00000000000000b1")
    assert code == 0, err
    assert "profile pb" in out and "EXAMPLE BOXED TEXT" in out and "7.2 Examplestatin" in out and "7.1 CYP2C19" in out
    assert "Warfarin" not in out and "Not kept" not in out
    code, out, err = run(fx.ctx, "label", "it-00000000000000b1", "--full")
    assert "Warfarin" in out and "adverse_reactions" in out
    code, out, err = run(fx.ctx, "label", "it-00000000000000b2")
    assert code == 0 and "Not in the label cache yet" in out


def test_cli_label_refuses_an_unknown_item(fx, run):
    confirm_settings(fx)
    run(fx.ctx, "rebuild")
    code, out, err = run(fx.ctx, "label", "it-ffffffffffffffff")
    assert code == 2 and "no medication-log item" in err


def test_cli_import_refs_fetches_labels_and_sends_only_names(fx, run, monkeypatch):
    _add(fx, "pb", "it-00000000000000b1", "Clopi", ["clopidogrel"])
    confirm_settings(fx)
    client, rec = _client()
    monkeypatch.setattr(cli, "rxnav_client", lambda: _NoRx())
    monkeypatch.setattr(cli, "label_client", lambda: client)
    code, out, err = run(fx.ctx, "import", "--refs")
    assert code == 0, err
    assert "Labels: 1 fetched" in out
    assert [r.url.params["search"] for r in rec.requests] == ['openfda.generic_name:"clopidogrel"']


def test_import_without_refs_fetches_no_label(fx, run, monkeypatch):
    confirm_settings(fx)
    monkeypatch.setattr(cli, "label_client", lambda: pytest.fail("import fetched a label without --refs"))
    assert run(fx.ctx, "import")[0] == 0


def test_the_allowlist_text_is_fixed():
    assert "test name" not in cli.ALLOWLIST["label"][1]


def test_recent_means_stopped_within_ninety_days(fx):
    import sqlite3

    from diagnoser.rebuild import build

    _add(fx, "pb", "it-00000000000000c1", "Main", ["clopidogrel"])
    _add(fx, "pb", "it-00000000000000c2", "Inside", ["examplestatin"], start="2026-01-01", stop="2026-10-15")  # 46 days before
    _add(fx, "pb", "it-00000000000000c3", "Outside", ["warfarin"], start="2026-01-01", stop="2026-08-01")  # 121 days before
    _add(fx, "pb", "it-00000000000000c4", "Month", ["gemfibrozil"], start="2026-01-01", stop="2026-09")  # a month stop in the window's month
    _add(fx, "pa", "it-00000000000000c5", "Other profile", ["omeprazole"])
    conn = sqlite3.connect(":memory:")
    build(conn, fx.data_root)
    ctx = labels.item_context(conn, "it-00000000000000c1", today="2026-11-30")
    assert ctx["others"] == ["examplestatin", "gemfibrozil"]
    assert labels.item_context(conn, "it-ffffffffffffffff") is None


def test_cyp_families_and_lists_match():
    para = ["7 DRUG INTERACTIONS 7.1 Strong CYP3A inhibitors raise levels. 7.2 Moderate CYP2C9/2C19 inhibitors lower them."]
    assert len(labels.excerpt({"drug_interactions": para}, [], ["CYP3A5"])["drug_interactions"]) == 1
    assert len(labels.excerpt({"drug_interactions": para}, [], ["CYP2C19"])["drug_interactions"]) == 1
    assert labels.excerpt({"drug_interactions": para}, [], ["CYP2D6"])["drug_interactions"] == []


def test_a_number_mid_sentence_doesnt_split_a_paragraph():
    text = ["7.1 Examplestatin Exposure increased 1.5 Fold with it. 7.2 Warfarin Another one."]
    assert labels.paragraphs(text) == ["7.1 Examplestatin Exposure increased 1.5 Fold with it.", "7.2 Warfarin Another one."]


def test_the_label_output_scrubs_a_planted_name(fx, run):
    planted = sorted(fx.planted)[0]
    _add(fx, "pb", "it-00000000000000d1", f"{planted} pill", ["clopidogrel"])
    client, _ = _client()
    labels.refresh(fx.data_root, client, ["clopidogrel"], pause=0)
    confirm_settings(fx)
    run(fx.ctx, "rebuild")
    code, out, err = run(fx.ctx, "label", "it-00000000000000d1")
    assert code == 0, err
    assert planted.lower() not in (out + err).lower()


def test_the_label_output_masks_a_name_and_a_birth_date_only_in_profiles_toml(fx, run):
    from test_brief import _profiles

    _profiles(fx, 'brief_name = "Zephyrine Quillfeather"\nbirth_date = 1979-04-17')
    _add(fx, "pb", "it-00000000000000d1", "Quillfeather pill 4/17/1979", ["clopidogrel"])
    client, _ = _client()
    labels.refresh(fx.data_root, client, ["clopidogrel"], pause=0)
    confirm_settings(fx)
    run(fx.ctx, "rebuild")
    code, out, err = run(fx.ctx, "label", "it-00000000000000d1")
    assert code == 0, err
    assert "[redacted] pill [redacted]" in out and "Quillfeather" not in out and "1979" not in out


def test_a_period_stopped_on_an_unknown_day_counts_as_recent(fx):
    import sqlite3

    from diagnoser.rebuild import build

    _add(fx, "pb", "it-00000000000000d1", "Main", ["clopidogrel"])
    _add(fx, "pb", "it-00000000000000d2", "Open", ["examplestatin"], start="2026-01-01")
    _add(fx, "pb", "it-00000000000000d3", "Stopped sometime", ["warfarin"], start="2020-01-01")
    events.append(fx.data_root, "pb", "desktop", events.new(
        regimen.STOPPED, "2026-01-01T09:00:09Z", item_id="it-00000000000000d3", date=None, precision="unknown"))
    conn = sqlite3.connect(":memory:")
    build(conn, fx.data_root)
    assert conn.execute("SELECT stop_date, stop_precision FROM regimen_periods per JOIN regimen_items USING (item_id) "
                        "WHERE item_id = 'it-00000000000000d3'").fetchone() == (None, "unknown")  # the shape the fix reads
    # Not active, but it may have stopped any day up to now, so it stays in the interaction filter as recent.
    assert labels.item_context(conn, "it-00000000000000d1", today="2026-11-30")["others"] == ["examplestatin", "warfarin"]
