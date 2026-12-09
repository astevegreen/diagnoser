"""Shared fixtures. Everything runs against synthetic data in pytest's tmp_path."""

from __future__ import annotations

import copy
import dataclasses
import io
import os
import sys
import time
from pathlib import Path

import pytest

from diagnoser import gates, rebuild
from diagnoser.config import Context
from diagnoser.fixtures import Fixture, build_fixtures

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.fixture
def bitlocker(monkeypatch):
    """Fake BitLocker readings. Call it with a value (default 2, "off") or a dict by drive."""

    def set_value(value=2):
        def reader(drives):
            if isinstance(value, dict):
                return {d: value.get(d) for d in drives}
            return {d: value for d in drives}

        monkeypatch.setattr(gates, "reader", reader)

    set_value(2)
    return set_value


class FileTree:
    """A folder's files and empty-or-leaf folders, held in memory, to write again elsewhere."""

    def __init__(self, base: Path, skip=()):
        self.base, self.dirs, self.files = base, [], []
        for root, dirs, files in os.walk(base):
            here = Path(root)
            if not dirs:
                self.dirs.append(here.relative_to(base))
            for name in files:
                if here / name not in skip:
                    self.files.append((here.relative_to(base) / name, (here / name).read_bytes()))

    def write(self, base: Path) -> None:
        for rel in self.dirs:
            os.makedirs(base / rel, exist_ok=True)
        for rel, data in self.files:
            with open(base / rel, "wb") as f:
                f.write(data)


def _rebase(value, old: Path, new: Path):
    if isinstance(value, Path):
        return new / value.relative_to(old) if value.is_relative_to(old) else value
    if isinstance(value, dict):
        return {k: _rebase(v, old, new) for k, v in value.items()}
    if isinstance(value, list):
        return [_rebase(v, old, new) for v in value]
    return value


class _FixtureTemplate:
    """`build_fixtures` once per worker, then its tree written again for each test.

    Building wrote each file through the app's own writers (atomic replace, a hash of each raw PDF, a mkdir per
    level); writing the finished tree back takes about half the time, and file creation was most of a test's setup.
    The tree is the same bytes, folders and names; machine.toml is saved from the config with its paths moved,
    as `build_fixtures` saves it. Each test gets its own copy of the config, and of `files`."""

    def __init__(self, base: Path, **kwargs):
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(os, "fsync", lambda fd: None)
            self.fx = build_fixtures(base, **kwargs)
        self.tree = FileTree(base, skip={self.fx.ctx.machine_toml})

    def write(self, base: Path) -> Fixture:
        old = self.fx.base
        self.tree.write(base)
        cfg = copy.deepcopy(self.fx.cfg)
        for f in dataclasses.fields(cfg):
            setattr(cfg, f.name, _rebase(getattr(cfg, f.name), old, base))
        ctx = Context(repo=base / "repo", app_data=base / "appdata", home=base / "home")
        ctx.save(cfg)
        return Fixture(base=base, ctx=ctx, cfg=cfg, files=_rebase(self.fx.files, old, base))


# Session-scoped, so each template is built before any test's own fixtures and monkeypatches are in place.
@pytest.fixture(scope="session")
def _fx_template(tmp_path_factory):
    return _FixtureTemplate(tmp_path_factory.mktemp("fx-template") / "fx")


@pytest.fixture(scope="session")
def _portable_fx_template(tmp_path_factory):
    return _FixtureTemplate(tmp_path_factory.mktemp("fx-template") / "fx", machine_id="laptop", portable=True)


@pytest.fixture
def fx(tmp_path, bitlocker, _fx_template):
    return _fx_template.write(tmp_path / "fx")


@pytest.fixture
def portable_fx(tmp_path, bitlocker, _portable_fx_template):
    return _portable_fx_template.write(tmp_path / "fx")


@pytest.fixture(autouse=True)
def no_disk_flush(request, monkeypatch):
    """Don't wait for the disk: the flushes only matter after a power cut, and they took most of the suite's time.
    The cache's schema runs as one transaction per statement, so each `run_rebuild` waited for every one of them.
    What is written, and in which order, stays the same. `real_disk_flush` tests keep the real flushes."""
    if request.node.get_closest_marker("real_disk_flush"):
        return
    monkeypatch.setattr(os, "fsync", lambda fd: None)
    build = rebuild.build

    def build_unflushed(conn, root):
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA journal_mode = MEMORY")  # neither setting is stored in the file
        return build(conn, root)

    monkeypatch.setattr(rebuild, "build", build_unflushed)


@pytest.fixture
def no_battery(monkeypatch):
    from diagnoser import winsys

    monkeypatch.setattr(winsys, "has_battery", lambda: False)


class FakeTTY(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def run(capsys):
    """Run the CLI in-process against a context; returns (code, stdout, stderr)."""
    from diagnoser.cli import main

    def _run(ctx, *argv):
        code = main(list(argv), ctx=ctx)
        cap = capsys.readouterr()
        return code, cap.out, cap.err

    return _run


def confirm_settings(fx):
    cfg = fx.ctx.load()
    cfg.agent_settings.claude_training_off = True
    cfg.agent_settings.antigravity_telemetry_off = True
    cfg.agent_settings.confirmed_at = "2026-11-29T12:00:00+00:00"
    fx.ctx.save(cfg)


@pytest.fixture(autouse=True)
def no_real_transcriber(monkeypatch):
    """No test may reach Gemini: building a real client fails. Tests pass their own fake client."""
    from diagnoser import transcribe

    def refuse(api_key):
        raise AssertionError("a test tried to build the real Gemini client")

    monkeypatch.setattr(transcribe, "_make_client", refuse)


class _NoWordsEngine:
    name = "no-words"

    def version(self):
        return "0"

    def read(self, png):
        return []


@pytest.fixture(autouse=True)
def fast_local_engine(monkeypatch):
    """`extract`'s default local engine reads nothing, so a full run doesn't spend seconds per scan in RapidOCR.
    Tests of the real engine construct `ocr.RapidOCREngine()` themselves."""
    from diagnoser import extract

    monkeypatch.setattr(extract, "make_engine", _NoWordsEngine)


def pytest_collection_modifyitems(config, items):
    """Under xdist, run the `slow` tests last.

    Each starts a real program (Edge, RapidOCR, a Python process) that slows down several times over while the
    other workers keep the machine busy: in file order, three real-Edge prints took three minutes on one worker and
    set the suite's wall time. Last, they run as the other workers finish. Every worker sorts the same way, as
    xdist requires; a run without `-n` keeps file order."""
    if int(os.environ.get("PYTEST_XDIST_WORKER_COUNT") or 1) < 2:
        return
    slow = [item for item in items if item.get_closest_marker("slow")]
    items[:] = [item for item in items if not item.get_closest_marker("slow")] + slow


@pytest.fixture(autouse=True)
def one_edge_at_a_time(request, tmp_path_factory):
    """`edge` tests take turns across xdist workers: two headless Edges at once took several times as long each.

    The lock file is in this run's own folder, which every worker shares and no other run uses. A worker killed
    while holding it delays the others by EDGE_LOCK_WAIT at most: then they go ahead together."""
    if not (request.node.get_closest_marker("edge") and os.environ.get("PYTEST_XDIST_WORKER")):
        yield
        return
    lock = tmp_path_factory.getbasetemp().parent / "edge.lock"
    fd, give_up = None, time.monotonic() + EDGE_LOCK_WAIT
    while fd is None and time.monotonic() < give_up:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            time.sleep(0.1)
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)
            lock.unlink()


EDGE_LOCK_WAIT = 300  # seconds
