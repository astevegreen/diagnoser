"""`Setup-Diagnoser.cmd`, the file a person double-clicks. The `Setup guide` workflow runs it whole on a clean machine; this
checks the file itself, and what happens to the person's settings when an update works, fails or is cut off."""

import os
import re
import shlex
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from diagnoser import cli

FILE = Path(__file__).resolve().parents[1] / "Setup-Diagnoser.cmd"
TEXT = FILE.read_bytes().decode("ascii")  # cmd.exe and PowerShell 5.1 each guess the encoding of anything else
BATCH, SCRIPT = TEXT.split("#>>> PowerShell", 1)


def _env(**more):
    """Windows PowerShell can't load its own modules when it inherits the newer PowerShell's module path."""
    return {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"} | more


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
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-Command", check], env=_env(SETUP_FILE=str(FILE)),
                          capture_output=True, text=True, timeout=60)
    assert (proc.returncode, proc.stdout.strip(), proc.stderr.strip()) == (0, "", "")


def test_downloads_are_https_and_the_tool_is_pinned():
    urls = re.findall(r"https?://[^\s'\"]+", TEXT)
    assert len(urls) == 3 and all(u.startswith("https://") for u in urls)
    assert re.search(r"astral-sh/uv/releases/download/\d+\.\d+\.\d+/", TEXT)
    assert re.search(r"\$UvSha256 = '[0-9a-f]{64}'", TEXT)


def test_the_diagnoser_commands_it_runs_exist():
    calls = [re.findall(r"'([^']+)'|(\$\w+)", c) for c in re.findall(r"Invoke-Diagnoser @\(([^)]*)\)", SCRIPT)]
    commands = [[quoted or "C:/x" for quoted, _ in call] for call in calls]
    assert [c[0] for c in commands] == ["init", "shortcut", "guard"]
    for command in commands:
        cli.build_parser().parse_args(command)
    hint = re.search(r"such as: uv run diagnoser ([^']+)'", SCRIPT).group(1)
    cli.build_parser().parse_args(shlex.split(hint))


def test_the_words_that_ask_for_another_papers_folder_match_init_s():
    """The setup file asks again only for a refusal that starts this way; `test_init.py` pins the refusals."""
    assert "-notlike 'the papers folder *'" in SCRIPT


# The real script up to its last part, with the downloads and the app itself played by stand-ins. `version.txt` says which
# copy is in use, and `machine.toml` stands for the person's settings.
STAND_INS = r"""
function Install-Runtime { }
function Install-Uv { }
function Get-App { $f = Join-Path $New 'app\x'; New-Item -ItemType Directory -Force $f | Out-Null; Set-Content "$f\version.txt" 'new'; return $f }
function Install-Packages { if ($env:FAIL -eq 'packages') { throw 'no packages' } }
function Set-Folders([string]$Papers) { New-Item -ItemType Directory -Force "$App\.local" | Out-Null; Set-Content "$App\.local\machine.toml" 'fresh'; return $Papers }
function Invoke-Diagnoser([string[]]$Arguments) { $script:Code = [int]($env:FAIL -eq 'finishing') }
function Add-Icons { return 'none' }
"""


def _stand_in_home(home):
    """The variables that point Windows PowerShell at a made-up person's folder. It has its app-data folder: without
    `AppData\\Local` PowerShell finds none and writes its cache, `Microsoft/`, into the folder the tests run in."""
    (home / "AppData" / "Local").mkdir(parents=True, exist_ok=True)
    return {"LOCALAPPDATA": str(home / "Local"), "USERPROFILE": str(home)}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
def test_the_stand_in_person_has_an_app_data_folder_for_powershell(tmp_path):
    home = tmp_path / "Zoë T"
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                           "[Environment]::GetFolderPath('LocalApplicationData').StartsWith($env:USERPROFILE)"],
                          env=_env(**_stand_in_home(home)), cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert proc.stdout.strip() == "True"


@pytest.fixture
def setup(tmp_path):
    if sys.platform != "win32":
        pytest.skip("Windows PowerShell")
    home = tmp_path / "Zoë T"
    base = home / "Local" / "Programs" / "Diagnoser"
    base.mkdir(parents=True)
    # Two runs at once refuse each other, by a lock the whole Windows session shares: give each parallel test its own.
    assert "'Local\\DiagnoserSetup'" in SCRIPT
    head, tail = SCRIPT.replace("DiagnoserSetup", f"DiagnoserSetup-{uuid.uuid4().hex}").split("$exit = 0", 1)
    script = tmp_path / "setup.ps1"
    script.write_bytes((head + STAND_INS + "$exit = 0" + tail).encode("utf-8-sig"))

    def run(fail=""):
        env = _env(**_stand_in_home(home), DIAGNOSER_SETUP_RECORDS=str(tmp_path), FAIL=fail)
        return subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-STA", "-File", str(script)],
                              env=env, capture_output=True, text=True, errors="replace", timeout=120)

    return base, run


def _copy(folder, version, settings, works=True):
    (folder / ".local").mkdir(parents=True)
    (folder / "version.txt").write_text(version, encoding="utf-8")
    (folder / ".local" / "machine.toml").write_text(settings, encoding="utf-8")
    if works:
        (folder / "setup-finished.txt").write_text("x", encoding="utf-8")


def _in_use(base):
    app = base / "app"
    return tuple(p.read_text(encoding="utf-8").strip() for p in (app / "version.txt", app / ".local" / "machine.toml"))


def _folders(base):
    return sorted(p.name for p in base.iterdir() if p.is_dir())


def test_a_first_setup_leaves_one_working_copy(setup):
    base, run = setup
    proc = run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _in_use(base) == ("new", "fresh") and _folders(base) == ["app"]


def test_an_update_keeps_the_settings(setup):
    base, run = setup
    _copy(base / "app", "old", "mine")
    assert run().returncode == 0
    assert _in_use(base) == ("new", "mine") and _folders(base) == ["app"]


def test_a_failed_update_puts_the_old_copy_back(setup):
    base, run = setup
    _copy(base / "app", "old", "mine")
    assert run(fail="packages").returncode == 1
    assert _in_use(base) == ("old", "mine") and "app-before-update" not in _folders(base)


def test_a_new_copy_that_runs_is_kept_when_the_last_steps_fail(setup):
    base, run = setup
    _copy(base / "app", "old", "mine")
    assert run(fail="finishing").returncode == 1
    assert _in_use(base) == ("new", "mine") and "app-before-update" not in _folders(base)


def test_a_cut_off_update_goes_back_to_the_old_copy(setup):
    # The next update fails too, so what is in use is what the start of that run put back.
    base, run = setup
    _copy(base / "app-before-update", "old", "mine")
    _copy(base / "app", "half", "half", works=False)
    assert run(fail="packages").returncode == 1
    assert _in_use(base) == ("old", "mine")


@pytest.mark.parametrize("half_copy", [False, True])
def test_the_run_after_a_cut_off_update_is_an_ordinary_update(setup, half_copy):
    base, run = setup
    _copy(base / "app-before-update", "old", "mine")
    if half_copy:
        _copy(base / "app", "half", "half", works=False)
    assert run().returncode == 0
    assert _in_use(base) == ("new", "mine") and _folders(base) == ["app"]


def test_settings_changed_since_the_update_are_never_rolled_back(setup):
    # The old copy was left behind although the new one works, and the person has used the new one since.
    base, run = setup
    _copy(base / "app-before-update", "old", "stale")
    _copy(base / "app", "newer", "changed since")
    assert run(fail="packages").returncode == 1
    assert _in_use(base) == ("newer", "changed since")
    assert run().returncode == 0
    assert _in_use(base) == ("new", "changed since") and _folders(base) == ["app"]


@pytest.mark.parametrize("cut_off", [False, True])
def test_nothing_is_touched_while_the_app_is_open(setup, cut_off):
    base, run = setup
    _copy(base / "app", "old", "mine", works=not cut_off)
    if cut_off:
        _copy(base / "app-before-update", "older", "older")
    program = subprocess.Popen([sys.executable, "-c", "print('up', flush=True); input()"], cwd=base / "app",
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        program.stdout.readline()  # it has started, so the folder is held
        proc = run()
    finally:
        program.communicate(b"\n")
    assert proc.returncode == 1 and "Diagnoser is still open" in proc.stdout
    assert "CategoryInfo" not in proc.stdout  # no programmer's details for a problem the person can fix
    assert _in_use(base) == ("old", "mine")


def test_the_guide_and_the_check_use_the_same_link():
    path = "releases/download/windows-setup/Setup-Diagnoser.cmd"
    repo = re.search(r"\$Repo = '([^']+)'", TEXT).group(1) + "/"  # where the setup file itself gets Diagnoser from
    for name in ("README.md", "docs/setup-windows.md", "CHANGELOG.md"):
        links = re.findall(r"https?://[^\s)]+/Setup-Diagnoser\.cmd", (FILE.parent / name).read_text(encoding="utf-8"))
        assert links == [repo + path], name
    workflow = (FILE.parent / ".github" / "workflows" / "setup-guide.yml").read_text(encoding="utf-8")
    assert "https://github.com/${{ github.repository }}/" + path in workflow
