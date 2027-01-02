"""The check-in reminder's days in form_choices.json (reminders.py, PLAN §6.1); the script's side is tools/phone-reminders.test.mjs."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser import events, phone, regimen, reminders
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from test_checkin_form import ORIGIN, PORT
from test_phone import _drop

TODAY = "2026-12-01"
SCRIPT = Path(__file__).resolve().parents[1] / "phone" / "Reminders.gs"


@pytest.fixture
def client(fx) -> TestClient:
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


class Book:
    """Events on a profile's log, each a second after the last."""

    def __init__(self, root, profile="pa"):
        self.root, self.profile, self.n = root, profile, 0

    def add(self, kind, **fields):
        self.n += 1
        ts = f"2026-11-20T09:{self.n // 60:02d}:{self.n % 60:02d}Z"
        events.append(self.root, self.profile, "desktop", events.new(kind, ts, **fields))

    def item(self, item="it-0a1b2c3d", name="Zindle", kind="rx"):
        self.add(regimen.ADDED, item_id=item, name=name, item_kind=kind, ingredients=[name])

    def start(self, day, precision="day", item="it-0a1b2c3d"):
        self.add(regimen.STARTED, item_id=item, date=day, precision=precision)

    def stop(self, day, precision="day", item="it-0a1b2c3d"):
        self.add(regimen.STOPPED, item_id=item, date=day, precision=precision)

    def due(self, today=TODAY):
        log = regimen.replay(events.read(self.root, regimen.EVENT_KINDS))
        assert log.skipped == 0
        return reminders.due_days(self.root, ["pa", "pb"], today).get(self.profile, [])


@pytest.fixture
def book(fx) -> Book:
    b = Book(fx.data_root)
    b.item()
    return b


def _choices(fx) -> dict:
    return json.loads((fx.data_root / "inbox" / "form_choices.json").read_text(encoding="utf-8"))


def _range(first: str, last: str) -> dict:
    return {"from": first, "to": last}


def _ago(n: int) -> str:
    return (date.today() - timedelta(days=n)).isoformat()


def test_a_start_is_due_14_days_on_and_never_once_the_day_is_past(book):
    book.start("2026-11-20")
    assert book.due() == ["2026-12-04"]
    assert book.due("2026-12-04") == ["2026-12-04"]
    assert book.due("2026-12-05") == []


@pytest.mark.parametrize("day, precision", [("2026-11", "month"), ("2026", "year"), (None, "unknown")])
def test_a_start_without_an_exact_day_has_none(book, day, precision):
    book.start(day, precision)
    assert book.due() == []


@pytest.mark.parametrize("day, precision, due", [
    ("2026-11-25", "day", []),
    ("2026-12-04", "day", []),  # on the day itself
    ("2026-12-05", "day", ["2026-12-04"]),
    ("2026-11", "month", []),
    ("2026-12", "month", []),  # it could be by then
    (None, "unknown", []),
])
def test_a_course_stopped_by_then_has_none(book, day, precision, due):
    book.start("2026-11-20")
    book.stop(day, precision)
    assert book.due() == due


def test_a_dose_change_is_the_same_start_and_a_new_course_is_another(book):
    book.start("2026-11-20")
    book.add(regimen.CHANGED, item_id="it-0a1b2c3d", date="2026-11-24", precision="day", dose_amount=5)
    assert book.due() == ["2026-12-04"]
    book.stop("2026-11-26")
    book.start("2026-11-28")  # the way a wrong start date is put right, too
    assert book.due() == ["2026-12-12"]


@pytest.mark.parametrize("day, precision, due", [
    ("2026-10-01", "day", []),  # its mail went out in October
    ("2026", "year", []),
    ("2026-10", "month", []),
    (None, "unknown", []),
    ("2026-11-20", "day", ["2026-12-04"]),
])
def test_planned_dates_added_later_never_move_the_day(book, day, precision, due):
    book.start(day, precision)
    assert book.due() == due
    for first in ("2026-11-25", "2026-12-03"):  # then the next cycle's, replacing the last
        book.add(regimen.PLANNED, item_id="it-0a1b2c3d", ranges=[_range(first, "2026-12-31")])
        assert book.due() == due


def test_a_course_planned_ahead_counts_from_its_start_and_a_short_one_has_none(book):
    book.start("2026-12-10")
    book.add(regimen.PLANNED, item_id="it-0a1b2c3d", ranges=[_range("2026-12-10", "2026-12-16"), _range("2027-01-07", "2027-01-13")])
    assert book.due() == ["2026-12-24"]  # between two ranges it is still going
    book.add(regimen.PLANNED, item_id="it-0a1b2c3d", ranges=[_range("2026-12-10", "2026-12-16")])
    assert book.due() == []


def test_the_days_are_unique_in_order_for_every_kind_and_per_person(fx, book):
    book.start("2026-11-28")
    for item, kind, day in (("it-00000001", "supplement", "2026-11-20"), ("it-00000002", "vitamin", "2026-11-20")):
        book.item(item, f"Item {item}", kind)
        book.start(day, item=item)
    assert book.due() == ["2026-12-04", "2026-12-12"]
    other = Book(fx.data_root, "pb")
    other.item("it-00000009", "Other")
    other.start("2026-11-22", item="it-00000009")
    assert other.due() == ["2026-12-06"] and book.due() == ["2026-12-04", "2026-12-12"]


def _phone(fx, rid, change, day, item="Zindle", sent="2026-11-20T14:30:00Z"):
    _drop(fx, rid, section="med_change", answers={"change": change, "item": "Other (type it)", "other": item, "date": day}, ts=sent, local_date=sent[:10])
    return phone.run_import(fx.data_root, "desktop")


def test_an_imported_phone_start_keeps_its_day(fx, book):
    assert _phone(fx, "r-001", "start", "2026-11-19").queued == 0
    assert book.due() == ["2026-12-03"]
    assert not list((fx.data_root / "inbox" / "phone").glob("r-001*"))  # out of the script's sight


def test_a_phone_start_waiting_on_the_queue_counts_until_it_is_stopped_or_dismissed(fx, book):
    assert _phone(fx, "r-001", "start", "2026-11-19", "Newthing").queued == 1
    assert book.due() == ["2026-12-03"]
    _phone(fx, "r-002", "stop", "2026-12-04", " newthing")
    assert book.due() == ["2026-12-03"]
    _phone(fx, "r-003", "stop", "2026-11-25", " newthing")
    assert book.due() == []
    _phone(fx, "r-004", "start", "2026-11-28", "Third")
    assert book.due() == ["2026-12-12"]
    from diagnoser import phone_queue

    phone_queue.dismiss(fx.data_root, "pa", phone.fold("Third"), None, "desktop")
    assert book.due() == []


def test_a_queued_start_of_something_already_taken_is_no_new_start(fx, book):
    book.start("2026-11-01")
    assert _phone(fx, "r-001", "start", "2026-11-19").queued == 1
    assert book.due() == []


def test_the_file_holds_days_and_nothing_about_the_start(fx, book):
    start = _ago(3)
    book.start(start)
    phone.write_choices(fx.data_root)
    data = _choices(fx)
    assert data["reminders"] == {"pa": [_ago(-11)]}
    assert start not in json.dumps(data)


def test_a_save_on_the_page_reaches_the_file_at_once(fx, client):
    phone.write_choices(fx.data_root)

    def post(path, **form):
        r = client.post(path, data=form, headers={"Origin": ORIGIN})
        assert r.status_code == 303, r.text

    post("/medications/pa", action="add", name="Zindle", item_kind="rx", date=_ago(2))
    assert _choices(fx)["reminders"] == {"pa": [_ago(-12)]}
    (item,) = regimen.replay(events.read(fx.data_root, regimen.EVENT_KINDS)).items
    post("/medications/pa", action="stop", item_id=item, date=_ago(0))
    assert _choices(fx)["reminders"] == {}
    assert _phone(fx, "r-001", "start", _ago(1), "Newthing", sent=f"{_ago(1)}T09:00:00Z").queued == 1
    phone.write_choices(fx.data_root)
    assert _choices(fx)["reminders"] == {"pa": [_ago(-13)]}
    post("/phone/pa", action="dismiss", key="newthing")
    assert _choices(fx)["reminders"] == {}


def test_a_save_never_makes_the_file_and_never_fails_with_it(fx, client, monkeypatch):
    path = fx.data_root / "inbox" / "form_choices.json"
    path.unlink()
    form = {"action": "add", "item_kind": "rx", "date": _ago(2)}
    assert client.post("/medications/pa", data=form | {"name": "Zindle"}, headers={"Origin": ORIGIN}).status_code == 303
    assert not path.exists()
    path.write_text("{}", encoding="utf-8")

    def refuse(root):
        raise OSError("held")

    monkeypatch.setattr(phone, "write_choices", refuse)
    assert client.post("/medications/pa", data=form | {"name": "Second"}, headers={"Origin": ORIGIN}).status_code == 303
    assert path.read_text(encoding="utf-8") == "{}"


def test_the_script_counts_the_same_number_of_days():
    assert re.search(r"var REMINDER_DAYS = (\d+);", SCRIPT.read_text(encoding="utf-8")).group(1) == str(reminders.DAYS_AFTER)
