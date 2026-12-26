"""Every current medicine is on the brief, with its whole name, dose and how often, whatever else it holds; and no brief is
saved from a database that papers were added to, changed in or taken from since."""

import json
import os
import random
import re
import time
from html import unescape

import pytest
from conftest import confirm_settings
from test_brief import NEEDS_EDGE, _ev, _fake_pdf, _later_tables, _stuff, _verified
from test_brief_allergies import DAY, POST, afx, page  # noqa: F401
from test_brief_every_allergy import _flat, _papers
from test_brief_stopped import _item

from diagnoser import brief, regimen
from diagnoser.errors import UserError
from diagnoser.pdflib import pymupdf
from diagnoser.rebuild import run_rebuild

# How often, as the log holds it, and the words the brief must have for it.
OFTEN = [(None, ""), ({"per_day": 1}, "once a day"), ({"per_day": 2}, "twice a day"), ({"per_day": 4}, "four times a day"), ({"per_day": 5}, "5 times a day"),
         ({"per_day": 1.5}, "1.5 times a day"), ({"every_days": 2}, "every other day"), ({"every_days": 7}, "once a week"), ({"every_days": 28}, "every four weeks"), ({"every_days": 14}, "every two weeks"), ({"every_days": 30}, "once a month"), ({"every_days": 10}, "every 10 days"),
         ({"prn": True}, "as needed"), ({"once": True}, "once")]
AMOUNTS = [(None, ""), (1, "1"), (0.5, "0.5"), (112.5, "112.5"), (100, "100"), (1200000, "1200000"), (1234567.5, "1234567.5"), (0.00005, "0.00005")]


def _medicine(fx, n, name, amount=None, unit=None, frequency=None, start="2024-02-03"):
    item = f"it-{n + 0x9000:016x}"
    _ev(fx, regimen.ADDED, f"2026-01-05T{n // 60:02}:{n % 60:02}:00Z", item_id=item, name=name, item_kind="rx")
    dose = {k: v for k, v in (("dose_amount", amount), ("dose_unit", unit), ("frequency", frequency)) if v is not None}
    _ev(fx, regimen.STARTED, f"2026-01-05T{n // 60:02}:{n % 60:02}:30Z", item_id=item, date=start, precision="day", **dose)


def _printed_rows(html: str) -> list[list[str]]:
    """The cells of the current medicines' table, as text without its spaces."""
    box = html[html.index('<section id="medications">'):].split("</section>")[0].split("<h3>Stopped")[0]
    return [[_flat(unescape(re.sub(r"<[^>]+>", " ", c))) for c in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)] for r in re.findall(r"<tr><td.*?</tr>", box, re.S)]


@pytest.mark.parametrize("seed", range(6))
def test_every_current_medicines_name_dose_and_how_often_is_printed_whatever_else_the_brief_holds(afx, seed):  # noqa: F811
    """The property, on made-up sets: names that repeat or hold odd characters, long texts, any dose the log takes, on a full brief."""
    rnd = random.Random(seed)
    words = ["Fakeprofen", "hydrochloride", "extended-release", "<b>", "& co", "20 mg/5 mL", "none", "unknown", "Zoë's", "tablet,", "x" * 60]
    texts = [None, "with food", "half in the morning; half at night, " * 8 + "never with grapefruit", "<i>before</i> bed"]
    said = []
    for n in range(rnd.randint(1, 40)):
        name = " ".join(rnd.choices(words, k=rnd.randint(1, 8)))
        (often, often_words), (amount, amount_words) = rnd.choice(OFTEN), rnd.choice(AMOUNTS)
        text = rnd.choice(texts) if often else None
        unit = rnd.choice([None, "mg", "international units"])
        _medicine(afx, n, name, amount, unit, often and often | ({"text": text} if text else {}))
        dose = " ".join(x for x in (amount_words, unit, ", ".join(x for x in (often_words, text) if x)) if x)
        said.append([_flat(name), _flat(dose or "dose not given")])
    _stuff(afx)
    for n in range(1, 9):
        _item(afx, n, f"Stopped medicine {n}", stop=f"2026-10-{n:02}")
    run_rebuild(afx.ctx, afx.cfg)
    _later_tables(afx, n=8)
    for size, limits in brief.FITS:
        for agents in (False, True):
            got = brief.current(afx.data_root, afx.ctx.cache_db, "pa", DAY, limits=limits, agents=agents)
            assert got["sections"]["medications"]["more"] == 0
            rows = [[r[0], r[2]] for r in _printed_rows(brief.render_html(got, size=size))]
            assert len(rows) == len(said) + 6
            for pair in said:
                rows.remove(pair)  # one row each, so two of one name are both there


def test_every_section_that_is_cut_says_how_many_are_left_out(afx):  # noqa: F811
    _stuff(afx)
    for n in range(1, 9):
        _item(afx, n, f"Stopped medicine {n}", stop=f"2026-10-{n:02}")
    run_rebuild(afx.ctx, afx.cfg)
    _later_tables(afx, n=8)
    for _size, limits in brief.FITS:
        got = brief.current(afx.data_root, afx.ctx.cache_db, "pa", DAY, limits=limits)
        s, html = got["sections"], brief.render_html(got)
        for name in ("issues", "labs", "open_loops"):
            box = html[html.index(f'<section id="{name}">'):].split("</section>")[0]
            assert s[name]["more"] and f"+{s[name]['more']} more not shown</div>" in box, name
        assert f"+{s['medications']['stopped']['more']} more stopped, not shown" in html
        assert f"+{s['allergies']['negatives']['more']} more not shown" in html
        for r in s["issues"]["rows"]:
            assert not r["history"]["more"] or f"+{r['history']['more']} more not shown</td>" in html


@NEEDS_EDGE
@pytest.mark.slow
@pytest.mark.parametrize(("meds", "allergies"), [(1, 0), (12, 0), (12, 10), (30, 10)])
def test_the_pdf_holds_every_medicine_whole_with_edge(afx, meds, allergies):  # noqa: F811
    for n in range(meds):
        _medicine(afx, n, f"Fakeprofen hydrochloride extended-release tablets as the pharmacy prints it NAME{n:02}END", 1200000, "international units",
                  {"per_day": 5, "text": f"with food, half in the morning and half in the evening, OFTEN{n:02}END"})
    _stuff(afx, meds=0)
    _papers(afx, [{"substance": f"Synthetic allergen as printed by the clinic ALLERGEN{n:02}END", "reaction": f"swelling of the lips REACTION{n:02}END"} for n in range(allergies)])
    _later_tables(afx, n=8)
    path, counts = brief.render(afx.cfg, afx.ctx.cache_db, "pa", DAY)
    with pymupdf.open(path) as doc:
        pages = [_flat(doc[i].get_text()) for i in range(counts["brief_pages"])]
    text = "".join(pages)
    for n in range(meds):
        assert f"name{n:02}end" in text and f"often{n:02}end" in text
    assert text.count(_flat("1200000 international units 5 times a day, with food")) == meds and all(pages)
    for n in range(allergies):
        assert f"allergen{n:02}end" in text and f"reaction{n:02}end" in text
    saved = json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))["sections"]
    assert len(saved["labs"]["rows"]) == brief.LIMITS["labs"] or counts["brief_pages"] == 1
    for p in pages:  # each page that lists some of them says what its columns are
        assert "namekinddosesince" in p or not re.search(r"often\d\dend", p)


# ---- papers changed since the database was made ---------------------------------------------------------------------


def _changes(fx):
    """Each way the papers can be ahead of the database, with the way back."""
    path = fx.data_root / "verified" / "pa" / "e000000000000077.json"

    def write(name):
        _verified(fx, path.stem, allergies=[{"substance": name, "basis": "clinician", "page": 1}])
        later = max(time.time(), fx.ctx.cache_db.stat().st_mtime + 0.05)  # two writes in one tick of the clock have one time
        os.utime(path, (later, later))

    yield lambda: write("Synthetic peanut")
    yield lambda: write("Synthetic latex")
    yield path.unlink


def test_no_brief_is_saved_while_papers_changed_since_the_database(afx, monkeypatch):  # noqa: F811
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    folder = brief.export_dir(afx.data_root, "pa", DAY)
    for change in _changes(afx):
        change()
        for view in ("printed", "set"):
            with pytest.raises(UserError, match="papers were added, changed or taken away.*Update database on Setup.*If that update fails, the message it shows there says"):
                brief.render(afx.cfg, afx.ctx.cache_db, "pa", DAY, view=view)
        assert not folder.exists()
        time.sleep(0.1)
        run_rebuild(afx.ctx, afx.cfg)
    brief.render(afx.cfg, afx.ctx.cache_db, "pa", DAY)
    assert (folder / brief.PDF).is_file()


def test_the_page_and_the_command_say_what_to_press_and_save_nothing(page, run, monkeypatch):  # noqa: F811
    fx, client = page
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    next(_changes(fx))()
    preview = client.get("/briefs/pa/preview").text
    assert "Save as PDF is refused" in preview and "If that update fails, the message it shows there says" in preview
    r = client.post("/briefs/pa/render", data={}, headers=POST)
    assert r.status_code == 422 and "couldn&#39;t be saved" in r.text and "papers were added" in r.text and "Update database on Setup</a>" in r.text
    code, _out, err = run(fx.ctx, "brief", "render", "pa")
    assert code == 2 and "papers were added" in err and "Update database on Setup" in err
    assert not (fx.data_root / "exports").exists() or not list((fx.data_root / "exports").rglob(brief.PDF))
    run_rebuild(fx.ctx, fx.cfg)
    assert client.post("/briefs/pa/render", data={}, headers=POST, follow_redirects=False).status_code == 303
    assert run(fx.ctx, "brief", "render", "pa")[0] == 0
