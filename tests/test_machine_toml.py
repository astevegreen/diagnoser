"""A machine.toml that is malformed or can't be read gives a ConfigError with a fixed text, never a traceback."""

import io
import json
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from diagnoser.config import ConfigError, Context
from diagnoser.guard import hook
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

BAD_CONFIGS = {
    "utf-16": '[machine]\nid = "desktop"\n'.encode("utf-16"),
    "ansi": '[machine]\nid = "desktop"  # caf\u00e9\n'.encode("cp1252"),
    "section is a text": b'machine = "planted"\n',
    "raw root is a number": b"[raw_roots]\nr1 = 5\n",
    "raw_roots is a list": b'raw_roots = ["planted"]\n',
    "extra_denied is a number": b"[guard]\nextra_denied = 5\n",
    "exclude holds a number": b"[inventory]\nexclude = [5]\n",
    "time zone is unknown": b'[time_zones]\npa = "Planted/Nowhere"\n',
    "time zone is a number": b"[time_zones]\npa = 5\n",
    "time_zones is a text": b'time_zones = "planted"\n',
    "time zone key isn't a token": b'[time_zones]\nPlanted = "UTC"\n',
}


def test_each_profiles_time_zone_is_read_and_written_back():
    from datetime import timezone

    from diagnoser.config import MachineConfig

    cfg = MachineConfig.from_toml('[time_zones]\npa = "America/New_York"\npb = " Europe/London "\n')
    assert cfg.time_zones == {"pa": "America/New_York", "pb": "Europe/London"}
    assert cfg.zone("pa").key == "America/New_York" and cfg.zone("pc") is None  # not listed: this machine's zone
    assert MachineConfig.from_toml(cfg.to_toml()).time_zones == cfg.time_zones  # the page's rewrite keeps them
    assert MachineConfig.from_toml(MachineConfig().to_toml()).time_zones == {}
    assert MachineConfig.from_toml('[time_zones]\npa = "UTC"\n').zone("pa").utcoffset(None) == timezone.utc.utcoffset(None)


@pytest.mark.parametrize("data", BAD_CONFIGS.values(), ids=BAD_CONFIGS.keys())
def test_a_malformed_machine_toml_is_reported_without_a_traceback(fx, run, data):
    fx.ctx.machine_toml.write_bytes(data)
    with pytest.raises(ConfigError) as err:
        fx.ctx.load()
    assert str(err.value).startswith("machine.toml") and "planted" not in str(err.value)
    for command, expected in (("doctor", 1), ("rebuild", 2), ("guard", 2)):
        code, out, stderr = run(fx.ctx, command)
        assert code == expected, (command, out, stderr)
        assert "machine.toml" in out + stderr
        assert "Traceback" not in out + stderr and "planted" not in out + stderr and "internal error" not in out + stderr


def test_the_guard_hook_denies_every_call_on_a_malformed_machine_toml(fx, monkeypatch, capsys):
    call = json.dumps({"tool_input": {"command": "git status"}, "cwd": str(fx.ctx.repo)}).encode()
    monkeypatch.setattr(Context, "discover", classmethod(lambda cls: fx.ctx))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(call)))
    assert hook.main(["claude"]) == 0  # the same call passes while the config is good
    fx.ctx.machine_toml.write_bytes(BAD_CONFIGS["utf-16"])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(call)))
    assert hook.main(["claude"]) == 2
    assert "ConfigError" in capsys.readouterr().err


def test_a_machine_toml_that_cannot_be_read_is_reported(fx, run):
    fx.ctx.machine_toml.unlink()
    fx.ctx.machine_toml.mkdir()  # opening a folder raises PermissionError on Windows, as a locked file does
    with pytest.raises(ConfigError, match="can't be read"):
        fx.ctx.load()
    code, out, stderr = run(fx.ctx, "rebuild")
    assert code == 2 and "can't be read" in stderr and "internal error" not in stderr


def test_the_page_shows_a_malformed_machine_toml(fx):
    fx.ctx.machine_toml.write_bytes(BAD_CONFIGS["utf-16"])
    client = TestClient(create_app(ServeState(ctx=fx.ctx, port=54323, mode="fixtures")), base_url="http://127.0.0.1:54323")
    r = client.get("/")
    assert r.status_code == 200 and "UTF-8" in r.text


def test_a_confirmation_date_typed_without_quotes_survives_a_save(fx):
    toml = fx.ctx.machine_toml.read_text(encoding="utf-8")
    fx.ctx.machine_toml.write_text(toml.replace("# confirmed_at = ''", "confirmed_at = 2026-11-29"), encoding="utf-8")
    cfg = fx.ctx.load()
    assert cfg.agent_settings.confirmed_at == "2026-11-29"
    fx.ctx.save(cfg)
    assert fx.ctx.load().agent_settings.confirmed_at == "2026-11-29"
