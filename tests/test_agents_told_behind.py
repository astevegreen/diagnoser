"""`query` and `doc` say when the database is behind the files, and still answer (ARCHITECTURE 4.4)."""

import json
import os
import sqlite3

import pytest
from test_query import qfx  # noqa: F401  (a fixture)

from diagnoser import allergy_log, brief, diaries, events, evidence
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


def _closed_follow_up(fx):
    events.append(fx.data_root, "pa", "desktop", events.new("follow_up_closed", "2026-12-01T12:00:00Z", follow_up_id="fu-1", outcome="done"))


def _written_since(name):
    def change(fx):
        path = fx.data_root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(path.read_bytes() if path.exists() else b"{}")
        made = fx.ctx.cache_db.stat().st_mtime
        os.utime(path, (made + 1, made + 1))
    return change


@pytest.mark.parametrize("call", CALLS, ids=lambda c: c[0])
def test_nothing_is_said_while_the_database_is_current(qfx, run, call):  # noqa: F811
    code, out, err = run(qfx.ctx, *call)
    assert code == 0 and out.strip()
    assert "Note:" not in err


@pytest.mark.parametrize("change", [_late_entry, _closed_follow_up, _late_paper, _paper_taken_away, _new_person])
@pytest.mark.parametrize("call", CALLS, ids=lambda c: c[0])
def test_a_database_behind_the_files_is_said_beside_the_answer(qfx, run, call, change):  # noqa: F811
    before = run(qfx.ctx, *call)[1]
    change(qfx)
    code, out, err = run(qfx.ctx, *call)
    assert code == 0 and out == before  # the answer itself is the same, and `doc` still prints plain JSON
    assert err.count(BEHIND["behind"]) == 1
    assert run(qfx.ctx, "rebuild")[0] == 0
    assert "Note:" not in run(qfx.ctx, *call)[2]


@pytest.mark.parametrize("name", ["mappings/loinc_map.json", "imports/pa/garmin/2026-11-23-00000000/daily.csv", "refcache/rxnav/x.json", "differentials/pa/20261201T120000Z-0a1b2c.json"])
def test_the_other_files_a_rebuild_reads_count_too(qfx, run, name):  # noqa: F811
    _written_since(name)(qfx)
    assert BEHIND["behind"] in run(qfx.ctx, *CALLS[0])[2]


def test_a_phone_answer_as_it_came_says_nothing(qfx, run):  # noqa: F811
    """It can be a diary's. What it says to agents is told by the entry made from it."""
    _written_since("imports/phone/2026-12/" + "a" * 64 + ".json")(qfx)
    assert "Note:" not in run(qfx.ctx, *CALLS[0])[2]


@pytest.mark.parametrize("kind", [*diaries.KINDS, *allergy_log.SKIN_KINDS])
def test_an_entry_agents_must_not_learn_of_is_not_hinted_at(qfx, run, kind):  # noqa: F811
    events.append(qfx.data_root, "pa", "desktop", {"id": "0" * 32, "ts": "2026-12-01T12:00:00Z", "kind": kind})
    assert "Note:" not in run(qfx.ctx, *CALLS[0])[2]


def test_a_paper_checked_since_is_not_said_to_be_missing_without_the_note(qfx, run):  # noqa: F811
    _late_paper(qfx)
    code, _out, err = run(qfx.ctx, "doc", "e" * 16)
    assert code != 0 and "no document" in err and BEHIND["behind"] in err


@pytest.mark.parametrize(("layout", "said"), [("m1.1-x", "older"), ("m99.1-x", "newer")])
def test_a_database_of_another_version_gets_its_own_note(qfx, run, layout, said):  # noqa: F811
    with sqlite3.connect(qfx.ctx.cache_db) as conn:
        conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (layout,))
    conn.close()
    err = run(qfx.ctx, *CALLS[0])[2]
    assert BEHIND[said] in err and BEHIND["behind"] not in err


def test_label_and_the_proposals_say_it_too(qfx, run):  # noqa: F811
    _late_entry(qfx)
    for call in (("label", "late1"), ("map", "propose", "Example", "718-7"),
                 ("regimen", "propose", "pa", "Examplium", "--kind", "supplement", "--start", "2026")):
        assert BEHIND["behind"] in run(qfx.ctx, *call)[2], call


def test_a_check_that_fails_is_said_too(qfx, run, monkeypatch):  # noqa: F811
    def held(*a, **k):
        raise evidence.FilesHeld("an event file")

    monkeypatch.setattr(evidence, "check_current", held)
    assert BEHIND["unchecked"] in run(qfx.ctx, *CALLS[0])[2]
    assert brief.cache_state(qfx.data_root, qfx.ctx.cache_db, for_agents=True) == "unchecked"
