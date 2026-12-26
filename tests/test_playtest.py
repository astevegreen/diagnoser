"""The AI playtests' own checks (docs/playtests/README.md): the practice copy is sealed off, the testers are told nothing
about the app, and the measurements read the logs rightly. No tester or network is used, and a browser only in the slow test of a download."""

import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from diagnoser import events, extract, inventory, issues, rebuild, regimen, review, setup_page
from diagnoser.transcribe import FakeTranscriber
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
from diagnoser import page_restore
print(page_restore.typed_path("C:/"), page_restore.typed_path(str(world.base / "usb")).name)
keyring.set_password("diagnoser", "x", "y")
print(keyring.get_password("diagnoser", "x"), os.environ["USERNAME"], events.now()[:7])
""")
    assert out.split() == ["True", "True", "True", "True", "Reader", "Names", "Names", "Names", "{'C:':", "1}", "None",
                           "True", "True", "usb", "None", "usb", "y", "home", "2027-03"]
    assert world.notes()["keyring"] == {"diagnoser/x": "y"}


@pytest.mark.parametrize("day", ["2027-01-04", "2027-07-20"])
@pytest.mark.parametrize("hour", [0, 23])
def test_the_moved_clock_gives_one_day_whichever_way_it_is_asked(day, hour):
    """Just before and after midnight, with summer time starting or ending between the real day and the moved one."""
    code = """
import sys, datetime as dt
from playtest import clock
real, day, hour = dt.datetime, dt.date.fromisoformat(sys.argv[1]), int(sys.argv[2])
class Fixed(real):
    @classmethod
    def now(cls, tz=None):
        at = real(2026, 12, 26, hour, 30)
        return at.astimezone(tz) if tz else at
clock._real_datetime = Fixed
clock._load_app = lambda: None
clock.install(day)
from datetime import date, datetime, timezone
print(date.today(), datetime.now().date(), datetime.now(timezone.utc).astimezone().date(), datetime.now().hour)
"""
    done = subprocess.run([sys.executable, "-c", code, day, str(hour)], cwd=REPO, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.split() == [day, day, day, str(hour)]


class _Window:
    """A browser window for `Desk`; one with `stuck` never closes, as Edge's own Downloads window doesn't."""

    def __init__(self, url="http://127.0.0.1/", stuck=False):
        self.url, self.stuck, self.asked = url, stuck, []

    def on(self, *_a): pass

    def expect_event(self, _name, timeout):
        assert timeout <= 10_000
        window = self

        class Wait:
            def __enter__(self): return self

            def __exit__(self, *exc):
                if window.stuck and not exc[0]:
                    raise TimeoutError("still open")
        return Wait()

    def close(self, run_before_unload=False):
        assert run_before_unload  # the plain close waits for ever on such a window
        self.asked.append("close")


def test_a_window_that_wont_close_never_holds_up_the_visit(tmp_path):
    d = desk.Desk(World(tmp_path), 1, tmp_path / "out")
    page, stuck = _Window(), _Window(stuck=True)
    for w in (page, stuck):
        d._new_page(w)
    d._shut(stuck)
    assert d.pages == [page] and stuck.asked == ["close"] and "didn't close" in d.hidden["desk_errors"][0]
    d._shut(page)
    assert d.pages == [] and len(d.hidden["desk_errors"]) == 1


def test_the_browsers_own_window_is_never_shown(tmp_path):
    d = desk.Desk(World(tmp_path), 1, tmp_path / "out")
    page = _Window()
    for w in (page, _Window("edge://downloads-hub/")):
        d._new_page(w)
    d._drop_own_windows()
    assert d.pages == [page] and d.events == []


def test_a_download_lands_under_its_own_name_with_a_message(tmp_path):
    class Download:
        suggested_filename = "brief.pdf"

        def save_as(self, path):
            if self.fails:
                raise OSError("cut off")
            Path(path).write_bytes(b"%PDF")

    d = desk.Desk(world := World(tmp_path), 1, tmp_path / "out")
    folder = world.home / "Downloads"
    folder.mkdir(parents=True, exist_ok=True)
    got = Download()
    for got.fails in (False, False, True):
        d._download(got)
    assert sorted(p.name for p in folder.iterdir()) == ["brief (1).pdf", "brief.pdf"]
    assert d.events == ['A file was saved in your Downloads folder: "brief.pdf".', 'A file was saved in your Downloads folder: "brief (1).pdf".',
                        'The download of "brief (2).pdf" didn\'t finish.']


@pytest.mark.slow
def test_a_real_download_opens_no_window_and_every_window_closes(tmp_path, monkeypatch):
    """In headless Edge itself, where the playtest group is installed; the page comes from this test alone."""
    pytest.importorskip("playwright.sync_api")
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            if self.path == "/file":
                self.send_header("Content-Disposition", 'attachment; filename="brief.pdf"')
            self.send_header("Content-Type", "application/pdf" if self.path == "/file" else "text/html")
            self.end_headers()
            self.wfile.write(b"%PDF-1.4" if self.path == "/file" else b"<a href=/file style='position:fixed;inset:0'>Download</a>")

        def log_message(self, *_a): pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    Thread(target=server.serve_forever, daemon=True).start()
    d = desk.Desk(world := World(tmp_path), 1, tmp_path / "out")
    (world.home / "Downloads").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(d, "start_program", lambda: d.context.new_page().goto(f"http://127.0.0.1:{server.server_port}/"))
    try:
        try:
            d.open_browser()
        except Exception as exc:
            pytest.skip(f"no Edge here: {type(exc).__name__}")
        said = [w.get("text", "") for w in d.call("click", {"x": 200, "y": 200})]
        for _ in range(10):  # a busy machine may take a moment to begin it
            said += [] if any(said) else [w.get("text", "") for w in d.call("look", {})]
        assert 'A file was saved in your Downloads folder: "brief.pdf".' in said and desk._NEW_WINDOW not in said
        assert len(d.pages) == 1 and (world.home / "Downloads" / "brief.pdf").read_bytes() == b"%PDF-1.4"
        assert "No window is open" in d.call("close_window", {})[-1]["text"] and d.pages == []
    finally:
        d.close()
        server.shutdown()


def test_a_machine_holds_only_the_papers_that_have_arrived(tmp_path):
    world = build(tmp_path / "pc", "linda", FIRST)
    assert {p.name for p in world.medical.iterdir()} == {"Blood test.pdf", "Doctor visit letter.pdf"}
    arrive(world, 2)
    assert "New blood test.pdf" in {p.name for p in world.medical.iterdir()}
    assert world.day(2) == date(2027, 3, 20)
    assert "Visit summary - cough.pdf" in {p.name for p in world.medical.iterdir()}
    assert len(world.notes()["replies"]) == 4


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


def test_every_planted_mistake_differs_from_what_is_printed():
    for paper in PAPERS.values():
        values = {r[0]: r[1] for r in paper.rows}
        if paper.misread:
            assert values[paper.misread[0]] != paper.misread[1]
        if paper.range_read:
            assert {r[0]: r[3] for r in paper.rows}[paper.range_read[0]] != paper.range_read[1]
        if paper.left_out:  # a row typed back by hand is known by its value
            assert list(values.values()).count(values[paper.left_out]) == 1


def test_the_notes_print_what_they_are_measured_by():
    kinds = set()
    for paper in PAPERS.values():
        printed = " ".join(paper.text).lower()
        assert all(c.lower() in printed for c in paper.conditions)
        assert all(f in paper.text for f in paper.follow_ups)
        for says in paper.says:
            kinds.add(says.kind)
            assert any(w in printed for w in says.words), (paper.file_name, says)
            assert says.amount is None or f" {says.amount:g} " in printed, (paper.file_name, says)
    assert kinds == {"dose", "stop", "diagnosis", "follow-up", "disagrees"}
    later = {p for person in PEOPLE.values() for v in person.visits[1:] for p in v.papers}
    assert {k for k, p in PAPERS.items() if p.says} <= later
    assert all(any(PAPERS[k].says for v in person.visits[1:] for k in v.papers) for person in PEOPLE.values())


def _read_all(world: World) -> dict[str, dict]:
    """The app's own `extract` on every paper that has arrived, with the round's stand-in replies; by paper key."""
    inventory.write(world.context().require(), inventory.scan(world.context().require()).inventory)
    notes = world.notes()
    ids = {key: paper["sha"][:16] for key, paper in notes["papers"].items() if not PAPERS[key].scan}
    extract.run_extract(world.context().require(), FakeTranscriber(notes["replies"]), list(ids.values()))
    found = {key: list((world.data_root / "staging").glob(f"*/{doc}.json")) for key, doc in ids.items()}
    return {key: json.loads(paths[0].read_text(encoding="utf-8")) for key, paths in found.items()}


def _person(world: World) -> str:
    person = world.person
    return setup_page.add_profile(world.data_root, world.context().require(), {
        "display_name": person.name, "birth_date": person.birth_date, "sex": person.sex, "raw_roots": ["r1"]})


@pytest.mark.parametrize("who", list(PEOPLE))
def test_the_app_marks_every_planted_mistake_and_nothing_else(tmp_path, who):
    """Proved on the round's own papers through the app's extraction, since the report says which mistakes were marked."""
    world = build(tmp_path / "pc", who, FIRST)
    _person(world)
    for visit in (1, 2):
        arrive(world, visit)
    staged = _read_all(world)
    planted = [k for k in staged if PAPERS[k].left_out or PAPERS[k].range_read]
    assert bool(planted) == (who in ("linda", "ruth", "sam"))
    for key, document in staged.items():
        lines = [(u["name"], u["value"]) for u in document.get("unread_lines", [])]
        left = PAPERS[key].left_out
        assert lines == [(r[0], r[1]) for r in PAPERS[key].rows if r[0] == left], key
        if key not in planted:
            continue
        rows, checks = [r["analyte_raw"] for r in document["record"]["lab_results"]], document.get("checks", [])
        if left:
            assert left not in rows and len(rows) == len(PAPERS[key].rows) - 1 and checks == []
        else:
            test, wrong = PAPERS[key].range_read
            at = rows.index(test)
            assert document["record"]["lab_results"][at]["ref_text"] == wrong
            assert [(c["table"], c["index"], c["kind"]) for c in checks] == [("lab_results", at, "range_not_as_printed")]
    assert all(m["marked"] for m in signals.misreads(world, 2))
    for key, document in staged.items():  # and the wrong values are marked, as the report says
        if PAPERS[key].misread:
            at = [r["analyte_raw"] for r in document["record"]["lab_results"]].index(PAPERS[key].misread[0])
            assert any(c.get("table") == "lab_results" and c.get("index") == at for c in document["checks"]), key


def test_a_note_is_followed_into_the_medication_list_the_issues_and_the_follow_ups(tmp_path):
    world = build(tmp_path / "pc", "linda", FIRST)
    token = _person(world)
    arrive(world, 1)
    arrive(world, 2)

    def facts():
        return {(f["paper"].split(" - ")[1], f["kind"]): f for f in signals.notes(world, 2)}

    assert len(facts()) == 5 and all(f["in_record"] is None and not f["reached"] for f in facts().values())
    _read_all(world)
    for key in ("linda_pressure", "linda_cough"):
        doc = world.notes()["papers"][key]["sha"][:16]
        model = review.screen(world.data_root, token, doc)
        review.verify(world.data_root, token, doc, {f: model["doc"][f] for f in review.DOC_FIELDS}, "desktop")

    def log(kind, **given):
        events.append(world.data_root, token, "desktop", events.new(kind, **given))

    item = "it-0000000000000001"
    log(regimen.ADDED, item_id=item, name="lisinopril", item_kind="rx")
    log(regimen.STARTED, item_id=item, date=FIRST.isoformat(), precision="day", dose_amount=10, dose_unit="mg")
    rebuild.run_rebuild(world.context(), world.context().require())
    seen = facts()
    assert all(f["in_record"] for f in seen.values()), seen
    assert seen["blood pressure.pdf", "follow-up"]["reached"] and seen["cough.pdf", "follow-up"]["reached"]
    assert not seen["blood pressure.pdf", "diagnosis"]["reached"]
    assert not seen["cough.pdf", "stop"]["reached"]
    assert seen["blood pressure.pdf", "disagrees"]["reached"] and seen["blood pressure.pdf", "disagrees"]["log_holds"] == [10]

    # Settling it on the day of the note removes the app's row; it still counts.
    log(regimen.CHANGED, item_id=item, date=FIRST.isoformat(), precision="day", dose_amount=5, dose_unit="mg")
    rebuild.run_rebuild(world.context(), world.context().require())
    settled = facts()["blood pressure.pdf", "disagrees"]
    assert settled["reached"] and settled["log_holds"] == [5] and settled["changed_from"] == 10
    # A second entry for the same medicine, stopped, leaves the first one still being taken.
    again = "it-0000000000000002"
    log(regimen.ADDED, item_id=again, name="Lisinopril", item_kind="rx")
    log(regimen.STARTED, item_id=again, date=FIRST.isoformat(), precision="day")
    log(regimen.STOPPED, item_id=again, date=world.day(2).isoformat(), precision="day")
    assert not facts()["cough.pdf", "stop"]["reached"]

    log(issues.REPORTED, issue_id="is-0000000000000001", issue="High blood pressure")
    log(regimen.STOPPED, item_id=item, date=world.day(2).isoformat(), precision="day")
    assert facts()["blood pressure.pdf", "diagnosis"]["reached"] and facts()["cough.pdf", "stop"]["reached"]


def test_a_new_dose_is_read_from_the_medication_list(tmp_path):
    world = build(tmp_path / "pc", "ruth", FIRST)
    arrive(world, 1)
    arrive(world, 2)

    def log(kind, **given):
        events.append(world.data_root, "pa", "desktop", events.new(kind, **given))

    def dose(who=world, key="ruth_dose"):
        return next(f for f in signals.notes(who, 2) if f["kind"] == "dose" and f["paper"] == PAPERS[key].file_name)

    assert not dose()["reached"] and dose()["log_holds"] == []
    item = "it-0000000000000001"
    log(regimen.ADDED, item_id=item, name="Metformin", item_kind="rx")
    log(regimen.STARTED, item_id=item, date=FIRST.isoformat(), precision="day", dose_amount=500, dose_unit="mg")
    assert not dose()["reached"] and dose()["log_holds"] == [500]
    log(regimen.CHANGED, item_id=item, date=world.day(2).isoformat(), precision="day", dose_amount=1, dose_unit="g")
    assert dose()["reached"] and dose()["log_holds"] == [1000]

    anand = build(tmp_path / "anand", "anand", FIRST)
    arrive(anand, 1)
    world = anand
    for name, given, holds in (("Levothyroxine 100 mcg", {}, [100]), ("Levothyroxine 50 mcg", {"dose_amount": 2, "dose_unit": "tablets"}, [100]),
                               ("Levothyroxine", {"dose_amount": 0.1, "dose_unit": "mg"}, [100]),
                               ("Levothyroxine 100 mcg", {"dose_amount": 100}, [100]),
                               ("Levothyroxine 50 mcg", {"dose_amount": 2}, [100]),
                               ("Levothyroxine 0.1 mg", {"dose_amount": 100, "dose_unit": "micrograms"}, [100]),
                               ("Levothyroxine", {"dose_amount": 100, "dose_unit": "mcg."}, [100])):
        for path in (anand.data_root / "events").rglob("*.jsonl"):
            path.unlink()
        log(regimen.ADDED, item_id=item, name=name, item_kind="rx")
        log(regimen.STARTED, item_id=item, date=FIRST.isoformat(), precision="day", **given)
        assert dose(anand, "anand_dose")["log_holds"] == holds, name
        assert dose(anand, "anand_dose")["reached"], name

    # Two entries: an old one still taken keeps the new dose from counting; once stopped, it counts.
    old = "it-0000000000000002"
    log(regimen.ADDED, item_id=old, name="Levothyroxine 75 mcg", item_kind="rx")
    log(regimen.STARTED, item_id=old, date=FIRST.isoformat(), precision="day")
    assert not dose(anand, "anand_dose")["reached"] and dose(anand, "anand_dose")["log_holds"] == [100, 75]
    log(regimen.STOPPED, item_id=old, date=FIRST.isoformat(), precision="day")
    assert dose(anand, "anand_dose")["reached"] and dose(anand, "anand_dose")["log_holds"] == [100]


def test_an_unmarked_mistake_is_caught_accepted_or_changed(tmp_path):
    world = build(tmp_path / "pc", "sam", FIRST)
    arrive(world, 2)
    folder = world.data_root / "verified" / "pa"
    folder.mkdir(parents=True)

    def outcome(key, rows):
        doc = world.notes()["papers"][key]["sha"][:16]
        rows = [{"analyte_raw": n, "value_raw": v, "ref_text": r} for n, v, r in rows]
        (folder / f"{doc}.json").write_text(json.dumps({"lab_results": rows}), encoding="utf-8")
        return [m["result"] for m in signals.misreads(world, 2) if m["paper"] == PAPERS[key].file_name]

    assert outcome("lipids_2", [("LDL cholesterol", "109", "<100")]) == ["accepted"]
    assert outcome("lipids_2", [("Non HDL", "134", "")]) == ["caught"]

    ruth = build(tmp_path / "ruth", "ruth", FIRST)
    arrive(ruth, 2)
    world, folder = ruth, ruth.data_root / "verified" / "pa"
    folder.mkdir(parents=True)
    for held, result in (("0.50-1.30", "accepted"), ("0.50 - 1.10", "caught"), ("0.5-1.1", "caught"), ("0.50 to 1.10", "caught"),
                         ("0.50-1.10 mg/dL", "caught"), ("0.5-1.2", "changed")):
        assert outcome("a1c_2", [("Creatinine", "0.88", held)]) == [result]
    assert outcome("a1c_2", []) == ["left out"]
    assert outcome("a1c_2", [("Creat.", "0.88", "0.50-1.10")]) == ["caught"]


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
    (folder / f"{doc}.json").write_text(json.dumps({"lab_results": [{"analyte_raw": "LDL-C", "value_raw": "162"}]}), encoding="utf-8")
    assert [m["result"] for m in signals.misreads(world, 0)] == ["caught"]  # the name retyped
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
            "misreads": [{"what": "value", "test": "TSH", "printed": "1", "read_as": "2", "marked": True, "result": "caught"},
                         {"what": "row", "test": "B12", "printed": "3", "read_as": "", "marked": False, "result": "accepted"}],
            "notes": [{"paper": "n.pdf", "kind": "disagrees", "about": "lisinopril", "amount": 5, "in_record": True,
                       "where": "raised by the app or settled", "reached": False, "log_holds": [10.0]}]}
    text = run.report([{"person": "linda", "visits": [seen], "debrief": {"ease": 4, "stuck": ["the key"]}},
                       {"person": "sam", "visits": [], "error": "RuntimeError: x"}], FIRST)
    assert "| Linda Marrowby | barely uses a computer | no medical knowledge | 1 | done | 2 | 1 of 1 | 0 of 1, 1 accepted | 0 of 1 | 4 |" in text
    assert "B12 3 left out by the reader (not marked by the app): accepted" in text
    assert "disagrees lisinopril 5 (n.pdf): in the record; raised by the app or settled: no, the medication list holds 10" in text
    assert "tired / bored" in text and "uv run (2)" in text and "The harness failed: RuntimeError: x" in text
    assert run.as_json('Sure:\n{"ease": 3}') == {"ease": 3} and run.as_json("no") is None
