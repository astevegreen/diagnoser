"""The normal results the brief prints too (owner, 25 Dec 2026): the partners of an abnormal result, and a B12 or an A1c near a limit."""

import json
import re
import sqlite3
from html import unescape

import pytest
from test_brief import _fake_pdf, _verified
from test_brief_allergies import DAY, afx, page  # noqa: F401

from diagnoser import brief, brief_agent, lab_marks, lab_partners, set_ranges
from diagnoser.rebuild import run_rebuild

# One code for each test, on an invented value and range that is normal, low or high at will.
CODE = {key: t.codes[0] for key, t in lab_partners.TESTS.items()}
LIPIDS = ("cholesterol", "hdl", "ldl", "triglycerides", "vldl", "non_hdl", "cholesterol_hdl", "ldl_hdl")
# As the owner approved it: (abnormal test, the way it must be abnormal, its partners).
APPROVED = [
    ("tsh", None, {"free_t4"}),
    ("ferritin", None, {"hemoglobin", "mcv", "tsat"}),
    ("hemoglobin", None, {"ferritin", "mcv", "tsat"}),
    ("b12", "low", {"mma", "hemoglobin", "mcv"}),
    ("calcium", None, {"albumin", "pth"}),
    ("calcium", "low", {"albumin", "pth", "magnesium"}),
    ("potassium", "low", {"magnesium"}),
    ("creatinine", None, {"acr"}),
    ("egfr", None, {"acr"}),
    ("a1c", None, {"fasting_glucose"}),
    ("fasting_glucose", None, {"a1c"}),
    ("alt", None, {"alp", "bilirubin", "albumin"}),
    ("ast", None, {"alp", "bilirubin", "albumin"}),
    ("alp", "high", {"ggt"}),
    *((t, None, set(LIPIDS) - {t}) for t in LIPIDS),
]


def _r(key, value=50, flag=None, day="2026-05-01", **more) -> dict:
    """A result with the printed range 40-60. `key` names a test of `CODE`, or is a code."""
    code = CODE.get(key, key)
    return {"page": 1, "collected_at": day, "analyte_raw": f"T {key}", "loinc": code, "value_raw": str(value), "value_num": float(value),
            "unit_raw": "zu/L", "ref_low": 40, "ref_high": 60, **({"flag": flag} if flag else {}), **more}


def _brief(fx, *rows, **kw) -> dict:
    _verified(fx, "e0000000000000a1", lab_results=list(rows))
    run_rebuild(fx.ctx, fx.cfg)
    return brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY, **kw)


def _shown(fx, *rows, **kw) -> dict[str, str | None]:
    """{the printed name: why it prints, None for an abnormal one}, of the invented tests alone."""
    return {r["name"][2:]: r["shown"] for r in _brief(fx, *rows, **kw)["sections"]["labs"]["rows"] if r["name"].startswith("T ")}


@pytest.mark.parametrize("way", ["low", "high"])
@pytest.mark.parametrize("by", ["flag", "range"])
@pytest.mark.parametrize("test", sorted({t for t, _way, _partners in APPROVED}))
def test_an_abnormal_result_brings_the_approved_partners_and_no_others(afx, test, way, by):  # noqa: F811
    abnormal = _r(test, 50, way[0].upper()) if by == "flag" else _r(test, 10 if way == "low" else 90)
    if by == "flag":  # the lab's word alone
        abnormal = {k: v for k, v in abnormal.items() if k not in ("ref_low", "ref_high")}
    want = set().union(*(p for t, w, p in APPROVED if t == test and w in (None, way)))
    shown = _shown(afx, abnormal, *(_r(t) for t in CODE if t != test), limits={"lab_extras": 99})
    label = lab_partners.TESTS[test].label
    assert shown == {test: None} | {p: f"shown with {label}" for p in want}


def test_the_rules_are_the_approved_ones():
    assert {t for t, _way, _p in lab_partners.RULES} == {t for t, _way, _p in APPROVED}
    assert lab_partners.NEAR == {"b12": (200, 350, {"pg/ml", "ng/l"}), "a1c": (5.7, 6.4, {"%", "%oftotalhgb", "%oftotalhb"})}
    codes = [c for t in lab_partners.TESTS.values() for c in t.codes]
    assert len(codes) == len(set(codes))


def test_a_normal_result_brings_none_and_a_flag_without_a_side_no_one_sided_partner(afx):  # noqa: F811
    assert _shown(afx, *(_r(t) for t in CODE)) == {}
    no_side = {k: v for k, v in _r("potassium", 50, "Abnormal").items() if k not in ("ref_low", "ref_high")}
    assert _shown(afx, no_side, _r("magnesium")) == {"potassium": None}
    assert _shown(afx, _r("potassium", 10, "Abnormal"), _r("magnesium")) == {"potassium": None, "magnesium": "shown with potassium"}


@pytest.mark.parametrize("flag", ["LLL", "\u2193", "Out of range low", "Below reference", "\uff2c", "Critical low"])
def test_the_brief_reads_a_marks_direction_from_the_same_list_as_home(afx, flag):  # noqa: F811
    low = {k: v for k, v in _r("potassium", 50, flag).items() if k not in ("ref_low", "ref_high")}
    assert lab_marks.way(flag) == "low"
    assert _shown(afx, low, _r("magnesium")) == {"potassium": None, "magnesium": "shown with potassium"}


@pytest.mark.parametrize(("test", "partner", "alike"), [
    ("creatinine", "acr", {"loinc": "9318-7", "specimen": "Serum"}),
    ("tsh", "free_t4", {"loinc": "3026-2"}),  # total T4
    ("alt", "albumin", {"loinc": "1754-1"}),  # urine albumin
    ("alt", "albumin", {"specimen": "Urine"}),
    ("b12", "mma", {"loinc": "2630-2"}),  # urine methylmalonic acid
    ("a1c", "fasting_glucose", {"loinc": "2345-7"}),  # a glucose with no word of a fast
    ("a1c", "fasting_glucose", {"loinc": "2345-7", "fasting": False}),
    ("a1c", "fasting_glucose", {"fasting": False}),
    ("a1c", "fasting_glucose", {"loinc": "5792-7"}),  # urine glucose
    ("potassium", "magnesium", {"loinc": None}),  # the name alone, unconfirmed
])
def test_a_test_that_only_looks_like_the_partner_is_no_partner(afx, test, partner, alike):  # noqa: F811
    low = _r(test, 10)
    assert partner in _shown(afx, low, _r(partner))
    row = {k: v for k, v in (_r(partner, analyte_raw="Magnesium") if "loinc" in alike and alike["loinc"] is None else _r(partner) | alike).items() if v is not None}
    if alike.get("loinc", "") is None:
        row.pop("loinc")
        row["analyte_raw"] = f"T {partner} unmapped"
    assert _shown(afx, low, row) == {test: None}


@pytest.mark.parametrize(("code", "more"), [("2161-8", {}), ("1995-0", {}), ("5792-7", {}), ("2345-7", {}), (CODE["creatinine"], {"specimen": "Urine"})])
def test_an_abnormal_look_alike_brings_no_partners(afx, code, more):  # noqa: F811
    """Urine creatinine, ionized calcium, urine glucose, a glucose not marked as fasting, and a serum code on a urine sample."""
    assert list(_shown(afx, _r(code, 10, **more), *(_r(t) for t in ("acr", "albumin", "pth", "magnesium", "a1c")))) == [code]


def test_a_glucose_marked_as_fasting_counts_both_ways(afx):  # noqa: F811
    assert _shown(afx, _r("2345-7", 90, fasting=True), _r("a1c")) == {"2345-7": None, "a1c": "shown with fasting glucose"}
    assert _shown(afx, _r("a1c", 90), _r("2345-7", fasting=True)) == {"a1c": None, "2345-7": "shown with A1c"}


@pytest.mark.parametrize(("test", "value", "unit", "near"), [
    ("b12", 199, "pg/mL", False), ("b12", 200, "pg/mL", True), ("b12", 275, "ng/L", True), ("b12", 350, "pg/mL", True), ("b12", 351, "pg/mL", False),
    ("b12", 199.9, "pg/mL", False), ("b12", 350.1, "ng/L", False), ("b12", 275, "pmol/L", False), ("b12", 275, None, False),
    ("a1c", 5.6, "%", False), ("a1c", 5.7, "%", True), ("a1c", 6.0, "% of total Hgb", True), ("a1c", 6.4, "%", True), ("a1c", 6.5, "%", False),
    ("a1c", 6.0, "mmol/mol", False), ("a1c", 6.0, None, False), ("59261-8", 6.0, "%", False),
])
def test_a_value_near_a_limit_prints_on_its_own_with_both_ends_in(afx, test, value, unit, near):  # noqa: F811
    row = {k: v for k, v in _r(test, value, "N").items() if k not in ("ref_low", "ref_high")} | {"unit_raw": unit}
    row = {k: v for k, v in row.items() if v is not None}
    b = _brief(afx, row)
    (got,) = [r for r in b["sections"]["labs"]["rows"] if r["name"].startswith("T ")] or [None]
    assert bool(got) == near
    if near:
        assert (got["shown"], got["value"], got["unit"], got["flag"]) == ("near a limit", str(value), unit, "")
        assert f"<td>{unit}</td>" in brief.render_html(b) and "near a limit</td>" in brief.render_html(b)


def test_near_a_limit_goes_by_the_newest_result_and_never_by_a_less_than(afx):  # noqa: F811
    old, new = _r("b12", 210, day="2026-01-01", unit_raw="pg/mL", ref_low=1, ref_high=999), _r("b12", 700, unit_raw="pg/mL", ref_low=1, ref_high=999)
    assert _shown(afx, old, new) == {}
    assert _shown(afx, _r("b12", 210, unit_raw="pg/mL", ref_low=1, ref_high=999, comparator="<", value_raw="<210")) == {}
    # Abnormal already, so it is there once, and both reasons share one row.
    assert _shown(afx, _r("b12", 210, "L", unit_raw="pg/mL")) == {"b12": None}
    both = _shown(afx, _r("fasting_glucose", 90), _r("a1c", 5.9, unit_raw="%", ref_low=1, ref_high=9))
    assert both == {"fasting_glucose": None, "a1c": "shown with fasting glucose; near a limit"}


def test_the_partner_is_the_same_days_else_the_newest_with_its_own_date(afx):  # noqa: F811
    def partner(*days):
        rows = _brief(afx, _r("tsh", 90, day="2026-05-01"), *(_r("free_t4", 50 + n, day=d) for n, d in enumerate(days)))["sections"]["labs"]["rows"]
        (r,) = [r for r in rows if r["name"] == "T free_t4"]
        return r["day"], r["value"]

    assert partner("2025-01-01", "2026-05-01", "2026-06-01") == ("2026-05-01", "51")
    assert partner("2019-01-01", "2024-02-02") == ("2024-02-02", "51")  # years older, and says so
    assert partner("2026-04-30", "2026-06-01") == ("2026-06-01", "51")


def test_a_partner_brings_none_of_its_own_and_prints_once(afx):  # noqa: F811
    # albumin is ALT's, AST's and calcium's; hemoglobin comes with ferritin but doesn't bring it back
    rows = [_r("alt", 90), _r("ast", 90), _r("albumin"), _r("ferritin", 10), _r("hemoglobin"), _r("a1c")]
    assert _shown(afx, *rows) == {"alt": None, "albumin": "shown with ALT, AST", "ast": None, "ferritin": None, "hemoglobin": "shown with ferritin"}
    assert _shown(afx, _r("b12", 10), _r("hemoglobin"), _r("ferritin")) == {"b12": None, "hemoglobin": "shown with vitamin B12"}
    # An abnormal partner is on the list already.
    assert _shown(afx, _r("ferritin", 10), _r("hemoglobin", 10)) == {"ferritin": None, "hemoglobin": None}


def test_a_result_nobody_checked_is_neither_partner_nor_reason(afx):  # noqa: F811
    _verified(afx, "e0000000000000a2", lab_results=[_r("tsh", 90), _r("potassium", 50)])
    _verified(afx, "e0000000000000a3", lab_results=[_r("free_t4", day="2026-06-01"), _r("potassium", 10, day="2026-06-01"), _r("magnesium")])
    run_rebuild(afx.ctx, afx.cfg)
    with sqlite3.connect(afx.ctx.cache_db) as conn:
        conn.execute("UPDATE lab_results SET trust = 'auto_read' WHERE doc_id = 'e0000000000000a3'")
    conn.close()
    labs = brief.current(afx.data_root, afx.ctx.cache_db, "pa", DAY)["sections"]["labs"]
    assert [r["name"] for r in labs["rows"] if r["name"].startswith("T ")] == ["T tsh"]
    assert [r["name"] for r in labs["needs_confirmation"]] == ["T potassium"]


def test_a_partner_with_a_mark_nobody_can_judge_is_named_only_where_the_table_leaves_it_out(afx):  # noqa: F811
    rows = [_r("tsh", 90), _r("free_t4") | {"flag": "See note"}]
    shown, cut = (_brief(afx, *rows, limits=limits)["sections"]["labs"] for limits in ({}, {"lab_extras": 0}))
    assert [r["name"] for r in shown["rows"]][-1] == "T free_t4" and "T free_t4" not in (shown["unjudged"] or "")
    assert cut["extras_more"] == 1 and 'T free_t4' in cut["unjudged"] and 'marked "See note"' in cut["unjudged"]


# ---- a full brief ----------------------------------------------------------------------------------------------------


def _full():
    return [_r("cholesterol", 90), *(_r(t) for t in LIPIDS[1:]), _r("tsh", 90), _r("free_t4"), _r("b12", 300, unit_raw="pg/mL", ref_low=1, ref_high=999),
            *({**_r("tsh", 90), "loinc": None, "analyte_raw": f"T aaa {n}"} for n in range(9))]


def test_the_normal_ones_give_way_first_and_are_counted(afx):  # noqa: F811
    rows = [{k: v for k, v in r.items() if v is not None} for r in _full()]
    seen = []
    for _size, limits in brief.FITS:
        b = _brief(afx, *rows, limits=limits)
        labs = b["sections"]["labs"]
        abnormal, extra = [r["name"] for r in labs["rows"] if not r["shown"]], [r["name"] for r in labs["rows"] if r["shown"]]
        cap = {**brief.LIMITS, **limits}
        assert len(abnormal) == cap["labs"] and abnormal == sorted(abnormal, key=str.casefold) and len(extra) <= cap["lab_extras"]
        assert labs["more"] + len(abnormal) == brief.counts(b)["labs"] - len(extra) - labs["extras_more"]
        assert len(extra) + labs["extras_more"] == 9  # seven of the panel, free T4 and B12
        html = brief.render_html(b)
        assert (f"+{labs['extras_more']} related or near-limit result(s) not shown" in html) == bool(labs["extras_more"])
        seen.append((cap["labs"], cap["lab_extras"]))
    # No abnormal result goes before the last normal one, and the brief that needs more pages anyway has them again.
    assert all(extras == 0 for labs, extras in seen if labs < brief.LIMITS["labs"]) and (brief.LIMITS["labs"], 0) in seen
    assert seen[-1] == (brief.LIMITS["labs"], brief.LIMITS["lab_extras"])


def test_partners_stand_after_their_result_and_the_abnormal_ones_keep_their_order(afx):  # noqa: F811
    b = _brief(afx, _r("tsh", 90), _r("free_t4"), _r("alt", 90), _r("alp"), _r("a1c", 5.9, unit_raw="%", ref_low=1, ref_high=9), limits={"lab_extras": 2})
    names = [r["name"] for r in b["sections"]["labs"]["rows"] if r["name"].startswith("T ")]
    assert names == ["T alt", "T alp", "T tsh", "T a1c"] and b["sections"]["labs"]["extras_more"] == 1  # a near one stays before a partner
    text = unescape(re.sub(r"<[^>]+>", " ", brief.render_html(b)))
    assert "shown with ALT" in text and "+1 related or near-limit result(s) not shown" in text


FLAGS = ["Above range", "H (critical)", "High Risk", "*", "\u2191", "Out of Range", "Borderline", "H"]


@pytest.mark.parametrize("view", ["printed", "set"])
def test_an_added_result_keeps_any_flag_that_isnt_plainly_normal(afx, view):  # noqa: F811
    def flag(said):
        t4 = {k: v for k, v in _r("free_t4", 50, said, day="2026-04-01").items() if k not in ("ref_low", "ref_high")}
        (r,) = [r for r in _brief(afx, _r("tsh", 90, day="2026-04-01"), t4, view=view)["sections"]["labs"]["rows"] if r["name"] == "T free_t4"]
        return r["flag"]

    assert [flag(f) for f in FLAGS] == FLAGS
    assert {flag(f) for f in (None, "N", "Normal", "NEGATIVE", "Within range", "(N)", "within  normal limits.")} == {""}


def test_an_added_results_flag_stands_beside_the_verdict_of_a_set_range(monkeypatch):
    monkeypatch.setattr(brief, "SET_VIEW_LAB_FLAG", True)
    row = {"set_status": "cant_judge", "set_missing": None, "flag": "High Risk"}
    assert brief._set_cells(row, {"shown": "shown with TSH"})["flag"].endswith("(lab: High Risk)")
    assert "(lab:" not in brief._set_cells(row | {"flag": "Normal"}, {"shown": "shown with TSH"})["flag"]
    assert brief._set_cells(row | {"flag": "H"}, {"shown": None})["flag"].endswith("(lab: H)")


def test_no_older_result_prints_beside_a_newer_one_of_its_test(afx):  # noqa: F811
    may, june = "2026-05-01", "2026-06-01"
    # The newer free T4 is abnormal, so it is on the brief already.
    rows = _brief(afx, _r("tsh", 90, day=may), _r("free_t4", 50, day=may), _r("free_t4", 95, day=june))["sections"]["labs"]["rows"]
    assert [(r["value"], r["shown"]) for r in rows if r["name"] == "T free_t4"] == [("95", None)]
    # The newer one comes with another result, or because it is near a limit.
    rows = _brief(afx, _r("alt", 90, day=may), _r("ast", 90, day=june), _r("albumin", 50, day=may), _r("albumin", 51, day=june))["sections"]["labs"]["rows"]
    assert [(r["value"], r["shown"]) for r in rows if r["name"] == "T albumin"] == [("51", "shown with ALT, AST")]
    wide = {"unit_raw": "%", "ref_low": 1, "ref_high": 99}
    rows = _brief(afx, _r("fasting_glucose", 90, day=may), _r("a1c", 5.0, day=may, **wide), _r("a1c", 5.9, day=june, **wide))["sections"]["labs"]["rows"]
    assert [(r["value"], r["shown"]) for r in rows if r["name"] == "T a1c"] == [("5.9", "shown with fasting glucose; near a limit")]


# ---- the set-range view and the agents' ------------------------------------------------------------------------------


def test_the_set_view_and_the_agents_copy_choose_the_same_ones(afx, monkeypatch):  # noqa: F811
    """By the lab's own flag and range in every view, and with a verdict only where the view has one."""
    rows = [_r("tsh", 90), _r("free_t4"), _r("magnesium"), _r("b12", 300, unit_raw="pg/mL", ref_low=1, ref_high=999)]
    want = _shown(afx, *rows)
    assert want == {"tsh": None, "free_t4": "shown with TSH", "b12": "near a limit"}
    assert _shown(afx, *rows, view="set") == _shown(afx, *rows, view="set", agents=True) == want
    asked = []
    real = set_ranges.for_agents
    monkeypatch.setattr(set_ranges, "for_agents", lambda *a: asked.append(1) or real(*a))
    b = brief.current(afx.data_root, afx.ctx.cache_db, "pa", DAY, view="set", agents=True)
    (t4,) = [r for r in b["sections"]["labs"]["rows"] if r["name"] == "T free_t4"]
    assert asked and t4["range"] == "40-60 †" and t4["flag"] == ""
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    for view in ("printed", "set"):
        brief.render(afx.cfg, afx.ctx.cache_db, "pa", DAY, view=view)
        saved = json.loads(brief_agent.show(afx.data_root, afx.ctx.cache_db, "pa", day=DAY))["sections"]["labs"]["rows"]
        assert {r["name"][2:]: r["shown"] for r in saved if r["name"].startswith("T ")} == want


def test_a_hidden_section_has_none(afx):  # noqa: F811
    b = _brief(afx, _r("tsh", 90), _r("free_t4"), hidden=("labs",), limits={"lab_extras": 0})
    assert b["sections"]["labs"]["rows"] == [] and b["sections"]["labs"]["extras_more"] == 0
