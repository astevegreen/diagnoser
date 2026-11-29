"""Small Windows helpers: battery, BitLocker status, volume labels, processes, Edge.

Nothing here needs admin rights or changes a system setting.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"

# File attributes that mean "online-only" on a placeholder file.
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
ONLINE_ONLY_MASK = FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS


def has_battery() -> bool:
    """True when Windows reports a system battery (GetSystemPowerStatus)."""
    if not IS_WINDOWS:
        return False

    class SYSTEM_POWER_STATUS(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_ubyte),
            ("BatteryFlag", ctypes.c_ubyte),
            ("BatteryLifePercent", ctypes.c_ubyte),
            ("SystemStatusFlag", ctypes.c_ubyte),
            ("BatteryLifeTime", wintypes.DWORD),
            ("BatteryFullLifeTime", wintypes.DWORD),
        ]

    status = SYSTEM_POWER_STATUS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return False
    # 128 = no system battery, 255 = unknown status.
    return status.BatteryFlag not in (128, 255)


_BITLOCKER_PS = (
    "$sh = New-Object -ComObject Shell.Application; "
    "foreach ($d in ($env:DIAGNOSER_DRIVES -split ',')) { "
    "  try { $v = $sh.NameSpace($d + '\\').Self.ExtendedProperty('System.Volume.BitLockerProtection') } "
    "  catch { $v = $null }; "
    "  if ($null -eq $v) { \"$d=\" } else { \"$d=$v\" } "
    "}"
)


def bitlocker_protection(drives: list[str]) -> dict[str, int | None]:
    """Read the Shell property System.Volume.BitLockerProtection for each drive ("C:").

    Needs no admin. Returns None for a drive that doesn't report the property.
    """
    result: dict[str, int | None] = {d: None for d in drives}
    if not IS_WINDOWS or not drives:
        return result
    env = dict(os.environ, DIAGNOSER_DRIVES=",".join(drives))
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _BITLOCKER_PS],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return result
    for line in proc.stdout.splitlines():
        drive, _, value = line.strip().partition("=")
        if drive in result and value.strip().lstrip("-").isdigit():
            result[drive] = int(value)
    return result


def volume_label(drive: str) -> str | None:
    """The volume label of a drive root such as "G:" (metadata only; nothing is listed)."""
    if not IS_WINDOWS:
        return None
    buf = ctypes.create_unicode_buffer(261)
    fs = ctypes.create_unicode_buffer(261)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(drive.rstrip("\\") + "\\"), buf, 261, None, None, None, fs, 261
    )
    return buf.value if ok else None


def process_alive(pid: int) -> bool:
    """True if a process with this PID is running. Never signals the process."""
    if pid <= 0:
        return False
    if not IS_WINDOWS:
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ctypes.get_last_error() == 5  # access denied: it exists
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def find_edge() -> Path | None:
    """msedge.exe, from the registry's App Paths, else the standard install folders."""
    if not IS_WINDOWS:
        return None
    import winreg

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as key:
                value, _ = winreg.QueryValueEx(key, None)
                if value and Path(value).is_file():
                    return Path(value)
        except OSError:
            pass
    for var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base:
            candidate = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if candidate.is_file():
                return candidate
    return None


def message_box(title: str, text: str) -> None:
    if IS_WINDOWS:
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)  # MB_ICONINFORMATION
