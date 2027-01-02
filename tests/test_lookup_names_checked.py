"""A name is checked against the privacy list when it is sent, not only when it is saved (ARCHITECTURE 5.2)."""

import json
from pathlib import Path

import pytest

from diagnoser import dsld, labels, rxnorm
from diagnoser.errors import UserError

SRC = Path(rxnorm.__file__).parent
MODULES = [rxnorm, labels, dsld]


class Client:
    """Stands in for all three services, and keeps what it was asked."""

    def __init__(self):
        self.asked = []

    def _ask(self, name):
        self.asked.append(name)
        return {}

    label = ingredient = _ask

    def ingredients(self, name):
        self.asked.append(name)
        return []


def _list(root, *names):
    (root / "private").mkdir(exist_ok=True)
    (root / "private" / "identities.json").write_text(json.dumps({"profiles": {"pa": {"names": list(names)}}}), encoding="utf-8")


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__)
def test_a_name_listed_after_it_was_saved_is_not_sent(tmp_path, module):
    client = Client()
    _list(tmp_path, "Quillon Testperson")
    names = ["examplium", "Quillon's mix", "examplium for jo@example.com"]
    n = module.refresh(tmp_path, client, names, pause=0)
    assert client.asked == ["examplium"]
    assert n["not_sent"] == 2 and n["failed"] == 0
    said = module.summary(n)
    assert "2 names weren't sent: each holds" in said and "Quillon" not in said and "jo@" not in said
    assert "sent:" not in module.summary(n | {"not_sent": 0})
    assert module.cached(tmp_path, names[1]) is None  # asked again once the list or the name is put right
    _list(tmp_path, "Somebody Else")
    module.refresh(tmp_path, client, names[:2], pause=0)
    assert client.asked == ["examplium", "Quillon's mix"]


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__)
def test_nothing_is_sent_without_the_privacy_list(tmp_path, module):
    client = Client()
    with pytest.raises(UserError):
        module.refresh(tmp_path, client, ["examplium"], pause=0)
    assert client.asked == []


def test_the_page_doesnt_ask_for_a_lookup_that_can_never_run(fx, monkeypatch):
    from starlette.testclient import TestClient

    from diagnoser.serve.app import create_app
    from diagnoser.serve.page_base import ServeState

    state = ServeState(ctx=fx.ctx, port=8377, mode="real")
    c = TestClient(create_app(state), base_url="http://127.0.0.1:8377", follow_redirects=False)
    c.get("/_auth", params={"t": state.new_token()})
    monkeypatch.setattr(rxnorm, "pending_names", lambda root, profile=None: ["examplium for jo@example.com"])
    page = c.get("/medications?profile=pa").text
    assert "1 name wasn&#39;t sent: it holds" in page and "to look up for this profile" not in page
    assert "jo@" not in page
    c.post("/medications/pa/auto-lookup", data={"auto_lookup_names": "on"}, headers={"Origin": "http://127.0.0.1:8377"})
    assert fx.ctx.load().auto_lookup_med_names
    saved = c.post("/medications/pa", data={"action": "add", "name": "Examplestatin", "item_kind": "rx"}, headers={"Origin": "http://127.0.0.1:8377"})
    assert saved.status_code == 303
    assert state.bg_refs_thread is None


def test_every_lookup_module_checks_before_it_sends():
    """A new service whose module sends names is added to `MODULES`; PubMed's search has its own check (`literature.py`)."""
    senders = {p.stem for p in SRC.rglob("*.py") if "httpx.Client(" in p.read_text(encoding="utf-8")}
    assert senders == {m.__name__.rsplit(".", 1)[-1] for m in MODULES} | {"literature"}
