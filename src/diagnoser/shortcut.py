"""`diagnoser shortcut`: the desktop shortcut that opens the page (PLAN §6, M0).

It runs the venv's `pythonw.exe -I -m diagnoser serve`, so no console window
opens; a failure shows in a message box. Paths reach PowerShell through
environment variables, never through the command text.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from diagnoser.config import Context
from diagnoser.errors import UserError

NAME = "Diagnoser.lnk"
ARGS = "-I -m diagnoser serve"

_PS = r"""
$ErrorActionPreference = 'Stop'
$dir = if ($env:DIAGNOSER_LNK_DIR) { $env:DIAGNOSER_LNK_DIR } else { [Environment]::GetFolderPath('Desktop') }
$lnk = Join-Path $dir $env:DIAGNOSER_LNK_NAME
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = $env:DIAGNOSER_LNK_TARGET
$s.Arguments = $env:DIAGNOSER_LNK_ARGS
$s.WorkingDirectory = $env:DIAGNOSER_LNK_CWD
$s.Description = 'Open the Diagnoser page'
if ($env:DIAGNOSER_LNK_ICON) { $s.IconLocation = $env:DIAGNOSER_LNK_ICON + ',0' }
$s.Save()
"""


def pythonw() -> Path:
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return candidate if candidate.is_file() else exe


def create_shortcut(ctx: Context, dest: Path | None = None) -> str:
    if sys.platform != "win32":
        raise UserError("the desktop shortcut is Windows-only")
    if dest is not None and (not dest.is_absolute() or not dest.is_dir()):
        raise UserError("--dest must be an existing folder, given as an absolute path")
    from diagnoser import winsys

    edge = winsys.find_edge()
    env = dict(
        os.environ,
        DIAGNOSER_LNK_DIR=str(dest or ""),
        DIAGNOSER_LNK_NAME=NAME,
        DIAGNOSER_LNK_TARGET=str(pythonw()),
        DIAGNOSER_LNK_ARGS=ARGS,
        DIAGNOSER_LNK_CWD=str(ctx.repo),
        DIAGNOSER_LNK_ICON=str(edge or ""),
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise UserError("Windows couldn't create the shortcut (PowerShell reported an error).")
    where = "in the given folder" if dest else "on the desktop"
    return f"Created the Diagnoser shortcut {where}. It opens the page in Edge's dedicated profile."
