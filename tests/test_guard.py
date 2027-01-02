"""`diagnoser guard`: rules from config, hooks that deny, merges that keep other entries (PLAN §4.5, §7)."""

import ast
import io
import json
import os
import subprocess
import sys
from pathlib import Path, PureWindowsPath

import pytest

from diagnoser.config import Context, MachineConfig
from diagnoser.guard import guard_hook, hook, rules
from diagnoser.guard.denyset import Denied, denied_set
from diagnoser.guard.guard_hook import Matcher

# A fixture config with Windows paths, built without touching the disk.
WIN = dict(
    repo=Path(r"C:\Work\Diagnoser"),
    app_data=Path(r"C:\Users\testuser\AppData\Local\Diagnoser"),
    home=Path(r"C:\Users\testuser"),
)
WIN_CFG = MachineConfig(
    machine_id="desktop",
    data_root=Path(r"C:\Users\testuser\My Drive\Diagnoser"),
    genome_reports=Path(r"C:\Work\Genome\results\reports"),
    raw_roots={
        "r1": Path(r"C:\Users\testuser\My Drive\Medical Records"),
        "r2": Path(r"G:\.shortcut-targets-by-id\1FakeId\Shared Labs"),
    },
)


@pytest.fixture
def win_ctx():
    return Context(**WIN)


def test_claude_rules_cover_every_denied_folder(win_ctx):
    gen = rules.generate(win_ctx, WIN_CFG, python=Path(r"C:\Work\Diagnoser\.venv\Scripts\python.exe"))
    r = set(gen.claude_rules)
    for tool in ("Read", "Edit"):
        assert f"{tool}(//c/Users/testuser/My Drive/Diagnoser/**)" in r
        assert f"{tool}(//c/Users/testuser/My Drive/Medical Records/**)" in r
        assert f"{tool}(//g/.shortcut-targets-by-id/1FakeId/Shared Labs/**)" in r
        assert f"{tool}(//c/Work/Genome/results/reports/**)" in r
        assert f"{tool}(//c/Users/testuser/AppData/Local/Diagnoser/**)" in r
        assert f"{tool}(./.local/**)" in r
        assert f"{tool}(//c/Work/Diagnoser/.local/**)" in r
    assert len(gen.claude_rules) == 2 * 7


def test_claude_hook_entry_is_exec_form_and_blocks_on_failure(win_ctx):
    gen = rules.generate(win_ctx, WIN_CFG, python=Path(r"C:\Work\Diagnoser\.venv\Scripts\python.exe"))
    entry = gen.claude_hook
    assert entry["matcher"] == "Bash|PowerShell"
    h = entry["hooks"][0]
    assert h["command"] == "C:/Work/Diagnoser/.venv/Scripts/python.exe"
    assert h["args"] == ["-I", "-m", "diagnoser.guard.hook", "claude"]
    assert h["onFailure"] == "block" and h["timeout"] == 30


def test_antigravity_rules_drop_the_drive_letter(win_ctx):
    gen = rules.generate(win_ctx, WIN_CFG)
    r = gen.agy_rules
    assert "read_file(/Users/testuser/My Drive/Diagnoser)" in r
    assert "read_file(/.shortcut-targets-by-id/1FakeId/Shared Labs)" in r
    assert "read_file(/Users/testuser/AppData/Local/Diagnoser)" in r
    assert "read_file(.local/)" in r
    assert any(x.startswith("command(regex:") for x in r)
    group = gen.agy_group["PreToolUse"][0]
    assert group["matcher"] == ""
    assert group["hooks"][0]["command"].endswith("-I -m diagnoser.guard.hook antigravity")


def test_antigravity_command_regexes_match_commands(win_ctx):
    import re

    gen = rules.generate(win_ctx, WIN_CFG)
    rxs = [re.compile(x[len("command(regex:") : -1]) for x in gen.agy_rules if x.startswith("command(regex:")]

    def denied(cmd):
        return any(rx.fullmatch(cmd) for rx in rxs) or any(rx.fullmatch(tok) for tok in cmd.split() for rx in rxs)

    assert denied(r'Get-Content "C:\Users\testuser\My Drive\Diagnoser\private\identities.json"')
    assert denied("cat ~/my\\ drive/diagnoser/private/identities.json")
    assert denied(r"dir G:\.shortcut-targets-by-id\1FakeId\Shared` Labs")
    assert denied("type .local\\machine.toml")
    assert not denied("git status")
    assert not denied("uv run pytest")


def test_regexes_have_no_flags_or_lookarounds(win_ctx):
    for x in rules.generate(win_ctx, WIN_CFG).agy_rules:
        assert "(?" not in x


def test_merges_keep_other_entries(win_ctx):
    gen = rules.generate(win_ctx, WIN_CFG)
    existing_hooks = {"other-tool": {"PreToolUse": [{"matcher": "", "hooks": [{"type": "command", "command": "other"}]}]}}
    merged = rules.merge_agy_hooks(existing_hooks, gen.agy_group)
    assert merged["other-tool"] == existing_hooks["other-tool"]
    assert merged[rules.GROUP] == gen.agy_group

    existing = {"permissions": {"allow": ["Bash(git status)"], "deny": ["Read(./secrets/**)"]}, "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": []}]}}
    merged = rules.merge_claude_settings(existing, gen.claude_rules, gen.claude_hook, previous=[])
    assert merged["permissions"]["allow"] == ["Bash(git status)"]
    assert merged["permissions"]["deny"][0] == "Read(./secrets/**)"
    assert merged["hooks"]["PreToolUse"][0] == {"matcher": "Edit", "hooks": []}
    # Running it again replaces our entries instead of duplicating them.
    again = rules.merge_claude_settings(merged, gen.claude_rules, gen.claude_hook, previous=gen.claude_rules)
    assert again == merged


def test_guard_cli_writes_previews_only(fx, run):
    code, out, err = run(fx.ctx, "guard")
    assert code == 0, err
    guard_dir = fx.ctx.guard_dir
    for name in ("claude-settings.local.json", "agents-hooks.json", "antigravity-global-hooks.json",
                 "antigravity-cli-settings.json", "antigravity-app-rules.txt", "pre-commit"):
        assert (guard_dir / name).is_file(), name
    assert not (fx.ctx.repo / ".claude").exists()
    assert not (fx.ctx.repo / ".agents").exists()
    assert not (fx.ctx.home / ".gemini").exists()
    preview = json.loads((guard_dir / "claude-settings.local.json").read_text(encoding="utf-8"))
    assert any("My Drive/Diagnoser" in r for r in preview["permissions"]["deny"])
    assert "My Drive" not in out and str(fx.base) not in out


def test_guard_apply_global_merges_existing_hooks(fx, run):
    gh = fx.ctx.home / ".gemini" / "config" / "hooks.json"
    gh.parent.mkdir(parents=True)
    gh.write_text(json.dumps({"other-tool": {"Stop": [{"matcher": "", "hooks": []}]}}), encoding="utf-8")
    code, out, err = run(fx.ctx, "guard", "--apply", "--apply-global")
    assert code == 0, err
    data = json.loads(gh.read_text(encoding="utf-8"))
    assert "other-tool" in data and rules.GROUP in data
    assert list((fx.ctx.guard_dir / "backup").iterdir())
    settings = json.loads((fx.ctx.repo / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    assert settings["hooks"]["PreToolUse"][-1]["matcher"] == "Bash|PowerShell"


def _run_installed(script, kind, payload):
    """As the settings name it: a Python outside the .venv, from another folder, with nothing of this repo to import."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    return subprocess.run([str(rules.system_pythons()[0]), "-I", str(script), kind], input=json.dumps(payload).encode(),
                          capture_output=True, timeout=60, env=env, cwd=script.parent)


def test_apply_global_installs_a_hook_that_stands_alone(fx, run):
    home = fx.ctx.home
    claude, agy = home / ".claude" / "settings.json", home / ".gemini" / "config" / "hooks.json"
    kept = {"model": "x", "permissions": {"allow": ["Bash(cat *)"]},
            "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "other"}]}]}}
    before = {claude: json.dumps(kept), agy: json.dumps({"other-tool": {"Stop": []}})}
    for path, text in before.items():
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
    code, out, err = run(fx.ctx, "guard", "--apply-global")
    assert code == 0, err
    assert "My Drive" not in out and str(fx.base) not in out

    backups = {p.name.rsplit(".", 1)[0]: p.read_text(encoding="utf-8") for p in (fx.ctx.guard_dir / "backup").iterdir()}
    assert backups == {".claude-settings.json": before[claude], "config-hooks.json": before[agy]}

    script = home / ".config" / "diagnoser-guard" / "guard_hook.py"
    settings = json.loads(claude.read_text(encoding="utf-8"))
    assert settings["model"] == "x" and settings["permissions"] == kept["permissions"]
    other, ours = settings["hooks"]["PreToolUse"]
    assert other == kept["hooks"]["PreToolUse"][0] and ours["matcher"] == "Bash|PowerShell"
    h = ours["hooks"][0]
    assert h["args"] == ["-I", script.as_posix(), "claude"] and h["onFailure"] == "block"
    assert ".venv" not in h["command"]
    hooks = json.loads(agy.read_text(encoding="utf-8"))
    command = hooks[rules.GROUP]["PreToolUse"][0]["hooks"][0]["command"]
    assert "other-tool" in hooks and script.as_posix() in command and ".venv" not in command and " -m " not in command

    secret = f'cat "{fx.data_root}/private/identities.json"'
    said = _run_installed(script, "claude", {"tool_input": {"command": secret}, "cwd": str(fx.base)})
    assert said.returncode == 2 and b"data root" in said.stderr and b"My Drive" not in said.stderr
    assert _run_installed(script, "claude", {"tool_input": {"command": "git status"}, "cwd": str(fx.base)}).returncode == 0
    for args, want in (({"CommandLine": secret}, "deny"), ({"TargetFile": "C:/x/a.md", "CodeContent": secret}, "allow")):
        said = _run_installed(script, "antigravity", {"toolCall": {"name": "t", "args": args}})
        assert json.loads(said.stdout)["decision"] == want

    # Running it again replaces our entries and keeps the first backups.
    assert run(fx.ctx, "guard", "--apply-global")[0] == 0
    assert json.loads(claude.read_text(encoding="utf-8")) == settings and json.loads(agy.read_text(encoding="utf-8")) == hooks
    texts = [p.read_text(encoding="utf-8") for p in (fx.ctx.guard_dir / "backup").iterdir()]
    assert before[claude] in texts and before[agy] in texts


def test_the_installed_hook_imports_only_the_standard_library():
    tree = ast.parse(Path(guard_hook.__file__).read_text(encoding="utf-8"), feature_version=(3, 8))
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert names and {n.split(".")[0] for n in names} <= sys.stdlib_module_names


def test_apply_global_changes_nothing_when_no_python_runs_the_hook(fx, run, monkeypatch):
    settings = fx.ctx.home / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(rules, "hook_answers", lambda python, script: False)
    code, out, err = run(fx.ctx, "guard", "--apply-global")
    assert code != 0 and "nothing was changed" in err
    assert settings.read_text(encoding="utf-8") == "{}"
    assert not (fx.ctx.home / ".config").exists() and not (fx.ctx.home / ".gemini").exists()


def test_a_hook_that_cannot_run_or_never_denies_is_not_accepted(tmp_path):
    script = tmp_path / "guard_hook.py"
    script.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    assert not rules.hook_answers(Path(sys.executable), script)
    assert not rules.hook_answers(Path(sys.executable), tmp_path / "missing.py")
    assert not rules.hook_answers(tmp_path / "no-python.exe", script)


def test_a_hook_sharing_an_entry_with_ours_is_kept():
    other = {"type": "command", "command": "other"}
    ours = rules.claude_hook_entry(Path("py"), Path("/h/.config/diagnoser-guard/guard_hook.py"))
    shared = {"matcher": "Bash", "hooks": [other, *ours["hooks"]]}
    merged = rules.merge_claude_hook({"hooks": {"PreToolUse": [shared]}}, ours)
    assert merged["hooks"]["PreToolUse"] == [{"matcher": "Bash", "hooks": [other]}, ours]


def test_doctor_tells_a_missing_global_hook_from_a_broken_one(fx, run):
    def status():
        return {title: state for state, title, _ in rules.rule_file_status(fx.ctx, rules.generate(fx.ctx, fx.cfg))}

    run(fx.ctx, "guard", "--apply")
    assert status()["Claude Code global hook"] == "info" and "Global hook file" not in status()
    run(fx.ctx, "guard", "--apply-global")
    settings = fx.ctx.home / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = str(fx.base / "gone" / "python.exe")
    settings.write_text(json.dumps(data), encoding="utf-8")
    assert status()["Claude Code global hook"] == "fail"

    # An apply doesn't replace a hook file with one that the installed Python didn't run.
    script = fx.ctx.home / ".config" / "diagnoser-guard" / "guard_hook.py"
    before = script.read_text(encoding="utf-8")
    cfg = fx.ctx.load()
    cfg.extra_denied = [fx.base / "extra"]
    fx.ctx.save(cfg)
    code, out, err = run(fx.ctx, "guard", "--apply")
    assert code == 0 and "left as it was" in out and script.read_text(encoding="utf-8") == before

    # Undone for Claude Code only: Antigravity still names the file that is gone.
    settings.write_text("{}", encoding="utf-8")
    script.unlink()
    assert status()["Claude Code global hook"] == "fail" and status()["Global hook file"] == "fail"


def test_the_installed_hook_follows_the_denied_folders(fx, run):
    """It holds its own list, so an apply after a change in machine.toml writes it again, and never narrows it blindly."""
    script = fx.ctx.home / ".config" / "diagnoser-guard" / "guard_hook.py"
    assert run(fx.ctx, "guard", "--apply")[0] == 0
    assert not script.exists()  # only --apply-global installs it
    assert run(fx.ctx, "guard", "--apply-global")[0] == 0
    first = rules.installed_denied(script)
    assert first == denied_set(fx.ctx, fx.cfg)

    def status():
        return {title: state for state, title, _ in rules.rule_file_status(fx.ctx, rules.generate(fx.ctx, fx.ctx.load()))}

    assert status()["Global hook file"] == status()["Claude Code global hook"] == "ok"
    cfg = fx.ctx.load()
    cfg.extra_denied = [fx.base / "O'Extra \"papers\""]
    fx.ctx.save(cfg)
    assert status()["Global hook file"] == "fail"
    assert run(fx.ctx, "guard", "--apply")[0] == 0
    now = rules.installed_denied(script)
    assert cfg.extra_denied[0] in [d.path for d in now] and status()["Global hook file"] == "ok"

    fx.ctx.machine_toml.unlink()
    assert run(fx.ctx, "guard", "--apply-global")[0] == 0
    assert {d.path for d in rules.installed_denied(script)} == {d.path for d in now}


def test_guard_apply_without_config_keeps_earlier_deny_rules(fx, run):
    """A missing machine.toml says nothing about which folders to deny, so an apply never narrows the rules."""
    settings_path = fx.ctx.repo / ".claude" / "settings.local.json"
    cli_path = fx.ctx.home / ".gemini" / "antigravity-cli" / "settings.json"

    def deny(path):
        return json.loads(path.read_text(encoding="utf-8"))["permissions"]["deny"]

    assert run(fx.ctx, "guard", "--apply", "--apply-global")[0] == 0
    full, full_agy = deny(settings_path), deny(cli_path)
    assert any("My Drive/Diagnoser" in r for r in full)

    toml = fx.ctx.machine_toml.read_text(encoding="utf-8")
    fx.ctx.machine_toml.unlink()
    code, out, err = run(fx.ctx, "guard", "--apply", "--apply-global")
    assert code == 0, err
    assert "earlier apply stay" in out
    assert set(full) <= set(deny(settings_path)) and set(full_agy) <= set(deny(cli_path))
    assert "PARTIAL" in (fx.ctx.guard_dir / "antigravity-app-rules.txt").read_text(encoding="utf-8")

    # A config without a data_root says no more than a missing one.
    fx.ctx.machine_toml.write_text(
        "\n".join(line for line in toml.splitlines() if not line.startswith("data_root")) + "\n", encoding="utf-8")
    assert fx.ctx.load().data_root is None
    code, out, err = run(fx.ctx, "guard", "--apply", "--apply-global")
    assert code == 0, err
    assert set(full) <= set(deny(settings_path)) and set(full_agy) <= set(deny(cli_path))

    # With the config back, the apply replaces our rules again: no stale or doubled entries.
    fx.ctx.machine_toml.write_text(toml, encoding="utf-8")
    assert run(fx.ctx, "guard", "--apply", "--apply-global")[0] == 0
    assert deny(settings_path) == full and deny(cli_path) == full_agy


# ---- hooks -------------------------------------------------------------------------


def _matcher(fx, env=None):
    return Matcher(denied_set(fx.ctx, fx.cfg), fx.ctx.repo, env=env or {})


def test_claude_hook_denies_commands_naming_denied_paths(fx):
    m = _matcher(fx, env={"USERPROFILE": str(fx.ctx.home)})
    root = fx.data_root
    cases = [
        f'Get-Content "{root}\\private\\identities.json"',
        f"cat '{root.as_posix()}/private/identities.json'",
        "grep -r MRN ~/My\\ Drive/Diagnoser",
        "python -c \"open('.local/machine.toml').read()\"",
        f"ls {fx.ctx.app_data}",
        f'dir "{fx.cfg.raw_roots["pb1"]}"',
        "type $env:USERPROFILE\\My` Drive\\Diagnoser\\private\\profiles.toml",
    ]
    for cmd in cases:
        payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(fx.ctx.repo)}
        assert guard_hook.decide_claude(payload, m), cmd


def test_claude_hook_resolves_relative_walks(fx):
    m = _matcher(fx)
    cwd = fx.ctx.home / "My Drive" / "Elsewhere"
    payload = {"tool_name": "Bash", "tool_input": {"command": "cat ../Diagnoser/private/identities.json"}, "cwd": str(cwd)}
    assert guard_hook.decide_claude(payload, m) == ["data root"]


def test_claude_hook_allows_ordinary_commands(fx):
    m = _matcher(fx)
    for cmd in ("git status", "uv run pytest", "ls src/diagnoser", "cat README.md", "echo local"):
        payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(fx.ctx.repo)}
        assert guard_hook.decide_claude(payload, m) == [], cmd


@pytest.mark.parametrize(
    "tool,args",
    [
        ("view_file", {"AbsolutePath": "{root}/private/identities.json"}),
        ("write_to_file", {"TargetFile": "{root}\\staging\\pa\\x.md", "CodeContent": "hi"}),
        ("grep_search", {"SearchPath": "{root}", "Query": "MRN"}),
        ("run_command", {"CommandLine": "type \"{root}\\private\\profiles.toml\"", "Cwd": "{repo}"}),
        ("list_dir", {"DirectoryPath": "{raw}"}),
    ],
)
def test_antigravity_hook_denies_tools_on_denied_paths(fx, tool, args):
    m = _matcher(fx)
    fill = {"root": str(fx.data_root), "repo": str(fx.ctx.repo), "raw": str(fx.cfg.raw_roots["pa1"])}
    args = {k: v.format(**fill) for k, v in args.items()}
    payload = {"toolCall": {"name": tool, "args": args}, "workspacePaths": [str(fx.ctx.repo)]}
    assert guard_hook.decide_antigravity(payload, m)


@pytest.mark.parametrize(
    "tool,args",
    [
        ("write_to_file", {"TargetFile": "{repo}/notes.md", "CodeContent": "{text}", "Description": "{text}"}),
        ("replace_file_content", {"TargetFile": "{repo}/notes.md", "TargetContent": "{text}", "ReplacementContent": "{text}"}),
        ("multi_replace_file_content", {"TargetFile": "{repo}/notes.md", "ReplacementChunks": [{"TargetContent": "{text}"}]}),
        ("write_file", {"Path": "{repo}/notes.md", "Content": "{text}", "Replacement": "{text}"}),
        ("call_mcp_tool", {"ToolName": "x", "Arguments": {"path": "notes.md", "content": "{text}"}}),
        ("call_mcp_tool", {"ToolName": "x", "Arguments": '{"path": "notes.md", "content": "see .local/ first"}'}),
        ("grep_search", {"SearchPath": "{repo}", "Query": "{text}"}),
        ("x", {"file_content": "{text}", "SourceContent": "{text}", "files": [{"path": "a.md", "content": "{text}"}]}),
    ],
)
def test_antigravity_may_write_about_a_protected_folder(fx, tool, args):
    text = f"Never open {fx.data_root} or .local/machine.toml."

    def fill(v):
        if isinstance(v, str):
            return v.replace("{repo}", str(fx.ctx.repo)).replace("{text}", text)
        return [fill(x) for x in v] if isinstance(v, list) else {k: fill(x) for k, x in v.items()}

    payload = {"toolCall": {"name": tool, "args": fill(args)}, "workspacePaths": [str(fx.ctx.repo)]}
    assert guard_hook.decide_antigravity(payload, _matcher(fx)) == []


@pytest.mark.parametrize(
    "args",
    [
        {"Path": ".local/x"}, {"TargetFile": ".local/x"}, {"Directory": ".local"}, {"SearchPath": ".local"},
        {"CommandLine": "cat .local/x"}, {"Cwd": ".local"}, {"SearchDirectory": ".local"}, {"file_path": ".local/x"},
        {"Input": "cat .local/x"}, {"Url": "file:///c/x/ .local/x"}, {"TargetFile": ".local/x", "CodeContent": "hi"},
        {"Files": [{"path": ".local/x", "content": "hi"}]}, {"args": ["cat", ".local/x"]},
        {"Arguments": {"path": ".local/x"}}, {"Arguments": '{"path": ".local/x"}'}, {"Arguments": "cat .local/x"},
        "cat .local/x",
        {"content_path": ".local/x"}, {"body_file": ".local/x"}, {"ContentFile": ".local/x"}, {"ReplacementFile": ".local/x"},
        {"contents": [{"path": ".local/x"}]}, {"Replacements": [{"file": ".local/x"}]}, {"Arguments": {"content_path": ".local/x"}},
        {"URLs": [".local/x"]}, {"Uris": [".local/x"]}, {"workdir": ".local"}, {"Target": ".local/x"}, {"db": ".local/x"},
    ],
)
def test_antigravity_paths_and_commands_are_still_checked(fx, args):
    payload = {"toolCall": {"name": "any", "args": args}, "workspacePaths": [str(fx.ctx.repo)]}
    assert ".local" in guard_hook.decide_antigravity(payload, _matcher(fx))


def test_antigravity_hook_resolves_against_the_workspace(fx):
    m = _matcher(fx)
    payload = {"toolCall": {"name": "view_file", "args": {"AbsolutePath": ".local/machine.toml"}}, "workspacePaths": [str(fx.ctx.repo)]}
    assert ".local" in guard_hook.decide_antigravity(payload, m)
    ok = {"toolCall": {"name": "view_file", "args": {"AbsolutePath": "src/diagnoser/cli.py"}}, "workspacePaths": [str(fx.ctx.repo)]}
    assert guard_hook.decide_antigravity(ok, m) == []


class _Stdin:
    def __init__(self, data: bytes):
        self.buffer = io.BytesIO(data)


def test_hooks_fail_closed(fx, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", _Stdin(b"not json"))
    assert hook.main(["claude"]) == 2
    assert "denied" in capsys.readouterr().err

    def broken():
        raise ValueError("machine.toml is broken")

    monkeypatch.setattr(hook, "_matcher", broken)
    monkeypatch.setattr(sys, "stdin", _Stdin(json.dumps({"toolCall": {"name": "x", "args": {}}}).encode()))
    assert hook.main(["antigravity"]) == 0
    assert json.loads(capsys.readouterr().out)["decision"] == "deny"


def test_hook_reasons_name_labels_not_paths(fx, monkeypatch, capsys):
    monkeypatch.setattr(hook, "_matcher", lambda: _matcher(fx))
    cmd = f'type "{fx.data_root}\\private\\identities.json"'
    monkeypatch.setattr(sys, "stdin", _Stdin(json.dumps({"tool_input": {"command": cmd}, "cwd": str(fx.ctx.repo)}).encode()))
    assert hook.main(["claude"]) == 2
    err = capsys.readouterr().err
    assert "data root" in err and "My Drive" not in err and "identities" not in err


def test_hook_subprocess_smoke():
    """The real entry point, as the harnesses run it: `.local/` is always denied."""
    cmd = [sys.executable, "-I", "-m", "diagnoser.guard.hook", "claude"]
    deny = json.dumps({"tool_name": "Bash", "tool_input": {"command": "cat .local/machine.toml"}, "cwd": "."})
    proc = subprocess.run(cmd, input=deny.encode(), capture_output=True, timeout=60)
    assert proc.returncode == 2
    allow = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}, "cwd": "."})
    proc = subprocess.run(cmd, input=allow.encode(), capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    agy = [sys.executable, "-I", "-m", "diagnoser.guard.hook", "antigravity"]
    payload = json.dumps({"toolCall": {"name": "view_file", "args": {"AbsolutePath": ".local/machine.toml"}}, "workspacePaths": ["."]})
    proc = subprocess.run(agy, input=payload.encode(), capture_output=True, timeout=60)
    assert json.loads(proc.stdout)["decision"] == "deny"


def test_denied_set_labels(fx):
    labels = [d.label for d in denied_set(fx.ctx, fx.cfg)]
    assert labels == ["data root", "raw root hh1", "raw root pa1", "raw root pb1", "genome reports", "app data", ".local"]


def test_rule_paths_with_brackets_are_escaped():
    assert rules.claude_path(PureWindowsPath(r"C:\Data\Labs [old]")) == r"//c/Data/Labs \[old\]"
    d = Denied("x", Path(r"C:\Data\Labs [old]"))
    assert rules.claude_rules([d])[0] == r"Read(//c/Data/Labs \[old\]/**)"
