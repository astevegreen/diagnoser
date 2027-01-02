"""Setup's first-run steps: the Mappings step, the look-up button for `import --refs`, and the Medications count (DX RUN-4, RUN-5)."""

from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient

from diagnoser import cli, events, rebuild, regimen, setup_actions, setup_checklist
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 54361
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
JSON_POST = {"Origin": ORIGIN, "Accept": "application/json"}
JSON_GET = {"Accept": "application/json"}
ITEM = "it-00000000000000b1"


class FakeRxNav:
    def __init__(self):
        self.asked = []

    def ingredients(self, name):
        self.asked.append(name)
        return [{"rxcui": "9990001", "name": name.strip().lower()}]


class FakeLabels:
    def __init__(self):
        self.asked = []

    def label(self, ingredient):
        self.asked.append(ingredient)
        return {"boxed_warning": ["Synthetic boxed warning."]}


class FakeDSLD:
    def __init__(self):
        self.asked = []

    def ingredient(self, name):
        self.asked.append(name)
        return None


def _client(fx, mode="real"):
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    if mode == "real":
        assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return state, client


def _add_medication(fx):
    events.append(fx.data_root, "pa", "desktop", events.new(
        regimen.ADDED, "2026-01-01T09:00:00Z", item_id=ITEM, name="Fakeprofen", item_kind="rx", ingredients=["Fakeprofen"]))
    rebuild.run_rebuild(fx.ctx, fx.ctx.load())


def _wait(client, task_id, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/setup/tasks/{task_id}/status", headers=JSON_GET).json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError("the look-up did not finish")


def test_the_refs_button_runs_the_look_up_with_fake_clients(fx, monkeypatch):
    rx, lab, dsld = FakeRxNav(), FakeLabels(), FakeDSLD()
    monkeypatch.setattr(cli, "rxnav_client", lambda: rx)
    monkeypatch.setattr(cli, "label_client", lambda: lab)
    monkeypatch.setattr(cli, "dsld_client", lambda: dsld)
    _, client = _client(fx)
    _add_medication(fx)

    page = client.get("/setup").text
    assert 'action="/setup/run/refs"' in page and 'data-async-task-action="/setup/tasks/refs"' in page
    assert "Look up medication names" in page

    r = client.post("/setup/tasks/refs", headers=JSON_POST)
    assert r.status_code == 202, r.text
    done = _wait(client, r.json()["task_id"])
    assert done["status"] == "completed", done
    assert rx.asked == ["Fakeprofen"] and lab.asked
    assert "RxNorm:" in done["message"] and "Update database" in done["message"]
    assert "fakeprofen" not in done["message"].lower()  # counts only


def test_the_refs_button_refuses_in_the_demo(fx, monkeypatch):
    def refuse():
        raise AssertionError("the demo reached for a reference service")

    monkeypatch.setattr(cli, "rxnav_client", refuse)
    _, client = _client(fx, mode="fixtures")
    r = client.post("/setup/tasks/refs", headers={**JSON_POST})
    assert r.status_code == 422
    assert "Demo mode never calls outside services" in r.json()["error"]


def test_medications_says_how_many_names_are_not_looked_up(fx, monkeypatch):
    _, client = _client(fx)
    _add_medication(fx)
    page = client.get("/medications?profile=pa").text
    assert "1 name to look up for this profile" in page and 'href="/setup#step-meds_issues"' in page
    assert "to look up" not in client.get("/medications?profile=pb").text  # pa's name, not pb's
    rx = FakeRxNav()
    monkeypatch.setattr(cli, "rxnav_client", lambda: rx)
    monkeypatch.setattr(cli, "label_client", lambda: FakeLabels())
    monkeypatch.setattr(cli, "dsld_client", lambda: FakeDSLD())
    setup_actions.run_refs_action(_client(fx)[0], fx.ctx.load())
    assert "to look up" not in client.get("/medications?profile=pa").text


def test_the_checklist_has_a_mappings_step_and_the_hints_name_the_birth_date(fx):
    state, client = _client(fx)
    steps = {s.id: s for s in setup_checklist.build_checklist(state, fx.ctx.load()).steps}
    assert [s.number for s in steps.values()] == list(range(1, 11))
    assert steps["mappings"].number == 9 and steps["mappings"].action_href == "/mappings"
    assert steps["meds_issues"].buttons[0].href == "/setup/run/refs"
    page = client.get("/setup").text
    assert "also hides this date from AI tools" in page


def test_the_mappings_step_counts_test_names_waiting_for_a_code(fx):
    state, _ = _client(fx)
    cfg = fx.ctx.load()
    doc = {"doc_id": "e" * 16, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1,
           "lab_results": [{"page": 1, "collected_at": "2025-05-01", "analyte_raw": "Vitamin D", "value_raw": "40", "value_num": 40.0,
                            "unit_raw": "ng/mL"}]}
    (fx.data_root / "verified" / "pa" / f"{'e' * 16}.json").write_text(json.dumps(doc), encoding="utf-8")
    rebuild.run_rebuild(fx.ctx, cfg)
    step = {s.id: s for s in setup_checklist.build_checklist(state, cfg).steps}["mappings"]
    assert not step.done and "1 test name(s) waiting to be matched" in step.status_text
    assert step.optional and "one chart in Trends" in step.status_text


def test_the_non_js_refs_route_also_refuses_in_the_demo(fx, monkeypatch):
    built = []

    def refuse():
        built.append(1)
        raise AssertionError("the demo reached for a reference service")

    for name in ("rxnav_client", "label_client", "dsld_client"):
        monkeypatch.setattr(cli, name, refuse)
    _, client = _client(fx, mode="fixtures")
    r = client.post("/setup/run/refs", headers=POST)
    assert r.status_code == 422 and not built
    assert "Demo mode never calls outside services" in r.text
