"""`playtest.machine`: a practice machine for a program outside this repo (docs/playtests/README.md). Invented people only."""

import json
import subprocess
import sys
import threading
from datetime import date
from pathlib import Path

import httpx
import pytest

from playtest import machine
from playtest.people import PEOPLE

REPO = Path(__file__).resolve().parents[1]


def _says(capsys, *argv) -> dict:
    assert machine.main([str(a) for a in argv]) == 0
    out = capsys.readouterr()
    assert out.err == "" and out.out.count("\n") == 1
    return json.loads(out.out)


def _refuses(capsys, *argv) -> str:
    try:
        code = machine.main([str(a) for a in argv])
    except SystemExit as exc:  # argparse's own refusals
        code = exc.code
    out = capsys.readouterr()
    assert code == 2 and out.out == "" and out.err.count("\n") == 1
    return out.err


def _files(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_a_built_machine_is_described(tmp_path, capsys):
    base = tmp_path / "pc"
    base.mkdir()  # an empty folder will do
    said = _says(capsys, "build", base, "linda", "--first-day", "2027-01-04")
    assert said == {
        "folder": str(base.resolve()), "person": "linda", "name": "Linda Marrowby", "first_day": "2027-01-04", "visits": 3, "visit": 0,
        "sitter": "Linda Marrowby", "starts": "2027-01-04T10:00", "story": PEOPLE["linda"].visits[0].story,
        "folders": {"Documents": str(base.resolve() / "home" / "Documents"), "Downloads": str(base.resolve() / "home" / "Downloads"),
                    "USB drive": str(base.resolve() / "usb")},
    }
    assert all(Path(p).is_dir() for p in said["folders"].values())
    assert (base / "home" / "Documents" / "Medical" / "Blood test.pdf").is_file()


def test_the_first_day_is_today_unless_given(tmp_path, capsys):
    before = date.today()
    said = _says(capsys, "build", tmp_path / "new" / "pc", "sam")
    assert before.isoformat() <= said["first_day"] <= date.today().isoformat()


def test_the_next_visits_papers_arrive(tmp_path, capsys):
    base = tmp_path / "pc"
    _says(capsys, "build", base, "linda", "--first-day", "2027-01-04")
    before = _files(base / "home")
    said = _says(capsys, "arrive", base, 1)
    assert (said["visit"], said["starts"], said["story"]) == (1, "2027-01-20T10:00", PEOPLE["linda"].visits[1].story)
    after = _files(base / "home")
    assert before.items() < after.items()  # new papers, and the old ones as they were
    assert _says(capsys, "arrive", base, 2)["visit"] == 2


def test_the_one_who_sits_down_is_named(tmp_path, capsys):
    said = _says(capsys, "build", tmp_path / "pc", "edwin")
    assert said["name"] == PEOPLE["edwin"].name and said["sitter"] == PEOPLE["edwin"].visits[0].by.name != said["name"]


def test_a_machine_is_never_built_over_something(tmp_path, capsys):
    (tmp_path / "mine.txt").write_text("mine", encoding="utf-8")
    assert "already holds something" in _refuses(capsys, "build", tmp_path, "linda")
    assert "not a folder" in _refuses(capsys, "build", tmp_path / "mine.txt", "linda")
    assert _files(tmp_path) == {"mine.txt": b"mine"}


def test_an_unknown_person_or_day_makes_nothing(tmp_path, capsys):
    assert "nobody is called nobody" in _refuses(capsys, "build", tmp_path / "pc", "nobody")
    assert "--first-day" in _refuses(capsys, "build", tmp_path / "pc", "linda", "--first-day", "soon")
    assert not (tmp_path / "pc").exists()


@pytest.mark.parametrize("notes", [None, "not json", "[]", "{}", '{"person": "nobody", "visit": 0}', '{"person": "linda", "visit": 0}',
                                   '{"person": "linda", "visit": 0, "first_day": "2027-01-04"}',
                                   '{"person": "linda", "visit": 0, "first_day": "2027-01-04", "replies": {}, "papers": {}, "keyring": {}}'])
def test_only_a_practice_machine_gets_papers(tmp_path, capsys, notes):
    if notes is not None:
        (tmp_path / "world.json").write_text(notes, encoding="utf-8")
    before = _files(tmp_path)
    assert "not a practice machine" in _refuses(capsys, "arrive", tmp_path, 1)
    assert "not a practice machine" in _refuses(capsys, "arrive", tmp_path / "none", 1)
    assert _files(tmp_path) == before and not (tmp_path / "none").exists()


def test_a_visit_must_exist_and_be_the_next_one(tmp_path, capsys):
    base = tmp_path / "pc"
    _says(capsys, "build", base, "linda")
    before = _files(base)
    for visit in (3, -1):
        assert f"no visit {visit}; the visits are 0 to 2" in _refuses(capsys, "arrive", base, visit)
    for visit in (0, 2):
        assert "visits come in order" in _refuses(capsys, "arrive", base, visit)
    assert "invalid int value" in _refuses(capsys, "arrive", base, "first")
    assert _files(base) == before


@pytest.mark.slow
def test_the_practice_copy_serves_a_machine_the_command_built(tmp_path):
    """Both as another program runs them: the command's JSON is all that the practice copy needs."""
    made = subprocess.run([sys.executable, "-m", "playtest.machine", "build", str(tmp_path / "pc"), "sam", "--first-day", "2027-01-04"],
                          cwd=REPO, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert made.returncode == 0, made.stderr[-2000:]
    said = json.loads(made.stdout)
    app = subprocess.Popen([sys.executable, "-m", "playtest.practice", said["folder"], said["starts"]], cwd=REPO,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
    alarm = threading.Timer(120, app.kill)  # so that a start that hangs fails the test, not the run
    alarm.start()
    try:
        window = json.loads(app.stdout.readline())
        assert window["kind"] == "app"
        with httpx.Client(follow_redirects=True, timeout=60, trust_env=False) as browser:  # the address sets a cookie first
            page = browser.get(window["open"])
        assert page.status_code == 200 and "Diagnoser" in page.text
    finally:
        alarm.cancel()
        app.kill()
        app.wait(30)
        app.stdout.close()
