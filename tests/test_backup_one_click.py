"""The home page's one-click Run encrypted backup, using the folder the last page backup wrote to (Phase 3)."""

from __future__ import annotations

import shutil
from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import backup, setup_page
from diagnoser.config import MachineConfig
from diagnoser.serve.app import ServeState, create_app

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
    assert "Leave it empty to use the folder from last time" in client.get("/setup").text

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
    assert setup_page.validate_backup_dest(fx.ctx, cfg, str(new)) == new
    assert setup_page.validate_backup_dest(fx.ctx, cfg, "  ") == old


def test_the_remembered_folder_is_redacted_from_messages(fx, tmp_path):
    cfg = fx.ctx.load()
    cfg.backup_destination = tmp_path / "PrivateMount"
    assert fx.ctx.path_labels(cfg)[str(tmp_path / "PrivateMount")] == "backup destination"
    out = setup_page.redact_message(fx.ctx, cfg, f"wrote {tmp_path / 'PrivateMount'}")
    assert "PrivateMount" not in out
