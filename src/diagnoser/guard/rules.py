"""Generate the agent rules from the denied set, preview them, and apply them.

`diagnoser guard`                writes previews to .local/guard/ and changes nothing else.
`diagnoser guard --apply`        writes .claude/settings.local.json and .agents/hooks.json
                                 (merged, keeping other entries) and installs the pre-commit hook.
`diagnoser guard --apply-global` writes ~/.config/diagnoser-guard/guard_hook.py, a copy of guard/guard_hook.py that
                                 needs neither this repo nor its .venv, and merges it into
                                 ~/.claude/settings.json (Bash|PowerShell) and
                                 ~/.gemini/config/hooks.json (every tool); merges the deny rules into
                                 ~/.gemini/antigravity-cli/settings.json. Every other entry is kept,
                                 and the originals are backed up before anything is written.

The installed copy holds the denied folders as they were when it was written. A later `--apply`, or a restore
that moves a folder, writes it again, and `doctor` says when it is out of date.

The Antigravity App's rules can't be written from here: paste
.local/guard/antigravity-app-rules.txt into Settings, and set "Outside of folder
file access policy" to Always Deny.
"""

from __future__ import annotations

import ast
import copy
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from diagnoser.config import Context, MachineConfig
from diagnoser.errors import UserError
from diagnoser.guard import guard_hook
from diagnoser.guard.denyset import Denied, denied_set
from diagnoser.paths import atomic_write_text

GROUP = "diagnoser-guard"
HOOK_MODULE = "diagnoser.guard.hook"
HOOK_SCRIPT = "diagnoser-guard/guard_hook.py"  # under ~/.config
PRECOMMIT_MODULE = "diagnoser.guard.precommit"
PRECOMMIT_MARK = "# Installed by `diagnoser guard --apply`."

_GITIGNORE_SPECIAL = re.compile(r"([\[\]*?\\])")


# ---- Claude Code -------------------------------------------------------------


def claude_path(p: Path) -> str:
    """`C:\\Users\\x\\My Drive` -> `//c/Users/x/My Drive` (gitignore specials escaped)."""
    drive, rest = os.path.splitdrive(str(p))
    rest = rest.replace("\\", "/").rstrip("/")
    rest = "/".join(_GITIGNORE_SPECIAL.sub(r"\\\1", seg) for seg in rest.split("/"))
    if len(drive) == 2 and drive[1] == ":":
        return f"//{drive[0].lower()}{rest}"
    return "//" + (drive.replace("\\", "/") + rest).lstrip("/")  # UNC or POSIX: absolute


def claude_rules(denied: list[Denied]) -> list[str]:
    rules: list[str] = []
    for d in denied:
        patterns = [f"{claude_path(d.path)}/**"]
        if d.is_local:
            patterns.insert(0, "./.local/**")
        for pat in patterns:
            for tool in ("Read", "Edit"):  # Edit covers NotebookEdit, which Read denies miss
                rule = f"{tool}({pat})"
                if rule not in rules:
                    rules.append(rule)
    return rules


def _slashes(p: Path) -> str:
    return str(p).replace("\\", "/")


def claude_hook_entry(python: Path, script: Path | None = None) -> dict:
    # Exec form: with `args`, Claude Code spawns `command` directly, no shell. `args` and
    # `onFailure` need Claude Code v2.1.295 or later; older versions would skip a failed hook.
    return {
        "matcher": "Bash|PowerShell",
        "hooks": [
            {
                "type": "command",
                "command": _slashes(python),
                "args": ["-I", *([_slashes(script)] if script else ["-m", HOOK_MODULE]), "claude"],
                "timeout": 30,
                "onFailure": "block",
            }
        ],
    }


def _is_ours(h: dict) -> bool:
    text = " ".join([str(h.get("command", "")), *map(str, h.get("args", []) or [])])
    return HOOK_MODULE in text or HOOK_SCRIPT in text.replace("\\", "/")


def _is_our_hook(entry: dict) -> bool:
    return isinstance(entry, dict) and any(_is_ours(h) for h in entry.get("hooks", []))


def _without_ours(entries: list) -> list:
    """The entries less our hooks; another hook that shares an entry with ours stays."""
    out = []
    for e in entries:
        if not _is_our_hook(e):
            out.append(e)
        elif others := [h for h in e["hooks"] if not _is_ours(h)]:
            out.append({**e, "hooks": others})
    return out


def merge_claude_settings(existing: dict, rules: list[str], entry: dict, previous: list[str]) -> dict:
    out = copy.deepcopy(existing)
    perms = out.setdefault("permissions", {})
    old = [r for r in perms.get("deny", []) if r not in previous and r not in rules]
    perms["deny"] = old + rules
    return merge_claude_hook(out, entry)


def merge_claude_hook(existing: dict, entry: dict) -> dict:
    out = copy.deepcopy(existing)
    hooks = out.setdefault("hooks", {})
    hooks["PreToolUse"] = _without_ours(hooks.get("PreToolUse", [])) + [entry]
    return out


# ---- Antigravity -------------------------------------------------------------


def agy_path(p: Path) -> str:
    """Antigravity strips drive letters and turns `\\` into `/`."""
    drive, rest = os.path.splitdrive(str(p))
    return rest.replace("\\", "/").rstrip("/") or "/"


def _ci_regex(text: str) -> str:
    """A regex for `text` that ignores case and accepts `\\` or `/`, with no flags or lookarounds."""
    out = []
    for ch in text:
        if ch in "/\\":
            out.append(r"[\\/]+")
        elif ch == " ":
            out.append(r"[\\`]? ")
        elif ch.isalpha() and ch.lower() != ch.upper():
            out.append(f"[{ch.lower()}{ch.upper()}]")
        else:
            out.append(re.escape(ch))
    return "".join(out)


# Plain groups only: no flags, lookarounds or (?:...), because Antigravity's regex
# engine isn't documented. Case is spelled out, as everywhere in these rules.
_LOCAL_TOKEN = r"""["']?(\.{1,2}[\\/])*\.[lL][oO][cC][aA][lL]([\\/].*)?["']?"""
_LOCAL_LINE = r""".*[\s"'=](\.{1,2}[\\/])*\.[lL][oO][cC][aA][lL]([\\/\s"'].*)?"""


def agy_command_regexes(d: Denied, repo: Path) -> list[str]:
    """Antigravity evaluates `regex:` per whitespace token, anchored, or across the whole line."""
    full = agy_path(d.path)
    parts = [p for p in full.split("/") if p]
    pieces = [full]
    if len(parts) >= 2:
        suffix = "/".join(parts[-2:])
        if suffix.lower() not in agy_path(repo).lower():
            pieces.append(suffix)
    tail = full.rsplit(" ", 1)[-1]
    if " " in full and "/" in tail.strip("/") and len(tail) >= 8:
        pieces.append(tail)  # the space-free tail, for per-token matching
    out = []
    for piece in pieces:
        rx = f".*{_ci_regex(piece)}.*"
        if rx not in out:
            out.append(rx)
    if d.is_local:
        out += [_LOCAL_TOKEN, _LOCAL_LINE]
    return out


def agy_rules(denied: list[Denied], repo: Path) -> list[str]:
    rules: list[str] = []
    for d in denied:
        if d.is_local:
            rules.append("read_file(.local/)")
        rules.append(f"read_file({agy_path(d.path)})")
    for d in denied:
        rules += [f"command(regex:{rx})" for rx in agy_command_regexes(d, repo)]
    seen: set[str] = set()
    return [r for r in rules if not (r in seen or seen.add(r))]


def _quoted(p: Path) -> str:
    text = _slashes(p)
    return f'"{text}"' if " " in text else text


def hook_command_string(python: Path, kind: str, script: Path | None = None) -> str:
    return f"{_quoted(python)} -I {_quoted(script) if script else f'-m {HOOK_MODULE}'} {kind}"


def agy_hooks_group(python: Path, script: Path | None = None) -> dict:
    return {
        "PreToolUse": [
            {
                "matcher": "",
                "hooks": [{"type": "command", "command": hook_command_string(python, "antigravity", script), "timeout": 30}],
            }
        ]
    }


def merge_agy_hooks(existing: dict, group: dict) -> dict:
    out = copy.deepcopy(existing)
    out[GROUP] = group
    return out


def merge_agy_cli_settings(existing: dict, rules: list[str], previous: list[str]) -> dict:
    out = copy.deepcopy(existing)
    perms = out.setdefault("permissions", {})
    old = [r for r in perms.get("deny", []) if r not in previous and r not in rules]
    perms["deny"] = old + rules
    return out


# ---- the hook installed for every folder ------------------------------------------

_BLANK = "\nINSTALLED = None\n"
_FILLED = re.compile(r"^INSTALLED = ('.*'|\".*\")$", re.MULTILINE)


def installed_denied(script: Path) -> list[Denied]:
    """The folders an installed guard_hook.py denies; none when there is no such file."""
    try:
        found = _FILLED.search(script.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    try:
        data = json.loads(ast.literal_eval(found[1]))
        return [Denied(label, Path(path), is_local) for label, path, is_local in data["denied"]]
    except (TypeError, ValueError, KeyError, SyntaxError):
        raise ValueError("the installed guard_hook.py isn't one that Diagnoser wrote") from None


def hook_script(ctx: Context, gen: Generated) -> str:
    """guard_hook.py with this machine's denied folders filled in: standard library only, and no repo or .venv needed."""
    denied = list(gen.denied)
    if gen.keep_previous:  # nothing says an installed folder is stale, so it stays
        paths = {d.path for d in denied}
        denied = [d for d in installed_denied(Targets.for_ctx(ctx).hook_script) if d.path not in paths] + denied
    data = json.dumps({"repo": str(ctx.repo), "denied": [[d.label, str(d.path), d.is_local] for d in denied]})
    source = Path(guard_hook.__file__).read_text(encoding="utf-8")
    if source.count(_BLANK) != 1:
        raise ValueError("guard_hook.py has no single INSTALLED line to fill in")
    return source.replace(_BLANK, f"\nINSTALLED = {data!r}\n")


def system_pythons() -> list[Path]:
    """Pythons outside any virtual environment, best first: those on PATH, then the one this .venv was made from.

    The Microsoft Store's stand-in is left out: it opens the Store and runs nothing."""
    out: list[Path] = []
    names = ("python.exe",) if os.name == "nt" else ("python3", "python")
    base = Path(getattr(sys, "_base_executable", None) or sys.executable)
    found = [Path(folder) / name for folder in os.environ.get("PATH", "").split(os.pathsep) if folder for name in names]
    for p in [*found, base.with_name("python.exe") if os.name == "nt" else base]:
        if "windowsapps" in str(p).lower() or (p.parent.parent / "pyvenv.cfg").exists():
            continue
        if p.is_absolute() and p.is_file() and p not in out:
            out.append(p)
    return out


def hook_answers(python: Path, script: Path) -> bool:
    """Whether this Python runs the script and it denies and allows as it should, for both agents."""
    for command, denied in (("cat .local/machine.toml", True), ("git status", False)):
        for kind, payload in (
            ("claude", {"tool_input": {"command": command}, "cwd": "."}),
            ("antigravity", {"toolCall": {"name": "run_command", "args": {"CommandLine": command, "Cwd": "."}}}),
        ):
            try:
                proc = subprocess.run([str(python), "-I", str(script), kind], input=json.dumps(payload).encode(),
                                      capture_output=True, timeout=30,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # the page may run under pythonw
                if kind == "claude":
                    ok = proc.returncode == (2 if denied else 0) and (b"(.local)" in proc.stderr) == denied
                else:
                    said = json.loads(proc.stdout)
                    ok = said["decision"] == ("deny" if denied else "allow") and ("(.local)" in said.get("reason", "")) == denied
            except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
                return False
            if not ok:
                return False
    return True


# ---- pre-commit ----------------------------------------------------------------


def precommit_script(python: Path) -> str:
    exe = str(python).replace("\\", "/")
    return f'#!/bin/sh\n{PRECOMMIT_MARK}\n# Blocks data files and data paths.\nexec "{exe}" -I -m {PRECOMMIT_MODULE}\n'


# ---- generate, preview, apply ---------------------------------------------------


@dataclass
class Generated:
    denied: list[Denied]
    claude_rules: list[str]
    claude_hook: dict
    agy_rules: list[str]
    agy_group: dict
    precommit: str
    notes: list[str] = field(default_factory=list)
    # No machine.toml: nothing says an earlier apply's deny rules are stale, so they stay.
    keep_previous: bool = False


def generate(ctx: Context, cfg: MachineConfig | None, python: Path | None = None) -> Generated:
    python = Path(python or sys.executable)
    denied = denied_set(ctx, cfg)
    notes = []
    keep_previous = cfg is None or cfg.data_root is None  # no config to say an earlier rule is stale
    if cfg is None:
        notes.append("No machine.toml yet, so only the app-data folder and .local/ are added; deny rules from an "
                     "earlier apply stay. Run `uv run diagnoser init`.")
    elif keep_previous:
        notes.append("machine.toml has no data_root, so deny rules from an earlier apply stay. "
                     "Run `uv run diagnoser init <data root>`.")
    if any(_GITIGNORE_SPECIAL.search(str(d.path).replace("\\", "")) for d in denied):
        notes.append("A denied path has [ ] * or ?; check the escaped Claude Code rule with /status.")
    if " " in str(python):
        notes.append("The venv's python path has a space; check that Antigravity runs the hook command.")
    if any(" " in str(p) for p in (ctx.home, *system_pythons()[:1])):
        notes.append("Your user folder's path or the system Python's has a space; after --apply-global, check that "
                     "Antigravity runs the hook command.")
    return Generated(
        denied=denied,
        claude_rules=claude_rules(denied),
        claude_hook=claude_hook_entry(python),
        agy_rules=agy_rules(denied, ctx.repo),
        agy_group=agy_hooks_group(python),
        precommit=precommit_script(python),
        notes=notes,
        keep_previous=keep_previous,
    )


def _read_json(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    data = json.loads(text) if text.strip() else {}
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return data


def _dump(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


@dataclass
class Targets:
    claude_settings: Path
    agents_hooks: Path
    precommit: Path
    agy_global_hooks: Path
    agy_cli_settings: Path
    claude_global: Path
    hook_script: Path

    @classmethod
    def for_ctx(cls, ctx: Context) -> "Targets":
        return cls(
            claude_settings=ctx.repo / ".claude" / "settings.local.json",
            agents_hooks=ctx.repo / ".agents" / "hooks.json",
            precommit=ctx.repo / ".git" / "hooks" / "pre-commit",
            agy_global_hooks=ctx.home / ".gemini" / "config" / "hooks.json",
            agy_cli_settings=ctx.home / ".gemini" / "antigravity-cli" / "settings.json",
            claude_global=ctx.home / ".claude" / "settings.json",
            hook_script=ctx.home / ".config" / HOOK_SCRIPT,
        )


def _applied(ctx: Context) -> dict:
    return _read_json(ctx.guard_dir / "applied.json")


def merged_outputs(ctx: Context, gen: Generated, python: Path | None = None) -> dict[str, dict]:
    """`python` runs the hook installed for every folder; a preview names the first one that would be tried."""
    t = Targets.for_ctx(ctx)
    python = python or next(iter(system_pythons()), Path("python"))
    prev = {} if gen.keep_previous else _applied(ctx)  # rules not in prev are never removed
    return {
        "claude": merge_claude_settings(_read_json(t.claude_settings), gen.claude_rules, gen.claude_hook, prev.get("claude_deny", [])),
        "agents": merge_agy_hooks(_read_json(t.agents_hooks), gen.agy_group),
        "agy_global": merge_agy_hooks(_read_json(t.agy_global_hooks), agy_hooks_group(python, t.hook_script)),
        "claude_global": merge_claude_hook(_read_json(t.claude_global), claude_hook_entry(python, t.hook_script)),
        "agy_cli": merge_agy_cli_settings(_read_json(t.agy_cli_settings), gen.agy_rules, prev.get("agy_deny", [])),
    }


def app_rules_text(gen: Generated) -> str:
    lines = [
        "Antigravity App: paste these into Settings > General > Global Permissions > Deny",
        "(or Settings > Projects for this workspace), one per line. Also set",
        '"Outside of folder file access policy" to Always Deny.',
        *(["PARTIAL: machine.toml has no data root yet, so add these lines and keep the App's",
           "existing deny list; don't replace it."] if gen.keep_previous else []),
        "",
        *gen.agy_rules,
        "",
    ]
    return "\n".join(lines)


def write_previews(ctx: Context, gen: Generated) -> list[str]:
    merged = merged_outputs(ctx, gen)
    out = ctx.guard_dir
    out.mkdir(parents=True, exist_ok=True)
    files = {
        "claude-settings.local.json": _dump(merged["claude"]),
        "agents-hooks.json": _dump(merged["agents"]),
        "antigravity-global-hooks.json": _dump(merged["agy_global"]),
        "claude-global-settings.json": _dump(merged["claude_global"]),
        "guard_hook.py": hook_script(ctx, gen),
        "antigravity-cli-settings.json": _dump(merged["agy_cli"]),
        "antigravity-app-rules.txt": app_rules_text(gen),
        "pre-commit": gen.precommit,
    }
    for name, text in files.items():
        atomic_write_text(out / name, text)
    return sorted(files)


def _backup(ctx: Context, path: Path) -> None:
    if path.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        dest = ctx.guard_dir / "backup" / f"{path.parent.name}-{path.name}.{stamp}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(path.read_bytes())


def _record(ctx: Context, gen: Generated, **kw: list[str]) -> None:
    data = _applied(ctx)
    for key, rules_now in kw.items():
        # Kept rules stay on record as ours, so the next apply with a config can replace them.
        prev = data.get(key, []) if gen.keep_previous else []
        data[key] = prev + [r for r in rules_now if r not in prev]
    atomic_write_text(ctx.guard_dir / "applied.json", _dump(data))


def apply_project(ctx: Context, gen: Generated) -> list[str]:
    t = Targets.for_ctx(ctx)
    merged = merged_outputs(ctx, gen)
    done = []
    _backup(ctx, t.claude_settings)
    atomic_write_text(t.claude_settings, _dump(merged["claude"]))
    done.append("Claude Code: .claude/settings.local.json (deny rules + hook)")
    _backup(ctx, t.agents_hooks)
    atomic_write_text(t.agents_hooks, _dump(merged["agents"]))
    done.append("Antigravity: .agents/hooks.json (hook)")
    _record(ctx, gen, claude_deny=gen.claude_rules)
    if t.precommit.parent.is_dir():
        current = t.precommit.read_text(encoding="utf-8", errors="replace") if t.precommit.exists() else None
        if current is not None and PRECOMMIT_MARK not in current:
            done.append("pre-commit: an existing hook that isn't ours was left alone; add the guard by hand")
        else:
            atomic_write_text(t.precommit, gen.precommit)
            done.append("git: .git/hooks/pre-commit")
    else:
        done.append("pre-commit: not a git checkout, skipped")
    if t.hook_script.exists():  # it holds its own list of folders, so it follows every apply
        text, trial = hook_script(ctx, gen), ctx.guard_dir / "guard_hook.py"
        atomic_write_text(trial, text)
        installed = _global_claude_hook(_read_json(t.claude_global))
        python = Path(installed["command"]) if installed else next(iter(system_pythons()), None)
        if python and hook_answers(python, trial):
            _backup(ctx, t.hook_script)
            atomic_write_text(t.hook_script, text)
            done.append("Every folder: ~/.config/diagnoser-guard/guard_hook.py (its folders brought up to date)")
        else:
            done.append("Every folder: guard_hook.py was left as it was, because its Python didn't run the new one; "
                        "run `uv run diagnoser guard --apply-global`")
    return done


def _global_claude_hook(settings: dict) -> dict | None:
    """The hook `--apply-global` puts in ~/.claude/settings.json, if it is there and blocks when it fails."""
    for e in settings.get("hooks", {}).get("PreToolUse", []):
        for h in e.get("hooks", []) if isinstance(e, dict) and e.get("matcher") == "Bash|PowerShell" else []:
            if HOOK_SCRIPT in " ".join(map(str, h.get("args", []) or [])) and h.get("onFailure") == "block":
                return h
    return None


def apply_global(ctx: Context, gen: Generated) -> list[str]:
    t = Targets.for_ctx(ctx)
    # Tried out from the preview folder first: a hook that can't run would block every shell call on this machine.
    script, trial = hook_script(ctx, gen), ctx.guard_dir / "guard_hook.py"
    atomic_write_text(trial, script)
    python = next((p for p in system_pythons() if hook_answers(p, trial)), None)
    if python is None:
        raise UserError("no Python outside this repo's .venv runs the guard hook, so nothing was changed. Install Python "
                        "from python.org, then run `uv run diagnoser guard --apply-global` again")
    merged = merged_outputs(ctx, gen, python)
    done = []
    for path in (t.claude_global, t.agy_global_hooks, t.agy_cli_settings, t.hook_script):
        _backup(ctx, path)
    atomic_write_text(t.hook_script, script)
    done.append("Every folder: ~/.config/diagnoser-guard/guard_hook.py (needs neither this repo nor its .venv)")
    atomic_write_text(t.claude_global, _dump(merged["claude_global"]))
    done.append("Claude Code: ~/.claude/settings.json (Bash|PowerShell hook merged; other entries kept)")
    atomic_write_text(t.agy_global_hooks, _dump(merged["agy_global"]))
    done.append("Antigravity: ~/.gemini/config/hooks.json (hook merged; other entries kept)")
    atomic_write_text(t.agy_cli_settings, _dump(merged["agy_cli"]))
    done.append("Antigravity CLI: ~/.gemini/antigravity-cli/settings.json (deny rules merged)")
    _record(ctx, gen, agy_deny=gen.agy_rules)
    return done


# ---- status, for doctor ------------------------------------------------------------


def rule_file_status(ctx: Context, gen: Generated) -> list[tuple[str, str, str]]:
    """(status, title, detail) for each rule file doctor can parse."""
    t = Targets.for_ctx(ctx)
    out = []

    def load(path):
        try:
            return _read_json(path), None
        except (ValueError, OSError) as exc:
            return None, type(exc).__name__

    data, err = load(t.claude_settings)
    if err:
        out.append(("fail", "Claude Code rules", "settings.local.json doesn't parse"))
    else:
        deny = set(data.get("permissions", {}).get("deny", []))
        missing = [r for r in gen.claude_rules if r not in deny]
        hooked = any(
            _is_our_hook(e) and any(h.get("onFailure") == "block" for h in e.get("hooks", []))
            for e in data.get("hooks", {}).get("PreToolUse", [])
        )
        if missing or not hooked:
            detail = f"{len(missing)} deny rule(s) missing" + ("" if hooked else ", hook missing")
            out.append(("fail", "Claude Code rules", detail + "; run `uv run diagnoser guard --apply`"))
        else:
            out.append(("ok", "Claude Code rules", f"{len(gen.claude_rules)} deny rules and the Bash|PowerShell hook"))

    for path, title in ((t.agents_hooks, "Antigravity workspace hook"), (t.agy_global_hooks, "Antigravity global hook")):
        data, err = load(path)
        group = (data or {}).get(GROUP, {})
        everywhere = path == t.agy_global_hooks
        ok = (not err) and any(
            e.get("matcher") == "" and (not everywhere or HOOK_SCRIPT in json.dumps(e)) for e in group.get("PreToolUse", [])
        )
        how = "--apply-global" if everywhere else "--apply"
        out.append(("ok", title, "PreToolUse, matcher \"\"") if ok else ("fail", title, f"missing; run `uv run diagnoser guard {how}`"))

    if t.agy_cli_settings.parent.is_dir():
        data, err = load(t.agy_cli_settings)
        deny = set((data or {}).get("permissions", {}).get("deny", []))
        missing = [r for r in gen.agy_rules if r not in deny]
        out.append(
            ("ok", "Antigravity CLI rules", f"{len(gen.agy_rules)} deny rules")
            if not missing and not err
            else ("fail", "Antigravity CLI rules", f"{len(missing)} deny rule(s) missing; run `uv run diagnoser guard --apply-global`")
        )
    else:
        out.append(("info", "Antigravity CLI rules", "the Antigravity CLI isn't set up on this machine"))

    data, err = load(t.claude_global)
    h = None if err else _global_claude_hook(data)
    again = "; run `uv run diagnoser guard --apply-global`"
    agy, _ = load(t.agy_global_hooks)
    if h is None and not err and not t.hook_script.exists() and HOOK_SCRIPT not in json.dumps((agy or {}).get(GROUP, {})):
        out.append(("info", "Claude Code global hook", "not installed, so Claude Code sessions in other folders have no guard" + again))
        return out + _precommit_status(t)
    if h is None:
        out.append(("fail", "Claude Code global hook", ("settings.json doesn't parse" if err else "missing") + again))
    elif not Path(h["command"]).is_file():
        out.append(("fail", "Claude Code global hook", "its Python is gone, so Claude Code refuses every shell command" + again))
    else:
        out.append(("ok", "Claude Code global hook", "PreToolUse, matcher Bash|PowerShell"))
    try:
        current = t.hook_script.read_text(encoding="utf-8") == hook_script(ctx, gen)
        wrong = None if current else "out of date"
    except FileNotFoundError:
        wrong = "missing"
    except (ValueError, OSError):
        wrong = "not readable as one Diagnoser wrote"
    out.append(
        ("ok", "Global hook file", "matches machine.toml")
        if wrong is None
        else ("fail", "Global hook file", wrong + again)
    )
    return out + _precommit_status(t)


def _precommit_status(t: Targets) -> list[tuple[str, str, str]]:
    out = []
    if t.precommit.parent.is_dir():
        text = t.precommit.read_text(encoding="utf-8", errors="replace") if t.precommit.exists() else ""
        out.append(
            ("ok", "pre-commit guard", "installed")
            if PRECOMMIT_MARK in text
            else ("fail", "pre-commit guard", "not installed; run `uv run diagnoser guard --apply`")
        )
    return out
