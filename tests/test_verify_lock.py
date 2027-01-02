"""The advisory verify.lock (PLAN §4.4): the review screen warns when another machine verifies, and never blocks."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from conftest import drawn
from diagnoser import inventory, review_files, review_screen, review_words, verifylock
from diagnoser.fixtures import stage_review_demo
from diagnoser.inventory import sha256_file
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8766
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
NOON = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def rfx(fx):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    return fx


def _write(root, data):
    path = verifylock.lock_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def test_hold_writes_the_machine_and_time_and_nothing_else(fx):
    verifylock.hold(fx.data_root, "desktop", NOON)
    assert json.loads(verifylock.lock_path(fx.data_root).read_text(encoding="utf-8")) == {"machine": "desktop", "at": "2026-12-01T12:00:00Z"}


def test_another_machines_fresh_lock_is_reported(fx):
    verifylock.hold(fx.data_root, "laptop", NOON)
    assert verifylock.other(fx.data_root, "desktop", NOON + timedelta(minutes=7, seconds=30)) == {
        "machine": "laptop", "at": "2026-12-01T12:00:00Z", "minutes": 7}
    assert verifylock.other(fx.data_root, "desktop", NOON - timedelta(minutes=2))["minutes"] == 0  # clocks a little apart


@pytest.mark.parametrize("data, when", [
    (None, NOON),  # no lock
    ({"machine": "desktop", "at": "2026-12-01T12:00:00Z"}, NOON),  # our own
    ({"machine": "laptop", "at": "2026-12-01T12:00:00Z"}, NOON + timedelta(minutes=16)),  # stale
    ({"machine": "laptop", "at": "2026-12-01T12:00:00Z"}, NOON - timedelta(minutes=16)),  # far in the future
    ({"machine": "laptop", "at": "2026-12-01T12:00:00"}, NOON),  # no time zone
    ({"machine": "laptop", "at": "noon"}, NOON),
    ({"machine": "laptop", "at": 5}, NOON),
    ({"machine": "", "at": "2026-12-01T12:00:00Z"}, NOON),
    ({"machine": ["laptop"], "at": "2026-12-01T12:00:00Z"}, NOON),
    ({"at": "2026-12-01T12:00:00Z"}, NOON),
    ("[1, 2]", NOON),
    ("{not json", NOON),
])
def test_no_warning_without_a_fresh_readable_lock_from_another_machine(fx, data, when):
    if data is not None:
        _write(fx.data_root, data)
    assert verifylock.other(fx.data_root, "desktop", when) is None


def test_a_failed_write_is_ignored(fx, monkeypatch):
    def full_disk(*args):
        raise OSError("disk full")

    monkeypatch.setattr(verifylock, "atomic_write_text", full_disk)
    verifylock.hold(fx.data_root, "desktop")  # no error: the lock is advisory
    assert not verifylock.lock_path(fx.data_root).exists()


def _doc(fx):
    return sha256_file(fx.files["letterhead"])[:16]


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def test_the_screen_warns_about_another_machine_and_a_save_takes_the_lock(rfx):
    doc, c = _doc(rfx), _client(rfx)
    verifylock.hold(rfx.data_root, "laptop")
    page = c.get(f"/review/pa/{doc}").text
    assert "Verification may be running on <code>laptop</code>" in page and "less than a minute" in page
    assert json.loads(verifylock.lock_path(rfx.data_root).read_text(encoding="utf-8"))["machine"] == "laptop"  # a GET only reads
    assert c.post(f"/review/pa/{doc}", data={"action": "draft"} | drawn(rfx.data_root, doc), headers=POST).status_code == 303
    assert json.loads(verifylock.lock_path(rfx.data_root).read_text(encoding="utf-8"))["machine"] == rfx.cfg.machine_id
    assert "Verification may be running" not in c.get(f"/review/pa/{doc}").text  # now it is ours


def test_opening_the_screen_writes_nothing(rfx):
    doc, c = _doc(rfx), _client(rfx)

    def files():
        return {p: p.stat().st_mtime_ns for p in rfx.data_root.rglob("*") if p.is_file()}

    before = files()
    assert c.get(f"/review/pa/{doc}").status_code == 200
    assert c.get("/review").status_code == 200
    assert c.get("/review/next").status_code == 303
    assert not verifylock.lock_path(rfx.data_root).exists()
    assert files() == before


def test_a_failed_reopen_leaves_no_lock(rfx):
    doc, c = _doc(rfx), _client(rfx)
    r = c.post(f"/review/pa/{doc}/reopen", headers=POST)  # staged, not verified: nothing to reopen
    assert r.status_code == 303 and r.headers["location"] == "/trends?profile=pa&msg=noreopen"
    assert not verifylock.lock_path(rfx.data_root).exists()


def test_the_warning_never_blocks_a_verify(rfx):
    doc, c = _doc(rfx), _client(rfx)
    verifylock.hold(rfx.data_root, "laptop")
    m = review_screen.screen(rfx.data_root, "pa", doc)
    form = {"drawn_from": m["drawn_from"]} | {f: m["doc"][f] for f in review_words.DOC_FIELDS}
    for lab in m["labs"]:
        form |= {f"lab-{lab['i']}-{f}": v for f, v in lab["values"].items()}
    verifylock.hold(rfx.data_root, "laptop")  # the other machine touches it again
    r = c.post(f"/review/pa/{doc}", data=form | {"lab-0-value_raw": "31", "lab-1-value_raw": "44", "action": "verify"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == f"/review/next?msg=verified&charts=pa/{doc}"
    assert review_files.verified_path(rfx.data_root, "pa", doc).exists()
    assert json.loads(verifylock.lock_path(rfx.data_root).read_text(encoding="utf-8"))["machine"] == rfx.cfg.machine_id
