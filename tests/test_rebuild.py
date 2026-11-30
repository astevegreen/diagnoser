"""`diagnoser rebuild`: deterministic and offline (PLAN §4.4, §7 Rebuild)."""

import socket

import pytest

from diagnoser.errors import UserError
from diagnoser.rebuild import dump_hash, run_rebuild


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("rebuild tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def test_two_rebuilds_give_identical_dump_hashes(fx, no_network):
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts == {"profiles": 2, "documents": 5, "events": 2}
    first = dump_hash(fx.ctx.cache_db)
    run_rebuild(fx.ctx, fx.cfg)
    assert dump_hash(fx.ctx.cache_db) == first


def test_rebuild_refuses_a_failing_layout(fx):
    (fx.data_root / "private" / "profiles (conflict).toml").write_text("", encoding="utf-8")
    with pytest.raises(UserError):
        run_rebuild(fx.ctx, fx.cfg)


def test_rebuild_cleans_our_interrupted_writes(fx):
    (fx.data_root / "mappings" / "aliases.json.0a1b2c3d.tmp").write_text("x", encoding="utf-8")
    _, removed = run_rebuild(fx.ctx, fx.cfg)
    assert removed == 1


def test_stray_tmp_files_are_not_read_as_events(fx):
    """The layout check only warns about a .tmp file that isn't ours, so rebuild must step over it."""
    run_rebuild(fx.ctx, fx.cfg)
    clean = dump_hash(fx.ctx.cache_db)
    events = fx.data_root / "events"
    for p in (events / "stray.tmp", events / "pa" / "stray.tmp", events / "pa" / "2025-03" / "stray.tmp"):
        p.write_text("{}\n", encoding="utf-8")
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts == {"profiles": 2, "documents": 5, "events": 2}
    assert dump_hash(fx.ctx.cache_db) == clean


def test_bad_event_line_is_reported_without_content(fx):
    month = fx.data_root / "events" / "pa" / "2025-03"
    (month / "desktop-2025-03-15.jsonl").write_text("{not json about Quillon\n", encoding="utf-8")
    with pytest.raises(UserError) as exc:
        run_rebuild(fx.ctx, fx.cfg)
    assert "Quillon" not in str(exc.value)


def test_cli_rebuild_prints_counts(fx, run):
    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    assert "2 profile(s), 5 document(s), 2 event(s)" in out
