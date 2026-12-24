"""`Setup-Diagnoser.cmd`, the file a person double-clicks. The `Setup guide` workflow runs it on a clean machine; this checks what can go wrong in the file itself."""

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from diagnoser import cli

FILE = Path(__file__).resolve().parents[1] / "Setup-Diagnoser.cmd"
TEXT = FILE.read_bytes().decode("ascii")  # cmd.exe and PowerShell 5.1 each guess the encoding of anything else
BATCH, SCRIPT = TEXT.split("#>>> PowerShell", 1)


def test_it_keeps_windows_line_ends():
    assert TEXT.count("\n") == TEXT.count("\r\n") > 100
    assert "*.cmd -text" in (FILE.parent / ".gitattributes").read_text(encoding="utf-8").splitlines()


def test_the_batch_part_ends_before_the_script():
    assert BATCH.rstrip().endswith("exit /b %ERRORLEVEL%")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
def test_windows_powershell_can_parse_the_script():
    check = (
        "$t = [IO.File]::ReadAllText($env:SETUP_FILE); $e = $null; "
        "[void][Management.Automation.Language.Parser]::ParseInput($t.Substring($t.IndexOf('#>>' + '> PowerShell')), [ref]$null, [ref]$e); "
        "$e | ForEach-Object { $_.Message }"
    )
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"} | {"SETUP_FILE": str(FILE)}
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-Command", check], env=env, capture_output=True, text=True, timeout=60)
    assert (proc.returncode, proc.stdout.strip(), proc.stderr.strip()) == (0, "", "")


def test_downloads_are_https_and_the_tool_is_pinned():
    urls = re.findall(r"https?://[^\s'\"]+", TEXT)
    assert len(urls) == 3 and all(u.startswith("https://") for u in urls)
    assert re.search(r"astral-sh/uv/releases/download/\d+\.\d+\.\d+/", TEXT)
    assert re.search(r"\$UvSha256 = '[0-9a-f]{64}'", TEXT)


def test_the_diagnoser_commands_it_runs_exist():
    calls = [re.findall(r"'([^']+)'|(\$\w+)", c) for c in re.findall(r"Invoke-Diagnoser @\(([^)]*)\)", SCRIPT)]
    assert len(calls) == 3
    for call in calls:
        cli.build_parser().parse_args([quoted or "C:/x" for quoted, _ in call])
    hint = re.search(r"such as: uv run diagnoser ([^']+)'", SCRIPT).group(1)
    cli.build_parser().parse_args(shlex.split(hint))
