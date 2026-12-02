"""Shared fixtures. Everything runs against synthetic data in pytest's tmp_path."""

from __future__ import annotations

import io
import os
import sys

import pytest

from diagnoser import gates, rebuild
from diagnoser.fixtures import build_fixtures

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


@pytest.fixture
def fx(tmp_path, bitlocker):
    return build_fixtures(tmp_path / "fx")


@pytest.fixture
def portable_fx(tmp_path, bitlocker):
    return build_fixtures(tmp_path / "fx", machine_id="laptop", portable=True)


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
