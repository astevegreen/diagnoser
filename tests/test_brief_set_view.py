"""My set range on the brief (PLAN §6.5 M6): `view=printed|set` on the brief, its page, its PDF, `brief render` and
`brief show`, which gives agents the verdicts of `set_ranges.for_agents`.

Synthetic numbers, sources and words only: no range here is a real reference range, and the Flag words ("w-in",
...) stand in for the owner's (9b.6). Profile `pa` (birth year 1979, no month; male)
has the demo history and one more synthetic report on 2025-05-01. Against the set ranges: ALT is within one, AST
above one, glucose can't be judged without the birth month (two ranges split at 46), CRP has none (the lab's printed
range stands) and LDL is above one the owner changed."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import date

import pymupdf
import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient
from dx_scenario import put
from test_brief import NEEDS_EDGE, TODAY, _fake_pdf, _later_tables, _pages_pdf, _stuff, _verified
from test_brief_agent import _no_leak

from diagnoser import brief, issues, trends
from diagnoser import set_ranges as sr
from diagnoser.errors import UserError
from diagnoser.fixtures import MRN, OWNER, write_demo_history
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 54398
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
WORDS = {"within": "w-in", "above": "w-above", "below": "w-below", "not_outside": "w-not-out"}
ALT, AST, CRP, GLUCOSE, LDL = "1742-6", "1920-8", "1988-5", "2345-7", "13457-7"
CHANGED_ON = "2026-12-01"
HOSTILE = '<script>alert("x")</script>'
S1 = {"key": "S1", "body": "Synthetic Body", "document": "Synthetic guidance", "year": 2024, "changed": None}
S2 = {"key": "S2", "body": "Synthetic Heart Body", "document": "Synthetic lipid guide", "year": 2023, "changed": CHANGED_ON}
SET_LINE = ("Ranges: my set range (S1 = Synthetic Body, Synthetic guidance, 2024; S2 = Synthetic Heart Body, Synthetic lipid "
            "guide, 2023, changed by the patient on 1 Dec 2026); † lab's printed range, no set range")
PRINTED_LINE = "Ranges: as printed by each lab"


def _section(rows, **extra) -> dict:
    return {"rows": rows, "more": 0, "available": True, "placeholder": False, **extra}


LAB_ROWS = [
    {"name": "Synthetic enzyme", "day": "2025-03-14", "value": "112", "unit": "U/L", "range": "<100", "flag": "H",
     "prior": ["104 U/L (2024-03-15)"], "doc_id": "d000000000000003", "page": 1, "line": None, "line_end": None,
     "authored_by": None, "cite": "A1", "range_kind": "printed", "verdict": None, "missing": []},
    {"name": "Synthetic marker", "day": "2025-03-14", "value": "<5", "unit": "mg/L", "range": "10-20",
     "flag": brief.COMPUTED_FLAG, "prior": [], "doc_id": "d000000000000004", "page": None, "line": 3, "line_end": 4,
     "authored_by": "self", "cite": "A2, lines 3-4 (your note)", "range_kind": "printed", "verdict": None, "missing": []},
]
# A brief as `assemble` gives it, written out by hand so the printed page can be pinned (`GOLDEN`).
GOLDEN_BRIEF = {
    "kind": brief.KIND, "profile": "pa", "generated": "2026-11-30", "order": list(brief.SECTIONS), "titles": dict(brief.TITLES),
    "range_view": "printed", "range_sources": [],
    "sections": {
        "issues": _section([{"issue_id": "is-0000000a", "title": "Synthetic issue", "body_site": "left zindle", "onset": "2025-01",
                             "status": "active", "severities": [3, 4, 2],
                             "history": {"choices": [{"label": "laterality", "answer": "left", "detail": None}],
                                         "yes": [{"label": "radiation", "detail": "down the shin"}],
                                         "no": [{"label": "nocturnal symptoms", "detail": None}], "more": 1}}]),
        "labs": _section(LAB_ROWS, baseline_band=None) | {"more": 2},
        "medications": _section([{"name": "Vitamin D3", "kind": "supplement", "dose": "1000 IU once a day", "since": "2019"}],
                                open_reconciliation=2),
        "allergies": _section([{"substance": "Synthetic allergen", "reaction": "rash", "severity": "mild", "basis": "clinician",
                                "cite": "A1"}],
                              negatives=_section([{"match_label": "Synthetic negative", "stated_at": "2025-02-01", "cite": "A1"}])),
        # Not what `assemble` gives now (W-31 fills the section): this pins how a brief saved before W-31, with the
        # section still a placeholder, renders: without the section, as any empty one is (owner, 26 Dec 2026).
        "possibilities": _section([], placeholder=True),
        "questions": _section([{"text": "Is a repeat worth it?"}, {"text": "When is the next check?"}], drafted="2026-11-20"),
        "open_loops": _section([{"text": "Repeat the synthetic panel.", "due_by": "2025-06-14", "cite": "A1"}]),
    },
    "hidden": [],
    "cited": [{"label": "A1", "doc_id": "d000000000000003", "page": 1},
              {"label": "A2", "doc_id": "d000000000000004", "lines": [[3, 4]], "authored_by": "self"}],
}
# (who, type size, hidden sections) for each pinned page.
GOLDEN_CASES = {
    "everything, 8pt": ({"name": "Quillon Testperson", "birth_date": "1979-04-17"}, 8, ()),
    "fewest, 6.5pt, no identity": ({}, 6.5, ("questions", "open_loops")),
}
# (length, sha256) of the printed page as origin/main rendered GOLDEN_BRIEF before the set view (e945d6d), with the allergies as they
# print since 25 Dec 2026 (the whole width, the negatives in a line below), less its style block and the cells' class: the golden.
GOLDEN = {
    "everything, 8pt": (3488, "f3014c9d44175aee967f473dd8733c447c6c06be0845352d3fd331e872388c36"),
    "fewest, 6.5pt, no identity": (3006, "ab669907c766918814ced6431dbe61ba293ecb549a4f3945e6ee202ca5b13ef8"),
}


def at(minute: int) -> str:
    return f"{CHANGED_ON}T10:{minute:02d}:00Z"


def rng(range_id: str, low, high, loinc, unit, **over) -> dict:
    conditions = {k: over.pop(k) for k in ("age_min", "age_max") if k in over}
    return {"range_id": range_id, "loinc": loinc, "unit": unit, "low": low, "high": high, "kind": "reference",
            "conditions": conditions, "body": "Synthetic Body", "document": "Synthetic guidance", "source_year": 2024, **over}


def _result(name, value, unit, lo=None, hi=None, text=None, flag=None) -> dict:
    row = {"page": 1, "collected_at": "2025-05-01", "analyte_raw": name, "value_raw": str(value), "value_num": float(value),
           "unit_raw": unit}
    return row | {k: v for k, v in (("ref_low", lo), ("ref_high", hi), ("ref_text", text), ("flag", flag)) if v is not None}


def _write(fx, **alt):
    """The extra report, its tests mapped to LOINC codes, and the set ranges; `alt` replaces ALT's range's fields."""
    path = fx.data_root / "mappings" / "loinc_map.json"
    mapping = json.loads(path.read_text(encoding="utf-8"))
    mapping |= {"alt synthetic": ALT, "ast synthetic": AST, "crp synthetic": CRP, "glucose synthetic": GLUCOSE}
    path.write_text(json.dumps(mapping, indent=2) + "\n", encoding="utf-8")
    _verified(fx, "e00000000000000a", doc_date="2025-05-01", lab_results=[
        _result("ALT (synthetic)", 50, "U/L", 7, 40, flag="H"),
        _result("AST (synthetic)", 30, "U/L", 10, 40),
        _result("CRP (synthetic)", 12, "mg/L", hi=5, text="<5"),
        _result("Glucose (synthetic)", 104, "mg/dL", 65, 99),
    ])
    root = fx.data_root
    sr.accept(root, "pa", "desktop", rng("rg-0000000a", 7, 55, ALT, "U/L") | alt, ts=at(0))
    sr.accept(root, "pa", "desktop", rng("rg-0000000b", None, 25, AST, "U/L", high_inclusive=False), ts=at(1))
    sr.accept(root, "pa", "desktop", rng("rg-0000000c", 70, 99, GLUCOSE, "mg/dL", age_min=40, age_max=46), ts=at(2))
    sr.accept(root, "pa", "desktop", rng("rg-0000000d", 70, 110, GLUCOSE, "mg/dL", age_min=46), ts=at(3))
    sr.accept(root, "pa", "desktop", rng("rg-0000000e", None, 100, LDL, "mg/dL", high_inclusive=False, kind="risk_target",
                                         body="Synthetic Heart Body", document="Synthetic lipid guide", source_year=2023,
                                         changed=True), ts=at(4))
    run_rebuild(fx.ctx, fx.cfg)


@pytest.fixture
def sfx(fx):
    write_demo_history(fx)
    _write(fx)
    return fx


@pytest.fixture
def words(monkeypatch):
    monkeypatch.setattr(brief, "SET_FLAG_WORDS", dict(WORDS))


def _assemble(fx, view="printed", **kw):
    conn = trends.open_cache(fx.ctx.cache_db)
    conn.row_factory = None
    try:
        return brief.assemble(conn, "pa", TODAY, view=view, **kw)
    finally:
        conn.close()


def _labs(b) -> dict:
    return {r["name"]: r for r in b["sections"]["labs"]["rows"]}


def _cells(r) -> tuple:
    return r["range"], r["flag"], r["range_kind"], r["verdict"], r["missing"], r["range_source"]


def page(fx) -> TestClient:
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return client


# ---- the printed view stays as it was ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", GOLDEN_CASES)
@pytest.mark.parametrize("ready", [False, True])
def test_the_printed_page_is_what_it_was_but_for_the_ranges_line(case, ready, monkeypatch):
    """The golden: the printed page as main rendered it, with "Ranges: as printed by each lab" added to the labs
    heading, that heading now "Abnormal labs" (it was "Abnormal or drifting labs"), "Open loops" now "Still to be done", dates with the month
    as a word and a wider Earlier column to hold them, the differences with the papers in plain words, the questions first instead of before the
    open loops, no empty possibilities section, blank lines apart, the
    person's token only where the name isn't printed, and nothing else, whether or not the owner's words are in. What each cell looks like is in
    `test_brief_nothing_cut.py`, so the style block isn't part of it, nor the class that some cells had while others were one line."""
    if ready:
        monkeypatch.setattr(brief, "SET_FLAG_WORDS", dict(WORDS))
    who, size, hidden = GOLDEN_CASES[case]
    monkeypatch.setattr(brief, "day_words", lambda v: v)
    html = brief.render_html(GOLDEN_BRIEF | {"hidden": list(hidden)}, who, size)
    line = f" <small>{PRINTED_LINE}</small>"
    assert html.count(line) == 1 and f"<h2>{brief.TITLES['labs']}{line}</h2>" in html
    was = html.replace(line, "", 1).replace("<h2>Abnormal labs</h2>", "<h2>Abnormal or drifting labs</h2>", 1)
    was = was.replace("<h2>Still to be done</h2>", "<h2>Open loops</h2>", 1)
    was = was.replace("<h2>Allergies, and conditions ruled out by a test</h2>", "<h2>Allergies and test-confirmed negatives</h2>", 1)  # 26 Dec 2026
    now, then = ("".join(f'<col style="width: {w}%">' for w in widths) for widths in ((20, 10, 8, 8, 9, 15, 20, 10), (21, 10, 8, 8, 9, 16, 18, 10)))
    assert was.count(now) == 1
    was = was.replace(now, then, 1)
    was = was.replace("2 differences between this list and the patient's papers are not checked yet</div>\n",
                      "2 record mention(s) not yet reconciled with this list</div>")
    if who:
        assert "profile pa" not in was
        was = was.replace("</div>\n</header>", " &middot; profile pa</div>\n</header>", 1)
    was = re.sub(r"<style>.*?</style>", "", was, flags=re.S)
    if questions := re.search(r'<section id="questions">.*?</section>\n', was, re.S):
        was = was.replace(questions[0], "", 1).replace('<section id="open_loops">', questions[0] + '<section id="open_loops">', 1)
    was = re.sub(r"\s*\n\s*", "\n", was)
    assert (len(was), hashlib.sha256(was.encode("utf-8")).hexdigest()) == GOLDEN[case]


def test_the_printed_view_lists_what_it_did_and_says_which_range(sfx):
    b = _assemble(sfx)
    assert (b["range_view"], b["range_sources"]) == ("printed", [])
    labs = _labs(b)
    assert list(labs) == ["ALT (synthetic)", "CRP (synthetic)", "Glucose (synthetic)", "LDL cholesterol"]
    assert _cells(labs["ALT (synthetic)"]) == ("7-40", "H", "printed", None, [], None)
    assert _cells(labs["CRP (synthetic)"]) == ("<5", brief.COMPUTED_FLAG, "printed", None, [], None)
    assert _cells(labs["LDL cholesterol"]) == ("<100", "H", "printed", None, [], None)
    assert brief.ranges_line(b) == PRINTED_LINE


def test_the_printed_view_never_reads_the_set_range_tables(sfx, words):
    conn = trends.open_cache(sfx.ctx.cache_db)
    conn.row_factory = None
    said: list[str] = []
    conn.set_trace_callback(said.append)
    try:
        brief.assemble(conn, "pa", TODAY)
        assert said and not any("set_range" in s for s in said)
        brief.assemble(conn, "pa", TODAY, view="set")
        assert any("set_range_verdicts" in s for s in said)
    finally:
        conn.close()


@pytest.mark.parametrize("view", [None, "", "printed", "bogus", "SET", "set "])
def test_any_view_but_set_is_the_printed_one(view):
    assert brief.check_view(view) == "printed"


# ---- the set view -----------------------------------------------------------------------------------------------


def test_the_set_view_shows_each_rows_set_range_and_its_source(sfx, words):
    b = _assemble(sfx, "set")
    assert b["range_view"] == "set"
    labs = _labs(b)
    # 9b.7's default: the rows the printed view lists, so AST (above its set range, inside the printed one) isn't here.
    assert list(labs) == list(_labs(_assemble(sfx)))
    assert _cells(labs["ALT (synthetic)"]) == ("7-55 S1", "w-in (lab: H)", "reference", "within", [], "S1")
    assert _cells(labs["LDL cholesterol"]) == ("<100 S2", "w-above (lab: H)", "risk_target", "above", [], "S2")
    assert _cells(labs["CRP (synthetic)"]) == ("<5 †", brief.COMPUTED_FLAG, "printed", "printed", [], None)
    assert _cells(labs["Glucose (synthetic)"]) == ("", "can't judge (missing: birth month)", None, "cant_judge",
                                                   ["birth month"], None)
    assert b["range_sources"] == [S1, S2]
    assert brief.ranges_line(b) == SET_LINE.replace("1 Dec 2026", CHANGED_ON)  # the data keeps figures
    # The other cells are the printed view's.
    for name, row in _labs(_assemble(sfx)).items():
        keep = ("name", "day", "value", "unit", "prior", "cite", "doc_id", "page")
        assert {k: labs[name][k] for k in keep} == {k: row[k] for k in keep}


def test_the_set_page_says_which_range_and_marks_the_printed_ones(sfx, words):
    html = brief.render_html(_assemble(sfx, "set"))
    assert f"<small>{SET_LINE.replace(chr(39), '&#39;')}</small></h2>" in html
    assert PRINTED_LINE not in html
    assert '<td>&lt;5 †</td>' in html and '<td>7-55 S1</td>' in html
    assert '<td>w-above (lab: H)</td>' in html and "can&#39;t judge (missing: birth month)" in html


def test_bounds_read_as_the_range_holds_them(monkeypatch):
    def cells(**over):
        r = {"set_status": "within", "set_low": 4.2, "set_high": 5.9, "set_low_inclusive": 1, "set_high_inclusive": 1,
             "set_kind": "reference", "set_body": "B", "set_document": "D", "set_year": 2024, "set_changed": 0,
             "set_accepted_at": None, "set_missing": None, "unit_raw": "%", "unit_std": "%", "flag": None} | over
        return brief._set_cells(r, {"range": "printed"})

    monkeypatch.setattr(brief, "SET_FLAG_WORDS", dict(WORDS))
    assert cells()["range"] == "4.2-5.9"
    assert cells(set_low_inclusive=0)["range"] == ">4.2, ≤5.9"
    assert cells(set_high_inclusive=0)["range"] == "≥4.2, <5.9"
    assert cells(set_low=None)["range"] == "≤5.9" and cells(set_high=None, set_low_inclusive=0)["range"] == ">4.2"
    # A value printed in another unit: the set bounds say theirs.
    assert cells(unit_raw="mmol/L", unit_std="mg/dL", set_low=70.0, set_high=99.0)["range"] == "70-99 mg/dL"
    assert cells(unit_raw="MG/DL", unit_std="mg/dL", set_low=70.0, set_high=99.0)["range"] == "70-99"
    assert cells(set_status="not_outside")["flag"] == "w-not-out" and cells(set_status="below")["flag"] == "w-below"
    assert cells(set_status="cant_judge", set_missing="garbled")["flag"] == "can't judge (missing: not recorded)"
    assert cells(set_status=None) == {"range": "printed †", "verdict": None}


def test_sources_are_only_those_of_the_rows_shown(sfx, words):
    one = _assemble(sfx, "set", limits={"labs": 1})
    assert list(_labs(one)) == ["ALT (synthetic)"] and one["sections"]["labs"]["more"] == 3
    assert one["range_sources"] == [S1]
    assert "S2" not in brief.ranges_line(one)
    hidden = _assemble(sfx, "set", hidden=("labs",))
    assert hidden["range_sources"] == [] and hidden["range_view"] == "set"


def test_one_source_for_ranges_that_share_it(fx, words):
    write_demo_history(fx)
    _write(fx, body="Synthetic Heart Body", document="Synthetic lipid guide", source_year=2023, changed=True)
    b = _assemble(fx, "set")
    assert b["range_sources"] == [S2 | {"key": "S1"}]
    assert [_labs(b)[n]["range_source"] for n in ("ALT (synthetic)", "LDL cholesterol")] == ["S1", "S1"]


def test_a_hostile_source_is_escaped(fx, words):
    write_demo_history(fx)
    _write(fx, body=HOSTILE)
    html = brief.render_html(_assemble(fx, "set"))
    assert HOSTILE not in html and "&lt;script&gt;" in html


@pytest.mark.parametrize("lists, names", [
    ("set", ["AST (synthetic)", "CRP (synthetic)", "LDL cholesterol"]),
    ("either", ["ALT (synthetic)", "AST (synthetic)", "CRP (synthetic)", "Glucose (synthetic)", "LDL cholesterol"]),
])
def test_which_rows_the_set_view_lists_is_one_setting(sfx, words, monkeypatch, lists, names):
    """9b.7 is the owner's: `SET_VIEW_LISTS` is "printed" until the owner says otherwise."""
    assert brief.SET_VIEW_LISTS == "printed" and lists in brief.LISTS
    monkeypatch.setattr(brief, "SET_VIEW_LISTS", lists)
    labs = _labs(_assemble(sfx, "set"))
    assert list(labs) == names
    if "AST (synthetic)" in labs:
        assert _cells(labs["AST (synthetic)"])[:2] == ("<25 S1", "w-above")


def test_the_labs_own_flag_stands_beside_the_verdict(sfx, words, monkeypatch):
    """9b.8, the owner (26 Dec 2026): on, so the cell reads like "word (lab: H)"."""
    assert brief.SET_VIEW_LAB_FLAG is True
    labs = _labs(_assemble(sfx, "set"))
    assert labs["ALT (synthetic)"]["flag"] == "w-in (lab: H)" and labs["LDL cholesterol"]["flag"] == "w-above (lab: H)"
    assert labs["CRP (synthetic)"]["flag"] == brief.COMPUTED_FLAG  # on the printed range: the printed view's flag
    assert labs["Glucose (synthetic)"]["flag"] == "can't judge (missing: birth month)"
    monkeypatch.setattr(brief, "SET_VIEW_LAB_FLAG", False)
    assert _labs(_assemble(sfx, "set"))["ALT (synthetic)"]["flag"] == "w-in"


def test_a_result_outside_the_set_range_alone_is_counted_in_one_line(sfx, words):
    """9b.7, the owner (26 Dec 2026): the printed view's rows, and a line for AST, inside the lab's range and above the set one."""
    line = "1 result is outside the set range but not the lab's; it is on Trends."
    b = _assemble(sfx, "set")
    assert "AST (synthetic)" not in _labs(b) and b["sections"]["labs"]["outside_set"] == line
    assert line.replace("'", "&#39;") in brief.render_html(b)
    printed = _assemble(sfx)
    assert printed["sections"]["labs"]["outside_set"] is None and "outside the set range" not in brief.render_html(printed)
    assert brief.outside_set_line(3) == "3 results are outside the set range but not the lab's; they are on Trends."
    assert brief.outside_set_line(0) is None


def test_a_cache_from_before_the_set_ranges_asks_for_a_rebuild(sfx, words):
    conn = sqlite3.connect(sfx.ctx.cache_db)
    conn.execute("DROP TABLE set_range_verdicts")
    conn.commit()
    conn.close()
    with pytest.raises(UserError, match="rebuild"):
        _assemble(sfx, "set")
    assert _labs(_assemble(sfx))  # the printed view never needed them


def test_a_page_is_shown_in_the_view_it_was_made_in(sfx, words):
    b = _assemble(sfx)
    assert brief.render_html(b, view="printed") == brief.render_html(b)
    with pytest.raises(ValueError):
        brief.render_html(b, view="set")


# ---- waiting for the owner's words ------------------------------------------------------------------------------


@pytest.mark.parametrize("given", [{}, {k: v for k, v in WORDS.items() if k != "not_outside"}, WORDS | {"below": "  "},
                                   WORDS | {"above": None}])
def test_the_set_view_waits_for_every_word(sfx, monkeypatch, run, given):
    monkeypatch.setattr(brief, "SET_FLAG_WORDS", dict(given))
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    assert not brief.set_view_ready()
    with pytest.raises(UserError, match="owner's words"):
        brief.check_view("set")
    with pytest.raises(UserError, match="owner's words"):
        _assemble(sfx, "set")
    with pytest.raises(UserError, match="owner's words"):
        brief.render(sfx.cfg, sfx.ctx.cache_db, "pa", TODAY, view="set")
    assert not (sfx.data_root / "exports" / "pa").exists()
    confirm_settings(sfx)
    code, out, err = run(sfx.ctx, "brief", "render", "pa", "--view", "set")
    assert code == 2 and "owner's words" in err and not out


def test_the_page_offers_the_set_view_only_with_the_words(sfx, monkeypatch):
    client = page(sfx)
    monkeypatch.setattr(brief, "SET_FLAG_WORDS", {})
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    for path in ("/briefs?profile=pa", "/briefs/pa/preview"):
        assert 'value="set"' not in client.get(path).text
    assert '<input type="hidden" name="view" value="printed">' in client.get("/briefs?profile=pa").text
    r = client.get("/briefs/pa/preview", params={"view": "set"})
    assert r.status_code == 422 and "owner&#39;s words" in r.text
    r = client.post("/briefs/pa/render", data={"view": "set"}, headers=POST)
    assert r.status_code == 422 and "owner&#39;s words" in r.text
    assert not (sfx.data_root / "exports" / "pa").exists()

    monkeypatch.setattr(brief, "SET_FLAG_WORDS", dict(WORDS))
    listing = client.get("/briefs?profile=pa").text
    assert '<input type="radio" name="view" value="printed" checked>' in listing
    assert '<input type="radio" name="view" value="set">' in listing
    assert '<input type="hidden" name="view"' not in listing


# ---- the page and the PDF ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("view", ["printed", "set"])
def test_the_preview_and_its_save_form_carry_the_view(sfx, words, view):
    client = page(sfx)
    r = client.get("/briefs/pa/preview", params={"view": view, "picked": "1", "show": list(brief.SECTIONS)})
    assert r.status_code == 200
    other = "printed" if view == "set" else "set"
    assert f'<input type="radio" name="view" value="{view}" checked>' in r.text
    assert f'<input type="radio" name="view" value="{other}">' in r.text
    assert f'<input type="hidden" name="view" value="{view}">' in r.text  # Save as PDF keeps it
    assert (SET_LINE.replace("'", "&#39;") if view == "set" else PRINTED_LINE) in r.text
    assert "set ranges here may be out of date" not in r.text


def test_a_bad_view_is_the_printed_one_and_never_echoed(sfx, words):
    r = page(sfx).get("/briefs/pa/preview", params={"view": "<b>odd</b>"})
    assert r.status_code == 200 and PRINTED_LINE in r.text and "odd" not in r.text


def test_save_as_pdf_renders_the_view_and_the_last_render_of_the_day_wins(sfx, words, monkeypatch):
    client = page(sfx)
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    folder = sfx.data_root / "exports" / "pa" / f"{date.today().isoformat()}-brief"
    for view, sources in (("set", [S1, S2]), ("printed", []), ("set", [S1, S2])):
        r = client.post("/briefs/pa/render", data={"view": view}, headers=POST)
        assert r.status_code == 303, r.text[:300]
        saved = json.loads((folder / brief.INPUT).read_text(encoding="utf-8"))
        assert (saved["range_view"], saved["range_sources"]) == (view, sources)
        assert "range_stale" not in saved
        html = (folder / brief.HTML).read_text(encoding="utf-8")
        assert (SET_LINE.replace("'", "&#39;") if view == "set" else PRINTED_LINE) in html
    assert {p.name for p in folder.iterdir()} == {"brief.pdf", "brief.html", "brief.json"}


def test_the_cli_renders_the_set_view(sfx, words, run, monkeypatch):
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    confirm_settings(sfx)
    code, out, err = run(sfx.ctx, "brief", "render", "pa", "--view", "set")
    assert code == 0, err
    folder = sfx.data_root / "exports" / "pa" / f"{date.today().isoformat()}-brief"
    assert json.loads((folder / brief.INPUT).read_text(encoding="utf-8"))["range_view"] == "set"


@pytest.mark.parametrize("argv", [
    ["questions", "pa", "--view", "set", "--question", "Is it worth a repeat?"],
    ["show", "pa", TODAY, "--view", "set"],
    ["show", "pa", TODAY, "--view", "printed"],
])
def test_the_cli_refuses_a_view_where_none_applies(sfx, words, run, argv):
    confirm_settings(sfx)
    code, out, err = run(sfx.ctx, "brief", *argv)
    assert code == 2 and "--view" in err and not out


def test_the_cli_refuses_an_unknown_view(sfx, run):
    confirm_settings(sfx)
    code, out, _ = run(sfx.ctx, "brief", "show", "pa", "--view", "bogus")
    assert code == 2 and not out


def test_the_set_view_shrinks_its_sources_with_the_rows(sfx, words, monkeypatch):
    """The sources line is part of the page `render` fits: a step that shows fewer rows names fewer sources."""
    sizes: list[str] = []
    monkeypatch.setattr(brief, "FITS", ((8, {}), (7, {"labs": 1})))
    monkeypatch.setattr(brief, "html_to_pdf", _pages_pdf([2, 1], sizes))
    path, n = brief.render(sfx.cfg, sfx.ctx.cache_db, "pa", TODAY, view="set")
    assert sizes == ["8", "7"] and n["brief_pages"] == 1
    saved = json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))
    assert saved["range_sources"] == [S1] and [r["name"] for r in saved["sections"]["labs"]["rows"]] == ["ALT (synthetic)"]
    # The agents' version keeps the full caps, so it can't tell which step the owner's verdicts needed.
    agents = saved[brief.FOR_AGENTS]["sections"]["labs"]["rows"]
    assert len(agents) > 1 and [r["name"] for r in agents] == list(_labs(_assemble(sfx, "set")))
    html = (path.parent / brief.HTML).read_text(encoding="utf-8")
    assert "S1 = Synthetic Body" in html and "S2" not in html


@NEEDS_EDGE
@pytest.mark.slow
def test_the_set_view_prints_to_one_page_with_edge(fx, words):
    """Long sources, every row on a set range or marked †, and the page still one page with every key whole."""
    write_demo_history(fx)
    _stuff(fx)
    long = {"body": "Synthetic Society of Laboratory Medicine and Clinical Chemistry Standards",
            "document": "Synthetic guidance on adult reference intervals for liver enzymes, second edition"}
    _write(fx, **long)
    _later_tables(fx, n=8)
    path, n = brief.render(fx.cfg, fx.ctx.cache_db, "pa", TODAY, view="set")
    assert n["brief_pages"] == 1
    with pymupdf.open(path) as doc:
        flat = "".join(doc[0].get_text().split())
    saved = json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))
    rows = saved["sections"]["labs"]["rows"]
    assert saved["range_sources"] and rows
    assert "".join(brief.ranges_line(saved).split()) in flat
    for r in rows:  # the Range and Flag cells print whole
        assert "".join(r["range"].split()) in flat and "".join(r["flag"].split()) in flat


# ---- staleness ----------------------------------------------------------------------------------------------------


@pytest.fixture
def stale(sfx):
    """A set-range decision the cache doesn't hold yet: ALT's range withdrawn, no rebuild."""
    sr.withdraw(sfx.data_root, "pa", "desktop", "rg-0000000a", ts=at(9))
    return sfx


def test_a_set_view_brief_is_refused_while_the_cache_is_behind(stale, words, run, monkeypatch):
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    for call in (lambda: brief.current(stale.data_root, stale.ctx.cache_db, "pa", TODAY, view="set"),
                 lambda: brief.render(stale.cfg, stale.ctx.cache_db, "pa", TODAY, view="set")):
        with pytest.raises(UserError, match="set-range decision"):
            call()
    confirm_settings(stale)
    code, out, err = run(stale.ctx, "brief", "render", "pa", "--view", "set")
    assert code == 2 and "set-range decision" in err and not out
    assert not (stale.data_root / "exports" / "pa").exists()


def test_the_preview_shows_a_banner_where_the_pdf_is_refused(stale, words, monkeypatch):
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    client = page(stale)
    r = client.get("/briefs/pa/preview", params={"view": "set"})
    assert r.status_code == 200 and "set ranges here may be out of date" in r.text
    assert '<input type="hidden" name="view" value="set">' in r.text
    r = client.post("/briefs/pa/render", data={"view": "set"}, headers=POST)
    assert r.status_code == 422 and "set-range decision" in r.text
    # The printed brief shows nothing a set-range decision changes, so it waits for none.
    r = client.get("/briefs/pa/preview")
    assert r.status_code == 200 and "set ranges here may be out of date" not in r.text
    assert client.post("/briefs/pa/render", data={"view": "printed"}, headers=POST).status_code == 303


def test_any_other_late_entry_still_refuses_both_views(sfx, words):
    issues_event = {"issue_id": "is-00aa11bb", "issue": "Sore zindle", "onset": "2026"}
    put(sfx, issues.REPORTED, "2026-12-02T09:00:00Z", "pa", **issues_event)
    for view in ("printed", "set"):
        with pytest.raises(UserError, match="latest entries"):
            brief.current(sfx.data_root, sfx.ctx.cache_db, "pa", TODAY, view=view, stale_ok=True)


def test_a_birth_date_changed_since_refuses_the_set_view(sfx, words):
    toml = sfx.data_root / "private" / "profiles.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("birth_year = 1979", "birth_year = 1979\nbirth_date = 1979-02-03"),
                    encoding="utf-8")
    with pytest.raises(UserError, match="a birth date or sex changed since"):
        brief.current(sfx.data_root, sfx.ctx.cache_db, "pa", TODAY, view="set")
    assert brief.current(sfx.data_root, sfx.ctx.cache_db, "pa", TODAY)["range_view"] == "printed"


# ---- the owner's words (21 Dec 2026) --------------------------------------------------------------------------------


def test_the_owners_words_are_in_so_the_set_view_is_offered(sfx):
    assert brief.SET_FLAG_WORDS == {"within": "within set range", "above": "above set range", "below": "below set range",
                                    "not_outside": "can't tell from this result"}
    assert brief.set_view_ready()
    client = page(sfx)
    for path in ("/briefs?profile=pa", "/briefs/pa/preview"):
        assert '<input type="radio" name="view" value="set">' in client.get(path).text
    html = client.get("/briefs/pa/preview", params={"view": "set"}).text
    assert '<td>within set range (lab: H)</td>' in html and '<td>above set range (lab: H)</td>' in html


# ---- agents ---------------------------------------------------------------------------------------------------------


def _shown(fx, run, *argv) -> dict:
    code, out, err = run(fx.ctx, "brief", "show", "pa", *argv)
    assert code == 0, err
    _no_leak(fx, out + err)
    return json.loads(out)


AGENTS_S1 = {"key": "S1", "body": "Synthetic Body", "document": None, "year": 2024, "changed": None}
AGENTS_S2 = {"key": "S2", "body": "Synthetic Heart Body", "document": None, "year": 2023, "changed": True}


def test_brief_show_gives_the_set_view_with_the_agents_verdicts(sfx, words, run, monkeypatch):
    """What `set_ranges.for_agents` gives: the same verdicts here, with no range's id, document or day of acceptance."""
    confirm_settings(sfx)
    b = _shown(sfx, run, "--view", "set")
    assert b["range_view"] == "set" and b["range_sources"] == [AGENTS_S1, AGENTS_S2]
    owners = _labs(_assemble(sfx, "set"))
    assert {n: _cells(r) for n, r in _labs(b).items()} == {n: _cells(r) for n, r in owners.items()}
    text = json.dumps(b)
    assert "rg-0000000" not in text and CHANGED_ON not in text and "Synthetic guidance" not in text
    for argv in ((), ("--view", "printed")):  # the printed view, with no verdict in it
        shown = _shown(sfx, run, *argv)
        assert shown["range_view"] == "printed" and shown["range_sources"] == []
        assert all(r["verdict"] is None and r["range_kind"] == "printed" for r in shown["sections"]["labs"]["rows"])


def test_brief_show_waits_for_the_words_too(sfx, run, monkeypatch):
    monkeypatch.setattr(brief, "SET_FLAG_WORDS", {})
    confirm_settings(sfx)
    code, out, err = run(sfx.ctx, "brief", "show", "pa", "--view", "set")
    assert code == 2 and "owner's words" in err and not out


def test_a_saved_set_view_brief_shows_agents_their_version_only(fx, words, run, monkeypatch):
    write_demo_history(fx)
    _write(fx, body=f"{OWNER} Clinic", document=f"Guide {MRN}")
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    confirm_settings(fx)
    path, _ = brief.render(fx.cfg, fx.ctx.cache_db, "pa", TODAY, view="set")
    b = _shown(fx, run, TODAY)
    assert b["range_view"] == "set" and brief.FOR_AGENTS not in b
    assert all(s["document"] is None for s in b["range_sources"]) and OWNER not in json.dumps(b)

    saved = path.parent / brief.INPUT
    data = json.loads(saved.read_text(encoding="utf-8"))
    assert data["range_sources"][0]["document"] == f"Guide {MRN}"  # the owner's own, whole
    saved.write_text(json.dumps({k: v for k, v in data.items() if k != brief.FOR_AGENTS}), encoding="utf-8")
    code, out, err = run(fx.ctx, "brief", "show", "pa", TODAY)
    assert code == 2 and "without a version for agents" in err and not out
    _no_leak(fx, err)

    brief.render(fx.cfg, fx.ctx.cache_db, "pa", TODAY)  # the last render of the day wins: printed again
    b = _shown(fx, run, TODAY)
    assert b["range_view"] == "printed" and OWNER not in json.dumps(b) and "Guide" not in json.dumps(b)


def test_the_two_headings_say_what_their_sections_hold():
    assert brief.TITLES["allergies"] == "Allergies, and conditions ruled out by a test"
    assert brief.TITLES["possibilities"] == "Possible causes to discuss"
