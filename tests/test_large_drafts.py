"""A long report can be saved and verified, and typed values outlive a write that fails (PLAN §6 M1 review)."""

import json

import pytest
from fastapi.testclient import TestClient

from diagnoser import inventory, not_mine, review_files, review_form, review_save, review_screen, review_words
from diagnoser.fixtures import stage_review_demo
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8771
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
ROWS = 200


@pytest.fixture
def client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


@pytest.fixture
def doc(fx):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    return inventory.sha256_file(fx.files["letterhead"])[:16]


def _stage_long_report(fx, doc):
    path = review_files.staging_path(fx.data_root, "pa", doc)
    staging = json.loads(path.read_text(encoding="utf-8"))
    first = staging["record"]["lab_results"][0]
    staging["record"]["lab_results"] = [first | {"analyte_raw": f"Synthetic test {i}"} for i in range(ROWS)]
    staging["checks"] = []
    path.write_text(json.dumps(staging), encoding="utf-8")


def _form(m, **changes):
    form = {"drawn_from": m["drawn_from"]} | {f: m["doc"][f] for f in review_words.DOC_FIELDS}
    for lab in m["labs"]:
        form |= {f"lab-{lab['i']}-{f}": v for f, v in lab["values"].items()}
    return form | changes


def test_a_report_of_200_rows_can_be_saved_and_verified(fx, client, doc):
    _stage_long_report(fx, doc)
    last = f"lab-{ROWS - 1}-analyte_raw"
    form = _form(review_screen.screen(fx.data_root, "pa", doc), **{last: "Synthetic last"})
    assert len(form) > 1000
    r = client.post(f"/review/pa/{doc}", data=form | {"action": "draft"}, headers=POST)
    assert (r.status_code, r.headers.get("location")) == (303, f"/review/pa/{doc}?msg=draft")
    assert review_screen.screen(fx.data_root, "pa", doc)["labs"][-1]["values"]["analyte_raw"] == "Synthetic last"
    r = client.post(f"/review/pa/{doc}", data=form | {"action": "verify"}, headers=POST)
    assert (r.status_code, r.headers.get("location")) == (303, "/review/next?msg=verified")
    labs = json.loads(review_files.verified_path(fx.data_root, "pa", doc).read_text(encoding="utf-8"))["lab_results"]
    assert len(labs) == ROWS and labs[-1]["analyte_raw"] == "Synthetic last"


def test_over_1000_profile_choices_can_be_saved(fx, client, monkeypatch):
    got = {}
    monkeypatch.setattr(not_mine, "give", lambda root, choices, machine, **how: got.update(choices) or not_mine.Given(len(choices)))
    form = {f"doc-{i:016x}": "pa" for i in range(1100)}
    r = client.post("/inventory/assign", data=form, headers=POST)
    assert (r.status_code, r.headers.get("location")) == (303, "/inventory?msg=assigned")
    assert len(got) == 1100


@pytest.mark.parametrize("action", ["draft", "verify"])
def test_typed_values_stay_on_the_screen_when_staging_cannot_be_written(fx, client, doc, monkeypatch, action):
    m = review_screen.screen(fx.data_root, "pa", doc)
    review_form.save_draft(fx.data_root, "pa", doc, _form(m, **{"lab-0-value_raw": "77", "lab-2-drop": "on"}))
    before = review_files.staging_path(fx.data_root, "pa", doc).read_bytes()

    def fail(path, text):
        raise PermissionError(13, "locked", "Z:/planted-name.json")

    monkeypatch.setattr(review_save, "atomic_write_text", fail)
    monkeypatch.setattr(review_form, "atomic_write_text", fail)
    typed = _form(m, **{"lab-0-value_raw": "98.6-typed", "lab-1-drop": "on", "action": action})
    r = client.post(f"/review/pa/{doc}", data=typed, headers=POST)
    assert r.status_code == 422 and "planted-name" not in r.text
    assert 'value="98.6-typed"' in r.text and 'value="77"' not in r.text
    assert 'name="lab-1-drop" checked' in r.text and 'name="lab-2-drop" checked' not in r.text  # what was typed, not the older draft
    assert "only in the fields below" in r.text and "Opened where you left off" not in r.text
    assert review_files.staging_path(fx.data_root, "pa", doc).read_bytes() == before
