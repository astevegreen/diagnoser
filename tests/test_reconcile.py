"""The reconciliation queue: computed in rebuild, answered on the Medications page (PLAN §5.2, §6 M2a, §7)."""

import json
import re
import sqlite3

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import events, reconcile, regimen, rxnorm
from diagnoser.fixtures import OWNER, SSN
from diagnoser.rebuild import build
from diagnoser.serve.app import ServeState, create_app

PORT = 8776
ORIGIN = f"http://127.0.0.1:{PORT}"


def _doc(fx, doc_id, day, *mentions, profile="pa"):
    folder = fx.data_root / "verified" / profile
    folder.mkdir(parents=True, exist_ok=True)
    rec = {"doc_id": doc_id, "source_kind": "digital", "doc_type": "visit_note", "doc_date": day, "pages": 1,
           "med_mentions": [{"page": 1, **m} for m in mentions]}
    (folder / f"{doc_id}.json").write_text(json.dumps(rec), encoding="utf-8")


def _item(fx, item_id, name, kind="rx", start="2026-01-05", dose=20, unit="mg", profile="pa", stop=None, ingredients=None):
    def put(k, sec, **f):
        events.append(fx.data_root, profile, "desktop",
                      events.new(k, f"2026-01-01T09:{int(item_id[-2:], 16) % 60:02d}:0{sec}Z", item_id=item_id, **f))

    put(regimen.ADDED, 0, name=name, item_kind=kind, ingredients=ingredients or [name])
    if start:
        put(regimen.STARTED, 1, date=start, precision=_precision(start), dose_amount=dose, dose_unit=unit)
    if stop:
        put(regimen.STOPPED, 2, date=stop, precision=_precision(stop))


def _precision(day):
    return {10: "day", 7: "month", 4: "year"}[len(day)]


def _queue(fx):
    conn = sqlite3.connect(":memory:")
    counts = build(conn, fx.data_root)
    rows = conn.execute("SELECT kind, key, mention_id IS NOT NULL, status, resolution FROM reconciliation_items ORDER BY id").fetchall()
    return conn, counts, rows


def test_a_named_medication_without_a_log_entry_is_one_question(fx):
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Omeprazole 20 mg", "context": "med_list"})
    _doc(fx, "a000000000000002", "2026-03-01", {"name_raw": "omeprazole  20 MG", "context": "med_list"},
         {"name_raw": "Penicillin", "context": "allergy"})
    conn, counts, rows = _queue(fx)
    assert rows == [("unlogged_mention", "unlogged_mention:pa:omeprazole 20 mg", 1, "open", None)]
    (doc,) = conn.execute("SELECT m.doc_id FROM reconciliation_items r JOIN record_med_mentions m ON m.id = r.mention_id").fetchone()
    assert doc == "a000000000000002"  # the latest mention
    assert counts["reconcile_open"] == 1


def test_a_matching_record_settles_the_prescription(fx):
    _item(fx, "it-00000000000000a1", "Examplestatin")
    _item(fx, "it-00000000000000a2", "Fish oil", kind="supplement")
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Examplestatin 20 mg tablet", "dose_raw": "20 mg", "context": "med_list"})
    _, _, rows = _queue(fx)
    assert rows == []  # matched by name, same dose, inside the period; the supplement needs no record


def test_a_prescription_no_record_names_is_queued(fx):
    _item(fx, "it-00000000000000a1", "Examplestatin")
    _item(fx, "it-00000000000000a2", "Pain reliever", kind="otc")
    _, _, rows = _queue(fx)
    assert [r[:2] for r in rows] == [("rx_without_record", "rx_without_record:it-00000000000000a1")]


@pytest.mark.parametrize(
    "mention, kind",
    [
        ({"dose_raw": "40 mg", "context": "med_list"}, "dose_mismatch"),
        ({"dose_raw": "20 mcg", "context": "prescribed"}, "dose_mismatch"),
        ({"dose_raw": "20 mg", "context": "stopped"}, "date_conflict"),  # the log says it ran right through
    ],
)
def test_a_record_that_disagrees_on_the_same_date(fx, mention, kind):
    _item(fx, "it-00000000000000a1", "Examplestatin")
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Examplestatin", **mention})
    _, _, rows = _queue(fx)
    assert [r[:2] for r in rows] == [(kind, f"{kind}:a000000000000001:0:it-00000000000000a1")]


def test_a_record_dated_outside_every_period_conflicts(fx):
    _item(fx, "it-00000000000000a1", "Examplestatin", start="2026-01-05", stop="2026-03-01")
    _doc(fx, "a000000000000001", "2025-06-01", {"name_raw": "Examplestatin", "context": "med_list"})
    _doc(fx, "a000000000000002", "2026-02-01", {"name_raw": "Examplestatin", "dose_raw": "20mg", "context": "med_list"})
    _, _, rows = _queue(fx)
    assert [r[:2] for r in rows] == [("date_conflict", "date_conflict:a000000000000001:0:it-00000000000000a1")]


@pytest.mark.parametrize(
    "start, stop, day, context, kind",
    [
        ("2026", None, "2026-06-01", "stopped", "date_conflict"),  # may have been running: the paper and the list disagree, so ask
        ("2027", None, "2026-06-01", "stopped", None),  # not running yet on that day
        ("2025-01-05", "2026-03", "2026-03-20", "med_list", None),  # stopped some time in March: maybe still running
        ("2026-03", None, "2026-02-27", "med_list", "date_conflict"),  # before the earliest day "March" can mean
        ("2025", "2026", "2027-01-02", "med_list", "date_conflict"),  # after the latest day "2026" can mean
        ("2025", None, "2026-02-01", "stopped", "date_conflict"),  # certainly running by then
        ("2026-03-05", None, "2026-03-05", "stopped", None),  # an earlier course may have stopped the day this one started
        ("2026-03-05", None, "2026-03-06", "stopped", "date_conflict"),
    ],
)
def test_partial_precision_dates_conflict_only_when_certain(fx, start, stop, day, context, kind):
    _item(fx, "it-00000000000000a1", "Examplestatin", start=start, stop=stop)
    _doc(fx, "a000000000000001", day, {"name_raw": "Examplestatin", "context": context})
    _, _, rows = _queue(fx)
    assert [r[0] for r in rows] == ([kind] if kind else [])


def _dose_kinds(fx, printed, dose=20, unit="mg"):
    _item(fx, "it-00000000000000a1", "Examplestatin", dose=dose, unit=unit)
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Examplestatin", "dose_raw": printed, "context": "med_list"})
    return [r[0] for r in _queue(fx)[2]]


@pytest.mark.parametrize("printed", [
    "0.02 g", "20 milligrams", "20,0 mg", "20000 mcg", ".02 g", "1 tablet (20 mg)", "20 mg (1 tablet)", "10-20 mg", "10 – 20 mg", "20/12.5 mg",
    "one 20-mg tablet, 2 times daily", "20", "20, take 1 tablet daily", "Tab.20 mg", "approx.20 mg",
])
def test_the_same_dose_in_other_words_matches(fx, printed):
    assert _dose_kinds(fx, printed) == []


@pytest.mark.parametrize("printed", [".5 mg", "take .5 mg", "(.5 mg)", ".5-.75 mg"])
def test_a_leading_point_is_a_decimal(fx, printed):
    assert _dose_kinds(fx, printed, dose=5) == ["dose_mismatch"]


def test_a_leading_point_matches_its_own_amount(fx):
    assert _dose_kinds(fx, ".5 mg", dose=0.5) == []


@pytest.mark.parametrize("printed", [
    "1 tablet (40 mg)", "40 mg, 20 tablets", "40 mg #20", "40 mg x 20", "10 mg for 20 days", "40, 20 times", "10 mg (was 20 mg)",
    "10 mg daily, increase to 20 mg", "10 mg, max 20-30 mg", "approx.2 mg",  # a count, another day's dose or a limit isn't this dose
    "12.5/20 mg", "2 tablets (20 mg)", "20 (30 tablets)", "20 mg/5 mL",  # a combination's second strength, and unclear texts
])
def test_an_amount_that_isnt_the_dose_doesnt_match(fx, printed):
    assert _dose_kinds(fx, printed) == ["dose_mismatch"]


@pytest.mark.parametrize("printed", ["10 mg for 20 days", "10 mg, 20 tablets", "10 mg #20 tabs", "10 mg 20 min before food"])
def test_a_later_number_never_matches_a_log_entry_without_a_unit(fx, printed):
    assert _dose_kinds(fx, printed, unit=None) == ["dose_mismatch"]


@pytest.mark.parametrize("printed, dose, kinds", [
    ("1/2 tablet", 0.5, []), ("1 1/2 tablet", 1.5, []), ("3/4 tablet", 0.75, []),
    ("1-1/2 tablet", 1.5, []), ("1–1/2 tablet", 1.5, []), ("1 and 1/2 tablet", 1.5, []), ("1-1/2 tablet", 0.5, ["dose_mismatch"]), ("1 and 1/2 tablet", 0.5, ["dose_mismatch"]),
    ("1-1/2 tablet", 1, ["dose_mismatch"]),
    ("1/2 tablet", 2, ["dose_mismatch"]), ("1/2 tablet", 1, ["dose_mismatch"]), ("3/4 tablet", 4, ["dose_mismatch"]),
])
def test_a_fraction_of_a_tablet_is_one_amount(fx, printed, dose, kinds):
    assert _dose_kinds(fx, printed, dose=dose, unit="tablet") == kinds


@pytest.mark.parametrize("printed, dose, unit", [
    ("1-2 puffs", 1, "puff"), ("1-2 tablets", 1, "tablet"), ("1,000-2,000 units", 1000, "unit"), ("5-325 tablet", 5, "mg"), ("500-1000 mg", 0.5, "g"),
])
def test_a_range_matches_at_its_first_amount(fx, printed, dose, unit):
    assert _dose_kinds(fx, printed, dose=dose, unit=unit) == []


@pytest.mark.parametrize("dose, kinds", [(1000.5, []), (5, ["dose_mismatch"])])
def test_a_thousands_comma_and_a_decimal_are_one_amount(fx, dose, kinds):
    assert _dose_kinds(fx, "1,000.5 mg", dose=dose) == kinds


@pytest.mark.parametrize("dose, kinds", [(4, []), (1, ["dose_mismatch"]), (0.25, ["dose_mismatch"])])
def test_a_combination_strength_is_not_a_fraction(fx, dose, kinds):
    assert _dose_kinds(fx, "4/1 mg", dose=dose) == kinds


def test_a_percentage_is_an_amount_with_a_unit(fx):
    assert _dose_kinds(fx, "1% cream, 30 g", dose=1, unit="%") == []


def test_a_thousands_comma_is_not_a_decimal(fx):
    _item(fx, "it-00000000000000a1", "Examplemet", dose=1000)
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Examplemet", "dose_raw": "1,000 mg", "context": "med_list"})
    assert _queue(fx)[2] == []


def test_a_plain_drug_beats_a_combination_that_holds_it(fx):
    _item(fx, "it-0000000000000001", "Examplecet 300/30", dose=1, unit="tablet", ingredients=["codeine", "acetaminophen"])
    _item(fx, "it-00000000000000ff", "Codeine", dose=30)
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Codeine 30 mg", "dose_raw": "30 mg", "context": "med_list"},
         {"name_raw": "Examplecet 300/30", "context": "med_list"})
    assert _queue(fx)[2] == []


def test_a_shared_rxcui_matches_a_brand_name(fx):
    _item(fx, "it-00000000000000a1", "Examplestatin")
    rxnorm.store(fx.data_root, "Examplestatin", [{"rxcui": "990001", "name": "examplestatin"}])
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Brandex", "rxcui": "990001", "context": "med_list"})
    _, _, rows = _queue(fx)
    assert rows == []


PLAIN, COMBO = "it-00000000000000c3", "it-00000000000000d4"


def _switch(fx, printed, ingredients=("Examplezole", "Sampletide"), plain_doc=True):
    """A switch from a plain drug to a combination that holds it, the same day; a later record names the combination by
    its ingredients, and an earlier one (with `plain_doc`) the plain drug."""
    _item(fx, PLAIN, "Examplezole", dose=10, start="2026-01-05", stop="2026-06-01")
    _item(fx, COMBO, "Combobrand", dose=1, unit="tablet", start="2026-06-01", ingredients=list(ingredients))
    if plain_doc:
        _doc(fx, "a000000000000001", "2026-03-01", {"name_raw": "Examplezole 10 mg", "dose_raw": "10 mg", "context": "med_list"})
    _doc(fx, "a000000000000002", "2026-09-01",
         {"name_raw": "Examplezole-Sampletide 10-12.5 mg tablet", "dose_raw": printed, "context": "med_list"})
    return _queue(fx)


def test_a_combination_named_by_its_ingredients_is_the_combination(fx):
    """Not the plain drug it holds: no date conflict on the stopped plain drug, no record missing for the combination."""
    assert _switch(fx, "1 tablet")[2] == []


def test_a_combination_named_by_its_ingredients_is_compared_on_its_dose(fx):
    assert _switch(fx, "2 tablets")[2] == [("dose_mismatch", f"dose_mismatch:a000000000000002:0:{COMBO}", 1, "open", None)]


def test_a_plain_drug_is_not_a_combination_it_is_in(fx):
    _item(fx, COMBO, "Combobrand", dose=1, unit="tablet", ingredients=["Examplezole", "Sampletide"])
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Combobrand", "dose_raw": "1 tablet", "context": "med_list"},
         {"name_raw": "Examplezole 10 mg", "dose_raw": "10 mg", "context": "med_list"})
    assert _queue(fx)[2] == [("unlogged_mention", "unlogged_mention:pa:examplezole 10 mg", 1, "open", None)]


@pytest.mark.parametrize("dose, unit", [(None, None), (2, "tablet")])
def test_one_ingredient_of_a_multi_ingredient_item_is_its_own_question(fx, dose, unit):
    _item(fx, "it-00000000000000e5", "Multiexample", kind="supplement", dose=dose, unit=unit, ingredients=["Alphamin", "Zincex"])
    _doc(fx, "a000000000000001", "2026-09-01", {"name_raw": "Zincex 50 mg", "dose_raw": "50 mg", "context": "started"})
    assert _queue(fx)[2] == [("unlogged_mention", "unlogged_mention:pa:zincex 50 mg", 1, "open", None)]


@pytest.mark.parametrize("name, rxcui, kinds", [
    ("Alphamin-Zincex", None, []), ("Multiexample", None, []), ("Brandmin with Zincex", "990001", []),
    ("Brandmin", "990001", ["unlogged_mention"]),
])
def test_a_multi_ingredient_item_matches_by_its_name_or_every_ingredient(fx, name, rxcui, kinds):
    _item(fx, "it-00000000000000e5", "Multiexample", kind="supplement", dose=None, unit=None, ingredients=["Alphamin", "Zincex"])
    rxnorm.store(fx.data_root, "Alphamin", [{"rxcui": "990001", "name": "alphamin"}])
    _doc(fx, "a000000000000001", "2026-09-01", {"name_raw": name, "context": "med_list", **({"rxcui": rxcui} if rxcui else {})})
    assert [r[0] for r in _queue(fx)[2]] == kinds


def test_an_answer_on_a_row_the_old_matching_made_resolves_nothing(fx):
    """Answers keyed to the rows the old matching made (a date conflict on the plain drug, no record for the combination)
    stay in the events but resolve nothing: the open row the new matching makes stays open."""
    conn, _, rows = _switch(fx, "1 tablet", plain_doc=False)
    assert rows == [("rx_without_record", f"rx_without_record:{PLAIN}", 0, "open", None)]
    row_key = reconcile.rowkey.by_position(conn, "med_mentions")["a000000000000002", 0]
    reconcile.answer(fx.data_root, "pa", "desktop", f"date_conflict:a000000000000002:0:{PLAIN}", "dismiss", reason="switched",
                     ts="2026-11-30T10:00:00Z", row_key=row_key)
    reconcile.answer(fx.data_root, "pa", "desktop", f"rx_without_record:{COMBO}", "dismiss", reason="on the letter",
                     ts="2026-11-30T10:00:01Z")
    _, counts, after = _queue(fx)
    assert after == rows
    assert (counts["reconcile_open"], counts["reconcile_resolved"]) == (1, 0)


def test_an_ingredient_typed_with_its_salt_still_matches(fx):
    assert _switch(fx, "1 tablet", ingredients=("Examplezole potassium", "Sampletide"))[2] == []


@pytest.mark.parametrize("name", ["Examplezole 10 mg", "Examplezole potassium 10 mg", "Sampletide 12.5 mg"])
def test_one_salted_ingredient_alone_doesnt_match_the_combination(fx, name):
    _item(fx, COMBO, "Combobrand", dose=1, unit="tablet", ingredients=["Examplezole potassium", "Sampletide"])
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Combobrand", "dose_raw": "1 tablet", "context": "med_list"},
         {"name_raw": name, "context": "med_list"})
    assert [r[0] for r in _queue(fx)[2]] == ["unlogged_mention"]


def test_answers_resolve_rows_and_a_link_makes_an_alias(fx):
    _item(fx, "it-00000000000000a1", "Examplestatin")
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Brandex 40 mg", "dose_raw": "40 mg", "context": "med_list"},
         {"name_raw": "Omeprazole", "context": "med_list"})
    reconcile.answer(fx.data_root, "pa", "desktop", "unlogged_mention:pa:brandex 40 mg", "link", item_id="it-00000000000000a1",
                     ts="2026-11-30T10:00:00Z")
    reconcile.answer(fx.data_root, "pa", "desktop", "unlogged_mention:pa:omeprazole", "dismiss", reason="a one-off course",
                     ts="2026-11-30T10:00:01Z")
    _, counts, rows = _queue(fx)
    assert ("unlogged_mention", "unlogged_mention:pa:omeprazole", 1, "resolved", "dismiss: a one-off course") in rows
    assert [r[0] for r in rows if r[3] == "open"] == ["dose_mismatch"]  # linked: now checked against the item's dose
    assert (counts["reconcile_open"], counts["reconcile_resolved"]) == (1, 1)


@pytest.mark.parametrize("last", ["desktop", "laptop"])
def test_the_latest_decision_wins_whichever_machine_made_it(fx, last):
    """Files load by name, desktop first; the time decides."""
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Omeprazole", "context": "med_list"})
    for machine in ("desktop", "laptop"):
        late = machine == last
        reconcile.answer(fx.data_root, "pa", machine, "unlogged_mention:pa:omeprazole", "dismiss", reason="late" if late else "early",
                         ts=f"2026-11-30T1{int(late)}:00:00Z")
    assert _queue(fx)[2] == [("unlogged_mention", "unlogged_mention:pa:omeprazole", 1, "resolved", "dismiss: late")]


@pytest.mark.parametrize("keyed", [True, False])
def test_an_answer_under_another_profile_changes_nothing(fx, keyed):
    _item(fx, "it-00000000000000a1", "Examplestatin")
    _item(fx, "it-00000000000000a2", "Otherstatin")
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Omeprazole", "context": "med_list"}, {"name_raw": "Brandex", "context": "med_list"},
         {"name_raw": "Examplestatin", "dose_raw": "40 mg", "context": "med_list"})
    conn, _, rows = _queue(fx)
    assert len(rows) == 4 and {r[3] for r in rows} == {"open"}
    keys = reconcile.rowkey.by_position(conn, "med_mentions")
    for _kind, key, *_ in rows:
        link = {"item_id": "it-00000000000000a1"} if key.endswith("brandex") else {}
        row_key = keys["a000000000000001", 2] if key.startswith("dose_mismatch") else None
        ev = events.new(reconcile.ANSWERED, "2026-11-30T10:00:00Z", key=key, action="link" if link else "dismiss", **link,
                        **({"row_key": row_key} if row_key and keyed else {}))
        events.append(fx.data_root, "pb", "desktop", ev)
    assert _queue(fx)[2] == rows


def test_proposed_rows_keep_their_id_and_get_a_key(fx):
    conn = sqlite3.connect(":memory:")
    build(conn, fx.data_root)
    conn.execute("DELETE FROM reconciliation_items")
    conn.execute("INSERT INTO reconciliation_items (id, profile_id, kind, proposal, status) VALUES (7, 1, 'proposed', ?, 'open')",
                 (json.dumps({"proposal_id": "pr-00ff", "name": "X"}),))
    reconcile.apply(conn)
    assert conn.execute("SELECT id, key, status FROM reconciliation_items WHERE kind = 'proposed'").fetchall() == [(7, "proposed:pr-00ff", "open")]


def test_rebuild_is_deterministic_with_a_queue(fx):
    _item(fx, "it-00000000000000a1", "Examplestatin")
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Omeprazole", "context": "med_list"}, {"name_raw": "Examplestatin", "dose_raw": "40 mg", "context": "med_list"})
    first = _queue(fx)[2]
    assert first == _queue(fx)[2] and len(first) == 2


# ---- the page --------------------------------------------------------------------------


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _post(c, data):
    return c.post("/medications/pa", data=data, headers={"Origin": ORIGIN})


@pytest.fixture
def pfx(fx, run):
    _item(fx, "it-00000000000000a1", "Examplestatin")
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Omeprazole 20 mg", "context": "med_list"},
         {"name_raw": "Examplestatin", "dose_raw": "40 mg", "context": "med_list"})
    confirm_settings(fx)
    assert run(fx.ctx, "rebuild")[0] == 0
    return fx


def test_the_page_lists_the_open_questions(pfx):
    page = _client(pfx).get("/medications").text
    assert 'id="reconcile"' in page and "lists Omeprazole, 20 mg. It isn’t on your list." in page and "says Examplestatin is 40 mg. Your list says 20 mg." in page
    scripts = re.findall(r"<script\b[^>]*>.*?</script>", page, re.I | re.S)
    assert len(scripts) == 1 and 'src="/static/enhance.js"' in scripts[0] and 'integrity="sha256-' in scripts[0]
    assert 'value="reconcile_link"' in page and 'value="reconcile_add"' in page


def _dose_row(fx):
    """The dose question's key and row key, as its form sends them."""
    (row,) = [r for r in reconcile.open_rows(fx.ctx.cache_db, fx.data_root, "pa") if r["kind"] == "dose_mismatch"]
    return {"key": row["key"], "row_key": row["row_key"]}


def test_keeping_the_list_needs_no_reason_then_leaves_the_page(pfx):
    c = _client(pfx)
    key = "dose_mismatch:a000000000000001:1:it-00000000000000a1"
    form = {"action": "reconcile_dismiss"} | _dose_row(pfx)
    before = events.read(pfx.data_root, regimen.EVENT_KINDS)
    r = _post(c, form)
    assert r.status_code == 303 and "msg=rec_dismissed" in r.headers["location"]
    assert "is 40 mg" not in c.get("/medications").text
    assert events.read(pfx.data_root, regimen.EVENT_KINDS) == before
    (ev,) = [e for _, e in events.read(pfx.data_root, (reconcile.ANSWERED,), "pa")]
    assert (ev["key"], ev["action"], ev.get("reason")) == (key, "dismiss", None)


def test_add_from_a_mention_writes_the_item_and_the_answer(pfx):
    r = _post(_client(pfx), {"action": "reconcile_add", "key": "unlogged_mention:pa:omeprazole 20 mg", "name": "Omeprazole",
                             "item_kind": "otc", "date": "2026-01"})
    assert r.status_code == 303 and "msg=rec_added" in r.headers["location"]
    log = regimen.replay(events.read(pfx.data_root, regimen.EVENT_KINDS, "pa"))
    new = next(k for k, v in log.items.items() if v["name_entered"] == "Omeprazole")
    assert (log.open[new]["start_date"], log.open[new]["source"]) == ("2026-01", "reconciled")
    (ev,) = [e for _, e in events.read(pfx.data_root, (reconcile.ANSWERED,), "pa")]
    assert (ev["action"], ev["item_id"]) == ("add", new)


@pytest.mark.parametrize("data", [
    {"action": "reconcile_add", "key": "unlogged_mention:pa:omeprazole 20 mg", "name": f"Omeprazole for {OWNER}", "item_kind": "otc"},
    {"action": "reconcile_add", "key": "unlogged_mention:pa:omeprazole 20 mg", "name": "Omeprazole", "item_kind": "otc",
     "ingredients": f"Omeprazole, {SSN}"},
    {"action": "reconcile_add", "key": "unlogged_mention:pa:omeprazole 20 mg", "name": "Omeprazole", "item_kind": "otc",
     "date": "2026-01", "reason": f"from {OWNER}"},
    {"action": "reconcile_dismiss", "reason": f"ask {OWNER}"},
])
def test_an_identifier_typed_into_a_reconcile_answer_is_refused(pfx, data):
    kinds = (*regimen.EVENT_KINDS, reconcile.ANSWERED)
    before = events.read(pfx.data_root, kinds)
    r = _post(_client(pfx), data if "key" in data else data | _dose_row(pfx))
    assert r.status_code == 422 and "an identifier is in what you typed" in r.text
    assert events.read(pfx.data_root, kinds) == before


def test_link_needs_an_item_of_this_profile(pfx):
    c = _client(pfx)
    key = "unlogged_mention:pa:omeprazole 20 mg"
    assert _post(c, {"action": "reconcile_link", "key": key, "item_id": "it-ffffffffffffffff"}).status_code == 422
    r = _post(c, {"action": "reconcile_link", "key": key, "item_id": "it-00000000000000a1"})
    assert r.status_code == 303 and "msg=rec_linked" in r.headers["location"]


@pytest.mark.parametrize(
    "data, reason",
    [
        ({"action": "reconcile_dismiss", "key": "unlogged_mention:pa:nothing", "reason": "x"}, "no longer open"),
        ({"action": "reconcile_link", "key": "dose_mismatch:a000000000000001:1:it-00000000000000a1", "item_id": "it-00000000000000a1"},
         "only a medication a record names"),
    ],
)
def test_a_question_that_isnt_open_or_doesnt_fit_is_refused(pfx, data, reason):
    r = _post(_client(pfx), data | (_dose_row(pfx) if data["key"].startswith("dose_mismatch") else {}))
    assert r.status_code == 422 and reason in r.text
    assert events.read(pfx.data_root, (reconcile.ANSWERED,), "pa") == []


def test_every_hint_on_the_page_is_linked_to_its_field(pfx):
    page = _client(pfx).get("/medications").text
    assert 'value="reconcile_add"' in page
    ids = re.findall(r'\sid="([^"]*)"', page)
    assert len(ids) == len(set(ids))
    named = {i for value in re.findall(r'aria-describedby="([^"]*)"', page) for i in value.split()}
    assert named and named <= set(ids)
    assert set(re.findall(r'<label[^>]*\sfor="([^"]*)"', page)) <= set(ids)


def test_a_mention_of_an_item_that_already_ended_is_added_with_its_stop(pfx):
    c = _client(pfx)
    form = c.get("/medications").text.split('value="reconcile_add"')[1].split("</form>")[0]
    assert "Already stopped?" in form and 'name="stop_date"' in form and 'name="side_effect"' in form
    r = _post(c, {"action": "reconcile_add", "key": "unlogged_mention:pa:omeprazole 20 mg", "name": "Omeprazole", "item_kind": "otc",
                  "date": "2026-01", "stop_date_partial": "2026-02", "stop_reason": "finished course"})
    assert r.status_code == 303 and "msg=rec_added" in r.headers["location"]
    log = regimen.replay(events.read(pfx.data_root, regimen.EVENT_KINDS, "pa"))
    new = next(k for k, v in log.items.items() if v["name_entered"] == "Omeprazole")
    [p] = [p for p in log.periods if p["item_id"] == new]
    assert (p["start_date"], p["stop_date"], p["stop_reason"], p["source"]) == ("2026-01", "2026-02", "finished course", "reconciled")
    assert new not in log.open


@pytest.mark.parametrize("n,stop", [(1, {}), (2, {}), (3, {}), (3, {"stop_date": "2026-02-10"}), (4, {"stop_date": "2026-02-10"})])
def test_an_add_from_a_mention_that_failed_part_way_is_finished_by_a_retry(pfx, monkeypatch, n, stop):
    """The nth write fails: the item, its start, its stop when one is given, the answer."""
    data = {"action": "reconcile_add", "key": "unlogged_mention:pa:omeprazole 20 mg", "name": "Omeprazole", "item_kind": "otc", "date": "2026-01"} | stop
    real, calls = events.append, []

    def failing(*args):
        calls.append(1)
        if len(calls) == n:
            raise OSError("the disk is full")
        return real(*args)

    c = _client(pfx)
    monkeypatch.setattr(events, "append", failing)
    assert _post(c, data).status_code == 422
    monkeypatch.setattr(events, "append", real)
    for _ in range(2):  # the retry, then the same form once more
        r = _post(c, data)
        assert r.status_code == 303 and "msg=rec_added" in r.headers["location"]
    log = regimen.replay(events.read(pfx.data_root, regimen.EVENT_KINDS, "pa"))
    (new,) = [k for k, v in log.items.items() if v["name_entered"] == "Omeprazole"]
    assert [(p["start_date"], p["stop_date"]) for p in log.periods if p["item_id"] == new] == [("2026-01", stop.get("stop_date"))]
    (ev,) = [e for _, e in events.read(pfx.data_root, (reconcile.ANSWERED,), "pa")]
    assert (ev["action"], ev["item_id"]) == ("add", new)


def test_reconcile_add_refuses_saved_phone_alias_name(pfx):
    from diagnoser import phone

    events.append(pfx.data_root, "pa", "desktop",
                  events.new(regimen.ADDED, "2026-01-01T00:00:00Z", item_id="it-existing", name="Existing", item_kind="otc"))
    phone.save_alias(pfx.data_root, "pa", "Omeprazole", "it-existing")
    before = events.read(pfx.data_root, regimen.EVENT_KINDS + (reconcile.ANSWERED,), "pa")
    r = _post(_client(pfx), {"action": "reconcile_add", "key": "unlogged_mention:pa:omeprazole 20 mg",
                             "name": "Omeprazole", "item_kind": "otc"})
    assert r.status_code == 422 and "saved phone alias" in r.text
    assert events.read(pfx.data_root, regimen.EVENT_KINDS + (reconcile.ANSWERED,), "pa") == before


# ---- units against IU (owner, 10 Dec 2026) -----------------------------------------------


def _name_iu(fx, ingredient, same=True, profile="pa", ts="2026-11-30T10:00:00Z"):
    reconcile.name_units_iu(fx.data_root, profile, "desktop", ingredient, same, ts=ts)


def _iu_kinds(fx, ingredients=None):
    _item(fx, "it-00000000000000a1", "Vitamin D3", kind="vitamin", dose=1000, unit="IU", ingredients=ingredients)
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Vitamin D3", "dose_raw": "1,000 units", "context": "med_list"})
    return [r[0] for r in _queue(fx)[2]]


def test_units_against_iu_is_a_question_until_the_owner_names_the_ingredient(fx):
    assert _iu_kinds(fx) == ["dose_mismatch"]
    _name_iu(fx, "vitamin  d3")  # by its folded name
    assert [r[0] for r in _queue(fx)[2]] == []
    _name_iu(fx, "Vitamin D3", same=False, ts="2026-11-30T10:00:01Z")  # the undo
    assert [r[0] for r in _queue(fx)[2]] == ["dose_mismatch"]


@pytest.mark.parametrize("ingredient, profile", [("Vitamin E", "pa"), ("Vitamin D3", "pb")])
def test_naming_another_ingredient_or_in_another_profile_changes_nothing(fx, ingredient, profile):
    _name_iu(fx, ingredient, profile=profile)
    assert _iu_kinds(fx) == ["dose_mismatch"]


def test_a_named_ingredient_still_differs_by_amount(fx):
    _name_iu(fx, "Vitamin D3")
    _item(fx, "it-00000000000000a1", "Vitamin D3", kind="vitamin", dose=1000, unit="IU")
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Vitamin D3", "dose_raw": "2000 units", "context": "med_list"})
    assert [r[0] for r in _queue(fx)[2]] == ["dose_mismatch"]


def test_a_multi_ingredient_item_needs_each_ingredient_named(fx):
    _name_iu(fx, "Vitamin D3")
    assert _iu_kinds(fx, ingredients=["Vitamin D3", "Vitamin K2"]) == ["dose_mismatch"]
    _name_iu(fx, "Vitamin K2", ts="2026-11-30T10:00:01Z")
    assert [r[0] for r in _queue(fx)[2]] == []


@pytest.mark.parametrize("ev", [{"ingredient": "Vitamin D3"}, {"ingredient": "Vitamin D3", "same": "yes"}, {"ingredient": " ", "same": True},
                                {"ingredient": ["Vitamin D3"], "same": True}])
def test_a_malformed_naming_is_left_out(fx, ev):
    events.append(fx.data_root, "pa", "desktop", events.new(reconcile.UNITS_IU, "2026-11-30T10:00:00Z", **ev))
    assert _iu_kinds(fx) == ["dose_mismatch"]


@pytest.fixture
def iufx(fx, run):
    _item(fx, "it-00000000000000a1", "Vitamin D3", kind="vitamin", dose=1000, unit="IU")
    _item(fx, "it-00000000000000a2", "Bone blend", kind="supplement", dose=400, unit="IU", ingredients=["Vitamin D3", "Vitamin K2"])
    _item(fx, "it-00000000000000a3", "Examplestatin")
    _doc(fx, "a000000000000001", "2026-02-01", {"name_raw": "Vitamin D3", "dose_raw": "1000 units", "context": "med_list"},
         {"name_raw": "Bone blend", "dose_raw": "400 units", "context": "med_list"},
         {"name_raw": "Examplestatin", "dose_raw": "20 units", "context": "med_list"})
    confirm_settings(fx)
    assert run(fx.ctx, "rebuild")[0] == 0
    return fx


def _rows(fx):
    return {r["item_id"]: r for r in reconcile.open_rows(fx.ctx.cache_db, fx.data_root, "pa") if r["kind"] == "dose_mismatch"}


def test_only_a_question_that_differs_by_units_against_iu_alone_offers_the_naming(iufx):
    rows = _rows(iufx)
    assert (rows["it-00000000000000a1"]["units_iu"], rows["it-00000000000000a1"]["units_iu_several"]) == (["Vitamin D3"], False)
    assert (rows["it-00000000000000a2"]["units_iu"], rows["it-00000000000000a2"]["units_iu_several"]) == (["Vitamin D3", "Vitamin K2"], True)
    assert "units_iu" not in rows["it-00000000000000a3"]  # 20 units against 20 mg: more than the unit's name
    page = _client(iufx).get("/medications").text
    assert page.count(">Units and IU are the same for Vitamin D3</button>") == 2 and ">Units and IU are the same for Vitamin K2</button>" in page
    assert "Bone blend lists several ingredients" in page and 'id="units-iu"' not in page


def _iu_form(fx, item_id, ingredient):
    row = _rows(fx)[item_id]
    return {"action": "units_iu_same", "key": row["key"], "row_key": row["row_key"], "ingredient": ingredient}


def _iu_events(fx):
    return [(e["ingredient"], e["same"]) for _, e in events.read(fx.data_root, (reconcile.UNITS_IU,), "pa")]


def test_naming_on_the_page_takes_the_question_away_and_lists_the_name_with_an_undo(iufx):
    c = _client(iufx)
    form = _iu_form(iufx, "it-00000000000000a1", "vitamin d3")
    r = _post(c, form)
    assert r.status_code == 303 and "msg=units_iu_named" in r.headers["location"]
    assert _iu_events(iufx) == [("Vitamin D3", True)]  # the item's own spelling
    assert _post(c, form).status_code == 303 and len(_iu_events(iufx)) == 1  # the same form again writes nothing
    rows = _rows(iufx)
    assert "it-00000000000000a1" not in rows and rows["it-00000000000000a2"]["units_iu"] == ["Vitamin K2"]
    page = c.get("/medications").text
    assert 'id="units-iu"' in page and 'name="action" value="units_iu_undo"' in page and 'value="Vitamin D3"' in page
    r = _post(c, {"action": "units_iu_undo", "ingredient": "Vitamin D3"})
    assert r.status_code == 303 and "msg=units_iu_undone" in r.headers["location"]
    assert _iu_events(iufx) == [("Vitamin D3", True), ("Vitamin D3", False)]
    r = _post(c, {"action": "units_iu_undo", "ingredient": "Vitamin D3"})  # the same Undo again writes nothing
    assert r.status_code == 303 and "msg=units_iu_undone" in r.headers["location"]
    assert _iu_events(iufx) == [("Vitamin D3", True), ("Vitamin D3", False)]
    assert 'id="units-iu"' not in c.get("/medications").text
    conn = sqlite3.connect(":memory:")
    build(conn, iufx.data_root)
    assert conn.execute("SELECT COUNT(*) FROM reconciliation_items WHERE kind = 'dose_mismatch'").fetchone() == (3,)  # back after the undo


@pytest.mark.parametrize("item_id, ingredient", [
    ("it-00000000000000a3", "Examplestatin"),  # a question that isn't units against IU
    ("it-00000000000000a1", "Vitamin K2"),  # not one of the item's ingredients
])
def test_a_naming_that_isnt_offered_is_refused(iufx, item_id, ingredient):
    r = _post(_client(iufx), _iu_form(iufx, item_id, ingredient))
    assert r.status_code == 422 and "differs by them alone" in r.text
    assert _iu_events(iufx) == []


def test_a_naming_needs_an_open_question_and_an_undo_a_name(iufx):
    c = _client(iufx)
    r = _post(c, _iu_form(iufx, "it-00000000000000a1", "Vitamin D3") | {"key": "dose_mismatch:a000000000000001:9:it-00000000000000a1"})
    assert r.status_code == 422 and "no longer open" in r.text
    r = _post(c, {"action": "units_iu_undo", "ingredient": "Vitamin D3"})
    assert r.status_code == 422 and "on the list of names" in r.text
    assert _iu_events(iufx) == []
