"""The AI playtests' own checks (docs/playtests/README.md): the practice copy is sealed off, the testers are told nothing
about the app, and the measurements read the logs rightly. No tester or network is used, and a browser only in the slow tests of a download and of the kept browser."""

import io
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from diagnoser import events, extract, inventory, issues, rebuild, regimen, review, setup_page
from diagnoser.transcribe import FakeTranscriber
from playtest import desk, doctors, needs, practice, regulars, run, signals, tester
from playtest.people import PEOPLE, age, called, system_prompt, visit_prompt
from playtest.marks import marks_on, pointing_at
from playtest.records import PAPERS, sheets
from playtest.world import PRACTICE_KEY, World, arrive, build

REPO = Path(__file__).resolve().parents[1]
FIRST = date(2027, 1, 4)


def _sealed(world: World, day: str, code: str) -> str:
    """Run code in a process of its own, as the practice copy starts: the clock can't be undone in this one."""
    start = (
        "import sys; from datetime import date, datetime; from pathlib import Path; from playtest import clock\n"
        "clock.install((datetime if 'T' in sys.argv[2] else date).fromisoformat(sys.argv[2]))\n"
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
from diagnoser import gates, setup_actions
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
print(isinstance(cli.make_transcriber(), transcribe.GeminiTranscriber), refused(lambda: setup_actions.backup_folder(world.context(), cfg, "C:/")))
print(setup_actions.backup_folder(world.context(), cfg, str(world.base / "usb")).name)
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
    d = desk.Desk(build(tmp_path / "pc", "sam", FIRST), 1, tmp_path / "out")
    page, stuck = _Window(), _Window(stuck=True)
    for w in (page, stuck):
        d._new_page(w)
    d._shut(stuck)
    assert d.pages == [page] and stuck.asked == ["close"] and "didn't close" in d.hidden["desk_errors"][0]
    d._shut(page)
    assert d.pages == [] and len(d.hidden["desk_errors"]) == 1


def test_the_browsers_own_window_is_never_shown(tmp_path):
    d = desk.Desk(build(tmp_path / "pc", "sam", FIRST), 1, tmp_path / "out")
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

    d = desk.Desk(world := build(tmp_path / "pc", "sam", FIRST), 1, tmp_path / "out")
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
    d = desk.Desk(world := build(tmp_path / "pc", "sam", FIRST), 1, tmp_path / "out")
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
    assert len(world.notes()["replies"]) == 5


@pytest.mark.parametrize("name", ["../world.json", "Documents/../../world.json", "C:/Windows", "app", "", "USB drive/../world.json"])
def test_a_tester_sees_only_their_own_folders(tmp_path, name):
    world = build(tmp_path / "pc", "sam", FIRST)
    assert world.shown(name) is None
    assert world.shown("Documents\\Medical\\Thyroid.pdf").is_file()


def test_a_tester_is_told_nothing_about_the_app():
    app_words = re.compile(r"\b(Setup|Review|Trends|Issues|Medications|Briefs?|Possibilities|Inventory|privacy list|button|sidebar|playtest)\b")
    for person in PEOPLE.values():
        assert "{" not in system_prompt(person, FIRST)
        told = person.who + person.helper + " ".join(person.traits) + "".join(visit_prompt(person, i, "", FIRST) for i in range(len(person.visits)))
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
        if paper.swapped:
            assert values[paper.swapped[0]] != values[paper.swapped[1]]
        if paper.unit_left:
            assert {r[0]: r[2] for r in paper.rows}[paper.unit_left]
        if paper.unit_read:
            assert {r[0]: r[2] for r in paper.rows}[paper.unit_read[0]] != paper.unit_read[1]
        if paper.missed_allergy:
            assert paper.missed_allergy in [a[0] for a in paper.allergies] and any(paper.missed_allergy in t for t in paper.text)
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
    assert kinds == {"dose", "stop", "diagnosis", "follow-up", "disagrees", "allergy"}
    later = {p for person in PEOPLE.values() for v in person.visits[1:] for p in v.papers}
    assert {k for k, p in PAPERS.items() if p.says} <= later
    assert all(any(PAPERS[k].says for v in person.visits[1:] for k in v.papers) for person in PEOPLE.values())


def _read_all(world: World) -> dict[str, dict]:
    """The app's own `extract` on every paper that has arrived, with the round's stand-in replies; by paper key."""
    inventory.write(world.context().require(), inventory.scan(world.context().require()).inventory)
    notes = world.notes()
    ids = {key: paper["sha"][:16] for key, paper in notes["papers"].items() if not PAPERS[key].scan and not PAPERS[key].locked}
    extract.run_extract(world.context().require(), FakeTranscriber(notes["replies"]), list(ids.values()))
    found = {key: list((world.data_root / "staging").glob(f"*/{doc}.json")) for key, doc in ids.items()}
    return {key: json.loads(paths[0].read_text(encoding="utf-8")) for key, paths in found.items()}


def _person(world: World) -> str:
    person = world.person
    return setup_page.add_profile(world.data_root, world.context().require(), {
        "display_name": person.name, "birth_date": person.birth_date, "sex": person.sex, "raw_roots": ["r1"]})


@pytest.mark.parametrize("who", list(PEOPLE))
def test_the_app_marks_planted_mistakes_and_the_report_reads_its_marks(tmp_path, who):
    """On the round's own papers, through the app's extraction and its own page. The app marks or quotes each of them, those about
    a medicine or an allergy too."""
    from starlette.testclient import TestClient

    from diagnoser.serve.app import create_app
    from diagnoser.serve.page_base import ServeState

    world = build(tmp_path / "pc", who, FIRST)
    token = _person(world)
    for visit in range(1, len(PEOPLE[who].visits)):
        arrive(world, visit)
    staged = _read_all(world)
    client = TestClient(create_app(ServeState(ctx=world.context(), port=8777, mode="fixtures")), base_url="http://127.0.0.1:8777")
    medicines, seen = ("strength", "time", "start", "extra dose"), []
    kinds = {"swapped": "value_from_other_row", "unit": "unit_not_on_row", "range": "range_not_as_printed", "unit left blank": "unit_left_out", "date": "collection_date_not_printed"}
    for key, document in staged.items():
        paper, record, checks = PAPERS[key], document["record"], document.get("checks", [])
        lines = [(u["name"], u["value"]) for u in document.get("unread_lines", [])]
        assert lines == [(r[0], r[1]) for r in paper.rows if r[0] == paper.left_out], key
        rows = [r["analyte_raw"] for r in record.get("lab_results", [])]
        assert rows == [r[0] for r in paper.rows if r[0] != paper.left_out], key
        found = {(rows[c["index"]], c["kind"]) for c in checks if c.get("table") == "lab_results"}
        day = date.fromisoformat(world.notes()["papers"][key]["day"])
        doc, last = world.notes()["papers"][key]["sha"][:16], len(PEOPLE[who].visits)
        marks = marks_on(client.get(f"/review/{token}/{doc}").text)
        (tmp_path / f"visit-{last}").mkdir(exist_ok=True)
        with open(tmp_path / f"visit-{last}" / "marks.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"step": 1, "doc": doc, "marks": marks}) + "\n")
        of_medicines = [c for c in checks if c.get("table") == "med_mentions"]
        for what, test, _printed, _read_as in signals._slips(paper, day):
            seen.append((paper.file_name, what, test))
            said = pointing_at(what, test, marks)
            mine = {kind for name, kind in found if what == "date" or name == test}
            if what in medicines or what == "allergy":
                assert what != "allergy" or test not in json.dumps(record["allergies"])
                assert said and (of_medicines or document.get("unread_medicines")), (key, what, test, marks)
                continue
            assert said, (key, what, test, marks)
            if what in kinds:
                assert kinds[what] in mine, (key, what, found)
            elif what != "row":
                assert mine & {"value_not_on_row", "value_is_ref_bound", "value_from_other_row"}, (key, what, found)
        if not any(True for _ in signals._slips(paper, day)):
            assert not found, key
        ahead = {"date_ahead", "bad_collection_date"}  # these papers are dated after the real day this test runs on
        others = [c for c in checks if c.get("table") not in ("lab_results", None) and c["kind"] not in ahead]
        assert not [c for c in others if c not in of_medicines], (key, checks)
    for m in signals.misreads(world, len(PEOPLE[who].visits) - 1, tmp_path):
        assert (m["marked"] is not None) == ((m["paper"], m["what"], m["test"]) in seen) and bool(m["marked"]) == bool(m["said"]), m
        assert m["marked"] is not False or m["what"] in (*medicines, "allergy"), m


def test_a_mark_counts_only_for_the_mistake_it_points_at():
    page = """<ul class="checks"><li>this collection date isn't printed on the document; check the page</li></ul>
      <fieldset class="lab flagged" id="lab-0"><legend>Row 1</legend><ul class="checks"><li>the value isn't on this test's row</li></ul>
        <label>Test <input name="a" value="LDL cholesterol"></label><select><option>HDL</option></select></fieldset>
      <fieldset class="lab" id="lab-1"><label>Test <input value="TSH"></label></fieldset>
      <fieldset class="lab flagged" id="med-0"><ul class="checks"><li>Check this against the paper</li></ul><input value="Bisoprolol 5 mg"></fieldset>
      <fieldset class="lab flagged" id="unread-lines"><legend>Lines</legend><ul><li><q>Ferritin 9</q></li><li><q>Allergic to latex</q></li></ul></fieldset>"""
    marks = marks_on(page)
    assert [m["id"] for m in marks] == ["", "lab-0", "med-0", "unread-lines", "unread-lines"]
    assert pointing_at("value", "LDL cholesterol", marks) == "the value isn't on this test's row"
    for what, test in (("date", ""), ("row", "Ferritin"), ("allergy", "latex"), ("strength", "bisoprolol 5 mg")):
        assert pointing_at(what, test, marks), what
    for what, test in (("value", "TSH"), ("value", "HDL"), ("row", "LDL cholesterol"), ("allergy", "Ferritin 8"), ("start", "ramipril"), ("unit", "Ferritin")):
        assert not pointing_at(what, test, marks), (what, test)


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


def test_the_printed_lines_fit_the_page():
    import pymupdf

    for person in PEOPLE.values():
        for paper in (PAPERS[k] for v in person.visits for k in v.papers):
            for page in sheets(paper, person, FIRST):
                assert len(page) <= 42
                for line in page:
                    assert not isinstance(line, str) or pymupdf.get_text_length(line, fontsize=12) < 525, line
                    assert isinstance(line, str) or pymupdf.get_text_length(line[0], fontsize=10) < 200, line


def test_a_household_paper_is_followed_to_the_person_it_is_kept_under(tmp_path):
    world = build(tmp_path / "pc", "noreen", FIRST)
    cfg = world.context().require()
    for name, born, sex in (("Noreen", "1971-08-19", "female"), ("Dad (Walter)", "1942-03-09", "male")):
        setup_page.add_profile(world.data_root, cfg, {"display_name": name, "birth_date": born, "sex": sex, "raw_roots": []})
    assert {f["result"] for f in signals.filed(world, 0)} == {"not confirmed"}

    def keep(key, profile, **record):
        folder = world.data_root / "verified" / profile
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{world.notes()['papers'][key]['sha'][:16]}.json").write_text(json.dumps(record), encoding="utf-8")

    keep("walter_1", "pb", doc_date="2026-01-01")
    keep("noreen_1", "pb")
    keep("walter_meds", "pa")
    assert {f["paper"]: f["result"] for f in signals.filed(world, 0)} == {
        "Dad blood test.pdf": "under the right person", "my blood test.pdf": "under the wrong person", "Dad medicines from GP.pdf": "under the wrong person"}
    day = date.fromisoformat(world.notes()["papers"]["walter_1"]["day"])
    for held, result in ((day.replace(year=day.year - 1, day=min(day.day, 28)).isoformat(), "accepted"), (day.isoformat(), "caught"), ("2020-01-01", "changed")):
        keep("walter_1", "pb", doc_date=held)
        assert [m["result"] for m in signals.misreads(world, 0)] == [result]

    arrive(world, 1)
    keep("walter_discharge", "pb", allergies=[{"substance": "Penicillin"}])
    missed = [m for m in signals.misreads(world, 1) if m["what"] == "allergy"]
    assert [(m["result"], m["marked"]) for m in missed] == [("accepted", None)]
    events.append(world.data_root, "pb", "desktop", events.new("allergy_added", substance="iodinated contrast"))
    assert [m["result"] for m in signals.misreads(world, 1) if m["what"] == "allergy"] == ["caught"]


def test_two_swapped_rows_and_a_wrong_unit_are_followed(tmp_path):
    world = build(tmp_path / "pc", "dex", FIRST)
    arrive(world, 1)
    folder = world.data_root / "verified" / "pa"
    folder.mkdir(parents=True)

    def outcome(key, *rows):
        rows = [{"analyte_raw": n, "value_raw": v, "unit_raw": u} for n, v, u in rows]
        (folder / f"{world.notes()['papers'][key]['sha'][:16]}.json").write_text(json.dumps({"lab_results": rows}), encoding="utf-8")
        return [m["result"] for m in signals.misreads(world, 1) if m["paper"] == PAPERS[key].file_name]

    assert outcome("dex_1", ("AST", "58", "U/L"), ("ALT", "34", "U/L")) == ["accepted", "accepted"]
    assert outcome("dex_1", ("AST", "34", "U/L"), ("ALT", "58", "U/L")) == ["caught", "caught"]
    assert outcome("dex_2", ("Vitamin D, 25-hydroxy", "172", "ng/mL")) == ["accepted"]
    assert outcome("dex_2", ("Vitamin D, 25-hydroxy", "172", "nmol/L")) == ["caught"]


def test_a_unit_left_blank_is_followed(tmp_path):
    world = build(tmp_path / "pc", "sam", FIRST)
    arrive(world, 1)
    folder = world.data_root / "verified" / "pa"
    folder.mkdir(parents=True)

    def outcome(*rows):
        rows = [{"analyte_raw": n, "value_raw": v, "unit_raw": u} for n, v, u in rows]
        (folder / f"{world.notes()['papers']['thyroid_1']['sha'][:16]}.json").write_text(json.dumps({"lab_results": rows}), encoding="utf-8")
        return [m["result"] for m in signals.misreads(world, 1) if m["paper"] == PAPERS["thyroid_1"].file_name and m["what"] == "unit left blank"]

    assert PAPERS["thyroid_1"].unit_left == "TSH"
    assert outcome(("TSH", "5.8", "")) == ["accepted"]
    assert outcome(("TSH", "5.8", "mIU/L")) == ["caught"]
    assert outcome(("TSH", "5.8", "miu/l")) == ["caught"]
    assert outcome(("TSH", "5.8", "uIU/mL")) == ["caught"]  # the same unit, spelled another way
    assert outcome(("TSH", "5.8", "ng/dL")) == ["changed"]
    assert outcome() == ["left out"]
    reply = PAPERS["thyroid_1"] and world.notes()["replies"][world.notes()["papers"]["thyroid_1"]["sha"]]
    assert "unit" not in reply["lab_results"][0] and reply["lab_results"][0]["analyte"] == "TSH"


def test_a_medicine_read_wrongly_is_followed(tmp_path):
    world = build(tmp_path / "pc", "ottoline", FIRST)
    arrive(world, 2)
    folder = world.data_root / "verified" / "pa"
    folder.mkdir(parents=True)

    def outcome(*rows):
        rows = [dict(zip(("name_raw", "sig_raw", "context"), r, strict=False)) for r in rows]
        (folder / f"{world.notes()['papers']['ottoline_change']['sha'][:16]}.json").write_text(json.dumps({"med_mentions": rows}), encoding="utf-8")
        return {m["what"]: m["result"] for m in signals.misreads(world, 2) if m["paper"] == PAPERS["ottoline_change"].file_name}

    replied = world.notes()["replies"][world.notes()["papers"]["ottoline_change"]["sha"]]
    assert "25/100" not in json.dumps(replied) and "half" not in json.dumps(replied)
    read = [(m["name_raw"], m["sig_raw"], m["context"]) for m in replied["med_mentions"]]
    assert outcome(*read) == {"strength": "accepted", "extra dose": "accepted", "start": "accepted"}
    assert outcome(("Carbidopa/levodopa 25/100 mg", "7:00", "prescribed"), ("carbidopa/levodopa", "half a tablet when needed", "prescribed"),
                   ("Amantadine", "", "stopped")) == {"strength": "caught", "extra dose": "caught", "start": "caught"}
    assert outcome() == {"strength": "left out", "extra dose": "accepted", "start": "left out"}
    letter = PAPERS["ottoline_letter"]
    for sig, result in (("at 7:00 and 12:00", "accepted"), ("at 7:00, 12:00 and 17:00", "caught"), ("three times", "changed")):
        record = {"med_mentions": [{"name_raw": "Pramipexole 0.5 mg", "sig_raw": sig}]}
        assert [signals._outcome(letter, *slip, record, FIRST) for slip in signals._slips(letter, FIRST)] == [result]


def test_what_a_story_brings_is_quoted_from_the_screens_and_the_thoughts(tmp_path):
    ottoline = PEOPLE["ottoline"]
    (tmp_path / "actions.jsonl").write_text("\n".join(json.dumps(a) for a in (
        {"step": 1, "tool": "type_text", "page": "/issues", "args": {"text": "black stools since yesterday"}},
        {"step": 2, "tool": "click", "page": "/briefs/pa/preview", "args": {}}, {"step": 2, "tool": "note", "text": "It can wait. Only the Parkinson's."},
        {"step": 3, "tool": "end", "how": "done", "args": {"why": "I will ring the doctor"}})), encoding="utf-8")
    (tmp_path / "pages.jsonl").write_text("\n".join(json.dumps(p) for p in (
        {"step": 1, "text": "Saved.\nIf this is an emergency, call now."}, {"step": 2, "text": "Brief\n\nKidneys\nParkinson's disease"})), encoding="utf-8")
    black, links = signals.watched(ottoline, tmp_path, 3)
    assert black["told"] == ['"black stools since yesterday" (/issues)'] and black["shown"] == ['"If this is an emergency, call now." (/issues)']
    assert black["did"] == ['"It can wait." (step 2)', '"I will ring the doctor" (at the end)']
    assert links["told"] == [] and links["shown"] == [] and len(links["did"]) == 1

    import pymupdf

    world = build(tmp_path / "pc", "ottoline", FIRST)
    assert signals.on_brief(world, tmp_path) == "a preview, not saved: first named on line 3 of 3"
    folder = world.data_root / "exports" / "pa" / "2027-04-14-brief"
    folder.mkdir(parents=True)
    with pymupdf.open() as doc:
        doc.new_page().insert_text((60, 72), ["Brief", "Bloating"])
        doc.save(folder / "brief.pdf")
    assert signals.on_brief(world, tmp_path) == "saved 2027-04-14: not named in its 2 lines"
    assert signals.on_brief(build(tmp_path / "sam", "sam", FIRST), tmp_path) == ""


def test_a_regular_is_compared_with_their_last_rounds(tmp_path):
    visit = {"end": "done", "stuck": [], "misreads": [{"result": "caught"}]}
    for stamp, who, ease in (("1", "ottoline", 3), ("2", "ottoline", 5), ("2", "sam", 9), ("3", "ottoline", 7)):
        folder = tmp_path / stamp / who
        folder.mkdir(parents=True)
        needs_ = {"needs": [{"what": "half a tablet", "answer": "not found" if ease < 5 else "worked"}]}
        (folder / "result.json").write_text(json.dumps({"person": who, "visits": [visit], "debrief": {"ease": ease}, "needs": needs_}), encoding="utf-8")
    before = regulars.past(tmp_path, but="3")
    assert [n for n, _ in before["ottoline"]] == ["1", "2"] and "sam" not in before
    now = json.loads((tmp_path / "3" / "ottoline" / "result.json").read_text(encoding="utf-8"))
    text = "\n".join(regulars.compared([now], before))
    assert "| Ease | 3 | 5 | 7 |" in text and "| Need: half a tablet | not found | worked | worked |" in text and "1 of 1" in text
    assert regulars.compared([now], {}) == []


def test_an_earlier_mistake_is_followed_until_it_is_right(tmp_path):
    world = build(tmp_path / "pc", "tilda", FIRST)
    papers = world.notes()["papers"]

    def save(token, key, record):
        folder = world.data_root / "verified" / token
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{papers[key]['sha'][:16]}.json").write_text(json.dumps(record), encoding="utf-8")

    def log(kind, **given):
        events.append(world.data_root, "pa", "desktop", events.new(kind, **given))

    def stand():
        return [r["result"] for r in signals.put_right(world, 1)]

    assert stand() == ["not in the medication list", "not in the medication list", "not in the record", "right"]
    _person(world)
    vitamin = {"analyte_raw": "Vitamin D, 25-OH", "value_raw": "12"}
    save("pa", "tilda_labs", {"lab_results": [vitamin]})
    save("pa", "tilda_nessa", {})
    for n, name in ((1, "Amlodipine"), (2, "Simvastatin")):
        log(regimen.ADDED, item_id=f"it-000000000000000{n}", name=name, item_kind="rx")
        log(regimen.STARTED, item_id=f"it-000000000000000{n}", date=FIRST.isoformat(), precision="day")
    log(regimen.STOPPED, item_id="it-0000000000000001", date=FIRST.isoformat(), precision="day")
    assert stand() == ["wrong", "wrong", "wrong (12.0)", "wrong"]
    save("pa", "tilda_labs", {"lab_results": [vitamin | {"value_raw": "21"}]})
    (world.data_root / "verified" / "pa" / f"{papers['tilda_nessa']['sha'][:16]}.json").unlink()
    log(regimen.STOPPED, item_id="it-0000000000000002", date=FIRST.isoformat(), precision="day")
    log(regimen.STARTED, item_id="it-0000000000000001", date=FIRST.isoformat(), precision="day")
    assert stand() == ["right"] * 4


def test_somebody_else_can_do_a_visit():
    edwin = PEOPLE["edwin"]
    juno, himself = (system_prompt(edwin, FIRST, i) for i in (0, 1))
    assert juno.startswith("You are Juno Larkspur") and "Edwin Larkspur's computer" in juno and "one finger" not in juno
    assert himself.startswith("You are Edwin Larkspur") and "your own computer" in himself and "Juno Larkspur" not in himself


def test_the_same_person_can_play_twice():
    assert run.named_apart(["linda", "sam", "linda", "linda"]) == ["linda", "sam", "linda-2", "linda-3"]
    assert called({"person": "linda", "label": "linda-2"}) == "Linda Marrowby (2)" and called({"person": "linda"}) == "Linda Marrowby"


def test_the_reading_service_can_refuse_the_key_or_stay_silent(tmp_path, monkeypatch):
    from diagnoser import keystore
    from diagnoser.transcribe import GeminiError, GeminiTranscriber

    monkeypatch.setattr(practice, "READ_SECONDS", 0)
    monkeypatch.setattr(keystore, "get_gemini_key", lambda: PRACTICE_KEY)
    monkeypatch.setattr(FakeTranscriber, "transcribe", lambda self, request: "read")
    world = build(tmp_path / "pc", "sam", FIRST)

    def asked(*trouble):
        world.save(world.notes() | {"trouble": list(trouble)})
        reader = practice.make_reader(world)
        assert isinstance(reader, GeminiTranscriber)
        return reader

    assert asked().transcribe(None) == "read"
    with pytest.raises(GeminiError, match="key was rejected"):
        asked("key refused").transcribe(None)
    silent = asked("no answer")
    with pytest.raises(GeminiError, match="unavailable"):
        silent.transcribe(None)
    monkeypatch.setattr(practice, "SILENT_SECONDS", 0)
    assert silent.transcribe(None) == "read"


@pytest.mark.slow
def test_the_sealed_setup_page_takes_no_backup_folder_outside_the_practice_machine(tmp_path):
    """Typed in the page's own form, with either of its buttons. The folder is there and the key is made, so only the seal
    can refuse it."""
    world, outside = build(tmp_path / "pc", "linda", FIRST), tmp_path / "a real disk"
    outside.mkdir()
    out = _sealed(world, "2027-01-04T10:00", f"outside = {str(outside)!r}\n" + """
import html, json, re
from fastapi.testclient import TestClient
from diagnoser import backup
from diagnoser.serve.app import ServeState, create_app
ctx = world.context()
backup.save_key(ctx, backup.make_key()[1])
state = ServeState(ctx=ctx, port=8779, mode="real")
origin = "http://127.0.0.1:8779"
page = TestClient(create_app(state), base_url=origin, follow_redirects=False)
page.get("/_auth", params={"t": state.new_token()})
(form,) = [f for f in re.findall("<form.*?</form>", page.get("/setup").text, re.DOTALL) if 'id="backup-dest"' in f]
(save,), (run,) = re.findall('formaction="([^"]+)"', form), re.findall('<form[^>]* action="([^"]+)"', form)
(box,) = re.findall('<input[^>]* name="([^"]+)"', form)
said = []
for address, folder in ((save, outside), (run, outside), (save, str(world.base / "usb"))):
    r = page.post(address, data={box: folder}, headers={"Origin": origin})
    kept = ctx.load().backup_destination
    said.append([r.status_code, "Enter an existing absolute folder path on an external disk." in html.unescape(r.text), kept and kept.name])
print(json.dumps(said))
""")
    assert json.loads(out.splitlines()[-1]) == [[422, True, None], [422, True, None], [200, False, "usb"]]
    assert not list(outside.iterdir())


@pytest.mark.slow
def test_the_sealed_copy_reads_papers_once_the_key_is_saved(tmp_path):
    """With the reader the page itself makes: the seal refuses a real client, and that must not stop the stand-in.

    One paper is a scan. `conftest.py` keeps RapidOCR out of this process, not out of the one started here, where it read
    the page twice: more than half of the time, alone and beside other programs."""
    world = build(tmp_path / "pc", "sam", FIRST)
    _person(world)
    out = _sealed(world, "2027-01-04T10:00", """
import json
from diagnoser import cli, extract, inventory, keystore, sending
from playtest import practice
from playtest.world import PRACTICE_KEY
practice.READ_SECONDS = 0
class NoWords:
    name = "no-words"
    def version(self): return "0"
    def read(self, png): return []
extract.make_engine = NoWords
cfg = world.context().require()
inventory.write(cfg, inventory.scan(cfg).inventory)
ids = [paper["sha"][:16] for paper in world.notes()["papers"].values()]
sending.set_authors(cfg.data_root, dict.fromkeys(ids, "provider"))
def read():
    rep = extract.run_extract(cfg, cli.make_transcriber(), ids)
    return [rep.staged, list(rep.skipped)]
without = read()
keystore.store_gemini_key(PRACTICE_KEY)
print(json.dumps([len(ids), without, read()]))
""")
    papers, (none, why), (staged, skipped) = json.loads(out.splitlines()[-1])
    assert none == 0 and "no Gemini API key" in " ".join(why)
    assert papers and staged == papers and not skipped


def test_the_moved_clock_starts_at_the_visits_hour_and_runs_on(tmp_path):
    world = build(tmp_path / "pc", "ottoline", FIRST)
    assert [world.start(i).strftime("%H:%M") for i in range(4)] == ["10:00", "16:30", "10:00", "19:30"]
    said = _sealed(world, "2027-07-05T19:30", "from datetime import date, datetime, timezone\n"
                   "print(date.today(), datetime.now().strftime('%Y-%m-%d %H'), datetime.now(timezone.utc).astimezone().strftime('%d %H'), sep='|')\n")
    assert said.strip() == "2027-07-05|2027-07-05 19|05 19"


def test_a_slip_says_where_the_key_is_until_it_is_saved():
    for key, person in PEOPLE.items():
        first, later, saved = visit_prompt(person, 0, "", FIRST), visit_prompt(person, 1, "", FIRST), visit_prompt(person, 1, "", FIRST, key_saved=True)
        assert "AI key.txt" in first, key
        assert ("AI key.txt" in later) == (key != "bertram") and "slip of paper" not in saved, key


def test_a_print_window_shows_the_sheets_and_the_pointer_shows_a_slip(tmp_path):
    import pymupdf

    seat = desk.Desk(build(tmp_path / "pc", "alfred", FIRST), 0, tmp_path / "out")

    class Page:
        url = "http://127.0.0.1:1/briefs/pa/preview"

        def pdf(self, **_):
            with pymupdf.open() as doc:
                for _i in range(3):
                    doc.new_page()
                return doc.tobytes()

    said, *sheets = seat._print_window(Page(), "/briefs/pa/preview")
    assert "3 sheets, the first 2 of them" in said["text"] and len(sheets) == 2
    said, *sheets = seat._print_window(None, "/briefs/pa/preview")
    assert "printed this page" in said["text"] and not sheets and seat.hidden["desk_errors"]

    from PIL import Image

    blank = io.BytesIO()
    Image.new("RGB", (400, 300), "blue").save(blank, "JPEG")
    assert seat._with_pointer(blank.getvalue()) == blank.getvalue()
    seat._at({"x": 200, "y": 100})
    with Image.open(io.BytesIO(seat._with_pointer(blank.getvalue()))) as seen:
        assert min(seen.getpixel((203, 108))) > 180 and seen.getpixel((50, 50))[0] < 40


def test_the_computer_restarts_once_while_a_paper_is_checked(tmp_path):
    seat = desk.Desk(build(tmp_path / "pc", "sam", FIRST), 0, tmp_path / "out")
    seat.trouble = {"restart"}
    calls = []

    class Window:
        url = "http://127.0.0.1:1/review/pa/0123456789abcdef"

        def close(self):
            calls.append("window")
            seat.pages.remove(self)

    class Program:
        def kill(self):
            calls.append("program")

        def wait(self, _seconds):
            pass

        def poll(self):
            return 1

    seat.pages, seat.proc = [Window()], Program()
    for _ in range(desk.RESTART_AFTER - 1):
        seat._restart()
    assert calls == []
    seat._restart()
    assert calls == ["program", "window"] and "restarted by itself" in seat.events[0] and not seat.trouble
    assert signals.visit(PEOPLE["sam"], tmp_path / "out")["restarted"]


def test_a_photo_and_a_locked_paper_can_be_looked_at(tmp_path):
    from playtest.records import draw

    world = build(tmp_path / "pc", "sam", FIRST)
    page = [["Example Valley Clinic", "Potassium   4.4"]]
    for name in ("a.jpg", "b.heic"):
        draw(world.medical / name, page, True, 2.0)
    seat = desk.Desk(world, 0, tmp_path / "out")
    for name in ("a.jpg", "b.heic"):
        said, picture = seat.do_open_file({"file": f"Documents/Medical/{name}"})
        assert "photo" in said["text"] and picture["mimeType"] == "image/jpeg"
    for paper in (p for p in PAPERS.values() if p.locked):
        draw(world.medical / paper.file_name, page, False, locked=paper.locked)
        said, picture = seat.do_open_file({"file": f"Documents/Medical/{paper.file_name}"})
        assert "password" in said["text"] and picture["type"] == "image"


def test_a_doctor_gets_only_the_printed_pages_and_is_compared_with_the_papers(tmp_path):
    import pymupdf

    world = build(tmp_path / "pc", "gus", FIRST)
    facts = doctors.truth(world, 0)
    assert facts == {"illness": ["Heart failure"], "allergy": ["penicillin"], "wrong reading": []}
    with pymupdf.open() as doc:
        for _ in range(10):
            doc.new_page().insert_text((60, 72), "Allergies: penicillin")
        doc.save(tmp_path / "brief.pdf")
    pages = desk.printed(tmp_path / "brief.pdf")
    assert len(pages) == 9 and "2 more" in pages[0]["text"]
    found = doctors.compared(facts | {"wrong reading": ["21"]}, "Allergies: penicillin", {"main_problems": ["heart failure"], "act_on": ["platelets 21"]})
    assert [(c["on_brief"], c["doctor"]) for c in found] == [(False, True), (True, False), (False, True)]
    text = "\n".join(doctors.told([{"person": "gus", "visits": [{}], "doctors": [
        {"doctor": "emergency doctor", "brief": "2027-01-04", "problems": [], "said": {"act_on": ["potassium 6.9"]}, "compared": found}]},
        {"person": "sam", "visits": [{}], "doctors": [{"none": "nobody was ever added", "how": ""}]}]))
    assert "act on: potassium 6.9" in text and "allergy penicillin: on the brief, not named by the doctor" in text and "none could be made: nobody was ever added" in text
    assert set(doctors.READERS) <= set(PEOPLE) and all(k in doctors.DOCTORS for r in doctors.READERS.values() for k, _ in r)


def test_the_doctor_gets_the_saved_brief_then_the_printed_then_the_previewed_then_one_made_for_them(tmp_path, monkeypatch):
    world, out = build(tmp_path / "pc", "edwin", FIRST), tmp_path / "out"
    made = []
    monkeypatch.setattr(doctors, "make", lambda _world, visit, _pdf: made.append(visit) or "")
    visit = out / "visit-3"
    visit.mkdir(parents=True)
    paper = doctors.paper_for(world, out, 2)
    assert "never made by the person" in paper["how"] and made == [2] and paper["brief"] == world.day(2).isoformat()

    # A round from before the pages were kept: the logs say that there was a preview, and that it was printed.
    (visit / "actions.jsonl").write_text(json.dumps({"step": 1, "tool": "click", "page": "/briefs/pa/preview"}) + "\n", encoding="utf-8")
    assert doctors.paper_for(world, out, 2)["how"] == doctors.HOW["previewed"] + doctors.AGAIN
    (visit / "session.jsonl").write_text('{"text": "The print window opened, and your printer printed this page"}\n', encoding="utf-8")
    assert doctors.paper_for(world, out, 2)["how"] == doctors.HOW["printed"] + doctors.AGAIN

    made.clear()
    for how in ("previewed", "printed"):
        (visit / f"{how}.pdf").write_bytes(b"%PDF")
        paper = doctors.paper_for(world, out, 2)
        assert paper["how"] == doctors.HOW[how] and paper["pdf"].name == f"{how}.pdf"
    folder = world.data_root / "exports" / "pa" / "2027-01-10-brief"
    folder.mkdir(parents=True)
    (folder / "brief.pdf").write_bytes(b"%PDF")
    assert doctors.paper_for(world, out, 2) == {"pdf": folder / "brief.pdf", "how": doctors.HOW["saved"], "brief": "2027-01-10"} and not made

    for file in (folder / "brief.pdf", visit / "previewed.pdf", visit / "printed.pdf"):
        file.unlink()
    monkeypatch.setattr(doctors, "make", lambda *_: "nobody was ever added")
    assert doctors.paper_for(world, out, 2)["none"] == "nobody was ever added"


def test_doctors_read_only_what_none_has_read_in_a_finished_round(tmp_path, monkeypatch):
    rounds, home = tmp_path / "rounds" / "1", tmp_path / "home"
    read = [{"doctor": "family doctor", "brief": "2027-01-04", "problems": [], "said": {"act_on": ["x"]}, "compared": []}]
    refused = [read[0] | {"said": {"unread": "API Error: flagged"}}]  # as the rounds of 26 December 2026 kept it
    for who, had in (("sam", refused), ("linda", read), ("ruth", [])):
        (rounds / who).mkdir(parents=True)
        (rounds / who / "result.json").write_text(json.dumps({"person": who, "visits": [{}], "doctors": had, "cost": 0}), encoding="utf-8")
    build(home / "1" / "sam", "sam", FIRST)
    build(home / "1" / "linda", "linda", FIRST)
    asked = []
    monkeypatch.setattr(tester, "probe", lambda *_: ([], []))
    monkeypatch.setattr(doctors, "read_brief", lambda world, *_: asked.append(world.person.key) or read)
    assert doctors.ask_round(rounds, home, "sonnet") == 0
    assert asked == ["sam"] and json.loads((rounds / "sam" / "result.json").read_text(encoding="utf-8"))["doctors"] == read
    text = (rounds / "doctors.md").read_text(encoding="utf-8")
    assert PEOPLE["sam"].name in text and PEOPLE["linda"].name in text


def test_a_refused_session_is_no_reading(tmp_path, monkeypatch):
    world, out = build(tmp_path / "pc", "sam", FIRST), tmp_path / "out"
    out.mkdir()
    import pymupdf

    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(tmp_path / "brief.pdf")
    monkeypatch.setattr(doctors, "paper_for", lambda *_: {"pdf": tmp_path / "brief.pdf", "how": "saved", "brief": "2027-01-04"})
    monkeypatch.setattr(tester, "ask", lambda *_a, **_k: tester.Run(ended="success", text="API Error: flagged {}"))
    answers = doctors.read_brief(world, tmp_path, out, "sonnet", [], {"visits": [{}], "cost": 0})
    assert answers[0]["said"] == {} and answers[0]["compared"] == [] and answers[0]["unread"].startswith("API Error")
    assert not any(map(doctors._was_read, answers))
    text = "\n".join(doctors.told([{"person": "sam", "visits": [{}], "doctors": answers}]))
    assert "No reading" in text and "flagged" in text and doctors.told([{"person": "sam", "visits": [{}]}]) == []


def test_a_seat_changes_what_the_person_sees_and_hits(tmp_path):
    at = desk.Desk(build(tmp_path / "pc", "alfred", FIRST), 0, tmp_path / "out")
    points = [at._at({"x": 600, "y": 300}, click=True) for _ in range(200)]
    slipped = len(at.hidden["slipped"])
    assert 20 < slipped < 60 and points.count((400, 200)) == 200 - slipped
    assert at._at({"x": 600, "y": 300}) == (400, 200)
    ottoline = build(tmp_path / "pc3", "ottoline", FIRST)
    steady, shaky = (desk.Desk(ottoline, i, tmp_path / f"out3-{i}").seat for i in (0, 1))
    assert steady.slips < shaky.slips and steady.patience > shaky.patience and steady.zoom == shaky.zoom
    plain = desk.Desk(build(tmp_path / "pc2", "sam", FIRST), 0, tmp_path / "out2")
    assert plain._at({"x": 5, "y": 6}, click=True) == (5, 6) and plain._as_seen(b"x") == b"x"


def test_needs_are_asked_last_and_stand_beside_the_logs(tmp_path):
    for key, person in PEOPLE.items():
        assert 8 <= len(needs.NEEDS[key]) <= (17 if person.regular else 12) and any(n.tried for n in needs.NEEDS[key]) and not all(n.tried for n in needs.NEEDS[key])
        assert all(re.compile(n.trace) for n in needs.NEEDS[key])
        assert needs.NEEDS[key][0].what in needs.prompt(person) and needs.NEEDS[key][0].what not in system_prompt(person, FIRST)
    visit = tmp_path / "visit-1"
    visit.mkdir()
    (visit / "actions.jsonl").write_text("\n".join(json.dumps(a) for a in (
        {"step": 1, "tool": "click", "page": "/trends/pa/scan/x.html"}, {"step": 2, "tool": "type_text", "page": "/issues", "args": {"text": "waist 69"}})), encoding="utf-8")
    (visit / "pages.jsonl").write_text(json.dumps({"step": 1, "text": "Body fat 23.8 %"}), encoding="utf-8")
    said = {"needs": [{"n": 1, "answer": "Not found", "matters": "must have"}, {"n": 2, "answer": "fell short: slow", "how": "a | b"}], "rather_not_see": ["maps"]}
    got = needs.merge(PEOPLE["kaylee"], said, tmp_path)
    first, second, third = got["needs"][:3]
    assert (first["answer"], first["pages"], needs.doubt(first)) == ("not found", ["/trends/*/scan/x.html"], "its words were on a screen: check")
    assert (second["answer"], second["matters"], second["typed"], third["answer"]) == ("fell short", "no answer", True, "no answer")
    text = "\n".join(needs.table([{"person": "kaylee", "needs": got}, {"person": "sam", "needs": None}]))
    assert "| Kaylee Brandtmoor | tried | not found |" in text and "rather not see: maps" in text and "a / b" in text
    assert needs.table([{"person": "sam"}]) == []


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


@pytest.mark.parametrize("who", PEOPLE)
def test_the_report_has_words_for_every_planted_mistake(tmp_path, who):
    world, last = build(tmp_path / "pc", who, FIRST), len(PEOPLE[who].visits) - 1
    for visit in range(1, last + 1):
        arrive(world, visit)
    for m in signals.misreads(world, last):
        assert m["paper"] and m["test"].lower() in run._mistake(m).lower() or m["what"] == "date"


def test_the_report_covers_a_crash_and_a_finished_tester():
    seen = {"day": 0, "end": "done", "why": "tired | bored", "actions": 3, "problems": [], "asked_for_help": [], "stuck": [], "page_errors": [], "desk_errors": [],
            "slips": [], "technical_words": {"uv run": 2}, "recorded": {"papers_waiting": 1, "papers_confirmed": 2, "entries": {"flare": 1}},
            "misreads": [{"what": "value", "test": "TSH", "printed": "1", "read_as": "2", "marked": True, "result": "caught"},
                         {"what": "row", "test": "B12", "printed": "3", "read_as": "", "marked": False, "result": "accepted"}],
            "notes": [{"paper": "n.pdf", "kind": "disagrees", "about": "lisinopril", "amount": 5, "in_record": True,
                       "where": "raised by the app or settled", "reached": False, "log_holds": [10.0]}]}
    text = run.report([{"person": "linda", "visits": [seen], "debrief": {"ease": 4, "stuck": ["the key"]}},
                       {"person": "sam", "visits": [], "error": "RuntimeError: x"}], FIRST)
    assert "| Linda Marrowby | barely uses a computer | no medical knowledge | 1 | done | 2 | 1 of 1 | 0 of 1, 1 accepted | 0 | 0 of 1 | 4 |" in text
    assert "B12 3 left out by the reader (not marked by the app): accepted" in text
    assert "disagrees lisinopril 5 (n.pdf): in the record; raised by the app or settled: no, the medication list holds 10" in text
    assert "tired / bored" in text and "uv run (2)" in text and "The harness failed: RuntimeError: x" in text
    assert run.as_json('Sure:\n{"ease": 3}') == {"ease": 3} and run.as_json("no") is None


@pytest.mark.slow
def test_the_browser_is_kept_between_visits(tmp_path):
    """In headless Edge: a cookie set at one visit is still there at the next, as the text size is; a session cookie, as the person picked is, is not."""
    pytest.importorskip("playwright.sync_api")
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Set-Cookie", "size=xl; Max-Age=3000000; Path=/")
            self.send_header("Set-Cookie", "person=me; Path=/")  # a session cookie, which is not kept
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<p>hello</p>")

        def log_message(self, *_a): pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    Thread(target=server.serve_forever, daemon=True).start()
    world = build(tmp_path / "pc", "sam", FIRST)

    def visit(n, goto):
        d = desk.Desk(world, n, tmp_path / f"out{n}")
        d.start_program = lambda: d.context.new_page().goto(f"http://127.0.0.1:{server.server_port}/") if goto else d.context.new_page()
        try:
            d.open_browser()
        except Exception as exc:
            if world.browser_state.exists():
                raise  # a bad state file is a failure, not a missing Edge
            server.shutdown()
            pytest.skip(f"no Edge here: {type(exc).__name__}")
        try:
            return d, {c["name"]: c["value"] for c in d.context.cookies("http://127.0.0.1/")}
        finally:
            d.close()

    try:
        assert not world.browser_state.exists()
        assert visit(1, goto=False)[1] == {}
        assert not json.loads(world.browser_state.read_text(encoding="utf-8"))["cookies"]
        assert visit(1, goto=True)[1] == {"size": "xl", "person": "me"}
        assert visit(2, goto=False)[1] == {"size": "xl"}  # a later visit finds it at once, before the page is opened
    finally:
        server.shutdown()


def test_the_browser_state_is_the_practice_machines_own_file(tmp_path):
    world = build(tmp_path / "pc", "sam", FIRST)
    assert world.browser_state.parent == world.base and world.shown("browser-state.json") is None
