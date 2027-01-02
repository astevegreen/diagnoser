"""NIH DSLD lookups: made-up replies in the documented shape, the refcache, and nothing but ingredient names leaving (PLAN §5.2)."""

import socket

import httpx
import pytest
from conftest import confirm_settings

from diagnoser import cli, dsld, events, regimen, rxnorm
from diagnoser.layout import check_layout

SHEET = "https://ods.od.nih.gov/factsheets/Examplium-Consumer/"
GROUPS = [
    {"groupId": "900", "groupName": "Examplium Complex", "category": ["blend"], "synonyms": ["Examplium", "Mixed examplium"], "factsheets": [], "nutrientInfo": []},
    {"groupId": "901", "groupName": "Examplium", "category": ["mineral"], "synonyms": ["Examplium oxide", "Élément X"],
     "factsheets": [{"name": "Examplium, for consumers", "link": SHEET}, {"name": "Elsewhere", "link": "https://nih.gov.example.com/x"},
                    {"name": "Plain", "link": "http://ods.od.nih.gov/x"}, {"name": "Broken", "link": None}],
     "nutrientInfo": [{"cas": "000-00-0"}]},
]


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


def _client(reply=None):
    """A client whose transport answers every lookup with the two groups (DSLD's search is loose), or with `reply`."""
    sent: list[httpx.Request] = []

    def answer(request):
        sent.append(request)
        hits = [{"_index": "i", "_type": "_doc", "_id": g["groupId"], "_score": 1.0, "_source": g} for g in GROUPS]
        return reply or httpx.Response(200, json={"total": {"value": 2, "relation": "eq"}, "max_score": 1.0, "hits": hits})

    return dsld.DSLDClient(transport=httpx.MockTransport(answer)), sent


def _add(fx, profile, item_id, name, ingredients, kind="supplement"):
    def put(event, sec, **fields):
        events.append(fx.data_root, profile, "desktop", events.new(event, f"2026-01-01T09:00:0{sec}Z", item_id=item_id, **fields))

    put(regimen.ADDED, 0, name=name, item_kind=kind, ingredients=ingredients)
    put(regimen.STARTED, 1, date="2026-01-05", precision="day", dose_amount=7, notes="PLANTEDNOTE")


class _Nothing:
    def ingredients(self, name):
        return []

    def label(self, name):
        return {}


def test_a_group_counts_only_by_its_own_name_or_a_synonym():
    client, _ = _client()
    assert client.ingredient(" EXAMPLIUM ") == {  # its own name wins over the first group's synonym
        "groupId": "901", "groupName": "Examplium", "category": ["mineral"], "factsheets": [{"name": "Examplium, for consumers", "link": SHEET}],
    }
    assert client.ingredient("élément x")["groupId"] == "901"
    assert client.ingredient("mixed examplium")["groupId"] == "900"
    assert client.ingredient("exampl") == {}


def test_a_synonym_two_groups_share_is_not_guessed():
    hits = [{"_source": {"groupId": g, "groupName": g, "synonyms": ["Sharedium"]}} for g in ("One", "Two")]
    client, _ = _client(httpx.Response(200, json={"total": {"value": 2}, "hits": hits}))
    assert client.ingredient("sharedium") == {}
    assert client.ingredient("two")["groupId"] == "Two"


@pytest.mark.parametrize("reply", [
    httpx.Response(503), httpx.Response(200, text="<html>"), httpx.Response(200, json=[]), httpx.Response(200, json={"error": "x"}),
    httpx.Response(200, json={"hits": [{"other": 1}]}),
    httpx.Response(200, json={"hits": [{"_source": {"name": "examplium"}}]}),  # renamed fields
    httpx.Response(200, json={"hits": [{"_source": {"groupName": "Other", "synonyms": "examplium"}}]}),
    httpx.Response(200, json={"total": {"value": 1200}, "hits": [{"_source": {"groupName": "Other", "synonyms": []}}]}),  # cut short
])
def test_a_failure_or_another_shape_is_not_cached(tmp_path, reply):
    client, _ = _client(reply)
    assert dsld.refresh(tmp_path, client, ["examplium"], pause=0) == {"fetched": 0, "missing": 0, "failed": 1, "left": 0, "not_sent": 0}
    assert dsld.cached(tmp_path, "examplium") is None


def test_the_cache_is_used_and_a_miss_is_not_asked_again(tmp_path):
    client, sent = _client()
    names = ["examplium", "EXAMPLIUM", "nothingium", "zz"]
    assert dsld.refresh(tmp_path, client, names, limit=3, pause=0)["left"] == 1
    assert dsld.cached(tmp_path, "Examplium")["groupId"] == "901" and dsld.cached(tmp_path, "nothingium") == {}
    before = len(sent)
    assert dsld.refresh(tmp_path, client, ["examplium", "nothingium"], pause=0) == {"fetched": 0, "missing": 0, "failed": 0, "left": 0, "not_sent": 0}
    assert len(sent) == before


def test_the_cache_files_fit_the_layout(fx):
    client, _ = _client()
    dsld.refresh(fx.data_root, client, ["examplium"], pause=0)
    rep = check_layout(fx.data_root)
    assert rep.ok and not rep.warnings


def test_only_vitamins_and_supplements_are_asked(fx):
    _add(fx, "pb", "it-00000000000000b1", "Multi", ["Examplium", " examplium ", "Zincolate"], "vitamin")
    _add(fx, "pb", "it-00000000000000b2", "Pill", ["clopidogrel"], "rx")
    _add(fx, "pb", "it-00000000000000b3", "Box", ["acetaminophen"], "otc")
    _add(fx, "pa", "it-00000000000000b4", "Herb", ["Rootium"])
    assert [rxnorm.fold(n) for n in dsld.pending_names(fx.data_root)] == ["examplium", "rootium", "zincolate"]


def test_cli_import_refs_sends_only_names_and_label_prints_the_cache(fx, run, monkeypatch):
    _add(fx, "pb", "it-00000000000000b1", "PRODUCTNAME", ["Examplium", "Nothingium"])
    _add(fx, "pb", "it-00000000000000b2", "Pill", ["clopidogrel"], "rx")
    confirm_settings(fx)
    assert run(fx.ctx, "rebuild")[0] == 0
    code, out, err = run(fx.ctx, "label", "it-00000000000000b1")
    assert code == 0 and "Examplium: not in the cache yet" in out

    client, sent = _client()
    monkeypatch.setattr(cli, "rxnav_client", _Nothing)
    monkeypatch.setattr(cli, "label_client", _Nothing)
    monkeypatch.setattr(cli, "dsld_client", lambda: client)
    code, out, err = run(fx.ctx, "import", "--refs")
    assert code == 0, err
    assert "Supplements: 1 found in DSLD, 1 not found, 0 failed" in out and "examplium" not in (out + err).lower()
    assert [str(r.url) for r in sent] == [
        f"https://api.ods.od.nih.gov/dsld/v9/ingredient-groups?method=factsheet&term={t}&size=1000" for t in ("examplium", "nothingium")
    ]
    for r in sent:
        assert r.method == "GET" and not r.content and r.headers["user-agent"] == "diagnoser"
        assert set(r.headers) <= {"host", "accept", "accept-encoding", "connection", "user-agent"}

    code, out, err = run(fx.ctx, "label", "it-00000000000000b1")
    assert code == 0, err
    assert "Examplium: Examplium (mineral)" in out and SHEET in out and "Nothingium: DSLD has no single ingredient group" in out
    assert "Interaction data for supplements is thin" in out
    code, out, err = run(fx.ctx, "label", "it-00000000000000b2")
    assert code == 0 and "DSLD" not in out


def test_import_without_refs_asks_nothing(fx, run, monkeypatch):
    confirm_settings(fx)
    monkeypatch.setattr(cli, "dsld_client", lambda: pytest.fail("import asked DSLD without --refs"))
    assert run(fx.ctx, "import")[0] == 0
