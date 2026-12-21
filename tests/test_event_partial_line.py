"""An event write cut short (a crash, a power cut, a full disk) blocks no rebuild and hides no later event."""

import json
import os
import sqlite3

import pytest

from diagnoser import events, skipped
from diagnoser.errors import UserError
from diagnoser.rebuild import run_rebuild

DAY = "2025-03-14"
PARTIAL = b'{"id": "ev-0003", "kind": "note", "text": "half a'  # the fixture's file already holds lines 1 and 2


def _file(fx):
    return fx.data_root / "events" / "pa" / "2025-03" / f"{fx.cfg.machine_id}-{DAY}.jsonl"


def _rel(fx):
    return f"events/pa/2025-03/{fx.cfg.machine_id}-{DAY}.jsonl"


def _cut(fx, tail: bytes):
    with _file(fx).open("ab") as f:
        f.write(tail)


def _later(fx):
    ev = events.new("note", f"{DAY}T23:00:00Z", text="after the cut")
    events.append(fx.data_root, "pa", fx.cfg.machine_id, ev)
    return ev


def _event_ids(fx):
    conn = sqlite3.connect(f"file:{fx.ctx.cache_db.as_posix()}?mode=ro", uri=True)
    try:
        return [r[0] for r in conn.execute("SELECT event_id FROM events ORDER BY ts, seq")]
    finally:
        conn.close()


def test_an_append_after_a_partial_line_starts_a_new_line_and_both_events_replay(fx, run):
    _cut(fx, PARTIAL)
    later = _later(fx)
    lines = _file(fx).read_bytes().split(b"\n")
    assert lines[2] == PARTIAL and json.loads(lines[3]) == later and lines[4] == b""

    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["events"] == 3 and counts["events_interrupted"] == 1
    assert _event_ids(fx) == ["ev-0001", "ev-0002", later["id"]]
    assert [n.places for n in skipped.notices(fx.ctx.cache_db)] == [[f"{_rel(fx)} line 3"]]
    assert [ev["id"] for _p, ev in events.read(fx.data_root, ("note", "symptom"), "pa")] == ["ev-0001", "ev-0002", later["id"]]

    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    assert f"Skipped 1 event line(s) that can't be read in full, so what they recorded is missing here. {_rel(fx)} line 3. The events" in out
    assert "half a" not in out


@pytest.mark.parametrize("tail", [
    b"\x00" * 16,  # a power cut can leave NUL bytes where the line should be
    b'{"id": "ev-0003", "text": "caf' + "é".encode("utf-8")[:1],  # cut inside a character
    b'{"id": "ev-0003", "kind": "note", "text": "half a"\x00\x00\x00',
])
def test_other_cut_shapes_are_skipped_too(fx, tail):
    _cut(fx, tail)
    later = _later(fx)
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["events_interrupted"] == 1
    assert _event_ids(fx) == ["ev-0001", "ev-0002", later["id"]]
    assert later in [ev for _p, ev in events.read(fx.data_root, ("note",), "pa")]


def test_a_partial_last_line_with_nothing_after_it_doesnt_block_rebuild(fx):
    _cut(fx, PARTIAL)
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["events"] == 2 and counts["events_interrupted"] == 1


def test_an_event_an_older_append_glued_onto_a_partial_line_is_kept(fx, run):
    glued = events.new("note", f"{DAY}T23:00:00Z", text="glued on")
    _cut(fx, PARTIAL + json.dumps(glued, sort_keys=True).encode("utf-8") + b"\n")
    counts, _ = run_rebuild(fx.ctx, fx.cfg)
    assert counts["events"] == 3 and counts["events_interrupted"] == 1
    assert _event_ids(fx) == ["ev-0001", "ev-0002", glued["id"]]
    assert glued in [ev for _p, ev in events.read(fx.data_root, ("note",), "pa")]

    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    assert f"{_rel(fx)} line 3 (keep the event at the end of the line; delete only the part before it)." in out
    assert "except where it says to keep the event at the end of the line" in out


def test_a_line_that_isnt_a_cut_event_is_still_refused_and_names_the_file(fx):
    _cut(fx, b"not an event about Quillon\n")
    with pytest.raises(UserError) as exc:
        run_rebuild(fx.ctx, fx.cfg)
    msg = str(exc.value)
    assert f"the events file {_rel(fx)} has a line that isn't JSON (line 3)" in msg and "Quillon" not in msg


def test_a_whole_event_with_bytes_that_arent_utf8_is_refused(fx):
    _cut(fx, b'{"id": "ev-0003", "kind": "note", "ts": "2025-03-14T22:00:00Z", "text": "\xff"}\n')
    with pytest.raises(UserError, match=r"isn't UTF-8 text \(line 3\)"):
        run_rebuild(fx.ctx, fx.cfg)
    assert "ev-0003" not in [ev["id"] for _p, ev in events.read(fx.data_root, ("note",), "pa")]


def test_append_adds_no_blank_line_and_waits_for_the_disk(fx, monkeypatch):
    synced = []
    monkeypatch.setattr(os, "fsync", synced.append)
    before = _file(fx).read_bytes()
    later = _later(fx)
    assert _file(fx).read_bytes() == before + json.dumps(later, sort_keys=True).encode("utf-8") + b"\n"
    assert len(synced) == 1

    first = events.new("note", "2025-04-01T08:00:00Z", text="a new day")
    path = events.append(fx.data_root, "pa", fx.cfg.machine_id, first)
    assert path.read_bytes() == json.dumps(first, sort_keys=True).encode("utf-8") + b"\n"


def test_scan_reads_each_line_alone():
    good = {"id": "ev-1", "kind": "note", "text": "a b"}  # JSON keeps U+2028 as it is
    data = b"\n".join([
        json.dumps(good, ensure_ascii=False).encode("utf-8"),
        b"",
        b"   ",
        b"[1, 2]",
        b'{"id": "ev-2", "te',
        b"\x00\x00",
        b"plain text",
    ])
    assert list(events.scan(data)) == [
        (1, events.OK, good),
        (4, events.OK, [1, 2]),
        (5, events.INTERRUPTED, None),
        (6, events.INTERRUPTED, None),
        (7, events.NOT_JSON, None),
    ]
