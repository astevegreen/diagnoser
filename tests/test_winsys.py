"""Windows facts M0 reads (PLAN §9): BitLocker without admin, battery, PIDs, the shortcut."""

import os
import subprocess

from conftest import windows_only

from diagnoser import winsys


@windows_only
def test_bitlocker_reads_the_system_drive_without_admin():
    drive = os.environ.get("SystemDrive", "C:").upper()
    values = winsys.bitlocker_protection([drive])
    assert drive in values
    assert values[drive] is None or isinstance(values[drive], int)


@windows_only
def test_battery_and_process_checks():
    assert isinstance(winsys.has_battery(), bool)
    assert winsys.process_alive(os.getpid())
    assert not winsys.process_alive(999_999_999)


@windows_only
def test_shortcut_points_at_pythonw_serve(fx, run, tmp_path):
    dest = tmp_path / "desk"
    dest.mkdir()
    code, out, err = run(fx.ctx, "shortcut", "--dest", str(dest))
    assert code == 0, err
    lnk = dest / "Diagnoser.lnk"
    assert lnk.is_file()
    ps = "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:L); $s.TargetPath; $s.Arguments; $s.WorkingDirectory"
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                          env=dict(os.environ, L=str(lnk)), capture_output=True, text=True, check=True)
    target, args, cwd = proc.stdout.strip().splitlines()
    assert target.lower().endswith(("pythonw.exe", "python.exe"))
    assert args == "-I -m diagnoser serve"
    assert os.path.normcase(cwd) == os.path.normcase(str(fx.ctx.repo))
    assert str(dest) not in out
