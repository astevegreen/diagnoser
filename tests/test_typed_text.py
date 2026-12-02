"""Text the owner types on the page, or an agent proposes, is checked with every detector, not only the listed texts (PLAN §4.2)."""

import json

import pytest
from conftest import confirm_settings

from diagnoser import events, issues, medications
from diagnoser.errors import UserError
from diagnoser.fixtures import MRN, OWNER
from diagnoser.scrub import DETECTORS, Scrubber

# One text per detector; none of them is on the fixtures' list.
TYPED = {
    "ssn": "900-12-3456",
    "email": "front.desk@example.org",
    "phone": "call 212-555-0177",
    "labelled_id": "MRN 7734120",
    "street": "the clinic at 77 Sample Street",
    "zip": "ZZ 00501",
}


def _files(fx):
    return sorted((p.name, p.read_bytes()) for p in (fx.data_root / "events").rglob("*") if p.is_file())


def test_there_is_a_case_for_every_detector():
    assert TYPED.keys() == DETECTORS.keys()


@pytest.mark.parametrize("kind", TYPED)
def test_an_issue_note_is_refused(fx, kind):
    before = _files(fx)
    with pytest.raises(UserError, match=rf"in the notes \({kind}\)") as exc:
        issues.act(fx.data_root, "pa", {"action": "create", "title": "Heel pain", "notes": TYPED[kind]}, "desktop")
    assert TYPED[kind] not in str(exc.value) and _files(fx) == before


@pytest.mark.parametrize("kind", TYPED)
def test_a_medication_reason_is_refused(fx, kind):
    before = _files(fx)
    form = {"action": "add", "name": "Magnesium", "item_kind": "supplement", "ingredients": "magnesium", "reason": TYPED[kind], "date": "2025-01-02"}
    with pytest.raises(UserError, match=rf"what you typed \({kind}\)") as exc:
        medications.act(fx.data_root, "pa", form, "desktop")
    assert TYPED[kind] not in str(exc.value) and _files(fx) == before


@pytest.mark.parametrize("text", [
    "Vitamin D3 5000 IU daily", "2 capsules, 400 mg", "Worse since 2025-03-14, 7/10", "BP 118/76 and pulse 64", "Took 1000 mg at 08:30, then 500 mg", "saw Dr after 3 weeks",
])
def test_ordinary_notes_are_saved(fx, text):
    assert issues.act(fx.data_root, "pa", {"action": "create", "title": "Heel pain", "notes": text}, "desktop") == "issue_created"
    assert text in {ev.get("notes") for _, ev in events.read(fx.data_root, (issues.REPORTED,), "pa")}


def test_a_whole_record_keeps_the_short_list():
    assert Scrubber([]).survivors("77 Sample Street, ZZ 00501") == []


# ---- what an agent proposes ------------------------------------------------------------


@pytest.mark.parametrize("planted", [OWNER, MRN, *TYPED.values()])
@pytest.mark.parametrize("where", ["name", "ingredient", "unit"])
def test_a_medication_proposal_is_refused(fx, run, where, planted):
    if where == "unit":
        planted = planted[:20].strip()  # a unit is at most 20 characters
    confirm_settings(fx)
    assert run(fx.ctx, "rebuild")[0] == 0
    before = _files(fx)
    argv = {"name": ["pa", planted], "ingredient": ["pa", "Examplol", "--ingredient", planted], "unit": ["pa", "Examplol", "--dose", "1", "--unit", planted]}
    code, _, err = run(fx.ctx, "regimen", "propose", *argv[where])
    assert code == 2 and "not proposed: an identifier is in" in err and planted not in err
    assert _files(fx) == before


@pytest.mark.parametrize("planted", [OWNER, MRN, *TYPED.values()])
@pytest.mark.parametrize("where", ["name", "unit"])
def test_a_mapping_proposal_is_refused(fx, run, where, planted):
    confirm_settings(fx)
    doc = {"doc_id": "d" * 16, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1, "lab_results": [
        {"page": 1, "collected_at": "2025-05-01", "analyte_raw": planted if where == "name" else "Ferritin", "value_raw": "40", "value_num": 40.0}]}
    (fx.data_root / "verified" / "pa" / f"{'d' * 16}.json").write_text(json.dumps(doc), encoding="utf-8")
    assert run(fx.ctx, "rebuild")[0] == 0
    before = _files(fx)
    argv = [planted, "2276-4"] if where == "name" else ["Ferritin", "2276-4", "--unit", planted[:20].strip()]
    code, _, err = run(fx.ctx, "map", "propose", *argv)
    assert code == 2 and "not proposed: an identifier is in" in err and planted[:20] not in err
    assert _files(fx) == before
