"""The AI playtests' own checks (docs/playtests/README.md): the practice copy is sealed off, the testers are told nothing
about the app, and the measurements read the logs rightly. No tester, browser or network is used."""

import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from playtest import desk, run, signals, tester
from playtest.people import PEOPLE, age, system_prompt, visit_prompt
from playtest.records import PAPERS
from playtest.world import World, arrive, build

REPO = Path(__file__).resolve().parents[1]
FIRST = date(2027, 1, 4)


def _sealed(world: World, day: str, code: str) -> str:
    """Run code in a process of its own, as the practice copy starts: the clock can't be undone in this one."""
    start = (
        "import sys; from datetime import date; from pathlib import Path; from playtest import clock\n"
        "clock.install(date.fromisoformat(sys.argv[2]))\n"
        "from playtest.practice import seal; from playtest.world import World\n"
        "world = World(Path(sys.argv[1])); seal(world)\n"
    )
    done = subprocess.run([sys.executable, "-c", start + code, str(world.base), day], cwd=REPO, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout


@pytest.mark.slow
def test_the_practice_copy_reaches_nothing_real(tmp_path):
    world = build(tmp_path / "pc", "linda", FIRST)
    out = _sealed(world, "2027-03-20", """
import os, socket, keyring
from diagnoser import gates, setup_page
from diagnoser.errors import UserError
from diagnoser import cli, events, keystore, transcribe
from diagnoser.config import Context
def refused(what):
    try: what()
    except (RuntimeError, OSError, UserError): return True
    return False
print(refused(lambda: socket.create_connection(("192.0.2.1", 443), 1)), refused(lambda: socket.getaddrinfo("example.com", 443)))
print(refused(Context.discover), refused(transcribe._make_client))
print(type(cli.make_transcriber()).__name__, type(cli.rxnav_client()).__name__, type(cli.label_client()).__name__, type(cli.dsld_client()).__name__, gates.reader(["C:"]), keystore.get_gemini_key())
cfg = world.context().require()
print(isinstance(cli.make_transcriber(), transcribe.GeminiTranscriber), refused(lambda: setup_page.backup_folder(world.context(), cfg, "C:/")))
print(setup_page.backup_folder(world.context(), cfg, str(world.base / "usb")).name)
keyring.set_password("diagnoser", "x", "y")
print(keyring.get_password("diagnoser", "x"), os.environ["USERNAME"], events.now()[:7])
""")
    assert out.split() == ["True", "True", "True", "True", "Reader", "Names", "Names", "Names", "{'C:':", "1}", "None",
                           "True", "True", "usb", "y", "home", "2027-03"]
    assert world.notes()["keyring"] == {"diagnoser/x": "y"}


def test_a_machine_holds_only_the_papers_that_have_arrived(tmp_path):
    world = build(tmp_path / "pc", "linda", FIRST)
    assert {p.name for p in world.medical.iterdir()} == {"Blood test.pdf", "Doctor visit letter.pdf"}
    arrive(world, 2)
    assert "New blood test.pdf" in {p.name for p in world.medical.iterdir()}
    assert world.day(2) == date(2027, 3, 20)
    assert len(world.notes()["replies"]) == 3


@pytest.mark.parametrize("name", ["../world.json", "Documents/../../world.json", "C:/Windows", "app", "", "USB drive/../world.json"])
def test_a_tester_sees_only_their_own_folders(tmp_path, name):
    world = build(tmp_path / "pc", "sam", FIRST)
    assert world.shown(name) is None
    assert world.shown("Documents\\Medical\\Thyroid.pdf").is_file()


def test_a_tester_is_told_nothing_about_the_app():
    app_words = re.compile(r"\b(Setup|Review|Trends|Issues|Medications|Briefs?|Possibilities|Inventory|privacy list|button|sidebar|playtest)\b")
    for person in PEOPLE.values():
        assert "{" not in system_prompt(person, FIRST)
        told = person.who + person.helper + "".join(visit_prompt(person, i, "", FIRST) for i in range(len(person.visits)))
        assert not app_words.search(told), person.key
        assert all(p in PAPERS for v in person.visits for p in v.papers)
        assert [v.day for v in person.visits] == sorted(v.day for v in person.visits)
    assert {p.tech for p in PEOPLE.values()} >= {0, 3} and {p.medical for p in PEOPLE.values()} >= {0, 3}
    assert "Today is Wednesday, 20 January 2027" in visit_prompt(PEOPLE["linda"], 1, "", FIRST)
    assert age(PEOPLE["linda"], date(2027, 5, 16)) == 72


def test_every_misread_changes_a_printed_value():
    for paper in PAPERS.values():
        if paper.misread:
            printed = {r[0]: r[1] for r in paper.rows}
            assert printed[paper.misread[0]] != paper.misread[1]


def _init(**changes):
    return {"type": "system", "subtype": "init", "tools": list(tester.ALLOWED), "mcp_servers": [{"name": "desk"}], "skills": [], "plugins": []} | changes


def test_a_run_that_loaded_more_than_the_desk_is_not_sealed():
    assert tester.check_init(_init()) == []
    assert tester.check_init(None)
    assert tester.check_init(_init(tools=[*tester.ALLOWED, "Read"])) == ["unexpected tool: Read"]
    assert tester.check_init(_init(tools=tester.ALLOWED[1:])) == [f"missing tool: {tester.ALLOWED[0]}"]
    assert tester.check_init(_init(mcp_servers=[{"name": "desk"}, {"name": "mail"}])) == ["unexpected server: mail"]
    assert tester.check_init(_init(plugins=[{"name": "p"}], skills=["s"])) == ["skills loaded: s", "plugins loaded: p"]


def test_a_tester_gets_no_keys_and_no_instruction_files(tmp_path):
    env = tester.tester_env({"Path": "p", "ANTHROPIC_API_KEY": "k", "GEMINI_API_KEY": "k", "CLAUDE_PLUGIN_ROOT": "r"})
    assert env == {"Path": "p", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "ENABLE_CLAUDEAI_MCP_SERVERS": "false"}
    (tmp_path / "AGENTS.md").write_text("x", encoding="utf-8")
    assert tmp_path / "AGENTS.md" in tester.instruction_files(tmp_path / "seat")
    assert tester.leaks("It mentions the agent bridge.") == ["Agent Bridge"]


def test_the_desk_speaks_the_protocol():
    sent = []
    asked = [{"id": 1, "method": "initialize", "params": {"protocolVersion": "v"}}, {"method": "notifications/initialized"},
             {"id": 2, "method": "tools/list"}, {"id": 3, "method": "tools/call", "params": {"name": "note", "arguments": {"text": "hm"}}},
             {"id": 4, "method": "tools/call", "params": {"name": "Read"}}, {"id": 5, "method": "tools/call", "params": {"name": "click"}}]

    def call(name, args):
        return [desk.text(f"{name}:{args['text']}")]

    desk.serve(call, map(json.dumps, asked), sent.append)
    assert [m["id"] for m in sent] == [1, 2, 3, 4, 5]
    assert [t["name"] for t in sent[1]["result"]["tools"]] == desk.TOOL_NAMES
    assert sent[2]["result"]["content"][0]["text"] == "note:hm"
    assert "error" in sent[3] and sent[4]["result"]["isError"]
    assert all(hasattr(desk.Desk, f"do_{name}") for name in desk.TOOL_NAMES)


def test_stuck_runs_and_words_out_of_character():
    still = [{"tool": "click", "step": i, "changed": False, "page": "/x"} for i in range(1, 6)]
    assert signals.stuck_runs(still) == [{"step": 1, "page": "/x", "actions": 5}]
    assert signals.stuck_runs([*still[:3], {"tool": "click", "step": 4, "changed": True}]) == []
    notes = [{"tool": "note", "step": 1, "text": "My TSH is high"}, {"tool": "note", "step": 5, "text": "It says eGFR"}]
    pages = [{"step": 3, "text": "TSH and eGFR"}]
    assert signals.slips(PEOPLE["linda"], notes, pages) == [{"step": 1, "word": "TSH"}]
    assert signals.slips(PEOPLE["linda"], notes, pages, "TSH 1.2") == []


def test_a_wrong_value_is_caught_accepted_or_not_confirmed(tmp_path):
    world = build(tmp_path / "pc", "linda", FIRST)
    assert [m["result"] for m in signals.misreads(world, 0)] == ["not confirmed"]
    folder = world.data_root / "verified" / "pa"
    folder.mkdir(parents=True)
    paper = next(k for k in PEOPLE["linda"].visits[0].papers if PAPERS[k].misread)
    doc = world.notes()["papers"][paper]["sha"][:16]
    for value, result in (("102", "accepted"), ("162", "caught"), ("162.0", "caught"), ("12", "left out")):
        (folder / f"{doc}.json").write_text(json.dumps({"lab_results": [{"analyte_raw": "LDL cholesterol", "value_raw": value}]}), encoding="utf-8")
        assert [m["result"] for m in signals.misreads(world, 0)] == [result]
    assert signals.recorded(world) == {"papers_waiting": 0, "papers_confirmed": 1, "entries": {}}


def test_a_visit_says_how_it_ended_and_forgives_words_already_read(tmp_path):
    marcus, first, second = PEOPLE["marcus"], tmp_path / "visit-1", tmp_path / "visit-2"
    for folder, page in ((first, "The LOINC map"), (second, "Home")):
        folder.mkdir()
        (folder / "pages.jsonl").write_text(json.dumps({"step": 1, "text": page}) + "\n", encoding="utf-8")
        (folder / "actions.jsonl").write_text(json.dumps({"step": 0, "tool": "note", "text": " ".join(marcus.words)}) + "\n", encoding="utf-8")
    assert signals.visit(marcus, first, 0, "error_max_turns")["end"] == "ran out of turns"
    seen = signals.visit(marcus, second, 1, "too long")
    assert seen["end"] == "ran out of time"
    assert "ferritin" not in [s["word"].lower() for s in seen["slips"]]  # printed on their own first paper


def test_the_report_covers_a_crash_and_a_finished_tester():
    seen = {"day": 0, "end": "done", "why": "tired | bored", "actions": 3, "problems": [], "asked_for_help": [], "stuck": [], "page_errors": [], "desk_errors": [],
            "slips": [], "technical_words": {"uv run": 2}, "recorded": {"papers_waiting": 1, "papers_confirmed": 2, "entries": {"flare": 1}},
            "misreads": [{"test": "TSH", "printed": "1", "read_as": "2", "result": "caught"}]}
    text = run.report([{"person": "linda", "visits": [seen], "debrief": {"ease": 4, "stuck": ["the key"]}},
                       {"person": "sam", "visits": [], "error": "RuntimeError: x"}], FIRST)
    assert "| Linda Marrowby | barely uses a computer | no medical knowledge | 1 | done | 2 | 1 of 1 | 4 |" in text
    assert "tired / bored" in text and "uv run (2)" in text and "The harness failed: RuntimeError: x" in text
    assert run.as_json('Sure:\n{"ease": 3}') == {"ease": 3} and run.as_json("no") is None
