"""A stored time is UTC; every page shows it as the day it was for the person. Synthetic entries only."""

import re
from collections import Counter
from datetime import timedelta, timezone
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import diagnoser
from diagnoser import allergy_log, dates, events, issues
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8793
ORIGIN = f"http://127.0.0.1:{PORT}"
EVENING = "2026-03-02T01:30:00Z"  # 20:30 on 1 March, five hours west of UTC
SRC = Path(diagnoser.__file__).parent


@pytest.fixture(autouse=True)
def _west_of_utc(monkeypatch):
    monkeypatch.setattr(dates, "LOCAL_ZONE", timezone(timedelta(hours=-5)))


def _page(fx, path):
    c = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    r = c.get(path)
    assert r.status_code == 200
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", r.text)).split())


def _event(fx, kind, **fields):
    events.append(fx.data_root, "pa", "desktop", events.new(kind, EVENING, **fields))


def test_an_evening_entry_shows_that_evenings_day_on_issues(fx):
    _event(fx, issues.REPORTED, issue_id="is-00000001", issue="Zindle ache")
    _event(fx, issues.CHECKIN, issue_id="is-00000001", severity=4)
    _event(fx, issues.CHECKIN, issue="Quorble twinge", severity=3)
    assert len(issues.load(fx.data_root, "pa").checkins) == 1
    text = _page(fx, "/issues?profile=pa")
    assert "1 Mar 2026 reported" in text and "1 check-in, last 1 Mar 2026" in text
    assert "2 Mar 2026" not in text and "2026-03-02" not in text


def test_the_allergy_question_names_that_evenings_day(fx):
    _event(fx, issues.REPORTED, issue_id="is-00000001", issue="Zindle ache")
    _event(fx, issues.CHECKIN, issue_id="is-00000001", severity=3, note="Hives after zindol")
    said = allergy_log._logged([ev for _p, ev in events.read(fx.data_root, issues.ISSUE_KINDS)])
    assert [m["detail"] for m in said] == ["Zindle ache, 2026-03-01"]


# A UTC time cut to ten characters is the UTC day: tomorrow, on an evening west of it.
# A paper's collected day and a typed reading's time are local already.
_CUT = re.compile(r"\b(?:ts|(?!collected|submitted|taken)\w+_at)\b[\"')\]]*(?: or \"\"\))?\[:10\]")
_KEPT = {
    "events.py": 1,  # the event file's own name
    "issues.py": 1, "safety_rules.py": 1,  # the same order and the same rule on whichever machine rebuilds
    "phone.py": 1,  # an answer from before the phone sent its own day
    "issue_timeline.py": 1,  # only asks whether a day is there
}


def test_no_page_cuts_a_stored_time_to_a_day():
    """Fails on a new `ts[:10]`: use `dates.local_day` (the `local_day` filter in a template)."""
    found = Counter()
    for path in [*SRC.rglob("*.py"), *SRC.rglob("*.html")]:
        found[path.name] += len(_CUT.findall(path.read_text(encoding="utf-8")))
    assert +found == Counter(_KEPT)
