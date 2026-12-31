"""Each medicine is on the brief exactly once, as the Medications page has it: taken now, or planned and not taken today. And no
blank or missing field in a record stops the brief."""

import random
import re
import sqlite3
from html import unescape

import pytest
from test_brief import _ev, _later_tables, _stuff, _verified
from test_brief_allergies import DAY, afx, page  # noqa: F401
from test_brief_every_allergy import _box, _flat
from test_brief_every_medicine import _printed_rows

from diagnoser import brief, medications, regimen
from diagnoser.dates import day_words
from diagnoser.rebuild import run_rebuild

HEADING = "<h3>Planned, not taken today</h3>"


def _add(fx, n, name, start, precision="day", **dose):
    item = f"it-{n + 0x7000:016x}"
    _ev(fx, regimen.ADDED, f"2026-01-06T{n:02}:00:00Z", item_id=item, name=name, item_kind="rx")
    _ev(fx, regimen.STARTED, f"2026-01-06T{n:02}:00:05Z", item_id=item, date=start, precision=precision, **dose)
    return item


def _mg(amount):
    return {"dose_amount": amount, "dose_unit": "mg", "frequency": {"per_day": 1}}


def _change(fx, n, item, date, precision, amount, minute=1, saved="2026-01-06"):
    _ev(fx, regimen.CHANGED, f"{saved}T{n:02}:{minute:02}:00Z", item_id=item, date=date, precision=precision, **_mg(amount))


def _plan(fx, n, item, *ranges):
    _ev(fx, regimen.PLANNED, f"2026-01-06T{n:02}:30:00Z", item_id=item, ranges=[{"from": a, "to": b} for a, b in ranges])


def _lists(fx, **kw) -> tuple[list[list[str]], list[list[str]], str]:
    """The (name, dose, date) cells printed as taken now, those printed as planned, and the page."""
    html = brief.render_html(brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY, **kw))
    box = html[html.index('<section id="medications">'):].split("</section>")[0].split("<h3>Stopped")[0]
    now, _heading, planned = box.partition(HEADING)
    return ([[r[0], *r[2:]] for r in _printed_rows('<section id="medications">' + part)] for part in (now, planned)), html


# The dose before it is printed too, unless the change may have come on the first day (2, no date; 3, a year alone).
SAID = {n: "5mgonceaday" + ("" if n in (2, 3) else "(before:20mgonceaday)") for n in (1, 2, 3, 4)}


@pytest.mark.parametrize("agents", [False, True])
def test_a_change_known_to_its_month_inside_planned_dates_prints_the_new_dose_alone(afx, agents):  # noqa: F811
    for n, (date, precision) in enumerate([("2026-11", "month"), (None, "unknown"), ("2026", "year"), ("2026-11-10", "day")], 1):
        item = _add(afx, n, f"Taperol {n}", "2026-10-01", **_mg(20))
        _change(afx, n, item, date, precision, 5)
        _plan(afx, n, item, ("2026-10-01", "2026-12-25"))
    for n in (5, 6):  # two entries of one name are two medicines
        _add(afx, n, "Twice", "2026-10-01", **_mg(n))
    run_rebuild(afx.ctx, afx.cfg)
    (now, planned), _html = _lists(afx, agents=agents)
    assert [r[:2] for r in now] == [[f"taperol{n}", dose] for n, dose in SAID.items()] + [["twice", "5mgonceaday"], ["twice", "6mgonceaday"]]
    assert planned == []


def test_one_between_planned_ranges_or_before_the_first_is_printed_as_planned(afx):  # noqa: F811
    gap = _add(afx, 1, "Gapmed", "2026-11-01", **_mg(20))
    _plan(afx, 1, gap, ("2026-11-01", "2026-11-20"), ("2026-12-05", "2026-12-25"))
    later = _add(afx, 2, "Latermed", "2026-12-10", **_mg(10))
    _plan(afx, 2, later, ("2026-12-10", "2026-12-25"))
    done = _add(afx, 3, "Donemed", "2026-10-01", **_mg(1))
    _plan(afx, 3, done, ("2026-10-01", "2026-10-25"))
    run_rebuild(afx.ctx, afx.cfg)
    for _size, limits in brief.FITS:
        (now, planned), html = _lists(afx, limits=limits)
        assert now == []
        assert planned == [["gapmed", "20mgonceaday", "5dec2026"], ["latermed", "10mgonceaday", "10dec2026"]]
        assert html.count("Gapmed") == html.count("Latermed") == 1
    b = brief.current(afx.data_root, afx.ctx.cache_db, "pa", DAY)
    assert brief.counts(b)["planned"] == 2 and [r["name"] for r in b["sections"]["medications"]["stopped"]["rows"]] == ["Donemed"]
    assert HEADING not in brief.render_html(brief.current(afx.data_root, afx.ctx.cache_db, "pa", DAY, hidden=("medications",)))


@pytest.mark.parametrize("seed", range(12))
def test_every_medicine_is_there_once_with_the_medications_pages_dose(afx, seed):  # noqa: F811
    """The property, on made-up logs: planned ranges, dates known to a month, a year or not at all, dose changes, stops and restarts."""
    rnd = random.Random(seed)

    def day(lo=8, hi=13):
        m = rnd.randint(lo, hi)
        return f"{2026 + (m - 1) // 12}-{(m - 1) % 12 + 1:02}-{rnd.randint(1, 28):02}"

    def when(lo=8, hi=11):
        d, precision = day(lo, hi), rnd.choice(["day", "day", "month", "year", "unknown"])
        return {"day": d, "month": d[:7], "year": d[:4], "unknown": None}[precision], precision

    for n in range(1, 20):
        item = _add(afx, n, rnd.choice(["Aaa", "Bbb", "Ccc", f"Med {n}"]), *when(), **_mg(n))
        for k in range(rnd.choice([0, 0, 1, 2])):
            _change(afx, n, item, *when(9, 13), 100 * (k + 1) + n, minute=k + 1)
        if rnd.random() < 0.25:
            date, precision = when(9, 12)
            _ev(afx, regimen.STOPPED, f"2026-01-06T{n:02}:10:00Z", item_id=item, date=date, precision=precision)
            if rnd.random() < 0.5:
                _ev(afx, regimen.STARTED, f"2026-01-06T{n:02}:11:00Z", item_id=item, date=day(10, 12), precision="day", **_mg(1000 + n))
        if rnd.random() < 0.6:
            days = sorted({day() for _ in range(rnd.choice([2, 4]))})
            _plan(afx, n, item, *zip(days[::2], days[1::2], strict=False))
    _plan(afx, 21, _add(afx, 21, "Gapmed", "2026-11-01", **_mg(21)), ("2026-11-01", "2026-11-20"), ("2026-12-05", "2026-12-25"))
    run_rebuild(afx.ctx, afx.cfg)
    model = medications.page_model(afx.data_root, "pa", DAY)
    want_now = sorted([_flat(c["item"]["name_entered"]), _flat(c["dose"])] for c in model["current"])
    want_planned = sorted([_flat(c["item"]["name_entered"]), _flat(c["dose"]), _flat(day_words(c["next"]) or "date not known")] for c in model["planned"])
    assert want_now and want_planned
    for view in ({}, {"agents": True}):
        (now, planned), _html = _lists(afx, **view)
        assert sorted([r[0], r[1].split("(before:")[0]] for r in now) == want_now and sorted(planned) == want_planned


def test_a_blank_name_is_an_unnamed_allergy(afx):  # noqa: F811
    _verified(afx, "e000000000000031", allergies=[{"substance": " ", "reaction": "hives", "page": 1}, {"substance": "\u200b", "reaction": "wheeze", "page": 1}],
              med_mentions=[{"name_raw": "  ", "context": "allergy", "sig_raw": "vomits", "page": 1}])
    run_rebuild(afx.ctx, afx.cfg)
    box = unescape(re.sub(r"<[^>]+>", " ", _box(brief.render_html(brief.current(afx.data_root, afx.ctx.cache_db, "pa", DAY)))))
    assert box.count("unnamed allergy") == 3 and all(w in box for w in ("hives", "wheeze", "vomits"))


LOGGED = {("regimen_periods", "start_date"), ("regimen_periods", "stop_date")}  # `regimen.check_date` lets no blank date in
READS = ("allergies", "conditions", "documents", "exclusions", "follow_ups", "hypotheses", "hypothesis_evidence", "issue_answers", "issue_checkins", "issues",
         "lab_results", "record_med_mentions", "reconciliation_items", "regimen_items", "regimen_periods")


def test_no_blank_or_missing_text_in_a_table_the_brief_reads_stops_it(afx):  # noqa: F811
    """Every text column of every table, one at a time, blank and then missing where the table takes that."""
    _stuff(afx)
    _verified(afx, "e000000000000032", allergies=[{"substance": "Latex", "reaction": "hives", "severity": "mild", "page": 1}],
              conditions=[{"label": "Allergy to penicillin", "page": 1}], med_mentions=[{"name_raw": "Codeine", "context": "allergy", "page": 1}])
    run_rebuild(afx.ctx, afx.cfg)
    _later_tables(afx, n=3)
    conn = sqlite3.connect(afx.ctx.cache_db)
    conn.execute("PRAGMA foreign_keys = OFF")
    failed, tried = [], 0
    for table in READS:
        for _cid, column, kind, notnull, _default, key in conn.execute(f"PRAGMA table_info({table})").fetchall():
            if kind != "TEXT" or key or column.endswith("_id") or (table, column) in LOGGED:
                continue
            for value in (" ", "", *([] if notnull else [None])):
                try:
                    conn.execute(f"UPDATE {table} SET {column} = ?", (value,))
                except sqlite3.IntegrityError:  # one of a fixed list: no blank gets in
                    conn.rollback()
                    continue
                tried += 1
                for view in ("printed", "set"):
                    try:
                        brief.render_html(brief.assemble(conn, "pa", DAY, view=view))
                    except Exception as e:
                        failed.append(f"{table}.{column} = {value!r} ({view}): {type(e).__name__} {e}")
                conn.rollback()
    conn.close()
    assert tried > 100 and not failed, "\n".join(failed)
