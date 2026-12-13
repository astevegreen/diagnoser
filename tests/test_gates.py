"""The settings gate and the encryption check (PLAN §4.5, §7 Encryption check, Leaks)."""

import pytest
from conftest import confirm_settings

from diagnoser import gates
from diagnoser.errors import EXIT_REFUSED, GateRefused

REAL_DATA = [
    ["inventory"],
    ["extract"],
    ["import"],
    ["rebuild"],
    ["backup", "{dest}"],
    ["backup", "--check", "{dest}/x.tar.age"],
    ["restore", "{dest}/x.tar.age", "{dest}/root"],
    ["query"],
    ["doc"],
    ["context"],
    ["record-differential"],
    ["literature"],
    ["label"],
    ["map", "propose", "Ferritin", "2276-4"],
    ["regimen", "propose", "pa", "Ibuprofen"],
    ["brief", "render", "pa"],
    ["brief", "show"],
    ["brief", "questions"],
]


def _argv(cmd, tmp_path):
    dest = tmp_path / "usb"
    dest.mkdir(exist_ok=True)
    return [a.format(dest=dest) for a in cmd]


@pytest.mark.parametrize("cmd", REAL_DATA, ids=lambda c: " ".join(c))
def test_portable_machine_refuses_real_data_commands_while_bitlocker_is_off(portable_fx, run, tmp_path, cmd):
    confirm_settings(portable_fx)
    code, out, err = run(portable_fx.ctx, *_argv(cmd, tmp_path))
    assert code == EXIT_REFUSED, err
    assert "portable" in err and "BitLocker" in err


def test_portable_machine_refuses_serve(portable_fx, monkeypatch):
    from diagnoser.serve import launcher

    with pytest.raises(GateRefused):
        launcher.serve(portable_fx.ctx, fixtures=False, opener_factory=lambda c, f: (lambda url: None), say=lambda s: None)


def test_portable_machine_refuses_to_reopen_a_running_server(portable_fx, monkeypatch):
    from diagnoser.serve import launcher

    monkeypatch.setattr(launcher, "try_reopen", lambda lock: True)  # a real-mode server is already running
    with pytest.raises(GateRefused):
        launcher.serve(portable_fx.ctx, fixtures=False, opener_factory=lambda c, f: (lambda url: None), say=lambda s: None)


def test_portable_machine_runs_once_bitlocker_is_on(portable_fx, run, bitlocker):
    bitlocker(1)
    code, out, err = run(portable_fx.ctx, "rebuild")
    assert code == 0, err
    assert "warning" not in err


def test_desktop_only_warns(fx, run):
    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    assert "warning: BitLocker reports" in err


def test_serve_fixtures_runs_either_way(portable_fx, monkeypatch):
    from diagnoser.serve import launcher

    started = []
    monkeypatch.setattr(launcher.Server, "run", lambda self: started.append(self.state.mode))
    code = launcher.serve(portable_fx.ctx, fixtures=True, opener_factory=lambda c, f: (lambda url: None), say=lambda s: None)
    assert code == 0 and started == ["fixtures"]


@pytest.mark.parametrize(
    ("cmd", "after"),
    [(["query"], "give one SELECT"), (["doc"], "give a doc_id"), (["context"], "give an issue id"), (["record-differential"], "give an issue id"), (["literature"], "give an issue id"), (["label"], "give a medication-log item id"), (["brief", "show"], "give one profile token")],
    ids=lambda c: " ".join(c) if isinstance(c, list) else "",
)
def test_read_commands_refuse_until_settings_are_confirmed(fx, run, cmd, after):
    code, out, err = run(fx.ctx, *cmd)
    assert code == EXIT_REFUSED
    assert "model-training" in err
    confirm_settings(fx)
    code, out, err = run(fx.ctx, *cmd)
    assert code == 2  # past both gates
    assert after in err


def test_volume_states(fx, bitlocker):
    bitlocker({"C:": 2})
    st = gates.encryption_status(fx.ctx, fx.cfg)
    assert not st.ok and st.problems[0].state == "off"
    bitlocker({"C:": 1})
    assert gates.encryption_status(fx.ctx, fx.cfg).ok
    bitlocker({"C:": 6})
    assert gates.encryption_status(fx.ctx, fx.cfg).ok
    bitlocker({"C:": None})
    st = gates.encryption_status(fx.ctx, fx.cfg)
    assert not st.ok and st.problems[0].state == "not reported"


def test_a_virtual_drive_that_reports_nothing_doesnt_count(fx, bitlocker, monkeypatch):
    from pathlib import Path

    fx.cfg.data_root = Path(r"G:\My Drive\Diagnoser")
    bitlocker({"C:": 1, "G:": None})
    assert gates.encryption_status(fx.ctx, fx.cfg).ok


def test_raw_roots_and_genome_reports_count(fx, bitlocker):
    from pathlib import Path

    fx.cfg.raw_roots = {"r1": Path(r"D:\Scans"), "r2": Path(r"G:\Shared Labs")}
    fx.cfg.genome_reports = Path(r"E:\Genome\results\reports")
    bitlocker({"C:": 1, "D:": 2, "E:": 1, "G:": None})
    st = gates.encryption_status(fx.ctx, fx.cfg)
    vols = {v.drive: v for v in st.volumes}
    assert "raw root r1" in vols["D:"].roles and "Genome reports" in vols["E:"].roles
    assert "D:" in {v.drive for v in st.problems}
    assert not {"E:", "G:"} & {v.drive for v in st.problems}  # on, and virtual
    bitlocker({"C:": 1, "D:": 1, "E:": 2, "G:": None})
    problems = {v.drive for v in gates.encryption_status(fx.ctx, fx.cfg).problems}
    assert "E:" in problems and "D:" not in problems


def test_settings_gate_needs_both_and_a_date(fx):
    from diagnoser.config import AgentSettings

    assert not AgentSettings(True, False, "2026-01-01").confirmed
    assert not AgentSettings(True, True, None).confirmed
    assert AgentSettings(True, True, "2026-01-01").confirmed
    with pytest.raises(GateRefused):
        gates.require_agent_settings(fx.cfg, what="query")
