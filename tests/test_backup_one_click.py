"""The home page's one-click Run encrypted backup, using the folder the last page backup wrote to (Phase 3)."""

from __future__ import annotations

import re
import shutil
import time
from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import backup, setup_actions, setup_fixes
from diagnoser.config import MachineConfig
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 54341
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


@pytest.fixture
def keyed(fx):
    import pyrage

    cfg = fx.ctx.load()
    cfg.backup_recipients = [str(pyrage.x25519.Identity.generate().to_public())]
    fx.ctx.save(cfg)
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return fx, client


def test_the_destination_round_trips_through_machine_toml(tmp_path):
    cfg = MachineConfig(backup_destination=tmp_path / "Backups")
    assert MachineConfig.from_toml(cfg.to_toml()).backup_destination == tmp_path / "Backups"
    assert MachineConfig.from_toml(MachineConfig().to_toml()).backup_destination is None


def test_a_page_backup_remembers_its_folder_and_home_runs_the_next_in_one_click(keyed, tmp_path):
    fx, client = keyed
    home = client.get("/").text
    assert 'id="dash-backup-run"' not in home  # nothing remembered yet
    assert "/setup#backup" in home

    dest = tmp_path / "UsbDrive" / "MountName"
    dest.mkdir(parents=True)
    r = client.post("/setup/run/backup", data={"backup_dest": str(dest)}, headers=POST)
    assert (r.status_code, r.headers.get("location")) == (303, "/setup"), unescape(r.text)[:500]
    assert fx.ctx.load().backup_destination == dest
    assert "MountName" not in client.get("/setup").text  # the notice names it "backup destination"

    home = client.get("/").text
    assert 'id="dash-backup-run"' in home and 'action="/setup/run/backup"' in home
    assert "MountName" not in home and str(dest) not in home  # the page knows only that a folder is remembered
    assert "Leave it empty to use the saved folder" in client.get("/setup").text

    (fx.ctx.local / "backup_status.json").unlink()
    archives = len(list(dest.iterdir()))
    r = client.post("/setup/run/backup", data={}, headers=POST)
    assert (r.status_code, r.headers.get("location")) == (303, "/setup"), unescape(r.text)[:500]
    assert backup.last_status(fx.ctx) is not None
    assert len(list(dest.iterdir())) > archives
    notice = client.get("/setup").text
    assert "MountName" not in notice and str(dest) not in notice


def test_a_remembered_folder_that_is_gone_says_to_plug_the_disk_in(keyed, tmp_path):
    fx, client = keyed
    dest = tmp_path / "Unplugged"
    dest.mkdir()
    cfg = fx.ctx.load()
    cfg.backup_destination = dest
    fx.ctx.save(cfg)
    shutil.rmtree(dest)
    r = client.post("/setup/run/backup", data={}, headers=POST)
    assert "isn&#39;t there. Plug in the external disk" in r.text
    assert "Unplugged" not in r.text


def test_a_typed_folder_wins_over_the_remembered_one(fx, tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    cfg = fx.ctx.load()
    cfg.backup_recipients = ["age1example"]
    cfg.backup_destination = old
    assert setup_actions.validate_backup_dest(fx.ctx, cfg, str(new)) == new
    assert setup_actions.validate_backup_dest(fx.ctx, cfg, "  ") == old


def test_the_remembered_folder_is_redacted_from_messages(fx, tmp_path):
    cfg = fx.ctx.load()
    cfg.backup_destination = tmp_path / "PrivateMount"
    assert fx.ctx.path_labels(cfg)[str(tmp_path / "PrivateMount")] == "backup destination"
    out = setup_fixes.redact_message(fx.ctx, cfg, f"wrote {tmp_path / 'PrivateMount'}")
    assert "PrivateMount" not in out


def test_choosing_a_folder_warns_before_any_backup_and_saves_it(keyed, tmp_path, monkeypatch):
    fx, client = keyed
    dest = tmp_path / "SameDisk"
    dest.mkdir()
    monkeypatch.setattr(backup, "dest_warnings", lambda _cfg, d: ["same disk as your records."] if d.name == "SameDisk" else [])
    assert 'formaction="/setup/backup/folder"' in client.get("/setup").text
    r = client.post("/setup/backup/folder", data={"backup_dest": str(dest)}, headers=POST)
    assert r.status_code == 200 and "look at this first: same disk" in unescape(r.text)
    assert "SameDisk" not in r.text and list(dest.iterdir()) == []  # checked, not backed up
    assert fx.ctx.load().backup_destination == dest
    assert "The saved backup folder: same disk" in client.get("/setup").text  # still said on the next visit

    good = tmp_path / "Usb"
    good.mkdir()
    r = client.post("/setup/backup/folder", data={"backup_dest": str(good)}, headers=POST)
    assert "Leave the box empty and press Run encrypted backup" in r.text and "The saved backup folder:" not in r.text
    assert fx.ctx.load().backup_destination == good and 'id="dash-backup-run"' in client.get("/").text


def test_a_folder_a_backup_would_refuse_is_not_saved(keyed, tmp_path):
    fx, client = keyed
    for bad in (str(fx.data_root / "exports"), str(tmp_path / "NotThere"), "relative", ""):
        r = client.post("/setup/backup/folder", data={"backup_dest": bad}, headers=POST)
        assert r.status_code == 422 and fx.ctx.load().backup_destination is None
        outside = re.sub(r'<input[^>]*id="backup-dest"[^>]*>', "", r.text)  # what was typed stays in its box, and nowhere else
        assert "NotThere" not in outside and str(tmp_path) not in outside
    assert client.get("/setup/backup/folder").headers["location"] == "/setup#backup"


def test_the_check_button_is_a_plain_post_not_a_backup_task():
    from pathlib import Path

    js = (Path(setup_actions.__file__).parent / "serve" / "static" / "enhance.js").read_text(encoding="utf-8")
    assert js.index('event.submitter.hasAttribute("formaction")') < js.index("handleAsyncTaskForm(form);")


def test_a_backup_with_a_stuck_file_never_looks_complete_on_the_page(keyed, tmp_path):
    fx, client = keyed
    (fx.data_root / "inbox" / "Quillon b.json").write_text("{", encoding="utf-8")
    dest = tmp_path / "usb"
    dest.mkdir()
    r = client.post("/setup/run/backup", data={"backup_dest": str(dest)}, headers=POST)
    assert r.status_code == 303 and list(dest.iterdir())
    page = unescape(client.get("/setup").text)
    assert '<p class="banner warn" role="status">Not everything was imported: 1 file(s)' in page
    assert '<p class="banner warn">Last backed up on' in page and '<p class="banner ok">Last backed up on' not in page
    assert "<strong>Quillon b.json</strong>: It is damaged" in page
    home = unescape(client.get("/").text)
    assert "Not everything was imported: 1 file(s) are in that backup" in home

    # Another computer has only the shared count, so it says where the names are.
    (fx.ctx.local / "backup_status.json").unlink()
    page = unescape(client.get("/setup").text)
    assert "Not everything was imported" in page and "Quillon b" not in page and "names them and says why" in page


def test_the_backup_task_ends_with_a_warning_when_a_file_was_stuck(keyed, tmp_path):
    fx, client = keyed
    (fx.data_root / "inbox" / "broken.json").write_text("{", encoding="utf-8")
    dest = tmp_path / "usb"
    dest.mkdir()
    r = client.post("/setup/tasks/backup", data={"backup_dest": str(dest)}, headers=POST | {"Accept": "application/json"})
    assert r.status_code == 202, r.text
    for _ in range(600):
        got = client.get(r.json()["status_url"]).json()
        if got["status"] != "running":
            break
        time.sleep(0.05)
    assert (got["status"], got["level"]) == ("completed", "warn") and "Not everything was imported" in got["message"]
    assert 'class="banner warn"' in client.get(r.json()["status_url"].removesuffix("/status")).text
