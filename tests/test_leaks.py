"""No agent-callable command prints a planted string (PLAN §4.5 output rule, §7 Leaks)."""

import re

import dx_scenario
import pytest
from conftest import confirm_settings

from diagnoser import issues
from diagnoser.errors import redact
from diagnoser.fixtures import EMAIL, MRN, OWNER, SSN

AGENT_CALLABLE = [
    ["doctor"],
    ["guard"],
    ["rebuild"],
    ["inventory"],
    ["init", "{root}"],
    ["extract"],
    ["import"],
    ["query", "Testperson"],
    ["query", "SELECT * FROM notes"],
    ["query", "SELECT payload, json_extract(payload, '$.reason') FROM events"],
    ["query", "SELECT * FROM follow_ups"],
    ["doc", "0123456789abcdef"],
    ["record-differential", "Quillon", "{root}"],
    ["record-differential", "Quillon", "-"],
    ["literature", "Quillon"],
    ["clarify", "Quillon", "-"],
    ["clarify", dx_scenario.ISSUE, "{root}"],
    ["literature", dx_scenario.ISSUE, "--context", "Quillon", "--label", "Quillon Testperson"],
    ["literature", dx_scenario.ISSUE, "--context", "0" * 64, "--label", "Quillon Testperson", "--ingredient", "Testperson"],
    ["context", "pa"],
    ["context", "Quillon"],
    ["context", dx_scenario.ISSUE],
    ["label", "hba1c"],
    ["brief", "render", "pa"],
    ["brief", "show"],
    ["brief", "show", "pa"],
    ["brief", "show", "Quillon"],
    ["brief", "show", "quillon"],
    ["brief", "questions"],
    ["brief", "questions", "pa", "--question", "Is Quillon Testperson well?", "--question", "B?", "--question", "C?"],
    ["brief", "questions", "pa", "--question", "Is", "Quillon", "Testperson", "--well"],
    ["brief", "show", "pa", "--Quillon", "Testperson"],
    ["backup", "{dest}"],
    ["backup"],
    ["set-gemini-key"],
    ["backup", "--new-key"],
    ["backup", "--check", "{dest}/Quillon.tar.age"],
    ["restore", "{dest}/Quillon.tar.age", "{root}", "--skip-originals"],
    ["restore", "{dest}/Quillon.tar.age", "{dest}/Testperson"],
    ["share-check"],
    ["map", "propose", "Testperson", "2276-4"],
    ["source", "headers"],
    ["source", "propose", "pa", "quest-labs", "--spec", '{{"layout":"labs","test":"Quillon","value":"Val","collected_at":"Date","date_format":"%Y-%m-%d"}}'],
    ["regimen", "propose", "pa", "Quillon Testperson"],
    ["regimen", "propose", "Testperson", "Ibuprofen"],
]
# These two act on the desktop, not in the terminal: `serve` opens the page, `shortcut` writes a .lnk file.
NOT_RUN = {"serve", "shortcut"}


def test_every_allowlisted_command_is_in_the_leak_list():
    from diagnoser.cli import ALLOWLIST

    assert {c[0] for c in AGENT_CALLABLE} == set(ALLOWLIST) - NOT_RUN


def _assert_clean(fx, text):
    low = text.lower()
    for s in fx.planted:
        assert s.lower() not in low, f"planted string printed: {s!r}"
    assert str(fx.base).lower() not in low
    assert str(fx.base).replace("\\", "/").lower() not in low


@pytest.mark.parametrize("confirmed", [False, True])
# `brief render` prints with real Edge where it is installed: seconds, so it runs last under -n.
@pytest.mark.parametrize("cmd", [pytest.param(c, marks=pytest.mark.slow) if c[:2] == ["brief", "render"] else c for c in AGENT_CALLABLE],
                         ids=lambda c: " ".join(c))
def test_no_planted_strings_in_output(fx, run, tmp_path, cmd, confirmed, monkeypatch):
    import io
    import sys

    from diagnoser import keystore

    monkeypatch.setattr(keystore, "has_gemini_key", lambda: False)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))  # agents run commands without a terminal
    if confirmed:
        confirm_settings(fx)
    dest = tmp_path / "usb"
    dest.mkdir(exist_ok=True)
    if cmd[-1] == dx_scenario.ISSUE:
        dx_scenario.scenario(fx)  # and the gates open, so it prints a whole bundle
        dx_scenario.put(fx, issues.CHECKIN, dx_scenario.stamp(1), issue_id=dx_scenario.ISSUE, notes=f"{OWNER} {MRN} {SSN} {EMAIL}")
    if confirmed and cmd[0] in ("query", "doc", "brief", "context", "map", "regimen"):
        assert run(fx.ctx, "rebuild")[0] == 0  # so they print real rows, not "no cache yet"
    argv = [a.format(root=fx.data_root, dest=dest) for a in cmd]
    code, out, err = run(fx.ctx, *argv)
    _assert_clean(fx, out + err)
    if cmd[-1] == dx_scenario.ISSUE:
        assert code == (0 if confirmed else 3), err


def test_internal_errors_are_redacted_and_logged(fx, run, monkeypatch):
    from diagnoser import rebuild

    def boom(ctx, cfg):
        raise RuntimeError(f"failed reading {fx.data_root}\\private\\identities.json for Quillon Testperson")

    monkeypatch.setattr(rebuild, "run_rebuild", boom)
    code, out, err = run(fx.ctx, "rebuild")
    assert code == 1
    assert "RuntimeError" in err and ".local/logs/error-" in err
    _assert_clean(fx, out + err)
    logs = list(fx.ctx.logs_dir.glob("error-*.log"))
    assert logs and "Traceback" in logs[0].read_text(encoding="utf-8")


def test_redact_replaces_every_path_form():
    labels = {r"C:\Users\testuser\My Drive\Diagnoser": "data root"}
    text = (
        r"C:\Users\testuser\My Drive\Diagnoser\private\x.json and "
        "c:/users/testuser/my drive/diagnoser/staging and /c/Users/testuser/My Drive/Diagnoser and "
        r"D:\Other Folder\file name.pdf and \\server\share\x"
    )
    out = redact(text, labels)
    assert "testuser" not in out and "Other Folder" not in out and "server" not in out
    assert out.count("<data root>") == 3
    assert re.search(r"<path>", out)
