"""Start the page server, or reopen the window of one already running (PLAN §4.5).

- `.local/serve.lock` (`serve-fixtures.lock` with `--fixtures`) holds only the
  port, the PID and the mode. No token is ever written to disk.
- A second launch finds the lock, checks the PID is alive and calls
  `POST /_reopen`; the running server opens a new window with a fresh token.
- Edge runs as an app window with its own profile (`--user-data-dir`) in the
  app-data folder, which agents' file tools are denied, so the cookie lives
  where no agent's browser runs.
- `--fixtures` builds the synthetic tree in a temporary folder, serves it with
  no token or gates, and deletes it on exit. `--tour` opens it at the guided
  tour (serve/tour.py), which builds a fresh copy each time it starts.
- The real page's Take the tour runs `serve --fixtures --tour` as a program of
  its own (`spawn_tour`), so the demo never shares a process with real data.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from diagnoser import gates, winsys
from diagnoser.config import Context
from diagnoser.errors import UserError
from diagnoser.paths import atomic_write_text
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import IDLE_MINUTES, ServeState


def lock_path(ctx: Context, fixtures: bool) -> Path:
    return ctx.local / ("serve-fixtures.lock" if fixtures else "serve.lock")


def edge_profile(ctx: Context, fixtures: bool) -> Path:
    return ctx.app_data / ("edge-profile-fixtures" if fixtures else "edge-profile")


def read_lock(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {"port": int(data["port"]), "pid": int(data["pid"]), "mode": str(data["mode"])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def try_reopen(path: Path, timeout: float = 3.0, to: str = "") -> bool:
    """Ask a running server to open a new window (at the tour, with `to="tour"`). False if there's none (a stale
    lock is removed)."""
    info = read_lock(path)
    if info is None:
        return False
    if not winsys.process_alive(info["pid"]):
        path.unlink(missing_ok=True)
        return False
    query = "?to=tour" if to == "tour" else ""
    req = urllib.request.Request(f"http://127.0.0.1:{info['port']}/_reopen{query}", data=b"", method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never via a proxy
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status == 204
    except (urllib.error.URLError, OSError):
        return False


def edge_opener(ctx: Context, fixtures: bool, edge: Path | None = None) -> Callable[[str], None]:
    exe = edge or winsys.find_edge()
    if exe is None:
        raise UserError("Microsoft Edge wasn't found, and the page opens only in Edge's dedicated profile.")
    profile = edge_profile(ctx, fixtures)
    profile.mkdir(parents=True, exist_ok=True)

    def open_window(url: str) -> None:
        subprocess.Popen(
            [str(exe), f"--app={url}", f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )

    return open_window


def spawn_tour(ctx: Context) -> None:
    """Start the demo window at the tour: `serve --fixtures --tour`, without a console window. A demo already
    running opens a new window at the tour instead."""
    from diagnoser.shortcut import pythonw

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(
        [str(pythonw()), "-I", "-m", "diagnoser", "serve", "--fixtures", "--tour"],
        cwd=str(ctx.repo),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags if sys.platform == "win32" else 0,
    )


def bind_local(port: int = 0) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", port))
    sock.listen(16)
    return sock


class Server:
    """A uvicorn server on 127.0.0.1 with the lock file and the idle timeout."""

    def __init__(self, state: ServeState, sock: socket.socket, lock: Path, mode: str, start: str = "/"):
        import uvicorn

        self.state, self.sock, self.lock, self.mode, self.start = state, sock, lock, mode, start
        # "critical": uvicorn logs an error with its traceback, which can hold a path. The app logs its own (app.py).
        config = uvicorn.Config(create_app(state), access_log=False, log_level="critical", lifespan="off")
        self.uv = uvicorn.Server(config)
        self.failed: Exception | None = None
        state.shutdown = self.stop

    def stop(self) -> None:
        self.uv.should_exit = True

    def _watch(self) -> None:
        """`_after_start` in its thread: an error there stops the server, and `run` raises it to the caller."""
        try:
            self._after_start()
        except Exception as exc:
            self.failed = exc
            self.stop()

    def _after_start(self) -> None:
        while not self.uv.started:
            if self.uv.should_exit:
                return
            time.sleep(0.05)
        atomic_write_text(self.lock, json.dumps({"port": self.state.port, "pid": os.getpid(), "mode": self.mode}) + "\n")
        self.state.open_window(self.start)
        while not self.uv.should_exit:
            if self.state.idle():
                self.stop()
                return
            time.sleep(1.0)

    def run(self) -> None:
        watcher = threading.Thread(target=self._watch, daemon=True)
        watcher.start()
        try:
            self.uv.run(sockets=[self.sock])
        finally:
            self.sock.close()
            info = read_lock(self.lock)
            if info and info["pid"] == os.getpid() and info["port"] == self.state.port:
                self.lock.unlink(missing_ok=True)
        if self.failed is not None:
            raise self.failed


def serve(
    ctx: Context,
    *,
    fixtures: bool,
    opener_factory: Callable[[Context, bool], Callable[[str], None]] = edge_opener,
    idle_minutes: float = IDLE_MINUTES,
    say: Callable[[str], None] = print,
    tour: bool = False,
    tour_spawner: Callable[[Context], None] = spawn_tour,
) -> int:
    lock = lock_path(ctx, fixtures)
    warning = None
    if not fixtures:
        # Before reopening too: a server that started while BitLocker was on is no reason to skip the check.
        warning = gates.check_encryption(ctx, ctx.require(), what="serve")
    if try_reopen(lock, to="tour" if tour and fixtures else ""):
        say("Diagnoser is already running; opened a new window.")
        return 0
    if warning:
        say(warning)

    base: Path | None = None
    if fixtures:
        from diagnoser.fixtures import demo_fixtures

        base = Path(tempfile.mkdtemp(prefix="diagnoser-fixtures-"))
        page_ctx = demo_fixtures(base).ctx
        mode = "fixtures"
    else:
        page_ctx = ctx
        mode = "real"

    state: ServeState | None = None
    try:
        opener = opener_factory(ctx, fixtures)
        sock = bind_local()
        state = ServeState(ctx=page_ctx, port=sock.getsockname()[1], mode=mode, opener=opener, idle_seconds=idle_minutes * 60)
        if fixtures:
            state.demo_base = base  # the tour swaps in a fresh copy; the one served at the end is deleted below
        else:
            state.launch_tour = lambda: tour_spawner(ctx)
        ctx.local.mkdir(parents=True, exist_ok=True)
        say(
            f"Diagnoser page open in Edge{' (synthetic fixtures)' if fixtures else ''}, on port {state.port}. "
            "Stop it from the page; it also stops after four hours without use."
        )
        Server(state, sock, lock, mode, start="/tour" if tour and fixtures else "/").run()
    finally:
        if base is not None:
            shutil.rmtree(base, ignore_errors=True)
            if state is not None and state.demo_base not in (None, base):
                shutil.rmtree(state.demo_base, ignore_errors=True)
    return 0
