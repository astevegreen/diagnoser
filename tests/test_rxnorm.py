"""RxNorm through RxNav: recorded replies, the refcache, and nothing but drug names leaving (PLAN §5.2, §7)."""

import json
import socket
import sqlite3
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest
from conftest import confirm_settings

from diagnoser import cli, genome, rxnorm
from diagnoser.layout import check_layout
from diagnoser.rebuild import build

RECORDINGS = json.loads((Path(__file__).parent / "recordings" / "rxnav.json").read_text(encoding="utf-8"))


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
    """An httpx transport that replays the recordings and keeps every request it was sent."""

    def __init__(self, fail=False):
        self.requests: list[httpx.Request] = []
        self.fail = fail

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail:
            return httpx.Response(503)
        query = urlencode(sorted(request.url.params.multi_items()))
        key = request.url.path + (f"?{query}" if query else "")
        if key not in RECORDINGS:
            return httpx.Response(404)
        return httpx.Response(200, json=RECORDINGS[key])


def _client(fail=False):
    rec = Recorded(fail)
    return rxnorm.RxNavClient(transport=httpx.MockTransport(rec)), rec


def test_an_ingredient_resolves_to_itself(tmp_path):
    client, _ = _client()
    assert client.ingredients("Clopidogrel ") == [{"rxcui": "32968", "name": "clopidogrel"}]


def test_a_product_resolves_to_each_ingredient(tmp_path):
    client, _ = _client()
    assert client.ingredients("Examplecet 300/30") == [
        {"rxcui": "161", "name": "acetaminophen"},
        {"rxcui": "2670", "name": "codeine"},
    ]


def test_no_match_is_an_empty_list_and_failure_is_none():
    client, _ = _client()
    assert client.ingredients("notadrug") == []
    failing, _ = _client(fail=True)
    assert failing.ingredients("codeine") is None


def test_only_the_drug_name_leaves(fx):
    """Every request goes to RxNav, and carries only the folded name or an RxCUI RxNav returned."""
    genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-11-30")
    client, rec = _client()
    names = rxnorm.pending_names(fx.data_root)
    rxnorm.refresh(fx.data_root, client, names, pause=0)
    assert rec.requests
    allowed_params = {"name", "search", "tty"}
    for r in rec.requests:
        assert (r.url.scheme, r.url.host) == ("https", "rxnav.nlm.nih.gov")
        assert r.method == "GET" and not r.content
        assert set(r.url.params.keys()) <= allowed_params
        if "name" in r.url.params:
            assert r.url.params["name"] in {rxnorm.fold(n) for n in names}
        assert "cookie" not in r.headers and "authorization" not in r.headers
    sent = " ".join(str(r.url) + str(dict(r.headers)) for r in rec.requests).lower()
    for s in [*fx.planted, "cyp2c19", "metabolizer", "antiplatelet"]:
        assert s.lower() not in sent, s


def test_refresh_caches_and_asks_once(fx):
    genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-11-30")
    client, rec = _client()
    n = rxnorm.refresh(fx.data_root, client, rxnorm.pending_names(fx.data_root), pause=0)
    assert n == {"fetched": 3, "unmatched": 0, "failed": 0, "left": 0, "not_sent": 0}
    assert rxnorm.pending_names(fx.data_root) == []
    asked = len(rec.requests)
    rxnorm.refresh(fx.data_root, client, ["clopidogrel", "CODEINE"], pause=0)
    assert len(rec.requests) == asked
    assert check_layout(fx.data_root).ok  # refcache/rxnav/<hash>.json is an allowed name


def test_a_miss_is_cached_and_a_failure_is_not(tmp_path):
    client, _ = _client()
    assert rxnorm.refresh(tmp_path, client, ["notadrug"], pause=0)["unmatched"] == 1
    assert rxnorm.cached(tmp_path, "notadrug") == []
    failing, _ = _client(fail=True)
    assert rxnorm.refresh(tmp_path, failing, ["codeine"], pause=0)["failed"] == 1
    assert rxnorm.cached(tmp_path, "codeine") is None


def test_refresh_is_capped(tmp_path):
    client, rec = _client()
    n = rxnorm.refresh(tmp_path, client, ["codeine", "tramadol", "clopidogrel"], limit=2, pause=0)
    assert (n["fetched"], n["left"]) == (2, 1)


def test_a_cache_file_for_another_name_is_ignored(tmp_path):
    rxnorm.store(tmp_path, "codeine", [{"rxcui": "2670", "name": "codeine"}])
    path = rxnorm.cache_path(tmp_path, "codeine")
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(data | {"query": "tramadol"}), encoding="utf-8")
    assert rxnorm.cached(tmp_path, "codeine") is None


def test_rebuild_fills_pgx_rxcui_from_the_cache_alone(fx):
    genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-11-30")
    rxnorm.store(fx.data_root, "clopidogrel", [{"rxcui": "32968", "name": "clopidogrel"}])
    rxnorm.store(fx.data_root, "codeine", [{"rxcui": "161", "name": "a"}, {"rxcui": "2670", "name": "b"}])  # ambiguous: left empty
    conn = sqlite3.connect(":memory:")
    counts = build(conn, fx.data_root)  # sockets are blocked: rebuild can't reach RxNav
    assert counts["pgx_rxcui_filled"] == 1
    links = dict(conn.execute("SELECT drug_raw, rxcui FROM pgx_drug_links").fetchall())
    assert links == {"clopidogrel": "32968", "codeine": None, "tramadol": None}


class _NoLabels:
    def label(self, name):
        return {}


def test_cli_import_refs_uses_the_client_and_prints_counts(fx, run, monkeypatch):
    confirm_settings(fx)
    client, rec = _client()
    monkeypatch.setattr(cli, "rxnav_client", lambda: client)
    monkeypatch.setattr(cli, "label_client", lambda: _NoLabels())
    code, out, err = run(fx.ctx, "import", "--refs")
    assert code == 0, err
    assert "RxNorm: 3 name(s) resolved, 0 with no match, 0 failed" in out
    assert "clopidogrel" not in (out + err).lower()


def test_cli_import_without_refs_makes_no_lookup(fx, run, monkeypatch):
    confirm_settings(fx)
    monkeypatch.setattr(cli, "rxnav_client", lambda: pytest.fail("import looked up RxNorm without --refs"))
    code, out, err = run(fx.ctx, "import")
    assert code == 0, err
    assert "RxNorm" not in out


def test_pending_names_for_one_profile_leave_the_others_out(fx):
    from diagnoser import events, regimen

    genome.run_import(fx.data_root, fx.cfg.genome_reports, today="2026-11-30")  # the fixtures' card is pb's
    card = set(rxnorm.pending_names(fx.data_root, "pb"))
    assert card and rxnorm.pending_names(fx.data_root, "pa") == []
    ev = events.new(regimen.ADDED, "2026-01-01T09:00:00Z", item_id="it-00000000000000a1", name="Examplecet",
                    item_kind="rx", ingredients=["Examplecet"])
    events.append(fx.data_root, "pa", "desktop", ev)
    assert rxnorm.pending_names(fx.data_root, "pa") == ["Examplecet"]
    assert set(rxnorm.pending_names(fx.data_root, "pb")) == card
    assert set(rxnorm.pending_names(fx.data_root)) == card | {"Examplecet"}


def test_regimen_ingredients_are_looked_up_and_filled_from_the_cache(fx):
    from diagnoser import events, regimen

    ev = events.new(regimen.ADDED, "2026-01-01T09:00:00Z", item_id="it-00000000000000a1", name="Examplecet 300/30",
                    item_kind="rx", ingredients=["Codeine", "acetaminophen"])
    events.append(fx.data_root, "pa", "desktop", ev)
    assert set(rxnorm.pending_names(fx.data_root)) >= {"Codeine", "acetaminophen"}
    rxnorm.store(fx.data_root, "codeine", [{"rxcui": "2670", "name": "codeine"}])  # acetaminophen not cached yet
    conn = sqlite3.connect(":memory:")
    counts = build(conn, fx.data_root)
    assert counts["regimen_rxcui_filled"] == 1
    (raw,) = conn.execute("SELECT rxcui_ingredients FROM regimen_items").fetchone()
    assert json.loads(raw) == [{"name": "Codeine", "rxcui": "2670"}, {"name": "acetaminophen", "rxcui": None}]


def test_a_no_match_is_retried_after_the_age_and_a_match_never_is(tmp_path):
    from datetime import date, timedelta

    from diagnoser import dsld, labels

    day0 = date(2026, 1, 1)
    before = (day0 + timedelta(days=rxnorm.NO_MATCH_DAYS - 1)).isoformat()
    after = (day0 + timedelta(days=rxnorm.NO_MATCH_DAYS)).isoformat()
    rxnorm.store(tmp_path, "nodrug", [], today=day0.isoformat())
    rxnorm.store(tmp_path, "adrug", [{"rxcui": "1", "name": "A"}], today=day0.isoformat())
    assert rxnorm.cached(tmp_path, "nodrug", today=before) == []
    assert rxnorm.cached(tmp_path, "nodrug", today=after) is None
    assert rxnorm.cached(tmp_path, "adrug", today="2036-01-01") == [{"rxcui": "1", "name": "A"}]
    labels.store(tmp_path, "nolabel", {}, today=day0.isoformat())
    labels.store(tmp_path, "haslabel", {"warnings": ["w"]}, today=day0.isoformat())
    assert labels.cached(tmp_path, "nolabel", today=before) == {}
    assert labels.cached(tmp_path, "nolabel", today=after) is None
    assert labels.cached(tmp_path, "haslabel", today="2036-01-01") == {"warnings": ["w"]}
    dsld.store(tmp_path, "nogroup", {}, today=day0.isoformat())
    assert dsld.cached(tmp_path, "nogroup", today=before) == {}
    assert dsld.cached(tmp_path, "nogroup", today=after) is None


def test_an_undated_no_match_counts_as_expired(tmp_path):
    rxnorm.store(tmp_path, "nodrug", [])
    path = rxnorm.cache_path(tmp_path, "nodrug")
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["fetched"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert rxnorm.cached(tmp_path, "nodrug") is None


def test_an_expired_no_match_is_asked_again_by_refresh(tmp_path):
    rxnorm.store(tmp_path, "notadrug", [], today="2020-01-01")
    client, _ = _client()
    assert rxnorm.pending_names(tmp_path) == []  # nothing pending without events; refresh takes names directly
    assert rxnorm.refresh(tmp_path, client, ["notadrug"], pause=0)["unmatched"] == 1
    assert rxnorm.cached(tmp_path, "notadrug") == []
