"""A synthetic issue with everything a differential reads: shared by the context, record and page tests."""

import tomllib
from datetime import date, datetime, timedelta, timezone

from diagnoser import events, issues, labels, regimen, set_ranges
from diagnoser import differentials as dx
from diagnoser.rebuild import run_rebuild

ISSUE = "is-00aa11bb"
TODAY = date.today().isoformat()


def ago(days: int) -> str:
    return (date.today() - timedelta(days=days)).isoformat()


def stamp(days: int, hour: int = 9) -> str:
    return f"{ago(days)}T{hour:02d}:00:00Z"


def put(fx, kind, ts, profile="pa", **fields):
    ev = events.new(kind, ts, **fields)
    events.append(fx.data_root, profile, "desktop", ev)
    return ev


def add_item(fx, item_id, name, start=None, stop=None, ingredients=None, profile="pa", **fields):
    put(fx, regimen.ADDED, stamp(3, 1), profile, item_id=item_id, name=name, item_kind="rx", ingredients=ingredients or [name])
    if start:
        put(fx, regimen.STARTED, stamp(3, 2), profile, item_id=item_id, date=start, precision="day", dose_amount=1, **fields)
    if stop:
        put(fx, regimen.STOPPED, stamp(3, 3), profile, item_id=item_id, date=stop, precision="day", stop_reason="Finished")


def confirm_list(fx, days=1, profile="pa"):
    put(fx, regimen.CONFIRMED, stamp(days, 4), profile, date=ago(days), items=[])


def exclude(fx, excl="ex-00000001", days=20, profile="pa", **over):
    fields = {"excl_id": excl, "scope": "condition", "label": "Synthetic condition", "basis": "test_result", "reason": "Tested."} | over
    return put(fx, dx.EXCLUDED, stamp(days), profile, **{k: v for k, v in fields.items() if v is not None})


def scenario(fx):
    """Profile pa: one issue since 100 days ago, two check-ins, two reviewable items, one too old, a label with an interaction."""
    put(fx, issues.REPORTED, stamp(90), issue_id=ISSUE, issue="Left zindle pain", body_site="left zindle", onset=ago(100))
    put(fx, issues.CHECKIN, stamp(60), issue_id=ISSUE, severity=5, character="burning")
    put(fx, issues.CHECKIN, stamp(2, 8), issue_id=ISSUE, severity=6)
    add_item(fx, "it-000000a1", "Fakeprofen", ago(200))
    add_item(fx, "it-000000a2", "Oldmycin", ago(300), ago(150))
    add_item(fx, "it-000000a3", "Ancientol", "2001-01-01", "2002-01-01")
    labels.store(fx.data_root, "Fakeprofen", {
        "boxed_warning": ["Synthetic boxed warning."], "drug_interactions": ["Synthetic paragraph about oldmycin."]}, TODAY)
    confirm_list(fx)


def rebuild(fx):
    return run_rebuild(fx.ctx, fx.cfg)


def now() -> datetime:
    return datetime.now(timezone.utc)


def judge_rows(conn, fx) -> None:
    """Give lab rows written straight into the cache the verdicts a rebuild would, so `context` sees a current cache."""
    people = tomllib.loads((fx.data_root / "private" / "profiles.toml").read_text(encoding="utf-8"))["profiles"]
    conn.execute("DELETE FROM set_range_verdicts")
    for pid, token in conn.execute("SELECT profile_id, token FROM profiles").fetchall():
        rows = set_ranges._verdicts(conn, pid, set_ranges.birth_of(people[token]), set_ranges.sex_of(people[token]))
        conn.executemany("INSERT INTO set_range_verdicts VALUES (?, ?, ?, ?, ?, ?, ?)", rows)


def change_person(fx, field: str, value: str) -> None:
    """Set one field of `pa` in profiles.toml, as the owner's edit after a rebuild would."""
    path = fx.data_root / "private" / "profiles.toml"
    head, mine = path.read_text(encoding="utf-8").split("[profiles.pa]", 1)
    mine, rest = mine.split("[profiles.pb]", 1)
    kept = [ln for ln in mine.splitlines() if not ln.startswith((field, "birth_date"))]
    path.write_text(f"{head}[profiles.pa]" + "\n".join([*kept, f"{field} = {value}", ""]) + "\n[profiles.pb]" + rest, encoding="utf-8")
