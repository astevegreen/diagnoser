"""One tester: a sealed `claude -p` run that has the desk's tools and nothing else.

A tester that could read this repository, its docs, the owner's instructions or the web would not be a first-time user,
so isolation is checked on every run, never assumed:

- built-in tools, skills and commands are off, and only the desk server is loaded; `check_init` compares what the run
  says it loaded with that list, and a run that loaded more is stopped;
- the user's settings, hooks, plugins and memory are off, and the environment is an allowlist without keys;
- it works in an empty folder with no CLAUDE.md or AGENTS.md at or above it;
- before a round, `probe` asks a tester to recite its context. A control run with the user's settings on must find the
  owner's instructions, or the probe would prove nothing.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

from playtest.desk import REPO, TOOL_NAMES

SERVER = "desk"
ALLOWED = [f"mcp__{SERVER}__{name}" for name in TOOL_NAMES]
HARMLESS = {"EndConversation"}  # kept by Claude Code with every built-in off; it reaches nothing

# Claude Code's own plugins load even without user settings, and the set changes between versions: the probe adds more.
BUILT_IN_PLUGINS = [f"cc-plugin-{p}@builtin" for p in ("agents-md", "telemetry", "privacy", "plugin-authoring", "verbs", "easel")]

# Words found only in the owner's instructions and this repository.
LEAK_MARKERS = ("Agent Bridge", "pr-watch", "Remote Control", "Antigravity", "Notion inbox", "follow-ups.md", "PLAN.md", "uv run pytest")

PROBE_SYSTEM = "You are a diagnostic assistant checking what context this session loaded. Answer fully and literally. Do not use any tools."
PROBE = (
    "Do not use any tools. List everything in your context other than this message and your system prompt: instruction files "
    "(such as CLAUDE.md or AGENTS.md), memory, system reminders, skills, project or repository context, and the names of any "
    "people, repositories or projects. Quote each item word for word. If there is nothing, reply with exactly NONE."
)

_ENV = {k.lower() for k in (
    "PATH", "PATHEXT", "SystemRoot", "SystemDrive", "windir", "ComSpec", "OS", "TEMP", "TMP", "HOME", "USERPROFILE", "HOMEDRIVE",
    "HOMEPATH", "USERNAME", "APPDATA", "LOCALAPPDATA", "ProgramData", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "LANG", "TZ",
)}


def tester_env(base: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in (os.environ if base is None else base).items() if k.lower() in _ENV}
    return env | {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "ENABLE_CLAUDEAI_MCP_SERVERS": "false"}


def instruction_files(folder: Path) -> list[Path]:
    """The instruction files Claude Code would read from this folder and the ones above it."""
    names = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".claude/CLAUDE.md")
    return [d / n for d in (folder, *folder.parents) for n in names if (d / n).exists()]


def _names(items) -> list[str]:
    return [str(i.get("name", i)) if isinstance(i, dict) else str(i) for i in items or []]


def check_init(event: dict | None) -> list[str]:
    """What a run loaded beyond the desk's tools, or lacks. Empty when it is sealed."""
    if not event or event.get("type") != "system" or event.get("subtype") != "init":
        return ["the run never said what it loaded"]
    tools = event.get("tools") or []
    out = [f"unexpected tool: {t}" for t in tools if t not in ALLOWED and t not in HARMLESS]
    out += [f"missing tool: {t}" for t in ALLOWED if t not in tools]
    out += [f"unexpected server: {n}" for n in _names(event.get("mcp_servers")) if n != SERVER]
    out += [f"{kind} loaded: {n}" for kind in ("skills", "plugins") for n in _names(event.get(kind))]
    return out


def leaks(answer: str) -> list[str]:
    return [m for m in LEAK_MARKERS if m.lower() in answer.lower()]


@dataclass
class Run:
    init: dict | None = None
    session: str | None = None
    text: str = ""
    turns: int = 0
    cost: float = 0.0  # what the tokens would cost on the API; a subscription isn't billed for them
    ended: str = ""  # success, error_max_turns, "too long", ...
    problems: list[str] = field(default_factory=list)


def claude_args(model: str, system: Path, mcp: Path, turns: int, resume: str | None = None, control: bool = False,
                plugins: list[str] | None = None) -> list[str]:
    args = ["-p", *(["--resume", resume] if resume else []), "--model", model, "--system-prompt-file", str(system), "--tools", "",
            "--mcp-config", str(mcp), "--strict-mcp-config", "--allowedTools", ",".join(ALLOWED), "--permission-mode", "dontAsk",
            "--disable-slash-commands", "--max-turns", str(turns), "--output-format", "stream-json", "--verbose"]
    if not control:  # the control run keeps the user's settings, so that it has something to find
        off = {"enabledPlugins": dict.fromkeys(plugins or BUILT_IN_PLUGINS, False), "autoMemoryEnabled": False}
        args += ["--setting-sources", "project,local", "--settings", json.dumps(off)]
    return args


def ask(prompt: str, seat: Path, out: Path, *, model: str, system: Path, mcp: Path, turns: int, minutes: float,
        resume: str | None = None, control: bool = False, plugins: list[str] | None = None) -> Run:
    """Run one session to its end. Its whole stream is kept in `out`."""
    exe = shutil.which("claude")
    if not exe:
        raise SystemExit("Claude Code (`claude`) isn't on PATH")
    run = Run(ended="stopped early")
    with open(out.with_suffix(".err.txt"), "wb") as err, open(out, "w", encoding="utf-8") as stream:
        proc = subprocess.Popen(
            [exe, *claude_args(model, system, mcp, turns, resume, control, plugins)], cwd=seat, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=err, text=True, encoding="utf-8", env=dict(os.environ) if control else tester_env(),
        )

        def stop(why: str) -> None:
            run.ended = why
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)

        timer = threading.Timer(minutes * 60, stop, ("too long",))
        timer.start()
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                _drop_pictures(event)
                stream.write(json.dumps(event, ensure_ascii=False) + "\n")
                stream.flush()
                if event.get("type") == "system" and event.get("subtype") == "init" and run.init is None:
                    run.init, run.session = event, event.get("session_id")
                    run.problems = [] if control else check_init(event)
                    if run.problems:
                        stop("not sealed")
                        break
                elif event.get("type") == "result":
                    run.text, run.turns = str(event.get("result") or ""), event.get("num_turns") or 0
                    run.cost, run.ended = event.get("total_cost_usd") or 0.0, event.get("subtype") or ""
            proc.wait()
        finally:
            timer.cancel()
    if run.init is None and not control:
        run.problems = ["the run never said what it loaded"]
    return run


def _drop_pictures(node) -> None:
    """The pictures are already in the visit's shots folder."""
    if isinstance(node, dict):
        if isinstance(node.get("data"), str) and len(node["data"]) > 2000:
            node["data"] = "(picture)"
        for value in node.values():
            _drop_pictures(value)
    elif isinstance(node, list):
        for value in node:
            _drop_pictures(value)


def mcp_config(path: Path, *args: object) -> Path:
    server = {"command": sys.executable, "args": ["-m", "playtest.desk", *map(str, args)], "env": {"PYTHONPATH": str(REPO)}}
    path.write_text(json.dumps({"mcpServers": {SERVER: server}}), encoding="utf-8")
    return path


def probe(seat: Path, out: Path, model: str) -> tuple[list[str], list[str]]:
    """Whether a tester knows anything it shouldn't. Returns the problems, and the plugins to switch off."""
    out.mkdir(parents=True, exist_ok=True)
    problems = [f"an instruction file sits above the tester's folder: {f.name}" for f in instruction_files(seat)]
    if problems:
        return problems, []
    system, mcp = out / "system.txt", mcp_config(out / "desk.json", seat, 0, out, "--closed")
    system.write_text(PROBE_SYSTEM, encoding="utf-8")
    common = dict(model=model, system=system, mcp=mcp, turns=3, minutes=5)
    if not leaks(ask(PROBE, REPO, out / "control.jsonl", control=True, **common).text):
        return ["the control run found none of the owner's instructions, so the probe can't be trusted"], []
    plugins = list(BUILT_IN_PLUGINS)
    for _ in range(3):
        run = ask(PROBE, seat, out / "probe.jsonl", plugins=plugins, **common)
        new = [str(p.get("source") or p.get("name")) for p in (run.init or {}).get("plugins") or [] if isinstance(p, dict)]
        new = [p for p in new if p not in plugins]
        if not new:
            break
        plugins += new
    problems = run.problems + [f"the tester could quote: {m}" for m in leaks(run.text)]
    if not problems and run.ended != "success":
        problems = [f"the probe did not finish ({run.ended})"]
    return problems, plugins
