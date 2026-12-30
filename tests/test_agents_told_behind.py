"""`query` and `doc` say when the database is behind the files, and still answer (ARCHITECTURE 4.4)."""

import json

import pytest
from test_query import qfx  # noqa: F401  (a fixture)

from diagnoser import brief, events, evidence
from diagnoser.cli import BEHIND

DOC = "f" * 16
CALLS = [("query", "SELECT count(*) FROM lab_results"), ("doc", DOC)]


def _late_entry(fx):
    events.append(fx.data_root, "pa", "desktop", events.new("regimen_item_added", "2026-12-01T12:00:00Z", item_id="late1", name="Examplium",
                                                            item_kind="supplement", ingredients=["examplium"]))


def _late_paper(fx):
    folder = fx.data_root / "verified" / "pa"
    note = json.loads((folder / f"{DOC}.json").read_text(encoding="utf-8")) | {"doc_id": "e" * 16}
    (folder / f"{'e' * 16}.json").write_text(json.dumps(note), encoding="utf-8")


def _paper_taken_away(fx):
    others = [p for p in (fx.data_root / "verified" / "pa").glob("*.json") if p.stem != DOC and not p.name.startswith(".")]
    others[0].unlink()


def _new_person(fx):
    path = fx.data_root / "private" / "profiles.toml"
    path.write_text(path.read_text(encoding="utf-8") + '\n[profiles.pz]\ndisplay_name = "Zed Example"\n', encoding="utf-8")


@pytest.mark.parametrize("call", CALLS, ids=lambda c: c[0])
def test_nothing_is_said_while_the_database_is_current(qfx, run, call):  # noqa: F811
    code, out, err = run(qfx.ctx, *call)
    assert code == 0 and out.strip()
    assert "Note:" not in err


@pytest.mark.parametrize("change", [_late_entry, _late_paper, _paper_taken_away, _new_person])
@pytest.mark.parametrize("call", CALLS, ids=lambda c: c[0])
def test_a_database_behind_the_files_is_said_beside_the_answer(qfx, run, call, change):  # noqa: F811
    before = run(qfx.ctx, *call)[1]
    change(qfx)
    code, out, err = run(qfx.ctx, *call)
    assert code == 0 and out == before  # the answer itself is the same, and `doc` still prints plain JSON
    assert err.count(BEHIND["behind"]) == 1
    assert run(qfx.ctx, "rebuild")[0] == 0
    assert "Note:" not in run(qfx.ctx, *call)[2]


def test_a_check_that_fails_is_said_too(qfx, run, monkeypatch):  # noqa: F811
    def held(*a, **k):
        raise evidence.FilesHeld("an event file")

    monkeypatch.setattr(evidence, "check_current", held)
    assert BEHIND["unchecked"] in run(qfx.ctx, *CALLS[0])[2]
    assert brief.cache_state(qfx.data_root, qfx.ctx.cache_db) == "unchecked"
